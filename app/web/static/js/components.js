// Alan bileşenleri: CameraViewport, durum özetleri, olay/kayıt öğeleri, etkinlik grafiği, VideoPlayer (olay penceresi), kullanıcı menüsü.
import { api } from "./api.js";
import { icon } from "./icons.js";
import * as prefs from "./prefs.js";
import { store } from "./store.js";
import { stream } from "./stream.js";
import { badge, btn, confirmDialog, emptyState, iconBtn, openSheet, pill, sdot, segmented, setLoading, skeleton, surface, toast, toggle } from "./ui.js";
import { append, clear, fmtAgo, fmtBytes, fmtClock, fmtDateTime, fmtDay, fmtDur, fmtTime, h, lastSeen, pct, STATUS } from "./util.js";

/* ================================================================ durum türetme (gerçek /api/status) */
export function derive(s) {
  const out = { online: store.online, camera: { tone: "", text: "Bekleniyor", sub: "" }, detection: { tone: "", text: "Bekleniyor", sub: "" },
    recording: { tone: "", text: "Bekleniyor", sub: "" }, headline: { tone: "", text: "Bağlanıyor…", sub: "" }, warnings: [] };
  if (!store.online) {
    for (const k of ["camera", "detection", "recording"]) Object.assign(out[k], { tone: "danger", text: "Bilinmiyor" });
    out.headline = { tone: "danger", text: "Sunucuya ulaşılamıyor", sub: store.error ? store.error.message : "" };
    return out;
  }
  if (!s) return out;
  const cam = s.camera, det = s.detection, rec = s.recording || { enabled: false };
  out.camera = cam.connected ? { tone: "ok", text: "Bağlı", sub: cam.source }
    : cam.state === "capturing_hd" ? { tone: "accent", text: "3 MP çekiliyor", sub: "Canlı yayın kısa süreli duraklatıldı" }
    : cam.state === "connecting" ? { tone: "warn", text: "Bağlanıyor", sub: "Yeniden bağlanma deneniyor" } : { tone: "danger", text: "Bağlı değil", sub: cam.error || "Kamera yanıt vermiyor" };
  out.detection = det.state === "ready" ? { tone: "ok", text: "Açık", sub: "YOLO · eşik " + det.confidence_threshold }
    : det.state === "loading" ? { tone: "warn", text: "Yükleniyor", sub: "Model hazırlanıyor" } : { tone: "danger", text: "Hata", sub: det.error || "" };
  if (!rec.enabled) out.recording = { tone: "", text: "Kapalı", sub: "Yalnız fotoğraf modu" };
  else if (rec.active) out.recording = { tone: "danger", text: "Kayıtta", sub: "Olay #" + rec.event_id + " · " + fmtDur(rec.elapsed_seconds) };
  else if (rec.state === "BLOCKED") out.recording = { tone: "danger", text: "Engellendi", sub: rec.blocked_reason || "" };
  else if (rec.codec && rec.codec.probed && !rec.codec.name) out.recording = { tone: "danger", text: "Codec yok", sub: "Video yazılamaz" };
  else out.recording = { tone: "ok", text: "Hazır", sub: rec.codec && rec.codec.name ? rec.codec.name : "Codec hazırlanıyor" };
  const w = (s.system && s.system.warnings) || [];
  out.warnings = [...w];
  if (rec.enabled && rec.last_error && !w.includes(rec.last_error)) out.warnings.push("Son kayıt hatası: " + rec.last_error);
  if (s.last_save_error) out.warnings.push("Fotoğraf kaydı hatası: " + s.last_save_error);
  if (rec.enabled && rec.dropped_frames_queue > 0) out.warnings.push("Video kuyruğu taştı: " + rec.dropped_frames_queue + " kare atıldı");
  if (det.state === "error") out.warnings.push("Algılama hatası: " + det.error);
  if (!cam.connected && cam.error) out.warnings.push("Kamera: " + cam.error);
  const bad = (!cam.connected && cam.state !== "capturing_hd") || det.state !== "ready" || out.warnings.length;
  out.headline = cam.state === "capturing_hd" ? { tone: "accent", text: "3 MP fotoğraf çekiliyor", sub: "Çekim bitince canlı yayın otomatik devam eder" }
    : !cam.connected ? { tone: "danger", text: "Kamera çevrimdışı", sub: cam.error || "Yeniden bağlanma deneniyor" }
    : bad ? { tone: "warn", text: "Dikkat gerekiyor", sub: out.warnings[0] || "Algılama hazır değil" }
    : s.person_count > 0 ? { tone: "accent", text: s.person_count + " kişi algılandı", sub: "Son algılama " + fmtAgo(lastSeen(s)) }
    : { tone: "ok", text: "Her şey yolunda", sub: "Son algılama " + fmtAgo(lastSeen(s)) };
  return out;
}

/** Kamera / Algılama / Kayıt durum hapları; durum değişince yumuşakça güncellenir. */
export function statusPills(sc, { compact = false } = {}) {
  const root = h("div", { class: compact ? "m-chips" : "cluster" });
  const render = () => {
    const d = derive(store.status);
    clear(root);
    append(root, [pill("Kamera", d.camera.text, d.camera.tone), pill("Algılama", d.detection.text, d.detection.tone), pill("Kayıt", d.recording.text, d.recording.tone, d.recording.text === "Kayıtta")]);
  };
  render(); sc.add(store.on("status", render)); sc.add(store.on("connection", render));
  return root;
}

