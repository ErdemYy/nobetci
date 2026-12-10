// Sayfalar. Masaüstü: kamera sahnesi + bilgi rayı + film şeridi. iPhone: yerel uygulama hissi veren ayrı kompozisyonlar. Tüm veri gerçek API'den.
import { api, ApiError, setCsrf } from "./api.js";
import { activityBars, alertsBlock, cameraViewport, confirmLogout, derive, eventRow, healthModule, openViewer, pirStateInfo, sensorsAlarmPanel, statusBadge, statusPills, storageGauge, thumb, tile } from "./components.js";
import { icon } from "./icons.js";
import { createList } from "./lists.js";
import * as prefs from "./prefs.js";
import { cameraConnectionPanel } from "./camera_connection_panel.js";
import { presentationAdminPanel } from "./presentation_panel.js";
import { telegramAdminPanel } from "./telegram_panel.js";
import { store } from "./store.js";
import { badge, btn, emptyState, errorState, openSheet, passwordField, sdot, segmented, setLoading, skeleton, surface, toast, toggle } from "./ui.js";
import { append, clear, fmtAgo, fmtBytes, fmtDateTime, fmtDur, fmtTime, h, lastSeen, pct } from "./util.js";

/* ---------------------------------------------------------------- yardımcılar */
const kv = (rows) => h("dl", { class: "kv" }, rows.flatMap(([k, v, mono]) => [h("dt", null, k), h("dd", { class: mono ? "mono" : "" }, v == null ? "–" : String(v))]));
function loader(host, fetcher, render, { skel = () => skeleton("rows", 3) } = {}) {
  let gen = 0;
  const run = async () => {
    const my = ++gen;
    if (!host.firstChild) host.append(skel());
    try { const d = await fetcher(); if (my !== gen) return; clear(host); host.append(render(d)); }
    catch (e) { if (my !== gen || (e instanceof ApiError && e.code === "aborted")) return; clear(host); host.append(errorState(e, run)); }
  };
  run();
  return run;
}
const secHead = (title, right) => h("div", { class: "sec-head" }, h("h2", { class: "sec-title" }, title), right || null);

/* ---------------------------------------------------------------- canlı izleme kamera kaynağı seçici */
function cameraSourceSwitcher(sc, { compact = false } = {}) {
  const bar = surface("glass", { class: compact ? "pad-sm" : "pad-sm" });
  bar.style.display = "flex";
  bar.style.flexWrap = "wrap";
  bar.style.alignItems = "center";
  bar.style.justifyContent = "space-between";
  bar.style.gap = "10px";

  let current = "esp32";
  let busy = false;

  const inferFromStore = () => {
    const src = String((store.status && store.status.camera && store.status.camera.source) || "");
    if (src.startsWith("webcam")) return "webcam";
    if (src.startsWith("esp32")) return "esp32";
    return current;
  };

  const render = () => {
    clear(bar);
    const s = store.status;
    const cam = (s && s.camera) || {};
    const ok = Boolean(store.online && cam.connected);
    const resTxt = cam.width ? cam.width + "×" + cam.height + (cam.backend ? " · " + cam.backend : "") : "";
    const statusEl = ok
      ? badge(resTxt || "Canlı", "ok")
      : badge(cam.state === "connecting" ? "Bağlanıyor…" : "Kullanılamıyor", cam.state === "connecting" ? "warn" : "danger");

    const seg = segmented(
      [
        { value: "esp32", label: "ESP32-CAM" },
        { value: "webcam", label: compact ? "Webcam" : "Bilgisayar Kamerası" },
      ],
      {
        value: current,
        label: "Kamera kaynağı",
        onChange: async (next) => {
          if (busy || next === current) return;
          busy = true;
          try {
            const d = await api("/api/camera/source", { method: "POST", body: { source: next }, timeout: 12000 });
            current = d.source_type || next;
            toast(current === "webcam" ? "Kamera kaynağı: Bilgisayar Kamerası" : "Kamera kaynağı: ESP32-CAM", "ok");
            store.refresh && store.refresh();
          } catch (er) {
            toast(er.message || "Kamera kaynağı değiştirilemedi", "danger");
          } finally {
            busy = false;
            render();
          }
        },
      }
    );

    const left = h("div", { class: "cluster nowrap" },
      icon(current === "webcam" ? "laptop" : "camera", 16),
      h("strong", { style: "font-size:13px" }, compact ? "Kaynak" : "Kamera Kaynağı"),
      statusEl);
    bar.append(left, seg.el);
    if (!ok && cam.error) {
      bar.append(h("div", { class: "muted", style: "width:100%;font-size:12px;color:var(--danger)" }, cam.error));
    }
  };

  current = inferFromStore();
  render();
  api("/api/camera/connection").then((d) => {
    if (d && d.source_type) {
      current = d.source_type;
      render();
    }
  }).catch(() => {});
  sc.add(store.on("status", () => {
    const inferred = inferFromStore();
    if (inferred !== current && !busy) current = inferred;
    render();
  }));
  return bar;
}

