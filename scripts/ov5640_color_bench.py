"""OV5640 renk duzeltme ve AWB/LENC/doygunluk karsilastirma araci.

Iki calisma modu vardir:
  1) --offline (varsayilan, donanim/ag KULLANMAZ):
     Daha once kaydedilmis ham JPEG ornekleri uzerinde farkli yazilimsal renk
     duzeltme yaklasimlarini nicel metriklerle (global R/G, B/G, mavi kanal
     kirpilma orani, 4-kadran uzamsal renk yayilimi) karsilastirir ve yan yana
     karsilastirma gorselleri uretir.
  2) --live --confirm-hardware-safe (YALNIZCA donanim guvenlik kontrolleri
     tamamlandiktan sonra acik onay ile kullanilir):
     ESP32-CAM'in token korumali GET /sensor ve GET /capture uc noktalari
     uzerinden AWB, LENC ve doygunluk kombinasyonlarini kontrollu sekilde
     test eder ve islem sonunda varsayilan ayarlari geri yukler.

Guvenlik:
  - .env icindeki VG_ESP32_TOKEN hicbir zaman terminale, loglara veya rapor
    dosyalarina yazdirilmaz.
  - --live modu, --confirm-hardware-safe bayragi olmadan calismaz.
"""
from __future__ import annotations

import argparse
import csv
import http.client
import json
import os
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy as np


@dataclass(frozen=True)
class LiveTestStep:
    name: str
    params: Tuple[Tuple[str, int], ...]
    note: str


# Phase 2H kontrollu donanim test matrisi (tekrar flash gerektirmeden GET /sensor ile)
LIVE_TEST_MATRIX: Tuple[LiveTestStep, ...] = (
    LiveTestStep("00_baseline", (), "Mevcut baslangic durumu ve OV5640 register okumasi"),
    LiveTestStep("01_colorbar_on", (("colorbar", 1),), "Dijital ISP->JPEG renk dogrulamasi"),
    LiveTestStep("02_colorbar_off", (("colorbar", 0),), "Colorbar kapatilip normal goruntuye donus"),
    LiveTestStep(
        "03_lenc_off_auto_wb",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 0), ("saturation", 0)),
        "Tablosuz LENC kapali + Auto AWB",
    ),
    LiveTestStep(
        "04_lenc_on_auto_wb",
        (("lenc", 1), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 0), ("saturation", 0)),
        "LENC acik + Auto AWB (karsilastirma)",
    ),
    LiveTestStep(
        "05_wb_sunny_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 1), ("saturation", 0)),
        "LENC kapali + WB Sunny (1)",
    ),
    LiveTestStep(
        "06_wb_cloudy_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 2), ("saturation", 0)),
        "LENC kapali + WB Cloudy (2)",
    ),
    LiveTestStep(
        "07_wb_office_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 3), ("saturation", 0)),
        "LENC kapali + WB Office (3)",
    ),
    LiveTestStep(
        "08_wb_home_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 4), ("saturation", 0)),
        "LENC kapali + WB Home (4)",
    ),
    LiveTestStep(
        "09_awb_off_raw",
        (("lenc", 0), ("whitebal", 0), ("saturation", 0)),
        "ISP AWB kapali ham sensor egilimi",
    ),
    LiveTestStep(
        "10_sat_m1_auto_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 0), ("saturation", -1)),
        "LENC kapali + Auto AWB + Saturation -1",
    ),
    LiveTestStep(
        "11_sat_m2_auto_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 0), ("saturation", -2)),
        "LENC kapali + Auto AWB + Saturation -2",
    ),
    LiveTestStep(
        "12_sat_m2_sunny_lenc0",
        (("lenc", 0), ("whitebal", 1), ("awb_gain", 1), ("wb_mode", 1), ("saturation", -2)),
        "LENC kapali + WB Sunny + Saturation -2",
    ),
)

