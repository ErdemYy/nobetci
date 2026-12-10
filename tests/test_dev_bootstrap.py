"""Phase 1C-R: gelistirme admin bootstrap'i, zorunlu ilk parola degisimi, LAN/HTTPS engeli, kaynakta sabit parola yok."""
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.auth import AuthManager, PasswordPolicyError
from app.config import Config, ConfigError
from app.main import create_app
from tests.helpers import FakeCamera, FakeDetector

ROOT = Path(__file__).resolve().parent.parent
DEVPW = "gelistirme-1"   # test verisi; urun kaynagindaki bir sabit DEGIL
STRONG = "Yeni-Guclu-Parola-4821"


def make_app(tmp_path, dev=True, **cfg):
    base = dict(data_dir=tmp_path, auth_required=True, min_free_gb=0.001)
    base.update(cfg)
    app = create_app(Config(**base), camera_factory=FakeCamera, detector=FakeDetector(), start_pipeline=False)
    auth = app.extensions["visionguard"]["auth"]
    if dev:
        auth.create_dev_admin(DEVPW)
    return app, auth


def login(c, user="admin", pw=DEVPW):
    tok = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    return c.post("/api/auth/login", json={"username": user, "password": pw}, headers={"X-CSRF-Token": tok})


def csrf(c):
    return {"X-CSRF-Token": c.get("/api/auth/session").get_json()["data"]["csrf_token"]}


def test_dev_admin_created_hashed_and_flagged(tmp_path):
    app, auth = make_app(tmp_path)
    a = auth.get_admin()
    assert a["username"] == "admin" and a["must_change"] == 1
    assert a["password_hash"].startswith(("scrypt:", "pbkdf2:")) and DEVPW not in a["password_hash"]
    raw = sqlite3.connect(tmp_path / "visionguard.db").execute("select * from admin_user").fetchall()
    assert DEVPW not in repr(raw)  # veritabaninda duz metin yok


def test_bootstrap_never_overwrites_existing_admin(tmp_path):
    app, auth = make_app(tmp_path, dev=False)
    auth.create_admin("yonetici", "Gercek-Guclu-Parola-77")
    before = auth.get_admin()["password_hash"]
    with pytest.raises(RuntimeError):
        auth.create_dev_admin(DEVPW)
    assert auth.get_admin()["password_hash"] == before and auth.get_admin()["username"] == "yonetici"


def test_dev_password_minimum_length(tmp_path):
    _, auth = make_app(tmp_path, dev=False)
    with pytest.raises(PasswordPolicyError):
        auth.create_dev_admin("kisa")


def test_login_flags_must_change_and_blocks_api_until_changed(tmp_path):
    app, _ = make_app(tmp_path)
    c = app.test_client()
    r = login(c)
    assert r.status_code == 200 and r.get_json()["data"]["must_change_password"] is True
    assert c.get("/api/auth/session").get_json()["data"]["must_change_password"] is True
    for path in ("/api/status", "/api/events", "/api/stream", "/api/storage", "/api/config", "/api/events/1/photo", "/api/clips/1/video"):
        r = c.get(path)
        assert r.status_code == 403 and r.get_json()["error"]["code"] == "password_change_required", path
    assert c.get("/api/health").status_code == 200  # izin verilen uclar


def test_forced_change_rules_and_session_refresh(tmp_path):
    app, auth = make_app(tmp_path)
    c, other = app.test_client(), app.test_client()
    login(c); login(other)
    pre_csrf = csrf(c)["X-CSRF-Token"]
    h = {"X-CSRF-Token": pre_csrf}
    url = "/api/auth/password"
    assert c.post(url, json={"current_password": "yanlis-parola-1", "new_password": STRONG}, headers=h).status_code == 401
    assert c.post(url, json={"current_password": DEVPW, "new_password": DEVPW}, headers=h).get_json()["error"]["code"] == "weak_password"
    for weak in ("admin123", "kisa", "aaaaaaaaaaaaaaaa", "admin-parolasi-12"):  # varsayilan/yaygin/kullanici adini iceren
        r = c.post(url, json={"current_password": DEVPW, "new_password": weak}, headers=h)
        assert r.status_code == 400 and r.get_json()["error"]["code"] == "weak_password", weak
    assert auth.get_admin()["must_change"] == 1  # basarisiz denemeler bayragi kaldirmaz
    ok = c.post(url, json={"current_password": DEVPW, "new_password": STRONG}, headers=h)
    assert ok.status_code == 200 and ok.get_json()["data"]["csrf_token"] != pre_csrf  # CSRF yenilendi
    assert auth.get_admin()["must_change"] == 0
    assert c.get("/api/status").status_code == 200  # bu oturum yenilenmis olarak devam eder
    assert other.get("/api/status").status_code in (401, 403)  # diger oturum gecersiz
    eski = app.test_client()
    assert login(eski).status_code == 401  # gecici parola artik calismaz
    assert login(eski, "admin", STRONG).status_code == 200


