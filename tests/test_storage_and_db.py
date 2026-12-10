import sqlite3
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import pytest

from app.database.events import EventStore
from app.recording.storage import GB, StorageMonitor

DU = namedtuple("DU", "total used free")
T0 = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def mon(tmp_path, free_gb=50, max_gb=5, min_free_gb=2):
    return StorageMonitor(tmp_path, int(max_gb * GB), int(min_free_gb * GB),
                          usage_fn=lambda p: DU(200 * GB, 0, int(free_gb * GB)), cache_seconds=0)


def test_storage_ok(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"x" * 1000)
    s = mon(tmp_path).snapshot()
    assert s["can_record"] and s["recordings_bytes"] == 1000 and s["recordings_files"] == 1
    assert s["auto_delete"] is False and s["blocked_reason"] is None


def test_low_free_space_blocks_with_clear_reason(tmp_path):
    s = mon(tmp_path, free_gb=1.5).snapshot()
    assert not s["can_record"] and "yetersiz" in s["blocked_reason"].lower()


def test_recordings_limit_blocks_and_deletes_nothing(tmp_path):
    f = tmp_path / "big.bin"
    f.write_bytes(b"x" * 4096)
    m = StorageMonitor(tmp_path, 4096, 0, usage_fn=lambda p: DU(10 * GB, 0, 9 * GB), cache_seconds=0)
    ok, reason = m.can_record()
    assert not ok and "sınır" in reason and f.exists()


def test_storage_scan_is_cached(tmp_path):
    now = [0.0]
    m = StorageMonitor(tmp_path, GB, 0, usage_fn=lambda p: DU(GB, 0, GB), clock=lambda: now[0],
                       cache_seconds=5)
    assert m.snapshot()["recordings_bytes"] == 0
    (tmp_path / "x").write_bytes(b"1234")
    assert m.snapshot()["recordings_bytes"] == 0  # onbellekte
    now[0] = 6
    assert m.snapshot()["recordings_bytes"] == 4


def test_migration_from_phase_1a_schema_preserves_rows(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript("""CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, detected_at TEXT NOT NULL,
        event_type TEXT NOT NULL, person_count INTEGER NOT NULL, confidence REAL NOT NULL,
        photo_path TEXT NOT NULL, camera_source TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT INTO events VALUES (1,'2026-11-18T13:46:22.783318Z','person',2,0.91,'2026-11-18/a.jpg','webcam:0','2026-11-18T13:46:22.783318Z');""")
    c.commit()
    c.close()
    s = EventStore(p)
    ev = s.get_event(1)
    assert ev["person_count"] == 2 and ev["photo_path"] == "2026-11-18/a.jpg"
    assert ev["recording_status"] == "PHOTO_ONLY" and ev["clip_count"] == 0 and ev["video_size_bytes"] == 0
    EventStore(p)  # tekrar acmak guvenli (idempotent)
    assert s.count_total() == 1
    assert s.add_event(detected_at=T0, person_count=1, confidence=0.5, photo_path="p",
                       camera_source="c") == 2


def test_event_status_aggregation_and_cascade(tmp_path):
    s = EventStore(tmp_path / "t.db")
    eid = s.create_event(detected_at=T0, person_count=1, confidence=0.8, photo_path="", camera_source="c")
    c1 = s.add_clip(event_id=eid, clip_index=1, video_path="d/videos/a.mp4", start_time=T0)
    assert s.refresh_event(eid) == "RECORDING" and s.get_event(eid)["end_time"] is None
    end = T0 + timedelta(seconds=40)
    s.update_clip(c1, status="COMPLETED", end_time=end.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                  file_size=1000, verified=1)
    c2 = s.add_clip(event_id=eid, clip_index=2, video_path="d/videos/b.mp4", start_time=end)
    s.update_clip(c2, status="FAILED", error="codec", file_size=0)
    assert s.refresh_event(eid) == "FAILED"  # basarisiz klip olayi basarili gostermez
    ev = s.get_event(eid)
    assert ev["video_size_bytes"] == 1000 and ev["clip_count"] == 2 and ev["playable_clip_count"] == 1
    assert ev["error"] == "codec"
    with pytest.raises(ValueError):
        s.update_clip(c1, evil="x")
    import sqlite3 as sq
    conn = sq.connect(s.db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("DELETE FROM events WHERE id=?", (eid,))
    conn.commit()
    assert s.get_clips(eid) == []  # CASCADE: yetim klip kalmaz
