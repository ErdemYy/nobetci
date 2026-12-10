"""OpenCV ile yerel Windows/Linux bilgisayar kamerasi (tekil yakalama kilidi + MSMF/DSHOW)."""
from __future__ import annotations

import logging
import sys
import threading
from typing import List, Optional, Set, Tuple

import cv2
import numpy as np

from .base import CameraError, CameraSource

log = logging.getLogger(__name__)

_WEBCAM_LOCK = threading.Lock()
_OPEN_INDICES: Set[int] = set()


class WebcamSource(CameraSource):
    def __init__(self, index: int = 0, width: int = 1280, height: int = 720) -> None:
        if index < 0:
            raise ValueError("kamera indeksi negatif olamaz")
        self.index = int(index)
        self.width = int(width)
        self.height = int(height)
        self.actual_width: int = 0
        self.actual_height: int = 0
        self.backend_name: str = ""
        self.name = f"webcam:{self.index}"
        self._cap: Optional[cv2.VideoCapture] = None
        self._holds_index: bool = False

    def _acquire_index(self) -> None:
        with _WEBCAM_LOCK:
            if self.index in _OPEN_INDICES:
                raise CameraError(
                    f"Yerel kamera (indeks {self.index}) zaten baska bir akis tarafindan kullaniliyor."
                )
            _OPEN_INDICES.add(self.index)
            self._holds_index = True

    def _release_index(self) -> None:
        with _WEBCAM_LOCK:
            if self._holds_index:
                _OPEN_INDICES.discard(self.index)
                self._holds_index = False

    def open(self) -> None:
        self.release()
        self._acquire_index()
        backends: List[Tuple[str, int]] = (
            [("MSMF", cv2.CAP_MSMF), ("DSHOW", cv2.CAP_DSHOW), ("ANY", cv2.CAP_ANY)]
            if sys.platform == "win32"
            else [("ANY", cv2.CAP_ANY)]
        )
        last_err = "Yerel kamera bulunamadı veya açılamadı"
        try:
            for bname, backend in backends:
                cap = cv2.VideoCapture(self.index, backend)
                if not cap.isOpened():
                    cap.release()
                    continue
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                # Ilk 1-3 karede gercek goruntu geldigini dogrula
                frame = None
                for _ in range(3):
                    ok, fr = cap.read()
                    if ok and fr is not None and fr.size > 0:
                        frame = fr
                        break
                if frame is not None:
                    self._cap = cap
                    self.actual_height, self.actual_width = int(frame.shape[0]), int(frame.shape[1])
                    self.backend_name = bname
                    log.info(
                        "Yerel kamera %d acildi (%s, gercek=%dx%d, hedef=%dx%d)",
                        self.index, bname, self.actual_width, self.actual_height, self.width, self.height,
                    )
                    return
                cap.release()
                last_err = f"Yerel kamera ({bname}) açıldı ancak görüntü alınamadı"
        except Exception:
            self._release_index()
            raise
        self._release_index()
        raise CameraError(
            f"{last_err} (indeks {self.index}). Windows Gizlilik > Kamera izinlerini ve bağlantıyı kontrol edin."
        )

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        if self._cap is None:
            return False, None
        try:
            ok, frame = self._cap.read()
        except cv2.error as exc:
            log.warning("Kamera okuma hatasi: %s", exc)
            return False, None
        if ok and frame is not None and frame.size > 0:
            self.actual_height, self.actual_width = int(frame.shape[0]), int(frame.shape[1])
            return True, frame
        return False, None

    def release(self) -> None:
        cap, self._cap = self._cap, None
        if cap is not None:
            try:
                cap.release()
            except cv2.error:
                pass
        self._release_index()

    def is_open(self) -> bool:
        return self._cap is not None and self._cap.isOpened()
