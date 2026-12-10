"""Saf Python ISO/IEC 18004 QR Kod ureticisi (Byte modu, ECC-M, Surum 1-10, sifir harici bagimlilik).

Desteklenen veri kapasitesi (ECC-M, Byte modu):
  V1=14, V2=26, V3=42, V4=62, V5=84, V6=106, V7=122, V8=152, V9=180, V10=213 bayt.
  Tipik HTTPS sunum baglantilari (~75-120 bayt) icin fazlasiyla yeterlidir.
"""
from __future__ import annotations

from typing import List, Sequence, Tuple

# (version, total_data_codewords, ec_codewords_per_block, blocks_g1, data_cw_g1, blocks_g2, data_cw_g2) — ECC Level M
_VER_M: Tuple[Tuple[int, int, int, int, int, int, int], ...] = (
    (1, 16, 10, 1, 16, 0, 0),
    (2, 28, 16, 1, 28, 0, 0),
    (3, 44, 26, 1, 44, 0, 0),
    (4, 64, 18, 2, 32, 0, 0),
    (5, 86, 24, 2, 43, 0, 0),
    (6, 108, 16, 4, 27, 0, 0),
    (7, 124, 18, 4, 31, 0, 0),
    (8, 154, 22, 2, 38, 2, 39),
    (9, 182, 22, 3, 36, 2, 37),
    (10, 216, 26, 4, 43, 1, 44),
)

# Hizalama deseni merkez koordinatlari (Surum 1-10)
_ALIGN: Tuple[Tuple[int, ...], ...] = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
)


def _gf_mul(x: int, y: int) -> int:
    res = 0
    for _ in range(8):
        if y & 1:
            res ^= x
        hi = x & 0x80
        x = (x << 1) & 0xFF
        if hi:
            x ^= 0x1D  # x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
        y >>= 1
    return res


