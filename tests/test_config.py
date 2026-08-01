"""Tests for the YAML config loader."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from pydantic import ValidationError

from ppl_counter.config import Config


def _write(path: Path, content: str) -> Path:
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def test_minimal_config(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              entrance1:
                line: [10, 20, 30, 40]
            """,
        )
    )
    assert cfg.rtsp_base == "rtsp://mediamtx:8554"  # default
    s = cfg.streams["entrance1"]
    assert s.line == (10, 20, 30, 40)
    assert s.method == "motion"  # default
    assert s.label_a == "a"


def test_per_stream_overrides(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            db_path: /tmp/x.db
            rtsp_base: rtsp://example.com:1234

            streams:
              entrance3:
                line: [0, 0, 100, 100]
                label_a: out
                label_b: in
                method: yolo
                margin_px: 15.5
                yolo: { model: yolov8s.pt, conf: 0.1, half: true }
              entrance4:
                line: [1, 2, 3, 4]
                rtsp_url: rtsp://elsewhere:8554/raw_feed
            """,
        )
    )
    assert cfg.db_path == "/tmp/x.db"
    s3 = cfg.streams["entrance3"]
    assert s3.method == "yolo"
    assert s3.label_a == "out"
    assert s3.yolo.model == "yolov8s.pt"
    assert s3.yolo.half is True
    assert s3.margin_px == 15.5
    # entrance4 uses override URL; entrance3 falls back to rtsp_base.
    assert cfg.rtsp_url_for("entrance3") == "rtsp://example.com:1234/entrance3"
    assert cfg.rtsp_url_for("entrance4") == "rtsp://elsewhere:8554/raw_feed"


def test_invalid_method_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    method: opencv-magic
                """,
            )
        )


def test_invalid_line_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1]  # only 3 coords
                """,
            )
        )


def test_empty_streams_dict(tmp_path: Path) -> None:
    cfg = Config.from_yaml(_write(tmp_path / "s.yaml", ""))
    assert cfg.streams == {}


# ---------------------------------------------------------------------------
# Sites
# ---------------------------------------------------------------------------
def test_site_with_valid_streams(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 100, 0]
                inside_label: a
              e2:
                line: [0, 0, 100, 0]
                inside_label: b
            sites:
              main:
                capacity: 500
                streams: [e1, e2]
            """,
        )
    )
    assert "main" in cfg.sites
    assert cfg.sites["main"].capacity == 500
    assert cfg.sites["main"].streams == ["e1", "e2"]


def test_site_referencing_unknown_stream_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="unknown stream 'ghost'"):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    inside_label: a
                sites:
                  main:
                    capacity: 100
                    streams: [e1, ghost]
                """,
            )
        )


def test_site_stream_without_inside_label_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="inside_label"):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                sites:
                  main:
                    capacity: 100
                    streams: [e1]
                """,
            )
        )


def test_stream_in_two_sites_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="only belong to one site"):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    inside_label: a
                sites:
                  main:
                    capacity: 100
                    streams: [e1]
                  vip:
                    capacity: 50
                    streams: [e1]
                """,
            )
        )


def test_invalid_inside_label_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    inside_label: c
                """,
            )
        )


def test_no_sites_block_is_fine(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
            """,
        )
    )
    assert cfg.sites == {}


# ---------------------------------------------------------------------------
# source_mac (ESP32-CAM identity)
# ---------------------------------------------------------------------------
def test_source_mac_accepts_canonical_lowercase(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
                source_mac: aabbccddeeff
            """,
        )
    )
    assert cfg.streams["e1"].source_mac == "aabbccddeeff"


def test_source_mac_normalises_separators_and_case(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
                source_mac: "AA:BB:CC:DD:EE:FF"
              e2:
                line: [0, 0, 1, 1]
                source_mac: "11-22-33-44-55-66"
            """,
        )
    )
    assert cfg.streams["e1"].source_mac == "aabbccddeeff"
    assert cfg.streams["e2"].source_mac == "112233445566"


def test_source_mac_rejects_short(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    source_mac: "AABB"
                """,
            )
        )


def test_two_streams_cannot_share_a_mac(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="claimed by both"):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    source_mac: "aabbccddeeff"
                  e2:
                    line: [0, 0, 1, 1]
                    source_mac: "AA-BB-CC-DD-EE-FF"
                """,
            )
        )


def test_hybrid_method_accepted(tmp_path: Path) -> None:
    """method='hybrid' should round-trip with its own params block."""
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
                method: hybrid
                hybrid:
                  ambiguous_area_px: 9000
                  ambiguous_aspect: 3.0
                  crop_padding_px: 32
            """,
        )
    )
    s = cfg.streams["e1"]
    assert s.method == "hybrid"
    assert s.hybrid.ambiguous_area_px == 9000
    assert s.hybrid.ambiguous_aspect == 3.0
    assert s.hybrid.crop_padding_px == 32
    # Defaults preserved for unspecified knobs.
    assert s.hybrid.fallback_to_motion is True


