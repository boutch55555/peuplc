"""Unit tests for ppl_counter.motion.

The recent additions are:

* configurable morphology kernels (``morph_open_px`` / ``morph_close_px`` /
  ``morph_close_iter``) — previously hardcoded inside MotionConfig.
* ``process_scale`` — downsamples the frame before BGS for a ~4x speedup
  on 1080p+ streams, while keeping every other parameter expressed in
  frame coordinates.

Both features need to be invariant: a single person silhouette must
produce the same blob (within a pixel of rounding) regardless of
process_scale.
"""

from __future__ import annotations

import cv2
import numpy as np

from ppl_counter.motion import MotionConfig, MotionTracker


def _train(tracker: MotionTracker, frame: np.ndarray, n: int = 30) -> None:
    """Warm up the MOG2 background model on a static frame so the next
    frame's foreground stands out cleanly."""
    for _ in range(n):
        tracker._foreground_mask(frame)


def _bg_frame(h: int, w: int) -> np.ndarray:
    return np.full((h, w, 3), 60, dtype=np.uint8)


def _with_person(
    bg: np.ndarray, x: int, y: int, ww: int, hh: int, *, color: int = 220
) -> np.ndarray:
    """Stamp a filled rectangle that the BGS will see as foreground."""
    out = bg.copy()
    cv2.rectangle(out, (x, y), (x + ww, y + hh), (color, color, color), -1)
    return out


def _dark_noisy_frame(h: int, w: int, *, seed: int, level: int = 15) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 3, (h, w, 3)).astype(np.int16)
    return np.clip(level + noise, 0, 255).astype(np.uint8)


def test_morph_kernel_scales_with_process_scale() -> None:
    """A 30-px close kernel in frame space should become a ~15-px kernel
    when processing at 0.5 scale. Verified by reading the internal kernel
    size, which is the only knob that actually changes per scale."""
    full = MotionTracker(MotionConfig(morph_close_px=30, process_scale=1.0))
    half = MotionTracker(MotionConfig(morph_close_px=30, process_scale=0.5))
    assert full._k_close.shape[0] in (29, 31)  # rounding + odd-size clamp
    assert half._k_close.shape[0] in (15, 17)


def test_blob_coords_in_frame_space_regardless_of_scale() -> None:
    """A 200x400 person at (100, 100) should be reported as roughly the
    same bbox whether the tracker processes at full or half resolution.

    We check ``last_raw_observations`` (the pre-tracker blob list) rather
    than ``process()``'s return value because the tracker needs several
    frames to confirm, and we want to assert the geometric correctness
    of the motion path in isolation.
    """
    h, w = 600, 800
    bg = _bg_frame(h, w)

    full = MotionTracker(
        MotionConfig(
            min_area_px=5000,
            max_area_px=500_000,
            morph_close_px=21,
            morph_close_iter=2,
            process_scale=1.0,
        )
    )
    half = MotionTracker(
        MotionConfig(
            min_area_px=5000,
            max_area_px=500_000,
            morph_close_px=21,
            morph_close_iter=2,
            process_scale=0.5,
        )
    )
    _train(full, bg)
    _train(half, bg)

    fg = _with_person(bg, x=100, y=100, ww=200, hh=400)
    full.process(fg)
    half.process(fg)

    assert len(full.last_raw_observations) == 1
    assert len(half.last_raw_observations) == 1
    a, b = full.last_raw_observations[0], half.last_raw_observations[0]
    # The downsample loses a couple of pixels at the silhouette edge; a
    # 5-px tolerance is well above the rounding error budget.
    assert abs(a.x1 - b.x1) < 5
    assert abs(a.y1 - b.y1) < 5
    assert abs(a.x2 - b.x2) < 5
    assert abs(a.y2 - b.y2) < 5


