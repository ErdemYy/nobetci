"""Pre-event icin RAM uzerinde sinirli halka tampon.

Davranis (FPS degiskenligine karsi):
  * Tampon SURE bazlidir (kare sayisi degil): kamera 30, 15 veya 8 FPS verse de son
    `max_seconds` saniyelik gercek zaman tutulur.
  * Bellek ust siniri (`max_bytes`) ayrica uygulanir; asilirsa en eski kareler atilir
    ve `evicted_by_bytes` artar (pre-roll istenenden kisa kalabilir).
  * Kareler monotonic zaman damgasiyla saklanir; kopya alinmaz (referans tutulur).
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Any, Deque, Dict, List, Tuple

import numpy as np

Item = Tuple[float, np.ndarray]


class FrameRingBuffer:
    def __init__(self, max_seconds: float, max_bytes: int) -> None:
        self.max_seconds = float(max_seconds)
        self.max_bytes = int(max_bytes)
        self._items: Deque[Item] = deque()
        self._bytes = 0
        self._lock = threading.Lock()
        self.evicted_by_bytes = 0

    def push(self, ts: float, frame: np.ndarray) -> None:
        with self._lock:
            self._items.append((ts, frame))
            self._bytes += frame.nbytes
            while self._items and (ts - self._items[0][0] > self.max_seconds):
                self._bytes -= self._items.popleft()[1].nbytes
            while len(self._items) > 1 and self._bytes > self.max_bytes:
                self._bytes -= self._items.popleft()[1].nbytes
                self.evicted_by_bytes += 1

    def snapshot(self, since_ts: float) -> List[Item]:
        with self._lock:
            return [it for it in self._items if it[0] >= since_ts]

    def last_ts(self) -> float:
        with self._lock:
            return self._items[-1][0] if self._items else float("-inf")

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def fps(self, window: float = 3.0) -> float:
        """Son `window` saniyedeki gercek kare hizi (yeterli veri yoksa 0)."""
        with self._lock:
            if len(self._items) < 2:
                return 0.0
            end = self._items[-1][0]
            pts = [t for t, _ in self._items if end - t <= window]
        if len(pts) < 2 or pts[-1] - pts[0] <= 0:
            return 0.0
        return (len(pts) - 1) / (pts[-1] - pts[0])

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            n = len(self._items)
            span = (self._items[-1][0] - self._items[0][0]) if n > 1 else 0.0
            return {"frames": n, "bytes": self._bytes, "seconds": round(span, 2),
                    "max_bytes": self.max_bytes, "max_seconds": self.max_seconds,
                    "evicted_by_bytes": self.evicted_by_bytes}
