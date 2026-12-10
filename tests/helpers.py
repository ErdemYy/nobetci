import time

import numpy as np

from app.camera.base import CameraError, CameraSource
from app.detection.person_detector import Detection


class FakeCamera(CameraSource):
    name = "fake:0"

    def __init__(self, fail_open=False, size=(160, 120)):
        self.size = size
        self.fail_open = fail_open
        self.opened = False
        self.released = 0
        self.fail_reads = False

    def open(self):
        if self.fail_open:
            raise CameraError("kamera bulunamadi")
        self.opened = True

    def read(self):
        if self.fail_reads or not self.opened:
            return False, None
        time.sleep(0.005)
        w, h = self.size
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        frame[:, : (int(time.time() * 40) % w)] = 180  # hareketli icerik: sikistirma gercekci olsun
        return True, frame

    def release(self):
        self.opened = False
        self.released += 1

    def is_open(self):
        return self.opened


class FakeDetector:
    device = "cpu"
    loaded = True

    def __init__(self, detections=None):
        self.detections = detections if detections is not None else [Detection(10, 10, 50, 90, 0.9)]

    def load(self):
        pass

    def detect(self, frame):
        return list(self.detections)


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False
