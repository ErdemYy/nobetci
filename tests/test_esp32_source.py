"""Phase 2A: ESP32CameraSource — YAZILIM/MOCK testleri.

UYARI: Bu testler gercek ESP32-CAM KULLANMAZ. Firmware davranisini taklit eden yerel bir sahte MJPEG sunucusuyla
calisir; gercek donanim testi yerine GECMEZ (raporda NOT TESTED olarak durur).
"""
import socket
import socketserver
import threading
import time

import cv2
import numpy as np
import pytest

from app.camera.base import CameraError
from app.camera.esp32 import ESP32CameraSource, validate_local_url
from app.config import Config, ConfigError
from app.main import create_app
from tests.helpers import FakeDetector, wait_for

TOKEN = "test-token-0123456789abcdef"


def make_jpeg(i=0, size=(160, 120), quality=70):
    img = np.full((size[1], size[0], 3), 40, np.uint8)
    cv2.rectangle(img, (10 + i % 50, 20), (60 + i % 50, 90), (200, 180, 90), -1)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes()


class MockESP32:
    """Firmware'in /stream davranisini taklit eden sahte sunucu (gercek donanim DEGIL)."""

    def __init__(self, fps=20, token=TOKEN, status=200, drop_after=None, frame_fn=None, ctype="multipart/x-mixed-replace; boundary=frame"):
        self.fps, self.token, self.status, self.drop_after, self.ctype = fps, token, status, drop_after, ctype
        self.frame_fn = frame_fn or make_jpeg
        self.clients = 0
        outer = self

        class H(socketserver.BaseRequestHandler):
            def handle(self):
                sock = self.request
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = sock.recv(2048)
                    if not chunk:
                        return
                    data += chunk
                head = data.decode("latin1").lower()
                if outer.token and f"x-vg-token: {outer.token}".lower() not in head:
                    sock.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    return
                if outer.status != 200:
                    sock.sendall(f"HTTP/1.1 {outer.status} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                    return
                outer.clients += 1
                sock.sendall(f"HTTP/1.1 200 OK\r\nContent-Type: {outer.ctype}\r\nConnection: close\r\n\r\n".encode())
                n = 0
                try:
                    while True:
                        jpg = outer.frame_fn(n)
                        sock.sendall(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpg)).encode()
                                     + b"\r\n\r\n" + jpg + b"\r\n")
                        n += 1
                        if outer.drop_after and n >= outer.drop_after:
                            return
                        time.sleep(1 / outer.fps)
                except OSError:
                    return

        class S(socketserver.ThreadingMixIn, socketserver.TCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = S(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/stream"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def mock():
    m = MockESP32()
    yield m
    m.close()


# ------------------------------------------------------------------ adres dogrulama (guvenlik)
@pytest.mark.parametrize("url", ["http://192.168.1.50:81/stream", "http://10.0.0.7/stream", "http://172.16.4.2:81/stream",
                                 "http://169.254.3.4/stream", "http://127.0.0.1:81/stream", "http://esp32cam.local:81/stream"])
def test_local_addresses_accepted(url):
    host, port, path = validate_local_url(url)
    assert host and port and path.startswith("/")


@pytest.mark.parametrize("url", ["http://8.8.8.8/stream", "http://93.184.216.34:81/stream", "https://192.168.1.5/stream",
                                 "http://example.com/stream", "http://0.0.0.0/stream", "http://user:pw@192.168.1.5/stream",
                                 "http://224.0.0.1/stream", "ftp://192.168.1.5/", "http:///stream"])
def test_public_or_odd_addresses_rejected(url):
    with pytest.raises(CameraError):
        validate_local_url(url)


# ------------------------------------------------------------------ kaynak davranisi
def test_open_read_frames_and_info(mock):
    src = ESP32CameraSource(mock.url, TOKEN)
    src.open()
    try:
        assert src.is_open() and src.name == "esp32cam:127.0.0.1"
        got = 0
        deadline = time.time() + 3
        while got < 8 and time.time() < deadline:
            ok, frame = src.read()
            if ok:
                assert frame.shape == (120, 160, 3) and frame.dtype == np.uint8
                got += 1
        assert got >= 8
        info = src.info()
        assert info["connected"] and info["frames"] >= 8 and 5 < info["fps"] < 40 and info["error"] is None
        assert "token" not in str(info).lower()
    finally:
        src.release()
    src.release()  # birden fazla release guvenli
    assert not src.is_open() and src.read() == (False, None)


def test_wrong_token_reports_clear_error_without_leaking_token(mock):
    with pytest.raises(CameraError) as e:
        ESP32CameraSource(mock.url, "yanlis-anahtar-0000000000").open()
    assert "anahtar" in str(e.value) and "yanlis-anahtar" not in str(e.value)


def test_non_200_and_non_multipart_are_errors():
    for kw in ({"status": 503}, {"ctype": "text/html"}):
        m = MockESP32(**kw)
        try:
            with pytest.raises(CameraError):
                ESP32CameraSource(m.url, TOKEN, connect_timeout=1).open()
        finally:
            m.close()


def test_unreachable_times_out_quickly():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()  # kapali port
    t0 = time.time()
    with pytest.raises(CameraError):
        ESP32CameraSource(f"http://127.0.0.1:{port}/stream", TOKEN, connect_timeout=1).open()
    assert time.time() - t0 < 6


def test_connection_drop_detected_then_reopen_works():
    m = MockESP32(drop_after=5)
    try:
        src = ESP32CameraSource(m.url, TOKEN, poll_timeout=0.1)
        src.open()
        assert wait_for(lambda: not src.is_open(), 4)       # akis kapandi -> kaynak 'kopuk'
        failures = sum(1 for _ in range(5) if src.read() == (False, None))
        assert failures == 5                                  # pipeline'in yeniden baglanma sayaci icin hata doner
        src.open()                                            # yeniden baglanma
        ok = False
        for _ in range(20):
            ok, _f = src.read()
            if ok:
                break
        assert ok
        src.release()
    finally:
        m.close()


def test_oversized_and_corrupt_frames_are_rejected():
    big = MockESP32(frame_fn=lambda n: make_jpeg(n, (640, 480), 100) + b"\x00" * (600 * 1024))
    try:
        with pytest.raises(CameraError):
            ESP32CameraSource(big.url, TOKEN, connect_timeout=1, max_frame_bytes=512 * 1024).open()
    finally:
        big.close()
    bad = MockESP32(frame_fn=lambda n: b"not-a-jpeg" * 10)
    try:
        with pytest.raises(CameraError):
            ESP32CameraSource(bad.url, TOKEN, connect_timeout=1).open()
    finally:
        bad.close()


def test_memory_bounded_keeps_only_latest_frame(mock):
    src = ESP32CameraSource(mock.url, TOKEN)
    src.open()
    time.sleep(1.0)  # okunmadan kare birikir mi?
    assert src.info()["frames"] > 10
    ok, frame = src.read()
    assert ok and frame.nbytes < 1_000_000
    # okunmayan kareler tamponda BIRIKMEZ: tek referans
    assert len([a for a in (src._frame,) if a is not None]) == 1
    src.release()


# ------------------------------------------------------------------ yapilandirma
def test_config_esp32_requires_valid_local_url_and_hides_token(tmp_path):
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, camera_source="esp32")
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, camera_source="esp32", esp32_url="http://8.8.8.8/stream")
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, camera_source="usb")
    c = Config(data_dir=tmp_path, camera_source="esp32", esp32_url="http://192.168.1.50:81/stream", esp32_token="gizli-anahtar-123456")
    assert "gizli-anahtar" not in repr(c)
    e = Config.from_env({"VG_CAMERA_SOURCE": "ESP32", "VG_ESP32_URL": "http://192.168.1.50:81/stream", "VG_ESP32_TOKEN": "x" * 20})
    assert e.camera_source == "esp32" and Config.from_env({}).camera_source == "webcam"


