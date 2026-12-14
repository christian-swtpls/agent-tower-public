"""A QR code encoder in pure Python (no dependencies): byte mode, error correction level L, versions 1-40.

Used by `agent-tower qr` to draw sign-in codes. `matrix(data)` gives the modules (True = dark); `png(matrix)` a black
on white PNG for `agent-tower image`. Level L is the smallest code, which matters for the ~700-character URLs of
Google sign-ins; the pane is next to the phone, so there is no damage to correct.
"""
from __future__ import annotations

import struct
import zlib

# Per version 1..40, level L: groups of (blocks, codewords per block, data codewords per block).
RS_BLOCKS = (
    ((1,26,19),),
    ((1,44,34),),
    ((1,70,55),),
    ((1,100,80),),
    ((1,134,108),),
    ((2,86,68),),
    ((2,98,78),),
    ((2,121,97),),
    ((2,146,116),),
    ((2,86,68), (2,87,69),),
    ((4,101,81),),
    ((2,116,92), (2,117,93),),
    ((4,133,107),),
    ((3,145,115), (1,146,116),),
    ((5,109,87), (1,110,88),),
    ((5,122,98), (1,123,99),),
    ((1,135,107), (5,136,108),),
    ((5,150,120), (1,151,121),),
    ((3,141,113), (4,142,114),),
    ((3,135,107), (5,136,108),),
    ((4,144,116), (4,145,117),),
    ((2,139,111), (7,140,112),),
    ((4,151,121), (5,152,122),),
    ((6,147,117), (4,148,118),),
    ((8,132,106), (4,133,107),),
    ((10,142,114), (2,143,115),),
    ((8,152,122), (4,153,123),),
    ((3,147,117), (10,148,118),),
    ((7,146,116), (7,147,117),),
    ((5,145,115), (10,146,116),),
    ((13,145,115), (3,146,116),),
    ((17,145,115),),
    ((17,145,115), (1,146,116),),
    ((13,145,115), (6,146,116),),
    ((12,151,121), (7,152,122),),
    ((6,151,121), (14,152,122),),
    ((17,152,122), (4,153,123),),
    ((4,152,122), (18,153,123),),
    ((20,147,117), (4,148,118),),
    ((19,148,118), (6,149,119),),

)

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        for j, c in enumerate(poly):
            nxt[j] ^= c
            nxt[j + 1] ^= _EXP[_LOG[c] + i] if c else 0
        poly = nxt
    return poly


def _remainder(data: list[int], degree: int) -> list[int]:
    gen = _generator(degree)
    msg = list(data) + [0] * degree
    for i in range(len(data)):
        c = msg[i]
        if c:
            for j in range(1, len(gen)):
                if gen[j]:
                    msg[i + j] ^= _EXP[_LOG[gen[j]] + _LOG[c]]
    return msg[len(data):]


def _capacity(version: int) -> int:
    return sum(n * d for n, _, d in RS_BLOCKS[version - 1])


