"""Nobetci tek tikla baslatici (ESP32-CAM mDNS + Local Webcam + PIR + Buzzer + Telegram + Tailscale).

Guvenlik:
  * .env veya secrets.h dosyalarini degistirmez, hicbir token yazdirmaz.
  * Sesli alarm her acilista varsayilan KAPALI (armed=False) baslar.
  * Yalnizca yerel loopback (127.0.0.1:5000) uzerinde dinler; istege bagli Tailscale Serve (tailnet-only) destekler.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env", override=False)

# Firmware'deki aktif VG_TOKEN degerini yalnizca bellekte oku (asla yazdirma)
sec_p = ROOT / "firmware" / "esp32cam" / "secrets.h"
if sec_p.is_file() and not os.environ.get("VG_ESP32_TOKEN"):
    m = re.search(r'#define\s+VG_TOKEN\s+"([^"]+)"', sec_p.read_text(encoding="utf-8", errors="ignore"))
    if m:
        os.environ["VG_ESP32_TOKEN"] = m.group(1)

from app.camera.base import CameraError  # noqa: E402
from app.camera.esp32 import validate_local_url  # noqa: E402

os.environ.setdefault("VG_CAMERA_SOURCE", "esp32")
_esp_url = (os.environ.get("VG_ESP32_URL") or "").strip()
if not _esp_url:
    os.environ["VG_ESP32_URL"] = "http://visionguard-3000.local:81/stream"
else:
    try:
        validate_local_url(_esp_url)
    except CameraError:
        print(f"[Kamera] .env icindeki eski IP ({_esp_url}) bu agda gecerli degil -> mDNS (visionguard-3000.local) kullaniliyor.")
        os.environ["VG_ESP32_URL"] = "http://visionguard-3000.local:81/stream"

os.environ.setdefault("VG_PIR_ENABLED", "1")
os.environ.setdefault("VG_BUZZER_HARDWARE_ENABLED", "1")
os.environ.setdefault("VG_TELEGRAM_ENABLED", "1")


def _detect_tailscale_host() -> str:
    ts = shutil.which("tailscale")
    if not ts:
        return ""
    try:
        import json
        out = subprocess.check_output([ts, "status", "--json"], text=True, timeout=3.0, stderr=subprocess.DEVNULL)
        dns = str(((json.loads(out).get("Self") or {}).get("DNSName")) or "").strip().rstrip(".")
        return dns
    except Exception:  # noqa: BLE001
        return ""


if not os.environ.get("VG_ALLOWED_HOSTS"):
    _ts_host = _detect_tailscale_host()
    if _ts_host:
        os.environ["VG_ALLOWED_HOSTS"] = _ts_host

if os.environ.get("VG_ALLOWED_HOSTS"):
    os.environ.setdefault("VG_BEHIND_PROXY", "1")

from app.main import main  # noqa: E402


def _ensure_tailscale_serve() -> None:
    ts = shutil.which("tailscale")
    if not ts:
        print("[Tailscale] CLI bulunamadi; yalniz yerel erisim (http://127.0.0.1:5000) aktif.")
        return
    try:
        subprocess.Popen(
            [ts, "serve", "--bg", "http://127.0.0.1:5000"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        host = (os.environ.get("VG_ALLOWED_HOSTS") or "").split(",")[0].strip()
        if host:
            print(f"[Tailscale] HTTPS (yalniz tailnet): https://{host}")
        else:
            print("[Tailscale] Tailscale Serve (tailnet-only) arka planda baslatildi.")
    except OSError:
        pass


def _open_browser_when_ready(url: str = "http://127.0.0.1:5000") -> None:
    """Sunucu gercekten yanit vermeye baslayinca tarayiciyi otomatik acar."""
    for _ in range(40):
        try:
            with urllib.request.urlopen(url + "/login", timeout=1.0):
                webbrowser.open(url)
                return
        except Exception:
            time.sleep(0.5)
    webbrowser.open(url)


if __name__ == "__main__":
    print("=== NOBETCI - Yapay Zeka Destekli Akilli Guvenlik Sistemi ===")
    print("Yerel Adres: http://127.0.0.1:5000 (hazir olunca tarayici otomatik acilacak)")
    print("Durdurmak icin bu pencereyi kapatin veya Ctrl+C basin.\n")
    _ensure_tailscale_serve()
    threading.Thread(target=_open_browser_when_ready, daemon=True).start()
    main()
