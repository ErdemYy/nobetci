"""Phase 1D: ters vekil (Tailscale Serve) modu, Waitress, akis yuvalari, Range, yetkisiz erisim."""
import http.client
import json
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from app.config import Config, ConfigError
from app.main import create_app
from tests.helpers import FakeCamera, FakeDetector

USER, PW = "yonetici", "Dogru-Atli-Kalem-91"
TS = "pc.example-tailnet.ts.net"


def mk(tmp_path, **cfg):
    base = dict(data_dir=tmp_path, min_free_gb=0.001)
    base.update(cfg)
    app = create_app(Config(**base), camera_factory=FakeCamera, detector=FakeDetector(), start_pipeline=False)
    vg = app.extensions["visionguard"]
    if vg["auth"].get_admin() is None:
        vg["auth"].create_admin(USER, PW)
    return app, vg


# ------------------------------------------------------------------ yapilandirma kurallari
def test_proxy_mode_requires_loopback_auth_and_allowed_host(tmp_path):
    ok = Config(data_dir=tmp_path, behind_proxy=True, allowed_hosts=(TS,))
    assert ok.secure_cookies and TS in ok.trusted_hosts and not ok.tls_enabled
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, behind_proxy=True)  # ts.net adi yok
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, behind_proxy=True, allowed_hosts=(TS,), auth_required=False)
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, behind_proxy=True, allowed_hosts=(TS,), host="0.0.0.0", lan_mode=True)


def test_stream_limits_validated(tmp_path):
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, threads=4, max_streams=4)  # API icin bos parcacik kalmali
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, stream_jpeg_quality=20)
    assert Config.from_env({"VG_BEHIND_PROXY": "1", "VG_ALLOWED_HOSTS": TS, "VG_THREADS": "12"}).threads == 12


def test_proxy_mode_refuses_start_while_default_password(tmp_path):
    mk(tmp_path)
    c = sqlite3.connect(tmp_path / "visionguard.db")
    c.execute("UPDATE admin_user SET must_change=1")
    c.commit()
    c.close()
    with pytest.raises(ConfigError):  # varsayilan parola bayragi -> uzaktan erisim modu acilmaz
        create_app(Config(data_dir=tmp_path, behind_proxy=True, allowed_hosts=(TS,)), camera_factory=FakeCamera,
                   detector=FakeDetector(), start_pipeline=False)


# ------------------------------------------------------------------ vekil arkasinda oturum / CSRF / cookie
def test_proxy_headers_cookie_flags_and_origin(tmp_path):
    app, vg = mk(tmp_path, behind_proxy=True, allowed_hosts=(TS,))
    c = app.test_client()
    h = {"Host": TS, "X-Forwarded-Proto": "https", "X-Forwarded-Host": TS}
    tok = c.get("/api/auth/session", headers=h).get_json()["data"]["csrf_token"]
    bad = c.post("/api/auth/login", json={"username": USER, "password": PW},
                 headers={**h, "X-CSRF-Token": tok, "Origin": "https://evil.example"})
    assert bad.status_code == 403
    r = c.post("/api/auth/login", json={"username": USER, "password": PW},
               headers={**h, "X-CSRF-Token": tok, "Origin": f"https://{TS}"})
    assert r.status_code == 200
    cookie = [v for k, v in r.headers.items() if k == "Set-Cookie" and "vg_session" in v][0].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert r.headers["Strict-Transport-Security"]


def test_proxy_mode_rejects_unknown_host_header(tmp_path):
    app, _ = mk(tmp_path, behind_proxy=True, allowed_hosts=(TS,))
    assert app.test_client().get("/login", headers={"Host": "attacker.example"}).status_code == 400


def test_proxy_origin_matches_public_host_even_if_host_header_is_loopback(tmp_path):
    """Vekil Host'u 127.0.0.1'e cevirse bile tarayici Origin'i ts.net adiyla gelir."""
    app, _ = mk(tmp_path, behind_proxy=True, allowed_hosts=(TS,))
    c = app.test_client()
    tok = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    r = c.post("/api/auth/login", json={"username": USER, "password": PW},
               headers={"X-CSRF-Token": tok, "Origin": f"https://{TS}"})
    assert r.status_code == 200


