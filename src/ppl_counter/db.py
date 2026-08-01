"""SQLite persistence for live counts and worker health.

A single SQLite file shared by all worker processes. WAL mode is enabled so
that multiple writers can append concurrently without blocking. The dashboard
(read-only) joins on `stream_status` for the current state and on `events` for
the history.

Schema is migrated automatically on first connection — explicit migrations
will appear when the schema starts evolving.

Tables
------
``events``
    One row per detected line crossing. Append-only.

``stream_status``
    One row per stream (UPSERTed by the worker every few seconds). Holds the
    live counts and a small health snapshot.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Module-level lock used as a soft serialization point for write bursts on the
# same connection. SQLite WAL allows concurrent readers + a single writer at a
# time, and the OS-level locking is fine; this lock is mainly to avoid two
# threads in the same process trampling each other.
_WRITE_LOCK = threading.Lock()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    stream          TEXT NOT NULL,
    ts_unix         REAL NOT NULL,
    frame_idx       INTEGER NOT NULL,
    track_id        INTEGER NOT NULL,
    from_side       TEXT NOT NULL,
    to_side         TEXT NOT NULL,
    direction_label TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_stream_ts ON events(stream, ts_unix);

CREATE TABLE IF NOT EXISTS stream_status (
    stream            TEXT PRIMARY KEY,
    state             TEXT NOT NULL,   -- 'idle' | 'streaming' | 'reconnecting' | 'error'
    last_frame_at     REAL,            -- unix seconds
    fps_recent        REAL,
    a_to_b_total      INTEGER NOT NULL DEFAULT 0,
    b_to_a_total      INTEGER NOT NULL DEFAULT 0,
    active_tracks     INTEGER NOT NULL DEFAULT 0,
    label_a           TEXT,
    label_b           TEXT,
    error_msg         TEXT,
    updated_at        REAL NOT NULL
);

-- Self-registration log for ESP32-CAMs. cam-ingest UPSERTs one row per MAC
-- every time a cam connects (whether it was accepted or rejected as an
-- unmapped/unauthorised MAC), so the dashboard can offer a dropdown of seen
-- cams to bind to an entrance and a manageable list to prune. This is a
-- discovery aid only; the authoritative MAC->stream binding stays in
-- streams.yaml (StreamConfig.source_mac).
CREATE TABLE IF NOT EXISTS esp_registry (
    mac          TEXT PRIMARY KEY,     -- 12 hex chars, no separators
    fw           TEXT,                 -- firmware version string from handshake
    peer_ip      TEXT,                 -- last source IP:port seen
    last_status  TEXT,                 -- 'ok' | 'unknown_mac' | 'auth' | ...
    last_stream  TEXT,                 -- resolved stream name if any
    first_seen   REAL NOT NULL,
    last_seen    REAL NOT NULL
);
"""


@dataclass
class EventRow:
    stream: str
    ts_unix: float
    frame_idx: int
    track_id: int
    from_side: str
    to_side: str
    direction_label: str


@dataclass
class EspRow:
    mac: str
    fw: str | None
    peer_ip: str | None
    last_status: str | None
    last_stream: str | None
    first_seen: float
    last_seen: float


@dataclass
class StatusRow:
    stream: str
    state: str
    last_frame_at: float | None
    fps_recent: float
    a_to_b_total: int
    b_to_a_total: int
    active_tracks: int
    label_a: str | None = None
    label_b: str | None = None
    error_msg: str | None = None


