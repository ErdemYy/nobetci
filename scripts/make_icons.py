"""Nöbetçi marka isareti: kullanicinin resmi kalkan+goz+sinyal logosundan
uygulama simgeleri (PWA / Apple touch / favicon) ve vektor logo (logo.svg) uretir.

Kaynak gorsel: scripts/nobetci-logo-source.png (seffaf zeminli 1024x1024 RGBA)
  * Ust amblem (kalkan + kamera gozu + 2 mavi sinyal yayi) temizce kirpilir.
  * Koyu lacivert kalkanin hem koyu Obsidian Glass hem acik temada ve iPhone
    ana ekraninda yuksek kontrastla parlamasi icin aydinlik porselen-buz
    beyazi (#FFFFFF -> #E6EFFA) zemin uzerine optik olarak ortalanir.

Calistirma:  .\\.venv\\Scripts\\python.exe scripts\\make_icons.py
"""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "nobetci-logo-source.png"
OUT = ROOT.parent / "app" / "web" / "static" / "pwa"

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96" role="img" aria-label="Nöbetçi">
  <defs>
    <linearGradient id="nb-tile" x1="8" y1="4" x2="88" y2="94" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#FFFFFF"/>
      <stop offset="0.58" stop-color="#F3F7FD"/>
      <stop offset="1" stop-color="#E4EEF9"/>
    </linearGradient>
    <linearGradient id="nb-shield-dark" x1="20" y1="12" x2="54" y2="82" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#0A2858"/>
      <stop offset="0.55" stop-color="#071B3D"/>
      <stop offset="1" stop-color="#04122B"/>
    </linearGradient>
    <linearGradient id="nb-shield-blue" x1="36" y1="78" x2="76" y2="28" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#007BFF"/>
      <stop offset="0.5" stop-color="#0094FF"/>
      <stop offset="1" stop-color="#082D6B"/>
    </linearGradient>
    <linearGradient id="nb-arc" x1="50" y1="26" x2="70" y2="42" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#0095FF"/>
      <stop offset="1" stop-color="#0066E6"/>
    </linearGradient>
    <radialGradient id="nb-iris" cx="44%" cy="40%" r="58%">
      <stop offset="0" stop-color="#70D6FF"/>
      <stop offset="0.42" stop-color="#0E88F0"/>
      <stop offset="0.78" stop-color="#0A2F6E"/>
      <stop offset="1" stop-color="#061633"/>
    </radialGradient>
  </defs>
  <!-- Aydinlik cam-porselen kare zemin -->
  <rect width="96" height="96" rx="22" fill="url(#nb-tile)"/>
  <rect x="1.25" y="1.25" width="93.5" height="93.5" rx="20.75" fill="none" stroke="#0A2858" stroke-opacity=".10" stroke-width="1.5"/>

  <!-- Guvenlik kalkani (sol/ust koyu lacivert hat) -->
  <path d="M48 11.5 C55 17.5 64.5 21 75.5 22.8 V42.5 C75.5 61.5 63.8 75.6 48 84.5 C32.2 75.6 20.5 61.5 20.5 42.5 V22.8 C31.5 21 41 17.5 48 11.5 Z" fill="url(#nb-shield-dark)"/>
  <!-- Kalkan ic boslugu -->
  <path d="M48 18.8 C54 23.4 61.8 26.2 69.5 27.6 V42.5 C69.5 57.6 60.4 69.2 48 76.6 C35.6 69.2 26.5 57.6 26.5 42.5 V27.6 C34.2 26.2 42 23.4 48 18.8 Z" fill="#F8FBFF"/>
  <!-- Sag-alt parlak mavi dinamik kusak -->
  <path d="M75.5 34.5 V42.5 C75.5 61.5 63.8 75.6 48 84.5 C44.2 82.4 40.7 79.9 37.6 77.0 C53.8 73.5 67.2 60.6 70.0 42.5 Z" fill="url(#nb-shield-blue)"/>

  <!-- Ust sag 2 mavi sinyal yayi -->
  <path d="M51.5 28.4 A16.5 16.5 0 0 1 67.4 37.8" fill="none" stroke="url(#nb-arc)" stroke-width="3.4" stroke-linecap="round"/>
  <path d="M53.6 34.8 A10.8 10.8 0 0 1 63.4 40.8" fill="none" stroke="url(#nb-arc)" stroke-width="3.2" stroke-linecap="round"/>

  <!-- Goz ust kapak kemeri -->
  <path d="M22.8 53.2 C30.5 40.2 41.2 35.8 52.8 38.6 C59.8 40.3 65.2 44.2 68.5 49.4 C62.2 45.2 55.6 43.0 48.0 43.0 C38.6 43.0 30.8 47.0 24.4 55.6 Z" fill="#061938"/>

  <!-- Kamera goz mercegi -->
  <circle cx="48" cy="57.2" r="12.2" fill="#061938"/>
  <circle cx="48" cy="57.2" r="9.0" fill="url(#nb-iris)"/>
  <circle cx="48" cy="57.2" r="4.6" fill="#041026"/>
  <circle cx="44.8" cy="54.0" r="2.1" fill="#FFFFFF" fill-opacity=".92"/>
  <circle cx="51.2" cy="60.4" r="1.1" fill="#8CD8FF" fill-opacity=".75"/>
