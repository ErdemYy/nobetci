"""Istege bagli, geri alinabilir yazilimsal renk duzeltme (varsayilan: 'off').

Gerçek donanimda OV5640 ISP/AWB/LENC/IR-cut dogrulamasi tamamlanmadan kalici olarak
etkinlestirilmez; yalnizca VG_COLOR_CORRECTION ile acikca secildiginde uygulanir.
"""
from __future__ import annotations

from typing import Tuple

import cv2
import numpy as np

COLOR_CORRECTION_MODES: Tuple[str, ...] = (
    "off",
    "grayworld",
    "spatial_wb",
    "spatial_wb_soft",
)


def _unclipped_grayworld(bgr: np.ndarray, clip_thresh: int = 240) -> np.ndarray:
    f = bgr.astype(np.float32)
    mask = np.max(bgr, axis=2) < clip_thresh
    if int(mask.sum()) < 100:
        bm = float(max(f[:, :, 0].mean(), 1.0))
        gm = float(max(f[:, :, 1].mean(), 1.0))
        rm = float(max(f[:, :, 2].mean(), 1.0))
    else:
        bm = float(max(f[:, :, 0][mask].mean(), 1.0))
        gm = float(max(f[:, :, 1][mask].mean(), 1.0))
        rm = float(max(f[:, :, 2][mask].mean(), 1.0))
    out = np.empty_like(f)
    out[:, :, 0] = np.clip(f[:, :, 0] * (gm / bm), 0.0, 255.0)
    out[:, :, 1] = f[:, :, 1]
    out[:, :, 2] = np.clip(f[:, :, 2] * (gm / rm), 0.0, 255.0)
    return out.astype(np.uint8)


def _spatial_flatfield_wb(
    bgr: np.ndarray, gain_bounds: Tuple[float, float] = (0.55, 1.35)
) -> np.ndarray:
    """Hizli 1/4 olcekli lokal aydinlatma haritasiyla uzamsal duz-alan beyaz dengesi."""
    h, w = bgr.shape[:2]
    sw, sh = max(16, w // 4), max(12, h // 4)
    small = cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32)
    sigma = max(sw, sh) / 6.0
    b_loc = cv2.GaussianBlur(small[:, :, 0], (0, 0), sigmaX=sigma, sigmaY=sigma)
    g_loc = cv2.GaussianBlur(small[:, :, 1], (0, 0), sigmaX=sigma, sigmaY=sigma)
    r_loc = cv2.GaussianBlur(small[:, :, 2], (0, 0), sigmaX=sigma, sigmaY=sigma)
    lo, hi = gain_bounds
    kb_s = np.clip(g_loc / np.maximum(b_loc, 1.0), lo, hi)
    kr_s = np.clip(g_loc / np.maximum(r_loc, 1.0), lo, hi)
    kb = cv2.resize(kb_s, (w, h), interpolation=cv2.INTER_LINEAR)
    kr = cv2.resize(kr_s, (w, h), interpolation=cv2.INTER_LINEAR)
    f = bgr.astype(np.float32)
    out = np.empty_like(f)
    out[:, :, 0] = np.clip(f[:, :, 0] * kb, 0.0, 255.0)
    out[:, :, 1] = f[:, :, 1]
    out[:, :, 2] = np.clip(f[:, :, 2] * kr, 0.0, 255.0)
    return out.astype(np.uint8)


def _scale_hsv_saturation(bgr: np.ndarray, factor: float) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * factor, 0.0, 255.0)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)


def apply_color_correction(frame: np.ndarray, mode: str = "off") -> np.ndarray:
    """Secilen moda gore kareye geri alinabilir yazilimsal renk duzeltme uygular."""
    if mode == "off" or not mode:
        return frame
    if mode == "grayworld":
        return _unclipped_grayworld(frame)
    if mode == "spatial_wb":
        return _spatial_flatfield_wb(frame)
    if mode == "spatial_wb_soft":
        return _scale_hsv_saturation(_spatial_flatfield_wb(frame), 0.80)
    raise ValueError(f"Gecersiz renk duzeltme modu: {mode!r}")
