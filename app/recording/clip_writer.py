"""Tek bir video klibini ayri is parcaciginda yazar (goruntu isleme hattini bloke etmez).

Zaman damgasi tabanli yeniden ornekleme: kapsayici sabit FPS ister, kamera ise degisken FPS
verir. Her cikis yuvasi (k / fps) icin zaman damgasi <= yuva olan EN SON kare yazilir; boylece
  * kamera hizliysa fazla kareler atilir (dropped),
  * yavassa onceki kare tekrarlanir (duplicated),
ve videonun suresi gercek sureyle ayni kalir (kareler FPS'e zorlanip sure bozulmaz).
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Deque, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from .codecs import CodecChoice, inspect_mp4, open_writer, verify_video

log = logging.getLogger(__name__)

COMPLETED, FAILED, INTERRUPTED = "COMPLETED", "FAILED", "INTERRUPTED"


class FrameResampler:
    def __init__(self, fps: float) -> None:
        self.fps = float(fps)
        self.t0: Optional[float] = None
        self.k = 0
        self._prev: Optional[np.ndarray] = None
        self._prev_seq = -1  # kare kimligi icin sayac (id() GC sonrasi yeniden kullanilir)
        self._seq = -1
        self._prev_ts = 0.0
        self.received = 0
        self.written = 0
        self._used: set = set()

    def _emit(self, out: List[np.ndarray]) -> None:
        out.append(self._prev)
        self._used.add(self._prev_seq)
        self.written += 1
        self.k += 1

    def feed(self, ts: float, frame: np.ndarray) -> List[np.ndarray]:
        out: List[np.ndarray] = []
        self.received += 1
        self._seq += 1
        if self.t0 is None:
            self.t0, self._prev, self._prev_ts, self._prev_seq = ts, frame, ts, self._seq
            return out
        while self.t0 + self.k / self.fps < ts:
            self._emit(out)
        self._prev, self._prev_ts, self._prev_seq = frame, ts, self._seq
        return out

    def flush(self) -> List[np.ndarray]:
        out: List[np.ndarray] = []
        if self._prev is None:
            return out
        while self.t0 + self.k / self.fps <= self._prev_ts or self.written == 0:
            self._emit(out)
        return out

    @property
    def duplicated(self) -> int:
        return self.written - len(self._used)

    @property
    def dropped(self) -> int:
        return max(0, self.received - len(self._used))


@dataclass
class ClipResult:
    status: str
    path: Path
    error: Optional[str]
    file_size: int
    frames_written: int
    frames_duplicated: int
    frames_dropped_resample: int
    frames_dropped_queue: int
    fps: float
    width: int
    height: int
    first_ts: Optional[float]
    last_ts: Optional[float]
    video_seconds: float
    real_seconds: float
    verified: bool
    browser_playable: bool
    codec: str


class ClipWriter:
    def __init__(self, path: Path, codec: CodecChoice, fps: float,
                 preroll: Sequence[Tuple[float, np.ndarray]], max_queue: int,
                 storage_guard: Callable[[], Tuple[bool, Optional[str]]],
                 on_done: Callable[[ClipResult], None],
                 writer_factory: Callable = open_writer,
                 verify_fn: Callable = verify_video,
                 guard_interval: float = 2.0, name: str = "clip") -> None:
        self.path = Path(path)
        self.codec = codec
        self.fps = float(fps)
        self._preroll = list(preroll)
        self._max_queue = max(1, int(max_queue))
        self._guard = storage_guard
        self._on_done = on_done
        self._writer_factory = writer_factory
        self._verify = verify_fn
        self._guard_interval = guard_interval
        self._queue: Deque[Tuple[float, np.ndarray]] = deque()
        self._cond = threading.Condition()
        self._closing = False
        self._interrupted = False
        self._reason: Optional[str] = None
        self.dropped_queue = 0
        self.state = "RECORDING"
        self._thread = threading.Thread(target=self._run, name=f"vg-{name}", daemon=True)
        self._resampler = FrameResampler(self.fps)
        self._vw: Optional[cv2.VideoWriter] = None
        self._size: Optional[Tuple[int, int]] = None
        self._first_ts: Optional[float] = None
        self._last_ts: Optional[float] = None
        self._error: Optional[str] = None
        self.start_ts = preroll[0][0] if preroll else None

    # ---- disaridan ----
    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread.start()

    def offer(self, ts: float, frame: np.ndarray) -> bool:
        """Bloke etmez. Kuyruk doluysa kareyi atar, sayar ve loglar (sinirsiz RAM buyumesi yok)."""
        with self._cond:
            if self._closing:
                return False
            if len(self._queue) >= self._max_queue:
                self.dropped_queue += 1
                if self.dropped_queue == 1 or self.dropped_queue % 100 == 0:
                    log.warning("Video kuyrugu dolu: kare atildi (toplam %d) - disk/yazici yavas",
                                self.dropped_queue)
                return False
            self._queue.append((ts, frame))
            self._cond.notify()
            return True

    def close(self, interrupted: bool = False, reason: Optional[str] = None) -> None:
        with self._cond:
            if self._closing:
                return
            self._closing = True
            self._interrupted = self._interrupted or interrupted  # onceki kesinti silinmez
            self._reason = self._reason or reason
            self._cond.notify_all()

    def join(self, timeout: Optional[float] = None) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    # ---- yazma ----
    def _write(self, frame: np.ndarray) -> None:
        if self._vw is None:
            h, w = frame.shape[:2]
            self._size = (w, h)
            self._vw = self._writer_factory(self.codec, self.path, self.fps, self._size)
            if not self._vw.isOpened():
                raise RuntimeError(f"video yazici acilamadi (codec={self.codec.name})")
        elif frame.shape[1] != self._size[0] or frame.shape[0] != self._size[1]:
            frame = cv2.resize(frame, self._size)
        self._vw.write(frame)

    def _feed(self, ts: float, frame: np.ndarray) -> None:
        if self._first_ts is None:
            self._first_ts = ts
        self._last_ts = ts
        for f in self._resampler.feed(ts, frame):
            self._write(f)

    def _run(self) -> None:
        last_guard = time.monotonic()
        try:
            for ts, f in self._preroll:
                self._feed(ts, f)
            self._preroll = []
            while True:
                with self._cond:
                    while not self._queue and not self._closing:
                        self._cond.wait(0.5)
                    if not self._queue and self._closing:
                        break
                    ts, f = self._queue.popleft()
                self._feed(ts, f)
                if time.monotonic() - last_guard >= self._guard_interval:
                    last_guard = time.monotonic()
                    ok, reason = self._guard()
                    if not ok:
                        with self._cond:
                            self._closing = True  # yeni kare kabul etme
                            self._interrupted, self._reason = True, f"Kayit durduruldu: {reason}"
                        log.error(self._reason)
                        break
            for f in self._resampler.flush():
                self._write(f)
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            log.exception("Klip yazma hatasi: %s", self.path.name)
        finally:
            self._finalize()

    def _finalize(self) -> None:
        self.state = "FINALIZING"
        try:
            if self._vw is not None:
                self._vw.release()
        except Exception as exc:  # noqa: BLE001
            self._error = self._error or f"release: {exc}"
        r = self._resampler
        size = self.path.stat().st_size if self.path.is_file() else 0
        verified = browser = False
        w, h = self._size or (0, 0)
        error = self._error
        if r.written == 0:
            error = error or "hic kare yazilamadi"
            if self.path.is_file():  # bizim urettigimiz bos/gecersiz dosya
                try:
                    self.path.unlink()
                except OSError:
                    pass
            size = 0
        else:
            v = self._verify(self.path, min_frames=max(1, r.written // 2))
            verified = bool(v["ok"])
            if not verified:
                error = error or f"video dogrulanamadi: {v['error']}"
            elif self.path.suffix == ".mp4":
                m = inspect_mp4(self.path)
                browser = bool(self.codec.browser_compatible and m["valid"] and m["video_codec"] == "avc1")
                if not m["valid"]:
                    verified, error = False, error or "gecerli MP4 yapisi yok"
        if not verified:
            status = FAILED
        elif self._error or self._interrupted:
            status = INTERRUPTED
            error = self._error or self._reason
        else:
            status = COMPLETED
        video_seconds = r.written / self.fps if self.fps else 0.0
        real = (self._last_ts - self._first_ts) if self._first_ts is not None else 0.0
        result = ClipResult(
            status=status, path=self.path, error=error, file_size=size, frames_written=r.written,
            frames_duplicated=r.duplicated, frames_dropped_resample=r.dropped,
            frames_dropped_queue=self.dropped_queue, fps=self.fps, width=w, height=h,
            first_ts=self._first_ts, last_ts=self._last_ts, video_seconds=round(video_seconds, 3),
            real_seconds=round(real, 3), verified=verified, browser_playable=browser,
            codec=self.codec.name)
        self.state = "DONE"
        try:
            self._on_done(result)
        except Exception:  # noqa: BLE001
            log.exception("Klip tamamlanma geri cagrisi hatasi")
