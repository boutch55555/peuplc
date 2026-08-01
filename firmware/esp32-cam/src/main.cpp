// peuplc ESP32-CAM firmware.
//
// Identity = MAC
// --------------
// One binary, flash all cams, zero per-device provisioning. The handshake
// sends the factory MAC; the server (cam-ingest) resolves it to a stream
// name via `source_mac` in streams.yaml. Unmapped cams are rejected with
// a helpful error so the operator knows which MAC to add.
//
// Behaviour
// ---------
// 1. Boot, read Wi-Fi / ingest endpoint / token from NVS, falling back to
//    defaults in include/config.h.
// 2. Connect to Wi-Fi. Status LED slow-blinks while connecting.
// 3. Init OV2640 in JPEG mode.
// 4. Open a long-lived TCP connection to <ingest_host>:<ingest_port>.
// 5. Handshake: send token + MAC + fw version. The server's "OK ..." reply
//    carries this cam's capture config (framesize/fps/quality), which we
//    apply live — so resolution/fps/quality are pulled from the dashboard
//    on every (re)connect, no reflash needed.
// 6. On "OK ...", enter the capture loop: every 1000/g_target_fps ms, grab a
//    frame and write its bytes to the TCP socket. JPEG SOI/EOI delimiters
//    let ffmpeg on the server side parse out individual frames.
// 7. Any socket / TCP error -> close, exponential backoff, reconnect.
// 8. ArduinoOTA listens in parallel for firmware updates over Wi-Fi.
// 9. Tiny serial CLI for emergency host/token/Wi-Fi override (no name
//    setting — MAC is the identity, end of story).
//
// Why not RTSP / RTMP push directly from the ESP?
// -----------------------------------------------
// Tried that mentally:
//   * Micro-RTSP only implements RTSP server (the source side); writing
//     RTSP RECORD/ANNOUNCE from scratch + RTP FU-A packetization is
//     ~300 LOC of fragile low-value code.
//   * ESP32 RTMP push libraries are experimental and assume H.264 input,
//     which OV2640 doesn't produce.
// A raw TCP byte pipe is ~30 lines of code, easy to debug with `nc`, and
// hands protocol complexity to ffmpeg on the server where it's a
// solved problem.

#include <Arduino.h>
#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFi.h>
#include <esp_camera.h>
#include <esp_heap_caps.h>

#include "camera_pins.h"
#include "config.h"

