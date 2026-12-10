"""Depolama izleme: kayit klasoru boyutu ve disk bos alani sinirlari. Hicbir seyi silmez."""
from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

GB = 1024 ** 3


class StorageMonitor:
    def __init__(self, recordings_dir: Path, max_bytes: int, min_free_bytes: int,
                 usage_fn: Callable[[Path], Any] = shutil.disk_usage,
                 clock: Callable[[], float] = time.monotonic, cache_seconds: float = 5.0) -> None:
        self.recordings_dir = Path(recordings_dir)
        self.max_bytes = int(max_bytes)
        self.min_free_bytes = int(min_free_bytes)
        self._usage_fn = usage_fn
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._scan: Optional[Tuple[float, int, int]] = None  # (zaman, bayt, dosya sayisi)

    def invalidate(self) -> None:
        with self._lock:
            self._scan = None

    def _scan_dir(self) -> Tuple[int, int]:
        now = self._clock()
        with self._lock:
            if self._scan and now - self._scan[0] < self._cache_seconds:
                return self._scan[1], self._scan[2]
        total = files = 0
        for dp, _dirs, names in os.walk(self.recordings_dir):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(dp, n))
                    files += 1
                except OSError:
                    pass
        with self._lock:
            self._scan = (now, total, files)
        return total, files

    def snapshot(self) -> Dict[str, Any]:
        used, files = self._scan_dir()
        try:
            self.recordings_dir.mkdir(parents=True, exist_ok=True)
            du = self._usage_fn(self.recordings_dir)
            free, total = int(du.free), int(du.total)
        except OSError:
            free = total = 0
        ok, reason = self._evaluate(used, free)
        return {
            "recordings_bytes": used,
            "recordings_files": files,
            "max_bytes": self.max_bytes,
            "percent_of_limit": round(100.0 * used / self.max_bytes, 1) if self.max_bytes else 0.0,
            "disk_free_bytes": free,
            "disk_total_bytes": total,
            "min_free_bytes": self.min_free_bytes,
            "can_record": ok,
            "blocked_reason": reason,
            "auto_delete": False,
        }

    def _evaluate(self, used: int, free: int) -> Tuple[bool, Optional[str]]:
        if free < self.min_free_bytes:
            return False, (f"Disk boş alanı yetersiz: {free / GB:.2f} GB kaldı "
                           f"(en az {self.min_free_bytes / GB:.2f} GB gerekli)")
        if used >= self.max_bytes:
            return False, (f"Kayıt depolama sınırı doldu: {used / GB:.2f} GB / "
                           f"{self.max_bytes / GB:.2f} GB. Eski kayıtları elle silin veya sınırı artırın")
        return True, None

    def can_record(self, fresh: bool = False) -> Tuple[bool, Optional[str]]:
        if fresh:
            self.invalidate()
        snap = self.snapshot()
        return snap["can_record"], snap["blocked_reason"]
