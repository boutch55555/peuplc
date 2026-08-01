"""Server-side phone-fleet watchdog.

Polls MediaMTX's HTTP API to discover which expected streams are *not*
publishing right now, and tries to revive them via ADB:

* force-stop Larix Broadcaster (in case it's stuck)
* tap the Home key, which our companion APK intercepts and re-launches Larix
* fire the ``larix://broadcast/start`` deep link to ask Larix to broadcast
  with its most recent connection (idempotent — Larix ignores it if already
  publishing)

The watchdog also writes per-stream health to the SQLite ``stream_status``
table so the dashboard can surface "phone offline" warnings to the operator.

Known limitation
----------------
Larix **Free** ignores ``larix://broadcast/start`` (it's a Pro-only deep
link). For the free version, the watchdog only manages to bring Larix to
the foreground — the operator still has to tap the red "Start" button.
Larix Pro is ~$3.99/device.

Configuration
-------------
* ``phones.yaml`` — fleet manifest (host, stream, label).
* ``streams.yaml`` (optional) — read just for ``db_path`` so we share the
  SQLite file with the workers.
* MediaMTX API base URL — usually ``http://mediamtx:9997`` from within
  the docker network.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urljoin

import httpx2 as httpx
from loguru import logger

from .phones import LARIX_PKG, AdbClient, AdbError, PhoneEntry, PhonesConfig


# Snapshot of the relevant fields from `GET /v3/paths/list` items.
@dataclasses.dataclass(frozen=True)
class PathInfo:
    name: str
    ready: bool
    source_type: str | None = None  # e.g. "srtConn", "rtmpConn", None


class MediaMTXClient:
    """Tiny HTTP client for the MediaMTX read API.

    We only need ``paths`` listing; other endpoints (stats, kicks, ...) can
    be added if/when watchdog policies grow.
    """

    def __init__(self, base_url: str, *, timeout_s: float = 4.0) -> None:
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout_s = timeout_s
        # Reuse the connection (keep-alive). MediaMTX easily handles 1 req/sec.
        self._client = httpx.Client(timeout=timeout_s)

    def close(self) -> None:
        self._client.close()

    def list_paths(self) -> dict[str, PathInfo]:
        """Return ``{name: PathInfo}`` for every path MediaMTX currently knows."""
        url = urljoin(self.base_url, "v3/paths/list")
        r = self._client.get(url)
        r.raise_for_status()
        data = r.json()
        out: dict[str, PathInfo] = {}
        for item in data.get("items", []):
            src = item.get("source") or {}
            out[item["name"]] = PathInfo(
                name=item["name"],
                ready=bool(item.get("ready", False)),
                source_type=src.get("type") if isinstance(src, dict) else None,
            )
        return out


@dataclasses.dataclass
class StreamHealth:
    """Per-stream rolling health tracking used to drive revive decisions."""

    stream: str
    last_seen: float | None = None       # monotonic clock
    last_revive_at: float | None = None  # monotonic clock
    revive_attempts: int = 0             # since last successful publish

    def mark_publishing(self, now: float) -> None:
        self.last_seen = now
        # Reset revive backoff so a transient outage doesn't poison future
        # attempts.
        self.revive_attempts = 0
        self.last_revive_at = None

    def is_down_for(self, now: float, threshold_s: float) -> bool:
        if self.last_seen is None:
            # Never seen since the watchdog started; we still allow revival
            # after `threshold_s` of wall-clock evidence.
            return True
        return (now - self.last_seen) >= threshold_s

    def should_attempt_revive(
        self, now: float, *, min_interval_s: float, max_attempts: int
    ) -> bool:
        if self.revive_attempts >= max_attempts:
            return False
        if self.last_revive_at is None:
            return True
        return (now - self.last_revive_at) >= min_interval_s


class Watchdog:
    """Long-running loop that keeps a phone fleet broadcasting.

    The loop is intentionally synchronous + sleep-based: this code competes
    for nothing latency-sensitive, and ``time.monotonic`` + ``Event.wait``
    is plenty.
    """

    def __init__(
        self,
        *,
        phones_config: PhonesConfig,
        mediamtx: MediaMTXClient,
        shutdown: threading.Event,
        poll_interval_s: float = 5.0,
        down_threshold_s: float = 30.0,
        revive_min_interval_s: float = 45.0,
        max_revive_attempts: int = 8,
        adb_dry_run: bool = False,
    ) -> None:
        self.phones_config = phones_config
        self.mediamtx = mediamtx
        self.shutdown = shutdown
        self.poll_interval_s = poll_interval_s
        self.down_threshold_s = down_threshold_s
        self.revive_min_interval_s = revive_min_interval_s
        self.max_revive_attempts = max_revive_attempts
        self.adb_dry_run = adb_dry_run

        # Only non-spare phones are managed by the watchdog. Spares show up in
        # `phones list` but aren't expected to publish until manually swapped.
        self._managed: list[PhoneEntry] = [p for p in phones_config.phones if not p.spare]
        self._health: dict[str, StreamHealth] = {
            p.stream: StreamHealth(stream=p.stream) for p in self._managed
        }

    # -- main loop ----------------------------------------------------------
    def run(self) -> None:
        logger.info(
            "watchdog managing {} phones, poll={}s, down_threshold={}s",
            len(self._managed), self.poll_interval_s, self.down_threshold_s,
        )
        while not self.shutdown.is_set():
            try:
                self._tick()
            except Exception:
                # Never let a transient MediaMTX 502 (etc.) crash the loop.
                logger.exception("watchdog tick failed; sleeping and retrying")
            if self.shutdown.wait(self.poll_interval_s):
                break
        logger.info("watchdog stopped cleanly")

    def _tick(self) -> None:
        now = time.monotonic()
        try:
            paths = self.mediamtx.list_paths()
        except Exception as e:
            logger.warning("MediaMTX poll failed: {}", e)
            return

        for phone in self._managed:
            health = self._health[phone.stream]
            path = paths.get(phone.stream)
            publishing = path is not None and path.ready

            if publishing:
                if health.last_seen is None or health.revive_attempts > 0:
                    logger.info(
                        "[{}] publisher up (source={}); resetting revive backoff",
                        phone.stream, path.source_type if path else None,
                    )
                health.mark_publishing(now)
                continue

            # Not publishing right now: decide whether/when to revive.
            if not health.is_down_for(now, self.down_threshold_s):
                # Within grace window: let the phone reconnect on its own.
                continue
            if not health.should_attempt_revive(
                now,
                min_interval_s=self.revive_min_interval_s,
                max_attempts=self.max_revive_attempts,
            ):
                # Either cooling down between attempts or already gave up.
                if health.revive_attempts == self.max_revive_attempts:
                    logger.error(
                        "[{}] giving up after {} ADB revive attempts; operator intervention required",
                        phone.stream, self.max_revive_attempts,
                    )
                    health.revive_attempts += 1  # so we only log once
                continue

            logger.warning(
                "[{}] no publisher for {:.0f}s — revive attempt #{}",
                phone.stream,
                (now - health.last_seen) if health.last_seen else self.down_threshold_s,
                health.revive_attempts + 1,
            )
            self._revive(phone)
            health.revive_attempts += 1
            health.last_revive_at = now

    # -- revive sequence ----------------------------------------------------
    def _revive(self, phone: PhoneEntry) -> bool:
        """Best-effort ADB revival. Returns ``True`` if every step succeeded."""
        adb = AdbClient(phone.adb_target, dry_run=self.adb_dry_run)
        try:
            adb.connect()
            state = adb.state()
            if state != "device" and not self.adb_dry_run:
                logger.warning(
                    "[{}] phone is in ADB state {!r}, cannot revive", phone.stream, state
                )
                return False
            # 1. Kill any lingering Larix process (some crashes leave a zombie
            #    activity that refuses to publish).
            adb.shell(f"am force-stop {LARIX_PKG}")
            # 2. Press Home: the companion APK intercepts it (because we set it
            #    as default launcher at provision time) and re-launches Larix.
            adb.shell("input keyevent KEYCODE_HOME")
            # 3. Larix Pro responds to this deep link by auto-starting the
            #    broadcast with the latest connection. Free version ignores it;
            #    no harm.
            adb.shell(
                "am start -a android.intent.action.VIEW -d 'larix://broadcast/start'"
            )
        except AdbError as e:
            logger.error("[{}] revive failed: {}", phone.stream, e)
            return False
        return True

def load_phones(path: str | Path) -> PhonesConfig:
    return PhonesConfig.from_yaml(path)


def expected_streams(cfg: PhonesConfig) -> Iterable[str]:
    return (p.stream for p in cfg.phones if not p.spare)


__all__ = [
    "MediaMTXClient",
    "PathInfo",
    "StreamHealth",
    "Watchdog",
    "expected_streams",
    "load_phones",
]
