// Tek merkezli durum deposu: TEK /api/status döngüsü (görünürken), hata geri çekilmesi, olay bildirimleri.
import { api, ApiError } from "./api.js";

const POLL_MS = 2000;
const MAX_BACKOFF_MS = 15000;

class Store {
  constructor() {
    this.status = null;
    this.error = null;          // son ApiError (bağlantı kopukken dolu)
    this.failures = 0;
    this.lastOkAt = 0;
    this._l = { status: new Set(), connection: new Set(), dirty: new Set() };
    this._timer = null;
    this._sig = "";
    this._running = false;
    this._inflight = null;
    this.online = true;
    document.addEventListener("visibilitychange", () => (document.hidden ? this._pause() : this.start()));
    // iOS: sayfa bfcache'ten dönünce / ağ değişince (Wi-Fi <-> mobil) hemen yeniden dene
    window.addEventListener("pageshow", (e) => { if (e.persisted && !document.hidden) { this._running = false; this.start(); } });
    window.addEventListener("online", () => { if (!document.hidden) { this.failures = 0; this._running = false; this.start(); } });
  }
  on(evt, fn) { this._l[evt].add(fn); return () => this._l[evt].delete(fn); }
  _emit(evt, arg) { this._l[evt].forEach((f) => { try { f(arg); } catch (e) { console.error(e); } }); }

  start() {
    if (document.hidden) return;
    if (this._running) return;
    this._running = true;
    this.refresh();
  }
  _pause() {
    this._running = false;
    clearTimeout(this._timer);
    if (this._inflight) this._inflight.abort();
  }
  stop() { this._pause(); }

  async refresh() {
    clearTimeout(this._timer);
    this._inflight = new AbortController();
    try {
      const s = await api("/api/status", { signal: this._inflight.signal, timeout: 8000 });
      const wasOffline = !this.online;
      this.status = s; this.error = null; this.failures = 0; this.lastOkAt = Date.now(); this.online = true;
      this._emit("status", s);
      if (wasOffline) this._emit("connection", true);
      const rec = s.recording || {};
      const pir = s.pir || {};
      const sig = [s.events.total, rec.active ? rec.event_id : "-", rec.state || "", pir.total_events || 0, pir.state || ""].join("|");
      if (sig !== this._sig) { this._sig = sig; this._emit("dirty"); }
    } catch (e) {
      if (e instanceof ApiError && e.code === "aborted") return;
      this.error = e; this.failures += 1;
      if (this.failures >= 2 && this.online) { this.online = false; this._emit("connection", false); }
      this._emit("status", this.status);
    } finally {
      this._inflight = null;
      if (this._running) {
        const wait = this.failures ? Math.min(MAX_BACKOFF_MS, POLL_MS * 2 ** Math.min(this.failures, 4)) : POLL_MS;
        this._timer = setTimeout(() => this.refresh(), wait);
      }
    }
  }
}
export const store = new Store();
