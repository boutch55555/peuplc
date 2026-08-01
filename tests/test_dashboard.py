"""Tests for the FastAPI dashboard endpoints."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ppl_counter.dashboard import create_app
from ppl_counter.dashboard.app import _is_public_path
from ppl_counter.db import Database, EventRow, StatusRow


@pytest.fixture
def setup(tmp_path: Path) -> tuple[Path, Database]:
    cfg = tmp_path / "streams.yaml"
    db_file = tmp_path / "counts.db"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              entrance1:
                line: [0, 0, 100, 100]
                label_a: out
                label_b: in
              entrance2:
                line: [0, 0, 50, 50]
                label_a: a
                label_b: b
            """
        ),
        encoding="utf-8",
    )
    # Seed the DB so the API has something to return.
    db = Database(db_file)
    db.upsert_status(
        StatusRow(
            stream="entrance1",
            state="streaming",
            last_frame_at=1000.0,
            fps_recent=14.7,
            a_to_b_total=12,
            b_to_a_total=10,
            active_tracks=3,
            label_a="out",
            label_b="in",
        )
    )
    db.insert_events(
        [
            EventRow("entrance1", 100.0, 1, 1, "A", "B", "out->in"),
            EventRow("entrance1", 101.0, 2, 2, "B", "A", "in->out"),
        ]
    )
    db.close()
    return cfg, db_file


def _client(cfg: Path) -> TestClient:
    return TestClient(create_app(config_path=cfg))


