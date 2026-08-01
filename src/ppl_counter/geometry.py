"""Geometry primitives for line crossing detection.

The module is deliberately tiny and pure (no OpenCV / NumPy required at the
class boundary) so that the line-crossing logic can be unit tested without a
display, GPU, or model.

Coordinate convention
---------------------
Image coordinates: x increases to the right, y increases downward.

A line is defined by an ordered pair (P1, P2). For any point P, the signed
cross product

    cross = (P2.x - P1.x) * (P.y - P1.y) - (P2.y - P1.y) * (P.x - P1.x)

splits the plane in two halves. We expose this as a ``Side`` enum:

    * ``Side.A``   -> ``cross > 0``  (right of the directed line in image coords)
    * ``Side.B``   -> ``cross < 0``  (left of the directed line in image coords)
    * ``Side.ON``  -> ``cross == 0`` within tolerance, used as "not yet decided"

When a tracked centroid transitions from one side to the other, the direction
of the crossing is unambiguous: ``A -> B`` or ``B -> A``. The mapping to
human-readable labels ("entrants" / "sortants", "gauche" / "droite") is left to
the caller via :class:`Line.labels`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple


class Point(NamedTuple):
    """A 2D point in image coordinates (x right, y down)."""

    x: float
    y: float


class Side(Enum):
    """Which half-plane a point lies in relative to a directed line."""

    A = 1  # cross product > 0 (right of the directed line in image coords)
    B = -1  # cross product < 0 (left of the directed line in image coords)
    ON = 0  # on the line within tolerance


@dataclass(frozen=True)
class SideLabels:
    """Human-readable labels for each side of a line.

    The defaults are intentionally direction-agnostic ("a" / "b"). Callers map
    these to domain-specific terms (e.g. "in" / "out", "left" / "right").
    """

    a: str = "a"
    b: str = "b"


@dataclass(frozen=True)
class Line:
    """A directed line segment used as a counting tripwire.

    ``p1`` and ``p2`` are in absolute image pixels. The direction matters: the
    cross product sign depends on the order of the endpoints. See module
    docstring for the convention.
    """

    p1: Point
    p2: Point
    labels: SideLabels = field(default_factory=SideLabels)

    def side(self, point: Point, tolerance: float = 1e-6) -> Side:
        """Return which side ``point`` lies on."""
        cross = (self.p2.x - self.p1.x) * (point.y - self.p1.y) - (
            self.p2.y - self.p1.y
        ) * (point.x - self.p1.x)
        if cross > tolerance:
            return Side.A
        if cross < -tolerance:
            return Side.B
        return Side.ON

    def signed_distance(self, point: Point) -> float:
        """Signed perpendicular distance from ``point`` to the line.

        The sign matches :meth:`side`: positive on side A, negative on side B.
        Useful as a "confidence" margin to avoid counting jitter right at the
        line.
        """
        dx = self.p2.x - self.p1.x
        dy = self.p2.y - self.p1.y
        length = (dx * dx + dy * dy) ** 0.5
        if length == 0:
            raise ValueError("Line has zero length (p1 == p2).")
        cross = dx * (point.y - self.p1.y) - dy * (point.x - self.p1.x)
        return cross / length


class Crossing(NamedTuple):
    """Outcome of a single track update: did it cross the line, and which way?"""

    track_id: int
    from_side: Side
    to_side: Side

    @property
    def is_crossing(self) -> bool:
        return (
            self.from_side is not Side.ON
            and self.to_side is not Side.ON
            and self.from_side is not self.to_side
        )
