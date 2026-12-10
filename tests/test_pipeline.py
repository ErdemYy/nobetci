import time

import pytest

from app.camera.base import CameraError
from app.camera.webcam import WebcamSource
from app.config import Config
from app.main import create_app
from tests.helpers import FakeCamera, FakeDetector, wait_for


def _make(tmp_path, cam, detector=None, cd=15):
    # Phase 1A davranisi (foto + cooldown) video_enabled=False ile korunur; video modu test_recording*.py'de.
    cfg = Config(data_dir=tmp_path, reconnect_interval=0.1, process_fps=30, photo_cooldown=cd,
                 video_enabled=False, auth_required=False)
    app = create_app(cfg, camera_factory=lambda: cam, detector=detector or FakeDetector())
    vg = app.extensions["visionguard"]
    return app, vg["pipeline"], vg["store"]


def test_detection_saves_photo_and_event_once_within_cooldown(tmp_path):
    cam = FakeCamera()
    app, pipe, store = _make(tmp_path, cam)
    try:
        assert wait_for(lambda: store.count_total() >= 1)
        time.sleep(0.5)  # cooldown 15 sn: ikinci kayit olmamali
        assert store.count_total() == 1
        ev = store.list_events()[0]
        assert (tmp_path / "recordings" / ev["photo_path"]).is_file()
        assert ev["person_count"] == 1 and ev["camera_source"] == "fake:0"
        st = pipe.status()
        assert st["person_count"] == 1 and st["camera"]["connected"] and st["detection"]["enabled"]
    finally:
        pipe.stop()
    assert cam.released >= 1 and not cam.opened  # kamera birakildi
    assert pipe.status()["camera"]["state"] == "stopped"


def test_no_detection_no_photo(tmp_path):
    app, pipe, store = _make(tmp_path, FakeCamera(), FakeDetector(detections=[]))
    try:
        assert wait_for(lambda: pipe.status()["fps"] > 0)
        assert store.count_total() == 0 and pipe.status()["person_count"] == 0
    finally:
        pipe.stop()


def test_zero_cooldown_records_repeatedly(tmp_path):
    app, pipe, store = _make(tmp_path, FakeCamera(), cd=0)
    try:
        assert wait_for(lambda: store.count_total() >= 3)
    finally:
        pipe.stop()


def test_camera_missing_goes_to_error_not_crash(tmp_path):
    cam = FakeCamera(fail_open=True)
    app, pipe, _ = _make(tmp_path, cam)
    try:
        assert wait_for(lambda: pipe.status()["camera"]["state"] == "error")
        st = pipe.status()["camera"]
        assert not st["connected"] and "bulunamadi" in st["error"]
        cam.fail_open = False  # kamera takildi -> yeniden baglanmali
        assert wait_for(lambda: pipe.status()["camera"]["state"] == "connected")
    finally:
        pipe.stop()


def test_camera_drop_triggers_reconnect(tmp_path):
    cam = FakeCamera()
    app, pipe, _ = _make(tmp_path, cam, FakeDetector(detections=[]))
    try:
        assert wait_for(lambda: pipe.status()["camera"]["connected"])
        cam.fail_reads = True
        assert wait_for(lambda: pipe.status()["camera"]["state"] == "error", 8)
        cam.fail_reads = False
        assert wait_for(lambda: pipe.status()["camera"]["connected"], 8)
    finally:
        pipe.stop()


def test_save_failure_does_not_crash(tmp_path):
    app, pipe, store = _make(tmp_path, FakeCamera())
    # recordings klasoru yerine dosya koy: yazma basarisiz olur
    pipe.stop()
    rec = tmp_path / "recordings"
    rec.rmdir()
    rec.write_text("dosya, klasor degil")
    pipe.recorder.recordings_dir = rec
    pipe.start()
    try:
        assert wait_for(lambda: pipe.status()["last_save_error"] is not None)
        assert store.count_total() == 0
        assert pipe.status()["camera"]["connected"]  # uygulama calismaya devam ediyor
    finally:
        pipe.stop()


def test_detector_load_failure_reported(tmp_path):
    class Bad(FakeDetector):
        def load(self):
            raise FileNotFoundError("model yok")

    app, pipe, _ = _make(tmp_path, FakeCamera(), Bad())
    try:
        assert wait_for(lambda: pipe.status()["detection"]["state"] == "error")
        assert "model yok" in pipe.status()["detection"]["error"]
    finally:
        pipe.stop()


def test_webcam_open_failure_raises_cameraerror(monkeypatch):
    import app.camera.webcam as w

    class Dead:
        def __init__(self, *a):
            pass

        def isOpened(self):
            return False

        def release(self):
            pass

    monkeypatch.setattr(w.cv2, "VideoCapture", Dead)
    with pytest.raises(CameraError):
        WebcamSource(99).open()
    assert WebcamSource(99).read() == (False, None)
    assert not WebcamSource(99).is_open()


def test_webcam_negative_index():
    with pytest.raises(ValueError):
        WebcamSource(-1)
