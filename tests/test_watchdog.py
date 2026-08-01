"""Tests for the phone-fleet watchdog.

We test the decision logic (when to revive, when to back off, when to give
up) without touching real HTTP or ADB. The watchdog talks to:

* ``MediaMTXClient`` — stubbed via a fake class that returns canned paths.
* ``Watchdog._revive`` — patched to record calls instead of running adb.

Time is controlled with ``time.monotonic`` patched to a manual clock so the
"30-second grace window" tests run in milliseconds.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from ppl_counter.phones import PhoneEntry, PhonesConfig, ServerSettings
from ppl_counter.watchdog import PathInfo, StreamHealth, Watchdog


class FakeMediaMTX:
    def __init__(self, paths: dict[str, PathInfo] | None = None) -> None:
        self.paths = dict(paths or {})
        self.calls = 0

    def list_paths(self) -> dict[str, PathInfo]:
        self.calls += 1
        return dict(self.paths)


def _make_cfg(*streams: str) -> PhonesConfig:
    return PhonesConfig(
        server=ServerSettings(host="h"),
        phones=[PhoneEntry(host=f"10.0.0.{i + 10}", stream=s) for i, s in enumerate(streams)],
    )


def _make_watchdog(
    cfg: PhonesConfig,
    mediamtx: FakeMediaMTX,
    **kw: Any,
) -> tuple[Watchdog, list[PhoneEntry]]:
    """Build a Watchdog with sensible test defaults + a revive recorder."""
    revives: list[PhoneEntry] = []

    wd = Watchdog(
        phones_config=cfg,
        mediamtx=mediamtx,  # type: ignore[arg-type]
        shutdown=threading.Event(),
        poll_interval_s=0.01,
        down_threshold_s=5.0,
        revive_min_interval_s=10.0,
        max_revive_attempts=3,
        adb_dry_run=True,
        **kw,
    )

    # Replace _revive with a recorder so we observe decisions without ADB.
    def fake_revive(phone: PhoneEntry) -> bool:
        revives.append(phone)
        return True

    wd._revive = fake_revive  # type: ignore[method-assign]
    return wd, revives


# ---------------------------------------------------------------------------
# Decision logic via _tick
# ---------------------------------------------------------------------------
def test_no_revive_when_all_publishers_up(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg("entrance1", "entrance2")
    mtx = FakeMediaMTX({
        "entrance1": PathInfo("entrance1", ready=True, source_type="srtConn"),
        "entrance2": PathInfo("entrance2", ready=True, source_type="srtConn"),
    })
    wd, revives = _make_watchdog(cfg, mtx)

    clock = [0.0]
    monkeypatch.setattr("ppl_counter.watchdog.time.monotonic", lambda: clock[0])

    wd._tick()
    assert revives == []
    # All phones must now have last_seen populated.
    for p in cfg.phones:
        assert wd._health[p.stream].last_seen == 0.0


def test_no_revive_within_grace_window(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg("entrance1")
    mtx = FakeMediaMTX({})  # nobody publishing
    wd, revives = _make_watchdog(cfg, mtx)

    clock = [0.0]
    monkeypatch.setattr("ppl_counter.watchdog.time.monotonic", lambda: clock[0])

    # First tick at t=0: phone never seen, but down_threshold is 5s, so we
    # actually consider it down. Our impl says is_down_for returns True when
    # last_seen is None... let's first observe it at t=1 to populate state.
    mtx.paths["entrance1"] = PathInfo("entrance1", ready=True)
    wd._tick()
    assert wd._health["entrance1"].last_seen == 0.0

    # Take it offline. At t=4 (within 5s grace), no revive yet.
    mtx.paths.clear()
    clock[0] = 4.0
    wd._tick()
    assert revives == []


def test_revive_after_threshold_then_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg("entrance1")
    mtx = FakeMediaMTX({"entrance1": PathInfo("entrance1", ready=True)})
    wd, revives = _make_watchdog(cfg, mtx)

    clock = [0.0]
    monkeypatch.setattr("ppl_counter.watchdog.time.monotonic", lambda: clock[0])

    wd._tick()                                  # seen at t=0
    mtx.paths.clear()

    clock[0] = 6.0                              # 6s after, past threshold
    wd._tick()                                  # -> revive #1
    assert len(revives) == 1

    clock[0] = 7.0                              # 1s later: within backoff
    wd._tick()
    assert len(revives) == 1                    # still 1

    clock[0] = 17.0                             # past revive_min_interval (10s)
    wd._tick()                                  # -> revive #2
    assert len(revives) == 2


def test_revive_stops_after_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg("entrance1")
    mtx = FakeMediaMTX({"entrance1": PathInfo("entrance1", ready=True)})
    wd, revives = _make_watchdog(cfg, mtx)

    clock = [0.0]
    monkeypatch.setattr("ppl_counter.watchdog.time.monotonic", lambda: clock[0])

    wd._tick()
    mtx.paths.clear()
    # Try lots of revives by stepping time well beyond backoff each time.
    for i in range(10):
        clock[0] = 100.0 + i * 100.0
        wd._tick()

    # max_revive_attempts=3 in our fixture; revive_attempts increments for each
    # observed attempt plus once more to "log only once" guard, so attempts
    # should be exactly 3.
    assert len(revives) == 3


def test_publisher_reappears_resets_state(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg("entrance1")
    mtx = FakeMediaMTX({"entrance1": PathInfo("entrance1", ready=True)})
    wd, revives = _make_watchdog(cfg, mtx)

    clock = [0.0]
    monkeypatch.setattr("ppl_counter.watchdog.time.monotonic", lambda: clock[0])

    wd._tick()                                  # seen
    mtx.paths.clear()
    clock[0] = 6.0
    wd._tick()                                  # -> revive #1
    assert len(revives) == 1

    # Phone comes back up.
    mtx.paths["entrance1"] = PathInfo("entrance1", ready=True)
    clock[0] = 8.0
    wd._tick()
    h = wd._health["entrance1"]
    assert h.revive_attempts == 0
    assert h.last_revive_at is None
    assert h.last_seen == 8.0


def test_spare_phones_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = PhonesConfig(
        server=ServerSettings(host="h"),
        phones=[
            PhoneEntry(host="1", stream="entrance1"),
            PhoneEntry(host="2", stream="entrance2", spare=True),
        ],
    )
    mtx = FakeMediaMTX({})
    wd, revives = _make_watchdog(cfg, mtx)

    clock = [10.0]
    monkeypatch.setattr("ppl_counter.watchdog.time.monotonic", lambda: clock[0])

    # Far past threshold, so the non-spare phone should get a revive...
    wd._tick()
    assert len(revives) == 1
    assert revives[0].stream == "entrance1"
    # ...but the spare must not even be in the tracked set.
    assert "entrance2" not in wd._health


# ---------------------------------------------------------------------------
# StreamHealth unit
# ---------------------------------------------------------------------------
def test_stream_health_mark_publishing_resets_revive() -> None:
    h = StreamHealth(stream="s")
    h.revive_attempts = 2
    h.last_revive_at = 5.0
    h.mark_publishing(now=10.0)
    assert h.last_seen == 10.0
    assert h.revive_attempts == 0
    assert h.last_revive_at is None


def test_stream_health_down_for_handles_never_seen() -> None:
    h = StreamHealth(stream="s")
    assert h.is_down_for(now=0.0, threshold_s=5.0) is True


# ---------------------------------------------------------------------------
# MediaMTXClient parsing
# ---------------------------------------------------------------------------
def test_mediamtx_client_parses_paths_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub httpx.Client.get to feed a canned JSON; verify parsing."""
    from ppl_counter import watchdog as wd_mod

    class FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self.payload

    class FakeClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            self.gets: list[str] = []

        def get(self, url: str) -> FakeResp:
            self.gets.append(url)
            return FakeResp({
                "items": [
                    {"name": "entrance1", "ready": True, "source": {"type": "srtConn"}},
                    {"name": "entrance2", "ready": False, "source": None},
                    {"name": "entrance3", "ready": True},  # missing source
                ]
            })

        def close(self) -> None:
            return None

    monkeypatch.setattr(wd_mod.httpx, "Client", FakeClient)

    client = wd_mod.MediaMTXClient("http://mediamtx:9997/")
    paths = client.list_paths()
    assert paths["entrance1"] == PathInfo("entrance1", True, "srtConn")
    assert paths["entrance2"] == PathInfo("entrance2", False, None)
    assert paths["entrance3"] == PathInfo("entrance3", True, None)
