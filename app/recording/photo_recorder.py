"""Fotograf kaydi, dosya adlandirma, cooldown ve guvenli yol cozumleme."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import cv2
import numpy as np

from ..camera.color_correction import apply_color_correction

log = logging.getLogger(__name__)


class CooldownGate:
    """Iki kayit arasinda en az `cooldown` saniye bekletir (esik mantigindan bagimsiz)."""

    def __init__(self, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.cooldown = cooldown
        self._clock = clock
        self._last: Optional[float] = None
        self._prev: Optional[float] = None
        self._lock = threading.Lock()

    def try_acquire(self) -> bool:
        with self._lock:
            now = self._clock()
            if self._last is not None and now - self._last < self.cooldown:
                return False
            self._prev, self._last = self._last, now
            return True

    def rollback(self) -> None:
        """Kayit basarisiz olduysa cooldown'u geri al ki sonraki karede yeniden denensin."""
        with self._lock:
            self._last = self._prev


def resolve_safe_path(base: Path, relative: str) -> Optional[Path]:
    """`relative`, `base` icinde mevcut bir dosyaya cozuluyorsa onu, aksi halde None dondurur."""
    if not relative or "\x00" in relative:
        return None
    try:
        base_r = base.resolve()
        target = (base_r / relative).resolve()
        target.relative_to(base_r)
    except (ValueError, OSError):
        return None
    return target if target.is_file() else None


class PhotoRecorder:
    def __init__(self, recordings_dir: Path) -> None:
        self.recordings_dir = Path(recordings_dir)

    @staticmethod
    def build_relative_path(when_local: datetime) -> str:
        """YYYY-MM-DD/person_YYYY-MM-DD_HH-MM-SS_ffffff.jpg (daima '/' ayiracli)."""
        day = when_local.strftime("%Y-%m-%d")
        stamp = when_local.strftime("%Y-%m-%d_%H-%M-%S_%f")
        return f"{day}/person_{stamp}.jpg"

    def save(self, frame: np.ndarray, when_local: datetime) -> Optional[str]:
        """Kareyi kaydeder; basariliysa goreli yolu, hata olursa None dondurur (asla firlatmaz)."""
        rel = self.build_relative_path(when_local)
        target = self.recordings_dir / rel
        try:
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
            if not ok:
                raise ValueError("JPEG kodlama basarisiz")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(buf.tobytes())
            tmp.replace(target)
            return rel
        except Exception:  # noqa: BLE001 - kayit hatasi uygulamayi durdurmamali
            log.exception("Fotograf kaydedilemedi: %s", target)
            return None

    @staticmethod
    def build_manual_3mp_relative_paths(when_local: datetime, *, with_raw_copy: bool = False) -> tuple[str, Optional[str]]:
        """YYYY-MM-DD/manual_3mp_YYYY-MM-DD_HH-MM-SS_ffffff.jpg (+ opsiyonel *_raw.jpg)."""
        day = when_local.strftime("%Y-%m-%d")
        stamp = when_local.strftime("%Y-%m-%d_%H-%M-%S_%f")
        main = f"{day}/manual_3mp_{stamp}.jpg"
        raw = f"{day}/manual_3mp_{stamp}_raw.jpg" if with_raw_copy else None
        return main, raw

    def save_manual_3mp(
        self,
        raw_jpeg: bytes,
        when_local: datetime,
        *,
        color_correction: str = "off",
        expected_size: tuple[int, int] = (2048, 1536),
    ) -> Dict[str, Any]:
        """3 MP ham JPEG'i dogrular, tekrar sikistirmadan korur ve gerekirse renk duzeltilmis turevini uretir."""
        if not raw_jpeg or len(raw_jpeg) < 1024 or raw_jpeg[:2] != b"\xff\xd8" or raw_jpeg[-2:] != b"\xff\xd9":
            raise ValueError("Alinan 3 MP JPEG dosyasi gecerli degil (SOI/EOI eksik)")
        decoded = cv2.imdecode(np.frombuffer(raw_jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None or decoded.size == 0:
            raise ValueError("Alinan 3 MP JPEG dosyasi cozulemedi")
        height, width = int(decoded.shape[0]), int(decoded.shape[1])
        if (width, height) != expected_size:
            raise ValueError(
                f"Beklenen 3 MP cozunurluk {expected_size[0]}x{expected_size[1]}, alinan {width}x{height}"
            )

        use_cc = bool(color_correction and color_correction != "off")
        rel_main, rel_raw = self.build_manual_3mp_relative_paths(when_local, with_raw_copy=use_cc)
        main_target = self.recordings_dir / rel_main
        main_target.parent.mkdir(parents=True, exist_ok=True)

        if use_cc and rel_raw is not None:
            raw_target = self.recordings_dir / rel_raw
            raw_tmp = raw_target.with_suffix(".tmp")
            raw_tmp.write_bytes(raw_jpeg)
            raw_tmp.replace(raw_target)

            corrected = apply_color_correction(decoded, color_correction)
            ok, buf = cv2.imencode(".jpg", corrected, [cv2.IMWRITE_JPEG_QUALITY, 95])
            if not ok:
                raise ValueError("Renk duzeltilmis 3 MP JPEG kodlanamadi")
            main_bytes = buf.tobytes()
            main_tmp = main_target.with_suffix(".tmp")
            main_tmp.write_bytes(main_bytes)
            main_tmp.replace(main_target)
            return {
                "photo_path": rel_main,
                "raw_photo_path": rel_raw,
                "width": width,
                "height": height,
                "file_size": len(main_bytes),
                "raw_file_size": len(raw_jpeg),
            }

        # Renk duzeltme kapali: ham JPEG tekrar sikistirilmadan birebir saklanir
        main_tmp = main_target.with_suffix(".tmp")
        main_tmp.write_bytes(raw_jpeg)
        main_tmp.replace(main_target)
        return {
            "photo_path": rel_main,
            "raw_photo_path": None,
            "width": width,
            "height": height,
            "file_size": len(raw_jpeg),
            "raw_file_size": len(raw_jpeg),
        }
