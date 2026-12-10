// Filtrelenebilir, sayfalanabilir olay/kayıt listesi. Segmented kontroller + gün grupları + kart/fotoğraf ızgarası.
import { api, ApiError } from "./api.js";
import { eventRow, groupByDay, openViewer, photoCell, recordingCard } from "./components.js";
import { icon } from "./icons.js";
import { store } from "./store.js";
import { btn, emptyState, errorState, iconBtn, segmented, skeleton } from "./ui.js";
import { clear, h, isoLocalDayStart, todayStr } from "./util.js";

const PAGE = 24;
const PERIODS = [{ value: "today", label: "Bugün" }, { value: "week", label: "Hafta" }, { value: "month", label: "Ay" }, { value: "all", label: "Tümü" }, { value: "custom", label: "Özel" }];

/**
 * opts.types: [{value,label}] tür seçenekleri; opts.layoutOf(type) -> "rows"|"cards"|"photos"
 */
export function createList(sc, { mode, types, layoutOf, initial = {} }) {
  const state = { type: types[0].value, period: "all", from: "", to: "", order: "desc", hour: null, hourSpan: 1, ...initial };
  const items = [];
  let total = 0, loading = false, gen = 0, failed = null;
  const results = h("div", { class: "fade-in" });
  const pager = h("div", { class: "pager" });
  const count = h("span", { class: "muted num" });
  const dateRow = h("div", { class: "date-inline", hidden: true });
  const hourChip = h("span", { class: "pill", hidden: true });

  function query(limit, offset) {
    const p = new URLSearchParams({ limit, offset, order: state.order });
    if (state.type === "video") p.set("has_video", "1");
    else if (state.type === "photo") p.set("has_photo", "1");
    else if (state.type === "failed") p.set("status", "FAILED");
    let from = null, to = null;
    if (state.hour) { from = state.hour; to = new Date(new Date(state.hour).getTime() + state.hourSpan * 3600e3).toISOString(); }
    else if (state.period === "today") { from = isoLocalDayStart(todayStr()); to = isoLocalDayStart(todayStr(), 1); }
    else if (state.period === "week") { from = isoLocalDayStart(todayStr(-6)); to = isoLocalDayStart(todayStr(), 1); }
    else if (state.period === "month") { from = isoLocalDayStart(todayStr(-29)); to = isoLocalDayStart(todayStr(), 1); }
    else if (state.period === "custom") { if (state.from) from = isoLocalDayStart(state.from); if (state.to) to = isoLocalDayStart(state.to, 1); }
    if (from) p.set("from", from);
    if (to) p.set("to", to);
    return "/api/events?" + p.toString();
  }

  function render() {
    clear(results); clear(pager);
    const layout = layoutOf(state.type);
    if (failed) { results.append(errorState(failed, () => load(true))); return; }
    if (loading && !items.length) { results.append(skeleton(layout === "cards" ? "cards" : "rows", layout === "cards" ? 6 : 5)); return; }
    if (!items.length) {
      const filtered = state.period !== "all" || state.hour || state.type !== types[0].value;
      results.append(emptyState({ icon: state.type === "photo" ? "images" : "film", title: filtered ? "Eşleşen kayıt yok" : "Henüz kayıt yok",
        text: filtered ? "Seçili filtrelerle eşleşen olay bulunamadı." : "Kameranın önüne bir insan geçtiğinde olaylar burada görünür.",
        action: filtered ? btn("Filtreleri temizle", { size: "sm", onclick: reset }) : null }));
      count.textContent = "0 sonuç";
      return;
    }
    if (layout === "cards") results.append(h("div", { class: "grid-rec" }, items.map((e) => recordingCard(e, openViewer))));
    else if (layout === "photos") results.append(h("div", { class: mode === "mobile" ? "pgrid" : "grid-rec" }, items.filter((e) => e.photo_url).map((e) => photoCell(e, openViewer))));
    else {
      const groups = groupByDay(items);
      results.append(...groups.map((g) => h("section", null, h("div", { class: "day-head" }, g.label), h("div", null, g.items.map((e) => eventRow(e, openViewer))))));
    }
    count.textContent = items.length + " / " + total + " sonuç";
    if (items.length < total) pager.append(btn(loading ? "Yükleniyor…" : "Daha fazla yükle (" + (total - items.length) + ")", { disabled: loading, onclick: () => load(false), icon: loading ? "loader-circle" : null }));
  }
  async function load(resetFirst) {
    const my = ++gen;
    if (resetFirst) { items.length = 0; total = 0; }
    loading = true; failed = null; render();
    try {
      const d = await api(query(PAGE, items.length));
      if (my !== gen) return;
      items.push(...d.events); total = d.total;
    } catch (e) {
      if (my !== gen || (e instanceof ApiError && e.code === "aborted")) return;
      failed = e;
    }
    loading = false; render();
  }
  function reset() { state.period = "all"; state.hour = null; state.type = types[0].value; typeSeg.set(state.type); periodSeg.set("all"); sync(); load(true); }

  const typeSeg = segmented(types, { value: state.type, label: "Tür", scroll: mode === "mobile", block: false, onChange: (v) => { state.type = v; load(true); } });
  const periodSeg = segmented(PERIODS, { value: state.period, label: "Zaman aralığı", scroll: true, onChange: (v) => { state.period = v; state.hour = null; sync(); if (v !== "custom") load(true); } });
  const mkDate = (key, label) => { const i = h("input", { type: "date", "aria-label": label, onchange: () => { state[key] = i.value; load(true); } }); i.value = state[key]; return h("label", { class: "muted", style: null }, label + " ", i); };
  dateRow.append(mkDate("from", "Başlangıç"), mkDate("to", "Bitiş"));
  function sync() {
    dateRow.hidden = state.period !== "custom";
    hourChip.hidden = !state.hour;
    if (state.hour) { clear(hourChip); hourChip.append(h("span", null, new Date(state.hour).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) + " aralığı"), iconBtn("x", { label: "Filtreyi kaldır", size: "sm", variant: "ghost", tip: false, onclick: () => { state.hour = null; sync(); load(true); } })); periodSeg.el.style.opacity = "0.5"; } else periodSeg.el.style.opacity = "";
  }
  const orderBtn = iconBtn("sliders-horizontal", { label: "Sıralamayı değiştir (şu an: yeniden eskiye)", size: "sm", tip: false, onclick: () => { state.order = state.order === "desc" ? "asc" : "desc"; orderBtn.setAttribute("aria-label", state.order === "desc" ? "Sıralama: yeniden eskiye" : "Sıralama: eskiden yeniye"); orderBtn.title = orderBtn.getAttribute("aria-label"); load(true); } });

  const controls = mode === "mobile"
    ? h("div", { class: "stack" }, typeSeg.el, h("div", { class: "cluster nowrap" }, h("div", { class: "grow", style: null }, periodSeg.el), orderBtn), dateRow, hourChip, h("div", { class: "muted num", style: null }, count))
    : h("div", { class: "toolbar" }, h("div", { class: "cluster" }, typeSeg.el, periodSeg.el, dateRow, hourChip), h("div", { class: "cluster" }, count, orderBtn));
  const el = h("div", { class: "stack" }, controls, results, pager);
  sync(); load(true);
  let last = Date.now();
  sc.add(store.on("dirty", () => { if (Date.now() - last > 2500 && items.length <= PAGE && !loading) { last = Date.now(); load(true); } }));
  return { el, setHour(iso, span = 1) { state.hour = iso; state.hourSpan = span; sync(); load(true); }, reload: () => load(true) };
}
