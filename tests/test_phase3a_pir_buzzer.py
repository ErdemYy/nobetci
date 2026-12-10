"""Phase 3A cevrimdisi test paketi: GPIO dogrulama, PIR durum makinesi, telemetri, Buzzer/Alarm guvenligi.

NOT: Bu testlerin tamami sentetik/cevrimdisidir; gercek ESP32-CAM, PIR veya buzzer donanimi kullanilmaz.
"""
from __future__ import annotations

import io
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from app.camera.base import CameraSource
from app.camera.esp32 import ESP32CameraSource, fetch_esp32_telemetry, send_esp32_buzzer_command
from app.config import Config, ConfigError
from app.database.events import EventStore
from app.main import create_app
from app.sensors import (
    AI_THINKER_CAMERA_PINS,
    AI_THINKER_RESERVED_PINS,
    AlarmController,
    AlarmError,
    PirStateMachine,
    PirTelemetryService,
    validate_aux_gpios,
)


def _jpeg_bytes(w: int = 320, h: int = 240) -> bytes:
    img = np.full((h, w, 3), (90, 120, 110), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    assert ok
    return buf.tobytes()


class _FakeCamera(CameraSource):
    name = "fake-esp32"

    def __init__(self) -> None:
        self._open = False
        self._frame = np.full((480, 640, 3), (80, 90, 100), dtype=np.uint8)

    def open(self) -> None:
        self._open = True

    def read(self):
        time.sleep(0.02)
        return (True, self._frame.copy()) if self._open else (False, None)

    def release(self) -> None:
        self._open = False

    def is_open(self) -> bool:
        return self._open


class _DummyDetector:
    device = "cpu"

    def load(self) -> None:
        pass

    def detect(self, frame):
        return []


def _login(client, app) -> str:
    app.extensions["visionguard"]["auth"].create_admin("admin", "StrongPass!Phase3A#99")
    csrf0 = client.get("/api/auth/session").get_json()["data"]["csrf_token"]
    r = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "StrongPass!Phase3A#99"},
        headers={"X-CSRF-Token": csrf0},
    )
    assert r.status_code == 200
    return client.get("/api/auth/session").get_json()["data"]["csrf_token"]


# ------------------------------------------------------------------ 1. GPIO & Firmware guvenlik
def test_gpio_policy_accepts_safe_pins_and_rejects_conflicts(tmp_path: Path):
    assert validate_aux_gpios(13, 14) is None
    assert validate_aux_gpios(13, 15) is None
    assert validate_aux_gpios(14, 13) is None

    # Ayni pin cakismasi reddedilmeli
    assert validate_aux_gpios(13, 13) is not None

    # OV5640 kamera pinleri ve kritik sistem/boot/PSRAM pinleri reddedilmeli
    for bad_pin in sorted(AI_THINKER_CAMERA_PINS | set(AI_THINKER_RESERVED_PINS.keys())):
        assert validate_aux_gpios(bad_pin, 14) is not None, f"GPIO{bad_pin} reddedilmeliydi"
        assert validate_aux_gpios(13, bad_pin) is not None, f"GPIO{bad_pin} reddedilmeliydi"

    # Config dogrulamasi da ayni kurallari uygulamali
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, pir_gpio=12, buzzer_gpio=14)  # MTDI flash voltaj pini
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, pir_gpio=16, buzzer_gpio=14)  # PSRAM CS
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, pir_gpio=13, buzzer_gpio=13)  # ayni pin

    # Varsayilan Config: PIR=13, Buzzer=14, donanim kilidi KAPALI
    cfg = Config(data_dir=tmp_path)
    assert cfg.pir_gpio == 13
    assert cfg.buzzer_gpio == 14
    assert cfg.buzzer_hardware_enabled is False
    assert cfg.esp32_telemetry_port == 82


def test_firmware_defaults_keep_buzzer_hardware_locked_off():
    fw_dir = Path("firmware/esp32cam")
    pir_h = (fw_dir / "pir_sensor.h").read_text(encoding="utf-8")
    bz_h = (fw_dir / "buzzer_ctrl.h").read_text(encoding="utf-8")
    ino = (fw_dir / "esp32cam.ino").read_text(encoding="utf-8")

    assert "#define VG_PIR_GPIO           13" in pir_h
    assert "#define VG_BUZZER_HARDWARE_ENABLED 0" in bz_h
    assert "#define VG_BUZZER_GPIO             14" in bz_h
    assert "#define CTRL_PORT          82" in ino
    assert "X-VG-PIR-State:" in ino
    assert "tokenOk(" in ino
    assert "buzzerBegin();" in ino and "pirBegin();" in ino


