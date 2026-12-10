"""Phase 3D: Akilli Wi-Fi Yoneticisi, Guvenli Kurulum Portali ve Otomatik Kamera Kesfi testleri."""
from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from pathlib import Path
from typing import Dict, Tuple

import numpy as np
import pytest

from app.camera.base import CameraSource
from app.camera.discovery import (
    CameraDiscoveryManager,
    CameraEndpointRef,
    VerifiedCamera,
    verify_camera_host,
)
from app.camera.wifi_fsm import (
    Esp32WifiStateMachine,
    NvsStore,
    WIFI_STATES,
    derive_setup_credentials,
)
from app.config import Config
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
FW_DIR = ROOT / "firmware" / "esp32cam"
TEST_TOKEN = "vg_test_token_0123456789abcdef0123456789abcdef"
TEST_MAC = "68:09:47:60:30:00"


# ============================================================ 1. Kimlik Turetimi & FSM
def test_setup_credentials_unique_and_deterministic():
    c1 = derive_setup_credentials(TEST_TOKEN, TEST_MAC)
    c2 = derive_setup_credentials(TEST_TOKEN, TEST_MAC.lower())
    c_other_mac = derive_setup_credentials(TEST_TOKEN, "68:09:47:60:30:01")
    c_other_tok = derive_setup_credentials("vg_other_token_99999999999999999999999999", TEST_MAC)

    assert c1 == c2
    assert c1.device_id == "vg-3000"
    assert c1.mdns_host == "visionguard-3000.local"
    assert c1.ap_ssid == "VisionGuard-Setup-3000"
    assert len(c1.ap_password) == 12
    assert len(c1.owner_pin) == 8
    assert c1.ap_password != c1.owner_pin
    assert c1.ap_password != c_other_mac.ap_password
    assert c1.owner_pin != c_other_mac.owner_pin
    assert c1.ap_password != c_other_tok.ap_password
    # Tahmin edilebilir sabit degerler icermez
    for weak in ("12345678", "password", "visionguard", "00000000"):
        assert weak not in c1.ap_password.lower()
        assert weak not in c1.owner_pin.lower()


def test_wifi_fsm_saved_network_connect_and_nvs_bootstrap():
    nvs = NvsStore()
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        nvs=nvs,
        default_ssid="Erdem iPhone",
        default_pass="supersecretpass",
    )
    assert fsm.state == "CONNECTING"
    assert nvs.get("prim_ssid") == "Erdem iPhone"
    assert nvs.get("prim_pass") == "supersecretpass"

    fsm.tick(1_500, sta_connected=True, sta_ip="172.20.10.4")
    assert fsm.state == "CONNECTED"
    assert fsm.ip == "172.20.10.4"
    assert fsm.connected_ssid == "Erdem iPhone"
    assert fsm.mdns_active is True
    assert fsm.ap_active is False
    assert fsm.reboot_count == 0

    # Ikinci acilista NVS doluysa secrets.h uzerine yazmaz
    nvs.put("prim_ssid", "EvWiFi")
    nvs.put("prim_pass", "evparola1234")
    fsm2 = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        nvs=nvs,
        default_ssid="Erdem iPhone",
        default_pass="supersecretpass",
    )
    assert fsm2.prim_ssid == "EvWiFi"
    assert fsm2.active_target_ssid == "EvWiFi"


def test_wifi_fsm_wrong_password_enters_setup_ap_without_reboot():
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        default_ssid="BozukAg",
        default_pass="yanlisparola",
    )
    t = 0
    for _ in range(3):
        t += 12_000
        fsm.tick(t, sta_connected=False)  # attempt timeout -> RECONNECTING (3. denemede SETUP_REQUIRED)
        if fsm.state == "RECONNECTING":
            t += 30_000
            fsm.tick(t, sta_connected=False)  # retry -> CONNECTING
    assert any(nxt == "SETUP_REQUIRED" for _, nxt, _ in fsm.transitions)
    if fsm.state == "SETUP_REQUIRED":
        fsm.tick(t + 100, sta_connected=False)
    assert fsm.state == "SETUP_AP"
    assert fsm.ap_active is True
    assert fsm.reboot_count == 0


