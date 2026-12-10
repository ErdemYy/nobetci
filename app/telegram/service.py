"""Phase 3E: Nöbetçi Telegram bot servisi, komut isleyici ve PIR/YOLO bildirim motoru.

Tasarim ilkeleri:
  * Outbound long polling (webhook / public port gerekmez).
  * Yalnizca acikca yetkilendirilmis sayisal Telegram user ID + ozel sohbet (chat.type == 'private').
    Kullanici adiyla yetkilendirme YAPILMAZ; grup/kanal sohbetleri varsayilan olarak REDDEDILIR.
  * Bildirimler ayri kuyruk + hiz sinirlayici + yeniden deneme is parcacigindan gonderilir;
    Telegram baglantisi kopsa bile kamera, YOLO ve video kaydi kesintisiz calisir.
  * Gonderilen olay anahtarlari (kind, event_id) ve son `update_id` SQLite'ta saklanir;
    sunucu yeniden baslatildiginda ayni olay icin tekrar mesaj gonderilmez.
  * Ilk asamada Telegram uzerinden sistem ayarlari degistirilmez veya buzzer calistirilmaz.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ..database.events import EventStore, MANUAL_3MP, PIR_MOTION, PLAYABLE_STATUSES
from ..recording.photo_recorder import resolve_safe_path
from .client import MAX_PHOTO_BYTES, MAX_VIDEO_BYTES, TelegramApiError, TelegramBotClient
from .token_store import TelegramTokenStore, validate_token_format

log = logging.getLogger(__name__)

MIN_COOLDOWN_SECONDS = 5.0
MAX_COOLDOWN_SECONDS = 3600.0
DEFAULT_COOLDOWN_SECONDS = 30.0
MAX_QUEUE_SIZE = 64
MAX_SEND_RETRIES = 3
DEFAULT_MIN_SEND_INTERVAL = 0.8
PAIRING_TTL_SECONDS = 300.0

BOT_DISPLAY_NAME = "Nöbetçi"
BOT_DESCRIPTION_TR = (
    "Nöbetçi, yapay zekâ destekli akıllı güvenlik sisteminizdir. "
    "Kameranızı uzaktan takip edin, insan ve hareket algılama bildirimleri alın, "
    "fotoğraf ve olay kayıtlarını Telegram üzerinden güvenle görüntüleyin."
)
BOT_SHORT_DESCRIPTION_TR = "Yapay zekâ destekli güvenlik, anlık hareket uyarıları ve kamera kontrolü."
BOT_ABOUT_SHORT_TR = "Nöbetçi | Yapay Zekâ Destekli Güvenlik"

BOT_COMMANDS_TR: Tuple[Dict[str, str], ...] = (
    {"command": "start", "description": "Nöbetçi'yi başlat"},
    {"command": "yardim", "description": "Komutları ve kullanımı göster"},
    {"command": "durum", "description": "Kamera ve güvenlik durumunu göster"},
    {"command": "foto", "description": "Anlık kamera fotoğrafı al"},
    {"command": "sonolaylar", "description": "Son algılama olaylarını listele"},
    {"command": "kayitlar", "description": "Video kayıtlarını listele"},
    {"command": "video", "description": "Seçilen video kaydını gönder"},
    {"command": "bildirim_ac", "description": "Güvenlik bildirimlerini aç"},
    {"command": "bildirim_kapat", "description": "Güvenlik bildirimlerini kapat"},
)

DEFAULT_PROFILE_PHOTO_PATH = Path(__file__).resolve().parent.parent / "web" / "static" / "pwa" / "telegram-profile.jpg"

_CMD_RE = re.compile(r"^/([a-zA-Z0-9_]+)(?:@[a-zA-Z0-9_]+)?(?:\s+(.*))?$")

PRIVACY_NOTICE_TR = (
    "Gizlilik bilgilendirmesi: Telegram bildirimleri ve izin verdiğinizde eklenen olay "
    "fotoğrafları/videoları, resmi Telegram Bot API üzerinden üçüncü taraf Telegram sunucularına aktarılır."
)


class TelegramError(RuntimeError):
    """Yonetici API'sine guvenle dondurulebilecek hata."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _fmt_local_time(iso_utc: Optional[Any]) -> str:
    if not iso_utc:
        return datetime.now(timezone.utc).astimezone().strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(iso_utc, datetime):
        dt = iso_utc if iso_utc.tzinfo is not None else iso_utc.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%d.%m.%Y %H:%M:%S")
    try:
        dt = datetime.fromisoformat(str(iso_utc).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%d.%m.%Y %H:%M:%S")
    except ValueError:
        return str(iso_utc)


def _fmt_bytes(n: Optional[int]) -> str:
    v = int(n or 0)
    if v >= 1024 * 1024:
        return f"{v / (1024 * 1024):.1f} MB"
    if v >= 1024:
        return f"{v / 1024:.0f} KB"
    return f"{v} B"


class TelegramStateStore:
    """Yinelenen bildirim engelleme, son update_id ve yonetici tercihleri icin kalici SQLite deposu.

    Bot token'i bu veritabanina ASLA yazilmaz.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tg_sent_events (
                    event_kind TEXT NOT NULL,
                    event_key  TEXT NOT NULL,
                    sent_at    TEXT NOT NULL,
                    PRIMARY KEY (event_kind, event_key)
                );
                CREATE TABLE IF NOT EXISTS tg_kv (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def has_sent(self, kind: str, key: str) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM tg_sent_events WHERE event_kind = ? AND event_key = ?",
                (kind, key),
            ).fetchone()
        return row is not None

    def mark_sent(self, kind: str, key: str) -> bool:
        """Atomik olarak isaretler; ilk kez isaretlendiyse True, zaten varsa False doner."""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO tg_sent_events (event_kind, event_key, sent_at) VALUES (?,?,?)",
                (kind, key, _utc_iso()),
            )
            return cur.rowcount == 1

    def unmark_sent(self, kind: str, key: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "DELETE FROM tg_sent_events WHERE event_kind = ? AND event_key = ?",
                (kind, key),
            )

    def get_kv(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT v FROM tg_kv WHERE k = ?", (key,)).fetchone()
        return str(row["v"]) if row is not None else default

    def set_kv(self, key: str, value: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO tg_kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                (key, str(value)),
            )

    def get_last_update_id(self) -> Optional[int]:
        raw = self.get_kv("last_update_id")
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def set_last_update_id(self, update_id: int) -> None:
        self.set_kv("last_update_id", str(int(update_id)))


@dataclass
class _OutboundJob:
    kind: str               # text | photo | video
    chat_ids: Tuple[int, ...]
    text: str = ""
    photo_bytes: Optional[bytes] = None
    photo_filename: str = "event.jpg"
    video_path: Optional[Path] = None
    dedup_tag: Optional[Tuple[str, str]] = None
    summary: str = ""
    allow_unpaired: bool = False


class TelegramBotService:
    """Nöbetçi resmi Telegram Bot API servisi (long polling + kuyruklu bildirimler)."""

    def __init__(
        self,
        *,
        data_dir: Path,
        recordings_dir: Path,
        store: EventStore,
        enabled: bool = False,
        bot_token: Optional[str] = None,
        allowed_user_ids: Iterable[int] = (),
        allowed_chat_ids: Iterable[int] = (),
        allow_groups: bool = False,
        poll_interval: float = 2.0,
        poll_timeout_seconds: int = 20,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        pir_notify: bool = True,
        yolo_notify: bool = True,
        pir_photo: bool = False,
        yolo_photo: bool = True,
        min_send_interval: float = DEFAULT_MIN_SEND_INTERVAL,
        pipeline_fn: Optional[Callable[[], Any]] = None,
        pir_fn: Optional[Callable[[], Any]] = None,
        alarm_fn: Optional[Callable[[], Any]] = None,
        camera_endpoint_fn: Optional[Callable[[], Any]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
        profile_photo_path: Optional[Path] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._recordings_dir = Path(recordings_dir)
        self._store = store
        self._state = TelegramStateStore(self._data_dir / "telegram_state.db")
        self._token_store = TelegramTokenStore(self._data_dir)
        self._profile_photo_path = Path(profile_photo_path) if profile_photo_path else DEFAULT_PROFILE_PHOTO_PATH
        self._clock = clock
        self._sleep = sleep_fn
        self._min_send_interval = max(0.0, float(min_send_interval))
        self._poll_interval = max(0.2, float(poll_interval))
        self._poll_timeout_seconds = max(0, min(50, int(poll_timeout_seconds)))
        self._pipeline_fn = pipeline_fn
        self._pir_fn = pir_fn
        self._alarm_fn = alarm_fn
        self._camera_endpoint_fn = camera_endpoint_fn
        self._client_factory = client_factory or (lambda tok: TelegramBotClient(tok))

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self._queue: "queue.Queue[_OutboundJob]" = queue.Queue(maxsize=MAX_QUEUE_SIZE)

        self._env_enabled = bool(enabled)
        env_tok = (bot_token or "").strip() or None
        file_tok = self._token_store.load()
        if file_tok:
            self._token: Optional[str] = file_tok
            self._token_source: str = "local_file"
        elif env_tok:
            self._token = env_tok
            self._token_source = "env"
        else:
            self._token = None
            self._token_source = "none"

        self._env_allowed_users: Set[int] = {int(x) for x in allowed_user_ids if int(x) > 0}
        self._env_allowed_chats: Set[int] = {int(x) for x in allowed_chat_ids if int(x) > 0}
        self._paired_users: Set[int] = self._load_int_set("paired_user_ids")
        self._paired_chats: Set[int] = self._load_int_set("paired_chat_ids")
        self._allow_groups = bool(allow_groups)  # Varsayilan False: grup sohbetleri reddedilir
        self._allowed_users: Set[int] = set()
        self._allowed_chats: Set[int] = set()
        self._notify_chat_ids: Tuple[int, ...] = ()
        self._recompute_allowed_locked()

        # Yonetici tercihlerini SQLite'tan yukle (yoksa config varsayilanlari)
        self._bot_enabled = self._load_bool("bot_enabled", self._env_enabled)
        self._notifications_enabled = self._load_bool("notifications_enabled", True)
        self._pir_notify = self._load_bool("pir_notify", bool(pir_notify))
        self._yolo_notify = self._load_bool("yolo_notify", bool(yolo_notify))
        self._pir_photo = self._load_bool("pir_photo", bool(pir_photo))
        self._yolo_photo = self._load_bool("yolo_photo", bool(yolo_photo))
        self._cooldown_seconds = self._load_float(
            "cooldown_seconds",
            max(MIN_COOLDOWN_SECONDS, min(MAX_COOLDOWN_SECONDS, float(cooldown_seconds))),
        )

        # Guvenli sahip eslestirme durumu (yalniz bellek + kisa omurlu 6 haneli kod)
        self._pairing_code: Optional[str] = None
        self._pairing_expires_mono: float = 0.0
        self._pairing_expires_at: Optional[str] = None
        self._pending_pairing: Optional[Dict[str, Any]] = None

        # Calisma zamani durumu
        self._client: Optional[Any] = None
        self._connection_state: str = "disabled"  # disabled|not_configured|connecting|connected|error
        self._bot_name: Optional[str] = None
        self._bot_username: Optional[str] = None
        self._last_profile_sync: Optional[Dict[str, Any]] = None
        self._last_error: Optional[str] = None
        self._last_poll_ok_at: Optional[str] = None
        self._last_notification_at: Optional[str] = None
        self._last_notification_summary: Optional[str] = None
        self._last_notification_error: Optional[str] = None
        self._sent_count = 0
        self._failed_count = 0
        self._rejected_unauthorized_count = 0
        self._dropped_queue_count = 0
        self._last_send_mono = 0.0
        self._last_pir_notify_mono: Optional[float] = None
        self._last_yolo_notify_mono: Optional[float] = None

        self._refresh_client_state_locked()

    # ---------- tercih ve eslestirme kaliciligi ----------
    def _load_int_set(self, key: str) -> Set[int]:
        raw = self._state.get_kv(key)
        if not raw:
            return set()
        try:
            items = json.loads(raw)
            if isinstance(items, list):
                return {int(x) for x in items if int(x) > 0}
        except (ValueError, TypeError):
            pass
        return set()

    def _save_int_set(self, key: str, values: Set[int]) -> None:
        self._state.set_kv(key, json.dumps(sorted(int(x) for x in values if int(x) > 0)))

    def _recompute_allowed_locked(self) -> None:
        self._allowed_users = set(self._env_allowed_users) | set(self._paired_users)
        self._allowed_chats = set(self._env_allowed_chats) | set(self._paired_chats)
        self._notify_chat_ids = tuple(sorted(self._allowed_chats or self._allowed_users))

    def _is_pairing_active_locked(self) -> bool:
        if not self._pairing_code:
            return False
        if self._clock() >= self._pairing_expires_mono:
            self._pairing_code = None
            self._pairing_expires_at = None
            self._pending_pairing = None
            return False
        return True

    def _load_bool(self, key: str, default: bool) -> bool:
        raw = self._state.get_kv(f"pref:{key}")
        if raw is None:
            return default
        return raw == "1"

    def _save_bool(self, key: str, value: bool) -> None:
        self._state.set_kv(f"pref:{key}", "1" if value else "0")

    def _load_float(self, key: str, default: float) -> float:
        raw = self._state.get_kv(f"pref:{key}")
        if raw is None:
            return default
        try:
            v = float(raw)
            return max(MIN_COOLDOWN_SECONDS, min(MAX_COOLDOWN_SECONDS, v))
        except ValueError:
            return default

    def _save_float(self, key: str, value: float) -> None:
        self._state.set_kv(f"pref:{key}", f"{float(value):.2f}")

    def _is_configured_locked(self) -> bool:
        return bool(self._token) and bool(self._allowed_users) and bool(self._notify_chat_ids)

    def _refresh_client_state_locked(self) -> None:
        if not self._bot_enabled:
            self._client = None
            self._connection_state = "disabled"
            self._last_error = None
            return
        if not self._token:
            self._client = None
            self._connection_state = "not_configured"
            self._last_error = "Bot token yerel gizli yapılandırmada tanımlı değil."
            return
        if self._client is None:
            try:
                self._client = self._client_factory(self._token)
                self._connection_state = "connecting" if self._allowed_users else "not_configured"
                self._last_error = None if self._allowed_users else "Sahip Telegram hesabı henüz eşleştirilmedi."
            except TelegramApiError as exc:
                self._client = None
                self._connection_state = "error"
                self._last_error = exc.message
        elif not self._allowed_users:
            if self._connection_state != "connected":
                self._connection_state = "not_configured"
            self._last_error = "Sahip Telegram hesabı henüz eşleştirilmedi."

    # ---------- yasam dongusu ----------
    def start(self) -> None:
        with self._lock:
            if self._threads:
                return
            self._stop.clear()
            self._refresh_client_state_locked()
            sender = threading.Thread(target=self._sender_loop, name="vg-tg-sender", daemon=True)
            poller = threading.Thread(target=self._poll_loop, name="vg-tg-poller", daemon=True)
            sender.start()
            poller.start()
            self._threads = [sender, poller]

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in list(self._threads):
            t.join(timeout)
        with self._lock:
            self._threads.clear()

    def rotate_token(self, new_token: Optional[str]) -> Dict[str, Any]:
        """Calisma zamaninda guvenli token rotasyonu veya token temizleme (eski token hemen duser)."""
        clean = (new_token or "").strip() or None
        with self._lock:
            self._token = clean
            self._token_source = "local_file" if clean else "none"
            self._client = None
            self._bot_name = None
            self._bot_username = None
            self._refresh_client_state_locked()
        return self.status()

    def save_bot_token(
        self,
        new_token: str,
        *,
        auto_enable: bool = True,
        sync_profile: bool = True,
    ) -> Dict[str, Any]:
        """BotFather HTTP API Token'ini getMe ile dogrular, yerel gizli dosyaya kaydeder ve profili esitler."""
        try:
            clean = validate_token_format(new_token)
        except ValueError as exc:
            raise TelegramError("invalid_token_format", str(exc), 400) from None

        try:
            probe = self._client_factory(clean)
            me = probe.get_me()
        except TelegramApiError as exc:
            msg = (
                "Telegram bot token doğrulanamadı (geçersiz veya iptal edilmiş token)."
                if exc.auth_error
                else f"Telegram API bağlantı hatası: {exc.message}"
            )
            raise TelegramError(exc.code or "invalid_token", msg, 400 if exc.auth_error else 502) from None
        except Exception as exc:  # noqa: BLE001
            raise TelegramError("telegram_error", f"Token doğrulanamadı: {type(exc).__name__}", 502) from None

        try:
            self._token_store.save(clean)
        except OSError as exc:
            raise TelegramError("storage_error", f"Token yerel dosyaya kaydedilemedi: {type(exc).__name__}", 500) from None

        with self._lock:
            self._token = clean
            self._token_source = "local_file"
            self._client = probe
            self._bot_name = str(me.get("first_name") or BOT_DISPLAY_NAME)
            self._bot_username = str(me.get("username") or self._bot_name)
            if auto_enable:
                self._bot_enabled = True
                self._save_bool("bot_enabled", True)
            self._connection_state = "connected"
            self._last_error = None if self._allowed_users else "Sahip Telegram hesabı henüz eşleştirilmedi."
            self._last_poll_ok_at = _utc_iso()

        if sync_profile:
            try:
                self.sync_bot_profile(include_photo=True)
            except TelegramError:
                pass
        return self.status()

    def clear_bot_token(self) -> Dict[str, Any]:
        """Yerel gizli dosyadaki bot token'ini siler ve botu devre disi birakir."""
        self._token_store.clear()
        with self._lock:
            self._token = None
            self._token_source = "none"
            self._client = None
            self._bot_name = None
            self._bot_username = None
            self._pairing_code = None
            self._pairing_expires_at = None
            self._pending_pairing = None
            self._bot_enabled = False
            self._save_bool("bot_enabled", False)
            self._connection_state = "disabled"
            self._last_error = None
        return self.status()

    def sync_bot_profile(self, *, include_photo: bool = True) -> Dict[str, Any]:
        """Resmi Telegram Bot API uzerinden ad, aciklama, kisa aciklama, 9 komut, menu butonu ve profil fotografini esitler."""
        with self._lock:
            if not self._token:
                raise TelegramError("missing_token", "Önce geçerli bir BotFather token kaydedin.", 400)
            client = self._client or self._client_factory(self._token)
            self._client = client

        results: Dict[str, Any] = {
            "synced_at": _utc_iso(),
            "name": False,
            "description": False,
            "short_description": False,
            "commands": False,
            "menu_button": False,
            "profile_photo": False,
            "profile_photo_manual_required": False,
            "errors": [],
        }

        def _call(label: str, fn: Callable[[], Any]) -> bool:
            try:
                fn()
                return True
            except TelegramApiError as exc:
                results["errors"].append(f"{label}: {exc.message}")
                return False
            except Exception as exc:  # noqa: BLE001
                results["errors"].append(f"{label}: {type(exc).__name__}")
                return False

        if hasattr(client, "get_me"):
            try:
                me = client.get_me()
                if isinstance(me, dict):
                    with self._lock:
                        self._bot_name = str(me.get("first_name") or BOT_DISPLAY_NAME)
                        self._bot_username = str(me.get("username") or self._bot_name)
                        self._connection_state = "connected"
                        self._last_poll_ok_at = _utc_iso()
            except Exception:  # noqa: BLE001
                pass

        if hasattr(client, "set_my_name"):
            ok_def = _call("setMyName", lambda: client.set_my_name(BOT_DISPLAY_NAME))
            _call("setMyName(tr)", lambda: client.set_my_name(BOT_DISPLAY_NAME, language_code="tr"))
            results["name"] = ok_def
            if ok_def:
                with self._lock:
                    self._bot_name = BOT_DISPLAY_NAME

        if hasattr(client, "set_my_description"):
            ok_def = _call("setMyDescription", lambda: client.set_my_description(BOT_DESCRIPTION_TR))
            _call("setMyDescription(tr)", lambda: client.set_my_description(BOT_DESCRIPTION_TR, language_code="tr"))
            results["description"] = ok_def

        if hasattr(client, "set_my_short_description"):
            ok_def = _call("setMyShortDescription", lambda: client.set_my_short_description(BOT_SHORT_DESCRIPTION_TR))
            _call("setMyShortDescription(tr)", lambda: client.set_my_short_description(BOT_SHORT_DESCRIPTION_TR, language_code="tr"))
            results["short_description"] = ok_def

        if hasattr(client, "set_my_commands"):
            cmds = list(BOT_COMMANDS_TR)
            ok_def = _call("setMyCommands", lambda: client.set_my_commands(cmds))
            _call("setMyCommands(tr)", lambda: client.set_my_commands(cmds, language_code="tr"))
            results["commands"] = ok_def

        if hasattr(client, "set_chat_menu_button"):
            results["menu_button"] = _call("setChatMenuButton", lambda: client.set_chat_menu_button({"type": "commands"}))

        if include_photo:
            if hasattr(client, "set_my_profile_photo") and self._profile_photo_path.is_file():
                try:
                    jpeg_bytes = self._profile_photo_path.read_bytes()
                    results["profile_photo"] = _call(
                        "setMyProfilePhoto",
                        lambda: client.set_my_profile_photo(jpeg_bytes, filename="nobetci_profile.jpg"),
                    )
                except OSError as exc:
                    results["errors"].append(f"profile_photo_read: {type(exc).__name__}")
            if not results["profile_photo"]:
                results["profile_photo_manual_required"] = True

        with self._lock:
            self._last_profile_sync = results
        return results

    # ---------- guvenli sahip eslestirme ----------
    def start_pairing(self) -> Dict[str, Any]:
        """5 dakikalik tek kullanimlik 6 haneli sahip eslestirme penceresi acar."""
        with self._lock:
            if not self._token:
                raise TelegramError("missing_token", "Eşleştirme için önce BotFather token kaydedin.", 400)
            if not self._bot_enabled:
                self._bot_enabled = True
                self._save_bool("bot_enabled", True)
                self._refresh_client_state_locked()
            code = f"{secrets.randbelow(900000) + 100000:06d}"
            self._pairing_code = code
            self._pairing_expires_mono = self._clock() + PAIRING_TTL_SECONDS
            self._pairing_expires_at = (
                datetime.now(timezone.utc) + timedelta(seconds=PAIRING_TTL_SECONDS)
            ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            self._pending_pairing = None
        return self.status()

    def approve_pairing(self, user_id: int, chat_id: Optional[int] = None) -> Dict[str, Any]:
        """Yerel yonetici onayi ile bekleyen sahip hesabini kalici olarak yetkilendirir."""
        with self._lock:
            if not self._is_pairing_active_locked() or not self._pending_pairing:
                raise TelegramError("no_pending_pairing", "Onay bekleyen aktif bir eşleştirme isteği yok.", 404)
            pend = self._pending_pairing
            if int(pend["user_id"]) != int(user_id):
                raise TelegramError("pairing_mismatch", "Bekleyen kullanıcı kimliği uyuşmuyor.", 400)
            if chat_id is not None and int(pend["chat_id"]) != int(chat_id):
                raise TelegramError("pairing_mismatch", "Bekleyen sohbet kimliği uyuşmuyor.", 400)
            if not pend.get("code_matched"):
                raise TelegramError(
                    "code_not_matched",
                    "Kullanıcı henüz geçerli 6 haneli eşleştirme kodunu /start <kod> ile göndermedi.",
                    400,
                )
            uid = int(pend["user_id"])
            cid = int(pend["chat_id"])
            self._paired_users.add(uid)
            self._paired_chats.add(cid)
            self._save_int_set("paired_user_ids", self._paired_users)
            self._save_int_set("paired_chat_ids", self._paired_chats)
            self._recompute_allowed_locked()
            self._pairing_code = None
            self._pairing_expires_at = None
            self._pending_pairing = None
            if self._last_error and "eşleştirilmedi" in self._last_error.lower():
                self._last_error = None
            self._refresh_client_state_locked()

        self._enqueue(
            _OutboundJob(
                kind="text",
                chat_ids=(cid,),
                text="🛡️ Nöbetçi sahip hesabı başarıyla eşleştirildi.\nArtık tüm komutları kullanabilirsiniz. Komut listesi için /yardim yazın.",
                summary="eslestirme:onaylandi",
            )
        )
        return self.status()

    def reject_pairing(self) -> Dict[str, Any]:
        """Aktif eslestirme penceresini ve bekleyen istegi iptal eder."""
        with self._lock:
            self._pairing_code = None
            self._pairing_expires_at = None
            self._pending_pairing = None
        return self.status()

    def revoke_pairing(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        """Yerel panelden eslestirilmis sahip hesabini (veya tumunu) kaldirir."""
        with self._lock:
            if user_id is None:
                self._paired_users.clear()
                self._paired_chats.clear()
            else:
                uid = int(user_id)
                self._paired_users.discard(uid)
                self._paired_chats.discard(uid)
            self._save_int_set("paired_user_ids", self._paired_users)
            self._save_int_set("paired_chat_ids", self._paired_chats)
            self._recompute_allowed_locked()
            self._refresh_client_state_locked()
        return self.status()

    def disable_bot(self) -> Dict[str, Any]:
        return self.configure(bot_enabled=False)

    # ---------- yetki denetimi (siki user_id + private chat_id) ----------
    def _authorize_message(self, msg: Dict[str, Any]) -> Tuple[bool, Optional[int], Optional[int], str]:
        """Gelen Telegram mesajini dogrular. Kullanici adi ASLA yetki icin kullanilmaz."""
        if not isinstance(msg, dict):
            return False, None, None, "invalid_message"
        frm = msg.get("from")
        chat = msg.get("chat")
        if not isinstance(frm, dict) or not isinstance(chat, dict):
            return False, None, None, "missing_sender_or_chat"
        if frm.get("is_bot") is True:
            return False, None, None, "bot_sender_rejected"
        try:
            user_id = int(frm.get("id"))
            chat_id = int(chat.get("id"))
        except (TypeError, ValueError):
            return False, None, None, "non_numeric_id"
        chat_type = str(chat.get("type") or "").strip().lower()
        if chat_type != "private" or chat_id < 0:
            if not self._allow_groups:
                return False, user_id, chat_id, "group_chat_rejected"
        with self._lock:
            user_ok = user_id in self._allowed_users
            chat_ok = (chat_id in self._allowed_chats) if self._allowed_chats else (chat_id in self._allowed_users)
        if not (user_ok and chat_ok):
            return False, user_id, chat_id, "unauthorized_user"
        return True, user_id, chat_id, ""

    # ---------- uzun yoklama (outbound long polling) ----------
    def poll_once(self) -> int:
        """Tek bir outbound long polling turu calistirir; islenen update sayisini dondurur."""
        with self._lock:
            can_poll = self._bot_enabled and bool(self._token) and (
                self._is_configured_locked() or self._is_pairing_active_locked()
            )
            if not can_poll:
                return 0
            client = self._client
            if client is None:
                self._refresh_client_state_locked()
                client = self._client
            if client is None:
                return 0

        try:
            if self._bot_username is None:
                me = client.get_me()
                with self._lock:
                    self._bot_name = str(me.get("first_name") or BOT_DISPLAY_NAME)
                    self._bot_username = str(me.get("username") or self._bot_name)
                    self._connection_state = "connected"
                    self._last_error = None if self._allowed_users else "Sahip Telegram hesabı henüz eşleştirilmedi."
                    self._last_poll_ok_at = _utc_iso()

            last_uid = self._state.get_last_update_id()
            offset = (last_uid + 1) if last_uid is not None else None
            updates = client.get_updates(offset=offset, timeout_seconds=self._poll_timeout_seconds)
            with self._lock:
                self._connection_state = "connected"
                self._last_error = None if self._allowed_users else "Sahip Telegram hesabı henüz eşleştirilmedi."
                self._last_poll_ok_at = _utc_iso()
        except TelegramApiError as exc:
            with self._lock:
                self._connection_state = "error"
                self._last_error = exc.message
                if exc.auth_error:
                    self._bot_username = None
            log.warning("Telegram yoklama hatasi (%s): %s", exc.code, exc.message)
            return 0
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._connection_state = "error"
                self._last_error = f"Beklenmeyen Telegram hatasi: {type(exc).__name__}"
            log.warning("Telegram yoklama istisnasi: %s", type(exc).__name__)
            return 0

        processed = 0
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            uid = upd.get("update_id")
            if isinstance(uid, int):
                prev = self._state.get_last_update_id()
                if prev is not None and uid <= prev:
                    continue
                self._state.set_last_update_id(uid)
            processed += 1
            msg = upd.get("message")
            if isinstance(msg, dict):
                self.handle_incoming_message(msg)
        return processed

    def _poll_loop(self) -> None:
        backoff = self._poll_interval
        while not self._stop.is_set():
            with self._lock:
                active = self._bot_enabled and bool(self._token) and (
                    self._is_configured_locked() or self._is_pairing_active_locked()
                )
            if not active:
                self._stop.wait(1.0)
                continue
            self.poll_once()
            with self._lock:
                err_state = self._connection_state == "error"
            if err_state:
                backoff = min(30.0, max(self._poll_interval, backoff * 1.8))
                self._stop.wait(backoff)
            else:
                backoff = self._poll_interval
                self._stop.wait(0.2)

    # ---------- komut isleme ----------
    def _handle_pairing_attempt(self, msg: Dict[str, Any], user_id: int, chat_id: int) -> Optional[str]:
        """Aktif eslestirme penceresinde ozel sohbetten gelen /start istegini beklemeye alir (otomatik yetki VERMEZ)."""
        raw_text = msg.get("text")
        if not isinstance(raw_text, str):
            return None
        m = _CMD_RE.match(raw_text.strip()[:128])
        if not m or m.group(1).lower() != "start":
            return None
        arg = (m.group(2) or "").strip()
        frm = msg.get("from") or {}
        first_name = str(frm.get("first_name") or "").strip()[:64]
        last_name = str(frm.get("last_name") or "").strip()[:64]
        full_name = f"{first_name} {last_name}".strip() or "Telegram Kullanıcısı"
        username = str(frm.get("username") or "").strip()[:64] or None

        with self._lock:
            if not self._is_pairing_active_locked():
                return None
            code_matched = bool(self._pairing_code) and secrets.compare_digest(arg, self._pairing_code)
            self._pending_pairing = {
                "user_id": int(user_id),
                "chat_id": int(chat_id),
                "display_name": full_name,
                "username": username,
                "code_matched": code_matched,
                "requested_at": _utc_iso(),
            }

        if code_matched:
            reply = (
                "🛡️ Eşleştirme kodunuz doğrulandı.\n"
                "Lütfen Nöbetçi yerel yönetici panelindeki 'Eşleştirmeyi Onayla' butonuna tıklayın."
            )
        else:
            reply = (
                "Eşleştirme isteğiniz alındı.\n"
                "Güvenlik gereği Nöbetçi yerel yönetici panelinde gösterilen 6 haneli kodu "
                "/start <kod> şeklinde gönderin ve ardından panelden onaylayın."
            )
        self._enqueue(
            _OutboundJob(
                kind="text",
                chat_ids=(chat_id,),
                text=reply,
                summary="eslestirme:istek",
                allow_unpaired=True,
            )
        )
        return reply

    def handle_incoming_message(self, msg: Dict[str, Any]) -> Optional[str]:
        """Gelen Telegram mesajini yetkilendirir, guvenilmeyen girisi temizler ve komutu calistirir."""
        ok, user_id, chat_id, reason = self._authorize_message(msg)
        if not ok:
            if reason == "unauthorized_user" and user_id is not None and chat_id is not None:
                with self._lock:
                    pairing_open = self._is_pairing_active_locked()
                if pairing_open:
                    paired_reply = self._handle_pairing_attempt(msg, user_id, chat_id)
                    if paired_reply is not None:
                        return paired_reply
            with self._lock:
                self._rejected_unauthorized_count += 1
            log.warning("Yetkisiz Telegram mesaji reddedildi (neden=%s, user_id=%s)", reason, user_id)
            return None

        raw_text = msg.get("text")
        if not isinstance(raw_text, str):
            reply = "Yalnızca metin komutları desteklenir. Komut listesi için /yardim yazın."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:metin_degil"))
            return reply

        text = raw_text.strip()[:256]
        m = _CMD_RE.match(text)
        if not m:
            reply = "Geçersiz komut. Kullanılabilir komutları görmek için /yardim yazın."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:gecersiz"))
            return reply

        cmd = m.group(1).lower()
        arg = (m.group(2) or "").strip()

        if cmd == "start":
            reply = self._cmd_start()
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/start"))
            return reply
        if cmd in ("yardim", "help"):
            reply = self._cmd_help()
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/yardim"))
            return reply
        if cmd == "durum":
            reply = self._cmd_status()
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/durum"))
            return reply
        if cmd == "foto":
            return self._cmd_photo(chat_id)
        if cmd == "sonolaylar":
            reply = self._cmd_recent_events()
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/sonolaylar"))
            return reply
        if cmd == "kayitlar":
            reply = self._cmd_recordings()
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/kayitlar"))
            return reply
        if cmd == "video":
            return self._cmd_video(chat_id, arg)
        if cmd == "bildirim_ac":
            self.configure(notifications_enabled=True)
            reply = "Otomatik Telegram bildirimleri AÇILDI."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/bildirim_ac"))
            return reply
        if cmd == "bildirim_kapat":
            self.configure(notifications_enabled=False)
            reply = "Otomatik Telegram bildirimleri KAPATILDI. Komutlarla manuel sorgulama yapmaya devam edebilirsiniz."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/bildirim_kapat"))
            return reply

        reply = f"Tanınmayan komut: /{cmd}\nKullanılabilir komutlar için /yardim yazın."
        self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary=f"komut:bilinmeyen:{cmd}"))
        return reply

    def _cmd_start(self) -> str:
        return (
            "🛡️ Nöbetçi'ye Hoş Geldiniz\n\n"
            "Yapay zekâ destekli güvenlik sisteminiz Telegram üzerinden kontrol edilmeye hazır.\n\n"
            "📷 Kameranızın durumunu kontrol edebilir, anlık fotoğraf alabilir ve güvenlik olaylarını görüntüleyebilirsiniz.\n\n"
            "Kullanılabilir komutlar için /yardim yazın."
        )

    def _cmd_help(self) -> str:
        lines = ["🛡️ Nöbetçi Telegram Komutları:"]
        for c in BOT_COMMANDS_TR:
            suffix = " [klip_id]" if c["command"] == "video" else ""
            lines.append(f"/{c['command']}{suffix} — {c['description']}")
        return "\n".join(lines)

    def _cmd_status(self) -> str:
        pipe = self._pipeline_fn() if self._pipeline_fn else None
        pst = pipe.status() if pipe is not None else {}
        cam = pst.get("camera") or {}
        det = pst.get("detection") or {}
        rec = pst.get("recording") or {}

        cam_ok = bool(cam.get("connected"))
        cam_line = "Bağlı" if cam_ok else f"Çevrimdışı ({cam.get('state') or 'bilinmiyor'})"

        det_state = "Hazır" if det.get("enabled") else str(det.get("state") or "bilinmiyor")
        persons = int(pst.get("person_count") or 0)
        fps = float(pst.get("fps") or 0.0)

        pir_svc = self._pir_fn() if self._pir_fn else None
        pir_st = pir_svc.status() if pir_svc is not None else {}
        pir_label = str(pir_st.get("state") or "kapalı")

        rec_label = "Kayıt sürüyor" if rec.get("active") else ("Hazır" if rec.get("enabled") else "Kapalı")
        with self._lock:
            notif_line = "Açık" if self._notifications_enabled else "Kapalı"
            cd = int(round(self._cooldown_seconds))

        recent = self._store.list_events(limit=1, offset=0)
        if recent:
            ev = recent[0]
            last_ev_line = f"#{ev['id']} · {_fmt_local_time(ev.get('detected_at'))}"
        else:
            last_ev_line = "Henüz olay yok"

        return (
            "🛡️ Nöbetçi Sistem Durumu\n"
            f"• Kamera: {cam_line}\n"
            f"• YOLO Algılama: {det_state} (Kadrajda: {persons} kişi · {fps:.1f} FPS)\n"
            f"• PIR Sensörü: {pir_label}\n"
            f"• Video Kayıt: {rec_label}\n"
            f"• Otomatik Bildirimler: {notif_line} (Bekleme: {cd} sn)\n"
            f"• Son Olay: {last_ev_line}\n"
            f"• Toplam Kayıtlı Olay: {self._store.count_total()}"
        )

    def _cmd_photo(self, chat_id: int) -> str:
        pipe = self._pipeline_fn() if self._pipeline_fn else None
        if pipe is None:
            reply = "Kamera servisi şu an aktif değil."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/foto:servis_yok"))
            return reply
        st = pipe.status()
        cam = st.get("camera") or {}
        if not cam.get("connected"):
            reply = "Kamera şu an çevrimdışı; anlık fotoğraf alınamıyor."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/foto:cevrimdisi"))
            return reply
        _, jpeg = pipe.wait_for_frame(-1, timeout=0.5)
        if not jpeg or jpeg[:2] != b"\xff\xd8":
            reply = "Kameradan geçerli anlık kare alınamadı; lütfen biraz sonra tekrar deneyin."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/foto:kare_yok"))
            return reply
        caption = f"Nöbetçi Anlık Görüntü · {_fmt_local_time(None)} · Kadrajda {int(st.get('person_count') or 0)} kişi"
        self._enqueue(
            _OutboundJob(
                kind="photo",
                chat_ids=(chat_id,),
                text=caption,
                photo_bytes=jpeg,
                photo_filename="nobetci_anlik.jpg",
                summary="komut:/foto",
            )
        )
        return caption

    def _cmd_recent_events(self) -> str:
        events = self._store.list_events(limit=5, offset=0)
        if not events:
            return "Henüz kayıtlı güvenlik olayı bulunmuyor."
        lines = ["Son 5 Nöbetçi Olayı:"]
        for ev in events:
            et = ev.get("event_type")
            if et == MANUAL_3MP:
                kind = "Manuel 3 MP"
            elif et == PIR_MOTION:
                kind = "PIR Hareket"
            else:
                kind = f"{ev.get('person_count', 0)} kişi (%{int(round(float(ev.get('confidence') or 0) * 100))})"
            vid = "Video var" if int(ev.get("playable_clip_count") or 0) > 0 else "Fotoğraf"
            lines.append(f"• #{ev['id']} · {_fmt_local_time(ev.get('detected_at'))} · {kind} · {vid}")
        return "\n".join(lines)

    def _cmd_recordings(self) -> str:
        clips = [
            c for c in self._store.list_clips(limit=20, offset=0)
            if c.get("video_path") and c.get("verified") and c.get("status") in PLAYABLE_STATUSES
        ][:5]
        if not clips:
            return "Oynatılabilir video kaydı bulunamadı."
        lines = ["Son Video Kayıtları:"]
        for c in clips:
            dur = float(c.get("duration_seconds") or 0.0)
            lines.append(
                f"• Klip #{c['id']} (Olay #{c['event_id']}) · {_fmt_local_time(c.get('start_time'))} · {dur:.1f} sn · {_fmt_bytes(c.get('file_size'))}"
            )
        lines.append("\nİzlemek için: /video <klip_id> (ör. /video " + str(clips[0]["id"]) + ")")
        return "\n".join(lines)

    def _cmd_video(self, chat_id: int, arg: str) -> str:
        clip = None
        if arg:
            clean = arg.lstrip("#").strip()
            if not clean.isdigit():
                reply = "Geçersiz klip numarası. Örnek kullanım: /video 12"
                self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/video:gecersiz_id"))
                return reply
            clip = self._store.get_clip(int(clean))
            if clip is None:
                reply = f"Klip #{clean} bulunamadı. Mevcut kayıtlar için /kayitlar yazın."
                self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/video:bulunamadi"))
                return reply
        else:
            playable = [
                c for c in self._store.list_clips(limit=20, offset=0)
                if c.get("video_path") and c.get("verified") and c.get("status") in PLAYABLE_STATUSES
            ]
            if not playable:
                reply = "Gönderilebilecek doğrulanmış video kaydı bulunamadı."
                self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/video:yok"))
                return reply
            clip = playable[0]

        if not (clip.get("video_path") and clip.get("verified") and clip.get("status") in PLAYABLE_STATUSES):
            reply = f"Klip #{clip['id']} henüz tamamlanmadı veya oynatılabilir durumda değil."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/video:hazir_degil"))
            return reply

        path = resolve_safe_path(self._recordings_dir, str(clip["video_path"]))
        if path is None or path.parent.name != "videos" or path.suffix.lower() not in (".mp4", ".avi"):
            reply = f"Klip #{clip['id']} için izinli video dosyası diskte bulunamadı."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/video:dosya_yok"))
            return reply

        if path.stat().st_size > MAX_VIDEO_BYTES:
            reply = f"Klip #{clip['id']} Telegram 50 MB boyut sınırını aştığı için gönderilemedi ({_fmt_bytes(path.stat().st_size)})."
            self._enqueue(_OutboundJob(kind="text", chat_ids=(chat_id,), text=reply, summary="komut:/video:cok_buyuk"))
            return reply

        dur = float(clip.get("duration_seconds") or 0.0)
        caption = f"Nöbetçi Video · Klip #{clip['id']} (Olay #{clip['event_id']}) · {_fmt_local_time(clip.get('start_time'))} · {dur:.1f} sn"
        self._enqueue(
            _OutboundJob(
                kind="video",
                chat_ids=(chat_id,),
                text=caption,
                video_path=path,
                summary=f"komut:/video:{clip['id']}",
            )
        )
        return caption

    # ---------- otomatik PIR ve YOLO bildirimleri ----------
    def notify_pir_event(
        self,
        *,
        pir_event_id: int,
        camera_name: str,
        detected_at_iso: Optional[str] = None,
        pir_state: str = "motion",
        alarm_active: bool = False,
        is_test: bool = False,
        ignore_cooldown: bool = False,
    ) -> bool:
        """Gercek (veya acikca TEST isaretli sentetik) PIR hareket olayi icin Telegram bildirimi kuyruğa alir."""
        with self._lock:
            if not self._bot_enabled or not self._is_configured_locked():
                return False
            if not is_test and (not self._notifications_enabled or not self._pir_notify):
                return False
            now = self._clock()
            if not ignore_cooldown and not is_test and self._last_pir_notify_mono is not None:
                if (now - self._last_pir_notify_mono) < self._cooldown_seconds:
                    return False
            dedup_kind = "pir_test" if is_test else "pir"
            dedup_key = str(int(pir_event_id))
            if not is_test and not self._state.mark_sent(dedup_kind, dedup_key):
                return False
            if not is_test:
                self._last_pir_notify_mono = now
            chat_ids = self._notify_chat_ids
            want_photo = bool(self._pir_photo)

        header = "[TEST — SENTETİK PIR OLAYI]\n" if is_test else ""
        alarm_label = "aktif" if alarm_active else "pasif"
        cam_label = camera_name or "Ana Kamera"
        text = (
            f"{header}🚨 NÖBETÇİ — HAREKET ALGILANDI\n\n"
            f"Kamera: {cam_label}\n"
            f"Sensör: PIR ({pir_state})\n"
            f"Saat: {_fmt_local_time(detected_at_iso)}\n"
            f"Olay: PIR #{pir_event_id}\n"
            f"Alarm: {alarm_label}\n\n"
            "Not: PIR kızılötesi hareketi algılar; tek başına insan algılandığı anlamına gelmez."
        )

        jpeg: Optional[bytes] = None
        if want_photo and self._pipeline_fn is not None:
            try:
                pipe = self._pipeline_fn()
                if pipe is not None and (pipe.status().get("camera") or {}).get("connected"):
                    _, raw = pipe.wait_for_frame(-1, timeout=0.3)
                    if raw and raw[:2] == b"\xff\xd8" and len(raw) <= MAX_PHOTO_BYTES:
                        jpeg = raw
            except Exception:  # noqa: BLE001
                jpeg = None

        job = _OutboundJob(
            kind="photo" if jpeg else "text",
            chat_ids=chat_ids,
            text=text,
            photo_bytes=jpeg,
            photo_filename=f"pir_{pir_event_id}.jpg",
            dedup_tag=None if is_test else (dedup_kind, dedup_key),
            summary=f"{'test_' if is_test else ''}pir:#{pir_event_id}",
        )
        return self._enqueue(job)

    def notify_yolo_event(
        self,
        *,
        event_id: int,
        person_count: int,
        confidence: float,
        camera_name: str,
        detected_at_iso: Optional[str] = None,
        photo_rel_path: Optional[str] = None,
        photo_bytes: Optional[bytes] = None,
    ) -> bool:
        """YOLO insan algilama olayi olustugunda yinelenmeden Telegram bildirimi kuyruğa alir."""
        with self._lock:
            if not self._bot_enabled or not self._is_configured_locked():
                return False
            if not self._notifications_enabled or not self._yolo_notify:
                return False
            now = self._clock()
            if self._last_yolo_notify_mono is not None and (now - self._last_yolo_notify_mono) < self._cooldown_seconds:
                return False
            dedup_key = str(int(event_id))
            if not self._state.mark_sent("yolo", dedup_key):
                return False
            self._last_yolo_notify_mono = now
            chat_ids = self._notify_chat_ids
            want_photo = bool(self._yolo_photo)

        pct_conf = int(round(max(0.0, min(1.0, float(confidence))) * 100))
        text = (
            "👤 NÖBETÇİ — YOLO İnsan Algılandı\n\n"
            f"📍 Kamera: {camera_name or 'Ana Kamera'}\n"
            f"👥 Kişi Sayısı: {int(person_count)}\n"
            f"🎯 Güven Oranı: %{pct_conf}\n"
            f"🕒 Saat: {_fmt_local_time(detected_at_iso)}\n"
            f"🆔 Olay: #{event_id}"
        )

        jpeg: Optional[bytes] = None
        if want_photo:
            if photo_bytes and photo_bytes[:2] == b"\xff\xd8" and len(photo_bytes) <= MAX_PHOTO_BYTES:
                jpeg = photo_bytes
            elif photo_rel_path:
                safe = resolve_safe_path(self._recordings_dir, photo_rel_path)
                if safe is not None and safe.is_file():
                    try:
                        raw = safe.read_bytes()
                        if raw[:2] == b"\xff\xd8" and len(raw) <= MAX_PHOTO_BYTES:
                            jpeg = raw
                    except OSError:
                        jpeg = None

        job = _OutboundJob(
            kind="photo" if jpeg else "text",
            chat_ids=chat_ids,
            text=text,
            photo_bytes=jpeg,
            photo_filename=f"yolo_event_{event_id}.jpg",
            dedup_tag=("yolo", dedup_key),
            summary=f"yolo:#{event_id}",
        )
        return self._enqueue(job)

    # ---------- kuyruk ve gonderim is parcacigi ----------
    def _enqueue(self, job: _OutboundJob) -> bool:
        try:
            self._queue.put_nowait(job)
            return True
        except queue.Full:
            with self._lock:
                self._dropped_queue_count += 1
                self._last_notification_error = "Bildirim kuyruğu dolu; en yeni mesaj atlandı."
            if job.dedup_tag:
                self._state.unmark_sent(*job.dedup_tag)
            return False

    def _deliver_job(self, job: _OutboundJob) -> Tuple[bool, Optional[str]]:
        with self._lock:
            ready = self._is_configured_locked() or (job.allow_unpaired and bool(self._token))
            if not self._bot_enabled or not ready:
                return False, "Telegram botu kapalı veya yapılandırılmamış."
            client = self._client
            if client is None:
                self._refresh_client_state_locked()
                client = self._client
            if client is None:
                return False, self._last_error or "Telegram istemcisi hazır değil."

        last_err: Optional[str] = None
        all_ok = True
        for cid in job.chat_ids:
            sent_chat = False
            for attempt in range(MAX_SEND_RETRIES):
                if self._stop.is_set():
                    return False, "Servis durduruluyor"
                # Hiz sinirlamasi (rate limit)
                with self._lock:
                    wait = self._min_send_interval - (self._clock() - self._last_send_mono)
                if wait > 0:
                    self._sleep(wait)
                try:
                    if job.kind == "photo" and job.photo_bytes:
                        try:
                            client.send_photo(cid, job.photo_bytes, caption=job.text, filename=job.photo_filename)
                        except TelegramApiError as photo_exc:
                            # Fotograf gonderimi basarisizsa (ornek gecici medya hatasi) metin olarak dene
                            if photo_exc.auth_error:
                                raise
                            log.warning("Telegram foto gonderimi basarisiz (%s); metin olarak deneniyor", photo_exc.code)
                            client.send_message(cid, job.text + "\n(Not: Fotoğraf eki gönderilemedi.)")
                    elif job.kind == "video" and job.video_path is not None:
                        client.send_video(cid, job.video_path, caption=job.text)
                    else:
                        client.send_message(cid, job.text)
                    with self._lock:
                        self._last_send_mono = self._clock()
                        self._connection_state = "connected"
                        self._last_error = None
                    sent_chat = True
                    break
                except TelegramApiError as exc:
                    last_err = exc.message
                    with self._lock:
                        self._connection_state = "error"
                        self._last_error = exc.message
                    if exc.auth_error or exc.status_code in (400, 403):
                        break  # kalici hata -> tekrar deneme
                    delay = exc.retry_after if exc.retry_after else (1.0 * (2 ** attempt))
                    if attempt + 1 < MAX_SEND_RETRIES:
                        self._sleep(min(15.0, float(delay)))
                except Exception as exc:  # noqa: BLE001
                    last_err = f"Telegram gonderim hatasi: {type(exc).__name__}"
                    if attempt + 1 < MAX_SEND_RETRIES:
                        self._sleep(1.0 * (2 ** attempt))
            if not sent_chat:
                all_ok = False
                # Video gonderimi basarisizsa kullaniciya anlasilir metin bildirimi dene
                if job.kind == "video" and last_err:
                    try:
                        client.send_message(cid, f"Video gönderilemedi: {last_err}")
                    except Exception:  # noqa: BLE001
                        pass

        with self._lock:
            if all_ok:
                self._sent_count += 1
                self._last_notification_at = _utc_iso()
                self._last_notification_summary = job.summary or job.kind
                self._last_notification_error = None
            else:
                self._failed_count += 1
                self._last_notification_error = last_err or "Telegram mesajı gönderilemedi"
                if job.dedup_tag:
                    self._state.unmark_sent(*job.dedup_tag)
        return all_ok, last_err

    def flush_queue_once(self) -> int:
        """Testlerde kuyruktaki tum bekleyen isleri deterministik olarak isler."""
        count = 0
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._deliver_job(job)
                count += 1
            finally:
                self._queue.task_done()
        return count

    def _sender_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=0.3)
            except queue.Empty:
                continue
            try:
                self._deliver_job(job)
            except Exception:  # noqa: BLE001 - kamera/YOLO asla etkilenmez
                log.exception("Telegram bildirim iscisi hatasi")
            finally:
                self._queue.task_done()

    # ---------- yonetici paneli islemleri ----------
    def send_test_notification(self, *, kind: str = "test") -> Dict[str, Any]:
        with self._lock:
            if not self._bot_enabled:
                raise TelegramError("bot_disabled", "Telegram botu şu an devre dışı. Önce botu etkinleştirin.", 409)
            if not self._is_configured_locked():
                raise TelegramError(
                    "not_configured",
                    self._last_error or "Telegram bot token veya yetkili kullanıcı kimliği yapılandırılmamış.",
                    400,
                )
            chat_ids = self._notify_chat_ids

        if kind == "synthetic_pir":
            text = (
                "[TEST — SENTETİK PIR OLAYI]\n"
                "PIR Hareket Algılandı (Simülasyon)\n"
                "• Kamera: Nöbetçi (Sentetik Test)\n"
                f"• Algılama Saati: {_fmt_local_time(None)}\n"
                "• Olay Kimliği: PIR-TEST\n"
                "• PIR Sensör Durumu: motion (sentetik — gerçek donanım değil)"
            )
            summary = "test:sentetik_pir"
        else:
            text = (
                "[TEST BİLDİRİMİ] Nöbetçi Telegram bağlantısı çalışıyor.\n"
                f"• Zaman: {_fmt_local_time(None)}\n"
                "• Bu mesaj yönetici panelinden elle tetiklendi."
            )
            summary = "test:baglanti"

        ok, err_msg = self._deliver_job(_OutboundJob(kind="text", chat_ids=chat_ids, text=text, summary=summary))
        if not ok:
            raise TelegramError("send_failed", err_msg or "Test bildirimi gönderilemedi", 502)
        return self.status()

    def configure(
        self,
        *,
        bot_enabled: Optional[bool] = None,
        notifications_enabled: Optional[bool] = None,
        pir_notify: Optional[bool] = None,
        yolo_notify: Optional[bool] = None,
        pir_photo: Optional[bool] = None,
        yolo_photo: Optional[bool] = None,
        cooldown_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if cooldown_seconds is not None:
                v = float(cooldown_seconds)
                if not (MIN_COOLDOWN_SECONDS <= v <= MAX_COOLDOWN_SECONDS):
                    raise TelegramError(
                        "invalid_cooldown",
                        f"Bekleme süresi {int(MIN_COOLDOWN_SECONDS)} ile {int(MAX_COOLDOWN_SECONDS)} saniye arasında olmalıdır.",
                        400,
                    )
                self._cooldown_seconds = v
                self._save_float("cooldown_seconds", v)
            if bot_enabled is not None:
                self._bot_enabled = bool(bot_enabled)
                self._save_bool("bot_enabled", self._bot_enabled)
                self._refresh_client_state_locked()
            if notifications_enabled is not None:
                self._notifications_enabled = bool(notifications_enabled)
                self._save_bool("notifications_enabled", self._notifications_enabled)
            if pir_notify is not None:
                self._pir_notify = bool(pir_notify)
                self._save_bool("pir_notify", self._pir_notify)
            if yolo_notify is not None:
                self._yolo_notify = bool(yolo_notify)
                self._save_bool("yolo_notify", self._yolo_notify)
            if pir_photo is not None:
                self._pir_photo = bool(pir_photo)
                self._save_bool("pir_photo", self._pir_photo)
            if yolo_photo is not None:
                self._yolo_photo = bool(yolo_photo)
                self._save_bool("yolo_photo", self._yolo_photo)
        return self.status()

    def status(self) -> Dict[str, Any]:
        """Hicbir token veya gizli deger icermeyen yonetici durum ozeti."""
        with self._lock:
            pairing_active = self._is_pairing_active_locked()
            return {
                "bot_enabled": self._bot_enabled,
                "configured": self._is_configured_locked(),
                "token_configured": bool(self._token),
                "token_source": self._token_source,
                "connection_state": self._connection_state,
                "connected": self._connection_state == "connected",
                "bot_name": self._bot_name or BOT_DISPLAY_NAME,
                "bot_username": self._bot_username,
                "authorized_user_count": len(self._allowed_users),
                "authorized_chat_count": len(self._notify_chat_ids),
                "paired_user_ids": sorted(self._paired_users),
                "env_user_count": len(self._env_allowed_users),
                "allow_groups": self._allow_groups,
                "mode": "outbound_long_polling",
                "notifications_enabled": self._notifications_enabled,
                "pir_notify": self._pir_notify,
                "yolo_notify": self._yolo_notify,
                "pir_photo": self._pir_photo,
                "yolo_photo": self._yolo_photo,
                "cooldown_seconds": round(self._cooldown_seconds, 1),
                "last_poll_ok_at": self._last_poll_ok_at,
                "last_notification_at": self._last_notification_at,
                "last_notification_summary": self._last_notification_summary,
                "last_notification_error": self._last_notification_error,
                "last_error": self._last_error,
                "last_profile_sync": self._last_profile_sync,
                "profile_photo_ready": self._profile_photo_path.is_file(),
                "pairing": {
                    "active": pairing_active,
                    "code": self._pairing_code if pairing_active else None,
                    "expires_at": self._pairing_expires_at if pairing_active else None,
                    "pending": dict(self._pending_pairing) if (pairing_active and self._pending_pairing) else None,
                },
                "sent_count": self._sent_count,
                "failed_count": self._failed_count,
                "rejected_unauthorized_count": self._rejected_unauthorized_count,
                "queue_size": self._queue.qsize(),
                "dropped_queue_count": self._dropped_queue_count,
                "privacy_notice": PRIVACY_NOTICE_TR,
            }