/* ================================================================ CameraViewport */
let fsEl = null;
function setFs(el, on) {
  if (on) { fsEl = el; el.classList.add("is-fs"); document.body.style.overflow = "hidden"; if (el.requestFullscreen) el.requestFullscreen().catch(() => {}); }
  else { el.classList.remove("is-fs"); document.body.style.overflow = ""; if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); fsEl = null; }
}
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement && fsEl) setFs(fsEl, false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && fsEl) setFs(fsEl, false); });

export function cameraViewport(sc, { name = "CAM-01" } = {}) {
  const frame = h("div", { class: "cam-frame" });
  const nameDot = sdot("");
  const srcTxt = h("span", { class: "src" });
  const nameTxt = h("span", null, name, srcTxt);
  const stateChip = h("span", { class: "cam-chip" });
  const persons = h("span", { class: "cam-chip hud-opt" });
  const fps = h("span", { class: "cam-chip hud-opt fps" });
  const recTime = h("span", { class: "num" }, "00:00");
  const recChip = h("span", { class: "cam-chip rec", hidden: true }, sdot("danger", true), h("span", null, "KAYIT"), recTime);
  const overlay = h("div", { class: "cam-overlay", hidden: true });
  const fsBtn = iconBtn("maximize", { label: "Tam ekran", tip: true, onclick: () => toggleFs() });
  const refreshBtn = iconBtn("refresh-cw", { label: "Akışı yenile", onclick: () => { stream.restart(); toast("Canlı akış yenileniyor", ""); } });
  const hudBtn = iconBtn(prefs.get("hud") ? "eye" : "eye-off", { label: "Bilgi katmanını aç/kapat", onclick: () => { prefs.set("hud", !prefs.get("hud")); } });
  let hdBusy = false;
  const hdBtn = h("button", { class: "btn btn-sm btn-hd", type: "button", hidden: true, "aria-label": "3 MP Fotoğraf Çek", "data-tip": "3 MP (2048×1536) fotoğraf çek" },
    icon("camera", 17), h("span", { class: "long" }, "3 MP Fotoğraf Çek"), h("span", { class: "short" }, "3 MP"));
  const hdSep = h("span", { class: "sep", hidden: true });
  hdBtn.addEventListener("click", async () => {
    if (hdBusy) return;
    hdBusy = true;
    setLoading(hdBtn, true);
    hdBtn.disabled = true;
    try {
      const ev = await api("/api/camera/capture-hd", { method: "POST", timeout: 25000 });
      const dims = ev.photo_width && ev.photo_height ? ev.photo_width + "×" + ev.photo_height : "3 MP";
      const sz = ev.photo_size_bytes ? " · " + fmtBytes(ev.photo_size_bytes) : "";
      toast("3 MP fotoğraf kaydedildi (" + dims + sz + ")", "ok");
      store.refresh();
      setTimeout(() => { if (stream.container && stream.state !== "live") stream.restart(); }, 900);
    } catch (e) {
      toast(e && e.message ? e.message : "3 MP fotoğraf çekilemedi", "danger");
      store.refresh();
    } finally {
      hdBusy = false;
      setLoading(hdBtn, false);
      render();
    }
  });
  const el = h("div", { class: "cam" + (prefs.get("hud") ? "" : " hud-off") }, frame, h("div", { class: "cam-shade-t" }), h("div", { class: "cam-shade-b" }),
    h("div", { class: "cam-top" }, h("div", { class: "cluster nowrap" }, h("span", { class: "cam-chip" }, nameDot, nameTxt), stateChip), h("div", { class: "cluster nowrap" }, recChip, persons, fps)),
    h("div", { class: "cam-bar" }, hdBtn, hdSep, fsBtn, refreshBtn, h("span", { class: "sep" }), hudBtn), overlay);
  function toggleFs() {
    const on = !el.classList.contains("is-fs");
    setFs(el, on);
    fsBtn.replaceChildren(icon(on ? "minimize" : "maximize", 20)); fsBtn.setAttribute("aria-label", on ? "Tam ekrandan çık" : "Tam ekran"); fsBtn.dataset.tip = on ? "Tam ekrandan çık" : "Tam ekran";
  }
  const render = () => {
    const s = store.status, st = stream.state;
    const camState = s && s.camera ? s.camera.state : "";
    const capturingHd = hdBusy || camState === "capturing_hd" || Boolean(s && s.camera && s.camera.hd_capturing);
    const camOk = store.online && s && s.camera.connected;
    const hdSupported = Boolean(s && s.camera && s.camera.hd_capture_supported);
    const rec = s && s.recording;
    const recActive = Boolean(rec && (rec.active || rec.state === "RECORDING" || rec.state === "FINALIZING"));
    hdBtn.hidden = !hdSupported;
    hdSep.hidden = !hdSupported;
    if (hdSupported) {
      hdBtn.disabled = hdBusy || !store.online || !camOk || recActive || capturingHd;
      hdBtn.dataset.tip = recActive ? "Video kaydı sürerken 3 MP çekilemez" : capturingHd ? "3 MP fotoğraf çekiliyor…" : !camOk ? "Kamera bağlı değil" : "3 MP (2048×1536) fotoğraf çek";
    }
    srcTxt.textContent = s && s.camera.source ? " · " + s.camera.source : "";
    nameDot.dataset.tone = !store.online ? "danger" : capturingHd ? "accent" : camOk ? "ok" : s ? "danger" : "";
    let label = "Bağlanıyor";
    if (!store.online) label = "Sunucu yok"; else if (capturingHd) label = "3 MP çekiliyor"; else if (!camOk) label = "Çevrimdışı"; else if (st === "live") label = "Canlı"; else if (st === "reconnecting") label = "Yeniden bağlanıyor";
    stateChip.textContent = label;
    persons.className = "cam-chip hud-opt" + (camOk && s.person_count > 0 ? " accent" : "");
    persons.replaceChildren(icon("users", 14), h("span", { class: "long" }, camOk && s.person_count > 0 ? "İnsan algılandı ·" : "Kişi"), h("span", { class: "num" }, camOk ? String(s.person_count) : "–"));
    fps.textContent = camOk ? s.fps.toFixed(1) + " FPS" : "FPS –";
    recChip.hidden = !(camOk && rec && rec.active);
    if (rec && rec.active) recTime.textContent = fmtClock(rec.elapsed_seconds);
    let ov = null;
    if (!store.online) ov = { ic: "wifi-off", tone: "danger", title: "Sunucuya ulaşılamıyor", text: "Nöbetçi sunucusuyla bağlantı kesildi. Otomatik olarak yeniden denenecek." };
    else if (capturingHd) ov = { ic: "camera", tone: "", title: "3 MP fotoğraf çekiliyor", text: "Yüksek çözünürlüklü kare alınıyor; canlı yayın otomatik olarak devam edecek." };
    else if (s && !camOk) ov = { ic: "camera-off", tone: "danger", title: s.camera.state === "connecting" ? "Kamera bağlanıyor" : "Kamera çevrimdışı", text: (s.camera.error || "Kamera yanıt vermiyor") + ". Yeniden bağlanma deneniyor." };
    else if (st === "reconnecting") ov = { ic: "refresh-cw", tone: "warn", title: "Akış yeniden bağlanıyor", text: "Canlı görüntü kesildi; birkaç saniye içinde yeniden denenecek.", spin: true };
    else if (st === "connecting" || (!s && store.online)) ov = { ic: "loader-circle", tone: "", title: "Canlı görüntü hazırlanıyor", text: "", spin: true };
    overlay.hidden = !ov;
    if (ov) { clear(overlay); const e = emptyState({ icon: ov.ic, tone: ov.tone, title: ov.title, text: ov.text }); if (ov.spin) e.querySelector(".ico").classList.add("spin"); overlay.append(e); }
  };
  stream.mount(frame);
  render();
  sc.add(store.on("status", render)); sc.add(stream.subscribe(render)); sc.add(store.on("connection", render));
  sc.add(prefs.subscribe((k) => { if (k === "hud") { el.classList.toggle("hud-off", !prefs.get("hud")); hudBtn.replaceChildren(icon(prefs.get("hud") ? "eye" : "eye-off", 20)); } }));
  sc.add(() => { if (el.classList.contains("is-fs")) setFs(el, false); stream.unmount(frame); });
  return el;
}

