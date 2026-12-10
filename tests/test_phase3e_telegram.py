"""Phase 3E: Telegram Bot API, komut sistemi, PIR/YOLO bildirimleri ve guvenlik testleri.

Tum testler 100% cevrimdisi sahte Telegram istemcisiyle calisir; gercek Telegram'a ASLA istek gitmez.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import numpy as np
import pytest

from app.camera.base import CameraError, CameraSource
from app.config import Config, ConfigError
from app.database.events import COMPLETED, EventStore, RECORDING
from app.main import create_app
from app.telegram.client import MAX_VIDEO_BYTES, TelegramApiError, _redact
from app.telegram.service import TelegramBotService

FAKE_TOKEN = "999999999:AAFakeSecretTelegramTokenForUnitTests0123456789"
OWNER_UID = 112233445
OTHER_UID = 998877665


def _valid_jpeg_bytes() -> bytes:
    img = np.full((120, 160, 3), (40, 60, 80), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class FakeTelegramClient:
    """Gercek Telegram sunucusuna cikmadan tum API yanitlarini ve hata senaryolarini simule eder."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.me = {"id": 999999999, "is_bot": True, "username": "VisionGuardTestBot"}
        self.updates_queue: List[List[Dict[str, Any]]] = []
        self.messages: List[Dict[str, Any]] = []
        self.photos: List[Dict[str, Any]] = []
        self.videos: List[Dict[str, Any]] = []
        self.fail_get_me: Optional[Exception] = None
        self.fail_get_updates: Optional[Exception] = None
        self.fail_send_message: Optional[Exception] = None
        self.fail_send_photo: Optional[Exception] = None
        self.fail_send_video: Optional[Exception] = None
        self.get_me_calls = 0
        self.get_updates_calls = 0
        self.profile_calls: List[tuple] = []
        self.profile_photo_bytes: Optional[bytes] = None
        self.fail_profile_photo: Optional[Exception] = None

    def set_my_name(self, name: str, *, language_code: str = "") -> bool:
        self.profile_calls.append(("setMyName", name, language_code))
        return True

    def set_my_description(self, description: str, *, language_code: str = "") -> bool:
        self.profile_calls.append(("setMyDescription", description, language_code))
        return True

    def set_my_short_description(self, short_description: str, *, language_code: str = "") -> bool:
        self.profile_calls.append(("setMyShortDescription", short_description, language_code))
        return True

    def set_my_commands(self, commands: List[Dict[str, str]], *, language_code: str = "") -> bool:
        self.profile_calls.append(("setMyCommands", commands, language_code))
        return True

    def set_chat_menu_button(self, menu_button: Optional[Dict[str, Any]] = None) -> bool:
        self.profile_calls.append(("setChatMenuButton", menu_button or {"type": "commands"}))
        return True

    def set_my_profile_photo(self, jpeg_bytes: bytes, *, filename: str = "nobetci_profile.jpg") -> bool:
        if self.fail_profile_photo:
            raise self.fail_profile_photo
        self.profile_photo_bytes = jpeg_bytes
        self.profile_calls.append(("setMyProfilePhoto", len(jpeg_bytes), filename))
        return True

    def get_me(self) -> Dict[str, Any]:
        self.get_me_calls += 1
        if self.fail_get_me:
            raise self.fail_get_me
        return dict(self.me)

    def get_updates(self, *, offset: Optional[int] = None, timeout_seconds: int = 20) -> List[Dict[str, Any]]:
        self.get_updates_calls += 1
        if self.fail_get_updates:
            raise self.fail_get_updates
        if self.updates_queue:
            batch = self.updates_queue.pop(0)
            if offset is not None:
                return [u for u in batch if int(u.get("update_id", 0)) >= offset]
            return batch
        return []

    def send_message(self, chat_id: int, text: str) -> Dict[str, Any]:
        if self.fail_send_message:
            raise self.fail_send_message
        rec = {"chat_id": chat_id, "text": text}
        self.messages.append(rec)
        return {"message_id": len(self.messages)}

    def send_photo(self, chat_id: int, jpeg_bytes: bytes, caption: str = "", filename: str = "snap.jpg") -> Dict[str, Any]:
        if self.fail_send_photo:
            raise self.fail_send_photo
        rec = {"chat_id": chat_id, "size": len(jpeg_bytes), "caption": caption, "filename": filename}
        self.photos.append(rec)
        return {"message_id": len(self.photos)}

    def send_video(self, chat_id: int, video_path: Path, caption: str = "") -> Dict[str, Any]:
        if self.fail_send_video:
            raise self.fail_send_video
        rec = {"chat_id": chat_id, "path": str(video_path), "size": Path(video_path).stat().st_size, "caption": caption}
        self.videos.append(rec)
        return {"message_id": len(self.videos)}


