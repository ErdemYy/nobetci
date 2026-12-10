"""Phase 1C API ekleri: filtreler, zaman cizelgesi, sistem/ayar endpoint'leri."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Config
from app.main import create_app
from tests.helpers import FakeCamera, FakeDetector


@pytest.fixture
def ctx(tmp_path):
    app = create_app(Config(data_dir=tmp_path, auth_required=False, min_free_gb=0.001), camera_factory=FakeCamera,
                     detector=FakeDetector(), start_pipeline=False)
    store = app.extensions["visionguard"]["store"]
    now = datetime.now(timezone.utc)
    ids = {}
    # farkli saatler / durumlar
    ids["photo"] = store.add_event(detected_at=now - timedelta(minutes=10), person_count=1, confidence=0.8, photo_path="d/a.jpg", camera_source="c")
    ev = store.create_event(detected_at=now - timedelta(hours=3), person_count=2, confidence=0.9, photo_path="", camera_source="c")
    cid = store.add_clip(event_id=ev, clip_index=1, video_path="d/videos/a.mp4", start_time=now - timedelta(hours=3))
    store.update_clip(cid, status="COMPLETED", verified=1, end_time=(now - timedelta(hours=3) + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
    store.refresh_event(ev)
    ids["video"] = ev
    ids["failed"] = store.create_event(detected_at=now - timedelta(hours=30), person_count=1, confidence=0.7, photo_path="", camera_source="c", status="FAILED", error="disk")
    return app.test_client(), ids, now


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_filter_status_video_order_and_total(ctx):
    c, ids, now = ctx
    d = c.get("/api/events").get_json()["data"]
    assert d["total"] == 3 and [e["id"] for e in d["events"]] == [ids["photo"], ids["video"], ids["failed"]]
    assert c.get("/api/events?order=asc").get_json()["data"]["events"][0]["id"] == ids["failed"]
    v = c.get("/api/events?has_video=1").get_json()["data"]
    assert v["total"] == 1 and v["events"][0]["id"] == ids["video"]
    assert c.get("/api/events?playable=1").get_json()["data"]["total"] == 1
    f = c.get("/api/events?status=FAILED").get_json()["data"]
    assert f["total"] == 1 and f["events"][0]["error"] == "disk"
    both = c.get("/api/events?status=FAILED,COMPLETED").get_json()["data"]
    assert both["total"] == 2


def test_filter_date_range_and_pagination_total(ctx):
    c, ids, now = ctx
    since, until = iso(now - timedelta(hours=5)), iso(now + timedelta(minutes=1))
    d = c.get(f"/api/events?from={since}&to={until}").get_json()["data"]
    assert d["total"] == 2
    page = c.get(f"/api/events?from={since}&limit=1&offset=1").get_json()["data"]
    assert page["total"] == 2 and len(page["events"]) == 1 and page["events"][0]["id"] == ids["video"]


@pytest.mark.parametrize("q", ["status=NOPE", "order=sideways", "from=yarin", "from=2026-11-18T10:00:00", "to=abc", "limit=999"])
def test_invalid_filters_400(ctx, q):
    r = ctx[0].get("/api/events?" + q)
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "invalid_parameter"


def test_timeline_real_counts(ctx):
    c, ids, now = ctx
    d = c.get("/api/timeline?hours=24").get_json()["data"]
    assert len(d["buckets"]) == 24 and sum(b["count"] for b in d["buckets"]) == 2  # 30 saatlik olay disarida
    assert d["buckets"][-1]["count"] == 1 and d["buckets"][-1]["max_persons"] == 1
    wide = c.get("/api/timeline?hours=48").get_json()["data"]
    assert sum(b["count"] for b in wide["buckets"]) == 3 and sum(b["failed"] for b in wide["buckets"]) == 1
    for bad in ("0", "721", "x"):
        assert c.get("/api/timeline?hours=" + bad).status_code == 400


def test_system_and_config_endpoints_leak_no_paths_or_secrets(ctx):
    c, *_ = ctx
    s = c.get("/api/system").get_json()["data"]
    assert s["network"]["lan_mode"] is False and s["network"]["host"] == "127.0.0.1" and s["python"] and s["opencv"]
    cfg = c.get("/api/config").get_json()["data"]
    assert cfg["editable"] is False and cfg["storage"]["auto_delete"] is False and cfg["detection"]["model"].endswith(".pt")
    blob = json.dumps([s, cfg])
    for needle in ("C:\\\\", "C:/", "Users", "secret", ".secret_key", "password"):
        assert needle not in blob, needle


def test_event_without_photo_has_null_url_and_unknown_routes_json(ctx):
    c, ids, _ = ctx
    assert c.get(f"/api/events/{ids['failed']}").get_json()["data"]["photo_url"] is None
    r = c.get("/api/yok-boyle-bir-sey")
    assert r.status_code == 404 and r.get_json()["ok"] is False


def test_has_photo_filter_and_bucketed_timeline(ctx):
    c, ids, now = ctx
    ph = c.get("/api/events?has_photo=1").get_json()["data"]
    assert ph["total"] == 1 and ph["events"][0]["id"] == ids["photo"]  # yalniz foto yolu olan olaylar
    day = c.get("/api/timeline?hours=24&bucket=1").get_json()["data"]
    week = c.get("/api/timeline?hours=168&bucket=24").get_json()["data"]
    month = c.get("/api/timeline?hours=720&bucket=24").get_json()["data"]
    assert (len(day["buckets"]), len(week["buckets"]), len(month["buckets"])) == (24, 7, 30)
    assert week["bucket_hours"] == 24 and sum(b["count"] for b in week["buckets"]) == 3  # tum olaylar son 7 gunde
    assert sum(b["count"] for b in day["buckets"]) == 2
    for bad in ("bucket=0", "bucket=25", "hours=25&bucket=24", "bucket=x"):
        assert c.get("/api/timeline?hours=48&" + bad if "hours" not in bad else "/api/timeline?" + bad).status_code == 400
