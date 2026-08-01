# Android phone setup

This guide configures an Android phone to stream to the `peuplc` server with
**Larix Broadcaster**. The selected protocol is **SRT** because it tolerates
packet loss on 4G/5G networks better than RTMP.

Two workflows are available:

- **Automated through ADB** (recommended for six or more phones): one
  `peuplc phones provision` command configures permissions, always-on
  display, rotation, and a pre-filled SRT URL. See
  [section 0](#0-automated-adb-provisioning).
- **Manual**: sections 1–6 configure one phone by hand when ADB is unavailable.

## 0. Automated ADB provisioning

Perform this manual bootstrap once per phone while the device is available:

1. Enable developer options: **Settings → About phone**, then tap **Build
   number** seven times.
2. Enable debugging:
   - Android 11+: **Developer options → Wireless debugging → On**, then choose
     **Pair device with pairing code** and record the IP, port, and code.
   - Android 9–10: connect a USB cable and enable **Developer options → USB
     debugging**, then run `adb tcpip 5555 && adb connect <ip>:5555` on the
     workstation.
3. Accept the ADB key. On the first `adb connect`, select **Always allow from
   this computer** in the phone's authorization prompt.

Once ADB is connected, provision the fleet in a batch:

```bash
# 1. On the workstation, record each phone's IP and port.
adb devices                           # all devices should be in the device state

# 2. Copy and edit the manifest with real IPs and one site label per phone.
cp config/phones.yaml.example config/phones.yaml
$EDITOR config/phones.yaml

# 3. Install Larix from the Play Store on each phone, or sideload it:
#    adb -s <ip>:5555 install -r -g larix-broadcaster.apk

# 4. Provision ONE phone, starting with a dry run.
uv run peuplc phones provision --stream entrance1 --dry-run
uv run peuplc phones provision --stream entrance1

# 5. Provision the complete fleet.
uv run peuplc phones provision --all
```

The command applies these settings to every phone:

| ADB action | Purpose |
|---|---|
| Grant CAMERA, RECORD_AUDIO, POST_NOTIFICATIONS, and location | Avoid startup prompts |
| `dumpsys deviceidle whitelist +com.wmspanel.larix_broadcaster` | Exempt Larix from Doze |
| `settings put global stay_on_while_plugged_in 7` | Keep the screen on while charging |
| `settings put system screen_brightness 80` | Reduce heat |
| Disable accelerometer rotation and set `user_rotation N` | Lock landscape rotation |
| `locksettings set-disabled true` (best effort) | Disable the lock screen when no PIN is set |
| Open `larix://set/v1/conn?...` | Import the pre-filled SRT connection |

One manual action remains: tap **Save** in the Larix dialog at the end. The free
version does not support a fully silent import. Allow about ten seconds per
phone after provisioning.

Verify the result:

```bash
uv run peuplc phones list
# Displays the ADB state of every phone in the manifest.
```

### 0a. Start Larix at boot with the companion APK

To restart Larix automatically after a power loss or crash, install the small
Android launcher in [`android-companion/`](../android-companion). It forwards
every HOME intent to Larix. See the
[companion README](../android-companion/README.md) for implementation details.

Build the APK once. Docker is required, but no local Android SDK is needed:

```bash
cd android-companion
./build.sh
# -> app/build/outputs/apk/release/app-release.apk
```

Install it on all phones during provisioning:

```bash
uv run peuplc phones provision --all \
  --companion-apk android-companion/app/build/outputs/apk/release/app-release.apk
```

The provisioner installs the APK and runs:

```bash
adb shell cmd package set-home-activity com.peuplc.companion/com.peuplc.companion.MainActivity
```

Observable effects:

- The phone boots directly into Larix.
- If Larix crashes, pressing **Home** returns to Larix.
- To restore normal phone behavior, run
  `adb shell cmd package set-home-activity null` or uninstall the APK.

### 0b. Server-side watchdog

Once the fleet is provisioned and streaming, enable the watchdog. Every five
seconds it polls the MediaMTX read API (`GET /v3/paths/list`). When a phone has
not published for more than 30 seconds, it runs through ADB:

1. `am force-stop com.wmspanel.larix_broadcaster` to stop a stuck Larix process.
2. `input keyevent KEYCODE_HOME` so the companion APK relaunches Larix.
3. `am start -d 'larix://broadcast/start'` to start broadcasting in Larix Pro.
   The free version ignores this and remains idle in the foreground.

Enable the service:

```bash
docker compose --profile watchdog up -d watchdog
docker logs -f peuplc-watchdog
```

CLI settings:

| Option | Default | Purpose |
|---|---:|---|
| `--poll-interval-s` | 5 | MediaMTX polling interval |
| `--down-threshold-s` | 30 | Grace period before a phone is considered offline |
| `--revive-min-interval-s` | 45 | Minimum delay between revival attempts for one phone |
| `--max-revive-attempts` | 8 | Stop retrying and wait for an operator after this many attempts |

**Larix Free limitation:** without Pro, the watchdog can only bring Larix to
the foreground; an operator must tap Start. With Pro, the
`larix://broadcast/start` deep link restarts the broadcast without intervention.

## 1. Hardware and positioning

- **Phone:** Android 7 or newer with H.264 encoding support.
- **Mount:** a tripod or wall clamp above the entrance, about 3–4 meters high,
  with the camera pointed straight down.
- **Power:** keep a USB cable connected continuously.
- Use **airplane mode + Wi-Fi** on the festival network to save battery and
  suppress notifications. Keep cellular data as a backup when appropriate.

## 2. Larix Broadcaster settings

Under **Settings → Connections → Add new connection**:

| Field | Value |
|---|---|
| Name | `peuplc-entrance1`, unique for each phone |
| URL | `srt://192.168.1.10:8890` |
| Mode | `Caller` |
| Stream ID | `publish:entrance1:<TOKEN>` |
| Latency | `2000` ms for resilience, or 500 ms on reliable Wi-Fi |
| Passphrase | Leave empty; access control uses the stream ID |

Replace `entrance1` with the unique site identifier and `<TOKEN>` with
`MEDIAMTX_PUBLISH_TOKEN` from the server's `.env`. All phones may share the
same token because the stream ID identifies the site.

Under **Settings → Video**:

| Field | Value |
|---|---|
| Resolution | `1920x1080`, or `1280x720` when bandwidth is limited |
| FPS | `15` |
| Codec | `H.264`; use HEVC only when server-side decoding is known to work |
| Bitrate | `2000` kbps at 1080p15, or `1200` kbps at 720p15 |
| Keyframe interval | `2` seconds |
| Adaptive bitrate | Enabled, allowing Larix to reduce bitrate on a weak network |

Under **Settings → Audio**, disable audio with **Mute**. It is not analyzed and
only consumes bandwidth.

Under **Settings → Record**, enable **Record to file** so every phone keeps a
local MP4 backup. If the network fails, the recording can be replayed later.

Under **Settings → Display**, enable **Keep screen on**.

## 3. Lock exposure and focus

A moving crowd can destabilize automatic exposure: the camera brightens an
empty floor and darkens again as heads enter the frame, creating flicker. In
the Larix camera view:

1. Tap the floor near the center to focus.
2. Press and hold for two seconds to lock AE/AF; a lock icon appears.
3. Adjust brightness with the side control if needed.

## 4. Test the connection

1. On the server, run `docker compose up -d mediamtx` and verify that ports are
   reachable. From the phone network, test `nc -uvz 192.168.1.10 8890`.
2. Tap the large red button in Larix.
3. Verify on the server:

   ```bash
   curl http://localhost:9997/v3/paths/list | jq '.items[] | {name, ready, source}'
   ```

   The `entrance1` path should appear with `ready: true`.

4. Preview in a browser at `http://192.168.1.10:8888/entrance1` for HLS with
   roughly 5–8 seconds of latency, or `http://192.168.1.10:8889/entrance1` for
   WebRTC with roughly one second of latency.

## 5. Automatic reconnection

Larix reconnects automatically while the app remains in the foreground. For a
more robust setup:

- Set **Settings → Connection → Reconnect** to **Yes** and **Attempts** to `-1`.
- Disable Android battery optimization for Larix under **Settings → Apps →
  Larix → Battery → Unrestricted**.

## 6. Data usage reference

| Profile | Bitrate | Per hour | Per 10 hours |
|---|---:|---:|---:|
| 1080p15 H.264 | 2 Mbps | ~900 MB | ~9 GB |
| 720p15 H.264 | 1.2 Mbps | ~540 MB | ~5.4 GB |

Account for this usage in cellular plans for phones without Wi-Fi.
