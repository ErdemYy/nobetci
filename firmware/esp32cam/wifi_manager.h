/*
 * VisionGuard ESP32-CAM - Akilli Wi-Fi Yoneticisi ve NVS Kalici Depolama (Phase 3D)
 *
 * Durum Makinesi (9 durum):
 *   BOOT -> CONNECTING -> CONNECTED
 *                      -> RECONNECTING (kontrollu geri cekilme; surekli yeniden baslatma YOK)
 *                      -> SETUP_REQUIRED -> SETUP_AP (VisionGuard-Setup-XXXX, WPA2, 5 dk sinirli)
 *                                        -> APPLYING_CREDENTIALS -> CONNECTED (NVS kayit + AP kapat)
 *                                                                -> CONNECTION_FAILED -> ROLLBACK
 *
 * Guvenlik:
 *   - Setup AP yalnizca kurtarma/yetkili tetikleme aninda acilir; normal Wi-Fi calisirken KAPALIDIR.
 *   - WPA2 AP parolasi (12 karakter) ve 8 karakterli Sahip Kurulum Kodu, cihazin 48 karakterli
 *     VG_TOKEN'i + donanim eFuse MAC'i uzerinden SHA-256 ile benzersiz turetilir (sabit parola YOK).
 *   - Wi-Fi parolalari ve VG_TOKEN seri porta veya HTTP API yanitlarina ASLA yazilmaz.
 *   - NVS (Preferences) standart flash'ta donanimsal NVS sifrelemesi etkin degilse fiziksel
 *     flash okumasina karsi sifreli varsayilmaz (raporda acikca belgelenir).
 *   - GPIO13 (PIR) ve GPIO14 (Buzzer) kurulum dugmesi icin ASLA kullanilmaz.
 */
#pragma once

#include <Arduino.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFi.h>
#include <esp_mac.h>
#include "mbedtls/sha256.h"

#ifndef VG_WIFI_CONNECT_ATTEMPT_MS
#define VG_WIFI_CONNECT_ATTEMPT_MS   12000UL   // tek baglanti denemesi zaman asimi
#endif

#ifndef VG_WIFI_BOOT_MAX_RETRIES
#define VG_WIFI_BOOT_MAX_RETRIES     3         // acilista 3 deneme basarisizsa kurulum moduna gec
#endif

#ifndef VG_WIFI_LOST_TO_SETUP_MS
#define VG_WIFI_LOST_TO_SETUP_MS     120000UL  // 2 dk baglanti donmezse gecici kurulum AP ac
#endif

#ifndef VG_SETUP_AP_TIMEOUT_MS
#define VG_SETUP_AP_TIMEOUT_MS       300000UL  // 5 dk kurulum penceresi (kalici acik AP YOK)
#endif

#ifndef VG_SETUP_APPLY_TIMEOUT_MS
#define VG_SETUP_APPLY_TIMEOUT_MS    15000UL   // yeni ag test suresi
#endif

#ifndef VG_SETUP_MAX_PIN_FAILS
#define VG_SETUP_MAX_PIN_FAILS       5         // 5 hatali sahip kodu -> gecici kilit
#endif

#ifndef VG_SETUP_PIN_LOCKOUT_MS
#define VG_SETUP_PIN_LOCKOUT_MS      60000UL
#endif

enum VgWifiState : uint8_t {
  VG_WIFI_BOOT                 = 0,
  VG_WIFI_CONNECTING           = 1,
  VG_WIFI_CONNECTED            = 2,
  VG_WIFI_RECONNECTING         = 3,
  VG_WIFI_SETUP_REQUIRED       = 4,
  VG_WIFI_SETUP_AP             = 5,
  VG_WIFI_APPLYING_CREDENTIALS = 6,
  VG_WIFI_CONNECTION_FAILED    = 7,
  VG_WIFI_ROLLBACK             = 8
};

