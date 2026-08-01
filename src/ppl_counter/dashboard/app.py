"""FastAPI application powering the live dashboard."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape as _escape_html
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import ValidationError
from sse_starlette.sse import EventSourceResponse
from starlette.middleware.sessions import SessionMiddleware

from ..config import MAX_STREAMS, Config, EspDefaults, SiteConfig, StreamConfig
from ..db import Database, EventRow, StatusRow
from ..ingest_token import (
    DEFAULT_TOKEN_PATH as _DEFAULT_TOKEN_PATH,
)
from ..ingest_token import (
    ensure_token as _ensure_token,
)
from ..ingest_token import (
    read_token as _read_token,
)
from ..ingest_token import (
    rotate_token as _rotate_token,
)

# Default tripwire for auto-created entrances (horizontal line across a 1080p
# frame). Operators recalibrate it per camera in the "config" modal.
_DEFAULT_LINE: tuple[float, float, float, float] = (100.0, 540.0, 1820.0, 540.0)
_ENTRANCE_KEY_RE = re.compile(r"^entrance(\d+)$")

# Path prefixes / exact paths that bypass the admin auth gate. Kept as a
# single source of truth so a stray new endpoint can't accidentally
# leak data without us noticing — anything not on this list is admin-only.
_PUBLIC_PATHS: frozenset[str] = frozenset(
    {
        "/",
        "/favicon.ico",
        "/api/health",
        "/api/sites",
        "/admin/login",
    }
)
_PUBLIC_PREFIXES: tuple[str, ...] = (
    "/static/",
    # Health probes for reverse proxies / uptime checks should also be open.
    "/api/health/",
)


def _is_public_path(path: str) -> bool:
    """Return True if ``path`` is accessible without an admin session."""
    if path in _PUBLIC_PATHS:
        return True
    return any(path.startswith(p) for p in _PUBLIC_PREFIXES)


def _safe_admin_next(target: str) -> str:
    """Keep post-login redirects on the local admin surface."""
    if target == "/admin" or target.startswith("/admin/"):
        return target
    return "/admin"

# Where the pre-built ESP32-CAM firmware lives inside the container. Mounted
# read-only from ./firmware/esp32-cam/build by docker-compose. The dashboard
# serves these files behind /api/esp/firmware/* so the browser-side flasher
# (esp-web-tools) can fetch them.
_FW_DIR_DEFAULT = Path("/firmware")
# Files that make up a flashable ESP32 image, in (filename, offset) tuples.
# Offsets are the standard Arduino-ESP32 / IDF layout for a non-secure boot.
_FW_PARTS: tuple[tuple[str, int], ...] = (
    ("bootloader.bin", 0x1000),
    ("partitions.bin", 0x8000),
    ("boot_app0.bin", 0xE000),
    ("firmware.bin", 0x10000),
)

# Templates directory (same place as the HTML file).
_HERE = Path(__file__).resolve().parent
_TEMPLATES = _HERE / "templates"
_STATIC = _HERE / "static"


def _bust_static(html: str) -> str:
    """Append a ``?v=<mtime>`` cache-buster to every ``/static/<file>`` ref.

    The browser otherwise caches ``app.js`` / ``style.css`` aggressively, so a
    deploy that changes those files (same URL) leaves operators on stale JS
    until a hard refresh. Stamping each ref with the file's mtime makes the URL
    change exactly when the file changes — fresh asset on the next load, no
    Ctrl+F5. Per-file so only the changed asset is re-fetched.
    """
    if not _STATIC.is_dir():
        return html
    for f in _STATIC.iterdir():
        if not f.is_file():
            continue
        try:
            token = int(f.stat().st_mtime)
        except OSError:
            continue
        html = re.sub(
            rf'(/static/{re.escape(f.name)})(["\'])',
            rf"\g<1>?v={token}\g<2>",
            html,
        )
    return html

# SSE poll cadence. 1 s is fine for 6 streams; the dashboard is read-only on
# SQLite so polling is cheap.
POLL_INTERVAL_S = 1.0

# Site names are dict keys in the YAML and end up in URL paths; constrain
# them so users don't accidentally create one with whitespace or unicode
# that the UI then can't round-trip.
_SITE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _status_to_json(s: StatusRow) -> dict[str, Any]:
    return {
        "stream": s.stream,
        "state": s.state,
        "last_frame_at": s.last_frame_at,
        "fps_recent": s.fps_recent,
        "a_to_b_total": s.a_to_b_total,
        "b_to_a_total": s.b_to_a_total,
        "active_tracks": s.active_tracks,
        "label_a": s.label_a,
        "label_b": s.label_b,
        "error_msg": s.error_msg,
    }


def _compute_site(
    db: Database, name: str, site: SiteConfig, streams_cfg: dict[str, StreamConfig]
) -> dict[str, Any]:
    """Aggregate per-stream net flow into a site occupancy snapshot.

    The actual occupancy can dip below zero (see :py:meth:`Database.net_flow_since`),
    but we expose both the raw signed integer (``net_flow``) and a clamped
    display value (``occupancy``) so the UI doesn't have to reason about it.
    """
    net_flow = 0
    per_stream: list[dict[str, Any]] = []
    for sname in site.streams:
        scfg = streams_cfg.get(sname)
        if scfg is None or scfg.inside_label is None:
            # The config validator should already prevent this, but be lenient
            # at runtime: a partially-edited YAML on disk shouldn't blow up
            # the live dashboard.
            continue
        flow = db.net_flow_since(sname, scfg.inside_label, site.open_at_unix)
        net_flow += flow
        per_stream.append({"stream": sname, "net_flow": flow, "inside_label": scfg.inside_label})
    occupancy = max(0, net_flow)
    rate = (occupancy / site.capacity) if site.capacity > 0 else None
    return {
        "name": name,
        "label": site.label or name,
        "capacity": site.capacity,
        "occupancy": occupancy,
        "net_flow": net_flow,
        "rate": rate,
        "open_at_unix": site.open_at_unix,
        "streams": per_stream,
    }


def _event_to_json(eid: int, e: EventRow) -> dict[str, Any]:
    return {
        "id": eid,
        "stream": e.stream,
        "ts_unix": e.ts_unix,
        "frame_idx": e.frame_idx,
        "track_id": e.track_id,
        "from_side": e.from_side,
        "to_side": e.to_side,
        "direction_label": e.direction_label,
    }


def _atomic_yaml_write(path: Path, data: dict[str, Any]) -> None:
    """Write ``data`` as YAML, atomically, preserving file mode."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, default_flow_style=False)
    os.replace(tmp, path)


