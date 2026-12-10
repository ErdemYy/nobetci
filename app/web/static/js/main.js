// Uygulama kabuğu: oturum, zorunlu parola değişimi, masaüstü/mobil mod seçimi, yönlendirme, hizmet işçisi.
import { loadSession, onUnauthorized } from "./api.js";
import { derive, statusPills, userMenu } from "./components.js";
import { icon } from "./icons.js";
import * as pages from "./pages.js";
import "./prefs.js";
import { store } from "./store.js";
import { emptyState, slideTo, surface, sdot, btn, pill, themeToggle, installHint } from "./ui.js";
import { clear, fmtAgo, h, lastSeen, scope } from "./util.js";

const MOBILE_MQ = window.matchMedia("(max-width: 820px), (orientation: landscape) and (max-height: 500px)");
const DESKTOP_NAV = [["overview", "Genel Bakış", "layout-dashboard"], ["live", "Canlı Kamera", "video"], ["events", "Olaylar", "calendar-clock"], ["records", "Kayıtlar", "film"], ["presentation", "Sunum Modu", "smartphone-nfc"], ["system", "Sistem", "activity"], ["settings", "Ayarlar", "settings"]];
const MOBILE_NAV = [["overview", "Home", "house"], ["live", "Live", "video"], ["records", "Recordings", "film"], ["settings", "Settings", "settings"]];
const MOBILE_LABEL = { overview: "Ana Sayfa", live: "Canlı", records: "Kayıtlar", settings: "Ayarlar" };
const TITLES = { overview: "Genel Bakış", live: "Canlı Kamera", events: "Olaylar", records: "Kayıtlar", presentation: "Sunum Modu", system: "Sistem", settings: "Ayarlar" };
const DESKTOP_PAGES = { overview: pages.overviewDesktop, live: pages.liveDesktop, events: pages.eventsDesktop, records: pages.recordsDesktop, presentation: pages.presentationDesktop, system: pages.systemDesktop, settings: pages.settingsDesktop };
const MOBILE_PAGES = { overview: pages.homeMobile, live: pages.liveMobile, records: pages.recordsMobile, settings: pages.settingsMobile };
const MOBILE_ALIAS = { events: "records", system: "settings", presentation: "settings" };

let session = null, mode = MOBILE_MQ.matches ? "mobile" : "desktop";
let shellScope = scope(), pageScope = scope();
let slot = null, mobileScroller = null, navEls = [], navInd = null, navBox = null, pendingParams = null, subEl = null, titleEl = null;
const app = document.getElementById("app");

function isEditableEl(el) {
  if (!el) return false;
  const tag = (el.tagName || "").toUpperCase();
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag !== "INPUT") return false;
  const t = (el.type || "text").toLowerCase();
  return !["checkbox", "radio", "button", "submit", "reset", "range"].includes(t);
}

/* iPhone Safari görsel viewport (adres çubuğu + ekran klavyesi) eşitlemesi */
let vvRaf = 0;
function syncMobileViewport() {
  const root = document.documentElement;
  if (mode !== "mobile") {
    root.style.removeProperty("--vvb");
    delete document.body.dataset.kb;
    return;
  }
  const vv = window.visualViewport;
  const kbOpen = Boolean(vv && isEditableEl(document.activeElement) && (window.innerHeight - vv.height) > 120);
  if (kbOpen) {
    document.body.dataset.kb = "1";
    root.style.setProperty("--vvb", "0px");
  } else {
    delete document.body.dataset.kb;
    const bPx = vv ? Math.max(0, Math.round(window.innerHeight - (vv.offsetTop + vv.height))) : 0;
    root.style.setProperty("--vvb", bPx + "px");
  }
  requestAnimationFrame(placeIndicator);
}
function scheduleViewportSync() {
  if (vvRaf) return;
  vvRaf = requestAnimationFrame(() => { vvRaf = 0; syncMobileViewport(); });
}

