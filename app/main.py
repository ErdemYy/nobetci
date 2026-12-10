"""Uygulama fabrikasi ve baslatma."""
from __future__ import annotations

import atexit
import logging
import os
import signal
import threading
from datetime import timedelta
from typing import Callable, Optional

from flask import Flask

from .auth import ABSOLUTE_SESSION_SECONDS, AuthManager, init_auth
from .camera.base import CameraSource
from .camera.discovery import CameraDiscoveryManager, CameraEndpointRef
from .camera.webcam import WebcamSource
from .config import Config
from .database.events import EventStore
from .detection.person_detector import PersonDetector
from .pipeline import VideoPipeline
from .presentation import PresentationManager
from .recording.event_recorder import EventRecorder
from .recording.photo_recorder import PhotoRecorder
from .recording.storage import GB, StorageMonitor
from .sensors import AlarmController, PirTelemetryService
from .telegram import TelegramBotService
from .web.presentation_routes import present_bp
from .web.routes import bp

log = logging.getLogger(__name__)


def create_app(config: Config, *, camera_factory: Optional[Callable[[], CameraSource]] = None,
               detector=None, start_pipeline: bool = True,
               hd_capture_fn: Optional[Callable[[], bytes]] = None,
               telemetry_poll_fn: Optional[Callable[[], dict]] = None,
               buzzer_start_fn: Optional[Callable[[int, str], dict]] = None,
               buzzer_stop_fn: Optional[Callable[[], dict]] = None,
               telegram_client_factory: Optional[Callable[[str], object]] = None) -> Flask:
    app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
    app.config["JSON_AS_ASCII"] = False
    store = EventStore(config.db_path)
    auth = AuthManager(config.db_path, config.data_dir, idle_minutes=config.session_idle_minutes,
                       max_failures=config.login_max_failures,
                       lockout_minutes=config.login_lockout_minutes)
    admin_row = auth.get_admin()
    if admin_row and admin_row["must_change"] and (config.lan_mode or config.tls_enabled or config.behind_proxy or config.host not in ("127.0.0.1", "localhost", "::1")):
        from .config import ConfigError
        raise ConfigError("Varsayılan geliştirme parolası hâlâ değiştirilmedi. LAN/HTTPS/uzaktan erişim açılmadan önce "
                          "yerel arayüzden güçlü bir parola belirleyin (veya manage.py set-password).")
    app.config.update(
        SECRET_KEY=auth.secret_key(),
        SESSION_COOKIE_NAME="vg_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=config.secure_cookies,  # TLS ya da HTTPS vekil: cookie yalnizca HTTPS ile gider
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=ABSOLUTE_SESSION_SECONDS),
        TRUSTED_HOSTS=list(config.trusted_hosts),  # Host basligi sahteciligi / DNS rebinding korumasi
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    config.recordings_dir.mkdir(parents=True, exist_ok=True)
    use_real_esp32 = (camera_factory is None and config.camera_source == "esp32")

    # Phase 3D: Calisma zamaninda degisebilen dogrulanmis kamera IP tutucusu (.env bozulmaz)
    camera_endpoint = CameraEndpointRef(
        config.esp32_url or "",
        telemetry_port=config.esp32_telemetry_port,
        state_path=(config.data_dir / "camera_state.json") if config.camera_source == "esp32" else None,
    )

    # Phase 3A: Alarm/Buzzer yazilim denetleyicisi (varsayilan KAPALI, donanim kilidi config'den)
    if buzzer_start_fn is None and use_real_esp32 and config.buzzer_hardware_enabled:
        from .camera.esp32 import send_esp32_buzzer_command
        buzzer_start_fn = lambda ms, src: send_esp32_buzzer_command(  # noqa: E731
            camera_endpoint.url, config.esp32_token, action="start", duration_ms=ms, source=src,
            telemetry_port=camera_endpoint.telemetry_port,
        )
    if buzzer_stop_fn is None and use_real_esp32 and config.buzzer_hardware_enabled:
        from .camera.esp32 import send_esp32_buzzer_command
        buzzer_stop_fn = lambda: send_esp32_buzzer_command(  # noqa: E731
            camera_endpoint.url, config.esp32_token, action="stop",
            telemetry_port=camera_endpoint.telemetry_port,
        )
    alarm = AlarmController(
        hardware_enabled=config.buzzer_hardware_enabled,
        gpio=config.buzzer_gpio,
        duration_seconds=config.buzzer_duration_seconds,
        max_duration_seconds=config.buzzer_max_duration_seconds,
        cooldown_seconds=config.buzzer_cooldown_seconds,
        transport_start=buzzer_start_fn,
        transport_stop=buzzer_stop_fn,
    )

    pipeline_ref: dict = {"pipeline": None}

    if telemetry_poll_fn is None and use_real_esp32 and config.pir_enabled:
        from .camera.esp32 import fetch_esp32_telemetry

        def _poll_esp32_telemetry() -> dict:
            data = fetch_esp32_telemetry(
                camera_endpoint.url, config.esp32_token, telemetry_port=camera_endpoint.telemetry_port,
            )
            camera_endpoint.update_from_telemetry(data)
            return data

        telemetry_poll_fn = _poll_esp32_telemetry

    pir_source = (
        camera_endpoint.source_name
        if config.camera_source == "esp32" and camera_endpoint.host
        else config.camera_source
    )
    telegram_ref: dict = {"service": None}

    def _on_pir_motion_start(pir_eid: int, meta: dict) -> None:
        alarm_triggered = bool(alarm.on_pir_motion(pir_eid))
        tg = telegram_ref["service"]
        if tg is not None:
            try:
                tg.notify_pir_event(
                    pir_event_id=int(pir_eid),
                    camera_name=str(meta.get("source") or "Ana Kamera"),
                    detected_at_iso=meta.get("started_at"),
                    pir_state=str(meta.get("state") or "motion"),
                    alarm_active=alarm_triggered,
                    is_test=bool(meta.get("is_test", False)),
                )
            except Exception:  # noqa: BLE001
                log.exception("Telegram PIR bildirim hatasi")

    def _on_yolo_event_created(ev_info: dict) -> None:
        tg = telegram_ref["service"]
        if tg is not None:
            try:
                tg.notify_yolo_event(
                    event_id=int(ev_info["event_id"]),
                    person_count=int(ev_info.get("person_count") or 0),
                    confidence=float(ev_info.get("confidence") or 0.0),
                    camera_name=str(ev_info.get("camera_name") or camera_endpoint.source_name),
                    detected_at_iso=ev_info.get("detected_at"),
                    photo_rel_path=ev_info.get("photo_rel_path"),
                    photo_bytes=ev_info.get("photo_bytes"),
                )
            except Exception:  # noqa: BLE001
                log.exception("Telegram YOLO bildirim hatasi")

    pir_service = PirTelemetryService(
        store=store,
        enabled=config.pir_enabled and (config.camera_source == "esp32" or telemetry_poll_fn is not None),
        gpio=config.pir_gpio,
        source_name=pir_source,
        poll_fn=telemetry_poll_fn,
        poll_interval=config.esp32_telemetry_poll_seconds,
        min_dedup_seconds=min(2.0, config.pir_cooldown_seconds),
        person_present_fn=lambda: bool(
            pipeline_ref["pipeline"] is not None and pipeline_ref["pipeline"].status().get("person_count", 0) > 0
        ),
        on_motion_start=_on_pir_motion_start,
        on_buzzer_telemetry=alarm.update_device_telemetry,
    )

    # Phase 3D+Webcam: Calisma zamaninda secilebilen kamera kaynagi (esp32 | webcam)
    source_file = config.data_dir / "camera_source.json"
    initial_source = config.camera_source
    if camera_factory is None and source_file.is_file():
        try:
            import json as _json
            saved_src = str((_json.loads(source_file.read_text(encoding="utf-8")) or {}).get("source") or "").strip().lower()
            if saved_src in ("esp32", "webcam"):
                initial_source = saved_src
        except Exception:  # noqa: BLE001
            pass
    active_source_lock = threading.Lock()
    active_source = {"type": initial_source}

    def get_camera_source() -> str:
        with active_source_lock:
            return active_source["type"]

    webcam_w = max(1280, int(config.frame_width))
    webcam_h = max(720, int(config.frame_height))

    if camera_factory is not None:
        factory = camera_factory
    else:
        from .camera.base import CameraError
        from .camera.esp32 import ESP32CameraSource, capture_hd_jpeg

        def _dynamic_camera_factory():
            src = get_camera_source()
            if src == "webcam":
                return WebcamSource(config.camera_index, webcam_w, webcam_h)
            if not camera_endpoint.url:
                raise CameraError("ESP32-CAM adresi yapılandırılmamış; Kamera ve Bağlantı panelinden keşif yapın.")
            return ESP32CameraSource(
                camera_endpoint.url, config.esp32_token,
                color_correction=config.color_correction,
                disable_lenc=config.esp32_disable_lenc,
                on_telemetry=pir_service.ingest_stream_headers,
                on_disconnect=pir_service.mark_stream_disconnected,
            )

        factory = _dynamic_camera_factory
        if hd_capture_fn is None:
            def _dynamic_hd_capture() -> bytes:
                src = get_camera_source()
                if src == "webcam":
                    import cv2
                    wb = WebcamSource(config.camera_index, webcam_w, webcam_h)
                    wb.open()
                    try:
                        ok_f, fr = wb.read()
                        if not ok_f or fr is None:
                            raise CameraError("Yerel kameradan fotoğraf karesi alınamadı")
                        ok_j, buf = cv2.imencode(".jpg", fr, [cv2.IMWRITE_JPEG_QUALITY, 92])
                        if not ok_j:
                            raise CameraError("Yerel kamera fotoğrafı kodlanamadı")
                        return buf.tobytes()
                    finally:
                        wb.release()
                if not camera_endpoint.url:
                    raise CameraError("ESP32-CAM bağlı değil")
                return capture_hd_jpeg(camera_endpoint.url, config.esp32_token)

            hd_capture_fn = _dynamic_hd_capture
    det = detector or PersonDetector(config.model_path, config.conf_threshold, config.imgsz,
                                     config.device)
    photos = PhotoRecorder(config.recordings_dir)
    storage = StorageMonitor(config.recordings_dir, int(config.max_storage_gb * GB),
                             int(config.min_free_gb * GB))
    recording = EventRecorder(
        config, store, photos, storage, on_event_created=_on_yolo_event_created
    ) if config.video_enabled else None
    pipeline = VideoPipeline(config, factory, det, photos, store, storage=storage, recording=recording,
                             hd_capture_fn=hd_capture_fn,
                             on_person_detected=alarm.on_yolo_person,
                             on_event_recorded=_on_yolo_event_created,
                             pir_motion_fn=lambda: bool(pir_service.status().get("motion_active")))
    pipeline_ref["pipeline"] = pipeline

    def _on_camera_endpoint_changed(_cam) -> None:
        pir_service.source_name = camera_endpoint.source_name
        if get_camera_source() == "esp32":
            pipeline.request_camera_reconnect()

    camera_discovery = CameraDiscoveryManager(
        camera_endpoint,
        token=config.esp32_token,
        camera_source=initial_source,
        on_endpoint_changed=_on_camera_endpoint_changed,
    )

    def switch_camera_source(target: str) -> str:
        clean = (target or "").strip().lower()
        if clean not in ("esp32", "webcam"):
            raise ValueError("Kamera kaynağı yalnızca 'esp32' veya 'webcam' olabilir")
        with active_source_lock:
            changed = active_source["type"] != clean
            active_source["type"] = clean
        camera_discovery._camera_source = clean
        try:
            import json as _json
            source_file.parent.mkdir(parents=True, exist_ok=True)
            source_file.write_text(_json.dumps({"source": clean}), encoding="utf-8")
        except OSError:
            pass
        if changed:
            pipeline.request_camera_reconnect()
        return clean
    telegram = TelegramBotService(
        data_dir=config.data_dir,
        recordings_dir=config.recordings_dir,
        store=store,
        enabled=config.telegram_enabled,
        bot_token=config.telegram_bot_token,
        allowed_user_ids=config.telegram_allowed_user_ids,
        allowed_chat_ids=config.telegram_allowed_chat_ids,
        poll_interval=config.telegram_poll_interval,
        cooldown_seconds=config.telegram_cooldown_seconds,
        pir_notify=config.telegram_pir_notify,
        yolo_notify=config.telegram_yolo_notify,
        pir_photo=config.telegram_pir_photo,
        yolo_photo=config.telegram_yolo_photo,
        pipeline_fn=lambda: pipeline,
        pir_fn=lambda: pir_service,
        alarm_fn=lambda: alarm,
        camera_endpoint_fn=lambda: camera_endpoint,
        client_factory=telegram_client_factory,
    )
    telegram_ref["service"] = telegram
    default_tunnel = config.allowed_hosts[0] if config.allowed_hosts else ""
    presentation = PresentationManager(
        auth.secret_key(),
        loopback_only=(config.host in ("127.0.0.1", "localhost", "::1") and not config.lan_mode),
        default_tunnel_host=default_tunnel,
    )
    app.extensions["visionguard"] = {"config": config, "store": store, "pipeline": pipeline,
                                     "storage": storage, "recording": recording, "auth": auth,
                                     "pir": pir_service, "alarm": alarm, "presentation": presentation,
                                     "camera_endpoint": camera_endpoint,
                                     "camera_discovery": camera_discovery,
                                     "get_camera_source": get_camera_source,
                                     "switch_camera_source": switch_camera_source,
                                     "webcam_target_resolution": (webcam_w, webcam_h),
                                     "telegram": telegram}
    init_auth(app)
    app.register_blueprint(bp)
    app.register_blueprint(present_bp)
    app.extensions["visionguard"]["stream_slots"] = threading.BoundedSemaphore(config.max_streams)
    if config.behind_proxy:
        # Yalniz loopback'e baglandigimiz icin tek es yerel vekildir (Tailscale Serve). Proxy basliklarina
        # yalnizca bu kosulda (tek hop) guveniriz; baska yerden gelen istek zaten socket'e ulasamaz.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=0, x_prefix=0)
    if start_pipeline:
        pipeline.start()
        pir_service.start()
        telegram.start()
        atexit.register(telegram.stop)
        atexit.register(pir_service.stop)
        atexit.register(alarm.shutdown)
        atexit.register(pipeline.stop)
    return app