/* ================================================================ olay / kayıt öğeleri */
const isManual3mp = (ev) => Boolean(ev && (ev.is_manual_3mp || ev.event_type === "manual_3mp"));
const photoResLabel = (ev) => (ev && ev.photo_width && ev.photo_height ? ev.photo_width + "×" + ev.photo_height : "2048×1536");
export function statusBadge(st, ev = null) {
  if (isManual3mp(ev)) return badge("3 MP", "accent");
  const m = STATUS[st] || { text: st || "–", tone: "" };
  return badge(m.text, m.tone);
}
export function thumb(ev, { play = true, dur = false } = {}) {
  const t = h("div", { class: "thumb" });
  if (ev.photo_url) t.append(h("img", { src: ev.photo_url, alt: (isManual3mp(ev) ? "Manuel 3 MP fotoğraf " : "Olay ") + ev.id + " önizleme", loading: "lazy", decoding: "async" }));
  else t.append(h("div", { class: "none" }, icon(ev.has_video ? "film" : "image", 22)));
  if (play && ev.has_video) t.append(h("span", { class: "play" }, icon("play", 14)));
  if (dur && ev.duration_seconds) t.append(h("span", { class: "dur" }, fmtClock(ev.duration_seconds)));
  else if (isManual3mp(ev)) t.append(h("span", { class: "dur" }, "3 MP"));
  return t;
}
const rangeText = (ev) => (ev.end_time ? fmtTime(ev.start_time, false) + " → " + fmtTime(ev.end_time, false) : fmtTime(ev.start_time, false) + " → …");
export function eventRow(ev, onOpen) {
  const hd = isManual3mp(ev);
  return h("button", { class: "erow", type: "button", onclick: () => onOpen(ev), "aria-label": (hd ? "Manuel 3 MP çekim " : "Olay ") + ev.id + " ayrıntıları" },
    thumb(ev),
    h("div", { class: "erow-main" },
      h("div", { class: "erow-t" }, hd ? "Manuel 3 MP çekim" : "İnsan algılama"),
      h("div", { class: "erow-s" }, h("span", { class: "num" }, fmtTime(ev.start_time)),
        hd ? h("span", { class: "dot-sep num" }, photoResLabel(ev)) : h("span", { class: "dot-sep" }, ev.person_count + " kişi"),
        hd && ev.photo_size_bytes ? h("span", { class: "dot-sep" }, fmtBytes(ev.photo_size_bytes)) : null,
        !hd && ev.duration_seconds ? h("span", { class: "dot-sep num" }, fmtDur(ev.duration_seconds)) : null,
        !hd && ev.has_video ? h("span", { class: "dot-sep" }, fmtBytes(ev.video_size_bytes)) : null),
      ev.error && h("div", { class: "erow-err" }, ev.error)),
    statusBadge(ev.recording_status, ev));
}
export function tile(ev, onOpen) {
  const hd = isManual3mp(ev);
  return h("button", { class: "tile", type: "button", onclick: () => onOpen(ev), "aria-label": (hd ? "Manuel 3 MP " : "Olay ") + ev.id },
    thumb(ev, { dur: true }),
    h("div", { class: "tile-meta" }, h("div", { class: "tile-t" }, h("span", { class: "num" }, fmtTime(ev.start_time, false)), statusBadge(ev.recording_status, ev)),
      h("div", { class: "tile-s" }, hd ? fmtDay(ev.start_time) + " · Manuel 3 MP çekim" : fmtDay(ev.start_time) + " · " + ev.person_count + " kişi · İnsan algılama")));
}
export function recordingCard(ev, onOpen) {
  const hd = isManual3mp(ev);
  return h("button", { class: "rcard", type: "button", onclick: () => onOpen(ev), "aria-label": "Kayıt " + ev.id },
    thumb(ev, { dur: true }),
    h("div", { class: "rcard-body" }, h("div", { class: "spread" }, h("span", { class: "erow-t num" }, fmtDay(ev.start_time) + " · " + fmtTime(ev.start_time, false)), statusBadge(ev.recording_status, ev)),
      h("div", { class: "erow-s" }, h("span", null, hd ? "Manuel 3 MP çekim" : ev.person_count + " kişi"),
        h("span", { class: "dot-sep" }, hd ? photoResLabel(ev) : (ev.has_video ? fmtBytes(ev.video_size_bytes) : "Video yok")),
        ev.clip_count > 1 ? h("span", { class: "dot-sep" }, ev.clip_count + " klip") : null)));
}
export function photoCell(ev, onOpen) {
  const hd = isManual3mp(ev);
  return h("button", { class: "pcell", type: "button", onclick: () => onOpen(ev), "aria-label": (hd ? "Manuel 3 MP fotoğraf " : "Fotoğraf — olay ") + ev.id },
    h("img", { src: ev.photo_url, alt: (hd ? "Manuel 3 MP çekim " : "Olay ") + ev.id, loading: "lazy", decoding: "async" }),
    hd ? h("span", { class: "dur" }, "3 MP") : null);
}
export function groupByDay(events) {
  const now = new Date(); const key = (d) => d.getFullYear() * 400 + d.getMonth() * 32 + d.getDate();
  const today = key(now), yest = key(new Date(now.getTime() - 86400000));
  const groups = []; const map = new Map();
  for (const e of events) {
    const d = new Date(e.start_time), k = key(d);
    if (!map.has(k)) { const g = { label: k === today ? "Bugün" : k === yest ? "Dün" : d.toLocaleDateString("tr-TR", { day: "numeric", month: "long", weekday: "long" }), items: [] }; map.set(k, g); groups.push(g); }
    map.get(k).items.push(e);
  }
  return groups;
}