namespace {

// ---------------------------------------------------------------------------
// Runtime configuration (loaded from NVS at boot, defaults from config.h).
// ---------------------------------------------------------------------------
struct RuntimeConfig {
  String wifi_ssid;
  String wifi_pass;
  String ingest_host;
  uint16_t ingest_port;
  String ingest_token;
  String mac;            // factory MAC, no separators, lower-case hex (12 chars)
} g_cfg;

Preferences g_prefs;
WiFiClient g_sock;
unsigned long g_last_frame_ms = 0;
unsigned long g_last_recv_ms = 0;
uint32_t g_frames_sent = 0;
uint32_t g_bytes_sent = 0;
unsigned long g_session_start_ms = 0;

// Cam-init runtime state. When the OV2640/OV5640 probe fails we don't
// reboot any more — the firmware enters a "headless debug" mode where
// Wi-Fi + serial CLI stay alive so the operator can run `dbg` / `cam`
// from the dashboard's provisioning panel and figure out why. The LED
// goes to slow 1 Hz blink so the box is visibly "alive but no cam".
bool g_camera_ok = false;
int g_cam_last_err = 0;
uint32_t g_cam_init_attempts = 0;
uint32_t g_cam_xclk_hz = 20000000;

// Camera capture settings. Seeded from the compile-time defaults in
// config.h, then overridden live by whatever the server sends in the
// cam-ingest handshake reply ("OK ... framesize=VGA fps=10 quality=12").
// This is the "pull config at boot" path: every (re)connect re-applies the
// server's values, so an operator retunes a physical cam from the dashboard
// with no reflash.
framesize_t g_framesize = CAM_FRAMESIZE;
int g_jpeg_quality = CAM_JPEG_QUALITY;
int g_target_fps = TARGET_FPS;

// Same idea for Wi-Fi: if the configured SSID is wrong / out of
// range, we used to ``ESP.restart()`` after 30 s, which made remote
// provisioning impossible (the dashboard's Web Serial flow needs the
// firmware to be running its loop() / CLI to accept `set ssid X`).
// Now we time out, log loudly, leave the cam off but the CLI alive,
// and let the main loop keep retrying ``WiFi.reconnect()`` in the
// background.
bool g_wifi_ok = false;
unsigned long g_wifi_last_attempt_ms = 0;

// Forward declaration so setupWifi() can pump the CLI while waiting.
void handleSerialCLI();
void setupOTA();
bool setupCamera();

// ---------------------------------------------------------------------------
// LED / status helpers
// ---------------------------------------------------------------------------
// We drive the bright white flash LED via the LEDC PWM peripheral at very
// low duty so it acts as a low-key status indicator without bleeding into
// the camera feed.
constexpr uint8_t LED_CHANNEL = 7;
constexpr int LED_FREQ_HZ = 5000;
constexpr int LED_RES_BITS = 8;
constexpr uint32_t LED_DIM_DUTY = 4;   // out of 255

void setupLed() {
  ledcSetup(LED_CHANNEL, LED_FREQ_HZ, LED_RES_BITS);
  ledcAttachPin(FLASH_LED_GPIO, LED_CHANNEL);
  ledcWrite(LED_CHANNEL, 0);
}

void setLed(bool on) {
  ledcWrite(LED_CHANNEL, on ? LED_DIM_DUTY : 0);
}

void blinkOnce(unsigned long on_ms = 50) {
  setLed(true);
  delay(on_ms);
  setLed(false);
}

// ---------------------------------------------------------------------------
// NVS persistence
// ---------------------------------------------------------------------------
String fullMacHex() {
  // ESP.getEfuseMac() returns the BLE/Wi-Fi base MAC in little-endian; we
  // serialise it as 12 lower-case hex chars (no colons) so it round-trips
  // safely through line-oriented protocols + YAML keys.
  uint64_t mac = ESP.getEfuseMac();
  uint8_t b[6];
  for (int i = 0; i < 6; i++) {
    b[i] = (uint8_t)(mac >> (8 * i));
  }
  char buf[13];
  snprintf(buf, sizeof(buf), "%02x%02x%02x%02x%02x%02x",
           b[5], b[4], b[3], b[2], b[1], b[0]);
  return String(buf);
}

void loadConfig() {
  g_prefs.begin("peuplc", true);
  g_cfg.wifi_ssid = g_prefs.getString("wifi_ssid", DEFAULT_WIFI_SSID);
  g_cfg.wifi_pass = g_prefs.getString("wifi_pass", DEFAULT_WIFI_PASS);
  g_cfg.ingest_host = g_prefs.getString("host", DEFAULT_INGEST_HOST);
  g_cfg.ingest_port = g_prefs.getUShort("port", DEFAULT_INGEST_PORT);
  String stored_token = g_prefs.getString("token", "");
  g_prefs.end();
  // When the build pipeline bakes a real ingest token into the binary
  // (-DDEFAULT_INGEST_TOKEN=...), make it authoritative: overwrite any
  // stale NVS value so a re-flash after token rotation always picks up
  // the new server token. The placeholder ``changeme-cam-token`` from
  // include/config.h means "no baked token" — fall back to NVS in that
  // case so manual ``set token`` provisioning still works.
  String baked_token = DEFAULT_INGEST_TOKEN;
  bool baked_real = baked_token.length() > 0 && baked_token != "changeme-cam-token";
  if (baked_real && stored_token != baked_token) {
    Serial.printf("[cfg] baked token differs from NVS, overwriting (nvs_len=%u baked_len=%u)\n",
                  (unsigned)stored_token.length(), (unsigned)baked_token.length());
    g_prefs.begin("peuplc", false);
    g_prefs.putString("token", baked_token);
    g_prefs.end();
    stored_token = baked_token;
  }
  g_cfg.ingest_token = stored_token.length() ? stored_token : baked_token;
  g_cfg.mac = fullMacHex();
}

void saveString(const char *key, const String &value) {
  g_prefs.begin("peuplc", false);
  g_prefs.putString(key, value);
  g_prefs.end();
}
void saveUShort(const char *key, uint16_t value) {
  g_prefs.begin("peuplc", false);
  g_prefs.putUShort(key, value);
  g_prefs.end();
}

void printConfig() {
  Serial.printf("[cfg] mac=%s ssid='%s' (len=%u) pass_len=%u host=%s:%u token=%s\n",
                g_cfg.mac.c_str(),
                g_cfg.wifi_ssid.c_str(),
                (unsigned)g_cfg.wifi_ssid.length(),
                (unsigned)g_cfg.wifi_pass.length(),
                g_cfg.ingest_host.c_str(),
                g_cfg.ingest_port,
                g_cfg.ingest_token.length() ? "***" : "(empty)");
}

// When > 0, ``wifiReconnectIfNeeded`` skips its periodic
// ``WiFi.begin()``. Used by ``wifiScan`` so an active scan isn't
// fighting a connect attempt.
unsigned long g_wifi_reconnect_paused_until_ms = 0;

// Print a Wi-Fi scan so the operator can confirm SSID visibility,
// channel, RSSI and security mode. Useful when AUTH_EXPIRE keeps
// happening: weak RSSI or channel busy is more likely than a wrong
// pass. Stops any in-flight connect first so the radio is free,
// scans synchronously, then lets the main loop's auto-reconnect take
// over again.
void wifiScan() {
  g_wifi_reconnect_paused_until_ms = millis() + 8000;
  WiFi.disconnect(true, false);
  delay(200);
  Serial.println("[scan] scanning 2.4 GHz (active, all channels)...");
  int n = WiFi.scanNetworks(false /*async*/, true /*show_hidden*/,
                            false /*passive*/, 400 /*ms_per_chan*/);
  if (n < 0) { Serial.printf("[scan] error %d\n", n); return; }
  if (n == 0) { Serial.println("[scan] no networks"); return; }
  bool saw_target = false;
  for (int i = 0; i < n; i++) {
    String ssid = WiFi.SSID(i);
    bool match = (ssid == g_cfg.wifi_ssid);
    if (match) saw_target = true;
    Serial.printf("[scan] %2d)%s %-32s ch=%2d rssi=%4d enc=%d bssid=%s\n",
                  i, match ? "*" : " ",
                  ssid.length() ? ssid.c_str() : "(hidden)",
                  WiFi.channel(i), WiFi.RSSI(i),
                  (int)WiFi.encryptionType(i),
                  WiFi.BSSIDstr(i).c_str());
  }
  if (!saw_target) {
    Serial.printf("[scan] *** target SSID '%s' NOT in scan — antenna or "
                  "regulatory-domain issue likely. ***\n",
                  g_cfg.wifi_ssid.c_str());
  } else {
    Serial.printf("[scan] target SSID '%s' visible. If join still fails, "
                  "pass mismatch / WPA-PMF / band-steering.\n",
                  g_cfg.wifi_ssid.c_str());
  }
  WiFi.scanDelete();
}

// ---------------------------------------------------------------------------
// Wi-Fi
// ---------------------------------------------------------------------------
// Initial Wi-Fi join attempt. Blocks up to ``timeout_ms`` waiting for
// the SSID, but pumps the serial CLI on every iteration so the
// operator can ``set ssid X`` mid-wait without rebooting. Returns
// true on connect, false on timeout. The fallback path (false) is
// not fatal any more — main loop keeps retrying in the background.
bool joinWifi(unsigned long timeout_ms) {
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);            // lower latency
  WiFi.setHostname(("peuplc-cam-" + g_cfg.mac).c_str());
  WiFi.begin(g_cfg.wifi_ssid.c_str(), g_cfg.wifi_pass.c_str());
  Serial.printf("[wifi] joining %s ", g_cfg.wifi_ssid.c_str());
  g_wifi_last_attempt_ms = millis();
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED) {
    blinkOnce(60);
    // 440 ms total but interleaved with CLI polling so a Web Serial
    // ``set ssid X\nreboot\n`` lands instantly.
    for (int i = 0; i < 4; i++) {
      handleSerialCLI();
      delay(110);
    }
    Serial.print(".");
    if (millis() - t0 > timeout_ms) {
      Serial.printf(" timeout (%lu ms). CLI still alive — try "
                    "`set ssid X` / `set pass Y` then `reboot`.\n",
                    timeout_ms);
      return false;
    }
  }
  Serial.printf(" ok, ip=%s rssi=%d\n",
                WiFi.localIP().toString().c_str(), WiFi.RSSI());
  MDNS.begin(("peuplc-cam-" + g_cfg.mac).c_str());
  return true;
}

