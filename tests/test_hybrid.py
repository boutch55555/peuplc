"""Tests for the hybrid motion -> YOLO tracker.

We stub out YOLO with a fake whose ``predict()`` returns a programmable
list of bboxes, so these tests run on CPU in tens of milliseconds and
need neither GPU nor model weights.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest

from ppl_counter.hybrid import HybridConfig, HybridTracker
from ppl_counter.motion import MotionConfig
from ppl_counter.tracking import Observation, SimpleTracker


# ---------------------------------------------------------------------------
# Fake YOLO model: lets each test program the per-crop response.
# ---------------------------------------------------------------------------
@dataclass
class _FakeBoxes:
    xyxy: np.ndarray
    conf: np.ndarray

    def __len__(self) -> int:
        return len(self.xyxy)


@dataclass
class _FakeResult:
    boxes: _FakeBoxes | None


class FakeYolo:
    """Records every ``.predict`` call and returns the queued responses.

    Each queued response is a list-of-bboxes ``(x1, y1, x2, y2, conf)``
    in crop-local coordinates. The fake validates that the per-call list
    of crops has the same length as the response list.
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._responses: list[list[list[tuple[float, float, float, float, float]]]] = []

    def queue(self, response_per_crop: list[list[tuple[float, float, float, float, float]]]) -> None:
        self._responses.append(response_per_crop)

    def predict(
        self, images, *, classes=None, conf=None, imgsz=None, device=None, half=None, verbose=None,
    ):
        # Record the call so tests can assert batching / kwargs.
        self.calls.append({
            "n_images": len(images),
            "image_means": [float(np.mean(image)) for image in images],
            "classes": classes,
            "conf": conf,
            "imgsz": imgsz,
            "device": device,
            "half": half,
        })
        if not self._responses:
            # Default: report no detections (lets the fallback path engage).
            return [_FakeResult(boxes=None) for _ in images]
        per_crop = self._responses.pop(0)
        assert len(per_crop) == len(images), (
            f"fake-yolo: queued {len(per_crop)} responses but got {len(images)} crops"
        )
        out = []
        for subs in per_crop:
            if not subs:
                out.append(_FakeResult(boxes=None))
                continue
            xyxy = np.asarray([[s[0], s[1], s[2], s[3]] for s in subs], dtype=np.float32)
            conf_arr = np.asarray([s[4] for s in subs], dtype=np.float32)
            out.append(_FakeResult(boxes=_FakeBoxes(xyxy=xyxy, conf=conf_arr)))
        return out


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------
def _make_tracker(fake: FakeYolo, *, hybrid_cfg: HybridConfig | None = None) -> HybridTracker:
    """Build a HybridTracker that uses ``fake`` instead of a real YOLO."""
    return HybridTracker(
        motion_config=MotionConfig(min_area_px=500, max_area_px=200_000),
        hybrid_config=hybrid_cfg or HybridConfig(ambiguous_area_px=6_000, ambiguous_aspect=2.5),
        tracker=SimpleTracker(min_hits_to_confirm=1, min_iou=0.0, max_match_distance_px=999.0),
        yolo_factory=lambda: fake,
    )


def _blank_frame(w: int = 800, h: int = 600) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


# ---------------------------------------------------------------------------
# _is_ambiguous (the trigger predicate)
# ---------------------------------------------------------------------------
def test_is_ambiguous_area_trigger() -> None:
    t = _make_tracker(FakeYolo())
    # 100x100 = 10_000 px² → above the 6_000 threshold → ambiguous.
    big = Observation(x1=0, y1=0, x2=100, y2=100)
    # 40x40 = 1_600 px² → below threshold → not ambiguous.
    small = Observation(x1=0, y1=0, x2=40, y2=40)
    assert t._is_ambiguous(big) is True
    assert t._is_ambiguous(small) is False


def test_is_ambiguous_aspect_trigger_fires_on_wide_low_area_blob() -> None:
    """Side-by-side group at oblique angle: wide bbox but small area."""
    t = _make_tracker(FakeYolo(), hybrid_cfg=HybridConfig(
        ambiguous_area_px=100_000,  # disable area trigger
        ambiguous_aspect=2.5,
    ))
    wide = Observation(x1=0, y1=0, x2=300, y2=100)  # area 30k, aspect 3.0
    tall = Observation(x1=0, y1=0, x2=100, y2=300)  # area 30k, aspect 0.33
    assert t._is_ambiguous(wide) is True
    assert t._is_ambiguous(tall) is False  # aspect < trigger, area suppressed


