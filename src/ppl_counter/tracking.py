"""Generic single-object tracker — detector-agnostic.

The tracker takes a stream of ``Observation`` (bbox-only, no ID) per frame and
returns matched :class:`~ppl_counter.detector.Detection` objects with stable
``track_id``s across frames.

Algorithm: global lowest-cost greedy matching with distance and IoU gates,
plus the standard hit/miss counters used in tracking-by-detection systems
(SORT-style).

Why not ByteTrack? Ultralytics' ByteTrack is wired into ``model.track`` and
expects YOLO outputs. For our motion-based detector we have plain bboxes from
``cv2.connectedComponentsWithStats``, so we need a separate tracker. Greedy
matching is sufficient at the densities we expect at a festival entrance
(< ~15 people in frame at once).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from .detector import Detection


class Observation(NamedTuple):
    """A bbox-only detection from a frame, awaiting track id assignment."""

    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float = 1.0
    class_id: int = -1

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2.0

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0


@dataclass(slots=True)
class _Track:
    track_id: int
    cx: float
    cy: float
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    class_id: int
    hits: int = 1
    miss: int = 0
    confirmed: bool = False


def _iou(
    ax1: float, ay1: float, ax2: float, ay2: float,
    bx1: float, by1: float, bx2: float, by2: float,
) -> float:
    """IoU of two axis-aligned bounding boxes. Returns 0 for empty intersection."""
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter == 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


@dataclass
class SimpleTracker:
    """Greedy tracker combining IoU and centroid distance.

    Matching cost is ``(1 - IoU) + λ * (distance / max_match_distance_px)``,
    and a candidate is only considered if it satisfies BOTH gates:

    * centroid distance < ``max_match_distance_px``
    * IoU >= ``min_iou``

    The IoU gate is what prevents the classic "identity swap" failure mode
    where a track jumps from one blob to a freshly-spawned, geometrically
    unrelated blob just because the centroids happen to be close.

    Parameters
    ----------
    max_match_distance_px
        Centroid distance gate (and normalization for the cost).
    min_iou
        Minimum bbox IoU to accept a match. 0 disables the IoU gate (back to
        pure centroid matching). 0.1 is a good default for motion blobs that
        shift shape between frames.
    iou_weight, distance_weight
        Cost weights. Defaults bias toward IoU (shape-consistent matching) but
        keep distance as a tiebreaker.
    max_miss_frames
        Drop a track after this many consecutive unmatched updates.
    min_hits_to_confirm
        Frames a new track must accumulate before it's emitted to consumers.
    """

    max_match_distance_px: float = 80.0
    min_iou: float = 0.1
    iou_weight: float = 1.0
    distance_weight: float = 0.5
    max_miss_frames: int = 30
    min_hits_to_confirm: int = 3
    _tracks: list[_Track] = field(default_factory=list)
    _next_id: int = 1

    def update(self, observations: list[Observation]) -> list[Detection]:
        """Match ``observations`` to existing tracks; return confirmed detections."""
        # Build every valid pair, then claim pairs from lowest to highest
        # cost. The old per-track loop let the first track steal an
        # observation that was the *only* valid match for a later track,
        # causing avoidable ID churn at crossings. Global greedy keeps the
        # implementation dependency-free while removing that ordering bias.
        candidates: list[tuple[float, int, int]] = []
        for track_i, tr in enumerate(self._tracks):
            for obs_i, obs in enumerate(observations):
                dx = tr.cx - obs.cx
                dy = tr.cy - obs.cy
                dist = (dx * dx + dy * dy) ** 0.5
                if dist >= self.max_match_distance_px:
                    continue
                iou = _iou(
                    tr.x1, tr.y1, tr.x2, tr.y2,
                    obs.x1, obs.y1, obs.x2, obs.y2,
                )
                if iou < self.min_iou:
                    continue
                cost = (
                    self.iou_weight * (1.0 - iou)
                    + self.distance_weight * (dist / self.max_match_distance_px)
                )
                candidates.append((cost, track_i, obs_i))

        matched_tracks: set[int] = set()
        matched_observations: set[int] = set()
        for _cost, track_i, obs_i in sorted(candidates):
            if track_i in matched_tracks or obs_i in matched_observations:
                continue
            tr = self._tracks[track_i]
            obs = observations[obs_i]
            tr.cx, tr.cy = obs.cx, obs.cy
            tr.x1, tr.y1, tr.x2, tr.y2 = obs.x1, obs.y1, obs.x2, obs.y2
            tr.confidence = obs.confidence
            tr.class_id = obs.class_id
            tr.hits += 1
            tr.miss = 0
            if not tr.confirmed and tr.hits >= self.min_hits_to_confirm:
                tr.confirmed = True
            matched_tracks.add(track_i)
            matched_observations.add(obs_i)

        for track_i, tr in enumerate(self._tracks):
            if track_i not in matched_tracks:
                tr.miss += 1

        # Spawn new tracks for unmatched observations.
        for j, obs in enumerate(observations):
            if j in matched_observations:
                continue
            self._tracks.append(
                _Track(
                    track_id=self._next_id,
                    cx=obs.cx,
                    cy=obs.cy,
                    x1=obs.x1,
                    y1=obs.y1,
                    x2=obs.x2,
                    y2=obs.y2,
                    confidence=obs.confidence,
                    class_id=obs.class_id,
                    confirmed=self.min_hits_to_confirm <= 1,
                )
            )
            self._next_id += 1

        # Drop stale tracks.
        self._tracks = [t for t in self._tracks if t.miss <= self.max_miss_frames]

        # Emit only confirmed tracks as Detections this frame.
        out: list[Detection] = []
        for tr in self._tracks:
            if not tr.confirmed or tr.miss > 0:
                # Skip tracks that didn't match this frame (we don't extrapolate).
                continue
            out.append(
                Detection(
                    track_id=tr.track_id,
                    x1=tr.x1,
                    y1=tr.y1,
                    x2=tr.x2,
                    y2=tr.y2,
                    confidence=tr.confidence,
                    class_id=tr.class_id,
                )
            )
        return out

    def reset(self) -> None:
        self._tracks.clear()
        self._next_id = 1
