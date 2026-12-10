// OBSIDIAN GLASS bileşen kütüphanesi: GlassButton, IconButton, SegmentedControl, Toggle, PremiumInput, GlassModal/BottomSheet,
// ConfirmationDialog, Toast, SkeletonLoader, EmptyState, ErrorState, StatusIndicator. Tüm DOM createElement ile kurulur.
import { icon } from "./icons.js";
import { ApiError } from "./api.js";
import * as prefs from "./prefs.js";
import { append, clear, h } from "./util.js";

const reducedMotion = () => document.documentElement.dataset.motion === "reduced" || window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/* ---------------------------------------------------------------- düğmeler */
export function btn(label, { icon: ic, variant = "", size = "", onclick, type = "button", block = false, href, download, ariaLabel, disabled } = {}) {
  const cls = ["btn", variant && "btn-" + variant, size && "btn-" + size, block && "btn-block"].filter(Boolean).join(" ");
  const kids = [ic ? icon(ic, size === "sm" ? 16 : 18) : null, label ? h("span", null, label) : null];
  const el = href ? h("a", { class: cls, href, download: download ? "" : null, "aria-label": ariaLabel }, ...kids)
    : h("button", { class: cls, type, onclick, "aria-label": ariaLabel, disabled: disabled ? "" : null }, ...kids);
  return el;
}
export function setLoading(el, on) {
  el.classList.toggle("is-loading", on);
  if (on) el.setAttribute("aria-busy", "true"); else el.removeAttribute("aria-busy");
}
export function iconBtn(name, { label, onclick, size = "", variant = "", tip = true, pos } = {}) {
  const cls = ["ibtn", size && "ibtn-" + size, variant && "ibtn-" + variant].filter(Boolean).join(" ");
  return h("button", { class: cls, type: "button", "aria-label": label, "data-tip": tip ? label : null, "data-tip-pos": pos || null, onclick }, icon(name, size === "sm" ? 16 : 20));
}

/** Açık/Koyu tema anahtarı (gerçek denetim: prefs.theme). `sc` verilirse abonelik temizlenir. */
export function themeToggle(sc, { tip = true } = {}) {
  const b = iconBtn("moon", { label: "Koyu temaya geç", pos: "below", tip, onclick: () => prefs.set("theme", prefs.resolvedTheme() === "dark" ? "light" : "dark") });
  const upd = () => { const dark = prefs.resolvedTheme() === "dark"; b.replaceChildren(icon(dark ? "sun" : "moon", 20)); const t = dark ? "Açık temaya geç" : "Koyu temaya geç"; b.setAttribute("aria-label", t); if (tip) b.dataset.tip = t; };
  upd();
  const off = prefs.subscribe((k) => { if (k === "theme") upd(); });
  if (sc) sc.add(off);
  return b;
}

/** iPhone Safari'de, HTTPS ve henüz Ana Ekran'a eklenmemişse: kapatılabilir kurulum ipucu (bir kez). */
export function installHint() {
  const KEY = "vg.hint.a2hs";
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const standalone = navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
  let seen = false;
  try { seen = localStorage.getItem(KEY) === "1"; } catch (e) { /* özel mod */ }
  if (!ios || standalone || seen || location.protocol !== "https:") return null;
  const box = h("div", { class: "note install-hint", "data-tone": "accent", role: "note" },
    icon("smartphone", 18),
    h("span", null, "Uygulama gibi kullanmak için Safari'de ", h("b", null, "Paylaş"), " düğmesine, ardından ", h("b", null, "Ana Ekrana Ekle"), "'ye dokunun."),
    iconBtn("x", { label: "İpucunu kapat", size: "sm", variant: "ghost", tip: false, onclick: () => { try { localStorage.setItem(KEY, "1"); } catch (e) { /* yoksay */ } box.remove(); } }));
  return box;
}

/* ---------------------------------------------------------------- yüzeyler / göstergeler */
export const surface = (kind, props, ...kids) => h("div", { ...(props || {}), class: ("surface" + (kind === "solid" ? "-solid" : kind === "elev" ? "-elev" : "") + " " + ((props && props.class) || "")).trim() }, ...kids);
export const sdot = (tone, rec = false) => h("i", { class: "sdot" + (rec ? " rec" : ""), "data-tone": tone || "" });
export const badge = (text, tone = "") => h("span", { class: "badge", "data-tone": tone }, text);
export function pill(label, value, tone = "", rec = false) {
  return h("span", { class: "pill", "data-tone": tone === "danger" || tone === "warn" ? tone : "" }, sdot(tone, rec), h("span", null, label), h("b", null, value));
}