LIVE_SAFE_RESTORE_PARAMS: Tuple[Tuple[str, int], ...] = (
    ("colorbar", 0),
    ("special_effect", 0),
    ("whitebal", 1),
    ("awb_gain", 1),
    ("wb_mode", 0),
    ("lenc", 1),
    ("saturation", 0),
    ("brightness", 0),
    ("contrast", 0),
)

# firmware/esp32cam/esp32cam.ino handleSensor() icinde dogrulanmis izinli araliklar
SENSOR_PARAM_BOUNDS: Mapping[str, Tuple[int, int]] = {
    "whitebal": (0, 1),
    "awb_gain": (0, 1),
    "wb_mode": (0, 4),
    "saturation": (-4, 4),
    "brightness": (-3, 3),
    "contrast": (-3, 3),
    "ae_level": (-5, 5),
    "aec": (0, 1),
    "aec2": (0, 1),
    "agc": (0, 1),
    "bpc": (0, 1),
    "wpc": (0, 1),
    "raw_gma": (0, 1),
    "lenc": (0, 1),
    "special_effect": (0, 6),
    "colorbar": (0, 1),
}


def validate_sensor_params(params: Sequence[Tuple[str, int]]) -> None:
    """Tum sorgu parametrelerinin OV5640 firmware sinirlarina uydugunu dogrular."""
    for key, val in params:
        if key not in SENSOR_PARAM_BOUNDS:
            raise ValueError(f"Desteklenmeyen sensor parametresi: {key}")
        lo, hi = SENSOR_PARAM_BOUNDS[key]
        if not (lo <= int(val) <= hi):
            raise ValueError(f"{key}={val} gecerli aralik disinda ({lo}..{hi})")


def _adjust_hsv_saturation(bgr: np.ndarray, factor: float) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * factor, 0.0, 255.0)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)


def apply_raw(bgr: np.ndarray) -> np.ndarray:
    return bgr.copy()


def apply_global_grayworld(bgr: np.ndarray) -> np.ndarray:
    f = bgr.astype(np.float32)
    b, g, r = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    gm = float(max(g.mean(), 1.0))
    kb = gm / float(max(b.mean(), 1.0))
    kr = gm / float(max(r.mean(), 1.0))
    out = np.empty_like(f)
    out[:, :, 0] = np.clip(b * kb, 0.0, 255.0)
    out[:, :, 1] = g
    out[:, :, 2] = np.clip(r * kr, 0.0, 255.0)
    return out.astype(np.uint8)


def apply_unclipped_grayworld(bgr: np.ndarray, clip_thresh: int = 240) -> np.ndarray:
    f = bgr.astype(np.float32)
    mask = np.max(bgr, axis=2) < clip_thresh
    if mask.sum() < 100:
        return apply_global_grayworld(bgr)
    bm = float(max(f[:, :, 0][mask].mean(), 1.0))
    gm = float(max(f[:, :, 1][mask].mean(), 1.0))
    rm = float(max(f[:, :, 2][mask].mean(), 1.0))
    out = np.empty_like(f)
    out[:, :, 0] = np.clip(f[:, :, 0] * (gm / bm), 0.0, 255.0)
    out[:, :, 1] = f[:, :, 1]
    out[:, :, 2] = np.clip(f[:, :, 2] * (gm / rm), 0.0, 255.0)
    return out.astype(np.uint8)


def apply_global_wb_sat_m25(bgr: np.ndarray) -> np.ndarray:
    return _adjust_hsv_saturation(apply_unclipped_grayworld(bgr), 0.75)