void setupWifi() {
  g_wifi_ok = joinWifi(30000);
}

// Periodic non-blocking reconnect attempt for use from loop(). When
// the initial joinWifi() timed out we don't want to block again, but
// we DO want to keep trying every ~10 s so an SSID/pass fix from the
// CLI takes effect without the operator having to type `reboot`.
void wifiReconnectIfNeeded() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!g_wifi_ok) {
      Serial.printf("[wifi] connected ip=%s rssi=%d\n",
                    WiFi.localIP().toString().c_str(), WiFi.RSSI());
      MDNS.begin(("peuplc-cam-" + g_cfg.mac).c_str());
      g_wifi_ok = true;
      // First time WiFi comes up: register OTA and bring up the
      // camera now that the rail is no longer fighting auth bursts.
      ArduinoOTA.end();
      setupOTA();
      if (!g_camera_ok) {
        Serial.println("[cam] WiFi up — initing camera now");
        setupCamera();
      }
    }
    return;
  }
  g_wifi_ok = false;
  unsigned long now = millis();
  if (now < g_wifi_reconnect_paused_until_ms) return;
  if (now - g_wifi_last_attempt_ms < 10000) return;
  g_wifi_last_attempt_ms = now;
  Serial.printf("[wifi] retry joining %s\n", g_cfg.wifi_ssid.c_str());
  WiFi.disconnect(true);
  delay(50);
  WiFi.begin(g_cfg.wifi_ssid.c_str(), g_cfg.wifi_pass.c_str());
}

// ---------------------------------------------------------------------------
// Camera
// ---------------------------------------------------------------------------
// Human-readable label for the most common ``esp_camera_init`` failures.
// The library returns generic ``ESP_ERR_*`` codes; mapping them inline
// saves the operator a trip to the docs when something breaks.
const char *camErrName(int err) {
  switch (err) {
    case 0x0:     return "OK";
    case 0x101:   return "ESP_ERR_NO_MEM (out of memory / PSRAM)";
    case 0x102:   return "ESP_ERR_INVALID_ARG";
    case 0x103:   return "ESP_ERR_INVALID_STATE";
    case 0x105:   return "ESP_ERR_NOT_FOUND (sensor not on SCCB — wiring / power / dead module)";
    case 0x108:   return "ESP_ERR_NOT_SUPPORTED";
    case 0x20001: return "ESP_ERR_CAMERA_BASE";
    case 0x20002: return "ESP_ERR_CAMERA_NOT_DETECTED";
    case 0x20003: return "ESP_ERR_CAMERA_FAILED_TO_SET_FRAME_SIZE";
    case 0x20004: return "ESP_ERR_CAMERA_FAILED_TO_SET_OUT_FORMAT";
    case 0x20005: return "ESP_ERR_CAMERA_NOT_SUPPORTED";
    default:      return "unknown";
  }
}

