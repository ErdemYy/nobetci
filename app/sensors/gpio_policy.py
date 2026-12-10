"""AI-Thinker ESP32-CAM + OV5640 GPIO uygunluk ve cakisma dogrulama kurallari."""
from __future__ import annotations

from typing import Dict, FrozenSet, Optional

# camera_pins.h (CAMERA_MODEL_AI_THINKER) ile birebir eslesen OV5640 kamera pinleri
AI_THINKER_CAMERA_PINS: FrozenSet[int] = frozenset({
    0,   # XCLK + UART indirme boot strapping
    5,   # Y2
    18,  # Y3
    19,  # Y4
    21,  # Y5
    22,  # PCLK
    23,  # HREF
    25,  # VSYNC
    26,  # SIOD (SCCB SDA)
    27,  # SIOC (SCCB SCL)
    32,  # PWDN
    34,  # Y8
    35,  # Y9
    36,  # Y6
    39,  # Y7
})

# Kamera disinda sistem/boot/PSRAM/flas tarafindan rezerve edilen pinler
AI_THINKER_RESERVED_PINS: Dict[int, str] = {
    1:  "UART0 TX (USB-TTL programlama/seri log)",
    2:  "Boot strapping (indirme modunda LOW/serbest olmali) + SD DATA0",
    3:  "UART0 RX (USB-TTL programlama/seri log)",
    4:  "Yerlesik yuksek parlaklikli flas LED + SD DATA1",
    6:  "Dahili SPI Flash",
    7:  "Dahili SPI Flash",
    8:  "Dahili SPI Flash",
    9:  "Dahili SPI Flash",
    10: "Dahili SPI Flash",
    11: "Dahili SPI Flash",
    12: "MTDI boot strapping (HIGH olursa flash 1.8V'a gecer ve kart acilmaz!)",
    16: "PSRAM CS (OV5640 ve 3 MP QXGA tamponu icin PSRAM aktif)",
    33: "Yerlesik kirmizi durum LED (header pinine cikmaz)",
}

# AI-Thinker ESP32-CAM'de microSD kullanilmadiginda serbest kalan guvenli yardimci header pinleri
AI_THINKER_SAFE_AUX_PINS: FrozenSet[int] = frozenset({13, 14, 15})

DEFAULT_PIR_GPIO = 13
DEFAULT_BUZZER_GPIO = 14


def validate_aux_gpios(
    pir_gpio: int,
    buzzer_gpio: int,
    *,
    pir_enabled: bool = True,
    buzzer_enabled: bool = False,
) -> Optional[str]:
    """PIR ve buzzer pinlerini OV5640/PSRAM/boot kurallarina gore dogrular.

    Gecerliyse None, cakisma/guvensiz pin varsa aciklayici hata metni dondurur.
    """
    checks = []
    if pir_enabled:
        checks.append(("PIR", pir_gpio))
    # Buzzer donanimi kapali olsa bile yapilandirilan aday pin guvenli olmalidir
    checks.append(("Buzzer", buzzer_gpio))

    for label, pin in checks:
        if not isinstance(pin, int) or isinstance(pin, bool):
            return f"{label} GPIO numarasi tamsayi olmali"
        if pin in AI_THINKER_CAMERA_PINS:
            return f"{label} icin GPIO{pin} OV5640 kamera piniyle cakisiyor"
        if pin in AI_THINKER_RESERVED_PINS:
            return f"{label} icin GPIO{pin} kullanilamaz: {AI_THINKER_RESERVED_PINS[pin]}"
        if pin not in AI_THINKER_SAFE_AUX_PINS:
            return (
                f"{label} icin GPIO{pin} AI-Thinker ESP32-CAM guvenli yardimci pin "
                f"listesinde degil (izinli: {sorted(AI_THINKER_SAFE_AUX_PINS)})"
            )

    if pir_gpio == buzzer_gpio:
        return f"PIR ve Buzzer ayni GPIO{pir_gpio} pinine atanamaz"

    return None
