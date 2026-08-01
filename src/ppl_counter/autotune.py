"""Derive motion + hybrid tuning from a single ``mount_height_m`` value.

Background
----------
Tuning the motion detector by hand is annoying: you have to think about
how many pixels a person's silhouette spans, how much CPU the
morphology will burn, how the area thresholds interact with grouping,
etc. — and *every one of those numbers* changes when the camera is
moved up or down by a meter.

The operator only really cares about one physical variable: how high
the camera is mounted above the floor. Everything else can be derived
from that height + the source's known pixel dimensions.

Model
-----
We assume:

* Adult silhouette diameter, viewed top-down, ≈ 0.5 m.
* Phone-class horizontal FOV ≈ 60°, so the floor patch the camera
  sees is roughly ``2 * H * tan(30°) ≈ 1.15 * H`` meters wide.
* Frame coverage uses the full sensor (no cropping).

Then the silhouette's apparent area in pixels is roughly
``K * frame_w * frame_h / H^2`` with ``K`` calibrated empirically from
a known sample (a 1.5 m close-up of a single person fills about
150 kpx² on a 1080x1920 portrait clip → K ≈ 0.16).

Every downstream knob is a fixed multiple of this typical area or of
its square root (diameter). The result is "close enough" — the diag
panel lets the operator nudge knobs after the fact if they want.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .config import HybridParams, MotionParams

# Empirical calibration: at H=1.5 m on a 1080x1920 portrait clip a
# single person silhouette covers ~150 kpx². Plugging into
# K * 1080 * 1920 / 1.5^2 = 150000 gives K ≈ 0.16. Tune this with new
# ground-truth observations if the model drifts.
_AREA_K: float = 0.16

# Process-scale cutoffs based on absolute pixel count. The intuition:
# CPU motion processing on 2 Mpx frames is ~50 ms (~20 FPS) at full
# resolution; halving the linear scale quarters the pixel count and
# gets us back near real-time. Below 1 Mpx full resolution is fine.
_PROCESS_SCALE_TIERS: tuple[tuple[float, float], ...] = (
    (200_000.0, 0.33),  # gigantic silhouettes -> aggressive downsample
    (80_000.0, 0.5),    # large silhouettes -> half-res
    (0.0, 1.0),         # default: native resolution
)


@dataclass(frozen=True)
class AutotunedParams:
    """The output of :func:`derive_params` — both blocks plus a few
    summary stats useful for the dashboard's "what did autotune do?"
    preview panel.
    """

    motion: MotionParams
    hybrid: HybridParams
    typical_person_area_px: float
    typical_person_diameter_px: float


def typical_person_area_px(
    *, mount_height_m: float, frame_w: int, frame_h: int
) -> float:
    """Estimated pixel area of a single adult silhouette in the frame."""
    if frame_w <= 0 or frame_h <= 0:
        # No frame info yet: fall back to a 1080p portrait assumption so
        # callers always get a useful number.
        frame_w, frame_h = 1080, 1920
    h = max(0.5, float(mount_height_m))
    return max(100.0, _AREA_K * frame_w * frame_h / (h * h))


def _pick_process_scale(area_px: float) -> float:
    for threshold, scale in _PROCESS_SCALE_TIERS:
        if area_px >= threshold:
            return scale
    return 1.0


def derive_params(
    *,
    mount_height_m: float,
    frame_w: int,
    frame_h: int,
) -> AutotunedParams:
    """Map a single height value into a full :class:`MotionParams` +
    :class:`HybridParams` pair tuned for that camera geometry."""
    area = typical_person_area_px(
        mount_height_m=mount_height_m,
        frame_w=frame_w,
        frame_h=frame_h,
    )
    diameter = math.sqrt(area)
    scale = _pick_process_scale(area)

    # Morph kernels are sized as a fraction of silhouette diameter so a
    # close pass can bridge limb-to-torso gaps without the kernel
    # ballooning into something cv2 takes forever to compute. Clamp to
    # the pydantic upper bound (99) so derive_params can never produce
    # an invalid MotionParams even with absurd inputs (sub-1 m height).
    morph_close_px = max(7, min(99, round(diameter * 0.18)))
    # Force odd: cv2 ellipse kernels work either way but odd sizes have
    # a well-defined centre, which matters when morph_close_iter > 1.
    if morph_close_px % 2 == 0:
        morph_close_px = min(99, morph_close_px + 1)
    morph_open_px = max(3, min(99, morph_close_px // 6))
    if morph_open_px % 2 == 0:
        morph_open_px = min(99, morph_open_px + 1)

    # Tracker match distance: a person at this scale typically moves
    # less than half a silhouette per frame at 30 fps. Use diameter/2
    # as a forgiving upper bound on between-frame motion.
    match_dist = max(40.0, diameter * 0.5)

    motion = MotionParams(
        min_area=max(200, int(area * 0.05)),
        max_area=max(2000, int(area * 4.0)),
        history=120,
        var_threshold=28.0,
        match_dist=match_dist,
        # Two-frame confirmation: at typical fest entrance walking speed
        # (~1 m/s) a person is in frame for many frames; we don't need 3.
        min_hits=2,
        min_iou=0.1,
        morph_open_px=morph_open_px,
        morph_close_px=morph_close_px,
        morph_close_iter=2,
        process_scale=scale,
    )

    hybrid = HybridParams(
        # ~1.8x typical = "clearly a merged pair". Setting this any
        # lower fires YOLO every frame on a single walker, which kills
        # both fps and the whole point of hybrid.
        ambiguous_area_px=max(2000, int(area * 1.8)),
        # Single person ar ≈ 0.3 (tall thin); 2.0+ means definitely
        # side-by-side.
        ambiguous_aspect=2.0,
        # Pad enough that YOLO sees full-body context even when motion
        # clipped the silhouette at limbs. ~15 % of diameter is a good
        # rule of thumb.
        crop_padding_px=max(20, int(diameter * 0.15)),
        # Slightly higher than the global hybrid default: the crop is
        # known-person, so a stricter conf cuts the "half-leg detected
        # at 0.21" false positives we saw on the close-up test clip.
        yolo_conf=0.30,
        # Crop sizes scale with diameter; 416 covers most reasonable
        # cases and is still well within YOLO11n's batched-inference
        # budget (<5 ms on the deployed GPU).
        yolo_imgsz=416,
        fallback_to_motion=True,
    )

    return AutotunedParams(
        motion=motion,
        hybrid=hybrid,
        typical_person_area_px=area,
        typical_person_diameter_px=diameter,
    )
