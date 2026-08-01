# ESP32-CAM setup

ESP32-CAM devices are a low-cost alternative to Android phones for low-traffic
entrances. An AI-Thinker ESP32-CAM costs about CAD 15 and sends an MJPEG stream
over Wi-Fi to the `peuplc` server.

## Architecture

```text
┌────────────────┐  Wi-Fi   ┌──────────────────┐  TCP+MJPEG  ┌─────────────┐
│  ESP32-CAM     │ ───────► │  Site Wi-Fi      │ ──────────► │ peuplc      │
│  (peuplc       │          │  (DHCP, outbound │             │ cam-ingest  │
│   firmware)    │          │   NAT allowed)   │             │ → ffmpeg    │
└────────────────┘          └──────────────────┘             │ → mediamtx  │
                                                              │ → worker    │
                                                              └─────────────┘
```

The camera never needs to be reachable from the Internet or directly from the
server: only camera → server traffic is used. Its factory MAC is the unique
identifier; the MAC → stream mapping is configured server-side in
`streams.yaml`.

## Hardware requirements

- AI-Thinker ESP32-CAM with OV2640 sensor, PSRAM, and PCB antenna.
- A USB-to-TTL adapter (FT232, CP2102, CH340, and similar) **with DTR/RTS
  control**, or a dedicated ESP32-CAM programmer.
- A USB cable for the adapter.

## Dashboard-only workflow (recommended)

Run this once on the server:

```bash
./firmware/esp32-cam/build.sh
```

This writes flashable binaries to `firmware/esp32-cam/build/`. The `dashboard`
service mounts that directory read-only and serves it through
`/api/esp/firmware/*`.

Then, for each camera:

1. Open the dashboard in **Chrome or Edge** because Web Serial is required.
   Firefox and Safari do not support the API, so the Flash button is hidden.
2. Click **“📡 Manage ESP devices”** in the upper-right corner.
3. On first use, enter the network settings and click **Save**:
   - **Wi-Fi SSID** and **password**: the network all cameras will join.
   - **Ingest server DNS/IP**: an address reachable from that Wi-Fi network,
     typically the server's Tailscale hostname or LAN IP.
   - **Ingest port**: 9001 by default, matching `cam-ingest`.
   - **Ingest token**: the same value as `PEUPLC_INGEST_TOKEN` on the
     server; see `.env`.
4. Connect the ESP32-CAM over USB.
5. Enter **flash mode**: hold IO0 to GND and press RST. On integrated
   programmers, the button is usually labeled FLASH or BOOT.
6. Click **Flash firmware**, select the serial port, and wait for “All done.”
7. Click **Provision Wi-Fi + server** and select the port again. No manual
   reset is required: the dashboard controls DTR/RTS to restart the ESP in run
   mode (IO0 high), then sends CLI commands that write SSID, password, host,
   and token to NVS before rebooting. **This step is required**: the firmware
   contains no secrets, and NVS is empty until provisioning. A rapidly blinking
   LED means no Wi-Fi connection.
8. Find the **MAC address** in the log (`[cfg] mac=...`) or from the `mac`
   command response.

Bind the MAC address to a stream:

1. Click **Calibrate** on the desired stream card in the dashboard.
2. Paste the MAC address into the **Source MAC** field.
3. Save. The worker updates its RTSP URL automatically, and the stream appears
   as soon as `cam-ingest` receives the camera connection.

## Manual workflow

To flash from the command line:

```bash
# Build only
./firmware/esp32-cam/build.sh

# Build and flash over the local serial port
PORT=/dev/ttyUSB0 ./firmware/esp32-cam/build.sh upload

# OTA after the first USB flash
./firmware/esp32-cam/build.sh ota peuplc-cam-aabbccddeeff.local
```

Provision through the serial monitor:

```bash
./firmware/esp32-cam/build.sh monitor
# In the monitor:
> mac                                  # print the MAC address
> set ssid my-wifi
> set pass my-password
> set host peuplc.local:9001
> set token my-secret-token
> show
> reboot
```

## Server-side `cam-ingest`

The service listens on TCP port 9001. Start it with:

```bash
# .env
PEUPLC_INGEST_TOKEN=my-secret-token

docker compose --profile cam-ingest up -d
```

`docker compose logs cam-ingest` shows one line for every connected camera:

```text
cam-ingest ... -> mac=aabbccddeeff fw=0.1.0 -> stream=entrance3
```

`ERR unknown_mac aabbccddeeff` means the camera is flashed and working, but its
MAC has not yet been assigned to a stream. Set the stream's **Source MAC**.

## Known limitations

- The OV2640 tops out around 12–15 fps at 640×480 JPEG, which is sufficient for
  motion-based counting.
- The AI-Thinker has one relatively weak PCB antenna. For noisy locations or
  long distances from the access point, use a variant with a U.FL connector
  and external antenna.
- Web Serial works in desktop Chrome and Edge, not on mobile or Firefox. For
  venues without a laptop, keep a USB-to-TTL programmer and the
  `build.sh upload` workflow available.
- The firmware supports ArduinoOTA. After the first USB flash, update the fleet
  with `./build.sh ota peuplc-cam-<mac>.local`.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The Flash button is missing | Firmware has not been built; run `./build.sh`. |
| “navigator.serial unavailable” | Use Chrome or Edge instead of Firefox/Safari. |
| Flashing stops at “connecting…” | The camera is not in flash mode; IO0 must be connected to GND. |
| `ERR unknown_mac` in `cam-ingest` | The MAC is not configured in `source_mac`. |
| `ERR auth` | Camera and server tokens differ; provision the camera again. |
| Camera does not reconnect after reboot | Incorrect Wi-Fi credentials; run `clear nvs` and provision again. |