def test_wifi_fsm_network_loss_backoff_recovery_and_setup_fallback():
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        default_ssid="EvWiFi",
        default_pass="parola1234",
    )
    fsm.tick(1_000, sta_connected=True, sta_ip="192.168.1.40")
    assert fsm.state == "CONNECTED"

    # Baglanti koptu -> RECONNECTING (AP hemen acilmaz)
    fsm.tick(5_000, sta_connected=False)
    assert fsm.state == "RECONNECTING"
    assert fsm.ap_active is False

    # Kisa kesinti sonrasinda geri gelirse hemen CONNECTED
    fsm.tick(8_500, sta_connected=False)
    assert fsm.state == "CONNECTING"
    fsm.tick(9_500, sta_connected=True, sta_ip="192.168.1.41")
    assert fsm.state == "CONNECTED"
    assert fsm.ap_active is False

    # Uzun kesinti (> 120 sn) -> SETUP_REQUIRED -> SETUP_AP
    fsm.tick(20_000, sta_connected=False)
    assert fsm.state == "RECONNECTING"
    fsm.tick(145_000, sta_connected=False)
    assert fsm.state == "SETUP_REQUIRED"
    fsm.tick(145_100, sta_connected=False)
    assert fsm.state == "SETUP_AP"
    assert fsm.ap_active is True
    assert fsm.reboot_count == 0


def test_wifi_fsm_setup_ap_timeout_closes_ap_safely():
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        default_ssid="EvWiFi",
        default_pass="parola1234",
    )
    assert fsm.request_setup_ap_authenticated(1_000) is True
    assert fsm.state == "SETUP_AP"
    assert fsm.ap_active is True

    # 5 dakika (300.000 ms) dolunca AP zorunlu olarak kapanir ve kayitli aga doner
    fsm.tick(301_000, sta_connected=False)
    assert fsm.ap_active is False
    assert fsm.state == "CONNECTING"


def test_wifi_fsm_owner_pin_auth_and_rate_limit():
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        default_ssid="EvWiFi",
        default_pass="parola1234",
    )
    fsm.request_setup_ap_authenticated(1_000)

    # 5 yanlis sahip kodu -> 60 sn kilitleme
    for i in range(4):
        ok, err = fsm.request_apply_credentials("YeniAg", "yeniParola99", "WRONGPIN", 2_000 + i * 100)
        assert not ok
        assert "gecersiz" in err.lower()
    ok, err = fsm.request_apply_credentials("YeniAg", "yeniParola99", "WRONGPIN", 2_500)
    assert not ok
    assert "kilitlendi" in err.lower()

    # Kilitliyken dogru kod bile reddedilir
    ok, err = fsm.request_apply_credentials("YeniAg", "yeniParola99", fsm.creds.owner_pin, 10_000)
    assert not ok
    assert "bekleyin" in err.lower()

    # 60 sn sonra dogru kod kabul edilir
    ok, err = fsm.request_apply_credentials("YeniAg", "yeniParola99", fsm.creds.owner_pin, 65_000)
    assert ok and err == ""
    assert fsm.state == "APPLYING_CREDENTIALS"


def test_wifi_fsm_apply_success_saves_nvs_backup_and_closes_ap():
    nvs = NvsStore()
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        nvs=nvs,
        default_ssid="EskiAg",
        default_pass="eskiParola12",
    )
    fsm.request_setup_ap_authenticated(1_000)
    ok, _ = fsm.request_apply_credentials("YeniOfis", "ofisParola99", fsm.creds.owner_pin, 2_000)
    assert ok
    assert fsm.state == "APPLYING_CREDENTIALS"

    fsm.tick(5_000, sta_connected=True, sta_ip="192.168.50.25")
    assert fsm.state == "CONNECTED"
    assert nvs.get("prim_ssid") == "YeniOfis"
    assert nvs.get("prim_pass") == "ofisParola99"
    assert nvs.get("prev_ssid") == "EskiAg"
    assert nvs.get("prev_pass") == "eskiParola12"
    # Kisa onay penceresinden sonra AP otomatik kapanir
    fsm.tick(10_000, sta_connected=True, sta_ip="192.168.50.25")
    assert fsm.ap_active is False


