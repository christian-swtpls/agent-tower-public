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

import json
import logging
import re
import subprocess
import sys
import time
import uuid

log = logging.getLogger("agent_tower.tabs")

NAME_PATTERN = re.compile(r"[^;\x00-\x1f\x7f]{1,48}")
AGENTS = ("claude", "codex", "opencode")
TYPED_RENAME = ("claude", "codex")   # agents that get /rename typed; opencode reads OPENCODE_TITLE
OPENCODE_TITLE = "@opencode_title"
OPENCODE_MESSAGE = "@opencode_message"       # what the Tower's plugin inside opencode sends to its session
OPENCODE_TAKES = "@opencode_takes_messages"  # set by a plugin that can (a session older than it can't)
PROMPT_LINE = re.compile(r"^\s*(?:\x1b\[[0-9;]*m)*[❯›]")   # Claude ❯, Codex ›
DIM_SPAN = re.compile(r"\x1b\[2m.*?(?=\x1b\[(?:0|22)?m|$)")
ESCAPES = re.compile(r"\x1b\[[0-9;]*m")


def tmux(*args: str) -> str:
    try:
        r = subprocess.run(("tmux", *args), capture_output=True, text=True, timeout=2)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


SHELLS = ("bash", "sh", "zsh", "dash")


def command_in(pane: str) -> str:
    """The pane's foreground command, with an agent seen behind its launcher or the shell that started it."""
    command = tmux("display", "-p", "-t", pane, "#{pane_current_command}").strip()
    if command != "node" and command not in SHELLS:
        return command
    return agent_behind(command, tmux("display", "-p", "-t", pane, "#{pane_tty}").strip())


def agent_behind(command: str, tty: str) -> str:
    """The agent tmux can't see: Codex from npm behind its `node` launcher, or an agent that a shell runs in the
    shell's own process group (`bash -c 'claude …; exec bash'`), where tmux reports the shell. Else `command`."""
    if command == "node":
        return behind_node(tty)
    if command in SHELLS and tty:
        foreground = _foreground(tty)
        return next((agent for agent in AGENTS if agent in foreground), command)
    return command


def behind_node(tty: str) -> str:
    """Codex from npm runs behind a `node` launcher, which is all tmux reports: `codex` if that is what it is."""
    return "codex" if tty and "codex" in _foreground(tty) else "node"


def _foreground(tty: str) -> set[str]:
    try:
        r = subprocess.run(("ps", "-t", tty.removeprefix("/dev/"), "-o", "stat=,comm="), capture_output=True, text=True,
                           timeout=2)
    except (OSError, subprocess.SubprocessError):
        return set()
    rows = (line.split(None, 1) for line in r.stdout.splitlines())
    return {row[1].strip() for row in rows if len(row) == 2 and "+" in row[0]}


def window_of(pane: str) -> dict | None:
    """The pane's window: id, name, whether the user locked its name, and how many agent panes it holds."""
    line = tmux("display", "-p", "-t", pane, "#{window_id}\t#{@name_locked}\t#{window_name}").rstrip("\n")
    parts = line.split("\t", 2)
    if len(parts) != 3 or not parts[0].startswith("@"):
        return None
    rows = (line.partition("\t") for line in
            tmux("list-panes", "-t", parts[0], "-F", "#{pane_current_command}\t#{pane_tty}").splitlines())
    commands = [agent_behind(command, tty) for command, _, tty in rows]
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
    if command_in(pane) == "opencode":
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
    if command_in(pane) not in TYPED_RENAME:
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


def agent_in(pane: str) -> str | None:
    """The agent in this pane that a message can be sent to, or None."""
    from . import web_tabs
    if web_tabs.is_web(pane):   # an OpenCode session in a web tower's tab (web_tabs.py)
        return "opencode" if web_tabs.pane_for(pane[len(web_tabs.PREFIX):]) else None
    command = command_in(pane)
    if command in TYPED_RENAME:
        return command
    if command == "opencode" and tmux("show-options", "-pqv", "-t", pane, OPENCODE_TAKES).strip():
        return command
    return None


def send_when_idle(pane: str, text: str, timeout: float = 4 * 3600, session: str | None = None) -> bool:
    """`text` as the user's next message once the agent is idle: typed into Claude and Codex, handed to opencode's
    plugin, which sends it to `session` (an opencode session id; None: the one on screen). A web tab's session gets it
    through OpenCode's API (web_tabs.py)."""
    from . import web_tabs
    if web_tabs.is_web(pane):
        return web_tabs.send_when_idle(pane, text, timeout=timeout, session=session)
    if agent_in(pane) == "opencode":
        return hand_to_opencode(pane, text, timeout=timeout, session=session)
    return type_when_idle(pane, text, timeout=timeout)


def hand_to_opencode(pane: str, text: str, timeout: float, session: str | None = None, poll: float = 1) -> bool:
    message = {"id": uuid.uuid4().hex, "text": text} | ({"session": session} if session else {})

    def state() -> str | None:
        try:
            left = json.loads(tmux("show-options", "-pqv", "-t", pane, OPENCODE_MESSAGE) or "{}")
        except ValueError:
            return None
        return left.get("state", "waiting") if left.get("id") == message["id"] else None
    deadline = time.monotonic() + timeout
    while '"text"' in tmux("show-options", "-pqv", "-t", pane, OPENCODE_MESSAGE):   # one at a time
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)
    # ASCII: tmux replaces other characters when its client has no UTF-8 locale.
    tmux("set-option", "-p", "-t", pane, OPENCODE_MESSAGE, json.dumps(message))
    while (now := state()) == "waiting" and time.monotonic() < deadline:
        time.sleep(poll)
    if now == "waiting":   # take it back, unless the plugin takes it at this very moment
        tmux("set-option", "-pu", "-t", pane, OPENCODE_MESSAGE)
        time.sleep(poll)
        now = state()
    for _ in range(30):
        if now != "taken":
            break
        time.sleep(poll)
        now = state()
    if now is not None:
        tmux("set-option", "-pu", "-t", pane, OPENCODE_MESSAGE)
    if now == "failed":
        time.sleep(10)   # the caller tries again
    return now in ("sent", "taken")   # taken and never confirmed: it may have arrived, and twice is worse
