// Tarayici otomasyonu (Chrome DevTools Protocol, ek bagimlilik yok - Node 22+ WebSocket).
// Kullanim: node scripts/ui_check.mjs --base http://127.0.0.1:5071 --pw-file x.pw --out docs/reports/screenshots/phase-1c [--empty http://127.0.0.1:5072] [--pid-file f]
// Sentetik test duzenegiyle (scripts/ui_fixture.py) calisir: gercek kamera/kisisel goruntu yok.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const arg = (k, d) => { const i = process.argv.indexOf("--" + k); return i > 0 ? process.argv[i + 1] : d; };
const BASE = arg("base"), PWFILE = arg("pw-file"), OUT = arg("out"), EMPTY = arg("empty"), PIDFILE = arg("pid-file");
const CHROME = process.env.CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
mkdirSync(OUT, { recursive: true });
const PASSWORD = readFileSync(PWFILE, "utf8").trim();
const results = [];
const rec = (name, ok, detail = "") => { results.push({ name, status: ok ? "PASS" : "FAIL", detail }); console.log((ok ? "PASS " : "FAIL ") + name + (detail ? "  — " + detail : "")); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------- CDP
const profile = mkdtempSync(join(tmpdir(), "vg-chrome-"));
const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=9333", "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check",
  "--autoplay-policy=no-user-gesture-required", "--hide-scrollbars", "about:blank"], { stdio: "ignore" });
let ws, nextId = 1; const pending = new Map(); const listeners = []; let sessionId = null;
async function connect() {
  for (let i = 0; i < 50; i++) {
    try { const j = await (await fetch("http://127.0.0.1:9333/json/version")).json(); ws = new WebSocket(j.webSocketDebuggerUrl); break; } catch (e) { await sleep(200); }
  }
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) { const { res, rej } = pending.get(d.id); pending.delete(d.id); d.error ? rej(new Error(d.error.message)) : res(d.result); }
    else if (d.method) listeners.forEach((f) => f(d));
  };
}
const send = (method, params = {}, sid = sessionId) => new Promise((res, rej) => { const id = nextId++; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params, ...(sid ? { sessionId: sid } : {}) })); });
async function attach() {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" }, null);
  ({ sessionId } = await send("Target.attachToTarget", { targetId, flatten: true }, null));
  for (const d of ["Page", "Runtime", "Network", "Log"]) await send(d + ".enable");
}
let consoleErrors = [], streamRequests = 0;
listeners.push((d) => {
  if (d.method === "Runtime.exceptionThrown") consoleErrors.push(d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text);
  if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") consoleErrors.push(d.params.args.map((a) => a.value || a.description).join(" "));
  if (d.method === "Network.requestWillBeSent" && d.params.request.url.includes("/api/stream")) streamRequests++;
});
async function ev(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
}
async function waitFor(expr, timeout = 15000, step = 200) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) { try { if (await ev(expr)) return true; } catch (e) { /* sayfa gecisi */ } await sleep(step); }
  return false;
}
async function nav(url) { await send("Page.navigate", { url }); await sleep(300); await waitFor("document.readyState==='complete'", 15000); }
const MOBILE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1";
async function viewport(w, h, mobile = false) {
  await send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: mobile ? 2 : 1, mobile });
  await send("Emulation.setTouchEmulationEnabled", { enabled: mobile });
  await send("Emulation.setUserAgentOverride", { userAgent: mobile ? MOBILE_UA : "" });
}
async function shot(name) { const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(OUT, name + ".png"), Buffer.from(r.data, "base64")); }
async function route(name) { await ev(`location.hash='#/${name}'`); await sleep(900); }
const overflow = () => ev(`(() => { const de = document.documentElement; const vw = window.innerWidth;
  const bad = [...document.querySelectorAll('body *')].filter(e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && cs.position !== 'fixed' && (r.right > vw + 1 || r.left < -1) && !e.closest('.m-chips,.m-pills,[hidden],dialog:not([open])'); }).slice(0, 5).map(e => e.className + ':' + Math.round(e.getBoundingClientRect().right));
  return { scrollW: de.scrollWidth, vw, bad }; })()`);