// Print all the runtime knobs that affect camera init. Called from
// ``setupCamera`` and from the ``dbg`` CLI command so the operator can
// poke at a half-broken cam over Wi-Fi.
void printCamDiag() {
  bool psram = psramFound();
  size_t psram_size = psram ? ESP.getPsramSize() : 0;
  size_t psram_free = psram ? ESP.getFreePsram() : 0;
  Serial.printf("[cam-diag] psram=%s size=%u free=%u\n",
                psram ? "yes" : "NO",
                (unsigned)psram_size,
                (unsigned)psram_free);
  Serial.printf("[cam-diag] xclk=%u Hz  pwdn=%d reset=%d sccb_sda=%d sccb_scl=%d\n",
                (unsigned)g_cam_xclk_hz,
                PWDN_GPIO_NUM, RESET_GPIO_NUM,
                SIOD_GPIO_NUM, SIOC_GPIO_NUM);
  Serial.printf("[cam-diag] attempts=%u last_err=0x%x (%s) ok=%s\n",
                (unsigned)g_cam_init_attempts,
                g_cam_last_err, camErrName(g_cam_last_err),
                g_camera_ok ? "yes" : "no");
  Serial.printf("[cam-diag] heap=%u/%u\n",
                (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getHeapSize());
}

bool setupCameraOnce(uint32_t xclk_hz) {
  // Defensive: if a previous attempt half-initialised the driver, this
  // releases the SCCB bus and any allocated frame buffers so a retry
  // at a different XCLK isn't blocked by stale state.
  esp_camera_deinit();
  camera_config_t cfg = {};
  cfg.ledc_channel = LEDC_CHANNEL_0;
  cfg.ledc_timer = LEDC_TIMER_0;
  cfg.pin_d0 = Y2_GPIO_NUM;
  cfg.pin_d1 = Y3_GPIO_NUM;
  cfg.pin_d2 = Y4_GPIO_NUM;
  cfg.pin_d3 = Y5_GPIO_NUM;
  cfg.pin_d4 = Y6_GPIO_NUM;
  cfg.pin_d5 = Y7_GPIO_NUM;
  cfg.pin_d6 = Y8_GPIO_NUM;
  cfg.pin_d7 = Y9_GPIO_NUM;
  cfg.pin_xclk = XCLK_GPIO_NUM;
  cfg.pin_pclk = PCLK_GPIO_NUM;
  cfg.pin_vsync = VSYNC_GPIO_NUM;
  cfg.pin_href = HREF_GPIO_NUM;
  cfg.pin_sccb_sda = SIOD_GPIO_NUM;
  cfg.pin_sccb_scl = SIOC_GPIO_NUM;
  cfg.pin_pwdn = PWDN_GPIO_NUM;
  cfg.pin_reset = RESET_GPIO_NUM;
  cfg.xclk_freq_hz = xclk_hz;
  cfg.pixel_format = PIXFORMAT_JPEG;
  cfg.frame_size = g_framesize;
  cfg.jpeg_quality = g_jpeg_quality;
  // Single FB in PSRAM. ``fb_count=2`` is a known stability issue on
  // marginal OV2640 modules / flaky ribbon cables — the DMA fetcher
  // drops the second buffer mid-fill and ``fb_get`` then times out.
  // One buffer is plenty at 10 fps.
  cfg.fb_count = 1;
  cfg.fb_location = CAMERA_FB_IN_PSRAM;
  // CAMERA_GRAB_LATEST returns the most-recently-captured frame and
  // (critically) has a 4 s timeout internally — preferable to
  // ``GRAB_WHEN_EMPTY`` which blocks forever on a stalled sensor and
  // hangs the main loop, killing the TCP keep-alive logic.
  cfg.grab_mode = CAMERA_GRAB_LATEST;
  g_cam_init_attempts++;
  g_cam_xclk_hz = xclk_hz;
  esp_err_t err = esp_camera_init(&cfg);
  g_cam_last_err = (int)err;
  if (err != ESP_OK) {
    Serial.printf("[cam] init @ %u MHz failed: 0x%x (%s)\n",
                  (unsigned)(xclk_hz / 1000000), err, camErrName(err));
    return false;
  }
  // Tweak a few sensor knobs for top-down crowd footage.
  sensor_t *s = esp_camera_sensor_get();
  if (s) {
    Serial.printf("[cam] sensor pid=0x%02x ver=0x%02x midh=0x%02x midl=0x%02x\n",
                  s->id.PID, s->id.VER, s->id.MIDH, s->id.MIDL);
    s->set_brightness(s, 0);
    s->set_contrast(s, 0);
    s->set_saturation(s, 0);
    s->set_whitebal(s, 1);
    s->set_awb_gain(s, 1);
    s->set_exposure_ctrl(s, 1);
    s->set_aec2(s, 1);             // smoother auto-exposure
    s->set_gain_ctrl(s, 1);
    s->set_hmirror(s, 0);
    s->set_vflip(s, 0);
  }
  Serial.printf("[cam] init ok @ %u MHz, warming up...\n", (unsigned)(xclk_hz / 1000000));
  // Discard the first few frames. The OV2640 pipeline needs a beat
  // after init before fb_get returns a real buffer; without this
  // warm-up the very first stream attempt sees ``fb_get NULL`` and
  // tears down the TCP connection. Up to 8 attempts × ~50 ms = 400 ms.
  int warmups = 0;
  for (int i = 0; i < 8; i++) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) {
      esp_camera_fb_return(fb);
      warmups++;
      if (warmups >= 2) break;       // got 2 good frames, pipeline is hot
    }
    delay(50);
  }
  if (warmups == 0) {
    Serial.printf("[cam] WARN no frames after init at %u MHz — sensor may be flaky\n",
                  (unsigned)(xclk_hz / 1000000));
    // Don't fail init outright; pumpFrame will retry + downshift if needed.
  } else {
    Serial.printf("[cam] %d warm-up frames captured\n", warmups);
  }
  return true;
}