/* ================================================================ ölçüm / durum modülleri */
export function storageGauge(st) {
  if (!st) return skeleton("rows", 1);
  const p = Math.min(100, st.percent_of_limit), tone = !st.can_record ? "danger" : p > 80 ? "warn" : "";
  const g = h("div", { class: "gauge", "data-tone": tone, "data-zero": p < 0.5 ? "1" : "0", role: "img", "aria-label": "Depolama kullanımı yüzde " + (p < 1 ? "1'den az" : Math.round(p)) });
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", "0 0 120 120");
  for (const [cls, r] of [["g-bg", 52], ["g-fg", 52]]) { const c = document.createElementNS(NS, "circle"); c.setAttribute("class", cls); c.setAttribute("cx", 60); c.setAttribute("cy", 60); c.setAttribute("r", r); svg.append(c); }
  g.append(svg, h("div", { class: "gauge-c" }, h("b", null, p < 1 ? "<1%" : Math.round(p) + "%"), h("span", null, "sınırın")));
  requestAnimationFrame(() => g.style.setProperty("--p", p));
  return h("div", { class: "stack" }, h("div", { class: "storage-row" }, g, h("div", { class: "stat" }, h("div", { class: "stat-v" }, fmtBytes(st.recordings_bytes), h("small", null, "/ " + fmtBytes(st.max_bytes))), h("div", { class: "stat-l" }, st.recordings_files + " dosya · diskte " + fmtBytes(st.disk_free_bytes) + " boş"))),
    !st.can_record ? h("div", { class: "note", "data-tone": "danger" }, icon("triangle-alert", 18), h("span", null, st.blocked_reason)) : null);
}
export function alertsBlock(warnings) {
  return h("div", { class: "stack" }, warnings.map((w) => h("div", { class: "note", "data-tone": "warn" }, icon("triangle-alert", 18), h("span", null, w))));
}
export function healthModule() {
  const d = derive(store.status), rows = [["Kamera", d.camera], ["İnsan algılama", d.detection], ["Video kaydı", d.recording]];
  return h("div", { class: "health" }, h("div", { class: "spread", style: null }, h("div", null, h("div", { class: "eyebrow" }, "Sistem sağlığı"), h("div", { class: "health-big", style: null }, d.headline.text))), h("div", { class: "hair" }),
    ...rows.map(([t, v]) => h("div", { class: "health-row" }, sdot(v.tone, v.text === "Kayıtta"), h("div", { class: "grow" }, h("div", { class: "t" }, t), h("div", { class: "s" }, v.sub || " ")), h("b", { class: "num", style: null }, v.text))));
}