def test_wifi_fsm_apply_failure_rolls_back_to_previous_network():
    nvs = NvsStore()
    fsm = Esp32WifiStateMachine(
        vg_token=TEST_TOKEN,
        mac=TEST_MAC,
        nvs=nvs,
        default_ssid="CalisanAg",
        default_pass="calisanParola",
    )
    fsm.request_setup_ap_authenticated(1_000)
    ok, _ = fsm.request_apply_credentials("YanlisYeniAg", "hataliParola", fsm.creds.owner_pin, 2_000)
    assert ok

    # Yeni ag zaman asimina ugrar -> CONNECTION_FAILED -> ROLLBACK -> CONNECTED (CalisanAg)
    fsm.tick(18_000, sta_connected=False)
    assert fsm.state == "CONNECTION_FAILED"
    assert nvs.get("prim_ssid") == "CalisanAg"  # bozulmamis!

    fsm.tick(20_000, sta_connected=False)
    assert fsm.state == "ROLLBACK"
    assert fsm.active_target_ssid == "CalisanAg"

    fsm.tick(22_000, sta_connected=True, sta_ip="192.168.1.44")
    assert fsm.state == "CONNECTED"
    assert fsm.connected_ssid == "CalisanAg"
    assert nvs.get("prim_ssid") == "CalisanAg"

    # public_status asla parola veya token sizdirmaz
    pub_json = json.dumps(fsm.public_status())
    assert "calisanParola" not in pub_json
    assert "hataliParola" not in pub_json
    assert TEST_TOKEN not in pub_json
    assert fsm.creds.ap_password not in pub_json
    assert fsm.creds.owner_pin not in pub_json


# ============================================================ 2. Kamera Kesfi & Sahte Cihaz Reddi
def _fake_http_factory(devices: Dict[str, Dict]):
    """In-memory mock HTTP get (Windows sandbox'ta gercek soket acmadan test eder)."""

    def _get(host: str, port: int, path: str, token=None, **_kw) -> Tuple[int, Dict[str, str], bytes]:
        dev = devices.get(host)
        if not dev:
            raise OSError("host unreachable")
        if port not in dev.get("ports", (81, 82)):
            raise OSError("port closed")
        expected_tok = dev.get("token")
        if expected_tok is not None and token != expected_tok:
            return 401, {}, b'{"error":"unauthorized"}'
        resp = dev.get("paths", {}).get(path)
        if resp is None:
            return 404, {}, b'{"error":"not_found"}'
        return 200, {"content-type": "application/json"}, json.dumps(resp).encode("utf-8")

    return _get