def create_app(
    config_path: str | Path,
    db_path: str | Path | None = None,
    snapshots_dir: str | Path = "/state/snapshots",
    firmware_dir: str | Path = _FW_DIR_DEFAULT,
    *,
    admin_password: str | None = None,
    admin_session_max_age_s: int = 30 * 86400,
    ingest_token_path: str | Path = _DEFAULT_TOKEN_PATH,
) -> FastAPI:
    """Build the FastAPI application.

    ``config_path``
        YAML config; used to list the expected streams (so the UI can show
        them even before they've written any status row), and to persist
        calibration edits.

    ``db_path``
        SQLite path; defaults to ``config.db_path``.

    ``snapshots_dir``
        Where workers write their per-stream JPEG snapshots. Served read-only
        through the API for the calibration UI.

    ``firmware_dir``
        Directory containing the pre-built ESP32-CAM firmware images
        (``bootloader.bin``, ``partitions.bin``, ``boot_app0.bin``,
        ``firmware.bin``). When the files are missing the dashboard still
        starts; the "Flasher" button just shows a helpful error.

    ``admin_password``
        When set, all paths under ``/admin/*`` plus mutating / sensitive
        API endpoints require a valid session cookie. The public root
        page ``/`` and ``GET /api/sites`` always stay open. When None
        (dev mode) the whole app is unauthenticated and we log a loud
        warning at startup.

    ``admin_session_max_age_s``
        Session cookie lifetime. Defaults to 30 days; the operator can
        also logout manually via ``GET /admin/logout``.
    """

    cfg = Config.from_yaml(config_path)
    db_path = Path(db_path) if db_path is not None else Path(cfg.db_path)
    config_path = Path(config_path)
    snapshots_dir = Path(snapshots_dir)
    firmware_dir = Path(firmware_dir)
    ingest_token_path = Path(ingest_token_path)

    # First-boot ingest-token bootstrap.
    #
    # Pre-existing deployments may still have ``esp_defaults.ingest_token``
    # filled in inside streams.yaml; if so, migrate it once into the
    # dedicated token file (and clear it from YAML so it doesn't drift
    # out of git diffs). Otherwise just auto-generate a fresh random
    # one. After this block ``cfg.esp_defaults.ingest_token`` always
    # matches the on-disk file.
    seed_token = cfg.esp_defaults.ingest_token or None
    try:
        _token, _created = _ensure_token(ingest_token_path, seed=seed_token)
    except OSError as e:
        # Non-fatal: cam-ingest will refuse to start without a token,
        # but the dashboard itself can still serve site counters etc.
        logger.error(
            "ingest token: could not materialise {} ({}). ESP provisioning "
            "will fail until this is fixed.", ingest_token_path, e,
        )
        _token = ""
    else:
        if seed_token and seed_token == _token:
            # Migrate: blank the YAML copy so the next ``streams.yaml``
            # round-trip doesn't write the secret back.
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            esp = raw.setdefault("esp_defaults", {})
            if esp.get("ingest_token"):
                esp["ingest_token"] = ""
                _atomic_yaml_write(config_path, raw)
                logger.info(
                    "ingest token: migrated from streams.yaml -> {}; "
                    "YAML field cleared.", ingest_token_path,
                )
        if _created and not seed_token:
            logger.info(
                "ingest token: auto-generated at {}. Re-flash any "
                "previously-provisioned ESP32-CAMs.", ingest_token_path,
            )
    # Reload cfg so the rest of the app sees the cleared YAML field.
    cfg = Config.from_yaml(config_path)

    if admin_password is None:
        logger.warning(
            "dashboard starting WITHOUT admin authentication — set "
            "PEUPLC_ADMIN_PASSWORD to lock down /admin and the "
            "mutating API endpoints. Only safe on a trusted local network."
        )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # Open DB lazily in the lifespan so reloads work cleanly.
        _app.state.db = Database(db_path)
        _app.state.config = cfg
        logger.info("dashboard ready: db={} streams={}", db_path, list(cfg.streams))
        try:
            yield
        finally:
            _app.state.db.close()

    app = FastAPI(title="peuplc dashboard", version="0.1.0", lifespan=_lifespan)

    # -- auth: session cookie + path-prefix gate ----------------------------
    #
    # We use Starlette's SessionMiddleware (signed cookie, no server-side
    # storage) so survival across dashboard restarts only needs the
    # admin password to stay the same — derive the signing secret from
    # it. Changing the password (env var) implicitly invalidates every
    # outstanding session, which is the property an operator expects.
    #
    # IMPORTANT ordering: ``add_middleware`` inserts at the head of the
    # middleware list, and the stack is then built outermost-first by
    # iterating ``reversed(user_middleware)`` — so the LAST middleware
    # added is the OUTERMOST. ``auth_gate`` reads ``request.session``
    # and therefore needs SessionMiddleware to have already populated
    # the scope — i.e. SessionMiddleware must be OUTSIDE the gate. To
    # get that layering we register the gate FIRST, then SessionMW.
    if admin_password is not None:
        @app.middleware("http")
        async def auth_gate(request: Request, call_next: Any) -> Response:
            path = request.url.path
            if _is_public_path(path):
                return await call_next(request)
            if request.session.get("authed") is True:
                return await call_next(request)
            # Two failure modes depending on what the caller wanted:
            # * /admin browser navigation -> bounce to the login form
            # * /api or /sse call -> 401 JSON so the JS / curl can react
            if path == "/admin" or path.startswith("/admin/"):
                # Preserve the path the user wanted so post-login lands them there.
                from urllib.parse import quote
                next_q = quote(path, safe="/")
                return RedirectResponse(
                    f"/admin/login?next={next_q}", status_code=303
                )
            return JSONResponse(
                {"detail": "admin authentication required"}, status_code=401
            )

        secret_key = hashlib.sha256(f"peuplc-admin:{admin_password}".encode()).hexdigest()
        app.add_middleware(
            SessionMiddleware,
            secret_key=secret_key,
            max_age=admin_session_max_age_s,
            same_site="lax",
            # ``https_only=False`` because the reverse proxy (Caddy /
            # nginx) is the TLS terminator; the dashboard itself listens
            # on plain HTTP behind it. Browsers send the cookie back
            # over HTTPS regardless because the public hostname is HTTPS.
            https_only=False,
        )

    if _STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")

    # -- pages ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def public_home() -> HTMLResponse:
        """Public landing page: just the per-site occupancy counters.

        Anyone on the open internet (people.haqc.ca) hits this; no admin
        controls, no per-camera tiles, no calibration links. Reads
        ``/api/sites`` on a 3 s poll.
        """
        html = (_TEMPLATES / "public.html").read_text(encoding="utf-8")
        return HTMLResponse(_bust_static(html))

    @app.get("/admin", response_class=HTMLResponse)
    @app.get("/admin/", response_class=HTMLResponse)
    async def admin_dashboard() -> HTMLResponse:
        """The full operator dashboard. Gated by the auth middleware
        above — by the time we reach this handler the session cookie
        has already been validated."""
        html = (_TEMPLATES / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(_bust_static(html))

    # -- auth pages (always registered so they can short-circuit the gate) --

    _LOGIN_TEMPLATE_CACHE: dict[str, str] = {}

    def _login_html(error: str | None = None, next_path: str = "/admin") -> str:
        """Render the login page, replacing the error placeholder so we
        avoid pulling in a templating engine for one trivial page."""
        if "html" not in _LOGIN_TEMPLATE_CACHE:
            _LOGIN_TEMPLATE_CACHE["html"] = (
                _TEMPLATES / "login.html"
            ).read_text(encoding="utf-8")
        html = _LOGIN_TEMPLATE_CACHE["html"]
        block = f'<p class="login-error">{error}</p>' if error else ""
        html = html.replace("__ERROR_BLOCK__", block)
        # Inject the "next" target into the form so the POST handler
        # knows where to send the operator on success.
        html = html.replace(
            'action="/admin/login"',
            f'action="/admin/login?next={_escape_html(_safe_admin_next(next_path), quote=True)}"',
        )
        return _bust_static(html)

    @app.get("/admin/login", response_class=HTMLResponse)
    async def admin_login_page(request: Request, next: str = "/admin") -> HTMLResponse:
        # Already authed? Skip the form and bounce straight to /admin.
        if (
            admin_password is not None
            and request.session.get("authed") is True
        ):
            return RedirectResponse(_safe_admin_next(next), status_code=303)  # type: ignore[return-value]
        if admin_password is None:
            # Dev mode: no password configured, so there's nothing to
            # log into. Tell the operator instead of hanging on a form.
            return HTMLResponse(
                _login_html(
                    error=(
                        "Aucun mot de passe admin n'est configuré "
                        "(PEUPLC_ADMIN_PASSWORD). Le dashboard "
                        "est ouvert sans authentification."
                    ),
                    next_path=next or "/admin",
                )
            )
        return HTMLResponse(_login_html(next_path=next or "/admin"))

    @app.post("/admin/login")
    async def admin_login_submit(
        request: Request,
        password: str = Form(...),
        next: str = "/admin",
    ) -> Response:
        if admin_password is None:
            # No password set — accept any submission so the operator can
            # still reach /admin from the form, but make it clear in logs
            # that this is unauthenticated.
            logger.warning("admin login submitted but PEUPLC_ADMIN_PASSWORD not set")
            return RedirectResponse(_safe_admin_next(next), status_code=303)
        if hmac.compare_digest(password, admin_password):
            request.session["authed"] = True
            request.session["since"] = int(time.time())
            logger.info("admin login: ok (from {})", request.client.host if request.client else "?")
            return RedirectResponse(_safe_admin_next(next), status_code=303)
        logger.warning(
            "admin login: bad password (from {})",
            request.client.host if request.client else "?",
        )
        return HTMLResponse(
            _login_html(error="Mot de passe incorrect.", next_path=next or "/admin"),
            status_code=401,
        )

    @app.get("/admin/logout")
    async def admin_logout(request: Request) -> Response:
        if admin_password is not None:
            request.session.clear()
        return RedirectResponse("/", status_code=303)

    # -- read-only API -------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "ts": time.time()}

    @app.get("/api/streams")
    async def list_streams() -> dict[str, Any]:
        db: Database = app.state.db
        # Re-read config so newly-added labels (after a calibration save)
        # show up immediately, even for streams with no DB row yet.
        current = _reload_cfg()
        statuses = {s.stream: s for s in db.list_statuses()}
        result = []
        # Only surface *enabled* streams: disabled ones are templates that
        # the supervisor never spawns, so showing them as "idle" cards is
        # noise. Their config remains GET-able at /api/streams/<name>/config
        # so a future "enable" toggle in the UI can target them.
        for name, scfg in current.streams.items():
            if not scfg.enabled:
                continue
            s = statuses.get(name)
            if s is None:
                row = {
                    "stream": name,
                    "state": "unknown",
                    "last_frame_at": None,
                    "fps_recent": 0.0,
                    "a_to_b_total": 0,
                    "b_to_a_total": 0,
                    "active_tracks": 0,
                    "label_a": scfg.label_a,
                    "label_b": scfg.label_b,
                    "error_msg": None,
                }
            else:
                row = _status_to_json(s)
            # Display name: cosmetic label when set, else the stable key.
            row["label"] = scfg.label or name
            result.append(row)
        return {"streams": result, "ts": time.time()}

    @app.get("/api/sites")
    async def list_sites() -> dict[str, Any]:
        """Per-site live occupancy. Empty list when no sites are configured."""
        db: Database = app.state.db
        current = _reload_cfg()
        sites = [
            _compute_site(db, name, site, current.streams)
            for name, site in current.sites.items()
        ]
        return {"sites": sites, "ts": time.time()}

    @app.get("/api/sites/{name}/config")
    async def get_site_config(name: str) -> dict[str, Any]:
        current = _reload_cfg()
        if name not in current.sites:
            raise HTTPException(404, f"unknown site {name!r}")
        return current.sites[name].model_dump()

    @app.put("/api/sites/{name}/config")
    async def put_site_config(name: str, body: dict[str, Any]) -> dict[str, Any]:
        """Create or update a site. The full :class:`Config` is re-validated
        so cross-references (sites → streams, ``inside_label`` requirements)
        are enforced atomically."""
        if not name or not _SITE_KEY_RE.match(name):
            raise HTTPException(
                422, "site name must match [a-z0-9_-]+ (kept short and url-safe)"
            )
        try:
            new_site = SiteConfig.model_validate(body)
        except ValidationError as e:
            # ``json.loads(e.json())`` rather than ``e.errors()`` so that any
            # native exceptions in ``ctx`` (from our cross-validator) become
            # plain strings instead of crashing FastAPI's JSON encoder.
            raise HTTPException(422, json.loads(e.json())) from e
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        raw.setdefault("sites", {})
        if raw["sites"] is None:
            raw["sites"] = {}
        raw["sites"][name] = new_site.model_dump()
        try:
            Config.model_validate(raw)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json())) from e
        _atomic_yaml_write(config_path, raw)
        logger.info(
            "site saved: name={} capacity={} streams={}",
            name, new_site.capacity, new_site.streams,
        )
        return {"ok": True, "name": name, "config": new_site.model_dump()}

    @app.delete("/api/sites/{name}")
    async def delete_site(name: str) -> dict[str, Any]:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not raw.get("sites") or name not in raw["sites"]:
            raise HTTPException(404, f"unknown site {name!r}")
        del raw["sites"][name]
        # No need to re-validate: removing a site can never invalidate the
        # rest of the config.
        _atomic_yaml_write(config_path, raw)
        logger.info("site deleted: name={}", name)
        return {"ok": True, "name": name}

    @app.post("/api/sites/{name}/reset")
    async def reset_site(name: str) -> dict[str, Any]:
        """Bump ``open_at_unix`` to now so the displayed occupancy restarts
        from 0 without truncating any historical events."""
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not raw.get("sites") or name not in raw["sites"]:
            raise HTTPException(404, f"unknown site {name!r}")
        ts = time.time()
        raw["sites"][name]["open_at_unix"] = ts
        Config.model_validate(raw)  # paranoia: confirm we still parse
        _atomic_yaml_write(config_path, raw)
        logger.info("site reset: name={} open_at_unix={}", name, ts)
        return {"ok": True, "name": name, "open_at_unix": ts}

    @app.get("/api/config/streams")
    async def streams_catalog() -> dict[str, Any]:
        """All streams as declared in ``streams.yaml`` — enabled or not,
        with their ``inside_label`` and display labels. Used by the site
        editor to populate its multi-select."""
        current = _reload_cfg()
        return {
            "streams": {
                name: {
                    "enabled": s.enabled,
                    "label": s.label or name,
                    "label_a": s.label_a,
                    "label_b": s.label_b,
                    "inside_label": s.inside_label,
                }
                for name, s in current.streams.items()
            }
        }

    @app.get("/api/events")
    async def list_events(stream: str | None = None, limit: int = 50) -> dict[str, Any]:
        if limit < 1 or limit > 500:
            raise HTTPException(400, "limit must be between 1 and 500")
        db: Database = app.state.db
        events = db.recent_events(stream=stream, limit=limit)
        return {
            "events": [
                {
                    "stream": e.stream,
                    "ts_unix": e.ts_unix,
                    "frame_idx": e.frame_idx,
                    "track_id": e.track_id,
                    "from_side": e.from_side,
                    "to_side": e.to_side,
                    "direction_label": e.direction_label,
                }
                for e in events
            ],
            "ts": time.time(),
        }

    # -- calibration --------------------------------------------------------

    def _reload_cfg() -> Config:
        """Re-read the YAML from disk. Re-validates with pydantic."""
        return Config.from_yaml(config_path)

    @app.get("/api/streams/{name}/snapshot.jpg")
    async def stream_snapshot(name: str) -> Response:
        current = _reload_cfg()
        if name not in current.streams:
            raise HTTPException(404, f"unknown stream {name!r}")
        path = snapshots_dir / f"{name}.jpg"
        if not path.exists():
            # Tiny 1x1 grey placeholder so the UI shows something rather than
            # a broken-image icon while the first frame is en route.
            placeholder = (
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01"
                b"\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\x06\x06\x07\x06"
                b"\x05\x08\x07\x07\x07\t\t\x08\n\x0c\x14\r\x0c\x0b\x0b"
                b"\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
                b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0"
                b"\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4"
                b"\x00\x14\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\xff\xc4\x00\x14\x10\x01"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\xff\xda\x00\x08\x01\x01\x00\x00?\x00"
                b"\x7f\xff\xd9"
            )
            return Response(
                content=placeholder,
                media_type="image/jpeg",
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(
            path,
            media_type="image/jpeg",
            # Browsers should refresh quickly while operator is calibrating.
            headers={"Cache-Control": "max-age=2"},
        )

    # -- diagnostics (heartbeat-gated) -------------------------------------
    #
    # The Diag modal in the dashboard polls these two endpoints every
    # ~700 ms while open. Each poll touches a per-stream heartbeat file
    # under ``snapshots_dir`` which the worker stat()s on every frame; if
    # the file's mtime is fresh (<5 s old) the worker writes an annotated
    # ``{name}.diag.jpg`` and a ``{name}.diag.json`` next to the regular
    # snapshot. This way idle workers pay zero overhead — the cost only
    # appears when an operator is actively tuning thresholds.

    def _touch_diag_heartbeat(name: str) -> None:
        path = snapshots_dir / f"{name}.diag.heartbeat"
        try:
            snapshots_dir.mkdir(parents=True, exist_ok=True)
            # Use open(...).close() instead of Path.touch() so we never
            # raise on a pre-existing file from a previous run.
            path.touch(exist_ok=True)
            now = time.time()
            os.utime(path, (now, now))
        except OSError as exc:
            logger.debug("diag heartbeat touch failed for {}: {}", name, exc)

    @app.get("/api/streams/{name}/diag.jpg")
    async def stream_diag_jpg(name: str) -> Response:
        current = _reload_cfg()
        if name not in current.streams:
            raise HTTPException(404, f"unknown stream {name!r}")
        _touch_diag_heartbeat(name)
        path = snapshots_dir / f"{name}.diag.jpg"
        if not path.exists():
            # Same tiny placeholder used by the regular snapshot endpoint:
            # the worker may not have produced its first diag frame yet
            # (heartbeat just turned on this very request).
            placeholder = (
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01"
                b"\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\x06\x06\x07\x06"
                b"\x05\x08\x07\x07\x07\t\t\x08\n\x0c\x14\r\x0c\x0b\x0b"
                b"\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
                b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0"
                b"\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4"
                b"\x00\x14\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\xff\xc4\x00\x14\x10\x01"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\xff\xda\x00\x08\x01\x01\x00\x00?\x00"
                b"\x7f\xff\xd9"
            )
            return Response(
                content=placeholder,
                media_type="image/jpeg",
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(
            path,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/streams/{name}/diag.json")
    async def stream_diag_json(name: str) -> JSONResponse:
        current = _reload_cfg()
        if name not in current.streams:
            raise HTTPException(404, f"unknown stream {name!r}")
        _touch_diag_heartbeat(name)
        path = snapshots_dir / f"{name}.diag.json"
        if not path.exists():
            return JSONResponse(
                {
                    "available": False,
                    "stream": name,
                    "reason": "diag frame not produced yet — keep the panel open",
                },
                headers={"Cache-Control": "no-store"},
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # A read racing with the worker's os.replace() should never
            # actually catch a partial write (replace is atomic), but if
            # the file is somehow malformed we don't want the modal to
            # error out — degrade gracefully.
            logger.warning("diag json read failed for {}: {}", name, exc)
            return JSONResponse(
                {"available": False, "stream": name, "reason": "read error"},
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(
            {"available": True, **data},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/streams/{name}/config")
    async def get_stream_config(name: str) -> dict[str, Any]:
        current = _reload_cfg()
        if name not in current.streams:
            raise HTTPException(404, f"unknown stream {name!r}")
        s = current.streams[name]
        return s.model_dump()

    @app.put("/api/streams/{name}/config")
    async def put_stream_config(name: str, body: dict[str, Any]) -> dict[str, Any]:
        # Validate the incoming payload first; bail out without touching disk
        # if it doesn't round-trip through the StreamConfig model.
        try:
            new_stream_cfg = StreamConfig.model_validate(body)
        except ValidationError as e:
            raise HTTPException(422, e.errors()) from e

        # Re-read the on-disk YAML to avoid clobbering edits made elsewhere
        # since the dashboard process started. We then surgically replace one
        # entry under "streams.<name>" and write back atomically.
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if "streams" not in raw or name not in raw["streams"]:
            raise HTTPException(404, f"unknown stream {name!r}")

        # model_dump uses Python types; safe_dump handles them correctly.
        raw["streams"][name] = new_stream_cfg.model_dump()

        # Validate the *whole* config one more time before persisting, so a
        # malformed neighbouring stream doesn't slip through.
        Config.model_validate(raw)

        _atomic_yaml_write(config_path, raw)
        logger.info("calibration saved: stream={} line={} margin={}", name, new_stream_cfg.line, new_stream_cfg.margin_px)
        return {"ok": True, "stream": name, "config": new_stream_cfg.model_dump()}

    @app.post("/api/streams/{name}/enabled")
    async def set_stream_enabled(name: str, body: dict[str, Any]) -> dict[str, Any]:
        """Toggle a stream's ``enabled`` flag without touching the rest of
        its calibration. The worker / cam-ingest both reload the YAML on
        the fly, so this takes effect within ~1 SSE tick without a restart.
        """
        if "enabled" not in body or not isinstance(body["enabled"], bool):
            raise HTTPException(422, "body must be {'enabled': bool}")
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if "streams" not in raw or name not in raw["streams"]:
            raise HTTPException(404, f"unknown stream {name!r}")
        raw["streams"][name]["enabled"] = bool(body["enabled"])
        # Validate the whole config so we never persist a broken file.
        Config.model_validate(raw)
        _atomic_yaml_write(config_path, raw)
        logger.info("stream {} {}", name, "enabled" if body["enabled"] else "disabled")
        return {"ok": True, "stream": name, "enabled": bool(body["enabled"])}

    @app.post("/api/streams/active-count")
    async def set_active_count(body: dict[str, Any]) -> dict[str, Any]:
        """Set how many ``entranceN`` streams exist.

        Setting N creates ``entrance1..N`` (auto-creating any that don't exist
        yet, with a default tripwire) and **deletes** every higher-numbered
        ``entranceN`` so the grid reflects exactly the active set. Existing
        ``entrance1..N`` are left untouched — their per-card ON/OFF state and
        calibration survive a re-apply. Custom-keyed streams (not matching
        ``entrance<digits>``) are left untouched. Capped at MAX_STREAMS.
        """
        count = body.get("count")
        if not isinstance(count, int) or count < 0:
            raise HTTPException(422, "body must be {'count': int >= 0}")
        if count > MAX_STREAMS:
            raise HTTPException(422, f"count must be <= {MAX_STREAMS}")
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        streams = raw.setdefault("streams", {})
        if streams is None:
            streams = raw["streams"] = {}
        default_block = StreamConfig(line=_DEFAULT_LINE).model_dump()
        # Create entrance1..count if missing; never flip enabled on existing
        # ones so a per-card pause isn't undone by re-applying the count.
        for i in range(1, count + 1):
            key = f"entrance{i}"
            if key not in streams or not isinstance(streams[key], dict):
                streams[key] = dict(default_block)
        # Delete any higher-numbered entrances entirely. Their cam assignment
        # frees up (source_mac dropped with the block) and we prune them from
        # any site's stream list so the config stays valid.
        unassigned: list[str] = []
        removed: list[str] = []
        for key in list(streams):
            m = _ENTRANCE_KEY_RE.match(key)
            if m and int(m.group(1)) > count:
                block = streams[key]
                if isinstance(block, dict) and block.get("source_mac"):
                    unassigned.append(block["source_mac"])
                del streams[key]
                removed.append(key)
        for site in (raw.get("sites") or {}).values():
            if isinstance(site, dict) and site.get("streams"):
                site["streams"] = [s for s in site["streams"] if s not in removed]
        Config.model_validate(raw)
        _atomic_yaml_write(config_path, raw)
        logger.info(
            "active entrances set to {} (deleted {}, unassigned {} cam(s))",
            count, len(removed), len(unassigned),
        )
        return {
            "ok": True,
            "count": count,
            "streams": sorted(streams),
            "removed": removed,
            "unassigned": unassigned,
        }

    @app.delete("/api/streams/{name}")
    async def delete_stream(name: str) -> dict[str, Any]:
        """Remove a stream's config block entirely. Also drops it from any
        site's stream list so the config stays valid."""
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not raw.get("streams") or name not in raw["streams"]:
            raise HTTPException(404, f"unknown stream {name!r}")
        del raw["streams"][name]
        for site in (raw.get("sites") or {}).values():
            if isinstance(site, dict) and name in (site.get("streams") or []):
                site["streams"] = [s for s in site["streams"] if s != name]
        Config.model_validate(raw)
        _atomic_yaml_write(config_path, raw)
        logger.info("stream deleted: {}", name)
        return {"ok": True, "stream": name}

    # -- ESP32-CAM provisioning & firmware ---------------------------------

    def _esp_summary(current: Config) -> dict[str, Any]:
        """Build the redacted-defaults view served by GET /api/esp.

        Sensitive fields are never sent back — the dashboard either has
        them in form state, or asks the operator to re-enter them. We do
        expose a boolean ``*_set`` indicator so the UI can show a small
        "configured" pill instead of an empty field.
        """
        d = current.esp_defaults
        # Build a per-MAC view of which cams are bound to which stream so
        # the modal can show a quick "known cams" list. We sort to make the
        # output stable for tests + diffing.
        cams = sorted(
            [
                {
                    "mac": s.source_mac,
                    "stream": name,
                    "enabled": s.enabled,
                }
                for name, s in current.streams.items()
                if s.source_mac is not None
            ],
            key=lambda c: str(c["stream"]),
        )
        # Are the firmware artefacts present?
        firmware_ready = all((firmware_dir / fname).is_file() for fname, _ in _FW_PARTS)
        # Token now lives in a dedicated on-disk file — surface its
        # presence (never the value itself) so the UI can show a green
        # "configured" pill instead of an editable "type your token"
        # box. The UI gets a "rotate" button instead.
        on_disk = _read_token(ingest_token_path)
        # Self-registration view: every cam that has connected to cam-ingest,
        # annotated with the stream it's currently bound to (if any). This
        # powers the assignment dropdown + the prunable list in the UI.
        mac_to_stream = {
            s.source_mac: name
            for name, s in current.streams.items()
            if s.source_mac is not None
        }
        registered: list[dict[str, Any]] = []
        try:
            db: Database = app.state.db
            for r in db.list_esp_registry():
                registered.append(
                    {
                        "mac": r.mac,
                        "fw": r.fw,
                        "peer_ip": r.peer_ip,
                        "last_status": r.last_status,
                        "last_stream": r.last_stream,
                        "first_seen": r.first_seen,
                        "last_seen": r.last_seen,
                        "assigned_stream": mac_to_stream.get(r.mac),
                    }
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("esp registry read failed: {}", exc)
        return {
            "defaults": {
                "wifi_ssid": d.wifi_ssid,
                "wifi_pass_set": bool(d.wifi_pass),
                "ingest_host": d.ingest_host,
                "ingest_port": d.ingest_port,
                "ingest_token_set": bool(on_disk),
                "ingest_token_managed": True,
            },
            "cams": cams,
            "registered": registered,
            "firmware": {
                "ready": firmware_ready,
                "manifest_url": "/api/esp/firmware/manifest.json" if firmware_ready else None,
            },
        }

    @app.get("/api/esp")
    async def get_esp() -> dict[str, Any]:
        """Read-only ESP management state: defaults (redacted), known cams,
        and whether the flashable firmware bundle is available."""
        return _esp_summary(_reload_cfg())

    @app.get("/api/esp/registry")
    async def list_esp_registry() -> dict[str, Any]:
        """Every ESP32-CAM that has connected to cam-ingest, newest first,
        annotated with the stream it's bound to (if any)."""
        current = _reload_cfg()
        mac_to_stream = {
            s.source_mac: name
            for name, s in current.streams.items()
            if s.source_mac is not None
        }
        db: Database = app.state.db
        items = [
            {
                "mac": r.mac,
                "fw": r.fw,
                "peer_ip": r.peer_ip,
                "last_status": r.last_status,
                "last_stream": r.last_stream,
                "first_seen": r.first_seen,
                "last_seen": r.last_seen,
                "assigned_stream": mac_to_stream.get(r.mac),
            }
            for r in db.list_esp_registry()
        ]
        return {"registered": items, "ts": time.time()}

    @app.delete("/api/esp/registry/{mac}")
    async def delete_esp_registry(mac: str) -> dict[str, Any]:
        """Forget a cam from the registry. Does NOT touch any stream binding
        in streams.yaml — if the cam reconnects it'll re-register."""
        canon = "".join(c for c in mac.lower() if c in "0123456789abcdef")
        if len(canon) != 12:
            raise HTTPException(422, "mac must be 12 hex digits")
        db: Database = app.state.db
        removed = db.delete_esp_registration(canon)
        if not removed:
            raise HTTPException(404, f"mac {canon!r} not in registry")
        logger.info("esp registry: removed {}", canon)
        return {"ok": True, "mac": canon}

    @app.put("/api/esp")
    async def put_esp(body: dict[str, Any]) -> dict[str, Any]:
        """Update the ESP provisioning defaults.

        Empty / missing secret fields ("wifi_pass", "ingest_token") are
        treated as "leave unchanged" so an operator who only wants to
        rotate the SSID isn't forced to retype the password. Pass an
        explicit ``""`` (or set the corresponding ``clear_*`` flag) to
        delete a secret.
        """
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        existing = (raw.get("esp_defaults") or {}).copy()

        # Mirror the PUT body onto the existing defaults, preserving any
        # secret that the client chose not to send (UX, see docstring).
        merged = dict(existing)
        for k in ("wifi_ssid", "ingest_host"):
            if k in body:
                merged[k] = body[k] or ""
        if "ingest_port" in body and body["ingest_port"] is not None:
            merged["ingest_port"] = int(body["ingest_port"])
        if body.get("clear_wifi_pass"):
            merged["wifi_pass"] = ""
        elif body.get("wifi_pass"):
            merged["wifi_pass"] = body["wifi_pass"]
        # ``ingest_token`` is now persisted in the dedicated file, not
        # in YAML. We accept it here for backward compat with older
        # clients and write it through to the file, then strip it from
        # the merged YAML dict so the secret never lands in git.
        if body.get("ingest_token"):
            from ..ingest_token import write_token as _write_token
            _write_token(body["ingest_token"], ingest_token_path)
            logger.info("ingest token: overwritten via /api/esp PUT")
        merged.pop("ingest_token", None)

        try:
            validated = EspDefaults.model_validate(merged)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json())) from e

        # Persist the *validated* dump so defaults (ingest_port) and any
        # field normalisation (whitespace stripping) are reflected on disk.
        raw["esp_defaults"] = validated.model_dump()
        # Full re-validation: don't accept a config that another field
        # somehow rendered invalid (paranoia + symmetry with site PUT).
        Config.model_validate(raw)
        _atomic_yaml_write(config_path, raw)
        logger.info(
            "esp defaults updated: ssid={!r} host={!r}:{} wifi_pass_set={} token_set={}",
            validated.wifi_ssid,
            validated.ingest_host,
            validated.ingest_port,
            bool(validated.wifi_pass),
            bool(validated.ingest_token),
        )
        return {"ok": True, **_esp_summary(_reload_cfg())}

    @app.get("/api/esp/provisioning-script")
    async def esp_provisioning_script() -> dict[str, Any]:
        """Return the sequence of CLI commands to send to a freshly-flashed
        ESP32-CAM over Web Serial. Each command is one line terminated by
        ``\\n``. The browser writes them sequentially with a small delay so
        the firmware's serial CLI has time to ACK between commands.

        Secrets ARE returned by this endpoint (the dashboard needs them to
        write to the cam). It's intentionally a separate endpoint from
        ``GET /api/esp`` so the SSE / refresh path never accidentally
        leaks the password — the UI only fetches this just before
        provisioning, in response to a user click.
        """
        current = _reload_cfg()
        d = current.esp_defaults
        token = _read_token(ingest_token_path) or ""
        missing: list[str] = []
        if not d.wifi_ssid:
            missing.append("wifi_ssid")
        if not d.ingest_host:
            missing.append("ingest_host")
        if not token:
            # Should be near-impossible because ``create_app`` bootstraps
            # the file at startup, but stay defensive in case the file
            # was deleted under our feet.
            missing.append("ingest_token")
        if missing:
            raise HTTPException(
                422,
                {
                    "msg": "missing ESP defaults; configure them before provisioning",
                    "missing": missing,
                },
            )
        # NB: order matters. We push connectivity first, then identity-bearing
        # secrets, and reboot last so the cam re-reads NVS with everything set.
        commands = [
            f"set ssid {d.wifi_ssid}",
            f"set pass {d.wifi_pass}",
            f"set host {d.ingest_host}:{d.ingest_port}",
            f"set token {token}",
            "show",
            "reboot",
        ]
        return {"commands": commands}

    @app.post("/api/esp/rotate-token")
    async def rotate_ingest_token() -> dict[str, Any]:
        """Generate a brand-new ingest token, overwriting the on-disk
        file. After calling this the operator MUST:

        * Restart ``cam-ingest`` so it picks up the new value.
        * Re-provision every previously-flashed ESP32-CAM (they're
          baked with the old token in NVS and will be rejected by the
          ingest service until re-flashed via the provisioning script).

        Returns ``{"ok": True}`` and a stale flag listing the ESPs that
        will need re-provisioning, so the UI can warn the operator
        before they click 'confirm'."""
        _rotate_token(ingest_token_path)
        current = _reload_cfg()
        affected = sorted(
            name for name, s in current.streams.items() if s.source_mac
        )
        return {
            "ok": True,
            "affected_streams": affected,
            "next_steps": [
                "docker compose restart cam-ingest",
                "re-provision each ESP via 'Gestion des ESP' > 'Provisionner'",
            ],
        }

    @app.get("/api/esp/firmware/manifest.json")
    async def esp_firmware_manifest() -> JSONResponse:
        """`esp-web-tools <https://github.com/espressif/esp-web-tools>`_
        manifest. Tells the browser flasher which binary parts go at which
        flash offsets.

        We hand-roll the manifest (rather than pre-committing one) so the
        version string stays in sync with the firmware that's actually in
        ``firmware_dir`` — operators tend to forget about hand-edited JSON.
        """
        missing = [fname for fname, _ in _FW_PARTS if not (firmware_dir / fname).is_file()]
        if missing:
            raise HTTPException(
                503,
                {
                    "msg": "firmware not built yet; run firmware/esp32-cam/build.sh",
                    "missing": missing,
                    "expected_dir": str(firmware_dir),
                },
            )
        version_file = firmware_dir / "VERSION"
        version = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else "dev"
        manifest = {
            "name": "peuplc-cam",
            "version": version,
            "new_install_prompt_erase": True,
            "builds": [
                {
                    "chipFamily": "ESP32",
                    "parts": [
                        {"path": f"files/{fname}", "offset": offset}
                        for fname, offset in _FW_PARTS
                    ],
                }
            ],
        }
        return JSONResponse(manifest, headers={"Cache-Control": "no-store"})

    @app.get("/api/esp/firmware/files/{name}")
    async def esp_firmware_file(name: str) -> FileResponse:
        # Lock down to the small allow-list of files the manifest references;
        # never let a path traversal escape ``firmware_dir``.
        allowed = {fname for fname, _ in _FW_PARTS}
        if name not in allowed:
            raise HTTPException(404, f"unknown firmware file {name!r}")
        path = firmware_dir / name
        if not path.is_file():
            raise HTTPException(503, f"firmware artefact {name!r} not built")
        return FileResponse(
            path,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )

    # -- SSE feed ------------------------------------------------------------

    @app.get("/sse/feed")
    async def sse_feed(request: Request) -> EventSourceResponse:
        """Push status snapshots every ~1 s + new crossings as they happen.

        Message shape:
            {"type": "snapshot", "streams": [...], "ts": ...}
            {"type": "event",    "event":   {...}, "ts": ...}
        """
        db: Database = app.state.db

        async def _gen() -> AsyncIterator[dict[str, str]]:
            last_event_id = db.max_event_id()
            tick = 0
            while True:
                if await request.is_disconnected():
                    logger.debug("sse client disconnected")
                    break

                # Stream new crossings first so they feel immediate.
                new_events = db.events_since(last_event_id, limit=200)
                for eid, e in new_events:
                    last_event_id = eid
                    yield {
                        "event": "message",
                        "data": json.dumps(
                            {"type": "event", "event": _event_to_json(eid, e), "ts": time.time()}
                        ),
                    }

                # Snapshot every tick. Re-read config so site definitions
                # (new sites, capacity edits) propagate without a restart.
                statuses = {s.stream: s for s in db.list_statuses()}
                current = _reload_cfg()
                # Only push *enabled* streams, carrying the display label, so
                # the grid matches the active set exactly (and drops cards for
                # disabled/removed entrances). Mirrors GET /api/streams.
                stream_rows = []
                for name, scfg in current.streams.items():
                    if not scfg.enabled:
                        continue
                    s = statuses.get(name)
                    if s is None:
                        row = {
                            "stream": name,
                            "state": "unknown",
                            "last_frame_at": None,
                            "fps_recent": 0.0,
                            "a_to_b_total": 0,
                            "b_to_a_total": 0,
                            "active_tracks": 0,
                            "label_a": scfg.label_a,
                            "label_b": scfg.label_b,
                            "error_msg": None,
                        }
                    else:
                        row = _status_to_json(s)
                    row["label"] = scfg.label or name
                    stream_rows.append(row)
                sites = [
                    _compute_site(db, name, site, current.streams)
                    for name, site in current.sites.items()
                ]
                yield {
                    "event": "message",
                    "data": json.dumps(
                        {
                            "type": "snapshot",
                            "streams": stream_rows,
                            "sites": sites,
                            "ts": time.time(),
                        }
                    ),
                }
                tick += 1
                await asyncio.sleep(POLL_INTERVAL_S)

        return EventSourceResponse(_gen())

    # -- error handler -------------------------------------------------------

    @app.exception_handler(Exception)
    async def _on_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error: {}", exc)
        return JSONResponse({"error": type(exc).__name__, "msg": str(exc)}, status_code=500)

    return app
