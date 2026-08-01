"""Long-running per-stream worker.

One worker process handles exactly one stream. Lifecycle:

  1. Read config, set up DB connection.
  2. Build the detector + counter from the stream's config.
  3. Open the RTSP capture (with ffmpeg socket-timeout so the worker never
     hangs forever on a dead connection).
  4. Loop on frames:
       - Run detection + counting.
       - Insert new crossings into the DB.
       - Periodically upsert a health row (state, fps, totals).
  5. On read failure / stall / explicit error -> close, sleep with exponential
     backoff, reconnect.
  6. On SIGTERM / SIGINT -> write a final status row and exit cleanly.

Process-per-stream means a crash in one worker doesn't take down the others,
and Docker's restart policy is enough to recover from rare programming errors.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import cv2
from loguru import logger

from .config import Config, StreamConfig
from .counter import LineCounter, TrackedPoint
from .db import Database, EventRow, StatusRow
from .detector import PersonTracker, TrackPointStrategy
from .geometry import Line, Point, SideLabels
from .motion import MotionConfig, MotionTracker
from .tracking import SimpleTracker

# Configure ffmpeg-level timeouts BEFORE any cv2.VideoCapture is created.
# - stimeout: socket read timeout in microseconds (5 s).
# - rw_timeout: same idea for newer ffmpeg.
# - rtsp_transport=tcp: more reliable than UDP across NAT and over the LAN
#   we'll be operating on (festival WiFi).
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|stimeout;5000000|rw_timeout;5000000",
)


def _effective_motion_hybrid(
    stream_cfg: StreamConfig, *, frame_w: int = 0, frame_h: int = 0
) -> tuple[Any, Any]:
    """Return the (MotionParams, HybridParams) actually applied to the
    running tracker.

    When ``stream_cfg.mount_height_m`` is set, both blocks are DERIVED
    from a single physical value (camera height) plus the source frame
    dimensions. Otherwise we use the explicit ``motion`` / ``hybrid``
    sub-blocks from the YAML.

    Exposed at module scope so the diag renderer can display "what's
    actually running" rather than "what's in the raw YAML".
    """
    if stream_cfg.mount_height_m is not None:
        from .autotune import derive_params

        tuned = derive_params(
            mount_height_m=stream_cfg.mount_height_m,
            frame_w=frame_w or 1080,
            frame_h=frame_h or 1920,
        )
        return tuned.motion, tuned.hybrid
    return stream_cfg.motion, stream_cfg.hybrid


def _build_tracker(
    stream_cfg: StreamConfig,
    fps_hint: float = 15.0,
    *,
    frame_w: int = 0,
    frame_h: int = 0,
) -> PersonTracker | MotionTracker:
    """Build the detector specified in the stream's config."""
    if stream_cfg.method == "yolo":
        y = stream_cfg.yolo
        return PersonTracker(
            model_path=y.model,
            device=y.device,
            imgsz=y.imgsz,
            conf=y.conf,
            iou=y.iou,
            half=y.half,
            point_strategy=TrackPointStrategy(stream_cfg.point_strategy),
        )

    m, h_params = _effective_motion_hybrid(stream_cfg, frame_w=frame_w, frame_h=frame_h)
    motion_config = MotionConfig(
        history=m.history,
        var_threshold=m.var_threshold,
        min_area_px=m.min_area,
        max_area_px=m.max_area,
        morph_open_px=m.morph_open_px,
        morph_close_px=m.morph_close_px,
        morph_close_iter=m.morph_close_iter,
        process_scale=m.process_scale,
        low_light_mode=m.low_light_mode,
        low_light_threshold=m.low_light_threshold,
        low_light_target=m.low_light_target,
        low_light_max_gamma=m.low_light_max_gamma,
        illumination_guard=m.illumination_guard,
        illumination_change_threshold=m.illumination_change_threshold,
        max_foreground_ratio=m.max_foreground_ratio,
        split_oversized=m.split_oversized,
    )
    blob_tracker = SimpleTracker(
        max_match_distance_px=m.match_dist,
        min_iou=m.min_iou,
        min_hits_to_confirm=m.min_hits,
        max_miss_frames=max(int(fps_hint), 1),
    )
    point_strategy = TrackPointStrategy(stream_cfg.point_strategy)

    if stream_cfg.method == "hybrid":
        from .hybrid import HybridConfig, HybridTracker

        y = stream_cfg.yolo
        return HybridTracker(
            motion_config=motion_config,
            hybrid_config=HybridConfig(
                ambiguous_area_px=h_params.ambiguous_area_px,
                ambiguous_aspect=h_params.ambiguous_aspect,
                crop_padding_px=h_params.crop_padding_px,
                yolo_conf=h_params.yolo_conf,
                yolo_imgsz=h_params.yolo_imgsz,
                fallback_to_motion=h_params.fallback_to_motion,
            ),
            tracker=blob_tracker,
            point_strategy=point_strategy,
            yolo_model_path=y.model,
            yolo_device=y.device,
            yolo_half=y.half,
        )

    return MotionTracker(
        config=motion_config,
        tracker=blob_tracker,
        point_strategy=point_strategy,
    )