def _rs_divisor(degree: int) -> List[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for i, c in enumerate(poly):
            nxt[i] ^= c
            nxt[i + 1] ^= _gf_mul(c, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly[1:]


def _rs_remainder(data: Sequence[int], degree: int) -> List[int]:
    div = _rs_divisor(degree)
    rem = [0] * degree
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        for i, d in enumerate(div):
            rem[i] ^= _gf_mul(d, factor)
    return rem


def _append_bits(bits: List[int], val: int, length: int) -> None:
    for shift in range(length - 1, -1, -1):
        bits.append((val >> shift) & 1)


def _choose_version(byte_len: int) -> Tuple[int, int, int, int, int, int, int]:
    for spec in _VER_M:
        ver, total_data = spec[0], spec[1]
        count_bits = 8 if ver <= 9 else 16
        # 4-bit mode (0100) + count_bits + data*8 <= total_data*8
        if 4 + count_bits + byte_len * 8 <= total_data * 8:
            return spec
    raise ValueError("QR kod verisi izinli uzunlugu (213 bayt) asti")


def _build_codewords(payload: bytes) -> Tuple[int, List[int]]:
    ver, total_data, ec_len, g1_blk, g1_cw, g2_blk, g2_cw = _choose_version(len(payload))
    bits: List[int] = []
    _append_bits(bits, 0b0100, 4)  # Byte mode
    _append_bits(bits, len(payload), 8 if ver <= 9 else 16)
    for b in payload:
        _append_bits(bits, b, 8)

    cap_bits = total_data * 8
    _append_bits(bits, 0, min(4, cap_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = [0] * (len(bits) // 8)
    for i in range(len(data_cw)):
        v = 0
        for j in range(8):
            v = (v << 1) | bits[i * 8 + j]
        data_cw[i] = v

    pad_seq = (0xEC, 0x11)
    idx = 0
    while len(data_cw) < total_data:
        data_cw.append(pad_seq[idx & 1])
        idx += 1

    blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    pos = 0
    for count, width in ((g1_blk, g1_cw), (g2_blk, g2_cw)):
        for _ in range(count):
            blk = data_cw[pos : pos + width]
            pos += width
            blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    interleaved: List[int] = []
    max_data = max(len(b) for b in blocks)
    for i in range(max_data):
        for blk in blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_len):
        for ec in ec_blocks:
            interleaved.append(ec[i])
    return ver, interleaved


def _place_function_patterns(ver: int) -> Tuple[List[List[bool]], List[List[bool]]]:
    n = 17 + 4 * ver
    grid = [[False] * n for _ in range(n)]
    func = [[False] * n for _ in range(n)]

    def set_fn(r: int, c: int, dark: bool) -> None:
        if 0 <= r < n and 0 <= c < n:
            grid[r][c] = dark
            func[r][c] = True

    # 3 Finder patterns + separators
    for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < n and 0 <= c < n:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    dark = in_outer and (
                        dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    set_fn(r, c, dark)

    # Timing patterns
    for i in range(8, n - 8):
        dark = (i % 2) == 0
        set_fn(6, i, dark)
        set_fn(i, 6, dark)

    # Alignment patterns
    centers = _ALIGN[ver - 1]
    for r in centers:
        for c in centers:
            if func[r][c]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    set_fn(r + dr, c + dc, dark)

    # Reserve format info areas + dark module
    for i in range(9):
        if i != 6:
            set_fn(8, i, False)
            set_fn(i, 8, False)
    for i in range(8):
        set_fn(8, n - 1 - i, False)
        set_fn(n - 1 - i, 8, False)
    set_fn(n - 8, 8, True)  # Dark module

    # Version info for V7..V10
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vbits = (ver << 12) | rem
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = n - 11 + (i % 3)
            b = i // 3
            set_fn(a, b, bit)
            set_fn(b, a, bit)

    return grid, func


def _place_data(grid: List[List[bool]], func: List[List[bool]], codewords: Sequence[int]) -> None:
    n = len(grid)
    bit_idx = 0
    total_bits = len(codewords) * 8
    up = True
    col = n - 1
    while col >= 1:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if up else range(n)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    if bit_idx < total_bits:
                        cw = codewords[bit_idx >> 3]
                        grid[r][c] = bool((cw >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
                    else:
                        grid[r][c] = False
        up = not up
        col -= 2


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _write_format_bits(grid: List[List[bool]], mask: int) -> None:
    # ECC Level M = 00
    data = (0b00 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = ((data << 10) | rem) ^ 0x5412
    n = len(grid)

    for i in range(6):
        grid[i][8] = bool((bits >> i) & 1)
    grid[7][8] = bool((bits >> 6) & 1)
    grid[8][8] = bool((bits >> 7) & 1)
    grid[8][7] = bool((bits >> 8) & 1)
    for i in range(9, 15):
        grid[8][14 - i] = bool((bits >> i) & 1)

    for i in range(8):
        grid[8][n - 1 - i] = bool((bits >> i) & 1)
    for i in range(8, 15):
        grid[n - 15 + i][8] = bool((bits >> i) & 1)
    grid[n - 8][8] = True


def _penalty(grid: List[List[bool]]) -> int:
    n = len(grid)
    score = 0
    # Rule 1: adjacent modules
    for r in range(n):
        run = 1
        for c in range(1, n):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            else:
                run = 1
    for c in range(n):
        run = 1
        for r in range(1, n):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            else:
                run = 1
    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Rule 4: dark ratio balance
    dark = sum(1 for row in grid for v in row if v)
    k = abs(dark * 20 - n * n * 10) // (n * n)
    score += k * 10
    return score


def encode_qr_matrix(text: str) -> List[List[bool]]:
    """Verilen metni ISO/IEC 18004 QR matrisine (bool[N][N]) kodlar."""
    if not text:
        raise ValueError("QR kod icerigi bos olamaz")
    payload = text.encode("utf-8")
    ver, codewords = _build_codewords(payload)
    base, func = _place_function_patterns(ver)
    _place_data(base, func, codewords)

    best_grid: List[List[bool]] = []
    best_pen = 10**9
    n = len(base)
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(n):
            for c in range(n):
                if not func[r][c] and _mask_bit(mask, r, c):
                    cand[r][c] = not cand[r][c]
        _write_format_bits(cand, mask)
        p = _penalty(cand)
        if p < best_pen:
            best_pen = p
            best_grid = cand
    return best_grid


def qr_svg(text: str, *, scale: int = 8, border: int = 4) -> str:
    """Yuksek kontrastli, CSP uyumlu saf SVG QR kod dondurur."""
    mat = encode_qr_matrix(text)
    n = len(mat)
    size = (n + border * 2) * scale
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{size}" height="{size}" shape-rendering="crispEdges" role="img" aria-label="Sunum QR Kodu">',
        f'<rect width="{size}" height="{size}" fill="#FFFFFF"/>',
        '<path fill="#0B1220" d="',
    ]
    cmds = []
    for r, row in enumerate(mat):
        y = (r + border) * scale
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                x = (start + border) * scale
                w = (c - start) * scale
                cmds.append(f"M{x},{y}h{w}v{scale}h-{w}z")
            else:
                c += 1
    parts.append("".join(cmds))
    parts.append('"/></svg>')
    return "".join(parts)
