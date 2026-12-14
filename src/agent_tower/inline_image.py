"""`agent-tower image FILE.png`: draw a PNG inline in the tmux pane it runs in, as sixel.

The browser terminal understands sixel (ttyd's xterm.js ImageAddon, switched on by window_bar.page), and tmux 3.4+
built with sixel keeps the image in the pane's grid: it is drawn again on tab switches and redraws, scrolls with the
text and goes away when the pane is cleared. tmux draws it only for clients that answered its device query with
sixel and whose tty has a pixel size (browser/pixel-size.py gives ttyd's one); every other client sees a
"SIXEL IMAGE" placeholder in its place. `--check` (exit 0/3) says whether any client looking at this pane can show
it, so a caller can offer another way when none can.

Python's standard library only: a small PNG decoder (bit depths up to 8, any colour type, not interlaced; 16-bit is
cut to 8) and a sixel encoder. Nearest-neighbour resizing, so QR codes stay sharp.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
import zlib

# tmux stores an image in cells of the window's pixel size and draws it scaled to each client's. Both are known
# inside tmux (#{window_cell_width}, #{client_cell_width}); these are only for running outside it.
DEFAULT_CELL = (7, 15)      # xterm.js at ttyd's 13 px font (browser/pixel-size.py claims the same)


class ImageError(Exception):
    pass


def read_png(data: bytes) -> tuple[int, int, list[bytes]]:
    """(width, height, rows of RGB bytes). Transparency is laid over black, like the terminal's background."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageError("not a PNG")
    pos, idat, palette, trns = 8, b"", b"", b""
    width = height = depth = ctype = interlace = 0
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    if interlace:
        raise ImageError("interlaced PNGs are not supported")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if not channels or depth not in (1, 2, 4, 8, 16) or not width or not height:
        raise ImageError(f"unsupported PNG (colour type {ctype}, depth {depth})")
    raw = zlib.decompress(idat)
    bpp = max(1, channels * depth // 8)                     # bytes per pixel for the filters
    stride = (width * channels * depth + 7) // 8
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(height):
        kind, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if kind == 1:
                line[x] = (line[x] + a) & 255
            elif kind == 2:
                line[x] = (line[x] + b) & 255
            elif kind == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(_to_rgb(bytes(line), width, depth, ctype, palette, trns))
        prev = line
    return width, height, rows


def _to_rgb(line: bytes, width: int, depth: int, ctype: int, palette: bytes, trns: bytes) -> bytes:
    if depth == 16:
        line, depth = line[::2], 8
    if depth < 8:                                           # unpack 1/2/4-bit samples
        per, mask = 8 // depth, (1 << depth) - 1
        line = bytes((byte >> (8 - depth * (k + 1))) & mask for byte in line for k in range(per))[:width]
        if ctype == 0:
            line = bytes(v * 255 // mask for v in line)
    out = bytearray()
    if ctype == 3:
        alpha = trns
        for v in line[:width]:
            r, g, b = palette[3 * v:3 * v + 3]
            a = alpha[v] if v < len(alpha) else 255
            out += bytes((r * a // 255, g * a // 255, b * a // 255))
    elif ctype == 0:
        for v in line[:width]:
            out += bytes((v, v, v))
    elif ctype == 4:
        for k in range(width):
            v = line[2 * k] * line[2 * k + 1] // 255
            out += bytes((v, v, v))
    elif ctype == 2:
        out = bytearray(line[:3 * width])
    else:
        for k in range(width):
            r, g, b, a = line[4 * k:4 * k + 4]
            out += bytes((r * a // 255, g * a // 255, b * a // 255))
    return bytes(out)


def index(width: int, rows: list[bytes]) -> tuple[list[bytes], list[bytes]]:
    """(palette of RGB triples, rows of palette indices, one byte per pixel): the exact colours if there are at most
    256, else a 6x7x6 colour cube."""
    colours = sorted({row[3 * x:3 * x + 3] for row in rows for x in range(width)})
    if len(colours) <= 256:
        pick = {c: n for n, c in enumerate(colours)}.__getitem__
    else:
        colours = [bytes((r * 51, g * 255 // 6, b * 51)) for r in range(6) for g in range(7) for b in range(6)]
        pick = lambda c: (c[0] * 6 // 256) * 42 + (c[1] * 7 // 256) * 6 + (c[2] * 6 // 256)
    return colours, [bytes(pick(row[3 * x:3 * x + 3]) for x in range(width)) for row in rows]


def resize(width: int, height: int, rows: list[bytes], new_w: int, new_h: int) -> list[bytes]:
    """Nearest-neighbour resize of index rows (no blending, so QR modules stay sharp). Works per source pixel, not
    per output pixel: tmux may need the image several times the size it shows (see render)."""
    counts = [(x + 1) * new_w // width - x * new_w // width for x in range(width)]
    cache: dict[int, bytes] = {}
    out = []
    for y in range(new_h):
        src = y * height // new_h
        if src not in cache:
            row = rows[src]
            cache = {src: b"".join(row[x:x + 1] * k for x, k in enumerate(counts) if k)}
        out.append(cache[src])
    return out


_RUN = re.compile(rb"(.)\1{3,}", re.S)


def to_sixel(palette: list[bytes], rows: list[bytes]) -> bytes:
    """Sixel of index rows. Each band of six rows is built per colour with bytes.translate and big-integer ORs, so
    the cost is per colour and band, not per pixel."""
    width, height = len(rows[0]), len(rows)
    out = [f'\x1bP0;1;0q"1;1;{width};{height}'.encode()]    # P2=1: pixels not painted keep the background
    out += [f"#{n};2;{c[0] * 100 // 255};{c[1] * 100 // 255};{c[2] * 100 // 255}".encode()
            for n, c in enumerate(palette)]
    sixel_chars = bytes(range(63, 127)) + bytes(192)
    for top in range(0, height, 6):
        band = rows[top:top + 6]
        parts = []
        for colour in sorted(set().union(*(set(line) for line in band))):
            bits = 0
            for dy, line in enumerate(band):
                table = bytes(1 << dy if v == colour else 0 for v in range(256))
                bits |= int.from_bytes(line.translate(table), "big")
            data = bits.to_bytes(width, "big").translate(sixel_chars)
            parts.append(b"#%d" % colour + _RUN.sub(lambda m: b"!%d%s" % (len(m.group(0)), m.group(1)), data))
        out.append(b"$".join(parts) + b"-")
    out.append(b"\x1b\\")
    return b"".join(out)


def _tmux(*args: str) -> str:
    try:
        return subprocess.run(("tmux", *args), capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _pair(text: str, default: tuple[int, int]) -> tuple[int, int]:
    try:
        w, h = (int(v) for v in text.split()[:2])
    except ValueError:
        return default
    return (w, h) if w and h else default


def cell_sizes() -> tuple[tuple[int, int], tuple[int, int]]:
    """(the window's cell size in pixels, the drawing client's): tmux stores an image in the first and shows it in
    the second. Outside tmux both are the terminal's, assumed DEFAULT_CELL."""
    pane = os.environ.get("TMUX_PANE")
    if not os.environ.get("TMUX") or not pane:
        return DEFAULT_CELL, DEFAULT_CELL
    window = _pair(_tmux("display-message", "-p", "-t", pane, "#{window_cell_width} #{window_cell_height}"), (16, 32))
    return window, _pair(" ".join(c.split()[1:3]) if (c := next(iter(viewers()), "")) else "", DEFAULT_CELL)


def viewers() -> list[str]:
    """Clients that show this pane's window and can draw sixel: '<name> <cell w> <cell h>' each."""
    pane = os.environ.get("TMUX_PANE")
    if not os.environ.get("TMUX") or not pane:
        return []
    window = _tmux("display-message", "-p", "-t", pane, "#{window_id}").strip()
    out = []
    for line in _tmux("list-clients", "-F", "#{window_id} #{client_name} #{client_cell_width} #{client_cell_height} "
                      "#{client_termfeatures}").splitlines():
        parts = line.split()
        if len(parts) == 5 and parts[0] == window and "sixel" in parts[4].split(",") and parts[2] != "0":
            out.append(" ".join(parts[1:4]))
    return out


def render(data: bytes, cols: int | None = None, caption: str = "", reserve: int = 0) -> tuple[bytes, int]:
    """(sixel bytes, text rows it covers). It shows square pixels, as wide as cols cells (default: the pane), and fits
    under the caption without scrolling the pane, with reserve more text rows left under it."""
    width, height, rows = read_png(data)
    (win_w, win_h), (cli_w, cli_h) = cell_sizes()
    pane_cols, pane_rows = shutil.get_terminal_size((80, 24))
    room = pane_rows - 4 - reserve - sum(-(-max(1, len(line)) // pane_cols) for line in caption.splitlines())
    cols = max(1, min(cols or pane_cols - 1, pane_cols - 1))
    # On screen the image is cols * cli_w pixels wide; keep its shape and fit it in the rows left (tmux rounds it up
    # to whole cells and puts the cursor below it, hence the margin).
    shown_rows = cols * cli_w * height / width / cli_h
    if shown_rows > room:
        cols = max(1, int(cols * max(1, room) / shown_rows))
        shown_rows = cols * cli_w * height / width / cli_h
    # tmux counts cells in the window's pixels: draw it that many window-pixels big.
    new_w, new_h = cols * win_w, max(1, round(shown_rows * win_h))
    palette, indexed = index(width, rows)
    return to_sixel(palette, resize(width, height, indexed, new_w, new_h)), -(-new_h // win_h)


def hold(sixel_for, caption: str) -> int:
    """Keep the image on screen until stopped (SIGTERM, SIGINT, SIGHUP): clear the pane, print the caption and the
    image, and do it again after every resize. tmux drops a pane's images when the pane changes size (zoom, a
    browser window resized, a phone's view of the same tab), so a program that waits while it shows one needs this.
    """
    stop, resized = [], [True]
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.append(1))
    signal.signal(signal.SIGWINCH, lambda *_: resized.append(True))
    while not stop:
        if resized:
            resized.clear()
            time.sleep(0.2)                     # a drag sends many resizes: draw once it settles
            if resized:
                continue
            sys.stdout.buffer.write(b"\x1b[H\x1b[2J" + (caption + "\n").encode() * bool(caption) + sixel_for() + b"\n")
            sys.stdout.flush()
        signal.pause()
    return 0


def main(path: str | None, cols: int | None = None, check: bool = False, keep: bool = False,
         caption: str = "") -> int:
    """Print the image; exit 3 when no client looking at this pane can show it (callers then use another way)."""
    if check:
        return 0 if viewers() else 3
    if not path:
        print("agent-tower image: a PNG file, or --check", file=sys.stderr)
        return 2
    try:
        with open(path, "rb") as f:
            data = f.read()
        sixel, _ = render(data, cols, caption)
    except (OSError, ImageError, zlib.error, struct.error) as error:
        print(f"agent-tower image: {path}: {error}", file=sys.stderr)
        return 1
    if keep:
        return hold(lambda: render(data, cols, caption)[0], caption)
    sys.stdout.buffer.write((caption + "\n").encode() * bool(caption) + sixel + b"\n")
    sys.stdout.flush()
    return 0 if viewers() or not os.environ.get("TMUX") else 3