def _build_line(stream_cfg: StreamConfig) -> Line:
    x1, y1, x2, y2 = stream_cfg.line
    return Line(
        p1=Point(x1, y1),
        p2=Point(x2, y2),
        labels=SideLabels(a=stream_cfg.label_a, b=stream_cfg.label_b),
    )


class ConfigWatcher(threading.Thread):
    """Background poll of the config file's mtime.

    When the file changes (the dashboard saved new calibration), we set the
    ``reload_event`` so the worker's inner loop can stop, re-read config and
    reconnect with the new line / labels.

    Polling is dumb but reliable across bind-mounts, NFS and Docker volumes —
    inotify is famously flaky in those contexts.
    """

    def __init__(
        self,
        config_path: Path,
        shutdown: threading.Event,
        *,
        poll_interval_s: float = 2.0,
    ) -> None:
        super().__init__(daemon=True, name="ConfigWatcher")
        self.config_path = config_path
        self.shutdown = shutdown
        self.poll_interval_s = poll_interval_s
        self.reload_event = threading.Event()
        try:
            self._mtime = config_path.stat().st_mtime
        except FileNotFoundError:
            self._mtime = 0.0

    def run(self) -> None:
        while not self.shutdown.is_set():
            try:
                m = self.config_path.stat().st_mtime
                if m != self._mtime:
                    self._mtime = m
                    logger.info("config file changed: {} -> reload", self.config_path)
                    self.reload_event.set()
            except FileNotFoundError:
                pass
            if self.shutdown.wait(self.poll_interval_s):
                break

    def consume(self) -> bool:
        """Atomically check + clear the reload flag."""
        if self.reload_event.is_set():
            self.reload_event.clear()
            return True
        return False


