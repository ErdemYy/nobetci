"""Local Webcam (bilgisayar kamerasi) ve calisma zamani kaynak degistirme (ESP32-CAM <-> Local Webcam) testleri."""
from __future__ import annotations

import numpy as np
import pytest

from app.camera.base import CameraError, CameraSource
from app.camera.webcam import WebcamSource
from app.config import Config
from app.main import create_app


class _DummyCam(CameraSource):
    name = "dummy:0"
    def open(self):
        raise CameraError("offline")
    def read(self):
        return False, None
    def release(self):
        pass
    def is_open(self):
        return False


class _DummyDet:
    device = "cpu"
    def load(self):
        pass
    def detect(self, _f):
        return []


def test_webcam_single_owner_lock_prevents_concurrent_open(monkeypatch):
    class _FakeCap:
        def __init__(self):
            self._open = True
        def isOpened(self):
            return self._open
        def set(self, *_a):
            return True
        def read(self):
            return True, np.zeros((720, 1280, 3), dtype=np.uint8)
        def release(self):
            self._open = False

    monkeypatch.setattr("app.camera.webcam.cv2.VideoCapture", lambda *_a: _FakeCap())

    w1 = WebcamSource(index=0, width=1280, height=720)
    w2 = WebcamSource(index=0, width=1280, height=720)
    w1.open()
    try:
        assert w1.actual_width == 1280 and w1.actual_height == 720
        with pytest.raises(CameraError, match="kullaniliyor"):
            w2.open()
    finally:
        w1.release()
    # Serbest birakildiktan sonra ikinci acilis basarili olmali
    w2.open()
    w2.release()


def test_webcam_disconnected_raises_clear_error_no_silent_fallback(monkeypatch):
    class _ClosedCap:
        def isOpened(self):
            return False
        def release(self):
            pass

    monkeypatch.setattr("app.camera.webcam.cv2.VideoCapture", lambda *_a: _ClosedCap())
    w = WebcamSource(index=3, width=1280, height=720)
    with pytest.raises(CameraError, match="Windows Gizlilik"):
        w.open()


def test_camera_source_switch_api_auth_csrf_and_persistence(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        camera_source="esp32",
        esp32_url="http://192.168.1.50:81/stream",
        video_enabled=False,
        auth_required=True,
    )
    app = create_app(cfg, camera_factory=lambda: _DummyCam(), detector=_DummyDet(), start_pipeline=False)
    app.extensions["visionguard"]["auth"].create_admin("admin", "StrongGuardPass!Cam#99")
    c = app.test_client()

    # Yetkisiz -> 401/403
    assert c.post("/api/camera/source", json={"source": "webcam"}).status_code in (401, 403)

    csrf0 = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    assert c.post("/api/auth/login", json={"username": "admin", "password": "StrongGuardPass!Cam#99"}, headers={"X-CSRF-Token": csrf0}).status_code == 200
    csrf = c.get("/api/auth/session").get_json()["data"]["csrf_token"]

    # CSRF olmadan -> 403
    assert c.post("/api/camera/source", json={"source": "webcam"}).status_code == 403

    # Gecersiz kaynak -> 400
    assert c.post("/api/camera/source", json={"source": "rtsp"}, headers={"X-CSRF-Token": csrf}).status_code == 400

    # ESP32 -> Local Webcam gecisi
    r1 = c.post("/api/camera/source", json={"source": "webcam"}, headers={"X-CSRF-Token": csrf})
    assert r1.status_code == 200
    d1 = r1.get_json()["data"]
    assert d1["source_type"] == "webcam"
    assert d1["available_sources"] == ["esp32", "webcam"]
    assert d1["webcam"]["requested_resolution"] == "1280x720"
    assert (tmp_path / "camera_source.json").is_file()

    # Tekrar ESP32-CAM'e donus
    r2 = c.post("/api/camera/source", json={"source": "esp32"}, headers={"X-CSRF-Token": csrf})
    assert r2.status_code == 200
    assert r2.get_json()["data"]["source_type"] == "esp32"
