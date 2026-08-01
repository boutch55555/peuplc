"""Command line entry points.

Commands:

* ``peuplc info``               — versions + GPU availability.
* ``peuplc pick-line``          — click two points on a video frame.
* ``peuplc count``              — POC: detect + count on a local mp4 file.
* ``peuplc worker``             — long-running RTSP -> SQLite loop.
* ``peuplc dashboard``          — FastAPI dashboard (HTML + SSE).
* ``peuplc streams init``       — bootstrap a default streams.yaml.
* ``peuplc streams status``     — print live status from SQLite.
* ``peuplc phones list``        — list phones from manifest + ADB state.
* ``peuplc phones provision``   — apply ADB-driven settings to phones.

The CLI is intentionally thin: real work lives in the library modules.
"""

from __future__ import annotations

import csv
import sys
import time
from pathlib import Path
from typing import Annotated

import cv2
import typer
from loguru import logger
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import Config, MotionParams, StreamConfig, YoloParams
from .counter import LineCounter
from .db import Database
from .detector import PersonTracker, TrackPointStrategy
from .geometry import Line, Point, SideLabels
from .motion import MotionConfig, MotionTracker
from .render import draw_detections, draw_line, draw_stats
from .tracking import SimpleTracker

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="People counter for festival entrances (top-down camera, line crossing).",
)
console = Console()


def _parse_line(spec: str, frame_w: int, frame_h: int) -> tuple[Point, Point]:
    """Parse a ``--line`` spec.

    Accepts either absolute pixels (``"x1,y1,x2,y2"``) or normalized
    coordinates with an ``n:`` prefix (``"n:0.1,0.5,0.9,0.5"``).
    """
    spec = spec.strip()
    normalized = False
    if spec.startswith("n:"):
        spec = spec[2:]
        normalized = True
    parts = [p.strip() for p in spec.split(",")]
    if len(parts) != 4:
        raise typer.BadParameter(
            "Expected 4 comma-separated values: x1,y1,x2,y2 (use 'n:' prefix for normalized)."
        )
    try:
        x1, y1, x2, y2 = (float(p) for p in parts)
    except ValueError as exc:
        raise typer.BadParameter(f"Could not parse line coordinates: {exc}") from exc
    if normalized:
        x1 *= frame_w
        x2 *= frame_w
        y1 *= frame_h
        y2 *= frame_h
    return Point(x1, y1), Point(x2, y2)


@app.command()
def info() -> None:
    """Print package version and GPU availability."""
    table = Table(title="peuplc")
    table.add_column("key", style="cyan")
    table.add_column("value", style="white")
    table.add_row("version", __version__)
    table.add_row("python", sys.version.split()[0])

    try:
        import torch

        table.add_row("torch", torch.__version__)
        table.add_row("cuda available", str(torch.cuda.is_available()))
        if torch.cuda.is_available():
            table.add_row("cuda device", torch.cuda.get_device_name(0))
            table.add_row("cuda devices", str(torch.cuda.device_count()))
    except ImportError:
        table.add_row("torch", "[red]not installed[/red]")

    try:
        import ultralytics

        table.add_row("ultralytics", ultralytics.__version__)
    except ImportError:
        table.add_row("ultralytics", "[red]not installed[/red]")

    table.add_row("opencv", cv2.__version__)
    console.print(table)


