"""Phase 3C cevrimdisi test paketi: Guvenli Sunum Modu, yetki izolasyonu, QR kod, sureli erisim ve demo etiketleri.

NOT: Gercek telefon/dis ag tuneli kullanilmaz (raporda NOT TESTED olarak isaretlenir).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.camera.base import CameraError, CameraSource
from app.config import Config
from app.main import create_app
from app.presentation import PresentationError, PresentationManager, encode_qr_matrix, qr_svg


class _MockCamera(CameraSource):
    name = "mock-cam"

    def __init__(self, online: bool = True) -> None:
        self._online = online
        self._open = False
        self._frame = np.full((480, 640, 3), (70, 110, 90), dtype=np.uint8)

    def open(self) -> None:
        if not self._online:
            raise CameraError("Kamera kapali (mock)")
        self._open = True

    def read(self):
        time.sleep(0.02)
        return (True, self._frame.copy()) if self._open else (False, None)

    def release(self) -> None:
        self._open = False

    def is_open(self) -> bool:
        return self._open


class _DummyDetector:
    device = "cpu"

    def load(self) -> None:
        pass

    def detect(self, frame):
        return []


def _login_admin(client, app) -> str:
    app.extensions["visionguard"]["auth"].create_admin("admin", "StrongPass!Phase3C#99")
    csrf0 = client.get("/api/auth/session").get_json()["data"]["csrf_token"]
    r = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "StrongPass!Phase3C#99"},
        headers={"X-CSRF-Token": csrf0},
    )
    assert r.status_code == 200
    return client.get("/api/auth/session").get_json()["data"]["csrf_token"]


# ------------------------------------------------------------------ 1. QR Kod uretimi + OpenCV okuma dogrulamasi
def test_qr_code_generation_is_scannable_by_opencv():
    det = cv2.QRCodeDetector()
    samples = [
        "https://vg-demo.ts.net/present/enter?t=AbCdEfGhIjKlMnOpQrStUvWxYz",
        "https://secure-demo.trycloudflare.com/present/enter?t=0123456789abcdef0123456789abcdef",
        "http://192.168.1.42:5000/present/enter?t=localToken12345",
    ]
    for url in samples:
        mat = encode_qr_matrix(url)
        arr = np.where(np.array(mat), 0, 255).astype(np.uint8)
        img = np.pad(arr, 6, constant_values=255).repeat(6, axis=0).repeat(6, axis=1)
        decoded, pts, _ = det.detectAndDecode(img)
        assert pts is not None and decoded == url, f"QR okunamadi: {url}"

        svg = qr_svg(url)
        assert svg.startswith("<svg") and "<script" not in svg and 'role="img"' in svg


# ------------------------------------------------------------------ 2. URL & QR hazirlik kurallari (sahte QR yok)
def test_presentation_manager_blocks_unverified_or_plain_http_tunnel_qr():
    clock_now = [1000.0]
    pm = PresentationManager(b"secret-key-32-bytes-minimum-test!", loopback_only=True, clock=lambda: clock_now[0])

    # Varsayilan: kapali, QR hazir degil
    assert pm.admin_status()["active"] is False
    assert pm.admin_status()["qr_ready"] is False
    with pytest.raises(PresentationError) as e0:
        pm.qr_target_url()
    assert e0.value.code == "not_active"

    # Duz HTTP uzaktan tunel kesinlikle reddedilir
    with pytest.raises(PresentationError) as e_http:
        pm.start(access_mode="https_tunnel", public_base_url="http://demo.trycloudflare.com", confirmed_access=True)
    assert e_http.value.code == "https_required"

    # 127.0.0.1 tunel veya LAN adresi olarak reddedilir
    with pytest.raises(PresentationError):
        pm.start(access_mode="https_tunnel", public_base_url="https://127.0.0.1:5000", confirmed_access=True)
    with pytest.raises(PresentationError):
        pm.start(access_mode="local_lan", public_base_url="http://127.0.0.1:5000", confirmed_access=True)

    # Onaylanmamis HTTPS tuneli -> sunum acilir (yerel onizleme) ama QR URETILMEZ
    st_unconf = pm.start(access_mode="https_tunnel", public_base_url="https://demo.trycloudflare.com", confirmed_access=False)
    assert st_unconf["active"] is True and st_unconf["qr_ready"] is False and st_unconf["share_url"] is None
    with pytest.raises(PresentationError) as e_qr:
        pm.qr_target_url()
    assert e_qr.value.code == "qr_not_ready" and e_qr.value.status_code == 409

    # Onaylanmis HTTPS tuneli -> gercek HTTPS QR hazir
    st_ok = pm.update(confirmed_access=True)
    assert st_ok["qr_ready"] is True and st_ok["share_url"].startswith("https://demo.trycloudflare.com/present/enter?t=")


# ------------------------------------------------------------------ 3. Sureli erisim, oturum siniri ve iptal
def test_presentation_expiry_guest_limit_and_revocation():
    clock_now = [5000.0]
    pm = PresentationManager(b"secret-key-32-bytes-minimum-test!", clock=lambda: clock_now[0])
    st = pm.start(duration_minutes=10, max_guests=2, access_mode="https_tunnel",
                  public_base_url="https://demo.ts.net", confirmed_access=True)
    tok = st["share_url"].split("?t=")[1]

    c1 = pm.redeem_entry_token(tok)
    c2 = pm.redeem_entry_token(tok)
    assert pm.validate_guest_cookie(c1) is not None
    assert pm.validate_guest_cookie(c2) is not None

    # 3. misafir -> 429 guest_limit_reached
    with pytest.raises(PresentationError) as e_lim:
        pm.redeem_entry_token(tok)
    assert e_lim.value.code == "guest_limit_reached" and e_lim.value.status_code == 429

    # Misafirleri cikar & kodu yenile -> eski cerezler ve eski QR gecersiz!
    st_rot = pm.revoke_guests()
    assert pm.validate_guest_cookie(c1) is None
    assert pm.validate_guest_cookie(c2) is None
    with pytest.raises(PresentationError) as e_old:
        pm.redeem_entry_token(tok)
    assert e_old.value.code == "invalid_token" and e_old.value.status_code == 403

    # Yeni kod calisir; 10 dk dolunca otomatik iptal olur
    tok2 = st_rot["share_url"].split("?t=")[1]
    c3 = pm.redeem_entry_token(tok2)
    assert pm.validate_guest_cookie(c3) is not None
    clock_now[0] += 601.0
    assert pm.validate_guest_cookie(c3) is None
    assert pm.admin_status()["active"] is False
    with pytest.raises(PresentationError) as e_exp:
        pm.redeem_entry_token(tok2)
    assert e_exp.value.code == "presentation_ended" and e_exp.value.status_code == 410


# ------------------------------------------------------------------ 4. Tam Flask yetki izolasyonu, secili olaylar & token gizliligi
def test_admin_guest_isolation_selected_events_and_demo_fallback(tmp_path: Path):
    secret_esp32 = "SUPER-SECRET-ESP32-TOKEN-PHASE3C-999"
    cfg = Config(
        data_dir=tmp_path,
        auth_required=True,
        video_enabled=False,
        camera_source="esp32",
        esp32_url="http://127.0.0.1:81/stream",
        esp32_token=secret_esp32,
        min_free_gb=0.001,
    )
    app = create_app(cfg, camera_factory=lambda: _MockCamera(online=False), detector=_DummyDetector(), start_pipeline=True)
    vg = app.extensions["visionguard"]
    admin_client = app.test_client()
    guest_client = app.test_client()

    try:
        # Veritabanina 2 gercek olay ekle (biri secilecek, digeri GIZLI kalacak)
        rec_dir = cfg.recordings_dir / "2026-11-22"
        rec_dir.mkdir(parents=True, exist_ok=True)
        ok_jpg, buf = cv2.imencode(".jpg", np.full((240, 320, 3), (120, 140, 160), dtype=np.uint8))
        assert ok_jpg
        (rec_dir / "ev1.jpg").write_bytes(buf.tobytes())
        (rec_dir / "ev2.jpg").write_bytes(buf.tobytes())
        now = datetime.now(timezone.utc)
        ev1 = vg["store"].add_event(detected_at=now, person_count=1, confidence=0.92,
                                    photo_path="2026-11-22/ev1.jpg", camera_source="esp32cam:127.0.0.1")
        ev2 = vg["store"].add_event(detected_at=now, person_count=2, confidence=0.88,
                                    photo_path="2026-11-22/ev2.jpg", camera_source="esp32cam:127.0.0.1")

        # Oturumsuz yonetici rotasi -> 401/403
        assert guest_client.get("/api/presentation/status").status_code == 401
        assert guest_client.post("/api/presentation/start", json={}).status_code == 403

        csrf = _login_admin(admin_client, app)

        # 1) Once olay secmeden (demo fallback=True) ve kamera cevrimdisiyken baslat
        r_st = admin_client.post(
            "/api/presentation/start",
            json={
                "duration_minutes": 30,
                "max_guests": 3,
                "selected_event_ids": [],
                "allow_live_camera": False,
                "use_demo_fallback": True,
                "access_mode": "https_tunnel",
                "public_base_url": "https://demo-vg.trycloudflare.com",
                "confirmed_access": True,
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert r_st.status_code == 200
        pdata = r_st.get_json()["data"]
        assert pdata["qr_ready"] is True

        # Admin QR SVG alabildigini dogrula
        r_qr = admin_client.get("/api/presentation/qr.svg")
        assert r_qr.status_code == 200 and "image/svg+xml" in r_qr.mimetype

        # Misafir QR baglantisiyla giris yapar
        r_enter = guest_client.get(pdata["preview_url"], follow_redirects=False)
        assert r_enter.status_code == 303 and r_enter.headers["Location"].endswith("/present")
        assert "vg_guest=" in (r_enter.headers.get("Set-Cookie") or "")
        assert "vg_session=" not in (r_enter.headers.get("Set-Cookie") or "")

        # Misafir /present ve /api/present/summary okuyabilir; demo etiketli ve sifir gizli bilgi!
        assert guest_client.get("/present").status_code == 200
        r_sum = guest_client.get("/api/present/summary")
        assert r_sum.status_code == 200
        raw_text = r_sum.get_data(as_text=True)
        assert secret_esp32 not in raw_text and "127.0.0.1" not in raw_text
        sd = r_sum.get_json()["data"]
        assert sd["camera"]["is_demo"] is True
        assert sd["events"]["using_demo_events"] is True
        assert all(e["is_demo"] is True and "Demo" in e["badge"] for e in sd["events"]["items"])
        # PIR ve Buzzer dogrulanmis gibi gosterilmemeli
        mod_map = {m["name"]: m["status"] for m in sd["architecture"]["modules"]}
        assert any("PIR" in k and v == "planned" for k, v in mod_map.items())
        assert any("Buzzer" in k and v == "planned" for k, v in mod_map.items())

        # Demo stream & demo photo -> X-VG-Demo: 1
        r_str = guest_client.get("/api/present/stream")
        assert r_str.status_code == 200 and r_str.headers.get("X-VG-Demo") == "1"
        assert guest_client.get("/api/present/demo-photo/1").status_code == 200

        # KRITIK YETKI IZOLASYONU: Misafir HICBIR yonetici yoluna erisemez!
        assert guest_client.get("/").status_code == 302
        for admin_get in ("/api/status", "/api/events", "/api/config", "/api/system",
                          "/api/pir/events", "/api/alarm/status", "/api/presentation/status",
                          "/api/presentation/qr.svg"):
            assert guest_client.get(admin_get).status_code == 401, admin_get
        for admin_post in ("/api/alarm/trigger", "/api/alarm/config", "/api/camera/capture-hd",
                           "/api/presentation/stop", "/api/auth/password"):
            assert guest_client.post(admin_post, json={}).status_code in (401, 403), admin_post

        # Secilmemis gercek olaylar (ev1, ev2) misafire KAPALI!
        assert guest_client.get(f"/api/present/events/{ev1}/photo").status_code == 404
        assert guest_client.get(f"/api/present/events/{ev2}/photo").status_code == 404

        # 2) Yonetici yalnizca ev1'i sunum icin secer -> ev1 acilir, ev2 HALA 404!
        r_upd = admin_client.post(
            "/api/presentation/update",
            json={"selected_event_ids": [ev1]},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_upd.status_code == 200
        sd2 = guest_client.get("/api/present/summary").get_json()["data"]
        assert sd2["events"]["using_demo_events"] is False
        assert [e["id"] for e in sd2["events"]["items"]] == [ev1]
        assert guest_client.get(f"/api/present/events/{ev1}/photo").status_code == 200
        assert guest_client.get(f"/api/present/events/{ev2}/photo").status_code == 404

        # 3) Yonetici sunumu durdurur -> misafir oturumu ANINDA iptal olur!
        assert admin_client.post("/api/presentation/stop", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200
        assert guest_client.get("/api/present/summary").status_code == 401
        assert guest_client.get("/present").status_code == 410
        assert guest_client.get(f"/api/present/events/{ev1}/photo").status_code == 401
    finally:
        vg["pir"].stop()
        vg["alarm"].shutdown()
        vg["pipeline"].stop()


def test_present_template_csp_clean():
    tpl = Path("app/web/templates/present.html").read_text(encoding="utf-8")
    assert "onclick=" not in tpl and "javascript:" not in tpl and " style=" not in tpl
    assert "<script>" not in tpl


def test_public_tunnel_blocks_admin_login_and_sensitive_routes(tmp_path: Path):
    """Tailscale Funnel / Cloudflare Tunnel uzerinden gelen dis isteklerde /login ve yonetici rotalari 403 olmalidir."""
    cfg = Config(data_dir=tmp_path, auth_required=True, video_enabled=False, min_free_gb=0.001)
    app = create_app(cfg, camera_factory=lambda: _MockCamera(online=False), detector=_DummyDetector(), start_pipeline=False)
    vg = app.extensions["visionguard"]
    admin_client = app.test_client()
    public_client = app.test_client()

    csrf = _login_admin(admin_client, app)
    st = admin_client.post(
        "/api/presentation/start",
        json={
            "duration_minutes": 30,
            "max_guests": 3,
            "selected_event_ids": [],
            "allow_live_camera": False,
            "use_demo_fallback": True,
            "access_mode": "https_tunnel",
            "public_base_url": "https://example-host.tail00000.ts.net:8443",
            "confirmed_access": True,
        },
        headers={"X-CSRF-Token": csrf},
    ).get_json()["data"]

    for hdr in ({"Tailscale-Funnel-Request": "?1"}, {"CF-Connecting-IP": "198.51.100.25"}):
        # Yonetici giris sayfasi, ana sayfa ve tum hassas API'ler 403 ile engellenmeli!
        for blocked_get in ("/", "/login", "/api/health", "/api/auth/session", "/api/status",
                            "/api/events", "/api/config", "/api/system", "/api/presentation/status"):
            r = public_client.get(blocked_get, headers=hdr)
            assert r.status_code == 403, (hdr, blocked_get, r.status_code)
        for blocked_post in ("/api/auth/login", "/api/alarm/trigger", "/api/presentation/stop"):
            r = public_client.post(blocked_post, json={}, headers=hdr)
            assert r.status_code == 403, (hdr, blocked_post, r.status_code)

        # Misafir sunum girisi, /present, /api/present/* ve /static/* CALISMALI!
        r_ent = public_client.get(st["preview_url"], headers=hdr, follow_redirects=False)
        assert r_ent.status_code == 303 and r_ent.headers["Location"].endswith("/present")
        assert public_client.get("/present", headers=hdr).status_code == 200
        assert public_client.get("/api/present/summary", headers=hdr).status_code == 200
        assert public_client.get("/static/pwa/logo.svg", headers=hdr).status_code == 200
        assert public_client.get("/present/exit", headers=hdr).status_code == 200

    # Yerel (tunel basligi olmadan) yonetici rotalari normal calismaya devam eder
    assert admin_client.get("/api/presentation/status").status_code == 200
    assert admin_client.get("/api/status").status_code == 200

