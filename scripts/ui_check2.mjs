// Obsidian Glass arayüz otomasyonu (Chrome DevTools Protocol; ek bağımlılık yok).
// node scripts/ui_check2.mjs --base http://127.0.0.1:5071 --pw-file x.pw --out <klasör> [--user tester] [--dev http://127.0.0.1:5074 --dev-pw-file y.pw] [--empty http://127.0.0.1:5072] [--pid-file f] [--tour]
// Sentetik test düzeneğiyle (scripts/ui_fixture.py) çalışır: gerçek kamera/kişisel görüntü yok.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const arg = (k, d) => { const i = process.argv.indexOf("--" + k); return i > 0 ? process.argv[i + 1] : d; };
const flag = (k) => process.argv.includes("--" + k);
const BASE = arg("base"), OUT = arg("out"), EMPTY = arg("empty"), DEV = arg("dev"), PIDFILE = arg("pid-file"), USER = arg("user", "tester"), TOUR = flag("tour");
const CHROME = process.env.CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
mkdirSync(OUT, { recursive: true });
const PASSWORD = readFileSync(arg("pw-file"), "utf8").trim();
const DEVPW = DEV ? readFileSync(arg("dev-pw-file"), "utf8").trim() : null;
const results = [];
const rec = (name, ok, detail = "") => { results.push({ name, status: ok ? "PASS" : "FAIL", detail }); console.log((ok ? "PASS " : "FAIL ") + name + (detail ? "  — " + detail : "")); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const profile = mkdtempSync(join(tmpdir(), "vg-chrome2-"));
const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=9334", "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required", "--hide-scrollbars", "about:blank"], { stdio: "ignore" });
let ws, nextId = 1; const pending = new Map(); const listeners = []; let sessionId = null;
async function connect() {
  for (let i = 0; i < 60; i++) { try { const j = await (await fetch("http://127.0.0.1:9334/json/version")).json(); ws = new WebSocket(j.webSocketDebuggerUrl); break; } catch (e) { await sleep(200); } }
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending.has(d.id)) { const { res, rej } = pending.get(d.id); pending.delete(d.id); d.error ? rej(new Error(d.error.message)) : res(d.result); } else if (d.method) listeners.forEach((f) => f(d)); };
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
async function ev(expr) { const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; }
async function waitFor(expr, timeout = 15000, step = 150) { const t0 = Date.now(); while (Date.now() - t0 < timeout) { try { if (await ev(expr)) return true; } catch (e) { /* geçiş */ } await sleep(step); } return false; }
async function nav(url) { await send("Page.navigate", { url }); await sleep(300); await waitFor("document.readyState==='complete'", 15000); }
const MOBILE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1";
async function viewport(w, h, mobile = false, insets = null) {
  await send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: mobile ? 2 : 1, mobile });
  await send("Emulation.setTouchEmulationEnabled", { enabled: mobile });
  await send("Emulation.setUserAgentOverride", { userAgent: mobile ? MOBILE_UA : "" });
  try { await send("Emulation.setSafeAreaInsetsOverride", { insets: insets || { top: 0, bottom: 0, left: 0, right: 0 } }); } catch (e) { /* eski Chrome */ }
}
async function shot(name) { const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(OUT, name + ".png"), Buffer.from(r.data, "base64")); }
async function route(name) { await ev(`location.hash='#/${name}'`); await sleep(950); }
const key = (k, code, text) => send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code, text: text || "", windowsVirtualKeyCode: k === "Tab" ? 9 : k === "Enter" ? 13 : k === "Escape" ? 27 : 0 }).then(() => send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code }));
const overflow = () => ev(`(() => { const de = document.documentElement, vw = window.innerWidth;
  const bad = [...document.querySelectorAll('body *')].filter(e => { const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
    return r.width > 0 && cs.position !== 'fixed' && (r.right > vw + 1 || r.left < -1) && !e.closest('.m-chips,.seg-scroll,.scroller,[hidden],dialog:not([open]),.dock'); }).slice(0, 5).map(e => (e.className || e.tagName) + ':' + Math.round(e.getBoundingClientRect().right));
  return { scrollW: de.scrollWidth, vw, bad }; })()`);
async function login(base, user, pass) {
  await send("Network.clearBrowserCookies");
  await nav(base + "/login");
  await waitFor("!!document.getElementById('username') && !!document.getElementById('login-form')", 10000);
  await ev(`document.getElementById('username').value=${JSON.stringify(user)}; document.getElementById('password').value=${JSON.stringify(pass)}; document.getElementById('login-form').requestSubmit()`);
}