# ---------------------------------------------------------------------------
# _refine: routing decisions (no YOLO call vs. YOLO call vs. fallback)
# ---------------------------------------------------------------------------
def test_refine_passes_through_when_no_blobs_ambiguous() -> None:
    fake = FakeYolo()
    t = _make_tracker(fake)
    frame = _blank_frame()
    raw = [
        Observation(x1=10, y1=10, x2=40, y2=40),  # area 900, small
        Observation(x1=200, y1=10, x2=240, y2=50),  # area 1600, small
    ]
    out = t._refine(frame, raw)
    assert out == raw, "no ambiguous blob → list passes through untouched"
    assert fake.calls == [], "no ambiguous blob → no YOLO call"
    assert t.last_refine_blobs == 0
    assert t.last_refine_calls == 0


def test_refine_splits_ambiguous_blob_into_yolo_detections() -> None:
    fake = FakeYolo()
    # Two persons side-by-side inside a 200x100 ambiguous blob at (50, 50).
    # Crop padding=24 → crop top-left in frame coords = (26, 26).
    # Persons in crop coords: (10,10)-(60,90) and (140,10)-(190,90).
    fake.queue([[
        (10, 10, 60, 90, 0.81),
        (140, 10, 190, 90, 0.77),
    ]])
    t = _make_tracker(fake)
    frame = _blank_frame()
    raw = [Observation(x1=50, y1=50, x2=250, y2=150)]  # 200x100 = 20k
    out = t._refine(frame, raw)
    assert len(fake.calls) == 1, "one YOLO call for one ambiguous crop"
    assert fake.calls[0]["n_images"] == 1
    assert fake.calls[0]["classes"] == [0], "only the COCO 'person' class"
    assert t.last_refine_blobs == 1
    assert t.last_refine_yields == 2
    assert len(out) == 2, "two persons emitted in place of the original blob"
    # Coords must be translated from crop-local to frame-absolute.
    # crop origin = (50-24, 50-24) = (26, 26), so person 1 = (36,36)-(86,116).
    o1, o2 = out
    assert o1.x1 == pytest.approx(36.0)
    assert o1.y1 == pytest.approx(36.0)
    assert o1.x2 == pytest.approx(86.0)
    assert o1.y2 == pytest.approx(116.0)
    assert o1.confidence == pytest.approx(0.81)
    assert o2.x1 == pytest.approx(166.0)
    assert o2.x2 == pytest.approx(216.0)


def test_refine_falls_back_to_motion_blob_when_yolo_returns_empty() -> None:
    fake = FakeYolo()
    fake.queue([[]])  # YOLO finds nothing in the crop
    t = _make_tracker(fake)
    frame = _blank_frame()
    raw = [Observation(x1=50, y1=50, x2=250, y2=150)]
    out = t._refine(frame, raw)
    assert len(fake.calls) == 1
    assert out == raw, "empty YOLO + fallback_to_motion → original obs kept"
    assert t.last_refine_yields == 0


def test_refine_drops_blob_when_yolo_empty_and_fallback_disabled() -> None:
    fake = FakeYolo()
    fake.queue([[]])
    t = _make_tracker(fake, hybrid_cfg=HybridConfig(
        ambiguous_area_px=6_000,
        fallback_to_motion=False,
    ))
    out = t._refine(_blank_frame(), [Observation(x1=50, y1=50, x2=250, y2=150)])
    assert out == [], "empty YOLO + no fallback → blob is dropped"


def test_refine_preserves_order_of_non_ambiguous_obs() -> None:
    fake = FakeYolo()
    fake.queue([[(0, 0, 10, 10, 0.9), (20, 0, 30, 10, 0.9)]])
    t = _make_tracker(fake)
    frame = _blank_frame()
    raw = [
        Observation(x1=10, y1=10, x2=40, y2=40),       # small  -> kept
        Observation(x1=100, y1=100, x2=300, y2=200),   # big    -> YOLO -> 2 subs
        Observation(x1=400, y1=10, x2=440, y2=50),     # small  -> kept
    ]
    out = t._refine(frame, raw)
    assert len(out) == 4
    assert (out[0].x1, out[0].x2) == (10, 40), "first small obs kept first"
    assert out[3].x1 == 400, "last small obs preserved at the end"


def test_refine_batches_multiple_ambiguous_crops_in_one_call() -> None:
    """Two ambiguous blobs in the same frame → one batched YOLO call."""
    fake = FakeYolo()
    fake.queue([
        [(0, 0, 20, 20, 0.9)],          # crop 1 → 1 person
        [(0, 0, 20, 20, 0.8), (30, 0, 50, 20, 0.85)],  # crop 2 → 2 persons
    ])
    t = _make_tracker(fake)
    frame = _blank_frame()
    raw = [
        Observation(x1=50, y1=50, x2=250, y2=150),
        Observation(x1=400, y1=200, x2=600, y2=400),
    ]
    out = t._refine(frame, raw)
    assert len(fake.calls) == 1, "batched, not 2 sequential calls"
    assert fake.calls[0]["n_images"] == 2
    assert len(out) == 3, "1 + 2 sub-detections across the two blobs"


