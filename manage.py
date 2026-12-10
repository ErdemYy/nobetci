"""VisionGuard yonetim komutlari (terminalden, parola gizli girilir; argumanla/ortamla parola VERILMEZ).

  .\\.venv\\Scripts\\python.exe manage.py create-admin [--username yonetici]
  .\\.venv\\Scripts\\python.exe manage.py set-password
  .\\.venv\\Scripts\\python.exe manage.py status
"""
import argparse
import getpass
import os
import sys

from dotenv import load_dotenv

from app.auth import AuthManager, PasswordPolicyError
from app.config import Config


def _auth() -> AuthManager:
    load_dotenv()
    cfg = Config.from_env(os.environ)
    return AuthManager(cfg.db_path, cfg.data_dir)


def _ask_password() -> str:
    pw = getpass.getpass("Parola (en az 12 karakter): ")
    if pw != getpass.getpass("Parola (tekrar): "):
        print("Parolalar eslesmiyor.", file=sys.stderr)
        sys.exit(1)
    return pw


def read_stdin_password(stream) -> str:
    """Standart girdiden parola okur. Windows PowerShell 5.1 boru hattinin ekledigi UTF-8 BOM ve CR/LF temizlenir."""
    raw = stream.readline()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    return raw.lstrip("﻿").rstrip("\r\n")


def _bootstrap_dev(auth: AuthManager, args) -> int:
    load_dotenv()
    cfg = Config.from_env(os.environ)
    if cfg.lan_mode or cfg.tls_enabled or cfg.host not in ("127.0.0.1", "localhost", "::1"):
        print("Reddedildi: gelistirme hesabi yalnizca LAN/HTTPS KAPALI, yalnizca localhost kurulumunda olusturulur.", file=sys.stderr)
        return 1
    if auth.admin_exists():
        print("Yonetici hesabi zaten var; hicbir sey degistirilmedi (parola icin: manage.py set-password).", file=sys.stderr)
        return 1
    print("=" * 64)
    print("GELISTIRME BOOTSTRAP: kullanici adi 'admin' olan, YALNIZCA localhost icin gecici bir hesap olusturulacak.")
    print("Parolayi (gelistirme icin belirlediginiz basit parola) SIZ yazacaksiniz; kaynak koda gomulu degildir.")
    print("Ilk giriste parola degistirme ekrani ZORUNLUDUR; degistirilene kadar API kullanilamaz ve LAN/HTTPS acilamaz.")
    print("=" * 64)
    if args.password_stdin:
        pw = read_stdin_password(sys.stdin.buffer)
    else:
        if not args.yes and input("Devam etmek icin EVET yazin: ").strip() != "EVET":
            print("Iptal edildi.")
            return 1
        pw = getpass.getpass("Gelistirme parolasi: ")
    auth.create_dev_admin(pw)
    print("Gelistirme yoneticisi olusturuldu: kullanici adi 'admin' (parola: az once girdiginiz). Ilk giriste degistirilecek.")
    return 0


def run_wifi_setup_codes(mac: str, env: dict | None = None, *, out=None, err=None) -> int:
    """ESP32-CAM gecici kurulum AP parolasi ve sahip PIN'ini yalnizca yerel VG_ESP32_TOKEN ile hesaplar.

    Tam sunucu yapilandirmasini (VG_ESP32_URL / kamera IP dogrulamasi) yuklemez;
    boylece eski veya erisilemeyen kamera IP adresinden etkilenmeden cevrimdisi calisir.
    """
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    if env is None:
        load_dotenv()
        src_env = os.environ
    else:
        src_env = env
    token = (src_env.get("VG_ESP32_TOKEN") or "").strip()
    if not token:
        print("Hata: .env icinde VG_ESP32_TOKEN tanimli degil.", file=err)
        return 1
    from app.camera.wifi_fsm import derive_setup_credentials
    try:
        creds = derive_setup_credentials(token, mac)
    except ValueError as exc:
        print("Hata:", exc, file=err)
        return 1
    print(f"Cihaz Kimligi      : {creds.device_id}", file=out)
    print(f"mDNS Adresi        : {creds.mdns_host}", file=out)
    print(f"Kurulum Wi-Fi Agi  : {creds.ap_ssid}", file=out)
    print(f"WPA2 AP Parolasi   : {creds.ap_password}", file=out)
    print(f"Sahip Kurulum Kodu : {creds.owner_pin}", file=out)
    print("NOT: Bu kodlar yalnizca yerel terminalde hesaplanir; ag uzerinden yayinlanmaz.", file=out)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="VisionGuard yonetim araci")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin", help="Ilk (tek) yonetici kullanicisini olusturur")
    c.add_argument("--username", default="admin")
    sub.add_parser("set-password", help="Yonetici parolasini sifirlar (mevcut oturumlar duser)")
    b = sub.add_parser("bootstrap-dev-admin", help="GELISTIRME: 'admin' kullanici adli gecici hesap (ilk giriste parola degisimi zorunlu)")
    b.add_argument("--password-stdin", action="store_true", help="Parolayi standart girdiden oku (etkilesimsiz kurulum)")
    b.add_argument("--yes", action="store_true", help="Onay sorusunu atla")
    w = sub.add_parser("wifi-setup-codes", help="ESP32-CAM gecici kurulum AP parolasini ve sahip kodunu yerel olarak hesaplar")
    w.add_argument("--mac", required=True, help="ESP32-CAM MAC adresi (AA:BB:CC:DD:EE:FF)")
    sub.add_parser("status", help="Yonetici hesabi var mi?")
    args = ap.parse_args()
    if args.cmd == "wifi-setup-codes":
        return run_wifi_setup_codes(args.mac)
    auth = _auth()
    try:
        if args.cmd == "bootstrap-dev-admin":
            return _bootstrap_dev(auth, args)
        if args.cmd == "create-admin":
            auth.create_admin(args.username, _ask_password())
            print(f"Yonetici '{args.username}' olusturuldu. Simdi run.py ile baslatip giris yapabilirsiniz.")
        elif args.cmd == "set-password":
            if not auth.admin_exists():
                print("Yonetici yok; once create-admin calistirin.", file=sys.stderr)
                return 1
            auth.set_password(_ask_password())
            print("Parola guncellendi; acik oturumlar sonlandirildi.")
        else:
            a = auth.get_admin()
            print("Yonetici:", a["username"] if a else "YOK (create-admin gerekli)")
    except (PasswordPolicyError, RuntimeError) as exc:
        print("Hata:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
