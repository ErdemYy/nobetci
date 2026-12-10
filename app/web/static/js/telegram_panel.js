// Phase 3E: Yönetici Ayarları > Nöbetçi Telegram Bot ve Bildirim Paneli (Obsidian Glass).
// Bot token'ı asla ekranda açık gösterilmez, SQLite'a yazılmaz ve Git'e eklenmez.
import { api } from "./api.js";
import { icon } from "./icons.js";
import { badge, btn, setLoading, skeleton, surface, toast, toggle } from "./ui.js";
import { clear, fmtDateTime, h } from "./util.js";

function connBadge(d) {
  if (!d) return badge("Yükleniyor", "");
  if (!d.bot_enabled) return badge("Devre dışı", "");
  if (!d.token_configured) return badge("Token bekleniyor", "warn");
  if (!d.configured) return badge("Eşleştirme bekliyor", "warn");
  if (d.connected) return badge("Bağlı", "ok");
  if (d.connection_state === "connecting") return badge("Bağlanıyor", "warn");
  return badge("Bağlantı hatası", "danger");
}

function toggleRow({ title, sub, checked, disabled, onChange }) {
  return h("div", { class: "alarm-rule tg-rule" },
    h("div", { class: "tg-rule-txt" },
      h("div", { class: "t" }, title),
      sub ? h("div", { class: "s" }, sub) : null),
    toggle({ checked: Boolean(checked), disabled: Boolean(disabled), label: title, onChange }));
}