static inline const char *vgWifiStateName(VgWifiState st) {
  switch (st) {
    case VG_WIFI_BOOT:                 return "BOOT";
    case VG_WIFI_CONNECTING:           return "CONNECTING";
    case VG_WIFI_CONNECTED:            return "CONNECTED";
    case VG_WIFI_RECONNECTING:         return "RECONNECTING";
    case VG_WIFI_SETUP_REQUIRED:       return "SETUP_REQUIRED";
    case VG_WIFI_SETUP_AP:             return "SETUP_AP";
    case VG_WIFI_APPLYING_CREDENTIALS: return "APPLYING_CREDENTIALS";
    case VG_WIFI_CONNECTION_FAILED:    return "CONNECTION_FAILED";
    case VG_WIFI_ROLLBACK:             return "ROLLBACK";
    default:                           return "BOOT";
  }
}

static Preferences vgWifiPrefs;
static VgWifiState vgWifiState = VG_WIFI_BOOT;
static bool vgWifiMdnsStarted = false;
static bool vgWifiEverConnected = false;
static bool vgWifiNvsLoaded = false;

static String vgDeviceSuffix = "0000";       // son 4 MAC hex (orn. 3000)
static String vgDeviceId = "vg-0000";        // orn. vg-3000
static String vgMdnsHost = "visionguard-0000";
static String vgSetupApSsid = "VisionGuard-Setup-0000";
static String vgSetupApPass = "";            // benzersiz 12 karakterli WPA2 parola (asla loglanmaz)
static String vgSetupOwnerPin = "";          // benzersiz 8 karakterli sahip kurulum kodu (asla loglanmaz)

// Kayitli aglar (parolalar yalniz RAM/NVS icinde, asla log/API disina cikmaz)
static String vgPrimSsid = "";
static String vgPrimPass = "";
static String vgPrevSsid = "";
static String vgPrevPass = "";

// Gecici test/uygulama aday agi
static String vgCandSsid = "";
static String vgCandPass = "";
static String vgLastWifiError = "";

// Zamanlayicilar ve geri cekilme sayaclari
static uint32_t vgWifiStateSinceMs = 0;
static uint32_t vgWifiLostSinceMs = 0;
static uint32_t vgWifiAttemptStartMs = 0;
static uint32_t vgWifiNextRetryMs = 0;
static uint32_t vgSetupApStartMs = 0;
static uint32_t vgApCloseAtMs = 0;
static uint8_t  vgWifiRetryCount = 0;
static uint8_t  vgSetupPinFails = 0;
static uint32_t vgSetupPinLockUntilMs = 0;

static void vgDeriveSecretCode(const char *token, const String &macUpper, const char *purpose, int outLen, String &out) {
  static const char ALPH[] = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"; // okunabilir, 0/O/1/I karismaz
  String msg = String(token ? token : "") + ":" + macUpper + ":" + String(purpose);
  uint8_t digest[32];
  mbedtls_sha256_context ctx;
  mbedtls_sha256_init(&ctx);
  mbedtls_sha256_starts(&ctx, 0);
  mbedtls_sha256_update(&ctx, (const unsigned char *)msg.c_str(), msg.length());
  mbedtls_sha256_finish(&ctx, digest);
  mbedtls_sha256_free(&ctx);

  out = "";
  out.reserve(outLen);
  for (int i = 0; i < outLen && i < 32; i++) {
    out += ALPH[digest[i] & 0x1F];
  }
}

static bool vgConstTimeEquals(const String &a, const String &b) {
  if (a.length() != b.length() || a.length() == 0) return false;
  uint8_t d = 0;
  for (size_t i = 0; i < a.length(); i++) {
    d |= (uint8_t)(a[i] ^ b[i]);
  }
  return d == 0;
}

static void vgSetWifiState(VgWifiState next, uint32_t nowMs) {
  if (vgWifiState != next) {
    Serial.printf("[wifi-mgr] durum: %s -> %s\n", vgWifiStateName(vgWifiState), vgWifiStateName(next));
    vgWifiState = next;
    vgWifiStateSinceMs = nowMs;
  }
}

