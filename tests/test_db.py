"""Tests for the SQLite persistence layer.

Uses a temporary file for isolation; we don't bother with an in-memory DB
because we exercise the WAL pragma which only makes sense on disk.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ppl_counter.db import Database, EventRow, StatusRow


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "test.db")


def test_schema_created_on_init(db: Database) -> None:
    # Smoke test: tables must exist.
    assert db.list_statuses() == []
    assert db.recent_events() == []


def test_insert_and_recent_events(db: Database) -> None:
    rows = [
        EventRow("entrance1", 1000.0, 42, 7, "A", "B", "in->out"),
        EventRow("entrance1", 1001.0, 43, 8, "B", "A", "out->in"),
        EventRow("entrance2", 1002.0, 99, 1, "A", "B", "exit->lobby"),
    ]
    db.insert_events(rows)
    all_events = db.recent_events(limit=10)
    assert len(all_events) == 3
    # Newest first
    assert all_events[0].track_id == 1
    assert all_events[0].stream == "entrance2"


def test_recent_events_filtered_by_stream(db: Database) -> None:
    db.insert_events(
        [
            EventRow("entrance1", 1.0, 1, 1, "A", "B", "x"),
            EventRow("entrance2", 2.0, 1, 1, "A", "B", "x"),
        ]
    )
    e1 = db.recent_events("entrance1")
    assert len(e1) == 1
    assert e1[0].stream == "entrance1"


def test_upsert_status_creates_then_updates(db: Database) -> None:
    db.upsert_status(
        StatusRow(
            stream="entrance1",
            state="streaming",
            last_frame_at=1000.0,
            fps_recent=14.7,
            a_to_b_total=3,
            b_to_a_total=5,
            active_tracks=2,
            label_a="out",
            label_b="in",
        )
    )
    got = db.get_status("entrance1")
    assert got is not None
    assert got.b_to_a_total == 5
    assert got.label_b == "in"

    # Same primary key -> update, no duplicate row.
    db.upsert_status(
        StatusRow(
            stream="entrance1",
            state="reconnecting",
            last_frame_at=1010.0,
            fps_recent=0.0,
            a_to_b_total=3,
            b_to_a_total=5,
            active_tracks=0,
            error_msg="boom",
        )
    )
    statuses = db.list_statuses()
    assert len(statuses) == 1
    assert statuses[0].state == "reconnecting"
    assert statuses[0].error_msg == "boom"


def test_insert_events_is_a_noop_on_empty_list(db: Database) -> None:
    db.insert_events([])
    assert db.recent_events() == []


def test_net_flow_since_basic(db: Database) -> None:
    db.insert_events(
        [
            EventRow("e1", 100.0, 1, 1, "A", "B", "in"),   # to B
            EventRow("e1", 101.0, 2, 2, "A", "B", "in"),   # to B
            EventRow("e1", 102.0, 3, 3, "B", "A", "out"),  # from B
        ]
    )
    # inside = "b": 2 entries (to_side=B) - 1 exit (from_side=B) = +1
    assert db.net_flow_since("e1", "b") == 1
    # inside = "a": 1 entry (to_side=A) - 2 exits (from_side=A) = -1
    assert db.net_flow_since("e1", "a") == -1


def test_net_flow_respects_since_unix(db: Database) -> None:
    db.insert_events(
        [
            EventRow("e1", 100.0, 1, 1, "A", "B", "in"),
            EventRow("e1", 200.0, 2, 2, "A", "B", "in"),
            EventRow("e1", 300.0, 3, 3, "A", "B", "in"),
        ]
    )
    # Cut-off at 150 should drop the first event.
    assert db.net_flow_since("e1", "b", since_unix=150.0) == 2
    # Cut-off in the future drops everything.
    assert db.net_flow_since("e1", "b", since_unix=1e12) == 0


def test_net_flow_only_counts_its_stream(db: Database) -> None:
    db.insert_events(
        [
            EventRow("e1", 100.0, 1, 1, "A", "B", "in"),
            EventRow("e2", 100.0, 1, 1, "A", "B", "in"),
            EventRow("e2", 101.0, 2, 2, "A", "B", "in"),
        ]
    )
    assert db.net_flow_since("e1", "b") == 1
    assert db.net_flow_since("e2", "b") == 2


def test_net_flow_rejects_bad_side(db: Database) -> None:
    with pytest.raises(ValueError):
        db.net_flow_since("e1", "x")


def test_wal_mode_enabled(db: Database, tmp_path: Path) -> None:
    """Verify WAL is actually on. Writes go to .db-wal until checkpoint."""
    db.insert_events([EventRow("e1", 1.0, 1, 1, "A", "B", "x")])
    # WAL file should exist alongside the main db file.
    wal_file = tmp_path / "test.db-wal"
    assert wal_file.exists()
