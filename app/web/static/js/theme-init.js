// Boyamadan ÖNCE çalışır (senkron, <head>): kayıtlı tema tercihini uygular → açık/koyu "yanıp sönme" olmaz.
(function () {
  var theme = "light";
  try { var p = JSON.parse(localStorage.getItem("vg.prefs.v1") || "{}"); if (p.theme) theme = p.theme; } catch (e) { /* depolama kapalı */ }
  var dark = theme === "dark" || (theme === "system" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  var root = document.documentElement;
  root.dataset.theme = dark ? "dark" : "light";
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", dark ? "#080B10" : "#EDF1F8");
})();
