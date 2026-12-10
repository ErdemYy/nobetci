// MJPEG akış yöneticisi: TEK <img>, tek bağlantı. Bileşenler arası taşınır (yeniden başlatılmaz).
// Sekme/sayfa görünmezken bağlantı kapatılır; hata/kopmada artan gecikmeyle yeniden dener.
import { store } from "./store.js";

class StreamManager {
  constructor() {
    this.img = document.createElement("img");
    this.img.className = "cam-img";
    this.img.alt = "Canlı kamera görüntüsü";
    this.img.decoding = "async";
    this.img.draggable = false;
    this.state = "idle"; // idle | connecting | live | reconnecting
    this.container = null;
    this.active = false;
    this.attempt = 0;
    this.requests = 0;   // test/ölçüm: kaç kez bağlantı açıldı
    this._retry = null;
    this._stop = null;
    this._l = new Set();
    this.img.addEventListener("load", () => this._onLoad());
    this.img.addEventListener("error", () => this._onError());
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) this._close(); else if (this.container) this.start();
    });
    window.addEventListener("pageshow", (e) => { if (e.persisted && this.container) this.restart(); });
    window.addEventListener("online", () => { if (this.container) this.restart(); });
    store.on("connection", (online) => { if (online && this.container) this.restart(); }); // ağ geri geldi
  }
  subscribe(fn) { this._l.add(fn); fn(this.state); return () => this._l.delete(fn); }
  _set(s) { if (s !== this.state) { this.state = s; this._l.forEach((f) => f(s)); } }

  mount(container) {
    clearTimeout(this._stop);
    this.container = container;
    if (this.img.parentNode !== container) container.prepend(this.img);
    this.start();
  }
  unmount(container) {
    if (this.container !== container) return;
    this.container = null;
    // Sayfalar arası geçişte hemen kapatma: kısa süre içinde yeniden bağlanan sayfa aynı akışı kullanır.
    this._stop = setTimeout(() => this._close(), 1500);
  }
  start() {
    if (this.active || document.hidden) return;
    this.active = true;
    this._open();
  }
  restart() { this._close(); this.attempt = 0; this.start(); }
  _open() {
    clearTimeout(this._retry);
    this._set(this.attempt ? "reconnecting" : "connecting");
    this.requests += 1;
    this.img.src = "/api/stream?c=" + Date.now();
    // Bazı tarayıcılar multipart akışta load olayı üretmez: ilk kare gelince naturalWidth ile yakala.
    clearInterval(this._probe);
    this._probe = setInterval(() => {
      if (!this.active) return clearInterval(this._probe);
      if (this.img.naturalWidth > 0) { clearInterval(this._probe); if (this.state !== "live") this._onLoad(); }
    }, 400);
  }
  _close() {
    clearTimeout(this._retry);
    clearInterval(this._probe);
    this.active = false;
    this.img.removeAttribute("src");
    this._set("idle");
  }
  _onLoad() {
    this.attempt = 0;
    this._set("live");
    const w = this.img.naturalWidth, hgt = this.img.naturalHeight;
    if (w && hgt && this.container) {
      const frame = this.container;
      frame.style.setProperty("--ar", w + " / " + hgt); // bozuk en-boy oranını önler
    }
  }
  _onError() {
    if (!this.active) return;
    this.attempt += 1;
    this._set("reconnecting");
    const wait = Math.min(15000, 1000 * 2 ** Math.min(this.attempt - 1, 4));
    clearTimeout(this._retry);
    this._retry = setTimeout(() => this.active && this._open(), wait);
  }
}
export const stream = new StreamManager();
