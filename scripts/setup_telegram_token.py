"""Nobetci Telegram Bot Token guvenli yerel kurulum araci.

Guvenlik:
  * Token kesinlikle komut satiri argumani olarak ALINMAZ (PowerShell gecmisine yazilmaz).
  * getpass() ile ekranda gorunmeden okunur ve konsola ASLA yazdirilmaz.
  * Resmi Telegram getMe API cagrisiyla dogrulandiktan sonra yalnizca yerel
    data/.telegram_bot_token dosyasina (.gitignore icinde) kaydedilir.
  * Ardindan bot adi, aciklamalari, 9 Turkce komut, menu butonu ve profil fotografi
    resmi Telegram Bot API uzerinden otomatik olarak esitlenir.

Calistirma:
  .\\.venv\\Scripts\\python.exe scripts\\setup_telegram_token.py
"""
from __future__ import annotations

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.telegram import (  # noqa: E402
    BOT_COMMANDS_TR,
    BOT_DESCRIPTION_TR,
    BOT_DISPLAY_NAME,
    BOT_SHORT_DESCRIPTION_TR,
    DEFAULT_PROFILE_PHOTO_PATH,
    TelegramApiError,
    TelegramBotClient,
    TelegramTokenStore,
    validate_token_format,
)


def main() -> int:
    if len(sys.argv) > 1:
        print("HATA: Guvenlik geregi token komut satiri argumani olarak verilemez.")
        print("Komutu parametresiz calistirin: .\\.venv\\Scripts\\python.exe scripts\\setup_telegram_token.py")
        return 2

    print("=== Nobetci Telegram Bot Guvenli Yerel Kurulum ===")
    print("Token ekranda gorunmeyecek ve PowerShell gecmisine kaydedilmeyecektir.")
    raw = getpass.getpass("BotFather HTTP API Token'ini yapistirip Enter'a basin: ")
    try:
        token = validate_token_format(raw)
    except ValueError as exc:
        print(f"HATA: {exc}")
        return 1

    try:
        client = TelegramBotClient(token)
        me = client.get_me()
    except TelegramApiError as exc:
        print(f"HATA: Telegram dogrulamasi basarisiz ({exc.code}): {exc.message}")
        return 1

    store = TelegramTokenStore(ROOT / "data")
    store.save(token)
    username = me.get("username") or "-"
    print(f"OK: Bot dogrulandi (@{username}) ve token guvenle yerel data/.telegram_bot_token dosyasina kaydedildi.")

    # Profil, komut menusu ve profil fotografini otomatik esitle
    steps = [
        ("setMyName", lambda: (client.set_my_name(BOT_DISPLAY_NAME), client.set_my_name(BOT_DISPLAY_NAME, language_code="tr"))),
        ("setMyDescription", lambda: (client.set_my_description(BOT_DESCRIPTION_TR), client.set_my_description(BOT_DESCRIPTION_TR, language_code="tr"))),
        ("setMyShortDescription", lambda: (client.set_my_short_description(BOT_SHORT_DESCRIPTION_TR), client.set_my_short_description(BOT_SHORT_DESCRIPTION_TR, language_code="tr"))),
        ("setMyCommands", lambda: (client.set_my_commands(list(BOT_COMMANDS_TR)), client.set_my_commands(list(BOT_COMMANDS_TR), language_code="tr"))),
        ("setChatMenuButton", lambda: client.set_chat_menu_button({"type": "commands"})),
    ]
    for label, fn in steps:
        try:
            fn()
            print(f"  [OK] {label}")
        except TelegramApiError as exc:
            print(f"  [UYARI] {label}: {exc.message}")

    if DEFAULT_PROFILE_PHOTO_PATH.is_file():
        try:
            client.set_my_profile_photo(DEFAULT_PROFILE_PHOTO_PATH.read_bytes(), filename="nobetci_profile.jpg")
            print("  [OK] setMyProfilePhoto (Nobetci profil fotografi yuklendi)")
        except TelegramApiError as exc:
            print(f"  [UYARI] setMyProfilePhoto ({exc.message})")
            print("  -> Gerekirse @BotFather uzerinden /setuserpic ile tools\\nobetci-telegram-profile.jpg dosyasini yukleyebilirsiniz.")

    print("\nKurulum tamamlandi. Simdi Nobetci yonetici panelinden 'Sahip Hesabini Eslestir' adimini tamamlayabilirsiniz.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