/* ---------------------------------------------------------------- parola değiştirme (ayarlar + zorunlu ilk giriş) */
export function passwordForm({ forced = false, onDone }) {
  const cur = passwordField({ id: "pw-cur", label: forced ? "Mevcut (geçici) parola" : "Mevcut parola", autocomplete: "current-password" });
  const nw = passwordField({ id: "pw-new", label: "Yeni parola", autocomplete: "new-password" });
  const nw2 = passwordField({ id: "pw-new2", label: "Yeni parola (tekrar)", autocomplete: "new-password" });
  const msg = h("p", { class: "form-msg", role: "alert", "aria-live": "assertive" });
  const submit = btn(forced ? "Parolayı belirle ve devam et" : "Parolayı değiştir", { variant: "primary", size: "lg", block: true, type: "submit" });
  const form = h("form", { class: "form-stack", novalidate: true }, cur.el, nw.el, h("p", { class: "hint" }, "En az 12 karakter. Kullanıcı adınızı ve yaygın parolaları içermemelidir."), nw2.el, msg, submit);
  const fail = (t) => { msg.dataset.tone = "danger"; msg.textContent = t; };
  form.addEventListener("submit", async (e) => {
    e.preventDefault(); msg.textContent = ""; [cur, nw, nw2].forEach((f) => f.invalid(false));
    if (!cur.input.value) { cur.invalid(true); return fail("Mevcut parolayı girin."); }
    if (nw.input.value !== nw2.input.value) { nw2.invalid(true); return fail("Yeni parolalar eşleşmiyor."); }
    setLoading(submit, true);
    try {
      const r = await api("/api/auth/password", { method: "POST", body: { current_password: cur.input.value, new_password: nw.input.value } });
      if (r.csrf_token) setCsrf(r.csrf_token);
      form.reset(); toast("Parola değiştirildi. Oturumunuz yenilendi, diğer oturumlar kapatıldı.", "ok"); onDone && onDone();
    } catch (er) { fail(er.message); if (er.code === "invalid_credentials") cur.invalid(true); else nw.invalid(true); }
    setLoading(submit, false);
  });
  return form;
}
export function openPasswordSheet() {
  const sheet = openSheet({ title: "Parolayı değiştir", className: "narrow", content: passwordForm({ onDone: () => sheet.close() }) });
}

