"""Phase 3C: Guvenli Sunum Modu (Yonetici kontrol + salt-okunur Misafir rotalari)."""
from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Blueprint, Response, current_app, jsonify, redirect, render_template, request, send_file

from ..database.events import MANUAL_3MP, PLAYABLE_STATUSES
from ..presentation import PresentationError, PresentationManager, qr_svg
from ..recording.photo_recorder import resolve_safe_path
from .routes import _SlotIter, _asset_version

present_bp = Blueprint("presentation", __name__)

GUEST_COOKIE_NAME = "vg_guest"


def _ok(data: Any, status: int = 200):
    return jsonify({"ok": True, "data": data}), status


def _err(code: str, message: str, status: int):
    return jsonify({"ok": False, "error": {"code": code, "message": message}}), status


def _vg() -> Dict[str, Any]:
    return current_app.extensions["visionguard"]


def _pm() -> PresentationManager:
    return _vg()["presentation"]


def _detect_local_lan_ips() -> List[str]:
    """Bilgisayarin ozel yerel ag (RFC1918) IP adreslerini bilgi amacli tespit eder."""
    found: List[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip_s = info[4][0]
            ip = ipaddress.ip_address(ip_s)
            # Tailscale CGNAT (100.64.0.0/10) ve loopback haric ozel LAN IP'leri
            if ip.is_private and not ip.is_loopback and ip not in ipaddress.IPv4Network("100.64.0.0/10"):
                if ip_s not in found:
                    found.append(ip_s)
    except OSError:
        pass
    return found


def _require_guest() -> Optional[Dict[str, Any]]:
    return _pm().validate_guest_cookie(request.cookies.get(GUEST_COOKIE_NAME))


def _set_guest_cookie(resp: Response, val: str) -> Response:
    cfg = _vg()["config"]
    resp.set_cookie(
        GUEST_COOKIE_NAME,
        val,
        httponly=True,
        samesite="Lax",
        secure=cfg.secure_cookies,
        path="/",
    )
    return resp


def _clear_guest_cookie(resp: Response) -> Response:
    resp.delete_cookie(GUEST_COOKIE_NAME, path="/")
    return resp


# ================================================================= YONETICI ROTLARI
# Not: /api/presentation/* altindaki tum rotalar init_auth() tarafindan otomatik olarak
# yonetici oturumu + Origin + CSRF ile korunur (misafir cerezi asla yonetici yetkisi vermez).

@present_bp.get("/api/presentation/status")
def presentation_status():
    cfg = _vg()["config"]
    data = _pm().admin_status()
    data["network_hints"] = {
        "port": cfg.port,
        "local_lan_ips": _detect_local_lan_ips(),
        "allowed_hosts": list(cfg.allowed_hosts),
        "behind_proxy": cfg.behind_proxy,
        "lan_mode": cfg.lan_mode,
        "tls_enabled": cfg.tls_enabled,
    }
    return _ok(data)


@present_bp.post("/api/presentation/start")
def presentation_start():
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return _err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)

    store = _vg()["store"]
    raw_ids = body.get("selected_event_ids", [])
    if not isinstance(raw_ids, list):
        return _err("invalid_event_id", "selected_event_ids liste olmalıdır", 400)
    # Yalnizca veritabaninda gercekten var olan olay kimliklerini kabul et
    valid_ids: List[int] = []
    for eid in raw_ids:
        if isinstance(eid, bool) or not isinstance(eid, int) or eid <= 0:
            return _err("invalid_event_id", "Seçilen olay kimlikleri pozitif tamsayı olmalıdır", 400)
        if store.get_event(eid) is not None:
            valid_ids.append(eid)

    try:
        st = _pm().start(
            duration_minutes=body.get("duration_minutes", 30),
            max_guests=body.get("max_guests", 3),
            selected_event_ids=valid_ids,
            allow_live_camera=bool(body.get("allow_live_camera", False)),
            use_demo_fallback=bool(body.get("use_demo_fallback", True)),
            access_mode=str(body.get("access_mode", "none")),
            public_base_url=str(body.get("public_base_url", "")),
            confirmed_access=bool(body.get("confirmed_access", False)),
        )
    except PresentationError as exc:
        return _err(exc.code, exc.message, exc.status_code)
    return _ok(st)