# ------------------------------------------------------------------ akis yuvalari
def test_stream_slots_limit_and_release(tmp_path):
    app, vg = mk(tmp_path, auth_required=False, max_streams=2, threads=8)
    c = app.test_client()
    r1 = c.get("/api/stream")
    r2 = c.get("/api/stream")
    assert r1.status_code == 200 and r2.status_code == 200
    r3 = c.get("/api/stream")
    assert r3.status_code == 429 and r3.get_json()["error"]["code"] == "too_many_streams"
    r1.close()  # istemci koptu (yineleyici hic okunmamis olsa bile yuva iade edilir)
    r1.close()  # ikinci kapatma yuvayi iki kez iade etmemeli
    assert c.get("/api/stream").status_code == 200
    r2.close()


# ------------------------------------------------------------------ gercek Waitress sunucusu
@pytest.fixture
def waitress_srv(tmp_path):
    from waitress import create_server
    app, vg = mk(tmp_path, max_streams=2, threads=8)
    now = datetime.now(timezone.utc)
    eid = vg["store"].create_event(detected_at=now, person_count=1, confidence=0.9, photo_path="", camera_source="c")
    rel = "2026-11-18/videos/x.mp4"
    p = vg["config"].recordings_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 16)
    cid = vg["store"].add_clip(event_id=eid, clip_index=1, video_path=rel, start_time=now)
    vg["store"].update_clip(cid, status="COMPLETED", verified=1, file_size=p.stat().st_size, browser_playable=1)
    vg["store"].refresh_event(eid)
    srv = create_server(app, host="127.0.0.1", port=0, threads=8)
    threading.Thread(target=srv.run, daemon=True).start()
    yield srv.effective_port, cid, p.stat().st_size
    srv.close()


def _login(port):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/api/auth/session")
    r = c.getresponse()
    cookie = r.getheader("Set-Cookie").split(";")[0]
    tok = json.loads(r.read())["data"]["csrf_token"]
    c.request("POST", "/api/auth/login", body=json.dumps({"username": USER, "password": PW}),
              headers={"Content-Type": "application/json", "X-CSRF-Token": tok, "Cookie": cookie})
    r = c.getresponse()
    r.read()
    assert r.status == 200
    return r.getheader("Set-Cookie").split(";")[0]


def test_waitress_unauthenticated_stream_video_rejected(waitress_srv):
    port, cid, _ = waitress_srv
    for path in ("/api/stream", f"/api/clips/{cid}/video", "/api/status"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", path)
        r = c.getresponse()
        r.read()
        assert r.status == 401, path


def test_waitress_range_206_headers_and_stream(waitress_srv):
    port, cid, size = waitress_srv
    cookie = _login(port)
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", f"/api/clips/{cid}/video", headers={"Cookie": cookie, "Range": "bytes=10-99"})
    r = c.getresponse()
    body = r.read()
    assert r.status == 206 and r.getheader("Content-Range") == f"bytes 10-99/{size}"
    assert r.getheader("Content-Type") == "video/mp4" and r.getheader("Content-Length") == "90" and len(body) == 90
    assert r.getheader("Accept-Ranges") == "bytes"
    c.request("GET", f"/api/clips/{cid}/video", headers={"Cookie": cookie, "Range": "bytes=999999-"})
    r = c.getresponse()
    r.read()
    assert r.status == 416
    s = http.client.HTTPConnection("127.0.0.1", port, timeout=5)  # canli akis: multipart ilk kare gelir
    s.request("GET", "/api/stream", headers={"Cookie": cookie})
    r = s.getresponse()
    assert r.status == 200 and r.getheader("Content-Type").startswith("multipart/x-mixed-replace")
    assert r.read(200).startswith(b"--frame")
    s.close()


def test_waitress_slow_stream_client_does_not_block_api(waitress_srv):
    port, cid, _ = waitress_srv
    cookie = _login(port)
    slow = [http.client.HTTPConnection("127.0.0.1", port, timeout=5) for _ in range(2)]
    for s in slow:  # iki akis acilir, HIC OKUNMAZ
        s.request("GET", "/api/stream", headers={"Cookie": cookie})
        s.getresponse()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/api/stream", headers={"Cookie": cookie})
    r = c.getresponse()
    r.read()
    assert r.status == 429  # ucuncu akis reddedilir
    c.request("GET", "/api/health")
    r = c.getresponse()
    r.read()
    assert r.status == 200  # API hala hizli yanit verir
    for s in slow:
        s.close()


def test_stream_slot_released_when_server_drops_iterator_without_close(tmp_path):
    """Werkzeug gelistirme sunucusu kopan istemcide close() cagirmayabilir: yuva yine de iade edilmeli."""
    import gc
    from app.web.routes import _SlotIter
    sem = threading.BoundedSemaphore(1)
    assert sem.acquire(blocking=False)
    it = _SlotIter(iter([b"x"]), sem)
    del it
    gc.collect()
    assert sem.acquire(blocking=False)
