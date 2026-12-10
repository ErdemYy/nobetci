"""Pipeline + gercek codec entegrasyonu (sahte kamera/dedektor; GERCEK webcam testi DEGIL)."""
from app.config import Config, ConfigError
from app.main import create_app
from app.recording.codecs import verify_video
from tests.helpers import FakeCamera, FakeDetector, wait_for

import pytest


def _make(tmp_path, cam, det=None, start=True, **kw):
    base = dict(data_dir=tmp_path, reconnect_interval=0.1, process_fps=15, pre_event_seconds=0.8,
                post_event_seconds=0.8, merge_window_seconds=0.0, min_free_gb=0.001, video_fps=15, auth_required=False)
    base.update(kw)
    app = create_app(Config(**base), camera_factory=lambda: cam, detector=det or FakeDetector(),
                     start_pipeline=start)
    vg = app.extensions["visionguard"]
    return app, vg["pipeline"], vg["store"], vg["config"]


def test_video_config_validation_and_env():
    c = Config.from_env({"VG_PRE_EVENT_SECONDS": "3", "VG_VIDEO_ENABLED": "0", "VG_MAX_STORAGE_GB": "1"})
    assert c.pre_event_seconds == 3 and c.video_enabled is False and c.max_storage_gb == 1
    d = Config()
    assert (d.pre_event_seconds, d.post_event_seconds, d.merge_window_seconds, d.max_event_seconds,
            d.video_fps, d.min_event_confidence, d.max_storage_gb, d.min_free_gb) == (5, 15, 10, 180, 15, 0.5, 5, 2)
    for bad in ({"VG_VIDEO_FPS": "0"}, {"VG_MAX_EVENT_SECONDS": "1"}, {"VG_VIDEO_ENABLED": "maybe"},
                {"VG_MAX_STORAGE_GB": "0"}, {"VG_MIN_EVENT_CONFIDENCE": "2"}):
        with pytest.raises(ConfigError):
            Config.from_env(bad)


def test_detection_produces_real_playable_video_and_completes(tmp_path):
    cam = FakeCamera(size=(320, 240))
    det = FakeDetector()
    app, pipe, store, cfg = _make(tmp_path, cam, det)
    try:
        assert wait_for(lambda: store.count_total() >= 1, 15)
        assert wait_for(lambda: pipe.status()["recording"]["active"], 5)
        import time
        time.sleep(2.0)
        det.detections = []  # insan kayboldu -> post-event sonrasi olay kapanmali
        assert wait_for(lambda: store.list_events()[0]["recording_status"] == "COMPLETED", 15)
    finally:
        pipe.stop()
    ev = store.list_events()[0]
    clip = store.get_clips(ev["id"])[0]
    assert clip["status"] == "COMPLETED" and clip["verified"] == 1 and clip["file_size"] > 0
    path = cfg.recordings_dir / clip["video_path"]
    assert path.is_file() and path.parent.name == "videos"
    v = verify_video(path)
    assert v["ok"] and (v["width"], v["height"]) == (320, 240)
    assert ev["photo_path"] and (cfg.recordings_dir / ev["photo_path"]).is_file()  # onizleme fotografi
    assert ev["video_size_bytes"] == clip["file_size"] and ev["duration_seconds"] > 1.0
    assert ev["person_count"] == 1 and ev["end_time"]
    assert clip["duration_seconds"] == pytest.approx(v["frame_count"] / v["fps"], abs=0.3)
    assert store.count_total() == 1  # tek mantiksal olay


def test_shutdown_during_event_finalizes_valid_file_as_interrupted(tmp_path):
    cam = FakeCamera(size=(320, 240))
    app, pipe, store, cfg = _make(tmp_path, cam, post_event_seconds=30)
    assert wait_for(lambda: pipe.status()["recording"]["active"], 15)
    import time
    time.sleep(1.5)
    pipe.stop()
    ev = store.list_events()[0]
    clip = store.get_clips(ev["id"])[0]
    assert clip["status"] == "INTERRUPTED" and clip["verified"] == 1  # duzgun kapatildi, oynatilabilir
    assert verify_video(cfg.recordings_dir / clip["video_path"])["ok"]
    assert ev["recording_status"] == "INTERRUPTED" and "kapatıldı" in ev["error"]
    assert not cam.opened and cam.released >= 1


def test_camera_drop_interrupts_event_and_app_survives(tmp_path):
    cam = FakeCamera(size=(320, 240))
    app, pipe, store, cfg = _make(tmp_path, cam, post_event_seconds=30)
    try:
        assert wait_for(lambda: pipe.status()["recording"]["active"], 15)
        import time
        time.sleep(1.0)
        cam.fail_reads = True
        assert wait_for(lambda: store.list_events()[0]["recording_status"] == "INTERRUPTED", 15)
        assert cam.released >= 1  # baglanti koptu -> kaynak birakildi (yeniden baglanma denenir)
        cam.fail_reads = False
        assert wait_for(lambda: pipe.status()["camera"]["connected"], 10)
    finally:
        pipe.stop()
    clip = store.get_clips(store.list_events()[-1]["id"])[0]
    assert clip["status"] == "INTERRUPTED" and clip["verified"] == 1
    assert "koptu" in (clip["error"] or "")


def test_codec_failure_reported_as_failed_event_not_success(tmp_path):
    from app.recording.codecs import ProbeResult
    cam = FakeCamera(size=(320, 240))
    app, pipe, store, cfg = _make(tmp_path, cam, start=False)
    pipe.recording._prober = lambda: ProbeResult(None, [{"codec": "x", "ok": False}])
    pipe.start()
    try:
        assert wait_for(lambda: store.count_total() >= 1, 15)
    finally:
        pipe.stop()
    ev = store.list_events()[0]
    assert ev["recording_status"] == "FAILED" and "codec" in ev["error"].lower()
    assert store.get_clips(ev["id"]) == [] and store.count_total() == 1
    assert not list((cfg.recordings_dir).rglob("*.mp4"))


def test_video_disabled_keeps_phase_1a_behavior(tmp_path):
    app, pipe, store, cfg = _make(tmp_path, FakeCamera(), video_enabled=False, photo_cooldown=15)
    try:
        assert wait_for(lambda: store.count_total() >= 1)
    finally:
        pipe.stop()
    ev = store.list_events()[0]
    assert ev["recording_status"] == "PHOTO_ONLY" and store.count_clips() == 0
    assert pipe.status()["recording"] == {"enabled": False}