@present_bp.post("/api/presentation/update")
def presentation_update():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    store = _vg()["store"]
    selected_ids = None
    if "selected_event_ids" in body:
        raw_ids = body["selected_event_ids"]
        if not isinstance(raw_ids, list):
            return _err("invalid_event_id", "selected_event_ids liste olmalıdır", 400)
        selected_ids = []
        for eid in raw_ids:
            if isinstance(eid, bool) or not isinstance(eid, int) or eid <= 0:
                return _err("invalid_event_id", "Seçilen olay kimlikleri pozitif tamsayı olmalıdır", 400)
            if store.get_event(eid) is not None:
                selected_ids.append(eid)
    try:
        st = _pm().update(
            selected_event_ids=selected_ids,
            allow_live_camera=body.get("allow_live_camera") if "allow_live_camera" in body else None,
            use_demo_fallback=body.get("use_demo_fallback") if "use_demo_fallback" in body else None,
            access_mode=str(body["access_mode"]) if "access_mode" in body else None,
            public_base_url=str(body["public_base_url"]) if "public_base_url" in body else None,
            confirmed_access=bool(body["confirmed_access"]) if "confirmed_access" in body else None,
        )
    except PresentationError as exc:
        return _err(exc.code, exc.message, exc.status_code)
    return _ok(st)


@present_bp.post("/api/presentation/stop")
def presentation_stop():
    return _ok(_pm().stop())


@present_bp.post("/api/presentation/revoke-guests")
def presentation_revoke():
    try:
        return _ok(_pm().revoke_guests())
    except PresentationError as exc:
        return _err(exc.code, exc.message, exc.status_code)


