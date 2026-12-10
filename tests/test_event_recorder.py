"""Olay durum makinesi: sahte saat + sahte yazici ile hizli, deterministik testler."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from app.config import Config
from app.database.events import EventStore
from app.recording.clip_writer import ClipResult
from app.recording.codecs import CodecChoice, ProbeResult
from app.recording.event_recorder import EventRecorder
from app.recording.photo_recorder import PhotoRecorder
from app.recording.storage import GB, StorageMonitor

import cv2

CODEC = CodecChoice("fake", cv2.CAP_ANY, "avc1", ".mp4", True)
BASE = datetime(2026, 11, 18, 12, 0, 0, tzinfo=timezone.utc)


class FakeWriter:
    instances = []

    def __init__(self, path, codec, fps, preroll, max_queue, storage_guard, on_done, name="x", **kw):
        self.path, self.fps, self.preroll, self.on_done = Path(path), fps, list(preroll), on_done
        self.offered = []
        self.state = "RECORDING"
        self.dropped_queue = 0
        self.closed_with = None
        FakeWriter.instances.append(self)

    def start(self):
        pass

    def offer(self, ts, frame):
        self.offered.append(ts)
        return True

    def close(self, interrupted=False, reason=None):
        if self.state == "DONE":
            return
        self.closed_with = (interrupted, reason)
        self._finish("INTERRUPTED" if interrupted else "COMPLETED", reason)

    def die(self, reason="disk"):  # beklenmedik yazici olumu
        self._finish("FAILED", reason)

    def _finish(self, status, reason):
        ts = [t for t, _ in self.preroll] + self.offered
        self.state = "DONE"
        self.on_done(ClipResult(
            status=status, path=self.path, error=reason, file_size=0, frames_written=len(ts),
            frames_duplicated=0, frames_dropped_resample=0, frames_dropped_queue=0, fps=self.fps,
            width=32, height=24, first_ts=ts[0] if ts else None, last_ts=ts[-1] if ts else None,
            video_seconds=len(ts) / self.fps, real_seconds=0.0, verified=False, browser_playable=True,
            codec="fake"))

    def join(self, timeout=None):
        return True


class Rig:
    def __init__(self, tmp_path, free_gb=100, used_gb=0, probe_ok=True, **cfg):
        FakeWriter.instances = []
        self.t = [0.0]
        base = dict(data_dir=tmp_path, min_free_gb=0.001, buffer_max_mb=64)
        base.update(cfg)
        self.cfg = Config(**base)
        self.store = EventStore(self.cfg.db_path)
        self.free = [int(free_gb * GB)]
        self.used = used_gb

        class DU:
            pass

        def usage(_p):
            d = DU()
            d.free, d.total = self.free[0], 200 * GB
            return d

        self.storage = StorageMonitor(self.cfg.recordings_dir, int(self.cfg.max_storage_gb * GB),
                                      int(self.cfg.min_free_gb * GB), usage_fn=usage, cache_seconds=0)
        self.rec = EventRecorder(
            self.cfg, self.store, PhotoRecorder(self.cfg.recordings_dir), self.storage,
            clock=lambda: self.t[0], wall=lambda: BASE + timedelta(seconds=self.t[0]),
            prober=lambda: ProbeResult(CODEC if probe_ok else None, [{"codec": "fake", "ok": probe_ok}]),
            writer_factory=FakeWriter)
        self.rec.camera_name = "fake:0"
        self.frame = np.zeros((24, 32, 3), np.uint8)

    def run(self, seconds, present=False, fps=15, count=1, conf=0.9):
        steps = int(round(seconds * fps))
        for _ in range(steps):
            self.t[0] += 1 / fps
            self.rec.on_frame(self.frame, self.t[0])
            self.rec.on_detection(self.t[0], count if present else 0, conf if present else 0.0,
                                  self.frame)

    def events(self):
        return self.store.list_events(100)

    def clips(self, eid):
        return self.store.get_clips(eid)

    @property
    def writers(self):
        return FakeWriter.instances


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.rec.shutdown()


def test_no_event_without_person(rig):
    rig.run(30)
    assert rig.events() == [] and rig.writers == []


def test_low_confidence_does_not_trigger(tmp_path):
    r = Rig(tmp_path, min_event_confidence=0.7)
    r.run(5, present=True, conf=0.6)
    assert r.events() == []
    r.run(2, present=True, conf=0.8)
    assert len(r.events()) == 1
    r.rec.shutdown()


def test_pre_event_contains_previous_5_seconds_only(rig):
    rig.run(20)  # bos kadraj
    rig.run(0.2, present=True)
    w = rig.writers[0]
    first, last = w.preroll[0][0], w.preroll[-1][0]
    assert 20.0 - 5.0 - 0.1 <= first <= 15.2 and last <= rig.t[0]
    assert 70 <= len(w.preroll) <= 80  # ~5 sn @15 fps
    assert all(t >= first for t, _ in w.preroll) and min(t for t, _ in w.preroll) > 14.9


def test_post_event_waits_15_seconds_then_completes(rig):
    rig.run(20)
    rig.run(5, present=True)  # son gorulme ~25
    last_seen = rig.t[0]
    rig.run(14.0)
    w = rig.writers[0]
    assert w.state == "RECORDING" and rig.events()[0]["recording_status"] == "RECORDING"
    rig.run(1.5)
    assert w.state == "DONE" and w.closed_with == (False, None)
    ev = rig.events()[0]
    assert ev["recording_status"] == "COMPLETED" and ev["end_time"] and ev["duration_seconds"] > 15
    assert rig.t[0] - last_seen >= 15


def test_person_returns_during_post_extends_same_clip(rig):
    rig.run(5, present=True)
    rig.run(10)  # 10 sn yok (< 15)
    rig.run(3, present=True)  # geri geldi
    rig.run(14)
    assert len(rig.writers) == 1 and rig.writers[0].state == "RECORDING"
    rig.run(2)
    assert rig.writers[0].state == "DONE" and len(rig.events()) == 1


def test_no_independent_event_every_cooldown(rig):
    rig.run(120, present=True)  # 2 dk kesintisiz
    assert len(rig.events()) == 1 and len(rig.writers) == 1  # 15 sn'de bir olay YOK


def test_merge_within_window_links_new_clip_without_overlap(rig):
    rig.run(5, present=True)
    rig.run(15.5)  # olay biter (end ~ t)
    assert rig.writers[0].state == "DONE"
    rig.run(6)  # merge penceresi (10 sn) icinde
    rig.run(1, present=True)
    assert len(rig.events()) == 1  # ayni mantiksal olay
    clips = rig.clips(rig.events()[0]["id"])
    assert [c["clip_index"] for c in clips] == [1, 2]
    w1, w2 = rig.writers
    prev_last = w1.offered[-1]
    assert min(t for t, _ in w2.preroll) > prev_last  # onceki klibin goruntusu tekrar kaydedilmedi
    assert w1.state == "DONE" and rig.events()[0]["recording_status"] == "RECORDING"


def test_after_merge_window_creates_new_event(rig):
    rig.run(3, present=True)
    rig.run(15.5)
    rig.run(11)  # > 10 sn
    rig.run(1, present=True)
    evs = rig.events()
    assert len(evs) == 2 and len({e["id"] for e in evs}) == 2


def test_max_duration_rotates_to_continuation_clip(tmp_path):
    r = Rig(tmp_path, max_event_seconds=30)
    r.run(75, present=True)
    evs = r.events()
    assert len(evs) == 1
    clips = r.clips(evs[0]["id"])
    assert [c["clip_index"] for c in clips] == [1, 2, 3]
    assert r.writers[0].state == "DONE" and r.writers[1].state == "DONE" and r.writers[2].state == "RECORDING"
    assert r.writers[1].preroll == []  # devam klibi kesintisiz, pre-roll yok
    assert all(c["status"] in ("COMPLETED", "RECORDING") for c in clips)
    # her klip ~max sureyi asmaz
    spans = [(w.offered[-1] - (w.preroll[0][0] if w.preroll else w.offered[0])) for w in r.writers[:2]]
    assert all(s <= 31.0 for s in spans)
    r.rec.shutdown()


def test_camera_loss_interrupts_event_and_clears_buffer(rig):
    rig.run(10, present=True)
    rig.rec.on_camera_lost()
    w = rig.writers[0]
    assert w.state == "DONE" and w.closed_with[0] is True
    assert rig.events()[0]["recording_status"] == "INTERRUPTED"
    assert rig.rec.buffer.stats()["frames"] == 0
    rig.run(1, present=True)  # kamera geri geldi: baglanma YOK, yeni olay
    assert len(rig.events()) == 2


def test_storage_blocked_creates_failed_event_once_and_no_video(tmp_path):
    r = Rig(tmp_path, free_gb=0.0)
    r.run(60, present=True)
    evs = r.events()
    assert len(evs) == 1 and evs[0]["recording_status"] == "FAILED" and "yetersiz" in evs[0]["error"].lower()
    assert r.writers == [] and r.clips(evs[0]["id"]) == []
    st = r.rec.status()
    assert st["state"] == "BLOCKED" and "yetersiz" in st["blocked_reason"].lower()
    r.free[0] = 50 * GB  # alan acildi
    r.run(16)  # insan yok -> engel kalkar
    r.run(1, present=True)
    assert len(r.events()) == 2 and len(r.writers) == 1
    r.rec.shutdown()


def test_storage_limit_reached_blocks(tmp_path):
    r = Rig(tmp_path, max_storage_gb=0.000001)
    (r.cfg.recordings_dir).mkdir(parents=True, exist_ok=True)
    (r.cfg.recordings_dir / "big.bin").write_bytes(b"x" * 5000)
    r.run(3, present=True)
    assert r.events()[0]["recording_status"] == "FAILED" and r.writers == []
    assert (r.cfg.recordings_dir / "big.bin").exists()  # hicbir dosya silinmedi
    r.rec.shutdown()


def test_no_codec_fails_explicitly(tmp_path):
    r = Rig(tmp_path, probe_ok=False)
    r.run(3, present=True)
    ev = r.events()[0]
    assert ev["recording_status"] == "FAILED" and "codec" in ev["error"].lower() and r.writers == []
    r.rec.shutdown()


def test_writer_dying_midway_aborts_without_restart_spam(rig):
    rig.run(3, present=True)
    rig.writers[0].die("disk dolu")
    rig.run(40, present=True)
    assert len(rig.writers) == 1  # surekli yeniden deneme yok
    assert rig.events()[0]["recording_status"] == "FAILED"
    assert rig.rec.status()["state"] == "BLOCKED"


def test_shutdown_finalizes_active_clip(rig):
    rig.run(8, present=True)
    rig.rec.shutdown()
    w = rig.writers[0]
    assert w.state == "DONE" and w.closed_with == (True, "Uygulama kapatıldı")
    assert rig.events()[0]["recording_status"] == "INTERRUPTED"
    rig.rec.on_frame(rig.frame, 999.0)  # kapaliyken kare kabul edilmez
    assert rig.rec.buffer.stats()["frames"] == 0


def test_stats_track_max_person_and_confidence(rig):
    rig.run(2, present=True, count=1, conf=0.6)
    rig.run(2, present=True, count=3, conf=0.95)
    rig.run(2, present=True, count=2, conf=0.7)
    ev = rig.events()[0]
    assert ev["person_count"] == 3 and ev["confidence"] == pytest.approx(0.95)


def test_recover_marks_unfinished_clips_interrupted(rig):
    eid = rig.store.create_event(detected_at=BASE, person_count=1, confidence=0.9, photo_path="",
                                 camera_source="x")
    cid = rig.store.add_clip(event_id=eid, clip_index=1, video_path="2026-11-18/videos/yok.mp4",
                             start_time=BASE)
    assert rig.rec.recover() == 1
    c = rig.store.get_clip(cid)
    assert c["status"] == "INTERRUPTED" and c["verified"] == 0 and c["error"]
    assert rig.store.get_event(eid)["recording_status"] == "INTERRUPTED"


def test_status_buffer_ram_estimate(rig):
    rig.run(10)
    b = rig.rec.status()["buffer"]
    assert b["frames"] > 0 and b["bytes"] <= b["max_bytes"] and b["estimated_max_bytes"] > 0


def test_db_relations_consistent(rig):
    rig.run(5, present=True)
    rig.run(16)
    eid = rig.events()[0]["id"]
    c = rig.clips(eid)[0]
    assert c["event_id"] == eid and c["status"] == "COMPLETED" and c["video_path"] is None  # sahte dosya yok
    assert c["video_path"] is None  # dosya olusmadiysa yol sahte olarak yazilmaz


def test_pir_motion_records_10s_preroll_and_stops_when_motion_ends(rig):
    # 20 sn bos goruntu -> RAM ara belleginde son 10 sn hazir
    rig.run(20)
    t_start = rig.t[0]
    # PIR hareketi 6 sn boyunca aktif (YOLO kisi=0)
    steps = 60
    for _ in range(steps):
        rig.t[0] += 0.1
        rig.rec.on_frame(rig.frame, rig.t[0])
        rig.rec.on_detection(rig.t[0], 0, 0.0, rig.frame, pir_motion_active=True)
    w = rig.writers[0]
    assert w.state == "RECORDING"
    # Pre-roll yaklasik 10 saniye oncesinden baslamali
    first_ts = w.preroll[0][0]
    assert t_start - 10.2 <= first_ts <= t_start - 9.5
    assert "pir_" in w.path.name
    # PIR hareketi kesilince ~1 sn icinde kayit tamamlanir
    for _ in range(15):
        rig.t[0] += 0.1
        rig.rec.on_frame(rig.frame, rig.t[0])
        rig.rec.on_detection(rig.t[0], 0, 0.0, rig.frame, pir_motion_active=False)
    assert w.state == "DONE" and w.closed_with == (False, None)
    ev = rig.events()[0]
    assert ev["event_type"] == "pir_motion"
    assert ev["recording_status"] == "COMPLETED"
