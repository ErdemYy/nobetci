"""ESP32-CAM flash oncesi guvenlik dogrulayicisi (COM3'e erismez, flash yapmaz).

Amac:
  * Placeholder (TEST_ONLY_SSID / PLACEHOLDER_SSID vb.) veya `tools/build-out/`
    dizinindeki test derlemelerinin gercek cihaza flashlanmasini KESIN olarak engeller.
  * Hedef `.bin` dosyasinin gecerli ESP32 goruntusu (`0xE9`) oldugunu, zorunlu Phase 3D
    isaretlerini tasidigini ve istege bagli SHA-256 eslesmesini dogrular.
  * Gizli degerleri (Wi-Fi parolasi, VG_TOKEN) ASLA ekrana yazdirmaz.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Tuple

FORBIDDEN_MARKERS = (
    b"BUILD-ONLY-PLACEHOLDER",
    b"BUILD-ONLY-PLACEHOLDER-TOKEN",
    b"PLACEHOLDER_SSID",
    b"PLACEHOLDER_PASS",
    b"PLACEHOLDER_TOKEN",
    b"TEST_ONLY_SSID",
    b"TEST_ONLY_PASS",
    b"TEST_ONLY_TOKEN",
    b"CHANGE_ME",
    b"YOUR_WIFI_SSID",
)

REQUIRED_PHASE3D_MARKERS = (
    b"phase-3d",
    b"VisionGuard-Setup-",
    b"/identity",
    b"/wifi/setup",
    b"vg_wifi",
    b"/capture_hd",
    b"/telemetry",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def verify_binary_safe_for_flash(
    bin_path: Path,
    *,
    expected_sha256: str = "",
    require_phase3d: bool = True,
) -> Tuple[bool, str, str]:
    """(ok, message, sha256) dondurur. Placeholder ise KESINLIKLE False doner."""
    p = bin_path.resolve()
    if not p.is_file():
        return False, f"Firmware dosyasi bulunamadi: {p}", ""

    parts_lower = [part.lower() for part in p.parts]
    if "build-out" in parts_lower or "build-stage" in parts_lower:
        return False, "ENGEL: tools/build-out veya build-stage placeholder dizininden flash YASAKTIR.", ""

    data = p.read_bytes()
    if len(data) < 65536 or data[0] != 0xE9:
        return False, "ENGEL: Gecersiz ESP32 firmware goruntusu (boyut veya 0xE9 magic hatasi).", ""

    found_forbidden = [m.decode("ascii") for m in FORBIDDEN_MARKERS if m in data]
    if found_forbidden:
        return False, f"ENGEL: Firmware icinde placeholder degerleri tespit edildi: {', '.join(found_forbidden)}", ""

    if require_phase3d:
        missing = [m.decode("ascii") for m in REQUIRED_PHASE3D_MARKERS if m not in data]
        if missing:
            return False, f"ENGEL: Phase 3D zorunlu bilesenleri eksik: {', '.join(missing)}", ""

    actual_sha = sha256_file(p)
    if expected_sha256 and actual_sha != expected_sha256.strip().upper():
        return False, f"ENGEL: SHA-256 uyusmazligi (beklenen={expected_sha256.upper()}, gercek={actual_sha})", actual_sha

    return True, f"ONAYLANDI: Flash icin guvenli ({len(data):,} bayt, SHA-256={actual_sha})", actual_sha


def main() -> int:
    ap = argparse.ArgumentParser(description="VisionGuard ESP32-CAM flash oncesi guvenlik kontrolu")
    ap.add_argument("binary", help="Kontrol edilecek esp32cam.ino.bin yolu")
    ap.add_argument("--expected-sha256", default="", help="Opsiyonel beklenen SHA-256 ozeti")
    args = ap.parse_args()
    ok, msg, _ = verify_binary_safe_for_flash(Path(args.binary), expected_sha256=args.expected_sha256)
    print(msg)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
