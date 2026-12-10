/*
 * VisionGuard ESP32-CAM firmware (Phase 3D: OV5640 + 3 MP + PIR + Buzzer + Akilli Wi-Fi/NVS + Kurulum Portali)
 * Hedef: AI-Thinker ESP32-CAM, Arduino-ESP32 core 2.0.x veya 3.x
 * Ozellikler: NVS kalici Wi-Fi yoneticisi + rollback + mDNS (_visionguard._tcp),
 *             gecici WPA2 VisionGuard-Setup-XXXX kurulum portali (http://192.168.4.1),
 *             640x480 MJPEG /stream (port 81), /capture, 2048x1536 /capture_hd, /sensor, /status, /identity,
 *             ayri bloklamayan telemetri/kontrol portu (port 82: /telemetry, /pir, /buzzer, /identity, /wifi/setup),
 *             GPIO13 PIR durum makinesi ve varsayilan KAPALI GPIO14 buzzer yazilim altyapisi.
 *
 * GUVENLIK: Baslangic Wi-Fi ve erisim anahtari secrets.h icindedir (Git'e eklenmez). Tum kamera/telemetri
 * uc noktalarinda `X-VG-Token` zorunludur. Kurulum portali benzersiz WPA2 parolasi + 8 haneli Sahip Kodu ister.
 * BUZZER KILIDI: VG_BUZZER_HARDWARE_ENABLED=0 (Phase 3B donanim dogrulamasina kadar GPIO14 surulmez).
 */
#include <WiFi.h>
#include "esp_camera.h"
#include "esp_arduino_version.h"
#include "camera_pins.h"
#include "pir_sensor.h"
#include "buzzer_ctrl.h"
#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "secrets.h yok: secrets.example.h dosyasini secrets.h olarak kopyalayip doldurun."
#endif
#include "wifi_manager.h"
#include "setup_portal.h"

#define STREAM_PORT        81
#define CTRL_PORT          82              // /stream'i bloke etmeyen ayri telemetri/kontrol portu
#define FRAME_SIZE         FRAMESIZE_VGA   // 640x480 canli yayin ve normal /capture
#define HD_FRAME_SIZE      FRAMESIZE_QXGA  // 2048x1536 (~3.15 MP) OV5640 /capture_hd
#define JPEG_QUALITY       12              // 10(iyi)..63(dusuk); kucuk = daha iyi kalite, daha fazla bant
#define HD_JPEG_QUALITY    12              // QXGA icin guvenli kalite (640 KB PSRAM tamponu icinde)
#define HD_JPEG_BUF_BYTES  (640U * 1024U)  // 2048*1536/5 ~= 629 KB; 2 tampon = 1.28 MB PSRAM
#define MAX_FPS            8               // 6-8 FPS araligi (12 FPS'ten dusuruldu; isil yuku azaltmaya yardimci)
#define CLIENT_IDLE_MS     8000UL
#define FB_FAIL_REBOOT     20              // ardisik kare hatasi -> yeniden baslat

WiFiServer server(STREAM_PORT);
WiFiServer ctrlServer(CTRL_PORT);
static uint32_t framesSent = 0, fbFailures = 0, camInitFailures = 0;
static bool cameraOk = false;
static bool httpServersStarted = false;
static char camPidHex[10] = "0x0000";

static int readReg8(sensor_t *s, int reg) {
  return (s && s->get_reg) ? s->get_reg(s, reg, 0xFF) : -1;
}

static void readOv5640Diag(sensor_t *s, int &r5000, int &r5001, int &r3406, int &awbR, int &awbG, int &awbB) {
  r5000 = r5001 = r3406 = awbR = awbG = awbB = -1;
  if (!s || s->id.PID != OV5640_PID || !s->get_reg) return;
  r5000 = readReg8(s, 0x5000);
  r5001 = readReg8(s, 0x5001);
  r3406 = readReg8(s, 0x3406);
  int rh = readReg8(s, 0x3400), rl = readReg8(s, 0x3401);
  int gh = readReg8(s, 0x3402), gl = readReg8(s, 0x3403);
  int bh = readReg8(s, 0x3404), bl = readReg8(s, 0x3405);
  if (rh >= 0 && rl >= 0) awbR = ((rh & 0x0F) << 8) | (rl & 0xFF);
  if (gh >= 0 && gl >= 0) awbG = ((gh & 0x0F) << 8) | (gl & 0xFF);
  if (bh >= 0 && bl >= 0) awbB = ((bh & 0x0F) << 8) | (bl & 0xFF);
}