def test_refine_clamps_crop_to_frame_bounds() -> None:
    """Padding shouldn't push the crop out of the frame buffer."""
    fake = FakeYolo()
    fake.queue([[(0, 0, 10, 10, 0.9)]])
    t = _make_tracker(fake, hybrid_cfg=HybridConfig(
        ambiguous_area_px=100, crop_padding_px=200,
    ))
    frame = _blank_frame(w=300, h=200)
    # Blob in the top-left corner; +200 padding would go to (-200, -200).
    raw = [Observation(x1=0, y1=0, x2=120, y2=80)]
    out = t._refine(frame, raw)
    assert len(out) == 1
    # The detection lands in frame, not at negative coords.
    assert out[0].x1 >= 0 and out[0].y1 >= 0


def test_yolo_predict_kwargs_match_hybrid_config() -> None:
    fake = FakeYolo()
    fake.queue([[(0, 0, 5, 5, 0.9)]])
    t = _make_tracker(fake, hybrid_cfg=HybridConfig(
        ambiguous_area_px=6_000,
        yolo_conf=0.30,
        yolo_imgsz=416,
    ))
    t._refine(_blank_frame(), [Observation(x1=50, y1=50, x2=250, y2=150)])
    assert fake.calls[0]["conf"] == 0.30
    assert fake.calls[0]["imgsz"] == 416


def test_refine_with_empty_input_returns_empty() -> None:
    fake = FakeYolo()
    t = _make_tracker(fake)
    assert t._refine(_blank_frame(), []) == []
    assert fake.calls == []


def test_hybrid_keeps_oversized_blob_for_yolo_refinement() -> None:
    t = HybridTracker(
        motion_config=MotionConfig(
            min_area_px=100,
            max_area_px=2_000,
            split_oversized=False,
        ),
        hybrid_config=HybridConfig(ambiguous_area_px=2_000),
        tracker=SimpleTracker(min_hits_to_confirm=1),
        yolo_factory=lambda: FakeYolo(),
    )
    mask = np.zeros((120, 160), dtype=np.uint8)
    mask[20:80, 40:100] = 255  # 3,600 px²: oversized but below 4x max.
    assert t._observations_from_mask(mask) == []
    kept = t._observations_from_mask(mask, keep_oversized=True)
    assert len(kept) == 1
    assert t._is_ambiguous(kept[0]) is True


def test_hybrid_applies_motion_gamma_to_dark_yolo_crop() -> None:
    fake = FakeYolo()
    t = _make_tracker(fake)
    frame = np.full((240, 320, 3), 15, dtype=np.uint8)
    # Prime the adaptive gamma exactly as process() does before refinement.
    t._prepare_bgs_frame(frame)
    raw = [Observation(x1=50, y1=40, x2=180, y2=180)]
    t._refine(frame, raw)
    assert fake.calls[0]["image_means"][0] > 15.0


def test_degrades_gracefully_when_yolo_fails_to_load() -> None:
    """If the model factory raises, refine must still produce output
    (motion-only) instead of crashing the worker mid-stream."""

    def bad_factory() -> object:
        raise RuntimeError("ultralytics not installed")

    t = HybridTracker(
        motion_config=MotionConfig(min_area_px=500, max_area_px=200_000),
        hybrid_config=HybridConfig(ambiguous_area_px=6_000, fallback_to_motion=True),
        tracker=SimpleTracker(min_hits_to_confirm=1, min_iou=0.0, max_match_distance_px=999.0),
        yolo_factory=bad_factory,
    )
    raw = [Observation(x1=50, y1=50, x2=250, y2=150)]
    out = t._refine(_blank_frame(), raw)
    # Model failed -> _predict_persons returns [[]] -> fallback kicks in.
    assert out == raw


# ---------------------------------------------------------------------------
# End-to-end: process() integrates with SimpleTracker → confirmed tracks
# ---------------------------------------------------------------------------
def test_process_yields_n_tracks_for_n_yolo_subdetections() -> None:
    """Drive a synthetic frame through the full process() pipeline."""

    fake = FakeYolo()
    # We won't actually run motion on this frame; instead we monkeypatch
    # the mask -> observations step to control inputs deterministically.
    t = _make_tracker(fake)
    frame = _blank_frame()

    big = Observation(x1=50, y1=50, x2=250, y2=150)
    t._observations_from_mask = lambda mask, **_kwargs: [big]  # type: ignore[assignment]
    t._foreground_mask = lambda f: np.zeros(f.shape[:2], dtype=np.uint8)  # type: ignore[assignment]

    fake.queue([[
        (10, 10, 60, 90, 0.9),
        (140, 10, 190, 90, 0.9),
    ]])

    detections, tracked = t.process(frame)
    # min_hits_to_confirm=1 in the test SimpleTracker, so we see both
    # tracks on the very first frame.
    assert len(detections) == 2
    assert len(tracked) == 2
    assert {d.track_id for d in detections} == {1, 2}