# ------------------------------------------------------------------ 2. PIR kalibrasyon, HIGH/LOW, debounce, cooldown
def test_pir_state_machine_warmup_debounce_cooldown_and_stuck_high():
    sm = PirStateMachine(
        enabled=True,
        gpio=13,
        warmup_seconds=30.0,
        debounce_ms=150,
        cooldown_seconds=5.0,
        stuck_high_seconds=60.0,
        start_time=0.0,
    )
    # 1) Kalibrasyon (warming_up) sirasinda HIGH sinyalleri hareket uretmemeli
    assert sm.snapshot(0.0)["state"] == "warming_up"
    assert sm.update(True, 1.0) is None
    assert sm.update(True, 15.0) is None
    assert sm.update(True, 29.9) is None
    snap = sm.snapshot(29.9)
    assert snap["state"] == "warming_up"
    assert snap["event_id"] == 0 and snap["motion_count"] == 0

    # 2) Kalibrasyon bittiginde idle'a gecmeli
    assert sm.update(False, 30.0) is None
    assert sm.snapshot(30.0)["state"] == "idle"

    # 3) Debounce filtresi: 150 ms'den kisa parazit sicramasi yoksayilmali
    assert sm.update(True, 31.00) is None
    assert sm.update(True, 31.10) is None  # 100 ms < 150 ms
    assert sm.update(False, 31.12) is None
    assert sm.snapshot(31.12)["event_id"] == 0
    assert sm.snapshot(31.12)["state"] == "idle"

    # 4) Gercek HIGH (>= 150 ms) -> motion_start, ardindan LOW (>= 150 ms) -> motion_end
    assert sm.update(True, 32.00) is None
    assert sm.update(True, 32.16) == "motion_start"
    s_mot = sm.snapshot(32.16)
    assert s_mot["state"] == "motion" and s_mot["motion_active"] is True
    assert s_mot["event_id"] == 1 and s_mot["motion_count"] == 1

    assert sm.update(False, 33.00) is None
    assert sm.update(False, 33.16) == "motion_end"
    assert sm.snapshot(33.16)["state"] == "idle"

    # 5) Cooldown (5 sn): t=34.0'da gelen yeni HIGH (32.16 + 5 = 37.16 oncesi) yeni olay acmamali
    assert sm.update(True, 34.00) is None
    assert sm.update(True, 34.20) is None
    assert sm.snapshot(34.20)["event_id"] == 1
    assert sm.update(False, 35.00) is None
    assert sm.update(False, 35.20) is None

    # 6) Cooldown sonrasi (t=38.0) -> event_id=2
    assert sm.update(True, 38.00) is None
    assert sm.update(True, 38.20) == "motion_start"
    assert sm.snapshot(38.20)["event_id"] == 2 and sm.snapshot(38.20)["motion_count"] == 2

    # 7) Asiri uzun takili HIGH (>= 60 sn) -> unknown uyari durumu, LOW olunca tekrar idle
    assert sm.update(True, 100.0) is None
    s_fault = sm.snapshot(100.0)
    assert s_fault["state"] == "unknown" and s_fault["stuck_high_fault"] is True
    assert sm.update(False, 101.0) is None
    assert sm.update(False, 101.2) is None
    assert sm.snapshot(101.2)["state"] == "idle" and sm.snapshot(101.2)["stuck_high_fault"] is False


