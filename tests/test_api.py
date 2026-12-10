from datetime import datetime, timezone

import numpy as np
import pytest

from app.config import Config
from app.main import create_app
from app.recording.photo_recorder import PhotoRecorder
from tests.helpers import FakeCamera, FakeDetector


@pytest.fixture
def ctx(tmp_path):
    app = create_app(Config(data_dir=tmp_path, auth_required=False), camera_factory=FakeCamera, detector=FakeDetector(),
                     start_pipeline=False)
    vg = app.extensions["visionguard"]
    now = datetime.now(timezone.utc)
    rel = PhotoRecorder(tmp_path / "recordings").save(np.full((30, 40, 3), 90, np.uint8), now.astimezone())
    eid = vg["store"].add_event(detected_at=now, person_count=2, confidence=0.91, photo_path=rel,
                                camera_source="webcam:0")
    (tmp_path / "secret.txt").write_text("gizli")
    return app.test_client(), eid


def test_health(ctx):
    r = ctx[0].get("/api/health")
    assert r.status_code == 200 and r.get_json() == {"ok": True, "data": {"status": "ok"}}


def test_index_html(ctx):
    r = ctx[0].get("/")
    assert r.status_code == 200 and b"N\xc3\xb6bet\xc3\xa7i" in r.data
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_status_shape(ctx):
    d = ctx[0].get("/api/status").get_json()["data"]
    assert (d["events"]["total"], d["events"]["today"]) == (1, 1) and d["events"]["last_at"]
    assert {"camera", "detection", "fps", "person_count", "last_detection_at", "system"} <= d.keys()
    assert d["camera"]["connected"] is False  # pipeline baslatilmadi


def test_events_list_and_get(ctx):
    c, eid = ctx
    d = c.get("/api/events").get_json()["data"]
    assert d["total"] == 1 and d["events"][0]["id"] == eid
    assert d["events"][0]["photo_url"] == f"/api/events/{eid}/photo"
    assert "photo_path" not in d["events"][0]  # dosya sistemi yolu disari sizmaz
    e = c.get(f"/api/events/{eid}").get_json()["data"]
    assert e["person_count"] == 2 and e["detected_at"].endswith("Z")


def test_event_not_found_json_404(ctx):
    c = ctx[0]
    r = c.get("/api/events/9999")
    assert r.status_code == 404 and r.get_json()["ok"] is False and r.get_json()["error"]["code"] == "not_found"
    assert c.get("/api/events/abc").status_code == 404
    assert c.get("/api/events/9999/photo").status_code == 404


@pytest.mark.parametrize("q", ["limit=0", "limit=201", "limit=x", "offset=-1"])
def test_events_bad_params_400(ctx, q):
    r = ctx[0].get("/api/events?" + q)
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "invalid_parameter"


def test_photo_served(ctx):
    c, eid = ctx
    r = c.get(f"/api/events/{eid}/photo")
    assert r.status_code == 200 and r.mimetype == "image/jpeg" and r.data[:2] == b"\xff\xd8"


@pytest.mark.parametrize("p", ["../secret.txt", "..%2fsecret.txt", "%2e%2e/secret.txt",
                               "..%5csecret.txt", "../../visionguard.db", "x.txt"])
def test_photo_path_traversal_blocked(ctx, p):
    r = ctx[0].get("/api/photos/" + p)
    assert r.status_code == 404 and b"gizli" not in r.data


def test_photo_by_path_ok(ctx):
    c, eid = ctx
    rel = c.application.extensions["visionguard"]["store"].get_event(eid)["photo_path"]
    assert c.get("/api/photos/" + rel).status_code == 200


def test_unknown_route_json_404(ctx):
    r = ctx[0].get("/api/yok")
    assert r.status_code == 404 and r.get_json()["ok"] is False


def test_stream_mjpeg(ctx):
    r = ctx[0].get("/api/stream", buffered=False)
    assert r.status_code == 200 and "multipart/x-mixed-replace" in r.content_type
    assert b"image/jpeg" in next(iter(r.response))
    r.close()