def test_area_threshold_is_frame_space_even_with_downscale() -> None:
    """A blob ~10000 px² in frame space must pass min_area_px=5000 and
    fail min_area_px=20000, regardless of process_scale. Without the
    inverse-area rescale this would behave inconsistently — at 0.5
    scale the mask-space area is only 2500 px², which would have been
    misclassified."""
    h, w = 480, 640
    bg = _bg_frame(h, w)

    tracker_low = MotionTracker(
        MotionConfig(min_area_px=5_000, max_area_px=500_000, process_scale=0.5)
    )
    tracker_high = MotionTracker(
        MotionConfig(min_area_px=20_000, max_area_px=500_000, process_scale=0.5)
    )
    _train(tracker_low, bg)
    _train(tracker_high, bg)

    # 100x100 = 10000 px² in frame space; mask-space area = 2500.
    fg = _with_person(bg, x=100, y=100, ww=100, hh=100)
    tracker_low.process(fg)
    tracker_high.process(fg)

    assert len(tracker_low.last_raw_observations) == 1, (
        "10000px² blob should pass min_area_px=5000 in frame space"
    )
    assert tracker_high.last_raw_observations == [], (
        "10000px² blob should fail min_area_px=20000 in frame space"
    )


def test_last_mask_is_at_scaled_resolution() -> None:
    """The diag renderer expects ``last_mask`` to exist; at process_scale=0.5
    its shape is the downscaled mask. The renderer resizes if needed."""
    h, w = 200, 300
    bg = _bg_frame(h, w)
    tracker = MotionTracker(MotionConfig(process_scale=0.5))
    _train(tracker, bg, n=5)
    fg = _with_person(bg, 50, 50, 80, 80)
    tracker.process(fg)
    assert tracker.last_mask is not None
    assert tracker.last_mask.shape == (h // 2, w // 2)


def test_default_motion_config() -> None:
    c = MotionConfig()
    assert c.process_scale == 1.0
    assert c.morph_open_px == 3
    assert c.morph_close_px == 11
    assert c.morph_close_iter == 2
    assert c.low_light_mode == "auto"
    assert c.illumination_guard is True
    assert c.split_oversized is False


def test_auto_low_light_recovers_dark_low_contrast_person() -> None:
    """Gamma + luminance denoising should recover a silhouette that raw
    colour MOG2 loses in dark sensor noise."""
    h, w = 180, 240
    common = dict(
        min_area_px=100,
        max_area_px=h * w,
        morph_open_px=3,
        morph_close_px=5,
        morph_close_iter=1,
    )
    auto = MotionTracker(MotionConfig(**common, low_light_mode="auto"))
    raw = MotionTracker(MotionConfig(**common, low_light_mode="off"))
    for i in range(40):
        bg = _dark_noisy_frame(h, w, seed=i)
        auto._foreground_mask(bg)
        raw._foreground_mask(bg)

    person = _dark_noisy_frame(h, w, seed=100)
    person[50:140, 90:135] = np.clip(
        person[50:140, 90:135].astype(np.int16) + 8, 0, 255
    ).astype(np.uint8)
    auto_obs = auto._observations_from_mask(auto._foreground_mask(person))
    raw_obs = raw._observations_from_mask(raw._foreground_mask(person))

    assert len(auto_obs) == 1
    assert raw_obs == []
    assert auto.last_gamma > 1.5
    assert auto.last_low_light_strength > 0.0
    obs = auto_obs[0]
    assert (obs.x1, obs.y1, obs.x2, obs.y2) == (90.0, 50.0, 135.0, 140.0)


def test_auto_low_light_uses_fast_grayscale_without_boost_in_bright_scene() -> None:
    tracker = MotionTracker(MotionConfig(low_light_mode="auto"))
    frame = np.full((80, 120, 3), 100, dtype=np.uint8)
    prepared, luminance = tracker._prepare_bgs_frame(frame)
    assert luminance == 100.0
    assert tracker.last_low_light_strength == 0.0
    assert tracker.last_gamma == 1.0
    assert prepared.ndim == 2
    assert prepared.shape == frame.shape[:2]


def test_illumination_guard_rejects_global_exposure_step() -> None:
    h, w = 180, 240
    common = dict(
        min_area_px=100,
        max_area_px=h * w,
        morph_open_px=3,
        morph_close_px=5,
        morph_close_iter=1,
        low_light_mode="off",
    )
    guarded = MotionTracker(MotionConfig(**common, illumination_guard=True))
    unguarded = MotionTracker(MotionConfig(**common, illumination_guard=False))
    for i in range(40):
        bg = _dark_noisy_frame(h, w, seed=i)
        guarded._foreground_mask(bg)
        unguarded._foreground_mask(bg)

    brighter = _dark_noisy_frame(h, w, seed=100, level=35)
    guarded_mask = guarded._foreground_mask(brighter)
    unguarded_mask = unguarded._foreground_mask(brighter)

    assert cv2.countNonZero(guarded_mask) == 0
    assert guarded.last_illumination_reset is True
    assert cv2.countNonZero(unguarded_mask) > 0.9 * unguarded_mask.size
    assert len(unguarded._observations_from_mask(unguarded_mask)) == 1


def test_latest_mask_freezes_bgs_and_low_light_state() -> None:
    h, w = 180, 240
    tracker = MotionTracker(MotionConfig(low_light_mode="auto"))
    bg = _dark_noisy_frame(h, w, seed=1)
    _train(tracker, bg, n=40)
    person = _with_person(bg, 70, 40, 60, 100, color=35)

    gamma_before = tracker.last_gamma
    luminance_before = tracker.last_luminance
    previous_before = tracker._previous_luminance
    mask_before = tracker.latest_mask(person)
    for _ in range(50):
        tracker.latest_mask(person)
    mask_after = tracker.latest_mask(person)

    assert tracker.last_gamma == gamma_before
    assert tracker.last_luminance == luminance_before
    assert tracker._previous_luminance == previous_before
    assert cv2.countNonZero(mask_after) >= 0.9 * cv2.countNonZero(mask_before)


def _merged_people_mask(*, asymmetric: bool = False) -> np.ndarray:
    mask = np.zeros((180, 280), dtype=np.uint8)
    if asymmetric:
        cv2.circle(mask, (90, 90), 25, 255, -1)
        cv2.circle(mask, (150, 90), 12, 255, -1)
        cv2.rectangle(mask, (114, 87), (138, 93), 255, -1)
    else:
        cv2.rectangle(mask, (50, 50), (110, 110), 255, -1)
        cv2.rectangle(mask, (150, 50), (210, 110), 255, -1)
        cv2.rectangle(mask, (110, 76), (150, 84), 255, -1)
    return mask


def test_watershed_splits_merged_group_when_enabled() -> None:
    tracker = MotionTracker(
        MotionConfig(
            min_area_px=200,
            max_area_px=5_000,
            split_oversized=True,
            process_scale=1.0,
        )
    )
    obs = tracker._observations_from_mask(_merged_people_mask())
    assert len(obs) == 2


def test_watershed_keeps_asymmetric_people() -> None:
    tracker = MotionTracker(
        MotionConfig(
            min_area_px=200,
            max_area_px=2_200,
            split_oversized=True,
            process_scale=1.0,
        )
    )
    obs = tracker._observations_from_mask(_merged_people_mask(asymmetric=True))
    assert len(obs) == 2
    widths = sorted(round(o.x2 - o.x1) for o in obs)
    assert widths[0] < widths[1]


def test_failed_watershed_falls_back_to_one_observation() -> None:
    mask = np.zeros((180, 280), dtype=np.uint8)
    cv2.rectangle(mask, (50, 50), (150, 110), 255, -1)
    tracker = MotionTracker(
        MotionConfig(min_area_px=200, max_area_px=5_000, split_oversized=True)
    )
    obs = tracker._observations_from_mask(mask)
    assert len(obs) == 1
    assert obs[0].confidence == 1.0


def test_extreme_scene_change_is_not_watershed_split() -> None:
    mask = np.zeros((180, 280), dtype=np.uint8)
    cv2.rectangle(mask, (10, 10), (250, 160), 255, -1)
    tracker = MotionTracker(
        MotionConfig(min_area_px=100, max_area_px=2_000, split_oversized=True)
    )
    assert tracker._observations_from_mask(mask) == []