# ------------------------------------------------------------------ 3. Tekrar engelleme & YOLO ayrimi
def test_pir_telemetry_dedup_reboot_and_separation_from_yolo_events(tmp_path: Path):
    store = EventStore(tmp_path / "vg.db")
    now_box = [100.0]
    pir_callbacks: List[int] = []

    svc = PirTelemetryService(
        store=store,
        enabled=True,
        gpio=13,
        source_name="esp32cam:127.0.0.1",
        min_dedup_seconds=2.0,
        person_present_fn=lambda: False,  # YOLO insan gormuyor
        on_motion_start=lambda eid, _meta: pir_callbacks.append(eid),
        clock=lambda: now_box[0],
        wall_clock=lambda: datetime.now(timezone.utc),
    )

    # Ayni event_id=1 ile 3 kez tekrarlanan telemetri -> YALNIZCA 1 kayit!
    payload1 = {"uptime_s": 50, "pir": {"state": "motion", "motion_active": True, "raw_high": True, "event_id": 1, "motion_count": 1, "gpio": 13}}
    eid1 = svc.ingest_telemetry(payload1, channel="ctrl_port")
    assert eid1 is not None
    now_box[0] = 100.5
    assert svc.ingest_telemetry(payload1, channel="stream_header") is None
    now_box[0] = 101.0
    assert svc.ingest_telemetry(payload1, channel="ctrl_port") is None
    assert store.count_pir_total() == 1
    assert len(pir_callbacks) == 1

    # Hareket bitisi -> ended_at ve duration_seconds guncellenmeli
    now_box[0] = 103.5
    assert svc.ingest_telemetry({"uptime_s": 53, "pir": {"state": "idle", "motion_active": False, "event_id": 1, "motion_count": 1, "gpio": 13}}) is None
    evs = store.list_pir_events()
    assert len(evs) == 1
    assert evs[0]["ended_at"] is not None and evs[0]["duration_seconds"] == pytest.approx(3.5, abs=0.05)
    assert evs[0]["yolo_person_seen"] is False

    # KRITIK: PIR hareketi tek basina YOLO `events` (insan) tablosuna kayit acmamali!
    assert store.count_total() == 0

    # ESP32 yeniden baslatma simulasyonu: uptime dustu (10 < 53) ve event_id tekrar 1 oldu -> yeni olay kaydedilmeli
    now_box[0] = 110.0
    eid2 = svc.ingest_telemetry({"uptime_s": 10, "pir": {"state": "motion", "motion_active": True, "event_id": 1, "motion_count": 1, "gpio": 13}})
    assert eid2 is not None and eid2 != eid1
    assert store.count_pir_total() == 2
    assert store.count_total() == 0


# ------------------------------------------------------------------ 4. Buzzer guvenligi, sure siniri, kurallar
def test_alarm_controller_default_silent_and_hardware_lock():
    calls: List[str] = []
    ctl = AlarmController(
        hardware_enabled=False,
        gpio=14,
        duration_seconds=5.0,
        max_duration_seconds=15.0,
        cooldown_seconds=10.0,
        transport_start=lambda ms, src: calls.append(f"start:{ms}:{src}") or {},
        transport_stop=lambda: calls.append("stop") or {},
    )
    st = ctl.status()
    assert st["hardware_enabled"] is False
    assert st["armed"] is False
    assert st["active"] is False
    assert st["pir_alarm_enabled"] is False
    assert st["yolo_alarm_enabled"] is False

    # Donanim kilidi kapaliyken kurma ve manuel baslatma 409 donmeli, transport asla cagrilmamali
    with pytest.raises(AlarmError) as e1:
        ctl.configure(armed=True)
    assert e1.value.code == "hardware_not_ready" and e1.value.status_code == 409

    with pytest.raises(AlarmError) as e2:
        ctl.manual_start()
    assert e2.value.code == "hardware_not_ready" and e2.value.status_code == 409

    # Yazilim kurallari onceden ayarlanabilir ama donanim kilidi kapaliyken alarm calismaz
    ctl.configure(pir_alarm_enabled=True, yolo_alarm_enabled=True)
    assert ctl.on_pir_motion(1) is False
    assert ctl.on_yolo_person(1, 0.9) is False
    assert calls == []


def test_alarm_controller_simulated_rules_duration_cap_and_cooldown():
    calls: List[str] = []
    now_box = [100.0]
    ctl = AlarmController(
        hardware_enabled=True,  # yalnizca cevrimdisi birim testi (gercek GPIO yok)
        gpio=14,
        duration_seconds=1.0,
        max_duration_seconds=2.0,
        cooldown_seconds=10.0,
        transport_start=lambda ms, src: calls.append(f"start:{ms}:{src}") or {},
        transport_stop=lambda: calls.append("stop") or {},
        clock=lambda: now_box[0],
    )
    try:
        # Kapaliyken (armed=False) PIR veya YOLO asla alarm calmamali
        ctl.configure(pir_alarm_enabled=True, yolo_alarm_enabled=True)
        assert ctl.on_pir_motion(1) is False
        assert ctl.on_yolo_person(1, 0.92) is False
        assert calls == []

        # Sistem kurulup yalniz PIR kurali acikken: YOLO calmaz, PIR calar
        ctl.configure(armed=True, pir_alarm_enabled=True, yolo_alarm_enabled=False)
        assert ctl.on_yolo_person(2, 0.95) is False
        assert ctl.on_pir_motion(10) is True
        assert calls[-1] == "start:1000:pir"
        assert ctl.status()["active"] is True and ctl.status()["active_source"] == "pir"

        # Durdurma -> guvenli pasif durum
        ctl.stop(reason="manual")
        assert calls[-1] == "stop"
        assert ctl.status()["active"] is False

        # Cooldown icinde tekrar manuel tetikleme 429 donmeli
        with pytest.raises(AlarmError) as e_cd:
            ctl.manual_start()
        assert e_cd.value.code == "cooldown_active" and e_cd.value.status_code == 429

        # Cooldown bittikten sonra 99 sn istense bile max_duration (2 sn) ile sinirlanmali
        now_box[0] = 115.0
        ctl.manual_start(duration_seconds=99.0)
        assert calls[-1] == "start:2000:manual"

        # Devre disi birakilinca (armed=False) aktif alarm derhal pasif duruma cekilmeli
        ctl.configure(armed=False)
        assert ctl.status()["active"] is False
        assert calls[-1] == "stop"

        # Yalniz YOLO kurali acikken: PIR calmaz, YOLO calar
        now_box[0] = 130.0
        ctl.configure(armed=True, pir_alarm_enabled=False, yolo_alarm_enabled=True)
        assert ctl.on_pir_motion(11) is False
        assert ctl.on_yolo_person(1, 0.88) is True
        assert calls[-1] == "start:1000:yolo"
    finally:
        ctl.shutdown()
        assert ctl.status()["active"] is False and ctl.status()["armed"] is False


