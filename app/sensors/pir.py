"""PIR hareket sensoru durum makinesi ve bloklamayan telemetri servisi (Phase 3A).

Onemli ayrim:
  * PIR yalnizca kizilotesi hareket algilar; tek basina "insan algilandi" anlamina GELMEZ.
  * PIR olaylari `pir_events` tablosunda saklanir; YOLO'nun `events` (person) kayitlarina karismaz.
  * Telemetri iki bloklamayan kanaldan beslenir:
      1. MJPEG kare basliklari (`X-VG-PIR-*`) -> /stream acikken sifir ek soket, anlik guncelleme.
      2. Ayri telemetri portu (port 82 `GET /telemetry`, X-VG-Token korumali) -> /stream'i bloke etmez.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from .gpio_policy import DEFAULT_PIR_GPIO, validate_aux_gpios

log = logging.getLogger(__name__)

VALID_PIR_STATES = frozenset({"disabled", "warming_up", "idle", "motion", "unknown", "offline", "not_available"})


class PirStateMachine:
    """Firmware'deki pir_sensor.h ile birebir uyumlu saf yazilim PIR durum makinesi.

    Cevrimdisi birim testlerinde HIGH/LOW sinyalleri, kalibrasyon, debounce, cooldown ve
    takili HIGH (unknown) davranislarini deterministik saatle dogrulamak icin kullanilir.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        gpio: int = DEFAULT_PIR_GPIO,
        active_high: bool = True,
        warmup_seconds: float = 30.0,
        debounce_ms: int = 150,
        cooldown_seconds: float = 5.0,
        stuck_high_seconds: float = 300.0,
        start_time: float = 0.0,
    ) -> None:
        self.enabled = bool(enabled)
        self.gpio = int(gpio)
        self.active_high = bool(active_high)
        self.warmup_seconds = max(0.0, float(warmup_seconds))
        self.debounce_seconds = max(0.0, float(debounce_ms) / 1000.0)
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.stuck_high_seconds = max(1.0, float(stuck_high_seconds))

        self._boot_t = float(start_time)
        self._raw_sample = False
        self._raw_since = self._boot_t
        self._debounced = False
        self._motion_active = False
        self._event_id = 0
        self._motion_count = 0
        self._last_start_t: Optional[float] = None
        self._last_end_t: Optional[float] = None
        self._stuck_high_fault = False

        if not self.enabled:
            self._state = "disabled"
        elif validate_aux_gpios(self.gpio, 14 if self.gpio != 14 else 15, pir_enabled=True) is not None:
            self._state = "unknown"
        else:
            self._state = "warming_up" if self.warmup_seconds > 0 else "idle"

    def update(self, raw_level: bool, now: float) -> Optional[str]:
        """Dijital HIGH/LOW ornegini isler.

        Yeni olay gecisi olursa "motion_start" veya "motion_end", aksi halde None dondurur.
        """
        if not self.enabled or self._state == "disabled":
            return None
        if self._state == "unknown" and not self._stuck_high_fault:
            return None

        now = float(now)
        active_sample = bool(raw_level) if self.active_high else (not bool(raw_level))
        if active_sample != self._raw_sample:
            self._raw_sample = active_sample
            self._raw_since = now

        if (now - self._boot_t) < self.warmup_seconds:
            self._state = "warming_up"
            self._motion_active = False
            return None

        if self._state == "warming_up":
            self._debounced = False
            self._motion_active = False
            self._state = "idle"
            self._raw_since = now

        if self._raw_sample != self._debounced and (now - self._raw_since) >= self.debounce_seconds:
            self._debounced = self._raw_sample

        if self._stuck_high_fault:
            if not self._debounced:
                self._stuck_high_fault = False
                self._state = "idle"
            return None
        if self._debounced and (now - self._raw_since) >= self.stuck_high_seconds:
            self._stuck_high_fault = True
            self._motion_active = False
            self._state = "unknown"
            return None

        if self._debounced:
            if not self._motion_active:
                cooldown_ok = (self._last_start_t is None) or ((now - self._last_start_t) >= self.cooldown_seconds)
                if cooldown_ok:
                    self._motion_active = True
                    self._event_id += 1
                    self._motion_count += 1
                    self._last_start_t = now
                    self._state = "motion"
                    return "motion_start"
        else:
            if self._motion_active:
                self._motion_active = False
                self._last_end_t = now
                self._state = "idle"
                return "motion_end"
            if not self._stuck_high_fault:
                self._state = "idle"
        return None

    def snapshot(self, now: float) -> Dict[str, Any]:
        now = float(now)
        since_boot = max(0.0, now - self._boot_t)
        warmup_rem = max(0.0, self.warmup_seconds - since_boot) if self.enabled else 0.0
        return {
            "enabled": self.enabled,
            "gpio": self.gpio,
            "state": self._state,
            "raw_high": self._raw_sample,
            "motion_active": self._motion_active,
            "event_id": self._event_id,
            "motion_count": self._motion_count,
            "warmup_remaining_ms": int(round(warmup_rem * 1000.0)),
            "last_motion_age_ms": int(round((now - self._last_start_t) * 1000.0)) if self._last_start_t is not None else -1,
            "stuck_high_fault": self._stuck_high_fault,
        }