@app.command("pick-line")
def pick_line(
    video: Annotated[Path, typer.Argument(exists=True, readable=True)],
    frame_index: Annotated[int, typer.Option(help="Which frame to use for picking.")] = 0,
) -> None:
    """Interactively pick the counting line by clicking two points on a frame.

    Prints the resulting ``--line`` argument so you can paste it into
    ``peuplc count ...``.
    """
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise typer.BadParameter(f"Could not open video: {video}")
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise typer.BadParameter(f"Could not read frame {frame_index} from {video}.")

    h, w = frame.shape[:2]
    points: list[tuple[int, int]] = []
    display = frame.copy()
    window = "pick-line (click 2 points, ESC to cancel)"

    def on_mouse(event: int, x: int, y: int, _flags: int, _param: object) -> None:
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 2:
            points.append((x, y))
            cv2.circle(display, (x, y), 6, (0, 200, 0), -1, cv2.LINE_AA)
            if len(points) == 2:
                cv2.line(display, points[0], points[1], (220, 120, 0), 3, cv2.LINE_AA)
            cv2.imshow(window, display)

    cv2.namedWindow(window, cv2.WINDOW_NORMAL)
    cv2.imshow(window, display)
    cv2.setMouseCallback(window, on_mouse)

    while True:
        key = cv2.waitKey(20) & 0xFF
        if key == 27:  # ESC
            cv2.destroyAllWindows()
            console.print("[yellow]cancelled[/yellow]")
            raise typer.Exit(1)
        if len(points) == 2:
            cv2.waitKey(500)
            cv2.destroyAllWindows()
            break

    (x1, y1), (x2, y2) = points
    console.print(f"frame: {w}x{h}")
    console.print(f"  pixel:      --line {x1},{y1},{x2},{y2}")
    console.print(
        f"  normalized: --line n:{x1 / w:.4f},{y1 / h:.4f},{x2 / w:.4f},{y2 / h:.4f}"
    )


