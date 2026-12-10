"""Phase 2I: geri alinabilir yazilimsal renk duzeltme modulu birim testleri (cevrimdisi)."""
from __future__ import annotations

import time

import cv2
import numpy as np
import pytest

from app.camera.base import CameraError
from app.camera.color_correction import COLOR_CORRECTION_MODES, apply_color_correction
from app.camera.esp32 import ESP32CameraSource
from app.config import Config, ConfigError


def _synthetic_pink_vga() -> np.ndarray:
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:, :320] = (235, 145, 195)       # sol: guclu pembe/mor
    img[:240, 320:] = (100, 88, 102)     # sag-ust: daha notr
    img[240:, 320:] = (140, 92, 125)     # sag-alt: orta mor
    return img


def test_config_default_color_correction_is_off():
    cfg = Config()
    assert cfg.color_correction == "off"
    assert Config.from_env({}).color_correction == "off"


def test_config_accepts_valid_and_rejects_invalid_color_correction():
    for mode in COLOR_CORRECTION_MODES:
        assert Config(color_correction=mode).color_correction == mode
    with pytest.raises(ConfigError):
        Config(color_correction="unknown_mode")


def test_apply_color_correction_off_returns_unchanged():
    img = _synthetic_pink_vga()
    out = apply_color_correction(img, "off")
    assert out is img


def test_apply_color_correction_modes_and_speed():
    img = _synthetic_pink_vga()
    orig = img.copy()
    for mode in ("grayworld", "spatial_wb", "spatial_wb_soft"):
        t0 = time.perf_counter()
        out = apply_color_correction(img, mode)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert out.shape == img.shape and out.dtype == np.uint8
        assert np.array_equal(img, orig), "girdi karesi bozulmamali"
        assert elapsed_ms < 250.0
    # spatial_wb_soft: TR kadrani global grayworld gibi asiri yesile dusmez
    gw = apply_color_correction(img, "grayworld")
    sp = apply_color_correction(img, "spatial_wb_soft")
    gw_tr_bg = gw[:240, 320:, 0].mean() / gw[:240, 320:, 1].mean()
    sp_tr_bg = sp[:240, 320:, 0].mean() / sp[:240, 320:, 1].mean()
    assert sp_tr_bg > gw_tr_bg + 0.10


def test_esp32_source_decode_respects_color_correction():
    img = _synthetic_pink_vga()
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    assert ok
    jpeg = buf.tobytes()

    src_off = ESP32CameraSource("http://127.0.0.1:81/stream", color_correction="off")
    src_sp = ESP32CameraSource("http://127.0.0.1:81/stream", color_correction="spatial_wb_soft")
    f_off = src_off._decode(jpeg)
    f_sp = src_sp._decode(jpeg)
    assert f_off is not None and f_sp is not None
    # Pembe baskinlik (B/G) spatial_wb_soft ile belirgin dusmeli
    assert (f_sp[:, :, 0].mean() / f_sp[:, :, 1].mean()) < (f_off[:, :, 0].mean() / f_off[:, :, 1].mean()) - 0.25

    with pytest.raises(CameraError):
        ESP32CameraSource("http://127.0.0.1:81/stream", color_correction="bad")