/* ================================================================= MASAÜSTÜ */
export function overviewDesktop(sc, ctx) {
  const cam = cameraViewport(sc, { name: "CAM-01" });
  const rail = h("div", { class: "rail" });
  let lastEv = null;
  const renderRail = () => {
    const s = store.status, d = derive(s), rec = s && s.recording;
    clear(rail);
    if (d.warnings.length) rail.append(alertsBlock(d.warnings));
    rail.append(surface("glass", null, healthModule()));
    const active = rec && rec.active;
    const feat = surface("glass", { class: "event-feature" });
    const t = lastEv ? thumb(lastEv, { play: false }) : h("div", { class: "thumb" }, h("div", { class: "none" }, icon("film", 26)));
    t.append(h("div", { class: "over" }, h("div", { class: "eyebrow" }, active ? "Şu an kaydediliyor" : "Son olay"),
      h("div", { class: "health-big" }, active ? "Olay #" + rec.event_id + " · " + fmtDur(rec.elapsed_seconds) : lastEv ? fmtTime(lastEv.start_time, false) + " · " + (lastEv.is_manual_3mp ? "Manuel 3 MP" : lastEv.person_count + " kişi") : "Henüz olay yok")));
    feat.append(t, h("div", { class: "foot" }, active ? h("span", { class: "cluster nowrap" }, sdot("danger", true), h("span", null, "Tampon " + rec.buffer.seconds + " sn")) : lastEv ? statusBadge(lastEv.recording_status, lastEv) : h("span", { class: "muted" }, "Kameranın önüne geçildiğinde görünür"),
      lastEv ? btn(lastEv.has_video ? "İzle" : "Aç", { size: "sm", variant: "primary", icon: lastEv.has_video ? "play" : "image", onclick: () => openViewer(lastEv) }) : null));
    rail.append(feat, surface("glass", null, secHead("Depolama"), storageGauge(s && s.storage)));
  };
  renderRail(); sc.add(store.on("status", renderRail));
  const refreshLast = async () => { try { const d = await api("/api/events?limit=1"); lastEv = d.events[0] || null; renderRail(); } catch (e) { /* kart boş kalır */ } };
  refreshLast(); sc.add(store.on("dirty", refreshLast));

  /* aktivite çubukları + film şeridi (gerçek /api/timeline ve /api/events) */
  const PER = { day: { hours: 24, bucket: 1 }, week: { hours: 168, bucket: 24 }, month: { hours: 720, bucket: 24 } };
  let per = "day";
  const barsHost = h("div"), tilesHost = h("div");
  const run = () => {
    const p = PER[per], since = new Date(Date.now() - p.hours * 3600e3).toISOString();
    loader(barsHost, () => api("/api/timeline?hours=" + p.hours + "&bucket=" + p.bucket), (d) => activityBars(d, (b, span) => ctx.navigate("events", { hour: b.start, span }), null), { skel: () => h("div", { class: "skel", "data-ar": "bars" }) });
    loader(tilesHost, () => api("/api/events?limit=12&from=" + encodeURIComponent(since)), (d) => d.events.length
      ? h("div", { class: "scroller" }, d.events.map((e) => tile(e, openViewer)))
      : emptyState({ icon: "scan-eye", title: "Bu aralıkta olay yok", text: "İnsan algılandığında olaylar burada görünür." }), { skel: () => skeleton("tiles", 4) });
  };
  const seg = segmented([{ value: "day", label: "Gün" }, { value: "week", label: "Hafta" }, { value: "month", label: "Ay" }], { value: per, label: "Zaman aralığı", onChange: (v) => { per = v; run(); } });
  run(); sc.add(store.on("dirty", run)); sc.interval(run, 60000);
  const strip = surface("glass", { class: "strip-card" }, secHead("Olay zaman çizelgesi", h("div", { class: "cluster" }, seg.el, btn("Tümü", { variant: "ghost", size: "sm", icon: "chevron-right", onclick: () => ctx.navigate("events") }))),
    barsHost, h("div", { class: "hair" }), tilesHost);
  const camCol = h("div", { class: "stack" }, cameraSourceSwitcher(sc), cam);
  return h("div", { class: "page fade-in" }, h("div", { class: "ov" }, camCol, rail), sensorsAlarmPanel(sc), strip);
}