static void vgLoadNvsOrBootstrap(const char *defaultSsid, const char *defaultPass) {
  vgWifiPrefs.begin("vg_wifi", false);
  vgPrimSsid = vgWifiPrefs.getString("prim_ssid", "");
  vgPrimPass = vgWifiPrefs.getString("prim_pass", "");
  vgPrevSsid = vgWifiPrefs.getString("prev_ssid", "");
  vgPrevPass = vgWifiPrefs.getString("prev_pass", "");
  vgWifiNvsLoaded = (vgPrimSsid.length() > 0);

  // Ilk acilista NVS bossa secrets.h icindeki mevcut ag (orn. Erdem iPhone) baslangic olarak alinir
  if (!vgWifiNvsLoaded && defaultSsid && defaultSsid[0] != '\0') {
    vgPrimSsid = String(defaultSsid);
    vgPrimPass = String(defaultPass ? defaultPass : "");
    vgWifiPrefs.putString("prim_ssid", vgPrimSsid);
    vgWifiPrefs.putString("prim_pass", vgPrimPass);
    vgWifiNvsLoaded = true;
    Serial.printf("[wifi-mgr] NVS baslangic agi yuklendi (SSID=%s)\n", vgPrimSsid.c_str());
  } else if (vgWifiNvsLoaded) {
    Serial.printf("[wifi-mgr] NVS kayitli ag yuklendi (SSID=%s, yedek=%s)\n",
                  vgPrimSsid.c_str(), vgPrevSsid.length() ? vgPrevSsid.c_str() : "yok");
  }
  vgWifiPrefs.end();
}

static void vgSaveCredentialsToNvs(const String &newSsid, const String &newPass) {
  if (vgPrimSsid.length() > 0 && vgPrimSsid != newSsid) {
    vgPrevSsid = vgPrimSsid;
    vgPrevPass = vgPrimPass;
  }
  vgPrimSsid = newSsid;
  vgPrimPass = newPass;

  vgWifiPrefs.begin("vg_wifi", false);
  vgWifiPrefs.putString("prim_ssid", vgPrimSsid);
  vgWifiPrefs.putString("prim_pass", vgPrimPass);
  if (vgPrevSsid.length() > 0) {
    vgWifiPrefs.putString("prev_ssid", vgPrevSsid);
    vgWifiPrefs.putString("prev_pass", vgPrevPass);
  }
  vgWifiPrefs.end();
  vgWifiNvsLoaded = true;
  Serial.printf("[wifi-mgr] NVS guncellendi (yeni SSID=%s, rollback=%s)\n",
                vgPrimSsid.c_str(), vgPrevSsid.length() ? vgPrevSsid.c_str() : "yok");
}

static void vgStartMdnsIfNeeded(uint16_t streamPort, uint16_t ctrlPort, const char *pidHex) {
  if (vgWifiMdnsStarted || WiFi.status() != WL_CONNECTED) return;
  if (MDNS.begin(vgMdnsHost.c_str())) {
    MDNS.addService("visionguard", "tcp", streamPort);
    MDNS.addServiceTxt("visionguard", "tcp", "id", vgDeviceId.c_str());
    MDNS.addServiceTxt("visionguard", "tcp", "ver", "3d");
    MDNS.addServiceTxt("visionguard", "tcp", "ctrl", String(ctrlPort).c_str());
    MDNS.addServiceTxt("visionguard", "tcp", "pid", pidHex ? pidHex : "0x5640");
    vgWifiMdnsStarted = true;
    Serial.printf("[mdns] yayin basladi: %s.local (_visionguard._tcp:%u)\n",
                  vgMdnsHost.c_str(), (unsigned)streamPort);
  }
}

static void vgStopMdns() {
  if (vgWifiMdnsStarted) {
    MDNS.end();
    vgWifiMdnsStarted = false;
  }
}

