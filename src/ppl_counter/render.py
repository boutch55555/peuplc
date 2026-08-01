"""Drawing helpers for annotating frames during POC runs.

Kept separate from the detection / counting logic so it can be swapped or
disabled in production workers (drawing on every frame costs CPU we'd rather
spend on inference).
"""

from __future__ import annotations

import cv2
import numpy as np

from .counter import CounterStats
from .detector import Detection
from .geometry import Line

_GREEN = (0, 200, 0)
_RED = (0, 0, 220)
_BLUE = (220, 120, 0)
_WHITE = (255, 255, 255)
_BLACK = (0, 0, 0)


def draw_line(frame: np.ndarray, line: Line, color: tuple[int, int, int] = _BLUE) -> None:
    p1 = (round(line.p1.x), round(line.p1.y))
    p2 = (round(line.p2.x), round(line.p2.y))
    cv2.line(frame, p1, p2, color, 3, cv2.LINE_AA)
    # End markers + side labels.
    cv2.circle(frame, p1, 6, color, -1, cv2.LINE_AA)
    cv2.circle(frame, p2, 6, color, -1, cv2.LINE_AA)

    # Perpendicular tick at the midpoint, pointing toward side A, with label.
    mx = (p1[0] + p2[0]) / 2.0
    my = (p1[1] + p2[1]) / 2.0
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    length = max(1.0, (dx * dx + dy * dy) ** 0.5)
    # Normal pointing toward Side.A: cross > 0 iff (P - P1) . (-dy, dx) > 0.
    nx = -dy / length
    ny = dx / length
    tick = 28
    pa = (round(mx + nx * tick), round(my + ny * tick))
    pb = (round(mx - nx * tick), round(my - ny * tick))
    cv2.arrowedLine(frame, (round(mx), round(my)), pa, color, 2, cv2.LINE_AA, tipLength=0.35)
    _text(frame, line.labels.a, pa, color)
    _text(frame, line.labels.b, pb, color)


def draw_detections(
    frame: np.ndarray,
    detections: list[Detection],
    color: tuple[int, int, int] = _GREEN,
) -> None:
    for det in detections:
        p1 = (int(det.x1), int(det.y1))
        p2 = (int(det.x2), int(det.y2))
        cv2.rectangle(frame, p1, p2, color, 2)
        cx, cy = det.centroid
        cv2.circle(frame, (int(cx), int(cy)), 4, _RED, -1)
        _text(frame, f"#{det.track_id} {det.confidence:.2f}", (p1[0], p1[1] - 6), color)


def draw_stats(frame: np.ndarray, stats: CounterStats, line: Line) -> None:
    pad = 12
    panel_w = 280
    panel_h = 110
    overlay = frame.copy()
    cv2.rectangle(
        overlay, (pad, pad), (pad + panel_w, pad + panel_h), _BLACK, thickness=cv2.FILLED
    )
    cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, dst=frame)

    lines = [
        f"{line.labels.b} -> {line.labels.a}: {stats.b_to_a}",
        f"{line.labels.a} -> {line.labels.b}: {stats.a_to_b}",
        f"net ({line.labels.a}): {stats.net:+d}",
        f"tracks actifs: {stats.active_tracks}",
    ]
    y = pad + 26
    for txt in lines:
        cv2.putText(
            frame, txt, (pad + 12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.62, _WHITE, 1, cv2.LINE_AA
        )
        y += 22


def _text(
    frame: np.ndarray,
    text: str,
    origin: tuple[int, int],
    color: tuple[int, int, int],
    scale: float = 0.55,
) -> None:
    cv2.putText(
        frame, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, _BLACK, 3, cv2.LINE_AA
    )
    cv2.putText(
        frame, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA
    )
