"""ESP32-CAM (Wi-Fi MJPEG) goruntu kaynagi.

Tasarim:
  * Arka plan iş parçacığı ESP32'nin `/stream` (multipart/x-mixed-replace) akisini okur, her JPEG'i
    OpenCV ile cozer ve YALNIZCA en son kareyi tutar (bellek siniri: kare basina `max_frame_bytes`).
  * `read()` yeni kare gelene kadar kisa sure (<= `poll_timeout`) bekler; pipeline'in mevcut
    "ardisik hata -> yeniden baglan" mantigi aynen calisir.
  * Guvenlik: yalnizca ozel/yerel ag adresleri (RFC1918, link-local, loopback, `*.local`) kabul edilir;
    ortak internet adresleri reddedilir. Istege bagli paylasilan anahtar `X-VG-Token` basligiyla gonderilir
    (URL'ye yazilmaz, loglanmaz).
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import re
import socket
import subprocess
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, Optional, Tuple
from urllib.parse import urlsplit

import cv2
import numpy as np

from .base import CameraError, CameraSource
from .color_correction import COLOR_CORRECTION_MODES, apply_color_correction

log = logging.getLogger(__name__)

MAX_PART_HEADER_BYTES = 4096
MAX_HD_JPEG_BYTES = 2 * 1024 * 1024  # 2 MB guvenli ust sinir (QXGA 640 KB tamponunun uzerinde)


def single_packet_http_request(
    method: str,
    host: str,
    port: int,
    path: str,
    token: Optional[str] = None,
    *,
    timeout: float = 8.0,
    retries: int = 3,
    max_body_bytes: int = MAX_HD_JPEG_BYTES,
) -> Tuple[int, Dict[str, str], bytes]:
    """Tam HTTP istegini (GET/POST) tek TCP paketinde (tam X-VG-Token buyuk/kucuk harfle) gonderir.

    ESP32-CAM'in tek is parcacikli WiFiServer'inda bolunmus paket kaynakli gecici 401/404
    hatalarini onler; token asla loglanmaz.
    """
    m = method.upper()
    hdr_block = f"{m} {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
    if token:
        hdr_block += f"X-VG-Token: {token}\r\n"
    if m == "POST":
        hdr_block += "Content-Length: 0\r\n"
    hdr_block += "Connection: close\r\n\r\n"
    raw_req = hdr_block.encode("ascii")
    last_err: Optional[Exception] = None

    for attempt in range(max(1, retries)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect((host, port))
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            sock.sendall(raw_req)
            chunks = []
            total = 0
            while True:
                data = sock.recv(32768)
                if not data:
                    break
                total += len(data)
                if total > max_body_bytes + 8192:
                    raise CameraError("ESP32-CAM yaniti izinli boyut sinirini asti")
                chunks.append(data)
            sock.close()
            raw = b"".join(chunks)
            sep = raw.find(b"\r\n\r\n")
            if sep < 0:
                raise CameraError("ESP32-CAM gecerli HTTP yaniti donmedi")
            lines = raw[:sep].decode("latin1").split("\r\n")
            parts = lines[0].split()
            if len(parts) < 2:
                raise CameraError("ESP32-CAM gecersiz HTTP durum satiri")
            status = int(parts[1])
            hdrs: Dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            body = raw[sep + 4 :]
            if status == 200:
                return status, hdrs, body
            if status in (401, 403, 404, 503) and token and attempt + 1 < retries:
                time.sleep(0.2)
                continue
            return status, hdrs, body
        except CameraError:
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass
            if attempt + 1 < retries:
                time.sleep(0.25)
                continue
            raise CameraError(f"ESP32-CAM baglanti hatasi ({host}:{port}): {type(exc).__name__}") from None
    raise CameraError(f"ESP32-CAM istegi basarisiz: {last_err}")


def single_packet_http_get(
    host: str,
    port: int,
    path: str,
    token: Optional[str] = None,
    *,
    timeout: float = 8.0,
    retries: int = 3,
    max_body_bytes: int = MAX_HD_JPEG_BYTES,
) -> Tuple[int, Dict[str, str], bytes]:
    return single_packet_http_request(
        "GET", host, port, path, token, timeout=timeout, retries=retries, max_body_bytes=max_body_bytes
    )


def fetch_esp32_telemetry(
    url: str,
    token: Optional[str] = None,
    *,
    telemetry_port: int = 82,
    timeout: float = 2.5,
) -> Dict[str, Any]:
    """/stream portunu (81) bloke etmeden ayri telemetri portundan (82) /telemetry JSON ceker."""
    host, _, _ = validate_local_url(url)
    status, _, body = single_packet_http_get(
        host, int(telemetry_port), "/telemetry", token, timeout=timeout, retries=1, max_body_bytes=16384
    )
    if status in (401, 403):
        raise CameraError("ESP32-CAM telemetri kimlik dogrulamasi reddedildi")
    if status != 200:
        raise CameraError(f"ESP32-CAM telemetri yanit vermedi (HTTP {status})")
    return json.loads(body.decode("utf-8", errors="replace"))


def send_esp32_buzzer_command(
    url: str,
    token: Optional[str] = None,
    *,
    action: str,
    duration_ms: int = 5000,
    source: str = "manual",
    telemetry_port: int = 82,
    timeout: float = 3.0,
) -> Dict[str, Any]:
    """ESP32-CAM ayri kontrol portuna (82) guvenli buzzer start/stop komutu gonderir."""
    host, _, _ = validate_local_url(url)
    if action == "stop":
        path = "/buzzer/stop"
    elif action == "start":
        safe_src = source if source in ("manual", "pir", "yolo") else "manual"
        path = f"/buzzer/start?ms={int(duration_ms)}&source={safe_src}"
    else:
        raise CameraError(f"Gecersiz buzzer eylemi: {action!r}")
    status, _, body = single_packet_http_request(
        "POST", host, int(telemetry_port), path, token, timeout=timeout, retries=2, max_body_bytes=8192
    )
    data = {}
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        pass
    if status in (401, 403):
        raise CameraError("ESP32-CAM buzzer kimlik dogrulamasi reddedildi")
    if status == 409:
        raise CameraError(str(data.get("error") or "buzzer_conflict"))
    if status != 200:
        raise CameraError(f"ESP32-CAM buzzer komutu basarisiz (HTTP {status})")
    return data


def capture_hd_jpeg(
    url: str,
    token: Optional[str] = None,
    *,
    timeout: float = 16.0,
    retries: int = 3,
) -> bytes:
    """ESP32-CAM /capture_hd uc noktasindan ham 3 MP JPEG ceker ve SOI/EOI dogrular."""
    host, port, _ = validate_local_url(url)
    status, _, body = single_packet_http_get(
        host, port, "/capture_hd", token, timeout=timeout, retries=retries, max_body_bytes=MAX_HD_JPEG_BYTES
    )
    if status in (401, 403):
        raise CameraError("ESP32-CAM kimlik dogrulamasi reddedildi")
    if status == 404:
        raise CameraError("Kamera yazilimi 3 MP (/capture_hd) ozelligini desteklemiyor")
    if status != 200:
        raise CameraError(f"Kamera 3 MP fotograf uretemedi (HTTP {status})")
    if len(body) < 1024 or body[:2] != b"\xff\xd8" or body[-2:] != b"\xff\xd9":
        raise CameraError("Alinan 3 MP JPEG dosyasi eksik veya bozuk")
    return body


def _is_on_active_local_subnet(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Bilgisayarin aktif yerel ag arayuzuyle ayni alt agda (orn. ortak Wi-Fi 172.2.0.0/22) mi kontrol eder."""
    if not isinstance(ip, ipaddress.IPv4Address):
        return False
    try:
        out = subprocess.check_output(["ipconfig"], text=True, errors="ignore", timeout=2.0)
        for m in re.finditer(r"IPv4[^\r\n:]*:\s*(\d+\.\d+\.\d+\.\d+)\s*\r?\n[^\r\n:]*:\s*(\d+\.\d+\.\d+\.\d+)", out):
            iface_ip, mask = m.group(1), m.group(2)
            net = ipaddress.IPv4Network(f"{iface_ip}/{mask}", strict=False)
            if net.prefixlen >= 16 and ip in net:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def validate_local_url(url: str) -> Tuple[str, int, str]:
    """(host, port, path) dondurur; ozel agda olmayan veya http olmayan adresleri reddeder."""
    parts = urlsplit(url)
    if parts.scheme != "http":
        raise CameraError("ESP32 adresi http:// ile baslamali (ESP32-CAM yerel agda duz HTTP konusur)")
    host = parts.hostname or ""
    if not host:
        raise CameraError("ESP32 adresinde sunucu adi yok")
    if parts.username or parts.password:
        raise CameraError("ESP32 adresine kullanici/parola yazilmaz (anahtar VG_ESP32_TOKEN ile verilir)")
    try:
        ip = ipaddress.ip_address(host)
        is_local = ip.is_private or ip.is_loopback or ip.is_link_local or _is_on_active_local_subnet(ip)
        if not is_local or ip.is_unspecified or ip.is_multicast:
            raise CameraError(f"ESP32 adresi yerel ag disinda ({host}); guvenlik geregi reddedildi")
    except ValueError:
        if not host.lower().endswith(".local"):
            raise CameraError("ESP32 adresi bir yerel IP (ornek 192.168.1.50) veya *.local adi olmali") from None
    return host, parts.port or 80, (parts.path or "/stream") + (("?" + parts.query) if parts.query else "")