static void vgStartStaConnect(const String &ssid, const String &pass, uint32_t nowMs) {
  if (ssid.length() == 0) {
    vgSetWifiState(VG_WIFI_SETUP_REQUIRED, nowMs);
    return;
  }
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(false); // geri cekilme ve durum gecisini biz yonetiyoruz
  WiFi.disconnect(false);
  if (pass.length() > 0) {
    WiFi.begin(ssid.c_str(), pass.c_str());
  } else {
    WiFi.begin(ssid.c_str());
  }
  vgWifiAttemptStartMs = nowMs;
  Serial.printf("[wifi-mgr] baglaniyor (SSID=%s, deneme=%u)...\n", ssid.c_str(), (unsigned)(vgWifiRetryCount + 1));
}

static void vgEnterSetupAp(uint32_t nowMs) {
  vgStopMdns();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_AP_STA); // tarama ve test-baglantisi icin AP+STA
  IPAddress apIp(192, 168, 4, 1), gw(192, 168, 4, 1), mask(255, 255, 255, 0);
  WiFi.softAPConfig(apIp, gw, mask);
  // WPA2-PSK (sabit parola YOK; benzersiz turetilmis 12 karakterli parola)
  bool ok = WiFi.softAP(vgSetupApSsid.c_str(), vgSetupApPass.c_str(), 6, 0, 2);
  vgSetupApStartMs = nowMs;
  vgApCloseAtMs = 0;
  vgSetWifiState(VG_WIFI_SETUP_AP, nowMs);
  Serial.printf("[wifi-mgr] kurulum AP %s: SSID=%s IP=192.168.4.1 (sure=%lu sn, parola loglanmaz)\n",
                ok ? "basladi" : "HATA", vgSetupApSsid.c_str(), (unsigned long)(VG_SETUP_AP_TIMEOUT_MS / 1000UL));
}

static void vgLeaveSetupApToSta(uint32_t nowMs) {
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
  vgApCloseAtMs = 0;
  Serial.println("[wifi-mgr] kurulum AP kapatildi (yalniz WIFI_STA)");
}

static bool vgVerifyOwnerPin(const String &sentPin, uint32_t nowMs, String &errOut) {
  if (vgSetupPinLockUntilMs && (int32_t)(vgSetupPinLockUntilMs - nowMs) > 0) {
    errOut = "Cok fazla hatali sahip kodu; 60 sn bekleyin";
    return false;
  }
  String norm = sentPin;
  norm.trim();
  norm.toUpperCase();
  if (!vgConstTimeEquals(norm, vgSetupOwnerPin)) {
    vgSetupPinFails++;
    if (vgSetupPinFails >= VG_SETUP_MAX_PIN_FAILS) {
      vgSetupPinLockUntilMs = nowMs + VG_SETUP_PIN_LOCKOUT_MS;
      vgSetupPinFails = 0;
      errOut = "Cok fazla hatali sahip kodu; 60 sn kilitlendi";
    } else {
      errOut = "Sahip kurulum kodu gecersiz";
    }
    return false;
  }
  vgSetupPinFails = 0;
  vgSetupPinLockUntilMs = 0;
  return true;
}