/* ---------------------------------------------------------------- kayan göstergeli segmented kontrol */
export function slideTo(indicator, container, target, { vertical = false } = {}) {
  if (!target || !container.isConnected) return;
  const c = container.getBoundingClientRect(), t = target.getBoundingClientRect();
  if (!t.width) return;
  if (vertical) { indicator.style.setProperty("--y", Math.round(t.top - c.top) + "px"); indicator.style.setProperty("--h", Math.round(t.height) + "px"); }
  else { indicator.style.setProperty("--x", Math.round(t.left - c.left - container.clientLeft) + "px"); indicator.style.setProperty("--w", Math.round(t.width) + "px"); }
}
export function segmented(options, { value, onChange, block = false, scroll = false, label = "Seçim" } = {}) {
  let current = value ?? options[0].value;
  const ind = h("span", { class: "seg-ind", "aria-hidden": "true" });
  const buttons = options.map((o) => h("button", { type: "button", "aria-pressed": "false", dataset: { v: String(o.value) },
    onclick: () => { if (current === o.value) return; set(o.value); onChange && onChange(o.value); } }, o.icon ? icon(o.icon, 15) : null, o.label));
  const el = h("div", { class: "seg no-anim" + (block ? " seg-block" : "") + (scroll ? " seg-scroll" : ""), role: "group", "aria-label": label }, ind, ...buttons);
  const place = () => slideTo(ind, el, buttons.find((b) => b.dataset.v === String(current)));
  function set(v) {
    current = v;
    buttons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === String(v))));
    place();
  }
  set(current);
  // ilk yerleşim (DOM'a eklendikten sonra) animasyonsuz; sonraki değişimler yaylı
  const ro = new ResizeObserver(() => { place(); });
  const io = new IntersectionObserver((ents) => { if (ents[0].isIntersecting) { place(); requestAnimationFrame(() => el.classList.remove("no-anim")); } });
  requestAnimationFrame(() => { if (el.isConnected) { ro.observe(el); io.observe(el); } });
  return { el, set, get: () => current };
}

/* ---------------------------------------------------------------- anahtar (toggle) */
export function toggle({ checked = false, label, onChange, disabled = false }) {
  const input = h("input", { type: "checkbox", role: "switch", "aria-label": label, disabled: disabled ? "" : null });
  input.checked = checked;
  input.addEventListener("change", () => onChange && onChange(input.checked));
  return h("span", { class: "switch" + (disabled ? " is-disabled" : "") }, input, h("i"));
}

/* ---------------------------------------------------------------- premium giriş alanı (yüzen etiket) */
export function pfield({ id, label, type = "text", autocomplete, trailing, value = "", required = true }) {
  const input = h("input", { class: "pinp", id, name: id, type, placeholder: " ", autocomplete, required: required ? "" : null, autocapitalize: "none", spellcheck: "false" });
  input.value = value;
  const wrap = h("div", { class: "pfield" + (trailing ? " has-trail" : "") }, input, h("label", { class: "plabel", for: id }, label), trailing ? h("span", { class: "ptrail" }, trailing) : null);
  return { el: wrap, input, invalid(on) { wrap.dataset.invalid = on ? "1" : "0"; } };
}
export function passwordField(opts) {
  let shown = false;
  const eye = iconBtn("eye", { label: "Parolayı göster", variant: "ghost", tip: false });
  const f = pfield({ ...opts, type: "password", trailing: eye });
  eye.addEventListener("click", () => {
    shown = !shown;
    f.input.type = shown ? "text" : "password";
    eye.replaceChildren(icon(shown ? "eye-off" : "eye", 20));
    eye.setAttribute("aria-label", shown ? "Parolayı gizle" : "Parolayı göster");
    eye.setAttribute("aria-pressed", String(shown));
  });
  return f;
}

/* ---------------------------------------------------------------- toast */
export function toast(message, tone = "") {
  const host = document.getElementById("toasts");
  const t = h("div", { class: "toast", "data-tone": tone, role: "status" }, icon(tone === "danger" ? "circle-alert" : tone === "ok" ? "circle-check" : "info", 18), h("span", null, message));
  host.append(t);
  const life = tone === "danger" ? 6000 : 3400;
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), reducedMotion() ? 0 : 240); }, life);
}