export function liveDesktop(sc) {
  const switcher = cameraSourceSwitcher(sc);
  const cam = cameraViewport(sc, { name: "CAM-01" });
  cam.style.width = "min(100%, calc((100dvh - 250px) * 1.3333))"; cam.style.margin = "0 auto";
  const info = h("div", { class: "cols-3" });
  const render = () => {
    const s = store.status, d = derive(s), ok = store.online && s && s.camera.connected;
    clear(info);
    append(info, [
      surface("glass", { class: "pad" }, h("div", { class: "stat-v num" }, ok ? s.person_count : "–", h("small", null, "kişi")), h("div", { class: "stat-l" }, "Şu an kadrajda · " + (ok ? "en yüksek güven " + pct(s.max_confidence || 0) : "kamera çevrimdışı"))),
      surface("glass", { class: "pad" }, h("div", { class: "stat-v num" }, ok ? (s.preview_fps || s.fps).toFixed(1) : "–", h("small", null, "FPS")), h("div", { class: "stat-l" }, "Önizleme · YOLO " + (ok && s.yolo_fps ? s.yolo_fps.toFixed(1) + " FPS" : "–") + " (" + (s ? s.detection.device.toUpperCase() : "–") + ")")),
      surface("glass", { class: "pad" }, h("div", { class: "stat-v" }, d.recording.text), h("div", { class: "stat-l" }, d.recording.sub || "Son algılama " + fmtAgo(lastSeen(s))))]);
  };
  render(); sc.add(store.on("status", render));
  return h("div", { class: "page fade-in" }, switcher, cam, info);
}

export function eventsDesktop(sc, ctx) {
  const list = createList(sc, { mode: "desktop", types: [{ value: "all", label: "Tüm olaylar" }, { value: "video", label: "Videolu" }, { value: "photo", label: "Fotoğraflı" }, { value: "failed", label: "Başarısız" }],
    layoutOf: () => "rows", initial: ctx.params && ctx.params.hour ? { hour: ctx.params.hour, hourSpan: ctx.params.span || 1 } : {} });
  const bars = h("div");
  const loadBars = () => loader(bars, () => api("/api/timeline?hours=24&bucket=1"), (d) => activityBars(d, (b) => list.setHour(b.start, 1), null), { skel: () => h("div", { class: "skel", "data-ar": "bars" }) });
  loadBars(); sc.add(store.on("dirty", loadBars));
  return h("div", { class: "page fade-in" }, surface("glass", { class: "pad" }, secHead("Son 24 saat", h("span", { class: "muted" }, "Bir saate dokunarak filtreleyin")), bars), surface("glass", { class: "pad-sm" }, list.el));
}

export function recordsDesktop(sc) {
  const list = createList(sc, { mode: "desktop", types: [{ value: "video", label: "Videolar", icon: "film" }, { value: "photo", label: "Fotoğraflar", icon: "images" }], layoutOf: (t) => (t === "photo" ? "photos" : "cards") });
  return h("div", { class: "page fade-in" }, list.el);
}

export function systemDesktop(sc) {
  const host = h("div", { class: "cols-3" });
  let sys = null;
  const render = () => {
    const s = store.status, d = derive(s), r = s && s.recording, st = s && s.storage;
    clear(host);
    if (!s) { host.append(skeleton("rows", 3)); return; }
    const mod = (title, v, rows) => surface("glass", { class: "pad" }, secHead(title, badge(v.text, v.tone)), h("div", { class: "muted" }, v.sub || " "), h("div", { class: "hair" }), kv(rows));
    append(host, [
      mod("Kamera", d.camera, [["Kaynak", s.camera.source, true], ["Hata", s.camera.error || "yok"], ["İşleme FPS", s.camera.connected ? s.fps.toFixed(1) : "–"]]),
      mod("İnsan algılama", d.detection, [["Cihaz", s.detection.device.toUpperCase()], ["Güven eşiği", s.detection.confidence_threshold], ["Hata", s.detection.error || "yok"]]),
      r && r.enabled ? mod("Video kaydı", d.recording, [["Codec", r.codec.name || "yok", true], ["Tarayıcı uyumlu", r.codec.browser_compatible == null ? "–" : r.codec.browser_compatible ? "evet" : "hayır"], ["Tampon", r.buffer.frames + " kare · " + fmtBytes(r.buffer.bytes)], ["Tahmini tampon RAM tavanı", fmtBytes(r.buffer.estimated_max_bytes)], ["Kuyruk taşması", r.dropped_frames_queue + " kare"], ["Son hata", r.last_error || "yok"]])
        : surface("glass", { class: "pad" }, emptyState({ icon: "video-off", title: "Video kaydı kapalı" })),
      surface("glass", { class: "pad" }, secHead("Depolama"), storageGauge(st)),
      surface("glass", { class: "pad" }, secHead("Ağ ve güvenlik"), sys ? kv([["Protokol", sys.network.secure_request ? "HTTPS" : "HTTP"], ["Güvenli bağlam (tarayıcı)", window.isSecureContext ? "evet" : "hayır"], ["Dinlenen adres", sys.network.host + ":" + sys.network.port, true], ["LAN modu", sys.network.lan_mode ? "açık" : "kapalı"], ["Oturum doğrulama", sys.network.auth_required ? "zorunlu" : "kapalı"], ["Boşta zaman aşımı", sys.network.session_idle_minutes + " dk"]]) : skeleton("rows", 2)),
      surface("glass", { class: "pad" }, secHead("Sistem"), sys ? kv([["Sürüm", sys.version], ["Başlangıç", fmtDateTime(sys.started_at)], ["Python", sys.python], ["OpenCV", sys.opencv], ["Torch", sys.torch || "–"], ["İşletim sistemi", sys.platform]]) : skeleton("rows", 2))]);
  };
  render(); sc.add(store.on("status", render));
  const fetchSys = async () => { try { sys = await api("/api/system"); render(); } catch (e) { /* iskelet kalır */ } };
  fetchSys(); sc.interval(fetchSys, 15000);
  return h("div", { class: "page fade-in" }, host, sensorsAlarmPanel(sc));
}