static void wifiMgrBegin(const char *defaultSsid, const char *defaultPass, const char *vgToken) {
  uint32_t nowMs = millis();
  vgWifiState = VG_WIFI_BOOT;
  vgWifiStateSinceMs = nowMs;

  WiFi.mode(WIFI_STA);
  // Arduino-ESP32 Core 3.x'te WiFi.macAddress() STA tam baslamadan 00:00:00:00:00:00 donebilir.
  // Donanim eFuse fabrika MAC'ini dogrudan esp_efuse_mac_get_default() ile kesin okuyoruz.
  uint8_t efuseMac[6] = {0};
  esp_efuse_mac_get_default(efuseMac);
  char macBuf[18];
  snprintf(macBuf, sizeof(macBuf), "%02X:%02X:%02X:%02X:%02X:%02X",
           efuseMac[0], efuseMac[1], efuseMac[2], efuseMac[3], efuseMac[4], efuseMac[5]);
  String mac = String(macBuf); // "68:09:47:60:30:00"
  mac.toUpperCase();
  String compact = mac;
  compact.replace(":", "");
  if (compact.length() >= 4) {
    vgDeviceSuffix = compact.substring(compact.length() - 4);
  }
  String sufLow = vgDeviceSuffix;
  sufLow.toLowerCase();
  vgDeviceId = "vg-" + sufLow;
  vgMdnsHost = "visionguard-" + sufLow;
  vgSetupApSsid = "VisionGuard-Setup-" + vgDeviceSuffix;

  vgDeriveSecretCode(vgToken, mac, "vg-setup-ap-v1", 12, vgSetupApPass);
  vgDeriveSecretCode(vgToken, mac, "vg-setup-pin-v1", 8, vgSetupOwnerPin);

#ifdef VG_SETUP_AP_SSID
  if (VG_SETUP_AP_SSID[0] != '\0') {
    vgSetupApSsid = String(VG_SETUP_AP_SSID);
  }
#endif
#ifdef VG_SETUP_AP_PASS
  if (strlen(VG_SETUP_AP_PASS) >= 8) {
    vgSetupApPass = String(VG_SETUP_AP_PASS);
  }
#endif
#ifdef VG_SETUP_OWNER_PIN
  if (VG_SETUP_OWNER_PIN[0] != '\0') {
    vgSetupOwnerPin = String(VG_SETUP_OWNER_PIN);
    vgSetupOwnerPin.trim();
    vgSetupOwnerPin.toUpperCase();
  }
#endif

  Serial.printf("[wifi-mgr] cihaz kimligi=%s mDNS=%s.local AP=%s\n",
                vgDeviceId.c_str(), vgMdnsHost.c_str(), vgSetupApSsid.c_str());

  vgLoadNvsOrBootstrap(defaultSsid, defaultPass);
  vgWifiRetryCount = 0;
  vgWifiLostSinceMs = nowMs;
  if (vgPrimSsid.length() > 0) {
    vgSetWifiState(VG_WIFI_CONNECTING, nowMs);
    vgStartStaConnect(vgPrimSsid, vgPrimPass, nowMs);
  } else {
    vgSetWifiState(VG_WIFI_SETUP_REQUIRED, nowMs);
  }
}

static void wifiMgrTriggerSetup(uint32_t nowMs) {
  if (vgWifiState != VG_WIFI_SETUP_AP && vgWifiState != VG_WIFI_APPLYING_CREDENTIALS) {
    vgEnterSetupAp(nowMs);
  }
}

static bool wifiMgrRequestApply(const String &ssid, const String &pass, uint32_t nowMs) {
  if (ssid.length() == 0 || ssid.length() > 32 || pass.length() > 63) return false;
  vgCandSsid = ssid;
  vgCandPass = pass;
  vgLastWifiError = "";
  vgSetWifiState(VG_WIFI_APPLYING_CREDENTIALS, nowMs);
  vgStartStaConnect(vgCandSsid, vgCandPass, nowMs);
  return true;
}

static void wifiMgrRequestRollback(uint32_t nowMs) {
  vgSetWifiState(VG_WIFI_ROLLBACK, nowMs);
  String targetSsid = vgPrimSsid.length() ? vgPrimSsid : vgPrevSsid;
  String targetPass = vgPrimSsid.length() ? vgPrimPass : vgPrevPass;
  vgLeaveSetupApToSta(nowMs);
  vgWifiRetryCount = 0;
  vgWifiLostSinceMs = nowMs;
  if (targetSsid.length() > 0) {
    vgSetWifiState(VG_WIFI_RECONNECTING, nowMs);
    vgStartStaConnect(targetSsid, targetPass, nowMs);
  } else {
    vgSetWifiState(VG_WIFI_SETUP_REQUIRED, nowMs);
  }
}

