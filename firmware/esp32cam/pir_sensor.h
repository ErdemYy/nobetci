/*
 * VisionGuard ESP32-CAM - PIR Hareket Sensoru Modulu (Phase 3A)
 *
 * Varsayilan pin: GPIO13 (AI-Thinker ESP32-CAM uzerinde OV5640, PSRAM, UART0 ve kritik
 * boot strapping pinleriyle cakismayan en uygun serbest pin; microSD kullanilmadigi icin serbest).
 * Gecici sensor varsayimi: HC-SR501 (3.3V dijital OUT, aktif HIGH).
 *
 * Ozellikler:
 *   - Uzun delay() olmadan non-blocking calisma (MJPEG /stream performansini bozmaz).
 *   - Baslangic kalibrasyon (warming_up) suresi: acilistaki sahte tetikleri eler.
 *   - Yazilimsal debounce (parazit/sicrama filtresi) ve olaylar arasi cooldown.
 *   - Hareket baslangici, bitisi, olay sayaci ve tekil artan event_id takibi.
 *   - Gercekte tespit edilebilen asiri sureli takili HIGH anomalisi disinda "disconnected" uydurmaz.
 */
#pragma once

#include <Arduino.h>

#ifndef VG_PIR_ENABLED
#define VG_PIR_ENABLED        1
#endif

#ifndef VG_PIR_GPIO
#define VG_PIR_GPIO           13
#endif

#ifndef VG_PIR_ACTIVE_HIGH
#define VG_PIR_ACTIVE_HIGH    1
#endif

#ifndef VG_PIR_WARMUP_MS
#define VG_PIR_WARMUP_MS      30000UL  // 30 sn ilk kalibrasyon suresi
#endif

#ifndef VG_PIR_DEBOUNCE_MS
#define VG_PIR_DEBOUNCE_MS    150UL    // 150 ms parazit/debounce suresi
#endif

#ifndef VG_PIR_COOLDOWN_MS
#define VG_PIR_COOLDOWN_MS    5000UL   // yeni olaylar arasi en az 5 sn bekleme
#endif

#ifndef VG_PIR_STUCK_HIGH_MS
#define VG_PIR_STUCK_HIGH_MS  300000UL // 5 dk kesintisiz HIGH -> olasi baglanti/pull-up anomalisi (unknown)
#endif

enum VgPirState : uint8_t {
  VG_PIR_STATE_DISABLED   = 0,
  VG_PIR_STATE_WARMING_UP = 1,
  VG_PIR_STATE_IDLE       = 2,
  VG_PIR_STATE_MOTION     = 3,
  VG_PIR_STATE_UNKNOWN    = 4
};

struct VgPirStatus {
  bool     enabled;
  int      gpio;
  VgPirState state;
  bool     rawActive;
  bool     motionActive;
  uint32_t eventId;
  uint32_t motionCount;
  uint32_t bootMs;
  uint32_t lastMotionStartMs;
  uint32_t lastMotionEndMs;
  uint32_t lastChangeMs;
  uint32_t warmupRemainingMs;
  bool     stuckHighFault;
};

static bool     vgPirEnabled        = (VG_PIR_ENABLED != 0);
static int      vgPirGpio           = VG_PIR_GPIO;
static VgPirState vgPirState        = VG_PIR_STATE_DISABLED;
static uint32_t vgPirBootMs         = 0;
static bool     vgPirRawSample      = false;
static uint32_t vgPirRawSinceMs     = 0;
static bool     vgPirDebounced      = false;
static bool     vgPirMotionActive   = false;
static uint32_t vgPirEventId        = 0;
static uint32_t vgPirMotionCount    = 0;
static uint32_t vgPirLastStartMs    = 0;
static uint32_t vgPirLastEndMs      = 0;
static uint32_t vgPirLastChangeMs   = 0;
static bool     vgPirHasLastEvent   = false;
static bool     vgPirStuckHighFault = false;

static inline bool vgPirGpioSafe(int pin) {
  // AI-Thinker ESP32-CAM uzerinde kamera/PSRAM/Flash/UART0/kritik boot pinleriyle cakismayan pinler
  return (pin == 13 || pin == 14 || pin == 15);
}

