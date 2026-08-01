"""Tests for the per-stream diagnostics renderer + stats builder.

The diag layer is purely a read of the trackers' ``last_*`` caches plus a
cv2 draw pass. We exercise the three method paths (motion, hybrid, yolo)
with hand-built tracker stand-ins so the tests stay fast and don't need
a real BGS / YOLO at all.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from ppl_counter.config import StreamConfig
from ppl_counter.detector import Detection
from ppl_counter.diag import render_diag, stats_to_json
from ppl_counter.geometry import Line, Point, SideLabels
from ppl_counter.tracking import Observation


def _line() -> Line:
    return Line(
        p1=Point(10.0, 50.0),
        p2=Point(190.0, 50.0),
        labels=SideLabels(a="out", b="in"),
    )


def _stream_cfg(method: str = "motion") -> StreamConfig:
    return StreamConfig(line=(10.0, 50.0, 190.0, 50.0), method=method)


def _decodable(jpeg: bytes) -> np.ndarray:
    """Round-trip the JPEG to ensure it's a real, complete image."""
    arr = np.frombuffer(jpeg, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


def test_render_motion_path_produces_jpeg_and_blob_stats() -> None:
    """A motion tracker stand-in with two raw blobs renders both and is
    reported in stats."""
    frame = np.full((200, 300, 3), 60, dtype=np.uint8)  # plain grey frame
    mask = np.zeros((200, 300), dtype=np.uint8)
    mask[20:60, 30:90] = 255  # blob 0
    mask[100:160, 200:260] = 255  # blob 1

    tracker = SimpleNamespace(
        last_mask=mask,
        last_raw_observations=[
            Observation(x1=30, y1=20, x2=90, y2=60, confidence=0.8, class_id=0),
            Observation(x1=200, y1=100, x2=260, y2=160, confidence=0.8, class_id=0),
        ],
        last_ambiguous_indices=set(),
        last_yolo_subs=[],
        last_detections=[],
        last_refine_calls=0,
        last_refine_blobs=0,
        last_refine_yields=0,
        last_luminance=31.0,
        last_low_light_strength=0.95,
        last_gamma=2.25,
        last_foreground_ratio=0.12,
        last_illumination_reset=False,
    )

    jpeg, stats = render_diag(
        frame, tracker, _line(), _stream_cfg("motion"),
        fps=12.5, stream_name="entrance1",
    )

    assert jpeg is not None and len(jpeg) > 200
    img = _decodable(jpeg)
    assert img is not None
    # Source is 300 wide (< _MAX_OUT_WIDTH=960), no downscale.
    assert img.shape[:2] == (200, 300)

    assert stats["method"] == "motion"
    assert stats["fps"] == pytest.approx(12.5)
    assert stats["frame_w"] == 300 and stats["frame_h"] == 200
    assert stats["blobs_total"] == 2
    assert stats["ambiguous"] == 0
    assert stats["yolo_calls"] == 0
    assert [b["i"] for b in stats["blobs"]] == [0, 1]
    assert stats["blobs"][0]["w"] == 60 and stats["blobs"][0]["h"] == 40
    assert stats["blobs"][0]["area"] == 60 * 40
    assert stats["blobs"][0]["aspect"] == pytest.approx(60 / 40)
    assert stats["blobs"][0]["ambiguous"] is False
    assert stats["thresholds"]["method"] == "motion"
    assert "motion" in stats["thresholds"]
    assert stats["motion_state"] == {
        "luminance": 31.0,
        "low_light_strength": 0.95,
        "gamma": 2.25,
        "foreground_ratio": 0.12,
        "illumination_reset": False,
    }


def test_render_hybrid_path_marks_ambiguous_and_yolo_subs() -> None:
    """Hybrid tracker stand-in with one ambiguous blob + one YOLO sub-detection."""
    frame = np.full((480, 640, 3), 30, dtype=np.uint8)
    mask = np.zeros((480, 640), dtype=np.uint8)
    mask[100:300, 100:400] = 255

    tracker = SimpleNamespace(
        last_mask=mask,
        last_raw_observations=[
            # A normal blob.
            Observation(x1=10, y1=10, x2=70, y2=80, confidence=0.5, class_id=0),
            # An "ambiguous" big blob.
            Observation(x1=100, y1=100, x2=400, y2=300, confidence=0.9, class_id=0),
        ],
        last_ambiguous_indices={1},
        last_yolo_subs=[
            (110.0, 110.0, 200.0, 290.0, 0.71),
            (210.0, 110.0, 300.0, 290.0, 0.66),
        ],
        last_detections=[],
        last_refine_calls=1,
        last_refine_blobs=1,
        last_refine_yields=2,
    )

    jpeg, stats = render_diag(
        frame, tracker, _line(), _stream_cfg("hybrid"),
        fps=22.0, stream_name="entrance1",
    )

    assert jpeg is not None
    assert stats["ambiguous"] == 1
    assert stats["yolo_calls"] == 1
    assert stats["yolo_yields"] == 2
    assert stats["blobs"][0]["ambiguous"] is False
    assert stats["blobs"][1]["ambiguous"] is True
    assert len(stats["yolo_subs"]) == 2
    assert stats["yolo_subs"][0]["confidence"] == pytest.approx(0.71)
    assert "hybrid" in stats["thresholds"]


def test_render_yolo_only_path_uses_detections() -> None:
    """When method='yolo' we paint Detection objects and omit motion blobs."""
    frame = np.full((360, 640, 3), 20, dtype=np.uint8)
    tracker = SimpleNamespace(
        # No motion artefacts in pure YOLO mode.
        last_mask=None,
        last_raw_observations=[],
        last_ambiguous_indices=set(),
        last_yolo_subs=[],
        last_detections=[
            Detection(track_id=5, x1=100, y1=100, x2=140, y2=220, confidence=0.85, class_id=0),
            Detection(track_id=7, x1=300, y1=120, x2=350, y2=240, confidence=0.72, class_id=0),
        ],
        last_refine_calls=0,
        last_refine_blobs=0,
        last_refine_yields=0,
    )

    jpeg, stats = render_diag(
        frame, tracker, _line(), _stream_cfg("yolo"),
        fps=18.0, stream_name="entrance1",
    )
    assert jpeg is not None
    assert stats["method"] == "yolo"
    assert stats["blobs_total"] == 0
    assert len(stats["detections"]) == 2
    assert stats["detections"][0]["track_id"] == 5
    assert "yolo" in stats["thresholds"]


def test_render_downscales_oversized_frame() -> None:
    """A 1080p frame should be downscaled to <= 960 wide; blob coords scale."""
    frame = np.full((1920, 1080, 3), 50, dtype=np.uint8)
    mask = np.zeros((1920, 1080), dtype=np.uint8)
    mask[400:900, 400:700] = 255
    tracker = SimpleNamespace(
        last_mask=mask,
        last_raw_observations=[
            Observation(x1=400, y1=400, x2=700, y2=900, confidence=0.9, class_id=0),
        ],
        last_ambiguous_indices=set(),
        last_yolo_subs=[],
        last_detections=[],
        last_refine_calls=0,
        last_refine_blobs=0,
        last_refine_yields=0,
    )
    jpeg, stats = render_diag(
        frame, tracker, _line(), _stream_cfg("motion"),
        fps=10.0, stream_name="cam",
    )
    img = _decodable(jpeg)
    # Width clamped at 960. Height scaled to preserve aspect (16:9 portrait).
    assert img.shape[1] == 960
    assert stats["scale"] < 1.0
    # Stats keep ORIGINAL frame coords — only the rendered JPEG is scaled.
    assert stats["frame_w"] == 1080 and stats["frame_h"] == 1920
    assert stats["blobs"][0]["w"] == 300


def test_stats_to_json_round_trips() -> None:
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    tracker = SimpleNamespace(
        last_mask=None, last_raw_observations=[], last_ambiguous_indices=set(),
        last_yolo_subs=[], last_detections=[],
        last_refine_calls=0, last_refine_blobs=0, last_refine_yields=0,
    )
    _, stats = render_diag(
        frame, tracker, _line(), _stream_cfg("motion"),
        fps=0.0, stream_name="x",
    )
    decoded = json.loads(stats_to_json(stats))
    assert decoded["stream"] == "x"
    assert decoded["method"] == "motion"


def test_render_survives_missing_attributes() -> None:
    """A tracker that doesn't expose last_* attrs (e.g. a brand-new
    instance that never called process()) should not crash the renderer."""
    frame = np.zeros((120, 120, 3), dtype=np.uint8)
    tracker = SimpleNamespace()  # zero attributes
    jpeg, stats = render_diag(
        frame, tracker, _line(), _stream_cfg("motion"),
        fps=0.0, stream_name="x",
    )
    assert jpeg is not None
    assert stats["blobs_total"] == 0
    assert stats["ambiguous"] == 0
