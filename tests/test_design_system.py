"""Obsidian Glass tasarim sistemi: bilesen API'si, yuzey tipleri, performans ve erisilebilirlik kurallari (statik denetim)."""
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "app" / "web" / "static"
CSS = {p.name: p.read_text(encoding="utf-8") for p in (STATIC / "css").glob("*.css")}
JS = {p.name: p.read_text(encoding="utf-8") for p in (STATIC / "js").glob("*.js")}


def rule(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


def test_four_surface_types_exist():
    g = CSS["glass.css"]
    for sel in (".surface", ".surface-solid", ".surface-elev", ".btn", ".seg", ".ibtn"):  # glass / solid / elevated / interactive
        assert rule(g, sel), sel


def test_blur_is_not_used_on_plain_panels_for_safari_performance():
    g = CSS["glass.css"]
    assert "backdrop-filter" not in rule(g, ".surface") and "backdrop-filter" not in rule(g, ".surface-solid")
    assert "backdrop-filter" in rule(g, ".surface-elev")  # yalniz yukseltilmis/yuzen katmanlarda


def test_button_system_states_present():
    g = CSS["glass.css"]
    for needle in (".btn-primary", ".btn-danger", ".btn-danger-solid", ".btn-ghost", ".btn.is-loading", "[disabled]", ":focus-visible", ".btn:active", ".ibtn", "[data-tip]"):
        assert needle in g, needle


def test_segmented_has_sliding_indicator_and_ios_switch():
    g = CSS["glass.css"]
    assert ".seg-ind" in g and "translateX(var(--x" in g and "var(--spring)" in g
    assert ".switch" in g and "width: 51px" in g and "height: 31px" in g  # iOS anahtar olculeri


def test_floating_tabbar_and_safe_area():
    s = CSS["shell.css"]
    tb = rule(s, ".tabbar")
    assert "position: fixed" in tb and "safe-area" not in tb or "var(--safe-bottom)" in tb
    assert "var(--safe-bottom)" in tb and "border-radius: var(--r-pill)" in tb and "width: min(calc(100vw - 28px), 420px)" in tb
    assert "translateX(-50%)" not in tb  # WebKit fixed+transform+backdrop-filter kayma hatasini onler
    assert ".m-scroll" in s and "overflow-y: auto" in rule(s, ".m-scroll")
    assert 'html[data-mode="mobile"]' in s and "overflow: hidden" in rule(s, 'html[data-mode="mobile"]')
    assert 'data-kb="1"' in s
    assert ".tab-ind" in s and "min-height: 56px" in s
    assert "env(safe-area-inset-bottom" in CSS["tokens.css"]
    assert "visualViewport" in JS["main.js"] and "mobileScroller" in JS["main.js"]


def test_motion_durations_within_spec():
    t = CSS["tokens.css"]
    got = dict(re.findall(r"--t-(press|hover|panel|modal|sheet):\s*(\d+)ms", t))
    assert 100 <= int(got["press"]) <= 160 and 160 <= int(got["hover"]) <= 220
    assert 220 <= int(got["panel"]) <= 320 and 250 <= int(got["modal"]) <= 350 and 280 <= int(got["sheet"]) <= 400


def test_no_endless_glow_animations():
    anim = " ".join(re.findall(r"animation:[^;]+;", " ".join(CSS.values())))
    # sonsuz animasyonlar yalniz islevsel: donen yukleme, iskelet, kayit halkasi, giris irisi
    infinite = re.findall(r"(\w[\w-]*)\s[^;]*infinite", anim)
    assert set(infinite) <= {"spin", "shimmer", "halo", "turn"}, infinite


@pytest.mark.parametrize("name", ["btn", "iconBtn", "segmented", "toggle", "pfield", "passwordField", "openSheet", "confirmDialog", "toast", "skeleton", "emptyState", "errorState", "surface", "sdot", "badge", "pill", "setLoading", "slideTo"])
def test_ui_component_exports(name):
    assert re.search(r"export (async )?function " + name + r"\b|export const " + name + r"\b", JS["ui.js"]), name


@pytest.mark.parametrize("name", ["cameraViewport", "statusPills", "recordingCard", "tile", "eventRow", "storageGauge", "activityBars", "openViewer", "healthModule", "confirmLogout", "userMenu"])
def test_domain_component_exports(name):
    assert re.search(r"export (async )?function " + name + r"\b", JS["components.js"]), name


def test_destructive_actions_require_confirmation():
    assert "confirmLogout" in JS["pages.js"] and "confirmDialog" in JS["components.js"]
    # kullanici menusu ve ayarlar dogrudan logout() cagirmaz
    assert re.search(r"onclick: \(\) => \{ close\(\); confirmLogout\(\); \}", JS["components.js"])
    assert "onclick: confirmLogout" in JS["pages.js"] and "onclick: logout" not in JS["pages.js"]


def test_dialog_accessibility_and_reduced_modes():
    ui = JS["ui.js"]
    assert "showModal()" in ui and '"cancel"' in ui and "aria-label" in ui  # yerel dialog: odak tuzagi + Esc
    assert "prefers-reduced-transparency" in CSS["tokens.css"] and "prefers-reduced-motion" in CSS["tokens.css"]
    assert 'data-transparency="reduced"' in CSS["tokens.css"] and 'data-motion="reduced"' in CSS["tokens.css"]


def test_every_setting_toggle_has_a_real_effect():
    p = JS["prefs.js"]
    assert "dataset.transparency" in p and "dataset.motion" in p  # CSS'i gercekten degistirir
    assert 'prefs.get("hud")' in JS["components.js"] and "hud-off" in CSS["glass.css"]


def test_login_page_uses_real_backend_endpoints_only():
    js = JS["login.js"]
    assert "/api/auth/login" in js and "/api/auth/session" in js and "X-CSRF-Token" in js
