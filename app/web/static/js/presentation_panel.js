// Phase 3C: Yönetici paneli için Güvenli Sunum Modu & QR Kod denetim bileşeni (Obsidian Glass).
import { api } from "./api.js";
import { icon } from "./icons.js";
import { badge, btn, openSheet, sdot, segmented, setLoading, skeleton, surface, toast, toggle } from "./ui.js";
import { clear, fmtDateTime, h } from "./util.js";

function fmtRem(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m + " dk " + String(r).padStart(2, "0") + " sn";
}

function openQrModal(st, onStop, onRevoke) {
  const qrImg = h("img", {
    class: "pres-qr-img",
    src: "/api/presentation/qr.svg?ts=" + Date.now(),
    alt: "Nöbetçi Sunum Modu QR Kodu",
  });
  const box = h("div", { class: "pres-qr-box" }, qrImg);
  const urlLine = h("div", { class: "surface-solid pad-sm mono pres-url" }, st.share_url || "–");
  const meta = h("div", { class: "cluster" },
    badge("Kalan: " + fmtRem(st.remaining_seconds), "ok"),
    badge("Misafir: " + st.active_guests + " / " + st.max_guests, ""),
    badge(st.access_mode === "https_tunnel" ? "Güvenli HTTPS Tüneli" : "Aynı Yerel Ağ", ""));
  const sheet = openSheet({
    title: h("span", { class: "cluster nowrap" }, icon("smartphone-nfc", 18), h("span", null, "Sunum QR Kodu")),
    className: "narrow",
    content: h("div", { class: "stack" },
      box,
      meta,
      urlLine,
      h("div", { class: "note", "data-tone": "accent" }, icon("shield-check", 17),
        h("span", null, "Bu QR yalnızca salt okunur misafir görünümünü açar. Yönetici paneli, ayarlar ve seçilmeyen kayıtlar erişime kapalıdır.")),
      h("div", { class: "cluster" },
        btn("Kodu Yenile / Misafirleri Çıkar", { variant: "ghost", size: "sm", icon: "refresh-cw", onclick: async () => { sheet.close(); await onRevoke(); } }),
        btn("Sunumu Durdur", { variant: "danger-solid", size: "sm", icon: "x", onclick: async () => { sheet.close(); await onStop(); } }))),
  });
}

