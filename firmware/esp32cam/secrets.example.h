// KOPYALAYIN: secrets.example.h -> secrets.h  (secrets.h Git'e EKLENMEZ, .gitignore'dadir)
// Gercek Wi-Fi bilgilerinizi yalnizca secrets.h dosyasina yazin.
#pragma once
#define WIFI_SSID   "WIFI_ADINIZ"
#define WIFI_PASS   "WIFI_PAROLANIZ"
// Bilgisayardaki .env dosyasindaki VG_ESP32_TOKEN ile AYNI olmali. En az 16 rastgele karakter.
// Uretmek icin (PowerShell): -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 24 | % {[char]$_})
#define VG_TOKEN    "EN_AZ_16_KARAKTERLIK_RASTGELE_ANAHTAR"
