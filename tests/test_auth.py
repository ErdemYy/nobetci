"""Phase 1C: giris/cikis, CSRF, oturum zaman asimi, deneme sinirlandirma, yetkisiz erisim."""
import logging
from datetime import datetime, timezone

import numpy as np
import pytest

from app.auth import PasswordPolicyError, validate_password
from app.config import Config
from app.main import create_app
from app.recording.photo_recorder import PhotoRecorder
from tests.helpers import FakeCamera, FakeDetector

USER, PW = "yonetici", "Dogru-Atli-Kalem-91"
T0 = datetime.now(timezone.utc)


def make_app(tmp_path, admin=True, **cfg):
    base = dict(data_dir=tmp_path, auth_required=True, min_free_gb=0.001)
    base.update(cfg)
    app = create_app(Config(**base), camera_factory=FakeCamera, detector=FakeDetector(), start_pipeline=False)
    vg = app.extensions["visionguard"]
    if admin:
        vg["auth"].create_admin(USER, PW)
    return app, vg


def login(client, user=USER, pw=PW, token=None):
    tok = token or client.get("/api/auth/session").get_json()["data"]["csrf_token"]
    r = client.post("/api/auth/login", json={"username": user, "password": pw}, headers={"X-CSRF-Token": tok})
    return r


@pytest.fixture
def env(tmp_path):
    app, vg = make_app(tmp_path)
    # medya fixture'lari
    now = datetime.now(timezone.utc)
    rel = PhotoRecorder(vg["config"].recordings_dir).save(np.full((30, 40, 3), 90, np.uint8), now.astimezone())
    eid = vg["store"].create_event(detected_at=now, person_count=1, confidence=0.9, photo_path=rel, camera_source="c")
    vid_rel = "2026-11-18/videos/x.mp4"
    p = vg["config"].recordings_dir / vid_rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 8)
    cid = vg["store"].add_clip(event_id=eid, clip_index=1, video_path=vid_rel, start_time=now)
    vg["store"].update_clip(cid, status="COMPLETED", verified=1, file_size=p.stat().st_size)
    vg["store"].refresh_event(eid)
    return app, vg, eid, cid


# ------------------------------------------------------------------ parola ilkeleri / saklama
@pytest.mark.parametrize("pw", ["kisa", "aaaaaaaaaaaaaaaa", "yonetici-parola-1", "password1234", "x" * 200])
def test_weak_passwords_rejected(pw):
    with pytest.raises(PasswordPolicyError):
        validate_password(pw, "yonetici")


def test_password_hashed_not_plaintext_and_single_admin(env):
    _, vg, *_ = env
    a = vg["auth"].get_admin()
    assert a["password_hash"].startswith(("scrypt:", "pbkdf2:")) and PW not in a["password_hash"]
    with pytest.raises(RuntimeError):
        vg["auth"].create_admin("ikinci", "Baska-Guclu-Parola-12")  # tek yonetici


def test_secret_key_persists_between_restarts(tmp_path):
    a1, _ = make_app(tmp_path)
    a2, _ = make_app(tmp_path, admin=False)
    assert a1.config["SECRET_KEY"] == a2.config["SECRET_KEY"] and len(a1.config["SECRET_KEY"]) >= 32


# ------------------------------------------------------------------ yetkisiz erisim
@pytest.mark.parametrize("path", ["/api/status", "/api/events", "/api/events/1", "/api/events/1/photo", "/api/events/1/video",
                                  "/api/clips/1/video", "/api/clips/1/download", "/api/videos", "/api/storage", "/api/recording",
                                  "/api/timeline", "/api/system", "/api/config", "/api/stream", "/api/photos/2026-11-18/x.jpg"])
def test_private_api_requires_login(env, path):
    c = env[0].test_client()
    r = c.get(path)
    assert r.status_code == 401 and r.get_json()["error"]["code"] == "unauthorized"


def test_pages_redirect_to_login_and_public_ok(env):
    c = env[0].test_client()
    r = c.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert c.get("/login").status_code == 200
    for ok_path in ("/api/health", "/static/css/tokens.css", "/manifest.webmanifest", "/sw.js", "/offline", "/api/auth/session"):
        assert c.get(ok_path).status_code == 200, ok_path
    assert c.get("/sw.js").headers["Service-Worker-Allowed"] == "/"