export function presentationDesktop(sc) {
  return h("div", { class: "page fade-in" }, presentationAdminPanel(sc));
}

/* ---- ayarlar (masaüstü + mobil ortak model) ---- */
function configModel(cfg, sys) {
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const sn = cfg.sensors || {};
  return [
    { title: "Algılama", rows: [["Model", cfg.detection.model], ["Güven eşiği", cfg.detection.confidence_threshold], ["Görüntü boyutu", cfg.detection.imgsz], ["İşleme FPS sınırı", cfg.detection.process_fps], ["Cihaz", String(cfg.detection.device).toUpperCase()]] },
    { title: "Video kaydı", rows: [["Video kaydı", cfg.recording.enabled ? "açık" : "kapalı"], ["Pre-event", cfg.recording.pre_event_seconds + " sn"], ["Post-event", cfg.recording.post_event_seconds + " sn"], ["Birleştirme penceresi", cfg.recording.merge_window_seconds + " sn"], ["Maks. klip süresi", cfg.recording.max_event_seconds + " sn"], ["Hedef video FPS", cfg.recording.video_fps], ["Tampon RAM tavanı", cfg.recording.buffer_max_mb + " MB"]] },
    { title: "Sensörler ve alarm (Phase 3A)", rows: [["PIR sensörü", sn.pir_enabled ? "etkin · GPIO" + sn.pir_gpio : "kapalı"], ["PIR kalibrasyon / bekleme", (sn.pir_warmup_seconds ?? 30) + " sn / " + (sn.pir_cooldown_seconds ?? 5) + " sn"], ["Telemetri portu", sn.esp32_telemetry_port ?? 82], ["Buzzer donanım kilidi", sn.buzzer_hardware_enabled ? "etkin · GPIO" + sn.buzzer_gpio : "kapalı (Phase 3B · aday GPIO" + (sn.buzzer_gpio ?? 14) + ")"], ["Alarm süre / bekleme", (sn.buzzer_duration_seconds ?? 5) + " sn (maks. " + (sn.buzzer_max_duration_seconds ?? 15) + " sn) / " + (sn.buzzer_cooldown_seconds ?? 15) + " sn"]] },
    { title: "Depolama sınırları", rows: [["Maks. kayıt boyutu", cfg.storage.max_storage_gb + " GB"], ["Min. boş disk", cfg.storage.min_free_gb + " GB"], ["Otomatik silme", "kapalı"]] },
    { title: "Bağlantı ve güvenlik", rows: [["Protokol", sys.network.secure_request ? "HTTPS" : "HTTP"], ["Güvenli bağlam (tarayıcı)", window.isSecureContext ? "evet" : "hayır"], ["Sunucu adresi", sys.network.host + ":" + sys.network.port], ["LAN modu", sys.network.lan_mode ? "açık" : "kapalı"], ["Özel ağ (Tailscale) vekili", sys.network.behind_proxy ? "açık" : "kapalı"], ["Uygulama modu", standalone ? "ana ekran (standalone)" : "tarayıcı"], ["Service worker", "serviceWorker" in navigator && navigator.serviceWorker.controller ? "etkin" : "yok"]] },
    { title: "Hakkında", rows: [["Uygulama", "Nöbetçi"], ["Açıklama", "Yapay Zekâ Destekli Akıllı Güvenlik Sistemi"], ["Sürüm", sys.version], ["Başlangıç", fmtDateTime(sys.started_at)], ["Python / OpenCV", sys.python + " / " + sys.opencv], ["Codec", sys.codec && sys.codec.name ? sys.codec.name : "–"]] },
  ];
}
const NOTE_RO = "Bu değerler sunucunun yapılandırmasından (.env) okunur; arayüzden değiştirilemez.";
const mrow = ({ tone, ic, title, sub, value, control, onclick, danger }) => {
  const kids = [ic ? h("span", { class: "ri tone-" + (tone || "gray") }, icon(ic, 18)) : null, h("span", { class: "rt" }, h("span", null, title), sub ? h("span", { class: "rs" }, sub) : null), value != null ? h("span", { class: "rv" }, String(value)) : null, control || null, onclick && !control ? icon("chevron-right", 18) : null];
  return onclick ? h("button", { class: "m-row", type: "button", onclick, "data-danger": danger ? "1" : null }, ...kids) : h("div", { class: "m-row" }, ...kids);
};
const appearanceGroup = () => h("div", { class: "m-group" },
  h("div", { class: "m-row m-row-col" }, h("div", { class: "cluster nowrap" }, h("span", { class: "ri tone-amber" }, icon("sun-moon", 18)), h("span", { class: "rt" }, h("span", null, "Tema"), h("span", { class: "rs" }, "Açık, koyu veya sistem tercihi (bu cihaz)"))),
    segmented([{ value: "light", label: "Açık", icon: "sun" }, { value: "dark", label: "Koyu", icon: "moon" }, { value: "system", label: "Sistem", icon: "laptop" }], { value: prefs.get("theme"), label: "Tema", block: true, onChange: (v) => prefs.set("theme", v) }).el),
  mrow({ tone: "blue", ic: "sliders-horizontal", title: "Cam saydamlığını azalt", sub: "Yüzeyleri katılaştırır, bulanıklığı kapatır (bu cihaz)", control: toggle({ checked: prefs.get("transparency") === "reduced", label: "Cam saydamlığını azalt", onChange: (v) => prefs.set("transparency", v ? "reduced" : "auto") }) }),
  mrow({ tone: "violet", ic: "activity", title: "Hareketi azalt", sub: "Geçiş ve yay animasyonlarını kapatır (bu cihaz)", control: toggle({ checked: prefs.get("motion") === "reduced", label: "Hareketi azalt", onChange: (v) => prefs.set("motion", v ? "reduced" : "auto") }) }),
  mrow({ tone: "green", ic: "scan-eye", title: "Kamera bilgi katmanı", sub: "Canlı görüntüdeki kişi sayısı ve FPS rozetleri (bu cihaz)", control: toggle({ checked: prefs.get("hud"), label: "Kamera bilgi katmanı", onChange: (v) => prefs.set("hud", v) }) }));