</svg>
"""


def _extract_emblem() -> Image.Image:
    """Kaynak 1024x1024 RGBA gorselden yalnizca ust kalkan+goz+sinyal amblemini kirpar."""
    im = Image.open(SOURCE).convert("RGBA")
    arr = np.array(im)
    # Ust amblem y=0..675 bolgesinde, yazi y=689+ bolgesinde
    upper = arr[:676, :, :]
    alpha_mask = upper[:, :, 3] > 12
    ys = np.where(alpha_mask.any(axis=1))[0]
    xs = np.where(alpha_mask.any(axis=0))[0]
    pad = 4
    y0 = max(0, int(ys[0]) - pad)
    y1 = min(upper.shape[0], int(ys[-1]) + pad + 1)
    x0 = max(0, int(xs[0]) - pad)
    x1 = min(upper.shape[1], int(xs[-1]) + pad + 1)
    return im.crop((x0, y0, x1, y1))


def _build_tile(s: int) -> Image.Image:
    """Aydinlik porselen-buz beyazi gradyan zemin (#FFFFFF -> #F3F7FD -> #E4EEF9)."""
    y, x = np.mgrid[0:s, 0:s].astype(np.float32)
    x0, y0, x1, y1 = 0.08 * s, 0.04 * s, 0.92 * s, 0.98 * s
    dx, dy = x1 - x0, y1 - y0
    t = np.clip(((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy), 0.0, 1.0)

    c0 = np.array([255.0, 255.0, 255.0], dtype=np.float32)
    c1 = np.array([243.0, 247.0, 253.0], dtype=np.float32)
    c2 = np.array([228.0, 238.0, 249.0], dtype=np.float32)

    t1 = np.clip(t / 0.58, 0.0, 1.0)[..., None]
    t2 = np.clip((t - 0.58) / 0.42, 0.0, 1.0)[..., None]
    rgb = np.where(t[..., None] < 0.58, c0 * (1 - t1) + c1 * t1, c1 * (1 - t2) + c2 * t2)
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").convert("RGBA")


def render_icon(emblem: Image.Image, size: int, *, rounded: bool, scale: float) -> Image.Image:
    work = max(size * 2, 1024)
    img = _build_tile(work)

    # Amblemi orantili olarak olcekle ve optik olarak ortala
    ew, eh = emblem.size
    target_h = int(round(work * scale))
    target_w = int(round(ew * (target_h / eh)))
    em_resized = emblem.resize((target_w, target_h), Image.Resampling.LANCZOS)

    px = (work - target_w) // 2
    py = (work - target_h) // 2
    img.alpha_composite(em_resized, (px, py))

    if rounded:
        r = int(round(work * (22.0 / 96.0)))
        border = Image.new("RGBA", (work, work), (0, 0, 0, 0))
        bd = ImageDraw.Draw(border)
        inset = max(2, int(round(work * (1.25 / 96.0))))
        bd.rounded_rectangle(
            (inset, inset, work - inset, work - inset),
            radius=max(1, r - inset),
            outline=(10, 40, 88, 28),
            width=max(2, int(round(work * (1.5 / 96.0)))),
        )
        img = Image.alpha_composite(img, border)

        mask = Image.new("L", (work, work), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, work - 1, work - 1), radius=r, fill=255)
        img.putalpha(mask)
        return img.resize((size, size), Image.Resampling.LANCZOS)

    return img.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    emblem = _extract_emblem()

    render_icon(emblem, 512, rounded=True, scale=0.78).save(OUT / "icon-512.png", optimize=True)
    render_icon(emblem, 192, rounded=True, scale=0.78).save(OUT / "icon-192.png", optimize=True)
    render_icon(emblem, 32, rounded=True, scale=0.82).save(OUT / "favicon-32.png", optimize=True)
    render_icon(emblem, 512, rounded=False, scale=0.66).save(OUT / "icon-maskable-512.png", optimize=True)
    render_icon(emblem, 180, rounded=False, scale=0.78).save(OUT / "apple-touch-icon.png", optimize=True)
    # Telegram profil fotografi: 1024x1024 opak JPEG, yuvarlak kirpma icin guvenli bosluk (scale=0.60)
    tg_profile = render_icon(emblem, 1024, rounded=False, scale=0.60)
    tg_profile.save(OUT / "telegram-profile.jpg", format="JPEG", quality=95, subsampling=0)
    tools_dir = ROOT.parent / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    tg_profile.save(tools_dir / "nobetci-telegram-profile.jpg", format="JPEG", quality=95, subsampling=0)
    (OUT / "logo.svg").write_text(SVG, encoding="utf-8")
    print("OK:", sorted(p.name for p in OUT.glob("*")))


if __name__ == "__main__":
    main()