@present_bp.get("/api/presentation/qr.svg")
def presentation_qr_svg():
    try:
        url = _pm().qr_target_url()
        svg = qr_svg(url, scale=8, border=4)
    except PresentationError as exc:
        return _err(exc.code, exc.message, exc.status_code)
    except ValueError as exc:
        return _err("qr_error", str(exc), 400)
    resp = Response(svg, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ================================================================= MISAFIR ROTLARI (SALT OKUNUR)

@present_bp.get("/present/enter")
def guest_enter():
    tok = request.args.get("t", "")
    try:
        cookie_val = _pm().redeem_entry_token(tok)
    except PresentationError as exc:
        resp = Response(
            render_template(
                "present.html",
                v=_asset_version(),
                denied=True,
                denied_title="Sunum Erişimi Geçersiz",
                denied_message=exc.message,
            ),
            status=exc.status_code,
            mimetype="text/html",
        )
        return _clear_guest_cookie(resp)
    resp = redirect("/present", code=303)
    return _set_guest_cookie(resp, cookie_val)


@present_bp.get("/present/exit")
def guest_exit():
    _pm().leave_guest(request.cookies.get(GUEST_COOKIE_NAME))
    resp = Response(
        render_template(
            "present.html",
            v=_asset_version(),
            denied=True,
            denied_title="Sunum Oturumu Kapatıldı",
            denied_message="Bu cihazdaki misafir sunum oturumu kapatıldı. Tekrar bağlanmak için geçerli sunum QR kodunu okutabilirsiniz.",
        ),
        status=200,
        mimetype="text/html",
    )
    return _clear_guest_cookie(resp)


@present_bp.get("/present")
def guest_page():
    guest = _require_guest()
    if guest is None:
        resp = Response(
            render_template(
                "present.html",
                v=_asset_version(),
                denied=True,
                denied_title="Sunum Oturumu Sona Erdi",
                denied_message="Sunum Modu kapalı, süresi dolmuş veya erişim yönetici tarafından iptal edilmiş.",
            ),
            status=410,
            mimetype="text/html",
        )
        return _clear_guest_cookie(resp)
    return render_template("present.html", v=_asset_version(), denied=False, denied_title="", denied_message="")


@present_bp.get("/api/present/summary")
def guest_summary():
    guest = _require_guest()
    if guest is None:
        return _err("guest_unauthorized", "Misafir sunum oturumu geçersiz veya süresi doldu", 401)

    vg = _vg()
    st = vg["pipeline"].status()
    store = vg["store"]
    pm = _pm()

    cam_connected = bool(st["camera"]["connected"])
    live_shared = bool(guest["allow_live_camera"] and cam_connected)
    camera_is_demo = not live_shared

    if live_shared:
        cam_label = "Canlı Bağlı"
        cam_detail = "640×480 canlı MJPEG yayın ve gerçek zamanlı YOLO11n işleme etkin."
    elif cam_connected and not guest["allow_live_camera"]:
        cam_label = "Demo / Örnek Veri"
        cam_detail = "Yönetici gizlilik gereği canlı kamera paylaşımını kapalı tuttu; kontrollü demo verisi gösteriliyor."
    else:
        cam_label = "Kamera Çevrimdışı · Demo"
        cam_detail = "Gerçek kamera şu an bağlı değil; sistem arayüzü kontrollü Demo / Örnek Veri ile gösteriliyor."

    # Yalnizca yoneticinin acikca sectigi olaylar (gercek arsiv asla otomatik acilmaz)
    curated: List[Dict[str, Any]] = []
    for eid in guest["selected_event_ids"]:
        ev = store.get_event(eid)
        if ev is None:
            continue
        clips = [c for c in store.get_clips(eid) if c.get("video_path") and c.get("verified") and c.get("status") in PLAYABLE_STATUSES]
        is_3mp = ev.get("event_type") == MANUAL_3MP
        curated.append({
            "id": ev["id"],
            "is_demo": False,
            "badge": "3 MP Fotoğraf" if is_3mp else ("Olay Videosu" if clips else "Olay Fotoğrafı"),
            "title": f"Manuel 3 MP Çekim #{ev['id']}" if is_3mp else f"İnsan Algılama Olayı #{ev['id']}",
            "detected_at": ev["detected_at"],
            "event_type": ev["event_type"],
            "person_count": ev["person_count"],
            "confidence": round(float(ev.get("confidence") or 0.0), 3),
            "duration_seconds": ev.get("duration_seconds"),
            "resolution": (
                f"{ev['photo_width']}×{ev['photo_height']}"
                if ev.get("photo_width") and ev.get("photo_height")
                else "640×480"
            ),
            "photo_url": f"/api/present/events/{ev['id']}/photo" if ev.get("photo_path") else None,
            "video_url": f"/api/present/events/{ev['id']}/video" if clips else None,
            "has_video": bool(clips),
            "is_manual_3mp": is_3mp,
        })

    using_demo_events = False
    if not curated and guest["use_demo_fallback"]:
        curated = pm.demo_sample_events()
        using_demo_events = True

    return _ok({
        "brand": "Nöbetçi",
        "mode": "presentation_readonly",
        "session": {
            "remaining_seconds": guest["remaining_seconds"],
            "expires_at": guest["expires_at"],
            "active_guests": guest["active_guests"],
            "max_guests": guest["max_guests"],
        },
        "camera": {
            "connected": cam_connected,
            "live_shared": live_shared,
            "is_demo": camera_is_demo,
            "state_label": cam_label,
            "detail": cam_detail,
            "resolution": "640×480 canlı / 2048×1536 (3 MP) çekim",
            "stream_url": "/api/present/stream",
        },
        "detection": {
            "model": "YOLO11n",
            "enabled": bool(st["detection"]["enabled"]),
            "is_demo": camera_is_demo,
            "person_count": st["person_count"] if live_shared else 1,
            "max_confidence": st["max_confidence"] if live_shared else 0.91,
            "fps": st["fps"] if live_shared else 0.0,
            "confidence_threshold": st["detection"]["confidence_threshold"],
            "note": (
                "Canlı karelerde gerçek zamanlı kişi tespiti."
                if live_shared
                else "Demo / Örnek Veri: Gerçek kamera bağlı veya paylaşıma açık olmadığında örnek algılama metrikleri gösterilir."
            ),
        },
        "events": {
            "items": curated,
            "shown_count": len(curated),
            "selected_real_count": 0 if using_demo_events else len(curated),
            "using_demo_events": using_demo_events,
            "privacy_note": (
                "Gizlilik gereği yalnızca yönetici tarafından sunum için seçilen kayıtlar gösterilir."
                if not using_demo_events
                else "Demo / Örnek Veri: Gerçek kayıtlar gizli tutulmuş olup örnek sunum kartları gösterilmektedir."
            ),
        },
        "architecture": {
            "ai_summary": (
                "Nöbetçi, AI-Thinker ESP32-CAM (OV5640) üzerinden alınan 640×480 MJPEG canlı akışı "
                "yerel bilgisayarda YOLO11n yapay zekâ modeliyle işler. İnsan algılandığında olay öncesi ve sonrası "
                "tamponlu H.264 MP4 kayıt oluşturur; istenildiğinde 2048×1536 (3 MP) yüksek çözünürlüklü fotoğraf çeker."
            ),
            "pipeline_steps": [
                {"step": "1. Uç Kamera", "detail": "ESP32-CAM + OV5640 (640×480 MJPEG + 3 MP QXGA, token korumalı)"},
                {"step": "2. Renk ve Görüntü", "detail": "Otomatik lenc=0 sensör ayarı + spatial_wb_soft doğal renk düzeltmesi"},
                {"step": "3. Yapay Zekâ", "detail": "YOLO11n insan algılama, güven eşiği ve olay bazlı H.264 video kaydı"},
                {"step": "4. Güvenli Arayüz", "detail": "Yalnız loopback sunucu, ayrı yönetici/misafir oturumları ve süreli QR erişim"},
            ],
            "modules": [
                {"name": "OV5640 Canlı Yayın & 3 MP Fotoğraf", "status": "verified", "label": "Aktif · Doğrulandı"},
                {"name": "YOLO11n Algılama & H.264 Olay Kaydı", "status": "verified", "label": "Aktif · Doğrulandı"},
                {"name": "Güvenli Sunum Modu & QR Erişimi", "status": "verified", "label": "Aktif · Salt Okunur"},
                {"name": "PIR Hareket Sensörü (Phase 3A)", "status": "planned", "label": "Yazılım hazır · Fiziksel test planlı"},
                {"name": "Buzzer Alarm Modülü (Phase 3B)", "status": "planned", "label": "Yazılım hazır · Donanım kilidi kapalı"},
            ],
        },
    })


@present_bp.get("/api/present/stream")
def guest_stream():
    cookie_val = request.cookies.get(GUEST_COOKIE_NAME)
    guest = _pm().validate_guest_cookie(cookie_val)
    if guest is None:
        return _err("guest_unauthorized", "Misafir sunum oturumu geçersiz veya süresi doldu", 401)

    vg = _vg()
    pipeline, slots = vg["pipeline"], vg["stream_slots"]
    pm = _pm()

    st = pipeline.status()
    if not (guest["allow_live_camera"] and st["camera"]["connected"]):
        resp = Response(pm.demo_live_jpeg(), mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-VG-Demo"] = "1"
        return resp

    if not slots.acquire(blocking=False):
        return _err("too_many_streams", "Canlı akış kapasitesi dolu; lütfen kısa süre sonra tekrar deneyin", 429)

    def frames():
        seq = -1
        ticks = 0
        while not pipeline.stopping:
            ticks += 1
            if ticks % 6 == 0:
                g_now = pm.validate_guest_cookie(cookie_val)
                if g_now is None or not g_now["allow_live_camera"]:
                    break
            seq, jpeg = pipeline.wait_for_frame(seq, timeout=1.5)
            if jpeg:
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode()
                    + b"\r\n\r\n"
                    + jpeg
                    + b"\r\n"
                )

    gen = lambda: _SlotIter(frames(), slots)  # noqa: E731
    resp = Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@present_bp.get("/api/present/demo-photo/<int:idx>")
def guest_demo_photo(idx: int):
    if _require_guest() is None:
        return _err("guest_unauthorized", "Misafir sunum oturumu geçersiz veya süresi doldu", 401)
    jpg = _pm().demo_photo_jpeg(idx)
    if jpg is None:
        return _err("not_found", "Örnek görsel bulunamadı", 404)
    resp = Response(jpg, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-VG-Demo"] = "1"
    return resp


@present_bp.get("/api/present/events/<int:event_id>/photo")
def guest_event_photo(event_id: int):
    if _require_guest() is None:
        return _err("guest_unauthorized", "Misafir sunum oturumu geçersiz veya süresi doldu", 401)
    if not _pm().is_event_allowed_for_guest(event_id):
        return _err("not_found", "Bu kayıt sunum için paylaşılmamış", 404)
    ev = _vg()["store"].get_event(event_id)
    if not ev or not ev.get("photo_path"):
        return _err("not_found", "Fotoğraf bulunamadı", 404)
    base: Path = _vg()["config"].recordings_dir
    full = resolve_safe_path(base, ev["photo_path"])
    if full is None or not full.is_file():
        return _err("not_found", "Fotoğraf bulunamadı", 404)
    resp = send_file(full, mimetype="image/jpeg", conditional=True)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@present_bp.get("/api/present/events/<int:event_id>/video")
def guest_event_video(event_id: int):
    if _require_guest() is None:
        return _err("guest_unauthorized", "Misafir sunum oturumu geçersiz veya süresi doldu", 401)
    if not _pm().is_event_allowed_for_guest(event_id):
        return _err("not_found", "Bu kayıt sunum için paylaşılmamış", 404)
    clips = [
        c for c in _vg()["store"].get_clips(event_id)
        if c.get("video_path") and c.get("verified") and c.get("status") in PLAYABLE_STATUSES
    ]
    if not clips:
        return _err("not_found", "Oynatılabilir video bulunamadı", 404)
    base: Path = _vg()["config"].recordings_dir
    full = resolve_safe_path(base, clips[0]["video_path"])
    if full is None or not full.is_file():
        return _err("not_found", "Video dosyası bulunamadı", 404)
    resp = send_file(full, mimetype="video/mp4", conditional=True)
    resp.headers["Cache-Control"] = "no-store"
    return resp