export function telegramAdminPanel(sc) {
  const root = h("div", { class: "stack" });
  let data = null;
  let loaded = false;
  let busy = false;
  let cooldownDraft = "30";
  let tokenDraft = "";

  const refresh = async () => {
    try {
      data = await api("/api/telegram/status");
      cooldownDraft = String(Math.round(data.cooldown_seconds || 30));
      loaded = true;
      render();
    } catch (er) {
      loaded = true;
      clear(root);
      root.append(
        surface("glass", { class: "pad" },
          h("div", { class: "note", "data-tone": "danger" },
            icon("triangle-alert", 17),
            h("span", null, er.message || "Telegram durumu alınamadı")))
      );
    }
  };

  const patchConfig = async (patch, okMsg) => {
    if (busy) return;
    busy = true;
    try {
      data = await api("/api/telegram/config", { method: "POST", body: patch });
      cooldownDraft = String(Math.round(data.cooldown_seconds || 30));
      if (okMsg) toast(okMsg, "ok");
      render();
    } catch (er) {
      toast(er.message || "Telegram ayarı güncellenemedi", "danger");
      await refresh();
    } finally {
      busy = false;
    }
  };

  const saveToken = async (buttonEl) => {
    const clean = tokenDraft.trim();
    if (!clean) {
      toast("Lütfen BotFather HTTP API token'ını girin", "danger");
      return;
    }
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/token", { method: "POST", body: { token: clean }, timeout: 30000 });
      tokenDraft = "";
      toast("Bot token doğrulandı, kaydedildi ve Nöbetçi profili eşitlendi", "ok");
      render();
    } catch (er) {
      toast(er.message || "Bot token doğrulanamadı", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const clearToken = async (buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/token", { method: "POST", body: { clear: true } });
      tokenDraft = "";
      toast("Yerel bot token temizlendi ve bot devre dışı bırakıldı", "ok");
      render();
    } catch (er) {
      toast(er.message || "Token temizlenemedi", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const syncProfile = async (buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/profile/sync", { method: "POST", body: { include_photo: true }, timeout: 30000 });
      const res = data.profile_sync_result || data.last_profile_sync || {};
      const errCount = (res.errors || []).length;
      toast(errCount ? "Profil kısmen eşitlendi; ayrıntı panelde gösteriliyor" : "Bot adı, açıklamaları, komut menüsü ve fotoğrafı eşitlendi", errCount ? "warn" : "ok");
      render();
    } catch (er) {
      toast(er.message || "Bot profili eşitlenemedi", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const startPairing = async (buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/pairing/start", { method: "POST", body: {} });
      toast("5 dakikalık eşleştirme kodu oluşturuldu", "ok");
      render();
    } catch (er) {
      toast(er.message || "Eşleştirme başlatılamadı", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const approvePairing = async (pending, buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/pairing/approve", {
        method: "POST",
        body: { user_id: pending.user_id, chat_id: pending.chat_id },
      });
      toast("Sahip Telegram hesabı başarıyla eşleştirildi", "ok");
      render();
    } catch (er) {
      toast(er.message || "Eşleştirme onaylanamadı", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const rejectPairing = async (buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/pairing/reject", { method: "POST", body: {} });
      toast("Eşleştirme isteği iptal edildi", "ok");
      render();
    } catch (er) {
      toast(er.message || "Eşleştirme iptal edilemedi", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const revokePairing = async (buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/pairing/revoke", { method: "POST", body: {} });
      toast("Eşleştirilmiş sahip hesapları kaldırıldı", "ok");
      render();
    } catch (er) {
      toast(er.message || "Eşleştirme kaldırılamadı", "danger");
    } finally {
      if (buttonEl) setLoading(buttonEl, false);
    }
  };

  const sendTest = async (kind, buttonEl) => {
    if (buttonEl) setLoading(buttonEl, true);
    try {
      data = await api("/api/telegram/test", { method: "POST", body: { kind }, timeout: 20000 });
      toast(kind === "synthetic_pir" ? "Sentetik PIR test bildirimi gönderildi" : "Test bildirimi gönderildi", "ok");
      render();
    } catch (er) {
      toast(er.message || "Test bildirimi gönderilemedi", "danger");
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
    const pairing = d.pairing || {};
    const pending = pairing.pending || null;

    const head = h("div", { class: "sec-head" },
      h("h2", { class: "sec-title cluster nowrap" }, icon("smartphone", 18), h("span", null, "Telegram Bot ve Bildirimler")),
      connBadge(d));

    const botIdentity = d.bot_username
      ? (d.bot_name || "Nöbetçi") + " (@" + d.bot_username + ")"
      : (d.token_configured ? (d.bot_name || "Nöbetçi") + " (doğrulanıyor)" : "Token tanımlı değil");

    const ownerSummary = d.authorized_user_count > 0
      ? d.authorized_user_count + " yetkili sayısal ID · grup sohbetleri kapalı"
      : "Henüz sahip hesabı eşleştirilmedi";

    const kvRows = [
      ["Bağlantı modu", "Outbound Long Polling (public port yok)", false],
      ["Bot adı ve kullanıcı adı", botIdentity, true],
      ["Sahip hesabı eşleştirme", ownerSummary, false],
      ["Son bildirim", d.last_notification_at ? fmtDateTime(d.last_notification_at) + (d.last_notification_summary ? " (" + d.last_notification_summary + ")" : "") : "Henüz yok", false],
      ["Gönderilen / Hatalı / Reddedilen", (d.sent_count || 0) + " / " + (d.failed_count || 0) + " / " + (d.rejected_unauthorized_count || 0), true],
    ];
    const dl = h("dl", { class: "kv" }, kvRows.flatMap(([k, v, mono]) => [
      h("dt", null, k),
      h("dd", { class: mono ? "mono" : "" }, v),
    ]));

    // 1. Guvenli yerel BotFather Token giris alani (asla acik gosterilmez)
    const tokInput = h("input", {
      class: "pres-input mono",
      type: "password",
      autocomplete: "off",
      spellcheck: "false",
      placeholder: d.token_configured ? "Kayıtlı token var — değiştirmek için yenisini girin" : "BotFather HTTP API Token'ını yapıştırın",
      value: tokenDraft,
      "aria-label": "BotFather HTTP API Token",
      oninput: (e) => { tokenDraft = e.target.value; },
    });
    const tokSaveBtn = btn("Doğrula ve Kaydet", {
      variant: "primary",
      size: "sm",
      icon: "key-round",
      onclick: () => saveToken(tokSaveBtn),
    });
    const tokClearBtn = btn("Token'ı Temizle", {
      variant: "ghost",
      size: "sm",
      icon: "circle-x",
      disabled: !d.token_configured,
      onclick: () => clearToken(tokClearBtn),
    });
    const syncBtn = btn("Profili ve Komutları Eşitle", {
      variant: "ghost",
      size: "sm",
      icon: "refresh-cw",
      disabled: !d.token_configured,
      onclick: () => syncProfile(syncBtn),
    });
    const tokenSection = h("div", { class: "surface-solid pad-sm stack" },
      h("div", { class: "cam-guide-title cluster nowrap" },
        icon("lock", 16),
        h("span", null, "Güvenli Yerel Bot Token Kurulumu")),
      h("p", { class: "muted cam-guide-note" },
        "Token yalnızca kendi bilgisayarınızdaki Git dışı gizli dosyaya kaydedilir, ekranda açık gösterilmez ve ESP32-CAM token'ı ile karıştırılmaz."),
      h("div", { class: "cam-ip-form" }, tokInput, tokSaveBtn),
      h("div", { class: "pres-actions" }, syncBtn, tokClearBtn));

    // 2. Guvenli sahip hesabi eslestirme bolumu
    const pairStartBtn = btn(pairing.active ? "Yeni 6 Haneli Kod Üret" : "Sahip Hesabını Eşleştir", {
      variant: d.authorized_user_count ? "ghost" : "primary",
      size: "sm",
      icon: "user",
      disabled: !d.token_configured,
      onclick: () => startPairing(pairStartBtn),
    });
    const pairRevokeBtn = btn("Eşleştirmeyi Kaldır", {
      variant: "ghost",
      size: "sm",
      icon: "circle-x",
      disabled: !(d.paired_user_ids && d.paired_user_ids.length),
      onclick: () => revokePairing(pairRevokeBtn),
    });

    let pairingDetail = null;
    if (pairing.active && pairing.code) {
      let pendingCard = h("p", { class: "muted cam-guide-note" },
        "Bekleniyor: Telegram'da botunuzu açın ve ",
        h("span", { class: "mono" }, "/start " + pairing.code),
        " yazın. İstek burada göründüğünde onaylayın.");
      if (pending) {
        const appBtn = btn("Eşleştirmeyi Onayla", {
          variant: "primary",
          size: "sm",
          icon: "check",
          disabled: !pending.code_matched,
          onclick: () => approvePairing(pending, appBtn),
        });
        const rejBtn = btn("Reddet", {
          variant: "ghost",
          size: "sm",
          icon: "x",
          onclick: () => rejectPairing(rejBtn),
        });
        pendingCard = h("div", { class: "stack" },
          h("div", { class: "note", "data-tone": pending.code_matched ? "ok" : "warn" },
            icon(pending.code_matched ? "shield-check" : "info", 17),
            h("span", null,
              "Gelen istek: " + (pending.display_name || "Kullanıcı") +
              " (ID: " + pending.user_id + ")" +
              (pending.code_matched ? " · 6 haneli kod doğrulandı." : " · Henüz /start " + pairing.code + " gönderilmedi."))),
          h("div", { class: "pres-actions" }, appBtn, rejBtn));
      } else {
        const cancelBtn = btn("Eşleştirmeyi İptal Et", {
          variant: "ghost",
          size: "sm",
          onclick: () => rejectPairing(cancelBtn),
        });
        pendingCard = h("div", { class: "stack" }, pendingCard, h("div", { class: "pres-actions" }, cancelBtn));
      }
      pairingDetail = h("div", { class: "stack" },
        h("div", { class: "note", "data-tone": "info" },
          icon("key-round", 17),
          h("span", null, "Tek kullanımlık kod: ", h("strong", { class: "mono" }, pairing.code), " (5 dakika geçerli)")),
        pendingCard);
    }

    const pairingSection = h("div", { class: "surface-solid pad-sm stack" },
      h("div", { class: "cam-guide-title cluster nowrap" },
        icon("shield-check", 16),
        h("span", null, "Sahip Hesabı Yetkilendirme")),
      h("p", { class: "muted cam-guide-note" },
        "Üçüncü taraf ID botu gerekmez. Yalnızca yerel yönetici onayı ve 6 haneli kod ile eşleştirilen sayısal Telegram hesabı kabul edilir; grup/kanal sohbetleri reddedilir."),
      h("div", { class: "pres-actions" }, pairStartBtn, pairRevokeBtn),
      pairingDetail);

    // 3. Bildirim tercihleri
    const rules = h("div", { class: "alarm-rules" },
      toggleRow({
        title: "Telegram botunu etkinleştir",
        sub: "Kapalıyken Telegram bağlantısı yapılmaz; kamera, YOLO ve kayıt etkilenmez.",
        checked: d.bot_enabled,
        onChange: (v) => patchConfig({ bot_enabled: v }, v ? "Telegram botu etkinleştirildi" : "Telegram botu devre dışı bırakıldı"),
      }),
      toggleRow({
        title: "Otomatik bildirimler",
        sub: "Kapalıyken otomatik PIR/YOLO uyarıları durur; komutlar çalışmaya devam eder.",
        checked: d.notifications_enabled,
        onChange: (v) => patchConfig({ notifications_enabled: v }, v ? "Otomatik bildirimler açıldı" : "Otomatik bildirimler kapatıldı"),
      }),
      toggleRow({
        title: "PIR hareket bildirimleri",
        sub: "Yalnızca doğrulanmış PIR olayları için hareket bildirimi (fiziksel PIR testleri bekleniyor).",
        checked: d.pir_notify,
        onChange: (v) => patchConfig({ pir_notify: v }, v ? "PIR bildirimleri açıldı" : "PIR bildirimleri kapatıldı"),
      }),
      toggleRow({
        title: "PIR olayına fotoğraf ekle",
        sub: "Varsayılan kapalıdır; kamera bağlıysa anlık kare eklenir.",
        checked: d.pir_photo,
        onChange: (v) => patchConfig({ pir_photo: v }, v ? "PIR fotoğraf eki açıldı" : "PIR fotoğraf eki kapatıldı"),
      }),
      toggleRow({
        title: "YOLO insan algılama bildirimleri",
        sub: "Yeni insan olayı kaydedildiğinde yinelenmeden bildirim gönderir.",
        checked: d.yolo_notify,
        onChange: (v) => patchConfig({ yolo_notify: v }, v ? "YOLO bildirimleri açıldı" : "YOLO bildirimleri kapatıldı"),
      }),
      toggleRow({
        title: "YOLO olayına fotoğraf ekle",
        sub: "Olay fotoğrafı Telegram üzerinden gönderilir.",
        checked: d.yolo_photo,
        onChange: (v) => patchConfig({ yolo_photo: v }, v ? "YOLO fotoğraf eki açıldı" : "YOLO fotoğraf eki kapatıldı"),
      }));

    const cdInput = h("input", {
      class: "pres-input mono",
      type: "number",
      min: "5",
      max: "3600",
      step: "5",
      value: cooldownDraft,
      "aria-label": "Bildirim bekleme süresi (saniye)",
      oninput: (e) => { cooldownDraft = e.target.value; },
    });
    const cdBtn = btn("Bekleme Süresini Kaydet", {
      variant: "ghost",
      size: "sm",
      icon: "clock",
      onclick: () => {
        const val = Number(cooldownDraft);
        if (!Number.isFinite(val) || val < 5 || val > 3600) {
          toast("Bekleme süresi 5 ile 3600 saniye arasında olmalıdır", "danger");
          return;
        }
        patchConfig({ cooldown_seconds: val }, "Bekleme süresi " + Math.round(val) + " sn olarak kaydedildi");
      },
    });
    const cdRow = h("div", { class: "tg-cd-row" },
      h("label", { class: "pres-lbl" }, "Bildirim bekleme süresi (sn)"),
      h("div", { class: "cam-ip-form" }, cdInput, cdBtn));

    const testBtn = btn("Test Bildirimi Gönder", {
      variant: "primary",
      size: "sm",
      icon: "radio",
      disabled: !d.bot_enabled || !d.configured,
      onclick: () => sendTest("test", testBtn),
    });
    const pirTestBtn = btn("Sentetik PIR Testi Gönder", {
      variant: "ghost",
      size: "sm",
      icon: "shield-check",
      disabled: !d.bot_enabled || !d.configured,
      onclick: () => sendTest("synthetic_pir", pirTestBtn),
    });
    const disableBtn = btn("Botu Devre Dışı Bırak", {
      variant: "ghost",
      size: "sm",
      icon: "bell-off",
      disabled: !d.bot_enabled,
      onclick: () => patchConfig({ bot_enabled: false }, "Telegram botu devre dışı bırakıldı"),
    });
    const refBtn = btn("Durumu Yenile", {
      variant: "ghost",
      size: "sm",
      icon: "refresh-cw",
      onclick: refresh,
    });

    const notes = [];
    if (d.last_error || d.last_notification_error) {
      notes.push(
        h("div", { class: "note", "data-tone": "danger" },
          icon("triangle-alert", 17),
          h("span", null, d.last_error || d.last_notification_error))
      );
    }
    if (d.last_profile_sync && d.last_profile_sync.profile_photo_manual_required) {
      notes.push(
        h("div", { class: "note", "data-tone": "info" },
          icon("info", 17),
          h("span", null, "Profil fotoğrafı API üzerinden yüklenemediyse @BotFather > /setuserpic ile tools/nobetci-telegram-profile.jpg dosyasını yükleyebilirsiniz."))
      );
    }
    notes.push(
      h("div", { class: "note", "data-tone": "warn" },
        icon("info", 17),
        h("span", null, d.privacy_notice || "Telegram üzerinden gönderilen mesaj ve görüntüler üçüncü taraf Telegram altyapısına aktarılır."))
    );

    root.append(
      surface("glass", { class: "pad stack" },
        head,
        dl,
        tokenSection,
        pairingSection,
        h("div", { class: "hair" }),
        rules,
        cdRow,
        h("div", { class: "pres-actions" }, testBtn, pirTestBtn, disableBtn, refBtn),
        ...notes)
    );
  };

  render();
  refresh();
  sc.interval(refresh, 5000);
  return root;
}