function currentRoute() {
  let name = (location.hash || "").replace(/^#\/?/, "").split("?")[0] || "overview";
  if (mode === "mobile" && MOBILE_ALIAS[name]) name = MOBILE_ALIAS[name];
  return (mode === "mobile" ? MOBILE_PAGES : DESKTOP_PAGES)[name] ? name : "overview";
}
export function navigate(name, params) {
  pendingParams = params || null;
  const target = "#/" + name;
  if (location.hash === target) renderPage(); else location.hash = target;
}
const brand = () => h("a", { class: "brand", href: "#/overview", "aria-label": "Nöbetçi ana sayfa" }, h("img", { class: "brand-mark", src: "/static/pwa/icon-192.png", alt: "" }), h("span", null, "Nöbet", h("b", null, "çi")));

/* sayfa başlığı altındaki canlı özet (gerçek veri) */
function subtitleFor(name) {
  const s = store.status, ok = store.online && s;
  if (name === "overview") return ok ? [h("span", null, "Bugün ", h("b", { class: "num" }, s.events.today), " olay"), h("span", null, "Toplam ", h("b", { class: "num" }, s.events.total)), h("span", null, "Kadrajda ", h("b", { class: "num" }, s.camera.connected ? s.person_count : "–"), " kişi"), h("span", null, "Son algılama ", h("b", null, fmtAgo(lastSeen(s))))] : [h("span", null, "Bağlanıyor…")];
  return [h("span", null, { live: "Canlı akış ve algılama", events: "Tüm algılama olayları", records: "Video ve fotoğraf arşivi", presentation: "QR kodlu salt-okunur misafir erişimi", system: "Bileşen durumu ve sağlık", settings: "Hesap, görünüm ve yapılandırma" }[name])];
}

function buildDesktopShell() {
  navBox = h("nav", { class: "nav", "aria-label": "Ana gezinme" }, navInd = h("span", { class: "nav-ind", "aria-hidden": "true" }),
    DESKTOP_NAV.map(([key, label, ic]) => { const a = h("a", { href: "#/" + key, dataset: { key }, "data-tip": label, "data-tip-pos": "below", title: label }, icon(ic, 20), h("span", null, label)); navEls.push(a); return a; }));
  const foot = h("div", { class: "dock-foot" });
  const renderFoot = () => { const d = derive(store.status); clear(foot); foot.append(h("div", { class: "l1" }, sdot(d.headline.tone), h("span", { class: "txt" }, d.headline.text)), h("div", { class: "l2" }, d.headline.sub || "Yerel sunucu")); };
  renderFoot(); shellScope.add(store.on("status", renderFoot)); shellScope.add(store.on("connection", renderFoot));
  const dock = surface("elev", { class: "dock" }, brand(), navBox, foot);
  titleEl = h("h1", { id: "page-title" }); subEl = h("div", { class: "sub" });
  const banner = connectionBanner();
  const head = h("header", { class: "head" }, h("div", null, titleEl, subEl), h("div", { class: "cluster" }, statusPills(shellScope), themeToggle(shellScope), userMenu(shellScope, session, navigate)));
  slot = h("main", { id: "main" });
  app.append(h("div", { class: "app" }, dock, h("div", { class: "stage" }, head, banner, slot)));
}

function connectionBanner() {
  const banner = h("div", { class: "note", "data-tone": "danger", role: "status", "aria-live": "polite", hidden: true }, icon("wifi-off", 18),
    h("span", null, "Bilgisayara ulaşılamıyor. Bilgisayarın açık/uyanık olduğunu ve Tailscale bağlantısını kontrol edin — otomatik yeniden deneniyor…"));
  shellScope.add(store.on("connection", () => { banner.hidden = store.online; }));
  return banner;
}

function buildMobileShell() {
  titleEl = h("h1", { class: "m-title", id: "page-title" }); subEl = h("p", { class: "m-sub" });
  const statePill = h("span", { class: "pill" }, sdot(""), h("b", null, "…"));
  const r = () => { const d = derive(store.status); statePill.dataset.tone = d.headline.tone === "danger" || d.headline.tone === "warn" ? d.headline.tone : ""; statePill.firstChild.dataset.tone = d.camera.tone; statePill.lastChild.textContent = d.camera.text === "Bağlı" ? "Canlı" : d.camera.text; };
  r(); shellScope.add(store.on("status", r)); shellScope.add(store.on("connection", r));
  const top = h("header", { class: "m-top" }, h("div", { class: "m-brandrow" }, brand(), h("div", { class: "cluster nowrap" }, statePill, themeToggle(shellScope, { tip: false }))), h("div", null, titleEl, subEl));
  navInd = h("span", { class: "tab-ind", "aria-hidden": "true" });
  navBox = surface("elev", { class: "tabbar", role: "navigation", "aria-label": "Ana gezinme" }, navInd,
    MOBILE_NAV.map(([key, , ic]) => { const a = h("a", { class: "tab", href: "#/" + key, dataset: { key } }, icon(ic, 24), h("span", null, MOBILE_LABEL[key])); navEls.push(a); return a; }));
  slot = h("main", { id: "main" });
  mobileScroller = h("div", { class: "m-scroll", id: "m-scroll" }, top, connectionBanner(), installHint(), slot);
  app.append(h("div", { class: "m-app" }, mobileScroller, navBox));
  syncMobileViewport();
}

function placeIndicator() {
  const active = navEls.find((a) => a.getAttribute("aria-current") === "page");
  if (!navInd || !active) return;
  slideTo(navInd, navBox, active, { vertical: mode === "desktop" });
}

function renderShell() {
  shellScope.dispose(); pageScope.dispose(); navEls = []; mobileScroller = null;
  clear(app);
  document.documentElement.dataset.mode = mode;
  document.body.dataset.mode = mode;
  if (mode === "mobile") buildMobileShell(); else { syncMobileViewport(); buildDesktopShell(); }
  renderPage();
}

function renderPage() {
  pageScope.dispose();
  const name = currentRoute();
  const table = mode === "mobile" ? MOBILE_PAGES : DESKTOP_PAGES;
  navEls.forEach((a) => (a.dataset.key === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  requestAnimationFrame(placeIndicator);
  document.body.dataset.page = name;
  document.title = TITLES[name] + " · Nöbetçi";
  pageScope = scope();
  const params = pendingParams; pendingParams = null;
  if (titleEl) {
    const setHead = () => {
      if (mode === "mobile") {
        const d = derive(store.status);
        titleEl.textContent = name === "overview" ? d.headline.text : TITLES[name];
        subEl.textContent = name === "overview" ? (d.headline.sub || "") : { live: "Canlı akış ve algılama", records: "Video ve fotoğraf arşivi", settings: "Hesap, görünüm ve yapılandırma" }[name] || "";
      } else { titleEl.textContent = TITLES[name]; clear(subEl); subEl.append(...subtitleFor(name)); }
    };
    setHead(); pageScope.add(store.on("status", setHead));
  }
  clear(slot);
  try { slot.append(table[name](pageScope, { session, mode, navigate, params })); }
  catch (e) { console.error(e); slot.append(h("div", { class: "m-main" }, h("div", { class: "note", "data-tone": "danger" }, "Sayfa yüklenemedi: " + e.message))); }
  if (mode === "mobile" && mobileScroller) mobileScroller.scrollTop = 0;
  window.scrollTo(0, 0);
}

/* zorunlu ilk giriş parola değişimi: değiştirilene kadar uygulamaya girilemez */
function renderForcedPassword() {
  shellScope.dispose(); pageScope.dispose(); clear(app);
  document.body.dataset.mode = mode;
  const form = pages.passwordForm({ forced: true, onDone: () => { session.must_change_password = false; renderShell(); store.start(); } });
  app.append(h("main", { class: "boot", style: null }, surface("elev", { class: "pad", style: null }, h("div", { class: "stack", id: "forced-card" },
    h("span", { class: "brand" }, h("img", { class: "brand-mark", src: "/static/pwa/icon-192.png", alt: "" }), h("span", null, "Nöbet", h("b", null, "çi"))),
    h("div", null, h("h1", { class: "m-title", style: null }, "Güçlü bir parola belirleyin"), h("p", { class: "m-sub" }, "Bu hesap geliştirme kurulumundan geliyor. Devam etmeden önce parolanızı değiştirmelisiniz; değişene kadar API'ye erişim ve LAN/HTTPS açılışı kapalıdır.")),
    form))));
  const card = document.getElementById("forced-card"); card.parentElement.style.width = "min(480px, calc(100vw - 32px))"; card.parentElement.style.margin = "24px";
}

async function boot() {
  onUnauthorized((err) => { if (err && err.code === "password_change_required") return; location.replace("/login"); });
  try { session = await loadSession(); }
  catch (e) { clear(app); app.append(h("div", { class: "boot" }, emptyState({ icon: "wifi-off", tone: "danger", title: "Sunucuya ulaşılamıyor", text: "Nöbetçi sunucusu çalışıyor mu?", action: btn("Yeniden dene", { onclick: () => location.reload() }) }))); return; }
  if (session.auth_required && !session.authenticated) { location.replace("/login"); return; }
  if (!session.auth_required) session.username = session.username || "yerel";
  window.addEventListener("hashchange", () => { if (!session.must_change_password) renderPage(); });
  window.addEventListener("resize", scheduleViewportSync);
  window.addEventListener("orientationchange", scheduleViewportSync);
  document.addEventListener("focusin", scheduleViewportSync);
  document.addEventListener("focusout", () => setTimeout(scheduleViewportSync, 120));
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", scheduleViewportSync);
    window.visualViewport.addEventListener("scroll", scheduleViewportSync);
  }
  MOBILE_MQ.addEventListener("change", (e) => { const m = e.matches ? "mobile" : "desktop"; if (m !== mode) { mode = m; session.must_change_password ? renderForcedPassword() : renderShell(); } });
  if (session.must_change_password) renderForcedPassword(); else { renderShell(); store.start(); }
  if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => { /* PWA kurulabilirliği olmadan da çalışır */ });
}
boot();