static inline const char *vgPirStateName(VgPirState st) {
  switch (st) {
    case VG_PIR_STATE_DISABLED:   return "disabled";
    case VG_PIR_STATE_WARMING_UP: return "warming_up";
    case VG_PIR_STATE_IDLE:       return "idle";
    case VG_PIR_STATE_MOTION:     return "motion";
    case VG_PIR_STATE_UNKNOWN:    return "unknown";
    default:                      return "unknown";
  }
}

static inline bool vgPirReadActiveLevel() {
  if (!vgPirEnabled || !vgPirGpioSafe(vgPirGpio)) return false;
  int lvl = digitalRead(vgPirGpio);
  return VG_PIR_ACTIVE_HIGH ? (lvl == HIGH) : (lvl == LOW);
}

static void pirBegin() {
  vgPirBootMs = millis();
  vgPirEventId = 0;
  vgPirMotionCount = 0;
  vgPirMotionActive = false;
  vgPirDebounced = false;
  vgPirHasLastEvent = false;
  vgPirStuckHighFault = false;
  vgPirLastStartMs = 0;
  vgPirLastEndMs = 0;
  vgPirLastChangeMs = vgPirBootMs;

  if (!vgPirEnabled) {
    vgPirState = VG_PIR_STATE_DISABLED;
    Serial.println("[pir] devre disi (VG_PIR_ENABLED=0)");
    return;
  }
  if (!vgPirGpioSafe(vgPirGpio)) {
    vgPirState = VG_PIR_STATE_UNKNOWN;
    Serial.printf("[pir] UYARI: GPIO%d guvenli pin listesinde degil; PIR baslatilmadi\n", vgPirGpio);
    return;
  }
  // Harici pull-up/pull-down direncine mudahale etmemek icin yalin INPUT modu
  pinMode(vgPirGpio, INPUT);
  vgPirRawSample = vgPirReadActiveLevel();
  vgPirRawSinceMs = vgPirBootMs;
  vgPirState = (VG_PIR_WARMUP_MS > 0) ? VG_PIR_STATE_WARMING_UP : VG_PIR_STATE_IDLE;
  Serial.printf("[pir] hazirlaniyor: GPIO%d (kalibrasyon=%lu ms, debounce=%lu ms, cooldown=%lu ms)\n",
                vgPirGpio, (unsigned long)VG_PIR_WARMUP_MS,
                (unsigned long)VG_PIR_DEBOUNCE_MS, (unsigned long)VG_PIR_COOLDOWN_MS);
}