const accountGroup = (session) => h("div", { class: "m-group" },
  mrow({ tone: "gray", ic: "user", title: "Kullanıcı", value: session.username }),
  mrow({ tone: "gray", ic: "clock", title: "Oturum zaman aşımı", sub: "Bu süre boşta kalınca oturum kapanır", value: session.idle_timeout_minutes + " dk" }),
  mrow({ tone: "blue", ic: "key-round", title: "Parolayı değiştir", sub: "Diğer oturumlar kapatılır", onclick: openPasswordSheet }),
  mrow({ tone: "red", ic: "log-out", title: "Oturumu kapat", onclick: confirmLogout, danger: true }));

export function settingsDesktop(sc, ctx) {
  const host = h("div", { class: "stack" });
  loader(host, async () => ({ cfg: await api("/api/config"), sys: await api("/api/system") }), ({ cfg, sys }) => h("div", { class: "stack" },
    h("div", { class: "note" }, icon("info", 18), h("span", null, NOTE_RO)),
    h("div", { class: "cols-2" }, configModel(cfg, sys).map((g) => surface("glass", { class: "pad" }, secHead(g.title), kv(g.rows))))));
  return h("div", { class: "page fade-in" },
    h("div", { class: "stack" }, h("div", { class: "group-title" }, "Kamera ve Bağlantı"), cameraConnectionPanel(sc)),
    h("div", { class: "stack" }, h("div", { class: "group-title" }, "Telegram Bildirimleri"), telegramAdminPanel(sc)),
    h("div", { class: "cols-2" },
      h("div", { class: "stack" }, h("div", { class: "group-title" }, "Görünüm · bu cihaz"), appearanceGroup()),
      h("div", { class: "stack" }, h("div", { class: "group-title" }, "Hesap ve oturum"), accountGroup(ctx.session))), host);
}

