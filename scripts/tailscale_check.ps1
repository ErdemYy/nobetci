# VisionGuard - Tailscale SALT-OKUNUR durum kontrolu. Hicbir ayari DEGISTIRMEZ (serve/funnel/up/login calistirmaz).
# Kullanim: powershell -ExecutionPolicy Bypass -File scripts\tailscale_check.ps1
$ErrorActionPreference = "Continue"
$exe = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
if (-not $exe -and (Test-Path "C:\Program Files\Tailscale\tailscale.exe")) { $exe = "C:\Program Files\Tailscale\tailscale.exe" }
if (-not $exe) {
  Write-Host "[YOK] Tailscale kurulu degil. Resmi indirme: https://tailscale.com/download (Windows)" -ForegroundColor Yellow
  Write-Host "      Kurulumdan sonra tepsi simgesinden hesabinizla OTURUMU SIZ acin; bu betik oturum acmaz."
  exit 2
}
Write-Host "[OK] CLI: $exe"
Write-Host ("[OK] Surum: " + ((& $exe version) -join " | "))
$raw = & $exe status --json 2>$null
if (-not $raw) { Write-Host "[HATA] 'tailscale status' yanit vermedi (hizmet calismiyor olabilir)." -ForegroundColor Red; exit 3 }
$st = $raw | ConvertFrom-Json
Write-Host "[..] Durum (BackendState): $($st.BackendState)"
if ($st.BackendState -ne "Running") { Write-Host "[UYARI] Tailnet baglantisi aktif degil (Running degil). Tailscale'e giris yapin/baglanin." -ForegroundColor Yellow }
$dns = ($st.Self.DNSName).TrimEnd(".")
Write-Host "[..] Bu bilgisayarin tailnet adi: $dns"
if ($st.CertDomains -and $st.CertDomains.Count -gt 0) { Write-Host "[OK] HTTPS sertifikalari etkin gorunuyor: $($st.CertDomains -join ', ')" }
else { Write-Host "[UYARI] CertDomains bos: yonetim konsolunda (login.tailscale.com/admin/dns) MagicDNS + HTTPS Certificates acik olmali." -ForegroundColor Yellow }
Write-Host "[..] Mevcut Serve yapilandirmasi (degistirilmez):"
& $exe serve status
Write-Host ""
Write-Host "Onerilen VG_ALLOWED_HOSTS degeri: $dns"
