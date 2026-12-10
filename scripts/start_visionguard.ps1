# VisionGuard'i Waitress ile baslatir (Windows). Kullanim:
#   powershell -ExecutionPolicy Bypass -File scripts\start_visionguard.ps1            # yalnizca yerel (127.0.0.1)
#   powershell -ExecutionPolicy Bypass -File scripts\start_visionguard.ps1 -Remote pc.tailnet.ts.net   # Tailscale Serve arkasinda
# -Remote, VG_BEHIND_PROXY=1 + VG_ALLOWED_HOSTS ayarlar; parola hala varsayilan ise uygulama BASLAMAZ (guvenlik).
param([string]$Remote = "")
Set-Location (Split-Path -Parent $PSScriptRoot)
if ($Remote) { $env:VG_BEHIND_PROXY = "1"; $env:VG_ALLOWED_HOSTS = $Remote }
& .\.venv\Scripts\python.exe run.py
