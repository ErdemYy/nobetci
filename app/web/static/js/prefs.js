// Bu cihaza özgü görünüm tercihleri (localStorage). Backend'e gitmez; gerçekten arayüzü değiştirir.
const KEY = "vg.prefs.v1";
const DEFAULTS = { theme: "light", transparency: "auto", motion: "auto", hud: true, homePreview: true };
let state = { ...DEFAULTS };
const subs = new Set();
const darkMQ = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

try { Object.assign(state, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch (e) { /* depolama kapalı olabilir */ }

export const resolvedTheme = () => (state.theme === "dark" || (state.theme === "system" && darkMQ && darkMQ.matches) ? "dark" : "light");

export function apply() {
  const root = document.documentElement;
  root.dataset.theme = resolvedTheme();
  root.dataset.transparency = state.transparency === "reduced" ? "reduced" : "auto";
  root.dataset.motion = state.motion === "reduced" ? "reduced" : "auto";
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", root.dataset.theme === "dark" ? "#080B10" : "#EDF1F8");
}
export const get = (k) => state[k];
export function set(k, v) {
  state[k] = v;
  try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* yut */ }
  apply();
  subs.forEach((f) => f(k, v));
}
export const subscribe = (fn) => { subs.add(fn); return () => subs.delete(fn); };
export function clearAll() { try { localStorage.removeItem(KEY); } catch (e) { /* yut */ } state = { ...DEFAULTS }; apply(); }
if (darkMQ && darkMQ.addEventListener) darkMQ.addEventListener("change", () => { if (state.theme === "system") { apply(); subs.forEach((f) => f("theme", "system")); } });
apply();
