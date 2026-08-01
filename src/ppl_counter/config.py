"""Worker configuration loaded from YAML.

All workers share a single config file (default ``/state/streams.yaml``) that
holds per-stream settings. Each worker picks one stream by name on startup.

Why a single file rather than per-stream env vars: it gives the dashboard's
calibration UI one validated source of truth that workers hot-reload.

Example
-------

.. code:: yaml

    db_path: /state/counts.db
    rtsp_base: rtsp://mediamtx:8554

    streams:
      entrance1:
        line: [120, 265, 640, 265]      # x1, y1, x2, y2 (pixels)
        label_a: sortie
        label_b: entree
        method: motion                   # 'motion' or 'yolo'
        margin_px: 20
        every_n: 1
        motion:
          min_area: 1000
          max_area: 50000
        # yolo: { model: yolo11n.pt, imgsz: 1280, conf: 0.25, half: true, device: 0 }
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

# Upper bound on the number of streams/entrances the system supports. Bounds
# the dashboard's "active entrances" control and auto-stream creation. The
# mediamtx path regex (mediamtx.yml.tpl) accepts any ``entrance<N>`` so this
# is the single source of truth for the cap.
MAX_STREAMS = 100


class MotionParams(BaseModel):
    """Tunable knobs for the motion (background-subtraction) detector.

    Area + match_dist scale roughly **linearly** with resolution while
    morphology kernels scale linearly with the *physical* size of a
    person silhouette in pixels. Defaults are still calibrated for a
    ~720p mid-distance view — for 1080p+ portrait close-ups, every
    "*_px" field needs to be roughly 2-3x the default.
    """

    min_area: int = 1000
    max_area: int = 50000
    history: int = 300
    var_threshold: float = 20.0
    match_dist: float = 80.0
    min_hits: int = 3
    min_iou: float = 0.1
    # Morphology kernel diameters (px) applied to the foreground mask
    # before connected-components. The "open" pass kills speckle noise,
    # the "close" pass bridges gaps between body parts (limbs, head/torso
    # split) so one person doesn't fragment into multiple blobs. Scale
    # roughly with the person silhouette in the camera view — for a
    # 1080p top-down close-up, ``morph_close_px`` of 25-40 is typical.
    morph_open_px: int = Field(3, ge=0, le=99)
    morph_close_px: int = Field(11, ge=0, le=99)
    # How many times the close kernel is applied. Two passes is the
    # default because a single big close pass on a small kernel often
    # under-bridges; the trade-off is CPU cost (~2x the close kernel
    # time). Set to 1 for very high-res streams where the kernel itself
    # is already large.
    morph_close_iter: int = Field(2, ge=1, le=5)
    # Downsample factor for the BGS + morphology pipeline. 1.0 = process
    # at native resolution; 0.5 = quarter the pixels, ~4x speedup. ALL
    # other "*_px" knobs stay in frame coordinates — the tracker scales
    # them internally so the operator never has to think about it. For
    # 1080p+ streams on CPU, 0.5 is usually free in quality and required
    # for real-time FPS.
    process_scale: float = Field(1.0, gt=0.0, le=1.0)
    # Stabilise dark sensor noise with grayscale BGS, blur and an adaptive
    # gamma. Auto mode only boosts below the threshold; on mode targets the
    # requested luma whenever needed. The runtime smooths subsequent gamma
    # changes with an EMA so lighting flicker does not shake the background.
    low_light_mode: Literal["off", "auto", "on"] = "auto"
    low_light_threshold: float = Field(50.0, ge=0.0, le=255.0)
    low_light_target: float = Field(70.0, gt=0.0, lt=255.0)
    low_light_max_gamma: float = Field(2.5, ge=1.0, le=5.0)
    # Reject global exposure/lighting steps only when the brightness jump and
    # foreground coverage tests both agree. This avoids frame-sized tracks.
    illumination_guard: bool = True
    illumination_change_threshold: float = Field(12.0, ge=0.0, le=255.0)
    max_foreground_ratio: float = Field(0.65, gt=0.0, le=1.0)
    # Experimental in pure motion mode. Hybrid mode keeps oversized groups
    # intact for YOLO refinement regardless of this flag.
    split_oversized: bool = False


class YoloParams(BaseModel):
    model: str = "yolo11n.pt"
    imgsz: int = 960
    conf: float = 0.25
    iou: float = 0.5
    device: str | None = None
    half: bool = False


class HybridParams(BaseModel):
    """Knobs for the hybrid motion -> YOLO pipeline.

    The detector first runs the cheap motion-based blob extractor, then
    only invokes YOLO on blobs that look like they could contain more
    than one person (oversized area OR very wide aspect ratio). Both
    triggers are independent — a blob matching either becomes a YOLO
    crop. See :mod:`ppl_counter.hybrid` for the full design.
    """

    # Area threshold (px²) above which a blob is treated as ambiguous.
    # A good starting point is roughly 2-3 x typical single-person area
    # at the stream's resolution. Tune up if YOLO is fired too often on
    # single-person blobs, down if groups slip through.
    ambiguous_area_px: int = 6000

    # Aspect ratio (w/h) above which a blob is treated as ambiguous,
    # regardless of area. Catches "side-by-side" groups whose total
    # silhouette is wide but not huge (e.g. at oblique camera angles).
    # Set very high (e.g. 99) to disable the aspect trigger.
    ambiguous_aspect: float = 2.5

    # Px to pad each crop on every side before YOLO inference. Gives the
    # detector enough context to find body parts that motion clipped at
    # the silhouette edges.
    crop_padding_px: int = 24

    # Min YOLO confidence to keep a sub-detection (we crop tight to a
    # known-person region, so we can afford lower than the global YOLO
    # default; 0.20 is a reasonable trade-off).
    yolo_conf: float = 0.20

    # YOLO ``imgsz`` for the cropped inference. 320 is plenty for crops
    # that are usually under 400 px wide and keeps inference under ~5 ms
    # on the deployed GPU.
    yolo_imgsz: int = 320

    # When YOLO returns nothing on an ambiguous blob, fall back to using
    # the motion blob as a single observation (vs. dropping it). Recall
    # > precision when the system already knew "something is here".
    fallback_to_motion: bool = True


class CameraParams(BaseModel):
    """ESP32-CAM capture settings pulled by the cam at handshake time.

    These are delivered to the camera in the ``cam-ingest`` handshake reply
    (``OK stream=… framesize=… fps=… quality=…``) and applied live on the
    sensor before streaming, so an operator can retune a physical cam from
    the dashboard with no reflash. They only affect ESP32-CAM streams (those
    with a ``source_mac``); phone streams ignore them.

    ``framesize`` names map 1:1 to the OV2640 ``framesize_t`` enum on the
    firmware side. ``jpeg_quality`` follows the esp32-camera convention
    (10 = best/largest, 63 = worst/smallest). Smaller frame + higher quality
    number => fewer bytes over Wi-Fi => higher sustainable FPS.
    """

    framesize: Literal["QVGA", "VGA", "SVGA", "XGA", "HD", "UXGA"] = "VGA"
    target_fps: int = Field(10, ge=1, le=30)
    jpeg_quality: int = Field(12, ge=10, le=63)


class StreamConfig(BaseModel):
    """Per-stream configuration. The stream's name is the dict key in
    :class:`Config.streams`."""

    # Toggle a stream on/off without removing its config block. The
    # supervisor reads this every ~2 s and spawns or kills the worker thread
    # accordingly, so you can add/remove entrances live without touching
    # docker-compose.
    enabled: bool = True

    # Optional human-friendly display name (e.g. "Porte Nord"). The dict key
    # (``entrance1`` …) stays the stable identifier used for the mediamtx
    # path, RTSP URL and SQLite rows; ``label`` is purely cosmetic and shown
    # in the dashboard when set, falling back to the key otherwise.
    label: str | None = None

    line: tuple[float, float, float, float] = Field(
        ...,
        description="Counting line as (x1, y1, x2, y2) in pixels of the source frame.",
    )
    label_a: str = "a"
    label_b: str = "b"
    # Which side of the line is "inside" the venue for occupancy maths. Set
    # only on streams that belong to a site; for orphan streams (no site) it
    # can stay None. The dashboard turns this into per-site +1 on entries
    # and -1 on exits.
    inside_label: Literal["a", "b"] | None = None
    method: Literal["motion", "yolo", "hybrid"] = "motion"
    margin_px: float = 20.0
    point_strategy: Literal["centroid", "bottom"] = "centroid"
    every_n: int = 1
    # Override the global RTSP URL for this stream (e.g. for testing).
    rtsp_url: str | None = None
    # If set, the ``cam-ingest`` service binds this stream to an ESP32-CAM
    # publishing via the peuplc-cam-ingest TCP protocol. Must be exactly 12
    # lowercase hex characters (the ESP32's factory MAC, no separators).
    # Leave unset for phone streams (Larix/RTSP publish to mediamtx).
    source_mac: str | None = None
    # ESP32-CAM capture settings, pushed to the cam at handshake time.
    # Only meaningful for streams bound to a physical cam via ``source_mac``.
    camera: CameraParams = Field(default_factory=CameraParams)
    motion: MotionParams = Field(default_factory=MotionParams)
    yolo: YoloParams = Field(default_factory=YoloParams)
    # Used only when ``method == "hybrid"``. The motion + yolo blocks above
    # are reused for the underlying detector + model path/device/half.
    hybrid: HybridParams = Field(default_factory=HybridParams)
    # Camera mounting height in meters above the floor / activity plane.
    # When set, the worker autotunes ALL motion + hybrid area /
    # morphology / match_dist knobs from this single value at startup
    # (see ``ppl_counter.autotune``). The explicit ``motion`` and
    # ``hybrid`` blocks above are then *ignored* — leave this None to
    # tune manually. The slider in the calibration UI writes to this
    # field and clears the per-knob blocks.
    mount_height_m: float | None = Field(None, gt=0.5, le=15.0)

    @field_validator("source_mac")
    @classmethod
    def _normalize_mac(cls, v: str | None) -> str | None:
        if v is None:
            return None
        # Be lenient on input formatting (colons, dashes, dots, upper-case)
        # but always store canonical 12-char lowercase hex.
        canon = "".join(c for c in v.lower() if c in "0123456789abcdef")
        if len(canon) != 12:
            raise ValueError(
                f"source_mac must contain 12 hex digits, got {v!r}"
            )
        return canon

    @field_validator("line")
    @classmethod
    def _check_line(
        cls, v: tuple[float, float, float, float]
    ) -> tuple[float, float, float, float]:
        if len(v) != 4:
            raise ValueError("line must be a 4-tuple of pixel coordinates")
        return v


class SiteConfig(BaseModel):
    """A *site* is a group of streams whose net flow defines the venue's
    live occupancy. Use one site per festival stage, hall, or mall — any
    enclosed area with a known capacity.

    Each stream listed in :pyattr:`streams` must declare ``inside_label`` so
    we know which side of its tripwire counts as "inside this site".
    """

    # Maximum people the site can hold. 0 means "no cap, just track flow"
    # (the dashboard hides the percentage when capacity is 0).
    capacity: int = Field(0, ge=0)
    # Stream names belonging to this site. Order is for display only.
    streams: list[str] = Field(default_factory=list)
    # Unix timestamp from which to compute occupancy. Default 0 means "since
    # the beginning of the events log". Bump it to "now" to reset a site
    # without truncating history.
    open_at_unix: float = 0.0
    # Optional display name; defaults to the dict key.
    label: str | None = None


class EspDefaults(BaseModel):
    """Provisioning defaults pushed into every ESP32-CAM at flash time.

    Stored in ``streams.yaml`` so they survive container restarts and can
    be edited via the dashboard. The dashboard's "Gestion des ESP" panel
    flashes the pre-built firmware via Web Serial and immediately follows
    up with a sequence of CLI commands (``set ssid X``, ``set pass Y``,
    etc.) that write these values into the cam's NVS.

    The Wi-Fi password is the only secret here. It's still kept in the
    YAML in plaintext (same trust boundary as the RTSP publisher token,
    which is also there), but the dashboard API never returns it — it
    returns a ``wifi_pass_set: true|false`` flag and asks the operator to
    re-enter the password if they want to provision a new cam.
    """

    wifi_ssid: str = ""
    wifi_pass: str = ""
    ingest_host: str = ""
    ingest_port: int = Field(9001, ge=1, le=65535)
    ingest_token: str = ""

    @field_validator("wifi_ssid", "wifi_pass", "ingest_host", "ingest_token")
    @classmethod
    def _strip(cls, v: str) -> str:
        # YAML round-trips sometimes leave trailing whitespace; strip aggressively
        # so the values that reach the ESP CLI are exactly what was typed.
        return v.strip() if isinstance(v, str) else v


class Config(BaseModel):
    """Top-level config holding all streams and sites."""

    db_path: str = "/state/counts.db"
    rtsp_base: str = "rtsp://mediamtx:8554"
    # How long without a new frame before the worker considers the stream
    # stalled and reconnects.
    stall_timeout_s: float = 8.0
    # Cap on the exponential backoff between reconnect attempts.
    reconnect_max_s: float = 30.0
    # How often the worker writes its health row to SQLite.
    status_interval_s: float = 2.0

    streams: dict[str, StreamConfig] = Field(default_factory=dict)
    sites: dict[str, SiteConfig] = Field(default_factory=dict)
    esp_defaults: EspDefaults = Field(default_factory=EspDefaults)

    @classmethod
    def from_yaml(cls, path: str | Path) -> Config:
        with Path(path).open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return cls.model_validate(data)

    def rtsp_url_for(self, stream: str) -> str:
        """Return the effective RTSP URL for ``stream``."""
        s = self.streams[stream]
        if s.rtsp_url:
            return s.rtsp_url
        return f"{self.rtsp_base.rstrip('/')}/{stream}"

    @model_validator(mode="after")
    def _check_sites(self) -> Config:
        """Cross-validate sites against the streams catalog.

        - Every stream listed in a site must exist in :pyattr:`streams`.
        - Each such stream must declare ``inside_label`` (otherwise we
          can't sign its events into a +1/-1 occupancy delta).
        - A stream may belong to at most one site (else double-counting).
        """
        seen_in_a_site: dict[str, str] = {}
        for site_name, site in self.sites.items():
            for sname in site.streams:
                if sname not in self.streams:
                    raise ValueError(
                        f"site {site_name!r} references unknown stream {sname!r}"
                    )
                if self.streams[sname].inside_label is None:
                    raise ValueError(
                        f"stream {sname!r} is in site {site_name!r} but has no "
                        "inside_label set (must be 'a' or 'b')"
                    )
                if sname in seen_in_a_site:
                    raise ValueError(
                        f"stream {sname!r} appears in both sites "
                        f"{seen_in_a_site[sname]!r} and {site_name!r}; "
                        "a stream can only belong to one site"
                    )
                seen_in_a_site[sname] = site_name
        return self

    @model_validator(mode="after")
    def _check_stream_cap(self) -> Config:
        """Bound the number of streams so a runaway "active entrances" value
        or hand-edit can't spawn thousands of worker threads."""
        if len(self.streams) > MAX_STREAMS:
            raise ValueError(
                f"too many streams: {len(self.streams)} > MAX_STREAMS ({MAX_STREAMS})"
            )
        return self

    @model_validator(mode="after")
    def _check_unique_macs(self) -> Config:
        """A given physical ESP32-CAM (MAC) can publish to at most one stream."""
        seen: dict[str, str] = {}
        for name, scfg in self.streams.items():
            if scfg.source_mac is None:
                continue
            if scfg.source_mac in seen:
                raise ValueError(
                    f"source_mac {scfg.source_mac!r} is claimed by both "
                    f"{seen[scfg.source_mac]!r} and {name!r}"
                )
            seen[scfg.source_mac] = name
        return self

    def stream_for_mac(self, mac: str) -> str | None:
        """Resolve an ESP32-CAM MAC back to its stream key (or None)."""
        target = "".join(c for c in mac.lower() if c in "0123456789abcdef")
        for name, scfg in self.streams.items():
            if scfg.source_mac == target:
                return name
        return None
