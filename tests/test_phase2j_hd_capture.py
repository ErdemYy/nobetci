"""Phase 2J cevrimdisi testleri: 3 MP fotograf koordinasyonu, kalici lenc=0, guvenlik ve toparlanma."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from app.camera.base import CameraError, CameraSource
from app.camera.esp32 import ESP32CameraSource, capture_hd_jpeg
from app.config import Config
from app.database.events import MANUAL_3MP, PHOTO_ONLY
from app.main import create_app
from app.pipeline import HdCaptureError, VideoPipeline
from app.recording.photo_recorder import PhotoRecorder


def _make_jpeg(w: int, h: int, color_bgr=(190, 130, 170), quality: int = 85) -> bytes:
    img = np.full((h, w, 3), color_bgr, dtype=np.uint8)
    img[:, w // 2 :] = (95, 90, 105)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return buf.tobytes()


class _TraceCamera(CameraSource):
    """Acma/okuma/kapatma sirasini kaydeden sentetik kamera (yarisma & koordinasyon testi)."""

    name = "esp32cam:127.0.0.1"

    def __init__(self, trace: List[str], *, fail_open: bool = False) -> None:
        self._trace = trace
        self._fail_open = fail_open
        self._open = False

    def open(self) -> None:
        if self._fail_open:
            raise CameraError("test baglanti hatasi")
        self._open = True
        self._trace.append("open")

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        if not self._open:
            return False, None
        time.sleep(0.02)
        return True, np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)

    def release(self) -> None:
        if self._open:
            self._open = False
            self._trace.append("release")

    def is_open(self) -> bool:
        return self._open


class _DummyDetector:
    device = "cpu"
    loaded = True

    def load(self) -> None:
        pass

    def detect(self, frame):
        return []


def _wait_until(pred, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.03)
    return False


def _login(client, app):
    app.extensions["visionguard"]["auth"].create_admin("admin", "Guclu-Parola-2026-Xy!")
    r = client.get("/api/auth/session")
    csrf = r.get_json()["data"]["csrf_token"]
    r2 = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "Guclu-Parola-2026-Xy!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r2.status_code == 200
    return r2.get_json()["data"]["csrf_token"]


def test_save_manual_3mp_preserves_raw_without_recompression(tmp_path: Path):
    rec = PhotoRecorder(tmp_path / "recordings")
    raw_3mp = _make_jpeg(2048, 1536, quality=88)
    when = datetime.now(timezone.utc).astimezone()

    # Renk duzeltme kapaliyken: orijinal JPEG bayt-bayt degistirilmeden saklanir
    res_off = rec.save_manual_3mp(raw_3mp, when, color_correction="off")
    assert res_off["width"] == 2048 and res_off["height"] == 1536
    assert res_off["raw_photo_path"] is None
    assert (tmp_path / "recordings" / res_off["photo_path"]).read_bytes() == raw_3mp

    # spatial_wb_soft acikken: hem ham orijinal bayt-bayt korunur hem 2048x1536 duzeltilmis turev uretilir
    res_cc = rec.save_manual_3mp(raw_3mp, when, color_correction="spatial_wb_soft")
    assert res_cc["width"] == 2048 and res_cc["height"] == 1536
    assert res_cc["raw_photo_path"] is not None
    assert (tmp_path / "recordings" / res_cc["raw_photo_path"]).read_bytes() == raw_3mp
    corr_img = cv2.imread(str(tmp_path / "recordings" / res_cc["photo_path"]))
    assert corr_img is not None and corr_img.shape[:2] == (1536, 2048)


def test_save_manual_3mp_rejects_corrupt_or_wrong_resolution(tmp_path: Path):
    rec = PhotoRecorder(tmp_path / "recordings")
    when = datetime.now(timezone.utc).astimezone()

    with pytest.raises(ValueError):
        rec.save_manual_3mp(b"\xff\xd8truncated", when)
    with pytest.raises(ValueError):
        rec.save_manual_3mp(_make_jpeg(640, 480), when)


def test_hd_capture_coordination_pauses_stream_captures_and_resumes(tmp_path: Path):
    trace: List[str] = []
    raw_3mp = _make_jpeg(2048, 1536)

    def fake_hd() -> bytes:
        trace.append("capture_hd")
        return raw_3mp

    cfg = Config(
        data_dir=tmp_path,
        auth_required=False,
        video_enabled=False,
        color_correction="spatial_wb_soft",
        min_free_gb=0.001,
    )
    app = create_app(
        cfg,
        camera_factory=lambda: _TraceCamera(trace),
        detector=_DummyDetector(),
        start_pipeline=True,
        hd_capture_fn=fake_hd,
    )
    pipe: VideoPipeline = app.extensions["visionguard"]["pipeline"]
    pipe._hd_settle_seconds = 0.0
    try:
        assert _wait_until(lambda: pipe.status()["camera"]["connected"])
        ev = pipe.capture_hd_photo()
        assert ev["event_type"] == MANUAL_3MP
        assert ev["recording_status"] == PHOTO_ONLY
        assert ev["photo_width"] == 2048 and ev["photo_height"] == 1536
        assert ev["photo_size_bytes"] > 0 and ev["raw_photo_path"]

        # Yayin otomatik yeniden baslamis olmali
        assert _wait_until(lambda: trace.count("open") >= 2 and pipe.status()["camera"]["connected"])
        # Kesin sira: once open -> release -> capture_hd -> yeni open
        rel_idx = trace.index("release")
        hd_idx = trace.index("capture_hd")
        second_open = trace.index("open", 1)
        assert rel_idx < hd_idx < second_open, trace
    finally:
        pipe.stop()


def test_hd_capture_recovers_stream_after_failure_and_bad_jpeg(tmp_path: Path):
    trace: List[str] = []
    mode = {"behavior": "error"}

    def flaky_hd() -> bytes:
        trace.append("capture_hd_" + mode["behavior"])
        if mode["behavior"] == "error":
            raise CameraError("ESP32 yanit vermedi")
        if mode["behavior"] == "bad_res":
            return _make_jpeg(640, 480)
        return _make_jpeg(2048, 1536)

    cfg = Config(data_dir=tmp_path, auth_required=False, video_enabled=False, min_free_gb=0.001)
    app = create_app(
        cfg,
        camera_factory=lambda: _TraceCamera(trace),
        detector=_DummyDetector(),
        start_pipeline=True,
        hd_capture_fn=flaky_hd,
    )
    pipe: VideoPipeline = app.extensions["visionguard"]["pipeline"]
    pipe._hd_settle_seconds = 0.0
    try:
        assert _wait_until(lambda: pipe.status()["camera"]["connected"])
        with pytest.raises(HdCaptureError) as e1:
            pipe.capture_hd_photo()
        assert e1.value.code == "camera_capture_failed"
        assert _wait_until(lambda: pipe.status()["camera"]["connected"])

        mode["behavior"] = "bad_res"
        with pytest.raises(HdCaptureError) as e2:
            pipe.capture_hd_photo()
        assert e2.value.code == "invalid_image"
        assert _wait_until(lambda: pipe.status()["camera"]["connected"])

        # Basarisiz denemelerden sonra yeni cekim basariyla calismali
        mode["behavior"] = "ok"
        ev = pipe.capture_hd_photo()
        assert ev["photo_width"] == 2048 and ev["photo_height"] == 1536
        assert _wait_until(lambda: pipe.status()["camera"]["connected"])
    finally:
        pipe.stop()


def test_hd_capture_rejected_during_active_recording_and_concurrent_requests(tmp_path: Path):
    from app.detection.person_detector import Detection

    trace: List[str] = []
    started = threading.Event()
    gate = threading.Event()
    raw_3mp = _make_jpeg(2048, 1536)
    person_on = {"on": True}

    class _ToggleDetector:
        device = "cpu"
        loaded = True

        def load(self) -> None:
            pass

        def detect(self, frame):
            return [Detection(120, 80, 360, 420, 0.92)] if person_on["on"] else []

    def slow_hd() -> bytes:
        started.set()
        gate.wait(timeout=3.0)
        return raw_3mp

    cfg = Config(
        data_dir=tmp_path,
        auth_required=False,
        video_enabled=True,
        pre_event_seconds=0.5,
        post_event_seconds=0.4,
        min_free_gb=0.001,
    )
    app = create_app(
        cfg,
        camera_factory=lambda: _TraceCamera(trace),
        detector=_ToggleDetector(),
        start_pipeline=True,
        hd_capture_fn=slow_hd,
    )
    pipe: VideoPipeline = app.extensions["visionguard"]["pipeline"]
    pipe._hd_settle_seconds = 0.0
    rec = app.extensions["visionguard"]["recording"]
    try:
        # 1) Gercek aktif video kaydi baslasin -> 3 MP cekimi 409 recording_active ile reddedilmeli
        assert _wait_until(lambda: rec.status()["active"], timeout=6.0)
        with pytest.raises(HdCaptureError) as exc:
            pipe.capture_hd_photo()
        assert exc.value.status_code == 409 and exc.value.code == "recording_active"
        assert "release" not in trace  # aktif kayit sirasinda canli yayin kesilmemeli!

        # Kaydin dogal olarak bitmesini bekle (kesintisiz COMPLETED)
        person_on["on"] = False
        assert _wait_until(lambda: not rec.status()["active"] and not rec._pending, timeout=8.0)

        # 2) Kayit bittikten sonra iki eszamanli cekim istegi: ikincisi 409 capture_in_progress almali
        out = {}

        def t1():
            out["ev"] = pipe.capture_hd_photo()

        th = threading.Thread(target=t1)
        th.start()
        assert started.wait(timeout=3.0)
        with pytest.raises(HdCaptureError) as exc2:
            pipe.capture_hd_photo()
        assert exc2.value.status_code == 409 and exc2.value.code == "capture_in_progress"
        gate.set()
        th.join(timeout=5.0)
        assert out["ev"]["photo_width"] == 2048
    finally:
        gate.set()
        pipe.stop()


def test_hd_capture_api_auth_csrf_download_and_no_esp32_token_leak(tmp_path: Path):
    trace: List[str] = []
    raw_3mp = _make_jpeg(2048, 1536)
    secret_esp32 = "SUPER-SECRET-ESP32-TOKEN-DO-NOT-EXPOSE-123456"

    cfg = Config(
        data_dir=tmp_path,
        auth_required=True,
        video_enabled=False,
        camera_source="esp32",
        esp32_url="http://127.0.0.1:81/stream",
        esp32_token=secret_esp32,
        color_correction="spatial_wb_soft",
        min_free_gb=0.001,
    )
    app = create_app(
        cfg,
        camera_factory=lambda: _TraceCamera(trace),
        detector=_DummyDetector(),
        start_pipeline=True,
        hd_capture_fn=lambda: raw_3mp,
    )
    pipe: VideoPipeline = app.extensions["visionguard"]["pipeline"]
    pipe._hd_settle_seconds = 0.0
    client = app.test_client()
    try:
        assert _wait_until(lambda: pipe.status()["camera"]["connected"])
        # CSRF olmadan POST -> 403
        assert client.post("/api/camera/capture-hd").status_code == 403
        # Oturumsuz + CSRF ile -> 401
        csrf_anon = client.get("/api/auth/session").get_json()["data"]["csrf_token"]
        assert client.post("/api/camera/capture-hd", headers={"X-CSRF-Token": csrf_anon}).status_code == 401

        # Oturumlu + CSRF -> 201 Created
        csrf = _login(client, app)
        r = client.post("/api/camera/capture-hd", headers={"X-CSRF-Token": csrf})
        assert r.status_code == 201
        assert secret_esp32 not in r.get_data(as_text=True)
        ev = r.get_json()["data"]
        assert ev["is_manual_3mp"] is True
        assert ev["photo_width"] == 2048 and ev["photo_height"] == 1536
        assert ev["photo_download_url"] and ev["raw_photo_download_url"]

        # Goruntuleme ve indirme (duzeltilmis + ham orijinal)
        r_view = client.get(ev["photo_url"])
        assert r_view.status_code == 200 and r_view.mimetype == "image/jpeg"
        r_dl = client.get(ev["photo_download_url"])
        assert r_dl.status_code == 200 and "attachment" in r_dl.headers.get("Content-Disposition", "")
        r_raw = client.get(ev["raw_photo_download_url"])
        assert r_raw.status_code == 200 and r_raw.data == raw_3mp
        assert client.get(ev["photo_url"] + "?variant=../../etc").status_code == 400

        # Frontend JS dosyalarinda ESP32 token/baslik sizintisi yok
        for js in (Path("app/web/static/js")).glob("*.js"):
            txt = js.read_text(encoding="utf-8")
            assert "VG_ESP32_TOKEN" not in txt and "X-VG-Token" not in txt
    finally:
        pipe.stop()


def test_persistent_lenc0_applied_on_connect_reconnect_and_safe_fallback():
    calls: List[str] = []

    def fake_get(host, port, path, token, **kwargs):
        calls.append(path)
        if path == "/sensor?lenc=0":
            return 200, {}, json.dumps({"pid": "0x5640", "lenc": 0}).encode()
        return 404, {}, b"yok"

    # 1) Ilk baglanti ve yeniden baglantida /sensor?lenc=0 uygulanir
    with patch("app.camera.esp32.single_packet_http_get", side_effect=fake_get):
        s1 = ESP32CameraSource("http://127.0.0.1:81/stream", "tok123", disable_lenc=True)
        s1._apply_sensor_init()
        assert s1.info()["sensor_lenc_applied"] is True
        s2 = ESP32CameraSource("http://127.0.0.1:81/stream", "tok123", disable_lenc=True)
        s2._apply_sensor_init()
        assert s2.info()["sensor_lenc_applied"] is True
    assert calls == ["/sensor?lenc=0", "/sensor?lenc=0"]

    # 2) /sensor hata verdiginde kilitlenmeden guvenle devam eder
    with patch("app.camera.esp32.single_packet_http_get", side_effect=CameraError("timeout")):
        s3 = ESP32CameraSource("http://127.0.0.1:81/stream", "tok123", disable_lenc=True)
        s3._apply_sensor_init()  # istisna firlatmamali
        assert s3.info()["sensor_lenc_applied"] is False

    # 3) disable_lenc=False iken /sensor hic cagrilmaz (geri alinabilir)
    calls.clear()
    with patch("app.camera.esp32.single_packet_http_get", side_effect=fake_get):
        s4 = ESP32CameraSource("http://127.0.0.1:81/stream", "tok123", disable_lenc=False)
        s4._apply_sensor_init()
    assert calls == []
    assert Config.from_env({"VG_ESP32_DISABLE_LENC": "0"}).esp32_disable_lenc is False


def test_capture_hd_jpeg_helper_validates_status_and_markers():
    good = _make_jpeg(2048, 1536)
    with patch("app.camera.esp32.single_packet_http_get", return_value=(200, {}, good)):
        assert capture_hd_jpeg("http://127.0.0.1:81/stream", "tok") == good
    with patch("app.camera.esp32.single_packet_http_get", return_value=(401, {}, b"unauthorized")):
        with pytest.raises(CameraError):
            capture_hd_jpeg("http://127.0.0.1:81/stream", "tok")
    with patch("app.camera.esp32.single_packet_http_get", return_value=(200, {}, b"\xff\xd8broken")):
        with pytest.raises(CameraError):
            capture_hd_jpeg("http://127.0.0.1:81/stream", "tok")