class StreamWorker:
    """Owns the loop for a single stream."""

    def __init__(
        self,
        stream_name: str,
        config: Config,
        config_path: Path,
        db: Database,
        shutdown_event: threading.Event,
        snapshot_interval_s: float = 5.0,
        config_watcher: ConfigWatcher | None = None,
    ) -> None:
        if stream_name not in config.streams:
            raise KeyError(f"Stream {stream_name!r} not present in config")
        self.stream_name = stream_name
        self.config = config
        self.config_path = config_path
        self.stream_cfg = config.streams[stream_name]
        self.db = db
        self.shutdown = shutdown_event
        self.snapshot_interval_s = snapshot_interval_s
        self.config_watcher = config_watcher

        self.url = config.rtsp_url_for(stream_name)
        self.line = _build_line(self.stream_cfg)
        self.counter = LineCounter(self.line, margin_px=self.stream_cfg.margin_px)
        # Lazy: tracker is built per-connection because OpenCV / ByteTrack
        # internal state survives a reconnect badly.
        self._frame_times: deque[float] = deque(maxlen=120)
        snapshots_dir = Path("/state/snapshots")
        self._snapshot_path = snapshots_dir / f"{stream_name}.jpg"
        # Diag artefacts live next to the snapshot so they share the same
        # bind-mount and lifecycle. Existence + mtime of the heartbeat file
        # signal "an operator is watching the diag modal" (touched by the
        # dashboard on every poll). When the heartbeat goes stale we stop
        # writing diag frames so an idle worker pays no cost.
        self._diag_jpg_path = snapshots_dir / f"{stream_name}.diag.jpg"
        self._diag_json_path = snapshots_dir / f"{stream_name}.diag.json"
        self._diag_heartbeat_path = snapshots_dir / f"{stream_name}.diag.heartbeat"

    # -- public ---------------------------------------------------------------

    def run(self) -> None:
        """Outer loop: reconnect with exponential backoff until shutdown."""
        backoff = 1.0
        while not self.shutdown.is_set():
            self._publish_status(state="reconnecting", error=None)
            try:
                self._connect_and_process()
                # Clean exit: either the stream ended, or a config-reload was
                # requested. Either way, reset backoff so the reconnect is
                # immediate-feeling.
                backoff = 1.0
                if self.config_watcher is not None and self.config_watcher.consume():
                    self._apply_reloaded_config()
            except KeyboardInterrupt:
                break
            except Exception as exc:
                logger.exception(
                    "[{}] worker error: {} -- reconnect in {:.1f}s",
                    self.stream_name,
                    exc,
                    backoff,
                )
                self._publish_status(state="error", error=str(exc))

            if self.shutdown.wait(backoff):
                break
            backoff = min(backoff * 2.0, self.config.reconnect_max_s)

        self._publish_status(state="idle", error=None)
        logger.info("[{}] worker stopped cleanly", self.stream_name)

    def _stream_config_changed_on_disk(self) -> bool:
        """Compare the on-disk YAML's slice for this stream against the one
        we're currently running with.

        We compare the pydantic ``model_dump()`` so coerced types match
        (e.g. ``[120, 265, 640, 265]`` from YAML equals our tuple).
        On parse error we return ``False`` (treat as "no change"): the next
        successful reload will pick it up.
        """
        try:
            new_cfg = Config.from_yaml(self.config_path)
        except Exception:
            return False
        new_stream = new_cfg.streams.get(self.stream_name)
        if new_stream is None:
            # Our stream was removed/renamed — the supervisor will kill us,
            # but in the meantime, treat as changed so we don't keep
            # running on a stale cap.
            return True
        return new_stream.model_dump() != self.stream_cfg.model_dump()

    def _apply_reloaded_config(self) -> None:
        """Re-read the YAML and rebuild Line/Counter for this stream."""
        try:
            new_cfg = Config.from_yaml(self.config_path)
        except Exception:
            logger.exception(
                "[{}] failed to reload config, keeping previous", self.stream_name
            )
            return
        if self.stream_name not in new_cfg.streams:
            logger.warning(
                "[{}] config reload dropped this stream; keeping previous",
                self.stream_name,
            )
            return
        old = self.stream_cfg
        self.config = new_cfg
        self.stream_cfg = new_cfg.streams[self.stream_name]
        self.line = _build_line(self.stream_cfg)
        self.counter = LineCounter(self.line, margin_px=self.stream_cfg.margin_px)
        logger.info(
            "[{}] config reloaded: line {} -> {}, labels {}->{} / {}->{}, margin {}->{}",
            self.stream_name,
            old.line,
            self.stream_cfg.line,
            old.label_a,
            self.stream_cfg.label_a,
            old.label_b,
            self.stream_cfg.label_b,
            old.margin_px,
            self.stream_cfg.margin_px,
        )

    # -- internals ------------------------------------------------------------

    def _connect_and_process(self) -> None:
        logger.info("[{}] opening {}", self.stream_name, self.url)
        cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        # OpenCV 4.7+ supports per-capture timeouts. Best-effort; not all
        # backends honor them but it doesn't hurt to set them.
        try:
            cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000)
            cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000)
        except cv2.error:
            pass
        if not cap.isOpened():
            cap.release()
            raise ConnectionError(f"Could not open RTSP stream {self.url}")

        fps_hint = cap.get(cv2.CAP_PROP_FPS) or 15.0
        frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        tracker = _build_tracker(
            self.stream_cfg, fps_hint=fps_hint, frame_w=frame_w, frame_h=frame_h,
        )
        # Fresh per-connection state.
        self.counter.reset()
        self._frame_times.clear()

        last_frame_at = time.monotonic()
        last_status_at = 0.0
        last_snapshot_at = 0.0
        last_diag_at = 0.0
        frame_idx = 0

        try:
            while not self.shutdown.is_set():
                # Yield to config reload — but only if THIS stream's slice
                # of the YAML actually changed. Edits to other streams or
                # to the `sites:` block (capacity, occupancy reset, …) bump
                # the file's mtime too, and we don't want to drop the RTSP
                # connection for those: a 1-2 s blip per worker per save is
                # very visible in the dashboard when the operator is busy
                # configuring sites.
                if self.config_watcher is not None and self.config_watcher.reload_event.is_set():
                    if self._stream_config_changed_on_disk():
                        logger.info("[{}] stream config changed, closing cap", self.stream_name)
                        return
                    # Same stream block; consume the flag so we don't busy-spin.
                    self.config_watcher.consume()
                    logger.debug(
                        "[{}] YAML touched but stream unchanged, keeping cap open",
                        self.stream_name,
                    )

                ok, frame = cap.read()
                now = time.monotonic()

                if not ok:
                    # cap.read() returned False: either EOF or a read error.
                    if (now - last_frame_at) >= self.config.stall_timeout_s:
                        raise ConnectionError("stream stalled (no frames within timeout)")
                    # Transient: short sleep, try again.
                    if self.shutdown.wait(0.1):
                        break
                    continue

                last_frame_at = now
                frame_idx += 1
                if self.stream_cfg.every_n > 1 and (frame_idx - 1) % self.stream_cfg.every_n:
                    continue

                self._frame_times.append(now)
                _detections, tracked = self._process_frame(tracker, frame)
                events = self.counter.update(tracked)
                if events:
                    self._persist_events(events, frame_idx=frame_idx)

                if (now - last_status_at) >= self.config.status_interval_s:
                    self._publish_status(state="streaming", error=None, last_frame_at=time.time())
                    last_status_at = now

                if (now - last_snapshot_at) >= self.snapshot_interval_s:
                    self._write_snapshot(frame)
                    last_snapshot_at = now

                # Diag is opt-in via the dashboard's heartbeat. Polling
                # the modal every ~700 ms keeps the file fresh; we re-check
                # every ~0.2 s here so refresh latency stays low while the
                # operator tunes thresholds.
                if (now - last_diag_at) >= 0.2 and self._diag_active():
                    self._write_diag(frame, tracker)
                    last_diag_at = now
        finally:
            cap.release()

    def _process_frame(self, tracker: Any, frame: Any) -> tuple[list, list[TrackedPoint]]:
        return tracker.process(frame)

    def _persist_events(self, events: list, frame_idx: int) -> None:
        if not events:
            return
        now = time.time()
        rows: list[EventRow] = []
        for ev in events:
            if ev.from_side.name == "B" and ev.to_side.name == "A":
                direction = f"{self.line.labels.b}->{self.line.labels.a}"
            elif ev.from_side.name == "A" and ev.to_side.name == "B":
                direction = f"{self.line.labels.a}->{self.line.labels.b}"
            else:
                continue
            rows.append(
                EventRow(
                    stream=self.stream_name,
                    ts_unix=now,
                    frame_idx=frame_idx,
                    track_id=ev.track_id,
                    from_side=ev.from_side.name,
                    to_side=ev.to_side.name,
                    direction_label=direction,
                )
            )
        if rows:
            self.db.insert_events(rows)
            logger.info(
                "[{}] +{} crossings: {}",
                self.stream_name,
                len(rows),
                ", ".join(r.direction_label for r in rows),
            )

    def _publish_status(
        self,
        *,
        state: str,
        error: str | None,
        last_frame_at: float | None = None,
    ) -> None:
        stats = self.counter.stats()
        fps = self._recent_fps()
        self.db.upsert_status(
            StatusRow(
                stream=self.stream_name,
                state=state,
                last_frame_at=last_frame_at,
                fps_recent=fps,
                a_to_b_total=stats.a_to_b,
                b_to_a_total=stats.b_to_a,
                active_tracks=stats.active_tracks,
                label_a=self.line.labels.a,
                label_b=self.line.labels.b,
                error_msg=error,
            )
        )

    def _recent_fps(self) -> float:
        if len(self._frame_times) < 2:
            return 0.0
        dt = self._frame_times[-1] - self._frame_times[0]
        if dt <= 0:
            return 0.0
        return (len(self._frame_times) - 1) / dt

    def _write_snapshot(self, frame: Any) -> None:
        """Persist the current frame so the dashboard can show it for calibration.

        We encode in-memory (cv2.imencode) and write the bytes through a
        ``.tmp`` file before ``os.replace`` so the dashboard never sees a
        half-written JPEG. Best-effort: snapshot I/O errors are logged but
        never crash the loop.
        """
        try:
            self._snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
            if not ok:
                logger.warning("[{}] snapshot encode returned False", self.stream_name)
                return
            tmp = self._snapshot_path.with_name(self._snapshot_path.name + ".tmp")
            tmp.write_bytes(bytes(buf))
            os.replace(tmp, self._snapshot_path)
        except Exception as exc:
            logger.warning("[{}] snapshot write failed: {}", self.stream_name, exc)

    # -- diag (heartbeat-gated) ----------------------------------------------

    # How recently the heartbeat file must have been touched for diag to
    # count as "on". The dashboard modal polls every ~700 ms, so 5 s gives
    # us comfortable margin for a temporary network blip + tells us to
    # shut diag off promptly when the operator closes the modal.
    _DIAG_HEARTBEAT_TTL_S: float = 5.0

    def _diag_active(self) -> bool:
        """``True`` iff someone touched ``self._diag_heartbeat_path`` recently."""
        try:
            age = time.time() - self._diag_heartbeat_path.stat().st_mtime
        except FileNotFoundError:
            return False
        except OSError:
            return False
        return age <= self._DIAG_HEARTBEAT_TTL_S

    def _write_diag(self, frame: Any, tracker: Any) -> None:
        """Build + write the annotated diag JPEG and stats JSON.

        Uses ``ppl_counter.diag.render_diag`` against the tracker's cached
        ``last_*`` attributes, which were populated by the same frame's
        ``tracker.process(frame)`` a few lines above. Best-effort: any
        rendering failure is logged once and we move on — the next
        regular snapshot still works.
        """
        try:
            from .diag import render_diag, stats_to_json

            jpeg, stats = render_diag(
                frame,
                tracker,
                self.line,
                self.stream_cfg,
                fps=self._recent_fps(),
                stream_name=self.stream_name,
            )
            if jpeg is None:
                return
            self._diag_jpg_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_jpg = self._diag_jpg_path.with_name(self._diag_jpg_path.name + ".tmp")
            tmp_jpg.write_bytes(jpeg)
            os.replace(tmp_jpg, self._diag_jpg_path)
            tmp_json = self._diag_json_path.with_name(self._diag_json_path.name + ".tmp")
            tmp_json.write_text(stats_to_json(stats), encoding="utf-8")
            os.replace(tmp_json, self._diag_json_path)
        except Exception as exc:
            logger.warning("[{}] diag write failed: {}", self.stream_name, exc)


def install_signal_handlers(shutdown: threading.Event) -> None:
    """Install SIGTERM/SIGINT handlers that set ``shutdown``.

    Called from the main thread only; this is a Python-language constraint on
    the `signal` module.
    """

    def _handler(signum: int, _frame: Any) -> None:
        logger.info("received signal {} -- shutting down", signum)
        shutdown.set()

    signal.signal(signal.SIGTERM, _handler)
    signal.signal(signal.SIGINT, _handler)
