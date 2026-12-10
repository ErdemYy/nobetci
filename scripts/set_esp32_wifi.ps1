# VisionGuard ESP32-CAM - Yerel guvenli Wi-Fi parola guncelleyici.
# Parolayi maskeli (Read-Host -AsSecureString) okur, ekrana/loglara YAZMAZ,
# mevcut 48 karakterlik VG_TOKEN degerini DEGISTIRMEDEN firmware\esp32cam\secrets.h dosyasini gunceller.
param([string]$Ssid = "Erdem iPhone")
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$secretsPath = Join-Path $root "firmware\esp32cam\secrets.h"
if (-not (Test-Path $secretsPath)) {
    throw "secrets.h bulunamadi: $secretsPath"
}

$sec = Read-Host "Yeni Wi-Fi ('$Ssid') parolasini girin (ekranda gorunmez)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

if ([string]::IsNullOrEmpty($plain)) {
    throw "Bos parola kabul edilmez."
}

$escapedSsid = $Ssid.Replace('\', '\\').Replace('"', '\"')
$escapedPass = $plain.Replace('\', '\\').Replace('"', '\"')
$plain = $null

$content = Get-Content -Raw -Encoding UTF8 $secretsPath
if ($content -notmatch '#define\s+WIFI_SSID\s+"[^"]*"' -or $content -notmatch '#define\s+WIFI_PASS\s+"[^"]*"') {
    throw "secrets.h icinde WIFI_SSID veya WIFI_PASS makrosu bulunamadi."
}

$updated = [regex]::Replace($content, '(#define\s+WIFI_SSID\s+)"[^"]*"', ('$1"' + $escapedSsid + '"'), 1)
$updated = [regex]::Replace($updated, '(#define\s+WIFI_PASS\s+)"[^"]*"', ('$1"' + $escapedPass + '"'), 1)
$escapedPass = $null

[System.IO.File]::WriteAllText($secretsPath, $updated, [System.Text.UTF8Encoding]::new($false))

$tokMatch = [regex]::Match($updated, '#define\s+VG_TOKEN\s+"([^"]*)"')
$tokLen = if ($tokMatch.Success) { $tokMatch.Groups[1].Value.Length } else { 0 }
Write-Host "[OK] firmware\esp32cam\secrets.h guncellendi."
Write-Host "     SSID       : $Ssid"
Write-Host "     WIFI_PASS  : (gizli, yerel olarak yazildi)"
Write-Host "     VG_TOKEN   : korundu ($tokLen karakter)"
