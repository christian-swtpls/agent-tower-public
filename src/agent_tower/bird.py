"""The tower mascot: a pixel-art drinking bird (half-block, 256 colours) that acts out the tower's mood.

Pure rendering, no Textual: `Bird.render_frame()` returns a rich Text 20 cells x 8 rows (20x16 pixels).
Moods: "needs" (head up, hat flashes yellow, "!"), "working" (dips; faster with more sessions),
"background" (slow lazy dip), "idle" (still, z z drifting up).

Hand-drawn frames: if PNG sprite sheets exist in ASSETS (made in Piskel, 20x16 px frames, scale 1),
they replace the rotated procedural sprite and are hot-reloaded when they change:
  bird_dip.png    the dip cycle played while working (frame 0 = upright rest; any number of frames)
  bird_needs.png  1-2 frames alternated when something needs you
  bird_idle.png   1+ frames looped slowly when everything is idle
Frames are read row-major from any grid layout; fully transparent frames are skipped; transparent
pixels show the background. `python -m agent_tower.bird export [DIR]` writes starter sheets.
"""
from __future__ import annotations

import math
import os
import struct
import sys
import zlib
from functools import lru_cache
from pathlib import Path

from rich.style import Style
from rich.text import Text

# upright moving part; pivot at (PX, PY) of this grid
SPRITE = [
    "..KKK....",
    "..KKK....",
    ".KKKKK...",
    ".RRRRR...",
    ".RRRRRYY.",
    ".RRRRR...",
    "..RRR....",
    "...B.....",
    "...B.....",
    "...B.....",
    "...B.....",
    "..PPP....",
    ".PPPPP...",
    ".PPPPP...",
    "..PPP....",
]
PX, PY = 3, 9
COL = {"K": 232, "R": 196, "Y": 220, "B": 117, "P": 161, "S": 245, "G": 152, "W": 33, "T": 94, "H": 226}
BG = 236               # a shade lighter than the tower background (234), so the bird sits in a subtle panel
W, H = 20, 16
CX, CY = 6, 9          # pivot on the canvas
ANGLE_STEP = 5         # frames are cached per 5 degrees


@lru_cache(maxsize=64)
def pixels(angle: int, hat: str = "K") -> tuple[tuple[int, ...], ...]:
    c: list[list[int]] = [[BG] * W for _ in range(H)]
    for x in range(W):
        c[15][x] = COL["T"]
    gx = CX + 4                                     # glass of water, under the beak when dipped
    for y in range(10, 15):
        c[y][gx] = c[y][gx + 4] = COL["G"]
        for x in range(gx + 1, gx + 4):
            c[y][x] = COL["W"] if y >= 11 else BG
    for x in range(gx, gx + 5):
        c[14][x] = COL["G"]
    for y in range(CY, 15):                         # stand
        d = (y - CY) // 2
        c[y][CX - 1 - d] = c[y][CX + 1 + d] = COL["S"]
    a = math.radians(angle)
    ca, sa = math.cos(a), math.sin(a)
    for y in range(H - 1):                          # inverse-rotate so the sprite stays solid
        for x in range(W):
            dx, dy = x - CX, y - CY
            sx, sy = round(dx * ca + dy * sa + PX), round(-dx * sa + dy * ca + PY)
            if 0 <= sy < len(SPRITE) and 0 <= sx < len(SPRITE[0]) and SPRITE[sy][sx] != ".":
                ch = SPRITE[sy][sx]
                c[y][x] = COL[hat if ch == "K" else ch]
    return tuple(tuple(r) for r in c)


@lru_cache(maxsize=4096)
def _style(top: int | str, bot: int | str) -> Style:
    def c(v):
        return f"color({v})" if isinstance(v, int) else v
    return Style(color=c(top), bgcolor=c(bot))


def dip_angle(p: float) -> float:
    """p = phase in [0,1): slow wobbling tilt, quick dip into the glass, damped swing back."""
    if p < 0.6:
        return 15 * math.sin(p * 20) * (1 - p) + p / 0.6 * 55
    if p < 0.75:
        return 55 + (p - 0.6) / 0.15 * 30
    q = (p - 0.75) / 0.25
    return 85 * (1 - q) + 20 * math.sin(q * 12) * (1 - q)


ASSETS = Path(__file__).parent / "assets"
FW, FH = W, H          # frame size in the sprite sheets
Frame = tuple[tuple[int | str, ...], ...]   # rows of pixels: 256-colour int or "#rrggbb"


