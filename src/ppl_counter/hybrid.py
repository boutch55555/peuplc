"""Hybrid motion + YOLO detector.

Problem
-------
The cheap :class:`~ppl_counter.motion.MotionTracker` works great on a fixed
camera until people start walking shoulder-to-shoulder: their silhouettes
merge into a single big foreground blob, and we count them as one. The
expensive :class:`~ppl_counter.detector.PersonTracker` (YOLO on every full
frame) solves this but burns ~30 ms / frame on the deployed GPU, every
frame, every stream — too costly to scale to a dozen entrances.

Approach
--------
Run motion as the primary signal. For each blob, ask "could this be more
than one person?":

* area exceeds ``hybrid.ambiguous_area_px`` (oversized blob), OR
* width/height ratio exceeds ``hybrid.ambiguous_aspect`` (wide blob suggesting
  side-by-side bodies).

If yes → crop the blob (with a small padding) and run YOLO on the crop only.
The detector returns N person bboxes in crop-local coordinates which we
translate back to frame space and feed to :class:`SimpleTracker` like any
other observation. Multiple ambiguous blobs in the same frame are passed
to YOLO as a single batched ``predict`` call to amortise overhead.

If YOLO returns nothing on an ambiguous blob, we fall back to the original
blob as a single observation (controlled by ``fallback_to_motion``): the
counter is biased toward recall — better to miss the "this was actually 3
people" split than to drop the blob entirely.

Performance budget
------------------
On a 720p stream at ~12 FPS with 0-2 ambiguous blobs / frame:

* motion path alone: ~3 ms / frame on CPU
* hybrid path: motion (~3 ms) + crop preproc + 1 batched YOLO call on
  small crops (~5-10 ms on RTX 5000) = ~8-15 ms / frame
* full-frame YOLO: ~30 ms / frame

In practice a busy entrance triggers refinement on roughly 10-20 % of
frames, so the average is much closer to the motion-alone number.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import cv2
import numpy as np
from loguru import logger

from .counter import TrackedPoint
from .detector import PERSON_CLASS_ID, Detection, TrackPointStrategy
from .motion import MotionConfig, MotionTracker
from .tracking import Observation, SimpleTracker

if TYPE_CHECKING:
    from ultralytics import YOLO


class HybridConfig:
    """Runtime params for the hybrid tracker (plain class so it stays
    importable without pydantic in tests).

    See :class:`ppl_counter.config.HybridParams` for the dashboard-facing
    schema with documentation and defaults.
    """

    __slots__ = (
        "ambiguous_area_px",
        "ambiguous_aspect",
        "crop_padding_px",
        "fallback_to_motion",
        "yolo_conf",
        "yolo_imgsz",
    )

    def __init__(
        self,
        ambiguous_area_px: int = 6000,
        ambiguous_aspect: float = 2.5,
        crop_padding_px: int = 24,
        yolo_conf: float = 0.20,
        yolo_imgsz: int = 320,
        fallback_to_motion: bool = True,
    ) -> None:
        self.ambiguous_area_px = ambiguous_area_px
        self.ambiguous_aspect = ambiguous_aspect
        self.crop_padding_px = crop_padding_px
        self.yolo_conf = yolo_conf
        self.yolo_imgsz = yolo_imgsz
        self.fallback_to_motion = fallback_to_motion


class HybridTracker(MotionTracker):
    """Motion-first, YOLO-refine-on-ambiguous-blobs people tracker.

    Inherits :class:`MotionTracker`'s background-subtraction machinery to
    avoid duplicating the masking / morphology / blob-extraction code,
    then overrides :py:meth:`process` to interpose a refinement step.

    Parameters
    ----------
    motion_config
        Identical to the standalone :class:`MotionTracker`.
    hybrid_config
        Triggers + YOLO inference budget. See :class:`HybridConfig`.
    yolo_model_path, yolo_device, yolo_half
        Match the YOLO loader of :class:`PersonTracker`. The model is
        loaded lazily on the first ambiguous frame so worker startup
        stays cheap when no group ever shows up.
    yolo_factory
        Override for tests: a callable returning a "model-like" object
        with a ``predict(images, **kwargs)`` method that returns a list
        of results (one per image). The default loads ``ultralytics.YOLO``.
    """

    def __init__(
        self,
        motion_config: MotionConfig | None = None,
        hybrid_config: HybridConfig | None = None,
        tracker: SimpleTracker | None = None,
        point_strategy: TrackPointStrategy | None = None,
        *,
        yolo_model_path: str = "yolo11n.pt",
        yolo_device: str | None = None,
        yolo_half: bool = False,
        yolo_factory: Callable[[], object] | None = None,
    ) -> None:
        super().__init__(
            config=motion_config,
            tracker=tracker,
            point_strategy=point_strategy,
        )
        self.hybrid_config = hybrid_config or HybridConfig()
        self._yolo_model_path = yolo_model_path
        self._yolo_device = yolo_device
        self._yolo_half = yolo_half
        self._yolo_factory = yolo_factory
        self._yolo: object | None = None
        # Stats useful for tuning / dashboarding the trigger rate.
        self.last_refine_calls: int = 0
        self.last_refine_blobs: int = 0
        self.last_refine_yields: int = 0
        # Diag surface: which raw blobs were considered ambiguous this
        # frame, and the YOLO-yielded sub-detections in frame coords. The
        # diag renderer paints them differently from "normal" motion blobs
        # so the operator can see where the hybrid pipeline kicked in.
        self.last_ambiguous_indices: set[int] = set()
        self.last_yolo_subs: list[tuple[float, float, float, float, float]] = []

    # -- public API ---------------------------------------------------------

    def process(self, frame: np.ndarray) -> tuple[list[Detection], list[TrackedPoint]]:
        mask = self._foreground_mask(frame)
        # Keep oversized groups intact so the ambiguity gate can refine them
        # with YOLO. The standalone motion path may watershed-split instead.
        raw = self._observations_from_mask(mask, keep_oversized=True)
        self.last_mask = mask
        self.last_raw_observations = raw
        refined = self._refine(frame, raw)
        detections = self.tracker.update(refined)
        self.last_detections = detections
        tracked = [
            TrackedPoint(track_id=det.track_id, point=self.point_strategy.point_for(det))
            for det in detections
        ]
        return detections, tracked

    # -- internals ----------------------------------------------------------

    def _is_ambiguous(self, obs: Observation) -> bool:
        w = obs.x2 - obs.x1
        h = obs.y2 - obs.y1
        area = w * h
        if area >= self.hybrid_config.ambiguous_area_px:
            return True
        return h > 0 and (w / h) >= self.hybrid_config.ambiguous_aspect

    def _refine(
        self, frame: np.ndarray, raw: list[Observation]
    ) -> list[Observation]:
        """Replace ambiguous blobs with YOLO sub-detections, leave the rest."""
        # Reset per-frame diag state.
        self.last_ambiguous_indices = set()
        self.last_yolo_subs = []

        if not raw:
            self.last_refine_calls = 0
            self.last_refine_blobs = 0
            self.last_refine_yields = 0
            return raw

        h_frame, w_frame = frame.shape[:2]
        pad = self.hybrid_config.crop_padding_px
        ambiguous: list[tuple[int, tuple[int, int, int, int]]] = []
        crops: list[np.ndarray] = []

        for i, obs in enumerate(raw):
            if not self._is_ambiguous(obs):
                continue
            # Pad and clamp the crop to frame bounds.
            x1 = max(0, int(obs.x1) - pad)
            y1 = max(0, int(obs.y1) - pad)
            x2 = min(w_frame, int(obs.x2) + pad)
            y2 = min(h_frame, int(obs.y2) + pad)
            if x2 <= x1 or y2 <= y1:
                # Degenerate crop (blob touches a corner with zero margin).
                # Keep the original obs and move on.
                continue
            ambiguous.append((i, (x1, y1, x2, y2)))
            crop = frame[y1:y2, x1:x2]
            # Use the same adaptive gamma as the motion path, but retain the
            # crop's colour channels for YOLO.
            if self._lut is not None:
                crop = cv2.LUT(crop, self._lut)
            crops.append(crop)
            self.last_ambiguous_indices.add(i)

        self.last_refine_blobs = len(ambiguous)

        if not crops:
            self.last_refine_calls = 0
            self.last_refine_yields = 0
            return raw

        # One batched YOLO call for all ambiguous crops this frame.
        per_crop = self._predict_persons(crops)
        self.last_refine_calls = 1
        self.last_refine_yields = sum(len(s) for s in per_crop)

        # Build the refined observation list, preserving order of the
        # non-ambiguous obs and substituting each ambiguous one with its
        # sub-detections (or the original blob if YOLO found nothing).
        amb_idx_to_subs = {
            ambiguous[k][0]: (ambiguous[k][1], per_crop[k])
            for k in range(len(ambiguous))
        }
        out: list[Observation] = []
        for i, obs in enumerate(raw):
            if i not in amb_idx_to_subs:
                out.append(obs)
                continue
            (cx1, cy1, _, _), subs = amb_idx_to_subs[i]
            if not subs and self.hybrid_config.fallback_to_motion:
                # YOLO came back empty: trust motion. Counting one person
                # is closer to the truth than counting zero for a clearly
                # moving silhouette.
                out.append(obs)
                continue
            for sx1, sy1, sx2, sy2, conf in subs:
                fx1, fy1 = cx1 + float(sx1), cy1 + float(sy1)
                fx2, fy2 = cx1 + float(sx2), cy1 + float(sy2)
                self.last_yolo_subs.append((fx1, fy1, fx2, fy2, float(conf)))
                out.append(
                    Observation(
                        x1=fx1,
                        y1=fy1,
                        x2=fx2,
                        y2=fy2,
                        confidence=float(conf),
                        class_id=PERSON_CLASS_ID,
                    )
                )
        return out

    def _predict_persons(
        self, crops: list[np.ndarray]
    ) -> list[list[tuple[float, float, float, float, float]]]:
        """Run YOLO on a batch of BGR crops; return per-crop person bboxes."""
        model = self._ensure_model()
        if model is None:
            # Model failed to load (typically because ultralytics isn't
            # installed in this environment). Behave as if YOLO returned
            # nothing for every crop, so the fallback-to-motion path
            # kicks in and we degrade gracefully to pure-motion counting.
            return [[] for _ in crops]
        results = model.predict(
            crops,
            classes=[PERSON_CLASS_ID],
            conf=self.hybrid_config.yolo_conf,
            imgsz=self.hybrid_config.yolo_imgsz,
            device=self._yolo_device,
            half=self._yolo_half,
            verbose=False,
        )
        out: list[list[tuple[float, float, float, float, float]]] = []
        for r in results:
            boxes = getattr(r, "boxes", None)
            if boxes is None or len(boxes) == 0:
                out.append([])
                continue
            xyxy = boxes.xyxy.cpu().numpy() if hasattr(boxes.xyxy, "cpu") else np.asarray(boxes.xyxy)
            confs = boxes.conf.cpu().numpy() if hasattr(boxes.conf, "cpu") else np.asarray(boxes.conf)
            sub: list[tuple[float, float, float, float, float]] = []
            for (x1, y1, x2, y2), c in zip(xyxy, confs, strict=False):
                sub.append((float(x1), float(y1), float(x2), float(y2), float(c)))
            out.append(sub)
        return out

    def _ensure_model(self) -> YOLO | None:
        if self._yolo is not None:
            return self._yolo  # type: ignore[return-value]
        try:
            if self._yolo_factory is not None:
                self._yolo = self._yolo_factory()
            else:
                # Lazy import: tests + CPU-only environments don't pay the
                # ultralytics startup cost unless they actually need YOLO.
                from ultralytics import YOLO

                logger.info(
                    "loading YOLO for hybrid tracker: model={} device={}",
                    self._yolo_model_path, self._yolo_device,
                )
                self._yolo = YOLO(self._yolo_model_path)
        except Exception:
            logger.exception(
                "YOLO model failed to load — hybrid tracker will degrade to "
                "pure-motion counting (no ambiguous-blob refinement)."
            )
            self._yolo = None
        return self._yolo  # type: ignore[return-value]
