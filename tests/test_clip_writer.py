"""Gercek codec ile gercek video dosyasi uretimi ve dogrulamasi."""
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.recording.clip_writer import ClipWriter
from app.recording.codecs import CodecChoice, inspect_mp4, probe, verify_video

_PROBE = None


def real_codec():
    global _PROBE
    if _PROBE is None:
        _PROBE = probe()
    if _PROBE.choice is None:
        pytest.skip("Bu makinede calisan video codec yok")
    return _PROBE.choice


def frame(i, w=320, h=240):
    f = np.zeros((h, w, 3), np.uint8)
    f[:, : (i * 7) % w] = (40 + i % 200, 120, 200)
    return f


def make_clip(path, codec, fps, ts_list, preroll_n=0, guard=lambda: (True, None), **kw):
    done = []
    items = [(t, frame(i)) for i, t in enumerate(ts_list)]
    w = ClipWriter(path, codec, fps, items[:preroll_n], max_queue=10_000, storage_guard=guard,
                   on_done=done.append, **kw)
    w.start()
    for t, f in items[preroll_n:]:
        w.offer(t, f)
    w.close()
    assert w.join(30)
    return done[0], w


def test_probe_selects_working_codec_and_reports_attempts():
    p = probe()
    assert p.attempts, "her deneme raporlanmali"
    if p.choice:
        assert any(a["ok"] for a in p.attempts) and p.choice.name == [a for a in p.attempts if a["ok"]][0]["codec"]


def test_probe_all_fail_returns_none_not_fake():
    bad = (CodecChoice("yok", cv2.CAP_FFMPEG, "ZZZZ", ".mp4", True),)
    p = probe(bad)
    assert p.choice is None and p.attempts[0]["ok"] is False


def test_real_video_is_playable_and_duration_matches_real_time(tmp_path):
    codec = real_codec()
    ts = [i / 30 for i in range(91)]  # 3 sn gercek zaman, 30 fps kaynak -> 15 fps video
    res, _ = make_clip(tmp_path / "v" / "a.mp4" if codec.ext == ".mp4" else tmp_path / "v" / "a.avi",
                       codec, 15, ts, preroll_n=15)
    assert res.status == "COMPLETED" and res.verified and res.error is None
    v = verify_video(res.path)
    assert v["ok"] and (v["width"], v["height"]) == (320, 240)
    assert abs(v["fps"] - 15) < 0.5
    assert abs(v["frame_count"] - res.frames_written) <= 2
    # video suresi ~ gercek sure (FPS'e zorlanip bozulmadi)
    assert abs(res.video_seconds - res.real_seconds) <= 0.15
    assert abs(v["frame_count"] / v["fps"] - 3.0) <= 0.25
    assert res.frames_dropped_resample > 30  # 30->15 fps seyreltme loglanip sayildi


def test_slow_camera_duplicates_frames_but_keeps_duration(tmp_path):
    codec = real_codec()
    ts = [i / 5 for i in range(21)]  # 4 sn @5 fps
    res, _ = make_clip(tmp_path / ("s" + codec.ext), codec, 15, ts)
    assert res.verified and abs(res.video_seconds - 4.0) <= 0.2
    assert res.frames_duplicated > 30


def test_h264_mp4_is_really_h264(tmp_path):
    codec = real_codec()
    if not codec.browser_compatible:
        pytest.skip("H.264 yok")
    res, _ = make_clip(tmp_path / "h.mp4", codec, 15, [i / 15 for i in range(30)])
    m = inspect_mp4(res.path)
    assert m["valid"] and m["video_codec"] == "avc1" and m["has_moov"]
    assert res.browser_playable is True


def test_renamed_avi_is_not_accepted_as_mp4(tmp_path):
    avi = tmp_path / "x.avi"
    w = cv2.VideoWriter(str(avi), cv2.CAP_FFMPEG, cv2.VideoWriter_fourcc(*"MJPG"), 15, (320, 240))
    for i in range(10):
        w.write(frame(i))
    w.release()
    fake = tmp_path / "fake.mp4"
    avi.rename(fake)
    assert inspect_mp4(fake)["valid"] is False  # gercek MP4 degil -> sahte MP4'e itibar edilmez


def test_codec_open_failure_marks_failed_and_leaves_no_fake_file(tmp_path):
    class Dead:
        def isOpened(self):
            return False

        def write(self, f):
            pass

        def release(self):
            pass

    codec = CodecChoice("test", cv2.CAP_ANY, "avc1", ".mp4", True)
    done = []
    path = tmp_path / "d.mp4"
    w = ClipWriter(path, codec, 15, [], 10, lambda: (True, None), done.append,
                   writer_factory=lambda *a: Dead())
    w.start()
    for i in range(5):
        w.offer(i / 15, frame(i))
    w.close()
    assert w.join(10)
    r = done[0]
    assert r.status == "FAILED" and "yazici" in r.error and not path.exists() and r.file_size == 0


def test_disk_guard_interrupts_but_file_stays_valid(tmp_path):
    codec = real_codec()
    calls = []

    def guard():
        calls.append(1)
        return False, "disk dolu"

    done = []
    path = tmp_path / ("g" + codec.ext)
    w = ClipWriter(path, codec, 15, [], 1000, guard, done.append, guard_interval=0.0)
    w.start()
    for i in range(60):
        w.offer(i / 15, frame(i))
    time.sleep(0.8)
    w.close()
    assert w.join(30)
    r = done[0]
    assert calls and r.status == "INTERRUPTED" and "disk dolu" in r.error
    assert r.verified and verify_video(path)["ok"]  # dosya duzgun kapatildi


def test_queue_overflow_drops_and_is_bounded(tmp_path):
    class Slow:
        n = 0

        def isOpened(self):
            return True

        def write(self, f):
            time.sleep(0.03)
            Slow.n += 1

        def release(self):
            pass

    codec = CodecChoice("slow", cv2.CAP_ANY, "MJPG", ".avi", False)
    done = []
    w = ClipWriter(tmp_path / "q.avi", codec, 15, [], 3, lambda: (True, None), done.append,
                   writer_factory=lambda *a: Slow(),
                   verify_fn=lambda p, min_frames=1: {"ok": True, "error": None})
    w.start()
    for i in range(80):
        w.offer(i / 15, frame(i, 32, 24))
        assert len(w._queue) <= 3  # RAM sinirsiz buyumez
    w.close()
    assert w.join(30)
    assert w.dropped_queue > 20 and done[0].frames_dropped_queue == w.dropped_queue


def test_close_is_idempotent_and_offer_after_close_ignored(tmp_path):
    codec = real_codec()
    res, w = make_clip(tmp_path / ("i" + codec.ext), codec, 15, [i / 15 for i in range(15)])
    w.close()
    assert w.offer(99.0, frame(1)) is False
