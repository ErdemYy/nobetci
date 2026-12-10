"""Flask rotalari. Yanit bicimi: {"ok": true, "data": ...} | {"ok": false, "error": {...}}"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from pathlib import Path

from flask import (Blueprint, Response, current_app, jsonify, render_template, request, send_file,
                   send_from_directory)
from werkzeug.exceptions import HTTPException

from ..database.events import MANUAL_3MP, PLAYABLE_STATUSES
from ..pipeline import HdCaptureError
from ..recording.photo_recorder import resolve_safe_path
from ..sensors import AlarmError
from ..telegram import TelegramError

bp = Blueprint("web", __name__)


def ok(data: Any, status: int = 200):
    return jsonify({"ok": True, "data": data}), status


def err(code: str, message: str, status: int):
    return jsonify({"ok": False, "error": {"code": code, "message": message}}), status


def _vg() -> Dict[str, Any]:
    return current_app.extensions["visionguard"]


def _public_event(ev: Dict[str, Any]) -> Dict[str, Any]:
    """Dosya sistemi yollari asla disari verilmez; yalnizca ID tabanli URL'ler."""
    playable = int(ev.get("playable_clip_count") or 0)
    return {
        "id": ev["id"],
        "detected_at": ev["detected_at"],  # Phase 1A uyumu; = start_time (UTC)
        "start_time": ev["detected_at"],
        "end_time": ev.get("end_time"),
        "duration_seconds": ev.get("duration_seconds"),
        "event_type": ev["event_type"],
        "person_count": ev["person_count"],  # olay boyunca maksimum
        "confidence": ev["confidence"],  # olay boyunca maksimum
        "camera_source": ev["camera_source"],
        "created_at": ev["created_at"],
        "updated_at": ev.get("updated_at"),
        "recording_status": ev.get("recording_status"),
        "video_size_bytes": ev.get("video_size_bytes") or 0,
        "clip_count": int(ev.get("clip_count") or 0),
        "playable_clip_count": playable,
        "has_video": playable > 0,
        "error": ev.get("error"),
        "photo_url": f"/api/events/{ev['id']}/photo" if ev.get("photo_path") else None,
        "photo_download_url": f"/api/events/{ev['id']}/photo/download" if ev.get("photo_path") else None,
        "raw_photo_url": f"/api/events/{ev['id']}/photo?variant=raw" if ev.get("raw_photo_path") else None,
        "raw_photo_download_url": f"/api/events/{ev['id']}/photo/download?variant=raw" if ev.get("raw_photo_path") else None,
        "photo_width": ev.get("photo_width"),
        "photo_height": ev.get("photo_height"),
        "photo_size_bytes": ev.get("photo_size_bytes") or 0,
        "is_manual_3mp": ev.get("event_type") == MANUAL_3MP,
    }


def _clip_playable(c: Dict[str, Any]) -> bool:
    return bool(c.get("video_path")) and bool(c.get("verified")) and c["status"] in PLAYABLE_STATUSES


def _public_clip(c: Dict[str, Any]) -> Dict[str, Any]:
    playable = _clip_playable(c)
    return {
        "id": c["id"], "event_id": c["event_id"], "clip_index": c["clip_index"],
        "status": c["status"], "start_time": c["start_time"], "end_time": c["end_time"],
        "duration_seconds": c["duration_seconds"], "file_size": c["file_size"], "fps": c["fps"],
        "width": c["width"], "height": c["height"], "codec": c["codec"],
        "browser_playable": bool(c["browser_playable"]), "playable": playable,
        "frames_written": c["frames_written"], "frames_duplicated": c["frames_duplicated"],
        "frames_dropped": c["frames_dropped"], "error": c["error"],
        "created_at": c["created_at"], "updated_at": c["updated_at"],
        "video_url": f"/api/clips/{c['id']}/video" if playable else None,
        "download_url": f"/api/clips/{c['id']}/download" if playable else None,
    }


def _today_bounds_utc(now: Optional[datetime] = None):
    local_now = (now or datetime.now(timezone.utc)).astimezone()
    start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


