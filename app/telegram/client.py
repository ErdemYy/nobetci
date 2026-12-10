"""Resmi Telegram Bot API HTTPS istemcisi (harici kutuphane gerektirmez, yalniz outbound).

Guvenlik:
  * Bot token'i hicbir istisna mesajinda, logda veya disariya donen veride ASLA gorunmez.
  * Webhook veya disariya acik port kullanmaz; yalnizca outbound HTTPS long polling yapar.
  * Fotograf ve video boyutlari Telegram Bot API sinirlarina gore dogrulanir.
"""
from __future__ import annotations

import json
import mimetypes
import secrets
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_PHOTO_BYTES = 10 * 1024 * 1024   # Telegram Bot API 10 MB foto siniri
MAX_VIDEO_BYTES = 50 * 1024 * 1024   # Telegram Bot API 50 MB video siniri


class TelegramApiError(RuntimeError):
    """Telegram Bot API cagrisi hatasi (bot token'i maskelenmis)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        code: str = "telegram_error",
        retry_after: Optional[float] = None,
        auth_error: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = int(status_code)
        self.code = code
        self.retry_after = retry_after
        self.auth_error = bool(auth_error)


def _redact(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "<REDACTED_TOKEN>")


def _build_multipart(
    fields: Dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> Tuple[bytes, str]:
    boundary = f"----VisionGuardTG{secrets.token_hex(12)}"
    parts: List[bytes] = []
    for key, val in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class TelegramBotClient:
    """Resmi Telegram Bot API (api.telegram.org) uzerinden HTTPS istemcisi."""

    def __init__(self, token: str, *, api_base: str = TELEGRAM_API_BASE) -> None:
        clean = (token or "").strip()
        if not clean:
            raise TelegramApiError("Telegram bot token bos olamaz", code="missing_token", auth_error=True)
        self._token = clean
        self._api_base = api_base.rstrip("/")

    def _url(self, method: str) -> str:
        return f"{self._api_base}/bot{self._token}/{method}"

    def _request_json(self, method: str, payload: Optional[Dict[str, Any]] = None, *, timeout: float = 15.0) -> Any:
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self._url(method),
            data=data,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        return self._execute(req, timeout=timeout)

    def _request_multipart(
        self,
        method: str,
        fields: Dict[str, str],
        file_field: str,
        filename: str,
        file_bytes: bytes,
        content_type: str,
        *,
        timeout: float = 45.0,
    ) -> Any:
        body, ctype = _build_multipart(fields, file_field, filename, file_bytes, content_type)
        req = urllib.request.Request(
            self._url(method),
            data=body,
            headers={"Content-Type": ctype, "Accept": "application/json"},
            method="POST",
        )
        return self._execute(req, timeout=timeout)

    def _execute(self, req: urllib.request.Request, *, timeout: float) -> Any:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                status = getattr(resp, "status", 200)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            raw = exc.read() if exc.fp else b""
            desc = ""
            retry_after = None
            try:
                err_obj = json.loads(raw.decode("utf-8", errors="replace"))
                desc = str(err_obj.get("description") or "")
                params = err_obj.get("parameters") or {}
                if "retry_after" in params:
                    retry_after = float(params["retry_after"])
            except Exception:  # noqa: BLE001
                pass
            is_auth = status in (401, 404) and ("unauthorized" in desc.lower() or "not found" in desc.lower() or status == 401)
            msg = _redact(desc or f"Telegram API HTTP {status}", self._token)
            raise TelegramApiError(
                msg,
                status_code=status,
                code="invalid_token" if is_auth else ("rate_limited" if status == 429 else f"http_{status}"),
                retry_after=retry_after,
                auth_error=is_auth,
            ) from None
        except urllib.error.URLError as exc:
            reason = _redact(str(exc.reason), self._token)
            raise TelegramApiError(f"Telegram sunucusuna ulasilamadi: {reason}", code="network_error") from None
        except TimeoutError:
            raise TelegramApiError("Telegram API zaman asimina ugradi", code="timeout") from None
        except OSError as exc:
            raise TelegramApiError(f"Telegram ag hatasi: {type(exc).__name__}", code="network_error") from None

        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            raise TelegramApiError("Telegram API gecersiz JSON yaniti dondu", status_code=status, code="invalid_json") from None
        if not isinstance(obj, dict) or not obj.get("ok"):
            desc = _redact(str(obj.get("description") if isinstance(obj, dict) else "Bilinmeyen hata"), self._token)
            err_code = int(obj.get("error_code", 0)) if isinstance(obj, dict) else 0
            is_auth = err_code == 401 or "unauthorized" in desc.lower()
            raise TelegramApiError(
                desc,
                status_code=err_code or status,
                code="invalid_token" if is_auth else "api_error",
                auth_error=is_auth,
            )
        return obj.get("result")

    def get_me(self, *, timeout: float = 10.0) -> Dict[str, Any]:
        res = self._request_json("getMe", {}, timeout=timeout)
        return res if isinstance(res, dict) else {}

    def set_my_name(self, name: str, *, language_code: str = "", timeout: float = 15.0) -> bool:
        payload: Dict[str, Any] = {"name": (name or "").strip()[:64]}
        if language_code:
            payload["language_code"] = language_code
        return bool(self._request_json("setMyName", payload, timeout=timeout))

    def get_my_name(self, *, language_code: str = "", timeout: float = 10.0) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"language_code": language_code} if language_code else {}
        res = self._request_json("getMyName", payload, timeout=timeout)
        return res if isinstance(res, dict) else {}

    def set_my_description(self, description: str, *, language_code: str = "", timeout: float = 15.0) -> bool:
        payload: Dict[str, Any] = {"description": (description or "").strip()[:512]}
        if language_code:
            payload["language_code"] = language_code
        return bool(self._request_json("setMyDescription", payload, timeout=timeout))

    def get_my_description(self, *, language_code: str = "", timeout: float = 10.0) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"language_code": language_code} if language_code else {}
        res = self._request_json("getMyDescription", payload, timeout=timeout)
        return res if isinstance(res, dict) else {}

    def set_my_short_description(self, short_description: str, *, language_code: str = "", timeout: float = 15.0) -> bool:
        payload: Dict[str, Any] = {"short_description": (short_description or "").strip()[:120]}
        if language_code:
            payload["language_code"] = language_code
        return bool(self._request_json("setMyShortDescription", payload, timeout=timeout))

    def get_my_short_description(self, *, language_code: str = "", timeout: float = 10.0) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"language_code": language_code} if language_code else {}
        res = self._request_json("getMyShortDescription", payload, timeout=timeout)
        return res if isinstance(res, dict) else {}

    def set_my_commands(self, commands: List[Dict[str, str]], *, language_code: str = "", timeout: float = 15.0) -> bool:
        clean_cmds = [
            {
                "command": str(c.get("command") or "").strip().lstrip("/").lower()[:32],
                "description": str(c.get("description") or "").strip()[:256],
            }
            for c in commands
            if c.get("command") and c.get("description")
        ]
        payload: Dict[str, Any] = {"commands": clean_cmds}
        if language_code:
            payload["language_code"] = language_code
        return bool(self._request_json("setMyCommands", payload, timeout=timeout))

    def get_my_commands(self, *, language_code: str = "", timeout: float = 10.0) -> List[Dict[str, Any]]:
        payload: Dict[str, Any] = {"language_code": language_code} if language_code else {}
        res = self._request_json("getMyCommands", payload, timeout=timeout)
        return res if isinstance(res, list) else []

    def set_chat_menu_button(
        self,
        menu_button: Optional[Dict[str, Any]] = None,
        *,
        chat_id: Optional[int] = None,
        timeout: float = 15.0,
    ) -> bool:
        payload: Dict[str, Any] = {"menu_button": menu_button or {"type": "commands"}}
        if chat_id is not None:
            payload["chat_id"] = int(chat_id)
        return bool(self._request_json("setChatMenuButton", payload, timeout=timeout))

    def set_my_profile_photo(self, jpeg_bytes: bytes, *, filename: str = "nobetci_profile.jpg", timeout: float = 30.0) -> bool:
        if not jpeg_bytes:
            raise TelegramApiError("Profil fotoğrafı verisi boş", code="empty_photo")
        if len(jpeg_bytes) > MAX_PHOTO_BYTES:
            raise TelegramApiError("Profil fotoğrafı 10 MB sınırını aşıyor", code="photo_too_large")
        fields = {"photo": json.dumps({"type": "static", "photo": "attach://profile_photo"}, ensure_ascii=False)}
        res = self._request_multipart(
            "setMyProfilePhoto",
            fields,
            "profile_photo",
            filename,
            jpeg_bytes,
            "image/jpeg",
            timeout=timeout,
        )
        return bool(res)

    def get_updates(self, *, offset: Optional[int] = None, timeout_seconds: int = 20) -> List[Dict[str, Any]]:
        payload: Dict[str, Any] = {
            "timeout": max(0, min(50, int(timeout_seconds))),
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = int(offset)
        res = self._request_json("getUpdates", payload, timeout=float(timeout_seconds) + 10.0)
        return res if isinstance(res, list) else []

    def send_message(self, chat_id: int, text: str) -> Dict[str, Any]:
        safe_text = (text or "").strip()[:4096]
        res = self._request_json(
            "sendMessage",
            {
                "chat_id": int(chat_id),
                "text": safe_text,
                "disable_web_page_preview": True,
            },
            timeout=15.0,
        )
        return res if isinstance(res, dict) else {}

    def send_photo(self, chat_id: int, jpeg_bytes: bytes, caption: str = "", filename: str = "snapshot.jpg") -> Dict[str, Any]:
        if not jpeg_bytes:
            raise TelegramApiError("Gonderilecek fotograf verisi bos", code="empty_photo")
        if len(jpeg_bytes) > MAX_PHOTO_BYTES:
            raise TelegramApiError("Fotograf Telegram 10 MB sinirini asiyor", code="photo_too_large")
        fields = {"chat_id": str(int(chat_id))}
        if caption:
            fields["caption"] = caption.strip()[:1024]
        res = self._request_multipart("sendPhoto", fields, "photo", filename, jpeg_bytes, "image/jpeg", timeout=30.0)
        return res if isinstance(res, dict) else {}

    def send_video(self, chat_id: int, video_path: Path, caption: str = "") -> Dict[str, Any]:
        p = Path(video_path)
        if not p.is_file():
            raise TelegramApiError("Video dosyasi bulunamadi", code="video_not_found")
        size = p.stat().st_size
        if size <= 0:
            raise TelegramApiError("Video dosyasi bos", code="empty_video")
        if size > MAX_VIDEO_BYTES:
            raise TelegramApiError("Video dosyasi Telegram 50 MB sinirini asiyor", code="video_too_large")
        raw = p.read_bytes()
        ctype = mimetypes.guess_type(p.name)[0] or "video/mp4"
        fields = {"chat_id": str(int(chat_id)), "supports_streaming": "true"}
        if caption:
            fields["caption"] = caption.strip()[:1024]
        res = self._request_multipart("sendVideo", fields, "video", p.name, raw, ctype, timeout=60.0)
        return res if isinstance(res, dict) else {}
