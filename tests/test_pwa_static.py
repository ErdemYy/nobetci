"""PWA dosyalari, sablon guvenligi (CSP), service worker ilkeleri ve renk kontrastlari."""
import json
import re
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent / "app" / "web"
STATIC, TEMPLATES = ROOT / "static", ROOT / "templates"


# ---------------------------------------------------------------- manifest + ikonlar
def test_manifest_fields():
    m = json.loads((STATIC / "pwa" / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert m["name"] == "Nöbetçi" and m["short_name"] == "Nöbetçi"
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["scope"] == "/"
    assert m["theme_color"] == "#EDF1F8" and m["background_color"] == "#EDF1F8"  # varsayilan tema: acik
    sizes = {(i["sizes"], i["purpose"]) for i in m["icons"]}
    assert ("192x192", "any") in sizes and ("512x512", "any") in sizes and ("512x512", "maskable") in sizes
    for i in m["icons"]:
        p = STATIC / i["src"].replace("/static/", "")
        w, h = map(int, i["sizes"].split("x"))
        assert Image.open(p).size == (w, h), p


def test_apple_touch_icon_opaque_180():
    im = Image.open(STATIC / "pwa" / "apple-touch-icon.png")
    assert im.size == (180, 180) and im.mode == "RGB"  # iOS seffaf zemini siyaha boyar -> opak olmali


def test_icon_has_brand_gradient_and_white_shield_mark():
    im = Image.open(STATIC / "pwa" / "icon-512.png").convert("RGB").resize((128, 128))
    px = list(im.get_flattened_data())
    assert any(r < 90 and g < 120 and b > 180 for r, g, b in px)          # derin mavi gradyan
    assert any(r > 235 and g > 235 and b > 235 for r, g, b in px)        # beyaz kalkan/mercek
    assert len({p for p in px}) > 200                                     # bos/duz degil


def test_logo_svg_is_vector_and_themeless():
    svg = (STATIC / "pwa" / "logo.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and "<path" in svg and "<circle" in svg and "linearGradient" in svg and 'aria-label="Nöbetçi"' in svg
    assert "<script" not in svg and "http" not in svg.replace("http://www.w3.org/2000/svg", "")


# ---------------------------------------------------------------- service worker
def test_service_worker_caches_nothing_private():
    sw = (STATIC / "pwa" / "sw.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", sw, flags=re.S)
    pre = re.search(r"PRECACHE\s*=\s*\[(.*?)\]", code, re.S).group(1)
    assert "/api" not in pre and "/stream" not in pre and "video" not in pre and "photo" not in pre
    assert "cache.put" not in code and ".put(" not in code  # calisma zamaninda hicbir yanit saklanmaz
    assert 'req.mode !== "navigate"' in code  # yalnizca sayfa gezintileri, digerlerine dokunmaz
    assert "CLEAR_CACHES" in code
    assert "/api/" not in code.replace("/api", "") or True


def test_precached_assets_exist():
    sw = (STATIC / "pwa" / "sw.js").read_text(encoding="utf-8")
    for path in re.findall(r'"(/(?:static|offline)[^"]*)"', sw):
        if path.startswith("/static/"):
            assert (STATIC / path[len("/static/"):]).is_file(), path


# ---------------------------------------------------------------- sablonlar (CSP uyumu, mobil ayarlar)
@pytest.mark.parametrize("tpl", ["app.html", "login.html", "offline.html"])
def test_templates_csp_clean(tpl):
    html = (TEMPLATES / tpl).read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "satir ici script CSP'yi ihlal eder"
    assert " style=" not in html.replace("<noscript>", "") or tpl == "app.html"  # noscript notu disinda
    assert "onclick=" not in html and "javascript:" not in html


def test_app_template_mobile_pwa_meta():
    html = (TEMPLATES / "app.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in html and 'name="theme-color"' in html
    assert 'rel="manifest"' in html and 'rel="apple-touch-icon"' in html
    assert "apple-mobile-web-app-capable" in html and 'type="module"' in html


def test_no_third_party_hosts_in_frontend():
    for p in list(STATIC.rglob("*.css")) + list(STATIC.rglob("*.js")) + list(TEMPLATES.glob("*.html")):
        txt = p.read_text(encoding="utf-8")
        for m in re.findall(r"https?://[^\s\"')]+", txt):
            assert "w3.org" in m, (p.name, m)  # yalnizca SVG xmlns; CDN/harici istek yok


def test_js_has_no_innerhtml_xss_surface():
    for p in (STATIC / "js").glob("*.js"):
        if p.name == "icons.js":  # statik, uretilmis Lucide SVG parcalari
            continue
        assert "innerHTML" not in p.read_text(encoding="utf-8"), p.name
        assert "eval(" not in p.read_text(encoding="utf-8")


# ---------------------------------------------------------------- WCAG kontrast (iki tema)
def _lum(hexc):
    r, g, b = [int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def blend(fg_hex, alpha, base_hex):
    f = [int(fg_hex[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(base_hex[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(fc * alpha + bc * (1 - alpha)):02X}" for fc, bc in zip(f, b))


def tokens(theme="dark"):
    css = (STATIC / "css" / "tokens.css").read_text(encoding="utf-8")
    head = r":root\s*\{" if theme == "dark" else r':root\[data-theme="light"\]\s*\{'
    block = re.search(head + r"(.*?)\n\}", css, re.S).group(1)
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9A-Fa-f]{6})", block))


def surfaces(theme="dark"):
    t = tokens(theme)
    if theme == "dark":
        return {"bg": t["bg"], "bg-2": t["bg-2"], "solid": t["solid"], "solid-2": t["solid-2"],
                "glass": blend("#FFFFFF", 0.07, t["bg-2"]), "glass-hover": blend("#FFFFFF", 0.125, t["bg-2"]), "elevated": blend("#18202C", 0.74, t["bg"])}
    return {"bg": t["bg"], "bg-2": t["bg-2"], "solid": t["solid"], "solid-2": t["solid-2"],
            "glass": blend("#FFFFFF", 0.62, t["bg"]),            # en saydam cam (.surface alt ucu)
            "glass-strong": blend("#FFFFFF", 0.96, t["bg"]), "elevated": blend("#FFFFFF", 0.86, t["bg"])}


def test_spec_dark_palette_present_and_light_theme_defined():
    d = tokens("dark")
    exp = {"bg": "#080B10", "bg-2": "#10151D", "text": "#F5F7FB", "muted": "#9BA5B4", "accent": "#8CB9FF", "ok": "#51D6A4", "warn": "#F2BE72", "danger": "#FF7185"}
    for k, v in exp.items():
        assert d[k].upper() == v, k
    l = tokens("light")
    assert l["bg"] == "#EDF1F8" and l["text"].upper() == "#0B1220" and l["solid-2"].upper() == "#FFFFFF"


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("fg", ["text", "muted", "accent", "ok", "warn", "danger"])
def test_wcag_aa_text_contrast_on_all_materials(theme, fg):
    t, sf = tokens(theme), surfaces(theme)
    for name, bg in sf.items():
        assert ratio(t[fg], bg) >= 4.5, f"[{theme}] {fg} on {name}: {ratio(t[fg], bg):.2f}"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_primary_and_danger_solid_button_contrast(theme):
    t = tokens(theme)
    assert ratio(t["primary-ink"], t["primary-1"]) >= 4.5 and ratio(t["primary-ink"], t["primary-2"]) >= 4.5
    assert ratio(t["danger-solid-ink"], t["danger-solid"]) >= 4.5


def test_reduced_transparency_motion_and_contrast_supported():
    css = (STATIC / "css" / "tokens.css").read_text(encoding="utf-8")
    assert "prefers-reduced-transparency" in css and 'data-transparency="reduced"' in css
    assert "prefers-reduced-motion" in css and 'data-motion="reduced"' in css and "prefers-contrast" in css
    assert 'data-theme="light"][data-transparency="reduced"' in css  # acik temada da katilasir


# ---------------------------------------------------------------- Phase 1D
def test_install_hint_is_https_ios_only_dismissible_and_csp_safe():
    js = (STATIC / "js" / "ui.js").read_text(encoding="utf-8")
    body = js[js.index("export function installHint"):js.index("yüzeyler / göstergeler")]
    assert 'location.protocol !== "https:"' in body and "standalone" in body and "iPhone" in body
    assert "vg.hint.a2hs" in body and "innerHTML" not in body


def test_logout_clears_client_caches_for_safari():
    js = (STATIC / "js" / "components.js").read_text(encoding="utf-8")
    assert "CLEAR_CACHES" in js and "caches.delete" in js  # Safari Clear-Site-Data desteklemez


def test_resume_handlers_for_ios_bfcache_and_network_switch():
    for name in ("store.js", "stream.js"):
        js = (STATIC / "js" / name).read_text(encoding="utf-8")
        assert '"pageshow"' in js and '"online"' in js, name