class FakePipeline:
    def __init__(self, *, connected: bool = True, jpeg: Optional[bytes] = None) -> None:
        self.connected = connected
        self._jpeg = jpeg if jpeg is not None else _valid_jpeg_bytes()

    def status(self) -> Dict[str, Any]:
        return {
            "camera": {
                "state": "connected" if self.connected else "error",
                "connected": self.connected,
                "source": "esp32cam:172.20.10.2",
                "error": None if self.connected else "Kamera cevrimdisi",
            },
            "detection": {"state": "ready", "enabled": True, "device": "cpu"},
            "fps": 9.8 if self.connected else 0.0,
            "person_count": 1 if self.connected else 0,
            "recording": {"enabled": True, "active": False},
        }

    def wait_for_frame(self, last_seq: int, timeout: float = 0.5):
        return (1, self._jpeg if self.connected else b"")


def _msg(text: str, *, uid: int = OWNER_UID, cid: Optional[int] = None, chat_type: str = "private", username: str = "owner", is_bot: bool = False) -> Dict[str, Any]:
    return {
        "message_id": 1,
        "from": {"id": uid, "is_bot": is_bot, "username": username},
        "chat": {"id": uid if cid is None else cid, "type": chat_type},
        "text": text,
    }


def _make_service(tmp_path: Path, *, clock_box=None, pipe: Optional[FakePipeline] = None, **overrides):
    store = EventStore(tmp_path / "visionguard.db")
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    clients: List[FakeTelegramClient] = []

    def _factory(tok: str) -> FakeTelegramClient:
        c = FakeTelegramClient(tok)
        clients.append(c)
        return c

    clock = clock_box if clock_box is not None else [1000.0]
    svc = TelegramBotService(
        data_dir=tmp_path,
        recordings_dir=rec_dir,
        store=store,
        enabled=overrides.pop("enabled", True),
        bot_token=overrides.pop("bot_token", FAKE_TOKEN),
        allowed_user_ids=overrides.pop("allowed_user_ids", (OWNER_UID,)),
        allowed_chat_ids=overrides.pop("allowed_chat_ids", ()),
        cooldown_seconds=overrides.pop("cooldown_seconds", 30.0),
        pir_notify=overrides.pop("pir_notify", True),
        yolo_notify=overrides.pop("yolo_notify", True),
        pir_photo=overrides.pop("pir_photo", False),
        yolo_photo=overrides.pop("yolo_photo", True),
        min_send_interval=0.0,
        pipeline_fn=lambda: pipe if pipe is not None else FakePipeline(connected=True),
        client_factory=_factory,
        clock=lambda: clock[0],
        sleep_fn=lambda _s: None,
        **overrides,
    )
    return svc, store, rec_dir, clients, clock


# ------------------------------------------------------------------ 1. Yetkisiz hesap, grup & kullanici adi reddi
def test_unauthorized_user_group_and_username_rejected(tmp_path):
    svc, _store, _rec, clients, _clock = _make_service(tmp_path)
    c = clients[0]

    # Bilinmeyen user ID (kullanici adi owner olsa bile REDDEDILIR!)
    assert svc.handle_incoming_message(_msg("/durum", uid=OTHER_UID, username="owner")) is None
    # Grup sohbeti (yetkili user ID olsa bile REDDEDILIR!)
    assert svc.handle_incoming_message(_msg("/durum", uid=OWNER_UID, cid=-100123456, chat_type="supergroup")) is None
    assert svc.handle_incoming_message(_msg("/durum", uid=OWNER_UID, cid=-55555, chat_type="group")) is None
    # Bot hesabi REDDEDILIR
    assert svc.handle_incoming_message(_msg("/durum", uid=OWNER_UID, is_bot=True)) is None

    svc.flush_queue_once()
    assert len(c.messages) == 0
    assert svc.status()["rejected_unauthorized_count"] == 4

    # Config seviyesinde kullanici adi ve negatif grup ID reddi
    with pytest.raises(ConfigError):
        Config.from_env({"VG_TELEGRAM_ALLOWED_USER_IDS": "@erdem_user"})
    with pytest.raises(ConfigError):
        Config.from_env({"VG_TELEGRAM_ALLOWED_CHAT_IDS": "-100999888"})


