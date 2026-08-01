"""Detection + tracking wrapper around Ultralytics YOLO.

We use Ultralytics' built-in ``model.track`` API which combines the detector
with a tracker (ByteTrack by default) and assigns persistent ids across frames.
That spares us from gluing a separate tracker on top of bare detections.

The wrapper exposes a small, typed surface so the rest of the codebase never
has to import ``ultralytics`` directly. This also keeps ``counter`` /
``geometry`` testable without a GPU.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from .counter import TrackedPoint
from .geometry import Point

if TYPE_CHECKING:
    from ultralytics import YOLO


# COCO class id for "person".
PERSON_CLASS_ID: int = 0


def _to_numpy(value: Any) -> np.ndarray:
    """Convert a torch tensor (CPU or CUDA) or an ndarray to NumPy."""
    if hasattr(value, "cpu"):
        return value.cpu().numpy()
    return np.asarray(value)


@dataclass
class Detection:
    """A single detection in a frame, with bounding box and tracking id.

    Coordinates are absolute image pixels (top-left origin).
    """

    track_id: int
    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    class_id: int

    @property
    def centroid(self) -> Point:
        return Point((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    @property
    def bottom_center(self) -> Point:
        """Foot point of the bounding box.

        For a side / oblique camera angle this is closer to the person's
        ground position than the centroid. For a strict top-down view the
        centroid is usually better.
        """
        return Point((self.x1 + self.x2) / 2.0, self.y2)


@dataclass
class TrackPointStrategy:
    """How to derive the tracked point from a detection bounding box.

    * ``"centroid"`` — middle of the bbox. Preferred for zenithal views where
      the camera looks straight down on heads.
    * ``"bottom"`` — middle of the bottom edge. Better for oblique angles
      where the foot point aligns with the ground.
    """

    name: str = "centroid"

    def point_for(self, det: Detection) -> Point:
        if self.name == "centroid":
            return det.centroid
        if self.name == "bottom":
            return det.bottom_center
        raise ValueError(f"Unknown track point strategy: {self.name!r}")


class PersonTracker:
    """YOLO + ByteTrack wrapper that emits :class:`TrackedPoint` per frame.

    The model and tracker config are loaded lazily on first use so that
    importing this module is cheap (helpful for CLI ``--help`` and tests).
    """

    def __init__(
        self,
        model_path: str | Path = "yolo11n.pt",
        device: str | None = None,
        imgsz: int = 960,
        conf: float = 0.35,
        iou: float = 0.5,
        tracker: str = "bytetrack.yaml",
        point_strategy: TrackPointStrategy | None = None,
        classes: tuple[int, ...] = (PERSON_CLASS_ID,),
        half: bool = False,
        verbose: bool = False,
    ) -> None:
        self.model_path = Path(model_path) if isinstance(model_path, Path) else model_path
        self.device = device
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.tracker = tracker
        self.classes = list(classes)
        self.half = half
        self.verbose = verbose
        self.point_strategy = point_strategy or TrackPointStrategy("centroid")
        self._model: YOLO | None = None
        # Diag surface: most recent detections cached for the diag renderer.
        # Mirrors the same attribute on MotionTracker / HybridTracker so the
        # renderer can read uniformly regardless of method.
        self.last_detections: list[Detection] = []

    @property
    def model(self) -> YOLO:
        if self._model is None:
            # Lazy import keeps non-GPU code paths cheap.
            from ultralytics import YOLO

            self._model = YOLO(str(self.model_path))
        return self._model

    def process(self, frame: np.ndarray) -> tuple[list[Detection], list[TrackedPoint]]:
        """Run detection + tracking on a single BGR frame (OpenCV format).

        Returns both the raw detections (useful for drawing bounding boxes)
        and the list of :class:`TrackedPoint` ready to feed into
        :class:`~ppl_counter.counter.LineCounter`.
        """
        results = self.model.track(
            frame,
            persist=True,
            classes=self.classes,
            imgsz=self.imgsz,
            conf=self.conf,
            iou=self.iou,
            tracker=self.tracker,
            device=self.device,
            half=self.half,
            verbose=self.verbose,
        )

        detections: list[Detection] = []
        tracked: list[TrackedPoint] = []

        if not results:
            self.last_detections = detections
            return detections, tracked

        result = results[0]
        boxes = result.boxes
        if boxes is None or boxes.id is None:
            self.last_detections = detections
            return detections, tracked

        # Ultralytics annotations admit both tensors and NumPy arrays.
        xyxy = _to_numpy(boxes.xyxy)
        ids = _to_numpy(boxes.id).astype(int)
        confs = _to_numpy(boxes.conf)
        cls = _to_numpy(boxes.cls).astype(int)

        for (x1, y1, x2, y2), tid, c, k in zip(xyxy, ids, confs, cls, strict=False):
            det = Detection(
                track_id=int(tid),
                x1=float(x1),
                y1=float(y1),
                x2=float(x2),
                y2=float(y2),
                confidence=float(c),
                class_id=int(k),
            )
            detections.append(det)
            tracked.append(
                TrackedPoint(track_id=det.track_id, point=self.point_strategy.point_for(det))
            )

        self.last_detections = detections
        return detections, tracked