bool setupCamera() {
  // Dump everything that affects init so a remote diag has the full
  // picture in one log line even if the operator can only see one cycle.
  printCamDiag();
  // Start conservative at 10 MHz. Marginal OV2640 modules / flaky
  // ribbons can init at 20 MHz but fail to sustain capture; better
  // to lose 2x throughput than to flip-flop into NULL frames. We
  // still escalate to 16/8 MHz on init failure so the strategy
  // covers both "needs faster" and "needs slower" hardware.
  const uint32_t candidates[] = {10000000, 16000000, 20000000, 8000000};
  for (uint32_t hz : candidates) {
    if (setupCameraOnce(hz)) {
      g_camera_ok = true;
      return true;
    }
    delay(50);
  }
  g_camera_ok = false;
  Serial.println("[cam] all XCLK attempts failed; entering headless debug mode");
  Serial.println("[cam] -> Wi-Fi + serial CLI still active; try `dbg` or `cam` over serial.");
  return false;
}

// ---------------------------------------------------------------------------
// Server-driven camera config. The cam-ingest handshake reply carries the
// capture settings the operator picked in the dashboard; we apply them live.
// ---------------------------------------------------------------------------

// Map a server-sent framesize name to the OV2640 enum. Unknown -> unchanged.
framesize_t framesizeFromName(const String &name) {
  if (name == "QVGA") return FRAMESIZE_QVGA;
  if (name == "VGA")  return FRAMESIZE_VGA;
  if (name == "SVGA") return FRAMESIZE_SVGA;
  if (name == "XGA")  return FRAMESIZE_XGA;
  if (name == "HD")   return FRAMESIZE_HD;
  if (name == "UXGA") return FRAMESIZE_UXGA;
  return g_framesize;
}

const char *framesizeName(framesize_t fs) {
  switch (fs) {
    case FRAMESIZE_QVGA: return "QVGA";
    case FRAMESIZE_VGA:  return "VGA";
    case FRAMESIZE_SVGA: return "SVGA";
    case FRAMESIZE_XGA:  return "XGA";
    case FRAMESIZE_HD:   return "HD";
    case FRAMESIZE_UXGA: return "UXGA";
    default: return "?";
  }
}

// Apply framesize + JPEG quality. Quality is safe to change live on the
// sensor. Framesize is NOT: the DMA frame buffer is allocated for the size
// at init time and ``set_framesize`` can't grow it, so a size change forces
// a full re-init (cheap here — this runs during the handshake, before the
// stream loop). If the cam isn't up yet the new globals take effect at the
// next init.
void applyCameraConfig(framesize_t fs, int quality) {
  bool size_changed = (fs != g_framesize);
  g_framesize = fs;
  g_jpeg_quality = quality;
  if (!g_camera_ok) return;
  if (size_changed) {
    Serial.printf("[cam] reinitialising for framesize=%s\n", framesizeName(fs));
    g_camera_ok = false;
    setupCamera();  // re-probes XCLK and applies g_framesize / g_jpeg_quality
    return;
  }
  sensor_t *s = esp_camera_sensor_get();
  if (s) s->set_quality(s, quality);
}

// Parse "OK stream=… framesize=VGA fps=10 quality=12" and apply the camera
// settings. Tokens are space-separated key=value; missing/unknown tokens
// leave the current value untouched, so a legacy server that only sends
// "OK stream=…" is handled gracefully (we keep the config.h defaults).
void applyServerConfig(const String &reply) {
  framesize_t fs = g_framesize;
  int quality = g_jpeg_quality;
  int fps = g_target_fps;
  int start = 0;
  while (start < (int)reply.length()) {
    int sp = reply.indexOf(' ', start);
    String tok = (sp < 0) ? reply.substring(start) : reply.substring(start, sp);
    tok.trim();
    int eq = tok.indexOf('=');
    if (eq > 0) {
      String k = tok.substring(0, eq);
      String v = tok.substring(eq + 1);
      if (k == "framesize") fs = framesizeFromName(v);
      else if (k == "fps") fps = v.toInt();
      else if (k == "quality") quality = v.toInt();
    }
    if (sp < 0) break;
    start = sp + 1;
  }
  if (fps >= 1 && fps <= 60) g_target_fps = fps;
  if (quality < 10) quality = 10;
  if (quality > 63) quality = 63;
  applyCameraConfig(fs, quality);
  Serial.printf("[cam] server config applied: framesize=%s fps=%d quality=%d\n",
                framesizeName(g_framesize), g_target_fps, g_jpeg_quality);
}

// ---------------------------------------------------------------------------
// Handshake with the ingest server.
//
// Wire format (one CRLF-terminated line each, then a blank line, then bytes):
//
//   Hi peuplc-cam-ingest/1
//   Mac     <12 hex chars, no separators>
//   Token   <pre-shared token>
//   Version <fw>
//   <CRLF>
//   <JPEG bytes...>
//
// Server reply: one line starting with "OK" (proceed) or "ERR" (close).
// On OK the server may echo the resolved stream name as `OK stream=<name>`
// for human-friendly logs.
// ---------------------------------------------------------------------------
bool sendHandshake() {
  String header = String("Hi peuplc-cam-ingest/1\r\n") +
                  "Mac " + g_cfg.mac + "\r\n" +
                  "Token " + g_cfg.ingest_token + "\r\n" +
                  "Version " + FW_VERSION + "\r\n" +
                  "\r\n";
  if (g_sock.write((const uint8_t *)header.c_str(), header.length()) != header.length()) {
    Serial.println("[ingest] handshake write failed");
    return false;
  }
  // Read at most one line (server replies fast).
  unsigned long t0 = millis();
  String reply;
  while (millis() - t0 < 3000) {
    if (g_sock.available()) {
      char c = g_sock.read();
      if (c == '\n') break;
      if (c != '\r') reply += c;
    } else {
      delay(5);
    }
  }
  Serial.printf("[ingest] reply: %s\n", reply.c_str());
  if (!reply.startsWith("OK")) return false;
  // Pull our capture config from the handshake reply and apply it live.
  applyServerConfig(reply);
  return true;
}

