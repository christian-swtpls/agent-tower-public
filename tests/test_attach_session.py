"""attach-session.sh against a real, private tmux server: each browser tab's view keeps its tab over a reconnect."""
import os
import pty
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "browser" / "attach-session.sh"
TMUX = "/usr/bin/tmux"   # the script calls it by this path
pytestmark = pytest.mark.skipif(not os.access(TMUX, os.X_OK) or not shutil.which("python3"), reason="needs tmux")


@pytest.fixture
def server(tmp_path):
    # TMUX_TMPDIR gives the script's plain `tmux` calls a server of their own, never the user's.
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    env |= {"TMUX_TMPDIR": str(tmp_path), "TERM": "xterm-256color", "HOME": str(tmp_path)}
    clients = []

    def tmux(*args):
        return subprocess.run([TMUX, *args], env=env, capture_output=True, text=True, check=True).stdout.strip()

    def connect(view):
        master, slave = pty.openpty()
        client = subprocess.Popen(["sh", str(SCRIPT), "main", "", view], env=env, stdin=slave, stdout=slave,
                                  stderr=slave, start_new_session=True)
        os.close(slave)
        clients.append((client, master))
        wait(lambda: f"main__{view}" in tmux("list-clients", "-F", "#{client_session}"))
        return client

    def disconnect(client, view):
        client.terminate()
        client.wait(5)
        wait(lambda: f"main__{view}" not in tmux("list-sessions", "-F", "#{session_name}").splitlines())

    tmux("-f", "/dev/null", "new-session", "-d", "-s", "main", "-n", "a", "sleep 600")
    for name in ("b", "c"):
        tmux("new-window", "-d", "-t", "=main:", "-n", name, "sleep 600")
    yield tmux, connect, disconnect
    subprocess.run([TMUX, "kill-server"], env=env, capture_output=True)
    for client, master in clients:
        client.kill()
        client.wait()
        os.close(master)


def wait(check):
    for _ in range(100):
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


def tab(tmux, session):
    return tmux("display-message", "-p", "-t", f"={session}:", "#{window_name}")


def test_view_returns_to_its_tab(server):
    tmux, connect, disconnect = server
    phone = connect("phone123")
    connect("laptop12")
    assert tab(tmux, "main__phone123") == "a"   # a new view opens on the session's tab
    tmux("select-window", "-t", "=main__phone123:c")
    tmux("select-window", "-t", "=main__laptop12:b")
    for _ in range(2):
        disconnect(phone, "phone123")
        phone = connect("phone123")
        assert tab(tmux, "main__phone123") == "c"
    assert (tab(tmux, "main__laptop12"), tab(tmux, "main")) == ("b", "a")


def test_view_whose_tab_was_closed_opens_on_the_sessions_tab(server):
    tmux, connect, disconnect = server
    phone = connect("phone123")
    tmux("select-window", "-t", "=main__phone123:c")
    disconnect(phone, "phone123")
    tmux("kill-window", "-t", "=main:c")
    connect("phone123")
    assert tab(tmux, "main__phone123") == "a"


def test_a_new_view_gets_the_tab_trace_hook(server):
    tmux, connect, _ = server
    tmux("set-option", "-g", "@tab_trace_hook", "display-message -p traced")
    connect("v1")
    hooks = tmux("show-hooks", "-t", "=main__v1:", "session-window-changed")
    assert "session-window-changed[9] display-message -p traced" in hooks
    assert "@view_tab_v1" in hooks   # its own hook stays
