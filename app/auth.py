"""Tek yonetici kullanicisi, oturum, CSRF ve giris denemesi sinirlandirma.

Tasarim notlari
  * Parola kaynak kodda/ortamda YOK: `python manage.py create-admin` ile terminalde (gizli giris) olusturulur.
  * Parola hash'i: werkzeug scrypt. Hash `admin_user` tablosunda (visionguard.db, Git disinda).
  * Oturum: Flask imzali cookie (HttpOnly, SameSite=Lax, TLS varsa Secure). Bosta kalma zaman asimi + mutlak omur.
  * CSRF: oturuma bagli rastgele belirtec, tum durum degistiren isteklerde `X-CSRF-Token` + Origin kontrolu.
  * Giris sinirlandirma: IP basina ve hesap basina bellek ici sayac, kilitlenme + Retry-After.
  * Hicbir parola/oturum bilgisi loglanmaz.
"""
from __future__ import annotations

import hmac
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from flask import Blueprint, Flask, Response, current_app, jsonify, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

MIN_PASSWORD_LEN = 12
MAX_PASSWORD_LEN = 128
ABSOLUTE_SESSION_SECONDS = 7 * 24 * 3600
_WEAK = {"password1234", "123456789012", "qwertyuiop12", "visionguard1", "administrator", "passwordpassword",
         "admin123", "admin1234", "admin12345", "admin123456", "yonetici123"}
DEV_MIN_PASSWORD_LEN = 8  # yalnizca gelistirme bootstrap hesabi icin; ilk giriste degistirmek ZORUNLU

_SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_user (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    username      TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    pw_version    INTEGER NOT NULL DEFAULT 1,
    must_change   INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
"""


class PasswordPolicyError(ValueError):
    pass


def validate_password(password: str, username: str = "") -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise PasswordPolicyError(f"Parola en az {MIN_PASSWORD_LEN} karakter olmalı")
    if len(password) > MAX_PASSWORD_LEN:
        raise PasswordPolicyError(f"Parola en fazla {MAX_PASSWORD_LEN} karakter olabilir")
    if len(set(password)) < 5:
        raise PasswordPolicyError("Parola çok basit (tekrarlayan karakterler)")
    if username and username.lower() in password.lower():
        raise PasswordPolicyError("Parola kullanıcı adını içermemeli")
    if password.lower() in _WEAK:
        raise PasswordPolicyError("Parola çok yaygın; başka bir parola seçin")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LoginLimiter:
    """IP ve hesap bazli basarisiz giris sayaci (bellek ici; yeniden baslatmada sifirlanir)."""

    def __init__(self, max_failures: int, lockout_seconds: float, clock: Callable[[], float] = time.time) -> None:
        self.max_failures = max_failures
        self.lockout = lockout_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._fails: Dict[Tuple[str, str], List[float]] = {}
        self._locked: Dict[Tuple[str, str], float] = {}

    def _keys(self, ip: str, username: str) -> List[Tuple[Tuple[str, str], int]]:
        # IP: max_failures; hesap: 4 kat (saldirganin tek hesabi tamamen kilitlemesini zorlastirir)
        return [(("ip", ip), self.max_failures), (("user", username.lower()[:64]), self.max_failures * 4)]

    def retry_after(self, ip: str, username: str) -> int:
        now = self._clock()
        with self._lock:
            waits = [self._locked[k] - now for k, _ in self._keys(ip, username) if self._locked.get(k, 0) > now]
        return int(max(waits)) + 1 if waits else 0

    def failure(self, ip: str, username: str) -> None:
        now = self._clock()
        with self._lock:
            for key, limit in self._keys(ip, username):
                hist = [t for t in self._fails.get(key, []) if now - t < self.lockout] + [now]
                self._fails[key] = hist
                if len(hist) >= limit:
                    self._locked[key] = now + self.lockout
                    self._fails[key] = []

    def success(self, ip: str, username: str) -> None:
        with self._lock:
            for key, _ in self._keys(ip, username):
                self._fails.pop(key, None)
                self._locked.pop(key, None)


class AuthManager:
    def __init__(self, db_path: Path, data_dir: Path, *, idle_minutes: int = 480, max_failures: int = 5,
                 lockout_minutes: int = 15, clock: Callable[[], float] = time.time) -> None:
        self.db_path = Path(db_path)
        self.data_dir = Path(data_dir)
        self.idle_seconds = idle_minutes * 60
        self._clock = clock
        self.limiter = LoginLimiter(max_failures, lockout_minutes * 60, clock)
        self._dummy_hash = generate_password_hash(secrets.token_hex(16))  # kullanici yokken zamanlama esitleme
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as c, c:
            c.executescript(_SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(admin_user)")}
            if "must_change" not in cols:  # Phase 1C sonrasi veritabanlari icin migration
                c.execute("ALTER TABLE admin_user ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")

    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ---- gizli anahtar ----
    def secret_key(self) -> bytes:
        path = self.data_dir / ".secret_key"
        if path.is_file():
            data = path.read_bytes()
            if len(data) >= 32:
                return data
        key = secrets.token_bytes(48)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return key

    # ---- kullanici ----
    def get_admin(self) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as c:
            row = c.execute("SELECT * FROM admin_user WHERE id = 1").fetchone()
        return dict(row) if row else None

    def admin_exists(self) -> bool:
        return self.get_admin() is not None

    def create_admin(self, username: str, password: str) -> None:
        username = username.strip()
        if not (3 <= len(username) <= 32) or not username.replace("_", "").replace("-", "").replace(".", "").isalnum():
            raise PasswordPolicyError("Kullanıcı adı 3-32 karakter; harf, rakam, '.', '_' veya '-' içerebilir")
        validate_password(password, username)
        now = _now_iso()
        with closing(self._connect()) as c, c:
            if c.execute("SELECT 1 FROM admin_user WHERE id = 1").fetchone():
                raise RuntimeError("Yonetici zaten var; parolayi degistirmek icin set-password kullanin")
            c.execute("INSERT INTO admin_user (id, username, password_hash, created_at, updated_at)"
                      " VALUES (1, ?, ?, ?, ?)", (username, generate_password_hash(password), now, now))

    def create_dev_admin(self, password: str) -> None:
        """GELISTIRME bootstrap: kullanici adi 'admin'; parola cagirandan gelir (kaynakta sabit DEGIL).
        Politika yerine yalnizca alt sinir uygulanir ve hesap `must_change` ile isaretlenir:
        ilk giriste parola degistirilmeden hicbir API kullanilamaz; LAN/HTTPS acilamaz."""
        if len(password) < DEV_MIN_PASSWORD_LEN or len(password) > MAX_PASSWORD_LEN:
            raise PasswordPolicyError(f"Gelistirme parolasi {DEV_MIN_PASSWORD_LEN}-{MAX_PASSWORD_LEN} karakter olmali")
        now = _now_iso()
        with closing(self._connect()) as c, c:
            if c.execute("SELECT 1 FROM admin_user WHERE id = 1").fetchone():
                raise RuntimeError("Yönetici hesabı zaten var; hiçbir şey değiştirilmedi")
            c.execute("INSERT INTO admin_user (id, username, password_hash, must_change, created_at, updated_at)"
                      " VALUES (1, 'admin', ?, 1, ?, ?)", (generate_password_hash(password), now, now))

    def set_password(self, password: str) -> int:
        admin = self.get_admin()
        if not admin:
            raise RuntimeError("Yonetici yok")
        validate_password(password, admin["username"])
        with closing(self._connect()) as c, c:
            c.execute("UPDATE admin_user SET password_hash=?, pw_version=pw_version+1, must_change=0, updated_at=? WHERE id=1",
                      (generate_password_hash(password), _now_iso()))
        return int(admin["pw_version"]) + 1

    def verify(self, username: str, password: str) -> Optional[Dict[str, Any]]:
        admin = self.get_admin()
        ok_user = admin is not None and hmac.compare_digest(admin["username"].lower().encode(),
                                                            username.strip().lower().encode())
        good = check_password_hash(admin["password_hash"] if ok_user else self._dummy_hash, password)
        return admin if (ok_user and good) else None


# ---------------------------------------------------------------- Flask entegrasyonu
auth_bp = Blueprint("auth", __name__)

PUBLIC_EXACT = {"/login", "/api/auth/session", "/api/auth/login", "/api/health", "/sw.js",
                "/manifest.webmanifest", "/offline", "/favicon.ico",
                "/present", "/present/enter", "/present/exit"}
PUBLIC_TUNNEL_GUEST_EXACT = {"/present", "/present/enter", "/present/exit", "/favicon.ico"}
GUEST_API_PREFIX = "/api/present/"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def is_public_tunnel_request() -> bool:
    """Istek herkese acik internet tunelinden (Tailscale Funnel veya Cloudflare Tunnel) mi geldi?

    Tailscale Funnel her dis internet isteginde 'Tailscale-Funnel-Request' basligini ekler
    (istemci tarafindan taklit edilemez; tailnet-ici Tailscale Serve bu basligi eklemez).
    Cloudflare Tunnel ise 'CF-Connecting-IP' basligini ekler.
    """
    return bool(request.headers.get("Tailscale-Funnel-Request") or request.headers.get("CF-Connecting-IP"))
MUST_CHANGE_ALLOWED = {"/api/auth/session", "/api/auth/logout", "/api/auth/password", "/api/health"}


def _json(ok: bool, payload: Any, status: int = 200, headers: Optional[Dict[str, str]] = None):
    body = {"ok": True, "data": payload} if ok else {"ok": False, "error": payload}
    resp = jsonify(body)
    resp.status_code = status
    for k, v in (headers or {}).items():
        resp.headers[k] = v
    return resp


def _auth() -> AuthManager:
    return current_app.extensions["visionguard"]["auth"]


def _required() -> bool:
    return current_app.extensions["visionguard"]["config"].auth_required


def _csrf_token() -> str:
    tok = session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["csrf"] = tok
    return tok


def current_user() -> Optional[str]:
    """Gecerli (zaman asimina ugramamis) oturumun kullanici adi; yoksa None. Oturumu tazeler."""
    if not session.get("uid"):
        return None
    now = _auth()._clock()
    if now - session.get("login_at", 0) > ABSOLUTE_SESSION_SECONDS or \
            now - session.get("last_seen", 0) > _auth().idle_seconds:
        session.clear()
        return None
    admin = _auth().get_admin()
    if not admin or admin["pw_version"] != session.get("pwv") or admin["username"] != session.get("uid"):
        session.clear()  # parola degisti / kullanici yok -> diger oturumlar dusurulur
        return None
    if now - session.get("last_seen", 0) > 30:
        session["last_seen"] = int(now)
    return admin["username"]


def _origin_ok() -> bool:
    origin = request.headers.get("Origin")
    if not origin:
        return True  # SameSite + CSRF belirteci zaten gerekli; Origin'siz (ayni-site) istekler kabul
    netloc = urlsplit(origin).netloc
    if netloc == request.host:
        return True
    cfg = current_app.extensions["visionguard"]["config"]
    # Vekil modunda tarayicinin gordugu (Tailscale) adres Host basligindan farkli olabilir -> yapilandirilmis adresler
    return bool(cfg.behind_proxy and netloc.split(":")[0].lower() in {h.lower() for h in cfg.allowed_hosts})


def init_auth(app: Flask) -> None:
    app.register_blueprint(auth_bp)

    @app.before_request
    def guard():  # noqa: ANN202
        path = request.path
        if is_public_tunnel_request():
            # Herkese acik HTTPS tunelinde YALNIZCA salt-okunur misafir sunumu ve statik varliklar izinlidir.
            # Yonetici girisi (/login, /api/auth/*), ana panel (/) ve tum yonetici API'leri 403 ile engellenir.
            allowed_public = (
                request.method == "GET"
                and (
                    path in PUBLIC_TUNNEL_GUEST_EXACT
                    or path.startswith(GUEST_API_PREFIX)
                    or path.startswith("/static/")
                )
            )
            if not allowed_public:
                if path.startswith("/api/"):
                    return _json(
                        False,
                        {"code": "public_admin_blocked",
                         "message": "Bu rota herkese açık sunum tünelinde güvenlik gereği kapalıdır"},
                        403,
                    )
                return Response(
                    "Bu alan herkese açık sunum bağlantısında kapalıdır.",
                    status=403,
                    mimetype="text/plain",
                )
        if request.method in UNSAFE and path.startswith("/api/"):
            if not _origin_ok():
                return _json(False, {"code": "bad_origin", "message": "Geçersiz istek kaynağı"}, 403)
            sent = request.headers.get("X-CSRF-Token", "")
            tok = session.get("csrf", "")
            if not tok or not hmac.compare_digest(sent, tok):
                return _json(False, {"code": "csrf_failed", "message": "CSRF doğrulaması başarısız"}, 403)
        if not _required():
            return None
        if path in PUBLIC_EXACT or path.startswith("/static/"):
            return None
        # Misafir salt-okunur API yollari kendi imzali `vg_guest` cerezini zorunlu dogrular (yonetici yetkisi vermez)
        if request.method == "GET" and path.startswith(GUEST_API_PREFIX):
            return None
        if current_user():
            admin = _auth().get_admin()
            if admin and admin["must_change"] and path.startswith("/api/") and path not in MUST_CHANGE_ALLOWED:
                return _json(False, {"code": "password_change_required",
                                     "message": "Devam etmeden önce parolanızı değiştirmelisiniz"}, 403)
            return None
        if path.startswith("/api/"):
            code = "unauthorized" if _auth().admin_exists() else "setup_required"
            return _json(False, {"code": code, "message": "Oturum açmanız gerekiyor"}, 401)
        return redirect("/login")


@auth_bp.get("/login")
def login_page():
    if _required() and current_user():
        return redirect("/")
    return render_template("login.html", setup_required=_required() and not _auth().admin_exists())


@auth_bp.get("/api/auth/session")
def session_info():
    user = current_user() if _required() else "local"
    return _json(True, {
        "authenticated": bool(user),
        "username": user,
        "auth_required": _required(),
        "setup_required": _required() and not _auth().admin_exists(),
        "must_change_password": bool(user and _required() and (_auth().get_admin() or {}).get("must_change")),
        "csrf_token": _csrf_token(),
        "idle_timeout_minutes": _auth().idle_seconds // 60,
    })


@auth_bp.post("/api/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", ""))[:64]
    password = str(data.get("password", ""))[:MAX_PASSWORD_LEN + 1]
    ip = request.remote_addr or "?"
    auth = _auth()
    wait = auth.limiter.retry_after(ip, username)
    if wait:
        return _json(False, {"code": "rate_limited", "message": f"Çok fazla deneme. {wait} sn sonra tekrar deneyin"},
                     429, {"Retry-After": str(wait)})
    if not auth.admin_exists():
        return _json(False, {"code": "setup_required", "message": "Önce terminalde 'python manage.py create-admin' çalıştırın"}, 409)
    admin = auth.verify(username, password)
    if not admin:
        auth.limiter.failure(ip, username)
        return _json(False, {"code": "invalid_credentials", "message": "Kullanıcı adı veya parola hatalı"}, 401)
    auth.limiter.success(ip, username)
    session.clear()  # oturum sabitleme (fixation) korumasi
    now = int(auth._clock())
    session.update(uid=admin["username"], pwv=admin["pw_version"], login_at=now, last_seen=now,
                   csrf=secrets.token_urlsafe(32))
    session.permanent = True  # cookie kalici; bosta kalma suresi sunucu tarafinda denetlenir
    return _json(True, {"username": admin["username"], "csrf_token": session["csrf"],
                        "must_change_password": bool(admin["must_change"])})


@auth_bp.post("/api/auth/logout")
def logout():
    session.clear()
    # Tarayicida kalan onbellek/depolama temizligi (guvenli baglamlarda desteklenir)
    return _json(True, {"logged_out": True}, 200, {"Clear-Site-Data": '"cache", "storage"'})


@auth_bp.post("/api/auth/password")
def change_password():
    user = current_user() if _required() else None
    if _required() and not user:
        return _json(False, {"code": "unauthorized", "message": "Oturum açmanız gerekiyor"}, 401)
    if not _required():
        return _json(False, {"code": "auth_disabled", "message": "Kimlik doğrulama kapalı"}, 409)
    data = request.get_json(silent=True) or {}
    cur, new = str(data.get("current_password", "")), str(data.get("new_password", ""))
    auth = _auth()
    wait = auth.limiter.retry_after(request.remote_addr or "?", user)
    if wait:
        return _json(False, {"code": "rate_limited", "message": f"Çok fazla deneme. {wait} sn bekleyin"}, 429, {"Retry-After": str(wait)})
    if not auth.verify(user, cur):
        auth.limiter.failure(request.remote_addr or "?", user)
        return _json(False, {"code": "invalid_credentials", "message": "Mevcut parola hatalı"}, 401)
    if new == cur:
        return _json(False, {"code": "weak_password", "message": "Yeni parola mevcut parolayla aynı olamaz"}, 400)
    try:
        version = auth.set_password(new)
    except PasswordPolicyError as exc:
        return _json(False, {"code": "weak_password", "message": str(exc)}, 400)
    # Oturum yenileme: eski oturum/CSRF gecersiz, bu tarayici yeni oturumla devam eder; digerleri duser.
    now = int(auth._clock())
    session.clear()
    session.update(uid=user, pwv=version, login_at=now, last_seen=now, csrf=secrets.token_urlsafe(32))
    session.permanent = True
    return _json(True, {"changed": True, "csrf_token": session["csrf"]})