/* aktivite çubukları (gerçek /api/timeline) */
export function activityBars(data, onPick, selectedStart) {
  const max = Math.max(1, ...data.buckets.map((b) => b.count));
  const daily = data.bucket_hours >= 24;
  const label = (b) => { const t = new Date(b.start); return (daily ? t.toLocaleDateString("tr-TR", { day: "numeric", month: "short" }) : String(t.getHours()).padStart(2, "0") + ":00") + " — " + b.count + " olay" + (b.failed ? " (" + b.failed + " başarısız)" : ""); };
  const bars = data.buckets.map((b) => h("button", { class: "bar", type: "button", title: label(b), "aria-label": label(b), "aria-pressed": selectedStart === b.start ? "true" : "false", "data-has": b.count ? "1" : "0", "data-failed": b.failed ? "1" : "0",
    onclick: () => onPick && onPick(b, data.bucket_hours) }, (() => { const i = h("i"); i.style.setProperty("--h", Math.round((b.count / max) * 100)); return i; })()));
  const first = new Date(data.buckets[0].start), mid = new Date(data.buckets[Math.floor(data.buckets.length / 2)].start);
  const fmt = (d) => daily ? d.toLocaleDateString("tr-TR", { day: "numeric", month: "short" }) : String(d.getHours()).padStart(2, "0") + ":00";
  return h("div", null, h("div", { class: "bars", role: "group", "aria-label": "Olay sayısı" }, bars), h("div", { class: "bars-axis" }, h("span", null, fmt(first)), h("span", null, fmt(mid)), h("span", null, "şimdi")));
}