export function presentationAdminPanel(sc) {
  const root = h("div", { class: "stack" });

  let status = null;
  let recentEvents = [];
  let loaded = false;
  let remSec = 0;
  let remBadgeEl = null;

  // Form durumu (sunum kapalıyken veya güncellenirken)
  const form = {
    duration_minutes: 30,
    max_guests: 3,
    access_mode: "none",
    public_base_url: "",
    confirmed_access: false,
    allow_live_camera: false,
    use_demo_fallback: true,
    selected_ids: new Set(),
  };

  let hydrated = false;

  const syncFromServer = (st) => {
    status = st;
    remSec = st.remaining_seconds || 0;
    if (!hydrated || st.active) {
      form.duration_minutes = st.duration_minutes || 30;
      form.max_guests = st.max_guests || 3;
      form.access_mode = st.access_mode || "none";
      form.public_base_url = st.public_base_url || "";
      form.confirmed_access = Boolean(st.confirmed_access);
      form.allow_live_camera = Boolean(st.allow_live_camera);
      form.use_demo_fallback = Boolean(st.use_demo_fallback);
      form.selected_ids = new Set(st.selected_event_ids || []);
      hydrated = true;
    }
  };

  const loadAll = async () => {
    try {
      const [st, evRes] = await Promise.all([
        api("/api/presentation/status"),
        api("/api/events?limit=12").catch(() => ({ events: [] })),
      ]);
      syncFromServer(st);
      recentEvents = (evRes && evRes.events) || [];
      loaded = true;
      render();
    } catch (er) {
      loaded = true;
      clear(root);
      root.append(surface("glass", { class: "pad" }, h("div", { class: "note", "data-tone": "danger" }, icon("triangle-alert", 17), h("span", null, er.message || "Sunum durumu alınamadı"))));
    }
  };

  const doStart = async (btnEl) => {
    if (btnEl) setLoading(btnEl, true);
    try {
      const st = await api("/api/presentation/start", {
        method: "POST",
        body: {
          duration_minutes: form.duration_minutes,
          max_guests: form.max_guests,
          selected_event_ids: Array.from(form.selected_ids),
          allow_live_camera: form.allow_live_camera,
          use_demo_fallback: form.use_demo_fallback,
          access_mode: form.access_mode,
          public_base_url: form.public_base_url.trim(),
          confirmed_access: form.confirmed_access,
        },
      });
      syncFromServer(st);
      toast("Sunum Modu başlatıldı", "ok");
      render();
    } catch (er) {
      toast(er.message || "Sunum Modu başlatılamadı", "danger");
    } finally {
      if (btnEl) setLoading(btnEl, false);
    }
  };

  const doUpdate = async (btnEl) => {
    if (btnEl) setLoading(btnEl, true);
    try {
      const st = await api("/api/presentation/update", {
        method: "POST",
        body: {
          selected_event_ids: Array.from(form.selected_ids),
          allow_live_camera: form.allow_live_camera,
          use_demo_fallback: form.use_demo_fallback,
          access_mode: form.access_mode,
          public_base_url: form.public_base_url.trim(),
          confirmed_access: form.confirmed_access,
        },
      });
      syncFromServer(st);
      toast("Sunum ayarları güncellendi", "ok");
      render();
    } catch (er) {
      toast(er.message || "Sunum ayarları güncellenemedi", "danger");
    } finally {
      if (btnEl) setLoading(btnEl, false);
    }
  };

  const doStop = async () => {
    try {
      const st = await api("/api/presentation/stop", { method: "POST", body: {} });
      syncFromServer(st);
      toast("Sunum Modu durduruldu; tüm misafir erişimleri iptal edildi", "ok");
      render();
    } catch (er) {
      toast(er.message || "Sunum durdurulamadı", "danger");
    }
  };

  const doRevoke = async () => {
    try {
      const st = await api("/api/presentation/revoke-guests", { method: "POST", body: {} });
      syncFromServer(st);
      toast("Aktif misafirler çıkarıldı ve giriş kodu yenilendi", "warn");
      render();
    } catch (er) {
      toast(er.message || "Misafir erişimi iptal edilemedi", "danger");
    }
  };

  const render = () => {
    clear(root);
    if (!loaded || !status) {
      root.append(surface("glass", { class: "pad" }, skeleton("rows", 3)));
      return;
    }

    const active = Boolean(status.active);
    const hints = status.network_hints || {};
    const lanIps = hints.local_lan_ips || [];
    remBadgeEl = active ? badge("Kalan: " + fmtRem(remSec), remSec <= 120 ? "warn" : "ok") : badge("Kapalı", "");

    /* ---- 1. Üst Durum ve Ana Eylemler ---- */
    const startBtn = btn(active ? "Ayarları Uygula" : "Sunum Modunu Başlat", {
      variant: "primary",
      icon: active ? "check" : "play",
      onclick: () => (active ? doUpdate(startBtn) : doStart(startBtn)),
    });
    const stopBtn = btn("Sunum Modunu Durdur", {
      variant: "danger-solid",
      icon: "x",
      disabled: !active,
      onclick: doStop,
    });
    const qrBtn = btn("QR Kodu Göster", {
      variant: "ghost",
      icon: "smartphone-nfc",
      disabled: !(active && status.qr_ready),
      onclick: () => openQrModal(status, doStop, doRevoke),
    });
    const previewBtn = active && status.preview_url
      ? btn("Bu Cihazda Önizle", { variant: "ghost", size: "sm", icon: "eye", href: status.preview_url })
      : null;
    const revokeBtn = active
      ? btn("Misafirleri Çıkar", { variant: "ghost", size: "sm", icon: "refresh-cw", onclick: doRevoke })
      : null;

    const topCard = surface("glass", { class: "pad stack" },
      h("div", { class: "sec-head" },
        h("h2", { class: "sec-title" }, icon("smartphone-nfc", 18), " Güvenli Sunum Modu"),
        h("div", { class: "cluster" },
          remBadgeEl,
          badge("Misafir: " + status.active_guests + " / " + status.max_guests, active && status.active_guests ? "ok" : ""))),
      h("p", { class: "muted pir-sub" },
        "Misafirler yalnızca salt okunur sunum ekranını görür; yönetici paneli, ayarlar, alarm ve seçilmeyen kayıtlar kesinlikle kapalı kalır."),
      h("div", { class: "pres-actions" }, startBtn, stopBtn, qrBtn, previewBtn, revokeBtn),
      active && !status.qr_ready && status.qr_block_reason
        ? h("div", { class: "note", "data-tone": "warn" }, icon("lock", 17), h("span", null, status.qr_block_reason))
        : null,
      active && status.qr_ready
        ? h("div", { class: "note", "data-tone": "accent" }, icon("shield-check", 17),
          h("span", null, "Doğrulanmış erişim adresi hazır. QR kodu açıp telefonla okutabilirsiniz; sunum bitince tek tıkla iptal edilir."))
        : null);

    /* ---- 2. Erişim Yöntemi + Süre & Gizlilik Ayarları ---- */
    const durSeg = segmented(
      [{ value: 15, label: "15 dk" }, { value: 30, label: "30 dk" }, { value: 60, label: "60 dk" }],
      { value: [15, 30, 60].includes(form.duration_minutes) ? form.duration_minutes : 30, label: "Sunum süresi", onChange: (v) => { form.duration_minutes = Number(v); } },
    );
    const guestSeg = segmented(
      [{ value: 1, label: "1 kişi" }, { value: 3, label: "3 kişi" }, { value: 5, label: "5 kişi" }],
      { value: [1, 3, 5].includes(form.max_guests) ? form.max_guests : 3, label: "Misafir sınırı", onChange: (v) => { form.max_guests = Number(v); } },
    );
    const modeSeg = segmented(
      [
        { value: "none", label: "Yalnız Önizleme" },
        { value: "local_lan", label: "A. Yerel Ağ" },
        { value: "https_tunnel", label: "B. HTTPS Tüneli" },
      ],
      {
        value: form.access_mode,
        label: "Erişim yöntemi",
        onChange: (v) => {
          form.access_mode = v;
          form.confirmed_access = false;
          if (v === "https_tunnel" && !form.public_base_url && status.default_tunnel_host) {
            form.public_base_url = "https:" + "//" + status.default_tunnel_host;
          } else if (v === "local_lan" && !form.public_base_url && lanIps.length) {
            form.public_base_url = (hints.tls_enabled ? "https:" : "http:") + "//" + lanIps[0] + ":" + (hints.port || 5000);
          }
          render();
        },
      },
    );

    const urlInp = h("input", {
      class: "pres-input mono",
      type: "text",
      value: form.public_base_url,
      placeholder: form.access_mode === "https_tunnel" ? "HTTPS tünel adresi (örn. ornek-tunel.ts.net)" : "Yerel ağ adresi (örn. 192.168.1.25:5000)",
      "aria-label": "Sunum erişim adresi",
    });
    urlInp.addEventListener("input", () => { form.public_base_url = urlInp.value; });

    const accessHelp = form.access_mode === "https_tunnel"
      ? "Öneri: Tailscale Funnel veya Cloudflare Quick Tunnel'ı yalnızca sunum sırasında manuel başlatın, üretilen HTTPS adresini buraya yazın ve sunum bitince tüneli kapatın. Düz HTTP kabul edilmez."
      : form.access_mode === "local_lan"
        ? (status.loopback_only
            ? "Bilgi: Sunucu şu an yalnızca 127.0.0.1 (loopback) dinliyor" + (lanIps.length ? " (tespit edilen LAN IP: " + lanIps.join(", ") + ")" : "") + ". Aynı Wi-Fi'deki telefon erişimi için yerel vekil/LAN yapılandırması gerekir."
            : "Aynı Wi-Fi ağındaki telefonlar yerel ağ adresi üzerinden erişebilir.")
        : "QR kod üretilmeden yalnızca bu bilgisayarda misafir ekranını önizleyebilirsiniz.";

    const configCard = surface("glass", { class: "pad stack" },
      h("div", { class: "sec-head" }, h("h2", { class: "sec-title" }, "Erişim ve Gizlilik Ayarları"), badge(status.loopback_only ? "Loopback Korumalı" : "LAN Modu", "")),
      h("div", { class: "pres-row" }, h("span", { class: "pres-lbl" }, "Oturum süresi"), durSeg.el),
      h("div", { class: "pres-row" }, h("span", { class: "pres-lbl" }, "Eşzamanlı misafir"), guestSeg.el),
      h("div", { class: "hair" }),
      h("div", { class: "stack" },
        h("span", { class: "pres-lbl" }, "Telefon erişim yöntemi (QR kod yalnızca doğrulanmış adreste açılır)"),
        modeSeg.el,
        form.access_mode !== "none" ? urlInp : null,
        form.access_mode !== "none"
          ? h("div", { class: "alarm-rule" },
              h("div", { class: "grow" },
                h("div", { class: "t" }, form.access_mode === "https_tunnel" ? "HTTPS tünelini manuel açtığımı onaylıyorum" : "Yerel ağ adresinin erişilebilir olduğunu onaylıyorum"),
                h("div", { class: "s" }, "Bu onay olmadan çalışmayan / sahte QR kod üretilmez.")),
              toggle({ checked: form.confirmed_access, label: "Erişim adresi onayı", onChange: (v) => { form.confirmed_access = v; } }))
          : null,
        h("p", { class: "muted pir-foot" }, accessHelp)),
      h("div", { class: "hair" }),
      h("div", { class: "alarm-rules" },
        h("div", { class: "alarm-rule" },
          h("div", { class: "grow" },
            h("div", { class: "t" }, "Canlı kamerayı misafire göster"),
            h("div", { class: "s" }, "Kapalıysa veya kamera çevrimdışıysa 'Demo / Örnek Veri' görünümü gösterilir.")),
          toggle({ checked: form.allow_live_camera, label: "Canlı kamera paylaşımı", onChange: (v) => { form.allow_live_camera = v; } })),
        h("div", { class: "alarm-rule" },
          h("div", { class: "grow" },
            h("div", { class: "t" }, "Olay seçilmezse Demo / Örnek Veri kartları göster"),
            h("div", { class: "s" }, "Açıkça 'Demo / Örnek Veri' rozeti taşır; gerçek arşivi gizli tutar.")),
          toggle({ checked: form.use_demo_fallback, label: "Demo örnek olaylar", onChange: (v) => { form.use_demo_fallback = v; } }))));

    /* ---- 3. Sunum İçin Olay Seçimi ---- */
    const evList = h("div", { class: "pres-ev-list" });
    if (!recentEvents.length) {
      evList.append(h("p", { class: "muted pir-empty" }, "Seçilebilecek kayıtlı olay yok. Sunum sırasında kontrollü Demo / Örnek Veri kartları kullanılabilir."));
    } else {
      recentEvents.forEach((ev) => {
        const picked = form.selected_ids.has(ev.id);
        const cb = h("input", { type: "checkbox", "aria-label": "Olay #" + ev.id + " seç" });
        cb.checked = picked;
        cb.addEventListener("change", () => {
          if (cb.checked) form.selected_ids.add(ev.id);
          else form.selected_ids.delete(ev.id);
          render();
        });
        const label = ev.is_manual_3mp ? "Manuel 3 MP #" + ev.id : "Olay #" + ev.id + " · " + ev.person_count + " kişi";
        evList.append(h("label", { class: "pres-ev-pick" + (picked ? " is-picked" : "") },
          cb,
          h("div", { class: "grow" },
            h("div", { class: "pres-ev-pt" }, label),
            h("div", { class: "pres-ev-ps" }, fmtDateTime(ev.start_time))),
          badge(ev.is_manual_3mp ? "3 MP" : (ev.has_video ? "Video" : "Foto"), ev.is_manual_3mp ? "ok" : "")));
      });
    }

    const pickCard = surface("glass", { class: "pad stack" },
      h("div", { class: "sec-head" },
        h("h2", { class: "sec-title" }, "Sunumda Gösterilecek Olaylar"),
        badge(form.selected_ids.size + " seçili", form.selected_ids.size ? "ok" : "")),
      h("p", { class: "muted pir-sub" },
        "Mevcut kayıtlar asla otomatik olarak paylaşılmaz. Yalnızca aşağıdan seçtiğiniz olaylar misafire salt okunur açılır."),
      evList);

    root.append(topCard, h("div", { class: "cols-2" }, configCard, pickCard));
  };

  render();
  loadAll();
  sc.interval(loadAll, 15000);
  sc.interval(() => {
    if (status && status.active && remSec > 0) {
      remSec -= 1;
      if (remBadgeEl) remBadgeEl.textContent = "Kalan: " + fmtRem(remSec);
      if (remSec === 0) loadAll();
    }
  }, 1000);

  return root;
}