static void pirService(uint32_t nowMs) {
  if (!vgPirEnabled || vgPirState == VG_PIR_STATE_DISABLED) return;
  if (!vgPirGpioSafe(vgPirGpio)) {
    vgPirState = VG_PIR_STATE_UNKNOWN;
    return;
  }

  bool sample = vgPirReadActiveLevel();
  if (sample != vgPirRawSample) {
    vgPirRawSample = sample;
    vgPirRawSinceMs = nowMs;
  }

  // Baslangic kalibrasyon (warming_up) suresi boyunca hareket olayi uretme
  uint32_t sinceBoot = nowMs - vgPirBootMs;
  if (sinceBoot < VG_PIR_WARMUP_MS) {
    vgPirState = VG_PIR_STATE_WARMING_UP;
    vgPirMotionActive = false;
    return;
  }

  // Kalibrasyondan yeni cikildiysa baslangic durumunu temizle
  if (vgPirState == VG_PIR_STATE_WARMING_UP) {
    vgPirDebounced = false;
    vgPirMotionActive = false;
    vgPirState = VG_PIR_STATE_IDLE;
    vgPirRawSinceMs = nowMs;
    Serial.printf("[pir] kalibrasyon tamamlandi (GPIO%d)\n", vgPirGpio);
  }

  // Debounce: sinyal en az VG_PIR_DEBOUNCE_MS boyunca kararli olmali
  if (vgPirRawSample != vgPirDebounced && (nowMs - vgPirRawSinceMs) >= VG_PIR_DEBOUNCE_MS) {
    vgPirDebounced = vgPirRawSample;
    vgPirLastChangeMs = nowMs;
  }

  // Takili HIGH tespiti (or. bagli olmayan pinin kart pull-up'i ile uzun sure HIGH kalmasi)
  if (vgPirStuckHighFault) {
    if (!vgPirDebounced) {
      vgPirStuckHighFault = false;
      vgPirState = VG_PIR_STATE_IDLE;
    }
    return;
  }
  if (vgPirDebounced && (nowMs - vgPirRawSinceMs) >= VG_PIR_STUCK_HIGH_MS) {
    vgPirStuckHighFault = true;
    vgPirMotionActive = false;
    vgPirState = VG_PIR_STATE_UNKNOWN;
    Serial.printf("[pir] UYARI: GPIO%d %lu sn boyunca kesintisiz aktif; durum unknown\n",
                  vgPirGpio, (unsigned long)(VG_PIR_STUCK_HIGH_MS / 1000UL));
    return;
  }

  // Hareket baslangici ve bitisi + cooldown korumasi
  if (vgPirDebounced) {
    if (!vgPirMotionActive) {
      bool cooldownOk = !vgPirHasLastEvent || ((nowMs - vgPirLastStartMs) >= VG_PIR_COOLDOWN_MS);
      if (cooldownOk) {
        vgPirMotionActive = true;
        vgPirEventId++;
        vgPirMotionCount++;
        vgPirLastStartMs = nowMs;
        vgPirHasLastEvent = true;
        vgPirState = VG_PIR_STATE_MOTION;
        Serial.printf("[pir] hareket basladi: event_id=%lu toplam=%lu\n",
                      (unsigned long)vgPirEventId, (unsigned long)vgPirMotionCount);
      }
    }
  } else {
    if (vgPirMotionActive) {
      vgPirMotionActive = false;
      vgPirLastEndMs = nowMs;
      vgPirState = VG_PIR_STATE_IDLE;
      Serial.printf("[pir] hareket bitti: event_id=%lu sure=%lu ms\n",
                    (unsigned long)vgPirEventId, (unsigned long)(nowMs - vgPirLastStartMs));
    } else if (!vgPirStuckHighFault) {
      vgPirState = VG_PIR_STATE_IDLE;
    }
  }
}

static VgPirStatus pirGetStatus(uint32_t nowMs) {
  VgPirStatus st = {};
  st.enabled = vgPirEnabled;
  st.gpio = vgPirGpio;
  st.state = vgPirState;
  st.rawActive = vgPirRawSample;
  st.motionActive = vgPirMotionActive;
  st.eventId = vgPirEventId;
  st.motionCount = vgPirMotionCount;
  st.bootMs = vgPirBootMs;
  st.lastMotionStartMs = vgPirLastStartMs;
  st.lastMotionEndMs = vgPirLastEndMs;
  st.lastChangeMs = vgPirLastChangeMs;
  st.stuckHighFault = vgPirStuckHighFault;
  uint32_t sinceBoot = nowMs - vgPirBootMs;
  st.warmupRemainingMs = (vgPirEnabled && sinceBoot < VG_PIR_WARMUP_MS) ? (VG_PIR_WARMUP_MS - sinceBoot) : 0;
  return st;
}

static String pirStatusJson(uint32_t nowMs) {
  VgPirStatus st = pirGetStatus(nowMs);
  long lastAgeMs = vgPirHasLastEvent ? (long)(nowMs - st.lastMotionStartMs) : -1L;
  char buf[320];
  snprintf(
      buf, sizeof(buf),
      "{\"enabled\":%s,\"gpio\":%d,\"state\":\"%s\",\"raw_high\":%s,\"motion_active\":%s,"
      "\"event_id\":%lu,\"motion_count\":%lu,\"warmup_remaining_ms\":%lu,"
      "\"last_motion_age_ms\":%ld,\"debounce_ms\":%lu,\"cooldown_ms\":%lu,\"stuck_high_fault\":%s}",
      st.enabled ? "true" : "false",
      st.gpio,
      vgPirStateName(st.state),
      st.rawActive ? "true" : "false",
      st.motionActive ? "true" : "false",
      (unsigned long)st.eventId,
      (unsigned long)st.motionCount,
      (unsigned long)st.warmupRemainingMs,
      lastAgeMs,
      (unsigned long)VG_PIR_DEBOUNCE_MS,
      (unsigned long)VG_PIR_COOLDOWN_MS,
      st.stuckHighFault ? "true" : "false");
  return String(buf);
}
