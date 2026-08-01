"""Unit tests for the phones module.

We test:

* the URL-scheme builder (pure function, no ADB);
* the manifest parser;
* the AdbClient in dry-run mode (no subprocess call).

We don't test the actual ADB roundtrip here — that needs a real device.
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError

from ppl_counter.phones import (
    AdbClient,
    PhoneEntry,
    PhonesConfig,
    build_larix_srt_url,
)


def test_build_larix_url_encodes_streamid() -> None:
    url = build_larix_srt_url(
        server_host="192.168.1.10",
        srt_port=8890,
        stream="entrance3",
        publisher_user="publisher",
        publisher_token="t0pSecret&Token",
        name="peuplc-entrance3",
    )
    # The outer `larix://...` URL; we parse it and check fields.
    parsed = urlparse(url)
    assert parsed.scheme == "larix"
    qs = parse_qs(parsed.query)
    assert qs["name"] == ["peuplc-entrance3"]
    assert qs["action"] == ["add"]
    assert qs["overwrite"] == ["on"]
    # The SRT URL is itself URL-encoded inside the `url=` param.
    inner = qs["url"][0]
    assert inner.startswith("srt://192.168.1.10:8890")
    # The streamid must contain the encoded ampersand from the token.
    assert "t0pSecret%26Token" in inner
    assert "publish%3Aentrance3%3Apublisher" in inner


def test_build_larix_url_chooses_mode_and_latency() -> None:
    url = build_larix_srt_url(
        server_host="h",
        srt_port=8890,
        stream="e1",
        publisher_user="u",
        publisher_token="p",
        name="n",
        latency_ms=500,
        mode="listener",
    )
    inner = parse_qs(urlparse(url).query)["url"][0]
    assert "latency=500" in inner
    assert "mode=listener" in inner


def test_phones_config_parses(tmp_path: Path) -> None:
    f = tmp_path / "phones.yaml"
    f.write_text(
        textwrap.dedent(
            """
            server:
              host: 10.0.0.5
              srt_port: 8890
            defaults:
              fps: 20
              rotation: 3
            phones:
              - host: 10.0.0.20
                stream: entrance1
                label: porte
              - host: 10.0.0.21
                stream: entrance2
                spare: true
            """
        ),
        encoding="utf-8",
    )
    cfg = PhonesConfig.from_yaml(f)
    assert cfg.server.host == "10.0.0.5"
    assert cfg.defaults.fps == 20
    assert cfg.defaults.rotation == 3
    assert len(cfg.phones) == 2
    assert cfg.phones[1].spare is True


def test_phones_config_lookup_helpers(tmp_path: Path) -> None:
    cfg = PhonesConfig(
        server={"host": "h"},  # type: ignore[arg-type]
        phones=[PhoneEntry(host="1.1.1.1", stream="a"), PhoneEntry(host="2.2.2.2", stream="b")],
    )
    assert cfg.find("a").host == "1.1.1.1"
    assert cfg.find("2.2.2.2").stream == "b"
    with pytest.raises(KeyError):
        cfg.find("nope")


def test_phone_entry_adb_target_prefers_serial() -> None:
    p_usb = PhoneEntry(host="ignored", stream="x", serial="HT123ABC")
    assert p_usb.adb_target == "HT123ABC"
    p_tcp = PhoneEntry(host="10.0.0.20", port=5555, stream="x")
    assert p_tcp.adb_target == "10.0.0.20:5555"


def test_phones_config_requires_server(tmp_path: Path) -> None:
    f = tmp_path / "phones.yaml"
    f.write_text("phones: []\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        PhonesConfig.from_yaml(f)


def test_adb_set_home_activity_uses_cmd_package(monkeypatch: pytest.MonkeyPatch) -> None:
    """The launcher swap goes through `cmd package set-home-activity`."""
    import subprocess

    calls: list[list[str]] = []

    def fake_run(cmd, *a, **kw):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    adb = AdbClient("1.2.3.4:5555")
    adb.set_home_activity("com.peuplc.companion/com.peuplc.companion.MainActivity")
    assert calls, "expected subprocess.run to have been called"
    cmd = calls[-1]
    assert cmd[:4] == ["adb", "-s", "1.2.3.4:5555", "shell"]
    assert "cmd package set-home-activity" in cmd[4]


def test_provision_phone_with_companion_dry_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In dry-run, provision_phone should not call subprocess for ANY command."""
    import subprocess

    from ppl_counter.phones import PhoneDefaults, ServerSettings, provision_phone

    calls: list[list[str]] = []

    def fake_run(cmd, *a, **kw):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        # All dry-run paths in AdbClient short-circuit to a fake result; but
        # for `shell` and `get-state`/`devices` we DO let it fall through to
        # subprocess. Simulate "device" online + empty pm list.
        if "get-state" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="device\n", stderr="")
        if "pm list packages" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    phone = PhoneEntry(host="10.0.0.20", stream="entrance1", label="porte")
    fake_apk = tmp_path / "companion.apk"
    fake_apk.write_bytes(b"PK")  # not actually parsed, dry-run

    provision_phone(
        phone,
        server=ServerSettings(host="10.0.0.1"),
        defaults=PhoneDefaults(),
        publisher_token="abc123",
        companion_apk=fake_apk,
        dry_run=True,
    )
    # No "install" command should have been executed (dry-run short-circuits).
    install_calls = [c for c in calls if "install" in c]
    assert not install_calls, f"unexpected install in dry-run: {install_calls}"


def test_adb_dry_run_does_not_invoke_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """In dry-run mode we should not spawn subprocesses for mutating commands."""
    import subprocess

    calls: list[list[str]] = []

    def fake_run(cmd, *a, **kw):
        calls.append(list(cmd))
        raise AssertionError("subprocess.run should not be called in dry-run for non-query cmds")

    monkeypatch.setattr(subprocess, "run", fake_run)

    adb = AdbClient("1.2.3.4:5555", dry_run=True)
    # `connect` is one of the commands we still execute (it's read-ish), but
    # the next assertion only fires if a *write* command would call subprocess.
    # So we skip `connect` and just call a mutating shell.
    adb.dry_run = True
    # Trigger a non-`shell`/non-`get-state`/non-`devices` cmd path:
    result = adb._run(["install", "fake.apk"])  # mutating; should be skipped in dry-run
    assert result.stdout == "<dry-run>"
    assert calls == []  # subprocess.run was never invoked
