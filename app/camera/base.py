"""Goruntu kaynagi soyutlamasi. Ileride ESP32CameraSource buradan turetilecek."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional, Tuple

import numpy as np


class CameraError(RuntimeError):
    """Kamera acilamadi veya okunamadi."""


class CameraSource(ABC):
    #: Veritabaninda ve arayuzde gosterilen kaynak adi
    name: str = "unknown"

    @abstractmethod
    def open(self) -> None:
        """Kaynagi ac. Basarisizsa CameraError firlat."""

    @abstractmethod
    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        """(basarili_mi, BGR kare) dondur. Istisna firlatmamali."""

    @abstractmethod
    def release(self) -> None:
        """Kaynagi birak. Birden fazla cagriya karsi guvenli olmali."""

    @abstractmethod
    def is_open(self) -> bool:
        ...