def test_verify_camera_host_accepts_legit_and_rejects_spoofed_devices():
    legit_identity = {
        "device": "visionguard-esp32cam",
        "device_id": "vg-3000",
        "mdns_host": "visionguard-3000.local",
        "stream_port": 81,
        "ctrl_port": 82,
        "wifi_state": "CONNECTED",
        "ssid": "EvWiFi",
        "camera_ok": True,
        "firmware": "phase-3d",
    }
    http_get = _fake_http_factory({
        "192.168.1.50": {"token": TEST_TOKEN, "paths": {"/identity": legit_identity}},
        "192.168.1.51": {"token": "baska_token", "paths": {"/identity": legit_identity}},
        # Sahte sunucu: token kontrolu yapmadan 200 donuyor!
        "192.168.1.52": {"token": None, "paths": {"/identity": legit_identity}},
        # Alakasiz cihaz (yazici / router arayuzu)
        "192.168.1.53": {"token": TEST_TOKEN, "paths": {"/identity": {"printer": "HP"}}},
        # Geriye donuk Phase 3A firmware (/identity 404, /telemetry 200 + token)
        "192.168.1.54": {"token": TEST_TOKEN, "paths": {"/telemetry": {"uptime_ms": 1234, "pir": {"state": "idle"}, "buzzer": {"active": False}}}},
    })

    cam, err = verify_camera_host("192.168.1.50", TEST_TOKEN, http_get_fn=http_get)
    assert cam is not None and err == ""
    assert cam.device_id == "vg-3000"
    assert cam.ssid == "EvWiFi"

    # Yanlis token -> REJECT
    cam_bad_tok, err_bad_tok = verify_camera_host("192.168.1.51", TEST_TOKEN, http_get_fn=http_get)
    assert cam_bad_tok is None and err_bad_tok == "auth_failed"

    # Token kontrolsuz sahte cihaz -> REJECT
    cam_spoof, err_spoof = verify_camera_host("192.168.1.52", TEST_TOKEN, http_get_fn=http_get)
    assert cam_spoof is None and err_spoof == "unauthenticated_spoof_rejected"

    # Yabanci cihaz semasi -> REJECT
    cam_alien, err_alien = verify_camera_host("192.168.1.53", TEST_TOKEN, http_get_fn=http_get)
    assert cam_alien is None and err_alien == "not_visionguard_device"

    # Genel internet IP'si -> REJECT
    cam_pub, err_pub = verify_camera_host("8.8.8.8", TEST_TOKEN, http_get_fn=http_get)
    assert cam_pub is None and "yerel ag disinda" in err_pub

    # Gercek ESP32-CAM Phase 3D /identity semasi ("app": "VisionGuard") da dogrulanir
    real_fw_identity = {
        "app": "VisionGuard",
        "firmware": "phase-3d",
        "device_id": "vg-3000",
        "mac_suffix": "3000",
        "mdns_host": "visionguard-3000.local",
        "pid": "0x5640",
        "stream_port": 81,
        "ctrl_port": 82,
        "wifi_state": "CONNECTED",
        "ssid": "Araf",
        "ip": "172.20.10.2",
        "camera_ok": True,
    }
    http_get_real = _fake_http_factory({"172.20.10.2": {"token": TEST_TOKEN, "paths": {"/identity": real_fw_identity}}})
    cam_real, err_real = verify_camera_host("172.20.10.2", TEST_TOKEN, http_get_fn=http_get_real)
    assert cam_real is not None and err_real == ""
    assert cam_real.device_id == "vg-3000" and cam_real.ssid == "Araf"

    # Phase 3A geriye donuk uyumluluk -> ACCEPT
    cam_3a, err_3a = verify_camera_host("192.168.1.54", TEST_TOKEN, http_get_fn=http_get)
    assert cam_3a is not None and err_3a == ""
    assert cam_3a.firmware == "phase-3a"


