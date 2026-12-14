"""skills/user-run: the staged command keeps its pane's @needs_you in step (staged, running, done), on a private
tmux server so no real session is touched."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

USERPANE = Path(__file__).resolve().parents[1] / "skills" / "user-run" / "scripts" / "userpane"

pytestmark = pytest.mark.skipif(not (shutil.which("tmux") and shutil.which("bash")), reason="needs tmux and bash")


@pytest.fixture
def server(tmp_path):
    sock = tmp_path / "tmux.sock"
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "TMUX": ""}
    subprocess.run(["tmux", "-S", str(sock), "-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "200", "-y", "50"],
                   check=True, env=env)
    pane = subprocess.run(["tmux", "-S", str(sock), "display", "-p", "-t", "t", "#{pane_id}"], check=True, env=env,
                          capture_output=True, text=True).stdout.strip()
    env |= {"TMUX": f"{sock},0,0", "TMUX_PANE": pane}
    yield env
    subprocess.run(["tmux", "-S", str(sock), "kill-server"], env=env, check=False)


def flag(env, pane):
    return subprocess.run(["tmux", "show-options", "-p", "-t", pane, "-v", "@needs_you"], env=env,
                          capture_output=True, text=True).stdout.strip()


def wait_for(env, pane, start, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if flag(env, pane).startswith(start):
            return flag(env, pane)
        time.sleep(0.1)
    raise AssertionError(f"@needs_you is {flag(env, pane)!r}, expected {start!r}…")


def test_staged_command_flags_the_pane_until_it_closes(server):
    pane = subprocess.run([str(USERPANE), "open", "--", "sleep 1; false"], env=server, check=True,
                          capture_output=True, text=True).stdout.strip()
    assert flag(server, pane) == "press Enter: sleep 1; false"
    time.sleep(1)                                                   # the shell's startup must not count as running
    assert flag(server, pane).startswith("press Enter")
    subprocess.run(["tmux", "send-keys", "-t", pane, "Enter"], env=server, check=True)
    wait_for(server, pane, "running: ")
    assert wait_for(server, pane, "done ") == "done (exit 1): tell Claude"
    subprocess.run([str(USERPANE), "close", pane], env=server, check=True)
    panes = subprocess.run(["tmux", "list-panes", "-a", "-F", "#{pane_id}"], env=server, capture_output=True,
                           text=True).stdout.split()
    assert pane not in panes