def test_authenticated_access_incl_stream_photo_video_range(env):
    app, vg, eid, cid = env
    c = app.test_client()
    assert login(c).status_code == 200
    assert c.get("/").status_code == 200
    assert c.get("/api/status").status_code == 200
    s = c.get("/api/stream", buffered=False)
    assert s.status_code == 200 and "multipart/x-mixed-replace" in s.content_type
    s.close()
    ph = c.get(f"/api/events/{eid}/photo")
    assert ph.status_code == 200 and ph.headers["Cache-Control"] == "private, no-store"
    full = c.get(f"/api/clips/{cid}/video")
    assert full.status_code == 200 and full.headers["Cache-Control"] == "private, no-store"
    part = c.get(f"/api/clips/{cid}/video", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and part.data == full.data[:10]


def test_private_responses_are_never_cacheable(env):
    app, *_ = env
    c = app.test_client()
    login(c)
    for p in ("/", "/api/status", "/api/events", "/api/auth/session"):
        assert "no-store" in c.get(p).headers["Cache-Control"], p
    assert c.get("/static/css/tokens.css").headers["Cache-Control"] == "no-cache"


# ------------------------------------------------------------------ giris / cikis / CSRF
def test_login_success_cookie_flags_and_logout(env):
    app, *_ = env
    c = app.test_client()
    r = login(c)
    cookie = r.headers["Set-Cookie"]
    assert r.status_code == 200 and "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" not in cookie
    assert c.get("/api/auth/session").get_json()["data"]["username"] == USER
    tok = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    out = c.post("/api/auth/logout", headers={"X-CSRF-Token": tok})
    assert out.status_code == 200 and "cache" in out.headers["Clear-Site-Data"]
    assert c.get("/api/status").status_code == 401  # cikis sonrasi erisim yok
    assert c.get("/api/auth/session").get_json()["data"]["authenticated"] is False


def test_secure_cookie_when_tls_configured(tmp_path):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("x"); key.write_text("x")
    app, _ = make_app(tmp_path, tls_cert=cert, tls_key=key)
    c = app.test_client()
    tok = c.get("/api/auth/session", base_url="https://localhost").get_json()["data"]["csrf_token"]
    r = c.post("/api/auth/login", json={"username": USER, "password": PW}, headers={"X-CSRF-Token": tok}, base_url="https://localhost")
    assert "Secure" in r.headers["Set-Cookie"] and "Strict-Transport-Security" in r.headers


def test_wrong_credentials_generic_message(env):
    c = env[0].test_client()
    r1 = login(c, USER, "yanlis-parola-123")
    r2 = login(c, "olmayan", PW)
    assert r1.status_code == r2.status_code == 401
    assert r1.get_json()["error"] == r2.get_json()["error"]  # kullanici varligi sizmaz


def test_csrf_required_everywhere_state_changes(env):
    c = env[0].test_client()
    # belirtec yok
    assert c.post("/api/auth/login", json={"username": USER, "password": PW}).status_code == 403
    # yanlis belirtec
    c.get("/api/auth/session")
    r = c.post("/api/auth/login", json={"username": USER, "password": PW}, headers={"X-CSRF-Token": "yanlis"})
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "csrf_failed"
    login(c)
    assert c.post("/api/auth/logout").status_code == 403  # oturum aciksa bile belirtec sart
    assert c.post("/api/auth/password", json={}).status_code == 403
    assert c.get("/api/status").status_code == 200  # CSRF reddi oturumu dusurmez


def test_cross_origin_post_rejected(env):
    c = env[0].test_client()
    tok = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    r = c.post("/api/auth/login", json={"username": USER, "password": PW},
               headers={"X-CSRF-Token": tok, "Origin": "https://evil.example"})
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "bad_origin"


def test_session_fixation_csrf_rotates_on_login(env):
    c = env[0].test_client()
    pre = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    post = login(c, token=pre).get_json()["data"]["csrf_token"]
    assert pre != post


# ------------------------------------------------------------------ zaman asimi
def test_idle_session_timeout(tmp_path):
    app, vg = make_app(tmp_path, session_idle_minutes=1)
    t = [1_000_000.0]
    vg["auth"]._clock = lambda: t[0]
    c = app.test_client()
    assert login(c).status_code == 200
    t[0] += 50
    assert c.get("/api/status").status_code == 200  # 50 sn: acik
    t[0] += 61
    assert c.get("/api/status").status_code == 401  # 61 sn bosta: dustu
    t[0] += 1
    assert c.get("/api/events").status_code == 401  # yeniden giris gerekir


def test_absolute_session_lifetime(tmp_path):
    from app.auth import ABSOLUTE_SESSION_SECONDS
    app, vg = make_app(tmp_path, session_idle_minutes=24 * 60 * 30)
    t = [1_000_000.0]
    vg["auth"]._clock = lambda: t[0]
    c = app.test_client()
    login(c)
    for _ in range(8):  # her gun aktif olsa bile 7 gunde sona erer
        t[0] += 24 * 3600
        c.get("/api/status")
    assert t[0] - 1_000_000.0 > ABSOLUTE_SESSION_SECONDS
    assert c.get("/api/status").status_code == 401


# ------------------------------------------------------------------ deneme sinirlandirma
def test_login_rate_limit_and_recovery(tmp_path):
    app, vg = make_app(tmp_path, login_max_failures=3, login_lockout_minutes=1)
    t = [5000.0]
    vg["auth"].limiter._clock = lambda: t[0]
    c = app.test_client()
    for _ in range(3):
        assert login(c, USER, "yanlis-parola-123").status_code == 401
    r = login(c, USER, "yanlis-parola-123")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert login(c).status_code == 429  # dogru parola bile kilitliyken reddedilir
    t[0] += 61
    assert login(c).status_code == 200  # kilit acildi


def test_success_resets_failure_counter(tmp_path):
    app, vg = make_app(tmp_path, login_max_failures=3)
    c = app.test_client()
    login(c, USER, "yanlis-parola-123"); login(c, USER, "yanlis-parola-123")
    assert login(c).status_code == 200
    tok = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    c.post("/api/auth/logout", headers={"X-CSRF-Token": tok})
    assert login(c, USER, "yanlis-parola-123").status_code == 401  # sayac sifirlanmisti


# ------------------------------------------------------------------ kurulum / parola degistirme
def test_setup_required_when_no_admin(tmp_path):
    app, _ = make_app(tmp_path, admin=False)
    c = app.test_client()
    assert c.get("/api/status").get_json()["error"]["code"] == "setup_required"
    page = c.get("/login")
    assert page.status_code == 200 and b"create-admin" in page.data
    r = login(c)
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "setup_required"
    assert c.get("/api/auth/session").get_json()["data"]["setup_required"] is True


def test_change_password_flow_and_other_sessions_dropped(env):
    app, *_ = env
    c1, c2 = app.test_client(), app.test_client()
    login(c1); login(c2)
    tok = c1.get("/api/auth/session").get_json()["data"]["csrf_token"]
    h = {"X-CSRF-Token": tok}
    assert c1.post("/api/auth/password", json={"current_password": "yanlis-parola-123", "new_password": "Yeni-Guclu-Parola-77"}, headers=h).status_code == 401
    assert c1.post("/api/auth/password", json={"current_password": PW, "new_password": "kisa"}, headers=h).get_json()["error"]["code"] == "weak_password"
    assert c1.post("/api/auth/password", json={"current_password": PW, "new_password": "Yeni-Guclu-Parola-77"}, headers=h).status_code == 200
    assert c1.get("/api/status").status_code == 200  # bu oturum acik kalir
    assert c2.get("/api/status").status_code == 401  # digeri duser
    fresh = app.test_client()
    assert login(fresh).status_code == 401 and login(fresh, USER, "Yeni-Guclu-Parola-77").status_code == 200


def test_no_credentials_in_logs(env, caplog):
    app, *_ = env
    caplog.set_level(logging.DEBUG)
    c = app.test_client()
    login(c, USER, "cok-gizli-yanlis-parola-1")
    login(c)
    text = caplog.text
    assert "cok-gizli-yanlis-parola-1" not in text and PW not in text
    assert "vg_session" not in text


def test_host_header_validation(env):
    c = env[0].test_client()
    assert c.get("/api/health", headers={"Host": "localhost:5000"}).status_code == 200
    assert c.get("/api/health", headers={"Host": "127.0.0.1:5000"}).status_code == 200
    assert c.get("/api/health", headers={"Host": "evil.example.com"}).status_code == 400  # DNS rebinding
    assert c.get("/api/health", headers={"Host": "192.168.1.50:5000"}).status_code == 400


def test_auth_disabled_only_allowed_locally(tmp_path):
    from app.config import ConfigError
    app, _ = make_app(tmp_path, admin=False, auth_required=False)
    assert app.test_client().get("/api/status").status_code == 200
    with pytest.raises(ConfigError):
        Config(data_dir=tmp_path, host="192.168.1.20", lan_mode=True, auth_required=False)