static void logSensorState(sensor_t *s, const char *tag) {
  if (!s) return;
  const camera_status_t &st = s->status;
  Serial.printf("[kamera:%s] awb=%d awb_gain=%d wb_mode=%d aec=%d aec2=%d agc=%d ae_lvl=%d sat=%d bri=%d con=%d lenc=%d gma=%d bpc=%d wpc=%d fx=%d cbar=%d\n",
                tag, st.awb, st.awb_gain, st.wb_mode, st.aec, st.aec2, st.agc, st.ae_level,
                st.saturation, st.brightness, st.contrast, st.lenc, st.raw_gma, st.bpc, st.wpc,
                st.special_effect, st.colorbar);
  if (s->id.PID == OV5640_PID) {
    int r5000, r5001, r3406, awbR, awbG, awbB;
    readOv5640Diag(s, r5000, r5001, r3406, awbR, awbG, awbB);
    Serial.printf("[kamera:%s] ov5640 regs: 0x5000=0x%02x 0x5001=0x%02x 0x3406=0x%02x awb_gain(R=0x%03x G=0x%03x B=0x%03x)\n",
                  tag, r5000, r5001, r3406, awbR, awbG, awbB);
  }
}

static bool initCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = Y2_GPIO_NUM; c.pin_d1 = Y3_GPIO_NUM; c.pin_d2 = Y4_GPIO_NUM; c.pin_d3 = Y5_GPIO_NUM;
  c.pin_d4 = Y6_GPIO_NUM; c.pin_d5 = Y7_GPIO_NUM; c.pin_d6 = Y8_GPIO_NUM; c.pin_d7 = Y9_GPIO_NUM;
  c.pin_xclk = XCLK_GPIO_NUM; c.pin_pclk = PCLK_GPIO_NUM; c.pin_vsync = VSYNC_GPIO_NUM; c.pin_href = HREF_GPIO_NUM;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  c.pin_sccb_sda = SIOD_GPIO_NUM; c.pin_sccb_scl = SIOC_GPIO_NUM;
#else
  c.pin_sscb_sda = SIOD_GPIO_NUM; c.pin_sscb_scl = SIOC_GPIO_NUM;
#endif
  c.pin_pwdn = PWDN_GPIO_NUM; c.pin_reset = RESET_GPIO_NUM;
  c.xclk_freq_hz = 20000000; c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size = FRAME_SIZE; c.jpeg_quality = JPEG_QUALITY;
  if (psramFound()) {
    c.fb_count = 2; c.fb_location = CAMERA_FB_IN_PSRAM; c.grab_mode = CAMERA_GRAB_LATEST;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    c.jpeg_buffer_size = HD_JPEG_BUF_BYTES;  // QXGA (2048x1536) fotograf icin yeterli PSRAM tamponu
#endif
  } else {
    c.fb_count = 1; c.fb_location = CAMERA_FB_IN_DRAM; c.frame_size = FRAMESIZE_QVGA; c.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  }
  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) { Serial.printf("[kamera] baslatilamadi: 0x%x\n", err); return false; }
  sensor_t *s = esp_camera_sensor_get();
  if (s) {
    snprintf(camPidHex, sizeof(camPidHex), "0x%04x", s->id.PID);
    Serial.printf("[kamera] hazir: PID=%s VER=0x%02x MIDH=0x%02x MIDL=0x%02x (PSRAM=%d)\n",
                  camPidHex, s->id.VER, s->id.MIDH, s->id.MIDL, psramFound() ? 1 : 0);
    logSensorState(s, "baslangic");
    if (s->id.PID == OV5640_PID) {
      // Phase 2H: resmi esp32-camera OV5640 ISP/AWB/AE baslangic ayarlari (notr taban)
      if (s->set_colorbar)       s->set_colorbar(s, 0);
      if (s->set_special_effect) s->set_special_effect(s, 0);
      if (s->set_whitebal)       s->set_whitebal(s, 1);
      if (s->set_awb_gain)       s->set_awb_gain(s, 1);
      if (s->set_wb_mode)        s->set_wb_mode(s, 0);   // 0=Auto
      if (s->set_exposure_ctrl)  s->set_exposure_ctrl(s, 1);
      if (s->set_aec2)           s->set_aec2(s, 1);
      if (s->set_gain_ctrl)      s->set_gain_ctrl(s, 1);
      if (s->set_bpc)            s->set_bpc(s, 1);
      if (s->set_wpc)            s->set_wpc(s, 1);
      if (s->set_raw_gma)        s->set_raw_gma(s, 1);
      if (s->set_lenc)           s->set_lenc(s, 1);
      if (s->set_brightness)     s->set_brightness(s, 0);
      if (s->set_contrast)       s->set_contrast(s, 0);
      if (s->set_saturation)     s->set_saturation(s, 0);
      // AWB/AEC dongusunun oturmasi icin 4 isinma karesi alip iade et
      for (int w = 0; w < 4; w++) {
        camera_fb_t *fb = esp_camera_fb_get();
        if (fb) esp_camera_fb_return(fb);
        delay(120);
      }
      logSensorState(s, "ov5640-hazir");
    }
  }
  return true;
}

// Sabit zamanli karsilastirma (zamanlama saldirisi icin)
static bool tokenOk(const String &t) {
  const char *want = VG_TOKEN; size_t n = strlen(want);
  if (t.length() != n) return false;
  uint8_t d = 0; for (size_t i = 0; i < n; i++) d |= (uint8_t)(t[i] ^ want[i]);
  return d == 0;
}

static void reply(WiFiClient &c, int code, const char *type, const String &body) {
  const char *reason = (code == 200) ? "OK"
                     : (code == 400 ? "Bad Request"
                     : (code == 401 ? "Unauthorized"
                     : (code == 409 ? "Conflict"
                     : (code == 503 ? "Service Unavailable" : "Not Found"))));
  c.printf("HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %u\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
           code, reason, type, (unsigned)body.length());
  c.print(body);
}

static bool parseStrictInt(const String &s, int &out) {
  if (s.length() == 0 || s.length() > 6) return false;
  int idx = (s[0] == '-' || s[0] == '+') ? 1 : 0;
  if (idx >= (int)s.length()) return false;
  for (int i = idx; i < (int)s.length(); i++) {
    if (s[i] < '0' || s[i] > '9') return false;
  }
  out = s.toInt();
  return true;
}

static void handleSensor(WiFiClient &c, const String &reqLine) {
  sensor_t *s = esp_camera_sensor_get();
  if (!s) { reply(c, 503, "text/plain", "sensor yok"); return; }

  int sp1 = reqLine.indexOf(' ');
  int sp2 = (sp1 > 0) ? reqLine.indexOf(' ', sp1 + 1) : -1;
  String uri = (sp1 > 0 && sp2 > sp1) ? reqLine.substring(sp1 + 1, sp2) : "";
  int qpos = uri.indexOf('?');
  bool changed = false;
  if (qpos >= 0) {
    String q = uri.substring(qpos + 1);
    int start = 0;
    while (start < (int)q.length()) {
      int amp = q.indexOf('&', start);
      String pair = (amp < 0) ? q.substring(start) : q.substring(start, amp);
      int eq = pair.indexOf('=');
      if (eq > 0) {
        String k = pair.substring(0, eq);
        String vStr = pair.substring(eq + 1);
        int v = 0;
        if (!parseStrictInt(vStr, v)) { reply(c, 400, "text/plain", "gecersiz deger"); return; }
        int rc = 0;
        if      (k == "whitebal"       && v >= 0  && v <= 1 && s->set_whitebal)       { rc = s->set_whitebal(s, v); changed = true; }
        else if (k == "awb_gain"       && v >= 0  && v <= 1 && s->set_awb_gain)       { rc = s->set_awb_gain(s, v); changed = true; }
        else if (k == "wb_mode"        && v >= 0  && v <= 4 && s->set_wb_mode)        { rc = s->set_wb_mode(s, v); changed = true; }
        else if (k == "saturation"     && v >= -4 && v <= 4 && s->set_saturation)     { rc = s->set_saturation(s, v); changed = true; }
        else if (k == "brightness"     && v >= -3 && v <= 3 && s->set_brightness)     { rc = s->set_brightness(s, v); changed = true; }
        else if (k == "contrast"       && v >= -3 && v <= 3 && s->set_contrast)       { rc = s->set_contrast(s, v); changed = true; }
        else if (k == "ae_level"       && v >= -5 && v <= 5 && s->set_ae_level)       { rc = s->set_ae_level(s, v); changed = true; }
        else if (k == "aec"            && v >= 0  && v <= 1 && s->set_exposure_ctrl)  { rc = s->set_exposure_ctrl(s, v); changed = true; }
        else if (k == "aec2"           && v >= 0  && v <= 1 && s->set_aec2)           { rc = s->set_aec2(s, v); changed = true; }
        else if (k == "agc"            && v >= 0  && v <= 1 && s->set_gain_ctrl)      { rc = s->set_gain_ctrl(s, v); changed = true; }
        else if (k == "bpc"            && v >= 0  && v <= 1 && s->set_bpc)            { rc = s->set_bpc(s, v); changed = true; }
        else if (k == "wpc"            && v >= 0  && v <= 1 && s->set_wpc)            { rc = s->set_wpc(s, v); changed = true; }
        else if (k == "raw_gma"        && v >= 0  && v <= 1 && s->set_raw_gma)        { rc = s->set_raw_gma(s, v); changed = true; }
        else if (k == "lenc"           && v >= 0  && v <= 1 && s->set_lenc)           { rc = s->set_lenc(s, v); changed = true; }
        else if (k == "special_effect" && v >= 0  && v <= 6 && s->set_special_effect) { rc = s->set_special_effect(s, v); changed = true; }
        else if (k == "colorbar"       && v >= 0  && v <= 1 && s->set_colorbar)       { rc = s->set_colorbar(s, v); changed = true; }
        else { reply(c, 400, "text/plain", "desteklenmeyen parametre veya aralik"); return; }
        if (rc != 0) { reply(c, 503, "text/plain", "sensor ayar hatasi"); return; }
      }
      if (amp < 0) break;
      start = amp + 1;
    }
    if (changed) {
      for (int w = 0; w < 3; w++) {
        camera_fb_t *fb = esp_camera_fb_get();
        if (fb) esp_camera_fb_return(fb);
        delay(80);
      }
      logSensorState(s, "guncellendi");
    }
  }

  int r5000, r5001, r3406, awbR, awbG, awbB;
  readOv5640Diag(s, r5000, r5001, r3406, awbR, awbG, awbB);
  const camera_status_t &st = s->status;
  char buf[384];
  snprintf(buf, sizeof(buf),
           "{\"pid\":\"0x%04x\",\"awb\":%d,\"awb_gain\":%d,\"wb_mode\":%d,\"aec\":%d,\"aec2\":%d,"
           "\"agc\":%d,\"ae_level\":%d,\"saturation\":%d,\"brightness\":%d,\"contrast\":%d,"
           "\"lenc\":%d,\"raw_gma\":%d,\"bpc\":%d,\"wpc\":%d,\"special_effect\":%d,\"colorbar\":%d,"
           "\"r5000\":%d,\"r5001\":%d,\"r3406\":%d,\"awb_r\":%d,\"awb_g\":%d,\"awb_b\":%d}",
           s->id.PID, st.awb, st.awb_gain, st.wb_mode, st.aec, st.aec2,
           st.agc, st.ae_level, st.saturation, st.brightness, st.contrast,
           st.lenc, st.raw_gma, st.bpc, st.wpc, st.special_effect, st.colorbar,
           r5000, r5001, r3406, awbR, awbG, awbB);
  reply(c, 200, "application/json", String(buf));
}

static void flushFrames(int count, int delayMs) {
  for (int i = 0; i < count; i++) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) esp_camera_fb_return(fb);
    if (delayMs > 0) delay(delayMs);
  }
}

static void handleCaptureHd(WiFiClient &c) {
  sensor_t *s = esp_camera_sensor_get();
  if (!s || !psramFound() || s->id.PID != OV5640_PID || !s->set_framesize) {
    reply(c, 503, "text/plain", "3mp desteklenmiyor");
    return;
  }
  framesize_t prevSize = (framesize_t)s->status.framesize;
  int prevQuality = s->status.quality;

  if (s->set_quality) s->set_quality(s, HD_JPEG_QUALITY);
  if (s->set_framesize(s, HD_FRAME_SIZE) != 0) {
    if (s->set_quality) s->set_quality(s, prevQuality);
    reply(c, 503, "text/plain", "qxga gecis hatasi");
    return;
  }
  // Eski VGA DMA tamponlarini bosalt ve pozlamanin oturmasi icin bekle
  flushFrames(2, 120);

  camera_fb_t *fb = esp_camera_fb_get();
  bool headerSent = false;
  if (fb && fb->len >= 2 && fb->buf[0] == 0xFF && fb->buf[1] == 0xD8) {
    c.printf("HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n"
             "X-VG-Resolution: 2048x1536\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
             (unsigned)fb->len);
    headerSent = true;
    c.write(fb->buf, fb->len);
  }
  if (fb) esp_camera_fb_return(fb);

  // Her durumda onceki VGA canli yayin moduna guvenle geri don
  s->set_framesize(s, prevSize);
  if (s->set_quality) s->set_quality(s, prevQuality);
  flushFrames(2, 60);

  if (!headerSent) reply(c, 503, "text/plain", "qxga kare alinamadi");
}

static String buildIdentityJson() {
  String ipStr = (WiFi.status() == WL_CONNECTED) ? WiFi.localIP().toString() : "";
  String ssidStr = (WiFi.status() == WL_CONNECTED) ? WiFi.SSID() : vgPrimSsid;
  return "{\"app\":\"VisionGuard\",\"firmware\":\"phase-3d\",\"device_id\":\"" + vgDeviceId +
         "\",\"mac_suffix\":\"" + vgDeviceSuffix + "\",\"mdns_host\":\"" + vgMdnsHost +
         ".local\",\"pid\":\"" + String(camPidHex) + "\",\"stream_port\":" + String(STREAM_PORT) +
         ",\"ctrl_port\":" + String(CTRL_PORT) + ",\"wifi_state\":\"" + String(vgWifiStateName(vgWifiState)) +
         "\",\"ssid\":\"" + vgJsonEscape(ssidStr) + "\",\"ip\":\"" + ipStr +
         "\",\"camera_ok\":" + String(cameraOk ? "true" : "false") + "}";
}

static String buildStatusJson() {
  String ipStr = (WiFi.status() == WL_CONNECTED) ? WiFi.localIP().toString() : "";
  String ssidStr = (WiFi.status() == WL_CONNECTED) ? WiFi.SSID() : vgPrimSsid;
  return "{\"camera_ok\":" + String(cameraOk ? "true" : "false") + ",\"rssi\":" + String(WiFi.RSSI()) +
         ",\"frames\":" + String(framesSent) + ",\"free_heap\":" + String(ESP.getFreeHeap()) +
         ",\"uptime_s\":" + String(millis() / 1000) + ",\"fb_failures\":" + String(fbFailures) +
         ",\"ctrl_port\":" + String(CTRL_PORT) + ",\"device_id\":\"" + vgDeviceId +
         "\",\"wifi_state\":\"" + String(vgWifiStateName(vgWifiState)) +
         "\",\"ssid\":\"" + vgJsonEscape(ssidStr) + "\",\"ip\":\"" + ipStr +
         "\",\"mdns_host\":\"" + vgMdnsHost + ".local\"}";
}

static String buildTelemetryJson(uint32_t nowMs) {
  String ssidStr = (WiFi.status() == WL_CONNECTED) ? WiFi.SSID() : vgPrimSsid;
  return "{\"camera_ok\":" + String(cameraOk ? "true" : "false") + ",\"rssi\":" + String(WiFi.RSSI()) +
         ",\"frames\":" + String(framesSent) + ",\"free_heap\":" + String(ESP.getFreeHeap()) +
         ",\"uptime_s\":" + String(nowMs / 1000UL) + ",\"fb_failures\":" + String(fbFailures) +
         ",\"device_id\":\"" + vgDeviceId + "\",\"wifi_state\":\"" + String(vgWifiStateName(vgWifiState)) +
         "\",\"ssid\":\"" + vgJsonEscape(ssidStr) +
         "\",\"pir\":" + pirStatusJson(nowMs) + ",\"buzzer\":" + buzzerStatusJson(nowMs) + "}";
}

static String queryParam(const String &reqLine, const char *key) {
  int sp1 = reqLine.indexOf(' ');
  int sp2 = (sp1 > 0) ? reqLine.indexOf(' ', sp1 + 1) : -1;
  String uri = (sp1 > 0 && sp2 > sp1) ? reqLine.substring(sp1 + 1, sp2) : "";
  int qpos = uri.indexOf('?');
  if (qpos < 0) return "";
  String q = uri.substring(qpos + 1);
  int start = 0;
  size_t klen = strlen(key);
  while (start < (int)q.length()) {
    int amp = q.indexOf('&', start);
    String pair = (amp < 0) ? q.substring(start) : q.substring(start, amp);
    int eq = pair.indexOf('=');
    if (eq == (int)klen && pair.startsWith(key)) {
      return pair.substring(eq + 1);
    }
    if (amp < 0) break;
    start = amp + 1;
  }
  return "";
}

static void handleBuzzerRoute(WiFiClient &c, const String &reqLine) {
  uint32_t nowMs = millis();
  buzzerService(nowMs);
  if (reqLine.startsWith("POST /buzzer/stop") || reqLine.startsWith("GET /buzzer?action=stop")) {
    buzzerStop(nowMs);
    reply(c, 200, "application/json", "{\"ok\":true,\"buzzer\":" + buzzerStatusJson(nowMs) + "}");
    return;
  }
  if (reqLine.startsWith("POST /buzzer/start")) {
    uint32_t durMs = VG_BUZZER_DEFAULT_MS;
    String msStr = queryParam(reqLine, "ms");
    if (msStr.length() > 0) {
      int parsed = 0;
      if (!parseStrictInt(msStr, parsed) || parsed < 500 || parsed > 60000) {
        reply(c, 400, "application/json", "{\"ok\":false,\"error\":\"invalid_duration\"}");
        return;
      }
      durMs = (uint32_t)parsed;
    }
    String src = queryParam(reqLine, "source");
    if (src != "manual" && src != "pir" && src != "yolo") src = "manual";
    const char *errCode = nullptr;
    if (!buzzerStart(nowMs, durMs, src.c_str(), errCode)) {
      reply(c, 409, "application/json",
            "{\"ok\":false,\"error\":\"" + String(errCode ? errCode : "buzzer_error") +
                "\",\"buzzer\":" + buzzerStatusJson(nowMs) + "}");
      return;
    }
    reply(c, 200, "application/json", "{\"ok\":true,\"buzzer\":" + buzzerStatusJson(nowMs) + "}");
    return;
  }
  if (reqLine.startsWith("GET /buzzer")) {
    reply(c, 200, "application/json", buzzerStatusJson(nowMs));
    return;
  }
  reply(c, 404, "text/plain", "yok");
}

static bool readAuthenticatedRequest(WiFiClient &c, uint32_t timeoutMs, String &reqLineOut) {
  c.setTimeout(timeoutMs >= 1000 ? (timeoutMs / 1000) : 1);
  uint32_t t0 = millis();
  while (c.connected() && !c.available() && (millis() - t0) < timeoutMs) {
    delay(2);
  }
  if (!c.available()) return false;
  reqLineOut = c.readStringUntil('\n');
  String token = "";
  int lines = 0;
  while (c.connected() && (millis() - t0) < timeoutMs && lines++ < 40) {
    String h = c.readStringUntil('\n');
    h.trim();
    if (h.length() == 0) break;
    if (h.length() > 200) { c.stop(); return false; }
    if (h.startsWith("X-VG-Token:") || h.startsWith("x-vg-token:")) {
      token = h.substring(11);
      token.trim();
    }
  }
  if (!tokenOk(token)) {
    reply(c, 401, "text/plain", "unauthorized");
    return false;
  }
  return true;
}

// Port 82: /stream'i bloke etmeyen kisa omurlu telemetri ve buzzer kontrol sunucusu
static void serviceCtrlServer() {
  if (WiFi.status() != WL_CONNECTED) return;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  WiFiClient cc = ctrlServer.accept();
#else
  WiFiClient cc = ctrlServer.available();
#endif
  if (!cc) return;
  String reqLine;
  if (readAuthenticatedRequest(cc, 350UL, reqLine)) {
    uint32_t nowMs = millis();
    pirService(nowMs);
    buzzerService(nowMs);
    if (reqLine.startsWith("GET /telemetry")) {
      reply(cc, 200, "application/json", buildTelemetryJson(nowMs));
    } else if (reqLine.startsWith("GET /identity")) {
      reply(cc, 200, "application/json", buildIdentityJson());
    } else if (reqLine.startsWith("GET /pir")) {
      reply(cc, 200, "application/json", pirStatusJson(nowMs));
    } else if (reqLine.startsWith("GET /status")) {
      reply(cc, 200, "application/json", buildStatusJson());
    } else if (reqLine.startsWith("POST /wifi/setup")) {
      reply(cc, 200, "application/json", "{\"ok\":true,\"ap_ssid\":\"" + vgSetupApSsid + "\",\"state\":\"SETUP_AP\"}");
      cc.flush();
      delay(40);
      wifiMgrTriggerSetup(millis());
    } else if (reqLine.startsWith("GET /buzzer") || reqLine.startsWith("POST /buzzer/")) {
      handleBuzzerRoute(cc, reqLine);
    } else {
      reply(cc, 404, "text/plain", "yok");
    }
  }
  cc.stop();
}

static void handleClient(WiFiClient &c) {
  String reqLine;
  if (!readAuthenticatedRequest(c, 3000UL, reqLine)) return;

  uint32_t nowMs = millis();
  pirService(nowMs);
  buzzerService(nowMs);

  if (reqLine.startsWith("GET /status")) {
    reply(c, 200, "application/json", buildStatusJson()); return;
  }
  if (reqLine.startsWith("GET /identity")) {
    reply(c, 200, "application/json", buildIdentityJson()); return;
  }
  if (reqLine.startsWith("GET /telemetry")) {
    reply(c, 200, "application/json", buildTelemetryJson(nowMs)); return;
  }
  if (reqLine.startsWith("GET /pir")) {
    reply(c, 200, "application/json", pirStatusJson(nowMs)); return;
  }
  if (reqLine.startsWith("GET /buzzer") || reqLine.startsWith("POST /buzzer/")) {
    handleBuzzerRoute(c, reqLine); return;
  }
  if (reqLine.startsWith("GET /capture_hd ") || reqLine.startsWith("GET /capture_hd?")) {
    handleCaptureHd(c); return;
  }
  if (reqLine.startsWith("GET /capture")) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) { reply(c, 503, "text/plain", "kare yok"); return; }
    c.printf("HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n", (unsigned)fb->len);
    c.write(fb->buf, fb->len); esp_camera_fb_return(fb); return;
  }
  if (reqLine.startsWith("GET /sensor ") || reqLine.startsWith("GET /sensor?")) {
    handleSensor(c, reqLine); return;
  }
  if (!reqLine.startsWith("GET /stream")) { reply(c, 404, "text/plain", "yok"); return; }

  c.print("HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n");
  uint32_t lastSend = millis();
  while (c.connected()) {
    uint32_t t = millis();
    wifiMgrService(t, STREAM_PORT, CTRL_PORT, camPidHex);
    if (wifiMgrIsSetupApActive()) break;
    pirService(t);
    buzzerService(t);
    serviceCtrlServer();
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) {
      if (++fbFailures >= FB_FAIL_REBOOT) { Serial.println("[kamera] kare alinamiyor, yeniden baslatiliyor"); ESP.restart(); }
      delay(50); continue;
    }
    fbFailures = 0;
    size_t len = fb->len;
    VgPirStatus pst = pirGetStatus(t);
    bool ok = c.printf("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n"
                       "X-VG-PIR-State: %s\r\nX-VG-PIR-Event-Id: %lu\r\nX-VG-PIR-Count: %lu\r\n"
                       "X-VG-PIR-Raw: %d\r\nX-VG-Buzzer-State: %s\r\n\r\n",
                       (unsigned)len,
                       vgPirStateName(pst.state),
                       (unsigned long)pst.eventId,
                       (unsigned long)pst.motionCount,
                       pst.rawActive ? 1 : 0,
                       vgBuzzerActive ? "active" : (vgBuzzerHwEnabled ? "off" : "hw_disabled")) > 0 &&
              c.write(fb->buf, len) == len && c.print("\r\n") > 0;
    esp_camera_fb_return(fb);
    if (!ok) break;                       // istemci gitti: kare tamponu hemen iade edildi
    framesSent++; lastSend = t;
    uint32_t minPeriod = 1000UL / MAX_FPS;
    while ((millis() - t) < minPeriod && c.connected()) {
      uint32_t sliceNow = millis();
      pirService(sliceNow);
      buzzerService(sliceNow);
      serviceCtrlServer();
      delay(5);
    }
    if (millis() - lastSend > CLIENT_IDLE_MS) break;
  }
}

void setup() {
  Serial.begin(115200);
  Serial.println("\n[VisionGuard ESP32-CAM] baslatiliyor (Phase 3D)");
  // Yeniden baslatmada buzzer her zaman ilk is olarak guvenli sessiz duruma alinir
  buzzerBegin();
  pirBegin();
  for (int i = 0; i < 3 && !cameraOk; i++) { cameraOk = initCamera(); if (!cameraOk) { camInitFailures++; delay(1000); } }
  if (!cameraOk) { Serial.println("[kamera] 3 denemede baslatilamadi; yeniden baslatiliyor"); delay(2000); ESP.restart(); }
  Serial.println("[kamera] initCamera() tamamlandi, akilli Wi-Fi yoneticisi baslatiliyor...");
  wifiMgrBegin(WIFI_SSID, WIFI_PASS, VG_TOKEN);
}

void loop() {
  uint32_t nowMs = millis();
  pirService(nowMs);
  buzzerService(nowMs);
  wifiMgrService(nowMs, STREAM_PORT, CTRL_PORT, camPidHex);
  setupPortalService(nowMs);

  if (WiFi.status() == WL_CONNECTED && vgWifiState == VG_WIFI_CONNECTED) {
    if (!httpServersStarted) {
      httpServersStarted = true;
      server.begin();
      ctrlServer.begin();
      Serial.printf("[http] kamera sunucusu port %d, telemetri sunucusu port %d uzerinde baslatildi\n",
                    STREAM_PORT, CTRL_PORT);
    }
    serviceCtrlServer();
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    WiFiClient c = server.accept();
#else
    WiFiClient c = server.available();
#endif
    if (c) { handleClient(c); c.stop(); }
  }
  delay(5);
}
