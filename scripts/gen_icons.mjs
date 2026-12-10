// Lucide (ISC) SVG'lerinden app/web/static/js/icons.js uretir. Kullanim:
//   node scripts/gen_icons.mjs <lucide-static/icons klasoru>
import { readFileSync, writeFileSync } from "node:fs";
const dir = process.argv[2];
const names = ["layout-dashboard","video","calendar-clock","film","activity","settings","shield-check","shield-alert","camera","camera-off","user","users","circle-dot","hard-drive","wifi","wifi-off","maximize","minimize","download","play","x","log-out","lock","key-round","triangle-alert","circle-check","circle-x","info","clock","refresh-cw","chevron-right","chevron-down","house","scan-eye","server","cpu","history","funnel","smartphone","monitor","arrow-up-right","loader-circle","image","video-off","timer","circle-alert","chevron-left","clapperboard","radio","gauge","globe","database","aperture","eye","eye-off","check","calendar","sliders-horizontal","layout-grid","ellipsis","shield","images","panel-left","fingerprint","signal","bell-off","sun-moon","smartphone-nfc","sun","moon","palette","laptop"];
const map = {};
for (const n of names) {
  const svg = readFileSync(`${dir}/${n}.svg`, "utf8");
  const inner = svg.replace(/<!--[\s\S]*?-->/g, "").replace(/^[\s\S]*?<svg[\s\S]*?>/, "").replace(/<\/svg>\s*$/, "").replace(/\s+/g, " ").trim();
  map[n] = inner;
}
const out = `// Otomatik uretildi: scripts/gen_icons.mjs (Lucide v1.75.0, ISC lisansi - bkz. static/vendor/LICENSE-lucide-ISC.txt)
const ICONS = ${JSON.stringify(map, null, 1)};

const NS = "http://www.w3.org/2000/svg";
export function icon(name, size = 20, cls = "") {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.75");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", "ico" + (cls ? " " + cls : ""));
  svg.innerHTML = ICONS[name] || "";
  return svg;
}
export const iconNames = Object.keys(ICONS);
`;
writeFileSync("app/web/static/js/icons.js", out);
console.log("icons:", names.length);