# ------------------------------------------------------------------ 2. Bot token hatasi ve token maskeleme
def test_bot_token_error_and_zero_token_leak(tmp_path):
    svc, _store, _rec, clients, _clock = _make_service(tmp_path)
    c = clients[0]
    c.fail_get_me = TelegramApiError("Unauthorized", status_code=401, code="invalid_token", auth_error=True)

    assert svc.poll_once() == 0
    st = svc.status()
    assert st["connection_state"] == "error"
    assert st["connected"] is False
    assert "Unauthorized" in (st["last_error"] or "")
    assert FAKE_TOKEN not in json.dumps(st)

    # _redact token'i tamamen gizler
    assert FAKE_TOKEN not in _redact(f"URL https://api.telegram.org/bot{FAKE_TOKEN}/getMe fail", FAKE_TOKEN)


# ------------------------------------------------------------------ 3. Baglanti kesilmesi & kurtarma
def test_telegram_disconnect_does_not_crash_and_recovers(tmp_path):
    svc, _store, _rec, clients, _clock = _make_service(tmp_path)
    c = clients[0]

    # Baglanti koptu
    c.fail_get_updates = TelegramApiError("Telegram sunucusuna ulasilamadi", code="network_error")
    assert svc.poll_once() == 0
    assert svc.status()["connection_state"] == "error"

    # Baglanti geri geldi -> komut normal islenir
    c.fail_get_updates = None
    c.updates_queue.append([{"update_id": 101, "message": _msg("/durum")}])
    assert svc.poll_once() == 1
    svc.flush_queue_once()
    assert svc.status()["connected"] is True
    assert len(c.messages) == 1
    assert "Nöbetçi Sistem Durumu" in c.messages[0]["text"]


# ------------------------------------------------------------------ 4. Komutlar, /foto cevrimdisi, /video izinli kayit
def test_all_turkish_commands_offline_photo_and_safe_video(tmp_path):
    pipe = FakePipeline(connected=False)
    svc, store, rec_dir, clients, _clock = _make_service(tmp_path, pipe=pipe)
    c = clients[0]

    # /start, /yardim, /durum, bilinmeyen komut, metin olmayan mesaj
    for cmd in ("/start", "/yardim", "/durum", "/bilinmeyen", "/sonolaylar", "/kayitlar"):
        svc.handle_incoming_message(_msg(cmd))
    svc.handle_incoming_message({"from": {"id": OWNER_UID}, "chat": {"id": OWNER_UID, "type": "private"}})

    # Kamera cevrimdisi iken /foto -> anlasilir Turkce hata, foto gonderilmez
    svc.handle_incoming_message(_msg("/foto"))
    svc.flush_queue_once()
    assert len(c.photos) == 0
    assert any("çevrimdışı" in m["text"].lower() for m in c.messages)
    assert any("Tanınmayan komut" in m["text"] for m in c.messages)

    # Kamera baglandiginda /foto -> anlik JPEG gonderir
    pipe.connected = True
    svc.handle_incoming_message(_msg("/foto"))
    svc.flush_queue_once()
    assert len(c.photos) == 1
    assert "Anlık Görüntü" in c.photos[0]["caption"]

    # Izinli klip olustur ve /sonolaylar, /kayitlar, /video test et
    vid_dir = rec_dir / "2026-11-22" / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)
    vid_file = vid_dir / "person_test_clip01.mp4"
    vid_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 2048)

    now = datetime.now(timezone.utc)
    eid = store.create_event(detected_at=now, person_count=2, confidence=0.91, photo_path="", camera_source="esp32cam:172.20.10.2", status=COMPLETED)
    cid = store.add_clip(event_id=eid, clip_index=1, video_path="2026-11-22/videos/person_test_clip01.mp4", start_time=now, fps=15.0, codec="avc1")
    store.update_clip(cid, status=COMPLETED, verified=1, file_size=vid_file.stat().st_size, duration_seconds=6.5)

    # Tamamlanmamis klip + path traversal klipi reddedilmeli
    cid_unfin = store.add_clip(event_id=eid, clip_index=2, video_path="2026-11-22/videos/person_test_clip01.mp4", start_time=now, fps=15.0, codec="avc1")
    store.update_clip(cid_unfin, status=RECORDING, verified=0)
    cid_trav = store.add_clip(event_id=eid, clip_index=3, video_path="../../etc/passwd", start_time=now, fps=15.0, codec="avc1")
    store.update_clip(cid_trav, status=COMPLETED, verified=1, file_size=100)

    c.messages.clear()
    svc.handle_incoming_message(_msg("/sonolaylar"))
    svc.handle_incoming_message(_msg("/kayitlar"))
    svc.handle_incoming_message(_msg(f"/video {cid}"))
    svc.handle_incoming_message(_msg(f"/video {cid_unfin}"))
    svc.handle_incoming_message(_msg(f"/video {cid_trav}"))
    svc.handle_incoming_message(_msg("/video abc"))
    svc.handle_incoming_message(_msg("/video 99999"))
    svc.handle_incoming_message(_msg("/bildirim_kapat"))
    svc.handle_incoming_message(_msg("/bildirim_ac"))
    svc.flush_queue_once()

    assert len(c.videos) == 1
    assert c.videos[0]["path"].endswith("person_test_clip01.mp4")
    assert any("Klip #" in m["text"] for m in c.messages)
    assert any("tamamlanmadı" in m["text"] for m in c.messages)
    assert any("izinli video dosyası" in m["text"] for m in c.messages)
    assert any("Geçersiz klip numarası" in m["text"] for m in c.messages)
    assert any("bulunamadı" in m["text"] for m in c.messages)
    assert svc.status()["notifications_enabled"] is True


