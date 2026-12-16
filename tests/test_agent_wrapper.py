"""docker/agent-wrapper.sh: refreshes skills before interactive agent starts, never before one-shot commands."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

WRAPPER = Path(__file__).resolve().parents[1] / "docker" / "agent-wrapper.sh"


@pytest.fixture
def box(tmp_path):
    """A wrapper dir (symlinks, run with bash: the repo file need not be executable) ahead of a dir with fake real CLIs and a fake tower-seed that logs its calls."""
    wrap, real, home = tmp_path / "wrap", tmp_path / "real", tmp_path / "home"
    for d in (wrap, real, home / ".config" / "agent-tower", home / ".local" / "share" / "agent-tower"):
        d.mkdir(parents=True)
    (home / ".config" / "agent-tower" / "seed").write_text("org/seed:seed\n")
    log = tmp_path / "calls.log"
    for name in ("claude", "codex", "opencode"):
        (wrap / name).symlink_to(WRAPPER)
        cli = real / name
        cli.write_text(f'#!/bin/bash\necho "{name} $*" >> {log}\n')
        cli.chmod(0o755)
    seed = real / "tower-seed"
    seed.write_text(f'#!/bin/bash\necho "tower-seed $*" >> {log}\n')
    seed.chmod(0o755)
    env = {**os.environ, "HOME": str(home), "PATH": f"{wrap}:{real}:/usr/bin:/bin"}

    def run(name: str, *args: str) -> list[str]:
        stamp = home / ".local" / "share" / "agent-tower" / "skills-refreshed"
        stamp.unlink(missing_ok=True)
        log.write_text("")
        subprocess.run(["bash", str(wrap / name), *args], env=env, check=True, timeout=20)
        return [line.rstrip() for line in log.read_text().splitlines()]

    return run


@pytest.mark.parametrize("name,args", [
    ("opencode", ()), ("opencode", ("/work/repo",)), ("opencode", ("--prompt", "hi")), ("opencode", ("-s", "ses_1")),
    ("claude", ()), ("codex", ()),
])
def test_interactive_start_refreshes_skills_then_runs_the_real_cli(box, name, args):
    calls = box(name, *args)
    assert calls[0] == "tower-seed --update"
    assert calls[-1] == " ".join((name, *args))


@pytest.mark.parametrize("name,args", [
    ("opencode", ("run", "hello")), ("opencode", ("serve",)), ("opencode", ("models",)), ("opencode", ("auth", "login")),
    ("opencode", ("session", "list")), ("opencode", ("--version",)), ("opencode", ("mcp", "list")),
    ("claude", ("-p", "hi")), ("codex", ("exec", "hi")), ("claude", ("mcp", "list")),
])
def test_one_shot_commands_skip_the_refresh(box, name, args):
    assert box(name, *args) == [" ".join((name, *args))]


def test_claude_flags_do_not_leak_to_opencode(box):
    # `-p` is Claude's print mode; for opencode it is not a one-shot command, so the refresh runs.
    assert box("opencode", "-p")[0] == "tower-seed --update"


def test_live_wrapper_wins_unless_it_does_not_parse(box, tmp_path):
    live = tmp_path / "home/.local/share/agent-tower/live/docker/agent-wrapper.sh"
    live.parent.mkdir(parents=True)
    live.write_text(WRAPPER.read_text())                  # the same wrapper: no loop, the name and arguments survive
    assert box("codex", "a b") == ["tower-seed --update", "codex a b"]
    live.write_text('echo "live $(basename "$0") $*" >> "$(dirname "$HOME")/calls.log"; exit 0\n')
    assert box("claude", "x") == ["live claude x"]
    live.write_text("if then\n")
    assert box("claude", "x")[-1] == "claude x"
