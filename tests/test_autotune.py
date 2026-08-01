"""Tests for ppl_counter.autotune.

The autotune module collapses ~10 tuning knobs into a single physical
input (camera mounting height) plus the stream's frame dimensions.
These tests pin the derivation so that future tuning calibrations
don't silently shift the numbers operators see in the dashboard.
"""

from __future__ import annotations

import math

import pytest

from ppl_counter.autotune import derive_params, typical_person_area_px


def test_typical_area_calibration_point() -> None:
    """The model was calibrated on a known sample: a 1080x1920 portrait
    clip with the camera at 1.5 m gave a typical silhouette of ~150 k px²."""
    area = typical_person_area_px(mount_height_m=1.5, frame_w=1080, frame_h=1920)
    # Within 10% of the calibration target.
    assert 130_000 < area < 170_000


def test_area_scales_as_inverse_square_of_height() -> None:
    """Doubling height should quarter the silhouette area (perspective)."""
    a1 = typical_person_area_px(mount_height_m=2.0, frame_w=1080, frame_h=1920)
    a2 = typical_person_area_px(mount_height_m=4.0, frame_w=1080, frame_h=1920)
    ratio = a1 / a2
    assert 3.5 < ratio < 4.5  # ~4x


def test_derive_params_close_up_uses_aggressive_downscale() -> None:
    """At H=1.5 m on a 1080x1920 portrait, the typical silhouette is
    huge (>200 kpx²) so process_scale should kick in aggressively to
    keep BGS real-time on CPU."""
    tuned = derive_params(mount_height_m=1.5, frame_w=1080, frame_h=1920)
    assert tuned.motion.process_scale <= 0.5
    # Area knobs reach a person silhouette without clipping it.
    assert tuned.motion.max_area >= 4 * tuned.typical_person_area_px - 1
    assert tuned.motion.min_area > 200
    # Ambiguous trigger sits above the typical area so a single person
    # doesn't fire YOLO on every frame.
    assert tuned.hybrid.ambiguous_area_px > tuned.typical_person_area_px


def test_derive_params_far_camera_uses_full_resolution() -> None:
    """At H=8 m the silhouette is small (~5 kpx²); BGS runs full-res."""
    tuned = derive_params(mount_height_m=8.0, frame_w=1080, frame_h=1920)
    assert tuned.motion.process_scale == 1.0
    assert tuned.motion.max_area < 100_000
    # Morph kernel shrinks for small silhouettes (a 50px close pass on
    # a 70px silhouette would erase it entirely).
    assert tuned.motion.morph_close_px < 25


def test_morph_kernels_are_odd_sized() -> None:
    """cv2 ellipse kernels with even sizes have ambiguous centres which
    confuses iterative dilation. Autotune always emits odd sizes."""
    for h in [1.5, 2.5, 4.0, 6.0, 8.0]:
        tuned = derive_params(mount_height_m=h, frame_w=1080, frame_h=1920)
        assert tuned.motion.morph_close_px % 2 == 1
        assert tuned.motion.morph_open_px % 2 == 1


def test_derive_handles_zero_frame_dims_gracefully() -> None:
    """A worker that calls autotune before the first frame arrives
    (frame_w=0) must still get usable defaults instead of NaN/Inf."""
    tuned = derive_params(mount_height_m=3.0, frame_w=0, frame_h=0)
    assert tuned.typical_person_area_px > 0
    assert math.isfinite(tuned.typical_person_area_px)
    assert tuned.motion.min_area > 0
    assert tuned.motion.max_area > tuned.motion.min_area


def test_derive_clamps_height_below_minimum() -> None:
    """A sub-50cm height is physically nonsensical; the model floors
    it rather than producing absurd areas."""
    # We just want to confirm no exception and a finite output.
    tuned = derive_params(mount_height_m=0.1, frame_w=1080, frame_h=1920)
    assert math.isfinite(tuned.typical_person_area_px)


def test_higher_camera_produces_smaller_morph_kernels() -> None:
    """Sanity: the morph_close_px must monotonically decrease as the
    camera moves further from the floor (smaller silhouettes)."""
    prev = None
    for h in [1.5, 2.5, 4.0, 6.0, 8.0]:
        tuned = derive_params(mount_height_m=h, frame_w=1080, frame_h=1920)
        if prev is not None:
            assert tuned.motion.morph_close_px <= prev
        prev = tuned.motion.morph_close_px


@pytest.mark.parametrize("h", [1.5, 3.0, 5.0])
def test_ambiguous_area_above_typical_silhouette(h: float) -> None:
    """The hybrid trigger must always sit above one person's typical
    area or YOLO will fire every frame (defeating the whole point of
    hybrid). Hold the line at strictly >1.5x."""
    tuned = derive_params(mount_height_m=h, frame_w=1080, frame_h=1920)
    assert tuned.hybrid.ambiguous_area_px >= 1.5 * tuned.typical_person_area_px


# ---------------------------------------------------------------------------
# Worker integration
# ---------------------------------------------------------------------------


def test_worker_effective_params_use_autotune_when_height_set() -> None:
    """When ``mount_height_m`` is set, the worker's _effective_motion_hybrid
    must IGNORE the per-knob ``motion`` / ``hybrid`` YAML blocks and
    return the autotuned values instead."""
    from ppl_counter.config import StreamConfig
    from ppl_counter.worker import _effective_motion_hybrid

    cfg = StreamConfig(
        line=(0.0, 0.0, 100.0, 100.0),
        mount_height_m=1.5,
        # These should be IGNORED:
        motion={"min_area": 1, "max_area": 2, "morph_close_px": 3},
        hybrid={"ambiguous_area_px": 99},
    )
    m, h = _effective_motion_hybrid(cfg, frame_w=1080, frame_h=1920)
    assert m.min_area != 1, "raw YAML motion block should be ignored"
    assert m.max_area > 100_000  # autotuned for close-up
    assert h.ambiguous_area_px != 99


def test_worker_effective_params_passthrough_when_no_height() -> None:
    """Without ``mount_height_m`` we keep the verbatim YAML blocks so
    operators who want manual control are unaffected."""
    from ppl_counter.config import StreamConfig
    from ppl_counter.worker import _effective_motion_hybrid

    cfg = StreamConfig(
        line=(0.0, 0.0, 100.0, 100.0),
        motion={"min_area": 1234, "max_area": 56789},
        hybrid={"ambiguous_area_px": 99_999},
    )
    m, h = _effective_motion_hybrid(cfg, frame_w=1080, frame_h=1920)
    assert m.min_area == 1234
    assert m.max_area == 56789
    assert h.ambiguous_area_px == 99_999


def test_diag_threshold_snapshot_reflects_autotuned_values() -> None:
    """The diag panel must show the values the tracker is ACTUALLY
    running, not the now-ignored raw YAML — otherwise the operator
    pulls their hair out wondering why bumping a knob did nothing."""
    from ppl_counter.config import StreamConfig
    from ppl_counter.diag import _threshold_snapshot

    cfg = StreamConfig(
        line=(0.0, 0.0, 100.0, 100.0),
        method="hybrid",
        mount_height_m=1.5,
        motion={"min_area": 1, "max_area": 2},
        hybrid={"ambiguous_area_px": 99},
    )
    snap = _threshold_snapshot(cfg, frame_w=1080, frame_h=1920)
    assert snap["autotuned"] is True
    assert snap["mount_height_m"] == 1.5
    assert snap["motion"]["min_area_px"] != 1
    assert snap["motion"]["max_area_px"] > 100_000
    assert snap["hybrid"]["ambiguous_area_px"] != 99
    assert snap["typical_person_area_px"] > 100_000
