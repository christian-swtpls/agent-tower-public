"""agent-tower qr: the QR encoder (checked against qrcode-terminal's matrices, which the first sign-in panel used) and
the panel's text."""
import hashlib

import pytest

from agent_tower import inline_image as img, qr_panel, qrcode


def rows(m):
    return ["".join("1" if v else "0" for v in r) for r in m]


GOLDEN = [  # (text, mask, size, sha256 of the rows): matrices qrcode-terminal (qrcode.js) draws, versions 1, 2, 7, 16, 26
    ("a", 2, 21, "f8c01e7c7154a9fc"),
    ("https://github.com/login/device", 3, 25, "211b9001a9da4251"),
    ("a" * 154, 3, 45, "58e79d95e2e992ea"),
    ("https://accounts.google.com/o/oauth2/auth?" + "abc123_-" * 80, 3, 89, "4071c9c3927e3ec1"),
    ("z" * 1200, 3, 117, "6c674e1d28bb8bdd"),
]


@pytest.mark.parametrize("text,mask,size,digest", GOLDEN)
def test_matrix_equals_the_reference_encoder(text, mask, size, digest):
    m = qrcode.matrix(text, mask=mask)
    assert len(m) == size
    assert hashlib.sha256("\n".join(rows(m)).encode()).hexdigest()[:16] == digest


def test_function_patterns():
    m = qrcode.matrix("a", mask=2)
    assert rows(m)[0][:8] == "11111110" and m[13][8] is True        # a finder row, the dark module
    assert all(m[6][i] == (i % 2 == 0) for i in range(8, 13))        # timing


def test_sizes_follow_the_data():
    assert len(qrcode.matrix("x" * 17)) == 21                # version 1 holds 17 bytes at level L
    assert len(qrcode.matrix("x" * 18)) == 25
    assert len(qrcode.matrix("x" * 700)) == 89               # version 16
    with pytest.raises(ValueError):
        qrcode.matrix("x" * 2954)
    assert len(qrcode.matrix("x" * 2953)) == 177             # version 40


def test_alignment_positions_end_at_the_last_module_group():
    assert qrcode._alignment(1) == [] and qrcode._alignment(2) == [6, 18]
    assert qrcode._alignment(7) == [6, 22, 38] and qrcode._alignment(32) == [6, 34, 60, 86, 112, 138]
    assert qrcode._alignment(40) == [6, 30, 58, 86, 114, 142, 170]


def test_reed_solomon_example():
    # The ISO 18004 annex example: 01234567 at version 1-M has 10 EC codewords; the generic remainder for the data
    # codewords 0x10 0x20 0x0C 0x56 0x61 0x80 0xEC 0x11 0xEC 0x11 ... is known for 7 EC words of version 1-L? Use the
    # classic "HELLO WORLD 1-M" vector instead: data 32 91 11 120 209 114 220 77 67 64 236 17 236 17 236 17.
    data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
    assert qrcode._remainder(data, 10) == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]


def test_penalty_prefers_the_plainer_mask():
    m = qrcode.matrix("https://github.com/login/device")
    assert qrcode._penalty(m) == min(qrcode._penalty(qrcode.matrix("https://github.com/login/device", mask=k))
                                     for k in range(8))


def test_png_is_readable_by_the_image_decoder():
    m = qrcode.matrix("hello")
    w, h, px = img.read_png(qrcode.png(m, scale=2, quiet=1))
    assert w == h == (len(m) + 2) * 2
    assert px[0] == b"\xff" * (3 * w)                         # the quiet zone is white
    assert px[2][2 * 3:2 * 3 + 3] == b"\x00\x00\x00"          # the first finder module is black


