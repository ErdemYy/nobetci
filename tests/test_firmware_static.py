"""Phase 2A: firmware kaynak ve derleme betigi icin statik guvenlik kontrolleri (donanim gerektirmez)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FW = ROOT / "firmware" / "esp32cam"


def test_no_real_secrets_in_firmware_dir_and_gitignored():
    assert not (FW / "secrets.h").exists(), "gercek secrets.h depoda olmamali"
    assert "firmware/esp32cam/secrets.h" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    src = (FW / "esp32cam.ino").read_text(encoding="utf-8")
    assert '#include "secrets.h"' in src and "WIFI_PASS" in src
    assert not re.search(r'#define\s+WIFI_(SSID|PASS)\s+"', src), "Wi-Fi bilgisi kaynak koda yazilmamali"


def test_all_endpoints_require_token_and_buzzer_locked_off():
    src = (FW / "esp32cam.ino").read_text(encoding="utf-8")
    bz = (FW / "buzzer_ctrl.h").read_text(encoding="utf-8")
    assert "if (!tokenOk(token))" in src
    # Hem port 82 (serviceCtrlServer) hem port 81 (handleClient) once readAuthenticatedRequest cagirmali
    ctrl_body = src[src.index("static void serviceCtrlServer()") : src.index("static void handleClient(")]
    client_body = src[src.index("static void handleClient(") : src.index("void setup()")]
    ctrl_auth = ctrl_body.index("readAuthenticatedRequest(")
    for ep in ('"GET /telemetry"', '"GET /pir"', '"GET /status"', '"GET /buzzer"', '"POST /buzzer/"'):
        assert ctrl_body.index(ep) > ctrl_auth, f"port 82: {ep}"
    client_auth = client_body.index("readAuthenticatedRequest(")
    for ep in ('"GET /status"', '"GET /telemetry"', '"GET /pir"', '"GET /buzzer"', '"GET /capture"', '"GET /stream"'):
        assert client_body.index(ep) > client_auth, f"port 81: {ep}"
    assert "#define VG_BUZZER_HARDWARE_ENABLED 0" in bz  # Phase 3B donanim dogrulamasina kadar kilitli


def test_build_script_compiles_only_with_placeholders():
    ps = (ROOT / "scripts" / "build_firmware.ps1").read_text(encoding="utf-8")
    code = "\n".join(l for l in ps.splitlines() if not l.lstrip().startswith("#"))
    assert " compile " in code and "BUILD-ONLY-PLACEHOLDER" in ps  # yer tutucu secrets.h (here-string)
    for bad in ("upload", "erase", "write_flash", "esptool"):
        assert bad not in code.lower(), bad
