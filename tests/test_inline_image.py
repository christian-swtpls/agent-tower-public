"""agent-tower image: PNG decoding, sizing for tmux's cell sizes, sixel output; the page turning sixel on; and
browser/pixel-size.py filling in a pty's pixel size."""
import fcntl
import importlib.util
import os
import pty
import struct
import sys
import termios
import zlib
from pathlib import Path

from agent_tower import inline_image as img

ROOT = Path(__file__).resolve().parents[1]


def png(width, height, pixel, ctype=2, depth=8, palette=b"", trns=b"", filt=0):
    """A PNG of width x height whose pixel (x, y) has the raw sample bytes pixel(x, y)."""
    rows = b"".join(bytes([filt]) + b"".join(pixel(x, y) for x in range(width)) for y in range(height))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    extra = (chunk(b"PLTE", palette) if palette else b"") + (chunk(b"tRNS", trns) if trns else b"")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, ctype, 0, 0, 0))
            + extra + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def test_read_png_colour_types():
    w, h, rows = img.read_png(png(2, 2, lambda x, y: bytes([x * 255, y * 255, 7])))
    assert (w, h) == (2, 2) and rows == [b"\x00\x00\x07\xff\x00\x07", b"\x00\xff\x07\xff\xff\x07"]
    _, _, rows = img.read_png(png(2, 1, lambda x, y: bytes([200 * x]), ctype=0))
    assert rows == [b"\x00\x00\x00\xc8\xc8\xc8"]
    # RGBA over black; palette with transparency
    _, _, rows = img.read_png(png(1, 1, lambda x, y: b"\xff\xff\xff\x80", ctype=6))
    assert rows == [b"\x80\x80\x80"]
    _, _, rows = img.read_png(png(2, 1, lambda x, y: bytes([x]), ctype=3, palette=b"\x10\x20\x30\xff\x00\x00",
                                  trns=b"\xff\x00"))
    assert rows == [b"\x10\x20\x30\x00\x00\x00"]


def test_read_png_filters_and_bit_depth():
    # filter 1 (sub): every byte is stored as the difference to the pixel on its left
    _, _, rows = img.read_png(png(3, 1, lambda x, y: b"\x01", ctype=0, filt=1))
    assert rows == [b"\x01\x01\x01\x02\x02\x02\x03\x03\x03"]
    # 1-bit grey: one byte holds 8 pixels
    data = b"\x89PNG\r\n\x1a\n"
    body = struct.pack(">IIBBBBB", 8, 1, 1, 0, 0, 0, 0)

    def chunk(kind, b):
        return struct.pack(">I", len(b)) + kind + b + struct.pack(">I", zlib.crc32(kind + b))
    data += chunk(b"IHDR", body) + chunk(b"IDAT", zlib.compress(b"\x00\xa0")) + chunk(b"IEND", b"")
    assert img.read_png(data)[2] == [b"\xff\xff\xff\x00\x00\x00\xff\xff\xff" + b"\x00\x00\x00" * 5]


def test_read_png_rejects_other_files():
    for data in (b"GIF89a", png(1, 1, lambda x, y: b"\x00", ctype=1)):
        try:
            img.read_png(data)
        except img.ImageError:
            continue
        raise AssertionError("accepted")


def test_resize_is_nearest_neighbour():
    assert img.resize(2, 1, [b"\x00\x01"], 5, 2) == [b"\x00\x00\x01\x01\x01"] * 2
    assert img.resize(1, 3, [b"a", b"b", b"c"], 1, 6) == [b"a", b"a", b"b", b"b", b"c", b"c"]


def test_sixel_bands_and_runs():
    palette, rows = img.index(8, [b"\x00\x00\x00" * 4 + b"\xff\xff\xff" * 4] * 7)
    out = img.to_sixel(palette, rows)
    assert out.startswith(b'\x1bP0;1;0q"1;1;8;7#0;2;0;0;0#1;2;100;100;100') and out.endswith(b"\x1b\\")
    bands = out[out.index(b"#0", 30):-2].split(b"-")[:-1]
    # first band: six rows of colour 0 in the left half ('~' = all six bits), colour 1 on the right
    assert bands[0] == b"#0!4~!4?$#1!4?!4~"
    assert bands[1] == b"#0!4@!4?$#1!4?!4@"   # one row left: bit 0 only