def test_discovery_mdns_and_subnet_scan_and_large_network_guard(tmp_path):
    state_file = tmp_path / "camera_state.json"
    ep = CameraEndpointRef("http://192.168.1.10:81/stream", state_path=state_file)
    switched = []

    legit_identity = {
        "device": "visionguard-esp32cam",
        "device_id": "vg-3000",
        "mdns_host": "visionguard-3000.local",
        "stream_port": 81,
        "ctrl_port": 82,
        "wifi_state": "CONNECTED",
        "ssid": "YeniAg",
        "camera_ok": True,
        "firmware": "phase-3d",
    }
    http_get = _fake_http_factory({
        "192.168.1.77": {"token": TEST_TOKEN, "paths": {"/identity": legit_identity}},
    })

    # 1) mDNS ile yeni IP bulunmasi
    mgr = CameraDiscoveryManager(
        ep,
        token=TEST_TOKEN,
        on_endpoint_changed=lambda c: switched.append(c.host),
        verify_fn=lambda h, tok, **kw: verify_camera_host(h, tok, http_get_fn=http_get, **kw),
        resolve_mdns_fn=lambda name: ["192.168.1.77"] if name == "visionguard.local" else [],
        local_networks_fn=lambda: [],
    )
    res = mgr.discover()
    assert res.found is True
    assert res.method == "mdns"
    assert ep.host == "192.168.1.77"
    assert ep.url == "http://192.168.1.77:81/stream"
    assert switched == ["192.168.1.77"]

    # State dosyasi olustu ve gizli bilgi icermiyor
    raw_state = state_file.read_text(encoding="utf-8")
    assert "192.168.1.77" in raw_state
    assert "vg-3000" in raw_state
    assert TEST_TOKEN not in raw_state

    # 2) Buyuk /15 veya ortak agda (Starbucks benzeri) kor tarama YAPILMAZ + acik uyari verilir
    ep2 = CameraEndpointRef("http://192.168.99.99:81/stream")
    mgr_big = CameraDiscoveryManager(
        ep2,
        token=TEST_TOKEN,
        verify_fn=lambda h, tok, **kw: (None, "unreachable"),
        resolve_mdns_fn=lambda _n: [],
        local_networks_fn=lambda: [
            ("172.2.0.20", ipaddress.IPv4Network("172.2.0.0/22")),   # genel + >256 host
            ("10.10.0.5", ipaddress.IPv4Network("10.10.0.0/16")),    # >256 host
            ("100.81.213.71", ipaddress.IPv4Network("100.64.0.0/10")),  # Tailscale CGNAT
        ],
    )
    res_big = mgr_big.discover()
    assert res_big.found is False
    assert len(res_big.skipped_networks) == 3
    assert any("geniş" in w or "genel" in w for w in res_big.warnings)

    # 3) Kontrollu /24 ozel ag taramasi ile kamerayi bulma
    ep3 = CameraEndpointRef("http://192.168.1.10:81/stream")
    mgr_scan = CameraDiscoveryManager(
        ep3,
        token=TEST_TOKEN,
        verify_fn=lambda h, tok, **kw: verify_camera_host(h, tok, http_get_fn=http_get, **kw),
        resolve_mdns_fn=lambda _n: [],
        local_networks_fn=lambda: [("192.168.1.2", ipaddress.IPv4Network("192.168.1.0/24"))],
        tcp_probe_fn=lambda h, port, _to: h == "192.168.1.77" and port == 82,
    )
    res_scan = mgr_scan.discover()
    assert res_scan.found is True
    assert res_scan.method == "subnet_scan"
    assert ep3.host == "192.168.1.77"


# ============================================================ 3. Pipeline Canli IP Gecisi + Web API
class _SwitchableCamera(CameraSource):
    def __init__(self, ep: CameraEndpointRef, opened_log: list):
        self.ep = ep
        self.opened_log = opened_log
        self.name = ep.source_name
        self._open = False

    def open(self) -> None:
        self._open = True
        self.name = self.ep.source_name
        self.opened_log.append(self.ep.host)

    def read(self):
        if not self._open:
            return False, None
        time.sleep(0.02)
        return True, np.zeros((120, 160, 3), dtype=np.uint8)

    def release(self) -> None:
        self._open = False

    def is_open(self) -> bool:
        return self._open


class _DummyDetector:
    device = "cpu"

    def load(self):
        pass

    def detect(self, _frame):
        return []


def _make_phase3d_app(tmp_path, *, opened_log=None, start_pipeline=False):
    cfg = Config.from_env({
        "VG_DATA_DIR": str(tmp_path),
        "VG_RECORDINGS_DIR": str(tmp_path / "rec"),
        "VG_CAMERA_SOURCE": "esp32",
        "VG_ESP32_URL": "http://192.168.1.10:81/stream",
        "VG_ESP32_TOKEN": TEST_TOKEN,
        "VG_VIDEO_ENABLED": "0",
        "VG_PIR_ENABLED": "0",
        "VG_BUZZER_HARDWARE_ENABLED": "0",
        "VG_AUTH_REQUIRED": "1",
        "VG_ALLOWED_HOSTS": "test.ts.net",
    })
    ref = {"ep": None}

    def _cam_factory():
        ep = ref["ep"] or CameraEndpointRef(cfg.esp32_url)
        return _SwitchableCamera(ep, opened_log if opened_log is not None else [])

    app = create_app(
        cfg,
        camera_factory=_cam_factory,
        detector=_DummyDetector(),
        start_pipeline=start_pipeline,
    )
    ref["ep"] = app.extensions["visionguard"]["camera_endpoint"]
    app.extensions["visionguard"]["auth"].create_admin("admin", "StrongGuardPass!2026")
    return app


