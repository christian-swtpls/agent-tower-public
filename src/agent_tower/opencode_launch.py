"""`agent-tower opencode [opencode's arguments]`: opencode's TUI with its own web page beside it (docs/opencode.md).

opencode serves its web UI from the TUI's process, but only on a port named on its command line. This picks a free one
and a password (without one, any program on this machine could drive the session), names the module that puts the page
under the Tower's address (opencode_web.js, started by the Tower's plugin), and becomes opencode: same pid, same pane.
"""
from __future__ import annotations

import os
import secrets
import socket
import sys
from pathlib import Path

WEB_MODULE = Path(__file__).with_name("opencode_web.js")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def session_of(args: list[str]) -> str:
    """The session `-s <id>` resumes, "" for none: opencode names it to plugins only at its first prompt."""
    for i, arg in enumerate(args):
        if arg in ("-s", "--session"):
            return args[i + 1] if i + 1 < len(args) else ""
        if arg.startswith("--session="):
            return arg.partition("=")[2]
    return ""


def launch(args: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """The command line and environment opencode starts with. A port of the user's own stays as they set it."""
    env = dict(env)
    if any(a == "--port" or a.startswith("--port=") for a in args):
        return ["opencode", *args], env
    env["AGENT_TOWER_OPENCODE_WEB"] = str(WEB_MODULE)
    env["AGENT_TOWER_OPENCODE_SESSION"] = session_of(args)
    env["OPENCODE_SERVER_PASSWORD"] = secrets.token_hex(16)
    env.pop("OPENCODE_SERVER_USERNAME", None)
    return ["opencode", "--port", str(free_port()), *args], env


def main(args: list[str]) -> int:
    command, env = launch(args, dict(os.environ))
    try:
        os.execvpe(command[0], command, env)
    except OSError as e:
        print(f"agent-tower: cannot start opencode: {e}", file=sys.stderr)
    return 127