/* ================================================================ VideoPlayer / olay penceresi (GlassModal ↔ BottomSheet) */
export async function openViewer(evBrief) {
  const hdBrief = isManual3mp(evBrief);
  const content = h("div", { class: "stack" }, skeleton("rows", 2));
  const title = h("span", { class: "cluster nowrap", style: null }, h("span", null, (hdBrief ? "Manuel 3 MP #" : "Olay #") + evBrief.id), statusBadge(evBrief.recording_status, evBrief));
  const sheet = openSheet({ title, content, ariaLabel: (hdBrief ? "Manuel 3 MP fotoğraf " : "Olay ") + evBrief.id + " ayrıntıları", className: "viewer", onClose: () => { const v = sheet.el.querySelector("video"); if (v) { v.pause(); v.removeAttribute("src"); v.load(); } } });
  let ev;
  try { ev = await api("/api/events/" + evBrief.id); }
  catch (e) { clear(content); content.append(emptyState({ icon: "triangle-alert", tone: "danger", title: "Yüklenemedi", text: e.message, action: btn("Tekrar dene", { size: "sm", icon: "refresh-cw", onclick: () => { sheet.close(); openViewer(evBrief); } }) })); return; }
  clear(content);
  const hd = isManual3mp(ev);
  const clips = ev.clips.filter((c) => c.playable);
  const player = h("div", { class: "player" });
  const clipRow = h("div", { class: "seg-scroll", style: null });
  const actions = h("div", { class: "cluster" });
  const details = h("div", { class: "surface-solid pad-sm" });
  let current = null, mode = clips.length ? "video" : "photo";
  const showPhoto = () => {
    clear(player);
    player.append(ev.photo_url ? h("img", { src: ev.photo_url, alt: hd ? "Manuel 3 MP fotoğraf" : "Olay fotoğrafı" }) : h("div", { class: "cam-overlay" }, emptyState({ icon: "image", title: "Önizleme fotoğrafı yok", text: "Bu olay için fotoğraf kaydedilmedi." })));
    clear(actions);
    if (ev.photo_download_url) {
      const lbl = hd ? "3 MP fotoğrafı indir" + (ev.photo_size_bytes ? " · " + fmtBytes(ev.photo_size_bytes) : "") : "Fotoğrafı indir";
      actions.append(btn(lbl, { href: ev.photo_download_url, download: true, icon: "download", variant: "primary", block: !ev.raw_photo_download_url }));
    }
    if (ev.raw_photo_download_url) {
      actions.append(btn("Ham orijinali indir", { href: ev.raw_photo_download_url, download: true, icon: "download", variant: "ghost" }));
    }
  };
  const showClip = (c) => {
    current = c; clear(player);
    const spin = h("div", { class: "cam-overlay" }, emptyState({ icon: "loader-circle", title: "Video yükleniyor" })); spin.querySelector(".ico").classList.add("spin");
    const v = h("video", { controls: true, playsinline: true, preload: "metadata", poster: ev.photo_url || null, "aria-label": "Olay videosu" });
    v.addEventListener("loadeddata", () => spin.remove()); v.addEventListener("canplay", () => spin.remove());
    v.addEventListener("error", () => { spin.remove(); player.append(h("div", { class: "cam-overlay" }, emptyState({ icon: "video-off", tone: "danger", title: "Video oynatılamadı",
      text: c.browser_playable ? "Dosya yüklenemedi. Tekrar deneyin veya indirin." : "Bu video biçimi tarayıcıda oynatılamıyor; indirip oynatın.", action: btn("İndir", { href: c.download_url, download: true, icon: "download", size: "sm" }) }))); });
    v.src = c.video_url; player.append(v, spin);
    clear(actions); actions.append(btn("Videoyu indir · " + fmtBytes(c.file_size), { href: c.download_url, download: true, icon: "download", variant: "primary", block: true }));
    renderDetails(c);
  };
  const renderDetails = (c) => {
    clear(details);
    const rows = hd
      ? [["Kaynak", "Manuel 3 MP çekim"], ["Tarih", fmtDateTime(ev.start_time)], ["Çözünürlük", photoResLabel(ev)],
         ["Dosya boyutu", ev.photo_size_bytes ? fmtBytes(ev.photo_size_bytes) : "–"], ["Kamera", ev.camera_source]]
      : [["Başlangıç", fmtDateTime(ev.start_time)], ["Bitiş", ev.end_time ? fmtDateTime(ev.end_time) : "Sürüyor"], ["Süre", fmtDur(ev.duration_seconds)], ["Kişi (maks.)", ev.person_count], ["Güven (maks.)", pct(ev.confidence)], ["Kamera", ev.camera_source]];
    if (hd && ev.raw_photo_download_url) rows.push(["Orijinal dosya", "Korundu (tekrar sıkıştırılmadı)"]);
    if (c) rows.push(["Çözünürlük", c.width + "×" + c.height + " · " + c.fps + " FPS"], ["Codec", c.codec + (c.browser_playable ? " · tarayıcı uyumlu" : " · tarayıcıda oynamayabilir")], ["Boyut", fmtBytes(c.file_size)]);
    details.append(h("dl", { class: "kv" }, rows.flatMap(([k, v]) => [h("dt", null, k), h("dd", null, String(v))])));
    if (c && c.status === "INTERRUPTED") details.append(h("div", { class: "note", "data-tone": "warn", style: null }, icon("triangle-alert", 18), h("span", null, "Kayıt kesildi" + (c.error ? ": " + c.error : "") + ". Dosya geçerli ve oynatılabilir.")));
  };
  const kids = [player];
  if (clips.length) {
    const opts = [];
    if (ev.photo_url) opts.push({ value: "video", label: "Video", icon: "film" }, { value: "photo", label: "Fotoğraf", icon: "image" });
    if (opts.length) { const sg = segmented(opts, { value: "video", block: true, label: "Medya türü", onChange: (v) => { mode = v; if (v === "photo") showPhoto(); else showClip(current || clips[0]); } }); kids.push(sg.el); }
    if (clips.length > 1) { const cs = segmented(clips.map((c) => ({ value: c.id, label: "Klip " + c.clip_index + " · " + fmtDur(c.duration_seconds) })), { value: clips[0].id, scroll: true, label: "Klip seçimi", onChange: (id) => { showClip(clips.find((c) => c.id === id)); } }); kids.push(cs.el); }
    kids.push(actions, details); append(content, kids); showClip(clips[0]);
  } else {
    showPhoto();
    const note = hd ? null : h("div", { class: "note", "data-tone": ev.error ? "danger" : "" }, icon("info", 18), h("span", null,
      ev.recording_status === "RECORDING" || ev.recording_status === "FINALIZING" ? "Video henüz tamamlanmadı." : ev.error ? "Video yok: " + ev.error : ev.recording_status === "PHOTO_ONLY" ? "Bu olay yalnızca fotoğraf olarak kaydedildi." : "Bu olay için oynatılabilir video yok."));
    append(content, [player, actions, note, details]); renderDetails(null);
  }
}