def _login(client):
    csrf0 = client.get("/api/auth/session").get_json()["data"]["csrf_token"]
    r = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "StrongGuardPass!2026"},
        headers={"Origin": "http://localhost", "X-CSRF-Token": csrf0},
    )
    assert r.status_code == 200
    return client.get("/api/auth/session").get_json()["data"]["csrf_token"]


def test_camera_connection_api_auth_csrf_tunnel_guard_and_live_switch(tmp_path):
    opened_log = []
    app = _make_phase3d_app(tmp_path, opened_log=opened_log, start_pipeline=True)
    try:
        vg = app.extensions["visionguard"]
        disc = vg["camera_discovery"]

        legit_identity = {
            "device": "visionguard-esp32cam",
            "device_id": "vg-3000",
            "mdns_host": "visionguard-3000.local",
            "stream_port": 81,
            "ctrl_port": 82,
            "wifi_state": "CONNECTED",
            "ssid": "YeniEvWiFi",
            "camera_ok": True,
            "firmware": "phase-3d",
        }
        http_get = _fake_http_factory({
            "192.168.1.88": {"token": TEST_TOKEN, "paths": {"/identity": legit_identity}},
            "192.168.1.99": {"token": None, "paths": {"/identity": legit_identity}},  # spoof
        })
        disc._verify_fn = lambda h, tok, **kw: verify_camera_host(h, tok, http_get_fn=http_get, **kw)
        disc._resolve_mdns_fn = lambda name: ["192.168.1.88"] if name == "visionguard.local" else []
        disc._local_networks_fn = lambda: []

        c = app.test_client()

        # 1) Oturumsuz -> 401/403
        assert c.get("/api/camera/connection").status_code == 401
        assert c.post("/api/camera/discover", headers={"Origin": "http://localhost"}).status_code in (401, 403)

        # 2) Public tunel basligi -> 403 (internetten yonetici kamera kesfi ENGELLI!)
        assert c.get("/api/camera/connection", headers={"Tailscale-Funnel-Request": "?1"}).status_code == 403
        assert c.post("/api/camera/manual-ip", json={"ip": "192.168.1.88"}, headers={"CF-Connecting-IP": "1.2.3.4"}).status_code == 403

        # 3) Yonetici girisi + CSRF korumasi
        csrf = _login(c)
        assert c.post("/api/camera/discover", headers={"Origin": "http://localhost"}).status_code == 403

        # 4) Baglanti durumu okuma (gizli bilgi YOK)
        r_st = c.get("/api/camera/connection")
        assert r_st.status_code == 200
        raw_st = r_st.get_data(as_text=True)
        assert TEST_TOKEN not in raw_st
        assert r_st.get_json()["data"]["active_ip"] == "192.168.1.10"

        # 5) Sahte cihaz manuel IP -> 422 ile reddedilir, aktif IP degismez
        r_spoof = c.post(
            "/api/camera/manual-ip",
            json={"ip": "192.168.1.99"},
            headers={"Origin": "http://localhost", "X-CSRF-Token": csrf},
        )
        assert r_spoof.status_code == 422
        assert vg["camera_endpoint"].host == "192.168.1.10"

        # 6) Otomatik kesif -> yeni dogrulanmis IP (192.168.1.88) + canli pipeline yeniden baglanma!
        r_disc = c.post(
            "/api/camera/discover",
            headers={"Origin": "http://localhost", "X-CSRF-Token": csrf},
        )
        assert r_disc.status_code == 200
        d = r_disc.get_json()["data"]
        assert d["discovery"]["found"] is True
        assert d["active_ip"] == "192.168.1.88"
        assert d["connected_ssid"] == "YeniEvWiFi"
        assert d["device_id"] == "vg-3000"

        # Pipeline'in sunucuyu yeniden baslatmadan 192.168.1.88'e gectigini bekle
        deadline = time.monotonic() + 3.0
        while "192.168.1.88" not in opened_log and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "192.168.1.88" in opened_log
    finally:
        app.extensions["visionguard"]["pipeline"].stop()


