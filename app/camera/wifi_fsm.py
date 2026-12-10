"""Phase 3D: ESP32-CAM Wi-Fi durum makinesi ve guvenli kurulum kimlik turetimi.

Firmware (`firmware/esp32cam/wifi_manager.h`) ile birebir ayni:
  * 9 durumlu bloklamayan durum makinesi:
      BOOT -> CONNECTING -> CONNECTED
                         -> RECONNECTING (kontrollu geri cekilme)
                         -> SETUP_REQUIRED -> SETUP_AP (5 dk sinirli, WPA2)
                                           -> APPLYING_CREDENTIALS -> CONNECTED
                                                                   -> CONNECTION_FAILED -> ROLLBACK
  * Benzersiz kurulum AP parolasi (12 karakter) ve Sahip Kurulum Kodu (8 karakter)
    `SHA-256(VG_TOKEN + ":" + MAC_UPPER + ":" + purpose)` ile turetilir;
    sabit/tahmin edilebilir parola kullanilmaz.
  * NVS (primary + previous) kalici depolama ve basarisiz yeni agda onceki calisan
    aga otomatik geri donus (ROLLBACK) davranisi cevrimdisi olarak test edilebilir.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

SETUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 32 okunabilir karakter (0/O/1/I yok)

WIFI_STATES = (
    "BOOT",
    "CONNECTING",
    "CONNECTED",
    "RECONNECTING",
    "SETUP_REQUIRED",
    "SETUP_AP",
    "APPLYING_CREDENTIALS",
    "CONNECTION_FAILED",
    "ROLLBACK",
)

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")

DEFAULT_CONNECT_ATTEMPT_MS = 12_000
DEFAULT_BOOT_MAX_RETRIES = 3
DEFAULT_LOST_TO_SETUP_MS = 120_000
DEFAULT_SETUP_AP_TIMEOUT_MS = 300_000
DEFAULT_APPLY_TIMEOUT_MS = 15_000
DEFAULT_MAX_PIN_FAILS = 5
DEFAULT_PIN_LOCKOUT_MS = 60_000
DEFAULT_AP_SUCCESS_CLOSE_MS = 4_500


@dataclass(frozen=True)
class SetupCredentials:
    """Cihaza ozgu benzersiz gecici kurulum AP kimlik bilgileri."""

    mac: str
    suffix: str
    device_id: str
    mdns_host: str
    ap_ssid: str
    ap_password: str
    owner_pin: str


def _derive_code(token: str, mac_upper: str, purpose: str, length: int) -> str:
    msg = f"{token}:{mac_upper}:{purpose}".encode("utf-8")
    digest = hashlib.sha256(msg).digest()
    return "".join(SETUP_ALPHABET[digest[i] & 0x1F] for i in range(min(length, len(digest))))


def normalize_mac(mac: str) -> str:
    clean = (mac or "").strip().upper()
    if not MAC_RE.match(clean):
        raise ValueError("MAC adresi AA:BB:CC:DD:EE:FF biciminde olmalidir")
    return clean


def derive_setup_credentials(vg_token: str, mac: str) -> SetupCredentials:
    """`wifi_manager.h` icindeki `vgDeriveSecretCode` ile birebir ayni kimlikleri uretir."""
    tok = (vg_token or "").strip()
    if len(tok) < 16:
        raise ValueError("VG_TOKEN en az 16 karakter olmalidir")
    mac_upper = normalize_mac(mac)
    suffix = mac_upper.replace(":", "")[-4:]
    suf_low = suffix.lower()
    return SetupCredentials(
        mac=mac_upper,
        suffix=suffix,
        device_id=f"vg-{suf_low}",
        mdns_host=f"visionguard-{suf_low}.local",
        ap_ssid=f"VisionGuard-Setup-{suffix}",
        ap_password=_derive_code(tok, mac_upper, "vg-setup-ap-v1", 12),
        owner_pin=_derive_code(tok, mac_upper, "vg-setup-pin-v1", 8),
    )


@dataclass
class NvsStore:
    """ESP32 Preferences('vg_wifi') bellek modeli (cevrimdisi testler icin)."""

    data: Dict[str, str] = field(default_factory=dict)

    def get(self, key: str, default: str = "") -> str:
        return self.data.get(key, default)

    def put(self, key: str, value: str) -> None:
        self.data[key] = value


class Esp32WifiStateMachine:
    """`firmware/esp32cam/wifi_manager.h` 9 durumlu Wi-Fi yoneticisinin birebir Python modeli."""

    def __init__(
        self,
        *,
        vg_token: str,
        mac: str,
        nvs: Optional[NvsStore] = None,
        default_ssid: str = "",
        default_pass: str = "",
        connect_attempt_ms: int = DEFAULT_CONNECT_ATTEMPT_MS,
        boot_max_retries: int = DEFAULT_BOOT_MAX_RETRIES,
        lost_to_setup_ms: int = DEFAULT_LOST_TO_SETUP_MS,
        setup_ap_timeout_ms: int = DEFAULT_SETUP_AP_TIMEOUT_MS,
        apply_timeout_ms: int = DEFAULT_APPLY_TIMEOUT_MS,
        max_pin_fails: int = DEFAULT_MAX_PIN_FAILS,
        pin_lockout_ms: int = DEFAULT_PIN_LOCKOUT_MS,
    ) -> None:
        self.creds = derive_setup_credentials(vg_token, mac)
        self.nvs = nvs if nvs is not None else NvsStore()
        self.connect_attempt_ms = connect_attempt_ms
        self.boot_max_retries = boot_max_retries
        self.lost_to_setup_ms = lost_to_setup_ms
        self.setup_ap_timeout_ms = setup_ap_timeout_ms
        self.apply_timeout_ms = apply_timeout_ms
        self.max_pin_fails = max_pin_fails
        self.pin_lockout_ms = pin_lockout_ms

        self.state: str = "BOOT"
        self.transitions: List[Tuple[str, str, int]] = []
        self.state_since_ms: int = 0
        self.lost_since_ms: int = 0
        self.attempt_start_ms: int = 0
        self.next_retry_ms: int = 0
        self.setup_ap_start_ms: int = 0
        self.ap_close_at_ms: int = 0
        self.retry_count: int = 0
        self.ever_connected: bool = False
        self.ap_active: bool = False
        self.mdns_active: bool = False
        self.reboot_count: int = 0  # Hicbir ag hatasinda artmamali!

        self.prim_ssid: str = ""
        self.prim_pass: str = ""
        self.prev_ssid: str = ""
        self.prev_pass: str = ""
        self.cand_ssid: str = ""
        self.cand_pass: str = ""
        self.active_target_ssid: str = ""
        self.active_target_pass: str = ""
        self.connected_ssid: str = ""
        self.ip: str = ""
        self.last_error: str = ""

        self._pin_fails: int = 0
        self._pin_lock_until_ms: int = 0

        self._bootstrap(default_ssid, default_pass, now_ms=0)

    def _set_state(self, nxt: str, now_ms: int) -> None:
        assert nxt in WIFI_STATES
        if self.state != nxt:
            self.transitions.append((self.state, nxt, now_ms))
            self.state = nxt
            self.state_since_ms = now_ms

    def _bootstrap(self, default_ssid: str, default_pass: str, now_ms: int) -> None:
        self.prim_ssid = self.nvs.get("prim_ssid", "")
        self.prim_pass = self.nvs.get("prim_pass", "")
        self.prev_ssid = self.nvs.get("prev_ssid", "")
        self.prev_pass = self.nvs.get("prev_pass", "")

        if not self.prim_ssid and default_ssid:
            self.prim_ssid = default_ssid
            self.prim_pass = default_pass
            self.nvs.put("prim_ssid", self.prim_ssid)
            self.nvs.put("prim_pass", self.prim_pass)

        self.lost_since_ms = now_ms
        if self.prim_ssid:
            self._set_state("CONNECTING", now_ms)
            self._start_sta(self.prim_ssid, self.prim_pass, now_ms)
        else:
            self._set_state("SETUP_REQUIRED", now_ms)

    def _start_sta(self, ssid: str, password: str, now_ms: int) -> None:
        self.active_target_ssid = ssid
        self.active_target_pass = password
        self.attempt_start_ms = now_ms

    def _enter_setup_ap(self, now_ms: int) -> None:
        self.ap_active = True
        self.setup_ap_start_ms = now_ms
        self.ap_close_at_ms = 0
        self._set_state("SETUP_AP", now_ms)

    def _leave_setup_ap(self) -> None:
        self.ap_active = False
        self.ap_close_at_ms = 0

    def _save_primary_with_backup(self, new_ssid: str, new_pass: str) -> None:
        if self.prim_ssid and self.prim_ssid != new_ssid:
            self.prev_ssid = self.prim_ssid
            self.prev_pass = self.prim_pass
            self.nvs.put("prev_ssid", self.prev_ssid)
            self.nvs.put("prev_pass", self.prev_pass)
        self.prim_ssid = new_ssid
        self.prim_pass = new_pass
        self.nvs.put("prim_ssid", self.prim_ssid)
        self.nvs.put("prim_pass", self.prim_pass)

    @staticmethod
    def _backoff_ms(retry: int) -> int:
        if retry <= 1:
            return 3_000
        if retry == 2:
            return 6_000
        if retry == 3:
            return 12_000
        if retry == 4:
            return 20_000
        return 30_000

    def verify_owner_pin(self, pin: str, now_ms: int) -> Tuple[bool, str]:
        if self._pin_lock_until_ms and now_ms < self._pin_lock_until_ms:
            return False, "Cok fazla hatali sahip kodu; 60 sn bekleyin"
        norm = (pin or "").strip().upper()
        if not hmac.compare_digest(norm, self.creds.owner_pin):
            self._pin_fails += 1
            if self._pin_fails >= self.max_pin_fails:
                self._pin_lock_until_ms = now_ms + self.pin_lockout_ms
                self._pin_fails = 0
                return False, "Cok fazla hatali sahip kodu; 60 sn kilitlendi"
            return False, "Sahip kurulum kodu gecersiz"
        self._pin_fails = 0
        self._pin_lock_until_ms = 0
        return True, ""

    def request_setup_ap_authenticated(self, now_ms: int) -> bool:
        """Port 82 POST /wifi/setup (X-VG-Token dogrulanmis) tetiklemesi."""
        if self.state == "APPLYING_CREDENTIALS":
            return False
        self._enter_setup_ap(now_ms)
        return True

    def request_apply_credentials(self, ssid: str, password: str, owner_pin: str, now_ms: int) -> Tuple[bool, str]:
        if self.state != "SETUP_AP":
            return False, "Cihaz kurulum modunda degil"
        ok, err = self.verify_owner_pin(owner_pin, now_ms)
        if not ok:
            return False, err
        clean_ssid = (ssid or "").strip()
        if not (1 <= len(clean_ssid) <= 32):
            return False, "SSID 1-32 karakter olmalidir"
        if len(password or "") > 63:
            return False, "Wi-Fi parolasi en fazla 63 karakter olmalidir"
        if password and len(password) < 8:
            return False, "WPA2 parolasi en az 8 karakter olmalidir (acik ag icin bos birakin)"

        self.cand_ssid = clean_ssid
        self.cand_pass = password or ""
        self.last_error = ""
        self._set_state("APPLYING_CREDENTIALS", now_ms)
        self._start_sta(self.cand_ssid, self.cand_pass, now_ms)
        return True, ""

    def request_rollback(self, owner_pin: str, now_ms: int) -> Tuple[bool, str]:
        if self.state not in ("SETUP_AP", "CONNECTION_FAILED"):
            return False, "Geri donus yalniz kurulum modunda kullanilabilir"
        ok, err = self.verify_owner_pin(owner_pin, now_ms)
        if not ok:
            return False, err
        if not self.prev_ssid and not self.prim_ssid:
            return False, "Geri donulecek onceki ag kaydi yok"
        self._set_state("ROLLBACK", now_ms)
        target_ssid = self.prev_ssid or self.prim_ssid
        target_pass = self.prev_pass if self.prev_ssid else self.prim_pass
        self._start_sta(target_ssid, target_pass, now_ms)
        return True, ""

    def tick(self, now_ms: int, *, sta_connected: bool = False, sta_ip: str = "", sta_fail_reason: str = "") -> str:
        """Bloklamayan dongu adimi (`wifiMgrLoop` birebir karsiligi)."""
        if self.ap_close_at_ms and now_ms >= self.ap_close_at_ms:
            self._leave_setup_ap()

        if self.state == "CONNECTING":
            if sta_connected:
                self.ever_connected = True
                self.retry_count = 0
                self.last_error = ""
                self.connected_ssid = self.active_target_ssid
                self.ip = sta_ip or "192.168.1.50"
                self.mdns_active = True
                self._leave_setup_ap()
                self._set_state("CONNECTED", now_ms)
            elif (now_ms - self.attempt_start_ms) >= self.connect_attempt_ms or sta_fail_reason:
                self.retry_count += 1
                self.last_error = sta_fail_reason or "Kayitli aga baglanilamadi"
                if not self.ever_connected and self.retry_count >= self.boot_max_retries:
                    self._set_state("SETUP_REQUIRED", now_ms)
                else:
                    self.next_retry_ms = now_ms + self._backoff_ms(self.retry_count)
                    self._set_state("RECONNECTING", now_ms)

        elif self.state == "CONNECTED":
            if not sta_connected:
                self.mdns_active = False
                self.ip = ""
                self.connected_ssid = ""
                self.lost_since_ms = now_ms
                self.retry_count = 1
                self.next_retry_ms = now_ms + self._backoff_ms(self.retry_count)
                self.last_error = "Wi-Fi baglantisi kesildi"
                self._set_state("RECONNECTING", now_ms)

        elif self.state == "RECONNECTING":
            if sta_connected:
                self.ever_connected = True
                self.retry_count = 0
                self.last_error = ""
                self.connected_ssid = self.active_target_ssid
                self.ip = sta_ip or "192.168.1.50"
                self.mdns_active = True
                self._leave_setup_ap()
                self._set_state("CONNECTED", now_ms)
            elif (now_ms - self.lost_since_ms) >= self.lost_to_setup_ms:
                self._set_state("SETUP_REQUIRED", now_ms)
            elif now_ms >= self.next_retry_ms:
                self.retry_count += 1
                if self.prim_ssid:
                    self._start_sta(self.prim_ssid, self.prim_pass, now_ms)
                self._set_state("CONNECTING", now_ms)

        elif self.state == "SETUP_REQUIRED":
            self._enter_setup_ap(now_ms)

        elif self.state == "SETUP_AP":
            if (now_ms - self.setup_ap_start_ms) >= self.setup_ap_timeout_ms:
                self._leave_setup_ap()
                self.retry_count = 0
                self.lost_since_ms = now_ms
                if self.prim_ssid:
                    self._start_sta(self.prim_ssid, self.prim_pass, now_ms)
                    self._set_state("CONNECTING", now_ms)
                else:
                    self._set_state("SETUP_REQUIRED", now_ms)

        elif self.state == "APPLYING_CREDENTIALS":
            if sta_connected:
                self._save_primary_with_backup(self.cand_ssid, self.cand_pass)
                self.ever_connected = True
                self.retry_count = 0
                self.last_error = ""
                self.connected_ssid = self.cand_ssid
                self.ip = sta_ip or "192.168.1.60"
                self.mdns_active = True
                self.ap_close_at_ms = now_ms + DEFAULT_AP_SUCCESS_CLOSE_MS
                self._set_state("CONNECTED", now_ms)
            elif (now_ms - self.attempt_start_ms) >= self.apply_timeout_ms or sta_fail_reason:
                self.last_error = sta_fail_reason or "Yeni Wi-Fi agina baglanilamadi (parola/2.4GHz kontrol edin)"
                self._set_state("CONNECTION_FAILED", now_ms)

        elif self.state == "CONNECTION_FAILED":
            if (now_ms - self.state_since_ms) >= 1_500:
                if self.prim_ssid:
                    self._set_state("ROLLBACK", now_ms)
                    self._start_sta(self.prim_ssid, self.prim_pass, now_ms)
                else:
                    self._set_state("SETUP_AP", now_ms)

        elif self.state == "ROLLBACK":
            if sta_connected:
                self.ever_connected = True
                self.retry_count = 0
                self.connected_ssid = self.active_target_ssid
                self.ip = sta_ip or "192.168.1.50"
                self.mdns_active = True
                self.ap_close_at_ms = now_ms + 3_000
                self._set_state("CONNECTED", now_ms)
            elif (now_ms - self.attempt_start_ms) >= self.connect_attempt_ms or sta_fail_reason:
                self.setup_ap_start_ms = now_ms
                self.ap_active = True
                self._set_state("SETUP_AP", now_ms)

        return self.state

    def public_status(self) -> Dict[str, object]:
        """Parola ve token icermeyen guvenli durum ozeti."""
        return {
            "device_id": self.creds.device_id,
            "mdns_host": self.creds.mdns_host,
            "ap_ssid": self.creds.ap_ssid,
            "wifi_state": self.state,
            "ssid": self.connected_ssid,
            "saved_ssid": self.prim_ssid,
            "has_previous": bool(self.prev_ssid),
            "ip": self.ip,
            "ap_active": self.ap_active,
            "mdns_active": self.mdns_active,
            "last_error": self.last_error,
        }