/* ================================================================ oturum: çıkış + kullanıcı menüsü */
export async function logout() {
  try { await api("/api/auth/logout", { method: "POST" }); } catch (e) { /* oturum zaten düşmüş olabilir */ }
  try {
    if ("serviceWorker" in navigator && navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage({ type: "CLEAR_CACHES" });
    if (window.caches) { const keys = await caches.keys(); await Promise.all(keys.map((k) => caches.delete(k))); }
    sessionStorage.clear();
  } catch (e) { /* yut */ }
  location.replace("/login");
}
export async function confirmLogout() {
  const ok = await confirmDialog({ title: "Oturumu kapat?", text: "Bu cihazdaki oturumunuz sonlandırılır. Tekrar giriş yapmanız gerekir.", confirmLabel: "Oturumu kapat", icon: "log-out" });
  if (ok) await logout();
}
export function userMenu(sc, session, navigate) {
  const btnEl = h("button", { class: "userbtn", type: "button", "aria-haspopup": "menu", "aria-expanded": "false" }, h("span", { class: "avatar" }, (session.username || "?")[0]), h("span", null, session.username), icon("chevron-down", 16));
  const wrap = h("div", { class: "menu-anchor" }, btnEl);
  let menu = null;
  const close = () => { if (menu) { menu.remove(); menu = null; btnEl.setAttribute("aria-expanded", "false"); } };
  btnEl.addEventListener("click", (e) => {
    e.stopPropagation();
    if (menu) return close();
    menu = surface("elev", { class: "menu", role: "menu" },
      h("div", { class: "menu-head" }, h("div", null, session.username), h("div", { class: "muted", style: null }, "Yönetici · boşta " + session.idle_timeout_minutes + " dk")),
      h("button", { class: "menu-item", role: "menuitem", type: "button", onclick: () => { close(); navigate("settings"); } }, icon("settings", 18), "Ayarlar"),
      h("button", { class: "menu-item", role: "menuitem", type: "button", "data-danger": "1", onclick: () => { close(); confirmLogout(); } }, icon("log-out", 18), "Oturumu kapat"));
    wrap.append(menu); btnEl.setAttribute("aria-expanded", "true"); menu.querySelector(".menu-item").focus();
  });
  const away = (e) => { if (menu && !wrap.contains(e.target)) close(); };
  const esc = (e) => { if (e.key === "Escape") { close(); btnEl.focus(); } };
  document.addEventListener("click", away); document.addEventListener("keydown", esc);
  sc.add(() => { document.removeEventListener("click", away); document.removeEventListener("keydown", esc); });
  return wrap;
}
/* ================================================================ Phase 3A: PIR sensörü + Buzzer/Alarm kontrolü */
export function pirStateInfo(pir) {
  if (!pir || !pir.enabled) return { text: "Kapalı", tone: "" };
  switch (pir.state) {
    case "warming_up":
      return { text: "Kalibrasyon" + (pir.warmup_remaining_seconds > 0 ? " · " + Math.ceil(pir.warmup_remaining_seconds) + " sn" : ""), tone: "warn" };
    case "motion":
      return { text: "Hareket Algılandı", tone: "danger" };
    case "idle":
      return { text: "Hazır · Sakin", tone: "ok" };
    case "offline":
      return { text: "Çevrimdışı", tone: "danger" };
    case "unknown":
      return { text: "Bilinmiyor", tone: "warn" };
    default:
      return { text: "Telemetri bekleniyor", tone: "" };
  }
}

export function sensorsAlarmPanel(sc, { compact = false } = {}) {
  const wrap = h("div", { class: compact ? "stack" : "cols-2" });
  const pirHost = surface(compact ? "solid" : "glass", { class: "pad" });
  const alarmHost = surface(compact ? "solid" : "glass", { class: "pad" });
  wrap.append(pirHost, alarmHost);

  let pirEvents = [];
  let pirLoaded = false;
  let busy = false;

  const updateRule = async (patch, okMsg) => {
    if (busy) return;
    busy = true;
    try {
      await api("/api/alarm/config", { method: "POST", body: patch });
      if (okMsg) toast(okMsg, "ok");
      await store.refresh();
    } catch (er) {
      toast(er.message || "Alarm ayarı güncellenemedi", "danger");
      await store.refresh();
    } finally {
      busy = false;
    }
  };

  const triggerManual = async (start) => {
    if (busy) return;
    busy = true;
    try {
      await api(start ? "/api/alarm/trigger" : "/api/alarm/stop", { method: "POST", body: {} });
      toast(start ? "Buzzer manuel olarak başlatıldı" : "Alarm durduruldu", start ? "warn" : "ok");
      await store.refresh();
    } catch (er) {
      toast(er.message || "Buzzer komutu başarısız", "danger");
    } finally {
      busy = false;
    }
  };

  const render = () => {
    const s = store.status;
    const pir = s && s.pir;
    const alarm = s && s.alarm;

    /* ---- PIR Kartı ---- */
    clear(pirHost);
    const pInfo = pirStateInfo(pir);
    const pirHead = h("div", { class: "sec-head" },
      h("h2", { class: "sec-title" }, icon("radio", 17), " PIR Hareket Sensörü"),
      badge(pInfo.text, pInfo.tone));
    const pirSub = h("p", { class: "muted pir-sub" },
      pir ? "GPIO" + pir.gpio + " · Kızılötesi hareket algılar (tek başına insan doğrulaması değildir)" : "Sensör verisi bekleniyor…");

    const pirMeta = h("div", { class: "pir-metrics" },
      h("div", { class: "pir-metric" }, h("span", { class: "pir-ml" }, "Son hareket"), h("b", { class: "num" }, pir && pir.last_motion_at ? fmtAgo(pir.last_motion_at) : "Yok")),
      h("div", { class: "pir-metric" }, h("span", { class: "pir-ml" }, "Bugün"), h("b", { class: "num" }, pir ? pir.today_events : "–")),
      h("div", { class: "pir-metric" }, h("span", { class: "pir-ml" }, "Toplam"), h("b", { class: "num" }, pir ? pir.total_events : "–")));

    const hist = h("div", { class: "pir-list" });
    if (!pirLoaded) {
      hist.append(skeleton("rows", 2));
    } else if (!pirEvents.length) {
      hist.append(h("div", { class: "pir-empty muted" }, "Henüz PIR hareket olayı kaydedilmedi."));
    } else {
      pirEvents.forEach((ev) => {
        hist.append(h("div", { class: "pir-item" },
          sdot(ev.yolo_person_seen ? "ok" : "warn"),
          h("div", { class: "grow" },
            h("div", { class: "pir-it" }, fmtTime(ev.started_at, false) + (ev.duration_seconds != null ? " · " + fmtDur(ev.duration_seconds) : " · sürüyor")),
            h("div", { class: "pir-is" }, ev.yolo_person_seen ? "PIR hareketi · aynı anda YOLO kişi görüldü" : "PIR hareketi · insan doğrulaması yok")),
          badge(ev.yolo_person_seen ? "PIR+YOLO" : "PIR", ev.yolo_person_seen ? "ok" : "")));
      });
    }
    pirHost.append(pirHead, pirSub, pirMeta, h("div", { class: "hair" }), h("div", { class: "eyebrow" }, "Son hareket geçmişi"), hist);

    /* ---- Alarm & Buzzer Kartı ---- */
    clear(alarmHost);
    const hwReady = Boolean(alarm && alarm.hardware_enabled);
    const alarmBadge = !alarm
      ? badge("Bekleniyor", "")
      : !hwReady
        ? badge("Donanım bağlı değil", "warn")
        : alarm.active
          ? badge("Çalıyor", "danger")
          : alarm.armed
            ? badge("Kurulu", "ok")
            : badge("Kapalı", "");

    const alarmHead = h("div", { class: "sec-head" },
      h("h2", { class: "sec-title" }, icon(hwReady && alarm.armed ? "shield-alert" : "bell-off", 17), " Alarm ve Buzzer"),
      alarmBadge);

    const hwBanner = (!hwReady)
      ? h("div", { class: "note", "data-tone": "warn" }, icon("lock", 17),
        h("span", null, "Buzzer donanımı henüz bağlı/doğrulanmış değil (Phase 3B). Gerçek GPIO" + (alarm ? alarm.gpio : 14) + " çıkışı güvenlik gereği kapalı ve devre dışıdır."))
      : null;

    const rules = h("div", { class: "alarm-rules" },
      h("div", { class: "alarm-rule" },
        h("div", { class: "grow" },
          h("div", { class: "t" }, "Alarm sistemi"),
          h("div", { class: "s" }, hwReady ? (alarm.armed ? "Kurulu — seçili kurallarda çalar" : "Kapalı — otomatik alarm çalmaz") : "Phase 3B donanım doğrulamasına kadar kilitli")),
        toggle({ checked: Boolean(alarm && alarm.armed), disabled: !hwReady, label: "Alarm sistemi", onChange: (v) => updateRule({ armed: v }, v ? "Alarm sistemi kuruldu" : "Alarm sistemi kapatıldı") })),
      h("div", { class: "alarm-rule" },
        h("div", { class: "grow" },
          h("div", { class: "t" }, "PIR hareket kuralı"),
          h("div", { class: "s" }, hwReady ? "PIR hareketi algılandığında alarmı tetikle" : "Ön kural (donanım aktif olduğunda geçerli)")),
        toggle({ checked: Boolean(alarm && alarm.pir_alarm_enabled), disabled: !alarm, label: "PIR alarm kuralı", onChange: (v) => updateRule({ pir_alarm_enabled: v }, v ? "PIR alarm kuralı açıldı" : "PIR alarm kuralı kapatıldı") })),
      h("div", { class: "alarm-rule" },
        h("div", { class: "grow" },
          h("div", { class: "t" }, "YOLO insan kuralı"),
          h("div", { class: "s" }, hwReady ? "YOLO insan algıladığında alarmı tetikle" : "Ön kural (donanım aktif olduğunda geçerli)")),
        toggle({ checked: Boolean(alarm && alarm.yolo_alarm_enabled), disabled: !alarm, label: "YOLO alarm kuralı", onChange: (v) => updateRule({ yolo_alarm_enabled: v }, v ? "YOLO alarm kuralı açıldı" : "YOLO alarm kuralı kapatıldı") })));

    const startBtn = btn("Alarmı Başlat", {
      variant: "danger", size: "sm", icon: "shield-alert",
      disabled: !hwReady || Boolean(alarm && alarm.active),
      onclick: () => triggerManual(true),
    });
    const stopBtn = btn("Alarmı Durdur", {
      variant: "ghost", size: "sm", icon: "bell-off",
      disabled: !hwReady && !(alarm && alarm.active),
      onclick: () => triggerManual(false),
    });
    const actions = h("div", { class: "alarm-actions" }, startBtn, stopBtn);
    const foot = h("p", { class: "muted pir-foot" },
      alarm
        ? "Süre sınırı: " + alarm.duration_seconds + " sn (maks. " + alarm.max_duration_seconds + " sn) · Bekleme: " + alarm.cooldown_seconds + " sn · Aday pin GPIO" + alarm.gpio
        : "Varsayılan durum: kapalı ve sessiz.");

    alarmHost.append(alarmHead, hwBanner, rules, actions, foot);
  };

  const loadPir = async () => {
    try {
      const d = await api("/api/pir/events?limit=4");
      pirEvents = d.events || [];
      pirLoaded = true;
      render();
    } catch (e) {
      pirLoaded = true;
      render();
    }
  };

  render();
  loadPir();
  sc.add(store.on("status", render));
  sc.add(store.on("dirty", loadPir));
  return wrap;
}
export { icon, toast };