# ------------------------------------------------------------------ 5. PIR sentetik & gercek bildirim, dedup & cooldown
def test_pir_notification_synthetic_dedup_cooldown_and_optional_photo(tmp_path):
    clock = [1000.0]
    svc, _store, _rec, clients, _ = _make_service(tmp_path, clock_box=clock, cooldown_seconds=30.0, pir_photo=False)
    c = clients[0]

    # Sentetik PIR -> acikca TEST isaretli
    assert svc.notify_pir_event(pir_event_id=901, camera_name="esp32cam:172.20.10.2", pir_state="motion", is_test=True) is True
    svc.flush_queue_once()
    assert len(c.messages) == 1 and "[TEST — SENTETİK PIR OLAYI]" in c.messages[0]["text"]
    assert len(c.photos) == 0  # pir_photo varsayilan KAPALI

    # Gercek PIR #1 -> gonderilir (metin)
    assert svc.notify_pir_event(pir_event_id=1, camera_name="esp32cam:172.20.10.2", pir_state="motion", is_test=False) is True
    # Ayni PIR #1 tekrar -> yinelenen engellenir!
    clock[0] += 60.0
    assert svc.notify_pir_event(pir_event_id=1, camera_name="esp32cam:172.20.10.2", pir_state="motion", is_test=False) is False

    # Farkli PIR #2 -> 30 sn cooldown icindeyken (10 sn sonra) engellenir
    clock[0] = 1010.0
    assert svc.notify_pir_event(pir_event_id=2, camera_name="esp32cam:172.20.10.2", pir_state="motion", is_test=False) is False

    # 30 sn dolunca PIR #3 -> gonderilir; pir_photo acilirsa foto eklenir
    svc.configure(pir_photo=True)
    clock[0] = 1035.0
    assert svc.notify_pir_event(pir_event_id=3, camera_name="esp32cam:172.20.10.2", pir_state="motion", is_test=False) is True
    svc.flush_queue_once()
    assert len(c.photos) == 1
    assert "PIR #3" in c.photos[0]["caption"]