@bp.get("/")
def index():
    return render_template("app.html", v=_asset_version())


@bp.get("/offline")
def offline_page():
    return render_template("offline.html", v=_asset_version())


@bp.get("/manifest.webmanifest")
def manifest():
    resp = send_from_directory(current_app.static_folder, "pwa/manifest.webmanifest",
                               mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.get("/sw.js")
def service_worker():
    # Kapsam kokten olmali -> /static altinda degil, buradan servis edilir.
    resp = send_from_directory(current_app.static_folder, "pwa/sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.get("/favicon.ico")
def favicon():
    return send_from_directory(current_app.static_folder, "pwa/favicon-32.png", mimetype="image/png")


def _asset_version() -> str:
    """Statik dosyalarin degisim parmak izi (onbellek kirmak icin ?v=)."""
    vg = _vg()
    if "asset_v" not in vg:
        import hashlib
        h = hashlib.sha1()
        root = Path(current_app.static_folder)
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix in (".js", ".css", ".webmanifest"):
                h.update(p.name.encode() + str(p.stat().st_mtime_ns).encode())
        vg["asset_v"] = h.hexdigest()[:10]
    return vg["asset_v"]


@bp.get("/api/health")
def health():
    return ok({"status": "ok"})


@bp.get("/api/status")
def status():
    vg = _vg()
    data = vg["pipeline"].status()
    store = vg["store"]
    start, end = _today_bounds_utc()
    data["events"] = {"total": store.count_total(), "today": store.count_between(start, end),
                      "last_at": store.last_event_time()}
    pir = vg.get("pir")
    if pir is not None:
        data["pir"] = pir.status(
            today_count=store.count_pir_between(start, end),
            total_count=store.count_pir_total(),
            last_db_motion_at=store.last_pir_event_time(),
        )
    alarm = vg.get("alarm")
    if alarm is not None:
        data["alarm"] = alarm.status()
    cam_ok = data["camera"]["connected"]
    det_ok = data["detection"]["state"] == "ready"
    warnings = []
    st = data.get("storage") or {}
    if st and not st.get("can_record", True):
        warnings.append(st["blocked_reason"])
    rec = data.get("recording") or {}
    if rec.get("blocked_reason"):
        warnings.append(rec["blocked_reason"])
    data["system"] = {"state": "ok" if cam_ok and det_ok and not warnings else "degraded",
                      "warnings": warnings}
    return ok(data)


@bp.get("/api/events")
def list_events():
    try:
        limit = int(request.args.get("limit", 50))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        return err("invalid_parameter", "limit ve offset tamsayi olmali", 400)
    if not (1 <= limit <= 200) or offset < 0:
        return err("invalid_parameter", "limit 1-200, offset >= 0 olmali", 400)
    store = _vg()["store"]
    flt = _event_filters()
    if isinstance(flt, tuple):
        return flt
    events = [_public_event(e) for e in store.list_events(limit, offset, **flt)]
    total = store.count_events(**{k: v for k, v in flt.items() if k != "oldest_first"})
    return ok({"events": events, "total": total, "limit": limit, "offset": offset})


_VALID_STATUS = {"RECORDING", "FINALIZING", "COMPLETED", "FAILED", "INTERRUPTED", "PHOTO_ONLY"}


def _parse_dt(raw: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None  # saat dilimsiz deger kabul edilmez


def _event_filters():
    """Sorgu parametrelerini dogrular. Hata: (response, status) tuple'i; basari: kwargs sozlugu."""
    a = request.args
    if a.get("order", "desc") not in ("asc", "desc"):
        return err("invalid_parameter", "order asc veya desc olmali", 400)
    out: Dict[str, Any] = {"only_video": a.get("has_video") in ("1", "true"),
                           "only_photo": a.get("has_photo") in ("1", "true"),
                           "only_playable": a.get("playable") in ("1", "true"),
                           "oldest_first": a.get("order", "desc") == "asc"}
    for key, name in (("from", "since"), ("to", "until")):
        if a.get(key):
            dt = _parse_dt(a[key])
            if dt is None:
                return err("invalid_parameter", f"{key} saat dilimli ISO-8601 olmali (ornek 2026-11-18T00:00:00Z)", 400)
            out[name] = dt
    if a.get("status"):
        sts = [s.strip().upper() for s in a["status"].split(",") if s.strip()]
        if not sts or any(s not in _VALID_STATUS for s in sts):
            return err("invalid_parameter", "status gecersiz", 400)
        out["statuses"] = sts
    return out


@bp.get("/api/timeline")
def timeline():
    try:
        hours = int(request.args.get("hours", 24))
        bucket = int(request.args.get("bucket", 1))
    except ValueError:
        return err("invalid_parameter", "hours ve bucket tamsayi olmali", 400)
    if not (1 <= hours <= 720) or not (1 <= bucket <= 24) or hours % bucket:
        return err("invalid_parameter", "hours 1-720, bucket 1-24 olmali ve hours bucket'a bolunmeli", 400)
    now = datetime.now(timezone.utc)
    return ok({"hours": hours, "bucket_hours": bucket, "now": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
               "buckets": _vg()["store"].timeline(now, hours, bucket)})


@bp.get("/api/system")
def system_info():
    import platform
    import sys

    import cv2

    from .. import __version__
    vg = _vg()
    cfg = vg["config"]
    st = vg["pipeline"].status()
    torch = sys.modules.get("torch")
    return ok({
        "version": __version__,
        "started_at": st["started_at"],
        "python": platform.python_version(),
        "platform": platform.system() + " " + platform.release(),
        "opencv": cv2.__version__,
        "torch": getattr(torch, "__version__", None),
        "device": st["detection"]["device"],
        "network": {"host": cfg.host, "port": cfg.port, "lan_mode": cfg.lan_mode, "tls": cfg.tls_enabled,
                    "secure_request": request.is_secure, "auth_required": cfg.auth_required,
                    "session_idle_minutes": cfg.session_idle_minutes, "behind_proxy": cfg.behind_proxy,
                    "max_streams": cfg.max_streams, "threads": cfg.threads, "stream_jpeg_quality": cfg.stream_jpeg_quality},
        "codec": (st.get("recording") or {}).get("codec"),
    })


@bp.get("/api/config")
def config_info():
    """Salt okunur: ayarlar .env ile degistirilir. Dosya yollari/gizli bilgi icermez."""
    c = _vg()["config"]
    return ok({
        "editable": False,
        "detection": {"model": c.model_path.name, "confidence_threshold": c.conf_threshold, "imgsz": c.imgsz,
                      "process_fps": c.process_fps, "device": c.device, "photo_cooldown_seconds": c.photo_cooldown},
        "camera": {"source": c.camera_source, "index": c.camera_index, "width": c.frame_width, "height": c.frame_height,
                   "reconnect_interval_seconds": c.reconnect_interval, "color_correction": c.color_correction,
                   "esp32_disable_lenc": c.esp32_disable_lenc},
        "recording": {"enabled": c.video_enabled, "pre_event_seconds": c.pre_event_seconds,
                      "post_event_seconds": c.post_event_seconds, "merge_window_seconds": c.merge_window_seconds,
                      "max_event_seconds": c.max_event_seconds, "video_fps": c.video_fps,
                      "min_event_confidence": c.min_event_confidence, "buffer_max_mb": c.buffer_max_mb},
        "storage": {"max_storage_gb": c.max_storage_gb, "min_free_gb": c.min_free_gb, "auto_delete": False},
        "sensors": {
            "pir_enabled": c.pir_enabled,
            "pir_gpio": c.pir_gpio,
            "pir_warmup_seconds": c.pir_warmup_seconds,
            "pir_debounce_ms": c.pir_debounce_ms,
            "pir_cooldown_seconds": c.pir_cooldown_seconds,
            "esp32_telemetry_port": c.esp32_telemetry_port,
            "esp32_telemetry_poll_seconds": c.esp32_telemetry_poll_seconds,
            "buzzer_hardware_enabled": c.buzzer_hardware_enabled,
            "buzzer_gpio": c.buzzer_gpio,
            "buzzer_duration_seconds": c.buzzer_duration_seconds,
            "buzzer_max_duration_seconds": c.buzzer_max_duration_seconds,
            "buzzer_cooldown_seconds": c.buzzer_cooldown_seconds,
        },
    })


@bp.get("/api/events/<int:event_id>")
def get_event(event_id: int):
    ev = _vg()["store"].get_event(event_id)
    if ev is None:
        return err("not_found", f"Olay {event_id} bulunamadı", 404)
    data = _public_event(ev)
    data["clips"] = [_public_clip(c) for c in _vg()["store"].get_clips(event_id)]
    return ok(data)


def _paging():
    try:
        limit = int(request.args.get("limit", 50))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        return None
    return (limit, offset) if 1 <= limit <= 200 and offset >= 0 else None


@bp.get("/api/videos")
def list_videos():
    page = _paging()
    if page is None:
        return err("invalid_parameter", "limit 1-200, offset >= 0 tamsayi olmali", 400)
    store = _vg()["store"]
    clips = [_public_clip(c) for c in store.list_clips(*page)]
    return ok({"clips": clips, "total": store.count_clips(), "limit": page[0], "offset": page[1]})


def _clip_file(clip_id: int):
    """DB'deki dogrulanmis klip -> guvenli dosya yolu. Kullanicidan yol alinmaz."""
    clip = _vg()["store"].get_clip(clip_id)
    if clip is None:
        return None, err("not_found", f"Klip {clip_id} bulunamadı", 404)
    if not _clip_playable(clip):
        if clip["status"] in ("RECORDING", "FINALIZING"):
            return None, err("not_ready", "Klip henüz tamamlanmadı", 409)
        return None, err("not_found", "Bu klip için oynatılabilir video dosyası yok", 404)
    path = resolve_safe_path(_vg()["config"].recordings_dir, clip["video_path"])
    if path is None or path.parent.name != "videos" or path.suffix.lower() not in (".mp4", ".avi"):
        return None, err("not_found", "Video dosyası bulunamadı", 404)
    return path, None


def _send_video(clip_id: int, attachment: bool):
    path, error = _clip_file(clip_id)
    if error:
        return error
    mime = "video/mp4" if path.suffix.lower() == ".mp4" else "video/x-msvideo"
    # conditional=True: HTTP Range (206) destegi; dosya akis olarak gonderilir, RAM'e yuklenmez.
    resp = send_file(path, mimetype=mime, conditional=True, as_attachment=attachment,
                     download_name=path.name)
    resp.headers["Cache-Control"] = "private, no-store"  # ozel video: onbellege yazilmaz
    resp.headers["Accept-Ranges"] = "bytes"
    return resp


@bp.get("/api/clips/<int:clip_id>")
def get_clip(clip_id: int):
    clip = _vg()["store"].get_clip(clip_id)
    if clip is None:
        return err("not_found", f"Klip {clip_id} bulunamadı", 404)
    return ok(_public_clip(clip))


@bp.get("/api/clips/<int:clip_id>/video")
def clip_video(clip_id: int):
    return _send_video(clip_id, attachment=False)


@bp.get("/api/clips/<int:clip_id>/download")
def clip_download(clip_id: int):
    return _send_video(clip_id, attachment=True)


@bp.get("/api/events/<int:event_id>/video")
def event_video(event_id: int):
    store = _vg()["store"]
    if store.get_event(event_id) is None:
        return err("not_found", f"Olay {event_id} bulunamadı", 404)
    for c in store.get_clips(event_id):
        if _clip_playable(c):
            return _send_video(c["id"], attachment=False)
    return err("not_found", "Bu olay için oynatılabilir video yok", 404)


@bp.get("/api/storage")
def storage_info():
    vg = _vg()
    data = vg["storage"].snapshot()
    data["events_by_status"] = vg["store"].count_by_status()
    data["clips_total"] = vg["store"].count_clips()
    return ok(data)


@bp.get("/api/recording")
def recording_info():
    rec = _vg()["recording"]
    return ok(rec.status() if rec is not None else {"enabled": False})


def _send_photo(rel: str, *, attachment: bool = False):
    path = resolve_safe_path(_vg()["config"].recordings_dir, rel)
    if path is None:
        return err("not_found", "Fotoğraf bulunamadı", 404)
    resp = send_file(path, mimetype="image/jpeg", conditional=True, as_attachment=attachment,
                     download_name=path.name)
    resp.headers["Cache-Control"] = "private, no-store"  # ozel goruntu: tarayici/SW onbellegine yazilmaz
    return resp


def _event_photo_rel(ev: Dict[str, Any], variant: str):
    if variant not in ("", "raw"):
        return None, err("invalid_parameter", "variant yalnizca 'raw' olabilir", 400)
    rel = ev.get("raw_photo_path") if variant == "raw" else ev.get("photo_path")
    if not rel:
        return None, err("not_found", "Fotoğraf bulunamadı", 404)
    return rel, None


@bp.get("/api/events/<int:event_id>/photo")
def event_photo(event_id: int):
    ev = _vg()["store"].get_event(event_id)
    if ev is None:
        return err("not_found", f"Olay {event_id} bulunamadı", 404)
    rel, error = _event_photo_rel(ev, request.args.get("variant", "").strip().lower())
    if error:
        return error
    return _send_photo(rel, attachment=False)


@bp.get("/api/events/<int:event_id>/photo/download")
def event_photo_download(event_id: int):
    ev = _vg()["store"].get_event(event_id)
    if ev is None:
        return err("not_found", f"Olay {event_id} bulunamadı", 404)
    rel, error = _event_photo_rel(ev, request.args.get("variant", "").strip().lower())
    if error:
        return error
    return _send_photo(rel, attachment=True)


@bp.post("/api/camera/capture-hd")
def capture_hd():
    """Koordineli 3 MP (2048x1536) manuel fotograf cekimi (oturum + CSRF zorunlu)."""
    pipeline = _vg()["pipeline"]
    try:
        ev = pipeline.capture_hd_photo()
    except HdCaptureError as exc:
        return err(exc.code, exc.message, exc.status_code)
    return ok(_public_event(ev), 201)


# ---- Phase 3D+Webcam: Kamera baglanti durumu, kaynak secimi, otomatik kesif ve manuel IP ----
def _camera_connection_payload(vg: Dict[str, Any]) -> Dict[str, Any]:
    disc = vg["camera_discovery"]
    pst = vg["pipeline"].status()
    data = disc.status_snapshot(pipeline_status=pst)
    get_src = vg.get("get_camera_source")
    if callable(get_src):
        data["source_type"] = get_src()
    cam = pst.get("camera") or {}
    cfg = vg["config"]
    tw, th = vg.get("webcam_target_resolution") or (1280, 720)
    data["available_sources"] = ["esp32", "webcam"]
    data["preview_fps"] = pst.get("preview_fps", 0.0)
    data["yolo_fps"] = pst.get("yolo_fps", 0.0)
    data["active_resolution"] = f"{cam.get('width', 0)}x{cam.get('height', 0)}" if cam.get("width") else None
    data["active_backend"] = cam.get("backend") or None
    data["webcam"] = {
        "index": cfg.camera_index,
        "requested_resolution": f"{tw}x{th}",
        "actual_resolution": data["active_resolution"] if data.get("source_type") == "webcam" else None,
        "backend": data["active_backend"] if data.get("source_type") == "webcam" else None,
    }
    return data


@bp.get("/api/camera/connection")
def camera_connection_status():
    vg = _vg()
    disc = vg.get("camera_discovery")
    if disc is None:
        return err("not_available", "Kamera bağlantı yöneticisi yüklü değil", 503)
    return ok(_camera_connection_payload(vg))


@bp.post("/api/camera/source")
def camera_switch_source():
    vg = _vg()
    switcher = vg.get("switch_camera_source")
    if switcher is None or vg.get("camera_discovery") is None:
        return err("not_available", "Kamera kaynak yöneticisi yüklü değil", 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    target = str(body.get("source") or "").strip().lower()
    if target not in ("esp32", "webcam"):
        return err("invalid_parameter", "source yalnızca 'esp32' veya 'webcam' olabilir", 400)
    try:
        switcher(target)
    except ValueError as exc:
        return err("invalid_parameter", str(exc), 400)
    return ok(_camera_connection_payload(vg))


@bp.post("/api/camera/discover")
def camera_discover():
    vg = _vg()
    disc = vg.get("camera_discovery")
    if disc is None:
        return err("not_available", "Kamera keşif yöneticisi yüklü değil", 503)
    res = disc.discover()
    data = disc.status_snapshot(pipeline_status=vg["pipeline"].status())
    data["discovery"] = res.to_public_dict()
    if not res.found:
        return ok(data, 200)
    return ok(data, 200)


@bp.post("/api/camera/manual-ip")
def camera_manual_ip():
    vg = _vg()
    disc = vg.get("camera_discovery")
    if disc is None:
        return err("not_available", "Kamera keşif yöneticisi yüklü değil", 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    raw_ip = body.get("ip")
    if not isinstance(raw_ip, str) or not raw_ip.strip():
        return err("invalid_parameter", "Yerel kamera IP adresi gerekli", 400)
    cam, reason = disc.set_manual_ip(raw_ip)
    if cam is None:
        return err("camera_verification_failed", reason or "Kamera doğrulanamadı", 422)
    data = disc.status_snapshot(pipeline_status=vg["pipeline"].status())
    data["verified"] = {
        "host": cam.host,
        "device_id": cam.device_id or None,
        "ssid": cam.ssid or None,
        "method": cam.discovery_method,
    }
    return ok(data, 200)


# ---- Phase 3A: PIR hareket telemetrisi ve Buzzer/Alarm kontrol uc noktalari ----
@bp.get("/api/pir/events")
def list_pir_events():
    page = _paging()
    if page is None:
        return err("invalid_parameter", "limit 1-200, offset >= 0 tamsayi olmali", 400)
    limit, offset = page
    vg = _vg()
    store = vg["store"]
    start, end = _today_bounds_utc()
    pir = vg.get("pir")
    events = store.list_pir_events(limit=limit, offset=offset)
    total = store.count_pir_total()
    today = store.count_pir_between(start, end)
    return ok({
        "events": events,
        "total": total,
        "today": today,
        "limit": limit,
        "offset": offset,
        "status": pir.status(today_count=today, total_count=total, last_db_motion_at=store.last_pir_event_time()) if pir else None,
        "note": "PIR olayları kızılötesi hareketi gösterir; tek başına insan algılandığı anlamına gelmez.",
    })


@bp.get("/api/alarm/status")
def alarm_status():
    alarm = _vg().get("alarm")
    if alarm is None:
        return err("not_available", "Alarm modülü yüklü değil", 503)
    return ok(alarm.status())


@bp.post("/api/alarm/config")
def alarm_config():
    alarm = _vg().get("alarm")
    if alarm is None:
        return err("not_available", "Alarm modülü yüklü değil", 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    allowed = {"armed", "pir_alarm_enabled", "yolo_alarm_enabled", "duration_seconds", "cooldown_seconds"}
    unknown = set(body.keys()) - allowed
    if unknown:
        return err("invalid_parameter", f"Desteklenmeyen alan: {', '.join(sorted(unknown))}", 400)
    kwargs: Dict[str, Any] = {}
    for bkey in ("armed", "pir_alarm_enabled", "yolo_alarm_enabled"):
        if bkey in body:
            if not isinstance(body[bkey], bool):
                return err("invalid_parameter", f"{bkey} boolean olmalı", 400)
            kwargs[bkey] = body[bkey]
    for fkey in ("duration_seconds", "cooldown_seconds"):
        if fkey in body:
            if isinstance(body[fkey], bool) or not isinstance(body[fkey], (int, float)):
                return err("invalid_parameter", f"{fkey} sayısal olmalı", 400)
            kwargs[fkey] = float(body[fkey])
    try:
        return ok(alarm.configure(**kwargs))
    except AlarmError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/alarm/trigger")
def alarm_trigger():
    alarm = _vg().get("alarm")
    if alarm is None:
        return err("not_available", "Alarm modülü yüklü değil", 503)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    dur = body.get("duration_seconds")
    if dur is not None and (isinstance(dur, bool) or not isinstance(dur, (int, float))):
        return err("invalid_parameter", "duration_seconds sayısal olmalı", 400)
    try:
        return ok(alarm.manual_start(duration_seconds=float(dur) if dur is not None else None))
    except AlarmError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/alarm/stop")
def alarm_stop():
    alarm = _vg().get("alarm")
    if alarm is None:
        return err("not_available", "Alarm modülü yüklü değil", 503)
    return ok(alarm.stop(reason="manual"))


# ---- Phase 3E: Resmi Telegram Bot API yonetici uc noktalari (yalniz yonetici + CSRF + yerel) ----
@bp.get("/api/telegram/status")
def telegram_status():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    return ok(tg.status())


@bp.post("/api/telegram/config")
def telegram_config():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    allowed = {
        "bot_enabled",
        "notifications_enabled",
        "pir_notify",
        "yolo_notify",
        "pir_photo",
        "yolo_photo",
        "cooldown_seconds",
    }
    unknown = set(body.keys()) - allowed
    if unknown:
        return err("invalid_parameter", f"Desteklenmeyen alan: {', '.join(sorted(unknown))}", 400)
    kwargs: Dict[str, Any] = {}
    for bkey in ("bot_enabled", "notifications_enabled", "pir_notify", "yolo_notify", "pir_photo", "yolo_photo"):
        if bkey in body:
            if not isinstance(body[bkey], bool):
                return err("invalid_parameter", f"{bkey} boolean olmalı", 400)
            kwargs[bkey] = body[bkey]
    if "cooldown_seconds" in body:
        val = body["cooldown_seconds"]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return err("invalid_parameter", "cooldown_seconds sayısal olmalı", 400)
        kwargs["cooldown_seconds"] = float(val)
    try:
        return ok(tg.configure(**kwargs))
    except TelegramError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/telegram/test")
def telegram_test():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    kind = str(body.get("kind") or "test").strip().lower()
    if kind not in ("test", "synthetic_pir"):
        return err("invalid_parameter", "kind yalnizca 'test' veya 'synthetic_pir' olabilir", 400)
    try:
        return ok(tg.send_test_notification(kind=kind))
    except TelegramError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/telegram/token")
def telegram_token():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return err("invalid_payload", "Geçerli JSON gövdesi gerekli", 400)
    if body.get("clear") is True:
        return ok(tg.clear_bot_token())
    tok = body.get("token")
    if not isinstance(tok, str) or not tok.strip():
        return err("invalid_parameter", "Geçerli bir BotFather HTTP API token gerekli", 400)
    try:
        return ok(tg.save_bot_token(tok, auto_enable=True, sync_profile=True))
    except TelegramError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/telegram/profile/sync")
def telegram_profile_sync():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    body = request.get_json(silent=True) or {}
    include_photo = bool(body.get("include_photo", True)) if isinstance(body, dict) else True
    try:
        sync_result = tg.sync_bot_profile(include_photo=include_photo)
        st = tg.status()
        st["profile_sync_result"] = sync_result
        return ok(st)
    except TelegramError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/telegram/pairing/start")
def telegram_pairing_start():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    try:
        return ok(tg.start_pairing())
    except TelegramError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/telegram/pairing/approve")
def telegram_pairing_approve():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or "user_id" not in body:
        return err("invalid_parameter", "Onaylanacak sayısal user_id gerekli", 400)
    try:
        uid = int(body["user_id"])
        cid = int(body["chat_id"]) if body.get("chat_id") is not None else None
    except (TypeError, ValueError):
        return err("invalid_parameter", "user_id ve chat_id sayısal olmalıdır", 400)
    try:
        return ok(tg.approve_pairing(uid, cid))
    except TelegramError as exc:
        return err(exc.code, exc.message, exc.status_code)


@bp.post("/api/telegram/pairing/reject")
def telegram_pairing_reject():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    return ok(tg.reject_pairing())


@bp.post("/api/telegram/pairing/revoke")
def telegram_pairing_revoke():
    tg = _vg().get("telegram")
    if tg is None:
        return err("not_available", "Telegram modülü yüklü değil", 503)
    body = request.get_json(silent=True) or {}
    uid = None
    if isinstance(body, dict) and body.get("user_id") is not None:
        try:
            uid = int(body["user_id"])
        except (TypeError, ValueError):
            return err("invalid_parameter", "user_id sayısal olmalıdır", 400)
    return ok(tg.revoke_pairing(uid))


@bp.get("/api/photos/<path:rel>")
def photo_by_path(rel: str):
    if not rel.lower().endswith(".jpg"):
        return err("not_found", "Fotoğraf bulunamadı", 404)
    return _send_photo(rel)


class _SlotIter:
    """Akis yineleyicisi: kapatildiginda (baslamamis olsa bile) akis yuvasini TAM BIR kez geri verir."""

    def __init__(self, it, slots):
        self._it, self._slots, self._done = it, slots, False

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self._it)
        except BaseException:
            self.close()
            raise

    def __del__(self):  # sunucu (ör. Werkzeug) kopan istemcide close() cagirmazsa: iterator cop olunca iade
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        if not self._done:
            self._done = True
            try:
                getattr(self._it, "close", lambda: None)()
            finally:
                self._slots.release()


@bp.get("/api/stream")
def stream():
    vg = _vg()
    pipeline, slots = vg["pipeline"], vg["stream_slots"]
    # Her canli akis bir sunucu parcacigi tutar: sinir asilirsa API'ye parcacik kalsin diye reddet.
    if not slots.acquire(blocking=False):
        return err("too_many_streams", "Çok fazla açık canlı akış var; diğer sekmeleri/cihazları kapatın", 429)

    def frames():
        seq = -1
        while not pipeline.stopping:
            # En yeni kareyi bekler: yavas istemcide kare BIRIKMEZ, ara kareler atlanir.
            seq, jpeg = pipeline.wait_for_frame(seq, timeout=2.0)
            if jpeg:
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")

    gen = lambda: _SlotIter(frames(), slots)  # noqa: E731

    resp = Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Accel-Buffering"] = "no"  # arada tamponlayan vekil olursa akisi geciktirmesin
    return resp


@bp.errorhandler(HTTPException)
def http_error(exc: HTTPException):
    return err(exc.name.lower().replace(" ", "_"), exc.description or exc.name, exc.code or 500)


@bp.app_errorhandler(HTTPException)
def app_http_error(exc: HTTPException):
    return http_error(exc)


@bp.app_errorhandler(Exception)
def unhandled(exc: Exception):
    current_app.logger.exception("Beklenmeyen hata")
    return err("internal_error", "Sunucu hatası", 500)


@bp.after_app_request
def security_headers(resp: Response):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; media-src 'self'; style-src 'self'; "
        "script-src 'self'; font-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if current_app.config.get("SESSION_COOKIE_SECURE"):
        resp.headers.setdefault("Strict-Transport-Security", "max-age=15552000")
    path = request.path
    if "Cache-Control" not in resp.headers:
        if path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"  # ETag ile dogrula (guncel kalsin)
        else:
            resp.headers["Cache-Control"] = "no-store"  # sayfalar + API: ozel veri onbellege girmez
    return resp