def test_default_password_cannot_be_chosen_as_new_password_even_later(tmp_path):
    app, auth = make_app(tmp_path)
    c = app.test_client(); login(c)
    h = csrf(c)
    c.post("/api/auth/password", json={"current_password": DEVPW, "new_password": STRONG}, headers=h)
    h2 = csrf(c)
    r = c.post("/api/auth/password", json={"current_password": STRONG, "new_password": "admin123"}, headers=h2)
    assert r.status_code == 400  # sonradan da varsayilan/zayif parola secilemez


def test_login_still_rate_limited_for_dev_account(tmp_path):
    app, _ = make_app(tmp_path, login_max_failures=3)
    c = app.test_client()
    for _ in range(3):
        assert login(c, "admin", "yanlis-parola-12").status_code == 401
    assert login(c).status_code == 429  # dogru parola bile kilitliyken reddedilir


# ----------------------------------------------------------------------------- LAN / HTTPS engeli
def _tls(tmp_path):
    c, k = tmp_path / "c.pem", tmp_path / "k.pem"
    c.write_text("x"); k.write_text("x")
    return c, k


def test_lan_mode_refused_while_default_password_active(tmp_path):
    _, auth = make_app(tmp_path)  # dev admin DB'de
    c, k = _tls(tmp_path)
    with pytest.raises(ConfigError, match="parola"):
        create_app(Config(data_dir=tmp_path, host="192.168.1.20", lan_mode=True, tls_cert=c, tls_key=k, min_free_gb=0.001),
                   camera_factory=FakeCamera, detector=FakeDetector(), start_pipeline=False)


def test_https_refused_even_on_loopback_while_default_password_active(tmp_path):
    make_app(tmp_path)
    c, k = _tls(tmp_path)
    with pytest.raises(ConfigError):
        create_app(Config(data_dir=tmp_path, tls_cert=c, tls_key=k, min_free_gb=0.001), camera_factory=FakeCamera, detector=FakeDetector(), start_pipeline=False)


def test_lan_allowed_after_password_changed(tmp_path):
    app, auth = make_app(tmp_path)
    auth.set_password(STRONG)
    c, k = _tls(tmp_path)
    create_app(Config(data_dir=tmp_path, host="192.168.1.20", lan_mode=True, tls_cert=c, tls_key=k, min_free_gb=0.001),
               camera_factory=FakeCamera, detector=FakeDetector(), start_pipeline=False)  # hata vermemeli


def test_migration_adds_must_change_to_phase_1c_database(tmp_path):
    db = tmp_path / "visionguard.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE admin_user (id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, password_hash TEXT NOT NULL,"
                " pw_version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    con.execute("INSERT INTO admin_user (id, username, password_hash, created_at, updated_at) VALUES (1,'yonetici','h','t','t')")
    con.commit(); con.close()
    a = AuthManager(db, tmp_path).get_admin()
    assert a["username"] == "yonetici" and a["must_change"] == 0  # mevcut hesap korunur, bayrak yok


