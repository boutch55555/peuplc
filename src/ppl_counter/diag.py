"""Per-stream detection diagnostics overlay.

The dashboard's "Diag" button opens a modal that needs two artefacts per
frame:

1. An annotated JPEG showing what the detector actually sees — the
   foreground mask, the raw blobs (with size + aspect labels), which
   blobs were promoted to YOLO refinement, the YOLO sub-detections,
   the counting line, and a small header with fps + counters.
2. A stats JSON with the same data in numeric form so the operator can
   read exact areas and aspect ratios to tune the thresholds.

This module is pure — given a tracker that has just been ``process()``-ed
on ``frame``, it reads the cached ``last_*`` attributes and produces both
artefacts without re-running any detector code (re-running BGS would
desync the background model; re-running YOLO would burn the GPU twice).

Color convention (BGR, OpenCV):

* foreground mask    -> semi-transparent red overlay
* "normal" motion blob -> green rectangle
* ambiguous blob (hybrid trigger) -> yellow rectangle
* YOLO sub-detection inside an ambiguous crop -> cyan rectangle
* YOLO-only detection (method='yolo') -> green rectangle with track id
* counting line -> white on black halo, with side A/B labels
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

if TYPE_CHECKING:
    from .config import StreamConfig
    from .geometry import Line

# Max width of the annotated frame served to the browser. Keeps the
# response under ~200 KB even for 1080p sources and avoids re-laying out
# the modal on huge phone-portrait clips. The aspect ratio is preserved.
_MAX_OUT_WIDTH = 960
_JPEG_QUALITY = 70


def _scale_to_max_width(frame: np.ndarray) -> tuple[np.ndarray, float]:
    """Return ``(downscaled_copy, scale_factor)``. Scale=1.0 means no resize."""
    h, w = frame.shape[:2]
    if w <= _MAX_OUT_WIDTH:
        return frame.copy(), 1.0
    scale = _MAX_OUT_WIDTH / float(w)
    new_size = (round(w * scale), round(h * scale))
    return cv2.resize(frame, new_size, interpolation=cv2.INTER_AREA), scale


def _put_label(
    img: np.ndarray,
    text: str,
    org: tuple[int, int],
    *,
    fg: tuple[int, int, int] = (255, 255, 255),
    bg: tuple[int, int, int] = (0, 0, 0),
    scale: float = 0.45,
    thickness: int = 1,
) -> None:
    """Draw ``text`` with a black halo + filled bg pill for legibility on
    busy frames. ``org`` is the bottom-left of the text per cv2 convention.
    """
    (tw, th), baseline = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)
    x, y = org
    pad = 2
    cv2.rectangle(
        img,
        (x - pad, y - th - pad),
        (x + tw + pad, y + baseline + pad),
        bg,
        -1,
    )
    cv2.putText(
        img,
        text,
        (x, y),
        cv2.FONT_HERSHEY_SIMPLEX,
        scale,
        fg,
        thickness,
        cv2.LINE_AA,
    )


def _overlay_mask(out: np.ndarray, mask: np.ndarray, *, alpha: float = 0.35) -> None:
    """Paint ``mask`` (uint8 0/255) as a red overlay onto ``out`` in-place."""
    if mask is None:
        return
    if mask.shape[:2] != out.shape[:2]:
        mask = cv2.resize(
            mask, (out.shape[1], out.shape[0]), interpolation=cv2.INTER_NEAREST
        )
    # Build a red layer only where the mask is on, then blend it in.
    red = np.zeros_like(out)
    red[..., 2] = 255  # BGR red
    m = (mask > 0)[..., None].astype(out.dtype)
    blended = cv2.addWeighted(out, 1.0 - alpha, red, alpha, 0)
    np.copyto(out, np.where(m, blended, out))


def _draw_line(out: np.ndarray, line: Line, scale: float) -> None:
    p1 = (round(line.p1.x * scale), round(line.p1.y * scale))
    p2 = (round(line.p2.x * scale), round(line.p2.y * scale))
    # Black halo first, white on top: stays visible on any backdrop.
    cv2.line(out, p1, p2, (0, 0, 0), 5, cv2.LINE_AA)
    cv2.line(out, p1, p2, (255, 255, 255), 2, cv2.LINE_AA)
    # Side labels: project the midpoint perpendicular to the line.
    mx, my = (p1[0] + p2[0]) // 2, (p1[1] + p2[1]) // 2
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    n = (dx * dx + dy * dy) ** 0.5 or 1.0
    nx, ny = -dy / n, dx / n  # left-hand normal (matches geometry.Line.side)
    off = 20
    a_pt = (int(mx + nx * off), int(my + ny * off))
    b_pt = (int(mx - nx * off), int(my - ny * off))
    _put_label(
        out,
        line.labels.a,
        a_pt,
        fg=(0, 255, 255),  # yellow for side A
        bg=(0, 0, 0),
        scale=0.5,
        thickness=1,
    )
    _put_label(
        out,
        line.labels.b,
        b_pt,
        fg=(0, 255, 255),
        bg=(0, 0, 0),
        scale=0.5,
        thickness=1,
    )


def _draw_header(out: np.ndarray, lines: list[str]) -> None:
    """Top-left status block. Lines are stacked vertically."""
    y = 18
    for ln in lines:
        _put_label(out, ln, (8, y), scale=0.5, thickness=1)
        y += 20


def render_diag(
    frame: np.ndarray,
    tracker: Any,
    line: Line,
    stream_cfg: StreamConfig,
    *,
    fps: float,
    stream_name: str,
) -> tuple[bytes | None, dict[str, Any]]:
    """Build the annotated JPEG + stats dict from a tracker's last frame.

    The tracker MUST already have ``process(frame)``-ed the same frame
    (i.e. its ``last_*`` cache is fresh). Returns ``(jpeg_bytes, stats)``;
    ``jpeg_bytes`` is ``None`` if encoding failed (logged silently — the
    caller can serve the previous diag.jpg or a placeholder).
    """
    h_src, w_src = frame.shape[:2]
    out, scale = _scale_to_max_width(frame)

    # 1) Mask overlay (motion + hybrid only)
    mask = getattr(tracker, "last_mask", None)
    if mask is not None and isinstance(mask, np.ndarray):
        _overlay_mask(out, mask)

    # 2) Raw motion blobs
    raw = getattr(tracker, "last_raw_observations", None) or []
    ambiguous_idx: set[int] = set(getattr(tracker, "last_ambiguous_indices", set()))
    blob_details: list[dict[str, Any]] = []
    for i, obs in enumerate(raw):
        x1, y1, x2, y2 = obs.x1, obs.y1, obs.x2, obs.y2
        w_obs = x2 - x1
        h_obs = y2 - y1
        area = float(w_obs * h_obs)
        ar = float(w_obs / max(h_obs, 1.0))
        is_amb = i in ambiguous_idx
        blob_details.append(
            {
                "i": i,
                "x1": float(x1),
                "y1": float(y1),
                "x2": float(x2),
                "y2": float(y2),
                "w": float(w_obs),
                "h": float(h_obs),
                "area": area,
                "aspect": ar,
                "ambiguous": is_amb,
            }
        )
        color = (0, 200, 255) if is_amb else (0, 220, 0)  # yellow / green
        px1 = round(x1 * scale)
        py1 = round(y1 * scale)
        px2 = round(x2 * scale)
        py2 = round(y2 * scale)
        cv2.rectangle(out, (px1, py1), (px2, py2), color, 2)
        tag = f"#{i} {int(w_obs)}x{int(h_obs)} A={int(area)} ar={ar:.2f}"
        _put_label(out, tag, (px1, max(12, py1 - 4)), fg=(0, 0, 0), bg=color, scale=0.4)

    # 3) YOLO sub-detections (hybrid only)
    yolo_subs = getattr(tracker, "last_yolo_subs", None) or []
    for sx1, sy1, sx2, sy2, conf in yolo_subs:
        px1 = round(sx1 * scale)
        py1 = round(sy1 * scale)
        px2 = round(sx2 * scale)
        py2 = round(sy2 * scale)
        cv2.rectangle(out, (px1, py1), (px2, py2), (255, 255, 0), 2)  # cyan
        _put_label(
            out,
            f"yolo {conf:.2f}",
            (px1, min(out.shape[0] - 4, py2 + 14)),
            fg=(0, 0, 0),
            bg=(255, 255, 0),
            scale=0.4,
        )

    # 4) YOLO-only mode: no motion mask, paint detections (with track id)
    method = stream_cfg.method
    yolo_dets_for_json: list[dict[str, Any]] = []
    if method == "yolo":
        dets = getattr(tracker, "last_detections", None) or []
        for d in dets:
            yolo_dets_for_json.append(
                {
                    "track_id": int(d.track_id),
                    "x1": float(d.x1),
                    "y1": float(d.y1),
                    "x2": float(d.x2),
                    "y2": float(d.y2),
                    "confidence": float(d.confidence),
                }
            )
            px1 = round(d.x1 * scale)
            py1 = round(d.y1 * scale)
            px2 = round(d.x2 * scale)
            py2 = round(d.y2 * scale)
            cv2.rectangle(out, (px1, py1), (px2, py2), (0, 220, 0), 2)
            _put_label(
                out,
                f"id {d.track_id} {d.confidence:.2f}",
                (px1, max(12, py1 - 4)),
                fg=(0, 0, 0),
                bg=(0, 220, 0),
                scale=0.4,
            )

    # 5) Counting line + side labels
    _draw_line(out, line, scale)

    # 6) Header
    refine_blobs = int(getattr(tracker, "last_refine_blobs", 0))
    refine_calls = int(getattr(tracker, "last_refine_calls", 0))
    refine_yields = int(getattr(tracker, "last_refine_yields", 0))
    header = [
        f"{stream_name}  method={method}  fps={fps:.1f}",
    ]
    if method in ("motion", "hybrid"):
        header.append(
            f"blobs={len(raw)} ambig={refine_blobs} yolo={refine_calls} yields={refine_yields}"
        )
        luminance = getattr(tracker, "last_luminance", None)
        low_light_strength = float(
            getattr(tracker, "last_low_light_strength", 0.0)
        )
        gamma = float(getattr(tracker, "last_gamma", 1.0))
        foreground_ratio = float(getattr(tracker, "last_foreground_ratio", 0.0))
        illumination_reset = bool(
            getattr(tracker, "last_illumination_reset", False)
        )
        if luminance is not None:
            reset_label = " reset" if illumination_reset else ""
            header.append(
                f"luma={float(luminance):.0f} gamma={gamma:.2f} "
                f"low-light={low_light_strength:.0%} "
                f"foreground={foreground_ratio:.0%}{reset_label}"
            )
    elif method == "yolo":
        header.append(f"persons={len(yolo_dets_for_json)}")
    _draw_header(out, header)

    # 7) Encode
    ok, buf = cv2.imencode(
        ".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), _JPEG_QUALITY]
    )
    jpeg = bytes(buf) if ok else None

    stats: dict[str, Any] = {
        "ts": time.time(),
        "stream": stream_name,
        "method": method,
        "fps": float(fps),
        "frame_w": int(w_src),
        "frame_h": int(h_src),
        "scale": float(scale),
        "blobs_total": len(raw),
        "ambiguous": refine_blobs,
        "yolo_calls": refine_calls,
        "yolo_yields": refine_yields,
        "blobs": blob_details,
        "yolo_subs": [
            {
                "x1": float(s[0]),
                "y1": float(s[1]),
                "x2": float(s[2]),
                "y2": float(s[3]),
                "confidence": float(s[4]),
            }
            for s in yolo_subs
        ],
        "detections": yolo_dets_for_json,
        "line": {
            "p1": [float(line.p1.x), float(line.p1.y)],
            "p2": [float(line.p2.x), float(line.p2.y)],
            "label_a": line.labels.a,
            "label_b": line.labels.b,
        },
        "thresholds": _threshold_snapshot(
            stream_cfg, frame_w=int(w_src), frame_h=int(h_src),
        ),
    }
    if method in ("motion", "hybrid"):
        stats["motion_state"] = {
            "luminance": getattr(tracker, "last_luminance", None),
            "low_light_strength": float(
                getattr(tracker, "last_low_light_strength", 0.0)
            ),
            "gamma": float(getattr(tracker, "last_gamma", 1.0)),
            "foreground_ratio": float(
                getattr(tracker, "last_foreground_ratio", 0.0)
            ),
            "illumination_reset": bool(
                getattr(tracker, "last_illumination_reset", False)
            ),
        }
    return jpeg, stats


def _threshold_snapshot(
    stream_cfg: StreamConfig, *, frame_w: int = 0, frame_h: int = 0
) -> dict[str, Any]:
    """Subset of the stream's tuning knobs relevant to interpreting blobs.

    When the stream uses ``mount_height_m``, we return the *derived*
    values (so the operator sees the numbers the tracker is actually
    using, not the now-ignored YAML defaults). Otherwise the explicit
    YAML blocks are shown verbatim.
    """
    out: dict[str, Any] = {
        "method": stream_cfg.method,
        "margin_px": float(stream_cfg.margin_px),
        "every_n": int(stream_cfg.every_n),
        "mount_height_m": stream_cfg.mount_height_m,
        "autotuned": stream_cfg.mount_height_m is not None,
    }

    if stream_cfg.mount_height_m is not None:
        from .autotune import derive_params

        tuned = derive_params(
            mount_height_m=stream_cfg.mount_height_m,
            frame_w=frame_w or 1080,
            frame_h=frame_h or 1920,
        )
        m_eff = tuned.motion
        h_eff = tuned.hybrid
        out["typical_person_area_px"] = int(tuned.typical_person_area_px)
        out["typical_person_diameter_px"] = int(tuned.typical_person_diameter_px)
    else:
        m_eff = stream_cfg.motion
        h_eff = stream_cfg.hybrid

    if stream_cfg.method in ("motion", "hybrid"):
        out["motion"] = {
            "min_area_px": int(m_eff.min_area),
            "max_area_px": int(m_eff.max_area),
            "history": int(m_eff.history),
            "var_threshold": float(m_eff.var_threshold),
            "match_dist": float(m_eff.match_dist),
            "morph_open_px": int(m_eff.morph_open_px),
            "morph_close_px": int(m_eff.morph_close_px),
            "morph_close_iter": int(m_eff.morph_close_iter),
            "process_scale": float(m_eff.process_scale),
            "low_light_mode": m_eff.low_light_mode,
            "low_light_threshold": float(m_eff.low_light_threshold),
            "low_light_target": float(m_eff.low_light_target),
            "low_light_max_gamma": float(m_eff.low_light_max_gamma),
            "illumination_guard": bool(m_eff.illumination_guard),
            "illumination_change_threshold": float(
                m_eff.illumination_change_threshold
            ),
            "max_foreground_ratio": float(m_eff.max_foreground_ratio),
            "split_oversized": bool(m_eff.split_oversized),
        }
    if stream_cfg.method == "hybrid":
        out["hybrid"] = {
            "ambiguous_area_px": int(h_eff.ambiguous_area_px),
            "ambiguous_aspect": float(h_eff.ambiguous_aspect),
            "crop_padding_px": int(h_eff.crop_padding_px),
            "yolo_conf": float(h_eff.yolo_conf),
            "yolo_imgsz": int(h_eff.yolo_imgsz),
            "fallback_to_motion": bool(h_eff.fallback_to_motion),
        }
    if stream_cfg.method == "yolo":
        y = stream_cfg.yolo
        out["yolo"] = {
            "model": y.model,
            "imgsz": int(y.imgsz),
            "conf": float(y.conf),
            "iou": float(y.iou),
            "half": bool(y.half),
            "device": y.device,
        }
    return out


def stats_to_json(stats: dict[str, Any]) -> str:
    """Serialise the stats dict to JSON with stable formatting."""
    return json.dumps(stats, separators=(",", ":"), ensure_ascii=False)