# ------------------------------------------------------------------ 5. Non-blocking ayri telemetri portu + MJPEG baslik + reconnect
def test_nonblocking_telemetry_port_and_stream_headers_with_token_auth(tmp_path: Path):
    secret = "TEST-ESP32-SECRET-TOKEN-3A"
    frame_jpg = _jpeg_bytes()
    url = "http://127.0.0.1:81/stream"
    seen_ports: List[int] = []

    def fake_req(method, host, port, path, token, **kwargs):
        seen_ports.append(port)
        if token != secret:
            return 401, {}, b"unauthorized"
        if method == "GET" and path == "/telemetry":
            body = json.dumps({
                "camera_ok": True, "uptime_s": 120,
                "pir": {"enabled": True, "gpio": 13, "state": "motion", "raw_high": True,
                        "motion_active": True, "event_id": 1, "motion_count": 1, "warmup_remaining_ms": 0},
                "buzzer": {"hardware_enabled": False, "gpio": 14, "active": False},
            }).encode()
            return 200, {}, body
        if method == "POST" and path.startswith("/buzzer/start"):
            return 409, {}, json.dumps({"ok": False, "error": "buzzer_hardware_disabled"}).encode()
        return 404, {}, b"yok"

    store = EventStore(tmp_path / "vg.db")
    svc = PirTelemetryService(store=store, enabled=True, gpio=13, min_dedup_seconds=0.1)

    with patch("app.camera.esp32.single_packet_http_request", side_effect=fake_req):
        # 1) Ayri telemetri portu (82) kullanilir ve token olmadan 401 reddedilir
        with pytest.raises(Exception, match="kimlik"):
            fetch_esp32_telemetry(url, None, telemetry_port=82)
        assert seen_ports[-1] == 82

        # 2) Buzzer donanim kilidi kapaliyken POST /buzzer/start 409 reddedilir
        with pytest.raises(Exception, match="buzzer_hardware_disabled"):
            send_esp32_buzzer_command(url, secret, action="start", telemetry_port=82)
        assert seen_ports[-1] == 82

        # 3) Ayri porttan /telemetry /stream portunu (81) bloke etmeden okunur
        tele = fetch_esp32_telemetry(url, secret, telemetry_port=82)
        assert tele["pir"]["state"] == "motion"
        svc.ingest_telemetry(tele, channel="ctrl_port")
        assert store.count_pir_total() == 1

    # 4) MJPEG /stream parca basliklarindan X-VG-PIR-* ayristirma + kopma/toparlanma testi
    cam = ESP32CameraSource(
        url, secret, disable_lenc=True,
        on_telemetry=svc.ingest_stream_headers,
        on_disconnect=svc.mark_stream_disconnected,
    )
    raw_part = (
        f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame_jpg)}\r\n"
        f"X-VG-PIR-State: motion\r\nX-VG-PIR-Event-Id: 1\r\nX-VG-PIR-Count: 1\r\n"
        f"X-VG-PIR-Raw: 1\r\nX-VG-Buzzer-State: hw_disabled\r\n\r\n"
    ).encode("ascii") + frame_jpg + b"\r\n"
    parsed = cam._read_part(SimpleNamespace(fp=io.BytesIO(raw_part)))
    assert parsed is not None
    jpeg_out, hdrs = parsed
    assert jpeg_out == frame_jpg
    assert hdrs["x-vg-pir-state"] == "motion" and hdrs["x-vg-pir-event-id"] == "1"
    svc.ingest_stream_headers(hdrs)
    assert store.count_pir_total() == 1  # ayni event_id tekrar kaydedilmedi!

    # Kopma -> offline/hareket kapanir -> yeniden baglantida idle olarak toparlanir
    svc.mark_stream_disconnected()
    assert svc.status()["state"] == "offline" and svc.status()["motion_active"] is False
    svc.ingest_stream_headers({"x-vg-pir-state": "idle", "x-vg-pir-event-id": "1", "x-vg-pir-count": "1", "x-vg-pir-raw": "0"})
    assert svc.status()["state"] == "idle" and svc.status()["telemetry_online"] is True
    assert store.count_pir_total() == 1