static uint32_t vgBackoffMs(uint8_t retries) {
  // Kontrollu geri cekilme: 5s -> 10s -> 20s -> 30s (tavan)
  if (retries == 0) return 5000UL;
  if (retries == 1) return 10000UL;
  if (retries == 2) return 20000UL;
  return 30000UL;
}

static void wifiMgrService(uint32_t nowMs, uint16_t streamPort, uint16_t ctrlPort, const char *pidHex) {
  wl_status_t st = WiFi.status();

  // Basarili yeni kurulumdan sonra gecici AP'yi kisa gecikmeyle kapat (telefon sonucu okusun)
  if (vgApCloseAtMs && (int32_t)(nowMs - vgApCloseAtMs) >= 0) {
    vgLeaveSetupApToSta(nowMs);
    vgStartMdnsIfNeeded(streamPort, ctrlPort, pidHex);
  }

  switch (vgWifiState) {
    case VG_WIFI_BOOT:
      vgSetWifiState(vgPrimSsid.length() ? VG_WIFI_CONNECTING : VG_WIFI_SETUP_REQUIRED, nowMs);
      break;

    case VG_WIFI_CONNECTING:
      if (st == WL_CONNECTED) {
        vgWifiEverConnected = true;
        vgWifiRetryCount = 0;
        vgWifiLostSinceMs = 0;
        vgLastWifiError = "";
        vgSetWifiState(VG_WIFI_CONNECTED, nowMs);
        Serial.printf("[wifi-mgr] baglandi: SSID=%s IP=%s RSSI=%d dBm\n",
                      WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.RSSI());
        vgStartMdnsIfNeeded(streamPort, ctrlPort, pidHex);
      } else if ((nowMs - vgWifiAttemptStartMs) >= VG_WIFI_CONNECT_ATTEMPT_MS) {
        vgWifiRetryCount++;
        if (vgWifiRetryCount >= VG_WIFI_BOOT_MAX_RETRIES) {
          vgLastWifiError = (st == WL_NO_SSID_AVAIL) ? "2.4 GHz ag bulunamadi" : "Baglanti kurulamadi";
          vgSetWifiState(VG_WIFI_SETUP_REQUIRED, nowMs);
        } else {
          vgStartStaConnect(vgPrimSsid, vgPrimPass, nowMs);
        }
      }
      break;

    case VG_WIFI_CONNECTED:
      if (st != WL_CONNECTED) {
        vgStopMdns();
        vgWifiLostSinceMs = nowMs;
        vgWifiRetryCount = 0;
        vgWifiNextRetryMs = nowMs + vgBackoffMs(0);
        vgSetWifiState(VG_WIFI_RECONNECTING, nowMs);
        Serial.println("[wifi-mgr] baglanti koptu; kontrollu yeniden baglanma basliyor");
      }
      break;

    case VG_WIFI_RECONNECTING:
      if (st == WL_CONNECTED) {
        vgWifiEverConnected = true;
        vgWifiRetryCount = 0;
        vgWifiLostSinceMs = 0;
        vgLastWifiError = "";
        vgSetWifiState(VG_WIFI_CONNECTED, nowMs);
        Serial.printf("[wifi-mgr] yeniden baglandi: IP=%s RSSI=%d dBm\n",
                      WiFi.localIP().toString().c_str(), WiFi.RSSI());
        vgStartMdnsIfNeeded(streamPort, ctrlPort, pidHex);
      } else if (vgWifiLostSinceMs && (nowMs - vgWifiLostSinceMs) >= VG_WIFI_LOST_TO_SETUP_MS) {
        vgLastWifiError = "Kayitli ag uzun suredir ulasilamiyor";
        vgSetWifiState(VG_WIFI_SETUP_REQUIRED, nowMs);
      } else if ((int32_t)(nowMs - vgWifiNextRetryMs) >= 0) {
        vgStartStaConnect(vgPrimSsid, vgPrimPass, nowMs);
        vgWifiRetryCount++;
        vgWifiNextRetryMs = nowMs + vgBackoffMs(vgWifiRetryCount);
      }
      break;

    case VG_WIFI_SETUP_REQUIRED:
      vgEnterSetupAp(nowMs);
      break;

    case VG_WIFI_SETUP_AP:
      // Kurulum AP kalici acik kalmaz: sure dolunca guvenle STA geri cekilmeye doner
      if ((nowMs - vgSetupApStartMs) >= VG_SETUP_AP_TIMEOUT_MS) {
        Serial.println("[wifi-mgr] kurulum suresi doldu; AP kapatiliyor, kayitli ag tekrar denenecek");
        vgLeaveSetupApToSta(nowMs);
        vgWifiRetryCount = 0;
        vgWifiLostSinceMs = nowMs;
        vgWifiNextRetryMs = nowMs + 5000UL;
        vgSetWifiState(VG_WIFI_RECONNECTING, nowMs);
      }
      break;

    case VG_WIFI_APPLYING_CREDENTIALS:
      if (st == WL_CONNECTED) {
        vgSaveCredentialsToNvs(vgCandSsid, vgCandPass);
        vgCandPass = "";
        vgWifiEverConnected = true;
        vgWifiRetryCount = 0;
        vgWifiLostSinceMs = 0;
        vgLastWifiError = "";
        vgSetWifiState(VG_WIFI_CONNECTED, nowMs);
        vgApCloseAtMs = nowMs + 4500UL; // telefon yaniti okuduktan 4.5 sn sonra AP kapanir
        Serial.printf("[wifi-mgr] yeni ag dogrulandi: SSID=%s IP=%s\n",
                      WiFi.SSID().c_str(), WiFi.localIP().toString().c_str());
      } else if ((nowMs - vgWifiAttemptStartMs) >= VG_SETUP_APPLY_TIMEOUT_MS || st == WL_CONNECT_FAILED) {
        vgLastWifiError = (st == WL_NO_SSID_AVAIL)
                              ? "Ag bulunamadi (5 GHz aglar desteklenmez; yalniz 2.4 GHz)"
                              : (st == WL_CONNECT_FAILED ? "Wi-Fi parolasi hatali veya kimlik reddedildi"
                                                         : "Baglanti zaman asimina ugradi");
        vgCandPass = "";
        WiFi.disconnect(false);
        vgSetWifiState(VG_WIFI_CONNECTION_FAILED, nowMs);
        // Rollback: onceki calisan prim/prev NVS kaydi korunur, AP acik kalir ki kullanici duzeltebilsin
        vgSetWifiState(VG_WIFI_ROLLBACK, nowMs);
        vgSetupApStartMs = nowMs; // sureyi tazele
        vgSetWifiState(VG_WIFI_SETUP_AP, nowMs);
      }
      break;

    case VG_WIFI_CONNECTION_FAILED:
    case VG_WIFI_ROLLBACK:
      vgSetWifiState(VG_WIFI_SETUP_AP, nowMs);
      break;
  }
}

static inline bool wifiMgrIsSetupApActive() {
  return vgWifiState == VG_WIFI_SETUP_AP || vgWifiState == VG_WIFI_APPLYING_CREDENTIALS || vgApCloseAtMs != 0;
}

static inline uint32_t wifiMgrSetupRemainingSec(uint32_t nowMs) {
  if (vgWifiState != VG_WIFI_SETUP_AP) return 0;
  uint32_t elapsed = nowMs - vgSetupApStartMs;
  return (elapsed < VG_SETUP_AP_TIMEOUT_MS) ? ((VG_SETUP_AP_TIMEOUT_MS - elapsed) / 1000UL) : 0;
}
