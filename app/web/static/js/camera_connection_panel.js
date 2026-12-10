// Phase 3D: Ayarlar > Kamera ve Bağlantı paneli (Obsidian Glass, Masaüstü + iPhone uyumlu).
// Gizli bilgiler (Wi-Fi parolası, VG_TOKEN, kurulum kodları) arayüzde asla saklanmaz veya gösterilmez.
import { api } from "./api.js";
import { icon } from "./icons.js";
import { store } from "./store.js";
import { badge, btn, setLoading, skeleton, surface, toast } from "./ui.js";
import { clear, fmtDateTime, h } from "./util.js";

function methodLabel(m) {
  return {
    last_ip: "Son bilinen IP",
    mdns: "mDNS (.local)",
    subnet_scan: "Yerel alt ağ taraması",
    manual: "Manuel IP",
    saved: "Kayıtlı IP",
    config: "Başlangıç yapılandırması",
  }[m] || "–";
}

function wifiStateLabel(st) {
  return {
    BOOT: "Başlatılıyor",
    CONNECTING: "Bağlanıyor",
    CONNECTED: "Bağlı",
    RECONNECTING: "Yeniden bağlanıyor",
    SETUP_REQUIRED: "Kurulum gerekli",
    SETUP_AP: "Kurulum AP aktif",
    APPLYING_CREDENTIALS: "Yeni ağ deneniyor",
    CONNECTION_FAILED: "Yeni ağ başarısız",
    ROLLBACK: "Önceki ağa dönülüyor",
  }[st] || "Bilinmiyor";
}

function connBadge(d) {
  if (!d) return badge("Yükleniyor", "");
  if (d.connected) return badge("Bağlı", "ok");
  if (d.pipeline_state === "connecting") return badge("Bağlanıyor", "warn");
  return badge("Bağlı değil", "danger");
}

