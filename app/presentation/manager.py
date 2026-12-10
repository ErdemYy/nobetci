"""Phase 3C: Guvenli Sunum Modu yoneticisi (misafir oturumu, sureli erisim, QR hazirlik ve demo verileri).

Guvenlik ilkeleri:
  1. Kalici public erisim YOK: Sunucu her baslatildiginda Sunum Modu KAPALI baslar.
  2. Misafir oturumu yonetici oturumundan kesinlikle ayridir (ayri `vg_guest` imzali cerezi, salt okunur).
  3. Mevcut olaylar otomatik acilmaz: yalnizca yoneticinin acikca sectigi `selected_event_ids` gorunur.
  4. Canli kamera varsayilan olarak misafire KAPALIDIR (`allow_live_camera=False`); acikca izin verilmedikce
     veya kamera cevrimdisiysa belirgin "DEMO / ORNEK VERI" etiketiyle kontrollu demo goruntusu sunulur.
  5. Gercek ve dogrulanmis erisim adresi (yerel LAN veya kullanicinin acikca onayladigi HTTPS tuneli)
     olmadan calisiyormus gibi gorunen sahte QR kod URETILMEZ (`qr_ready=False`).
  6. Duz HTTP uzerinden herkese acik internet/tunel adresi KESINLIKLE reddedilir (yalniz `https://`).
  7. PIR ve buzzer gercek zamanli dogrulanmis donanim gibi gosterilmez (yazilim hazir / test planli).
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import cv2
import numpy as np
from itsdangerous import BadSignature, URLSafeSerializer

MIN_DURATION_MINUTES = 5
MAX_DURATION_MINUTES = 180
DEFAULT_DURATION_MINUTES = 30
MIN_MAX_GUESTS = 1
MAX_MAX_GUESTS = 10
DEFAULT_MAX_GUESTS = 3
MAX_SELECTED_EVENTS = 12
GUEST_IDLE_SECONDS = 300.0  # 5 dk istek gelmeyen misafir yuvasi temizlenir

ACCESS_MODES = ("none", "local_lan", "https_tunnel")

# Kamera cevrimdisiyken veya canli kamera gizliyken gosterilen kontrollu demo olaylari (acikca isaretli)
DEMO_SAMPLE_EVENTS: Tuple[Dict[str, Any], ...] = (
    {
        "id": -1,
        "is_demo": True,
        "badge": "Demo / Örnek Veri",
        "title": "Örnek Olay #1 — İnsan Algılama (Demo)",
        "event_type": "person",
        "person_count": 1,
        "confidence": 0.91,
        "duration_seconds": 14.2,
        "resolution": "640×480",
        "summary": "YOLO11n kişi tespiti ve otomatik H.264 olay kaydı akışını gösteren kontrollü örnek kayıt.",
        "photo_url": "/api/present/demo-photo/1",
        "has_video": False,
        "is_manual_3mp": False,
    },
    {
        "id": -2,
        "is_demo": True,
        "badge": "Demo / Örnek Veri",
        "title": "Örnek Olay #2 — 3 MP Yüksek Çözünürlüklü Çekim (Demo)",
        "event_type": "manual_3mp",
        "person_count": 0,
        "confidence": 0.0,
        "duration_seconds": None,
        "resolution": "2048×1536",
        "summary": "OV5640 3 MP QXGA çekim + spatial_wb_soft renk düzeltme hattını temsil eden örnek kayıt.",
        "photo_url": "/api/present/demo-photo/2",
        "has_video": False,
        "is_manual_3mp": True,
    },
    {
        "id": -3,
        "is_demo": True,
        "badge": "Demo / Örnek Veri",
        "title": "Örnek Olay #3 — Çoklu Kişi Algılama (Demo)",
        "event_type": "person",
        "person_count": 2,
        "confidence": 0.87,
        "duration_seconds": 21.6,
        "resolution": "640×480",
        "summary": "Pre-event + post-event tampon birleştirme mimarisini gösteren kontrollü örnek kayıt.",
        "photo_url": "/api/present/demo-photo/3",
        "has_video": False,
        "is_manual_3mp": False,
    },
)


class PresentationError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _is_private_lan_host(host: str) -> bool:
    if not host:
        return False
    low = host.lower()
    if low in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return False
    if low.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (ip.is_private or ip.is_link_local) and not ip.is_loopback and not ip.is_unspecified
    except ValueError:
        return False


def validate_public_base_url(access_mode: str, raw_url: str, *, confirmed: bool, loopback_only: bool) -> Tuple[str, bool, Optional[str]]:
    """Erisim moduna gore taban URL'yi dogrular.

    Donus: (temiz_base_url, qr_ready, qr_block_reason)
    """
    mode = (access_mode or "none").strip().lower()
    if mode not in ACCESS_MODES:
        raise PresentationError("invalid_access_mode", "Geçersiz erişim modu", 400)

    cleaned = (raw_url or "").strip().rstrip("/")
    if mode == "none":
        return "", False, "QR kod için önce erişim yöntemini (Aynı Yerel Ağ veya Güvenli HTTPS Tüneli) seçip gerçek adresi doğrulayın."

    if not cleaned:
        if mode == "https_tunnel":
            return "", False, "QR kod üretmek için aktif bir HTTPS tünel adresi (https://...) girin ve tüneli başlattığınızı onaylayın."
        return "", False, "QR kod üretmek için aynı yerel ağdaki erişilebilir sunucu adresini girin."

    parts = urlsplit(cleaned)
    scheme = (parts.scheme or "").lower()
    host = parts.hostname or ""
    if parts.username or parts.password or parts.query or parts.fragment:
        raise PresentationError("invalid_url", "Sunum adresinde kullanıcı/parola veya sorgu parametresi bulunmamalıdır", 400)
    if not host:
        raise PresentationError("invalid_url", "Geçerli bir sunucu adresi girin", 400)

    if mode == "https_tunnel":
        if scheme != "https":
            raise PresentationError(
                "https_required",
                "Uzaktan erişim / tünel yalnızca HTTPS (https://) ile kullanılabilir; düz HTTP internete açılamaz",
                400,
            )
        if host.lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
            raise PresentationError("loopback_not_public", "127.0.0.1 / localhost dış telefondan erişilebilir değildir", 400)
        base = f"https://{parts.netloc}{parts.path}".rstrip("/")
        if not confirmed:
            return base, False, "HTTPS tünelinin (Tailscale Funnel veya Cloudflare Tunnel) manuel olarak açık ve erişilebilir olduğunu onaylamadan QR üretilmez."
        return base, True, None

    # mode == "local_lan"
    if scheme not in ("http", "https"):
        raise PresentationError("invalid_scheme", "Yerel ağ adresi http:// veya https:// ile başlamalıdır", 400)
    if not _is_private_lan_host(host):
        raise PresentationError(
            "lan_host_required",
            "Yerel ağ modunda yalnızca özel ağ IP adresi (ör. 192.168.x.x / 10.x.x.x) veya *.local kullanılabilir; 127.0.0.1 telefondan açılamaz",
            400,
        )
    base = f"{scheme}://{parts.netloc}{parts.path}".rstrip("/")
    if loopback_only and not confirmed:
        return (
            base,
            False,
            "Sunucu güvenlik gereği yalnızca 127.0.0.1 (loopback) dinliyor. Yerel ağdan telefon erişimi için önce yerel vekil/LAN erişimini açtığınızı onaylayın.",
        )
    if not confirmed:
        return base, False, "Yerel ağ adresinin aynı Wi-Fi'deki telefondan erişilebilir olduğunu onaylamadan QR üretilmez."
    return base, True, None


def render_demo_jpeg(title: str, subtitle: str, *, width: int = 800, height: int = 450, boxes: int = 1) -> bytes:
    """Belirgin 'DEMO / ORNEK VERI' etiketli sentetik JPEG kare uretir (gercek kamera verisi icermez)."""
    img = np.zeros((height, width, 3), dtype=np.uint8)
    # Koyu Obsidian Glass tonlu arkaplan gradyani
    y_grad = np.linspace(18, 34, height, dtype=np.uint8)[:, None]
    x_grad = np.linspace(10, 26, width, dtype=np.uint8)[None, :]
    img[:, :, 0] = np.clip(y_grad + x_grad, 0, 255)  # B
    img[:, :, 1] = np.clip((y_grad * 0.85).astype(np.uint8) + 8, 0, 255)  # G
    img[:, :, 2] = np.clip((y_grad * 0.72).astype(np.uint8) + 6, 0, 255)  # R

    # Ince izgarali teknik sahne
    for gx in range(40, width, 80):
        cv2.line(img, (gx, 56), (gx, height - 48), (44, 52, 64), 1)
    for gy in range(80, height - 48, 70):
        cv2.line(img, (24, gy), (width - 24, gy), (44, 52, 64), 1)

    # Ustte belirgin DEMO / ORNEK VERI seridi
    cv2.rectangle(img, (0, 0), (width, 46), (38, 128, 224), -1)
    cv2.putText(img, "DEMO / ORNEK VERI  -  GERCEK CANLI GORUNTU DEGIL", (18, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.64, (12, 18, 28), 2, cv2.LINE_AA)

    # Kontrollu sentetik YOLO kutusu ornegi
    if boxes >= 1:
        cv2.rectangle(img, (110, 110), (290, 355), (164, 214, 81), 2)
        cv2.rectangle(img, (110, 84), (290, 110), (164, 214, 81), -1)
        cv2.putText(img, "DEMO person 0.91", (118, 102), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (10, 18, 24), 2, cv2.LINE_AA)
    if boxes >= 2:
        cv2.rectangle(img, (340, 130), (505, 355), (255, 185, 140), 2)
        cv2.rectangle(img, (340, 104), (505, 130), (255, 185, 140), -1)
        cv2.putText(img, "DEMO person 0.87", (348, 122), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (10, 18, 24), 2, cv2.LINE_AA)

    # Alt bilgi bandi
    cv2.rectangle(img, (0, height - 74), (width, height), (14, 20, 28), -1)
    cv2.putText(img, title[:64], (20, height - 42), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (245, 247, 251), 2, cv2.LINE_AA)
    cv2.putText(img, subtitle[:84], (20, height - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (165, 178, 198), 1, cv2.LINE_AA)

    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 86])
    return buf.tobytes() if ok else b""


class PresentationManager:
    """Thread-safe, bellek ici (yeniden baslatmada sifirlanan) guvenli Sunum Modu yoneticisi."""

    def __init__(
        self,
        secret_key: bytes,
        *,
        loopback_only: bool = True,
        default_tunnel_host: Optional[str] = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        derived = hmac.new(secret_key, b"visionguard-guest-presentation-v1", hashlib.sha256).digest()
        self._signer = URLSafeSerializer(derived, salt="vg-guest")
        self._loopback_only = bool(loopback_only)
        self._default_tunnel_host = (default_tunnel_host or "").strip()
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()

        # Varsayilan: her acilista KAPALI
        self._active: bool = False
        self._session_epoch: str = ""
        self._access_token: str = ""
        self._started_at: Optional[datetime] = None
        self._expires_at: Optional[datetime] = None
        self._expires_mono: float = 0.0
        self._duration_minutes: int = DEFAULT_DURATION_MINUTES
        self._max_guests: int = DEFAULT_MAX_GUESTS
        self._selected_event_ids: List[int] = []
        self._allow_live_camera: bool = False
        self._use_demo_fallback: bool = True
        self._access_mode: str = "none"
        self._public_base_url: str = ""
        self._confirmed_access: bool = False
        self._qr_ready: bool = False
        self._qr_block_reason: Optional[str] = (
            "Sunum Modu kapalı. Başlattıktan sonra erişim adresini doğrulayarak QR kod üretebilirsiniz."
        )
        # guest_sid -> last_seen_mono
        self._guests: Dict[str, float] = {}

        # Onbelleklenmis demo gorselleri
        self._demo_live_jpg: bytes = render_demo_jpeg(
            "Nobetci Sunum Modu (Demo / Ornek Veri)",
            "Kamera cevrimdisi veya canli goruntu paylasimi kapali - gercek kamera akisi degil",
            boxes=1,
        )
        self._demo_photos: Dict[int, bytes] = {
            1: render_demo_jpeg("Ornek Olay #1 - YOLO11n Insan Algilama (Demo)", "DEMO / ORNEK VERI - 640x480 - Guven %91", boxes=1),
            2: render_demo_jpeg("Ornek Olay #2 - OV5640 3 MP QXGA Cekim (Demo)", "DEMO / ORNEK VERI - 2048x1536 - spatial_wb_soft", boxes=0),
            3: render_demo_jpeg("Ornek Olay #3 - Coklu Kisi Algilama (Demo)", "DEMO / ORNEK VERI - 2 kisi - pre/post tampon kaydi", boxes=2),
        }

    # ------------------------------------------------------------ ic yardimcilar
    def _expire_if_needed_locked(self) -> None:
        now = self._clock()
        if self._active and now >= self._expires_mono:
            self._deactivate_locked()
        else:
            stale = [sid for sid, ts in self._guests.items() if (now - ts) > GUEST_IDLE_SECONDS]
            for sid in stale:
                self._guests.pop(sid, None)

    def _deactivate_locked(self) -> None:
        self._active = False
        self._session_epoch = ""
        self._access_token = ""
        self._started_at = None
        self._expires_at = None
        self._expires_mono = 0.0
        self._guests.clear()
        self._qr_ready = False
        self._qr_block_reason = "Sunum Modu kapalı; tüm misafir oturumları iptal edildi."

    def _normalize_event_ids(self, raw_ids: Optional[Sequence[Any]]) -> List[int]:
        if raw_ids is None:
            return []
        out: List[int] = []
        seen = set()
        for item in raw_ids:
            if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                raise PresentationError("invalid_event_id", "Seçilen olay kimlikleri pozitif tamsayı olmalıdır", 400)
            if item not in seen:
                seen.add(item)
                out.append(item)
            if len(out) > MAX_SELECTED_EVENTS:
                raise PresentationError(
                    "too_many_events",
                    f"Sunum için en fazla {MAX_SELECTED_EVENTS} olay seçilebilir",
                    400,
                )
        return out

    # ------------------------------------------------------------ yonetici islemleri
    def start(
        self,
        *,
        duration_minutes: int = DEFAULT_DURATION_MINUTES,
        max_guests: int = DEFAULT_MAX_GUESTS,
        selected_event_ids: Optional[Sequence[int]] = None,
        allow_live_camera: bool = False,
        use_demo_fallback: bool = True,
        access_mode: str = "none",
        public_base_url: str = "",
        confirmed_access: bool = False,
    ) -> Dict[str, Any]:
        if isinstance(duration_minutes, bool) or not isinstance(duration_minutes, int):
            raise PresentationError("invalid_duration", "Sunum süresi tamsayı dakika olmalıdır", 400)
        if not (MIN_DURATION_MINUTES <= duration_minutes <= MAX_DURATION_MINUTES):
            raise PresentationError(
                "invalid_duration",
                f"Sunum süresi {MIN_DURATION_MINUTES} ile {MAX_DURATION_MINUTES} dakika arasında olmalıdır",
                400,
            )
        if isinstance(max_guests, bool) or not isinstance(max_guests, int):
            raise PresentationError("invalid_max_guests", "Misafir sınırı tamsayı olmalıdır", 400)
        if not (MIN_MAX_GUESTS <= max_guests <= MAX_MAX_GUESTS):
            raise PresentationError(
                "invalid_max_guests",
                f"Eşzamanlı misafir sınırı {MIN_MAX_GUESTS} ile {MAX_MAX_GUESTS} arasında olmalıdır",
                400,
            )

        clean_ids = self._normalize_event_ids(selected_event_ids)
        base_url, qr_ready, block_reason = validate_public_base_url(
            access_mode,
            public_base_url,
            confirmed=bool(confirmed_access),
            loopback_only=self._loopback_only,
        )

        now_mono = self._clock()
        now_wall = self._wall_clock()
        with self._lock:
            self._active = True
            self._session_epoch = secrets.token_urlsafe(12)
            self._access_token = secrets.token_urlsafe(24)
            self._started_at = now_wall
            self._expires_at = now_wall + timedelta(minutes=duration_minutes)
            self._expires_mono = now_mono + duration_minutes * 60.0
            self._duration_minutes = duration_minutes
            self._max_guests = max_guests
            self._selected_event_ids = clean_ids
            self._allow_live_camera = bool(allow_live_camera)
            self._use_demo_fallback = bool(use_demo_fallback)
            self._access_mode = access_mode.strip().lower()
            self._public_base_url = base_url
            self._confirmed_access = bool(confirmed_access)
            self._qr_ready = qr_ready
            self._qr_block_reason = block_reason
            self._guests.clear()
            return self._admin_status_locked()

    def update(
        self,
        *,
        selected_event_ids: Optional[Sequence[int]] = None,
        allow_live_camera: Optional[bool] = None,
        use_demo_fallback: Optional[bool] = None,
        access_mode: Optional[str] = None,
        public_base_url: Optional[str] = None,
        confirmed_access: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            self._expire_if_needed_locked()
            if not self._active:
                raise PresentationError("not_active", "Sunum Modu şu an aktif değil", 409)
            if selected_event_ids is not None:
                self._selected_event_ids = self._normalize_event_ids(selected_event_ids)
            if allow_live_camera is not None:
                self._allow_live_camera = bool(allow_live_camera)
            if use_demo_fallback is not None:
                self._use_demo_fallback = bool(use_demo_fallback)
            if access_mode is not None or public_base_url is not None or confirmed_access is not None:
                mode = self._access_mode if access_mode is None else access_mode
                raw_url = self._public_base_url if public_base_url is None else public_base_url
                conf = self._confirmed_access if confirmed_access is None else bool(confirmed_access)
                base_url, qr_ready, block_reason = validate_public_base_url(
                    mode, raw_url, confirmed=conf, loopback_only=self._loopback_only
                )
                self._access_mode = mode.strip().lower()
                self._public_base_url = base_url
                self._confirmed_access = conf
                self._qr_ready = qr_ready
                self._qr_block_reason = block_reason
            return self._admin_status_locked()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._deactivate_locked()
            return self._admin_status_locked()

    def revoke_guests(self) -> Dict[str, Any]:
        """Tum aktif misafirleri aninda dusurur ve giris kodunu yeniler (eski QR gecersiz olur)."""
        with self._lock:
            self._expire_if_needed_locked()
            if not self._active:
                raise PresentationError("not_active", "Sunum Modu şu an aktif değil", 409)
            self._session_epoch = secrets.token_urlsafe(12)
            self._access_token = secrets.token_urlsafe(24)
            self._guests.clear()
            return self._admin_status_locked()

    def admin_status(self) -> Dict[str, Any]:
        with self._lock:
            self._expire_if_needed_locked()
            return self._admin_status_locked()

    def _admin_status_locked(self) -> Dict[str, Any]:
        now = self._clock()
        rem = max(0, int(round(self._expires_mono - now))) if self._active else 0
        share_url = (
            f"{self._public_base_url}/present/enter?t={self._access_token}"
            if (self._active and self._qr_ready and self._public_base_url and self._access_token)
            else None
        )
        preview_url = f"/present/enter?t={self._access_token}" if (self._active and self._access_token) else None
        return {
            "active": self._active,
            "duration_minutes": self._duration_minutes,
            "remaining_seconds": rem,
            "started_at": self._started_at.strftime("%Y-%m-%dT%H:%M:%SZ") if self._started_at else None,
            "expires_at": self._expires_at.strftime("%Y-%m-%dT%H:%M:%SZ") if self._expires_at else None,
            "active_guests": len(self._guests),
            "max_guests": self._max_guests,
            "selected_event_ids": list(self._selected_event_ids),
            "allow_live_camera": self._allow_live_camera,
            "use_demo_fallback": self._use_demo_fallback,
            "access_mode": self._access_mode,
            "public_base_url": self._public_base_url,
            "confirmed_access": self._confirmed_access,
            "qr_ready": self._active and self._qr_ready and bool(share_url),
            "qr_block_reason": None if (self._active and self._qr_ready and share_url) else self._qr_block_reason,
            "share_url": share_url,
            "preview_url": preview_url,
            "loopback_only": self._loopback_only,
            "default_tunnel_host": self._default_tunnel_host,
        }

    def qr_target_url(self) -> str:
        with self._lock:
            self._expire_if_needed_locked()
            if not self._active:
                raise PresentationError("not_active", "Sunum Modu aktif değil", 409)
            if not self._qr_ready or not self._public_base_url:
                raise PresentationError(
                    "qr_not_ready",
                    self._qr_block_reason or "Gerçek erişim adresi doğrulanmadan QR kod üretilmez",
                    409,
                )
            return f"{self._public_base_url}/present/enter?t={self._access_token}"

    # ------------------------------------------------------------ misafir oturumu
    def redeem_entry_token(self, token: str) -> str:
        """QR baglantisindaki kisa omurlu belirteci dogrular ve imzali `vg_guest` cerez degeri uretir."""
        sent = (token or "").strip()
        with self._lock:
            self._expire_if_needed_locked()
            if not self._active:
                raise PresentationError("presentation_ended", "Sunum Modu şu an aktif değil veya sona erdi.", 410)
            if not sent or not hmac.compare_digest(sent, self._access_token):
                raise PresentationError("invalid_token", "Sunum bağlantısı geçersiz veya iptal edilmiş.", 403)
            if len(self._guests) >= self._max_guests:
                raise PresentationError(
                    "guest_limit_reached",
                    f"Eşzamanlı misafir sınırına ({self._max_guests}) ulaşıldı.",
                    429,
                )
            sid = secrets.token_urlsafe(16)
            self._guests[sid] = self._clock()
            return self._signer.dumps({"sid": sid, "ep": self._session_epoch})

    def validate_guest_cookie(self, cookie_val: Optional[str]) -> Optional[Dict[str, Any]]:
        """`vg_guest` cerezini dogrular; gecerliyse misafir baglamini, degilse None dondurur."""
        if not cookie_val:
            return None
        try:
            payload = self._signer.loads(cookie_val)
        except BadSignature:
            return None
        if not isinstance(payload, dict):
            return None
        sid = str(payload.get("sid") or "")
        ep = str(payload.get("ep") or "")
        with self._lock:
            self._expire_if_needed_locked()
            if not self._active or not ep or not hmac.compare_digest(ep, self._session_epoch):
                return None
            if sid not in self._guests:
                return None
            now = self._clock()
            self._guests[sid] = now
            return {
                "sid": sid,
                "remaining_seconds": max(0, int(round(self._expires_mono - now))),
                "expires_at": self._expires_at.strftime("%Y-%m-%dT%H:%M:%SZ") if self._expires_at else None,
                "selected_event_ids": list(self._selected_event_ids),
                "allow_live_camera": self._allow_live_camera,
                "use_demo_fallback": self._use_demo_fallback,
                "active_guests": len(self._guests),
                "max_guests": self._max_guests,
            }

    def leave_guest(self, cookie_val: Optional[str]) -> None:
        if not cookie_val:
            return
        try:
            payload = self._signer.loads(cookie_val)
            sid = str(payload.get("sid") or "")
        except BadSignature:
            return
        with self._lock:
            self._guests.pop(sid, None)

    def is_event_allowed_for_guest(self, event_id: int) -> bool:
        with self._lock:
            self._expire_if_needed_locked()
            return self._active and int(event_id) in self._selected_event_ids

    def demo_live_jpeg(self) -> bytes:
        return self._demo_live_jpg

    def demo_photo_jpeg(self, idx: int) -> Optional[bytes]:
        return self._demo_photos.get(int(idx))

    @staticmethod
    def demo_sample_events() -> List[Dict[str, Any]]:
        return [dict(e) for e in DEMO_SAMPLE_EVENTS]