@app.command()
def count(
    video: Annotated[Path, typer.Argument(exists=True, readable=True, help="Input video file.")],
    line: Annotated[
        str,
        typer.Option(
            "--line",
            "-l",
            help="Counting line: 'x1,y1,x2,y2' (pixels) or 'n:x1,y1,x2,y2' (normalized).",
        ),
    ],
    method: Annotated[
        str,
        typer.Option(
            "--method",
            help=(
                "Detection method: 'yolo' (COCO person detector via Ultralytics) "
                "or 'motion' (BGS + connected components; preferred for top-down fixed cameras)."
            ),
        ),
    ] = "motion",
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Annotated MP4 output path."),
    ] = None,
    csv_out: Annotated[
        Path | None,
        typer.Option("--csv", help="CSV log of crossing events."),
    ] = None,
    # --- YOLO-only ---------------------------------------------------------
    model: Annotated[
        str,
        typer.Option("--model", "-m", help="[yolo] YOLO weights file or model name."),
    ] = "yolo11n.pt",
    imgsz: Annotated[int, typer.Option(help="[yolo] Inference image size (longest side).")] = 960,
    conf: Annotated[float, typer.Option(help="[yolo] Detection confidence threshold.")] = 0.25,
    iou: Annotated[float, typer.Option(help="[yolo] NMS IoU threshold.")] = 0.5,
    device: Annotated[
        str | None, typer.Option(help="[yolo] CUDA device id, e.g. '0', or 'cpu'.")
    ] = None,
    half: Annotated[bool, typer.Option(help="[yolo] Use FP16 inference (CUDA only).")] = False,
    # --- Motion-only -------------------------------------------------------
    min_area: Annotated[
        int, typer.Option(help="[motion] Minimum blob area (pixels) to count as a person.")
    ] = 1000,
    max_area: Annotated[
        int, typer.Option(help="[motion] Maximum blob area (pixels).")
    ] = 50000,
    bgs_history: Annotated[
        int, typer.Option(help="[motion] BGS history length (frames).")
    ] = 300,
    bgs_var: Annotated[
        float, typer.Option(help="[motion] BGS variance threshold (lower = more sensitive).")
    ] = 20.0,
    match_dist: Annotated[
        float, typer.Option(help="[motion] Max centroid distance (px) for track association.")
    ] = 80.0,
    min_hits: Annotated[
        int, typer.Option(help="[motion] Min consecutive hits before a track is reported.")
    ] = 3,
    low_light: Annotated[
        bool,
        typer.Option(
            "--low-light/--no-low-light",
            help="[motion] Grayscale BGS + adaptive gamma for dark scenes.",
        ),
    ] = True,
    split_oversized: Annotated[
        bool,
        typer.Option(
            "--split-oversized/--no-split-oversized",
            help="[motion] Experimentally watershed-split merged groups.",
        ),
    ] = False,
    # --- Common ------------------------------------------------------------
    margin_px: Annotated[
        float,
        typer.Option(
            help=(
                "Hysteresis margin around the line, in pixels. Tune per camera: "
                "small (5-10) for clean head detections, larger (20-40) for jittery "
                "motion blobs from groups of people."
            ),
        ),
    ] = 20.0,
    point: Annotated[
        str,
        typer.Option(help="Track point: 'centroid' (top-down) or 'bottom' (oblique)."),
    ] = "centroid",
    label_a: Annotated[str, typer.Option(help="Label for side A (cross > 0).")] = "a",
    label_b: Annotated[str, typer.Option(help="Label for side B (cross < 0).")] = "b",
    show: Annotated[bool, typer.Option(help="Show a live preview window while processing.")] = False,
    every_n: Annotated[
        int,
        typer.Option(
            help="Process every N-th frame (1 = all). Crossings still attribute to original time."
        ),
    ] = 1,
) -> None:
    """Count line crossings on a local video file."""
    method_lc = method.lower()
    if method_lc not in {"yolo", "motion"}:
        raise typer.BadParameter(f"--method must be 'yolo' or 'motion', got {method!r}")

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise typer.BadParameter(f"Could not open video: {video}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)

    p1, p2 = _parse_line(line, width, height)
    counting_line = Line(p1=p1, p2=p2, labels=SideLabels(a=label_a, b=label_b))
    counter = LineCounter(counting_line, margin_px=margin_px)

    tracker: PersonTracker | MotionTracker
    if method_lc == "yolo":
        tracker = PersonTracker(
            model_path=model,
            device=device,
            imgsz=imgsz,
            conf=conf,
            iou=iou,
            half=half,
            point_strategy=TrackPointStrategy(point),
        )
    else:
        tracker = MotionTracker(
            config=MotionConfig(
                history=bgs_history,
                var_threshold=bgs_var,
                min_area_px=min_area,
                max_area_px=max_area,
                low_light_mode="auto" if low_light else "off",
                split_oversized=split_oversized,
            ),
            tracker=SimpleTracker(
                max_match_distance_px=match_dist,
                min_hits_to_confirm=min_hits,
                max_miss_frames=int(fps),  # 1 second tolerance
            ),
            point_strategy=TrackPointStrategy(point),
        )

    writer: cv2.VideoWriter | None = None
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")  # type: ignore[attr-defined]
        writer = cv2.VideoWriter(str(output), fourcc, fps, (width, height))
        if not writer.isOpened():
            raise typer.BadParameter(f"Could not open writer for {output}.")

    csv_writer = None
    csv_file = None
    if csv_out is not None:
        csv_out.parent.mkdir(parents=True, exist_ok=True)
        csv_file = csv_out.open("w", newline="", encoding="utf-8")
        csv_writer = csv.writer(csv_file)
        csv_writer.writerow(
            ["frame_idx", "time_s", "track_id", "from_side", "to_side", "direction_label"]
        )

    logger.info(
        "Opened {} ({}x{} @ {:.2f} fps, {} frames). Method: {}. Line: {} -> {}",
        video,
        width,
        height,
        fps,
        total_frames,
        method_lc,
        p1,
        p2,
    )

    start = time.monotonic()
    frame_idx = 0
    processed = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frame_idx += 1
            if every_n > 1 and (frame_idx - 1) % every_n != 0:
                continue
            processed += 1

            detections, tracked = tracker.process(frame)
            events = counter.update(tracked)

            if csv_writer is not None and events:
                t_s = frame_idx / fps
                for ev in events:
                    direction = (
                        f"{ev.from_side.name.lower()}_to_{ev.to_side.name.lower()}"
                    )
                    label = (
                        counting_line.labels.b + "->" + counting_line.labels.a
                        if direction == "b_to_a"
                        else counting_line.labels.a + "->" + counting_line.labels.b
                    )
                    csv_writer.writerow(
                        [frame_idx, f"{t_s:.3f}", ev.track_id, ev.from_side.name, ev.to_side.name, label]
                    )

            if writer is not None or show:
                draw_detections(frame, detections)
                draw_line(frame, counting_line)
                draw_stats(frame, counter.stats(), counting_line)
                if writer is not None:
                    writer.write(frame)
                if show:
                    cv2.imshow("peuplc", frame)
                    if (cv2.waitKey(1) & 0xFF) == 27:
                        logger.info("Aborted by user (ESC).")
                        break

            if processed % 60 == 0:
                stats = counter.stats()
                elapsed = time.monotonic() - start
                logger.info(
                    "frame {}/{} | proc {} | {:.1f} fps | {}->{}: {} | {}->{}: {}",
                    frame_idx,
                    total_frames or "?",
                    processed,
                    processed / elapsed if elapsed > 0 else 0.0,
                    counting_line.labels.b,
                    counting_line.labels.a,
                    stats.b_to_a,
                    counting_line.labels.a,
                    counting_line.labels.b,
                    stats.a_to_b,
                )
    finally:
        cap.release()
        if writer is not None:
            writer.release()
        if csv_file is not None:
            csv_file.close()
        if show:
            cv2.destroyAllWindows()

    elapsed = time.monotonic() - start
    stats = counter.stats()

    table = Table(title="Résultats")
    table.add_column("métrique", style="cyan")
    table.add_column("valeur", style="white", justify="right")
    table.add_row("frames lues", str(frame_idx))
    table.add_row("frames traitées", str(processed))
    table.add_row("durée wallclock", f"{elapsed:.1f}s")
    table.add_row("FPS traitement", f"{processed / elapsed if elapsed > 0 else 0:.1f}")
    table.add_row(f"{counting_line.labels.b} → {counting_line.labels.a}", str(stats.b_to_a))
    table.add_row(f"{counting_line.labels.a} → {counting_line.labels.b}", str(stats.a_to_b))
    table.add_row(f"net ({counting_line.labels.a})", f"{stats.net:+d}")
    console.print(table)


###############################################################################
# Streams sub-app: bootstrap config + inspect live status
###############################################################################
streams_app = typer.Typer(help="Manage the per-stream YAML config and live status.")
app.add_typer(streams_app, name="streams")


_DEFAULT_STREAMS_YAML_HEADER = """# peuplc worker config. One section per festival entrance / camera.
# After editing, restart the affected worker(s):
#   docker compose restart workers
#
# `line` is the counting tripwire in source frame pixels (x1,y1,x2,y2). Use
# `peuplc pick-line <video>` to grab coordinates from a sample frame.
#
"""


@streams_app.command("init")
def streams_init(
    output: Annotated[
        Path, typer.Option("--output", "-o", help="Where to write the config.")
    ] = Path("/state/streams.yaml"),
    n_streams: Annotated[int, typer.Option(help="Number of entrances to seed.")] = 6,
    force: Annotated[bool, typer.Option(help="Overwrite if the file exists.")] = False,
) -> None:
    """Bootstrap a default ``streams.yaml`` with sensible defaults."""
    import yaml

    if output.exists() and not force:
        raise typer.BadParameter(f"{output} already exists; pass --force to overwrite.")

    streams = {}
    for i in range(1, n_streams + 1):
        # Default line: horizontal across the middle of a 1920x1080 frame.
        # Operator MUST adjust per-site with `peuplc pick-line`.
        streams[f"entrance{i}"] = StreamConfig(
            line=(100, 540, 1820, 540),
            label_a="sortie",
            label_b="entree",
            method="motion",
            margin_px=30,
            motion=MotionParams(),
            yolo=YoloParams(),
        ).model_dump()

    config = {
        "db_path": "/state/counts.db",
        "rtsp_base": "rtsp://mediamtx:8554",
        "stall_timeout_s": 8.0,
        "reconnect_max_s": 30.0,
        "status_interval_s": 2.0,
        "streams": streams,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as fh:
        fh.write(_DEFAULT_STREAMS_YAML_HEADER)
        yaml.safe_dump(config, fh, sort_keys=False, default_flow_style=False)
    console.print(f"[green]Wrote {output}[/green]  ({n_streams} streams)")


@streams_app.command("status")
def streams_status(
    config_path: Annotated[
        Path, typer.Option("--config", "-c", help="Path to streams.yaml.")
    ] = Path("/state/streams.yaml"),
) -> None:
    """Print the live status of all known streams from the SQLite DB."""
    cfg = Config.from_yaml(config_path)
    db = Database(cfg.db_path)
    statuses = db.list_statuses()
    table = Table(title="Live stream status")
    for col in ("stream", "state", "fps", "b->a", "a->b", "active", "last_frame", "error"):
        table.add_column(col)

    now = time.time()
    by_name = {s.stream: s for s in statuses}
    for name in cfg.streams:
        st = by_name.get(name)
        if st is None:
            table.add_row(name, "[grey50]unknown[/grey50]", "-", "-", "-", "-", "-", "-")
            continue
        age = "-" if st.last_frame_at is None else f"{now - st.last_frame_at:.1f}s ago"
        label_b = st.label_b or "b"
        label_a = st.label_a or "a"
        table.add_row(
            st.stream,
            st.state,
            f"{st.fps_recent:.1f}",
            f"{st.b_to_a_total} ({label_b}->{label_a})",
            f"{st.a_to_b_total} ({label_a}->{label_b})",
            str(st.active_tracks),
            age,
            st.error_msg or "",
        )
    console.print(table)
    db.close()


###############################################################################
# `worker` command — actual long-running per-stream process
###############################################################################
@app.command()
def worker(
    stream: Annotated[str, typer.Option("--stream", "-s", help="Stream name (key in streams.yaml).")],
    config_path: Annotated[
        Path, typer.Option("--config", "-c", help="Path to streams.yaml.")
    ] = Path("/state/streams.yaml"),
) -> None:
    """Run the long-running RTSP -> detection -> counting -> SQLite loop."""
    import threading

    from .worker import StreamWorker, install_signal_handlers

    cfg = Config.from_yaml(config_path)
    if stream not in cfg.streams:
        raise typer.BadParameter(
            f"Stream {stream!r} not in config. Known: {sorted(cfg.streams)}"
        )

    db = Database(cfg.db_path)
    shutdown = threading.Event()
    install_signal_handlers(shutdown)

    from .worker import ConfigWatcher

    watcher = ConfigWatcher(config_path, shutdown)
    watcher.start()

    logger.info("starting worker for stream {!r} (url={})", stream, cfg.rtsp_url_for(stream))
    w = StreamWorker(
        stream_name=stream,
        config=cfg,
        config_path=config_path,
        db=db,
        shutdown_event=shutdown,
        config_watcher=watcher,
    )
    try:
        w.run()
    finally:
        db.close()


###############################################################################
# `workers` command — multi-stream supervisor
###############################################################################
@app.command()
def workers(
    config_path: Annotated[
        Path,
        typer.Option("--config", "-c", help="streams.yaml path"),
    ] = Path("/config/streams.yaml"),
    sync_interval_s: Annotated[
        float,
        typer.Option(help="How often to poll the config file for added/removed streams."),
    ] = 2.0,
) -> None:
    """Run one worker thread per *enabled* stream in ``streams.yaml``.

    The supervisor watches the config file: toggle ``enabled: true/false`` on
    a stream and a thread is spawned / killed within ~2 s with no restart.
    Per-stream parameter changes (line, labels, margin) keep going through
    each worker's own ConfigWatcher and trigger a fast reconnect.
    """
    import threading

    from .supervisor import WorkerSupervisor
    from .worker import install_signal_handlers

    if not config_path.exists():
        raise typer.BadParameter(f"{config_path} not found")

    supervisor = WorkerSupervisor(config_path, sync_interval_s=sync_interval_s)

    # The supervisor owns the global shutdown event; the signal handler just
    # asks it to stop, which in turn signals every worker.
    shutdown_proxy = threading.Event()
    install_signal_handlers(shutdown_proxy)

    def _bridge() -> None:
        shutdown_proxy.wait()
        supervisor.request_shutdown()

    threading.Thread(target=_bridge, daemon=True).start()

    supervisor.run()


###############################################################################
# `cam-ingest` command — ESP32-CAM TCP -> mediamtx RTSP gateway
###############################################################################
@app.command("cam-ingest")
def cam_ingest(
    config_path: Annotated[
        Path,
        typer.Option("--config", "-c", help="streams.yaml path"),
    ] = Path("/config/streams.yaml"),
    listen_host: Annotated[
        str, typer.Option(help="Interface to bind on.")
    ] = "0.0.0.0",
    listen_port: Annotated[
        int, typer.Option(help="TCP port to bind on.")
    ] = 9001,
    mediamtx_publish_url: Annotated[
        str,
        typer.Option(
            envvar="PEUPLC_MEDIAMTX_PUBLISH_URL",
            help=(
                "Base RTSP URL ffmpeg should push to, including credentials. "
                "Example: rtsp://publisher:TOKEN@mediamtx:8554"
            ),
        ),
    ] = "rtsp://mediamtx:8554",
    ingest_token: Annotated[
        str,
        typer.Option(
            envvar="PEUPLC_INGEST_TOKEN",
            help=(
                "Pre-shared token the ESP32-CAMs must present in their "
                "handshake. When empty, falls back to the on-disk file "
                "written by the dashboard (config/ingest_token)."
            ),
        ),
    ] = "",
    ingest_token_path: Annotated[
        Path,
        typer.Option(
            "--ingest-token-path",
            envvar="PEUPLC_INGEST_TOKEN_PATH",
            help=(
                "Where to read the auto-generated ingest token from when "
                "no explicit value is provided. The dashboard writes this "
                "file on first boot."
            ),
        ),
    ] = Path("/config/ingest_token"),
    db_path: Annotated[
        Path,
        typer.Option(
            "--db-path",
            envvar="PEUPLC_DB_PATH",
            help=(
                "SQLite DB (shared with workers/dashboard) where connecting "
                "cams are recorded in the esp_registry table for the "
                "dashboard's self-registration UI."
            ),
        ),
    ] = Path("/state/counts.db"),
) -> None:
    """Run the ESP32-CAM ingest TCP gateway.

    Accepts long-lived TCP connections from ESP32-CAMs running the peuplc
    firmware, validates a pre-shared token, resolves the cam's MAC to a
    stream name via the ``source_mac`` field of ``streams.yaml``, and
    spawns one ffmpeg per cam to push the MJPEG feed into mediamtx as
    RTSP. Designed for cams behind NAT (outbound-only TCP).
    """
    import asyncio

    from .cam_ingest import run as run_ingest
    from .ingest_token import read_token as _read_token

    if not config_path.exists():
        raise typer.BadParameter(f"{config_path} not found")
    if not ingest_token:
        # Fall back to the shared token file the dashboard auto-populates.
        # This lets a fresh deployment work without anyone touching .env.
        on_disk = _read_token(ingest_token_path)
        if on_disk:
            logger.info(
                "ingest token: using on-disk value from {}", ingest_token_path
            )
            ingest_token = on_disk
    if not ingest_token:
        raise typer.BadParameter(
            f"no ingest token: set PEUPLC_INGEST_TOKEN, pass "
            f"--ingest-token, or start the dashboard first so it can "
            f"materialise {ingest_token_path}"
        )

    asyncio.run(
        run_ingest(
            config_path,
            mediamtx_publish_url=mediamtx_publish_url,
            ingest_token=ingest_token,
            listen_host=listen_host,
            listen_port=listen_port,
            db_path=db_path,
        )
    )


###############################################################################
# `watchdog` command — server-side fleet supervision
###############################################################################
@app.command()
def watchdog(
    phones: Annotated[
        Path,
        typer.Option("--phones", "-p", help="phones.yaml fleet manifest"),
    ] = Path("config/phones.yaml"),
    mediamtx_url: Annotated[
        str,
        typer.Option(
            "--mediamtx-url",
            help="Base URL of the MediaMTX HTTP API (the read-only one on :9997).",
        ),
    ] = "http://mediamtx:9997",
    poll_interval_s: Annotated[
        float, typer.Option(help="Seconds between MediaMTX polls.")
    ] = 5.0,
    down_threshold_s: Annotated[
        float,
        typer.Option(
            help="A phone is considered offline once it has been not publishing "
            "for this many seconds (grace window for transient outages)."
        ),
    ] = 30.0,
    revive_min_interval_s: Annotated[
        float,
        typer.Option(help="Minimum delay between two ADB revive attempts for the same phone."),
    ] = 45.0,
    max_revive_attempts: Annotated[
        int,
        typer.Option(help="After this many failed attempts the operator is alerted (log)."),
    ] = 8,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Log ADB commands without executing them (useful for tests)."),
    ] = False,
) -> None:
    """Watch MediaMTX and revive Larix on phones that stop publishing."""
    import threading

    from .watchdog import MediaMTXClient, Watchdog, load_phones
    from .worker import install_signal_handlers

    if not phones.exists():
        raise typer.BadParameter(f"{phones} not found")
    cfg = load_phones(phones)
    if not [p for p in cfg.phones if not p.spare]:
        console.print("[yellow]no non-spare phones in manifest; nothing to watch[/yellow]")
        raise typer.Exit(0)

    shutdown = threading.Event()
    install_signal_handlers(shutdown)

    mediamtx = MediaMTXClient(mediamtx_url)
    wd = Watchdog(
        phones_config=cfg,
        mediamtx=mediamtx,
        shutdown=shutdown,
        poll_interval_s=poll_interval_s,
        down_threshold_s=down_threshold_s,
        revive_min_interval_s=revive_min_interval_s,
        max_revive_attempts=max_revive_attempts,
        adb_dry_run=dry_run,
    )
    try:
        wd.run()
    finally:
        mediamtx.close()


###############################################################################
# `phones` sub-app — ADB provisioning of the Android broadcasters
###############################################################################
phones_app = typer.Typer(help="ADB provisioning of phones in the fleet manifest.")
app.add_typer(phones_app, name="phones")


def _load_phones(path: Path):  # type: ignore[no-untyped-def]
    from .phones import PhonesConfig

    if not path.exists():
        raise typer.BadParameter(
            f"{path} not found. Copy config/phones.yaml.example -> {path} and edit."
        )
    return PhonesConfig.from_yaml(path)


def _read_publish_token(env_path: Path) -> str:
    if not env_path.exists():
        raise typer.BadParameter(f"{env_path} not found (need MEDIAMTX_PUBLISH_TOKEN)")
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("MEDIAMTX_PUBLISH_TOKEN="):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise typer.BadParameter(f"MEDIAMTX_PUBLISH_TOKEN not found in {env_path}")


@phones_app.command("list")
def phones_list(
    manifest: Annotated[
        Path, typer.Option("--manifest", "-m", help="phones.yaml")
    ] = Path("config/phones.yaml"),
) -> None:
    """Show phones from the manifest with their current ADB state."""
    from .phones import AdbClient, adb_devices

    cfg = _load_phones(manifest)
    known = {dev: state for dev, state in adb_devices()}

    table = Table(title=f"Phones ({len(cfg.phones)}) — server {cfg.server.host}")
    for col in ("stream", "label", "target", "adb state", "spare"):
        table.add_column(col)

    for p in cfg.phones:
        # `state` field reflects either: known device, missing, or connectible.
        if p.adb_target in known:
            state = known[p.adb_target]
        else:
            # Attempt a TCP connect probe (skips USB targets, no harm).
            adb = AdbClient(p.adb_target, dry_run=False)
            try:
                adb.connect()
                state = adb.state()
            except Exception as e:
                state = f"[red]unreachable[/red] ({type(e).__name__})"
        table.add_row(
            p.stream,
            p.label,
            p.adb_target,
            state,
            "yes" if p.spare else "",
        )
    console.print(table)


@phones_app.command("provision")
def phones_provision(
    manifest: Annotated[
        Path, typer.Option("--manifest", "-m", help="phones.yaml")
    ] = Path("config/phones.yaml"),
    env_path: Annotated[
        Path, typer.Option("--env", help=".env file with MEDIAMTX_PUBLISH_TOKEN")
    ] = Path(".env"),
    stream: Annotated[
        str | None, typer.Option(help="Target one phone by its stream name (e.g. 'entrance3').")
    ] = None,
    host: Annotated[
        str | None, typer.Option(help="Target one phone by host (e.g. '192.168.5.103').")
    ] = None,
    all_phones: Annotated[
        bool, typer.Option("--all", help="Provision every non-spare phone in the manifest.")
    ] = False,
    apk: Annotated[
        Path | None, typer.Option(help="Optional Larix APK to sideload (omit if installed).")
    ] = None,
    companion_apk: Annotated[
        Path | None,
        typer.Option(
            "--companion-apk",
            help="Optional peuplc-companion APK; installs it and sets it as default launcher "
            "so Larix auto-launches at every boot / Home press.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Log adb commands without executing them.")
    ] = False,
) -> None:
    """Push settings + Larix SRT config to one or all phones via ADB."""
    from .phones import provision_phone

    cfg = _load_phones(manifest)
    token = _read_publish_token(env_path)

    if all_phones:
        targets = [p for p in cfg.phones if not p.spare]
    elif stream:
        targets = [next(p for p in cfg.phones if p.stream == stream)]
    elif host:
        targets = [next(p for p in cfg.phones if p.host == host)]
    else:
        raise typer.BadParameter("provide --stream, --host, or --all")

    if not targets:
        console.print("[yellow]nothing to do[/yellow]")
        return

    console.print(
        f"[bold]Provisioning {len(targets)} phone(s)[/bold]"
        + (" [yellow](dry-run)[/yellow]" if dry_run else "")
    )
    failures: list[tuple[str, str]] = []
    for p in targets:
        try:
            provision_phone(
                p,
                server=cfg.server,
                defaults=cfg.defaults,
                publisher_token=token,
                apk=apk,
                companion_apk=companion_apk,
                dry_run=dry_run,
            )
        except Exception as exc:
            logger.exception("[{}] FAILED", p.label or p.stream)
            failures.append((p.adb_target, str(exc)))

    if failures:
        console.print(f"[red]{len(failures)} phone(s) failed[/red]:")
        for tgt, err in failures:
            console.print(f"  [red]{tgt}[/red] — {err}")
        raise typer.Exit(code=1)
    console.print("[green]all phones provisioned[/green]")


###############################################################################
# `dashboard` command — FastAPI web UI
###############################################################################
@app.command()
def dashboard(
    config_path: Annotated[
        Path, typer.Option("--config", "-c", help="Path to streams.yaml.")
    ] = Path("/state/streams.yaml"),
    host: Annotated[str, typer.Option(help="Bind address.")] = "0.0.0.0",
    port: Annotated[int, typer.Option(help="Listen port.")] = 8080,
    reload: Annotated[bool, typer.Option(help="Hot reload (dev).")] = False,
    firmware_dir: Annotated[
        Path,
        typer.Option(
            "--firmware-dir",
            envvar="PEUPLC_FIRMWARE_DIR",
            help=(
                "Directory holding the pre-built ESP32-CAM firmware "
                "(bootloader/partitions/boot_app0/firmware.bin). The "
                "dashboard serves these to the in-browser flasher."
            ),
        ),
    ] = Path("/firmware"),
    admin_password: Annotated[
        str | None,
        typer.Option(
            "--admin-password",
            envvar="PEUPLC_ADMIN_PASSWORD",
            help=(
                "Password protecting /admin/* and the mutating API. "
                "When unset the dashboard runs open (dev mode); a loud "
                "warning is logged. Set this for any public deploy."
            ),
        ),
    ] = None,
) -> None:
    """Run the FastAPI dashboard server."""
    import uvicorn

    from .dashboard import create_app

    # Treat empty-string env var as "unset" so a soft default like
    # ``PEUPLC_ADMIN_PASSWORD=${PEUPLC_ADMIN_PASSWORD-}`` in
    # docker-compose still means "no auth" until the operator fills it in.
    if admin_password is not None and admin_password.strip() == "":
        admin_password = None

    api = create_app(
        config_path=config_path,
        firmware_dir=firmware_dir,
        admin_password=admin_password,
    )
    logger.info("dashboard listening on http://{}:{}", host, port)
    uvicorn.run(api, host=host, port=port, reload=reload, log_level="info")


if __name__ == "__main__":
    app()