export function cameraConnectionPanel(sc) {
  const root = h("div", { class: "stack" });
  let data = null;
  let loaded = false;
  let ipDraft = "";
  let guideOpen = false;
  let limitsOpen = false;

  const refresh = async () => {
    try {
      data = await api("/api/camera/connection");
      if (!ipDraft && data && data.active_ip) ipDraft = data.active_ip;
      loaded = true;
      render();
    } catch (er) {
      loaded = true;
      clear(root);
      root.append(
        surface("glass", { class: "pad" },
          h("div", { class: "note", "data-tone": "danger" },
            icon("triangle-alert", 17),
            h("span", null, er.message || "Kamera bağlantı durumu alınamadı")))
      );
    }
  };

  const runDiscover = async (buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      const res = await api("/api/camera/discover", { method: "POST", timeout: 25000 });
      data = res;
      const disc = res.discovery || {};
      if (disc.found) {
        if (res.active_ip) ipDraft = res.active_ip;
        toast("Kamera bulundu ve doğrulandı: " + (res.active_ip || ""), "ok");
        store.refresh && store.refresh();
      } else {
        toast(disc.error || "Yerel ağda doğrulanmış kamera bulunamadı", "danger");
      }
      render();
    } catch (er) {
      toast(er.message || "Kamera araması başarısız", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const runManualIp = async (buttonEl, msgEl) => {
    const clean = ipDraft.trim();
    if (!clean) {
      if (msgEl) { msgEl.dataset.tone = "danger"; msgEl.textContent = "Yerel bir IP adresi girin (ör. 192.168.1.50)."; }
      return;
    }
    if (msgEl) msgEl.textContent = "";
    if (buttonEl) setLoading(buttonEl, true);
    try {
      const res = await api("/api/camera/manual-ip", { method: "POST", body: { ip: clean }, timeout: 12000 });
      data = res;
      if (res.active_ip) ipDraft = res.active_ip;
      toast("Kamera IP adresi doğrulandı ve bağlanıyor: " + clean, "ok");
      store.refresh && store.refresh();
      render();
    } catch (er) {
      const txt = er.message || "Kamera doğrulanamadı";
      if (msgEl) { msgEl.dataset.tone = "danger"; msgEl.textContent = txt; }
      toast(txt, "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const switchSource = async (target, buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      const res = await api("/api/camera/source", { method: "POST", body: { source: target }, timeout: 12000 });
      data = res;
      toast(target === "webcam" ? "Kamera kaynağı: Local Webcam (Bilgisayar Kamerası)" : "Kamera kaynağı: ESP32-CAM", "ok");
      store.refresh && store.refresh();
      render();
      sc.timeout(refresh, 1500);
    } catch (er) {
      toast(er.message || "Kamera kaynağı değiştirilemedi", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const render = () => {
    clear(root);
    if (!loaded) {
      root.append(surface("glass", { class: "pad" }, skeleton("rows", 4)));
      return;
    }
    const d = data || {};
    const isEsp32 = d.source_type === "esp32";
    const lastDisc = d.last_discovery || null;

    const head = h("div", { class: "sec-head" },
      h("h2", { class: "sec-title cluster nowrap" }, icon(isEsp32 ? "wifi" : "laptop", 18), h("span", null, "Kamera ve Bağlantı")),
      connBadge(d));

    // Kamera kaynagi secici (ESP32-CAM <-> Local Webcam)
    const espBtn = btn("ESP32-CAM", {
      variant: isEsp32 ? "primary" : "ghost",
      size: "sm",
      icon: "camera",
      onclick: () => !isEsp32 && switchSource("esp32", espBtn),
    });
    const webBtn = btn("Local Webcam", {
      variant: !isEsp32 ? "primary" : "ghost",
      size: "sm",
      icon: "laptop",
      onclick: () => isEsp32 && switchSource("webcam", webBtn),
    });
    const sourceBox = h("div", { class: "surface-solid pad-sm stack" },
      h("div", { class: "cam-guide-title cluster nowrap" },
        icon("sliders-horizontal", 16),
        h("span", null, "Aktif Kamera Kaynağı")),
      h("div", { class: "pres-actions" }, espBtn, webBtn),
      h("p", { class: "muted cam-guide-note" },
        isEsp32
          ? "Canlı görüntü, YOLO11n, fotoğraf/video kayıtları ve Telegram medyası ESP32-CAM üzerinden alınır."
          : "Canlı görüntü, YOLO11n, 10 sn PIR ön kaydı ve Telegram medyası bilgisayar kamerasından (Local Webcam) alınır; PIR/Buzzer ESP32-CAM üzerinden çalışmaya devam eder."));

    const resText = d.active_resolution
      ? d.active_resolution + (d.active_backend ? " · " + d.active_backend : "")
      : (isEsp32 ? "Bağlantı bekleniyor" : "Açılmadı (hedef: " + ((d.webcam && d.webcam.requested_resolution) || "1280x720") + ")");
    const fpsText = (d.preview_fps || 0) + " FPS önizleme · " + (d.yolo_fps || 0) + " FPS YOLO";

    const kvRows = isEsp32 ? [
      ["Aktif kaynak", "ESP32-CAM (OV5640)", false],
      ["Çözünürlük / FPS", resText + " · " + fpsText, true],
      ["Aktif kamera IP", d.active_ip ? d.active_ip + ":" + (d.stream_port || 81) : "Belirlenmedi", true],
      ["Bağlı Wi-Fi ağı (SSID)", d.connected_ssid || "Kamera çevrimdışı / raporlanmadı", false],
      ["Cihaz kimliği", d.device_id ? d.device_id + (d.mdns_host ? " · " + d.mdns_host : "") : "Henüz doğrulanmadı", true],
      ["Wi-Fi durumu", d.wifi_state ? wifiStateLabel(d.wifi_state) : (d.connected ? "Bağlı" : "Çevrimdışı"), false],
      ["Keşif yöntemi", methodLabel(d.discovery_method), false],
      ["Son bağlantı", d.last_connected_at ? fmtDateTime(d.last_connected_at) : "Henüz yok", false],
    ] : [
      ["Aktif kaynak", "Local Webcam (İndeks " + ((d.webcam && d.webcam.index) || 0) + ")", false],
      ["Gerçek çözünürlük / sürücü", resText, true],
      ["Canlı / YOLO hızı", fpsText, true],
      ["ESP32-CAM PIR / Buzzer", d.active_ip ? d.active_ip + " (Port 82 telemetri)" : "ESP32-CAM bağlı değil", true],
    ];
    const dl = h("dl", { class: "kv" }, kvRows.flatMap(([k, v, mono]) => [
      h("dt", null, k),
      h("dd", { class: mono ? "mono" : "" }, v),
    ]));

    // Keşif ve manuel IP aksiyonları
    const discoverBtn = btn("Otomatik Kamera Ara", {
      variant: "primary",
      size: "sm",
      icon: "radio",
      disabled: !isEsp32,
      onclick: () => runDiscover(discoverBtn),
    });
    const refreshBtn = btn("Durumu Yenile", {
      variant: "ghost",
      size: "sm",
      icon: "refresh-cw",
      onclick: refresh,
    });

    const ipInput = h("input", {
      class: "pres-input mono",
      type: "text",
      placeholder: "Manuel Kamera IP (ör. 192.168.1.50 veya visionguard-3000.local)",
      value: ipDraft,
      disabled: !isEsp32,
      "aria-label": "Manuel Kamera IP",
      oninput: (e) => { ipDraft = e.target.value; },
    });
    const manualMsg = h("p", { class: "form-msg", role: "alert", "aria-live": "polite" });
    const manualBtn = btn("Manuel IP Doğrula ve Bağlan", {
      variant: "ghost",
      size: "sm",
      icon: "shield-check",
      disabled: !isEsp32,
      onclick: () => runManualIp(manualBtn, manualMsg),
    });
    const manualForm = h("form", {
      class: "cam-ip-form",
      onsubmit: (e) => { e.preventDefault(); runManualIp(manualBtn, manualMsg); },
    }, ipInput, manualBtn);

    // Hata ve kesif geri bildirimi
    const feedback = [];
    if (d.last_error || d.pipeline_error) {
      feedback.push(
        h("div", { class: "note", "data-tone": "danger" },
          icon("triangle-alert", 17),
          h("span", null, d.last_error || d.pipeline_error))
      );
    }
    if (lastDisc) {
      const tone = lastDisc.found ? "ok" : (lastDisc.warnings && lastDisc.warnings.length ? "warn" : "neutral");
      const summary = lastDisc.found
        ? "Son arama: " + (lastDisc.host || "") + " (" + methodLabel(lastDisc.method) + ", " + lastDisc.duration_ms + " ms)"
        : "Son arama: bulunamadı (" + (lastDisc.checked_hosts || 0) + " adres denendi, " + (lastDisc.duration_ms || 0) + " ms)";
      feedback.push(
        h("div", { class: "note", "data-tone": tone },
          icon(lastDisc.found ? "check" : "info", 17),
          h("span", null, summary))
      );
      if (lastDisc.warnings && lastDisc.warnings.length) {
        lastDisc.warnings.forEach((w) => {
          feedback.push(
            h("div", { class: "note", "data-tone": "warn" },
              icon("triangle-alert", 17),
              h("span", null, w))
          );
        });
      }
    }

    // Kurulum rehberi (dürüst yerel AP akışı)
    const apName = d.setup_ap_ssid || "VisionGuard-Setup-XXXX";
    const guideToggle = btn(guideOpen ? "Wi-Fi Değiştirme Rehberini Gizle" : "Kameranın Wi-Fi Ağını Nasıl Değiştiririm?", {
      variant: "ghost",
      size: "sm",
      icon: "smartphone",
      onclick: () => { guideOpen = !guideOpen; render(); },
    });
    const limitsToggle = btn(limitsOpen ? "Ortak Wi-Fi Sınırlarını Gizle" : "Ortak Wi-Fi / Kafe Ağı Sınırları", {
      variant: "ghost",
      size: "sm",
      icon: "info",
      onclick: () => { limitsOpen = !limitsOpen; render(); },
    });

    const guideBox = guideOpen
      ? h("div", { class: "cam-guide surface-solid pad-sm stack" },
        h("div", { class: "cam-guide-title cluster nowrap" }, icon("key-round", 16), h("span", null, "ESP32-CAM Geçici Kurulum Portalı (Yerel ve Çevrimdışı)")),
        h("p", { class: "muted cam-guide-note" },
          "ESP32-CAM mevcut Wi-Fi ağına bağlanamadığında (veya yetkili kurulum moduna alındığında) 5 dakika süreli WPA2 korumalı geçici bir kurulum ağı açar. Bu işlem kamera ile telefon arasında doğrudan yapılır; internet gerektirmez."),
        h("ol", { class: "cam-steps" },
          h("li", null, "Telefonunuzun Wi-Fi ayarlarından geçici ", h("span", { class: "mono" }, apName), " ağına bağlanın."),
          h("li", null, "Bu cihazın benzersiz WPA2 AP parolasını ve 8 karakterli Sahip Kurulum Kodunu yalnızca bilgisayarınızdan yerel komutla (", h("span", { class: "mono" }, "manage.py wifi-setup-codes --mac <MAC>"), ") alın; parolalar web üzerinden yayınlanmaz."),
          h("li", null, "Telefon tarayıcısında ", h("span", { class: "mono" }, "192.168.4.1"), " adresini açın, 2.4 GHz Wi-Fi ağını seçin ve Sahip Kurulum Kodu ile kaydedin."),
          h("li", null, "Kamera yeni ağa bağlandığında kurulum AP otomatik kapanır; hata olursa önceki çalışan ağa geri döner."),
          h("li", null, "Bilgisayarınız da aynı ağa geçince yukarıdaki 'Otomatik Kamera Ara' düğmesine basın.")))
      : null;

    const limitsBox = limitsOpen
      ? h("div", { class: "cam-guide surface-solid pad-sm stack" },
        h("div", { class: "cam-guide-title cluster nowrap" }, icon("triangle-alert", 16), h("span", null, "Ortak Wi-Fi ve Ağ Sınırları")),
        h("ul", { class: "cam-bullets" },
          ...(d.public_wifi_notes || []).map((line) => h("li", null, line))))
      : null;

    const mainCard = surface("glass", { class: "pad stack" },
      head,
      sourceBox,
      dl,
      h("div", { class: "hair" }),
      h("div", { class: "pres-actions" }, discoverBtn, refreshBtn),
      manualForm,
      manualMsg,
      ...feedback,
      h("div", { class: "hair" }),
      h("div", { class: "pres-actions" }, guideToggle, limitsToggle),
      guideBox,
      limitsBox);

    root.append(mainCard);
  };

  render();
  refresh();
  sc.add(store.on("status", () => {
    if (data && store.status && store.status.camera) {
      const nextConn = Boolean(store.status.camera.connected);
      const nextState = store.status.camera.state;
      const nextRes = store.status.camera.width ? store.status.camera.width + "x" + store.status.camera.height : null;
      if (data.connected !== nextConn || data.pipeline_state !== nextState || data.active_resolution !== nextRes) {
        data = Object.assign({}, data, {
          connected: nextConn,
          pipeline_state: nextState,
          pipeline_error: store.status.camera.error,
          active_resolution: nextRes,
          active_backend: store.status.camera.backend || data.active_backend,
          preview_fps: store.status.preview_fps ?? data.preview_fps,
          yolo_fps: store.status.yolo_fps ?? data.yolo_fps,
        });
        render();
      }
    }
  }));
  return root;
}
