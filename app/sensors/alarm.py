"""Buzzer ve alarm kontrol modulu (Phase 3A yazilim altyapisi / Phase 3B donanim).

Guvenlik ilkeleri:
  1. Varsayilan durum her zaman KAPALI (`armed=False`, `active=False`, `hardware_enabled=False`).
  2. Kullanici acikca sistemi kurmadan (armed) ve ilgili kurali (PIR / YOLO) acmadan alarm CALMAZ.
  3. `hardware_enabled=False` iken gercek GPIO cikisi ve manuel tetikleme KESINLIKLE engellenir (409).
  4. Alarm suresi ust siniri (`max_duration_seconds`) ve otomatik zaman asimi durdurucusu vardir.
  5. Tekrarlanan tetiklemeler icin cooldown korumasi uygulanir.
  6. Devre disi birakildiginda veya uygulama kapanirken pasif/sessiz duruma cekilir.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from .gpio_policy import DEFAULT_BUZZER_GPIO

log = logging.getLogger(__name__)


class AlarmError(RuntimeError):
    """Kullaniciya temiz HTTP durum koduyla donulebilen alarm kontrol hatasi."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class AlarmController:
    def __init__(
        self,
        *,
        hardware_enabled: bool = False,
        gpio: int = DEFAULT_BUZZER_GPIO,
        duration_seconds: float = 2.0,
        max_duration_seconds: float = 15.0,
        cooldown_seconds: float = 15.0,
        transport_start: Optional[Callable[[int, str], Dict[str, Any]]] = None,
        transport_stop: Optional[Callable[[], Dict[str, Any]]] = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.hardware_enabled = bool(hardware_enabled)
        self.gpio = int(gpio)
        self.max_duration_seconds = max(1.0, min(30.0, float(max_duration_seconds)))
        self._duration_seconds = max(1.0, min(self.max_duration_seconds, float(duration_seconds)))
        self._cooldown_seconds = max(0.0, min(600.0, float(cooldown_seconds)))
        self._transport_start = transport_start
        self._transport_stop = transport_stop
        self._clock = clock
        self._wall_clock = wall_clock

        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None

        # Varsayilan: her acilista KAPALI ve SESSIZ
        self._armed: bool = False
        self._pir_alarm_enabled: bool = False
        self._yolo_alarm_enabled: bool = False
        self._active: bool = False
        self._active_source: Optional[str] = None
        self._started_mono: Optional[float] = None
        self._active_duration: float = 0.0
        self._last_stop_mono: Optional[float] = None
        self._last_trigger_at: Optional[datetime] = None
        self._last_error: Optional[str] = None
        self._device_hardware_enabled: Optional[bool] = None

    def update_device_telemetry(self, buzzer_info: Dict[str, Any]) -> None:
        if not isinstance(buzzer_info, dict):
            return
        with self._lock:
            if "hardware_enabled" in buzzer_info:
                self._device_hardware_enabled = bool(buzzer_info["hardware_enabled"])

    def _effective_hw_ready_locked(self) -> bool:
        if not self.hardware_enabled:
            return False
        if self._device_hardware_enabled is False:
            return False
        return True

    def configure(
        self,
        *,
        armed: Optional[bool] = None,
        pir_alarm_enabled: Optional[bool] = None,
        yolo_alarm_enabled: Optional[bool] = None,
        duration_seconds: Optional[float] = None,
        cooldown_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        need_stop = False
        with self._lock:
            if armed is not None:
                if bool(armed) and not self._effective_hw_ready_locked():
                    raise AlarmError(
                        "hardware_not_ready",
                        "Buzzer donanımı henüz bağlı ve doğrulanmış değil (Phase 3B); alarm sistemi kurulamaz",
                        409,
                    )
                self._armed = bool(armed)
                if not self._armed and self._active:
                    need_stop = True

            if pir_alarm_enabled is not None:
                self._pir_alarm_enabled = bool(pir_alarm_enabled)
            if yolo_alarm_enabled is not None:
                self._yolo_alarm_enabled = bool(yolo_alarm_enabled)
            if duration_seconds is not None:
                val = float(duration_seconds)
                if val < 1.0 or val > self.max_duration_seconds:
                    raise AlarmError(
                        "invalid_duration",
                        f"Alarm süresi 1 ile {int(self.max_duration_seconds)} saniye arasında olmalıdır",
                        400,
                    )
                self._duration_seconds = val
            if cooldown_seconds is not None:
                cd = float(cooldown_seconds)
                if cd < 0.0 or cd > 600.0:
                    raise AlarmError("invalid_cooldown", "Tekrar bekleme süresi 0–600 sn arasında olmalıdır", 400)
                self._cooldown_seconds = cd

        if need_stop:
            self.stop(reason="disarmed")
        return self.status()

    def manual_start(self, *, duration_seconds: Optional[float] = None) -> Dict[str, Any]:
        """Kullanicinin acik istegiyle manuel alarm baslatir (donanim kilidi aciksa)."""
        return self._trigger(source="manual", duration_seconds=duration_seconds, enforce_armed=False, enforce_cooldown=True)

    def on_pir_motion(self, pir_event_id: int) -> bool:
        """PIR hareket olayi kurali (yalnizca sistem kurulu + PIR kurali acik + donanim hazirsa)."""
        with self._lock:
            if not (self._armed and self._pir_alarm_enabled and self._effective_hw_ready_locked()):
                return False
        try:
            self._trigger(source="pir", duration_seconds=None, enforce_armed=True, enforce_cooldown=True)
            return True
        except AlarmError:
            return False

    def on_yolo_person(self, person_count: int, max_confidence: float) -> bool:
        """YOLO insan algilama kurali (PIR'dan bagimsiz ayri kural)."""
        if person_count <= 0:
            return False
        with self._lock:
            if not (self._armed and self._yolo_alarm_enabled and self._effective_hw_ready_locked()):
                return False
        try:
            self._trigger(source="yolo", duration_seconds=None, enforce_armed=True, enforce_cooldown=True)
            return True
        except AlarmError:
            return False

    def _trigger(
        self,
        *,
        source: str,
        duration_seconds: Optional[float],
        enforce_armed: bool,
        enforce_cooldown: bool,
    ) -> Dict[str, Any]:
        now = self._clock()
        with self._lock:
            if not self._effective_hw_ready_locked():
                raise AlarmError(
                    "hardware_not_ready",
                    "Buzzer donanımı bağlı/doğrulanmış değil (Phase 3B); gerçek çıkış etkinleştirilmedi",
                    409,
                )
            if enforce_armed and not self._armed:
                raise AlarmError("alarm_disarmed", "Alarm sistemi kapalı", 409)
            if self._active:
                # Sure dolduysa ic durumu temizle
                if self._started_mono is not None and (now - self._started_mono) >= self._active_duration:
                    self._active = False
                    self._last_stop_mono = now
                else:
                    raise AlarmError("alarm_already_active", "Alarm zaten çalıyor", 409)
            if enforce_cooldown and self._last_stop_mono is not None:
                rem_cd = self._cooldown_seconds - (now - self._last_stop_mono)
                if rem_cd > 0:
                    raise AlarmError(
                        "cooldown_active",
                        f"Alarm bekleme süresinde ({int(rem_cd) + 1} sn kaldı)",
                        429,
                    )
            dur = self._duration_seconds if duration_seconds is None else float(duration_seconds)
            dur = max(1.0, min(self.max_duration_seconds, dur))
            dur_ms = int(round(dur * 1000.0))

        # Ag/donanim cagrisi kilit disinda yapilir (deadlock onleme)
        if self._transport_start is not None:
            try:
                self._transport_start(dur_ms, source)
            except AlarmError:
                raise
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._last_error = str(exc)
                raise AlarmError("transport_failed", f"Buzzer komutu cihaza iletilemedi: {exc}", 503) from None

        with self._lock:
            self._active = True
            self._active_source = source
            self._started_mono = self._clock()
            self._active_duration = dur
            self._last_trigger_at = self._wall_clock()
            self._last_error = None
            self._cancel_timer_locked()
            # Guvenli ust sure zamanlayicisi: istemci kapansa bile pasif duruma cekilir
            t = threading.Timer(dur, self._auto_stop_watchdog)
            t.daemon = True
            self._timer = t
            t.start()
        return self.status()

    def _auto_stop_watchdog(self) -> None:
        try:
            self.stop(reason="duration_expired")
        except Exception:  # noqa: BLE001
            log.exception("Alarm otomatik durdurma hatasi")

    def _cancel_timer_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def stop(self, *, reason: str = "manual") -> Dict[str, Any]:
        """Alarmi aninda durdurur ve cikisi pasif duruma ceker (her zaman guvenli)."""
        now = self._clock()
        call_hw = False
        with self._lock:
            self._cancel_timer_locked()
            if self._active:
                self._active = False
                self._last_stop_mono = now
                call_hw = self.hardware_enabled
            elif self.hardware_enabled and reason == "manual":
                call_hw = True
            self._active_source = None
            self._started_mono = None
            self._active_duration = 0.0

        if call_hw and self._transport_stop is not None:
            try:
                self._transport_stop()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._last_error = str(exc)
                log.warning("Buzzer durdurma komutu gonderilemedi: %s", exc)
        return self.status()

    def shutdown(self) -> None:
        with self._lock:
            self._armed = False
        self.stop(reason="shutdown")

    def status(self) -> Dict[str, Any]:
        now = self._clock()
        with self._lock:
            if self._active and self._started_mono is not None and (now - self._started_mono) >= self._active_duration:
                self._active = False
                self._active_source = None
                self._last_stop_mono = now
            rem = 0.0
            if self._active and self._started_mono is not None:
                rem = max(0.0, self._active_duration - (now - self._started_mono))
            cd_rem = 0.0
            if not self._active and self._last_stop_mono is not None:
                cd_rem = max(0.0, self._cooldown_seconds - (now - self._last_stop_mono))
            hw_ready = self._effective_hw_ready_locked()
            return {
                "hardware_enabled": hw_ready,
                "config_hardware_enabled": self.hardware_enabled,
                "device_hardware_enabled": self._device_hardware_enabled,
                "gpio": self.gpio,
                "armed": self._armed if hw_ready else False,
                "active": self._active,
                "active_source": self._active_source,
                "remaining_seconds": round(rem, 1),
                "cooldown_remaining_seconds": round(cd_rem, 1),
                "pir_alarm_enabled": self._pir_alarm_enabled,
                "yolo_alarm_enabled": self._yolo_alarm_enabled,
                "duration_seconds": self._duration_seconds,
                "max_duration_seconds": self.max_duration_seconds,
                "cooldown_seconds": self._cooldown_seconds,
                "last_trigger_at": (
                    self._last_trigger_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                    if self._last_trigger_at is not None
                    else None
                ),
                "last_error": self._last_error,
                "hardware_note": (
                    "Buzzer donanımı bağlı ve etkin."
                    if hw_ready
                    else "Buzzer donanımı henüz bağlı değil (Phase 3B). Model ve sürücü devresi doğrulanmadan GPIO14 çıkışı etkinleştirilmez."
                ),
            }