# ------------------------------------------------------------------ 6. YOLO bildirim, foto/video hata fallback & restart dedup
def test_yolo_notification_photo_error_fallback_and_restart_dedup(tmp_path):
    clock = [2000.0]
    svc, _store, rec_dir, clients, _ = _make_service(tmp_path, clock_box=clock, cooldown_seconds=30.0, yolo_photo=True)
    c = clients[0]

    # Olay fotografi diske yaz
    day_dir = rec_dir / "2026-11-22"
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / "ev10.jpg").write_bytes(_valid_jpeg_bytes())

    # 1) YOLO olay #10 -> fotograf ile gonderilir
    assert svc.notify_yolo_event(event_id=10, person_count=1, confidence=0.88, camera_name="esp32cam:172.20.10.2", photo_rel_path="2026-11-22/ev10.jpg") is True
    svc.flush_queue_once()
    assert len(c.photos) == 1
    assert "YOLO İnsan Algılandı" in c.photos[0]["caption"]
    assert "#10" in c.photos[0]["caption"]

    # 2) Fotograf gonderimi hata verirse metin fallback calisir (olay kaybolmaz!)
    clock[0] += 40.0
    c.fail_send_photo = TelegramApiError("Medya yukleme hatasi", status_code=500, code="http_500")
    assert svc.notify_yolo_event(event_id=11, person_count=2, confidence=0.95, camera_name="esp32cam:172.20.10.2", photo_bytes=_valid_jpeg_bytes()) is True
    svc.flush_queue_once()
    assert any("#11" in m["text"] and "Fotoğraf eki gönderilemedi" in m["text"] for m in c.messages)
    c.fail_send_photo = None

    # 3) Video gonderimi hata verirse kullaniciya aciklayici mesaj gonderilir
    vid_dir = rec_dir / "2026-11-22" / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)
    vp = vid_dir / "clip_fail.mp4"
    vp.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 512)
    eid = svc._store.create_event(detected_at=datetime.now(timezone.utc), person_count=1, confidence=0.8, photo_path="", camera_source="cam", status=COMPLETED)
    cid = svc._store.add_clip(event_id=eid, clip_index=1, video_path="2026-11-22/videos/clip_fail.mp4", start_time=datetime.now(timezone.utc), fps=15.0, codec="avc1")
    svc._store.update_clip(cid, status=COMPLETED, verified=1, file_size=vp.stat().st_size, duration_seconds=3.0)
    c.fail_send_video = TelegramApiError("Video yukleme zaman asimi", status_code=504, code="http_504")
    svc.handle_incoming_message(_msg(f"/video {cid}"))
    svc.flush_queue_once()
    assert any("Video gönderilemedi" in m["text"] for m in c.messages)
    c.fail_send_video = None

    # 4) Sunucu yeniden baslatma simulasyonu: ayni data_dir ile yeni servis olusturulur
    #    - Tercihler korunur
    #    - Olay #10 ve #11 TEKRAR gonderilmez!
    #    - Son update_id korunur (eski update tekrar islenmez)
    svc.configure(cooldown_seconds=45.0, pir_notify=False)
    svc._state.set_last_update_id(500)

    svc2, _, _, clients2, _ = _make_service(tmp_path, clock_box=[5000.0])
    assert svc2.status()["cooldown_seconds"] == 45.0
    assert svc2.status()["pir_notify"] is False
    assert svc2.notify_yolo_event(event_id=10, person_count=1, confidence=0.88, camera_name="esp32cam:172.20.10.2") is False
    assert svc2.notify_yolo_event(event_id=11, person_count=2, confidence=0.95, camera_name="esp32cam:172.20.10.2") is False

    # Eski update_id (<= 500) yeniden islenmez
    clients2[0].updates_queue.append([{"update_id": 500, "message": _msg("/durum")}])
    assert svc2.poll_once() == 0

    # Token rotasyonu ve devre disi birakma
    svc2.rotate_token("888888888:NewRotatedToken0123456789abcdefgh")
    assert svc2.status()["token_configured"] is True
    svc2.disable_bot()
    assert svc2.status()["bot_enabled"] is False
    assert svc2.status()["connection_state"] == "disabled"


# ------------------------------------------------------------------ 7. Web API guvenligi, Phase 3C misafir izolasyonu & Telegram kapali regresyon
class _OfflineCam(CameraSource):
    name = "mock-offline"
    def open(self):
        raise CameraError("offline")
    def read(self):
        return False, None
    def release(self):
        pass
    def is_open(self):
        return False


class _DummyDet:
    device = "cpu"
    def load(self):
        pass
    def detect(self, _f):
        return []


