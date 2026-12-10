"""Phase 3D: Otomatik ESP32-CAM kesfi, kriptografik kimlik dogrulamasi ve canli IP gecisi.

Kesif sirasi:
  1. Son bilinen / aktif dogrulanmis IP (`data/camera_state.json` + `.env` baslangici)
  2. mDNS (`visionguard-xxxx.local` veya `visionguard.local`)
  3. Kontrollu ozel yerel alt ag taramasi (yalniz RFC1918 <= 256 host; buyuk/ortak aglar
     orn. Starbucks /15 veya CGNAT 100.64.0.0/10 atlanir ve acik uyari uretilir)
  4. Manuel IP girisi (yalniz yerel ag adresi + zorunlu X-VG-Token kimlik dogrulamasi)

Guvenlik:
  * Her aday cihaz `X-VG-Token` ile `/identity` (veya geriye donuk Phase 3A `/telemetry`)
    uzerinden dogrulanir. Sahte veya yetkisiz cihazlar KESINLIKLE kabul edilmez.
  * Token ve Wi-Fi parolalari `data/camera_state.json` dosyasina, API yanitlarina veya
    loglara ASLA yazilmaz.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .base import CameraError
from .esp32 import single_packet_http_get, validate_local_url

log = logging.getLogger(__name__)

MAX_SUBNET_SCAN_HOSTS = 256  # /24 ustu genis aglarda (orn. /15, /16, /22) kor tarama YAPILMAZ
DEFAULT_STREAM_PORT = 81
DEFAULT_CTRL_PORT = 82
CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")  # Tailscale / Carrier-Grade NAT


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class VerifiedCamera:
    """X-VG-Token ve sema dogrulamasindan gecmis gercek VisionGuard ESP32-CAM."""

    host: str
    stream_port: int = DEFAULT_STREAM_PORT
    ctrl_port: int = DEFAULT_CTRL_PORT
    device_id: str = ""
    mdns_host: str = ""
    ssid: str = ""
    wifi_state: str = ""
    firmware: str = ""
    camera_ok: Optional[bool] = None
    discovery_method: str = ""
    verified_at: str = field(default_factory=_utc_iso)

    @property
    def stream_url(self) -> str:
        return f"http://{self.host}:{self.stream_port}/stream"


@dataclass
class DiscoveryResult:
    found: bool
    camera: Optional[VerifiedCamera] = None
    method: str = ""
    checked_hosts: int = 0
    rejected_hosts: List[str] = field(default_factory=list)
    skipped_networks: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: str = ""
    duration_ms: int = 0
    ran_at: str = field(default_factory=_utc_iso)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "found": self.found,
            "host": self.camera.host if self.camera else None,
            "device_id": self.camera.device_id if self.camera else None,
            "ssid": self.camera.ssid if self.camera else None,
            "method": self.method or None,
            "checked_hosts": self.checked_hosts,
            "rejected_count": len(self.rejected_hosts),
            "skipped_networks": list(self.skipped_networks),
            "warnings": list(self.warnings),
            "error": self.error or None,
            "duration_ms": self.duration_ms,
            "ran_at": self.ran_at,
        }


class CameraEndpointRef:
    """Calisma zamaninda degisebilen dogrulanmis ESP32-CAM adres ve meta tutucu."""

    def __init__(
        self,
        initial_url: str,
        *,
        telemetry_port: int = DEFAULT_CTRL_PORT,
        state_path: Optional[Path] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._state_path = state_path
        self._telemetry_port = int(telemetry_port)
        self._url = initial_url or ""
        self._host = ""
        self._stream_port = DEFAULT_STREAM_PORT
        self._device_id = ""
        self._mdns_host = ""
        self._ssid = ""
        self._wifi_state = ""
        self._firmware = ""
        self._discovery_method = "config"
        self._last_verified_at: Optional[str] = None
        self._last_connected_at: Optional[str] = None
        self._last_error: Optional[str] = None
        self._parse_into(self._url)
        if state_path is not None:
            self._load_state()

    def _parse_into(self, url: str) -> None:
        if not url:
            return
        parts = urlsplit(url)
        if parts.hostname:
            self._host = parts.hostname
        if parts.port:
            self._stream_port = int(parts.port)

    def _load_state(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            saved_host = str(raw.get("host") or "").strip()
            saved_port = int(raw.get("stream_port") or self._stream_port or DEFAULT_STREAM_PORT)
            if saved_host:
                cand_url = f"http://{saved_host}:{saved_port}/stream"
                validate_local_url(cand_url)
                self._url = cand_url
                self._host = saved_host
                self._stream_port = saved_port
            if raw.get("ctrl_port"):
                self._telemetry_port = int(raw["ctrl_port"])
            self._device_id = str(raw.get("device_id") or "")
            self._mdns_host = str(raw.get("mdns_host") or "")
            self._ssid = str(raw.get("ssid") or "")
            self._wifi_state = str(raw.get("wifi_state") or "")
            self._firmware = str(raw.get("firmware") or "")
            self._discovery_method = str(raw.get("discovery_method") or "saved")
            self._last_verified_at = raw.get("last_verified_at")
            self._last_connected_at = raw.get("last_connected_at")
        except Exception as exc:  # noqa: BLE001
            log.warning("Kayitli kamera durumu okunamadi (%s); .env adresi kullanilacak", type(exc).__name__)

    def _save_state_locked(self) -> None:
        if self._state_path is None:
            return
        payload = {
            "host": self._host,
            "stream_port": self._stream_port,
            "ctrl_port": self._telemetry_port,
            "device_id": self._device_id,
            "mdns_host": self._mdns_host,
            "ssid": self._ssid,
            "wifi_state": self._wifi_state,
            "firmware": self._firmware,
            "discovery_method": self._discovery_method,
            "last_verified_at": self._last_verified_at,
            "last_connected_at": self._last_connected_at,
        }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except OSError as exc:
            log.warning("Kamera durumu diske yazilamadi: %s", exc)

    @property
    def url(self) -> str:
        with self._lock:
            return self._url

    @property
    def host(self) -> str:
        with self._lock:
            return self._host

    @property
    def telemetry_port(self) -> int:
        with self._lock:
            return self._telemetry_port

    @property
    def source_name(self) -> str:
        with self._lock:
            return f"esp32cam:{self._host}" if self._host else "esp32"

    def apply_verified(self, cam: VerifiedCamera) -> bool:
        """Dogrulanmis yeni kamera uc noktasini uygular; IP degistiyse True doner."""
        with self._lock:
            changed = (cam.host != self._host) or (cam.stream_port != self._stream_port)
            self._host = cam.host
            self._stream_port = cam.stream_port
            self._telemetry_port = cam.ctrl_port
            self._url = cam.stream_url
            if cam.device_id:
                self._device_id = cam.device_id
            if cam.mdns_host:
                self._mdns_host = cam.mdns_host
            if cam.ssid:
                self._ssid = cam.ssid
            if cam.wifi_state:
                self._wifi_state = cam.wifi_state
            if cam.firmware:
                self._firmware = cam.firmware
            self._discovery_method = cam.discovery_method or self._discovery_method
            self._last_verified_at = cam.verified_at
            self._last_error = None
            self._save_state_locked()
            return changed

    def update_from_telemetry(self, payload: Dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        with self._lock:
            changed = False
            for src, attr in (
                ("device_id", "_device_id"),
                ("mdns_host", "_mdns_host"),
                ("ssid", "_ssid"),
                ("wifi_state", "_wifi_state"),
                ("firmware", "_firmware"),
            ):
                val = payload.get(src)
                if isinstance(val, str) and val and getattr(self, attr) != val:
                    setattr(self, attr, val)
                    changed = True
            self._last_connected_at = _utc_iso()
            if changed:
                self._save_state_locked()

    def mark_connected(self) -> None:
        with self._lock:
            self._last_connected_at = _utc_iso()
            self._last_error = None

    def set_error(self, message: Optional[str]) -> None:
        with self._lock:
            self._last_error = message

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            dev_id = self._device_id
            suffix = dev_id[3:].upper() if dev_id.startswith("vg-") and len(dev_id) == 7 else ""
            return {
                "host": self._host or None,
                "stream_port": self._stream_port,
                "ctrl_port": self._telemetry_port,
                "device_id": dev_id or None,
                "mdns_host": self._mdns_host or None,
                "setup_ap_ssid": f"VisionGuard-Setup-{suffix}" if suffix else "VisionGuard-Setup-XXXX",
                "ssid": self._ssid or None,
                "wifi_state": self._wifi_state or None,
                "firmware": self._firmware or None,
                "discovery_method": self._discovery_method or None,
                "last_verified_at": self._last_verified_at,
                "last_connected_at": self._last_connected_at,
                "last_error": self._last_error,
            }


def _validate_identity_payload(data: Dict[str, Any], expected_device_id: str = "") -> Tuple[bool, str]:
    """VisionGuard ESP32-CAM kimlik semasini dogrular; sahte/alakasiz cihazlari reddeder."""
    if not isinstance(data, dict):
        return False, "invalid_json"
    is_phase3d = (
        (data.get("app") == "VisionGuard" or data.get("device") == "visionguard-esp32cam")
        and isinstance(data.get("device_id"), str)
    )
    is_phase3a_telemetry = (
        isinstance(data.get("pir"), dict)
        and isinstance(data.get("buzzer"), dict)
        and "uptime_ms" in data
    )
    if not is_phase3d and not is_phase3a_telemetry:
        return False, "not_visionguard_device"
    if is_phase3d:
        dev_id = str(data.get("device_id") or "")
        if not re.match(r"^vg-[0-9a-f]{4}$", dev_id):
            return False, "invalid_device_id"
        if expected_device_id and dev_id != expected_device_id:
            return False, "device_id_mismatch"
    return True, ""


def verify_camera_host(
    host: str,
    token: Optional[str],
    *,
    stream_port: int = DEFAULT_STREAM_PORT,
    ctrl_port: int = DEFAULT_CTRL_PORT,
    timeout: float = 1.5,
    expected_device_id: str = "",
    http_get_fn: Callable[..., Tuple[int, Dict[str, str], bytes]] = single_packet_http_get,
) -> Tuple[Optional[VerifiedCamera], str]:
    """Bir aday IP/adresi X-VG-Token + /identity uzerinden kriptografik olarak dogrular."""
    clean = (host or "").strip()
    if not clean:
        return None, "empty_host"
    try:
        validated_host, _, _ = validate_local_url(f"http://{clean}:{stream_port}/stream")
    except CameraError as exc:
        return None, str(exc)

    # Eger token tanimliysa, sahte/acik bir sunucunun tokensiz 200 donup kendini VisionGuard
    # gibi gostermesini engellemek icin once /identity veya /telemetry dogrulamasi yapilir.
    candidates = [
        (int(ctrl_port), "/identity"),
        (int(stream_port), "/identity"),
        (int(ctrl_port), "/telemetry"),
    ]
    last_reason = "unreachable"
    for port, path in candidates:
        try:
            status, _, body = http_get_fn(
                validated_host, port, path, token, timeout=timeout, retries=1, max_body_bytes=16384
            )
        except Exception:  # noqa: BLE001
            last_reason = "unreachable"
            continue

        if status in (401, 403):
            return None, "auth_failed"
        if status == 404:
            last_reason = "endpoint_not_found"
            continue
        if status != 200:
            last_reason = f"http_{status}"
            continue

        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            return None, "invalid_json"

        ok, reason = _validate_identity_payload(data, expected_device_id=expected_device_id)
        if not ok:
            return None, reason

        # Ek sahte cihaz kontrolu: VG_ESP32_TOKEN tanimliysa ayni uca tokensiz istek 401 donmeli!
        if token:
            try:
                no_tok_status, _, _ = http_get_fn(
                    validated_host, port, path, None, timeout=min(timeout, 1.0), retries=1, max_body_bytes=4096
                )
                if no_tok_status == 200:
                    return None, "unauthenticated_spoof_rejected"
            except Exception:  # noqa: BLE001
                pass

        return (
            VerifiedCamera(
                host=validated_host,
                stream_port=int(data.get("stream_port") or stream_port),
                ctrl_port=int(data.get("ctrl_port") or ctrl_port),
                device_id=str(data.get("device_id") or ""),
                mdns_host=str(data.get("mdns_host") or ""),
                ssid=str(data.get("ssid") or ""),
                wifi_state=str(data.get("wifi_state") or ""),
                firmware=str(data.get("firmware") or ("phase-3a" if path == "/telemetry" else "phase-3d")),
                camera_ok=bool(data["camera_ok"]) if "camera_ok" in data else None,
            ),
            "",
        )

    return None, last_reason


def enumerate_local_ipv4_networks() -> List[Tuple[str, ipaddress.IPv4Network]]:
    """Bilgisayarin aktif yerel IPv4 arayuzlerini (ip, network) olarak listeler."""
    results: List[Tuple[str, ipaddress.IPv4Network]] = []
    seen = set()
    try:
        out = subprocess.check_output(["ipconfig"], text=True, errors="ignore", timeout=2.5)
        for m in re.finditer(
            r"IPv4[^\r\n:]*:\s*(\d+\.\d+\.\d+\.\d+)\s*\r?\n[^\r\n:]*:\s*(\d+\.\d+\.\d+\.\d+)",
            out,
        ):
            iface_ip, mask = m.group(1), m.group(2)
            try:
                ip_obj = ipaddress.IPv4Address(iface_ip)
                net = ipaddress.IPv4Network(f"{iface_ip}/{mask}", strict=False)
            except ValueError:
                continue
            key = (iface_ip, str(net))
            if ip_obj.is_loopback or ip_obj.is_link_local or key in seen:
                continue
            seen.add(key)
            results.append((iface_ip, net))
    except Exception:  # noqa: BLE001
        pass
    return results


def _tcp_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


class CameraDiscoveryManager:
    """Otomatik kamera kesfi, manuel IP dogrulamasi ve canli yeniden baglanma yoneticisi."""

    def __init__(
        self,
        endpoint: CameraEndpointRef,
        *,
        token: Optional[str],
        camera_source: str = "esp32",
        on_endpoint_changed: Optional[Callable[[VerifiedCamera], None]] = None,
        verify_fn: Optional[Callable[..., Tuple[Optional[VerifiedCamera], str]]] = None,
        resolve_mdns_fn: Optional[Callable[[str], List[str]]] = None,
        local_networks_fn: Optional[Callable[[], List[Tuple[str, ipaddress.IPv4Network]]]] = None,
        tcp_probe_fn: Optional[Callable[[str, int, float], bool]] = None,
    ) -> None:
        self.endpoint = endpoint
        self._token = token or None
        self.camera_source = camera_source
        self._on_endpoint_changed = on_endpoint_changed
        self._verify_fn = verify_fn or verify_camera_host
        self._resolve_mdns_fn = resolve_mdns_fn or self._default_resolve_mdns
        self._local_networks_fn = local_networks_fn or enumerate_local_ipv4_networks
        self._tcp_probe_fn = tcp_probe_fn or _tcp_port_open

        self._lock = threading.Lock()
        self._discovering = False
        self._last_discovery: Optional[DiscoveryResult] = None

    @staticmethod
    def _default_resolve_mdns(hostname: str) -> List[str]:
        ips: List[str] = []
        try:
            infos = socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM)
            for info in infos:
                ip = info[4][0]
                if ip not in ips:
                    ips.append(ip)
        except OSError:
            pass
        return ips

    def _try_verify(self, host: str, method: str, timeout: float = 1.4) -> Tuple[Optional[VerifiedCamera], str]:
        snap = self.endpoint.snapshot()
        cam, reason = self._verify_fn(
            host,
            self._token,
            stream_port=int(snap.get("stream_port") or DEFAULT_STREAM_PORT),
            ctrl_port=int(snap.get("ctrl_port") or DEFAULT_CTRL_PORT),
            timeout=timeout,
            expected_device_id="",
        )
        if cam is not None:
            cam.discovery_method = method
        return cam, reason

    def _apply(self, cam: VerifiedCamera) -> bool:
        changed = self.endpoint.apply_verified(cam)
        if self._on_endpoint_changed is not None:
            try:
                self._on_endpoint_changed(cam)
            except Exception:  # noqa: BLE001
                log.exception("Kamera degisim geri cagrisi hatasi")
        return changed

    def discover(self, *, probe_timeout: float = 0.25, verify_timeout: float = 1.2) -> DiscoveryResult:
        """Son bilinen IP -> mDNS -> kontrollu ozel /24 alt ag sirasiyla kamerayi arar."""
        if self.camera_source != "esp32":
            res = DiscoveryResult(
                found=False,
                error="Otomatik kamera keşfi yalnızca ESP32-CAM kaynağında kullanılır.",
            )
            with self._lock:
                self._last_discovery = res
            return res

        with self._lock:
            if self._discovering:
                return DiscoveryResult(found=False, error="Zaten bir kamera araması sürüyor; lütfen bekleyin.")
            self._discovering = True

        t0 = time.monotonic()
        checked = 0
        rejected: List[str] = []
        skipped_nets: List[str] = []
        warnings: List[str] = []
        tried_hosts = set()

        try:
            snap = self.endpoint.snapshot()

            # 1) Son bilinen / aktif IP
            last_host = snap.get("host")
            if last_host:
                tried_hosts.add(last_host)
                checked += 1
                cam, reason = self._try_verify(str(last_host), "last_ip", timeout=verify_timeout)
                if cam is not None:
                    self._apply(cam)
                    return self._finish(
                        DiscoveryResult(
                            found=True, camera=cam, method="last_ip",
                            checked_hosts=checked, rejected_hosts=rejected,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                        )
                    )
                if reason in ("auth_failed", "not_visionguard_device", "unauthenticated_spoof_rejected", "device_id_mismatch"):
                    rejected.append(f"{last_host} ({reason})")

            # 2) mDNS kesfi (visionguard-xxxx.local + genel visionguard.local)
            mdns_names: List[str] = []
            if snap.get("mdns_host"):
                mdns_names.append(str(snap["mdns_host"]))
            if "visionguard.local" not in mdns_names:
                mdns_names.append("visionguard.local")
            for name in mdns_names:
                for ip in self._resolve_mdns_fn(name):
                    if ip in tried_hosts:
                        continue
                    tried_hosts.add(ip)
                    checked += 1
                    cam, reason = self._try_verify(ip, "mdns", timeout=verify_timeout)
                    if cam is not None:
                        self._apply(cam)
                        return self._finish(
                            DiscoveryResult(
                                found=True, camera=cam, method="mdns",
                                checked_hosts=checked, rejected_hosts=rejected,
                                duration_ms=int((time.monotonic() - t0) * 1000),
                            )
                        )
                    if reason in ("auth_failed", "not_visionguard_device", "unauthenticated_spoof_rejected"):
                        rejected.append(f"{ip} ({reason})")

            # 3) Kontrollu ozel yerel alt ag taramasi (yalniz RFC1918 <= 256 host)
            scan_targets: List[str] = []
            ctrl_port = int(snap.get("ctrl_port") or DEFAULT_CTRL_PORT)
            stream_port = int(snap.get("stream_port") or DEFAULT_STREAM_PORT)
            nets = self._local_networks_fn()
            if not nets:
                warnings.append("Aktif özel yerel ağ arayüzü tespit edilemedi.")

            for my_ip, net in nets:
                if net.subnet_of(CGNAT_NET):
                    skipped_nets.append(f"{net} (Tailscale/CGNAT)")
                    continue
                if not net.is_private:
                    skipped_nets.append(f"{net} (özel ağ değil)")
                    warnings.append(
                        f"{net} genel/ortak ağ olarak algılandı; güvenlik nedeniyle taranmadı. "
                        "Ortak Wi-Fi'larda cihaz izolasyonu kamerayı gizleyebilir."
                    )
                    continue
                if net.num_addresses > MAX_SUBNET_SCAN_HOSTS:
                    skipped_nets.append(f"{net} ({net.num_addresses} adres > 256 sınır)")
                    warnings.append(
                        f"{net} çok geniş bir alt ağ ({net.num_addresses} adres); güvenlik ve hız için "
                        "otomatik tarama atlandı. Kameranın IP'sini manuel girebilirsiniz."
                    )
                    continue
                for host_ip in net.hosts():
                    s_ip = str(host_ip)
                    if s_ip != my_ip and s_ip not in tried_hosts:
                        scan_targets.append(s_ip)

            open_candidates: List[str] = []
            if scan_targets:
                with ThreadPoolExecutor(max_workers=24, thread_name_prefix="vg-disc") as pool:
                    futs = {
                        pool.submit(
                            lambda h: (h, self._tcp_probe_fn(h, ctrl_port, probe_timeout) or self._tcp_probe_fn(h, stream_port, probe_timeout)),
                            h,
                        ): h
                        for h in scan_targets
                    }
                    for fut in as_completed(futs):
                        try:
                            h, is_open = fut.result()
                            if is_open:
                                open_candidates.append(h)
                        except Exception:  # noqa: BLE001
                            pass

            for ip in open_candidates:
                if ip in tried_hosts:
                    continue
                tried_hosts.add(ip)
                checked += 1
                cam, reason = self._try_verify(ip, "subnet_scan", timeout=verify_timeout)
                if cam is not None:
                    self._apply(cam)
                    return self._finish(
                        DiscoveryResult(
                            found=True, camera=cam, method="subnet_scan",
                            checked_hosts=checked, rejected_hosts=rejected,
                            skipped_networks=skipped_nets, warnings=warnings,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                        )
                    )
                if reason:
                    rejected.append(f"{ip} ({reason})")

            err_msg = "Aynı yerel ağda doğrulanmış Nöbetçi ESP32-CAM bulunamadı."
            if warnings:
                err_msg += " " + warnings[0]
            elif rejected:
                err_msg = "Ağda bir cihaz yanıt verdi ancak Nöbetçi kimlik/token doğrulamasından geçemedi."
            self.endpoint.set_error(err_msg)
            return self._finish(
                DiscoveryResult(
                    found=False,
                    checked_hosts=checked,
                    rejected_hosts=rejected,
                    skipped_networks=skipped_nets,
                    warnings=warnings,
                    error=err_msg,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            )
        finally:
            with self._lock:
                self._discovering = False

    def _finish(self, result: DiscoveryResult) -> DiscoveryResult:
        with self._lock:
            self._last_discovery = result
        return result

    def set_manual_ip(self, raw_host: str, *, verify_timeout: float = 2.5) -> Tuple[Optional[VerifiedCamera], str]:
        """Kullanicinin girdigi yerel IP veya *.local adresini dogrular ve aktif kameraya baglar."""
        if self.camera_source != "esp32":
            return None, "Manuel kamera IP ayarı yalnızca ESP32-CAM kaynağında kullanılır."
        clean = (raw_host or "").strip()
        if "://" in clean:
            return None, "Yalnızca IP adresi veya *.local adı girin (ör. 192.168.1.50)"
        if not clean or "/" in clean or " " in clean or "@" in clean:
            return None, "Geçerli bir yerel IP adresi girin (ör. 192.168.1.50)"
        # Opsiyonel :port temizleme yerine sadece host alalim
        if ":" in clean:
            return None, "Port eklemeden yalnızca IP adresi girin (ör. 192.168.1.50)"

        try:
            validate_local_url(f"http://{clean}:{DEFAULT_STREAM_PORT}/stream")
        except CameraError as exc:
            return None, str(exc)

        cam, reason = self._try_verify(clean, "manual", timeout=verify_timeout)
        if cam is None:
            reason_map = {
                "auth_failed": "Cihaz erişildi ancak VG_ESP32_TOKEN doğrulaması reddedildi. Yetkisiz veya farklı token'lı cihaz reddedildi.",
                "unauthenticated_spoof_rejected": "Cihaz token olmadan yanıt verdi; güvenlik gereği doğrulanmamış/sahte cihaz reddedildi.",
                "not_visionguard_device": "Bu IP adresindeki cihaz Nöbetçi ESP32-CAM kimliğini doğrulamadı.",
                "unreachable": f"{clean} adresindeki ESP32-CAM'e ulaşılamadı. Cihazın aynı yerel ağda ve açık olduğunu doğrulayın.",
            }
            msg = reason_map.get(reason, f"Kamera doğrulanamadı ({reason}).")
            self.endpoint.set_error(msg)
            return None, msg

        self._apply(cam)
        return cam, ""

    def status_snapshot(self, *, pipeline_status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        snap = self.endpoint.snapshot()
        cam_p = (pipeline_status or {}).get("camera") or {}
        if cam_p.get("connected"):
            self.endpoint.mark_connected()
            snap = self.endpoint.snapshot()
        with self._lock:
            disc_busy = self._discovering
            last_disc = self._last_discovery.to_public_dict() if self._last_discovery else None
        return {
            "source_type": self.camera_source,
            "connected": bool(cam_p.get("connected")),
            "pipeline_state": cam_p.get("state") or "unknown",
            "pipeline_error": cam_p.get("error"),
            "active_ip": snap["host"],
            "stream_port": snap["stream_port"],
            "ctrl_port": snap["ctrl_port"],
            "device_id": snap["device_id"],
            "mdns_host": snap["mdns_host"],
            "setup_ap_ssid": snap["setup_ap_ssid"],
            "connected_ssid": snap["ssid"],
            "wifi_state": snap["wifi_state"],
            "firmware": snap["firmware"],
            "discovery_method": snap["discovery_method"],
            "last_verified_at": snap["last_verified_at"],
            "last_connected_at": snap["last_connected_at"],
            "last_error": snap["last_error"],
            "discovering": disc_busy,
            "last_discovery": last_disc,
            "public_wifi_notes": [
                "Kafe, otel ve üniversite ağlarındaki captive portal (giriş ekranı) ESP32-CAM'de desteklenmez.",
                "Ortak ağlardaki istemci izolasyonu (client isolation) bilgisayar ile kameranın birbirini görmesini engelleyebilir.",
                "ESP32-CAM yalnızca 2.4 GHz Wi-Fi destekler (5 GHz ağlar görünmez).",
                "802.1X kurumsal Wi-Fi ağları desteklenmez.",
                "iPhone Kişisel Erişim Noktasında 'Uyumluluğu En Üst Düzeye Çıkar' (2.4 GHz) seçeneği açık olmalıdır.",
            ],
        }
