"""Ortam degiskenlerinden okunan, dogrulanmis yapilandirma."""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """Gecersiz yapilandirma degeri."""


def _bool(raw: str) -> bool:
    v = raw.strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off"}:
        return False
    raise ValueError(raw)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Config:
    host: str = "127.0.0.1"
    port: int = 5000
    camera_index: int = 0
    frame_width: int = 640
    frame_height: int = 480
    process_fps: float = 10.0
    conf_threshold: float = 0.50
    imgsz: int = 416
    photo_cooldown: float = 15.0
    model_path: Path = ROOT_DIR / "models" / "yolo11n.pt"
    device: str = "cpu"  # cpu | cuda | auto
    reconnect_interval: float = 3.0
    data_dir: Path = ROOT_DIR / "data"
    # --- Phase 1B: olay bazli video kaydi ---
    video_enabled: bool = True  # False -> Phase 1A davranisi (yalniz foto + cooldown)
    pre_event_seconds: float = 5.0
    post_event_seconds: float = 15.0
    min_event_confidence: float = 0.50
    merge_window_seconds: float = 10.0
    max_event_seconds: float = 180.0
    video_fps: float = 15.0
    buffer_max_mb: float = 420.0
    writer_queue_seconds: float = 4.0
    max_storage_gb: float = 5.0
    min_free_gb: float = 2.0
    # --- Phase 1C: kimlik dogrulama, LAN/HTTPS ---
    auth_required: bool = True  # False yalnizca loopback + LAN kapaliyken izinli
    lan_mode: bool = False  # varsayilan KAPALI; acik ise TLS + kimlik dogrulama + acik IP zorunlu
    tls_cert: Optional[Path] = None
    tls_key: Optional[Path] = None
    allowed_hosts: Tuple[str, ...] = ()
    session_idle_minutes: int = 480
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    # --- Phase 1D: ters vekil (Tailscale Serve) + Waitress ---
    behind_proxy: bool = False  # True: yalniz loopback'e baglanir, HTTPS'i yerel vekil (Tailscale Serve) saglar
    threads: int = 16  # Waitress is parcacigi; her acik MJPEG baglantisi bir parcacik tutar
    max_streams: int = 4  # ayni anda en fazla bu kadar canli akis (parcacik tukenmesini onler)
    stream_jpeg_quality: int = 80  # MJPEG JPEG kalitesi (50-95)

    # --- Phase 2A: kamera kaynagi secimi ---
    camera_source: str = "webcam"  # webcam | esp32
    esp32_url: Optional[str] = None  # ornek http://192.168.1.50:81/stream (yalniz yerel ag)
    esp32_token: Optional[str] = field(default=None, repr=False)  # firmware ile paylasilan anahtar; asla loglanmaz
    # --- Phase 2I/2J: geri alinabilir renk duzeltme ve kalici OV5640 lenc=0 ---
    color_correction: str = "off"  # off | grayworld | spatial_wb | spatial_wb_soft
    esp32_disable_lenc: bool = True  # baglanti/yeniden baglantida /sensor?lenc=0 uygula (0 ile kapatilir)
    # --- Phase 3A: PIR hareket sensoru + Buzzer alarm yazilim altyapisi ---
    pir_enabled: bool = True
    pir_gpio: int = 13  # AI-Thinker ESP32-CAM guvenli serbest pin (OV5640/PSRAM/boot cakismaz)
    pir_warmup_seconds: float = 30.0
    pir_debounce_ms: int = 150
    pir_cooldown_seconds: float = 5.0
    pir_record_enabled: bool = True  # PIR hareketinde on-kayitli video kaydi
    pir_pre_event_seconds: float = 10.0  # PIR hareketinden onceki 10 sn ara bellekten eklenir
    pir_post_event_seconds: float = 1.0  # PIR hareketi kesilince kayit hizla tamamlanir
    esp32_telemetry_port: int = 82  # /stream'i (port 81) bloke etmeyen ayri telemetri/kontrol portu
    esp32_telemetry_poll_seconds: float = 3.0
    buzzer_hardware_enabled: bool = False  # Phase 3B donanim dogrulamasina kadar kesinlikle KAPALI
    buzzer_gpio: int = 14  # Aday pin (Phase 3B surucu devresi ile dogrulanacak)
    buzzer_duration_seconds: float = 2.0
    buzzer_max_duration_seconds: float = 15.0
    buzzer_cooldown_seconds: float = 15.0
    # --- Phase 3E: Resmi Telegram Bot API (outbound long polling, varsayilan KAPALI) ---
    telegram_enabled: bool = False
    telegram_bot_token: Optional[str] = field(default=None, repr=False)  # asla loglanmaz/raporlanmaz
    telegram_allowed_user_ids: Tuple[int, ...] = ()
    telegram_allowed_chat_ids: Tuple[int, ...] = ()
    telegram_poll_interval: float = 2.0
    telegram_cooldown_seconds: float = 30.0
    telegram_pir_notify: bool = True
    telegram_yolo_notify: bool = True
    telegram_pir_photo: bool = False  # varsayilan KAPALI (Phase 3E gereksinimi)
    telegram_yolo_photo: bool = True

    @property
    def secure_cookies(self) -> bool:
        """Tarayici HTTPS gorur: dogrudan TLS ya da guvenilir yerel vekil (Tailscale Serve)."""
        return self.tls_enabled or self.behind_proxy

    @property
    def tls_enabled(self) -> bool:
        return self.tls_cert is not None and self.tls_key is not None

    @property
    def trusted_hosts(self) -> Tuple[str, ...]:
        hosts = ["127.0.0.1", "localhost", "[::1]"]  # vekil modunda ts.net adi allowed_hosts ile eklenir
        if not _is_loopback(self.host):
            hosts.append(self.host)
        hosts.extend(self.allowed_hosts)
        return tuple(dict.fromkeys(hosts))

    @property
    def recordings_dir(self) -> Path:
        return self.data_dir / "recordings"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "visionguard.db"

    def __post_init__(self) -> None:
        loopback = _is_loopback(self.host)
        if not loopback:
            if not self.lan_mode:
                raise ConfigError(
                    f"Host '{self.host}' yerel degil. Varsayilan olarak yalnizca 127.0.0.1 / localhost / ::1 "
                    "desteklenir; LAN icin VG_LAN_MODE=1 + TLS + kimlik dogrulama gerekir (bkz. README).")
            try:
                if ipaddress.ip_address(self.host).is_unspecified:
                    raise ConfigError("LAN modunda 0.0.0.0/:: yerine bilgisayarin belirli LAN IP'sini yazin")
            except ValueError:
                raise ConfigError("LAN modunda VG_HOST bir IP adresi olmali (ornek 192.168.1.20)") from None
            if not self.tls_enabled:
                raise ConfigError("LAN modu duz HTTP ile acilmaz: VG_TLS_CERT ve VG_TLS_KEY zorunlu")
            if not self.auth_required:
                raise ConfigError("LAN modunda kimlik dogrulama kapatilamaz")
        elif self.lan_mode:
            raise ConfigError("VG_LAN_MODE=1 icin VG_HOST olarak LAN IP'si verin (loopback LAN degildir)")
        if self.behind_proxy:
            if not loopback:
                raise ConfigError("VG_BEHIND_PROXY=1 yalniz loopback'e baglanir (vekil yerel makinede calisir)")
            if self.lan_mode or self.tls_enabled:
                raise ConfigError("VG_BEHIND_PROXY=1 ile VG_LAN_MODE/TLS birlikte kullanilmaz (HTTPS'i vekil saglar)")
            if not self.auth_required:
                raise ConfigError("Vekil (uzaktan erisim) modunda kimlik dogrulama kapatilamaz")
            if not self.allowed_hosts:
                raise ConfigError("VG_BEHIND_PROXY=1 icin VG_ALLOWED_HOSTS'a Tailscale adresini yazin "
                                  "(ornek pc-adi.tailnet-adi.ts.net)")
        if (self.tls_cert is None) != (self.tls_key is None):
            raise ConfigError("VG_TLS_CERT ve VG_TLS_KEY birlikte verilmeli")
        if self.tls_enabled and not (Path(self.tls_cert).is_file() and Path(self.tls_key).is_file()):
            raise ConfigError("TLS sertifika/anahtar dosyasi bulunamadi")
        if self.session_idle_minutes < 1 or self.login_max_failures < 1 or self.login_lockout_minutes < 1:
            raise ConfigError("oturum/giris sinirlandirma degerleri en az 1 olmali")
        if not (1 <= self.port <= 65535):
            raise ConfigError("port 1-65535 araliginda olmali")
        if self.camera_source not in {"webcam", "esp32"}:
            raise ConfigError("camera_source webcam veya esp32 olmali")
        from .camera.color_correction import COLOR_CORRECTION_MODES
        if self.color_correction not in COLOR_CORRECTION_MODES:
            raise ConfigError(f"color_correction gecersiz ({self.color_correction!r}); izinli: {', '.join(COLOR_CORRECTION_MODES)}")
        if self.camera_source == "esp32":
            if not self.esp32_url:
                raise ConfigError("VG_CAMERA_SOURCE=esp32 icin VG_ESP32_URL gerekli (ornek http://192.168.1.50:81/stream)")
            from .camera.base import CameraError
            from .camera.esp32 import validate_local_url
            try:
                validate_local_url(self.esp32_url)
            except CameraError as exc:
                raise ConfigError(str(exc)) from None
        if self.camera_index < 0:
            raise ConfigError("camera_index negatif olamaz")
        if self.frame_width < 160 or self.frame_height < 120:
            raise ConfigError("frame boyutu en az 160x120 olmali")
        if not (0.0 < self.conf_threshold <= 1.0):
            raise ConfigError("conf_threshold (0, 1] araliginda olmali")
        if self.photo_cooldown < 0:
            raise ConfigError("photo_cooldown negatif olamaz")
        if not (0.5 <= self.process_fps <= 60):
            raise ConfigError("process_fps 0.5-60 araliginda olmali")
        if self.imgsz < 32 or self.imgsz % 32 != 0:
            raise ConfigError("imgsz 32'nin pozitif kati olmali")
        if self.device not in {"cpu", "cuda", "auto"}:
            raise ConfigError("device cpu, cuda veya auto olmali")
        if self.reconnect_interval <= 0:
            raise ConfigError("reconnect_interval pozitif olmali")
        if self.pre_event_seconds < 0 or self.post_event_seconds < 0 or self.merge_window_seconds < 0:
            raise ConfigError("pre/post/merge sureleri negatif olamaz")
        if not (0.0 < self.min_event_confidence <= 1.0):
            raise ConfigError("min_event_confidence (0, 1] araliginda olmali")
        if self.max_event_seconds < 5:
            raise ConfigError("max_event_seconds en az 5 olmali")
        if not (1 <= self.video_fps <= 60):
            raise ConfigError("video_fps 1-60 araliginda olmali")
        if self.buffer_max_mb < 8 or self.writer_queue_seconds <= 0:
            raise ConfigError("buffer_max_mb >= 8 ve writer_queue_seconds > 0 olmali")
        if not (2 <= self.threads <= 64) or not (1 <= self.max_streams <= self.threads - 2):
            raise ConfigError("threads 2-64 olmali ve 1 <= max_streams <= threads-2 (API icin bos parcacik kalmali)")
        if not (50 <= self.stream_jpeg_quality <= 95):
            raise ConfigError("stream_jpeg_quality 50-95 araliginda olmali")
        if self.max_storage_gb <= 0 or self.min_free_gb < 0:
            raise ConfigError("max_storage_gb > 0 ve min_free_gb >= 0 olmali")
        from .sensors.gpio_policy import validate_aux_gpios
        gpio_err = validate_aux_gpios(
            self.pir_gpio,
            self.buzzer_gpio,
            pir_enabled=self.pir_enabled,
            buzzer_enabled=self.buzzer_hardware_enabled,
        )
        if gpio_err:
            raise ConfigError(gpio_err)
        if not (1 <= self.esp32_telemetry_port <= 65535):
            raise ConfigError("esp32_telemetry_port 1-65535 araliginda olmali")
        if self.esp32_telemetry_poll_seconds < 0.5 or self.esp32_telemetry_poll_seconds > 60:
            raise ConfigError("esp32_telemetry_poll_seconds 0.5-60 araliginda olmali")
        if self.pir_warmup_seconds < 0 or self.pir_debounce_ms < 0 or self.pir_cooldown_seconds < 0:
            raise ConfigError("PIR sureleri negatif olamaz")
        if not (1.0 <= self.buzzer_max_duration_seconds <= 30.0):
            raise ConfigError("buzzer_max_duration_seconds 1-30 araliginda olmali")
        if not (1.0 <= self.buzzer_duration_seconds <= self.buzzer_max_duration_seconds):
            raise ConfigError("buzzer_duration_seconds 1 ile buzzer_max_duration_seconds araliginda olmali")
        if not (0.0 <= self.buzzer_cooldown_seconds <= 600.0):
            raise ConfigError("buzzer_cooldown_seconds 0-600 araliginda olmali")
        if self.telegram_poll_interval < 0.2 or self.telegram_poll_interval > 60.0:
            raise ConfigError("telegram_poll_interval 0.2-60 araliginda olmali")
        if not (5.0 <= self.telegram_cooldown_seconds <= 3600.0):
            raise ConfigError("telegram_cooldown_seconds 5-3600 araliginda olmali")
        if any(uid <= 0 for uid in self.telegram_allowed_user_ids):
            raise ConfigError("VG_TELEGRAM_ALLOWED_USER_IDS yalnizca pozitif sayisal kullanici kimlikleri icermelidir")
        if any(cid <= 0 for cid in self.telegram_allowed_chat_ids):
            raise ConfigError("VG_TELEGRAM_ALLOWED_CHAT_IDS yalnizca pozitif ozel sohbet kimlikleri icermelidir (grup sohbetleri reddedilir)")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        def get(key: str, cast, default):
            raw = env.get(f"VG_{key}")
            if raw is None or raw == "":
                return default
            try:
                return cast(raw)
            except ValueError as exc:
                raise ConfigError(f"VG_{key} gecersiz deger: {raw!r}") from exc

        d = cls()

        def path(p: str) -> Path:
            q = Path(p)
            return q if q.is_absolute() else ROOT_DIR / q

        def int_list(raw: str) -> Tuple[int, ...]:
            items = []
            for part in raw.split(","):
                s = part.strip()
                if not s:
                    continue
                try:
                    items.append(int(s))
                except ValueError:
                    raise ValueError(f"sayisal ID gerekli (kullanici adi kabul edilmez): {s!r}") from None
            return tuple(dict.fromkeys(items))

        return cls(
            host=get("HOST", str, d.host),
            port=get("PORT", int, d.port),
            camera_index=get("CAMERA_INDEX", int, d.camera_index),
            frame_width=get("FRAME_WIDTH", int, d.frame_width),
            frame_height=get("FRAME_HEIGHT", int, d.frame_height),
            process_fps=get("PROCESS_FPS", float, d.process_fps),
            conf_threshold=get("CONF_THRESHOLD", float, d.conf_threshold),
            imgsz=get("IMGSZ", int, d.imgsz),
            photo_cooldown=get("PHOTO_COOLDOWN", float, d.photo_cooldown),
            model_path=get("MODEL_PATH", path, d.model_path),
            device=get("DEVICE", str, d.device).lower(),
            reconnect_interval=get("RECONNECT_INTERVAL", float, d.reconnect_interval),
            data_dir=get("DATA_DIR", path, d.data_dir),
            video_enabled=get("VIDEO_ENABLED", _bool, d.video_enabled),
            pre_event_seconds=get("PRE_EVENT_SECONDS", float, d.pre_event_seconds),
            post_event_seconds=get("POST_EVENT_SECONDS", float, d.post_event_seconds),
            min_event_confidence=get("MIN_EVENT_CONFIDENCE", float, d.min_event_confidence),
            merge_window_seconds=get("MERGE_WINDOW_SECONDS", float, d.merge_window_seconds),
            max_event_seconds=get("MAX_EVENT_SECONDS", float, d.max_event_seconds),
            video_fps=get("VIDEO_FPS", float, d.video_fps),
            buffer_max_mb=get("BUFFER_MAX_MB", float, d.buffer_max_mb),
            writer_queue_seconds=get("WRITER_QUEUE_SECONDS", float, d.writer_queue_seconds),
            max_storage_gb=get("MAX_STORAGE_GB", float, d.max_storage_gb),
            min_free_gb=get("MIN_FREE_GB", float, d.min_free_gb),
            auth_required=get("AUTH_REQUIRED", _bool, d.auth_required),
            lan_mode=get("LAN_MODE", _bool, d.lan_mode),
            tls_cert=get("TLS_CERT", path, d.tls_cert),
            tls_key=get("TLS_KEY", path, d.tls_key),
            allowed_hosts=get("ALLOWED_HOSTS", lambda s: tuple(h.strip() for h in s.split(",") if h.strip()), ()),
            session_idle_minutes=get("SESSION_IDLE_MINUTES", int, d.session_idle_minutes),
            login_max_failures=get("LOGIN_MAX_FAILURES", int, d.login_max_failures),
            login_lockout_minutes=get("LOGIN_LOCKOUT_MINUTES", int, d.login_lockout_minutes),
            behind_proxy=get("BEHIND_PROXY", _bool, d.behind_proxy),
            camera_source=get("CAMERA_SOURCE", lambda x: x.strip().lower(), d.camera_source),
            esp32_url=get("ESP32_URL", str, d.esp32_url),
            esp32_token=get("ESP32_TOKEN", str, d.esp32_token),
            color_correction=get("COLOR_CORRECTION", lambda x: x.strip().lower(), d.color_correction),
            esp32_disable_lenc=get("ESP32_DISABLE_LENC", _bool, d.esp32_disable_lenc),
            pir_enabled=get("PIR_ENABLED", _bool, d.pir_enabled),
            pir_gpio=get("PIR_GPIO", int, d.pir_gpio),
            pir_warmup_seconds=get("PIR_WARMUP_SECONDS", float, d.pir_warmup_seconds),
            pir_debounce_ms=get("PIR_DEBOUNCE_MS", int, d.pir_debounce_ms),
            pir_cooldown_seconds=get("PIR_COOLDOWN_SECONDS", float, d.pir_cooldown_seconds),
            pir_record_enabled=get("PIR_RECORD_ENABLED", _bool, d.pir_record_enabled),
            pir_pre_event_seconds=get("PIR_PRE_EVENT_SECONDS", float, d.pir_pre_event_seconds),
            pir_post_event_seconds=get("PIR_POST_EVENT_SECONDS", float, d.pir_post_event_seconds),
            esp32_telemetry_port=get("ESP32_TELEMETRY_PORT", int, d.esp32_telemetry_port),
            esp32_telemetry_poll_seconds=get("ESP32_TELEMETRY_POLL_SECONDS", float, d.esp32_telemetry_poll_seconds),
            buzzer_hardware_enabled=get("BUZZER_HARDWARE_ENABLED", _bool, d.buzzer_hardware_enabled),
            buzzer_gpio=get("BUZZER_GPIO", int, d.buzzer_gpio),
            buzzer_duration_seconds=get("BUZZER_DURATION_SECONDS", float, d.buzzer_duration_seconds),
            buzzer_max_duration_seconds=get("BUZZER_MAX_DURATION_SECONDS", float, d.buzzer_max_duration_seconds),
            buzzer_cooldown_seconds=get("BUZZER_COOLDOWN_SECONDS", float, d.buzzer_cooldown_seconds),
            telegram_enabled=get("TELEGRAM_ENABLED", _bool, d.telegram_enabled),
            telegram_bot_token=get("TELEGRAM_BOT_TOKEN", str, d.telegram_bot_token),
            telegram_allowed_user_ids=get("TELEGRAM_ALLOWED_USER_IDS", int_list, ()),
            telegram_allowed_chat_ids=get("TELEGRAM_ALLOWED_CHAT_IDS", int_list, ()),
            telegram_poll_interval=get("TELEGRAM_POLL_INTERVAL", float, d.telegram_poll_interval),
            telegram_cooldown_seconds=get("TELEGRAM_COOLDOWN_SECONDS", float, d.telegram_cooldown_seconds),
            telegram_pir_notify=get("TELEGRAM_PIR_NOTIFY", _bool, d.telegram_pir_notify),
            telegram_yolo_notify=get("TELEGRAM_YOLO_NOTIFY", _bool, d.telegram_yolo_notify),
            telegram_pir_photo=get("TELEGRAM_PIR_PHOTO", _bool, d.telegram_pir_photo),
            telegram_yolo_photo=get("TELEGRAM_YOLO_PHOTO", _bool, d.telegram_yolo_photo),
            threads=get("THREADS", int, d.threads),
            max_streams=get("MAX_STREAMS", int, d.max_streams),
            stream_jpeg_quality=get("STREAM_JPEG_QUALITY", int, d.stream_jpeg_quality),
        )