def apply_tr_reference_wb(bgr: np.ndarray) -> np.ndarray:
    """Sag-ust (TR) kadrani referans alarak global WB uygular (sol mor pus etkisini dislar)."""
    h, w = bgr.shape[:2]
    tr = bgr[: h // 2, w // 2 :].astype(np.float32)
    bm = float(max(tr[:, :, 0].mean(), 1.0))
    gm = float(max(tr[:, :, 1].mean(), 1.0))
    rm = float(max(tr[:, :, 2].mean(), 1.0))
    f = bgr.astype(np.float32)
    out = np.empty_like(f)
    out[:, :, 0] = np.clip(f[:, :, 0] * (gm / bm), 0.0, 255.0)
    out[:, :, 1] = f[:, :, 1]
    out[:, :, 2] = np.clip(f[:, :, 2] * (gm / rm), 0.0, 255.0)
    return out.astype(np.uint8)


def apply_spatial_flatfield_wb(bgr: np.ndarray, gain_bounds: Tuple[float, float] = (0.55, 1.35)) -> np.ndarray:
    """Genis cekirdekli Gaussian lokal renk haritasiyla uzamsal beyaz dengesi (flat-field).

    Tek bir global WB'nin sol-sag asimetrisini duzeltemedigi bolgelerde ne olcude
    iyilesme saglanabilecegini ve kirpilmis piksellerdeki siniri olcmek icin kullanilir.
    """
    h, w = bgr.shape[:2]
    f = bgr.astype(np.float32)
    sigma = max(w, h) / 6.0
    b_loc = cv2.GaussianBlur(f[:, :, 0], (0, 0), sigmaX=sigma, sigmaY=sigma)
    g_loc = cv2.GaussianBlur(f[:, :, 1], (0, 0), sigmaX=sigma, sigmaY=sigma)
    r_loc = cv2.GaussianBlur(f[:, :, 2], (0, 0), sigmaX=sigma, sigmaY=sigma)
    lo, hi = gain_bounds
    kb = np.clip(g_loc / np.maximum(b_loc, 1.0), lo, hi)
    kr = np.clip(g_loc / np.maximum(r_loc, 1.0), lo, hi)
    out = np.empty_like(f)
    out[:, :, 0] = np.clip(f[:, :, 0] * kb, 0.0, 255.0)
    out[:, :, 1] = f[:, :, 1]
    out[:, :, 2] = np.clip(f[:, :, 2] * kr, 0.0, 255.0)
    return out.astype(np.uint8)


def apply_spatial_wb_sat_m20(bgr: np.ndarray) -> np.ndarray:
    return _adjust_hsv_saturation(apply_spatial_flatfield_wb(bgr), 0.80)


OFFLINE_METHODS: Tuple[Tuple[str, str, Callable[[np.ndarray], np.ndarray]], ...] = (
    ("00_raw", "Ham JPEG", apply_raw),
    ("01_global_grayworld", "Global Gray-World WB", apply_global_grayworld),
    ("02_unclipped_grayworld", "Kirpilmamis Global WB", apply_unclipped_grayworld),
    ("03_global_wb_sat_m25", "Global WB + Doygunluk -25%", apply_global_wb_sat_m25),
    ("04_tr_ref_wb", "Sag-Ust (TR) Referans WB", apply_tr_reference_wb),
    ("05_spatial_flatfield_wb", "Bolgesel Flat-Field WB", apply_spatial_flatfield_wb),
    ("06_spatial_wb_sat_m20", "Bolgesel WB + Doygunluk -20%", apply_spatial_wb_sat_m20),
)


def analyze_image(bgr: np.ndarray) -> Dict[str, object]:
    """Goruntu uzerinden global ve 4-kadran renk, kirpilma ve uzamsal yayilim metrikleri uretir."""
    h, w = bgr.shape[:2]
    b = bgr[:, :, 0].astype(np.float64)
    g = bgr[:, :, 1].astype(np.float64)
    r = bgr[:, :, 2].astype(np.float64)

    rm, gm, bm = float(r.mean()), float(g.mean()), float(b.mean())
    rg = rm / max(gm, 1.0)
    bg = bm / max(gm, 1.0)
    chroma_err = abs(rg - 1.0) + abs(bg - 1.0)

    quads: Dict[str, Dict[str, float]] = {}
    slices = {
        "TL": (slice(0, h // 2), slice(0, w // 2)),
        "TR": (slice(0, h // 2), slice(w // 2, w)),
        "BL": (slice(h // 2, h), slice(0, w // 2)),
        "BR": (slice(h // 2, h), slice(w // 2, w)),
    }
    for name, sl in slices.items():
        rq, gq, bq = r[sl], g[sl], b[sl]
        rqm, gqm, bqm = float(rq.mean()), float(gq.mean()), float(bq.mean())
        quads[name] = {
            "r": round(rqm, 2),
            "g": round(gqm, 2),
            "b": round(bqm, 2),
            "rg": round(rqm / max(gqm, 1.0), 3),
            "bg": round(bqm / max(gqm, 1.0), 3),
            "y": round(0.299 * rqm + 0.587 * gqm + 0.114 * bqm, 1),
            "b_clip_pct": round(float((bq >= 250.0).mean() * 100.0), 2),
        }

    rg_vals = [q["rg"] for q in quads.values()]
    bg_vals = [q["bg"] for q in quads.values()]
    return {
        "width": int(w),
        "height": int(h),
        "r_mean": round(rm, 2),
        "g_mean": round(gm, 2),
        "b_mean": round(bm, 2),
        "rg": round(rg, 3),
        "bg": round(bg, 3),
        "chroma_error": round(chroma_err, 3),
        "r_clip_pct": round(float((r >= 250.0).mean() * 100.0), 2),
        "g_clip_pct": round(float((g >= 250.0).mean() * 100.0), 2),
        "b_clip_pct": round(float((b >= 250.0).mean() * 100.0), 2),
        "spatial_rg_spread": round(max(rg_vals) - min(rg_vals), 3),
        "spatial_bg_spread": round(max(bg_vals) - min(bg_vals), 3),
        "quadrants": quads,
    }


def build_contact_sheet(tiles: Sequence[Tuple[str, np.ndarray, Dict[str, object]]], cols: int = 4) -> np.ndarray:
    """Karsilastirma karelerini etiketli bir tablo goruntusu olarak birlestirir."""
    tw, th = 320, 240
    banner_h = 34
    cell_h = th + banner_h
    rows = (len(tiles) + cols - 1) // cols
    canvas = np.full((rows * cell_h, cols * tw, 3), 24, dtype=np.uint8)
    for idx, (label, img, m) in enumerate(tiles):
        r_idx, c_idx = divmod(idx, cols)
        y0, x0 = r_idx * cell_h, c_idx * tw
        resized = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        canvas[y0 + banner_h : y0 + cell_h, x0 : x0 + tw] = resized
        line1 = label[:34]
        line2 = f"R/G={m['rg']:.2f} B/G={m['bg']:.2f} spB={m['spatial_bg_spread']:.2f} clpB={m['b_clip_pct']:.1f}%"
        cv2.putText(canvas, line1, (x0 + 6, y0 + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (240, 240, 240), 1, cv2.LINE_AA)
        cv2.putText(canvas, line2, (x0 + 6, y0 + 29), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (180, 220, 255), 1, cv2.LINE_AA)
    return canvas


def run_offline(inputs: Sequence[Path], out_dir: Path) -> Dict[str, object]:
    out_dir.mkdir(parents=True, exist_ok=True)
    report: Dict[str, object] = {"mode": "offline", "images": []}
    csv_rows: List[Dict[str, object]] = []

    for src in inputs:
        bgr = cv2.imread(str(src))
        if bgr is None:
            raise FileNotFoundError(f"Gorsel okunamadi: {src}")
        stem = src.stem
        img_entry: Dict[str, object] = {"file": str(src), "methods": []}
        tiles: List[Tuple[str, np.ndarray, Dict[str, object]]] = []

        for key, label, fn in OFFLINE_METHODS:
            out_img = fn(bgr)
            metrics = analyze_image(out_img)
            tiles.append((f"{key}: {label}", out_img, metrics))
            img_entry["methods"].append({"method": key, "label": label, "metrics": metrics})
            q = metrics["quadrants"]
            csv_rows.append(
                {
                    "image": src.name,
                    "method": key,
                    "rg": metrics["rg"],
                    "bg": metrics["bg"],
                    "chroma_error": metrics["chroma_error"],
                    "b_clip_pct": metrics["b_clip_pct"],
                    "spatial_rg_spread": metrics["spatial_rg_spread"],
                    "spatial_bg_spread": metrics["spatial_bg_spread"],
                    "tl_bg": q["TL"]["bg"],
                    "tr_bg": q["TR"]["bg"],
                    "bl_bg": q["BL"]["bg"],
                    "br_bg": q["BR"]["bg"],
                    "bl_b_clip_pct": q["BL"]["b_clip_pct"],
                    "tr_b_clip_pct": q["TR"]["b_clip_pct"],
                }
            )

        sheet = build_contact_sheet(tiles, cols=4)
        sheet_path = out_dir / f"{stem}_comparison.jpg"
        cv2.imwrite(str(sheet_path), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
        img_entry["contact_sheet"] = str(sheet_path)
        report["images"].append(img_entry)

    json_path = out_dir / "offline_summary.json"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    csv_path = out_dir / "offline_summary.csv"
    if csv_rows:
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(csv_rows[0].keys()))
            writer.writeheader()
            writer.writerows(csv_rows)

    return report


def load_esp32_env(env_path: Path) -> Tuple[str, str]:
    """Yerel .env dosyasindan base URL ve token okur; gizli degerleri asla yazdirmaz."""
    url_raw = os.environ.get("VG_ESP32_URL", "").strip()
    token = os.environ.get("VG_ESP32_TOKEN", "").strip()
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.split("#", 1)[0].strip().strip("\"'")
            if k == "VG_ESP32_URL" and not url_raw:
                url_raw = v
            elif k == "VG_ESP32_TOKEN" and not token:
                token = v
    if not url_raw or not token:
        raise RuntimeError(".env icinde VG_ESP32_URL veya VG_ESP32_TOKEN bulunamadi")
    parsed = urllib.parse.urlparse(url_raw)
    if parsed.scheme != "http" or not parsed.netloc:
        raise RuntimeError("Gecersiz VG_ESP32_URL bicimi")
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    return base_url, token


def _http_get(url: str, token: str, timeout: float = 8.0, retries: int = 3) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or 80
    path = parsed.path + (("?" + parsed.query) if parsed.query else "")
    last_exc: Optional[Exception] = None
    for attempt in range(retries):
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request("GET", path, headers={"X-VG-Token": token, "Connection": "close"})
            resp = conn.getresponse()
            body = resp.read()
            status = resp.status
            conn.close()
            if status == 200:
                return body
            last_exc = RuntimeError(f"HTTP {status}: {body[:120]!r}")
            if status in (401, 403, 503) and attempt + 1 < retries:
                time.sleep(0.2)
                continue
            raise last_exc
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            if attempt + 1 < retries:
                time.sleep(0.25)
                continue
            raise
    raise RuntimeError(f"HTTP istegi basarisiz: {last_exc}")


def run_live(
    base_url: str,
    token: str,
    out_dir: Path,
    matrix: Sequence[LiveTestStep] = LIVE_TEST_MATRIX,
    settle_seconds: float = 0.5,
) -> Dict[str, object]:
    """Canli ESP32-CAM uzerinde kontrollu AWB/LENC/doygunluk test matrisini calistirir."""
    for step in matrix:
        validate_sensor_params(step.params)
    validate_sensor_params(LIVE_SAFE_RESTORE_PARAMS)

    out_dir.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, object]] = []
    tiles: List[Tuple[str, np.ndarray, Dict[str, object]]] = []

    try:
        for step in matrix:
            qs = urllib.parse.urlencode(step.params)
            sensor_url = f"{base_url}/sensor" + (f"?{qs}" if qs else "")
            sensor_json = json.loads(_http_get(sensor_url, token).decode("utf-8"))
            if settle_seconds > 0:
                time.sleep(settle_seconds)
            jpg_bytes = _http_get(f"{base_url}/capture", token)
            jpg_path = out_dir / f"{step.name}.jpg"
            jpg_path.write_bytes(jpg_bytes)
            arr = np.frombuffer(jpg_bytes, dtype=np.uint8)
            bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if bgr is None:
                raise RuntimeError(f"JPEG cozulemedi: {step.name}")
            metrics = analyze_image(bgr)
            tiles.append((step.name, bgr, metrics))
            results.append(
                {
                    "step": step.name,
                    "note": step.note,
                    "params": dict(step.params),
                    "sensor": sensor_json,
                    "metrics": metrics,
                    "file": str(jpg_path),
                }
            )
    finally:
        # Donanim testinden cikarken her durumda varsayilan guvenli ayarlari geri yukle
        restore_qs = urllib.parse.urlencode(LIVE_SAFE_RESTORE_PARAMS)
        try:
            _http_get(f"{base_url}/sensor?{restore_qs}", token)
        except Exception:  # noqa: BLE001
            pass

    sheet_path = out_dir / "live_comparison.jpg"
    if tiles:
        cv2.imwrite(str(sheet_path), build_contact_sheet(tiles, cols=4), [cv2.IMWRITE_JPEG_QUALITY, 90])

    report = {"mode": "live", "steps": results, "contact_sheet": str(sheet_path)}
    (out_dir / "live_summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="OV5640 renk duzeltme ve AWB/LENC/doygunluk test araci")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="Kayitli JPEG ornekleri uzerinde cevrimdisi karsilastirma")
    mode.add_argument("--live", action="store_true", help="Canli ESP32-CAM uzerinde kontrollu /sensor testi")
    parser.add_argument(
        "--confirm-hardware-safe",
        action="store_true",
        help="--live modu icin zorunlu guvenlik kilidi (donanim termal kontrolu tamamlandigini teyit eder)",
    )
    parser.add_argument(
        "--inputs",
        nargs="+",
        default=["tools/diag_raw_capture.jpg", "tools/test_pipeline_live.jpg"],
        help="Cevrimdisi test edilecek ham JPEG dosyalari",
    )
    parser.add_argument("--out", default="tools/offline_color_eval", help="Cikti klasoru")
    parser.add_argument("--env", default=".env", help="Canli modda okunacak .env dosyasi")
    args = parser.parse_args(argv)

    if args.live:
        if not args.confirm_hardware_safe:
            parser.error(
                "--live modu guvenlik kilidi gerektirir: donanim isi/besleme kontrolu tamamlanmadan "
                "calistirilamaz (--confirm-hardware-safe eksik)."
            )
        base_url, token = load_esp32_env(Path(args.env))
        rep = run_live(base_url, token, Path(args.out))
        print(f"CANLI TEST TAMAMLANDI: {len(rep['steps'])} adim -> {args.out}")
        return 0

    rep = run_offline([Path(p) for p in args.inputs], Path(args.out))
    for item in rep["images"]:
        print(f"\n=== {item['file']} ===")
        for m in item["methods"]:
            mt = m["metrics"]
            q = mt["quadrants"]
            print(
                f"  {m['method']:25s} | R/G={mt['rg']:.3f} B/G={mt['bg']:.3f} "
                f"err={mt['chroma_error']:.3f} Bclip={mt['b_clip_pct']:5.2f}% "
                f"spB={mt['spatial_bg_spread']:.3f} | TL={q['TL']['bg']:.2f} TR={q['TR']['bg']:.2f} "
                f"BL={q['BL']['bg']:.2f} BR={q['BR']['bg']:.2f}"
            )
    print(f"\nCiktilar yazildi: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