# ============================================================ 4. Firmware Statik Guvenlik Kontrolleri
def test_phase3d_firmware_static_safety_and_offline_portal():
    wifi_h = (FW_DIR / "wifi_manager.h").read_text(encoding="utf-8")
    portal_h = (FW_DIR / "setup_portal.h").read_text(encoding="utf-8")
    ino = (FW_DIR / "esp32cam.ino").read_text(encoding="utf-8")

    # 9 durumun tamami tanimli
    for st in WIFI_STATES:
        assert f"VG_WIFI_{st}" in wifi_h

    # NVS + mDNS + SHA-256 + eFuse MAC + 5 dk AP zaman asimi + sabit parola yok
    assert "#include <Preferences.h>" in wifi_h
    assert "#include <ESPmDNS.h>" in wifi_h
    assert "#include <esp_mac.h>" in wifi_h
    assert "esp_efuse_mac_get_default(" in wifi_h
    assert not any("WiFi.macAddress()" in ln and not ln.strip().startswith("//") for ln in wifi_h.splitlines())
    assert 'mbedtls/sha256.h' in wifi_h
    assert "VG_SETUP_AP_TIMEOUT_MS" in wifi_h
    assert "VisionGuard-Setup-" in wifi_h
    assert "ESP.restart()" not in wifi_h

    # GPIO13 (PIR) ve GPIO14 (Buzzer) kurulum dugmesi olarak kullanilmaz; buzzer donanim kilidi KAPALI
    assert "GPIO13" in wifi_h and "GPIO14" in wifi_h
    assert "#define VG_BUZZER_HARDWARE_ENABLED 0" in (FW_DIR / "buzzer_ctrl.h").read_text(encoding="utf-8")
    assert '/identity' in ino
    assert '/wifi/setup' in ino
    assert 'phase-3d' in ino

    # Setup portali HTML'i tamamen cevrimdisi (harici CDN / http:// / https:// baglantisi yok)
    html_match = re.search(r'R"rawliteral\((.*)\)rawliteral"', portal_h, re.S)
    assert html_match, "VG_SETUP_HTML PROGMEM blogu bulunamadi"
    portal_html = html_match.group(1)
    assert "http://" not in portal_html
    assert "https://" not in portal_html
    assert "/api/setup/scan" in portal_html
    assert "/api/setup/apply" in portal_html
    assert "/api/setup/rollback" in portal_html


def test_verify_firmware_before_flash_blocks_placeholder_even_if_copied(tmp_path):
    from scripts.verify_firmware_before_flash import verify_binary_safe_for_flash

    # 1) tools/build-out/ yolu ne olursa olsun reddedilir
    fake_build_out = tmp_path / "tools" / "build-out" / "esp32cam.ino.bin"
    fake_build_out.parent.mkdir(parents=True, exist_ok=True)
    fake_build_out.write_bytes(b"\xE9" + b"phase-3d VisionGuard-Setup- /identity /wifi/setup vg_wifi /capture_hd /telemetry" + b"\x00" * 70000)
    ok_path, msg_path, _ = verify_binary_safe_for_flash(fake_build_out)
    assert ok_path is False and "build-out" in msg_path

    # 2) Baska klasore kopyalanmis olsa bile BUILD-ONLY-PLACEHOLDER iceren binary KESINLIKLE reddedilir
    copied_ph = tmp_path / "custom" / "esp32cam.ino.bin"
    copied_ph.parent.mkdir(parents=True, exist_ok=True)
    copied_ph.write_bytes(
        b"\xE9"
        + b"phase-3d VisionGuard-Setup- /identity /wifi/setup vg_wifi /capture_hd /telemetry "
        + b"BUILD-ONLY-PLACEHOLDER"
        + b"\x00" * 70000
    )
    ok_ph, msg_ph, _ = verify_binary_safe_for_flash(copied_ph)
    assert ok_ph is False and "BUILD-ONLY-PLACEHOLDER" in msg_ph

    # 3) Gercek Phase 3D isaretlerini tasiyan ve placeholder icermeyen binary onaylanir
    valid_bin = tmp_path / "build-real-3d" / "esp32cam.ino.bin"
    valid_bin.parent.mkdir(parents=True, exist_ok=True)
    valid_bin.write_bytes(
        b"\xE9"
        + b"phase-3d VisionGuard-Setup- /identity /wifi/setup vg_wifi /capture_hd /telemetry"
        + b"\x00" * 70000
    )
    ok_v, msg_v, sha_v = verify_binary_safe_for_flash(valid_bin)
    assert ok_v is True and len(sha_v) == 64 and "ONAYLANDI" in msg_v