// ---------------------------------------------------------------------------
// Single capture+send iteration. Returns false on any error, telling the
// outer loop to close the socket and back off.
// ---------------------------------------------------------------------------
// Outcome of one ``pumpFrame`` iteration.
//   * Sent       : a JPEG buffer was successfully written to the
//                  ingest socket. Nothing else to do this tick.
//   * NoFrame    : ``fb_get`` returned NULL after retries — the
//                  camera is having a bad moment. The TCP socket is
//                  still healthy, we should just skip this tick and
//                  let the next one try again.
//   * WriteError : the TCP write itself failed (short write or
//                  socket closed mid-frame). The socket is poisoned
//                  and the streamLoop must drop+reconnect.
enum class FrameResult { Sent, NoFrame, WriteError };

// Track consecutive NULL frame grabs across pumpFrame() calls so we
// can downshift the XCLK after the streaming session has started, not
// just at init time. Some OV2640 modules init OK at 20 MHz but can't
// sustain capture and only stabilise at 10 MHz.
uint32_t g_consecutive_null_fbs = 0;

FrameResult pumpFrame() {
  // Retry fb_get a few times — the OV2640 will occasionally drop a
  // frame mid-pipeline (PCLK glitch, brown-out blip) and the next one
  // is fine. 3 quick retries keeps the connection alive across those
  // transients without tearing down the TCP socket.
  camera_fb_t *fb = nullptr;
  for (int i = 0; i < 3; i++) {
    fb = esp_camera_fb_get();
    if (fb) break;
    delay(20);
  }
  if (!fb) {
    g_consecutive_null_fbs++;
    if (g_consecutive_null_fbs <= 3 || g_consecutive_null_fbs % 30 == 0) {
      Serial.printf("[cam] fb_get returned NULL (consec=%u, xclk=%u MHz)\n",
                    (unsigned)g_consecutive_null_fbs,
                    (unsigned)(g_cam_xclk_hz / 1000000));
    }
    // Three escalating self-heals. Marginal OV2640 modules tend to
    // capture a handful of frames after init then lock up; the
    // standard workaround is to power-cycle the sensor via PWDN.
    //
    //   step 1 (consec=10)  : full deinit + init at same XCLK.
    //                          Releases stuck DMA / FIFO state.
    //   step 2 (consec=20)  : toggle PWDN high (power off the
    //                          OV2640) for 50 ms then re-init.
    //                          Forces the sensor's power-on
    //                          state machine to run from scratch.
    //   step 3 (consec=30+) : downshift XCLK to next-lower step.
    if (g_consecutive_null_fbs == 10) {
      Serial.println("[cam] re-init at same XCLK (deinit+init)");
      g_camera_ok = setupCameraOnce(g_cam_xclk_hz);
    } else if (g_consecutive_null_fbs == 20 && PWDN_GPIO_NUM >= 0) {
      Serial.println("[cam] power-cycling sensor via PWDN");
      esp_camera_deinit();
      pinMode(PWDN_GPIO_NUM, OUTPUT);
      digitalWrite(PWDN_GPIO_NUM, HIGH);   // power off
      delay(50);
      digitalWrite(PWDN_GPIO_NUM, LOW);    // power back on
      delay(50);
      g_camera_ok = setupCameraOnce(g_cam_xclk_hz);
    } else if (g_consecutive_null_fbs >= 30) {
      uint32_t next = (g_cam_xclk_hz > 16000000) ? 16000000
                    : (g_cam_xclk_hz > 10000000) ? 10000000
                    : 8000000;
      if (next != g_cam_xclk_hz) {
        Serial.printf("[cam] downshifting XCLK %u -> %u MHz\n",
                      (unsigned)(g_cam_xclk_hz / 1000000),
                      (unsigned)(next / 1000000));
        g_camera_ok = setupCameraOnce(next);
      }
      g_consecutive_null_fbs = 0;
    }
    return FrameResult::NoFrame;
  }
  g_consecutive_null_fbs = 0;
  // The default LWIP TCP send buffer on ESP32 is ~5.7 KB. A VGA JPEG
  // is typically 15-25 KB, so a single ``g_sock.write(...)`` call can
  // (and does) return short. Loop writing the residual until the full
  // frame is on the wire or the socket reports a hard error.
  size_t total_written = 0;
  unsigned long write_deadline = millis() + 4000;
  while (total_written < fb->len) {
    size_t to_write = fb->len - total_written;
    size_t w = g_sock.write(fb->buf + total_written, to_write);
    if (w > 0) {
      total_written += w;
      continue;
    }
    if (!g_sock.connected()) {
      Serial.printf("[ingest] socket closed mid-frame at %u/%u\n",
                    (unsigned)total_written, (unsigned)fb->len);
      esp_camera_fb_return(fb);
      return FrameResult::WriteError;
    }
    if ((long)(millis() - write_deadline) > 0) {
      Serial.printf("[ingest] write deadline exceeded at %u/%u\n",
                    (unsigned)total_written, (unsigned)fb->len);
      esp_camera_fb_return(fb);
      return FrameResult::WriteError;
    }
    // Send buffer is full; yield briefly so LWIP can drain it.
    delay(2);
  }
  g_frames_sent++;
  g_bytes_sent += fb->len;
  g_last_recv_ms = millis();
  esp_camera_fb_return(fb);
  return FrameResult::Sent;
}

