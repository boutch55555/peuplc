"""Stateful line counter.

Given a :class:`~ppl_counter.geometry.Line` and a stream of tracked detections,
:class:`LineCounter` emits a :class:`~ppl_counter.geometry.Crossing` whenever a
track moves from one half-plane to the other. It maintains:

* the last "committed" side for each track id (None until decided),
* per-direction counts (``a_to_b`` and ``b_to_a``),
* a list of crossing events (for logging / CSV export).

Hysteresis
----------
Tracks that hover near the line tend to jitter sides from frame to frame. To
avoid double-counting, a track's side is only committed when its perpendicular
distance to the line exceeds ``margin_px``. The first commit for a new track
also requires that margin, so a person who appears already on side B is not
mistakenly counted as having "crossed" from A.

Track expiry
------------
Track ids that haven't been seen for ``stale_after_frames`` updates are dropped
so the in-memory state stays bounded for long runs.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .geometry import Crossing, Line, Point, Side

if TYPE_CHECKING:
    from typing_extensions import Self


@dataclass(slots=True)
class _TrackState:
    """Per-track bookkeeping. Internal to LineCounter."""

    side: Side = Side.ON
    last_seen_frame: int = 0


@dataclass(slots=True)
class CounterStats:
    """A snapshot of the counter state, safe to serialize."""

    a_to_b: int = 0
    b_to_a: int = 0
    active_tracks: int = 0
    total_events: int = 0

    @property
    def net(self) -> int:
        """Net flow from B to A (positive = more entered side A than left it)."""
        return self.b_to_a - self.a_to_b


@dataclass
class TrackedPoint:
    """A single tracked centroid for a given frame."""

    track_id: int
    point: Point


class LineCounter:
    """Counts directional crossings of a virtual line.

    Parameters
    ----------
    line
        The directed line acting as a tripwire.
    margin_px
        Minimum perpendicular distance (in pixels) required to commit a track
        to one side. Use 0 to disable hysteresis (not recommended in practice).
    stale_after_frames
        Tracks not seen for this many ``update`` calls are evicted.
    """

    def __init__(
        self,
        line: Line,
        margin_px: float = 8.0,
        stale_after_frames: int = 90,
    ) -> None:
        self.line = line
        self.margin_px = margin_px
        self.stale_after_frames = stale_after_frames
        self._tracks: dict[int, _TrackState] = {}
        self._frame_idx: int = 0
        self._a_to_b: int = 0
        self._b_to_a: int = 0
        self._events: list[Crossing] = []

    # -- public API -----------------------------------------------------------

    def update(self, tracked: Iterable[TrackedPoint]) -> list[Crossing]:
        """Process a frame's tracked centroids and return any crossing events.

        Calling this method advances the internal frame counter by 1, even if
        ``tracked`` is empty.
        """
        self._frame_idx += 1
        events: list[Crossing] = []

        for tp in tracked:
            distance = self.line.signed_distance(tp.point)
            current_side = self._committed_side(distance)
            state = self._tracks.get(tp.track_id)

            if state is None:
                self._tracks[tp.track_id] = _TrackState(
                    side=current_side, last_seen_frame=self._frame_idx
                )
                continue

            state.last_seen_frame = self._frame_idx

            if current_side is Side.ON:
                # Inside the margin band: don't commit, keep previous side.
                continue

            if state.side is Side.ON:
                # First time the track lands clearly on one side: just record.
                state.side = current_side
                continue

            if state.side is not current_side:
                event = Crossing(
                    track_id=tp.track_id, from_side=state.side, to_side=current_side
                )
                events.append(event)
                self._events.append(event)
                if event.from_side is Side.A and event.to_side is Side.B:
                    self._a_to_b += 1
                elif event.from_side is Side.B and event.to_side is Side.A:
                    self._b_to_a += 1
                state.side = current_side

        self._evict_stale()
        return events

    def stats(self) -> CounterStats:
        return CounterStats(
            a_to_b=self._a_to_b,
            b_to_a=self._b_to_a,
            active_tracks=len(self._tracks),
            total_events=len(self._events),
        )

    @property
    def events(self) -> list[Crossing]:
        """All crossing events recorded so far, in chronological order."""
        return list(self._events)

    def reset(self) -> Self:
        """Drop all state. Mainly useful for tests and benchmarks."""
        self._tracks.clear()
        self._events.clear()
        self._frame_idx = 0
        self._a_to_b = 0
        self._b_to_a = 0
        return self

    # -- internals ------------------------------------------------------------

    def _committed_side(self, signed_distance: float) -> Side:
        if signed_distance > self.margin_px:
            return Side.A
        if signed_distance < -self.margin_px:
            return Side.B
        return Side.ON

    def _evict_stale(self) -> None:
        if self.stale_after_frames <= 0:
            return
        cutoff = self._frame_idx - self.stale_after_frames
        stale = [tid for tid, st in self._tracks.items() if st.last_seen_frame < cutoff]
        for tid in stale:
            del self._tracks[tid]
