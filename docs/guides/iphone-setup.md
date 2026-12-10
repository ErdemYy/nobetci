# VisionGuard — iPhone'dan güvenli erişim kurulum rehberi

Bu rehber VisionGuard'ı bilgisayarınızda çalıştırıp iPhone'dan **yalnızca özel ağınız (Tailscale)** üzerinden,
HTTPS ile kullanmanızı anlatır. Hiçbir şey herkese açık internete yayınlanmaz; router'da port açılmaz;
kamera görüntüleri bulut servislerine yüklenmez.

> **Onay gerektiren adımlar** ⚠️ ile işaretlidir (Tailscale kurulumu/oturum açma, HTTPS sertifikası, Serve etkinleştirme).
> Bu adımları yalnızca **siz** yapın; VisionGuard bunları sizin adınıza yapmaz.
> **Tailscale Funnel kullanmayın** — Funnel servisi herkese açık internete açar.

Mimari: `Webcam → VisionGuard (Waitress, 127.0.0.1:5000) → Tailscale Serve (HTTPS) → iPhone Safari / PWA`

---

## 1. Windows'ta VisionGuard'ı çalıştırma
```powershell
cd C:\Projeler\VisionGuard
.\.venv\Scripts\python.exe -m pip install -r requirements.txt     # waitress dahil
powershell -ExecutionPolicy Bypass -File scripts\start_visionguard.ps1
```
Adres: <http://127.0.0.1:5000>. Durdurmak için terminalde `Ctrl+C` (kamera ve kayıt güvenle kapanır).
Uygulama yalnızca **bu bilgisayardan** (`127.0.0.1`) erişilebilir; Tailscale Serve bu yerel adrese vekillik eder.

## 2. Tailscale kurulumu ⚠️
1. Resmî sayfadan Windows istemcisini indirip kurun: <https://tailscale.com/download>
2. Kurulum sonrası durumu denetleyin (**salt okunur**, hiçbir ayarı değiştirmez):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\tailscale_check.ps1
   ```

## 3. Tailscale hesabında oturum açma ⚠️
Görev çubuğundaki Tailscale simgesinden **kendi hesabınızla** giriş yapın (Google/Microsoft/Apple vb.).
Bu adım yalnızca sizin onayınızla yapılır.

## 4. iPhone'a Tailscale yükleme ⚠️
App Store → **Tailscale** → yükleyin → **aynı hesapla** giriş yapın → VPN yapılandırma iznini onaylayın.

## 5. Aynı tailnet bağlantısını doğrulama
- iPhone'da Tailscale uygulaması "Connected" göstermeli ve bilgisayarınız cihaz listesinde görünmeli.
- Bilgisayarda: `tailscale status` çıktısında iPhone'unuzu görün.

## 6. Güvenli admin parolası oluşturma (uzaktan erişimden ÖNCE zorunlu)
Geliştirme hesabı `admin` / `admin123` **yalnızca yerel ilk kurulum içindir**.
1. Bilgisayarda <http://127.0.0.1:5000> adresini açın, `admin` / `admin123` ile girin.
2. Açılan "Parolayı değiştirin" ekranında **12+ karakterli, benzersiz** bir parola belirleyin.
3. Parola değişmeden uzaktan erişim modu **bilerek başlamaz** (güvenlik kuralı).

## 7. Serve HTTPS'i etkinleştirme ⚠️
1. Tailscale yönetim konsolunda (<https://login.tailscale.com/admin/dns>) **MagicDNS** ve **HTTPS Certificates** açık olmalı.
   (Açmak sertifika adınızı genel sertifika şeffaflık kayıtlarına yazar — bilerek onaylayın.)
2. Bilgisayarınızın tailnet adını öğrenin (`scripts\tailscale_check.ps1` yazdırır), örn. `pc-adi.tailnet-adi.ts.net`.
3. VisionGuard'ı **uzak mod** ile yeniden başlatın:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\start_visionguard.ps1 -Remote pc-adi.tailnet-adi.ts.net
   ```
4. Başka bir PowerShell penceresinde Serve'i açın (resmî sözdizimi — <https://tailscale.com/docs/reference/tailscale-cli/serve>):
   ```powershell
   tailscale serve --bg localhost:5000
   tailscale serve status
   ```
   Not: Mevcut başka Serve yapılandırmanız varsa önce `tailscale serve status` ile inceleyin; `tailscale serve reset` **tüm** Serve
   yapılandırmasını siler, kullanmayın. Yalnızca VisionGuard'ı kapatmak için: `tailscale serve --https=443 localhost:5000 off`.
5. Erişimi en az yetkiyle sınırlayın: yönetim konsolu → Access controls. Tailnet'inizde başka kullanıcı/cihaz varsa yalnızca kendi
   cihazlarınızın bu bilgisayara TCP 443 ile erişebildiğinden emin olun (ör. `autogroup:self`). Tek kullanıcılı tailnet'te varsayılan yeterlidir.

