"""YOLO tabanli insan (COCO 'person', sinif 0) algilama."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import List, Sequence

import cv2
import numpy as np

log = logging.getLogger(__name__)

PERSON_CLASS_ID = 0


@dataclass(frozen=True)
class Detection:
    x1: int
    y1: int
    x2: int
    y2: int
    confidence: float


def parse_boxes(
    xyxy: Sequence[Sequence[float]],
    conf: Sequence[float],
    cls: Sequence[float],
    threshold: float,
    person_class_id: int = PERSON_CLASS_ID,
) -> List[Detection]:
    """Ham model ciktisini yalnizca 'person' ve esik ustu Detection listesine cevirir."""
    out: List[Detection] = []
    for box, c, k in zip(xyxy, conf, cls):
        if int(k) != person_class_id or float(c) < threshold:
            continue
        x1, y1, x2, y2 = (int(round(float(v))) for v in box)
        out.append(Detection(x1, y1, x2, y2, round(float(c), 4)))
    out.sort(key=lambda d: d.confidence, reverse=True)
    return out


def draw_detections(frame: np.ndarray, detections: Sequence[Detection]) -> np.ndarray:
    """Kareyi bozmadan bounding box + guven skoru cizilmis kopya dondurur."""
    out = frame.copy()
    color = (235, 130, 40)  # BGR: mavi ton
    for d in detections:
        cv2.rectangle(out, (d.x1, d.y1), (d.x2, d.y2), color, 2)
        label = f"person {d.confidence:.0%}"
        (tw, th), base = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        y0 = max(d.y1, th + base + 2)
        cv2.rectangle(out, (d.x1, y0 - th - base - 2), (d.x1 + tw + 6, y0), color, -1)
        cv2.putText(out, label, (d.x1 + 3, y0 - base), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (255, 255, 255), 1, cv2.LINE_AA)
    return out


class PersonDetector:
    def __init__(self, model_path: Path, conf_threshold: float = 0.5, imgsz: int = 416,
                 device: str = "cpu") -> None:
        self.model_path = Path(model_path)
        self.conf_threshold = conf_threshold
        self.imgsz = imgsz
        self.requested_device = device
        self.device = "cpu"
        self._model = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        import torch
        from ultralytics import YOLO  # agir import: gec yapilir

        cuda = torch.cuda.is_available()
        if self.requested_device == "cuda" and not cuda:
            log.warning("CUDA istendi ancak kullanilamiyor; CPU'ya dusuluyor")
        self.device = "cuda" if (cuda and self.requested_device in ("cuda", "auto")) else "cpu"
        self._model = YOLO(str(self.model_path))
        log.info("YOLO modeli yuklendi: %s (cihaz=%s)", self.model_path.name, self.device)

    def detect(self, frame: np.ndarray) -> List[Detection]:
        if self._model is None:
            raise RuntimeError("Model yuklenmedi")
        results = self._model.predict(
            frame, conf=self.conf_threshold, imgsz=self.imgsz, classes=[PERSON_CLASS_ID],
            device=self.device, verbose=False,
        )
        if not results:
            return []
        b = results[0].boxes
        return parse_boxes(b.xyxy.cpu().numpy(), b.conf.cpu().numpy(), b.cls.cpu().numpy(),
                           self.conf_threshold)
