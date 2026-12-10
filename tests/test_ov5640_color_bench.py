"""OV5640 kontrollu renk test sistemi icin cevrimdisi birim testleri (donanim/ag kullanmaz)."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from scripts import ov5640_color_bench as bench


def test_live_test_matrix_params_within_ov5640_bounds():
    for step in bench.LIVE_TEST_MATRIX:
        bench.validate_sensor_params(step.params)
    bench.validate_sensor_params(bench.LIVE_SAFE_RESTORE_PARAMS)


def test_validate_sensor_params_rejects_out_of_range_or_unknown():
    with pytest.raises(ValueError):
        bench.validate_sensor_params([("wb_mode", 9)])
    with pytest.raises(ValueError):
        bench.validate_sensor_params([("saturation", -5)])
    with pytest.raises(ValueError):
        bench.validate_sensor_params([("unknown_reg", 1)])


def test_live_mode_requires_safety_interlock():
    with pytest.raises(SystemExit) as exc:
        bench.main(["--live"])
    assert exc.value.code == 2


def test_offline_color_methods_and_spatial_spread(tmp_path: Path):
    # Sentetik asimetrik pembe/mor goruntu: sol taraf guclu mor/kirpilmis, sag-ust daha notr
    h, w = 240, 320
    img = np.zeros((h, w, 3), dtype=np.uint8)
    # Sol yari: R=195, G=150, B=245 (mor)
    img[:, : w // 2] = (245, 150, 195)
    # Sag-ust: R=100, G=85, B=95 (daha notr)
    img[: h // 2, w // 2 :] = (95, 85, 100)
    # Sag-alt: R=120, G=90, B=135
    img[h // 2 :, w // 2 :] = (135, 90, 120)

    src = tmp_path / "synthetic_pink.jpg"
    cv2.imwrite(str(src), img, [cv2.IMWRITE_JPEG_QUALITY, 95])

    out_dir = tmp_path / "eval"
    rep = bench.run_offline([src], out_dir)
    assert (out_dir / "offline_summary.json").is_file()
    assert (out_dir / "offline_summary.csv").is_file()
    assert (out_dir / "synthetic_pink_comparison.jpg").is_file()

    methods = {m["method"]: m["metrics"] for m in rep["images"][0]["methods"]}
    # Global WB genel ortalamayi duzeltse de TR kadranini asiri dusurur (sari/yesil kayma)
    assert methods["01_global_grayworld"]["quadrants"]["TR"]["bg"] < 0.85
    # Bolgesel flat-field WB, uzamsal B/G yayilimini global WB'den belirgin bicimde kucultur
    assert methods["05_spatial_flatfield_wb"]["spatial_bg_spread"] < methods["01_global_grayworld"]["spatial_bg_spread"]


def test_load_esp32_env_reads_without_exposing_token_in_report(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("VG_ESP32_URL", raising=False)
    monkeypatch.delenv("VG_ESP32_TOKEN", raising=False)
    env_file = tmp_path / ".env"
    secret = "TEST-SECRET-TOKEN-DO-NOT-LEAK-123456"
    env_file.write_text(
        f'VG_ESP32_URL=http://192.168.1.50:81/stream # yorum\nVG_ESP32_TOKEN="{secret}"\n',
        encoding="utf-8",
    )
    base, tok = bench.load_esp32_env(env_file)
    assert base == "http://192.168.1.50:81"
    assert tok == secret
    # Offline rapor ciktisi token icermez
    sample = np.full((60, 80, 3), (150, 110, 140), dtype=np.uint8)
    src = tmp_path / "s.jpg"
    cv2.imwrite(str(src), sample)
    bench.run_offline([src], tmp_path / "out")
    txt = (tmp_path / "out" / "offline_summary.json").read_text(encoding="utf-8")
    assert secret not in txt
    assert json.loads(txt)["mode"] == "offline"