// ---------------------------------------------------------------------------
// Long-running streaming loop with exponential reconnect.
// ---------------------------------------------------------------------------
void streamLoop() {
  // Headless debug mode: no sensor and/or no Wi-Fi → no streaming.
  // Slow-blink the LED so the operator can see at a glance that the
  // firmware is alive but stuck, as opposed to a real hard reboot
  // loop. The duty cycle distinguishes the two failure modes:
  //   * no cam:  1 Hz symmetric (1 s on, 1 s off)
  //   * no wifi: 3 Hz double-flash (200/100/200/500) — visibly faster
  if (!g_camera_ok || !g_wifi_ok) {
    static unsigned long last_toggle = 0;
    static bool led_on = false;
    unsigned long now = millis();
    unsigned long period = g_camera_ok ? 200 : 1000;
    if (now - last_toggle >= period) {
      last_toggle = now;
      led_on = !led_on;
      setLed(led_on);
    }
    return;
  }
  static uint32_t backoff_ms = RECONNECT_BACKOFF_INITIAL_MS;
  if (!g_sock.connected()) {
    setLed(false);
    Serial.printf("[ingest] connecting to %s:%u\n",
                  g_cfg.ingest_host.c_str(), g_cfg.ingest_port);
    if (!g_sock.connect(g_cfg.ingest_host.c_str(), g_cfg.ingest_port)) {
      Serial.printf("[ingest] connect failed, sleep %u ms\n", backoff_ms);
      blinkOnce(80); delay(80); blinkOnce(80);
      delay(backoff_ms);
      backoff_ms = min<uint32_t>(backoff_ms * 2, RECONNECT_BACKOFF_MAX_MS);
      return;
    }
    g_sock.setNoDelay(true);
    if (!sendHandshake()) {
      g_sock.stop();
      delay(backoff_ms);
      backoff_ms = min<uint32_t>(backoff_ms * 2, RECONNECT_BACKOFF_MAX_MS);
      return;
    }
    Serial.println("[ingest] streaming");
    g_session_start_ms = millis();
    g_frames_sent = 0;
    g_bytes_sent = 0;
    g_last_recv_ms = millis();
    backoff_ms = RECONNECT_BACKOFF_INITIAL_MS;
    setLed(true);
  }
  unsigned long now = millis();
  unsigned long target_period = 1000 / (g_target_fps >= 1 ? g_target_fps : 1);
  if (now - g_last_frame_ms < target_period) {
    return;
  }
  g_last_frame_ms = now;
  FrameResult r = pumpFrame();
  if (r == FrameResult::WriteError) {
    Serial.println("[ingest] write failed, dropping connection");
    g_sock.stop();
    return;
  }
  // FrameResult::NoFrame: cam hiccup, keep the TCP socket open and
  // try again next tick. The downshift logic in pumpFrame will
  // re-init at a lower XCLK if the stall persists.
  //
  // Use a FRESH millis() here, not the `now` sampled at the top of this
  // function. A successful pumpFrame() above advances g_last_recv_ms to a
  // timestamp *after* that `now`, so `now - g_last_recv_ms` underflows the
  // unsigned subtraction to ~4.29e9 and trips this check on every single
  // frame — the "one frame then the cam resets the connection" bug.
  // millis() is monotonic and always >= g_last_recv_ms, so no underflow.
  if (millis() - g_last_recv_ms > WIFI_TX_TIMEOUT_MS) {
    Serial.println("[ingest] tx timeout, dropping connection");
    g_sock.stop();
  }
  // Per-second stats line — handy for serial monitor babysitting.
  static unsigned long last_stats = 0;
  if (now - last_stats > 5000) {
    last_stats = now;
    float secs = (now - g_session_start_ms) / 1000.0f;
    Serial.printf("[stats] %lu frames, %.1f KB/s, %.1f fps, rssi=%d\n",
                  (unsigned long)g_frames_sent,
                  secs > 0 ? (g_bytes_sent / 1024.0f) / secs : 0.0f,
                  secs > 0 ? g_frames_sent / secs : 0.0f,
                  WiFi.RSSI());
  }
}

// ---------------------------------------------------------------------------
// OTA
// ---------------------------------------------------------------------------
void setupOTA() {
  ArduinoOTA.setHostname(("peuplc-cam-" + g_cfg.mac).c_str());
  ArduinoOTA.onStart([]() { Serial.println("[ota] start"); g_sock.stop(); });
  ArduinoOTA.onEnd([]() { Serial.println("[ota] end"); });
  ArduinoOTA.onError([](ota_error_t err) {
    Serial.printf("[ota] error %u\n", err);
  });
  ArduinoOTA.begin();
}

// ---------------------------------------------------------------------------
// Serial CLI — minimal, line-oriented. The cam's identity is its MAC, so
// there's no "set name" — only emergency overrides for the connection
// settings (host / token / Wi-Fi) when rebuilding+OTA isn't an option.
//
// Recognised commands (one per line, terminated by \n):
//   show                        — print current effective config
//   set host <host>:<port>      — ingest endpoint
//   set token <token>           — pre-shared token
//   set ssid <ssid>             — Wi-Fi SSID
//   set pass <pass>             — Wi-Fi PSK
//   clear nvs                   — wipe NVS overrides, reboot
//   reboot                      — soft reboot
//   stats                       — current session counters
//   mac                         — print this cam's identifier
// ---------------------------------------------------------------------------
String g_cli_buf;

