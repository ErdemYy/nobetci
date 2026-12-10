<div align="center">

<img src="docs/assets/nobetci-logo.png" alt="Nöbetçi Logo" width="128" height="128" />

# NÖBETÇİ

### Yapay Zekâ Destekli Akıllı Güvenlik Sistemi

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![ESP32-CAM](https://img.shields.io/badge/ESP32--CAM-OV5640-E7352C?style=for-the-badge&logo=espressif&logoColor=white)](firmware/esp32cam/esp32cam.ino)
[![YOLO11n](https://img.shields.io/badge/YOLO11n-Person%20Detection-00A8E8?style=for-the-badge)](https://github.com/ultralytics/ultralytics)
[![Telegram Bot API](https://img.shields.io/badge/Telegram-Bot%20API-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://core.telegram.org/bots/api)
[![PWA Ready](https://img.shields.io/badge/iPhone%20Safari-PWA%20Ready-111827?style=for-the-badge&logo=apple&logoColor=white)](#ekran-görüntüleri)

Yerel öncelikli, **ESP32-CAM (OV5640)** + **Bilgisayar Kamerası (`Local Webcam`)** çift kaynaklı, **YOLO11n** insan algılama, **PIR (GPIO13)** hareket sensörü, **donanım kilitli aktif NPN buzzer (GPIO14)**, **10 saniye ön tamponlu akıllı video kaydı**, **Telegram Bot** kontrolü ve **Obsidian Glass** masaüstü/iPhone PWA arayüzüne sahip uçtan uca güvenlik platformu.

</div>

---

## Öne Çıkan Özellikler

- **Çift Kamera Kaynağı (Canlı Geçiş):** Canlı İzleme ekranı üzerinden tek tıkla **ESP32-CAM (OV5640, 640×480 JPEG + isteğe bağlı 3 MP fotoğraf)** ile **Bilgisayar Kamerası (`Local Webcam`, 1280×720 MSMF/DirectShow @ ~30 FPS)** arasında güvenli geçiş; tekil yakalama kilidi ve sessiz kaynak değişimi olmadan net hata bildirimi.
- **YOLO11n İnsan Algılama:** Gerçek zamanlı kişi sayımı, güven eşiği filtrelemesi, ayrı ölçülen önizleme FPS ve YOLO FPS metrikleri.
- **10 Saniye RAM Ön Tamponlu Olay Video Kaydı:** Hareket (PIR) veya insan (YOLO) algılandığında olaydan önceki **10 saniyeyi** RAM döngüsel tamponundan videonun başına ekler ve hareket kesilene kadar H.264/MP4 olarak kaydeder.
- **PIR Hareket Sensörü & Donanım Kilitli Buzzer:**
  - `GPIO13` üzerinde 30 sn kalibrasyon, 150 ms debounce, 5 sn cooldown ve takılı-HIGH algılamalı PIR durum makinesi (Port 82 bloklamayan telemetri).
  - `GPIO14` üzerinde kaynak kodda varsayılan kapalı (`VG_BUZZER_HARDWARE_ENABLED=0`) güvenlik kilidi, açılışta `INPUT_PULLDOWN → LOW`, varsayılan 2 sn süre, 15 sn üst sınır ve 10 sn cooldown.
- **Resmi Telegram Bot API (Outbound Long Polling):**
  - Public port/webhook gerektirmez; 9 Türkçe komut (`/start`, `/yardim`, `/durum`, `/foto`, `/sonolaylar`, `/kayitlar`, `/video`, `/bildirim_ac`, `/bildirim_kapat`).
  - 6 haneli tek kullanımlık kod + yerel yönetici onayı ile **sahip hesabı eşleştirme**; grup/kanal sohbetleri reddedilir, token yerel gizli dosyada saklanır.
- **Akıllı Wi-Fi & Otomatik Kamera Keşfi:** ESP32-CAM kayıtlı ağı bulamadığında WPA2 korumalı yerel **`kurulum`** kurulum portalını açar; bağlanınca `mDNS (.local)` ve yerel alt ağ doğrulamasıyla otomatik keşfedilir.
- **Güvenli QR Sunum Modu:** Süreli, salt-okunur ve yönetici/Telegram uç noktalarından tamamen izole misafir önizleme erişimi.
- **Obsidian Glass Arayüz & iPhone PWA:** Açık/koyu tema, sabit iPhone Safari alt navigasyon çubuğu, WCAG AA kontrast doğrulaması ve CSP uyumlu XSS-güvenli DOM yapısı.

---

## Sistem Mimarisi

```mermaid
flowchart LR
    subgraph Hardware["Donanım Katmanı (Yerel Ağ)"]
        ESP["ESP32-CAM (AI-Thinker)\nOV5640 · 640x480 JPEG + 3MP"]
        PIR["HC-SR501 PIR\nGPIO13"]
        BUZ["Aktif NPN Buzzer\nGPIO14 · 3.3V"]
        WEB["Bilgisayar Kamerası\n1280x720 MSMF/DSHOW"]
        PIR --> ESP
        ESP --> BUZ
    end

    subgraph Backend["Nöbetçi Backend (Python · Flask · Waitress)"]
        PIPE["VideoPipeline\nTekil Kamera Yöneticisi"]
        YOLO["YOLO11n\nİnsan Algılama"]
        REC["EventRecorder\n10 sn RAM Ön Tamponu + MP4"]
        DB[("SQLite\nOlaylar · Klipler · PIR")]
        TEL["Port 82 Telemetri &\nAlarmController"]
        TG["TelegramBotService\nLong Polling + Kuyruk"]
    end

    subgraph Clients["İstemciler"]
        UI["Obsidian Glass Web & iPhone PWA\n(Loopback / Tailscale Serve HTTPS)"]
        TGC["Sahip Telegram Uygulaması\nKomutlar + PIR/YOLO Uyarıları"]
    end

    ESP -- "Port 81 MJPEG /capture_hd" --> PIPE
    WEB -- "OpenCV MSMF" --> PIPE
    ESP <-- "Port 82 /telemetry /buzzer\n(X-VG-Token)" --> TEL
    PIPE --> YOLO --> REC --> DB
    TEL --> DB
    TEL --> REC
    TEL --> TG
    REC --> TG
    TG <-- "Outbound HTTPS" --> TGC
    Backend <-- "Oturum + CSRF" --> UI
```

---

## Ekran Görüntüleri

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/assets/desktop_login.png" alt="Nöbetçi Masaüstü Giriş" /><br/>
      <sub><b>Masaüstü Giriş (Obsidian Glass)</b></sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/assets/desktop_overview.png" alt="Nöbetçi Masaüstü Genel Bakış" /><br/>
      <sub><b>Masaüstü Genel Bakış &amp; Sistem Sağlığı</b></sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/assets/iphone_home.png" alt="Nöbetçi iPhone PWA Ana Sayfa" width="260" /><br/>
      <sub><b>iPhone Safari / PWA (Sabit Alt Navigasyon)</b></sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/assets/iphone_present_guest.png" alt="Nöbetçi QR Sunum Modu Misafir Ekranı" width="260" /><br/>
      <sub><b>Güvenli QR Sunum Modu (Salt-Okunur Misafir)</b></sub>
    </td>
  </tr>
</table>

---

## Donanım Bağlantı ve GPIO Güvenlik Tablosu

> **AI-Thinker ESP32-CAM + OV5640** üzerinde microSD kullanılmadığı için `GPIO13` ve `GPIO14` kamera, PSRAM, UART0 ve kritik boot strapping pinleriyle çakışmaz.

| Bileşen | Pin / Hat | Bağlantı | Güvenlik Notu |
|---|---|---|---|
| **ESP32-CAM** | `5V` / `GND` | Harici kararlı `5V ≥ 1A` (önerilen `2A`) | USB–TTL `5V` ile harici `5V` asla aynı anda bağlanmamalıdır |
| **PIR (HC-SR501)** | `VCC` / `GND` / `OUT` | `5V` / Ortak `GND` / **`GPIO13`** | 3.3V dijital çıkış, 30 sn kalibrasyon, 5 sn cooldown |
| **Aktif NPN Buzzer** | `VCC` / `GND` / `IN/IO` | **`3.3V`** / Ortak `GND` / **`GPIO14`** | `3.3V` besleme ile `GPIO14`'e 5V geri besleme riski sıfırdır; kaynak kodda `VG_BUZZER_HARDWARE_ENABLED=0` varsayılan kilitlidir |

---

## Hızlı Kurulum

### 1. Python Ortamı
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Yapılandırma ve Yönetici Hesabı
```powershell
Copy-Item .env.example .env
# .env dosyasını kendi yerel ayarlarınıza göre düzenleyin (Git tarafından yoksayılır)
.\.venv\Scripts\python.exe manage.py create-admin --username admin
```

### 3. Çalıştırma
```powershell
# Standart başlatma (yalnızca yerel 127.0.0.1:5000)
.\.venv\Scripts\python.exe run.py

# Tek tıkla başlatıcı (ESP32-CAM mDNS + Local Webcam + isteğe bağlı Tailscale Serve)
.\scripts\nobetci_baslat.bat
```

### 4. Telegram Bot Kurulumu (İsteğe Bağlı)
- **Arayüzden:** `Ayarlar → Telegram Bot ve Bildirimler → Güvenli Yerel Bot Token Kurulumu` alanına BotFather token'ını yapıştırın; ad, açıklama, 9 Türkçe komut ve profil fotoğrafı otomatik eşitlenir. Ardından **Sahip Hesabını Eşleştir** ile 6 haneli kodu Telegram'da `/start <kod>` olarak gönderip onaylayın.
- **Terminalden (PowerShell geçmişine yazılmaz):**
  ```powershell
  .\.venv\Scripts\python.exe scripts\setup_telegram_token.py
  ```

### 5. ESP32-CAM Firmware
1. `firmware/esp32cam/secrets.example.h` dosyasını `firmware/esp32cam/secrets.h` olarak kopyalayıp kendi `VG_TOKEN` ve Wi-Fi değerlerinizi girin (`secrets.h` Git'e eklenmez).
2. Arduino IDE veya `arduino-cli` ile hedef kart **`AI Thinker ESP32-CAM`** (`esp32:esp32:esp32cam`) seçerek derleyip yükleyin.

---

## Güvenlik ve Testler

- **Yerel Öncelikli Gizlilik:** Tüm video/fotoğraf kayıtları ve veritabanı yalnızca yerel diskte (`data/`) tutulur; `.env`, `secrets.h`, `data/*`, `models/` ve `tools/` `.gitignore` ile korunur.
- **Kimlik Doğrulama & İzolasyon:** Tek yönlü tuzlu parola özeti, oturum zaman aşımı, CSRF koruması, giriş hız sınırlaması ve tüm ESP32-CAM uç noktalarında sabit-zamanlı `X-VG-Token` doğrulaması.
- **Otomatik Test Paketi:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -q
  ```
  API, kimlik doğrulama, CSP/WCAG PWA, 10 sn ön tamponlu video kaydı, PIR/Buzzer güvenlik kilidi, QR Sunum Modu, kamera keşfi, Local Webcam tekil kilidi ve Telegram bot güvenlik senaryolarını kapsar.

---

<div align="center">
<sub><b>Nöbetçi</b> — Yapay Zekâ Destekli Akıllı Güvenlik Sistemi</sub>
</div>