/* ---------------------------------------------------------------- boş / hata / iskelet */
export function emptyState({ icon: ic = "info", title, text, tone = "", action }) {
  return h("div", { class: "empty", "data-tone": tone }, h("div", { class: "empty-ico" }, icon(ic, 24)), title && h("h3", null, title), text && h("p", null, text), action || null);
}
export function errorState(err, retry) {
  const offline = err instanceof ApiError && err.code === "network";
  return emptyState({ icon: offline ? "wifi-off" : "triangle-alert", tone: "danger", title: offline ? "Sunucuya ulaşılamıyor" : "Yüklenemedi",
    text: err && err.message ? err.message : "Bilinmeyen hata", action: retry ? btn("Tekrar dene", { icon: "refresh-cw", size: "sm", onclick: retry }) : null });
}
export function skeleton(kind = "rows", n = 4) {
  if (kind === "cards") return h("div", { class: "grid-rec", "aria-busy": "true", "aria-label": "Yükleniyor" }, Array.from({ length: n }, () => h("div", { class: "skel", style: null }, h("div", { class: "thumb", "data-sk": "1" }))));
  if (kind === "tiles") return h("div", { class: "scroller", "aria-busy": "true" }, Array.from({ length: n }, () => h("div", { class: "tile" }, h("div", { class: "skel", "data-ar": "tile" }), h("div", { class: "skel" }))));
  return h("div", { "aria-busy": "true", "aria-label": "Yükleniyor", class: "stack" }, Array.from({ length: n }, () => h("div", { class: "erow" }, h("div", { class: "thumb skel" }), h("div", { class: "erow-main" }, h("div", { class: "skel" }), h("div", { class: "skel" })))));
}

/* ---------------------------------------------------------------- cam modal / alt sayfa */
export function openSheet({ title, content, className = "", ariaLabel, noHead = false, onClose } = {}) {
  const dlg = h("dialog", { class: "gm " + className, "aria-label": ariaLabel || (typeof title === "string" ? title : "İletişim kutusu") });
  const body = h("div", { class: "gm-body" });
  append(body, [content]);
  const closeBtn = iconBtn("x", { label: "Kapat", variant: "ghost", onclick: () => close(), tip: false });
  const head = noHead ? null : h("div", { class: "gm-head" }, h("div", { class: "gm-title" }, title), closeBtn);
  const handle = h("div", { class: "sheet-handle", "aria-hidden": "true" });
  dlg.append(handle, ...(head ? [head] : []), body);
  document.body.append(dlg);
  let closing = false;
  function close(result) {
    if (closing) return; closing = true;
    dlg.classList.remove("open");
    const done = () => { try { dlg.close(); } catch (e) { /* kapalı */ } dlg.remove(); onClose && onClose(result); };
    if (reducedMotion()) done(); else setTimeout(done, 340);
  }
  dlg.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
  dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
  // alt sayfa: tutamaç/başlıktan aşağı sürükleyerek kapat
  let startY = null, dy = 0;
  const down = (e) => { if (document.body.dataset.mode !== "mobile") return; startY = e.clientY; dy = 0; dlg.classList.add("dragging"); e.target.setPointerCapture && e.target.setPointerCapture(e.pointerId); };
  const move = (e) => { if (startY == null) return; dy = Math.max(0, e.clientY - startY); dlg.style.setProperty("--dy", dy + "px"); };
  const up = () => { if (startY == null) return; startY = null; dlg.classList.remove("dragging"); if (dy > 110) close(); dlg.style.setProperty("--dy", "0px"); };
  [handle, head].filter(Boolean).forEach((el) => { el.style.touchAction = "none"; el.addEventListener("pointerdown", down); el.addEventListener("pointermove", move); el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up); });
  dlg.showModal();
  body.setAttribute("tabindex", "-1"); body.focus({ preventScroll: true });  // odak halkası kapat düğmesinde açılmasın
  requestAnimationFrame(() => requestAnimationFrame(() => dlg.classList.add("open")));
  return { el: dlg, body, close, setTitle: (t) => { if (head) head.querySelector(".gm-title").replaceChildren(t); } };
}

/** Onay diyaloğu: tehlikeli işlemler için. Promise<boolean> döner. */
export function confirmDialog({ title, text, confirmLabel = "Onayla", cancelLabel = "Vazgeç", tone = "danger", icon: ic = "triangle-alert" }) {
  return new Promise((resolve) => {
    let sheet;
    const yes = btn(confirmLabel, { variant: tone === "danger" ? "danger-solid" : "primary", onclick: () => sheet.close(true) });
    const no = btn(cancelLabel, { onclick: () => sheet.close(false) });
    const content = h("div", { class: "stack", style: null }, h("div", { class: "confirm-ico" }, icon(ic, 24)), h("h3", { class: "gm-title" }, title), text && h("p", { class: "muted" }, text), h("div", { class: "row-btns" }, no, yes));
    sheet = openSheet({ content, className: "narrow confirm", noHead: true, ariaLabel: title, onClose: (r) => resolve(r === true) });
    no.focus();
  });
}