def test_manage_wifi_setup_codes_ignores_stale_camera_url_and_validates_inputs():
    import io
    import manage
    from app.config import ConfigError

    stale_env = {
        "VG_CAMERA_SOURCE": "esp32",
        "VG_ESP32_URL": "http://172.2.0.188:81/stream",
        "VG_ESP32_TOKEN": TEST_TOKEN,
    }
    # 1) Kamera IP guvenlik kontrolu gevsetilmedi: Config.from_env genel IP'yi hala reddeder
    with pytest.raises(ConfigError):
        Config.from_env({
            "VG_CAMERA_SOURCE": "esp32",
            "VG_ESP32_URL": "http://8.8.8.8:81/stream",
            "VG_ESP32_TOKEN": TEST_TOKEN,
        })

    # 2) wifi-setup-codes eski/erisilemeyen veya yerel ag disindaki VG_ESP32_URL'den etkilenmez
    out, err = io.StringIO(), io.StringIO()
    rc = manage.run_wifi_setup_codes(TEST_MAC, env=stale_env, out=out, err=err)
    assert rc == 0 and err.getvalue() == ""
    expected = derive_setup_credentials(TEST_TOKEN, TEST_MAC)
    txt = out.getvalue()
    assert expected.device_id in txt
    assert expected.mdns_host in txt
    assert expected.ap_ssid in txt
    assert expected.ap_password in txt
    assert expected.owner_pin in txt

    # Genel IP olsa bile wifi-setup-codes kamera URL'sine bagimli olmadigindan calisir
    out_pub, err_pub = io.StringIO(), io.StringIO()
    rc_pub = manage.run_wifi_setup_codes(
        TEST_MAC,
        env={"VG_ESP32_URL": "http://8.8.8.8:81/stream", "VG_ESP32_TOKEN": TEST_TOKEN},
        out=out_pub,
        err=err_pub,
    )
    assert rc_pub == 0 and err_pub.getvalue() == ""

    # 3) Yanlis MAC adresi -> temiz hata ve cikis kodu 1
    out_bad_mac, err_bad_mac = io.StringIO(), io.StringIO()
    rc_bad_mac = manage.run_wifi_setup_codes("ZZ:11:22", env=stale_env, out=out_bad_mac, err=err_bad_mac)
    assert rc_bad_mac == 1
    assert "MAC" in err_bad_mac.getvalue()
    assert out_bad_mac.getvalue() == ""

    # 4) Eksik token -> temiz hata ve cikis kodu 1
    out_no_tok, err_no_tok = io.StringIO(), io.StringIO()
    rc_no_tok = manage.run_wifi_setup_codes(TEST_MAC, env={"VG_ESP32_URL": "http://172.2.0.188:81/stream"}, out=out_no_tok, err=err_no_tok)
    assert rc_no_tok == 1
    assert "VG_ESP32_TOKEN" in err_no_tok.getvalue()

    # 5) Cok kisa token -> temiz hata ve cikis kodu 1
    out_short, err_short = io.StringIO(), io.StringIO()
    rc_short = manage.run_wifi_setup_codes(TEST_MAC, env={"VG_ESP32_TOKEN": "kisa"}, out=out_short, err=err_short)
    assert rc_short == 1
    assert "16 karakter" in err_short.getvalue()