def _codewords(data: bytes, version: int) -> list[int]:
    bits = "0100" + format(len(data), "08b" if version < 10 else "016b") + "".join(format(b, "08b") for b in data)
    total = _capacity(version) * 8
    bits += "0" * min(4, total - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    filled = len(words)
    while len(words) < total // 8:
        words.append((0xEC, 0x11)[(len(words) - filled) % 2])
    blocks, pos = [], 0
    for n, total_cw, data_cw in RS_BLOCKS[version - 1]:
        for _ in range(n):
            chunk = words[pos:pos + data_cw]
            pos += data_cw
            blocks.append((chunk, _remainder(chunk, total_cw - data_cw)))
    out = []
    for i in range(max(len(b[0]) for b in blocks)):
        out += [b[0][i] for b in blocks if i < len(b[0])]
    for i in range(len(blocks[0][1])):
        out += [b[1][i] for b in blocks]
    return out


def _alignment(version: int) -> list[int]:
    if version == 1:
        return []
    n = version // 7 + 2
    size = version * 4 + 17
    step = -(-(size - 13) // (n - 1))                        # the gaps are equal and even, except for version 32
    step = 26 if version == 32 else step + step % 2
    return [6] + [size - 7 - step * i for i in range(n - 2, -1, -1)]


def _bch(value: int, poly: int, bits: int) -> int:
    top = poly.bit_length() - 1
    out = value << top
    for i in range(bits - 1, -1, -1):
        if out >> (i + top) & 1:
            out ^= poly << i
    return (value << top) | out


_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: r * c % 2 + r * c % 3 == 0,
    lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
)


def _build(words: list[int], version: int, mask: int) -> list[list[bool]]:
    n = version * 4 + 17
    m: list[list[bool | None]] = [[None] * n for _ in range(n)]

    def put(r, c, v):
        if 0 <= r < n and 0 <= c < n:
            m[r][c] = v
    for r, c in ((0, 0), (0, n - 7), (n - 7, 0)):            # finders with their separators
        for i in range(-1, 8):
            for j in range(-1, 8):
                ring = max(abs(i - 3), abs(j - 3))
                put(r + i, c + j, 0 <= i <= 6 and 0 <= j <= 6 and ring != 2)
    pos = _alignment(version)
    for r in pos:
        for c in pos:
            if m[r][c] is None:
                for i in range(-2, 3):
                    for j in range(-2, 3):
                        m[r + i][c + j] = max(abs(i), abs(j)) != 1
    for i in range(8, n - 8):                                # timing
        m[6][i] = m[i][6] = i % 2 == 0
    info = _bch((1 << 3) | mask, 0x537, 5) ^ 0x5412          # level L = 01
    for i in range(15):
        bit = bool(info >> i & 1)
        m[i if i < 6 else i + 1 if i < 8 else n - 15 + i][8] = bit
        m[8][n - i - 1 if i < 8 else 15 - i if i < 9 else 14 - i] = bit
    m[n - 8][8] = True
    if version >= 7:
        v = _bch(version, 0x1F25, 6)
        for i in range(18):
            m[i // 3][i % 3 + n - 11] = m[i % 3 + n - 11][i // 3] = bool(v >> i & 1)
    bit_i, row, inc = 0, n - 1, -1
    col = n - 1
    while col > 0:
        if col == 6:
            col -= 1
        while True:
            for k in range(2):
                if m[row][col - k] is None:
                    dark = bit_i < len(words) * 8 and bool(words[bit_i // 8] >> (7 - bit_i % 8) & 1)
                    m[row][col - k] = dark != _MASKS[mask](row, col - k)
                    bit_i += 1
            row += inc
            if row < 0 or row >= n:
                row -= inc
                inc = -inc
                break
        col -= 2
    return m


def _penalty(m: list[list[bool]]) -> int:
    n, score = len(m), 0
    for grid in (m, [list(col) for col in zip(*m)]):
        for line in grid:
            run = 1
            for i in range(1, n + 1):
                if i < n and line[i] == line[i - 1]:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            s = "".join("1" if v else "0" for v in line)
            score += 40 * (s.count("10111010000") + s.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, m))
    return score + abs(dark * 2 - n * n) * 10 // (n * n) * 10


def matrix(data: str | bytes, mask: int | None = None) -> list[list[bool]]:
    """The QR code of data (UTF-8 if text), smallest version that fits; the mask with the lowest penalty unless
    given. Raises ValueError when it is too long (2953 bytes at most)."""
    raw = data.encode() if isinstance(data, str) else data
    for version in range(1, 41):
        if len(raw) * 8 + 4 + (8 if version < 10 else 16) <= _capacity(version) * 8:
            break
    else:
        raise ValueError("too long for a QR code")
    words = _codewords(raw, version)
    if mask is not None:
        return _build(words, version, mask)
    return min((_build(words, version, k) for k in range(8)), key=_penalty)


def png(m: list[list[bool]], scale: int = 8, quiet: int = 4) -> bytes:
    """Black on white 8-bit grey PNG with a quiet zone."""
    size = (len(m) + 2 * quiet) * scale
    rows = []
    for y in range(size):
        r = y // scale - quiet
        line = bytearray(b"\xff" * size)
        if 0 <= r < len(m):
            for c, dark in enumerate(m[r]):
                if dark:
                    line[(c + quiet) * scale:(c + quiet + 1) * scale] = bytes(scale)
        rows.append(b"\x00" + bytes(line))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))
