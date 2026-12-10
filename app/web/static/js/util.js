// Küçük yardımcılar: DOM üretimi (HTML dizgesi ayrıştırılmaz -> XSS yüzeyi yok), biçimlendirme, kapsam temizliği.
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  append(el, children);
  return el;
}
export function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return el;
}
export const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
export const $ = (sel, root = document) => root.querySelector(sel);

/** Sayfa/bileşen yaşam döngüsü: abonelikleri ve zamanlayıcıları toplu temizler. */
export function scope() {
  const d = [];
  return {
    add(fn) { d.push(fn); return fn; },
    interval(fn, ms) { const id = setInterval(fn, ms); d.push(() => clearInterval(id)); return id; },
    dispose() { d.splice(0).forEach((f) => { try { f(); } catch (e) { /* yut */ } }); },
  };
}

const TZ = undefined; // tarayıcının yerel saat dilimi
export function fmtDateTime(iso) {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("tr-TR", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: TZ });
}
export function fmtTime(iso, secs = true) {
  if (!iso) return "–";
  return new Date(iso).toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit", ...(secs ? { second: "2-digit" } : {}) });
}
export function fmtDay(iso) {
  if (!iso) return "–";
  return new Date(iso).toLocaleDateString("tr-TR", { day: "2-digit", month: "short", weekday: "short" });
}
export function fmtDur(sec) {
  if (sec == null || Number.isNaN(sec)) return "–";
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return s + " sn";
  const m = Math.floor(s / 60), r = s % 60;
  if (m < 60) return m + " dk " + String(r).padStart(2, "0") + " sn";
  return Math.floor(m / 60) + " sa " + String(m % 60).padStart(2, "0") + " dk";
}
export function fmtClock(sec) {
  const s = Math.max(0, Math.round(sec));
  return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
}
export function fmtBytes(b) {
  if (b == null) return "–";
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(2) + " GB";
  if (b >= 1024 ** 2) return (b / 1024 ** 2).toFixed(1) + " MB";
  if (b >= 1024) return Math.round(b / 1024) + " KB";
  return b + " B";
}
export function fmtAgo(iso, now = Date.now()) {
  if (!iso) return "henüz yok";
  const s = Math.round((now - new Date(iso).getTime()) / 1000);
  if (s < 5) return "az önce";
  if (s < 60) return s + " sn önce";
  if (s < 3600) return Math.floor(s / 60) + " dk önce";
  if (s < 86400) return Math.floor(s / 3600) + " sa önce";
  return Math.floor(s / 86400) + " gün önce";
}
export const lastSeen = (s) => (s && (s.last_detection_at || (s.events && s.events.last_at))) || null;
export const pct = (v) => Math.round(v * 100) + "%";
export function isoLocalDayStart(dateStr, plusDays = 0) {
  // "YYYY-MM-DD" (yerel gün) -> UTC ISO
  const [y, m, d] = dateStr.split("-").map(Number);
  return new Date(y, m - 1, d + plusDays, 0, 0, 0, 0).toISOString();
}
export function todayStr(offsetDays = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}
export const STATUS = {
  RECORDING: { text: "Kaydediliyor", tone: "danger" },
  FINALIZING: { text: "Sonlandırılıyor", tone: "warn" },
  COMPLETED: { text: "Tamamlandı", tone: "ok" },
  FAILED: { text: "Başarısız", tone: "danger" },
  INTERRUPTED: { text: "Kesildi", tone: "warn" },
  PHOTO_ONLY: { text: "Yalnız fotoğraf", tone: "" },
};
