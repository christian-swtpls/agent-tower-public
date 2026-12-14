"""`agent-tower qr URL`: a sign-in panel in the tmux pane it runs in. A caption, the QR code of URL as an image
(`agent-tower image`'s sixel), the one-time code if there is one, and links: one for the tower's browser, one for
another browser, both short OSC 8 links with the long URL behind them (a ~700-character Google URL does not survive
being copied from a terminal, which is why it is a QR code).

Shown once, or with --hold kept on screen: redrawn after every resize (tmux drops images then) and when someone
starts looking at the tab, at that device's cell size. A script that waits for the sign-in starts it in the
background and kills it afterwards. It reads no input unless --keys: a script that reads the terminal itself (gcloud's
pasted code) copies with `agent-tower qr --copy TEXT`, which puts TEXT on the clipboard of the user's device (OSC 52
through tmux; the browser terminal does the rest).

Exit 3 when no client of this tmux session can draw images: the caller shows its own page or link instead.
"""
from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time

from . import inline_image, qrcode

LINK = "\x1b]8;;%s\x1b\\%s\x1b]8;;\x1b\\"


def can_draw() -> bool:
    """Any client of this pane's session (not only the ones looking now) that answered tmux with sixel."""
    pane = os.environ.get("TMUX_PANE")
    if not os.environ.get("TMUX") or not pane:
        return False
    out = inline_image._tmux("list-clients", "-t", pane, "-F", "#{client_termfeatures}")
    return any("sixel" in line.split(",") for line in out.splitlines())


def copy(text: str) -> bool:
    """TEXT onto the clipboard of the device looking at this tmux (tmux sends OSC 52 to its clients)."""
    return subprocess.run(["tmux", "set-buffer", "-w", "--", text], capture_output=True).returncode == 0


def lines(url: str, code: str = "", local_url: str = "", keys: bool = False, hint: str = "", footer: str = "") -> list[str]:
    """The text under the image."""
    out = []
    if code:
        out.append(f"  Code:  \x1b[1;7m {code} \x1b[0m")
    out.append(f"  ↗ {LINK % (local_url or url, 'Open in the tower browser')}")
    out.append(f"  ↗ {LINK % (url, 'Open in another browser')}")
    if keys:
        out.append("  ⧉ Copy: type " + ("c and press Enter for the code, l for the link" if code
                                          else "c and press Enter for the link"))
    elif hint:
        out.append(f"  {hint}")
    out += footer.splitlines()
    return out


def draw(png: bytes, caption: str, below: list[str], clear: bool) -> None:
    sixel, _ = inline_image.render(png, None, caption, reserve=len(below) + 1)
    out = b"\x1b[H\x1b[2J" if clear else b""
    out += (caption + "\n").encode() * bool(caption) + sixel + b"\n"
    out += ("\n".join(below) + "\n").encode()
    sys.stdout.buffer.write(out)
    sys.stdout.flush()


def main(url: str | None, caption: str = "", code: str = "", local_url: str = "", hold: bool = False,
         keys: bool = False, hint: str = "", footer: str = "", copy_text: str | None = None) -> int:
    if copy_text is not None:
        if copy(copy_text):
            return 0
        print("agent-tower qr: could not copy (no tmux)", file=sys.stderr)
        return 1
    if not url:
        print("agent-tower qr: a URL (or --copy TEXT)", file=sys.stderr)
        return 2
    if not can_draw():
        print("agent-tower qr: no client of this tmux session can draw images", file=sys.stderr)
        return 3
    try:
        png = qrcode.png(qrcode.matrix(url))
    except ValueError as error:
        print(f"agent-tower qr: {error}", file=sys.stderr)
        return 1
    below = lines(url, code, local_url, keys, hint, footer)
    if not hold and not keys:
        draw(png, caption, below, clear=False)
        return 0
    stop, resized = [], [True]
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.append(1))
    signal.signal(signal.SIGWINCH, lambda *_: resized.append(True))
    tty = open("/dev/tty") if keys else None
    seen = False
    while not stop:
        looking = bool(inline_image.viewers())
        if looking and not seen:                 # someone switched to this tab: draw at their cell size
            resized.append(True)
        seen = looking
        if resized:
            resized.clear()
            time.sleep(0.2)                      # a drag sends many resizes: draw once it settles
            if resized:
                continue
            draw(png, caption, below, clear=True)
        try:
            ready = select.select([tty] if tty else [], [], [], 1.0)[0]
            if ready:
                line = tty.readline()
                if not line:
                    tty = None
                else:
                    pick = line.strip().lower()
                    text = {"c": code or url, "l": url}.get(pick)
                    if text and copy(text):
                        print(f"  Copied the {'code' if text == code else 'link'}.", flush=True)
        except (InterruptedError, ValueError):
            pass                                 # a signal interrupted the wait
    return 0