# ------------------------------------------------------------------ 6. Flask API auth, CSRF, Origin, token sizinti kontrolu
def test_phase3a_web_api_auth_csrf_and_hardware_lock(tmp_path: Path):
    secret_esp32 = "SUPER-SECRET-ESP32-TOKEN-PHASE3A-XYZ"
    cfg = Config(
        data_dir=tmp_path,
        auth_required=True,
        video_enabled=False,
        camera_source="esp32",
        esp32_url="http://127.0.0.1:81/stream",
        esp32_token=secret_esp32,
        buzzer_hardware_enabled=False,
        min_free_gb=0.001,
    )
    app = create_app(cfg, camera_factory=_FakeCamera, detector=_DummyDetector(), start_pipeline=True)
    client = app.test_client()
    vg = app.extensions["visionguard"]
    try:
        # Oturumsuz GET -> 401
        assert client.get("/api/pir/events").status_code == 401
        assert client.get("/api/alarm/status").status_code == 401
        # CSRF olmadan POST -> 403
        assert client.post("/api/alarm/trigger", json={}).status_code == 403
        assert client.post("/api/alarm/config", json={"armed": True}).status_code == 403

        csrf = _login(client, app)

        # Hatali Origin -> 403
        r_orig = client.post(
            "/api/alarm/config",
            json={"pir_alarm_enabled": True},
            headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"},
        )
        assert r_orig.status_code == 403

        # Status & config icinde PIR/Alarm alanlari var ve ESP32 token sizintisi YOK
        r_st = client.get("/api/status")
        assert r_st.status_code == 200
        assert secret_esp32 not in r_st.get_data(as_text=True)
        st = r_st.get_json()["data"]
        assert st["pir"]["gpio"] == 13
        assert st["alarm"]["hardware_enabled"] is False
        assert st["alarm"]["armed"] is False and st["alarm"]["active"] is False

        r_cfg = client.get("/api/config")
        assert r_cfg.status_code == 200
        assert secret_esp32 not in r_cfg.get_data(as_text=True)
        assert r_cfg.get_json()["data"]["sensors"]["buzzer_hardware_enabled"] is False

        # Donanim kilidi kapaliyken armed=True ve manuel trigger -> 409 hardware_not_ready
        r_arm = client.post("/api/alarm/config", json={"armed": True}, headers={"X-CSRF-Token": csrf})
        assert r_arm.status_code == 409 and r_arm.get_json()["error"]["code"] == "hardware_not_ready"
        r_trig = client.post("/api/alarm/trigger", json={}, headers={"X-CSRF-Token": csrf})
        assert r_trig.status_code == 409 and r_trig.get_json()["error"]["code"] == "hardware_not_ready"

        # PIR ve YOLO kurallari ayri ayri kaydedilebilir ama alarm kapali kalir
        r_rule = client.post(
            "/api/alarm/config",
            json={"pir_alarm_enabled": True, "yolo_alarm_enabled": False},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_rule.status_code == 200
        ad = r_rule.get_json()["data"]
        assert ad["pir_alarm_enabled"] is True and ad["yolo_alarm_enabled"] is False and ad["armed"] is False

        # Stop her zaman guvenli 200 donmeli
        assert client.post("/api/alarm/stop", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200

        # Sentetik PIR olayi -> /api/pir/events'ta gorunur, /api/events'ta (YOLO) gorunmez
        vg["pir"].ingest_telemetry({"uptime_s": 80, "pir": {"state": "motion", "motion_active": True, "event_id": 1, "motion_count": 1, "gpio": 13}})
        r_pe = client.get("/api/pir/events")
        assert r_pe.status_code == 200 and r_pe.get_json()["data"]["total"] == 1
        assert client.get("/api/events").get_json()["data"]["total"] == 0
    finally:
        vg["pir"].stop()
        vg["alarm"].shutdown()
        vg["pipeline"].stop()