class Database:
    """Thin sqlite3 wrapper. Safe to share across threads of one process."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False is required for use across multiple worker
        # threads. We serialize writes with _WRITE_LOCK.
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        with self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _txn(self) -> Any:
        with _WRITE_LOCK:
            try:
                self._conn.execute("BEGIN")
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # -- writes ---------------------------------------------------------------

    def insert_events(self, rows: list[EventRow]) -> None:
        if not rows:
            return
        with self._txn() as c:
            c.executemany(
                "INSERT INTO events("
                "stream, ts_unix, frame_idx, track_id, from_side, to_side, direction_label"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r.stream,
                        r.ts_unix,
                        r.frame_idx,
                        r.track_id,
                        r.from_side,
                        r.to_side,
                        r.direction_label,
                    )
                    for r in rows
                ],
            )

    def upsert_status(self, row: StatusRow) -> None:
        now = time.time()
        with self._txn() as c:
            c.execute(
                """
                INSERT INTO stream_status(
                    stream, state, last_frame_at, fps_recent,
                    a_to_b_total, b_to_a_total, active_tracks,
                    label_a, label_b, error_msg, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(stream) DO UPDATE SET
                    state = excluded.state,
                    last_frame_at = excluded.last_frame_at,
                    fps_recent = excluded.fps_recent,
                    a_to_b_total = excluded.a_to_b_total,
                    b_to_a_total = excluded.b_to_a_total,
                    active_tracks = excluded.active_tracks,
                    label_a = excluded.label_a,
                    label_b = excluded.label_b,
                    error_msg = excluded.error_msg,
                    updated_at = excluded.updated_at
                """,
                (
                    row.stream,
                    row.state,
                    row.last_frame_at,
                    row.fps_recent,
                    row.a_to_b_total,
                    row.b_to_a_total,
                    row.active_tracks,
                    row.label_a,
                    row.label_b,
                    row.error_msg,
                    now,
                ),
            )

    def upsert_esp_registration(
        self,
        mac: str,
        *,
        fw: str | None,
        peer_ip: str | None,
        last_status: str | None,
        last_stream: str | None,
    ) -> None:
        """Record (or refresh) a cam that just connected to cam-ingest.

        Preserves ``first_seen`` across reconnects; everything else reflects
        the most recent connection.
        """
        now = time.time()
        with self._txn() as c:
            c.execute(
                """
                INSERT INTO esp_registry(
                    mac, fw, peer_ip, last_status, last_stream,
                    first_seen, last_seen
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mac) DO UPDATE SET
                    fw = excluded.fw,
                    peer_ip = excluded.peer_ip,
                    last_status = excluded.last_status,
                    last_stream = excluded.last_stream,
                    last_seen = excluded.last_seen
                """,
                (mac, fw, peer_ip, last_status, last_stream, now, now),
            )

    def list_esp_registry(self) -> list[EspRow]:
        rows = self._conn.execute(
            "SELECT * FROM esp_registry ORDER BY last_seen DESC"
        ).fetchall()
        return [
            EspRow(
                mac=r["mac"],
                fw=r["fw"],
                peer_ip=r["peer_ip"],
                last_status=r["last_status"],
                last_stream=r["last_stream"],
                first_seen=r["first_seen"],
                last_seen=r["last_seen"],
            )
            for r in rows
        ]

    def delete_esp_registration(self, mac: str) -> bool:
        """Remove one cam from the registry. Returns True if a row was deleted."""
        with self._txn() as c:
            cur = c.execute("DELETE FROM esp_registry WHERE mac = ?", (mac,))
            return cur.rowcount > 0

    # -- reads (used by dashboard later) --------------------------------------

    def get_status(self, stream: str) -> StatusRow | None:
        row = self._conn.execute(
            "SELECT * FROM stream_status WHERE stream = ?", (stream,)
        ).fetchone()
        if row is None:
            return None
        return StatusRow(
            stream=row["stream"],
            state=row["state"],
            last_frame_at=row["last_frame_at"],
            fps_recent=row["fps_recent"],
            a_to_b_total=row["a_to_b_total"],
            b_to_a_total=row["b_to_a_total"],
            active_tracks=row["active_tracks"],
            label_a=row["label_a"],
            label_b=row["label_b"],
            error_msg=row["error_msg"],
        )

    def list_statuses(self) -> list[StatusRow]:
        rows = self._conn.execute(
            "SELECT * FROM stream_status ORDER BY stream"
        ).fetchall()
        return [
            StatusRow(
                stream=r["stream"],
                state=r["state"],
                last_frame_at=r["last_frame_at"],
                fps_recent=r["fps_recent"],
                a_to_b_total=r["a_to_b_total"],
                b_to_a_total=r["b_to_a_total"],
                active_tracks=r["active_tracks"],
                label_a=r["label_a"],
                label_b=r["label_b"],
                error_msg=r["error_msg"],
            )
            for r in rows
        ]

    def recent_events(self, stream: str | None = None, limit: int = 100) -> list[EventRow]:
        if stream is None:
            rows = self._conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE stream = ? ORDER BY id DESC LIMIT ?",
                (stream, limit),
            ).fetchall()
        return [self._row_to_event(r) for r in rows]

    def events_since(self, last_id: int, limit: int = 500) -> list[tuple[int, EventRow]]:
        """Return ``(id, EventRow)`` for events with ``id > last_id``.

        Used by the dashboard's SSE feed to push only what's new since the
        client last received a message.
        """
        rows = self._conn.execute(
            "SELECT * FROM events WHERE id > ? ORDER BY id ASC LIMIT ?",
            (last_id, limit),
        ).fetchall()
        return [(r["id"], self._row_to_event(r)) for r in rows]

    def net_flow_since(
        self, stream: str, inside_label: str, since_unix: float = 0.0
    ) -> int:
        """Net entries into ``inside_label``'s side of ``stream`` since ``since_unix``.

        Returns ``(events with to_side == inside) - (events with from_side == inside)``.
        ``inside_label`` is the case-insensitive letter ``"a"`` or ``"b"``;
        this method maps it to the upper-case ``"A"``/``"B"`` we store in the
        ``events`` table.

        The result can legitimately be negative — e.g. if the worker started
        after some people had already entered, we'll see more exits than
        entries. Callers (the dashboard) clamp the displayed occupancy to 0.
        """
        side = inside_label.upper()
        if side not in ("A", "B"):
            raise ValueError(f"inside_label must be 'a' or 'b', got {inside_label!r}")
        row = self._conn.execute(
            """
            SELECT
              COALESCE(SUM(CASE WHEN to_side   = ? THEN 1 ELSE 0 END), 0) AS into_side,
              COALESCE(SUM(CASE WHEN from_side = ? THEN 1 ELSE 0 END), 0) AS out_side
            FROM events
            WHERE stream = ? AND ts_unix >= ?
            """,
            (side, side, stream, since_unix),
        ).fetchone()
        return int(row["into_side"] - row["out_side"])

    def max_event_id(self) -> int:
        row = self._conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM events").fetchone()
        return int(row["m"])

    @staticmethod
    def _row_to_event(r: sqlite3.Row) -> EventRow:
        return EventRow(
            stream=r["stream"],
            ts_unix=r["ts_unix"],
            frame_idx=r["frame_idx"],
            track_id=r["track_id"],
            from_side=r["from_side"],
            to_side=r["to_side"],
            direction_label=r["direction_label"],
        )