/* ================================================================= iPHONE */
export function homeMobile(sc, ctx) {
  const chips = statusPills(sc, { compact: true });
  const camWrap = h("div", { class: "m-cam" });
  if (prefs.get("homePreview")) camWrap.append(cameraViewport(sc, { name: "CAM-01" }));
  const stats = h("div", { class: "m-stats" });
  const renderStats = () => { const s = store.status, ok = store.online && s; clear(stats); append(stats, [
    h("div", { class: "m-stat" }, h("div", { class: "stat-v num" }, ok ? s.events.today : "–"), h("div", { class: "stat-l" }, "Bugünkü olay")),
    h("div", { class: "m-stat" }, h("div", { class: "stat-v num" }, ok && s.camera.connected ? s.person_count : "–", h("small", null, "kişi")), h("div", { class: "stat-l" }, "Şu an kadrajda"))]); };
  renderStats(); sc.add(store.on("status", renderStats));
  const alertHost = h("div");
  const renderAlerts = () => { clear(alertHost); const w = derive(store.status).warnings; if (w.length) alertHost.append(h("div", { class: "m-section" }, h("div", { class: "m-section-head" }, h("h2", null, "Kritik uyarılar")), alertsBlock(w))); };
  renderAlerts(); sc.add(store.on("status", renderAlerts));
  const recentHost = h("div");
  const refresh = loader(recentHost, () => api("/api/events?limit=4"), (d) => d.events.length ? surface("solid", { class: "pad-sm" }, d.events.map((e) => eventRow(e, openViewer)))
    : emptyState({ icon: "scan-eye", title: "Henüz olay yok", text: "İnsan algılandığında burada görünür." }));
  sc.add(store.on("dirty", refresh));
  return h("div", { class: "m-main fade-in" }, chips, cameraSourceSwitcher(sc, { compact: true }), camWrap, stats, alertHost,
    h("div", { class: "m-section" }, h("div", { class: "m-section-head" }, h("h2", null, "PIR ve Alarm")), sensorsAlarmPanel(sc, { compact: true })),
    h("div", { class: "m-section" }, h("div", { class: "m-section-head" }, h("h2", null, "Son olaylar"), btn("Tümü", { variant: "ghost", size: "sm", icon: "chevron-right", onclick: () => ctx.navigate("records") })), recentHost));
}

export function liveMobile(sc) {
  const switcher = cameraSourceSwitcher(sc, { compact: true });
  const cam = cameraViewport(sc, { name: "CAM-01" });
  const info = h("div", { class: "m-group m-extra" });
  const render = () => {
    const s = store.status, d = derive(s), ok = store.online && s && s.camera.connected;
    clear(info);
    append(info, [mrow({ tone: d.camera.tone === "ok" ? "green" : "red", ic: "camera", title: "Kamera", value: d.camera.text }), mrow({ tone: "blue", ic: "users", title: "Kişi sayısı", value: ok ? s.person_count : "–" }),
      mrow({ tone: "violet", ic: "gauge", title: "İşleme FPS", value: ok ? s.fps.toFixed(1) : "–" }), mrow({ tone: "amber", ic: "history", title: "Son algılama", value: fmtAgo(lastSeen(s)) }),
      mrow({ tone: d.recording.tone === "danger" ? "red" : "gray", ic: "circle-dot", title: "Kayıt", value: d.recording.text })]);
  };
  render(); sc.add(store.on("status", render));
  return h("div", { class: "m-main fade-in" }, switcher, h("div", { class: "m-cam" }, cam), info, h("p", { class: "m-foot m-extra" }, "Telefonu yatay çevirerek görüntüyü ekranı kaplayacak şekilde izleyebilirsiniz."));
}

