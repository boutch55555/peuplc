// Compile-time defaults for the peuplc ESP32-CAM firmware.
//
// Identity model
// --------------
// The ESP32's factory MAC IS the cam identifier. The firmware sends it in
// the handshake; the server-side ingest service resolves MAC -> stream
// name via the `source_mac` field on each entry in `streams.yaml`. This
// means we can flash ONE binary to every cam and configure mapping on
// the server side only — no per-cam serial provisioning, no captive portal.
//
// Wi-Fi creds + ingest endpoint + token are compile-time defaults that can
// be overridden in NVS via the serial CLI (for prod/staging switches or
// emergency rotation without rebuilding). To change them across the fleet,
// rebuild + OTA.

#pragma once

// ---------- Wi-Fi -----------------------------------------------------------
// Intentionally EMPTY. The firmware ships with NO baked-in network identity.
// SSID / password / ingest host are provisioned per-fleet from the dashboard
// ("Manage ESP devices" -> "Provision"), which writes them into the camera's NVS
// over the serial CLI and they persist there across reflashes. A freshly
// flashed cam with empty NVS just sits in the Wi-Fi-retry state (serial CLI
// alive, LED slow-blink) until provisioned. See docs/esp32-cam-setup.md.
#define DEFAULT_WIFI_SSID         ""
#define DEFAULT_WIFI_PASS         ""

// Wi-Fi keep-alive: if no frame can be sent for this many milliseconds,
// drop the TCP connection and reconnect. Mostly catches half-open sockets.
// 20s gives the camera self-heal logic (deinit/init, power-cycle, XCLK
// downshift) enough time to run before we tear down + reconnect.
#define WIFI_TX_TIMEOUT_MS        20000

// ---------- Ingest endpoint -------------------------------------------------
// The ESP opens a single long-lived TCP connection to this address and
// writes raw MJPEG bytes. The server-side `peuplc-cam-ingest` service
// (src/ppl_counter/cam_ingest.py) re-pumps them into mediamtx via ffmpeg.
//
// Outbound TCP only — works behind NAT with no port forward on the cam side.
// Host is provisioned via the dashboard too (empty = unset). The PORT keeps a
// sane numeric fallback (matches cam-ingest's default listen port) because an
// unset/zero port can't be dialed; the provisioned NVS value overrides it.
#define DEFAULT_INGEST_HOST       ""
#define DEFAULT_INGEST_PORT       9001

// Ingest token — left as this placeholder SENTINEL on purpose. The server
// auto-generates the real token on first boot (config/ingest_token, rotated
// only on request) and the dashboard pushes it into NVS during provisioning,
// so the firmware binary ships with NO secret in it. loadConfig() treats this
// exact "changeme-cam-token" string as "no baked token" and defers to NVS.
// (Power users can still bake one via -DDEFAULT_INGEST_TOKEN at build time;
// see build.sh's INGEST_TOKEN opt-in.)
#define DEFAULT_INGEST_TOKEN      "changeme-cam-token"

// ---------- Camera ----------------------------------------------------------
// FRAMESIZE_QVGA   320x240  ~5 KB  /frame  (fastest)
// FRAMESIZE_VGA    640x480  ~25 KB /frame  (default — reliable on marginal hardware)
// FRAMESIZE_SVGA   800x600  ~40 KB /frame
// FRAMESIZE_XGA   1024x768  ~65 KB /frame
// FRAMESIZE_HD   1280x720   ~90 KB /frame
// FRAMESIZE_UXGA 1600x1200 ~150 KB /frame  (often glitches @ <2.4 GHz)
//
// VGA is the safe baseline: small enough that the OV2640's first frame
// after init lands reliably even with a flaky 0Ω antenna jumper / dim
// power rail / long ribbon. Bump up to SVGA once a unit is known good.
#define CAM_FRAMESIZE             FRAMESIZE_VGA

// 10 — best quality, 63 — worst. 12 ≈ 80% which is the standard MJPEG
// sweet spot for OV2640.
#define CAM_JPEG_QUALITY          12

// Frames per second. 10 fps is plenty for a tripwire counter and keeps
// average bandwidth around ~3 Mbit/s per cam at SVGA.
#define TARGET_FPS                10

// ---------- Reconnect backoff ----------------------------------------------
#define RECONNECT_BACKOFF_INITIAL_MS  500
#define RECONNECT_BACKOFF_MAX_MS      15000