# ------------------------------------------------------------------ pipeline + API (sahte ESP32, FakeDetector)
def test_pipeline_runs_on_mock_esp32_and_serves_stream(tmp_path, mock):
    cfg = Config(data_dir=tmp_path, auth_required=False, min_free_gb=0.001, video_enabled=False, camera_source="esp32",
                 esp32_url=mock.url, esp32_token=TOKEN, reconnect_interval=0.5)
    app = create_app(cfg, detector=FakeDetector(), start_pipeline=True)
    pipe = app.extensions["visionguard"]["pipeline"]
    try:
        assert wait_for(lambda: pipe.status()["camera"]["state"] == "connected", 8)
        st = app.test_client().get("/api/status").get_json()["data"]
        assert st["camera"]["source"] == "esp32cam:127.0.0.1"
        assert app.test_client().get("/api/config").get_json()["data"]["camera"]["source"] == "esp32"
        assert wait_for(lambda: pipe.status()["fps"] > 0, 8)  # algilama dongusu ESP32 karelerini isliyor
    finally:
        pipe.stop()


def test_pipeline_recovers_after_esp32_drops_and_returns(tmp_path):
    m = MockESP32(drop_after=15)  # ~0.75 sn sonra akis kopar; sunucu ayakta -> yeniden baglanir
    cfg = Config(data_dir=tmp_path, auth_required=False, min_free_gb=0.001, video_enabled=False, camera_source="esp32",
                 esp32_url=m.url, esp32_token=TOKEN, reconnect_interval=0.3)
    app = create_app(cfg, detector=FakeDetector(), start_pipeline=True)
    pipe = app.extensions["visionguard"]["pipeline"]
    try:
        assert wait_for(lambda: pipe.status()["camera"]["state"] == "connected", 8)
        assert wait_for(lambda: pipe.status()["camera"]["state"] in ("error", "connecting"), 8)   # kopma yakalandi
        assert wait_for(lambda: pipe.status()["camera"]["state"] == "connected", 10)               # geri geldi
    finally:
        pipe.stop()
        m.close()


