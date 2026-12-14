#!/usr/bin/env python3
"""Give the browser terminal's tty a pixel size, so tmux draws sixel images (`agent-tower image`).

ttyd sets only columns and rows on its pty; the pixel size stays 0. tmux 3.4+ takes a client's cell size from that
pixel size alone, and with 0 it draws a "SIXEL IMAGE" text placeholder instead of the image. attach-session.sh
starts this next to the tmux client: on every resize (SIGWINCH, which reaches this process group too) it fills in
the pixel size from the page's cell size, 7x15 CSS pixels for xterm.js at ttyd's 13 px font. The resize this makes
sends a second SIGWINCH, and tmux reads the size again. It exits when the terminal goes away.
"""
import fcntl
import os
import signal
import struct
import sys
import termios

CELL = (7, 15)


def fix(fd: int) -> None:
    rows, cols, xpixel, ypixel = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    if rows and cols and not (xpixel and ypixel):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * CELL[0], rows * CELL[1]))


def main() -> int:
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return 0
    parent = os.getppid()
    signal.signal(signal.SIGWINCH, lambda *_: fix(fd))
    signal.signal(signal.SIGALRM, lambda *_: None)
    try:
        fix(fd)
        while os.getppid() == parent:      # the tmux client (attach-session.sh execs it); reparented once it's gone
            signal.alarm(60)
            signal.pause()
    except OSError:                         # the tty went away
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
