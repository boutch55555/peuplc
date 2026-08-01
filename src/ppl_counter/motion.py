"""Motion-based people detection via background subtraction.

The user observation that drove this module: at a festival entrance, the
camera is fixed and the background is static. Almost everything that moves in
frame is a person. A motion detector is therefore both viewpoint-invariant
(works regardless of camera angle) and effectively a "person detector" for
this use case — with the caveat that it tends to merge people who walk
close together into a single blob.

Pipeline per frame:

  1. Optional low-light normalisation: grayscale + adaptive gamma + blur.
  2. ``cv2.BackgroundSubtractorMOG2`` -> foreground mask (shadows greyed out).
  3. Reject global exposure changes, then denoise with morphology.
  4. Connected components -> bounding boxes filtered by area / aspect ratio.
     Oversized merged groups can optionally be split with watershed.
  5. Feed bboxes into :class:`~ppl_counter.tracking.SimpleTracker` to get
     persistent ``track_id``s.
  6. Emit :class:`~ppl_counter.detector.Detection` +
     :class:`~ppl_counter.counter.TrackedPoint` — identical interface to
     :class:`~ppl_counter.detector.PersonTracker`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

from .counter import TrackedPoint
from .detector import Detection, TrackPointStrategy
from .tracking import Observation, SimpleTracker


@dataclass
class MotionConfig:
    """Tunable parameters for the BGS-based motion detector.

    Defaults are calibrated for a ~720p top-down feed of a festival entrance
    (people occupy roughly 1500-30000 px each). When the source resolution or
    camera mounting changes, ``min_area_px`` and ``max_area_px`` are the
    knobs to tune first.
    """

    history: int = 300
    var_threshold: float = 20.0
    detect_shadows: bool = True

    morph_open_px: int = 3
    morph_close_px: int = 11
    # Number of times the close kernel is applied. More iterations bridge
    # bigger gaps without forcing a huge single kernel, at the cost of CPU.
    morph_close_iter: int = 2

    min_area_px: int = 1000
    max_area_px: int = 50000
    min_aspect: float = 0.2
    max_aspect: float = 5.0

    # Downsample factor for the entire BGS + morph + blob path. 1.0 is
    # native; 0.5 quarters the pixel count for ~4x speedup. ALL the
    # other *_px params stay in frame coordinates: the tracker scales
    # the morph kernel and the blob output internally. Mainly here so
    # 1080p+ portrait streams can hit real-time FPS on CPU.
    process_scale: float = 1.0

    # Dark scenes use a single-channel BGS (faster and immune to chroma noise)
    # plus an adaptive gamma that targets ``low_light_target``. ``auto`` only
    # boosts below ``low_light_threshold``; ``on`` boosts any frame below the
    # target; ``off`` preserves the original colour BGS. Gamma changes are
    # EMA-smoothed after the first frame to resist festival-light flicker.
    low_light_mode: Literal["off", "auto", "on"] = "auto"
    low_light_threshold: float = 50.0
    low_light_target: float = 70.0
    low_light_max_gamma: float = 2.5

    # A camera exposure step can mark almost the entire frame as foreground.
    # Suppress such a frame and teach it to MOG2 quickly instead of spawning
    # a frame-sized person track. Real, local motion remains untouched.
    illumination_guard: bool = True
    illumination_change_threshold: float = 12.0
    max_foreground_ratio: float = 0.65

    # Experimental pure-motion fallback for merged groups. Hybrid mode always
    # keeps an oversized blob for YOLO refinement; motion mode only attempts a
    # watershed split when this is enabled. Failed splits fall back to one
    # observation rather than silently dropping the whole group.
    split_oversized: bool = False

    # Optional ROI mask (uint8, 0=ignore, 255=consider). Set by the caller after
    # construction if needed (e.g. mask out an adjacent street).
    roi_mask: np.ndarray | None = None


_GAMMA_EMA_ALPHA = 0.1
_SPLIT_MAX_MULT = 4.0
_SPLIT_PEAK_RATIO = 0.2


class MotionTracker:
    """Same surface as :class:`~ppl_counter.detector.PersonTracker`."""

    def __init__(
        self,
        config: MotionConfig | None = None,
        tracker: SimpleTracker | None = None,
        point_strategy: TrackPointStrategy | None = None,
    ) -> None:
        self.config = config or MotionConfig()
        self.tracker = tracker or SimpleTracker()
        self.point_strategy = point_strategy or TrackPointStrategy("centroid")
        if self.config.low_light_mode not in {"off", "auto", "on"}:
            raise ValueError(
                "low_light_mode must be one of 'off', 'auto', or 'on'"
            )
        self._bgs = cv2.createBackgroundSubtractorMOG2(
            history=self.config.history,
            varThreshold=self.config.var_threshold,
            detectShadows=self.config.detect_shadows,
        )
        self._gamma = 1.0
        self._gamma_initialized = False
        self._lut: np.ndarray | None = None
        # Morph kernels are specified in frame pixels but applied in the
        # downsampled mask space, so scale them once at build time.
        scale = max(self.config.process_scale, 1e-6)
        eff_open = max(0, round(self.config.morph_open_px * scale))
        eff_close = max(0, round(self.config.morph_close_px * scale))
        self._k_open: np.ndarray | None
        self._k_close: np.ndarray | None
        # A 1-px kernel from MORPH_ELLIPSE is degenerate (no-op); clamp to
        # 3 so the morph step still has some effect after downscaling.
        if eff_open > 0:
            eff_open = max(3, eff_open if eff_open % 2 == 1 else eff_open + 1)
            self._k_open = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (eff_open, eff_open)
            )
        else:
            self._k_open = None
        if eff_close > 0:
            eff_close = max(3, eff_close if eff_close % 2 == 1 else eff_close + 1)
            self._k_close = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (eff_close, eff_close)
            )
        else:
            self._k_close = None
        # Most recent per-frame state, exposed for the diag renderer. We
        # cache rather than recompute because the BGS apply() advances an
        # internal model and is non-idempotent.
        self.last_mask: np.ndarray | None = None
        self.last_raw_observations: list[Observation] = []
        self.last_detections: list[Detection] = []
        self.last_luminance: float | None = None
        self.last_low_light_strength: float = 0.0
        self.last_foreground_ratio: float = 0.0
        self.last_illumination_reset: bool = False
        self._previous_luminance: float | None = None

    @property
    def last_gamma(self) -> float:
        """Gamma boost used by the most recently processed frame."""
        return self._gamma

    def process(self, frame: np.ndarray) -> tuple[list[Detection], list[TrackedPoint]]:
        mask = self._foreground_mask(frame)
        observations = self._observations_from_mask(mask)
        self.last_mask = mask
        self.last_raw_observations = observations
        detections = self.tracker.update(observations)
        self.last_detections = detections
        tracked = [
            TrackedPoint(track_id=det.track_id, point=self.point_strategy.point_for(det))
            for det in detections
        ]
        return detections, tracked

    def latest_mask(self, frame: np.ndarray) -> np.ndarray:
        """Compute (and return) the foreground mask without updating the tracker.

        Both the MOG2 model and low-light EMA are frozen, so diagnostics are
        observational and cannot absorb a stationary person into the model.
        """
        return self._foreground_mask(frame, learn=False, update_state=False)

    # -- internals ------------------------------------------------------------

    def _foreground_mask(
        self,
        frame: np.ndarray,
        *,
        learn: bool = True,
        update_state: bool = True,
    ) -> np.ndarray:
        s = self.config.process_scale
        if s < 1.0:
            h, w = frame.shape[:2]
            small_size = (max(1, round(w * s)), max(1, round(h * s)))
            work = cv2.resize(frame, small_size, interpolation=cv2.INTER_AREA)
        else:
            work = frame
        work, luminance = self._prepare_bgs_frame(work, update_state=update_state)
        previous_luminance = self._previous_luminance
        if update_state:
            self._previous_luminance = luminance
            self.last_luminance = luminance
            self.last_illumination_reset = False

        mask = self._bgs.apply(work, learningRate=-1.0 if learn else 0.0)
        # MOG2 marks shadows as 127. Keep only definite foreground.
        _, mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)
        foreground_ratio = float(cv2.countNonZero(mask)) / float(mask.size)
        if update_state:
            self.last_foreground_ratio = foreground_ratio

        # A sudden brightness change plus a mostly-foreground mask is a
        # camera/lighting event, not a person. Apply the frame once more with
        # a high learning rate so the model recovers immediately, and emit an
        # empty mask for this single frame. We deliberately require both
        # conditions: a crowd may cover much of the image, while a flashlight
        # may change brightness locally; neither alone should be discarded.
        brightness_jump = (
            previous_luminance is not None
            and abs(luminance - previous_luminance)
            >= self.config.illumination_change_threshold
        )
        if (
            learn
            and update_state
            and self.config.illumination_guard
            and brightness_jump
            and foreground_ratio >= self.config.max_foreground_ratio
        ):
            self._bgs.apply(work, learningRate=0.5)
            mask.fill(0)
            self.last_illumination_reset = True

        if self._k_open is not None:
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._k_open, iterations=1)
        if self._k_close is not None:
            mask = cv2.morphologyEx(
                mask,
                cv2.MORPH_CLOSE,
                self._k_close,
                iterations=max(1, self.config.morph_close_iter),
            )
        if self.config.roi_mask is not None:
            # roi_mask is in mask coordinates; if the caller supplies a
            # frame-space mask we resize lazily to match.
            if self.config.roi_mask.shape[:2] != mask.shape[:2]:
                roi = cv2.resize(
                    self.config.roi_mask,
                    (mask.shape[1], mask.shape[0]),
                    interpolation=cv2.INTER_NEAREST,
                )
            else:
                roi = self.config.roi_mask
            mask = cv2.bitwise_and(mask, roi)
        return mask

    def _prepare_bgs_frame(
        self, frame: np.ndarray, *, update_state: bool = True
    ) -> tuple[np.ndarray, float]:
        """Return a low-light-stabilised frame and its raw median luminance.

        The luminance estimate is computed on a tiny area-resampled image;
        this is both robust to a person occupying a small region and much
        cheaper than taking the median of a full 1080p frame.
        """
        # Decide whether correction is needed from a 64x64 sample first. On a
        # bright frame this avoids converting the entire image to grayscale.
        if frame.shape[0] * frame.shape[1] > 64 * 64:
            sample_input = cv2.resize(
                frame, (64, 64), interpolation=cv2.INTER_AREA
            )
        else:
            sample_input = frame
        if sample_input.ndim == 2:
            sample = sample_input
        elif sample_input.shape[2] == 4:
            sample = cv2.cvtColor(sample_input, cv2.COLOR_BGRA2GRAY)
        else:
            sample = cv2.cvtColor(sample_input, cv2.COLOR_BGR2GRAY)
        luminance = float(np.median(sample.astype(np.float32, copy=False)))

        if self.config.low_light_mode == "off":
            if update_state:
                self._gamma = 1.0
                self._gamma_initialized = True
                self._lut = None
                self.last_low_light_strength = 0.0
            return frame, luminance

        if frame.ndim == 2:
            gray = frame
        elif frame.shape[2] == 4:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
        else:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        desired_gamma = self._desired_gamma(luminance)
        if update_state:
            if self._gamma_initialized:
                self._gamma += _GAMMA_EMA_ALPHA * (desired_gamma - self._gamma)
            else:
                # Start at the correct exposure immediately; only subsequent
                # changes need smoothing.
                self._gamma = desired_gamma
                self._gamma_initialized = True
            if abs(self._gamma - 1.0) < 0.02:
                self._gamma = 1.0
            gamma = self._gamma
            self._lut = self._gamma_lut(gamma) if gamma > 1.0 else None
            max_gamma = max(1.0, float(self.config.low_light_max_gamma))
            self.last_low_light_strength = (
                (gamma - 1.0) / (max_gamma - 1.0) if max_gamma > 1.0 else 0.0
            )
            lut = self._lut
        else:
            gamma = self._gamma if self._gamma_initialized else desired_gamma
            lut = self._lut if self._gamma_initialized else self._gamma_lut(gamma)

        if lut is not None:
            gray = cv2.LUT(gray, lut)
        return cv2.GaussianBlur(gray, (3, 3), 0), luminance

    def _desired_gamma(self, luminance: float) -> float:
        mode = self.config.low_light_mode
        if mode == "auto" and luminance >= self.config.low_light_threshold:
            return 1.0
        target = min(254.0, max(1.0, float(self.config.low_light_target)))
        if luminance >= target:
            return 1.0
        if luminance <= 0.0:
            return max(1.0, float(self.config.low_light_max_gamma))
        desired = math.log(luminance / 255.0) / math.log(target / 255.0)
        return min(
            max(1.0, desired),
            max(1.0, float(self.config.low_light_max_gamma)),
        )

    @staticmethod
    def _gamma_lut(gamma: float) -> np.ndarray | None:
        if gamma <= 1.0:
            return None
        values = np.arange(256, dtype=np.float32) / 255.0
        return np.clip(
            np.power(values, 1.0 / gamma) * 255.0, 0.0, 255.0
        ).astype(np.uint8)

    def _observations_from_mask(
        self, mask: np.ndarray, *, keep_oversized: bool = False
    ) -> list[Observation]:
        n_labels, labels, stats, _centroids = cv2.connectedComponentsWithStats(
            mask, connectivity=8
        )
        cfg = self.config
        # Inverse scale that maps mask coords back to frame coords. When
        # process_scale=1.0 these are no-ops (inv=1.0, inv_area=1.0).
        s = max(cfg.process_scale, 1e-6)
        inv = 1.0 / s
        inv_area = inv * inv
        # x, y, w, h, area, relaxed-size/aspect-filter
        boxes: list[tuple[int, int, int, int, int, bool]] = []
        for i in range(1, n_labels):  # skip background label 0
            x, y, w, h, area = stats[i]
            # Compare to frame-space thresholds; downsampling shrinks
            # both bbox and area by exactly s² so we just rescale once.
            frame_area = float(area) * inv_area
            if frame_area < cfg.min_area_px:
                continue
            if frame_area > cfg.max_area_px:
                if frame_area > _SPLIT_MAX_MULT * cfg.max_area_px:
                    continue
                if keep_oversized:
                    # Hybrid mode needs the whole group so its ambiguity gate
                    # can route it to YOLO rather than dropping it first.
                    boxes.append((x, y, w, h, area, True))
                    continue
                if not cfg.split_oversized:
                    continue
                comp = np.where(
                    labels[y : y + h, x : x + w] == i,
                    np.uint8(255),
                    np.uint8(0),
                )
                parts = self._split_blob(comp)
                valid_parts = [
                    (x + px, y + py, pw, ph, parea, False)
                    for px, py, pw, ph, parea in parts
                    if self._box_is_person(pw, ph, float(parea) * inv_area)
                ]
                if len(valid_parts) >= 2:
                    boxes.extend(valid_parts)
                else:
                    # Counting a merged group as one is safer than silently
                    # turning confirmed motion into zero people.
                    boxes.append((x, y, w, h, area, True))
                continue
            boxes.append((x, y, w, h, area, False))

        out: list[Observation] = []
        for x, y, w, h, area, relaxed in boxes:
            frame_area = float(area) * inv_area
            aspect = w / max(h, 1)  # ratio is scale-invariant
            if not relaxed and (aspect < cfg.min_aspect or aspect > cfg.max_aspect):
                continue
            out.append(
                Observation(
                    x1=float(x) * inv,
                    y1=float(y) * inv,
                    x2=float(x + w) * inv,
                    y2=float(y + h) * inv,
                    confidence=min(1.0, frame_area / float(cfg.max_area_px)),
                    class_id=0,
                )
            )
        return out

    def _box_is_person(self, w: int, h: int, frame_area: float) -> bool:
        aspect = w / max(h, 1)
        return (
            self.config.min_area_px <= frame_area <= self.config.max_area_px
            and self.config.min_aspect <= aspect <= self.config.max_aspect
        )

    @staticmethod
    def _split_blob(comp: np.ndarray) -> list[tuple[int, int, int, int, int]]:
        """Watershed an oversized component using scale-tolerant local peaks."""
        # connectedComponents gives us a tight crop whose foreground touches
        # its edges. Pad it explicitly: distanceTransform otherwise treats
        # those edges as foreground extending beyond the array and invents
        # huge corner peaks.
        padded = cv2.copyMakeBorder(comp, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
        dist = cv2.distanceTransform(padded, cv2.DIST_L2, 3)
        peak = float(dist.max())
        if peak <= 0.0:
            return []
        neighbourhood = cv2.dilate(dist, np.ones((3, 3), dtype=np.uint8))
        local_peaks = (dist >= neighbourhood - 1e-6) & (
            dist >= max(2.0, _SPLIT_PEAK_RATIO * peak)
        )
        n_seeds, markers = cv2.connectedComponents(local_peaks.astype(np.uint8))
        if n_seeds <= 2:
            return []
        markers += 1
        markers[(padded > 0) & ~local_peaks] = 0
        cv2.watershed(cv2.cvtColor(padded, cv2.COLOR_GRAY2BGR), markers)
        parts: list[tuple[int, int, int, int, int]] = []
        for label in range(2, n_seeds + 1):
            ys, xs = np.nonzero(markers == label)
            if xs.size == 0:
                continue
            # Remove the synthetic one-pixel border from output coordinates.
            x1 = max(0, int(xs.min()) - 1)
            x2 = min(comp.shape[1] - 1, int(xs.max()) - 1)
            y1 = max(0, int(ys.min()) - 1)
            y2 = min(comp.shape[0] - 1, int(ys.max()) - 1)
            parts.append((x1, y1, x2 - x1 + 1, y2 - y1 + 1, int(xs.size)))
        return parts if len(parts) >= 2 else []
