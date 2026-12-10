"""Olay bazli akilli video kaydi: durum makinesi, pre/post-event, birlestirme, maksimum sure.

Olay modeli
  * Mantiksal olay = `events` satiri; fiziksel kayit = `event_clips` satirlari (1..n klip).
  * Insan algilaninca olay baslar; son algilamadan `post_event_seconds` sonra biter.
  * Olay bittikten sonra `merge_window_seconds` icinde yeniden algilanirsa YENI klip ayni
    mantiksal olaya baglanir (kapanmis dosyaya ASLA ekleme yapilmaz). Bagli klibin pre-roll'u
    onceki klibin son karesinden oncesini icermez (cift kayit olmaz).
  * Klip `max_event_seconds`'e ulasirsa guvenle kapatilir ve kesintisiz bir devam klibi acilir.
Is parcaciklari: on_frame -> capture thread, on_detection -> process thread,
ClipWriter -> kendi thread'i, foto yazimi -> tek iscili executor.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from ..config import Config
from ..database import events as ev_db
from ..database.events import EventStore
from .clip_writer import ClipResult, ClipWriter
from .codecs import CodecChoice, ProbeResult, probe as codec_probe, inspect_mp4, verify_video
from .photo_recorder import PhotoRecorder
from .ring_buffer import FrameRingBuffer
from .storage import StorageMonitor

log = logging.getLogger(__name__)
MB = 1024 * 1024


@dataclass
class _ActiveEvent:
    id: int
    stamp: str  # dosya adi damgasi (yerel baslangic)
    day: str
    next_index: int
    last_seen: float
    max_count: int
    max_conf: float
    event_type: str = "person"
    pir_only: bool = False


@dataclass
class _LastClosed:
    id: int
    stamp: str
    day: str
    end_mono: float
    last_frame_ts: float
    next_index: int
    max_count: int
    max_conf: float
    event_type: str = "person"


class EventRecorder:
    def __init__(self, config: Config, store: EventStore, photo_recorder: PhotoRecorder,
                 storage: StorageMonitor, *, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 prober: Callable[[], ProbeResult] = codec_probe,
                 writer_factory: Callable[..., ClipWriter] = ClipWriter,
                 on_event_created: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self.cfg = config
        self.store = store
        self.photos = photo_recorder
        self.storage = storage
        self._clock = clock
        self._wall = wall
        self._prober = prober
        self._writer_factory = writer_factory
        self._on_event_created = on_event_created
        max_pre = max(float(config.pre_event_seconds),
                      float(getattr(config, "pir_pre_event_seconds", 0.0)))
        self.buffer = FrameRingBuffer(max_pre + 0.25,
                                      int(config.buffer_max_mb * MB))
        self._lock = threading.RLock()
        self._io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vg-photo")
        self._event: Optional[_ActiveEvent] = None
        self._clip: Optional[ClipWriter] = None
        self._clip_start_ts = 0.0
        self._last_closed: Optional[_LastClosed] = None
        self._blocked: Optional[Dict[str, Any]] = None
        self._writers: List[ClipWriter] = []
        self._last_accept_ts = float("-inf")
        self._last_offered_ts = float("-inf")
        self._codec: Optional[CodecChoice] = None
        self._probe: Optional[ProbeResult] = None
        self._probed = False
        self.camera_name = "unknown"
        self.last_error: Optional[str] = None
        self.blocked_reason: Optional[str] = None
        self._dropped_total = 0
        self._frame_bytes = 0
        self._shut = False
        self._hd_hold = False
        self._db_lock = threading.Lock()
        self._pending: set = set()  # FINALIZING/RECORDING klip id'leri (on_done ile yaris korumasi)

    # ---------- hazirlik ----------
    def warm_up(self) -> None:
        self._ensure_codec()

    def _ensure_codec(self) -> Optional[CodecChoice]:
        with self._lock:
            if not self._probed:
                self._probe = self._prober()
                self._codec = self._probe.choice
                self._probed = True
            return self._codec

    def recover(self) -> int:
        """Onceki calismadan RECORDING/FINALIZING kalan klipleri INTERRUPTED olarak duzeltir."""
        fixed = 0
        for clip in self.store.unfinished_clips():
            path = (self.cfg.recordings_dir / clip["video_path"]) if clip["video_path"] else None
            verified, size, err = 0, 0, "Uygulama beklenmedik şekilde kapandı; dosya kurtarılamadı"
            if path is not None and path.is_file():
                size = path.stat().st_size
                v = verify_video(path)
                m = inspect_mp4(path) if path.suffix == ".mp4" else {"valid": True}
                if v["ok"] and m["valid"]:
                    verified, err = 1, "Uygulama beklenmedik şekilde kapandı; dosya bozulmadan kurtarıldı"
            self.store.update_clip(clip["id"], status=ev_db.INTERRUPTED, verified=verified,
                                   file_size=size, error=err, end_time=clip["updated_at"])
            self.store.refresh_event(clip["event_id"])
            fixed += 1
            log.warning("Yarim kalan klip INTERRUPTED yapildi: id=%s dosya=%s", clip["id"],
                        clip["video_path"])
        return fixed

    # ---------- capture thread ----------
    def on_frame(self, frame: np.ndarray, ts: float) -> None:
        if self._shut:
            return
        period = 1.0 / self.cfg.video_fps
        with self._lock:
            if ts - self._last_accept_ts < 0.8 * period:  # hedef FPS'e seyrelt (RAM + dosya boyutu)
                return
            self._last_accept_ts = ts
            self._frame_bytes = frame.nbytes
            self.buffer.push(ts, frame)
            clip = self._clip
            if clip is not None:
                self._last_offered_ts = ts
        if clip is not None and not clip.offer(ts, frame):
            self._dropped_total += 1

    def on_camera_lost(self, reason: str = "Kamera bağlantısı koptu") -> None:
        with self._lock:
            self.buffer.clear()  # kopukluk oncesi eski kareler yeni olayin pre-roll'una girmesin
            if self._event is not None:
                self._end_event(self._clock(), interrupted=True, reason=reason)

    def try_hold_for_hd(self) -> tuple[bool, Optional[str]]:
        """Aktif olay/klip yoksa yeni kayit baslamasini atomik olarak duraklatir (3 MP cekimi icin)."""
        with self._lock:
            if self._shut:
                return False, "Kayıt sistemi kapanıyor"
            if self._hd_hold:
                return False, "Zaten bir 3 MP fotoğraf çekimi sürüyor"
            with self._db_lock:
                has_pending = bool(self._pending)
            if self._event is not None or self._clip is not None or has_pending:
                return False, "Aktif olay video kaydı sürerken 3 MP fotoğraf çekilemez; kayıt bitince tekrar deneyin"
            self._hd_hold = True
            return True, None

    def release_hd_hold(self) -> None:
        """3 MP cekimi bittikten sonra (basarili veya hatali) olay kaydini yeniden serbest birakir."""
        with self._lock:
            self._hd_hold = False

    # ---------- process thread ----------
    def on_detection(self, now: float, count: int, conf: float,
                     annotated: Optional[np.ndarray] = None,
                     *, pir_motion_active: bool = False) -> None:
        if self._shut:
            return
        yolo_present = count > 0 and conf >= self.cfg.min_event_confidence
        pir_present = bool(pir_motion_active) and bool(getattr(self.cfg, "pir_record_enabled", True))
        present = yolo_present or pir_present
        yolo_post = self.cfg.post_event_seconds
        pir_post = float(getattr(self.cfg, "pir_post_event_seconds", 1.0))
        with self._lock:
            if self._hd_hold:
                return
            if self._blocked is not None:
                if present:
                    self._blocked["last_seen"] = now
                elif now - self._blocked["last_seen"] >= yolo_post:
                    self._blocked = None
                    self.blocked_reason = None
                return
            ev = self._event
            if ev is None:
                if present:
                    self._begin(now, count, conf, annotated,
                                pir_triggered=(pir_present and not yolo_present))
                return
            clip = self._clip
            if clip is None or clip.state == "DONE":  # yazici beklenmedik bicimde bitti (disk/codec)
                self._abort_event(now, present)
                return
            if present:
                ev.last_seen = now
                if yolo_present:
                    ev.pir_only = False
                    if count > ev.max_count or conf > ev.max_conf:
                        ev.max_count, ev.max_conf = max(count, ev.max_count), max(conf, ev.max_conf)
                        self.store.bump_stats(ev.id, ev.max_count, ev.max_conf)
            if now - self._clip_start_ts >= self.cfg.max_event_seconds:
                self._rotate(now)
            active_post = pir_post if ev.pir_only else yolo_post
            if not present and now - ev.last_seen >= active_post:
                self._end_event(now)

    # ---------- olay yasam dongusu (kilit altinda cagrilir) ----------
    def _fail_event(self, now: float, count: int, conf: float, annotated, reason: str) -> None:
        """Kayit baslatilamadi: olayi FAILED olarak ACIKCA kaydet (sessizce yutma)."""
        wall = self._wall()
        self.last_error = self.blocked_reason = reason
        log.error("Video kaydi baslatilamadi: %s", reason)
        try:
            eid = self.store.create_event(detected_at=wall, person_count=count, confidence=conf,
                                          photo_path="", camera_source=self.camera_name,
                                          status=ev_db.FAILED, error=reason)
            if annotated is not None:
                self._io.submit(self._save_photo, eid, annotated, wall)
            if self._on_event_created is not None:
                try:
                    import cv2
                    jpeg_bytes = None
                    if annotated is not None:
                        ok_j, buf_j = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 82])
                        if ok_j:
                            jpeg_bytes = buf_j.tobytes()
                    self._on_event_created({
                        "event_id": eid,
                        "person_count": count,
                        "confidence": conf,
                        "camera_name": self.camera_name,
                        "detected_at": ev_db.to_utc_iso(wall),
                        "photo_bytes": jpeg_bytes,
                    })
                except Exception:  # noqa: BLE001
                    log.exception("Olay olusturma bildirim geri cagrisi hatasi")
        except Exception:  # noqa: BLE001
            log.exception("FAILED olayi kaydedilemedi")
        self._blocked = {"last_seen": now}

    def _begin(self, now: float, count: int, conf: float, annotated, *, pir_triggered: bool = False) -> None:
        ok, reason = self.storage.can_record()
        codec = self._ensure_codec() if ok else None
        if ok and codec is None:
            ok, reason = False, "Çalışan video codec bulunamadı (bkz. /api/recording)"
        if not ok:
            self._fail_event(now, count, conf, annotated, reason or "bilinmeyen")
            return
        wall = self._wall()
        ev_type = ev_db.PIR_MOTION if pir_triggered else "person"
        pre_sec = float(getattr(self.cfg, "pir_pre_event_seconds", 10.0)) if pir_triggered else self.cfg.pre_event_seconds
        prev = self._last_closed
        if prev is not None and prev.event_type == ev_type and now - prev.end_mono <= self.cfg.merge_window_seconds:
            ev = _ActiveEvent(prev.id, prev.stamp, prev.day, prev.next_index, now,
                              max(count, prev.max_count), max(conf, prev.max_conf),
                              event_type=ev_type, pir_only=pir_triggered)
            pre_from = max(now - pre_sec, prev.last_frame_ts + 1e-6)
            self.store.bump_stats(ev.id, ev.max_count, ev.max_conf)
            log.info("Olay %d: %.1f sn icinde yeniden algilandi -> bagli klip %d", ev.id,
                     now - prev.end_mono, ev.next_index)
        else:
            local = wall.astimezone()
            eid = self.store.create_event(detected_at=wall, person_count=count, confidence=conf,
                                          photo_path="", camera_source=self.camera_name,
                                          event_type=ev_type, status=ev_db.RECORDING)
            ev = _ActiveEvent(eid, local.strftime("%Y-%m-%d_%H-%M-%S_%f"), local.strftime("%Y-%m-%d"),
                              1, now, count, conf, event_type=ev_type, pir_only=pir_triggered)
            pre_from = now - pre_sec
            if annotated is not None:
                self._io.submit(self._save_photo, eid, annotated, wall)
            if self._on_event_created is not None and not pir_triggered:
                try:
                    import cv2
                    jpeg_bytes = None
                    if annotated is not None:
                        ok_j, buf_j = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 82])
                        if ok_j:
                            jpeg_bytes = buf_j.tobytes()
                    self._on_event_created({
                        "event_id": eid,
                        "person_count": count,
                        "confidence": conf,
                        "camera_name": self.camera_name,
                        "detected_at": ev_db.to_utc_iso(wall),
                        "photo_bytes": jpeg_bytes,
                    })
                except Exception:  # noqa: BLE001
                    log.exception("Olay olusturma bildirim geri cagrisi hatasi")
        self._last_closed = None
        self._event = ev
        if not self._start_clip(ev, codec, now, wall, pre_from):
            self._abort_event(now, True)

    def _start_clip(self, ev: _ActiveEvent, codec: CodecChoice, now: float, wall: datetime,
                    pre_from: Optional[float]) -> bool:
        preroll = self.buffer.snapshot(pre_from) if pre_from is not None else []
        measured = self.buffer.fps() or self.cfg.video_fps
        fps = float(max(2, min(round(self.cfg.video_fps), round(measured))))
        first_ts = preroll[0][0] if preroll else now
        prefix = "pir" if ev.event_type == ev_db.PIR_MOTION else "person"
        rel = f"{ev.day}/videos/{prefix}_{ev.stamp}_clip{ev.next_index:02d}{codec.ext}"
        clip_start_utc = wall - timedelta(seconds=max(0.0, now - first_ts))
        try:
            clip_id = self.store.add_clip(event_id=ev.id, clip_index=ev.next_index, video_path=rel,
                                          start_time=clip_start_utc, fps=fps, codec=codec.name)
            self.store.refresh_event(ev.id)
        except Exception:  # noqa: BLE001
            log.exception("Klip satiri olusturulamadi")
            self.last_error = "Klip veritabani kaydi olusturulamadi"
            return False
        anchor = (now, wall)
        writer = self._writer_factory(
            self.cfg.recordings_dir / rel, codec, fps, preroll,
            max_queue=int(self.cfg.writer_queue_seconds * fps),
            storage_guard=lambda: self.storage.can_record(),
            on_done=lambda res, cid=clip_id, eid=ev.id, a=anchor: self._on_clip_done(res, cid, eid, a),
            name=f"clip{ev.id}-{ev.next_index}")
        self._clip = writer
        self._clip_start_ts = first_ts
        self._writers = [w for w in self._writers if w.state != "DONE"] + [writer]
        ev.next_index += 1
        writer.clip_id = clip_id
        with self._db_lock:
            self._pending.add(clip_id)
        writer.start()
        log.info("Klip basladi: %s (fps=%g, pre-roll=%d kare)", rel, fps, len(preroll))
        return True

    def _mark_finalizing(self, writer: ClipWriter, event_id: int) -> None:
        cid = getattr(writer, "clip_id", None)
        with self._db_lock:  # klip zaten bittiyse (on_done calistiysa) durumu geri cevirme
            if cid is None or cid not in self._pending:
                return
            try:
                self.store.update_clip(cid, status=ev_db.FINALIZING)
                self.store.refresh_event(event_id)
            except Exception:  # noqa: BLE001
                log.exception("FINALIZING isaretlenemedi")

    def _rotate(self, now: float) -> None:
        ev, old, codec = self._event, self._clip, self._codec
        ok, reason = self.storage.can_record()
        self._mark_finalizing(old, ev.id)
        old.close()
        self._clip = None
        if not ok or codec is None:
            self._abort_event(now, True, reason=reason)
            return
        log.info("Olay %d: maksimum sure doldu -> devam klibi", ev.id)
        if not self._start_clip(ev, codec, now, self._wall(), None):
            self._abort_event(now, True)

    def _end_event(self, now: float, interrupted: bool = False, reason: Optional[str] = None) -> None:
        ev, clip = self._event, self._clip
        self._event = self._clip = None
        if ev is None:
            return
        if clip is not None:
            self._mark_finalizing(clip, ev.id)
            clip.close(interrupted=interrupted, reason=reason)
        if not interrupted:
            self._last_closed = _LastClosed(ev.id, ev.stamp, ev.day, now, self._last_offered_ts,
                                            ev.next_index, ev.max_count, ev.max_conf, ev.event_type)
        else:
            self._last_closed = None

    def _abort_event(self, now: float, present: bool, reason: Optional[str] = None) -> None:
        ev = self._event
        self._end_event(now, interrupted=True, reason=reason or "Video yazıcı durdu")
        self.last_error = self.blocked_reason = reason or "Video yazıcı beklenmedik şekilde durdu"
        self._blocked = {"last_seen": now if present else (ev.last_seen if ev else now)}

    # ---------- is parcacigi geri cagrilari ----------
    def _save_photo(self, event_id: int, frame: np.ndarray, wall: datetime) -> None:
        try:
            rel = self.photos.save(frame, wall.astimezone())
            if rel:
                self.store.set_photo(event_id, rel)
        except Exception:  # noqa: BLE001
            log.exception("Olay fotografi kaydedilemedi")

    def _on_clip_done(self, res: ClipResult, clip_id: int, event_id: int, anchor) -> None:
        a_mono, a_wall = anchor
        # monotonic zaman damgasi -> UTC: klip olusturma ani (a_mono, a_wall) referans alinir
        end_utc = (a_wall + timedelta(seconds=res.last_ts - a_mono)
                   if res.last_ts is not None else self._wall())
        rel = None
        if res.path.is_file():
            try:
                rel = res.path.relative_to(self.cfg.recordings_dir.resolve()).as_posix()
            except ValueError:
                rel = res.path.relative_to(self.cfg.recordings_dir).as_posix()
        with self._db_lock:
            self._pending.discard(clip_id)
            self._persist_result(res, clip_id, event_id, end_utc, rel)
        self.storage.invalidate()
        if res.status == ev_db.FAILED:
            self.last_error = res.error
        log.info("Klip bitti: %s durum=%s kare=%d (dup=%d, atilan=%d+%d) video=%.1fs gercek=%.1fs boyut=%.1fMB",
                 res.path.name, res.status, res.frames_written, res.frames_duplicated,
                 res.frames_dropped_resample, res.frames_dropped_queue, res.video_seconds,
                 res.real_seconds, res.file_size / MB)

    def _persist_result(self, res: ClipResult, clip_id: int, event_id: int, end_utc, rel) -> None:
        try:
            self.store.update_clip(
                clip_id, status=res.status, end_time=ev_db.to_utc_iso(end_utc),
                duration_seconds=res.video_seconds, verified=int(res.verified),
                file_size=res.file_size, fps=res.fps, width=res.width, height=res.height,
                codec=res.codec, browser_playable=int(res.browser_playable),
                frames_written=res.frames_written, frames_duplicated=res.frames_duplicated,
                frames_dropped=res.frames_dropped_resample + res.frames_dropped_queue,
                error=res.error, video_path=rel)
            self.store.refresh_event(event_id)
        except Exception:  # noqa: BLE001
            log.exception("Klip sonucu veritabanina yazilamadi")

    # ---------- kapanis & durum ----------
    def shutdown(self, timeout: float = 20.0) -> None:
        with self._lock:
            self._shut = True
            if self._event is not None:
                self._end_event(self._clock(), interrupted=True, reason="Uygulama kapatıldı")
            writers = list(self._writers)
        for w in writers:
            if not w.join(timeout):
                log.error("Klip yazici zamaninda bitmedi: %s", w.path.name)
        self._io.shutdown(wait=True)
        self.buffer.clear()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            ev, clip = self._event, self._clip
            now = self._clock()
            state = "RECORDING" if ev else ("BLOCKED" if self._blocked else "IDLE")
            fps = float(self.cfg.video_fps)
            est = int(min(self.buffer.max_bytes,
                          self._frame_bytes * (self.cfg.pre_event_seconds + 0.25) * fps))
            return {
                "enabled": True,
                "state": state,
                "active": ev is not None,
                "event_id": ev.id if ev else None,
                "clip_index": (ev.next_index - 1) if ev else None,
                "elapsed_seconds": round(now - self._clip_start_ts, 1) if ev and clip else 0.0,
                "max_clip_seconds": self.cfg.max_event_seconds,
                "max_person_count": ev.max_count if ev else 0,
                "dropped_frames_queue": self._dropped_total + (clip.dropped_queue if clip else 0),
                "blocked_reason": self.blocked_reason if self._blocked else None,
                "last_error": self.last_error,
                "codec": {
                    "name": self._codec.name if self._codec else None,
                    "browser_compatible": self._codec.browser_compatible if self._codec else None,
                    "probed": self._probed,
                    "attempts": self._probe.attempts if self._probe else [],
                },
                "buffer": {**self.buffer.stats(), "estimated_max_bytes": est,
                           "measured_fps": round(self.buffer.fps(), 1)},
                "settings": {"pre_event_seconds": self.cfg.pre_event_seconds,
                             "post_event_seconds": self.cfg.post_event_seconds,
                             "merge_window_seconds": self.cfg.merge_window_seconds,
                             "max_event_seconds": self.cfg.max_event_seconds,
                             "video_fps": self.cfg.video_fps,
                             "min_event_confidence": self.cfg.min_event_confidence},
            }