def test_telegram_admin_api_security_guest_isolation_and_disabled_regression(tmp_path):
    created_clients: List[FakeTelegramClient] = []

    def _client_fac(tok: str) -> FakeTelegramClient:
        c = FakeTelegramClient(tok)
        created_clients.append(c)
        return c

    # 1) Telegram KAPALIYKEN mevcut sistem regresyonu (0 Telegram ag cagrisi)
    cfg_off = Config.from_env({
        "VG_DATA_DIR": str(tmp_path / "off"),
        "VG_RECORDINGS_DIR": str(tmp_path / "off" / "rec"),
        "VG_CAMERA_SOURCE": "webcam",
        "VG_VIDEO_ENABLED": "0",
        "VG_PIR_ENABLED": "0",
        "VG_TELEGRAM_ENABLED": "0",
        "VG_AUTH_REQUIRED": "1",
    })
    app_off = create_app(cfg_off, camera_factory=_OfflineCam, detector=_DummyDet(), start_pipeline=False, telegram_client_factory=_client_fac)
    assert app_off.extensions["visionguard"]["telegram"].status()["bot_enabled"] is False
    assert len(created_clients) == 0

    # 2) Telegram ACIK -> Admin API + CSRF + Public Tunnel 403 + Phase 3C Misafir Izolasyonu
    cfg_on = Config.from_env({
        "VG_DATA_DIR": str(tmp_path / "on"),
        "VG_RECORDINGS_DIR": str(tmp_path / "on" / "rec"),
        "VG_CAMERA_SOURCE": "webcam",
        "VG_VIDEO_ENABLED": "0",
        "VG_PIR_ENABLED": "0",
        "VG_TELEGRAM_ENABLED": "1",
        "VG_TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
        "VG_TELEGRAM_ALLOWED_USER_IDS": str(OWNER_UID),
        "VG_AUTH_REQUIRED": "1",
        "VG_ALLOWED_HOSTS": "demo.ts.net",
    })
    app = create_app(cfg_on, camera_factory=_OfflineCam, detector=_DummyDet(), start_pipeline=False, telegram_client_factory=_client_fac)
    vg = app.extensions["visionguard"]
    vg["auth"].create_admin("admin", "StrongGuardPass!3E#99")

    # Misafir oturumu olustur (Phase 3C)
    pres = vg["presentation"].start(
        duration_minutes=15,
        max_guests=2,
        selected_event_ids=[],
        allow_live_camera=False,
        use_demo_fallback=True,
        access_mode="local_lan",
        confirmed_access=True,
    )
    guest_c = app.test_client()
    r_enter = guest_c.get(pres["preview_url"])
    assert r_enter.status_code in (200, 302, 303)
    # Misafir ASLA /api/telegram/* uc noktalarina erisemez!
    assert guest_c.get("/api/telegram/status").status_code in (401, 403)
    assert guest_c.post("/api/telegram/test", json={"kind": "test"}).status_code in (401, 403)
    assert guest_c.post("/api/telegram/config", json={"bot_enabled": False}).status_code in (401, 403)

    # Public tunel basliklariyla 403!
    adm = app.test_client()
    assert adm.get("/api/telegram/status", headers={"Tailscale-Funnel-Request": "?1"}).status_code == 403
    assert adm.post("/api/telegram/test", json={"kind": "test"}, headers={"CF-Connecting-IP": "1.2.3.4"}).status_code == 403

    # Oturumsuz -> 401
    assert adm.get("/api/telegram/status").status_code == 401

    # Yonetici girisi + CSRF
    csrf0 = adm.get("/api/auth/session").get_json()["data"]["csrf_token"]
    assert adm.post("/api/auth/login", json={"username": "admin", "password": "StrongGuardPass!3E#99"}, headers={"X-CSRF-Token": csrf0}).status_code == 200
    csrf = adm.get("/api/auth/session").get_json()["data"]["csrf_token"]

    # CSRF olmadan POST -> 403
    assert adm.post("/api/telegram/config", json={"cooldown_seconds": 60}).status_code == 403

    # Durum okuma: token ASLA sizmaz, gizlilik uyarisi mevcut
    r_st = adm.get("/api/telegram/status")
    assert r_st.status_code == 200
    raw = r_st.get_data(as_text=True)
    assert FAKE_TOKEN not in raw
    d = r_st.get_json()["data"]
    assert d["configured"] is True
    assert "üçüncü taraf" in d["privacy_notice"].lower()

    # Ayar guncelleme + test bildirimi + sentetik PIR testi
    r_cfg = adm.post("/api/telegram/config", json={"cooldown_seconds": 60, "pir_photo": False, "yolo_photo": True}, headers={"X-CSRF-Token": csrf})
    assert r_cfg.status_code == 200 and r_cfg.get_json()["data"]["cooldown_seconds"] == 60.0

    r_t1 = adm.post("/api/telegram/test", json={"kind": "test"}, headers={"X-CSRF-Token": csrf})
    assert r_t1.status_code == 200
    r_t2 = adm.post("/api/telegram/test", json={"kind": "synthetic_pir"}, headers={"X-CSRF-Token": csrf})
    assert r_t2.status_code == 200
    assert len(created_clients[-1].messages) == 2
    assert "[TEST BİLDİRİMİ]" in created_clients[-1].messages[0]["text"]
    assert "[TEST — SENTETİK PIR OLAYI]" in created_clients[-1].messages[1]["text"]