export function recordsMobile(sc) {
  const list = createList(sc, { mode: "mobile", types: [{ value: "all", label: "Tümü" }, { value: "video", label: "Videolar" }, { value: "photo", label: "Fotoğraflar" }], layoutOf: (t) => (t === "video" ? "cards" : t === "photo" ? "photos" : "rows") });
  return h("div", { class: "m-main fade-in" }, list.el);
}

export function settingsMobile(sc, ctx) {
  const wrap = h("div", { class: "m-main fade-in" });
  const live = h("div", { class: "stack" });
  const renderLive = () => {
    const s = store.status, d = derive(s); clear(live);
    if (!s) return;
    live.append(h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Sistem durumu"), h("div", { class: "m-group" },
      mrow({ tone: d.camera.tone === "ok" ? "green" : "red", ic: "camera", title: "Kamera", sub: d.camera.sub, value: d.camera.text }), mrow({ tone: d.detection.tone === "ok" ? "green" : "amber", ic: "scan-eye", title: "İnsan algılama", value: d.detection.text }),
      mrow({ tone: d.recording.tone === "danger" ? "red" : "blue", ic: "circle-dot", title: "Video kaydı", value: d.recording.text }), mrow({ tone: "violet", ic: "gauge", title: "İşleme FPS", value: s.camera.connected ? s.fps.toFixed(1) : "–" }),
      s.pir ? mrow({ tone: pirStateInfo(s.pir).tone === "ok" ? "green" : pirStateInfo(s.pir).tone === "danger" ? "red" : "amber", ic: "radio", title: "PIR sensörü", sub: "GPIO" + s.pir.gpio, value: pirStateInfo(s.pir).text }) : null,
      s.alarm ? mrow({ tone: s.alarm.hardware_enabled ? (s.alarm.armed ? "green" : "gray") : "amber", ic: "bell-off", title: "Alarm / Buzzer", sub: s.alarm.hardware_enabled ? "GPIO" + s.alarm.gpio : "Phase 3B donanım bekleniyor", value: s.alarm.hardware_enabled ? (s.alarm.armed ? "Kurulu" : "Kapalı") : "Bağlı değil" }) : null)));
    if (s.storage) live.append(h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Depolama"), surface("solid", { class: "pad" }, storageGauge(s.storage))));
  };
  renderLive(); sc.add(store.on("status", renderLive));
  const dyn = h("div", { class: "stack" });
  loader(dyn, async () => ({ cfg: await api("/api/config"), sys: await api("/api/system") }), ({ cfg, sys }) => h("div", { class: "stack" },
    ...configModel(cfg, sys).map((g) => h("div", { class: "m-section" }, h("div", { class: "group-title" }, g.title), h("div", { class: "m-group" }, g.rows.map(([k, v]) => mrow({ title: k, value: v }))))),
    h("p", { class: "m-foot" }, NOTE_RO)));
  append(wrap, [
    h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Kamera ve Bağlantı"), cameraConnectionPanel(sc)),
    h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Telegram Bildirimleri"), telegramAdminPanel(sc)),
    h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Güvenli Sunum Modu"), presentationAdminPanel(sc)),
    h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Görünüm · bu cihaz"), appearanceGroup(), h("p", { class: "m-foot" }, "Bu tercihler yalnızca bu cihazda saklanır ve arayüzü gerçekten değiştirir.")),
    h("div", { class: "m-section" }, h("div", { class: "group-title" }, "Hesap ve oturum"), accountGroup(ctx.session)), live, dyn]);
  return wrap;
}