void handleSerialCommand(const String &line) {
  String s = line;
  s.trim();
  if (s.length() == 0) return;
  if (s == "show") {
    printConfig();
    return;
  }
  if (s == "scan") {
    wifiScan();
    return;
  }
  if (s == "dbg") {
    // Everything an operator might want to know without having to
    // bounce the cam. Safe to call repeatedly.
    printConfig();
    printCamDiag();
    Serial.printf("[dbg] wifi=%s ip=%s rssi=%d mac=%s\n",
                  WiFi.status() == WL_CONNECTED ? "connected" : "disconnected",
                  WiFi.localIP().toString().c_str(),
                  WiFi.RSSI(),
                  WiFi.macAddress().c_str());
    Serial.printf("[dbg] ingest=%s frames=%u bytes=%u uptime_s=%lu\n",
                  g_sock.connected() ? "connected" : "disconnected",
                  (unsigned)g_frames_sent, (unsigned)g_bytes_sent,
                  millis() / 1000);
    return;
  }
  if (s == "cam") {
    // Live re-init from the CLI: no reboot required. Useful after
    // re-seating the ribbon or changing power supply mid-debug.
    Serial.println("[cam] retrying init...");
    setupCamera();
    Serial.printf("[cam] result: %s\n", g_camera_ok ? "OK" : "FAILED");
    return;
  }
  if (s == "mac") {
    Serial.println(g_cfg.mac);
    return;
  }
  if (s == "reboot") {
    Serial.println("rebooting...");
    delay(50);
    ESP.restart();
  }
  if (s == "clear nvs") {
    g_prefs.begin("peuplc", false);
    g_prefs.clear();
    g_prefs.end();
    Serial.println("nvs cleared, rebooting...");
    delay(50);
    ESP.restart();
  }
  if (s == "stats") {
    Serial.printf("mac=%s frames=%lu bytes=%lu uptime_ms=%lu rssi=%d connected=%d\n",
                  g_cfg.mac.c_str(),
                  (unsigned long)g_frames_sent,
                  (unsigned long)g_bytes_sent,
                  millis(),
                  WiFi.RSSI(),
                  g_sock.connected() ? 1 : 0);
    return;
  }
  if (s.startsWith("set host ")) {
    String v = s.substring(9); v.trim();
    int colon = v.indexOf(':');
    if (colon < 0) { Serial.println("usage: set host <host>:<port>"); return; }
    String host = v.substring(0, colon);
    uint16_t port = v.substring(colon + 1).toInt();
    saveString("host", host);
    saveUShort("port", port);
    Serial.printf("host=%s port=%u (reboot to apply)\n", host.c_str(), port);
    return;
  }
  if (s.startsWith("set token ")) {
    String v = s.substring(10); v.trim();
    saveString("token", v);
    Serial.println("token set (reboot to apply)");
    return;
  }
  if (s.startsWith("set ssid ")) {
    String v = s.substring(9); v.trim();
    saveString("wifi_ssid", v);
    Serial.printf("wifi_ssid=%s (reboot to apply)\n", v.c_str());
    return;
  }
  if (s.startsWith("set pass ")) {
    String v = s.substring(9); v.trim();
    saveString("wifi_pass", v);
    Serial.println("wifi_pass set (reboot to apply)");
    return;
  }
  Serial.printf("unknown command: %s (try: show, dbg, cam, mac, set host H:P, "
                "set token T, set ssid S, set pass P, clear nvs, reboot, stats)\n",
                s.c_str());
}

void handleSerialCLI() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (g_cli_buf.length() > 0) {
        handleSerialCommand(g_cli_buf);
        g_cli_buf = "";
      }
    } else if (g_cli_buf.length() < 256) {
      g_cli_buf += c;
    }
  }
}

} // namespace

// ---------------------------------------------------------------------------
// Setup / loop
// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println();
  setupLed();
  loadConfig();
  Serial.printf("peuplc-cam fw=%s booting\n", FW_VERSION);
  printConfig();
  // Wi-Fi FIRST, camera AFTER. The OV2640's DMA fetcher pulls
  // ~150-200 mA continuously once initialised, which on top of the
  // ~250 mA WiFi auth burst routinely browns out the AMS1117 LDO on
  // AI-Thinker dev boards — the symptom is consistent AUTH_EXPIRE
  // even at -50 dBm. Keeping the cam off during association lets
  // the rail stay above 3.0 V long enough to handshake.
  //
  // Cam init happens lazily in ``streamLoop`` once WiFi is up. We
  // still don't reboot on cam failure: the firmware keeps Wi-Fi +
  // serial CLI alive so the operator can run `dbg` / `cam` / `set
  // ...` from the dashboard's provisioning panel.
  setupWifi();
  // Skip OTA registration when Wi-Fi didn't come up; ArduinoOTA.begin()
  // requires a network. The main loop will register OTA the moment
  // ``wifiReconnectIfNeeded`` flips ``g_wifi_ok`` to true.
  if (g_wifi_ok) {
    setupOTA();
    setupCamera();
  } else {
    Serial.println("[cam] deferred: waiting for WiFi before init");
  }
  Serial.printf("ready. cam=%s wifi=%s ip=%s — CLI: `show`, `dbg`, `cam`, "
                "`set ssid X`, `set pass Y`, `set host H:P`, `reboot`.\n",
                g_camera_ok ? "ok" : "NO",
                g_wifi_ok ? "ok" : "NO",
                g_wifi_ok ? WiFi.localIP().toString().c_str() : "-");
}

void loop() {
  // The CLI must be the very first thing we pump every iteration so
  // ``set ssid X`` typed during a stuck Wi-Fi retry or a stuck ingest
  // reconnect lands immediately. Cheap (one Serial.read()).
  handleSerialCLI();
  wifiReconnectIfNeeded();
  if (g_wifi_ok) ArduinoOTA.handle();
  streamLoop();
}
