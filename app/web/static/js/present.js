// Phase 3C: Misafir Sunum Modu salt-okunur arayüzü (sıfır yönetici yetkisi, saf DOM oluşturma).
import { icon } from "./icons.js";
import "./prefs.js";
import { badge, btn, openSheet, sdot, surface, themeToggle } from "./ui.js";
import { clear, fmtDateTime, fmtDur, h, pct, scope } from "./util.js";

const root = document.getElementById("present-root");
const isDeniedBoot = document.body.dataset.denied === "1";

function fmtCountdown(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m + " dk " + String(r).padStart(2, "0") + " sn";
}

function renderDenied(title, msg) {
  clear(root);
  root.append(
    h("main", { class: "present-denied-wrap" },
      surface("glass", { class: "pad present-denied-card" },
        h("div", { class: "present-brand-center" },
          h("span", { class: "brand" }, h("img", { class: "brand-mark", src: "/static/pwa/icon-192.png", alt: "" }), h("span", null, "Nöbet", h("b", null, "çi")))),
        h("h1", { class: "present-denied-title" }, title || "Sunum Oturumu Sona Erdi"),
        h("p", { class: "muted present-denied-msg" }, msg || "Erişim süresi doldu veya yönetici sunumu kapattı."),
        h("p", { class: "present-denied-note" }, "Bu ekran yalnızca salt okunur sunum içindir. Yönetici ayarlarına ve arşiv kayıtlarına erişim içermez.")))
  );
}

function openGuestEventModal(ev) {
  const player = h("div", { class: "player" });
  if (ev.has_video && ev.video_url) {
    const v = h("video", { controls: true, playsinline: true, preload: "metadata", poster: ev.photo_url || null, "aria-label": ev.title });
    v.src = ev.video_url;
    player.append(v);
  } else if (ev.photo_url) {
    player.append(h("img", { src: ev.photo_url, alt: ev.title }));
  }
  const rows = [
    ["Tür", ev.is_demo ? "Demo / Örnek Veri" : (ev.is_manual_3mp ? "Manuel 3 MP Fotoğraf" : "YOLO İnsan Algılama")],
    ["Çözünürlük", ev.resolution || "640×480"],
  ];
  if (ev.detected_at) rows.push(["Zaman", fmtDateTime(ev.detected_at)]);
  if (ev.duration_seconds != null) rows.push(["Kayıt süresi", fmtDur(ev.duration_seconds)]);
  if (ev.person_count) rows.push(["Algılanan kişi", String(ev.person_count)]);
  if (ev.confidence) rows.push(["Güven skoru", pct(ev.confidence)]);
  const info = h("div", { class: "surface-solid pad-sm" },
    h("dl", { class: "kv" }, rows.flatMap(([k, v]) => [h("dt", null, k), h("dd", null, String(v))])),
    ev.is_demo ? h("div", { class: "note", "data-tone": "warn" }, icon("info", 17), h("span", null, "Demo / Örnek Veri: Gerçek güvenlik kaydı değildir.")) : null);
  const sheet = openSheet({
    title: h("span", { class: "cluster nowrap" }, h("span", null, ev.title), badge(ev.badge, ev.is_demo ? "warn" : "ok")),
    content: h("div", { class: "stack" }, player, info),
    className: "viewer",
    onClose: () => {
      const v = sheet.el.querySelector("video");
      if (v) { v.pause(); v.removeAttribute("src"); v.load(); }
    },
  });
}

