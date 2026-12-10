"""Video API'si: gercek MP4 dosyasi uzerinden Range/indirme/guvenlik testleri."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from app.config import Config
from app.main import create_app
from app.recording.clip_writer import ClipWriter
from app.recording.codecs import probe
from tests.helpers import FakeCamera, FakeDetector

T0 = datetime.now(timezone.utc) - timedelta(minutes=5)
_P = None


def _codec():
    global _P
    if _P is None:
        _P = probe()
    if _P.choice is None:
        pytest.skip("calisan codec yok")
    return _P.choice


def _make_video(path, codec, n=45):
    done = []
    w = ClipWriter(path, codec, 15, [], 1000, lambda: (True, None), done.append)
    w.start()
    for i in range(n):
        f = np.zeros((240, 320, 3), np.uint8)
        f[:, (i * 6) % 320:] = (30, 90, 200)
        w.offer(i / 15, f)
    w.close()
    assert w.join(30)
    return done[0]


@pytest.fixture
def ctx(tmp_path):
    codec = _codec()
    app = create_app(Config(data_dir=tmp_path, min_free_gb=0.001, auth_required=False), camera_factory=FakeCamera,
                     detector=FakeDetector(), start_pipeline=False)
    vg = app.extensions["visionguard"]
    store, rec_dir = vg["store"], vg["config"].recordings_dir
    rel = f"2026-11-18/videos/person_test_clip01{codec.ext}"
    res = _make_video(rec_dir / rel, codec)
    assert res.verified
    eid = store.create_event(detected_at=T0, person_count=2, confidence=0.9, photo_path="",
                             camera_source="webcam:0")
    cid = store.add_clip(event_id=eid, clip_index=1, video_path=rel, start_time=T0)
    store.update_clip(cid, status="COMPLETED", verified=1, file_size=res.file_size,
                      end_time=(T0 + timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                      duration_seconds=res.video_seconds, fps=15, width=320, height=240,
                      codec=res.codec, browser_playable=int(res.browser_playable))
    store.refresh_event(eid)
    return app.test_client(), store, rec_dir, eid, cid, tmp_path


def test_event_detail_has_clips_and_no_fs_paths(ctx):
    c, _, _, eid, cid, _ = ctx
    d = c.get(f"/api/events/{eid}").get_json()["data"]
    assert d["recording_status"] == "COMPLETED" and d["has_video"] and d["photo_url"] is None
    assert d["end_time"] and d["duration_seconds"] == pytest.approx(20.0)
    clip = d["clips"][0]
    assert clip["video_url"] == f"/api/clips/{cid}/video" and clip["download_url"].endswith("/download")
    assert "video_path" not in clip and "photo_path" not in d


def test_videos_list(ctx):
    d = ctx[0].get("/api/videos").get_json()["data"]
    assert d["total"] == 1 and d["clips"][0]["playable"] is True
    assert ctx[0].get("/api/videos?limit=0").status_code == 400
    assert ctx[0].get("/api/events?has_video=1").get_json()["data"]["total"] == 1


def test_video_full_and_range_requests(ctx):
    c, _, rec_dir, eid, cid, _ = ctx
    full = c.get(f"/api/clips/{cid}/video")
    assert full.status_code == 200 and full.headers["Accept-Ranges"] == "bytes"
    assert full.mimetype in ("video/mp4", "video/x-msvideo")
    size = len(full.data)
    assert full.data[4:8] == b"ftyp" or full.mimetype == "video/x-msvideo"
    part = c.get(f"/api/clips/{cid}/video", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and part.headers["Content-Range"] == f"bytes 0-99/{size}"
    assert part.data == full.data[:100]
    tail = c.get(f"/api/clips/{cid}/video", headers={"Range": "bytes=-50"})
    assert tail.status_code == 206 and tail.data == full.data[-50:]
    mid = c.get(f"/api/clips/{cid}/video", headers={"Range": f"bytes=100-{size - 1}"})
    assert mid.status_code == 206 and mid.data == full.data[100:]
    bad = c.get(f"/api/clips/{cid}/video", headers={"Range": "bytes=999999999-"})
    assert bad.status_code == 416
    assert c.get(f"/api/events/{eid}/video").status_code == 200


def test_download_is_attachment(ctx):
    r = ctx[0].get(f"/api/clips/{ctx[4]}/download")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    assert "person_test_clip01" in r.headers["Content-Disposition"]


def test_unplayable_states(ctx):
    c, store, _, eid, cid, _ = ctx
    rec = store.add_clip(event_id=eid, clip_index=2, video_path="2026-11-18/videos/x.mp4", start_time=T0)
    assert c.get(f"/api/clips/{rec}/video").status_code == 409  # RECORDING -> hazir degil
    store.update_clip(rec, status="COMPLETED", verified=0)
    assert c.get(f"/api/clips/{rec}/video").status_code == 404  # dogrulanmamis servis edilmez
    store.update_clip(rec, verified=1)
    assert c.get(f"/api/clips/{rec}/video").status_code == 404  # dosya yok
    assert c.get("/api/clips/9999/video").status_code == 404
    assert c.get("/api/clips/abc/video").status_code == 404
    store.update_clip(rec, status="FAILED")
    assert c.get(f"/api/clips/{rec}/download").status_code == 404


@pytest.mark.parametrize("evil", ["../../secret.txt", "..\\..\\secret.txt", "2026-11-18/../../secret.txt",
                                  "C:/Windows/win.ini", "2026-11-18/photo.jpg", "../visionguard.db"])
def test_poisoned_db_path_cannot_escape(ctx, evil):
    c, store, rec_dir, eid, _, tmp = ctx
    (tmp / "secret.txt").write_text("gizli")
    bad = store.add_clip(event_id=eid, clip_index=9, video_path=evil, start_time=T0)
    store.update_clip(bad, status="COMPLETED", verified=1)
    r = c.get(f"/api/clips/{bad}/video")
    assert r.status_code == 404 and b"gizli" not in r.data


def test_storage_and_recording_endpoints(ctx):
    c = ctx[0]
    s = c.get("/api/storage").get_json()["data"]
    assert s["recordings_bytes"] > 0 and s["max_bytes"] == 5 * 1024 ** 3 and s["auto_delete"] is False
    assert s["events_by_status"] == {"COMPLETED": 1} and s["clips_total"] == 1
    r = c.get("/api/recording").get_json()["data"]
    assert r["enabled"] and r["state"] == "IDLE" and r["settings"]["pre_event_seconds"] == 5.0
    st = c.get("/api/status").get_json()["data"]
    assert st["storage"]["can_record"] and st["recording"]["enabled"]


def test_status_warns_when_storage_blocked(tmp_path):
    app = create_app(Config(data_dir=tmp_path, min_free_gb=10 ** 6, auth_required=False), camera_factory=FakeCamera,
                     detector=FakeDetector(), start_pipeline=False)
    d = app.test_client().get("/api/status").get_json()["data"]
    assert d["system"]["state"] == "degraded" and "yetersiz" in d["system"]["warnings"][0].lower()