def test_event_photo_and_video_recorded_from_mock_esp32_frames(tmp_path):
    """Sahte ESP32 karelerinde (sahte dedektor) olay + fotograf + dogrulanmis video kaydi olusur (GERCEK donanim degil)."""
    from app.recording.codecs import verify_video
    m = MockESP32(fps=15, frame_fn=lambda n: make_jpeg(n, (320, 240)))
    cfg = Config(data_dir=tmp_path, auth_required=False, min_free_gb=0.001, camera_source="esp32", esp32_url=m.url,
                 esp32_token=TOKEN, reconnect_interval=0.3, process_fps=15, pre_event_seconds=0.8, post_event_seconds=0.8,
                 merge_window_seconds=0.0, video_fps=15)
    det = FakeDetector()
    app = create_app(cfg, detector=det, start_pipeline=True)
    vg = app.extensions["visionguard"]
    store, pipe = vg["store"], vg["pipeline"]
    try:
        assert wait_for(lambda: store.count_total() >= 1, 40)
        time.sleep(2.0)
        det.detections = []
        assert wait_for(lambda: store.list_events()[0]["recording_status"] == "COMPLETED", 40)
    finally:
        pipe.stop()
        m.close()
    ev = store.list_events()[0]
    clip = store.get_clips(ev["id"])[0]
    assert ev["camera_source"] == "esp32cam:127.0.0.1"
    assert (cfg.recordings_dir / ev["photo_path"]).is_file()
    v = verify_video(cfg.recordings_dir / clip["video_path"])
    assert v["ok"] and (v["width"], v["height"]) == (320, 240) and clip["verified"] == 1
