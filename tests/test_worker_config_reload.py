"""Tests for the worker's ConfigWatcher (mtime polling).

The watcher is intentionally simple — a thread that bumps an Event when the
file's mtime changes. We exercise it directly so we don't have to spin up a
full RTSP reader.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from ppl_counter.worker import ConfigWatcher


def test_build_tracker_applies_low_light_configuration() -> None:
    from ppl_counter.config import MotionParams, StreamConfig
    from ppl_counter.motion import MotionTracker
    from ppl_counter.worker import _build_tracker

    stream = StreamConfig(
        line=(0, 0, 100, 100),
        motion=MotionParams(
            low_light_mode="on",
            low_light_threshold=70,
            low_light_target=80,
            low_light_max_gamma=3.0,
            illumination_guard=False,
            illumination_change_threshold=22,
            max_foreground_ratio=0.8,
            split_oversized=True,
        ),
    )
    tracker = _build_tracker(stream)
    assert isinstance(tracker, MotionTracker)
    assert tracker.config.low_light_mode == "on"
    assert tracker.config.low_light_threshold == 70
    assert tracker.config.low_light_target == 80
    assert tracker.config.low_light_max_gamma == 3.0
    assert tracker.config.illumination_guard is False
    assert tracker.config.illumination_change_threshold == 22
    assert tracker.config.max_foreground_ratio == 0.8
    assert tracker.config.split_oversized is True


def test_config_watcher_signals_on_mtime_change(tmp_path: Path) -> None:
    f = tmp_path / "streams.yaml"
    f.write_text("streams: {}\n", encoding="utf-8")

    shutdown = threading.Event()
    w = ConfigWatcher(f, shutdown, poll_interval_s=0.05)
    w.start()
    try:
        assert not w.reload_event.is_set()

        # Bump mtime explicitly (some filesystems quantise to seconds).
        time.sleep(0.1)
        new_mtime = time.time() + 1
        import os
        os.utime(f, (new_mtime, new_mtime))

        # The watcher must notice within a couple of poll intervals.
        assert w.reload_event.wait(timeout=1.0), "watcher did not fire"
        assert w.consume() is True
        # consume() clears the flag.
        assert w.reload_event.is_set() is False
    finally:
        shutdown.set()
        w.join(timeout=1.0)


def test_config_watcher_handles_missing_file(tmp_path: Path) -> None:
    """If the file disappears, the watcher should not crash."""
    f = tmp_path / "missing.yaml"

    shutdown = threading.Event()
    w = ConfigWatcher(f, shutdown, poll_interval_s=0.05)
    w.start()
    try:
        time.sleep(0.2)  # let it poll a few times
        assert w.is_alive()
    finally:
        shutdown.set()
        w.join(timeout=1.0)


def test_consume_is_a_noop_when_not_set(tmp_path: Path) -> None:
    f = tmp_path / "x.yaml"
    f.write_text("streams: {}\n", encoding="utf-8")
    w = ConfigWatcher(f, threading.Event())
    assert w.consume() is False


# ---------------------------------------------------------------------------
# StreamWorker._stream_config_changed_on_disk
# ---------------------------------------------------------------------------
def test_stream_change_detection_ignores_site_edits(tmp_path: Path) -> None:
    """Editing the ``sites:`` block must not look like a stream change.

    Otherwise we'd drop the RTSP cap every time the operator edits a site's
    capacity in the dashboard.
    """
    import textwrap

    from ppl_counter.config import Config
    from ppl_counter.worker import StreamWorker

    f = tmp_path / "streams.yaml"
    f.write_text(
        textwrap.dedent(
            f"""
            db_path: {tmp_path / "x.db"}
            streams:
              entrance1:
                line: [0, 0, 100, 100]
                inside_label: a
                label_a: in
                label_b: out
            """
        ),
        encoding="utf-8",
    )
    cfg = Config.from_yaml(f)

    # Build a StreamWorker but don't actually run it. We only need the
    # ``stream_cfg`` field populated to call _stream_config_changed_on_disk.
    worker = StreamWorker.__new__(StreamWorker)
    worker.stream_name = "entrance1"
    worker.stream_cfg = cfg.streams["entrance1"]
    worker.config_path = f

    # No change yet.
    assert worker._stream_config_changed_on_disk() is False

    # Add a site that references entrance1 — should NOT count as a stream change.
    f.write_text(
        textwrap.dedent(
            f"""
            db_path: {tmp_path / "x.db"}
            streams:
              entrance1:
                line: [0, 0, 100, 100]
                inside_label: a
                label_a: in
                label_b: out
            sites:
              main:
                capacity: 100
                streams: [entrance1]
            """
        ),
        encoding="utf-8",
    )
    assert worker._stream_config_changed_on_disk() is False, (
        "site edit must not be reported as stream change"
    )

    # Bump capacity — still not a stream change.
    f.write_text(
        textwrap.dedent(
            f"""
            db_path: {tmp_path / "x.db"}
            streams:
              entrance1:
                line: [0, 0, 100, 100]
                inside_label: a
                label_a: in
                label_b: out
            sites:
              main:
                capacity: 500
                streams: [entrance1]
            """
        ),
        encoding="utf-8",
    )
    assert worker._stream_config_changed_on_disk() is False

    # Now actually change the stream's line — this IS a real change.
    f.write_text(
        textwrap.dedent(
            f"""
            db_path: {tmp_path / "x.db"}
            streams:
              entrance1:
                line: [10, 20, 30, 40]
                inside_label: a
                label_a: in
                label_b: out
            sites:
              main:
                capacity: 500
                streams: [entrance1]
            """
        ),
        encoding="utf-8",
    )
    assert worker._stream_config_changed_on_disk() is True


def test_stream_change_detection_handles_removed_stream(tmp_path: Path) -> None:
    """If our stream disappears from the YAML, we should report a change so
    the worker tears down cleanly (the supervisor will then kill us)."""
    import textwrap

    from ppl_counter.config import Config
    from ppl_counter.worker import StreamWorker

    f = tmp_path / "streams.yaml"
    f.write_text(
        textwrap.dedent(
            f"""
            db_path: {tmp_path / "x.db"}
            streams:
              entrance1:
                line: [0, 0, 100, 100]
            """
        ),
        encoding="utf-8",
    )
    cfg = Config.from_yaml(f)
    worker = StreamWorker.__new__(StreamWorker)
    worker.stream_name = "entrance1"
    worker.stream_cfg = cfg.streams["entrance1"]
    worker.config_path = f

    f.write_text(
        textwrap.dedent(
            f"""
            db_path: {tmp_path / "x.db"}
            streams:
              entrance2:
                line: [0, 0, 1, 1]
            """
        ),
        encoding="utf-8",
    )
    assert worker._stream_config_changed_on_disk() is True


def test_stream_change_detection_tolerates_broken_yaml(tmp_path: Path) -> None:
    """A half-typed YAML save must not crash the worker — treat as 'no change'."""
    import textwrap

    from ppl_counter.config import Config
    from ppl_counter.worker import StreamWorker

    f = tmp_path / "streams.yaml"
    f.write_text(
        textwrap.dedent(
            """
            streams:
              entrance1:
                line: [0, 0, 100, 100]
            """
        ),
        encoding="utf-8",
    )
    cfg = Config.from_yaml(f)
    worker = StreamWorker.__new__(StreamWorker)
    worker.stream_name = "entrance1"
    worker.stream_cfg = cfg.streams["entrance1"]
    worker.config_path = f

    f.write_text("streams: { { broken }", encoding="utf-8")
    assert worker._stream_config_changed_on_disk() is False
