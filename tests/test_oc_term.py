"""oc-term.mjs (skills/interactive-cmd): the IDE pane for an OpenCode 2 page, driving OpenCode's own terminal through the
session server's persistent-PTY routes. Against a stand-in server that answers like OpenCode 1.19.6 did."""
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")
SCRIPT = Path(__file__).parent.parent / "skills" / "interactive-cmd" / "scripts" / "oc-term.mjs"
SESSION = "ses_test"
PASSWORD = "pw"


class Stand:
    """What the server holds: the session's terminals, the screen text, and what was typed and how it connected."""

    def __init__(self):
        self.terminals = [{"id": "pty_1", "status": "running", "foregroundProcess": "bash", "size": {"cols": 40, "rows": 5},
                           "output": {"head": 0, "tail": 7}, "sessionID": SESSION}]
        self.text = "me@box:~$"
        self.typed, self.connects, self.auth_ok = [], [], True


def handler(stand):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body=None):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authed(self):
            want = "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()
            if self.headers.get("authorization") != want:
                self.reply(401, {})
                return False
            return True

        def do_GET(self):
            url = urlparse(self.path)
            if url.path.endswith("/connect") and self.headers.get("upgrade") == "websocket":
                return self.websocket(parse_qs(url.query))
            if not self.authed():
                return
            if url.path == f"/api/experimental/session/{SESSION}/terminal":
                return self.reply(200, {"data": stand.terminals})
            if url.path == f"/api/experimental/session/{SESSION}/terminal/read":
                t = stand.terminals[-1] if stand.terminals else None
                return self.reply(200, {"data": t and {"ptyID": t["id"], "screen": {
                    "text": stand.text, "cols": t["size"]["cols"], "rows": 5}}})
            if url.path.endswith("/snapshot"):
                return self.reply(404, {"_tag": "PtyNotFoundError"})
            self.reply(404, {})

        def do_POST(self):
            if not self.authed():
                return
            if self.path.endswith("/connect-token"):
                if self.headers.get("x-opencode-ticket") != "1":
                    return self.reply(403, {"_tag": "ForbiddenError"})
                return self.reply(200, {"data": {"ticket": "t-1", "expires_in": 60}})
            self.reply(404, {})

        def websocket(self, query):
            if query.get("ticket") != ["t-1"]:
                return self.reply(403, {})
            stand.connects.append({k: v[0] for k, v in query.items()})
            accept = base64.b64encode(hashlib.sha1(
                (self.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
            msg = json.dumps({"type": "attached", "role": "controller"}).encode()
            self.wfile.write(bytes([0x81, len(msg)]) + msg)
            self.wfile.flush()
            sock = self.connection
            while True:
                head = sock.recv(2)
                if len(head) < 2:
                    break
                op, n = head[0] & 0x0F, head[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", sock.recv(2))[0]
                mask = sock.recv(4)
                data = b""
                while len(data) < n:
                    data += sock.recv(n - len(data))
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if op == 8:
                    sock.sendall(bytes([0x88, 0]))
                    break
                stand.typed.append(data.decode())
            self.close_connection = True
    return H


@pytest.fixture
def stand():
    s = Stand()
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(s))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s.url = f"http://127.0.0.1:{server.server_port}"
    yield s
    server.shutdown()


def env_for(stand, tmp_path, **more):
    env = {**os.environ, "OC_TERM_URL": stand.url, "OC_TERM_PASSWORD": PASSWORD, "OC_TERM_SESSION": SESSION,
           "OC_TERM_WATCH": "0", "XDG_RUNTIME_DIR": str(tmp_path), "OC_TERM_POLL": "0.1"}
    env.pop("TMUX_PANE", None)
    env.update(more)
    return env


def oc(stand, tmp_path, *args, **more):
    return subprocess.run([NODE, str(SCRIPT), *args], capture_output=True, text=True, timeout=30,
                          env=env_for(stand, tmp_path, **more))


def test_stage_types_one_line_without_enter_taking_control(stand, tmp_path):
    r = oc(stand, tmp_path, "stage", "echo hi ; echo M_\"DONE\"")
    assert r.returncode == 0, r.stderr
    assert "staged in pty_1" in r.stdout
    assert stand.typed == ['echo hi ; echo M_"DONE"']
    assert stand.connects[0]["takeover"] == "true" and stand.connects[0]["cursor"] == "7"


def test_run_presses_enter_and_key_sends_named_keys(stand, tmp_path):
    assert oc(stand, tmp_path, "run", "ls").returncode == 0
    assert oc(stand, tmp_path, "key", "C-c").returncode == 0
    assert oc(stand, tmp_path, "key", "y").returncode == 0
    assert stand.typed == ["ls\r", "\x03", "y"]


def test_refuses_multi_line_text_and_a_program_in_front(stand, tmp_path):
    r = oc(stand, tmp_path, "stage", "echo a\necho b")
    assert r.returncode == 2 and "multi-line" in r.stderr
    stand.terminals[0]["foregroundProcess"] = "vim"
    r = oc(stand, tmp_path, "stage", "ls")
    assert r.returncode == 5 and "`vim`" in r.stderr
    assert stand.typed == []


def test_no_terminal_says_to_open_one(stand, tmp_path):
    stand.terminals = []
    r = oc(stand, tmp_path, "stage", "ls")
    assert r.returncode == 3 and "open_terminal" in r.stderr


def test_read_joins_rows_the_terminal_wrapped(stand, tmp_path):
    stand.terminals[0]["size"]["cols"] = 20
    stand.text = "me@box:~$ echo abcde\nfghij\nabcdefghij\nme@box:~$\n\n"
    r = oc(stand, tmp_path, "read")
    assert r.stdout.splitlines() == ["me@box:~$ echo abcdefghij", "abcdefghij", "me@box:~$"]


def test_wait_wakes_on_the_marker_line_only(stand, tmp_path):
    stand.text = 'me@box:~$ x ; echo M_"DONE"\n'
    r = oc(stand, tmp_path, "wait", "M_DONE", "0.5")
    assert r.returncode == 4
    stand.text += "M_DONE\nme@box:~$"
    r = oc(stand, tmp_path, "wait", "M_DONE", "5")
    assert r.returncode == 0 and r.stdout.strip() == "WOKE"


def test_watcher_marks_the_tab_pushes_once_and_ends_with_the_terminal(stand, tmp_path):
    if not shutil.which("tmux"):
        pytest.skip("tmux is not installed")
    sock = tmp_path / "tmux"
    subprocess.run(["tmux", "-S", str(sock), "-f", "/dev/null", "new-session", "-d", "sleep 60"], check=True)
    try:
        pane = subprocess.run(["tmux", "-S", str(sock), "list-panes", "-F", "#{pane_id}"],
                              capture_output=True, text=True).stdout.strip()
        bin_ = tmp_path / "bin"
        bin_.mkdir()
        (bin_ / "agent-tower").write_text(f'#!/bin/sh\necho "$@" >>"{tmp_path}/pushes"\necho \'{{"ok": true}}\'\n')
        (bin_ / "agent-tower").chmod(0o755)
        stand.text = "me@box:~$ rm -rf build"
        env = env_for(stand, tmp_path, TMUX=f"{sock},0,0", TMUX_PANE=pane, OC_TERM_SETTLE="0.3",
                      PATH=f"{bin_}:{os.environ['PATH']}")
        watcher = subprocess.Popen([NODE, str(SCRIPT), "watch"], env=env)
        mark = lambda: subprocess.run(["tmux", "-S", str(sock), "display", "-p", "-t", pane, "#{@needs_you}"],
                                      capture_output=True, text=True).stdout.strip()

        def until(check, what):
            for _ in range(60):
                if check():
                    return
                time.sleep(0.1)
            raise AssertionError(what)

        until(lambda: mark().startswith("Press Enter in the terminal"), f"no mark: {mark()!r}")
        until(lambda: (tmp_path / "pushes").exists(), "no push")
        assert "rm -rf" not in (tmp_path / "pushes").read_text()   # never the command itself
        stand.text = "me@box:~$ rm -rf build\nme@box:~$"   # the user pressed Enter
        until(lambda: mark() == "", "mark stayed")
        stand.terminals[0]["foregroundProcess"] = "python3"
        stand.text = "Delete everything? [y/N] "
        until(lambda: mark().startswith("Answer in the terminal"), f"no answer mark: {mark()!r}")
        until(lambda: len((tmp_path / "pushes").read_text().splitlines()) == 2, "no push for the question")
        stand.terminals = []
        watcher.wait(timeout=10)
        assert mark() == ""
    finally:
        subprocess.run(["tmux", "-S", str(sock), "kill-server"], capture_output=True)


def test_finds_the_server_it_runs_under_or_says_to_use_the_pane():
    js = f"""
import {{ findServer }} from {json.dumps(SCRIPT.as_uri())}
const tree = {{ 50: {{ ppid: 40, args: ["/usr/local/bin/claude", "--resume"] }},
  40: {{ ppid: 30, args: ["/x/bin/opencode", "serve", "--hostname", "127.0.0.1", "--port", "47879"] }} }}
console.log(JSON.stringify(findServer({{}}, 50, (pid) => tree[pid] ?? null)))
try {{ findServer({{}}, 50, (pid) => pid === 50 ? tree[50] : null) }} catch (e) {{ console.log(JSON.stringify({{ code: e.code, message: e.message }})) }}
"""
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    found, missing = map(json.loads, r.stdout.splitlines())
    assert found["url"] == "http://127.0.0.1:47879"
    assert missing["code"] == 2 and "ide-pane.sh" in missing["message"]   # not in OpenCode 2: use the tmux pane