def test_motion_morph_params_roundtrip(tmp_path: Path) -> None:
    """``morph_open_px`` / ``morph_close_px`` / ``morph_close_iter`` are
    YAML-tunable; previously they were hardcoded in MotionConfig and not
    exposed, which made 1080p close-up streams impossible to calibrate
    (body parts fragmenting into separate blobs).
    """
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
                motion:
                  morph_open_px: 5
                  morph_close_px: 31
                  morph_close_iter: 3
            """,
        )
    )
    m = cfg.streams["e1"].motion
    assert m.morph_open_px == 5
    assert m.morph_close_px == 31
    assert m.morph_close_iter == 3


def test_motion_low_light_params_roundtrip(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
                motion:
                  low_light_mode: "on"
                  low_light_threshold: 72
                  low_light_target: 84
                  low_light_max_gamma: 3.0
                  illumination_guard: false
                  illumination_change_threshold: 20
                  max_foreground_ratio: 0.8
                  split_oversized: true
            """,
        )
    )
    m = cfg.streams["e1"].motion
    assert m.low_light_mode == "on"
    assert m.low_light_threshold == 72
    assert m.low_light_target == 84
    assert m.low_light_max_gamma == 3.0
    assert m.illumination_guard is False
    assert m.illumination_change_threshold == 20
    assert m.max_foreground_ratio == 0.8
    assert m.split_oversized is True


def test_motion_morph_defaults_unchanged_for_existing_yaml(tmp_path: Path) -> None:
    """Adding the new fields must not break existing streams.yaml files."""
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1: { line: [0, 0, 1, 1] }
            """,
        )
    )
    m = cfg.streams["e1"].motion
    # The defaults match the previous hardcoded MotionConfig values so
    # behaviour for already-calibrated streams is identical.
    assert m.morph_open_px == 3
    assert m.morph_close_px == 11
    assert m.morph_close_iter == 2


def test_motion_morph_params_rejected_out_of_range(tmp_path: Path) -> None:
    """Keep morph kernels in a sane band - a 0px close pass is the
    "disabled" sentinel, anything above 99 means the operator made a
    typo (and a 99x99 kernel would be glacial)."""
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    motion:
                      morph_close_px: 250
                """,
            )
        )


def test_motion_process_scale_roundtrip(tmp_path: Path) -> None:
    """``process_scale`` lets the operator trade a tiny accuracy loss for
    a 4x speedup on high-res streams (the BGS path is processed at half
    resolution, blob coords scaled back to frame space). Default is 1.0
    so existing calibrations are unaffected."""
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
                motion: { process_scale: 0.5 }
              e2: { line: [0, 0, 1, 1] }
            """,
        )
    )
    assert cfg.streams["e1"].motion.process_scale == 0.5
    assert cfg.streams["e2"].motion.process_scale == 1.0


def test_motion_process_scale_rejects_zero_or_above_one(tmp_path: Path) -> None:
    import pytest
    from pydantic import ValidationError

    for bad in [0.0, -0.1, 1.5]:
        with pytest.raises(ValidationError):
            Config.from_yaml(
                _write(
                    tmp_path / f"s_{bad}.yaml",
                    f"""
                    streams:
                      e1:
                        line: [0, 0, 1, 1]
                        motion: {{ process_scale: {bad} }}
                    """,
                )
            )


def test_hybrid_default_when_method_motion(tmp_path: Path) -> None:
    """Even on a motion stream, the hybrid block has sensible defaults
    in case the operator switches methods live via the calibration UI."""
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1: { line: [0, 0, 1, 1] }
            """,
        )
    )
    s = cfg.streams["e1"]
    assert s.method == "motion"
    assert s.hybrid.ambiguous_area_px > 0
    assert 0 < s.hybrid.yolo_conf < 1


def test_esp_defaults_roundtrip(tmp_path: Path) -> None:
    """The ``esp_defaults`` block is optional and round-trips losslessly."""
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
            esp_defaults:
              wifi_ssid: "peuplc-cam-net"
              wifi_pass: "sekret  "
              ingest_host: "peuplc.local"
              ingest_port: 9001
              ingest_token: "tok"
            """,
        )
    )
    # The validator strips whitespace from string fields so the value that
    # reaches the firmware is exactly what the operator typed in the form.
    assert cfg.esp_defaults.wifi_ssid == "peuplc-cam-net"
    assert cfg.esp_defaults.wifi_pass == "sekret"
    assert cfg.esp_defaults.ingest_host == "peuplc.local"
    assert cfg.esp_defaults.ingest_port == 9001


def test_esp_defaults_default_when_absent(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              e1:
                line: [0, 0, 1, 1]
            """,
        )
    )
    # All-empty defaults so the dashboard can show "(non défini)" everywhere.
    assert cfg.esp_defaults.wifi_ssid == ""
    assert cfg.esp_defaults.wifi_pass == ""
    assert cfg.esp_defaults.ingest_port == 9001


def test_esp_defaults_port_range_enforced(tmp_path: Path) -> None:
    from pydantic import ValidationError as VE
    with pytest.raises(VE):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1: { line: [0, 0, 1, 1] }
                esp_defaults:
                  ingest_port: 99999
                """,
            )
        )


def test_stream_for_mac_lookup(tmp_path: Path) -> None:
    cfg = Config.from_yaml(
        _write(
            tmp_path / "s.yaml",
            """
            streams:
              entrance1:
                line: [0, 0, 1, 1]
                source_mac: "aabbccddeeff"
              entrance2:
                line: [0, 0, 1, 1]
            """,
        )
    )
    # Canonical, separator-laden, and upper-case all resolve.
    assert cfg.stream_for_mac("aabbccddeeff") == "entrance1"
    assert cfg.stream_for_mac("AA:BB:CC:DD:EE:FF") == "entrance1"
    assert cfg.stream_for_mac("AA-BB-CC-DD-EE-FF") == "entrance1"
    # Unmapped MAC returns None.
    assert cfg.stream_for_mac("000000000000") is None


def test_negative_capacity_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Config.from_yaml(
            _write(
                tmp_path / "s.yaml",
                """
                streams:
                  e1:
                    line: [0, 0, 1, 1]
                    inside_label: a
                sites:
                  main:
                    capacity: -1
                    streams: [e1]
                """,
            )
        )
