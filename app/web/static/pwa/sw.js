/* Nöbetçi service worker — bilinçli olarak MİNİMAL.
 *
 * GÜVENLİK İLKESİ: özel veri (kamera akışı, fotoğraf, video, API yanıtları, oturum/CSRF, HTML sayfaları)
 * ASLA önbelleğe alınmaz. Yalnızca çevrimdışı bilgilendirme sayfası ve onun statik kaynakları saklanır.
 * Diğer tüm istekler (API, akış, medya, statik dosyalar) olduğu gibi ağa gider; fetch'e hiç müdahale edilmez.
 */
const CACHE = "vg-offline-v3";
const PRECACHE = [
  "/offline",
  "/static/css/offline.css",
  "/static/pwa/icon-192.png",
  "/static/fonts/geist-latin-wght-normal.woff2",
  "/static/fonts/geist-latin-ext-wght-normal.woff2",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// Yalnızca sayfa gezintileri: ağ başarısız olursa çevrimdışı sayfasını göster. Başka hiçbir yanıt saklanmaz.
self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.mode !== "navigate") return;
  event.respondWith(
    fetch(req).catch(() => caches.match("/offline").then((r) => r || Response.error()))
  );
});

// Çıkışta tüm önbellekleri temizle (özel veri tutulmasa da ek güvence).
self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "CLEAR_CACHES") {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k)))));
  }
});
