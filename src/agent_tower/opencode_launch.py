"""`agent-tower opencode [opencode's arguments]`: opencode's TUI with its own web page beside it (docs/opencode.md).

With OpenCode 2 installed that is opencode2.py. The rest of this file is for 1.x, and for a session only 1.x has.

opencode serves its web UI from the TUI's process, but only on a port named on its command line. This picks a free one
and a password (without one, any program on this machine could drive the session), names the module that puts the page
under the Tower's address (opencode_web.js, started by the Tower's plugin), and becomes opencode: same pid, same pane.
"""
from __future__ import annotations

import os
import secrets
import shutil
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
    env = {k: v for k, v in env.items() if k not in ("OPENCODE_DB", "OPENCODE_CONFIG_DIR", "OPENCODE_PASSWORD")
           or "AGENT_TOWER_OPENCODE_SESSION" not in env}   # started from an OpenCode 2 tab's shell: not on its data
    if any(a == "--port" or a.startswith("--port=") for a in args):
        return ["opencode", *args], env
    env["AGENT_TOWER_OPENCODE_WEB"] = str(WEB_MODULE)
    env["AGENT_TOWER_OPENCODE_SESSION"] = session_of(args)
    env["OPENCODE_SERVER_PASSWORD"] = secrets.token_hex(16)
    env.pop("OPENCODE_SERVER_USERNAME", None)
    return ["opencode", "--port", str(free_port()), *args], env


def main(args: list[str]) -> int:
    from . import opencode2
    if opencode2.binary() or args[:1] == ["--tower-install"]:
        session = session_of(args)
        if not session or opencode2.has_session(session) or not shutil.which("opencode"):
            return opencode2.main(args)
    elif args[:1] and args[0].startswith("--tower-"):
        return 1   # no OpenCode 2, so no spare either
    command, env = launch(args, dict(os.environ))
    try:
        os.execvpe(command[0], command, env)
    except OSError as e:
        print(f"agent-tower: cannot start opencode: {e}", file=sys.stderr)
    return 127