def test_secure_token_store_profile_sync_and_limits(tmp_path):
    from app.telegram import (
        BOT_COMMANDS_TR,
        BOT_DESCRIPTION_TR,
        BOT_DISPLAY_NAME,
        BOT_SHORT_DESCRIPTION_TR,
        DEFAULT_PROFILE_PHOTO_PATH,
        TelegramError,
        TelegramTokenStore,
    )

    # Karakter sinirlari (resmi Telegram Bot API sinirlari)
    assert len(BOT_DISPLAY_NAME) <= 64 and BOT_DISPLAY_NAME == "Nöbetçi"
    assert len(BOT_DESCRIPTION_TR) <= 512
    assert len(BOT_SHORT_DESCRIPTION_TR) <= 120
    assert len(BOT_COMMANDS_TR) == 9
    assert DEFAULT_PROFILE_PHOTO_PATH.is_file()

    # Token gecersiz bicimde reddedilir ve kaydedilmez
    svc, _, _, clients, _ = _make_service(tmp_path, enabled=False, bot_token=None, allowed_user_ids=())
    with pytest.raises(TelegramError) as exc_info:
        svc.save_bot_token("not-a-valid-token")
    assert exc_info.value.code == "invalid_token_format"
    assert not (tmp_path / ".telegram_bot_token").exists()

    # Gecerli token: getMe dogrular, yerel dosyaya yazar, profil+komut+menu+foto esitler, status'a sizdirmaz
    st = svc.save_bot_token(FAKE_TOKEN, auto_enable=True, sync_profile=True)
    assert st["token_configured"] is True
    assert st["token_source"] == "local_file"
    assert st["bot_name"] == "Nöbetçi"
    assert FAKE_TOKEN not in json.dumps(st)
    assert TelegramTokenStore(tmp_path).load() == FAKE_TOKEN

    c = clients[-1]
    methods = [call[0] for call in c.profile_calls]
    assert "setMyName" in methods
    assert "setMyDescription" in methods
    assert "setMyShortDescription" in methods
    assert "setMyCommands" in methods
    assert "setChatMenuButton" in methods
    assert "setMyProfilePhoto" in methods
    assert c.profile_photo_bytes is not None and c.profile_photo_bytes[:2] == b"\xff\xd8"

    # Yeniden baslatmada yerel gizli dosyadan token yuklenir
    svc2, *_ = _make_service(tmp_path, enabled=False, bot_token=None, allowed_user_ids=())
    assert svc2.status()["token_configured"] is True
    assert svc2.status()["token_source"] == "local_file"

    # Token temizleme dosyayi siler ve botu kapatir
    st_clr = svc2.clear_bot_token()
    assert st_clr["token_configured"] is False
    assert st_clr["bot_enabled"] is False
    assert not (tmp_path / ".telegram_bot_token").exists()


def test_secure_owner_pairing_flow_and_persistence(tmp_path):
    from app.telegram import TelegramError

    svc, clients, *_ = _make_service(tmp_path, enabled=True, allowed_user_ids=())
    assert svc.status()["configured"] is False

    # 1. Eslesme penceresi acilir -> 6 haneli kod uretilir
    st_pair = svc.start_pairing()
    code = st_pair["pairing"]["code"]
    assert code is not None and len(code) == 6 and code.isdigit()

    # 2. Grup sohbetinden gelen /start <kod> REDDEDILIR
    assert svc.handle_incoming_message(_msg(f"/start {code}", uid=OWNER_UID, cid=-100999, chat_type="supergroup")) is None
    assert svc.status()["pairing"]["pending"] is None

    # 3. Yanlis kodla gelen ozel /start -> code_matched=False, onay reddedilir
    svc.handle_incoming_message(_msg("/start 000000", uid=OWNER_UID, cid=OWNER_UID, chat_type="private"))
    assert svc.status()["pairing"]["pending"]["code_matched"] is False
    with pytest.raises(TelegramError) as exc_info:
        svc.approve_pairing(OWNER_UID, OWNER_UID)
    assert exc_info.value.code == "code_not_matched"

    # 4. Dogru 6 haneli kodla gelen ozel /start -> beklemeye alinir, HENUZ yetkili DEGIL
    svc.handle_incoming_message(_msg(f"/start {code}", uid=OWNER_UID, cid=OWNER_UID, chat_type="private"))
    assert svc.status()["pairing"]["pending"]["code_matched"] is True
    assert svc.status()["configured"] is False
    assert svc.handle_incoming_message(_msg("/durum", uid=OWNER_UID, cid=OWNER_UID, chat_type="private")) is None

    # 5. Yerel yonetici onaylar -> kalici yetki + hos geldin mesaji
    st_ok = svc.approve_pairing(OWNER_UID, OWNER_UID)
    svc.flush_queue_once()
    assert st_ok["configured"] is True
    assert OWNER_UID in st_ok["paired_user_ids"]
    assert st_ok["pairing"]["active"] is False

    # 6. Yeniden baslatmada eslestirme SQLite'tan korunur ve /start + /durum IP sizdirmaz
    svc2, clients2, *_ = _make_service(tmp_path, enabled=True, allowed_user_ids=())
    assert svc2.status()["configured"] is True
    assert OWNER_UID in svc2.status()["paired_user_ids"]
    start_reply = svc2.handle_incoming_message(_msg("/start", uid=OWNER_UID))
    assert "Nöbetçi'ye Hoş Geldiniz" in (start_reply or "")
    durum_reply = svc2.handle_incoming_message(_msg("/durum", uid=OWNER_UID))
    assert "Nöbetçi Sistem Durumu" in (durum_reply or "")
    assert "172.20.10.2" not in (durum_reply or "")

    # 7. Eslestirme kaldirma yetkiyi iptal eder
    st_rev = svc2.revoke_pairing(OWNER_UID)
    assert st_rev["configured"] is False
    assert st_rev["paired_user_ids"] == []