class ESP32CameraSource(CameraSource):
    def __init__(self, url: str, token: Optional[str] = None, *, connect_timeout: float = 5.0,
                 read_timeout: float = 4.0, poll_timeout: float = 0.2, max_frame_bytes: int = 512 * 1024,
                 max_pixels: int = 2_000_000, color_correction: str = "off",
                 disable_lenc: bool = False, sensor_timeout: float = 2.5,
                 on_telemetry: Optional[Callable[[Dict[str, str]], None]] = None,
                 on_disconnect: Optional[Callable[[], None]] = None) -> None:
        self.host, self.port, self.path = validate_local_url(url)
        if color_correction not in COLOR_CORRECTION_MODES:
            raise CameraError(f"Gecersiz renk duzeltme modu: {color_correction!r}")
        self.color_correction = color_correction
        self.disable_lenc = bool(disable_lenc)
        self.sensor_timeout = float(sensor_timeout)
        self._on_telemetry = on_telemetry
        self._on_disconnect = on_disconnect
        self._sensor_lenc_applied: Optional[bool] = None
        self._token = token or None
        self.name = f"esp32cam:{self.host}"
        self.connect_timeout, self.read_timeout, self.poll_timeout = connect_timeout, read_timeout, poll_timeout
        self.max_frame_bytes, self.max_pixels = max_frame_bytes, max_pixels
        self._cond = threading.Condition()
        self._frame: Optional[np.ndarray] = None
        self._seq = 0
        self._last_seq = 0
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._conn: Optional[http.client.HTTPConnection] = None
        self._error: Optional[str] = None
        self._times: Deque[float] = deque(maxlen=60)  # olculen kare zamanlari (FPS icin)
        self._bytes = 0
        self._opened_at = 0.0
        self._last_frame_at = 0.0

    # ------------------------------------------------------------ CameraSource
    def open(self) -> None:
        self.release()
        self._stop = threading.Event()
        self._error, self._frame, self._seq, self._last_seq = None, None, 0, 0
        self._times.clear()
        self._opened_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="esp32-reader", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + self.connect_timeout + 2.0
        with self._cond:
            while self._frame is None and self._error is None and time.monotonic() < deadline:
                self._cond.wait(0.1)
            if self._frame is None:
                err = self._error or "zaman asimi: ilk kare gelmedi"
                self._stop.set()
                raise CameraError(f"ESP32-CAM'e baglanilamadi ({self.host}:{self.port}): {err}")
        log.info("ESP32-CAM baglandi: %s:%d (%dx%d)", self.host, self.port, self._frame.shape[1], self._frame.shape[0])

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        with self._cond:
            if self._seq == self._last_seq and self._error is None and not self._stop.is_set():
                self._cond.wait(self.poll_timeout)
            if self._error is not None or self._frame is None or self._seq == self._last_seq:
                return False, None
            self._last_seq = self._seq
            return True, self._frame  # okuyucu bu diziyi bir daha DEGISTIRMEZ (yeni kare = yeni dizi)

    def release(self) -> None:
        self._stop.set()
        conn = self._conn
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3.0)
        with self._cond:
            self._frame = None

    def is_open(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._error is None and not self._stop.is_set()

    # ------------------------------------------------------------ durum bilgisi
    def info(self) -> dict:
        """Gercek olcumlerden uretilen durum (tahmin yok)."""
        now = time.monotonic()
        ts = list(self._times)
        fps = round((len(ts) - 1) / (ts[-1] - ts[0]), 2) if len(ts) > 1 and ts[-1] > ts[0] else 0.0
        return {"host": self.host, "connected": self.is_open(), "fps": fps, "frames": self._seq,
                "last_frame_age_s": round(now - self._last_frame_at, 2) if self._last_frame_at else None,
                "sensor_lenc_applied": self._sensor_lenc_applied,
                "error": self._error}

    # ------------------------------------------------------------ okuyucu iplik
    def _apply_sensor_init(self) -> None:
        """/stream acilmadan ONCE tek seferlik lenc=0 ayari uygular; hata olursa yayini kilitlemez."""
        if not self.disable_lenc or self._stop.is_set():
            return
        try:
            status, _, body = single_packet_http_get(
                self.host, self.port, "/sensor?lenc=0", self._token,
                timeout=self.sensor_timeout, retries=2, max_body_bytes=4096,
            )
            if status == 200:
                data = json.loads(body.decode("utf-8", errors="replace"))
                applied = int(data.get("lenc", 1)) == 0
                self._sensor_lenc_applied = applied
                if applied:
                    log.info("ESP32-CAM sensor ayari uygulandi: lenc=0 (%s:%d)", self.host, self.port)
                else:
                    log.warning("ESP32-CAM /sensor?lenc=0 yanitinda lenc=0 dogrulanamadi; devam ediliyor")
            else:
                self._sensor_lenc_applied = False
                log.warning("ESP32-CAM /sensor?lenc=0 uygulanamadi (HTTP %d); yayina devam ediliyor", status)
        except Exception as exc:  # noqa: BLE001 - sensor ayari hatasi canli yayini engellememeli
            self._sensor_lenc_applied = False
            log.warning("ESP32-CAM /sensor?lenc=0 atlandi (%s); yayina devam ediliyor", type(exc).__name__)
        if not self._stop.is_set():
            time.sleep(0.12)

    def _fail(self, msg: str) -> None:
        with self._cond:
            self._error = msg
            self._cond.notify_all()

    def _run(self) -> None:
        conn: Optional[http.client.HTTPConnection] = None
        try:
            self._apply_sensor_init()
            if self._stop.is_set():
                return
            headers = {"Accept": "multipart/x-mixed-replace", "Connection": "close"}
            if self._token:
                headers["X-VG-Token"] = self._token
            resp = None
            for attempt in range(3):
                conn = http.client.HTTPConnection(self.host, self.port, timeout=self.connect_timeout)
                self._conn = conn
                conn.request("GET", self.path, headers=headers)
                resp = conn.getresponse()
                if resp.status in (401, 403) and self._token and attempt < 2 and not self._stop.is_set():
                    conn.close()
                    time.sleep(0.15)
                    continue
                break
            if resp.status == 401 or resp.status == 403:
                return self._fail("ESP32 anahtari reddedildi (VG_ESP32_TOKEN firmware ile ayni olmali)")
            if resp.status != 200:
                return self._fail(f"ESP32 HTTP {resp.status} dondurdu")
            ctype = resp.getheader("Content-Type", "")
            if "multipart" not in ctype:
                return self._fail("ESP32 beklenen MJPEG akisini vermedi")
            if conn.sock is not None:
                conn.sock.settimeout(self.read_timeout)
            while not self._stop.is_set():
                part = self._read_part(resp)
                if part is None:
                    return self._fail("ESP32 akisi kapandi")
                jpeg, part_headers = part
                if part_headers and self._on_telemetry is not None:
                    try:
                        self._on_telemetry(part_headers)
                    except Exception:  # noqa: BLE001 - telemetri hatasi canli akisi asla bozmamali
                        pass
                frame = self._decode(jpeg)
                if frame is None:
                    continue  # bozuk kare: atla (ardisik bozulma okuma zaman asimina doner)
                now = time.monotonic()
                with self._cond:
                    self._frame, self._seq = frame, self._seq + 1
                    self._last_frame_at = now
                    self._times.append(now)
                    self._bytes += len(jpeg)
                    self._cond.notify_all()
        except (OSError, http.client.HTTPException) as exc:
            if not self._stop.is_set():
                self._fail(f"{type(exc).__name__}: {exc}")
        finally:
            if not self._stop.is_set() and self._on_disconnect is not None:
                try:
                    self._on_disconnect()
                except Exception:  # noqa: BLE001
                    pass
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def _read_part(self, resp) -> Optional[Tuple[bytes, Dict[str, str]]]:
        """Bir multipart parcasini okur: basliklar (Content-Length + X-VG-*) + govde."""
        length = None
        part_headers: Dict[str, str] = {}
        header_bytes = 0
        while True:  # '--boundary' ve parca basliklari
            line = resp.fp.readline(MAX_PART_HEADER_BYTES + 1)
            if not line:
                return None
            header_bytes += len(line)
            if header_bytes > MAX_PART_HEADER_BYTES * 2 or len(line) > MAX_PART_HEADER_BYTES:
                raise http.client.HTTPException("parca basligi cok uzun")
            s = line.strip()
            if b":" in s:
                k_b, v_b = s.split(b":", 1)
                k = k_b.strip().lower().decode("latin1")
                v = v_b.strip().decode("latin1")
                if k == "content-length":
                    try:
                        length = int(v)
                    except ValueError:
                        raise http.client.HTTPException("gecersiz Content-Length") from None
                elif k.startswith("x-vg-"):
                    part_headers[k] = v
            if s == b"" and length is not None:
                break
        if length <= 0 or length > self.max_frame_bytes:
            raise http.client.HTTPException(f"kare boyutu sinir disi ({length} bayt)")
        data = resp.fp.read(length)
        if len(data) != length:
            return None
        resp.fp.readline(8)  # parca sonu CRLF
        return data, part_headers

    def _decode(self, jpeg: bytes) -> Optional[np.ndarray]:
        if jpeg[:2] != b"\xff\xd8":
            return None
        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if frame is None or frame.size == 0 or frame.shape[0] * frame.shape[1] > self.max_pixels:
            return None
        if self.color_correction != "off":
            frame = apply_color_correction(frame, self.color_correction)
        return frame
