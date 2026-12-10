from datetime import datetime, timedelta, timezone

import pytest

from app.database.events import EventStore


def _add(store, when, n=1):
    return store.add_event(detected_at=when, person_count=n, confidence=0.8,
                           photo_path="2026-01-01/x.jpg", camera_source="webcam:0")


def test_add_get_list_count(tmp_path):
    s = EventStore(tmp_path / "t.db")
    t0 = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    a = _add(s, t0)
    b = _add(s, t0 + timedelta(minutes=1), n=3)
    ev = s.get_event(b)
    assert ev["person_count"] == 3 and ev["event_type"] == "person" and ev["camera_source"] == "webcam:0"
    assert ev["detected_at"] == "2026-01-01T12:01:00.000000Z" and ev["created_at"].endswith("Z")
    assert [e["id"] for e in s.list_events()] == [b, a]  # en yeni once
    assert s.count_total() == 2
    assert s.count_between(t0, t0 + timedelta(seconds=30)) == 1
    assert s.get_event(999) is None


def test_local_time_stored_as_utc(tmp_path):
    s = EventStore(tmp_path / "t.db")
    tz = timezone(timedelta(hours=3))
    i = _add(s, datetime(2026, 1, 1, 15, 0, tzinfo=tz))
    assert s.get_event(i)["detected_at"].startswith("2026-01-01T12:00:00")


def test_naive_datetime_rejected(tmp_path):
    with pytest.raises(ValueError):
        _add(EventStore(tmp_path / "t.db"), datetime(2026, 1, 1))


def test_persists_across_instances(tmp_path):
    p = tmp_path / "t.db"
    _add(EventStore(p), datetime.now(timezone.utc))
    assert EventStore(p).count_total() == 1