def read_png(path: Path) -> tuple[int, int, list[list[tuple[int, int, int, int]]]]:
    """Minimal PNG decoder (8-bit RGBA/RGB/grey/palette, no interlace): enough for Piskel exports."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, plte, trns = 8, b"", b"", b""
    while pos < len(data):
        n, typ = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
        elif typ == b"PLTE":
            plte = chunk
        elif typ == b"tRNS":
            trns = chunk
        elif typ == b"IDAT":
            idat += chunk
        elif typ == b"IEND":
            break
    if depth != 8 or interlace:
        raise ValueError("only 8-bit non-interlaced PNGs are supported")
    bpp = {6: 4, 2: 3, 0: 1, 4: 2, 3: 1}[ctype]
    raw = zlib.decompress(idat)
    stride = w * bpp
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(h):
        f, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        px = []
        for x in range(w):
            p = line[x * bpp:(x + 1) * bpp]
            if ctype == 6:
                px.append(tuple(p))
            elif ctype == 2:
                px.append((p[0], p[1], p[2], 255))
            elif ctype == 0:
                px.append((p[0], p[0], p[0], 255))
            elif ctype == 4:
                px.append((p[0], p[0], p[0], p[1]))
            else:
                k = p[0]
                px.append((plte[3 * k], plte[3 * k + 1], plte[3 * k + 2], trns[k] if k < len(trns) else 255))
        rows.append(px)
    return w, h, rows


def write_png(path: Path, rows: list[list[tuple[int, int, int, int]]]) -> None:
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\x00" + bytes(v for px in r for v in px) for r in rows)

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def load_sheet(path: Path) -> list[Frame]:
    w, h, rows = read_png(path)
    if w % FW or h % FH:
        raise ValueError(f"{path.name}: {w}x{h} is not a grid of {FW}x{FH} frames (export at scale 1)")
    frames = []
    for gy in range(h // FH):
        for gx in range(w // FW):
            cells = [[rows[gy * FH + y][gx * FW + x] for x in range(FW)] for y in range(FH)]
            if all(p[3] == 0 for r in cells for p in r):
                continue                                # empty padding frame
            frames.append(tuple(tuple(BG if p[3] < 128 else "#%02x%02x%02x" % p[:3] for p in r) for r in cells))
    return frames


class Sprites:
    """Hand-drawn sheets from a directory; reload() picks up edits (cheap mtime check)."""

    NAMES = ("dip", "needs", "idle")

    def __init__(self, folder: Path = ASSETS):
        self.folder = folder
        self.sheets: dict[str, list[Frame]] = {}
        self._mtimes: dict[str, float] = {}
        self.error: str | None = None
        self.reload()

    def reload(self) -> bool:
        """Returns True if anything changed."""
        mt = {}
        for n in self.NAMES:
            f = self.folder / f"bird_{n}.png"
            try:
                mt[n] = f.stat().st_mtime
            except OSError:
                pass
        if mt == self._mtimes:
            return False
        self._mtimes = mt
        sheets, self.error = {}, None
        for n in mt:
            try:
                fr = load_sheet(self.folder / f"bird_{n}.png")
                if fr:
                    sheets[n] = fr
            except Exception as e:                      # half-written file etc: keep going without it
                self.error = f"bird_{n}.png: {e}"
        self.sheets = sheets
        return True

    @property
    def ok(self) -> bool:
        return "dip" in self.sheets


def cycle_durations(n: int) -> list[float]:
    """Relative time per dip-cycle frame: rest upright longer, the rest evenly."""
    return [2.5] + [1.0] * (n - 1) if n > 1 else [1.0]


def frame_at(phase: float, n: int) -> int:
    d = cycle_durations(n)
    t, acc = phase * sum(d), 0.0
    for i, x in enumerate(d):
        acc += x
        if t < acc:
            return i
    return n - 1


class Bird:
    PERIOD_S = 4.0

    def __init__(self, sprites: Sprites | None = None) -> None:
        self.sprites = sprites
        self.mood = "idle"
        self.working = 0
        self.phase = 0.0
        self.t = 0.0

    def set_mood(self, needs: int, working: int, background: int) -> None:
        self.mood = "needs" if needs else "working" if working else "background" if background else "idle"
        self.working = working

    @property
    def speed(self) -> float:
        if self.mood == "working":
            return min(2.5, 1 + 0.3 * (self.working - 1))
        return 0.4 if self.mood == "background" else 0.0

    def advance(self, dt: float) -> None:
        self.t += dt
        self.phase = (self.phase + dt * self.speed / self.PERIOD_S) % 1.0
        if self.mood in ("needs", "idle"):          # settle upright
            self.phase = 0.0

    def key(self) -> tuple:
        """Cheap identity of what render_frame() would draw; unchanged key = skip the redraw."""
        sp = self.sprites
        if sp and sp.ok:
            if self.mood == "needs" and "needs" in sp.sheets:
                fr = sp.sheets["needs"]
                return ("needs", int(self.t * 3) % len(fr), -1)
            if self.mood == "idle" and "idle" in sp.sheets:
                fr = sp.sheets["idle"]
                return ("idle", int(self.t * 1.5) % len(fr), int(self.t * 1.5) % 6)
            flash = int(self.t * 3) % 2 if self.mood == "needs" else 0
            zz = int(self.t * 1.5) % 6 if self.mood == "idle" else -1
            idx = frame_at(self.phase, len(sp.sheets["dip"])) if self.speed else 0
            return ("dip", idx, zz, flash)
        angle = int(round(dip_angle(self.phase) / ANGLE_STEP)) * ANGLE_STEP if self.speed else 0
        flash = int(self.t * 3) % 2 if self.mood == "needs" else 0
        zz = int(self.t * 1.5) % 6 if self.mood == "idle" else -1
        return angle, flash, zz

    def render_frame(self, scale: int = 1) -> Text:
        """scale 1: half-block cells (20x8 cells). scale 2: each pixel a solid 2x1-cell block (40x16 cells,
        square pixels, no half-block seams)."""
        k = self.key()
        if isinstance(k[0], str):                       # hand-drawn sheet
            sheet, idx, zz = k[0], k[1], k[2]
            flash = k[3] if len(k) > 3 else (idx % 2 if sheet == "needs" else 0)
            px = self.sprites.sheets[sheet][idx]
            if sheet == "needs" and len(self.sprites.sheets["needs"]) > 1:
                flash = -1                              # the drawing flashes itself; no "!" overlay needed
            sleeping_drawn = sheet == "idle"
        else:
            angle, flash, zz = k
            px = pixels(angle, "H" if flash else "K")
            sleeping_drawn = False
        # overlays in pixel coordinates (pixel row, pixel col)
        overlay: dict[tuple[int, int], tuple[str, str]] = {}
        if self.mood == "needs" and flash != -1:
            overlay[(0, 10)] = ("!", f"bold color({226 if flash else 220}) on color({BG})")
        if zz >= 0 and not sleeping_drawn:              # two z's drifting up from the head
            for i, start in enumerate((0, 3)):
                n = (zz + start) % 6
                if n < 4:
                    overlay[(2 * (3 - n), 9 + n // 2 + i)] = ("z" if n < 2 else "Z", f"bold color(255) on color({BG})")
        t = Text(no_wrap=True)
        if scale >= 2:
            for y in range(H):
                for x in range(W):
                    if (y, x) in overlay:
                        ch, st = overlay[(y, x)]
                        t.append(ch + " ", style=st)
                    else:
                        t.append("  ", style=_style(px[y][x], px[y][x]))
                if y < H - 1:
                    t.append("\n")
            return t
        for row in range(H // 2):
            for x in range(W):
                if (2 * row, x) in overlay:
                    ch, st = overlay[(2 * row, x)]
                    t.append(ch, style=st)
                else:
                    t.append("▀", style=_style(px[2 * row][x], px[2 * row + 1][x]))
            if row < H // 2 - 1:
                t.append("\n")
        return t


def _xterm_rgb(i: int) -> tuple[int, int, int]:
    if i >= 232:
        v = 8 + 10 * (i - 232)
        return v, v, v
    i -= 16
    lv = [0, 95, 135, 175, 215, 255]
    return lv[i // 36], lv[(i // 6) % 6], lv[i % 6]


def _hex(v: int | str) -> str | None:
    """A pixel for the browser: "#rrggbb", or None where the background shows through."""
    if v == BG:
        return None
    return v if isinstance(v, str) else "#%02x%02x%02x" % _xterm_rgb(v)


def frames_json(folder: Path = ASSETS) -> dict:
    """The bird's frames for Tower control in the browser (`agent-tower bird --json`): the hand-drawn sheets, or the
    rotated sprite sampled over one dip cycle. Each frame is 16 rows of 20 pixels, "#rrggbb" or null."""
    sprites = Sprites(folder)
    if sprites.ok:
        sheets = {name: [[[_hex(p) for p in row] for row in frame] for frame in frames]
                  for name, frames in sprites.sheets.items()}
        return {"width": W, "height": H, "drawn": True, **sheets}
    dip = []
    for i in range(12):
        angle = int(round(dip_angle(i / 12) / ANGLE_STEP)) * ANGLE_STEP
        dip.append([[_hex(p) for p in row] for row in pixels(angle)])
    needs = [[[_hex(p) for p in row] for row in pixels(0, hat)] for hat in ("K", "H")]
    return {"width": W, "height": H, "drawn": False, "dip": dip, "needs": needs}


def export_starters(folder: Path) -> list[Path]:
    """Write bird_dip/needs/idle.png from the procedural sprite, as a base to repaint in Piskel."""
    folder.mkdir(parents=True, exist_ok=True)

    def to_rgba(px, transparent_bg=True):
        return [[(0, 0, 0, 0) if (v == BG and transparent_bg) else (*_xterm_rgb(v), 255) for v in r] for r in px]

    def sheet(frames):
        return [sum((f[y] for f in frames), []) for y in range(FH)]
    out = []
    plan = {"dip": [pixels(a) for a in (0, 15, 30, 45, 60, 75, 85, 85, 50, 20, -8)],
            "needs": [pixels(0, "K"), pixels(0, "H")],
            "idle": [pixels(0)]}
    for name, frames in plan.items():
        p = folder / f"bird_{name}.png"
        write_png(p, sheet([to_rgba(f) for f in frames]))
        out.append(p)
    return out


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "export":
        for p in export_starters(Path(sys.argv[2]) if len(sys.argv) > 2 else ASSETS):
            print(p)
    else:
        print("usage: python -m agent_tower.bird export [DIR]")
