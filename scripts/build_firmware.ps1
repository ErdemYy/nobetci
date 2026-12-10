# ESP32-CAM firmware'ini SADECE DERLER (cihaza yukleme / flash / erase YAPMAZ).
# Gercek Wi-Fi bilgisi veya token KULLANMAZ: gecici bir sahneleme klasorune yer tutucu secrets.h yazar;
# derleme ciktisi (.bin) bu yer tutuculari icerir ve cihaza YUKLENMEMELIDIR.
# Kullanim: powershell -ExecutionPolicy Bypass -File scripts\build_firmware.ps1 [-Fqbn esp32:esp32:esp32cam]
param([string]$Fqbn = "esp32:esp32:esp32cam")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$tool = Join-Path $root "tools\arduino-cli"
$cli = Join-Path $tool "bin\arduino-cli.exe"
if (-not (Test-Path $cli)) { throw "arduino-cli bulunamadi: $cli" }
$env:ARDUINO_DIRECTORIES_DATA = Join-Path $tool "data"
$env:ARDUINO_DIRECTORIES_USER = Join-Path $tool "user"
$env:ARDUINO_DIRECTORIES_DOWNLOADS = Join-Path $tool "dl-cache"
$env:LOCALAPPDATA = Join-Path $tool "localappdata"
$cxxMultilib = Join-Path $tool "data\packages\esp32\tools\esp-x32\2610\xtensa-esp-elf\include\c++\14.4.0\xtensa-esp-elf\esp32\psram\no-rtti"
if (Test-Path $cxxMultilib) {
    $env:CPLUS_INCLUDE_PATH = (cmd /c "for %I in (`"$cxxMultilib`") do @echo %~sI").Trim()
}
$stage = Join-Path $root "tools\build-stage\esp32cam"
$out = Join-Path $root "tools\build-out"
Remove-Item -Recurse -Force $stage, $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory $stage, $out | Out-Null
Copy-Item (Join-Path $root "firmware\esp32cam\esp32cam.ino") $stage
Get-ChildItem (Join-Path $root "firmware\esp32cam") -Filter "*.h" | Where-Object { $_.Name -notin @("secrets.h", "secrets.example.h") } | Copy-Item -Destination $stage
@'
// YALNIZ DERLEME ICIN YER TUTUCU - gercek bilgi degil. Bu derlemeyi cihaza YUKLEMEYIN.
#pragma once
#define WIFI_SSID "BUILD-ONLY-PLACEHOLDER"
#define WIFI_PASS "BUILD-ONLY-PLACEHOLDER"
#define VG_TOKEN  "BUILD-ONLY-PLACEHOLDER-TOKEN"
'@ | Set-Content -Encoding ASCII (Join-Path $stage "secrets.h")
& $cli compile --fqbn $Fqbn --warnings default --output-dir $out --no-color $stage
exit $LASTEXITCODE
