"""Tab names a session sets for itself (the agent_set_tab tool).

Neither Claude nor Codex can run /rename on itself, so the tool renames the tmux window at once and starts a
detached worker that types `/rename <name>` into the pane once the agent is idle, so the session title follows.
opencode's input box can't be read, so an opencode pane gets the name as the pane option @opencode_title instead,
which the Tower's plugin inside opencode turns into the session title within a few seconds.

  * a tab with one agent: the tab and the session title both change
  * a tab shared by several agents: only the session title changes (the tab names the group)
  * a tab the user named by hand (@name_locked, set by the browser bar): nothing changes

The idle check mirrors browser/window_bar.py (agent_is_idle / rename_session_when_idle), which runs outside
this package.
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
import time

log = logging.getLogger("agent_tower.tabs")

NAME_PATTERN = re.compile(r"[^;\x00-\x1f\x7f]{1,48}")
AGENTS = ("claude", "codex", "opencode")
TYPED_RENAME = ("claude", "codex")   # agents that get /rename typed; opencode reads OPENCODE_TITLE
OPENCODE_TITLE = "@opencode_title"
PROMPT_LINE = re.compile(r"^\s*(?:\x1b\[[0-9;]*m)*[❯›]")   # Claude ❯, Codex ›
DIM_SPAN = re.compile(r"\x1b\[2m.*?(?=\x1b\[(?:0|22)?m|$)")
ESCAPES = re.compile(r"\x1b\[[0-9;]*m")


def tmux(*args: str) -> str:
    try:
        r = subprocess.run(("tmux", *args), capture_output=True, text=True, timeout=2)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def window_of(pane: str) -> dict | None:
    """The pane's window: id, name, whether the user locked its name, and how many agent panes it holds."""
    line = tmux("display", "-p", "-t", pane, "#{window_id}\t#{@name_locked}\t#{window_name}").rstrip("\n")
    parts = line.split("\t", 2)
    if len(parts) != 3 or not parts[0].startswith("@"):
        return None
    commands = tmux("list-panes", "-t", parts[0], "-F", "#{pane_current_command}").split()
    return {"id": parts[0], "locked": parts[1] == "1", "name": parts[2],
            "agents": sum(1 for c in commands if c in AGENTS)}


def set_tab(pane: str | None, name: str) -> dict:
    name = " ".join(str(name or "").split())
    if not NAME_PATTERN.fullmatch(name):
        return {"ok": False, "reason": "use 1-48 characters, no semicolons"}
    if not pane:
        return {"ok": False, "reason": "this session is not in a tmux pane"}
    window = window_of(pane)
    if window is None:
        return {"ok": False, "reason": f"tmux pane {pane} not found"}
    if window["locked"]:
        return {"ok": False, "reason": f"the user named this tab '{window['name']}' by hand; it keeps that name"}
    renamed_tab = False
    if window["agents"] <= 1 and window["name"] != name:
        tmux("rename-window", "-t", window["id"], "--", name)
        renamed_tab = True
    if tmux("display", "-p", "-t", pane, "#{pane_current_command}").strip() == "opencode":
        tmux("set-option", "-p", "-t", pane, OPENCODE_TITLE, name)
        title = f"the session is titled {name} within a few seconds"
    else:
        spawn_rename(pane, name)
        title = f"/rename {name} is typed into your prompt when this turn ends"
    return {"ok": True, "tab": name if window["agents"] <= 1 else window["name"], "renamed_tab": renamed_tab,
            "session_title": title}


def spawn_rename(pane: str, name: str) -> None:
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "tab-rename", pane, name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start the /rename worker for %s", pane)


def _prompt(pane: str) -> str | None:
    screen = tmux("capture-pane", "-e", "-p", "-t", pane).splitlines()
    if any("esc to interrupt" in ESCAPES.sub("", line) for line in screen):
        return None
    prompts = [line for line in screen if PROMPT_LINE.match(line)]
    return ESCAPES.sub("", DIM_SPAN.sub("", prompts[-1])).strip()[1:].strip() if prompts else None


def idle(pane: str) -> bool:
    """Not mid-turn, and the input box holds nothing the user typed."""
    if tmux("display", "-p", "-t", pane, "#{pane_current_command}").strip() not in TYPED_RENAME:
        return False
    return _prompt(pane) == ""


def rename_when_idle(pane: str, name: str, timeout: float = 4 * 3600, settle: float = 3, poll: float = 1) -> bool:
    """Type /rename once the agent has been idle for `settle` s; Enter only if the command shows in the prompt."""
    return type_when_idle(pane, f"/rename {name}", timeout=timeout, settle=settle, poll=poll)


def type_when_idle(pane: str, command: str, timeout: float = 4 * 3600, settle: float = 3, poll: float = 1) -> bool:
    """Type `command` as the user's next message once the agent has been idle (not mid-turn, input box empty) for
    `settle` s; Enter only if it shows in the prompt, else the input box is cleared again and it retries."""
    deadline, since = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        if not tmux("display", "-p", "-t", pane, "#{pane_id}").strip():
            return False   # the pane is gone
        if not idle(pane):
            since = None
        elif since is None:
            since = time.monotonic()
        elif time.monotonic() - since >= settle:
            tmux("send-keys", "-t", pane, "-l", command)
            time.sleep(0.5)   # let the slash-command popup settle before Enter
            shown = _prompt(pane) or ""   # its first line: a long message wraps, after a few words in a phone-sized pane
            if shown.startswith(command[:40]) or (len(shown) >= 15 and command.startswith(shown)):
                tmux("send-keys", "-t", pane, "Enter")
                return True
            tmux("send-keys", "-t", pane, "C-u")
            since = None
        time.sleep(poll)
    return False