# ----------------------------------------------------------------------------- manage.py komutu
def run_manage(tmp_path, *args, stdin="", extra_env=None):
    env = {**os.environ, "VG_DATA_DIR": str(tmp_path), "PYTHONIOENCODING": "utf-8"}
    for k in list(env):
        if k.startswith("VG_") and k != "VG_DATA_DIR":
            env.pop(k)
    env.update(extra_env or {})
    return subprocess.run([sys.executable, "manage.py", *args], cwd=ROOT, env=env, input=stdin, capture_output=True, text=True, timeout=60)


def test_manage_bootstrap_dev_admin_announces_and_creates(tmp_path):
    r = run_manage(tmp_path, "bootstrap-dev-admin", "--password-stdin", stdin=DEVPW + "\n")
    out = r.stdout + r.stderr
    assert r.returncode == 0 and "'admin'" in out and "ZORUNLU" in out and "localhost" in out
    assert DEVPW not in out  # parola ciktiya yazilmaz
    a = AuthManager(tmp_path / "visionguard.db", tmp_path).get_admin()
    assert a["username"] == "admin" and a["must_change"] == 1


def test_manage_bootstrap_is_one_shot_and_refuses_lan(tmp_path):
    assert run_manage(tmp_path, "bootstrap-dev-admin", "--password-stdin", stdin=DEVPW + "\n").returncode == 0
    h1 = AuthManager(tmp_path / "visionguard.db", tmp_path).get_admin()["password_hash"]
    r = run_manage(tmp_path, "bootstrap-dev-admin", "--password-stdin", stdin="baska-parola-99\n")
    assert r.returncode == 1 and "zaten var" in (r.stdout + r.stderr)
    assert AuthManager(tmp_path / "visionguard.db", tmp_path).get_admin()["password_hash"] == h1  # sessizce degismedi
    r2 = run_manage(tmp_path / "x", "bootstrap-dev-admin", "--password-stdin", stdin=DEVPW + "\n", extra_env={"VG_AUTH_REQUIRED": "1", "VG_HOST": "192.168.1.9", "VG_LAN_MODE": "1"})
    assert r2.returncode != 0  # LAN yapilandirmasinda gelistirme hesabi olusturulmaz


def test_default_dev_password_is_not_hardcoded_anywhere_in_product_source():
    needle = "admin" + "123"
    hits = []
    for base in (ROOT / "app", ROOT / "manage.py"):
        files = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file() and p.suffix in (".py", ".js", ".html", ".css", ".json", ".webmanifest")]
        for p in files:
            if needle in p.read_text(encoding="utf-8", errors="ignore").lower():
                # yalniz 'zayif parola' kara listesi izinli (yeni parola olarak reddetmek icin)
                if not (p.name == "auth.py"):
                    hits.append(str(p))
    assert not hits, hits
    auth_src = (ROOT / "app" / "auth.py").read_text(encoding="utf-8")
    assert re.findall(r"[^\n]*" + needle + r"[^\n]*", auth_src)[0].lstrip().startswith(('"admin123"', '"admin1234"')) or "_WEAK" in auth_src
    assert "create_dev_admin(" in auth_src and 'VALUES (1, \'admin\'' in auth_src  # kullanici adi sabit, parola degil


def test_stdin_password_reader_strips_bom_and_line_endings():
    import io
    sys.path.insert(0, str(ROOT))
    import manage
    for raw in (b"abc12345\n", b"abc12345\r\n", b"\xef\xbb\xbfabc12345\r\n", b"abc12345"):
        assert manage.read_stdin_password(io.BytesIO(raw)) == "abc12345", raw


def test_bootstrap_via_stdin_with_bom_produces_a_working_login(tmp_path):
    env = {**os.environ, "VG_DATA_DIR": str(tmp_path), "PYTHONIOENCODING": "utf-8"}
    for k in list(env):
        if k.startswith("VG_") and k != "VG_DATA_DIR":
            env.pop(k)
    r = subprocess.run([sys.executable, "manage.py", "bootstrap-dev-admin", "--password-stdin"], cwd=ROOT, env=env,
                       input=b"\xef\xbb\xbf" + DEVPW.encode() + b"\r\n", capture_output=True, timeout=60)
    assert r.returncode == 0
    assert AuthManager(tmp_path / "visionguard.db", tmp_path).verify("admin", DEVPW)  # BOM'suz, tam parola gecerli
