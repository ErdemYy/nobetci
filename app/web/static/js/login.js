// Giriş sayfası: gerçek backend doğrulaması, yükleniyor/hata/kilit durumları, klavye ve mobil klavye davranışı.
import { icon } from "./icons.js";
import * as prefs from "./prefs.js";

const form = document.getElementById("login-form");
const msg = document.getElementById("msg");
const submit = document.getElementById("submit");
const user = document.getElementById("username");
const pw = document.getElementById("password");
const toggle = document.getElementById("pw-toggle");
const card = document.getElementById("card");
let csrf = null, lockTimer = null;

toggle.replaceChildren(icon("eye", 20));
// tema anahtarı (gerçek: prefs.theme)
const themeBtn = document.getElementById("theme-toggle");
const syncTheme = () => { const dark = prefs.resolvedTheme() === "dark"; themeBtn.replaceChildren(icon(dark ? "sun" : "moon", 20)); const t = dark ? "Açık temaya geç" : "Koyu temaya geç"; themeBtn.setAttribute("aria-label", t); themeBtn.dataset.tip = t; };
themeBtn.addEventListener("click", () => prefs.set("theme", prefs.resolvedTheme() === "dark" ? "light" : "dark"));
prefs.subscribe((k) => { if (k === "theme") syncTheme(); });
syncTheme();
async function init() {
  try {
    const j = await (await fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" })).json();
    csrf = j.data.csrf_token;
    if (j.data.authenticated || !j.data.auth_required) location.replace("/");
  } catch (e) { show("Sunucuya ulaşılamıyor. Bağlantınızı kontrol edin."); }
}
function show(text, tone = "danger") { msg.textContent = text; msg.dataset.tone = tone; }
function setLoading(on) { submit.classList.toggle("is-loading", on); submit.disabled = on; if (on) submit.setAttribute("aria-busy", "true"); else submit.removeAttribute("aria-busy"); }
function shake() { card.classList.remove("shake"); void card.offsetWidth; card.classList.add("shake"); }
function invalid(on) { for (const el of [user, pw]) el.parentElement.dataset.invalid = on ? "1" : "0"; }

toggle.addEventListener("click", () => {
  const visible = pw.type === "text";
  pw.type = visible ? "password" : "text";
  toggle.replaceChildren(icon(visible ? "eye" : "eye-off", 20));
  toggle.setAttribute("aria-pressed", String(!visible));
  toggle.setAttribute("aria-label", visible ? "Parolayı göster" : "Parolayı gizle");
});
// mobil klavye açılınca odaktaki alanı görünür tut
for (const el of [user, pw]) el.addEventListener("focus", () => setTimeout(() => el.scrollIntoView({ block: "center", behavior: "smooth" }), 250));

function lock(seconds) {
  clearInterval(lockTimer);
  let left = seconds;
  submit.disabled = true;
  const tick = () => {
    if (left <= 0) { clearInterval(lockTimer); submit.disabled = false; show("", ""); return; }
    show("Çok fazla başarısız deneme. " + left + " sn sonra tekrar deneyin."); left -= 1;
  };
  tick(); lockTimer = setInterval(tick, 1000);
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = user.value.trim(), password = pw.value;
  invalid(false);
  if (!username || !password) { invalid(true); show("Kullanıcı adı ve parola gerekli."); shake(); return; }
  setLoading(true); show("");
  try {
    if (!csrf) await init();
    const r = await fetch("/api/auth/login", { method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, Accept: "application/json" }, body: JSON.stringify({ username, password }) });
    const j = await r.json().catch(() => null);
    if (r.ok && j && j.ok) { card.style.opacity = "0.6"; location.replace("/"); return; }
    pw.value = ""; invalid(true); shake();
    if (r.status === 429) { setLoading(false); lock(parseInt(r.headers.get("Retry-After") || "60", 10)); return; }
    if (r.status === 403) { await init(); show("Oturum doğrulaması yenilendi, lütfen tekrar deneyin."); }
    else show((j && j.error && j.error.message) || "Giriş başarısız.");
    pw.focus();
  } catch (err) { show("Sunucuya ulaşılamıyor. Bağlantınızı kontrol edin."); shake(); }
  setLoading(false);
});
init();
