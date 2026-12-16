"""opencode sessions count as live while their opencode process runs (view.pid_alive, hook.agent_pid)."""
import shutil
import subprocess

import pytest

from agent_tower import hook, view


@pytest.fixture
def opencode_process(tmp_path):
    """A process whose comm is `opencode`, like the opencode TUI (a copy of sleep under that name)."""
    exe = tmp_path / "opencode"
    shutil.copy(shutil.which("sleep"), exe)
    proc = subprocess.Popen([str(exe), "30"])
    yield proc
    proc.kill()
    proc.wait()


def test_a_running_opencode_counts_as_alive(opencode_process):
    assert view.pid_alive(opencode_process.pid) is True


def _agent_pid_under_opencode(tmp_path, with_tty: bool) -> list[str]:
    """Run hook.agent_pid in a child of a process named opencode (a bash copy), with or without a terminal."""
    import os
    import pty
    import sys
    from pathlib import Path
    exe = tmp_path / "opencode"
    shutil.copy(shutil.which("bash"), exe)
    out = tmp_path / "out"
    src = str(Path(hook.__file__).resolve().parents[1])
    check = (f"import sys, os; sys.path.insert(0, {src!r}); from agent_tower import hook; "
             "print(hook.agent_pid(opencode=True) == os.getppid(), hook.agent_pid(opencode=True) is None, "
             "hook.agent_pid() != os.getppid())")   # not `is None`: the tests may run inside a Claude session
    # `; true` keeps bash as the parent instead of exec-ing python in its place.
    line = f"{sys.executable} -c \"{check}\" > {out}; true"
    if not with_tty:
        subprocess.run([str(exe), "-c", line], stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                       start_new_session=True)
    else:
        pid, fd = pty.fork()   # the child gets a new session with the pty as its controlling terminal
        if pid == 0:
            os.execv(str(exe), [str(exe), "-c", line])
        try:
            while os.read(fd, 1024):
                pass
        except OSError:
            pass
        os.waitpid(pid, 0)
    return out.read_text().split()


def test_the_hook_finds_its_opencode_parent_in_a_terminal(tmp_path):
    # The plugin starts `agent-tower hook --opencode` straight from the opencode TUI: the hook's parent.
    assert _agent_pid_under_opencode(tmp_path, with_tty=True) == ["True", "False", "True"]


def test_a_headless_opencode_is_not_taken_for_a_tab(tmp_path):
    # `opencode run` from another agent's shell tool has no terminal but inherits that agent's TMUX_PANE: no pid,
    # so the hook records no pane and the Tower never types into the other agent's tab.
    assert _agent_pid_under_opencode(tmp_path, with_tty=False) == ["False", "True", "True"]