def test_new_telegram_admin_endpoints_enforce_auth_and_csrf(tmp_path):
    created_clients: List[FakeTelegramClient] = []

    def _factory(tok: str) -> FakeTelegramClient:
        c = FakeTelegramClient(tok)
        created_clients.append(c)
        return c

    cfg = Config(
        data_dir=tmp_path,
        camera_source="webcam",
        video_enabled=False,
        auth_required=True,
        telegram_enabled=False,
        telegram_bot_token=None,
        telegram_allowed_user_ids=(),
    )
    app = create_app(cfg, camera_factory=lambda: _OfflineCam(), detector=_DummyDet(), telegram_client_factory=_factory)
    app.extensions["visionguard"]["auth"].create_admin("admin", "StrongGuardPass!3E#99")
    c = app.test_client()

    # Yetkisiz -> 401/403
    assert c.post("/api/telegram/token", json={"token": FAKE_TOKEN}).status_code in (401, 403)
    assert c.post("/api/telegram/pairing/start", json={}).status_code in (401, 403)
    assert c.post("/api/telegram/profile/sync", json={}).status_code in (401, 403)

    # Giris + CSRF
    csrf0 = c.get("/api/auth/session").get_json()["data"]["csrf_token"]
    assert c.post("/api/auth/login", json={"username": "admin", "password": "StrongGuardPass!3E#99"}, headers={"X-CSRF-Token": csrf0}).status_code == 200
    csrf = c.get("/api/auth/session").get_json()["data"]["csrf_token"]

    # CSRF olmadan -> 403
    assert c.post("/api/telegram/token", json={"token": FAKE_TOKEN}).status_code == 403

    # Token kaydet + profil esitle + eslestirme baslat (token yanitta ASLA yok)
    r_tok = c.post("/api/telegram/token", json={"token": FAKE_TOKEN}, headers={"X-CSRF-Token": csrf})
    assert r_tok.status_code == 200
    assert FAKE_TOKEN not in r_tok.get_data(as_text=True)
    assert r_tok.get_json()["data"]["token_configured"] is True

    r_sync = c.post("/api/telegram/profile/sync", json={"include_photo": True}, headers={"X-CSRF-Token": csrf})
    assert r_sync.status_code == 200
    assert r_sync.get_json()["data"]["profile_sync_result"]["commands"] is True

    r_pair = c.post("/api/telegram/pairing/start", json={}, headers={"X-CSRF-Token": csrf})
    assert r_pair.status_code == 200
    assert len(r_pair.get_json()["data"]["pairing"]["code"]) == 6

    r_rej = c.post("/api/telegram/pairing/reject", json={}, headers={"X-CSRF-Token": csrf})
    assert r_rej.status_code == 200
    assert r_rej.get_json()["data"]["pairing"]["active"] is False

    r_clr = c.post("/api/telegram/token", json={"clear": True}, headers={"X-CSRF-Token": csrf})
    assert r_clr.status_code == 200
    assert r_clr.get_json()["data"]["token_configured"] is False