def test_lines_with_and_without_code():
    plain = qr_panel.lines("https://a.example/x?y=1")
    assert len(plain) == 2 and "Open in the tower browser" in plain[0] and "Open in another browser" in plain[1]
    assert "\x1b]8;;https://a.example/x?y=1\x1b\\" in plain[0]
    local = qr_panel.lines("https://a.example", local_url="http://localhost:8085/x")
    assert "\x1b]8;;http://localhost:8085/x\x1b\\" in local[0] and "\x1b]8;;https://a.example\x1b\\" in local[1]
    coded = qr_panel.lines("https://github.com/login/device", code="ABCD-1234", keys=True, footer="Waiting\nup to 5 min")
    assert "ABCD-1234" in coded[0] and "code" in coded[3] and coded[-2:] == ["Waiting", "up to 5 min"]


def test_no_tmux_means_exit_3_and_copy_fails_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("TMUX", raising=False)
    assert qr_panel.can_draw() is False
    assert qr_panel.main("https://x.example") == 3
    assert qr_panel.main(None) == 2


def test_can_draw_asks_every_client_of_the_session(monkeypatch):
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("TMUX_PANE", "%1")
    seen = []
    monkeypatch.setattr(img, "_tmux", lambda *a: seen.append(a) or "256,RGB\nsixel,256,RGB\n")
    assert qr_panel.can_draw() is True
    assert seen == [("list-clients", "-t", "%1", "-F", "#{client_termfeatures}")]
    monkeypatch.setattr(img, "_tmux", lambda *a: "256,RGB\n")
    assert qr_panel.can_draw() is False


def test_draw_once_prints_caption_image_and_links(monkeypatch, capsysbinary):
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("TMUX_PANE", "%1")
    monkeypatch.setattr(qr_panel, "can_draw", lambda: True)
    monkeypatch.setattr(img, "cell_sizes", lambda: ((7, 15), (7, 15)))
    assert qr_panel.main("https://a.example", caption="Sign in", code="AB-12") == 0
    out = capsysbinary.readouterr().out
    assert out.startswith(b"Sign in\n\x1bP0;1;0q") and b"AB-12" in out and out.rstrip().endswith(b"browser\x1b]8;;\x1b\\")


def test_record_is_what_the_browser_panel_reads():
    r = qr_panel.record("https://x.y/a", "Google sign-in", code="AB", local_url="http://localhost:1/", paste=True,
                        window="@4", now=5, pid=42)
    assert r == {"url": "https://x.y/a", "caption": "Google sign-in", "since": 5, "pid": 42, "code": "AB",
                 "local_url": "http://localhost:1/", "window": "@4", "paste": True}
    assert set(qr_panel.record("https://x.y", now=1, pid=1)) == {"url", "caption", "since", "pid"}


def test_svg_draws_the_same_modules_as_the_matrix():
    url = "https://github.com/login/device"
    m = qrcode.matrix(url)
    out = qr_panel.svg(url, quiet=2)
    assert out.startswith("<svg") and f'viewBox="0 0 {len(m) + 4} {len(m) + 4}"' in out
    import re
    dark = sum(int(w) for w in re.findall(r"h([0-9]+)v1", out))
    assert dark == sum(map(sum, m))


def test_held_panel_asks_for_the_browser_panel_and_takes_it_back(monkeypatch):
    calls = []
    monkeypatch.setattr(qr_panel, "can_draw", lambda: False)
    monkeypatch.setattr(qr_panel, "publish", lambda data: calls.append(data))
    monkeypatch.setattr(qr_panel, "_hold", lambda *args: calls.append("held") or 0)
    monkeypatch.delenv("AGENT_TOWER_SIGNIN_WINDOW", raising=False)
    assert qr_panel.main("https://x.y", hold=True) == 3 and calls == []          # nobody could see it
    monkeypatch.setenv("AGENT_TOWER_SIGNIN_WINDOW", "@3")
    assert qr_panel.main("https://x.y", caption="c", hold=True, paste=True) == 0
    assert calls[0]["window"] == "@3" and calls[0]["paste"] is True and calls[1:] == ["held", None]
