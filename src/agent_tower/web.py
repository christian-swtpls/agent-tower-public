"""The web app (docs/web.md): the tower as one page, a sidebar of OpenCode tabs over one OpenCode 2 server, no tmux.

The start page decides what the tower's address opens: "terminal" (the tmux tower, the default) or "web" (this app at
/web/). While it is "web", the window bar keeps `agent-tower web serve` running (WebAppKeeper in window_bar.py); the
terminal tower stays at /?terminal either way.

  agent-tower web status        the start page and whether the app runs
  agent-tower web on | off      start page web / terminal
  agent-tower web serve         run the app in front (what the window bar starts; also for trying a checkout)

web-app.json in the Tower's home: {"start": "web" | "terminal"}. The app's own state (open tabs, colours, the Chrome
pages a tab opened) is in web/ beside it; web-tabs.json tells the rest of the Tower which sessions it shows (web_tabs.py).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).parent
APP = HERE / "web_app" / "server.mjs"
PORT = 47900
OPENCODE_PORT = 47811
PREFIX = "/web"
STARTS = ("terminal", "web")


def _home() -> Path:
    from .config import load_config
    return load_config().home


def setting_file() -> Path:
    return _home() / "web-app.json"


def start_page() -> str:
    """"web" or "terminal" (also when the file is missing or broken)."""
    try:
        value = json.loads(setting_file().read_text()).get("start")
    except (OSError, ValueError, AttributeError):
        return "terminal"
    return value if value in STARTS else "terminal"


def set_start_page(value: str) -> None:
    if value not in STARTS:
        raise ValueError(f"start page is one of {', '.join(STARTS)}")
    path = setting_file()
    new = path.with_name(f".{path.name}.{os.getpid()}")
    new.write_text(json.dumps({"start": value}) + "\n")
    new.replace(path)


def environment(browser: str | None = None) -> dict[str, str]:
    """What server.mjs needs: the tower's OpenCode config and database (as a terminal tab's server has them), the
    programs, the folders."""
    from . import opencode2, web_tabs
    from .installer import binary as tower
    program = opencode2.binary()
    if not program:
        raise RuntimeError("OpenCode 2 is not installed (agent-tower opencode --tower-install)")
    opencode2.prepare()   # the config: the tower's plugin, dock panels and MCP servers
    env = {**os.environ,
           "OPENCODE_CONFIG_DIR": str(opencode2.home() / "config"), "OPENCODE_DB": str(opencode2.database()),
           "AGENT_TOWER_OPENCODE_BIN": program, "AGENT_TOWER_BIN": tower(),
           "AGENT_TOWER_WEB_TABS": str(web_tabs._file()), "AGENT_TOWER_WEB_HOME": str(_home() / "web"),
           "AGENT_TOWER_WEB_PORT": str(PORT), "AGENT_TOWER_WEB_OPENCODE_PORT": str(OPENCODE_PORT),
           "AGENT_TOWER_WEB_PREFIX": PREFIX,
           # the terminal tabs' pages' secret: the app's 29 MB then comes from their one fixed port, which the browser
           # keeps cached across restarts (opencode2_page.js ASSETS_PORT), not from a new random port each start
           "AGENT_TOWER_PAGE_SECRET": opencode2.page_secret()}
    if browser:
        env["AGENT_TOWER_BROWSER"] = browser
    env.pop("OPENCODE_SERVER_PASSWORD", None)
    return env


def serve(port: int | None = None, opencode_port: int | None = None, browser: str | None = None) -> int:
    node = shutil.which("node")
    if not node:
        print("node is not installed", file=sys.stderr)
        return 1
    try:
        env = environment(browser)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    if port:
        env["AGENT_TOWER_WEB_PORT"] = str(port)
    if opencode_port:
        env["AGENT_TOWER_WEB_OPENCODE_PORT"] = str(opencode_port)
    Path(env["AGENT_TOWER_WEB_HOME"]).mkdir(parents=True, exist_ok=True)
    os.chdir(Path(env["AGENT_TOWER_WEB_HOME"]))
    os.execve(node, [node, str(APP)], env)   # one process: the window bar's pid file is the app's


def cli(cfg, args) -> int:
    if args.action in ("on", "off"):
        set_start_page("web" if args.action == "on" else "terminal")
        print(f"start page: {start_page()} (the window bar {'starts' if args.action == 'on' else 'stops'} the app "
              "within 15 s)")
        return 0
    if args.action == "serve":
        return serve(args.port, args.opencode_port, args.browser)
    print(json.dumps({"start": start_page(), "address": PREFIX + "/", "port": PORT}, indent=1))
    return 0
