"""Tests for the pure-Python geometry primitives.

These run without any ML / OpenCV dependency.
"""

from __future__ import annotations

import math

import pytest

from ppl_counter.geometry import Crossing, Line, Point, Side, SideLabels


@pytest.fixture
def horizontal_line() -> Line:
    """Line from (0, 50) to (100, 50) -- left-to-right, y=50."""
    return Line(p1=Point(0, 50), p2=Point(100, 50))


def test_side_a_is_below_in_image_coords(horizontal_line: Line) -> None:
    # In image coords y points down, so a point with y > 50 is "below" the
    # line on screen. The cross product is positive, so it's Side.A.
    assert horizontal_line.side(Point(50, 80)) is Side.A


def test_side_b_is_above_in_image_coords(horizontal_line: Line) -> None:
    assert horizontal_line.side(Point(50, 20)) is Side.B


def test_point_on_line_is_on(horizontal_line: Line) -> None:
    assert horizontal_line.side(Point(50, 50)) is Side.ON


def test_signed_distance_sign_matches_side(horizontal_line: Line) -> None:
    assert horizontal_line.signed_distance(Point(50, 80)) > 0  # Side.A
    assert horizontal_line.signed_distance(Point(50, 20)) < 0  # Side.B
    assert horizontal_line.signed_distance(Point(50, 50)) == pytest.approx(0)


def test_signed_distance_value(horizontal_line: Line) -> None:
    # The line is 100 px long along x, so the distance to (50, 80) is 30 px.
    assert horizontal_line.signed_distance(Point(50, 80)) == pytest.approx(30.0)


def test_diagonal_line_signed_distance() -> None:
    # Diagonal line from (0,0) to (10,10). Distance from (10, 0) to that
    # line is 10 / sqrt(2). The point is on the right of the directed line
    # in image coords -> Side.B (cross < 0). Hmm let's verify:
    # cross = (10-0)*(0-0) - (10-0)*(10-0) = -100, so Side.B, distance < 0.
    line = Line(p1=Point(0, 0), p2=Point(10, 10))
    d = line.signed_distance(Point(10, 0))
    assert d == pytest.approx(-10 / math.sqrt(2))


def test_zero_length_line_raises() -> None:
    line = Line(p1=Point(5, 5), p2=Point(5, 5))
    with pytest.raises(ValueError):
        line.signed_distance(Point(0, 0))


def test_side_labels_default() -> None:
    line = Line(p1=Point(0, 0), p2=Point(1, 0))
    assert line.labels.a == "a"
    assert line.labels.b == "b"


def test_side_labels_custom() -> None:
    labels = SideLabels(a="in", b="out")
    line = Line(p1=Point(0, 0), p2=Point(1, 0), labels=labels)
    assert line.labels.a == "in"
    assert line.labels.b == "out"


def test_crossing_is_crossing_only_for_a_b_transitions() -> None:
    assert Crossing(1, Side.A, Side.B).is_crossing is True
    assert Crossing(1, Side.B, Side.A).is_crossing is True
    assert Crossing(1, Side.A, Side.A).is_crossing is False
    assert Crossing(1, Side.A, Side.ON).is_crossing is False
    assert Crossing(1, Side.ON, Side.B).is_crossing is False
