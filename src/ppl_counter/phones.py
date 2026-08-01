"""Phone fleet provisioning over ADB.

One Python module wraps everything we do against the Android phones publishing
to MediaMTX:

* parse ``config/phones.yaml`` (fleet manifest);
* talk to ADB (host workstation or server) for one or many phones;
* apply settings (battery, screen, rotation, permissions);
* push a Larix URL-scheme intent so the phone's broadcaster is pre-configured
  to publish to the right MediaMTX path with the right auth.

The provisioning is idempotent: every ADB command we run is safe to re-run on
an already-configured phone. The script logs every shell call so you can
audit what was changed.

Out of scope
------------
* Enabling Developer mode / wireless debugging — physical interaction
  required, see docs/phone-setup.md.
* Installing the Larix APK — we assume it was installed manually or via
  the Play Store. (You CAN pass ``--apk path.apk`` to install too.)
* Auto-launch at boot is delegated to the optional Android companion app.
"""

from __future__ import annotations

import shlex
import subprocess
import typing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import yaml
from loguru import logger
from pydantic import BaseModel, Field

# Larix Broadcaster's package id. The Pro flavour has a different id; we'd
# need a similar block for it when/if we adopt it.
LARIX_PKG = "com.wmspanel.larix_broadcaster"

# Companion APK (see ./android-companion). When installed and set as the
# device's HOME launcher, it forwards every boot / Home press to Larix.
COMPANION_PKG = "com.peuplc.companion"
COMPANION_LAUNCHER_ACTIVITY = f"{COMPANION_PKG}/{COMPANION_PKG}.MainActivity"

# Runtime permissions we ensure are granted at provision time. The phone won't
# pop up the OS dialog mid-festival because of these.
RUNTIME_PERMISSIONS = [
    "android.permission.CAMERA",
    "android.permission.RECORD_AUDIO",
    "android.permission.POST_NOTIFICATIONS",  # Android 13+
    "android.permission.ACCESS_COARSE_LOCATION",  # Larix uses it for GPS overlay
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.READ_EXTERNAL_STORAGE",
    "android.permission.WRITE_EXTERNAL_STORAGE",
]


# ---------------------------------------------------------------------------
# Manifest models
# ---------------------------------------------------------------------------
class ServerSettings(BaseModel):
    host: str
    srt_port: int = 8890
    rtmp_port: int = 1935
    rtsp_port: int = 8554


class PhoneDefaults(BaseModel):
    video_width: int = 1280
    video_height: int = 720
    fps: int = 15
    bitrate_kbps: int = 3500
    keyframe_interval_s: int = 2
    srt_latency_ms: int = 2000
    srt_mode: Literal["caller", "listener"] = "caller"
    rotation: int = 1  # 0..3


class PhoneEntry(BaseModel):
    host: str
    port: int = 5555
    stream: str
    label: str = ""
    serial: str | None = None  # USB serial; if set, takes precedence over host
    spare: bool = False

    @property
    def adb_target(self) -> str:
        return self.serial if self.serial else f"{self.host}:{self.port}"


class PhonesConfig(BaseModel):
    server: ServerSettings
    defaults: PhoneDefaults = Field(default_factory=PhoneDefaults)
    phones: list[PhoneEntry]

    @classmethod
    def from_yaml(cls, path: str | Path) -> PhonesConfig:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.model_validate(data)

    def find(self, host_or_stream: str) -> PhoneEntry:
        for p in self.phones:
            if p.stream == host_or_stream or p.host == host_or_stream:
                return p
        raise KeyError(f"No phone matching {host_or_stream!r}")