async function boot() {
  if (isDeniedBoot) return;
  const sc = scope();
  let lastData = null;
  let remSec = 0;
  let timerBadge = null;

  const refresh = async () => {
    try {
      const res = await fetch("/api/present/summary", { credentials: "same-origin", cache: "no-store" });
      if (res.status === 401 || res.status === 403 || res.status === 410) {
        renderDenied("Sunum Oturumu Sona Erdi", "Sunum Modu yönetici tarafından durduruldu veya oturum süresi doldu.");
        sc.dispose();
        return;
      }
      const json = await res.json();
      if (!res.ok || !json || !json.ok) throw new Error((json && json.error && json.error.message) || "Veri alınamadı");
      lastData = json.data;
      remSec = lastData.session.remaining_seconds || 0;
      renderAll(lastData);
    } catch (e) {
      if (!lastData) renderDenied("Bağlantı Kurulamadı", e.message || "Sunucuya ulaşılamadı.");
    }
  };

  function renderAll(d) {
    clear(root);
    const cam = d.camera;
    const det = d.detection;
    const evs = d.events;
    const arch = d.architecture;

    timerBadge = badge("Kalan: " + fmtCountdown(remSec), remSec <= 120 ? "warn" : "");
    const header = surface("elev", { class: "present-header" },
      h("div", { class: "cluster" },
        h("span", { class: "brand" }, h("img", { class: "brand-mark", src: "/static/pwa/icon-192.png", alt: "" }), h("span", null, "Nöbet", h("b", null, "çi"))),
        badge("Sunum Modu · Salt Okunur", "ok")),
      h("div", { class: "present-header-meta" },
        cam.is_demo ? badge("Demo / Örnek Veri", "warn") : badge("Canlı Kamera", "ok"),
        timerBadge,
        themeToggle(sc, { tip: false }),
        btn("Çıkış", { variant: "ghost", size: "sm", icon: "log-out", href: "/present/exit" })));

    /* Kamera sahnesi */
    const streamImg = h("img", {
      src: cam.stream_url + (cam.is_demo ? "?demo=1" : "?live=1"),
      alt: cam.is_demo ? "Demo / Örnek Veri kamera önizlemesi" : "Nöbetçi canlı kamera görüntüsü",
    });
    const stageCard = surface("glass", null,
      h("div", { class: "present-stage" },
        streamImg,
        !cam.is_demo
          ? h("div", { class: "present-stage-bar" },
              badge(cam.state_label, "ok"),
              badge("YOLO11n Aktif", "ok"))
          : null),
      h("div", { class: "present-stage-foot" },
        h("span", { class: "cluster" }, sdot(cam.live_shared ? "ok" : "warn"), badge(cam.state_label, cam.live_shared ? "ok" : "warn"), h("span", null, cam.detail)),
        h("span", { class: "muted" }, cam.resolution)));

    /* Özet KPI kartları */
    const kpis = surface("glass", { class: "pad stack" },
      h("div", { class: "sec-head" }, h("h2", { class: "sec-title" }, "Anlık Durum"), badge(det.model, "")),
      h("div", { class: "present-kpis" },
        h("div", { class: "present-kpi" },
          h("span", { class: "present-kpi-l" }, "Kamera Bağlantısı"),
          h("span", { class: "present-kpi-v" }, cam.live_shared ? "Canlı" : (cam.connected ? "Gizli" : "Çevrimdışı")),
          h("span", { class: "present-kpi-s" }, cam.is_demo ? "Demo / Örnek Veri aktif" : "Gerçek zamanlı akış")),
        h("div", { class: "present-kpi" },
          h("span", { class: "present-kpi-l" }, "YOLO Algılama"),
          h("span", { class: "present-kpi-v num" }, det.person_count + " kişi"),
          h("span", { class: "present-kpi-s" }, (det.is_demo ? "Demo · " : "") + "güven " + pct(det.max_confidence))),
        h("div", { class: "present-kpi" },
          h("span", { class: "present-kpi-l" }, "Sunulan Kayıt"),
          h("span", { class: "present-kpi-v num" }, String(evs.shown_count)),
          h("span", { class: "present-kpi-s" }, evs.using_demo_events ? "Demo / Örnek Veri" : "Seçilmiş gerçek olay")),
        h("div", { class: "present-kpi" },
          h("span", { class: "present-kpi-l" }, "Erişim Kapsamı"),
          h("span", { class: "present-kpi-v" }, "Salt Okunur"),
          h("span", { class: "present-kpi-s" }, d.session.active_guests + " / " + d.session.max_guests + " misafir"))),
      h("div", { class: "note", "data-tone": cam.is_demo ? "warn" : "accent" },
        icon(cam.is_demo ? "info" : "shield-check", 17),
        h("span", null, det.note)));

    const hero = h("section", { class: "present-hero" }, stageCard, kpis);

    /* Seçilmiş olaylar / demo olay kartları */
    const evGrid = h("div", { class: "present-events-grid" });
    evs.items.forEach((ev) => {
      evGrid.append(
        h("button", { class: "present-ev-card", type: "button", onclick: () => openGuestEventModal(ev) },
          h("div", { class: "present-ev-thumb" },
            ev.photo_url ? h("img", { src: ev.photo_url, alt: ev.title, loading: "lazy" }) : null),
          h("div", { class: "present-ev-body" },
            h("div", { class: "spread" }, badge(ev.badge, ev.is_demo ? "warn" : (ev.is_manual_3mp ? "ok" : "")), ev.has_video ? icon("play", 15) : icon("image", 15)),
            h("div", { class: "present-ev-title" }, ev.title),
            h("div", { class: "present-ev-meta" },
              h("span", null, ev.resolution || "640×480"),
              ev.person_count ? h("span", null, ev.person_count + " kişi · " + pct(ev.confidence)) : null,
              ev.duration_seconds != null ? h("span", null, fmtDur(ev.duration_seconds)) : null),
            ev.summary ? h("div", { class: "muted pir-foot" }, ev.summary) : null))
      );
    });
    const evSection = surface("glass", { class: "pad stack" },
      h("div", { class: "sec-head" },
        h("h2", { class: "sec-title" }, evs.using_demo_events ? "Örnek Olay Fotoğrafları ve Kayıtları (Demo)" : "Seçilmiş Olay Fotoğrafları ve Kayıtları"),
        badge(evs.using_demo_events ? "Demo / Örnek Veri" : evs.shown_count + " seçili kayıt", evs.using_demo_events ? "warn" : "ok")),
      h("p", { class: "muted pir-sub" }, evs.privacy_note),
      evs.items.length ? evGrid : h("p", { class: "muted" }, "Yönetici şu an sunum için olay seçmedi."));

    /* Yapay zekâ ve sistem mimarisi özeti */
    const archSection = h("section", { class: "present-arch-grid" },
      surface("glass", { class: "pad" },
        h("div", { class: "sec-head" }, h("h2", { class: "sec-title" }, icon("cpu", 17), " Yapay Zekâ ve Mimari Özeti")),
        h("p", { class: "muted pir-sub" }, arch.ai_summary),
        h("div", { class: "present-steps" },
          arch.pipeline_steps.map((st) => h("div", { class: "present-step" }, h("b", null, st.step), h("span", null, st.detail))))),
      surface("glass", { class: "pad" },
        h("div", { class: "sec-head" }, h("h2", { class: "sec-title" }, icon("shield-check", 17), " Modül Doğrulama Durumu")),
        h("p", { class: "muted pir-sub" }, "Yalnızca gerçek donanımda doğrulanmış özellikler aktif olarak gösterilir; PIR ve buzzer henüz fiziksel test aşamasındadır."),
        h("div", { class: "present-mod-list" },
          arch.modules.map((m) => h("div", { class: "present-mod-row" },
            h("span", null, m.name),
            badge(m.label, m.status === "verified" ? "ok" : "warn"))))));

    root.append(header, hero, evSection, archSection,
      h("footer", { class: "present-foot" }, "Nöbetçi Güvenli Sunum Modu · Salt Okunur Misafir Oturumu · Ayar, silme ve alarm yetkisi yoktur."));
  }

  await refresh();
  sc.interval(refresh, 10000);
  sc.interval(() => {
    if (remSec > 0) {
      remSec -= 1;
      if (timerBadge) timerBadge.textContent = "Kalan: " + fmtCountdown(remSec);
    }
  }, 1000);
}

boot();