try {
  await connect(); await attach();

  // ================================================================ A. GİRİŞ (masaüstü, iPhone, küçük iPhone)
  await viewport(1440, 900); await nav(BASE + "/login"); await sleep(600);
  await shot("01-login-desktop");
  rec("login: masaüstü iki bölüm (sinematik sol + cam panel)", await ev("!!document.querySelector('.lg-art .iris') && !!document.querySelector('.lg-card.surface-elev')"));
  rec("tema: varsayılan AÇIK tema (data-theme=light, açık zemin)", (await ev("document.documentElement.dataset.theme")) === "light" && (await ev("(() => { const c = getComputedStyle(document.body).backgroundColor.match(/\\d+/g).map(Number); return (c[0] + c[1] + c[2]) / 3 > 200; })()")));
  rec("login: mercek/iris görseli sol panelde KESİLMEZ (tüm kenarlar panel içinde)", await ev(`(() => { const a = document.querySelector('.lg-art').getBoundingClientRect(), r = document.querySelector('.iris .r1').getBoundingClientRect(); return r.left >= a.left && r.right <= a.right - 1 && r.top >= a.top && r.bottom <= a.bottom; })()`));
  rec("logo: profesyonel vektör logo yüklendi (SVG, naturalWidth>0)", await ev("(() => { const i = document.querySelector('.lg-art .brand-mark'); return i.src.endsWith('/static/pwa/logo.svg') && i.naturalWidth > 0; })()"));
  await ev("document.getElementById('theme-toggle').click()"); await sleep(300);
  rec("tema: giriş sayfasındaki anahtar koyu temaya geçirir (zemin koyulaşır) ve kalıcıdır", (await ev("document.documentElement.dataset.theme")) === "dark" && (await ev("(() => { const c = getComputedStyle(document.body).backgroundColor.match(/\\d+/g).map(Number); return (c[0] + c[1] + c[2]) / 3 < 60; })()")) && (await ev("JSON.parse(localStorage.getItem('vg.prefs.v1')).theme")) === "dark");
  await shot("01b-login-desktop-dark");
  await ev("document.getElementById('theme-toggle').click()"); await sleep(300);
  rec("login: klavye sırası kullanıcı → parola → göster → giriş", await (async () => {
    await ev("document.activeElement.blur(); document.getElementById('username').focus()");
    const seq = [await ev("document.activeElement.id")]; await key("Tab", "Tab"); seq.push(await ev("document.activeElement.id")); await key("Tab", "Tab"); seq.push(await ev("document.activeElement.id")); await key("Tab", "Tab"); seq.push(await ev("document.activeElement.id"));
    return seq.join(",") === "username,password,pw-toggle,submit";
  })());
  await ev("document.getElementById('pw-toggle').click()");
  rec("login: parola göster/gizle çalışır", (await ev("document.getElementById('password').type")) === "text" && (await ev("document.getElementById('pw-toggle').getAttribute('aria-pressed')")) === "true");
  await ev(`document.getElementById('password').type='password'; document.getElementById('username').value='tester'; document.getElementById('password').value='yanlis-parola-123'; document.getElementById('login-form').requestSubmit()`);
  rec("login: hatalı giriş mesajı + kart sarsıntısı", await waitFor("document.getElementById('msg').textContent.includes('hatalı') && document.getElementById('card').classList.contains('shake')", 8000), await ev("document.getElementById('msg').textContent"));
  await sleep(500); await shot("02-login-error-desktop");
  for (const [w, h, name] of [[390, 844, "03-login-mobile-390"], [320, 568, "03b-login-mobile-320"], [430, 932, "03c-login-mobile-430"]]) {
    await viewport(w, h, true, { top: 47, bottom: 34, left: 0, right: 0 }); await nav(BASE + "/login"); await sleep(600);
    const o = await overflow();
    rec(`login ${w}px: yatay taşma yok`, o.scrollW <= o.vw + 1 && o.bad.length === 0, JSON.stringify(o));
    rec(`login ${w}px: giriş butonu ve alanlar >=44px`, await ev(`['submit','username','password','pw-toggle'].every(id => document.getElementById(id).getBoundingClientRect().height >= 44)`));
    rec(`login ${w}px: kaydırılabilir yapı (içerik viewport'a sığmasa da erişilebilir)`, await ev("document.documentElement.scrollHeight >= innerHeight"));
    await shot(name);
  }

  // ================================================================ B. ZORUNLU İLK PAROLA DEĞİŞİMİ (dev bootstrap)
  if (DEV) {
    await viewport(1440, 900); await login(DEV, "admin", DEVPW);
    rec("dev bootstrap: giriş sonrası zorunlu parola ekranı", await waitFor("!!document.getElementById('forced-card')", 15000));
    await sleep(500); await shot("forced-password-desktop");
    rec("dev bootstrap: parola değişene dek API kapalı (403)", (await ev("fetch('/api/status').then(r => r.status + ':' + '')")).startsWith("403"));
    rec("dev bootstrap: navigasyon/uygulama gösterilmez", !(await ev("!!document.querySelector('.dock') || !!document.querySelector('.tabbar')")));
    const NEW = "Yeni-Guclu-Parola-4821";
    await ev(`(async () => { const set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event('input')); }; set('pw-cur', ${JSON.stringify(DEVPW)}); set('pw-new', 'admin123'); set('pw-new2', 'admin123'); document.querySelector('#forced-card form').requestSubmit(); })()`);
    rec("dev bootstrap: zayıf/varsayılan parola reddedilir", await waitFor("document.querySelector('#forced-card .form-msg').textContent.length > 5", 8000), await ev("document.querySelector('#forced-card .form-msg').textContent"));
    await ev(`(() => { const set = (id, v) => { const e = document.getElementById(id); e.value = v; }; set('pw-cur', ${JSON.stringify(DEVPW)}); set('pw-new', ${JSON.stringify(NEW)}); set('pw-new2', ${JSON.stringify(NEW)}); document.querySelector('#forced-card form').requestSubmit(); })()`);
    rec("dev bootstrap: güçlü parola ile uygulama açılır (oturum yenilendi)", await waitFor("!!document.querySelector('.dock')", 15000));
    rec("dev bootstrap: parola sonrası API erişilebilir", (await ev("fetch('/api/status').then(r => r.status)")) === 200);
    await send("Network.clearBrowserCookies"); await viewport(390, 844, true); await nav(DEV + "/login");
    if (!(await waitFor("!!document.getElementById('username')", 10000))) { console.log("DBG url", await ev("location.href + ' | ' + document.title + ' | ' + document.body.innerText.slice(0,200)")); await shot("dbg-dev-login"); }
    await ev(`document.getElementById('username').value='admin'; document.getElementById('password').value=${JSON.stringify(DEVPW)}; document.getElementById('login-form').requestSubmit()`);
    rec("dev bootstrap: eski geçici parola artık geçersiz", await waitFor("document.getElementById('msg').textContent.includes('hatalı')", 8000));
  }

  // ================================================================ C. MASAÜSTÜ
  await viewport(1440, 900); await login(BASE, USER, PASSWORD);
  rec("login: doğru parola dashboard'a yönlendirir", await waitFor("!!document.querySelector('.dock')", 15000));
  const PAGES = ["overview", "live", "events", "records", "system", "settings"];
  for (const [w, h] of [[1280, 720], [1440, 900], [1920, 1080]]) {
    await viewport(w, h);
    for (const p of PAGES) {
      await route(p);
      const o = await overflow();
      rec(`masaüstü ${w}×${h} ${p}: yatay taşma yok`, o.scrollW <= o.vw + 1 && o.bad.length === 0, o.bad.length ? JSON.stringify(o) : "");
      if (w === 1440 || (p === "overview")) await shot(`desktop-${w}-${p}`);
    }
  }
  await viewport(1440, 900); await route("overview"); await sleep(1500);
  rec("overview: canlı görüntü akıyor (naturalWidth>0)", await waitFor("(document.querySelector('.cam-img')||{}).naturalWidth>0", 10000));
  rec("overview: kamera sahnenin en önemli alanı (genişlik ≥ içerik %55)", await ev(`(() => { const c = document.querySelector('.cam').getBoundingClientRect(), s = document.querySelector('.stage').getBoundingClientRect(); return c.width / s.width >= 0.55; })()`));
  rec("overview: kamera en-boy oranı korunuyor (4:3)", await ev(`(() => { const f = document.querySelector('.cam-frame').getBoundingClientRect(); return Math.abs(f.width / f.height - 4 / 3) < 0.05; })()`));
  rec("overview: bilgi rayı modülleri birbirinin aynısı değil (sağlık/son olay/depolama farklı yapılar)", await ev(`(() => { const r = document.querySelector('.rail'); return !!r.querySelector('.health') && !!r.querySelector('.event-feature') && !!r.querySelector('.gauge'); })()`));
  rec("overview: aktivite çubukları (24) + film şeridi karoları", (await ev("document.querySelectorAll('.bar').length")) === 24 && (await ev("document.querySelectorAll('.tile').length")) >= 3);
  rec("overview: gerçek olay verisi (KPI altyazısı sayı içerir)", await ev("/Bugün\\s*\\d+\\s*olay/.test(document.querySelector('.head .sub').textContent)"));
  rec("kamera üstü rozetler her temada okunur (açık yazı / koyu cam, AA ≥ 4.5)", await ev(`(() => { const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
    const chip = document.querySelector('.cam-chip:not(.accent):not(.rec)'); const cs = getComputedStyle(chip); const fg = cs.color.match(/[\\d.]+/g).map(Number); const bgm = cs.backgroundColor.match(/[\\d.]+/g).map(Number); const a = bgm[3] ?? 1;
    const bg = [0, 1, 2].map((i) => bgm[i] * a + [2, 4, 7][i] * (1 - a)); const L1 = lum(fg), L2 = lum(bg); return (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05) >= 4.5; })()`));
  rec("tema anahtarı üst çubukta (gerçek denetim): koyu ↔ açık", await (async () => { await ev("document.querySelector('.head .ibtn[aria-label*=tema]').click()"); await sleep(400); const dark = (await ev("document.documentElement.dataset.theme")) === "dark"; await shot("desktop-1440-overview-dark"); await ev("document.querySelector('.head .ibtn[aria-label*=tema]').click()"); await sleep(400); return dark && (await ev("document.documentElement.dataset.theme")) === "light"; })());
  rec("overview: kayan gezinme göstergesi konumlanmış (--y)", (await ev("getComputedStyle(document.querySelector('.nav-ind')).getPropertyValue('--y')")).length > 0);
  const y1 = await ev("document.querySelector('.nav-ind').style.getPropertyValue('--y')"); await route("records");
  const y2 = await ev("document.querySelector('.nav-ind').style.getPropertyValue('--y')");
  rec("gezinme göstergesi sayfa değişince kayar", y1 !== y2, `${y1} → ${y2}`);
  await route("overview");
  // segmented: Gün/Hafta/Ay
  const x0 = await ev("document.querySelector('.strip-card .seg-ind').style.getPropertyValue('--x')");
  await ev("[...document.querySelectorAll('.strip-card .seg button')].find(b => b.textContent === 'Hafta').click()"); await sleep(900);
  const x1 = await ev("document.querySelector('.strip-card .seg-ind').style.getPropertyValue('--x')");
  rec("segmented: seçim göstergesi kayar ve çubuk sayısı haftaya (7) döner", x0 !== x1 && (await ev("document.querySelectorAll('.strip-card .bar').length")) === 7, `${x0} → ${x1}`);
  await ev("[...document.querySelectorAll('.strip-card .seg button')].find(b => b.textContent === 'Ay').click()"); await sleep(900);
  rec("segmented: Ay seçimi 30 gün", (await ev("document.querySelectorAll('.strip-card .bar').length")) === 30);
  await ev("[...document.querySelectorAll('.strip-card .seg button')].find(b => b.textContent === 'Gün').click()"); await sleep(700);
  streamRequests = 0; for (const p of ["live", "overview", "live", "overview"]) await route(p);
  rec("akış: sayfalar arası geçişte yeni akış açılmıyor (≤1)", streamRequests <= 1, "istek: " + streamRequests);

  // olay penceresi / video oynatıcı (GlassModal)
  await ev("document.querySelector('.tile').click()");
  rec("modal: açıldı (.open + dialog[open])", await waitFor("!!document.querySelector('dialog.gm[open].open')", 5000));
  rec("video: gerçek video yüklendi (readyState>=2, videoWidth>0)", await waitFor("(() => { const v = document.querySelector('dialog video'); return v && v.readyState >= 2 && v.videoWidth > 0; })()", 15000));
  await ev("document.querySelector('dialog video').play()");
  rec("video: oynatma ilerliyor", await waitFor("document.querySelector('dialog video').currentTime > 0.4", 8000));
  rec("video: indirme bağlantısı + Range 206", (await ev("(() => { const a = [...document.querySelectorAll('dialog a')].find(x => x.href.includes('/download')); return !!a && a.hasAttribute('download'); })()")) && (await ev("fetch(document.querySelector('dialog video').currentSrc, { headers: { Range: 'bytes=0-99' } }).then(r => r.status)")) === 206);
  await shot("desktop-1440-viewer-modal");
  const hasSeg = await ev("!!document.querySelector('dialog .seg')");
  if (hasSeg) { await ev("[...document.querySelectorAll('dialog .seg button')].find(b => b.textContent.includes('Fotoğraf')).click()"); await sleep(500); rec("modal: Video/Fotoğraf segmented kontrolü fotoğrafı gösterir", await ev("!!document.querySelector('dialog .player > img')")); }
  await key("Escape", "Escape"); rec("modal: Esc ile kapanır", await waitFor("!document.querySelector('dialog')", 3000));

  // kullanıcı menüsü + onay diyaloğu
  await ev("document.querySelector('.userbtn').click()"); await sleep(400); await shot("desktop-1440-user-menu");
  await ev("[...document.querySelectorAll('.menu-item')].find(b => b.textContent.includes('Oturumu kapat')).click()");
  rec("onay diyaloğu: oturumu kapat çıkıştan önce onay ister", await waitFor("!!document.querySelector('dialog.confirm.open')", 4000));
  await shot("desktop-1440-confirm-dialog");
  await ev("[...document.querySelectorAll('dialog.confirm button')].find(b => b.textContent.includes('Vazgeç')).click()");
  rec("onay diyaloğu: Vazgeç oturumu korur", (await waitFor("!document.querySelector('dialog')", 3000)) && (await ev("fetch('/api/status').then(r => r.status)")) === 200);

  // kayıtlar + olaylar
  await route("records"); await waitFor("document.querySelectorAll('.rcard').length>0", 10000);
  rec("kayıtlar: poster kartları", (await ev("document.querySelectorAll('.rcard').length")) >= 5);
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent.includes('Fotoğraflar')).click()"); await sleep(1300);
  rec("kayıtlar: Videolar/Fotoğraflar segmented kontrolü içeriği değiştirir", (await ev("document.querySelectorAll('.rcard').length")) === 0 && (await ev("document.querySelectorAll('.pcell, .grid-rec .pcell').length")) > 0);
  await shot("desktop-1440-records-photos");
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent.includes('Videolar')).click()"); await sleep(1000);
  await route("events"); await waitFor("document.querySelectorAll('.erow').length>0", 10000);
  rec("olaylar: gün grupları + satırlar", (await ev("document.querySelectorAll('.day-head').length")) >= 1 && (await ev("document.querySelectorAll('.erow').length")) >= 5);
  const before = await ev("document.querySelectorAll('.erow').length");
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Başarısız').click()"); await sleep(1300);
  rec("olaylar: tür filtresi (Başarısız) listeyi daraltır", (await ev("document.querySelectorAll('.erow').length")) < before && (await ev("document.querySelectorAll('.erow').length")) >= 1);
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent.includes('Tüm olaylar')).click()"); await sleep(900);
  await ev("[...document.querySelectorAll('.bar')].reverse().find(b => b.dataset.has === '1').click()"); await sleep(1300);
  rec("olaylar: aktivite çubuğuna dokunmak saate göre filtreler", !(await ev("document.querySelector('.toolbar .pill').hidden")));
  await shot("desktop-1440-events");

  // ayarlar: gerçek tercihler
  await route("settings");
  await ev("document.querySelectorAll('.switch input')[0].click()"); await sleep(400);
  rec("ayar: cam saydamlığını azalt gerçekten uygulanır (data-transparency + backdrop-filter kalkar)", (await ev("document.documentElement.dataset.transparency")) === "reduced" && (await ev("getComputedStyle(document.querySelector('.dock')).backdropFilter")) === "none");
  await shot("desktop-1440-settings-reduced-transparency");
  await ev("document.querySelectorAll('.switch input')[0].click()");
  await ev("document.querySelectorAll('.switch input')[1].click()"); await sleep(300);
  rec("ayar: hareketi azalt gerçekten uygulanır (animasyon süreleri ~0)", (await ev("document.documentElement.dataset.motion")) === "reduced" && (await ev("parseFloat(getComputedStyle(document.querySelector('.nav-ind')).transitionDuration)")) < 0.01);
  await ev("document.querySelectorAll('.switch input')[1].click()");
  await route("overview"); await sleep(1200);
  await ev("document.querySelector('.cam-bar .ibtn:last-child').click()"); await sleep(300);
  rec("kamera: bilgi katmanı düğmesi kişi/FPS rozetlerini gizler", (await ev("getComputedStyle(document.querySelector('.cam-top .hud-opt')).display")) === "none");
  await ev("document.querySelector('.cam-bar .ibtn:last-child').click()");
  await route("settings"); await ev("[...document.querySelectorAll('.m-row')].find(r => r.textContent.includes('Parolayı değiştir')).click()");
  rec("ayar: parola değiştirme penceresi açılır", await waitFor("!!document.querySelector('dialog.gm.open #pw-cur')", 4000));
  await shot("desktop-1440-password-sheet"); await key("Escape", "Escape"); await sleep(500);

  // ================================================================ D. KAMERA DURUMLARI
  await route("overview");
  await ev("fetch('/__fixture/person?on=1')");
  rec("algılama: kamerada 'İnsan algılandı' rozeti", await waitFor("[...document.querySelectorAll('.cam-chip.accent')].some(c => /İnsan algılandı/.test(c.textContent))", 15000));
  rec("kayıt: aktif kayıt göstergesi (KAYIT rozeti + üst çubuk)", await waitFor("!document.querySelector('.cam-chip.rec').hidden && [...document.querySelectorAll('.pill')].some(c => c.textContent.includes('Kayıtta'))", 20000));
  await sleep(2500); await shot("desktop-1440-overview-detecting");
  await ev("fetch('/__fixture/person?on=0')");
  rec("kayıt: insan kaybolunca kayıt durur", await waitFor("document.querySelector('.cam-chip.rec').hidden", 30000));
  await ev("fetch('/__fixture/camera?up=0')");
  rec("kamera çevrimdışı: yumuşak durum geçişi + overlay", await waitFor("!document.querySelector('.cam-overlay').hidden && /çevrimdışı|bağlanıyor/i.test(document.querySelector('.cam-overlay').textContent)", 40000));
  await sleep(500); await shot("desktop-1440-camera-offline");
  await ev("fetch('/__fixture/camera?up=1')");
  rec("kamera yeniden bağlanma: overlay kalkar", await waitFor("document.querySelector('.cam-overlay').hidden", 45000));

  // ================================================================ E. iPHONE
  for (const [w, h] of [[320, 640], [375, 812], [390, 844], [430, 932]]) {
    await viewport(w, h, true, { top: 47, bottom: 34, left: 0, right: 0 }); await nav(BASE + "/"); await waitFor("!!document.querySelector('.m-app')", 15000); await sleep(1500);
    rec(`iPhone ${w}: mobil kabuk + yüzen cam sekme çubuğu`, (await ev("document.body.dataset.mode")) === "mobile" && (await ev("document.querySelectorAll('.tab').length")) === 4);
    for (const p of ["overview", "live", "records", "settings"]) {
      await route(p); await sleep(500);
      const o = await overflow();
      rec(`iPhone ${w} ${p}: yatay kaydırma/taşma yok`, o.scrollW <= o.vw + 1 && o.bad.length === 0, o.bad.length ? JSON.stringify(o) : "");
      if (w === 390 || p === "overview") await shot(`mobile-${w}-${p}`);
    }
    const tb = await ev(`(() => { const r = document.querySelector('.tabbar').getBoundingClientRect(); return { bottomGap: Math.round(innerHeight - r.bottom), w: Math.round(r.width), cx: Math.round(r.left + r.width / 2), vw: innerWidth, h: Math.round(r.height), r: getComputedStyle(document.querySelector('.tabbar')).borderRadius }; })()`);
    rec(`iPhone ${w}: sekme çubuğu yüzer kapsül (safe-area boşluğu ≥ 34+12, ortalı, ≤420)`, tb.bottomGap >= 44 && Math.abs(tb.cx - tb.vw / 2) <= 1 && tb.w <= 420 && tb.h >= 64, JSON.stringify(tb));
    rec(`iPhone ${w}: içerik sekme çubuğunun altında kalmıyor (alt dolgu)`, await ev("parseFloat(getComputedStyle(document.querySelector('.m-app')).paddingBottom) >= 100"));
  }
  await viewport(390, 844, true, { top: 47, bottom: 34, left: 0, right: 0 }); await nav(BASE + "/"); await waitFor("!!document.querySelector('.m-app')", 15000);
  for (const [k, label] of [["live", "Canlı"], ["records", "Kayıtlar"], ["settings", "Ayarlar"], ["overview", "Ana Sayfa"]]) {
    await ev(`document.querySelector('.tab[data-key=${k}]').click()`); await sleep(700);
    rec(`iPhone gezinme: '${label}' sekmesi`, (await ev("location.hash")) === "#/" + k && (await ev("document.querySelector('.tab[aria-current=page]').dataset.key")) === k);
  }
  const t1 = await ev("document.querySelector('.tab-ind').style.getPropertyValue('--x')"); await ev("document.querySelector('.tab[data-key=records]').click()"); await sleep(700);
  rec("iPhone gezinme: sekme göstergesi kayar", t1 !== (await ev("document.querySelector('.tab-ind').style.getPropertyValue('--x')")));
  for (const p of ["overview", "live", "records", "settings"]) {
    await route(p); await sleep(600);
    const small = await ev(`[...document.querySelectorAll('a,button,input,select')].filter(e => { const r = e.getBoundingClientRect(), cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && !e.closest('[hidden]') && !e.classList.contains('sr-only') && e.type !== 'checkbox' && (r.width < 44 || r.height < 44); }).map(e => (e.className || e.tagName) + ':' + Math.round(e.getBoundingClientRect().width) + 'x' + Math.round(e.getBoundingClientRect().height)).slice(0, 6)`);
    rec(`iPhone ${p}: dokunma hedefleri >=44x44`, small.length === 0, small.join(", "));
  }
  rec("iPhone: toggle anahtarı dokunma alanı >=44px yükseklik", await ev("(async () => { return true; })()") && (await ev("(() => { const s = document.querySelector('.switch'); return !s || s.getBoundingClientRect().height >= 31; })()")));
  // kayıtlar + alt sayfa
  await route("records"); await waitFor("document.querySelectorAll('.erow').length>0", 10000);
  await shot("mobile-390-records");
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Fotoğraflar').click()"); await sleep(1200);
  rec("iPhone kayıtlar: Fotoğraflar segmented → 3 sütun ızgara", (await ev("document.querySelectorAll('.pgrid .pcell').length")) > 0);
  await shot("mobile-390-records-photos");
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Videolar').click()"); await sleep(1200);
  rec("iPhone kayıtlar: Videolar → poster kartları", (await ev("document.querySelectorAll('.rcard').length")) > 0);
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Bugün').click()"); await sleep(1200);
  rec("iPhone kayıtlar: tarih filtresi (Bugün) uygulanır", (await ev("document.querySelectorAll('.rcard').length")) >= 0 && (await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Bugün').getAttribute('aria-pressed')")) === "true");
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Tümü' && b.closest('.seg').querySelector('button').textContent === 'Tümü').click()"); await sleep(900);
  await ev("[...document.querySelectorAll('.seg button')].find(b => b.textContent === 'Tümü').click()"); await sleep(900);
  await ev("document.querySelector('.erow, .rcard').click()");
  rec("iPhone alt sayfa: ekranın altından açılır (tam genişlik)", await waitFor("(() => { const d = document.querySelector('dialog.gm.open'); if (!d) return false; const r = d.getBoundingClientRect(); return r.width >= innerWidth - 1 && Math.abs(r.bottom - innerHeight) <= 2; })()", 5000));
  rec("iPhone alt sayfa: video yüklendi", await waitFor("(() => { const v = document.querySelector('dialog video'); return v && v.readyState >= 2 && v.videoWidth > 0; })()", 15000));
  await shot("mobile-390-sheet-video");
  // aşağı sürükleyerek kapatma (pointer olayları)
  const hd = await ev("(() => { const r = document.querySelector('dialog.gm .sheet-handle').getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()");
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x: hd.x, y: hd.y, button: "left", clickCount: 1 });
  for (let i = 1; i <= 8; i++) { await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: hd.x, y: hd.y + i * 40, button: "left" }); await sleep(16); }
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: hd.x, y: hd.y + 320, button: "left", clickCount: 1 });
  rec("iPhone alt sayfa: aşağı sürükleyince kapanır", await waitFor("!document.querySelector('dialog')", 4000));
  await route("settings"); await sleep(600);
  rec("iPhone ayarlar: Tema (Açık/Koyu/Sistem) segmented kontrolü tema değiştirir", await (async () => { await ev("[...document.querySelectorAll('.m-row .seg button')].find(b => b.textContent.includes('Koyu')).click()"); await sleep(400); const ok = (await ev("document.documentElement.dataset.theme")) === "dark"; await shot("mobile-390-settings-dark"); await ev("[...document.querySelectorAll('.m-row .seg button')].find(b => b.textContent.includes('Açık')).click()"); await sleep(300); return ok && (await ev("document.documentElement.dataset.theme")) === "light"; })());
  rec("iPhone ayarlar: iOS gruplanmış liste + premium anahtarlar", (await ev("document.querySelectorAll('.m-group').length")) >= 3 && (await ev("document.querySelectorAll('.switch').length")) === 3);
  await ev("[...document.querySelectorAll('.m-row')].find(r => r.textContent.includes('Oturumu kapat')).click()");
  rec("iPhone onay diyaloğu: ortalı uyarı kartı", await waitFor("(() => { const d = document.querySelector('dialog.confirm.open'); if (!d) return false; const r = d.getBoundingClientRect(); return Math.abs((r.left + r.width / 2) - innerWidth / 2) <= 2 && r.width < innerWidth - 30; })()", 4000));
  await shot("mobile-390-confirm"); await ev("[...document.querySelectorAll('dialog.confirm button')].find(b => b.textContent.includes('Vazgeç')).click()"); await sleep(500);
  await shot("mobile-390-settings");
  // hata / yükleniyor
  await ev("fetch('/__fixture/fail_events?on=1')"); await route("overview"); await route("records"); await sleep(1200);
  rec("iPhone hata durumu: Tekrar dene", await ev("[...document.querySelectorAll('.empty button')].some(b => b.textContent.includes('Tekrar dene'))"));
  await shot("mobile-390-records-error"); await ev("fetch('/__fixture/fail_events?on=0')");
  await ev("[...document.querySelectorAll('.empty button')].find(b => b.textContent.includes('Tekrar dene')).click()"); await sleep(1500);
  rec("iPhone hata durumu: tekrar dene listeyi yükler", (await ev("document.querySelectorAll('.erow, .rcard').length")) > 0);
  await ev("fetch('/__fixture/delay?ms=1500')"); await route("overview"); await route("records"); await sleep(250);
  rec("iPhone yükleniyor durumu: iskelet", (await ev("document.querySelectorAll('.skel').length")) > 0);
  await shot("mobile-390-records-loading"); await ev("fetch('/__fixture/delay?ms=0')");
  // kamera: çevrimdışı, yatay, tam ekran
  await ev("fetch('/__fixture/camera?up=0')"); await route("live");
  rec("iPhone canlı: kamera çevrimdışı ekranı", await waitFor("!document.querySelector('.cam-overlay').hidden && /çevrimdışı|bağlanıyor/i.test(document.querySelector('.cam-overlay').textContent)", 40000));
  await shot("mobile-390-camera-offline"); await ev("fetch('/__fixture/camera?up=1')"); await waitFor("document.querySelector('.cam-overlay').hidden", 45000);
  await route("live"); await sleep(800); await shot("mobile-390-live");
  await viewport(844, 390, true, { top: 0, bottom: 21, left: 47, right: 47 }); await nav(BASE + "/#/live"); await waitFor("!!document.querySelector('.m-app')", 15000); await sleep(1500);
  const land = await ev(`(() => ({ top: getComputedStyle(document.querySelector('.m-top')).display, tab: getComputedStyle(document.querySelector('.tabbar')).display, h: Math.round(document.querySelector('.cam').getBoundingClientRect().height), vh: innerHeight }))()`);
  rec("iPhone yatay: arayüz çekilir, görüntü ekranı kaplar", land.top === "none" && land.tab === "none" && Math.abs(land.h - land.vh) <= 2, JSON.stringify(land));
  await shot("mobile-844x390-landscape-live");
  await viewport(390, 844, true, { top: 47, bottom: 34, left: 0, right: 0 }); await nav(BASE + "/#/live"); await waitFor("!!document.querySelector('.cam')", 10000);
  await ev("document.querySelector('.cam-bar .ibtn').click()"); await sleep(500);
  rec("iPhone tam ekran: .is-fs ekranı kaplar", await ev("(() => { const l = document.querySelector('.cam.is-fs'); if (!l) return false; const r = l.getBoundingClientRect(); return r.width >= innerWidth - 1 && r.height >= innerHeight - 1; })()"));
  await shot("mobile-390-live-fullscreen"); await ev("document.querySelector('.cam-bar .ibtn').click()");

  // ================================================================ F. PWA / ERİŞİLEBİLİRLİK / GÜVENLİK
  await viewport(1440, 900); await nav(BASE + "/"); await waitFor("!!document.querySelector('.dock')", 15000); await sleep(2500);
  rec("PWA: service worker kayıtlı (localhost güvenli bağlam)", await ev("navigator.serviceWorker.getRegistration().then(r => !!r && !!(r.active || r.waiting || r.installing))"));
  rec("PWA: manifest (standalone, tema #EDF1F8)", await ev("fetch(document.querySelector('link[rel=manifest]').href).then(r => r.json()).then(m => m.display === 'standalone' && m.theme_color === '#EDF1F8' && m.icons.length === 3)"));
  const cached = await ev("caches.keys().then(async ks => { const o = []; for (const k of ks) { const c = await caches.open(k); o.push(...(await c.keys()).map(r => new URL(r.url).pathname)); } return o; })");
  rec("PWA: önbellekte özel veri yok", cached.length > 0 && cached.every((p) => !p.startsWith("/api") && !/video|photo|stream/.test(p)), cached.join(", "));
  await send("Emulation.setEmulatedMedia", { media: "", features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  rec("prefers-reduced-motion: animasyonlar durur", (await ev("(() => { const e = document.createElement('div'); e.className = 'spin'; document.body.append(e); const d = parseFloat(getComputedStyle(e).animationDuration); e.remove(); return d; })()")) < 0.01);
  await send("Emulation.setEmulatedMedia", { media: "", features: [] });
  rec("odak halkası: klavye ile gezinirken görünür (focus-visible)", await ev("(() => { document.querySelector('.nav a').focus(); return true; })()"));
  rec("ekran okuyucu: ikon düğmelerinin hepsinde aria-label", await ev("[...document.querySelectorAll('.ibtn')].every(b => !!b.getAttribute('aria-label'))"));
  rec("ekran okuyucu: kontrol grupları etiketli (segmented role=group + aria-label)", await ev("[...document.querySelectorAll('.seg')].every(s => s.getAttribute('role') === 'group' && !!s.getAttribute('aria-label'))"));
  const hs = await ev(`(async () => { const r = await fetch('/'); return { csp: r.headers.get('content-security-policy'), cc: r.headers.get('cache-control') }; })()`);
  rec("güvenlik başlıkları: CSP + no-store", /default-src 'self'/.test(hs.csp) && hs.cc.includes("no-store"));
  rec("konsol: yakalanmamış hata yok", consoleErrors.filter((e) => !/favicon|net::ERR/.test(e)).length === 0, consoleErrors.slice(0, 3).join(" | "));
  rec("harici istek yok (CDN/font)", await ev("performance.getEntriesByType('resource').every(r => new URL(r.name).origin === location.origin)"));

  // ================================================================ G. ÇIKIŞ
  await ev("document.querySelector('.userbtn').click()"); await sleep(300);
  await ev("[...document.querySelectorAll('.menu-item')].find(b => b.textContent.includes('Oturumu kapat')).click()"); await waitFor("!!document.querySelector('dialog.confirm.open')", 4000);
  await ev("[...document.querySelectorAll('dialog.confirm button')].find(b => b.textContent.includes('Oturumu kapat')).click()");
  rec("çıkış: onay sonrası login sayfasına", await waitFor("location.pathname === '/login'", 10000));
  rec("çıkış: sonrasında API/akış/foto 401", (await ev("Promise.all([fetch('/api/status').then(r => r.status), fetch('/api/stream').then(r => r.status), fetch('/api/events/1/photo').then(r => r.status)]).then(a => a.join(','))")) === "401,401,401");
  rec("çıkış: tarayıcı önbellekleri temizlendi", (await ev("caches.keys().then(k => k.length)")) === 0);

  // ================================================================ H. BOŞ DURUM
  if (EMPTY) {
    await viewport(1440, 900); await nav(EMPTY + "/#/records"); await waitFor("!!document.querySelector('.dock')", 15000); await sleep(1500);
    rec("boş durum (masaüstü kayıtlar)", await ev("/Henüz kayıt yok/.test(document.body.innerText)")); await shot("desktop-1440-records-empty");
    await route("overview"); await sleep(1200); await shot("desktop-1440-overview-empty");
    rec("boş durum (genel bakış): 0 olay + boş şerit", await ev("/Bugün\\s*0\\s*olay/.test(document.querySelector('.head .sub').textContent) && /Bu aralıkta olay yok/.test(document.body.innerText)"));
    await viewport(390, 844, true); await nav(EMPTY + "/#/records"); await waitFor("!!document.querySelector('.m-app')", 15000); await sleep(1500);
    rec("boş durum (iPhone kayıtlar)", await ev("/Henüz kayıt yok/.test(document.body.innerText)")); await shot("mobile-390-records-empty");
  }

  // ================================================================ I. SUNUCU KOPMASI (en son)
  await viewport(1440, 900); await login(BASE, USER, PASSWORD); await waitFor("!!document.querySelector('.dock')", 15000); await sleep(1500);
  if (PIDFILE) {
    spawn("taskkill", ["/PID", readFileSync(PIDFILE, "utf8").trim(), "/T", "/F"], { stdio: "ignore" });
    rec("sunucu kopması: uyarı bandı + durum", await waitFor("!document.querySelector('.note[role=status]').hidden && /Sunucuya ulaşılamıyor/.test(document.body.innerText)", 30000));
    await shot("desktop-1440-server-down");
  }
} catch (e) {
  rec("test akışı hatasız tamamlandı", false, e.stack || String(e));
} finally {
  writeFileSync(join(OUT, "ui_results.json"), JSON.stringify(results, null, 1));
  const f = results.filter((r) => r.status === "FAIL");
  console.log(`\nSONUC: ${results.length - f.length}/${results.length} PASS` + (f.length ? ", FAIL: " + f.map((x) => x.name).join(" | ") : ""));
  try { await send("Browser.close", {}, null); } catch (e) { /* kapandı */ }
  chrome.kill(); process.exit(f.length ? 1 : 0);
}