def test_many_colours_use_a_cube():
    rows = [bytes(v for x in range(300) for v in (x % 256, x // 2 % 256, 9))]
    palette, indexed = img.index(300, rows)
    assert len(palette) == 252 and max(indexed[0]) < 252


def test_render_fits_window_and_client_cells(monkeypatch):
    """tmux counts cells in the window's pixel size and draws in the client's: on screen it must stay square."""
    monkeypatch.setattr(img, "cell_sizes", lambda: ((16, 32), (7, 15)))
    monkeypatch.setattr(img.shutil, "get_terminal_size", lambda fallback: os.terminal_size((86, 60)))
    sixel, rows = img.render(png(10, 10, lambda x, y: b"\x00\x00\x00"))
    width, height = (int(v) for v in sixel.split(b'"1;1;')[1].split(b"#")[0].split(b";"))
    assert width == 85 * 16                       # the pane's width, in window pixels
    cells_x, cells_y = width / 16, height / 32
    assert abs(cells_x * 7 - cells_y * 15) <= 15   # square on the client, to a row
    assert rows <= 60 - 4


def test_render_fits_the_pane_height_under_a_caption(monkeypatch):
    monkeypatch.setattr(img, "cell_sizes", lambda: ((7, 15), (7, 15)))
    monkeypatch.setattr(img.shutil, "get_terminal_size", lambda fallback: os.terminal_size((200, 30)))
    _, rows = img.render(png(10, 10, lambda x, y: b"\x00\x00\x00"), caption="scan me")
    assert rows <= 30 - 4 - 1


def test_main_check_and_errors(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(img, "viewers", lambda: [])
    assert img.main(None, check=True) == 3
    monkeypatch.setattr(img, "viewers", lambda: ["/dev/pts/1 7 15"])
    assert img.main(None, check=True) == 0
    bad = tmp_path / "x.png"
    bad.write_bytes(b"nope")
    assert img.main(str(bad)) == 1 and "not a PNG" in capsys.readouterr().err


def test_viewers_only_counts_sixel_clients_on_this_window(monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux,1,0")
    monkeypatch.setenv("TMUX_PANE", "%5")
    out = {"display-message": "@3\n",
           "list-clients": "@3 /dev/pts/1 7 15 bpaste,sixel,title\n@3 /dev/pts/2 0 0 sixel\n"
                           "@4 /dev/pts/3 7 15 sixel\n@3 /dev/pts/4 9 18 bpaste\n"}
    monkeypatch.setattr(img, "_tmux", lambda *args: out[args[0]])
    assert img.viewers() == ["/dev/pts/1 7 15"]


def test_page_turns_on_sixel(monkeypatch, tmp_path):
    sys.path.insert(0, str(ROOT / "browser"))
    import window_bar
    for name in ("window-bar.html", "window-bar.css", "chrome-window.css", "device-tabs.css", "tower-control.css", "web-tabs.css", "side-panel.js", "dagu-panel.js", "dagu-panel.css", "signin-panel.js", "signin-panel.css", "chat-peek.js", "phone-bar.js", "phone-bar.css", "icons.js", "icons.css", "web-tabs.js", "questions-panel.js", "questions-panel.css", "drafts-panel.js", "drafts-panel.css", "speech-panel.js", "speech-panel.css", "score-panel.js", "score-panel.css", "hover-refs.js", "hover-refs.css",
                 "chrome-window.js", "device-tabs.js", "tower-control.js"):
        (tmp_path / name).write_text("")
    (tmp_path / "terminal.html").write_text('<html><head></head><body><script>o={enableSixel:!1,x:1}</script>'
                                            '</body></html>')
    monkeypatch.setattr(window_bar, "ROOT", tmp_path)
    page = window_bar.page().decode()
    assert "enableSixel:!0" in page and "enableSixel:!1" not in page


def test_pixel_size_fills_in_a_pty_without_one():
    spec = importlib.util.spec_from_file_location("pixel_size", ROOT / "browser" / "pixel-size.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 86, 0, 0))
        mod.fix(slave)
        assert struct.unpack("HHHH", fcntl.ioctl(slave, termios.TIOCGWINSZ, b"\0" * 8)) == (40, 86, 86 * 7, 40 * 15)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 86, 1000, 1000))
        mod.fix(slave)                                # a terminal that reports its own size keeps it
        assert struct.unpack("HHHH", fcntl.ioctl(slave, termios.TIOCGWINSZ, b"\0" * 8))[2:] == (1000, 1000)
    finally:
        os.close(master)
        os.close(slave)


def test_page_keeps_reconnecting_after_a_socket_error(monkeypatch, tmp_path):
    """A phone closes the socket with an error first; ttyd would then wait for Enter instead of reconnecting."""
    sys.path.insert(0, str(ROOT / "browser"))
    import window_bar
    for name in ("window-bar.html", "window-bar.css", "chrome-window.css", "device-tabs.css", "tower-control.css", "web-tabs.css", "side-panel.js", "dagu-panel.js", "dagu-panel.css", "signin-panel.js", "signin-panel.css", "chat-peek.js", "phone-bar.js", "phone-bar.css", "icons.js", "icons.css", "web-tabs.js", "questions-panel.js", "questions-panel.css", "drafts-panel.js", "drafts-panel.css", "speech-panel.js", "speech-panel.css", "score-panel.js", "score-panel.css", "hover-refs.js", "hover-refs.css",
                 "chrome-window.js", "device-tabs.js", "tower-control.js"):
        (tmp_path / name).write_text("")
    ttyd = ('t(g(e,"error",(()=>this.doReconnect=!1)));'
            'if(1e3!==e.code&&s)r.showOverlay("Reconnecting..."),t().then(i);else{r.showOverlay("Reconnecting..."),t().then(i)}')
    (tmp_path / "terminal.html").write_text(f"<html><head></head><body><script>{ttyd}</script></body></html>")
    monkeypatch.setattr(window_bar, "ROOT", tmp_path)
    page = window_bar.page().decode()
    assert "this.doReconnect=!1" not in page
    assert page.count("window.ttydRetry(()=>t().then(i))") == 1          # the automatic branch only, not Enter's
    assert page.index("window.ttydRetry=") < page.index("ttydRetry(()=>")  # defined before ttyd's script runs