## 8. Safari'den HTTPS adresini açma
iPhone'da Tailscale **bağlıyken** Safari'de `https://pc-adi.tailnet-adi.ts.net` adresini açın. Sertifika uyarısı **görmemelisiniz**;
görürseniz devam etmeyin (bkz. 14).

## 9. VisionGuard'a giriş yapma
Kullanıcı `admin` + 6. adımda belirlediğiniz parola. (Tailscale erişimi uygulama girişinin yerine geçmez; ikisi birlikte çalışır.)

## 10. Canlı kamera test etme
Alt menüden **Canlı**. Beklenen: birkaç saniye içinde görüntü, FPS ve kişi sayısı. Tam ekran düğmesi, telefonu yatay çevirince düzen uyumu.
Safari'yi arka plana alıp geri döndüğünüzde akış kendiliğinden yeniden bağlanır.
Aynı anda en fazla 4 canlı akış açılabilir (`VG_MAX_STREAMS`); aşılırsa "Çok fazla açık canlı akış" uyarısı çıkar.

## 11. Video oynatma
**Kayıtlar → Videolar** → bir kayda dokunun → oynat/duraklat, ileri sarma, tam ekran ve indirme. Kayıtlar H.264 (Baseline) MP4'tür;
iPhone Safari bunları oynatır. Eski kayıtlar değiştirilmez ve yeniden kodlanmaz.

## 12. Ana ekrana uygulama ekleme
Safari → **Paylaş** → **Ana Ekrana Ekle** → Ekle. (HTTPS adresinde ilk açılışta küçük, kapatılabilir bir ipucu da gösterilir.)
Ana ekran simgesinden açınca tarayıcı çubuğu olmadan (standalone) çalışır. Çıkış yapınca saklanan önbellekler temizlenir; kamera,
fotoğraf, video ve oturum bilgileri **hiçbir zaman** çevrimdışı önbelleğe alınmaz.

## 13. Wi-Fi ve mobil internet testleri
Tailscale her ikisinde de çalışır. Wi-Fi'yi kapatıp mobil veriye geçin; birkaç saniye içinde sayfa kendiliğinden yeniden bağlanır.
Bu sırada bilgisayardaki kayıt **kesilmez** (kamera/kayıt boru hattı telefon bağlantısından bağımsızdır).

## 14. Olası bağlantı hataları
| Belirti | Neden / çözüm |
|---|---|
| "Bilgisayara ulaşılamıyor" bandı | Bilgisayar **uyku modunda** olabilir (uykudayken erişilemez, kayıt da yapılmaz). Güç ayarlarını **siz** değiştirin: Ayarlar → Sistem → Güç → "Uyku: Hiçbir zaman" (isteğe bağlı). Tailscale simgesinin bağlı olduğunu kontrol edin. |
| Sayfa hiç açılmıyor | iPhone'da Tailscale bağlı mı? Bilgisayarda VisionGuard ve `tailscale serve status` çalışıyor mu? |
| Sertifika uyarısı | Devam etmeyin. Adresin tam `*.ts.net` adı olduğundan ve HTTPS Certificates'ın açık olduğundan emin olun. |
| "400 Bad Request" / giriş reddedilir | `VG_ALLOWED_HOSTS` değeri tarayıcıdaki adresle birebir aynı olmalı. |
| Canlı görüntü yok | Kamera başka uygulamada açık olabilir; kamera durumu Ana Sayfa'da görünür. |
| "Çok fazla açık canlı akış" | Diğer sekme/cihazlarda canlı ekranı kapatın. |
| Oturum kapandı | 8 saat boşta kalma veya parola değişimi; yeniden giriş yapın. |

## 15. Sistemi güvenli kapatma
1. İsteğe bağlı erişimi kapatın: `tailscale serve --https=443 localhost:5000 off`
2. VisionGuard penceresinde `Ctrl+C` — kamera ve açık kayıt klibi düzgün kapatılır.
3. Tailscale'i tamamen kapatmak isterseniz tepsi simgesinden "Disconnect".

---

### Güvenlik özeti
- Yalnızca `127.0.0.1`'e bağlanır; dışarıdan doğrudan erişim yoktur. HTTPS'i Tailscale Serve sağlar.
- Tüm sayfa/API/akış/video/fotoğraf istekleri oturum ister; çerezler `HttpOnly`, `Secure`, `SameSite=Lax`.
- `VG_ALLOWED_HOSTS` dışındaki `Host` başlıkları reddedilir; yazma isteklerinde CSRF belirteci + Origin denetimi vardır.
- Funnel, public tünel, router port yönlendirmesi ve güvenlik duvarı değişikliği **yoktur**.
