"""Tests for the stateful line counter."""

from __future__ import annotations

import pytest

from ppl_counter.counter import LineCounter, TrackedPoint
from ppl_counter.geometry import Line, Point, Side, SideLabels


@pytest.fixture
def horizontal_line() -> Line:
    return Line(p1=Point(0, 50), p2=Point(100, 50), labels=SideLabels(a="in", b="out"))


def _walk(counter: LineCounter, track_id: int, ys: list[float], x: float = 50.0) -> list:
    events = []
    for y in ys:
        events.extend(counter.update([TrackedPoint(track_id=track_id, point=Point(x, y))]))
    return events


def test_no_crossing_for_static_track(horizontal_line: Line) -> None:
    counter = LineCounter(horizontal_line, margin_px=2.0)
    events = _walk(counter, 1, [80, 80, 80, 80])
    assert events == []
    assert counter.stats().b_to_a == 0
    assert counter.stats().a_to_b == 0


def test_b_to_a_crossing(horizontal_line: Line) -> None:
    # Walk from above the line (Side.B, y<50) to below (Side.A, y>50).
    counter = LineCounter(horizontal_line, margin_px=2.0)
    events = _walk(counter, 1, [20, 30, 40, 60, 70, 80])
    assert len(events) == 1
    assert events[0].track_id == 1
    assert events[0].from_side is Side.B
    assert events[0].to_side is Side.A
    assert counter.stats().b_to_a == 1
    assert counter.stats().a_to_b == 0


def test_a_to_b_crossing(horizontal_line: Line) -> None:
    counter = LineCounter(horizontal_line, margin_px=2.0)
    events = _walk(counter, 1, [80, 70, 60, 40, 30, 20])
    assert len(events) == 1
    assert events[0].from_side is Side.A
    assert events[0].to_side is Side.B
    assert counter.stats().a_to_b == 1
    assert counter.stats().b_to_a == 0


def test_round_trip_counts_twice(horizontal_line: Line) -> None:
    counter = LineCounter(horizontal_line, margin_px=2.0)
    _walk(counter, 1, [20, 40, 60, 80, 60, 40, 20])
    stats = counter.stats()
    assert stats.b_to_a == 1
    assert stats.a_to_b == 1
    assert stats.net == 0


def test_jitter_near_line_does_not_count_with_margin() -> None:
    """A track jittering within the hysteresis band must not produce events."""
    line = Line(p1=Point(0, 50), p2=Point(100, 50))
    counter = LineCounter(line, margin_px=10.0)
    # Jitter between y=46 and y=54: both within +/- 4 px of the line, well
    # inside the 10-px margin. The track never commits to a side.
    events = _walk(counter, 1, [46, 54, 47, 53, 48, 52])
    assert events == []
    assert counter.stats().b_to_a == 0
    assert counter.stats().a_to_b == 0


def test_jitter_outside_margin_does_count() -> None:
    """Same jitter pattern but wider than the margin -> events fire."""
    line = Line(p1=Point(0, 50), p2=Point(100, 50))
    counter = LineCounter(line, margin_px=2.0)
    events = _walk(counter, 1, [40, 60, 40, 60])
    # Sequence of sides: B, A, B, A -> 3 transitions.
    assert len(events) == 3


def test_first_observation_does_not_count(horizontal_line: Line) -> None:
    """A track that appears already on Side.A is not counted as a crossing."""
    counter = LineCounter(horizontal_line, margin_px=2.0)
    events = _walk(counter, 1, [90, 95, 80])
    assert events == []


def test_independent_tracks(horizontal_line: Line) -> None:
    counter = LineCounter(horizontal_line, margin_px=2.0)
    # Track 1: B -> A.
    counter.update([TrackedPoint(1, Point(50, 20))])
    counter.update([TrackedPoint(1, Point(50, 80))])
    # Track 2: A -> B, on a different x.
    counter.update([TrackedPoint(2, Point(70, 90))])
    counter.update([TrackedPoint(2, Point(70, 10))])
    stats = counter.stats()
    assert stats.b_to_a == 1
    assert stats.a_to_b == 1
    assert stats.active_tracks == 2


def test_stale_tracks_are_evicted(horizontal_line: Line) -> None:
    counter = LineCounter(horizontal_line, margin_px=2.0, stale_after_frames=3)
    counter.update([TrackedPoint(1, Point(50, 20))])
    for _ in range(5):
        counter.update([])  # no tracks for 5 frames
    assert counter.stats().active_tracks == 0


def test_reset_clears_state(horizontal_line: Line) -> None:
    counter = LineCounter(horizontal_line, margin_px=2.0)
    _walk(counter, 1, [20, 80])
    assert counter.stats().b_to_a == 1
    counter.reset()
    assert counter.stats().b_to_a == 0
    assert counter.stats().active_tracks == 0