def serve(app: Flask, config: Config) -> None:
    """Waitress (Windows uyumlu uretim WSGI sunucusu). Dogrudan TLS (LAN modu) Waitress'te yoktur ->
    o durumda Flask/Werkzeug sunucusu kullanilir. Tek surec: kamera pipeline'i tek kez acilir."""
    if config.tls_enabled:
        app.run(host=config.host, port=config.port, debug=False, use_reloader=False, threaded=True,
                ssl_context=(str(config.tls_cert), str(config.tls_key)))
        return
    try:
        from waitress import serve as waitress_serve
    except ImportError:
        log.warning("waitress kurulu degil; Flask sunucusuna donuluyor (pip install waitress)")
        app.run(host=config.host, port=config.port, debug=False, use_reloader=False, threaded=True)
        return
    log.info("Waitress: %s:%d, %d is parcacigi, en fazla %d canli akis", config.host, config.port,
             config.threads, config.max_streams)
    waitress_serve(app, host=config.host, port=config.port, threads=config.threads,
                   connection_limit=100, channel_timeout=120, cleanup_interval=30, ident="VisionGuard",
                   expose_tracebacks=False, backlog=64)


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    config = Config.from_env(os.environ)
    app = create_app(config)
    pipeline = app.extensions["visionguard"]["pipeline"]
    scheme = "https" if config.tls_enabled else "http"
    if config.auth_required and not app.extensions["visionguard"]["auth"].admin_exists():
        log.warning("Yonetici hesabi yok! Giris yapabilmek icin once: python manage.py create-admin")
    if config.lan_mode:
        log.warning("LAN MODU ACIK: %s://%s:%d (TLS + kimlik dogrulama). Windows guvenlik duvari ayarini "
                    "SIZ yapmalisiniz; router port yonlendirmesi YAPMAYIN.", scheme, config.host, config.port)
    elif config.behind_proxy:
        log.info("VisionGuard %s://%s:%d (yalniz loopback) - HTTPS yerel vekilden (Tailscale Serve) gelir; "
                 "izinli adres(ler): %s", scheme, config.host, config.port, ", ".join(config.allowed_hosts))
    else:
        log.info("VisionGuard %s://%s:%d adresinde basliyor (yalnizca yerel erisim)", scheme,
                 config.host, config.port)

    def _graceful(signum, frame):  # SIGTERM / SIGBREAK -> normal kapanis yolu
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _graceful)
    try:
        serve(app, config)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("Kapatiliyor: kamera ve kaynaklar birakiliyor...")
        pipeline.stop()
