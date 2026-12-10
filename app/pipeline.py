"""Yakalama -> algilama -> kayit hatti.

Uc bagimsiz is parcacigi:
  * capture thread   : kamerayi tek basina okur, yeniden baglanmayi yonetir
  * process thread   : en yeni kareyi alir, YOLO calistirir, cizer, JPEG uretir
  * recorder executor: fotograf yazma + SQLite kaydi (algilamayi bloklamaz)
HTTP istemcileri kamerayi acmaz; hazir JPEG'i `wait_for_frame` ile paylasir.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from .camera.base import CameraError, CameraSource
from .config import Config
from .database.events import EventStore, MANUAL_3MP, PHOTO_ONLY
from .detection.person_detector import Detection, draw_detections
from .recording.event_recorder import EventRecorder
from .recording.photo_recorder import CooldownGate, PhotoRecorder
from .recording.storage import StorageMonitor

log = logging.getLogger(__name__)

MAX_READ_FAILURES = 15
STALE_FRAME_SECONDS = 2.0


def _placeholder_jpeg(text: str, size: Tuple[int, int] = (640, 480)) -> bytes:
    img = np.full((size[1], size[0], 3), (38, 28, 20), dtype=np.uint8)
    (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
    cv2.putText(img, text, (max(10, (size[0] - tw) // 2), size[1] // 2),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 200, 200), 2, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", img)
    return buf.tobytes() if ok else b""


class HdCaptureError(RuntimeError):
    """3 MP fotograf cekimi sirasinda kullaniciya guvenle gosterilebilecek hata."""

    def __init__(self, code: str, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class VideoPipeline:
    def __init__(self, config: Config, camera_factory: Callable[[], CameraSource],
                 detector, recorder: PhotoRecorder, store: EventStore,
                 clock: Callable[[], float] = time.monotonic,
                 storage: Optional[StorageMonitor] = None,
                 recording: Optional[EventRecorder] = None,
                 hd_capture_fn: Optional[Callable[[], bytes]] = None,
                 hd_settle_seconds: float = 0.25,
                 on_person_detected: Optional[Callable[[int, float], None]] = None,
                 on_event_recorded: Optional[Callable[[Dict[str, Any]], None]] = None,
                 pir_motion_fn: Optional[Callable[[], bool]] = None) -> None:
        self.config = config
        self._camera_factory = camera_factory
        self.detector = detector
        self.recorder = recorder
        self.store = store
        self._clock = clock
        self.gate = CooldownGate(config.photo_cooldown, clock)
        self.storage = storage
        self.recording = recording  # None -> Phase 1A davranisi (foto + cooldown)
        self._hd_capture_fn = hd_capture_fn
        self._hd_settle_seconds = max(0.0, float(hd_settle_seconds))
        self._on_person_detected = on_person_detected
        self._on_event_recorded = on_event_recorded
        self._pir_motion_fn = pir_motion_fn

        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._executor: Optional[ThreadPoolExecutor] = None

        self._hd_lock = threading.Lock()
        self._pause_req = threading.Event()
        self._capture_paused = threading.Event()
        self._reconnect_req = threading.Event()
        self._hd_in_progress = False

        self._lock = threading.Lock()
        self._latest: Optional[Tuple[np.ndarray, float]] = None  # (kare, monotonic zaman)
        self._camera_state = "stopped"  # stopped|connecting|connected|error
        self._camera_error: Optional[str] = None
        self._camera_name = "unknown"
        self._camera_backend = ""
        self._frame_width = 0
        self._frame_height = 0
        self._detector_state = "loading"  # loading|ready|error
        self._detector_error: Optional[str] = None
        self._person_count = 0
        self._max_conf = 0.0
        self._fps = 0.0
        self._preview_fps = 0.0
        self._yolo_fps = 0.0
        self._last_capture_ts: Optional[float] = None
        self._last_yolo_ts: Optional[float] = None
        self._last_detection_utc: Optional[datetime] = None
        self._last_save_error: Optional[str] = None
        self._started_at = datetime.now(timezone.utc)

        self._frame_cond = threading.Condition()
        self._jpeg: bytes = _placeholder_jpeg("Nobetci - baslatiliyor")
        self._jpeg_seq = 0

    # ---- yasam dongusu ----
    def start(self) -> None:
        if self._threads:
            return
        if self.recording is not None:
            self.recording.recover()
        self._stop.clear()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vg-recorder")
        for target, name in ((self._capture_loop, "vg-capture"), (self._process_loop, "vg-process")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        with self._frame_cond:
            self._frame_cond.notify_all()
        for t in self._threads:
            t.join(timeout)
        self._threads.clear()
        if self.recording is not None:
            self.recording.shutdown()  # aktif klibi guvenle kapat + dogrula
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = None
        with self._lock:
            self._camera_state = "stopped"
        log.info("Pipeline durduruldu")

    # ---- capture ----
    def _set_camera(self, state: str, error: Optional[str] = None, name: Optional[str] = None) -> None:
        with self._lock:
            self._camera_state = state
            self._camera_error = error
            if name:
                self._camera_name = name

    def request_camera_reconnect(self) -> None:
        """Aktif kamera adresi degistiginde yakalama ipligini sunucuyu yeniden baslatmadan yeni IP'ye baglar."""
        self._reconnect_req.set()

    def _wait_capture(self, seconds: float) -> None:
        """Stop, HD duraklatma veya yeni IP yeniden baglanma istegi geldiginde hemen uyanan bekleme."""
        end = time.monotonic() + seconds
        while not self._stop.is_set() and not self._pause_req.is_set() and not self._reconnect_req.is_set():
            rem = end - time.monotonic()
            if rem <= 0:
                break
            self._stop.wait(min(0.05, rem))

    def _capture_loop(self) -> None:
        source: Optional[CameraSource] = None
        failures = 0
        try:
            while not self._stop.is_set():
                if self._reconnect_req.is_set():
                    self._reconnect_req.clear()
                    if source is not None:
                        try:
                            source.release()
                        except Exception:  # noqa: BLE001
                            log.exception("Kamera yeniden baglanma sirasinda serbest birakma hatasi")
                        source = None
                    with self._lock:
                        self._latest = None
                        self._frame_width = 0
                        self._frame_height = 0
                        self._camera_backend = ""
                    if self.recording is not None:
                        self.recording.on_camera_lost("Kamera kaynağı değiştirildi")
                    failures = 0
                    self._set_camera("connecting", None)
                if self._pause_req.is_set():
                    if source is not None:
                        try:
                            source.release()
                        except Exception:  # noqa: BLE001
                            log.exception("HD duraklatma sirasinda kamera serbest birakma hatasi")
                        source = None
                    with self._lock:
                        self._latest = None
                    self._set_camera("capturing_hd", None)
                    self._capture_paused.set()
                    while self._pause_req.is_set() and not self._stop.is_set():
                        self._stop.wait(0.03)
                    self._capture_paused.clear()
                    failures = 0
                    continue
                if source is None:
                    self._set_camera("connecting")
                    try:
                        source = self._camera_factory()
                        source.open()
                        self._set_camera("connected", None, source.name)
                        if self.recording is not None:
                            self.recording.camera_name = source.name
                        failures = 0
                    except Exception as exc:  # noqa: BLE001
                        if self._pause_req.is_set():
                            if source is not None:
                                source.release()
                                source = None
                            continue
                        log.warning("Kamera baglanamadi: %s", exc)
                        self._set_camera("error", str(exc) if isinstance(exc, CameraError)
                                         else f"{type(exc).__name__}: {exc}")
                        if source is not None:
                            source.release()
                        source = None
                        with self._lock:
                            self._latest = None
                        self._wait_capture(self.config.reconnect_interval)
                        continue
                try:
                    ok, frame = source.read()
                except Exception as exc:  # noqa: BLE001
                    log.warning("Kamera okuma istisnasi: %s", exc)
                    ok, frame = False, None
                if self._pause_req.is_set():
                    continue
                if ok and frame is not None:
                    failures = 0
                    ts = self._clock()
                    with self._lock:
                        self._latest = (frame, ts)
                        self._frame_height, self._frame_width = int(frame.shape[0]), int(frame.shape[1])
                        self._camera_backend = str(getattr(source, "backend_name", "") or "")
                        if self._last_capture_ts is not None and ts > self._last_capture_ts:
                            c_fps = 1.0 / (ts - self._last_capture_ts)
                            self._preview_fps = c_fps if self._preview_fps == 0 else (0.85 * self._preview_fps + 0.15 * min(c_fps, 60.0))
                        self._last_capture_ts = ts
                    if self.recording is not None:
                        self.recording.on_frame(frame, ts)
                    continue
                failures += 1
                if failures >= MAX_READ_FAILURES:
                    log.error("Kamera baglantisi koptu; yeniden baglanilacak")
                    source.release()
                    source = None
                    self._set_camera("error", "Kamera bağlantısı koptu")
                    with self._lock:
                        self._latest = None
                    if self.recording is not None:
                        self.recording.on_camera_lost("Kamera bağlantısı koptu")
                    self._wait_capture(self.config.reconnect_interval)
                else:
                    self._wait_capture(0.05)
        finally:
            if source is not None:
                source.release()
            self._capture_paused.set()
            log.info("Kamera serbest birakildi")

    # ---- process ----
    def _load_detector(self) -> None:
        try:
            self.detector.load()
            self._detector_state = "ready"
        except Exception as exc:  # noqa: BLE001
            log.exception("YOLO modeli yuklenemedi")
            self._detector_state, self._detector_error = "error", f"{type(exc).__name__}: {exc}"
        if self.recording is not None:
            try:
                self.recording.warm_up()  # codec denemesi ilk olaydan ONCE yapilsin
            except Exception:  # noqa: BLE001
                log.exception("Codec denemesi basarisiz")

    def _publish(self, jpeg: bytes) -> None:
        with self._frame_cond:
            self._jpeg = jpeg
            self._jpeg_seq += 1
            self._frame_cond.notify_all()

    def _process_loop(self) -> None:
        self._load_detector()
        period = 1.0 / self.config.process_fps
        last_seq_time = None
        last_placeholder = 0.0
        while not self._stop.is_set():
            t0 = self._clock()
            with self._lock:
                latest = self._latest
                cam_state = self._camera_state
            fresh = latest is not None and (t0 - latest[1]) <= STALE_FRAME_SECONDS
            if not fresh or cam_state != "connected":
                self._person_count, self._max_conf, self._fps = 0, 0.0, 0.0
                if self.recording is not None and cam_state == "connected":
                    self.recording.on_detection(t0, 0, 0.0, None)  # kare akmiyor: post zamanlayicisi ilerlesin
                if t0 - last_placeholder >= 1.0:
                    msg = {
                        "connecting": "Kamera baglaniyor...",
                        "capturing_hd": "3 MP fotograf cekiliyor...",
                        "error": "Kamera bagli degil",
                    }.get(cam_state, "Kamera kullanilamiyor")
                    self._publish(_placeholder_jpeg(msg))
                    last_placeholder = t0
                self._stop.wait(0.2)
                continue

            frame = latest[0]
            detections: List[Detection] = []
            if self._detector_state == "ready":
                try:
                    t_y0 = self._clock()
                    detections = self.detector.detect(frame)
                    t_y1 = self._clock()
                    y_dt = t_y1 - t_y0
                    if y_dt > 0:
                        y_inst = 1.0 / y_dt
                        self._yolo_fps = y_inst if self._yolo_fps == 0 else (0.8 * self._yolo_fps + 0.2 * min(y_inst, 60.0))
                except Exception as exc:  # noqa: BLE001
                    log.exception("Algilama hatasi")
                    self._detector_state, self._detector_error = "error", f"{type(exc).__name__}: {exc}"
            annotated = draw_detections(frame, detections)
            ok, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, self.config.stream_jpeg_quality])
            if ok:
                self._publish(buf.tobytes())

            count = len(detections)
            self._person_count = count
            self._max_conf = max((d.confidence for d in detections), default=0.0)
            if count:
                self._last_detection_utc = datetime.now(timezone.utc)
                if self._on_person_detected is not None:
                    try:
                        self._on_person_detected(count, self._max_conf)
                    except Exception:  # noqa: BLE001
                        log.exception("Insan algilama geri cagrisi hatasi")
            if self.recording is not None:
                pir_active = False
                if self._pir_motion_fn is not None:
                    try:
                        pir_active = bool(self._pir_motion_fn())
                    except Exception:  # noqa: BLE001
                        pir_active = False
                self.recording.on_detection(t0, count, self._max_conf, annotated, pir_motion_active=pir_active)
            elif count:
                self._maybe_record(annotated, count, self._max_conf)

            elapsed = self._clock() - t0
            inst = 1.0 / elapsed if elapsed > 0 else self.config.process_fps
            self._fps = inst if self._fps == 0 else 0.8 * self._fps + 0.2 * min(
                inst, self.config.process_fps)
            sleep = period - elapsed
            if sleep > 0:
                self._stop.wait(sleep)

    def _maybe_record(self, frame: np.ndarray, count: int, conf: float) -> None:
        if self._executor is None or not self.gate.try_acquire():
            return
        when = datetime.now(timezone.utc)
        camera = self._camera_name
        try:
            self._executor.submit(self._record, frame, when, count, conf, camera)
        except RuntimeError:  # executor kapanmis
            self.gate.rollback()

    def _record(self, frame: np.ndarray, when_utc: datetime, count: int, conf: float,
                camera: str) -> None:
        try:
            rel = self.recorder.save(frame, when_utc.astimezone())
            if rel is None:
                raise OSError("fotograf yazilamadi")
            eid = self.store.add_event(detected_at=when_utc, person_count=count, confidence=conf,
                                       photo_path=rel, camera_source=camera)
            self._last_save_error = None
            log.info("Olay kaydedildi: %s (kisi=%d, guven=%.2f)", rel, count, conf)
            if self._on_event_recorded is not None:
                try:
                    self._on_event_recorded({
                        "event_id": eid,
                        "person_count": count,
                        "confidence": conf,
                        "camera_name": camera,
                        "detected_at": when_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                        "photo_rel_path": rel,
                    })
                except Exception:  # noqa: BLE001
                    log.exception("Olay bildirim geri cagrisi hatasi")
        except Exception as exc:  # noqa: BLE001
            self.gate.rollback()
            self._last_save_error = f"{type(exc).__name__}: {exc}"
            log.exception("Olay kaydi basarisiz")

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    # ---- disaridan okuma ----
    def wait_for_frame(self, last_seq: int, timeout: float = 5.0) -> Tuple[int, bytes]:
        with self._frame_cond:
            if self._jpeg_seq == last_seq and not self._stop.is_set():
                self._frame_cond.wait(timeout)
            return self._jpeg_seq, self._jpeg

    # ---- 3 MP manuel fotograf cekimi (koordineli duraklat -> cek -> surdur) ----
    def capture_hd_photo(self, *, pause_timeout: float = 5.0) -> Dict[str, Any]:
        if self._hd_capture_fn is None:
            raise HdCaptureError("not_supported", "Bu kamera kaynağı 3 MP fotoğraf çekimini desteklemiyor", 400)
        if self._stop.is_set() or not self._threads:
            raise HdCaptureError("pipeline_stopped", "Kamera servisi şu an aktif değil", 503)
        if not self._hd_lock.acquire(blocking=False):
            raise HdCaptureError("capture_in_progress", "Zaten bir 3 MP fotoğraf çekimi sürüyor; lütfen bekleyin", 409)

        held_rec = False
        try:
            if self.storage is not None:
                ok_st, reason_st = self.storage.can_record()
                if not ok_st:
                    raise HdCaptureError("storage_blocked", reason_st or "Depolama alanı yetersiz", 507)
            if self.recording is not None:
                ok_rec, reason_rec = self.recording.try_hold_for_hd()
                if not ok_rec:
                    raise HdCaptureError("recording_active", reason_rec or "Aktif video kaydı sürüyor", 409)
                held_rec = True

            self._hd_in_progress = True
            self._capture_paused.clear()
            self._pause_req.set()

            deadline = time.monotonic() + pause_timeout
            while not self._capture_paused.is_set():
                if self._stop.is_set():
                    raise HdCaptureError("shutting_down", "Sunucu kapanıyor", 503)
                if time.monotonic() >= deadline:
                    raise HdCaptureError("pause_timeout", "Canlı yayın zamanında duraklatılamadı; tekrar deneyin", 503)
                self._capture_paused.wait(0.05)

            if self._hd_settle_seconds > 0 and not self._stop.is_set():
                self._stop.wait(self._hd_settle_seconds)
            if self._stop.is_set():
                raise HdCaptureError("shutting_down", "Sunucu kapanıyor", 503)

            try:
                raw_jpeg = self._hd_capture_fn()
            except CameraError as exc:
                raise HdCaptureError("camera_capture_failed", str(exc), 503) from None
            except Exception:  # noqa: BLE001
                log.exception("3 MP fotograf cekimi sirasinda beklenmeyen hata")
                raise HdCaptureError("camera_capture_failed", "Kamera 3 MP fotoğrafı iletemedi; tekrar deneyin", 503) from None

            when_utc = datetime.now(timezone.utc)
            try:
                saved = self.recorder.save_manual_3mp(
                    raw_jpeg, when_utc.astimezone(), color_correction=self.config.color_correction
                )
            except ValueError as exc:
                raise HdCaptureError("invalid_image", str(exc), 502) from None
            except OSError:
                log.exception("3 MP fotograf diske yazilamadi")
                raise HdCaptureError("save_failed", "3 MP fotoğraf diske kaydedilemedi", 500) from None

            with self._lock:
                cam_name = self._camera_name if self._camera_name != "unknown" else self.config.camera_source
            eid = self.store.create_event(
                detected_at=when_utc,
                person_count=0,
                confidence=0.0,
                photo_path=saved["photo_path"],
                camera_source=cam_name,
                event_type=MANUAL_3MP,
                status=PHOTO_ONLY,
                photo_width=saved["width"],
                photo_height=saved["height"],
                photo_size_bytes=saved["file_size"],
                raw_photo_path=saved["raw_photo_path"],
            )
            if self.storage is not None:
                self.storage.invalidate()
            ev = self.store.get_event(eid)
            log.info(
                "Manuel 3 MP fotograf kaydedildi: id=%d %dx%d %dB (raw=%s)",
                eid, saved["width"], saved["height"], saved["file_size"], bool(saved["raw_photo_path"]),
            )
            return ev
        finally:
            self._pause_req.clear()
            self._hd_in_progress = False
            if held_rec and self.recording is not None:
                self.recording.release_hd_hold()
            self._hd_lock.release()

    def status(self) -> Dict[str, object]:
        with self._lock:
            cam_state, cam_err, cam_name = self._camera_state, self._camera_error, self._camera_name
            fw, fh, backend = self._frame_width, self._frame_height, self._camera_backend
            prev_fps = self._preview_fps
        last = self._last_detection_utc
        return {
            "camera": {
                "state": cam_state,
                "connected": cam_state == "connected",
                "source": cam_name,
                "width": fw,
                "height": fh,
                "backend": backend,
                "error": cam_err,
                "hd_capture_supported": self._hd_capture_fn is not None,
                "hd_capturing": self._hd_in_progress,
            },
            "detection": {
                "state": self._detector_state,
                "enabled": self._detector_state == "ready",
                "error": self._detector_error,
                "device": getattr(self.detector, "device", "cpu"),
                "confidence_threshold": self.config.conf_threshold,
                "photo_cooldown_seconds": self.config.photo_cooldown,
            },
            "fps": round(self._fps, 1),
            "preview_fps": round(prev_fps, 1),
            "yolo_fps": round(self._yolo_fps, 1),
            "person_count": self._person_count,
            "max_confidence": round(self._max_conf, 3),
            "last_detection_at": last.strftime("%Y-%m-%dT%H:%M:%S.%fZ") if last else None,
            "last_save_error": self._last_save_error,
            "recording": self.recording.status() if self.recording is not None else {"enabled": False},
            "storage": self.storage.snapshot() if self.storage is not None else None,
            "started_at": self._started_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        }