# ---------------------------------------------------------------------------
# ADB wrapper
# ---------------------------------------------------------------------------
@dataclass
class AdbResult:
    cmd: list[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def text(self) -> str:
        return (self.stdout or "").strip() or (self.stderr or "").strip()


class AdbError(RuntimeError):
    """Raised when an ADB command fails and the caller asked for ``check=True``."""


class AdbClient:
    """Thin wrapper around the ``adb`` CLI.

    A single instance targets one device (``adb -s <target>``). Use one per
    phone. Set ``dry_run=True`` to log commands without executing them, which
    is handy for previewing provisioning changes.
    """

    def __init__(self, target: str, *, dry_run: bool = False, adb_path: str = "adb") -> None:
        self.target = target
        self.dry_run = dry_run
        self.adb = adb_path

    # -- low-level ----------------------------------------------------------
    # Whitelist of arg shapes that we're confident are read-only and
    # therefore safe to run even in dry-run mode (we want their real output
    # so callers can branch on it).
    _DRYRUN_SAFE_FIRST: typing.ClassVar[frozenset[str]] = frozenset({"devices"})
    _DRYRUN_SAFE_SECOND: typing.ClassVar[frozenset[str]] = frozenset({"get-state"})

    def _is_dryrun_safe(self, args: list[str]) -> bool:
        if not args:
            return False
        if args[0] in self._DRYRUN_SAFE_FIRST:
            return True
        # Shape: ["-s", "<target>", "<cmd>", ...]
        return args[0] == "-s" and len(args) >= 3 and args[2] in self._DRYRUN_SAFE_SECOND

    def _run(self, args: list[str], *, check: bool = False, timeout: float = 30.0) -> AdbResult:
        cmd = [self.adb, *args]
        logger.debug("adb> {}", " ".join(shlex.quote(c) for c in cmd))
        if self.dry_run and not self._is_dryrun_safe(args):
            return AdbResult(cmd=cmd, returncode=0, stdout="<dry-run>", stderr="")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as e:
            raise AdbError(f"adb binary not found at {self.adb!r}") from e
        except subprocess.TimeoutExpired as e:
            raise AdbError(f"adb command timed out after {timeout}s: {' '.join(cmd)}") from e
        result = AdbResult(cmd=cmd, returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
        if check and not result.ok:
            raise AdbError(
                f"adb failed (rc={proc.returncode}): {' '.join(cmd)}\n"
                f"stdout: {proc.stdout.strip()}\nstderr: {proc.stderr.strip()}"
            )
        return result

    def _device(self, args: list[str], *, check: bool = False, timeout: float = 30.0) -> AdbResult:
        """Run a command scoped to this client's target device."""
        return self._run(["-s", self.target, *args], check=check, timeout=timeout)

    def shell(self, command: str, *, check: bool = False, timeout: float = 30.0) -> AdbResult:
        return self._device(["shell", command], check=check, timeout=timeout)

    # -- high-level helpers -------------------------------------------------
    def connect(self) -> AdbResult:
        """Reconnect over TCP. No-op for USB targets (serial)."""
        if ":" not in self.target:
            return AdbResult(cmd=[], returncode=0, stdout="(usb target, skipping connect)", stderr="")
        r = self._run(["connect", self.target])
        if self.dry_run:
            return r
        if "connected" not in r.stdout.lower() and "already" not in r.stdout.lower():
            raise AdbError(f"adb connect {self.target} failed: {r.text()}")
        return r

    def state(self) -> str:
        r = self._device(["get-state"])
        return r.stdout.strip() if r.ok else "offline"

    def installed_packages(self) -> set[str]:
        r = self.shell("pm list packages -3", check=True)
        return {line.removeprefix("package:") for line in r.stdout.splitlines() if line.startswith("package:")}

    def install_apk(self, apk_path: Path) -> AdbResult:
        # -r replaces existing, -g grants all permissions at install time.
        return self._device(["install", "-r", "-g", str(apk_path)], check=True, timeout=180)

    def grant(self, pkg: str, permission: str) -> AdbResult:
        # Some permissions (install-time, or not declared by the app) error;
        # we log and continue rather than abort the whole provisioning.
        r = self.shell(f"pm grant {pkg} {permission}")
        if not r.ok:
            logger.debug("  permission {} not grantable ({}), skipping", permission, r.text())
        return r

    def battery_whitelist(self, pkg: str) -> AdbResult:
        # `dumpsys deviceidle whitelist +<pkg>` exempts from Doze; persists
        # across reboots on most Android versions.
        return self.shell(f"dumpsys deviceidle whitelist +{pkg}", check=True)

    def settings_put(self, scope: Literal["global", "system", "secure"], key: str, value: str) -> AdbResult:
        return self.shell(f"settings put {scope} {key} {value}", check=True)

    def disable_lockscreen(self) -> None:
        # `locksettings set-disabled true` only works when no PIN/pattern is
        # set. Best-effort: log if it fails.
        r = self.shell("locksettings set-disabled true")
        if not r.ok:
            logger.warning(
                "  lockscreen disable failed (probably a PIN is set): {}", r.text()
            )

    def keep_screen_on(self) -> None:
        # bitmask: 1=AC, 2=USB, 4=wireless -> 7 means "all plug types".
        self.settings_put("global", "stay_on_while_plugged_in", "7")
        # Keep brightness manual and low (saves heat). Max is 255.
        self.settings_put("system", "screen_brightness_mode", "0")
        self.settings_put("system", "screen_brightness", "80")
        # Disable auto-rotate, then force a specific rotation later.
        self.settings_put("system", "accelerometer_rotation", "0")

    def lock_rotation(self, rotation: int) -> None:
        if not 0 <= rotation <= 3:
            raise ValueError("rotation must be in 0..3")
        self.settings_put("system", "user_rotation", str(rotation))

    def open_url(self, url: str) -> AdbResult:
        # `am start` with VIEW intent triggers app deep-links / URL schemes.
        # We quote-escape the URL because `&` is significant to the device shell.
        return self.shell(f"am start -a android.intent.action.VIEW -d {shlex.quote(url)}", check=True)

    def start_activity(self, component: str) -> AdbResult:
        return self.shell(f"am start -n {component}", check=True)

    def set_home_activity(self, component: str) -> AdbResult:
        """Mark ``component`` as the default launcher.

        Equivalent to choosing it in Settings -> Default apps -> Home, but
        unattended. Survives reboots. Use ``cmd package set-home-activity
        null`` to revert to the OEM launcher.
        """
        return self.shell(f"cmd package set-home-activity {component}", check=True)


# ---------------------------------------------------------------------------
# Larix URL-scheme builder
# ---------------------------------------------------------------------------
def build_larix_srt_url(
    *,
    server_host: str,
    srt_port: int,
    stream: str,
    publisher_user: str,
    publisher_token: str,
    name: str,
    latency_ms: int = 2000,
    mode: Literal["caller", "listener"] = "caller",
) -> str:
    """Compose a ``larix://set/v1/conn?...`` deep link for SRT publishing.

    MediaMTX's SRT auth uses the ``streamid`` field with the format
    ``publish:<path>:<user>:<pass>``. We URL-encode the entire SRT URL so it
    survives the outer ``larix://`` parameter encoding.
    """
    streamid = f"publish:{stream}:{publisher_user}:{publisher_token}"
    srt_url = (
        f"srt://{server_host}:{srt_port}"
        f"?streamid={quote(streamid, safe='')}"
        f"&latency={latency_ms}"
        f"&mode={mode}"
        f"&pbkeylen=0"
    )
    # `overwrite=on` replaces a previously-saved entry with the same `name`.
    return (
        "larix://set/v1/conn"
        f"?action=add&name={quote(name)}&url={quote(srt_url, safe='')}"
        "&overwrite=on"
    )


# ---------------------------------------------------------------------------
# Provisioning routine
# ---------------------------------------------------------------------------
def provision_phone(
    phone: PhoneEntry,
    *,
    server: ServerSettings,
    defaults: PhoneDefaults,
    publisher_token: str,
    apk: Path | None = None,
    companion_apk: Path | None = None,
    install_only_if_missing: bool = True,
    dry_run: bool = False,
) -> None:
    """Apply the full provisioning sequence to one phone.

    Steps (each idempotent):

    1. ``adb connect`` (if TCP target).
    2. Verify device is online and authorized.
    3. (optional) install Larix APK if absent.
    4. Grant runtime permissions to Larix.
    5. Whitelist Larix from Doze.
    6. Set screen / rotation / lockscreen settings.
    7. Push the Larix SRT connection via ``larix://set/v1/conn`` deep link.
    8. Launch Larix so the operator can confirm the saved connection.

    Caller must catch :class:`AdbError` if they want partial-failure recovery
    semantics; we let it propagate by default.
    """
    target = phone.adb_target
    logger.info("[{}] provisioning phone target={} stream={}", phone.label or phone.stream, target, phone.stream)
    adb = AdbClient(target, dry_run=dry_run)

    # 1-2: connect + sanity-check
    adb.connect()
    state = adb.state()
    if state != "device" and not dry_run:
        raise AdbError(
            f"phone {target} not in 'device' state (got {state!r}). "
            f"Authorize the host's ADB key on the phone or re-pair."
        )
    logger.info("  state={}", state)

    # 3: install Larix
    if apk is not None:
        installed = set() if dry_run else adb.installed_packages()
        if LARIX_PKG in installed and install_only_if_missing:
            logger.info("  Larix already installed, skipping APK")
        else:
            logger.info("  installing {}", apk)
            adb.install_apk(apk)

    # 4: grant runtime permissions
    logger.info("  granting runtime permissions to {}", LARIX_PKG)
    for perm in RUNTIME_PERMISSIONS:
        adb.grant(LARIX_PKG, perm)

    # 5: doze whitelist
    logger.info("  whitelisting {} from Doze", LARIX_PKG)
    adb.battery_whitelist(LARIX_PKG)

    # 6: system settings
    logger.info("  applying screen / rotation settings")
    adb.keep_screen_on()
    adb.lock_rotation(defaults.rotation)
    adb.disable_lockscreen()

    # 7: push Larix SRT connection
    name = f"peuplc-{phone.stream}"
    url = build_larix_srt_url(
        server_host=server.host,
        srt_port=server.srt_port,
        stream=phone.stream,
        publisher_user="publisher",
        publisher_token=publisher_token,
        name=name,
        latency_ms=defaults.srt_latency_ms,
        mode=defaults.srt_mode,
    )
    logger.info("  pushing Larix connection {!r}", name)
    adb.open_url(url)

    # 8: companion APK (auto-launch Larix on every boot / Home press)
    if companion_apk is not None:
        installed = set() if dry_run else adb.installed_packages()
        if COMPANION_PKG in installed and install_only_if_missing:
            logger.info("  companion already installed, skipping APK")
        else:
            logger.info("  installing companion {}", companion_apk)
            adb.install_apk(companion_apk)
        logger.info("  setting companion as HOME launcher")
        adb.set_home_activity(COMPANION_LAUNCHER_ACTIVITY)

    # 9: open Larix on the main screen so the operator can review.
    adb.start_activity(f"{LARIX_PKG}/.MainActivity")

    logger.success(
        "[{}] done. Tap 'Save' on the Larix dialog (one-shot), then long-press the new"
        " connection and choose 'Start broadcast'.",
        phone.label or phone.stream,
    )


def adb_devices(adb_path: str = "adb") -> list[tuple[str, str]]:
    """Return ``(serial_or_target, state)`` for every device known to adb."""
    out = subprocess.run([adb_path, "devices"], capture_output=True, text=True, check=True)
    devices = []
    for line in out.stdout.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices
