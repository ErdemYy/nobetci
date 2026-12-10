/*
 * VisionGuard ESP32-CAM - Buzzer Kontrol Modulu (Phase 3A Yazilim Altyapisi / Phase 3B Donanim)
 *
 * GUVENLIK KILIDI:
 *   VG_BUZZER_HARDWARE_ENABLED varsayilan olarak 0'dir!
 *   Buzzer modeli (aktif/pasif), besleme gerilimi, akim gereksinimi ve transistor/MOSFET surucu
 *   devresi Phase 3B'de fiziksel olarak dogrulanmadan GPIO14 cikisi ETKINLESTIRILMEZ ve surulmez.
 *
 * Ozellikler:
 *   - Yeniden baslatmada her zaman SESSIZ baslar (varsayilan KAPALI).
 *   - Uzun delay() icermez; buzzerService() sure sinirini non-blocking denetler.
 *   - Azami calisma suresi (VG_BUZZER_MAX_DURATION_MS) ve tekrar bekleme (cooldown) korumasi.
 *   - Devre disi birakildiginda veya sure doldugunda cikis guvenli pasif seviyeye cekilir.
 */
#pragma once

#include <Arduino.h>

#ifndef VG_BUZZER_HARDWARE_ENABLED
#define VG_BUZZER_HARDWARE_ENABLED 0  // Phase 3B donanim dogrulamasina kadar KİLİTLİ (KAPALI)
#endif

#ifndef VG_BUZZER_GPIO
#define VG_BUZZER_GPIO             14 // Aday pin (kamera/PSRAM/UART0 ile cakismaz)
#endif

#ifndef VG_BUZZER_ACTIVE_HIGH
#define VG_BUZZER_ACTIVE_HIGH      1  // NPN/MOSFET low-side surucu icin aktif HIGH
#endif

#ifndef VG_BUZZER_DEFAULT_MS
#define VG_BUZZER_DEFAULT_MS       2000UL // Phase 3B varsayilan kontrollu alarm suresi (2 sn)
#endif

#ifndef VG_BUZZER_MAX_MS
#define VG_BUZZER_MAX_MS           15000UL // Kesin ust sinir: alarm asla takili kalmaz
#endif

#ifndef VG_BUZZER_COOLDOWN_MS
#define VG_BUZZER_COOLDOWN_MS      10000UL
#endif

static bool     vgBuzzerHwEnabled   = (VG_BUZZER_HARDWARE_ENABLED != 0);
static int      vgBuzzerGpio        = VG_BUZZER_GPIO;
static bool     vgBuzzerActive      = false;
static uint32_t vgBuzzerStartMs     = 0;
static uint32_t vgBuzzerDurationMs  = 0;
static uint32_t vgBuzzerLastStopMs  = 0;
static bool     vgBuzzerHasStopped  = false;
static char     vgBuzzerSource[24]  = "none";

static inline bool vgBuzzerPinSafe(int pin) {
  return (pin == 14 || pin == 15 || pin == 13) && (pin != VG_PIR_GPIO);
}

static inline void vgBuzzerWritePassive() {
#if VG_BUZZER_HARDWARE_ENABLED
  if (vgBuzzerHwEnabled && vgBuzzerPinSafe(vgBuzzerGpio)) {
    digitalWrite(vgBuzzerGpio, VG_BUZZER_ACTIVE_HIGH ? LOW : HIGH);
  }
#endif
}

static inline void vgBuzzerWriteActive() {
#if VG_BUZZER_HARDWARE_ENABLED
  if (vgBuzzerHwEnabled && vgBuzzerPinSafe(vgBuzzerGpio)) {
    digitalWrite(vgBuzzerGpio, VG_BUZZER_ACTIVE_HIGH ? HIGH : LOW);
  }
#endif
}

static void buzzerBegin() {
  vgBuzzerActive = false;
  vgBuzzerStartMs = 0;
  vgBuzzerDurationMs = 0;
  vgBuzzerHasStopped = false;
  strlcpy(vgBuzzerSource, "none", sizeof(vgBuzzerSource));
#if VG_BUZZER_HARDWARE_ENABLED
  if (vgBuzzerHwEnabled && vgBuzzerPinSafe(vgBuzzerGpio)) {
    // Glitch onlemek icin once dahili pull-down/pull-up ve pasif seviye yazilir, sonra OUTPUT yapilir
    pinMode(vgBuzzerGpio, VG_BUZZER_ACTIVE_HIGH ? INPUT_PULLDOWN : INPUT_PULLUP);
    vgBuzzerWritePassive();
    pinMode(vgBuzzerGpio, OUTPUT);
    vgBuzzerWritePassive();
    Serial.printf("[buzzer] donanim etkin (GPIO%d, active_high=%d, default=%lu ms, baslangic=SESSIZ)\n",
                  vgBuzzerGpio, (int)VG_BUZZER_ACTIVE_HIGH, (unsigned long)VG_BUZZER_DEFAULT_MS);
    return;
  }
#endif
  vgBuzzerHwEnabled = false;
  Serial.printf("[buzzer] yazilim altyapisi hazir; donanim kilidi KAPALI (GPIO%d surulmuyor)\n", vgBuzzerGpio);
}

static void buzzerStop(uint32_t nowMs) {
  if (vgBuzzerActive) {
    vgBuzzerActive = false;
    vgBuzzerLastStopMs = nowMs;
    vgBuzzerHasStopped = true;
    Serial.println("[buzzer] durduruldu (pasif)");
  }
  vgBuzzerWritePassive();
}

static void buzzerService(uint32_t nowMs) {
  if (!vgBuzzerActive) return;
  if (!vgBuzzerHwEnabled || (nowMs - vgBuzzerStartMs) >= vgBuzzerDurationMs) {
    buzzerStop(nowMs);
  }
}

static bool buzzerStart(uint32_t nowMs, uint32_t requestedMs, const char *source, const char *&errCode) {
  errCode = nullptr;
  if (!vgBuzzerHwEnabled) {
    errCode = "buzzer_hardware_disabled";
    return false;
  }
  if (!vgBuzzerPinSafe(vgBuzzerGpio)) {
    errCode = "invalid_gpio";
    return false;
  }
  if (!vgBuzzerActive && vgBuzzerHasStopped && (nowMs - vgBuzzerLastStopMs) < VG_BUZZER_COOLDOWN_MS) {
    errCode = "cooldown_active";
    return false;
  }
  uint32_t dur = requestedMs ? requestedMs : VG_BUZZER_DEFAULT_MS;
  if (dur < 500UL) dur = 500UL;
  if (dur > VG_BUZZER_MAX_MS) dur = VG_BUZZER_MAX_MS;

  vgBuzzerDurationMs = dur;
  vgBuzzerStartMs = nowMs;
  vgBuzzerActive = true;
  strlcpy(vgBuzzerSource, (source && source[0]) ? source : "manual", sizeof(vgBuzzerSource));
  vgBuzzerWriteActive();
  Serial.printf("[buzzer] baslatildi: kaynak=%s sure=%lu ms\n", vgBuzzerSource, (unsigned long)dur);
  return true;
}

static String buzzerStatusJson(uint32_t nowMs) {
  uint32_t remMs = 0;
  if (vgBuzzerActive) {
    uint32_t elapsed = nowMs - vgBuzzerStartMs;
    remMs = (elapsed < vgBuzzerDurationMs) ? (vgBuzzerDurationMs - elapsed) : 0;
  }
  uint32_t cdRemMs = 0;
  if (!vgBuzzerActive && vgBuzzerHasStopped) {
    uint32_t sinceStop = nowMs - vgBuzzerLastStopMs;
    if (sinceStop < VG_BUZZER_COOLDOWN_MS) cdRemMs = VG_BUZZER_COOLDOWN_MS - sinceStop;
  }
  char buf[280];
  snprintf(
      buf, sizeof(buf),
      "{\"hardware_enabled\":%s,\"gpio\":%d,\"active\":%s,\"source\":\"%s\","
      "\"remaining_ms\":%lu,\"max_duration_ms\":%lu,\"cooldown_ms\":%lu,\"cooldown_remaining_ms\":%lu}",
      vgBuzzerHwEnabled ? "true" : "false",
      vgBuzzerGpio,
      vgBuzzerActive ? "true" : "false",
      vgBuzzerSource,
      (unsigned long)remMs,
      (unsigned long)VG_BUZZER_MAX_MS,
      (unsigned long)VG_BUZZER_COOLDOWN_MS,
      (unsigned long)cdRemMs);
  return String(buf);
}
