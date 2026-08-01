# ESP32-CAM firmware — developer notes

PlatformIO firmware for ESP32-CAM devices (AI-Thinker, OV2640/OV5640) that sends
an MJPEG stream over TCP to the server's `cam-ingest` service. The operator
guide for flashing and dashboard provisioning is in
[`docs/esp32-cam-setup.md`](../../docs/esp32-cam-setup.md); this document covers
details needed when modifying the firmware itself.

## Build

No local toolchain is required: `./build.sh` runs PlatformIO in Docker and keeps
its cache in `.pio-core/`. The artifacts (`bootloader.bin`, `partitions.bin`,
`boot_app0.bin`, `firmware.bin`, and `VERSION`) are copied to `build/`, where
the dashboard serves them for Web Serial flashing. Increment `FW_VERSION` in
`platformio.ini` after every change so builds remain identifiable.

## Configuration and tokens

Device configuration (`ssid`, `pass`, `host`, `port`, and `token`) is stored in
ESP NVS and survives reflashing. Values in `include/config.h` are empty
fallbacks: never place real credentials in the firmware. A token is included at
build time only when `INGEST_TOKEN` is explicitly set.

- The dashboard writes NVS through the serial CLI: `set ssid`, `set pass`,
  `set host`, `set token`, then `reboot`.
- An NVS value takes precedence over its `config.h` fallback. The token is a
  special case: a build-time value other than the `changeme-cam-token` sentinel
  replaces the previous NVS token.
- The server token is created in `config/ingest_token` and rotated through
  `POST /api/esp/rotate-token`. After rotating it, restart `cam-ingest` and
  provision every camera again.
- Selecting “erase” during installation clears NVS. Always provision the camera
  again after an erase-flash operation.

## Web Serial: DTR/RTS

On the AI-Thinker auto-reset circuit, DTR controls IO0 and RTS controls EN.
Chrome may assert DTR when opening the port and boot the ROM downloader instead
of the firmware, causing `set` commands to be ignored. The dashboard therefore
forces a reset into run mode before provisioning:

```javascript
await port.setSignals({ dataTerminalReady: false, requestToSend: true });
await sleep(100);
await port.setSignals({ requestToSend: false });
```

Wait about 1.8 seconds for the CLI loop to become available. Apply the same
precaution when capturing serial logs at 115200 baud.

## The `millis()` trap

`millis()` returns an unsigned integer. Do not sample `now` before calling a
function that advances the timestamp being compared: the subtraction can
underflow and trigger a timeout immediately.

```cpp
// Incorrect: pumpFrame() may advance g_last_recv_ms beyond now.
unsigned long now = millis();
pumpFrame();
if (now - g_last_recv_ms > WIFI_TX_TIMEOUT_MS) g_sock.stop();

// Correct: sample again after pumpFrame().
if (millis() - g_last_recv_ms > WIFI_TX_TIMEOUT_MS) g_sock.stop();
```

## Diagnostics

- A slowly blinking LED (~1 Hz) means camera initialization failed.
- The sensor PID is detected at startup (OV2640 or OV5640). Replacing the camera
  module does not change the ESP factory MAC, so the `source_mac` mapping stays
  valid.
- `ERR auth` means the NVS token differs from the server token.
- `unknown_mac` means the MAC must be assigned to a stream with `source_mac`.
- EOF after one frame usually points to timeout arithmetic around `millis()`.