def test_health(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/api/health")
        assert r.status_code == 200
        assert r.json()["ok"] is True


def test_root_serves_public_html(setup: tuple[Path, Path]) -> None:
    """The root is now the public counter page (no admin chrome)."""
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/")
        assert r.status_code == 200
        assert "text/html" in r.headers["content-type"]
        assert "HAQC" in r.text
        # Must NOT leak admin UI hooks on the public landing page.
        assert "calibrateBtn" not in r.text
        assert "Gestion des ESP" not in r.text


def test_admin_serves_full_dashboard(setup: tuple[Path, Path]) -> None:
    """In dev mode (no password) /admin is reachable without auth and
    serves the existing operator dashboard HTML."""
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/admin")
        assert r.status_code == 200
        assert "<title>peuplc" in r.text
        assert "calibrateBtn" in r.text  # cam tile template present


def test_streams_merges_config_and_db(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/api/streams")
        assert r.status_code == 200
        payload = r.json()
        streams = {s["stream"]: s for s in payload["streams"]}
        assert set(streams) == {"entrance1", "entrance2"}
        # entrance1 has DB state.
        assert streams["entrance1"]["state"] == "streaming"
        assert streams["entrance1"]["a_to_b_total"] == 12
        assert streams["entrance1"]["label_a"] == "out"
        # entrance2 has no DB row -> placeholder with labels from config.
        assert streams["entrance2"]["state"] == "unknown"
        assert streams["entrance2"]["label_a"] == "a"


def test_events_list(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/api/events?stream=entrance1")
        assert r.status_code == 200
        data = r.json()
        assert len(data["events"]) == 2
        # Newest first.
        assert data["events"][0]["ts_unix"] == 101.0


def test_events_limit_rejected(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        assert c.get("/api/events?limit=0").status_code == 400
        assert c.get("/api/events?limit=99999").status_code == 400


def test_sse_endpoint_registered(setup: tuple[Path, Path]) -> None:
    """The SSE endpoint is wired up.

    We don't fully exercise the long-running generator here because closing a
    streaming response from a sync TestClient is fragile across versions —
    the e2e Docker test confirms the actual streaming works.
    """
    cfg, _ = setup
    app = create_app(config_path=cfg)
    routes = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/sse/feed" in routes


def test_get_stream_config(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/api/streams/entrance1/config")
        assert r.status_code == 200
        d = r.json()
        assert d["label_a"] == "out"
        assert d["line"] == [0, 0, 100, 100]

        # Unknown stream is a 404, not 500.
        r2 = c.get("/api/streams/does_not_exist/config")
        assert r2.status_code == 404


def test_put_stream_config_persists(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        # Pull the current config so we round-trip every field.
        body = c.get("/api/streams/entrance1/config").json()
        body["line"] = [10, 20, 200, 300]
        body["label_a"] = "out2"
        body["margin_px"] = 42.0
        r = c.put("/api/streams/entrance1/config", json=body)
        assert r.status_code == 200, r.text

        # The YAML on disk must reflect the new values.
        import yaml as _yaml

        on_disk = _yaml.safe_load(cfg.read_text())
        e1 = on_disk["streams"]["entrance1"]
        assert e1["line"] == [10, 20, 200, 300]
        assert e1["label_a"] == "out2"
        assert e1["margin_px"] == 42.0

        # The unrelated entrance2 entry must be untouched.
        assert on_disk["streams"]["entrance2"]["line"] == [0, 0, 50, 50]


def test_put_stream_config_rejects_invalid_line(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        body = c.get("/api/streams/entrance1/config").json()
        body["line"] = [1, 2, 3]  # only 3 coords
        r = c.put("/api/streams/entrance1/config", json=body)
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# Sites
# ---------------------------------------------------------------------------
@pytest.fixture
def sites_setup(tmp_path: Path) -> tuple[Path, Path]:
    """Config with two sites (one capped, one uncapped) covering 3 streams."""
    cfg = tmp_path / "streams.yaml"
    db_file = tmp_path / "counts.db"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              eA:
                line: [0, 0, 100, 0]
                inside_label: b
              eB:
                line: [0, 0, 100, 0]
                inside_label: a
              eC:
                line: [0, 0, 100, 0]
                inside_label: b
            sites:
              main:
                label: "Main hall"
                capacity: 100
                streams: [eA, eB]
              uncapped:
                capacity: 0
                streams: [eC]
            """
        ),
        encoding="utf-8",
    )
    db = Database(db_file)
    db.insert_events(
        [
            # eA inside=b: +1 if to_side=B, -1 if from_side=B
            EventRow("eA", 1.0, 1, 1, "A", "B", "in"),   # +1
            EventRow("eA", 2.0, 2, 2, "A", "B", "in"),   # +1
            EventRow("eA", 3.0, 3, 3, "B", "A", "out"),  # -1
            # eB inside=a: +1 if to_side=A
            EventRow("eB", 4.0, 4, 1, "B", "A", "in"),   # +1
            # eC inside=b
            EventRow("eC", 5.0, 5, 1, "A", "B", "in"),   # +1
            EventRow("eC", 6.0, 6, 2, "A", "B", "in"),   # +1
        ]
    )
    db.close()
    return cfg, db_file


def test_sites_endpoint_aggregates_net_flow(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        r = c.get("/api/sites")
        assert r.status_code == 200
        sites = {s["name"]: s for s in r.json()["sites"]}

        # main: eA contributes +1 (2 in, 1 out), eB +1 -> occupancy 2.
        assert sites["main"]["occupancy"] == 2
        assert sites["main"]["capacity"] == 100
        assert sites["main"]["rate"] == pytest.approx(0.02)
        assert sites["main"]["label"] == "Main hall"

        # uncapped: eC contributes +2.
        assert sites["uncapped"]["occupancy"] == 2
        assert sites["uncapped"]["capacity"] == 0
        assert sites["uncapped"]["rate"] is None


def test_sites_clamps_negative_to_zero(tmp_path: Path) -> None:
    """If the worker started after some people had entered, occupancy can
    go negative on the wire; the API exposes both the raw signed net_flow
    and a clamped ``occupancy`` for display.
    """
    cfg = tmp_path / "streams.yaml"
    db_file = tmp_path / "counts.db"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              eA:
                line: [0, 0, 100, 0]
                inside_label: a
            sites:
              hall:
                capacity: 10
                streams: [eA]
            """
        ),
        encoding="utf-8",
    )
    db = Database(db_file)
    db.insert_events(
        [
            # Only exits from "inside=a" -> from_side=A counts as -1.
            EventRow("eA", 1.0, 1, 1, "A", "B", "out"),
            EventRow("eA", 2.0, 2, 2, "A", "B", "out"),
        ]
    )
    db.close()
    with _client(cfg) as c:
        site = c.get("/api/sites").json()["sites"][0]
        assert site["occupancy"] == 0
        assert site["net_flow"] == -2
        assert site["rate"] == 0.0


def test_sites_respects_open_at_unix(tmp_path: Path) -> None:
    cfg = tmp_path / "streams.yaml"
    db_file = tmp_path / "counts.db"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              eA:
                line: [0, 0, 100, 0]
                inside_label: b
            sites:
              hall:
                capacity: 100
                streams: [eA]
                open_at_unix: 500.0
            """
        ),
        encoding="utf-8",
    )
    db = Database(db_file)
    db.insert_events(
        [
            EventRow("eA", 100.0, 1, 1, "A", "B", "in"),  # before cutoff
            EventRow("eA", 600.0, 2, 2, "A", "B", "in"),  # after cutoff
            EventRow("eA", 700.0, 3, 3, "A", "B", "in"),  # after cutoff
        ]
    )
    db.close()
    with _client(cfg) as c:
        site = c.get("/api/sites").json()["sites"][0]
        assert site["occupancy"] == 2


def test_sites_endpoint_empty_when_no_sites(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _client(cfg) as c:
        r = c.get("/api/sites")
        assert r.status_code == 200
        assert r.json()["sites"] == []


# ---------------------------------------------------------------------------
# Site CRUD (create / update / delete / reset)
# ---------------------------------------------------------------------------
def test_streams_catalog_lists_all_streams(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        r = c.get("/api/config/streams")
        assert r.status_code == 200
        data = r.json()["streams"]
        assert set(data) == {"eA", "eB", "eC"}
        assert data["eA"]["inside_label"] == "b"
        assert data["eB"]["inside_label"] == "a"


def test_create_site(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        body = {"capacity": 50, "streams": ["eC"], "label": "VIP", "open_at_unix": 0}
        r = c.put("/api/sites/vip/config", json=body)
        # eC is already in "uncapped" — same stream can't be in two sites.
        assert r.status_code == 422, r.text


def test_create_site_with_unused_stream(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        # First free eC by removing the uncapped site.
        assert c.delete("/api/sites/uncapped").status_code == 200
        body = {"capacity": 50, "streams": ["eC"], "label": "VIP", "open_at_unix": 0}
        r = c.put("/api/sites/vip/config", json=body)
        assert r.status_code == 200, r.text
        r2 = c.get("/api/sites/vip/config")
        assert r2.status_code == 200
        assert r2.json()["capacity"] == 50


def test_create_site_rejects_bad_key(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        r = c.put("/api/sites/Bad Name!/config",
                  json={"capacity": 0, "streams": [], "open_at_unix": 0})
        assert r.status_code == 422


def test_create_site_rejects_stream_without_inside_label(tmp_path: Path) -> None:
    cfg = tmp_path / "s.yaml"
    db_file = tmp_path / "x.db"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              e1:
                line: [0, 0, 1, 1]
            """
        ),
        encoding="utf-8",
    )
    with _client(cfg) as c:
        r = c.put("/api/sites/main/config",
                  json={"capacity": 10, "streams": ["e1"], "open_at_unix": 0})
        assert r.status_code == 422
        # Error message should mention inside_label.
        assert "inside_label" in r.text


def test_update_existing_site(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        body = {"capacity": 200, "streams": ["eA", "eB"], "label": "Main hall v2",
                "open_at_unix": 0}
        r = c.put("/api/sites/main/config", json=body)
        assert r.status_code == 200, r.text
        # New capacity flows through to /api/sites occupancy view.
        sites = {s["name"]: s for s in c.get("/api/sites").json()["sites"]}
        assert sites["main"]["capacity"] == 200
        assert sites["main"]["label"] == "Main hall v2"


def test_delete_site(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        r = c.delete("/api/sites/main")
        assert r.status_code == 200
        assert c.get("/api/sites/main/config").status_code == 404
        # The other site is untouched.
        sites = {s["name"]: s for s in c.get("/api/sites").json()["sites"]}
        assert set(sites) == {"uncapped"}


def test_delete_unknown_site_is_404(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        assert c.delete("/api/sites/nope").status_code == 404


def test_reset_site_bumps_open_at(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        # All events in the fixture have ts_unix <= 6, so after reset
        # occupancy must drop to 0.
        before = c.get("/api/sites").json()
        main_before = next(s for s in before["sites"] if s["name"] == "main")
        assert main_before["occupancy"] > 0

        r = c.post("/api/sites/main/reset")
        assert r.status_code == 200
        new_open = r.json()["open_at_unix"]
        assert new_open > 1000  # definitely "now-ish"

        after = c.get("/api/sites").json()
        main_after = next(s for s in after["sites"] if s["name"] == "main")
        assert main_after["occupancy"] == 0


def test_reset_unknown_site_is_404(sites_setup: tuple[Path, Path]) -> None:
    cfg, _ = sites_setup
    with _client(cfg) as c:
        assert c.post("/api/sites/nope/reset").status_code == 404


def test_snapshot_endpoint_returns_jpeg_or_placeholder(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    with TestClient(app) as c:
        # No file yet: returns the tiny placeholder JPEG.
        r = c.get("/api/streams/entrance1/snapshot.jpg")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert len(r.content) > 50  # a real JPEG

        # With a file present: returns its bytes.
        path = snaps / "entrance1.jpg"
        path.write_bytes(b"\xff\xd8FAKE" + b"\x00" * 100)
        r2 = c.get("/api/streams/entrance1/snapshot.jpg")
        assert r2.status_code == 200
        assert r2.content.startswith(b"\xff\xd8FAKE")


# ---------------------------------------------------------------------------
# Detection diagnostics endpoints
# ---------------------------------------------------------------------------


def test_diag_jpg_endpoint_returns_placeholder_and_touches_heartbeat(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    """First GET on /diag.jpg: no worker artefact yet, we serve the
    placeholder JPEG AND create the per-stream heartbeat file. The worker
    side polls that file's mtime to decide whether to render diag frames."""
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    heartbeat = snaps / "entrance1.diag.heartbeat"
    assert not heartbeat.exists()

    with TestClient(app) as c:
        r = c.get("/api/streams/entrance1/diag.jpg")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert len(r.content) > 50
        # Side effect: heartbeat file now exists.
        assert heartbeat.exists()


def test_diag_jpg_endpoint_serves_worker_file_when_present(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    diag = snaps / "entrance1.diag.jpg"
    diag.write_bytes(b"\xff\xd8DIAGFAKE" + b"\x00" * 32)
    with TestClient(app) as c:
        r = c.get("/api/streams/entrance1/diag.jpg")
        assert r.status_code == 200
        assert r.content.startswith(b"\xff\xd8DIAGFAKE")
        # Cache-Control: no-store so the modal always sees a fresh frame.
        assert "no-store" in r.headers.get("cache-control", "")


def test_diag_jpg_unknown_stream_returns_404(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    with TestClient(app) as c:
        r = c.get("/api/streams/does-not-exist/diag.jpg")
        assert r.status_code == 404


def test_diag_json_endpoint_signals_unavailable_when_no_file(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    """The modal renders an explicit 'waiting on worker' state when the
    worker hasn't produced its first diag frame yet."""
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    with TestClient(app) as c:
        r = c.get("/api/streams/entrance1/diag.json")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is False
        assert body["stream"] == "entrance1"
        assert (snaps / "entrance1.diag.heartbeat").exists()


def test_diag_json_endpoint_serves_worker_payload(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    (snaps / "entrance1.diag.json").write_text(
        '{"method":"motion","blobs_total":3,"ambiguous":1,'
        '"fps":12.5,"frame_w":640,"frame_h":480,"blobs":[]}',
        encoding="utf-8",
    )
    with TestClient(app) as c:
        r = c.get("/api/streams/entrance1/diag.json")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is True
        assert body["method"] == "motion"
        assert body["blobs_total"] == 3
        assert body["ambiguous"] == 1


def test_diag_json_endpoint_degrades_gracefully_on_malformed_payload(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    (snaps / "entrance1.diag.json").write_text("{ not valid json", encoding="utf-8")
    with TestClient(app) as c:
        r = c.get("/api/streams/entrance1/diag.json")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is False
        assert "read error" in body["reason"]


def test_diag_heartbeat_mtime_refreshes_on_each_request(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    """The worker uses mtime, not just existence, to decide diag-on/off.
    Each poll should bump the mtime forward."""
    import os
    import time as _time

    cfg, _ = setup
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    app = create_app(config_path=cfg, snapshots_dir=snaps)
    heartbeat = snaps / "entrance1.diag.heartbeat"

    with TestClient(app) as c:
        c.get("/api/streams/entrance1/diag.json")
        t0 = heartbeat.stat().st_mtime
        # Backdate the file by 10 seconds to simulate a stale heartbeat.
        os.utime(heartbeat, (t0 - 10, t0 - 10))
        assert heartbeat.stat().st_mtime < t0
        _time.sleep(0.01)
        c.get("/api/streams/entrance1/diag.json")
        assert heartbeat.stat().st_mtime > t0 - 10


# ---------------------------------------------------------------------------
# ESP32-CAM management API
# ---------------------------------------------------------------------------
def _make_esp_app(
    tmp_path: Path,
    *,
    with_firmware: bool = False,
    seed_token_in_yaml: str | None = None,
):
    """Helper to build a dashboard app with optional firmware artefacts.

    ``seed_token_in_yaml`` lets a test exercise the one-shot migration
    path where an older deployment had ``esp_defaults.ingest_token`` set
    in YAML; the dashboard should move it into the on-disk file and
    blank the YAML field.
    """
    cfg = tmp_path / "streams.yaml"
    db_file = tmp_path / "counts.db"
    esp_block = ""
    if seed_token_in_yaml is not None:
        esp_block = f"\nesp_defaults:\n  ingest_token: {seed_token_in_yaml}\n"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              entrance1:
                line: [0, 0, 100, 100]
                source_mac: "aabbccddeeff"
              entrance2:
                line: [0, 0, 50, 50]
            """
        )
        + esp_block,
        encoding="utf-8",
    )
    Database(db_file).close()
    fw = tmp_path / "firmware"
    fw.mkdir(exist_ok=True)
    if with_firmware:
        for name in ("bootloader.bin", "partitions.bin", "boot_app0.bin", "firmware.bin"):
            (fw / name).write_bytes(b"\x00" * 256)
        (fw / "VERSION").write_text("0.1.0-test")
    token_path = tmp_path / "ingest_token"
    app = create_app(
        config_path=cfg, firmware_dir=fw, ingest_token_path=token_path,
    )
    return app, cfg, fw, token_path


def test_get_esp_returns_redacted_defaults_and_known_cams(tmp_path: Path) -> None:
    app, _cfg, _fw, token_path = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        r = c.get("/api/esp")
        assert r.status_code == 200
        data = r.json()
        # Defaults exist but are all empty / falsy on a fresh config.
        d = data["defaults"]
        assert d["wifi_ssid"] == ""
        assert d["wifi_pass_set"] is False
        # Token IS auto-generated by ``create_app`` startup so the UI
        # reflects "configured" without any operator action.
        assert d["ingest_token_set"] is True
        assert d["ingest_token_managed"] is True
        assert "wifi_pass" not in d, "secret leaked"
        assert "ingest_token" not in d, "secret leaked"
        # Token actually landed on disk, never inside the YAML.
        assert token_path.read_text(encoding="utf-8").strip()
        import yaml as _yaml
        raw = _yaml.safe_load(_cfg.read_text(encoding="utf-8")) or {}
        assert not (raw.get("esp_defaults") or {}).get("ingest_token", "")
        # Known cams = streams that have source_mac.
        macs = {cam["mac"]: cam["stream"] for cam in data["cams"]}
        assert macs == {"aabbccddeeff": "entrance1"}
        # No firmware staged in this app instance.
        assert data["firmware"]["ready"] is False


def test_first_boot_auto_generates_ingest_token(tmp_path: Path) -> None:
    """Hitting ``create_app`` with no token file produces a fresh one."""
    _app, _cfg, _fw, token_path = _make_esp_app(tmp_path)
    assert token_path.is_file()
    body = token_path.read_text(encoding="utf-8").strip()
    # ``secrets.token_urlsafe(32)`` -> ~43 chars, never empty, url-safe.
    assert len(body) >= 32
    assert " " not in body and "\n" not in body
    # Sanity: the same file ends up readable + perms tightened.
    assert oct(token_path.stat().st_mode)[-3:] == "600"
    # Restarting the dashboard with the SAME token_path must NOT change the value.
    _app2, _, _, token_path2 = _make_esp_app(tmp_path)
    assert token_path2.read_text(encoding="utf-8").strip() == body


def test_legacy_yaml_token_migrates_to_file(tmp_path: Path) -> None:
    """If an older deploy had ``esp_defaults.ingest_token`` in YAML, the
    dashboard moves it into the file and clears the YAML field so the
    secret stops shadowing in git diffs."""
    _app, cfg, _fw, token_path = _make_esp_app(
        tmp_path, seed_token_in_yaml="legacy-token-from-yaml",
    )
    assert token_path.read_text(encoding="utf-8").strip() == "legacy-token-from-yaml"
    import yaml as _yaml
    raw = _yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
    assert (raw.get("esp_defaults") or {}).get("ingest_token", "") == ""


def test_rotate_token_replaces_file(tmp_path: Path) -> None:
    app, _cfg, _fw, token_path = _make_esp_app(tmp_path)
    original = token_path.read_text(encoding="utf-8").strip()
    with TestClient(app) as c:
        r = c.post("/api/esp/rotate-token")
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        # Affected streams = those with a source_mac (just entrance1 here).
        assert data["affected_streams"] == ["entrance1"]
    new = token_path.read_text(encoding="utf-8").strip()
    assert new and new != original


def test_put_esp_persists_and_redacts(tmp_path: Path) -> None:
    app, cfg, _, token_path = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        r = c.put(
            "/api/esp",
            json={
                "wifi_ssid": "peuplc-net",
                "wifi_pass": "sekret-pw",
                "ingest_host": "peuplc.local",
                "ingest_port": 9001,
                # Legacy clients can still push an explicit token; the
                # dashboard accepts it but writes through to the file.
                "ingest_token": "client-supplied-tok",
            },
        )
        assert r.status_code == 200, r.text
        d = r.json()["defaults"]
        assert d["wifi_ssid"] == "peuplc-net"
        assert d["ingest_host"] == "peuplc.local"
        assert d["wifi_pass_set"] is True
        assert d["ingest_token_set"] is True

        # WiFi password lands in YAML (still YAML-managed); ingest_token
        # gets routed through to the dedicated file.
        import yaml as _yaml
        raw = _yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert raw["esp_defaults"]["wifi_pass"] == "sekret-pw"
        assert raw["esp_defaults"].get("ingest_token", "") == ""
        assert token_path.read_text(encoding="utf-8").strip() == "client-supplied-tok"


def test_put_esp_keeps_secret_when_omitted(tmp_path: Path) -> None:
    """A second PUT without ``wifi_pass`` mustn't clear the existing one."""
    app, cfg, _, _ = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        c.put("/api/esp", json={"wifi_ssid": "x", "wifi_pass": "first-pw"})
        # Update only the SSID. The password must remain.
        c.put("/api/esp", json={"wifi_ssid": "y"})
        import yaml as _yaml
        raw = _yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert raw["esp_defaults"]["wifi_ssid"] == "y"
        assert raw["esp_defaults"]["wifi_pass"] == "first-pw"


def test_put_esp_clear_flag_wipes_secret(tmp_path: Path) -> None:
    app, cfg, _, _ = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        c.put("/api/esp", json={"wifi_pass": "to-be-cleared"})
        c.put("/api/esp", json={"clear_wifi_pass": True})
        import yaml as _yaml
        raw = _yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert raw["esp_defaults"]["wifi_pass"] == ""


def test_put_esp_rejects_invalid_port(tmp_path: Path) -> None:
    app, _cfg, _, _ = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        r = c.put("/api/esp", json={"ingest_port": 0})
        assert r.status_code == 422


def test_provisioning_script_requires_complete_config(tmp_path: Path) -> None:
    app, _cfg, _, _ = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        r = c.get("/api/esp/provisioning-script")
        assert r.status_code == 422
        # Token IS set (auto-gen); ssid/host still missing on a fresh config.
        missing = r.json()["detail"]["missing"]
        assert set(missing) >= {"wifi_ssid", "ingest_host"}
        assert "ingest_token" not in missing


def test_provisioning_script_returns_commands_when_configured(tmp_path: Path) -> None:
    app, _cfg, _, token_path = _make_esp_app(tmp_path)
    with TestClient(app) as c:
        c.put(
            "/api/esp",
            json={
                "wifi_ssid": "peuplc",
                "wifi_pass": "p",
                "ingest_host": "peuplc.local",
                "ingest_port": 9001,
            },
        )
        r = c.get("/api/esp/provisioning-script")
        assert r.status_code == 200
        commands = r.json()["commands"]
        # CLI grammar matches what the firmware accepts in main.cpp.
        assert "set ssid peuplc" in commands
        assert "set pass p" in commands
        assert "set host peuplc.local:9001" in commands
        # The token line uses the auto-generated value on disk.
        expected_token = token_path.read_text(encoding="utf-8").strip()
        assert f"set token {expected_token}" in commands
        # Reboot is last so the cam re-reads NVS with everything set.
        assert commands[-1] == "reboot"


def test_firmware_manifest_missing_returns_503(tmp_path: Path) -> None:
    app, _cfg, _, _ = _make_esp_app(tmp_path, with_firmware=False)
    with TestClient(app) as c:
        r = c.get("/api/esp/firmware/manifest.json")
        assert r.status_code == 503
        body = r.json()["detail"]
        assert "bootloader.bin" in body["missing"]


def test_firmware_manifest_when_built(tmp_path: Path) -> None:
    app, _cfg, _, _ = _make_esp_app(tmp_path, with_firmware=True)
    with TestClient(app) as c:
        r = c.get("/api/esp/firmware/manifest.json")
        assert r.status_code == 200
        m = r.json()
        assert m["name"] == "peuplc-cam"
        assert m["version"] == "0.1.0-test"
        # Standard ESP32 layout: 4 parts at the canonical offsets.
        parts = {p["path"]: p["offset"] for p in m["builds"][0]["parts"]}
        assert parts == {
            "files/bootloader.bin": 0x1000,
            "files/partitions.bin": 0x8000,
            "files/boot_app0.bin": 0xE000,
            "files/firmware.bin": 0x10000,
        }


def test_firmware_file_serves_bytes_and_blocks_traversal(tmp_path: Path) -> None:
    app, _cfg, fw, _ = _make_esp_app(tmp_path, with_firmware=True)
    # Plant a "secret" file outside the allow-list to ensure we can't fetch it.
    (fw / "secret.bin").write_bytes(b"do-not-leak")
    with TestClient(app) as c:
        r = c.get("/api/esp/firmware/files/firmware.bin")
        assert r.status_code == 200
        assert len(r.content) == 256
        # Allow-list rejects files that aren't part of the manifest.
        r2 = c.get("/api/esp/firmware/files/secret.bin")
        assert r2.status_code == 404
        # Path traversal via URL-encoded slashes is also blocked.
        r3 = c.get("/api/esp/firmware/files/..%2Fsecret.bin")
        # FastAPI / Starlette already returns 404 for path-mismatch routes here;
        # what matters is the bytes never come through.
        assert r3.status_code in (404, 422)
        assert b"do-not-leak" not in r3.content


def test_esp_summary_lists_known_cams_sorted(tmp_path: Path) -> None:
    """Two cams configured → both appear, sorted by stream name."""
    cfg = tmp_path / "streams.yaml"
    db_file = tmp_path / "counts.db"
    cfg.write_text(
        textwrap.dedent(
            f"""
            db_path: {db_file}
            streams:
              entrance2:
                enabled: false
                line: [0, 0, 1, 1]
                source_mac: "112233445566"
              entrance1:
                line: [0, 0, 1, 1]
                source_mac: "aabbccddeeff"
            """
        ),
        encoding="utf-8",
    )
    Database(db_file).close()
    app = create_app(config_path=cfg, firmware_dir=tmp_path / "no-firmware")
    with TestClient(app) as c:
        r = c.get("/api/esp")
        cams = r.json()["cams"]
        assert [cam["stream"] for cam in cams] == ["entrance1", "entrance2"]
        # The disabled-stream cam carries the flag so the UI can pill it.
        e2 = next(cam for cam in cams if cam["stream"] == "entrance2")
        assert e2["enabled"] is False


###############################################################################
# /admin authentication gate
#
# The dashboard sits behind a reverse proxy on the public internet
# (people.haqc.ca). Anything operator-facing must live under /admin/*
# with a password; the root and a strict allowlist of public APIs stay
# open so the venue can put up a counter display without auth.
###############################################################################


def _admin_client(cfg: Path, *, password: str = "hunter2") -> TestClient:
    """A TestClient whose app has admin auth enabled."""
    return TestClient(create_app(config_path=cfg, admin_password=password))


def test_is_public_path_allowlist() -> None:
    """The allowlist is the single source of truth — pin its contents."""
    for ok in ("/", "/api/health", "/api/sites", "/static/app.js",
               "/static/public.css", "/admin/login", "/favicon.ico"):
        assert _is_public_path(ok), ok
    for blocked in ("/admin", "/admin/", "/api/streams", "/api/esp",
                    "/sse/feed", "/api/sites/foo/config",
                    "/api/streams/cam1/snapshot.jpg"):
        assert not _is_public_path(blocked), blocked


def test_public_root_open_without_session(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _admin_client(cfg) as c:
        r = c.get("/")
        assert r.status_code == 200
        assert "HAQC" in r.text


def test_public_api_sites_open_without_session(setup: tuple[Path, Path]) -> None:
    """The public counter page needs /api/sites to work anonymously."""
    cfg, _ = setup
    with _admin_client(cfg) as c:
        r = c.get("/api/sites")
        assert r.status_code == 200
        assert "sites" in r.json()


def test_admin_requires_login_redirect(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _admin_client(cfg) as c:
        r = c.get("/admin", follow_redirects=False)
        assert r.status_code == 303
        # Preserves the original path so post-login lands on /admin.
        loc = r.headers["location"]
        assert loc.startswith("/admin/login")
        assert "next=" in loc


def test_admin_api_returns_401_without_session(setup: tuple[Path, Path]) -> None:
    """API/SSE callers get a JSON 401, not an HTML redirect — the
    dashboard JS uses this to bounce back to the login page."""
    cfg, _ = setup
    with _admin_client(cfg) as c:
        r = c.get("/api/streams")
        assert r.status_code == 401
        assert r.json()["detail"]
        # SSE same treatment.
        r = c.get("/sse/feed")
        assert r.status_code == 401


def test_admin_login_wrong_password(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _admin_client(cfg, password="correct-horse") as c:
        r = c.post(
            "/admin/login",
            data={"password": "wrong"},
            follow_redirects=False,
        )
        assert r.status_code == 401
        assert "Mot de passe incorrect" in r.text


def test_admin_login_flow_grants_session(setup: tuple[Path, Path]) -> None:
    """Successful POST sets a session cookie; subsequent /admin and
    /api/streams calls go through."""
    cfg, _ = setup
    with _admin_client(cfg, password="hunter2") as c:
        r = c.post(
            "/admin/login",
            data={"password": "hunter2"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert r.headers["location"] == "/admin"

        r = c.get("/admin")
        assert r.status_code == 200
        assert "<title>peuplc" in r.text

        r = c.get("/api/streams")
        assert r.status_code == 200
        assert "streams" in r.json()


def test_admin_logout_clears_session(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _admin_client(cfg, password="hunter2") as c:
        c.post("/admin/login", data={"password": "hunter2"})
        assert c.get("/api/streams").status_code == 200

        r = c.get("/admin/logout", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/"

        # Session is gone -> admin is locked again.
        assert c.get("/api/streams").status_code == 401


def test_login_page_redirects_to_next(setup: tuple[Path, Path]) -> None:
    """Logging in after being redirected to /admin/login?next=/admin/foo
    should land the operator on the original page they wanted."""
    cfg, _ = setup
    with _admin_client(cfg, password="hunter2") as c:
        r = c.post(
            "/admin/login?next=/admin/somewhere",
            data={"password": "hunter2"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert r.headers["location"] == "/admin/somewhere"


@pytest.mark.parametrize(
    "target",
    ["https://example.org/steal", "//example.org/steal", "/public"],
)
def test_login_rejects_external_next(
    setup: tuple[Path, Path], target: str
) -> None:
    """A crafted login URL cannot redirect an operator off-site."""
    cfg, _ = setup
    with _admin_client(cfg, password="hunter2") as c:
        r = c.post(
            "/admin/login",
            params={"next": target},
            data={"password": "hunter2"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert r.headers["location"] == "/admin"


def test_login_escapes_next_in_form_action(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with _admin_client(cfg) as c:
        r = c.get('/admin/login?next=/admin/foo%22%20data-injected=%22yes')
        assert r.status_code == 200
        assert 'data-injected="yes"' not in r.text
        assert "&quot;" in r.text


def test_dev_mode_no_password_skips_auth(setup: tuple[Path, Path]) -> None:
    """When PEUPLC_ADMIN_PASSWORD is unset the dashboard runs open
    (with a loud log warning). /admin is reachable directly."""
    cfg, _ = setup
    with _client(cfg) as c:  # no admin_password
        assert c.get("/admin").status_code == 200
        assert c.get("/api/streams").status_code == 200


def test_static_assets_open_for_login_page(setup: tuple[Path, Path]) -> None:
    """The login page links /static/public.css — it must load without
    a session, otherwise we'd get an unstyled login form."""
    cfg, _ = setup
    with _admin_client(cfg) as c:
        r = c.get("/static/public.css")
        assert r.status_code == 200
        assert "public-card" in r.text
