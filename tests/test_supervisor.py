"""Tests for WorkerSupervisor.

We replace ``StreamWorker.run`` with a stub so we don't need RTSP, OpenCV
detectors or the database — the supervisor's job is to drive spawn / kill /
respawn decisions based on what's in ``streams.yaml`` and on thread
liveness, which we can fully exercise with bookkeeping.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from ppl_counter import supervisor as sup_mod


# ---------------------------------------------------------------------------
# Fixture: write a streams.yaml with the given enabled-streams set.
# ---------------------------------------------------------------------------
def _write_cfg(path: Path, enabled: dict[str, bool]) -> None:
    data: dict[str, Any] = {
        "db_path": ":memory:",  # never opened in our patched worker
        "rtsp_base": "rtsp://x:0",
        "streams": {
            name: {
                "enabled": en,
                "line": [0, 0, 100, 100],
                "label_a": "a",
                "label_b": "b",
                "method": "motion",
            }
            for name, en in enabled.items()
        },
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# Patches: replace heavy collaborators with bookkeeping fakes.
# ---------------------------------------------------------------------------
@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Patch StreamWorker + Database + ConfigWatcher with cheap fakes.

    Returns a dict with:
      * ``running``  — set of stream names whose worker is currently alive
      * ``runs``     — counter of how many times a worker thread started
      * ``stop_event_of`` — dict mapping stream name -> shutdown Event
    """
    state: dict[str, Any] = {
        "running": set(),
        "runs": 0,
        "stop_event_of": {},
        "lock": threading.Lock(),
    }

    class FakeWorker:
        def __init__(self, *, stream_name: str, shutdown_event: threading.Event, **kw: Any) -> None:
            self.stream_name = stream_name
            self.shutdown = shutdown_event
            with state["lock"]:
                state["stop_event_of"][stream_name] = shutdown_event

        def run(self) -> None:
            with state["lock"]:
                state["running"].add(self.stream_name)
                state["runs"] += 1
            try:
                # Stay alive until told to stop. Cheap polling so tests are fast.
                while not self.shutdown.is_set():
                    if self.shutdown.wait(0.02):
                        break
            finally:
                with state["lock"]:
                    state["running"].discard(self.stream_name)

    class FakeDb:
        def __init__(self, path: str) -> None:
            self.path = path
        def close(self) -> None:
            return None

    # NB: we do NOT patch ConfigWatcher — the real one (mtime-polling) is the
    # mechanism under test for "supervisor reacts to config edits".
    monkeypatch.setattr(sup_mod, "StreamWorker", FakeWorker)
    monkeypatch.setattr(sup_mod, "Database", FakeDb)
    return state


def _wait_until(predicate: Any, timeout_s: float = 2.0, interval_s: float = 0.02) -> None:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(interval_s)
    raise AssertionError(f"predicate not satisfied within {timeout_s}s")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_spawns_only_enabled_streams(patched: dict[str, Any], tmp_path: Path) -> None:
    cfg = tmp_path / "streams.yaml"
    _write_cfg(cfg, {"entrance1": True, "entrance2": False, "entrance3": True})

    sup = sup_mod.WorkerSupervisor(cfg, sync_interval_s=0.05, join_timeout_s=1.0)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    try:
        _wait_until(lambda: patched["running"] == {"entrance1", "entrance3"})
        assert sorted(sup.active_streams()) == ["entrance1", "entrance3"]
    finally:
        sup.request_shutdown()
        t.join(timeout=3.0)
    assert not patched["running"]


def test_enabling_a_stream_spawns_it(patched: dict[str, Any], tmp_path: Path) -> None:
    cfg = tmp_path / "streams.yaml"
    _write_cfg(cfg, {"entrance1": True, "entrance2": False})

    sup = sup_mod.WorkerSupervisor(cfg, sync_interval_s=0.05, join_timeout_s=1.0)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    try:
        _wait_until(lambda: patched["running"] == {"entrance1"})
        # Toggle entrance2 on, write atomically by rewrite.
        _write_cfg(cfg, {"entrance1": True, "entrance2": True})
        # Bump mtime explicitly (filesystems may quantise to whole seconds).
        new = time.time() + 1
        os.utime(cfg, (new, new))
        _wait_until(lambda: patched["running"] == {"entrance1", "entrance2"})
    finally:
        sup.request_shutdown()
        t.join(timeout=3.0)


def test_disabling_a_stream_kills_it(patched: dict[str, Any], tmp_path: Path) -> None:
    cfg = tmp_path / "streams.yaml"
    _write_cfg(cfg, {"entrance1": True, "entrance2": True})

    sup = sup_mod.WorkerSupervisor(cfg, sync_interval_s=0.05, join_timeout_s=1.0)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    try:
        _wait_until(lambda: patched["running"] == {"entrance1", "entrance2"})
        _write_cfg(cfg, {"entrance1": True, "entrance2": False})
        new = time.time() + 1
        os.utime(cfg, (new, new))
        _wait_until(lambda: patched["running"] == {"entrance1"})
    finally:
        sup.request_shutdown()
        t.join(timeout=3.0)


def test_respawns_a_thread_that_dies(patched: dict[str, Any], tmp_path: Path) -> None:
    """If a worker thread exits prematurely, the supervisor restarts it."""
    cfg = tmp_path / "streams.yaml"
    _write_cfg(cfg, {"entrance1": True})

    sup = sup_mod.WorkerSupervisor(cfg, sync_interval_s=0.05, join_timeout_s=1.0)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    try:
        _wait_until(lambda: patched["running"] == {"entrance1"})
        initial_runs = patched["runs"]

        # Simulate a crash by setting the worker's shutdown event from outside.
        patched["stop_event_of"]["entrance1"].set()
        _wait_until(lambda: patched["runs"] > initial_runs)
        # And it should be alive again.
        _wait_until(lambda: patched["running"] == {"entrance1"})
    finally:
        sup.request_shutdown()
        t.join(timeout=3.0)


def test_invalid_yaml_keeps_running_workers(
    patched: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken config edit must not kill in-flight workers."""
    cfg = tmp_path / "streams.yaml"
    _write_cfg(cfg, {"entrance1": True})

    sup = sup_mod.WorkerSupervisor(cfg, sync_interval_s=0.05, join_timeout_s=1.0)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    try:
        _wait_until(lambda: patched["running"] == {"entrance1"})

        # Corrupt the YAML.
        cfg.write_text("streams: {{{ this is not yaml", encoding="utf-8")
        new = time.time() + 1
        os.utime(cfg, (new, new))
        # Give the supervisor enough ticks to react (or refuse to).
        time.sleep(0.3)
        assert patched["running"] == {"entrance1"}, (
            "broken YAML must not tear down healthy workers"
        )
    finally:
        sup.request_shutdown()
        t.join(timeout=3.0)


def test_shutdown_joins_all_workers(patched: dict[str, Any], tmp_path: Path) -> None:
    cfg = tmp_path / "streams.yaml"
    _write_cfg(cfg, {"entrance1": True, "entrance2": True, "entrance3": True})

    sup = sup_mod.WorkerSupervisor(cfg, sync_interval_s=0.05, join_timeout_s=2.0)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    try:
        _wait_until(lambda: len(patched["running"]) == 3)
    finally:
        sup.request_shutdown()
        t.join(timeout=5.0)
    assert not patched["running"], "every worker should have exited"
    assert not t.is_alive(), "supervisor thread should have returned"