class PirTelemetryService:
    """ESP32-CAM PIR telemetrisini alan, tekillestiren ve SQLite `pir_events`'a kaydeden servis."""

    def __init__(
        self,
        *,
        store,
        enabled: bool = True,
        gpio: int = DEFAULT_PIR_GPIO,
        source_name: str = "esp32cam",
        poll_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        poll_interval: float = 3.0,
        min_dedup_seconds: float = 2.0,
        person_present_fn: Optional[Callable[[], bool]] = None,
        on_motion_start: Optional[Callable[[int, Dict[str, Any]], None]] = None,
        on_buzzer_telemetry: Optional[Callable[[Dict[str, Any]], None]] = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._store = store
        self.enabled = bool(enabled)
        self.gpio = int(gpio)
        self.source_name = source_name
        self._poll_fn = poll_fn
        self._poll_interval = max(0.5, float(poll_interval))
        self._min_dedup_seconds = max(0.0, float(min_dedup_seconds))
        self._person_present_fn = person_present_fn
        self._on_motion_start = on_motion_start
        self._on_buzzer_telemetry = on_buzzer_telemetry
        self._clock = clock
        self._wall_clock = wall_clock

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._state: str = "not_available" if self.enabled else "disabled"
        self._motion_active: bool = False
        self._raw_high: bool = False
        self._device_event_id: int = 0
        self._device_motion_count: int = 0
        self._warmup_remaining_s: float = 0.0
        self._stuck_high_fault: bool = False

        # Olay tekillestirme & yeniden baslatma takibi
        self._last_recorded_event_id: int = 0
        self._last_uptime_s: Optional[int] = None
        self._last_recorded_mono: Optional[float] = None
        self._active_db_event_id: Optional[int] = None
        self._active_started_mono: Optional[float] = None

        # Telemetri baglanti durumu
        self._telemetry_online: bool = False
        self._telemetry_channel: str = "none"
        self._last_telemetry_mono: Optional[float] = None
        self._last_motion_at: Optional[datetime] = None
        self._last_error: Optional[str] = None
        self._consecutive_failures: int = 0

    def start(self) -> None:
        if not self.enabled or self._poll_fn is None:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll_loop, name="vg-pir-telemetry", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=3.0)
        self._thread = None

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            wait_s = self._poll_interval
            try:
                payload = self._poll_fn()
                if isinstance(payload, dict):
                    self.ingest_telemetry(payload, channel="ctrl_port")
            except Exception as exc:  # noqa: BLE001
                self.mark_poll_error(str(exc))
                with self._lock:
                    fails = self._consecutive_failures
                # Eski Phase 2I/2J firmware veya cevrimdisi cihazda log/ag kirliligini onle
                wait_s = min(30.0, self._poll_interval * (2 ** min(fails, 3)))
            self._stop.wait(wait_s)

    def mark_poll_error(self, message: str) -> None:
        now = self._clock()
        with self._lock:
            self._consecutive_failures += 1
            self._last_error = message
            # Akis icinden yakin zamanda telemetri geldiyse cevrimdisi sayma
            if self._last_telemetry_mono is None or (now - self._last_telemetry_mono) > max(12.0, self._poll_interval * 4):
                self._telemetry_online = False
                if self.enabled and self._state not in ("disabled", "not_available"):
                    self._state = "offline"
                    self._motion_active = False

    def mark_stream_disconnected(self) -> None:
        """Kamera /stream baglantisi koptugunda aktif hareketi guvenle kapatir (yeniden baglantiyi bekler)."""
        now_mono = self._clock()
        now_wall = self._wall_clock()
        finish_id: Optional[int] = None
        dur_s = 0.0
        with self._lock:
            if self._active_db_event_id is not None:
                finish_id = self._active_db_event_id
                dur_s = max(0.0, now_mono - (self._active_started_mono or now_mono))
                self._active_db_event_id = None
                self._active_started_mono = None
            self._motion_active = False
            if self._telemetry_channel == "stream_header":
                self._telemetry_online = False
                if self.enabled:
                    self._state = "offline"
        if finish_id is not None and self._store is not None:
            try:
                self._store.finish_pir_event(finish_id, ended_at=now_wall, duration_seconds=round(dur_s, 2))
            except Exception:  # noqa: BLE001
                log.exception("PIR hareket bitisi kaydedilemedi")

    def ingest_stream_headers(self, headers: Dict[str, str]) -> None:
        """MJPEG /stream kare basliklarindaki `x-vg-pir-*` alanlarini sifir ek ag maliyetiyle isler."""
        if not self.enabled or not headers:
            return
        state = (headers.get("x-vg-pir-state") or "").strip().lower()
        if not state:
            return
        try:
            event_id = int(headers.get("x-vg-pir-event-id", "0"))
        except ValueError:
            event_id = 0
        try:
            count = int(headers.get("x-vg-pir-count", "0"))
        except ValueError:
            count = 0
        raw_high = headers.get("x-vg-pir-raw", "0").strip() in ("1", "true", "True")
        payload: Dict[str, Any] = {
            "pir": {
                "enabled": state != "disabled",
                "gpio": self.gpio,
                "state": state,
                "raw_high": raw_high,
                "motion_active": state == "motion",
                "event_id": event_id,
                "motion_count": count,
            }
        }
        bz_st = (headers.get("x-vg-buzzer-state") or "").strip().lower()
        if bz_st:
            payload["buzzer_hint"] = bz_st
        self.ingest_telemetry(payload, channel="stream_header")

    def ingest_telemetry(self, payload: Dict[str, Any], *, channel: str = "ctrl_port") -> Optional[int]:
        """ESP32 `/telemetry` JSON'unu veya kare basligi ozetini isler.

        Yeni tekil hareket baslangici kaydedildiyse `pir_events.id` dondurur, aksi halde None.
        """
        if not self.enabled:
            return None
        pir = payload.get("pir") if isinstance(payload.get("pir"), dict) else payload
        raw_state = str(pir.get("state") or "").strip().lower()
        if raw_state not in VALID_PIR_STATES:
            return None

        now_mono = self._clock()
        now_wall = self._wall_clock()
        event_id = int(pir.get("event_id") or 0)
        motion_count = int(pir.get("motion_count") or 0)
        raw_high = bool(pir.get("raw_high", False))
        motion_active = bool(pir.get("motion_active", raw_state == "motion"))
        warmup_ms = int(pir.get("warmup_remaining_ms") or 0)
        stuck_fault = bool(pir.get("stuck_high_fault", False))
        gpio = int(pir.get("gpio") or self.gpio)
        uptime_s = payload.get("uptime_s")
        uptime_int = int(uptime_s) if isinstance(uptime_s, (int, float)) else None

        buzzer_data = payload.get("buzzer") if isinstance(payload.get("buzzer"), dict) else None
        if buzzer_data is not None and self._on_buzzer_telemetry is not None:
            try:
                self._on_buzzer_telemetry(buzzer_data)
            except Exception:  # noqa: BLE001
                log.exception("Buzzer telemetri guncelleme hatasi")

        should_create = False
        finish_pair: Optional[Tuple[int, float]] = None

        with self._lock:
            self._telemetry_online = True
            self._telemetry_channel = channel
            self._last_telemetry_mono = now_mono
            self._last_error = None
            self._consecutive_failures = 0
            self.gpio = gpio
            self._state = raw_state
            self._raw_high = raw_high
            self._motion_active = motion_active
            self._device_motion_count = motion_count
            self._warmup_remaining_s = round(max(0.0, warmup_ms / 1000.0), 1)
            self._stuck_high_fault = stuck_fault

            # ESP32 yeniden baslatildiysa (uptime geriye dustuyse veya event_id sifirlandiysa) tekillestiriciyi sifirla
            if (
                (uptime_int is not None and self._last_uptime_s is not None and uptime_int < self._last_uptime_s)
                or (event_id > 0 and event_id < self._last_recorded_event_id)
            ):
                self._last_recorded_event_id = 0
                if self._active_db_event_id is not None:
                    finish_pair = (self._active_db_event_id, max(0.0, now_mono - (self._active_started_mono or now_mono)))
                    self._active_db_event_id = None
                    self._active_started_mono = None
            if uptime_int is not None:
                self._last_uptime_s = uptime_int

            self._device_event_id = event_id

            # Yeni hareket olayi kontrolu (ayni event_id tekrar kaydedilmez + cooldown)
            if event_id > self._last_recorded_event_id and (motion_active or raw_state == "motion"):
                dedup_ok = (
                    self._last_recorded_mono is None
                    or (now_mono - self._last_recorded_mono) >= self._min_dedup_seconds
                )
                if dedup_ok:
                    # Onceki acik PIR olayi varsa once kapat
                    if self._active_db_event_id is not None and finish_pair is None:
                        finish_pair = (
                            self._active_db_event_id,
                            max(0.0, now_mono - (self._active_started_mono or now_mono)),
                        )
                        self._active_db_event_id = None
                        self._active_started_mono = None
                    self._last_recorded_event_id = event_id
                    self._last_recorded_mono = now_mono
                    self._last_motion_at = now_wall
                    should_create = True
                else:
                    # Cooldown icinde gelen tekrar event_id'yi ilerlet ama yeni DB satiri acma
                    self._last_recorded_event_id = event_id
            elif not motion_active and self._active_db_event_id is not None:
                finish_pair = (
                    self._active_db_event_id,
                    max(0.0, now_mono - (self._active_started_mono or now_mono)),
                )
                self._active_db_event_id = None
                self._active_started_mono = None

        if finish_pair is not None and self._store is not None:
            try:
                self._store.finish_pir_event(finish_pair[0], ended_at=now_wall, duration_seconds=round(finish_pair[1], 2))
            except Exception:  # noqa: BLE001
                log.exception("PIR hareket bitisi kaydedilemedi")

        if not should_create:
            return None

        yolo_seen = False
        if self._person_present_fn is not None:
            try:
                yolo_seen = bool(self._person_present_fn())
            except Exception:  # noqa: BLE001
                yolo_seen = False

        db_id: Optional[int] = None
        if self._store is not None:
            try:
                db_id = self._store.add_pir_event(
                    started_at=now_wall,
                    device_event_id=event_id,
                    gpio=gpio,
                    source=self.source_name,
                    yolo_person_seen=yolo_seen,
                )
                with self._lock:
                    self._active_db_event_id = db_id
                    self._active_started_mono = now_mono
            except Exception:  # noqa: BLE001
                log.exception("PIR hareket olayi veritabanina yazilamadi")

        if self._on_motion_start is not None:
            try:
                self._on_motion_start(
                    db_id or 0,
                    {
                        "device_event_id": event_id,
                        "gpio": gpio,
                        "yolo_person_seen": yolo_seen,
                        "started_at": now_wall,
                    },
                )
            except Exception:  # noqa: BLE001
                log.exception("PIR hareket geri cagrisi hatasi")
        return db_id

    def status(self, *, today_count: Optional[int] = None, total_count: Optional[int] = None,
               last_db_motion_at: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            last_iso = (
                self._last_motion_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                if self._last_motion_at is not None
                else last_db_motion_at
            )
            return {
                "enabled": self.enabled,
                "state": self._state if self.enabled else "disabled",
                "motion_active": self._motion_active if self.enabled else False,
                "raw_high": self._raw_high if self.enabled else False,
                "gpio": self.gpio,
                "event_id": self._device_event_id,
                "motion_count": self._device_motion_count,
                "warmup_remaining_seconds": self._warmup_remaining_s,
                "stuck_high_fault": self._stuck_high_fault,
                "telemetry_online": self._telemetry_online,
                "telemetry_channel": self._telemetry_channel,
                "last_motion_at": last_iso,
                "last_error": self._last_error,
                "today_events": today_count if today_count is not None else 0,
                "total_events": total_count if total_count is not None else 0,
                "note": "PIR yalnizca kizilotesi hareket algilar; tek basina insan dogrulamasi degildir.",
            }
