# ESP32-CAM — Güvenli donanım hazırlık ve bağlantı rehberi (Phase 2A)

> **DURUM: SOFTWARE READY / HARDWARE PENDING.** Bu rehber **hiçbir fiziksel bağlantı için onay değildir.**
> Aşağıdaki "Başlamadan önce" kontrolleri bitmeden ve ben (Claude) sizin fotoğraf/ölçümlerinizi inceleyip
> **yazılı olarak onaylamadan** karta güç vermeyin, kablo bağlamayın, firmware yüklemeyin.

## 1. Başlamadan önce — benim doğrulamam gerekenler (fotoğraf/ölçüm isteği)
Pin sırasını ve voltajı **tahmin etmiyorum**. Lütfen şunları gönderin:
1. **ESP32-CAM'in ön ve arka yüzü** (net, yakın çekim; kart üstündeki "AI-Thinker", "ESP32-CAM", pin etiketleri okunmalı) ve kamera modülünün üzerindeki yazı (OV2640 vb.).
2. **Kırmızı USB–TTL kartın iki yüzü** — üzerinde çip yazısı (FT232RL?), pin etiketleri (GND, VCC, TXD, RXD, DTR/RTS…) ve varsa **3.3V/5V seçici jumper**.
3. **Jumper konumu** (3.3V mu 5V mu) yakın çekim; mümkünse multimetreyle **VCC pini ile GND arası** ölçüm.
4. **5V 2A adaptör**: üzerindeki etiket (çıkış voltajı/akım) ve **fiş polaritesi sembolü** (⊖–◉–⊕).
5. USB–TTL kartının bu bilgisayarda hâlâ görünmemesi durumunda: **başka bir bilinen veri kablosuyla** (örn. telefon veri aktarımı yapan kablo) denediğinizi bildirin.

## 2. USB–TTL kartı tanıma (donanım güvenliği gerektirmeyen ilk adım)
Şu an bu bilgisayarda **yalnızca Bluetooth seri portları (COM3/COM4)** var; **FTDI/USB-seri aygıtı görünmüyor** (`VID_0403` yok).
- Kartı **ESP32-CAM'e BAĞLAMADAN**, yalnızca USB'ye takın. Aygıt Yöneticisi → "Bağlantı noktaları (COM ve LPT)" altında yeni bir `USB Serial Port (COMx)` çıkmalı.
- Çıkmıyorsa: kablo büyük olasılıkla **yalnızca şarj kablosu**. Başka bir kabloyla deneyin; başka USB portu deneyin.
- "Bilinmeyen aygıt" olarak görünürse: çip **FT232RL** ise resmî sürücü <https://ftdichip.com/drivers/vcp-drivers/> (Windows genellikle kendiliğinden kurar). Çip CH340/CP210x çıkarsa **ilgili üreticinin** resmî sürücüsü kullanılır; ben çipi doğrulamadan sürücü önermem.
- COM portu görünmeden ESP32-CAM'e dokunmayın.

## 3. Elektriksel güvenlik kuralları (değişmez)
- ESP32 GPIO'ları **3.3 V lojik**tir; **5 V sinyal uygulamayın**. USB–TTL kartının TX/RX seviyesi 3.3 V olmalı (jumper 3.3 V konumunda; ölçerek doğrulayın).
- ESP32-CAM'in **5V** girişi yalnızca kararlı 5 V besleme ister (3V3 pinine 5 V vermek kartı yakar). Besleme, kamera+Wi-Fi anında ~300–500 mA çeker; zayıf besleme "brownout" ve rastgele yeniden başlatma yapar.
- **USB–TTL kartının 5V/VCC çıkışı ile harici adaptörün 5V çıkışını birbirine bağlamayın.** Programlama sırasında **tek** besleme kaynağı kullanın.
- Adaptör polaritesi etiketten doğrulanmadan hiçbir şeye bağlanmaz. Ortak GND dışında kartlar arası güç hattı birleştirilmez.
- Güç vermeden önce kabloları **fişten çekili** bağlayın; bağlantıyı benim onayımdan sonra, bir kez daha gözle kontrol ederek yapın.

## 4. Bilinen (genel) bilgi — SİZİN KARTINIZDA DOĞRULANMADAN KULLANMAYIN
AI-Thinker ESP32-CAM kartlarında genel olarak şu pinler bulunur: `5V`, `3V3`, `GND`, `U0R` (GPIO3, RX), `U0T` (GPIO1, TX), `GPIO0`. Programlama modu için **GPIO0, açılışta GND'ye bağlı** olmalıdır; yükleme bitince bu bağlantı **sökülüp** kart yeniden başlatılır. Bağlantı mantığı (USB–TTL ↔ ESP32-CAM):
`TX → U0R`, `RX → U0T` (çapraz), `GND ↔ GND`, besleme tek kaynaktan `5V`. Kartınızın etiketleri farklıysa **fotoğrafa göre** karar verilir; bu liste onay yerine geçmez. AI-Thinker kartında çoğu zaman yerleşik USB yoktur; bu yüzden USB–TTL gerekir.

## 5. Yazılım tarafı (hazır)
- Firmware: `firmware/esp32cam/` (`esp32cam.ino`, `camera_pins.h`, `secrets.example.h`). **Derlenmedi, kartta denenmedi.**
- Wi-Fi bilgileri ve anahtar yalnızca `secrets.h` içinde (Git'e eklenmez): `secrets.example.h` → `secrets.h` kopyalayıp doldurun. `VG_TOKEN` değerini `.env` içindeki `VG_ESP32_TOKEN` ile **aynı** yazın.
- Bilgisayar: `.env` içinde `VG_CAMERA_SOURCE=esp32`, `VG_ESP32_URL=http://<ESP32-IP>:81/stream` (yalnızca yerel ağ IP'si; internet adresi reddedilir).
- ESP32'yi yalnızca **güvenilir yerel Wi-Fi**'ye bağlayın. Router'da port yönlendirmeyin; iPhone ESP32'ye değil VisionGuard'a (Tailscale HTTPS) bağlanır.
- İsteğe bağlı: ESP32'ye **DHCP rezervasyonu** verin (router) ki IP değişmesin.

## 6. Onaydan sonraki adımlar (ŞİMDİ ÇALIŞTIRMAYIN)
1. Derleme aracı: Arduino IDE veya `arduino-cli` + "esp32 by Espressif" paketi (indirme gerektirir; onayınızla kurulur). Kart: *AI Thinker ESP32-CAM*.
2. Derleme (donanımsız yapılabilir): `arduino-cli compile --fqbn esp32:esp32:esp32cam firmware/esp32cam`
3. **(Donanım onayından sonra)** GPIO0↔GND köprüsü, USB–TTL bağla, yükle, köprüyü sök, yeniden başlat.
4. Seri monitörde (115200) IP adresini oku → `.env` → VisionGuard'ı yeniden başlat → Canlı sekmesi.
5. Doğrulama listesi: görüntü geliyor mu, FPS, gecikme, Wi-Fi koparınca yeniden bağlanma, güç kesintisi sonrası geri dönüş.
