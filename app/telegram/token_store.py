"""Yerel gizli Telegram Bot Token deposu (yalnizca yerel disk; Git ve SQLite disi).

Guvenlik ilkeleri:
  * Token hicbir zaman SQLite veritabanina, loglara, konsola veya raporlara yazilmaz.
  * ESP32-CAM'in VG_TOKEN degerinden tamamen ayridir.
  * Dosya yolu: <data_dir>/.telegram_bot_token (.gitignore icinde listelidir).
  * Token bicimi temel olarak '<sayisal_bot_id>:<gizli_anahtar>' seklinde dogrulanir;
    gercek dogrulama resmi Telegram getMe API cagrisiyla yapilir.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

TOKEN_FILENAME = ".telegram_bot_token"
_TOKEN_RE = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{20,128}$")


def validate_token_format(token: str) -> str:
    """Token'in temel BotFather bicimini dogrular; gecersizse ValueError firlatir."""
    clean = (token or "").strip()
    if not clean:
        raise ValueError("Bot token boş olamaz.")
    if any(ch.isspace() for ch in clean):
        raise ValueError("Bot token boşluk veya satır sonu içeremez.")
    if not _TOKEN_RE.match(clean):
        raise ValueError("Geçersiz BotFather token biçimi (beklenen: 123456789:ABCdef...).")
    return clean


class TelegramTokenStore:
    """Yerel <data_dir>/.telegram_bot_token dosyasi uzerinden guvenli token okuma/yazma."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / TOKEN_FILENAME

    def load(self) -> Optional[str]:
        if not self.path.is_file():
            return None
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return raw or None

    def save(self, token: str) -> None:
        clean = validate_token_format(token)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(clean + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def clear(self) -> bool:
        if not self.path.exists():
            return False
        try:
            self.path.unlink()
            return True
        except OSError:
            return False