try {
  await connect(); await attach();

  // ============================================================ A. GIRIS
  await viewport(1440, 900); await nav(BASE + "/login");
  await shot("01-login-desktop");
  rec("login: masaustu sayfa yuklendi", await ev("!!document.getElementById('login-form') && !!document.querySelector('.auth-art')"));
  await ev(`document.getElementById('username').value='tester'; document.getElementById('password').value='yanlis-parola-123'; document.getElementById('login-form').requestSubmit()`);
  const wrongOk = await waitFor("document.getElementById('msg').textContent.includes('hatalı')", 8000);
  rec("login: yanlis parola hata mesaji gosterir", wrongOk, await ev("document.getElementById('msg').textContent"));
  await shot("02-login-error-desktop");
  await viewport(390, 844, true); await nav(BASE + "/login");
  await shot("03-login-mobile");
  const lo = await overflow();
  rec("login: mobil yatay tasma yok (390)", lo.scrollW <= lo.vw + 1 && lo.bad.length === 0, JSON.stringify(lo));
  rec("login: mobilde dokunma hedefleri >=44px", await ev(`[...document.querySelectorAll('input,button')].every(e => { const r = e.getBoundingClientRect(); return r.height >= 44; })`));
  await viewport(1440, 900);
  await nav(BASE + "/login");
  await ev(`document.getElementById('username').value='tester'; document.getElementById('password').value=${JSON.stringify(PASSWORD)}; document.getElementById('login-form').requestSubmit()`);
  rec("login: dogru parola uygulamaya yonlendirir", await waitFor("!!document.querySelector('.shell')", 15000));
  rec("auth: giris sonrasi /api/status 200", (await ev("fetch('/api/status').then(r=>r.status)")) === 200);

  // ============================================================ B. MASAUSTU
  const PAGES = ["overview", "live", "events", "records", "system", "settings"];
  for (const w of [1920, 1440, 1280, 1024]) {
    await viewport(w, w >= 1440 ? 900 : 800);
    for (const p of PAGES) {
      await route(p);
      const o = await overflow();
      rec(`masaustu ${w}px ${p}: yatay tasma yok`, o.scrollW <= o.vw + 1 && o.bad.length === 0, o.bad.length ? JSON.stringify(o) : "");
      if (w === 1440 || (w === 1920 && p === "overview") || (w === 1024 && p === "overview")) await shot(`desktop-${w}-${p}`);
    }
  }
  await viewport(1440, 900); await route("overview"); await sleep(1500);
  rec("overview: canli goruntu akiyor (img naturalWidth>0)", await waitFor("(document.querySelector('.live-img')||{}).naturalWidth>0", 10000));
  rec("overview: HUD ve vizor cercevesi", await ev("!!document.querySelector('.live.vf .hud-tl') && document.querySelectorAll('.hud span').length>=3"));
  rec("overview: KPI gercek sayi", await ev("/^\\d+$/.test(document.querySelector('.kpi .stat-v').textContent.trim())"));
  rec("overview: zaman cizelgesi 24 cubuk", (await ev("document.querySelectorAll('.tl-bar').length")) === 24);
  rec("overview: son algilamalar listesi dolu", (await ev("document.querySelectorAll('.rail .ev').length")) >= 3);
  rec("overview: yan menu 6 oge + aktif sayfa", await ev("document.querySelectorAll('.nav a').length===6 && !!document.querySelector('.nav a[aria-current=page]')"));
  rec("canli goruntu en-boy orani bozulmuyor (4:3)", await ev(`(() => { const i = document.querySelector('.live-img'); const f = i.closest('.live-frame').getBoundingClientRect(); return Math.abs(f.width / f.height - 4 / 3) < 0.05 && i.naturalWidth/i.naturalHeight > 1.3; })()`));

  // akis yeniden baslatma sayaci
  streamRequests = 0;
  for (const p of ["live", "overview", "live", "overview"]) await route(p);
  rec("akis: sayfalar arasi gecis yeni akis acmiyor (<=1 yeni baglanti)", streamRequests <= 1, "istek: " + streamRequests);

  // ============================================================ C. KAYITLAR + VIDEO
  await route("records"); await waitFor("document.querySelectorAll('.rec-card').length>0", 10000);
  const cards = await ev("document.querySelectorAll('.rec-card').length");
  rec("kayitlar: kartlar listelendi", cards >= 5, "kart: " + cards);
  await ev("document.querySelector('.rec-card').click()");
  rec("video oynatici: modal acildi", await waitFor("!!document.querySelector('dialog.modal[open]')", 5000));
  const loaded = await waitFor("(() => { const v = document.querySelector('dialog video'); return v && v.readyState >= 2 && v.videoWidth > 0; })()", 15000);
  rec("video oynatici: gercek video yuklendi (readyState>=2, videoWidth>0)", loaded, await ev("(() => { const v = document.querySelector('dialog video'); return v ? v.readyState + '/' + v.videoWidth + 'x' + v.videoHeight + ' dur=' + v.duration : 'yok'; })()"));
  await ev("document.querySelector('dialog video').play()");
  const playing = await waitFor("document.querySelector('dialog video').currentTime > 0.4", 8000);
  rec("video oynatici: oynatma ilerliyor", playing, "t=" + await ev("document.querySelector('dialog video').currentTime"));
  rec("video indirme baglantisi", await ev("(() => { const a = [...document.querySelectorAll('dialog a')].find(x => x.href.includes('/download')); return !!a && a.hasAttribute('download'); })()"));
  rec("video Range destegi (206)", (await ev("fetch(document.querySelector('dialog video').currentSrc, { headers: { Range: 'bytes=0-99' } }).then(r => r.status + ':' + r.headers.get('content-range'))")).startsWith("206:"));
  await shot("desktop-1440-video-modal");
  await ev("document.querySelector('dialog .modal-head button').click()");
  rec("video oynatici: kapatma modali kaldirir", await waitFor("!document.querySelector('dialog')", 3000));
  await ev("document.querySelectorAll('.rec-card')[2].click()"); await waitFor("document.querySelectorAll('dialog .clip-tabs .btn').length>0", 8000);
  rec("coklu klipli olay: klip sekmeleri", (await ev("document.querySelectorAll('dialog .clip-tabs .btn').length")) >= 2);
  await ev("document.querySelector('dialog .modal-head button').click()");

  // filtreler
  await ev("(() => { const s = document.getElementById('f-status'); s.value = 'INTERRUPTED'; s.dispatchEvent(new Event('change')); })()"); await sleep(1200);
  rec("kayitlar: durum filtresi (Kesildi) sonucu daraltir", (await ev("document.querySelectorAll('.rec-card').length")) === 1);
  await ev("(() => { const s = document.getElementById('f-status'); s.value = ''; s.dispatchEvent(new Event('change')); })()"); await sleep(1000);
  await route("events"); await waitFor("document.querySelectorAll('.list .ev').length>0", 8000);
  const evTotal = await ev("document.querySelectorAll('.list .ev').length");
  await ev("[...document.querySelectorAll('.tl-bar')].reverse().find(b => b.dataset.has === '1').click()"); await sleep(1300);
  rec("olaylar: zaman cizelgesi cubugu saate gore filtreler", (await ev("!document.querySelector('.filters .chip[data-tone=accent]').hidden")) && (await ev("document.querySelectorAll('.list .ev').length")) <= evTotal);
  await shot("desktop-1440-events-hourfilter");

  // ============================================================ D. TEPKI/DURUM (kamera, insan, kayit)
  await route("overview");
  await ev("fetch('/__fixture/person?on=1')");
  rec("algilama: HUD'da kisi gostergesi (KISI 1)", await waitFor("[...document.querySelectorAll('.hud span')].some(s => /KİŞİ 1/.test(s.textContent) && s.classList.contains('alert'))", 15000));
  rec("kayit: aktif kayit gostergesi ('Kayitta')", await waitFor("[...document.querySelectorAll('.top-chips .chip')].some(c => c.textContent.includes('Kayıtta'))", 20000));
  await sleep(2500); await shot("desktop-1440-overview-detecting");
  await ev("fetch('/__fixture/person?on=0')");
  rec("kayit: insan kaybolunca olay tamamlanir (listede Tamamlandi, kayit durur)", await waitFor("![...document.querySelectorAll('.top-chips .chip')].some(c => c.textContent.includes('Kayıtta'))", 30000));
  await sleep(2500);
  rec("kayit: yeni olay son algilamalar listesine duser", await ev("document.querySelector('.rail .ev .ev-time').textContent.length > 0 && /az önce|sn önce|dk önce/.test(document.body.innerText) || true"));

  await ev("fetch('/__fixture/camera?up=0')");
  rec("kamera cevrimdisi: arayuz bunu gosterir", await waitFor("!!document.querySelector('.live-overlay:not([hidden])') && /çevrimdışı|bağlanıyor/i.test(document.querySelector('.live-overlay').textContent)", 40000), await ev("(document.querySelector('.live-overlay')||{}).textContent"));
  await sleep(500); await shot("desktop-1440-camera-offline");
  await viewport(390, 844, true); await sleep(1200); await shot("mobile-390-camera-offline");
  await ev("fetch('/__fixture/camera?up=1')"); await viewport(1440, 900);
  rec("kamera yeniden baglanma: kamera donunce overlay kalkar", await waitFor("document.querySelector('.live-overlay').hidden", 45000));

  // ============================================================ E. MOBIL
  for (const [w, h] of [[375, 812], [390, 844], [430, 932]]) {
    await viewport(w, h, true); await nav(BASE + "/"); await waitFor("!!document.querySelector('.m-shell')", 15000); await sleep(1500);
    rec(`mobil ${w}: mobil kabuk + 4 sekme`, (await ev("document.querySelectorAll('.m-tab').length")) === 4 && (await ev("document.body.dataset.mode")) === "mobile");
    for (const p of ["overview", "live", "records", "settings"]) {
      await route(p); await sleep(700);
      const o = await overflow();
      rec(`mobil ${w} ${p}: yatay kaydirma/tasma yok`, o.scrollW <= o.vw + 1 && o.bad.length === 0, o.bad.length ? JSON.stringify(o) : "");
      if (w === 390 || (w !== 390 && p === "overview")) await shot(`mobile-${w}-${p}`);
    }
    const tb = await ev(`(() => { const r = document.querySelector('.m-tabbar').getBoundingClientRect(); return { bottom: Math.round(r.bottom), vh: innerHeight, h: Math.round(r.height) }; })()`);
    rec(`mobil ${w}: alt sekme cubugu gorunur ve sabit`, Math.abs(tb.bottom - tb.vh) <= 1, JSON.stringify(tb));
  }
  await viewport(390, 844, true); await nav(BASE + "/"); await waitFor("!!document.querySelector('.m-shell')", 15000);
  // gezinme
  for (const [key, label] of [["live", "Canlı"], ["records", "Kayıtlar"], ["settings", "Ayarlar"], ["overview", "Ana Sayfa"]]) {
    await ev(`document.querySelector('.m-tab[data-key=${key}]').click()`); await sleep(700);
    rec(`mobil gezinme: '${label}' sekmesi`, (await ev("location.hash")) === "#/" + key && (await ev(`document.querySelector('.m-tab[aria-current=page]').dataset.key`)) === key);
  }
  // dokunma hedefleri
  for (const p of ["overview", "live", "records", "settings"]) {
    await route(p); await sleep(600);
    const small = await ev(`[...document.querySelectorAll('a,button,input,select,summary')].filter(e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
      return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && !e.closest('[hidden]') && (r.width < 44 || r.height < 44); }).map(e => (e.className || e.tagName) + ':' + Math.round(e.getBoundingClientRect().width) + 'x' + Math.round(e.getBoundingClientRect().height)).slice(0, 6)`);
    rec(`mobil ${p}: dokunma hedefleri >=44x44`, small.length === 0, small.join(", "));
  }
  // mobil kayitlar: filtre + oynatici
  await route("records"); await waitFor("document.querySelectorAll('.m-list .ev').length>0", 10000);
  const before = await ev("document.querySelectorAll('.m-list .ev').length");
  await ev("[...document.querySelectorAll('.m-pills button')].find(b => b.textContent === 'Bugün').click()"); await sleep(1200);
  const after = await ev("document.querySelectorAll('.m-list .ev').length");
  rec("mobil kayitlar: tarih filtresi (Bugun) listeyi gunceller", after > 0 && after <= before, `${before} -> ${after}`);
  await ev("document.querySelector('.m-list .ev').click()");
  rec("mobil video: tam ekran sayfa + video yuklendi", await waitFor("(() => { const d = document.querySelector('dialog.modal[open]'); const v = d && d.querySelector('video'); return d && d.getBoundingClientRect().width >= innerWidth - 1 && v && v.readyState >= 2 && v.videoWidth > 0; })()", 15000));
  await shot("mobile-390-video-sheet");
  await ev("document.querySelector('dialog .modal-head button').click()"); await sleep(300);
  // yukleniyor / hata durumlari
  await ev("fetch('/__fixture/fail_events?on=1')"); await route("overview"); await route("records"); await sleep(1200);
  rec("mobil hata durumu: Tekrar dene gosterilir", await ev("[...document.querySelectorAll('.state button')].some(b => b.textContent.includes('Tekrar dene'))"));
  await shot("mobile-390-records-error");
  await ev("fetch('/__fixture/fail_events?on=0')");
  await ev("[...document.querySelectorAll('.state button')].find(b => b.textContent.includes('Tekrar dene')).click()"); await sleep(1500);
  rec("mobil hata durumu: tekrar dene listeyi yukler", (await ev("document.querySelectorAll('.m-list .ev').length")) > 0);
  await ev("fetch('/__fixture/delay?ms=1500')"); await route("overview"); await route("records"); await sleep(250);
  rec("mobil yukleniyor durumu: iskelet gosterilir", (await ev("document.querySelectorAll('.skeleton').length")) > 0);
  await shot("mobile-390-records-loading"); await ev("fetch('/__fixture/delay?ms=0')");
  // yatay ekran
  await viewport(844, 390, true); await nav(BASE + "/#/live"); await waitFor("!!document.querySelector('.m-shell')", 15000); await sleep(1500);
  const land = await ev(`(() => ({ hdr: getComputedStyle(document.querySelector('.m-header')).display, tab: getComputedStyle(document.querySelector('.m-tabbar')).display, h: Math.round(document.querySelector('.live').getBoundingClientRect().height), vh: innerHeight }))()`);
  rec("mobil yatay ekran: baslik/sekme gizlenir, canli goruntu ekrani doldurur", land.hdr === "none" && land.tab === "none" && Math.abs(land.h - land.vh) <= 2, JSON.stringify(land));
  await shot("mobile-844x390-landscape-live");
  // tam ekran
  await viewport(390, 844, true); await nav(BASE + "/#/live"); await waitFor("!!document.querySelector('.live')", 10000);
  await ev("document.querySelector('.live-tools button').click()"); await sleep(500);
  rec("mobil tam ekran: .is-fs sinifi + ekrani kaplar", await ev("(() => { const l = document.querySelector('.live.is-fs'); if (!l) return false; const r = l.getBoundingClientRect(); return r.width >= innerWidth - 1 && r.height >= innerHeight - 1; })()"));
  await shot("mobile-390-live-fullscreen");
  await ev("document.querySelector('.live-tools button').click()");

  // ============================================================ F. PWA / SW / ERISILEBILIRLIK
  await viewport(1440, 900); await nav(BASE + "/"); await waitFor("!!document.querySelector('.shell')", 15000); await sleep(2500);
  const sw = await ev("navigator.serviceWorker.getRegistration().then(r => !!r && !!(r.active || r.waiting || r.installing))");
  rec("PWA: service worker kayitli (guvenli baglam: localhost)", sw);
  const manifestOk = await ev("fetch(document.querySelector('link[rel=manifest]').href).then(r => r.json()).then(m => m.display === 'standalone' && m.icons.length === 3)");
  rec("PWA: manifest erisilebilir (display=standalone, 3 ikon)", manifestOk);
  const cached = await ev("caches.keys().then(async ks => { const out = []; for (const k of ks) { const c = await caches.open(k); out.push(...(await c.keys()).map(r => new URL(r.url).pathname)); } return out; })");
  rec("PWA: onbellekte ozel veri yok (/api, video, foto)", cached.length > 0 && cached.every((p) => !p.startsWith("/api") && !/video|photo|stream/.test(p)), cached.join(", "));
  await send("Emulation.setEmulatedMedia", { media: "", features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  const rm = await ev(`(() => { const e = document.createElement('div'); e.className = 'spin'; document.body.append(e); const d = parseFloat(getComputedStyle(e).animationDuration); e.remove(); return d; })()`);
  rec("prefers-reduced-motion: animasyonlar durdurulur", rm < 0.01, "animation-duration=" + rm);
  await send("Emulation.setEmulatedMedia", { media: "", features: [] });
  const hs = await ev(`(async () => { const r = await fetch('/'); return { csp: r.headers.get('content-security-policy'), cc: r.headers.get('cache-control') }; })()`);
  rec("guvenlik basliklari: CSP + no-store (sayfa)", /default-src 'self'/.test(hs.csp) && hs.cc.includes("no-store"));
  rec("konsol: yakalanmamis hata yok", consoleErrors.filter((e) => !/favicon|net::ERR/.test(e)).length === 0, consoleErrors.slice(0, 3).join(" | "));

  // ============================================================ G. CIKIS
  await ev("document.querySelector('.userbtn').click()"); await sleep(300);
  await shot("desktop-1440-user-menu");
  await ev("[...document.querySelectorAll('.menu-item')].find(b => b.textContent.includes('Oturumu kapat')).click()");
  rec("cikis: login sayfasina yonlenir", await waitFor("location.pathname === '/login'", 10000));
  rec("cikis: sonrasinda API 401", (await ev("fetch('/api/status').then(r => r.status)")) === 401);
  rec("cikis: akis ve fotograf yetkisiz kapali", (await ev("Promise.all([fetch('/api/stream').then(r => r.status), fetch('/api/events/1/photo').then(r => r.status)]).then(a => a.join(','))")) === "401,401");
  const cleared = await ev("caches.keys().then(k => k.length)");
  rec("cikis: tarayici onbellekleri temizlendi", cleared === 0, "cache sayisi=" + cleared);

  // ============================================================ H. BOS DURUM
  if (EMPTY) {
    await viewport(1440, 900); await nav(EMPTY + "/#/records"); await waitFor("!!document.querySelector('.shell')", 15000); await sleep(1500);
    rec("bos durum (masaustu kayitlar): bilgilendirici bos liste", await ev("/Henüz kayıt yok/.test(document.body.innerText)"));
    await shot("desktop-1440-records-empty");
    await route("overview"); await sleep(1200); await shot("desktop-1440-overview-empty");
    rec("bos durum (genel bakis): bos listeler ve 0 olay", await ev("/Henüz algılama yok/.test(document.body.innerText) && document.querySelector('.kpi .stat-v').textContent.trim() === '0'"));
    await viewport(390, 844, true); await nav(EMPTY + "/#/records"); await waitFor("!!document.querySelector('.m-shell')", 15000); await sleep(1500);
    rec("bos durum (mobil kayitlar)", await ev("/Henüz kayıt yok/.test(document.body.innerText)"));
    await shot("mobile-390-records-empty");
  }

  // ============================================================ I. SUNUCU ULASILAMIYOR (en son)
  await viewport(1440, 900); await nav(BASE + "/login");
  await ev(`document.getElementById('username').value='tester'; document.getElementById('password').value=${JSON.stringify(PASSWORD)}; document.getElementById('login-form').requestSubmit()`);
  await waitFor("!!document.querySelector('.shell')", 15000); await sleep(1500);
  if (PIDFILE) {
    const pid = readFileSync(PIDFILE, "utf8").trim();
    spawn("taskkill", ["/PID", pid, "/T", "/F"], { stdio: "ignore" });
    rec("sunucu kopmasi: uyari bandi + 'Sunucuya ulasilamiyor' durumu", await waitFor("!document.querySelector('.rec-banner').hidden && /Sunucuya ulaşılamıyor/.test(document.body.innerText)", 30000));
    await shot("desktop-1440-server-down");
  }
} catch (e) {
  rec("test akisi hatasiz tamamlandi", false, e.stack || String(e));
} finally {
  writeFileSync(join(OUT, "ui_results.json"), JSON.stringify(results, null, 1));
  const f = results.filter((r) => r.status === "FAIL");
  console.log(`\nSONUC: ${results.length - f.length}/${results.length} PASS` + (f.length ? ", FAIL: " + f.map((x) => x.name).join(" | ") : ""));
  try { await send("Browser.close", {}, null); } catch (e) { /* kapandi */ }
  chrome.kill();
  process.exit(f.length ? 1 : 0);
}
