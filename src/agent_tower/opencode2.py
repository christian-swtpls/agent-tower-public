"""OpenCode 2 in a tab (docs/opencode.md, "OpenCode 2"): `agent-tower opencode` runs it when it is installed.

OpenCode 2 splits what 1.x did in one process: a server (sessions, tools, web UI) and clients of it. A tab gets a server
of its own, so that the Tower's plugin in it reports to that tab. One pane then holds:

    opencode --server … -s <id>     the terminal client, in front: what tmux sees, and what ends the tab's OpenCode
    └ this module, watching         starts the two below, sends the first prompt, ends them when the client is gone
      ├ opencode serve              the server, in the pane's terminal but not in front (hook.agent_pid wants a terminal)
      └ node opencode2_page.js      its web page under /apps/<port>/, which is the tab's @web

OpenCode 2 keeps its config and database in a folder of its own (`home()`), beside 1.x's: 1.x cannot read a database that
2 has changed. The first start copies 1.x's sessions over. Only those two are moved, never XDG_*_HOME: git, gh and
gcloud, which the agent runs, look there too.

A new tab is slow because all of this has to start. So one is kept ready in a hidden tmux session (`keep`), without a
session or folder, and a new tab takes it over (`take`): its pane moves, nothing starts.
"""
from __future__ import annotations

import base64
import ctypes
import errno
import json
import logging
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path

VERSION = "2.6.7"   # the one the plugin and the page were checked on; docker/Dockerfile installs the same
HERE = Path(__file__).parent
PAGE = HERE / "opencode2_page.js"
PLUGIN = HERE / "opencode2_plugin.js"
GUI = HERE / "opencode2_gui"   # the Tower's panels in OpenCode's dock (dock.py); a `plugins` entry of the config
SPARE_SESSION = "_opencode"   # as window_bar.OPENCODE_SPARES, which keeps it out of the session picker
SESSION_ID = re.compile(r"ses_[0-9A-Za-z]{1,64}")
CLAUDE_LOGIN = Path(".claude/.credentials.json")
START_TIMEOUT = 40


class Failed(Exception):
    """OpenCode did not start; the message is for the user."""


def home() -> Path:
    return Path(os.environ.get("AGENT_TOWER_OPENCODE2_HOME") or Path.home() / ".local/share/agent-tower/opencode2")


def database() -> Path:
    return home() / "opencode.db"


def old_database() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode/opencode.db"


def binary() -> str | None:
    """OpenCode 2's program: one installed in the Tower's folder (`agent-tower opencode --tower-install`), else the
    image's `opencode2`. The real path: tmux, ps and the hook know an agent by its program's name, `opencode`."""
    if os.environ.get("AGENT_TOWER_OPENCODE") == "1":   # stay on 1.x
        return None
    for found in (home() / "app/bin/opencode", shutil.which("opencode2")):
        if found and os.access(found, os.X_OK):
            return str(Path(found).resolve())
    return None


AGENTS = ("claude", "codex", "opencode")


def default_agent() -> str:
    """What the Tower starts when nothing says which agent: OpenCode (its web page first) when OpenCode 2 is here,
    the rest only as fallback. `default_agent` in config.toml or AGENT_TOWER_DEFAULT_AGENT picks another.
    browser/window_bar.py default_agent() reads the same, without importing this."""
    from .config import load_config
    chosen = os.environ.get("AGENT_TOWER_DEFAULT_AGENT") or load_config().default_agent
    if chosen in AGENTS and (chosen != "opencode" or binary()):
        return chosen
    return "opencode" if binary() else "claude"


def install() -> int:
    """OpenCode 2 into the Tower's folder, for a tower whose image has none. Only this machine's build (270 MB): the
    npm package would bring four."""
    arch = {"x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(os.uname().machine)
    if not arch or sys.platform != "linux":
        print("agent-tower: OpenCode 2 can be installed this way on Linux x64 and arm64 only", file=sys.stderr)
        return 1
    package = f"@opencode/cli-linux-{arch}"
    app = home() / "app"
    app.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(["npm", "install", "--prefix", str(app), "--no-fund", "--no-audit", f"{package}@{VERSION}"])
    if done.returncode:
        return done.returncode
    (app / "bin").mkdir(exist_ok=True)
    link = app / "bin/opencode"
    link.unlink(missing_ok=True)
    link.symlink_to(app / "node_modules" / package / "bin/opencode")
    return subprocess.run([str(link), "--version"]).returncode


# ------------------------------------------------------------------ its folder ----

def default_config() -> dict:
    ask = "external_directory"   # OpenCode 2 no longer asks before leaving the tab's folder; the usual places are fine
    allowed = ["~/work/*", "/tmp/*", "~/.claude/*", "~/.local/share/agent-tower/*"]
    config: dict = {"$schema": "https://opencode.ai/config.json"}
    if (Path.home() / CLAUDE_LOGIN).exists():
        config["model"] = "claude-agent/opus"
    config["permissions"] = [{"action": ask, "resource": "*", "effect": "ask"}, *(
        {"action": ask, "resource": place.replace("~", str(Path.home()), 1), "effect": "allow"} for place in allowed)]
    return config


def servers() -> dict:
    """The Tower's MCP servers. codemode off: else their tools hide behind `execute`, and the Chrome guard with them."""
    from .installer import binary as tower
    found = {"agent-tower": {"type": "local", "command": [tower(), "mcp"], "codemode": False}}
    if shutil.which("chrome-devtools-mcp"):
        found["chrome-devtools"] = {"type": "local", "codemode": False,
                                    "command": ["chrome-devtools-mcp", "--browserUrl=http://127.0.0.1:9222"]}
    if shutil.which("browse"):   # the user's own Chrome, through the browse extension (docs/opencode.md, "Your own Chrome")
        found["browse"] = {"type": "local", "command": ["browse", "mcp"]}
    return found


def write(path: Path, text: str, mode: int = 0o644) -> None:
    """Whole or not at all, and only when it changes: OpenCode reloads on every write."""
    if path.exists() and path.read_text() == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f".{path.name}.{os.getpid()}")
    new.touch(mode=mode)
    new.write_text(text)
    new.replace(path)


def prepare() -> None:
    """The folder, ready for a start: the config is written once and then the user's, except the Tower's servers."""
    config = home() / "config"
    write(config / "plugins/agent-tower.js", f"export {{ default }} from {json.dumps(str(PLUGIN))}\n")
    (home() / "run").mkdir(mode=0o700, parents=True, exist_ok=True)
    path = config / "opencode.jsonc"
    try:
        data = json.loads(path.read_text()) if path.exists() else default_config()
        known = data.setdefault("mcp", {}).setdefault("servers", {})
        for name, server in servers().items():
            known.setdefault(name, server)
        gui(data)
        write(path, json.dumps(data, indent=2) + "\n")
    except (ValueError, AttributeError):
        pass   # the user's own, with comments: left alone
    skill_commands(config / "commands")
    copy_sessions()


# claude.ai skills whose tools OpenCode lacks: as CLAUDE_ONLY_SKILLS in opencode_plugin.js, which hides them
CLAUDE_ONLY_SKILLS = {"built-in-browser", "chrome-browser", "computer-use", "docs", "google-workspace",
                      "import-memory", "morning"}
COMMAND_MARK = "# managed by agent-tower: a slash command for the skill"
SKILL_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def skill_dirs() -> list[Path]:
    return [Path.home() / ".claude/skills", Path.home() / ".agents/skills", home() / "config/skills"]


def skill_description(text: str) -> str:
    """The frontmatter's description, its first sentence, for the command list."""
    match = re.match(r"---\n(.*?)\n---", text, re.S)
    line = re.search(r"^description:\s*(.+)$", match.group(1), re.M) if match else None
    if not line:
        return ""
    text = line.group(1).strip().strip("'\"")
    first = re.split(r"(?<=[.!?])\s|\s-\s", text, maxsplit=1)[0]
    return first if len(first) <= 120 else first[:117].rstrip() + "..."


def skill_commands(folder: Path) -> None:
    """`/<skill>` for every skill, as Claude Code has: OpenCode opens a skill only with `@<skill>`, and lists as
    slash commands only the files of its commands/ folder. A file of the user's with that name stays; ours for a
    skill that is gone goes."""
    wanted: dict[str, str] = {}
    for source in skill_dirs():
        for skill in sorted(source.glob("*/SKILL.md")) if source.is_dir() else []:
            name = skill.parent.name
            if name in CLAUDE_ONLY_SKILLS or not SKILL_NAME.match(name):
                continue
            try:
                about = skill_description(skill.read_text(errors="replace"))
            except OSError:
                continue
            front = f"---\n{COMMAND_MARK}\n" + (f"description: {json.dumps(about)}\n" if about else "") + "---\n"
            wanted[name] = (front + f"Load the `{name}` skill with the skill tool and follow it.\n")
    ours = {p.stem for p in folder.glob("*.md") if COMMAND_MARK in p.read_text(errors="replace")} \
        if folder.is_dir() else set()
    for name in ours - set(wanted):
        (folder / f"{name}.md").unlink(missing_ok=True)
    for name, text in wanted.items():
        path = folder / f"{name}.md"
        if path.exists() and name not in ours:
            continue   # the user's own
        write(path, text)


def gui(data: dict) -> None:
    """The dock panels' plugin among the config's `plugins`, at this install's path: one of another checkout goes."""
    plugins = data.setdefault("plugins", [])
    if not isinstance(plugins, list):
        return
    plugins[:] = [p for p in plugins if not (isinstance(p, str) and Path(p).name == GUI.name and p != str(GUI))]
    if str(GUI) not in plugins:
        plugins.append(str(GUI))


def copy_sessions() -> None:
    """1.x's sessions, once. OpenCode 2 brings the copy up to its own format when it opens it."""
    if database().exists() or not old_database().exists():
        return
    part = database().with_name(f".opencode.db.{os.getpid()}")
    try:
        with closing(sqlite3.connect(f"file:{old_database()}?mode=ro", uri=True)) as old, \
                closing(sqlite3.connect(part)) as new:
            old.backup(new)
        os.link(part, database())   # refuses to replace one that another tab made meanwhile
    except (sqlite3.Error, OSError):
        pass   # OpenCode 2 starts with none; 1.x still has them
    finally:
        part.unlink(missing_ok=True)


def environment(password: str) -> dict[str, str]:
    env = {**os.environ, "OPENCODE_CONFIG_DIR": str(home() / "config"), "OPENCODE_DB": str(database()),
           "OPENCODE_PASSWORD": password, "OPENCODE_DISABLE_AUTOUPDATE": "1"}
    env.pop("OPENCODE_SERVER_PASSWORD", None)
    return env


# ------------------------------------------------------------------ its server ----

class Api:
    def __init__(self, url: str, password: str):
        self.url = url
        self.auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()

    def __call__(self, path: str, body: dict | None = None, *, folder: str | None = None, timeout: float = 10):
        if folder is not None:
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode({"location[directory]": folder})
        request = urllib.request.Request(self.url + path, headers={"authorization": self.auth})
        if body is not None:
            request.data = json.dumps(body).encode()
            request.add_header("content-type", "application/json")
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            text = answer.read()
        return json.loads(text) if text else None


def warn(message: str, *args) -> None:
    """Into the Tower's log (tower.log): `agent-tower opencode` runs without the CLI's logging set up."""
    log = logging.getLogger(__name__)
    try:
        if not logging.getLogger("agent_tower").handlers:
            from .config import load_config, setup_logging
            setup_logging(load_config())
        log.warning(message, *args)
    except Exception:   # noqa: BLE001  a log line must never stop a tab
        pass


START_TRIES = 2   # a new server, once more, when the first never answered (watch)
FAILURES = (OSError, ValueError, KeyError, TypeError)   # URLError and timeouts are OSErrors


def until(check, seconds: float, every: float = 0.1):
    end = time.monotonic() + seconds
    while True:
        try:
            found = check()
            if found:
                return found
        except FAILURES:
            pass
        if time.monotonic() > end:
            return None
        time.sleep(every)


def connect_claude(api: Api, folder: str) -> None:
    """Claude Code's own login, when there is one and OpenCode has no Claude connection yet."""
    if not (Path.home() / CLAUDE_LOGIN).exists():
        return
    path = "/api/integration/claude-agent"
    try:
        info = until(lambda: api(path, folder=folder), 6, 0.3)
        if info and not (info.get("data") or info).get("connections"):
            api(path + "/connect/external", {"methodID": "claude-login"}, folder=folder)
    except FAILURES:
        pass   # the page can still connect it


def models(api: Api, folder: str) -> list[dict]:
    return api("/api/model", folder=folder)["data"]


def save_models(api: Api, folder: str) -> None:
    """Names and context windows for the tab's header (browser/resume.py), in the shape of 1.x's catalog."""
    catalog: dict = {}
    for m in models(api, folder):
        catalog.setdefault(m["providerID"], {"models": {}})["models"][m["id"]] = {"name": m["name"],
                                                                                  "limit": m.get("limit") or {}}
    if catalog:
        write(home() / "models.json", json.dumps(catalog))


def models_loaded(api: Api, folder: str) -> bool:
    """Claude's come a few seconds after the rest."""
    claude = (Path.home() / CLAUDE_LOGIN).exists()
    return bool(until(lambda: any(m["providerID"] == "claude-agent" or not claude for m in models(api, folder)), 20, 0.25))


def model_ref(name: str | None) -> dict | None:
    provider, _, model = (name or "").partition("/")
    return {"providerID": provider, "id": model} if model else None


def new_session(api: Api, folder: str, title: str | None = None, model: str | None = None) -> str:
    body: dict = {"location": {"directory": folder}}
    if title:
        body["title"] = title
    if model_ref(model):
        body["model"] = model_ref(model)
    return api("/api/session", body)["data"]["id"]


IMAGE_PATH = re.compile(r"(?<!\S)(/\S+\.(?:png|jpe?g|gif|webp))(?!\S)", re.IGNORECASE)
MAX_ATTACHMENT = 20 * 1024 * 1024   # the API's limit for one file


def image_files(prompt: str) -> list[dict]:
    """The images a prompt names by path (an image pasted into the new-tab dialog becomes its path), as attachments:
    the model then sees the image itself, as Claude Code does for a pasted path. The path stays in the text."""
    files, seen = [], set()
    for match in IMAGE_PATH.finditer(prompt):
        path = Path(match.group(1))
        try:
            if path in seen or not path.is_file() or path.stat().st_size > MAX_ATTACHMENT:
                continue
        except OSError:
            continue
        seen.add(path)
        files.append({"uri": path.as_uri(), "name": path.name})
    return files


PAGE_WAIT = 10   # seconds a first prompt waits for the tab's page to listen; a tab nobody looks at (patrols) sends after


def wait_for_page(page, wait: float = PAGE_WAIT) -> bool:
    """Until the tab's page reads OpenCode's events (opencode2_page.js says "listening"), at most `wait` seconds. A prompt
    sent while the page loads can fall between the history it read and its event stream: the turn (the prompt, its
    answer or both) then shows only after a reload."""
    if page is None or page.stdout is None:
        return False
    end = time.monotonic() + wait
    while (left := end - time.monotonic()) > 0:
        if not select.select([page.stdout], [], [], left)[0]:
            return False
        line = page.stdout.readline()
        if not line:   # the page ended
            return False
        if line.strip() == "listening":
            return True
    return False


def send_prompt(api: Api, session: str, folder: str, prompt: str) -> None:
    """The first prompt, once the folder's models are there: before that it fails with "Model unavailable"."""
    models_loaded(api, folder)
    body: dict = {"text": prompt}
    if files := image_files(prompt):
        body["files"] = files
    api(f"/api/session/{session}/prompt", body)


# ------------------------------------------------------------------ one tab ----

def tmux(*args: str) -> str:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5, check=True).stdout.strip()


def die_with_parent() -> None:
    """In the child: not in the terminal's foreground group, and ended when its parent is killed."""
    os.setpgid(0, 0)
    try:
        ctypes.CDLL(None).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


WATCHERS_NEEDED = 4   # inotify instances a starting server takes (2 while it runs, more while it starts)
NO_WATCHERS = ("Too many OpenCode tabs are open: this machine has no file watchers left for another one "
               "(inotify instances, fs.inotify.max_user_instances). Close a few tabs and try again.")


def watchers_left(needed: int = WATCHERS_NEEDED) -> bool:
    """Whether `needed` more inotify instances can be had, by opening and closing them: the limit is per user and
    counts processes this one cannot see. Without them OpenCode's server never answers ("EMFILE" in its log only)."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        return True
    fds = []
    try:
        for _ in range(needed):
            fd = libc.inotify_init1(os.O_CLOEXEC)
            if fd < 0:
                return ctypes.get_errno() not in (errno.EMFILE, errno.ENFILE)
            fds.append(fd)
        return True
    except AttributeError:   # no inotify here
        return True
    finally:
        for fd in fds:
            os.close(fd)


def start(folder: str, env: dict[str, str], log: Path):
    """(server, page or None, what they are). The page needs node; without it the tab is its terminal."""
    from .opencode_launch import free_port
    program = binary()
    if not program:
        raise Failed("OpenCode 2 is not installed")
    if not watchers_left():
        raise Failed(NO_WATCHERS)
    password = secrets.token_hex(16)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = {**env, **{k: v for k, v in environment(password).items() if k.startswith("OPENCODE_")}}
    env.pop("OPENCODE_SERVER_PASSWORD", None)
    with log.open("wb") as out:
        server = subprocess.Popen([program, "serve", "--hostname", "127.0.0.1", "--port", str(port)], cwd=folder, env=env,
                                  stdin=subprocess.DEVNULL, stdout=out, stderr=out, preexec_fn=die_with_parent)
    api = Api(url, password)

    def up():
        if server.poll() is not None:
            raise Failed("OpenCode did not start:\n" + "\n".join(log.read_text(errors="replace").splitlines()[-15:]))
        return api("/api/session?limit=1") is not None

    if not until(up, START_TIMEOUT):
        server.kill()
        raise Failed(f"OpenCode did not answer within {START_TIMEOUT} s ({log})")
    page, address = None, None
    if shutil.which("node"):
        page = subprocess.Popen(["node", str(PAGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                stderr=subprocess.DEVNULL, preexec_fn=die_with_parent)
        page.stdin.write(json.dumps({"target": url, "password": password, "secret": page_secret()}) + "\n")
        page.stdin.flush()   # and stays open: the page ends when it closes
        if select.select([page.stdout], [], [], 10)[0]:
            address = page.stdout.readline().strip() or None
    return server, page, {"url": url, "password": password, "page": address}


def page_secret() -> str:
    """Lets one tab's page tell another tab's from a stranger on the shared port (opencode2_page.js)."""
    path = home() / "run/secret"
    try:
        with open(path, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as new:
            new.write(secrets.token_hex(16))
    except FileExistsError:
        pass
    return path.read_text()


def tell_plugin(pane: str | None, session: str) -> None:
    """Which session the tab has: OpenCode names it to its plugins only at the first prompt."""
    if pane:
        tmux("set-option", "-p", "-t", pane, "@opencode_session", session)


def show_page(pane: str | None, address: str | None, session: str, view: str | None) -> None:
    """The page as the pane's tab's, terminal first unless `view` is "web"."""
    if pane and address:
        tmux("set-option", "-w", "-t", pane, "@web_beside", "page" if view == "web" else "1", ";",
             "set-option", "-w", "-t", pane, "@web", f"{address}&session={session}")


def hide_page(pane: str | None, address: str | None) -> None:
    if not pane or not address:
        return
    try:
        if tmux("show-options", "-wqv", "-t", pane, "@web").startswith(address):
            tmux("set-option", "-wqu", "-t", pane, "@web", ";", "set-option", "-wqu", "-t", pane, "@web_beside")
    except (subprocess.SubprocessError, OSError):
        pass   # the tab is gone


def gone(pid: int, wait: float) -> bool:
    """True once the process has ended, after at most `wait` seconds."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    try:
        return bool(select.select([fd], [], [], wait)[0])
    finally:
        os.close(fd)


def stop(*processes) -> None:
    """Asked first: the server's plugin still tells the Tower that the session ended."""
    running = [p for p in processes if p and p.poll() is None]
    for p in running:
        p.terminate()
    for p in running:
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def watch(client: int, tell: int, folder: str, env: dict[str, str], log: Path, prompt: str | None, ready) -> None:
    """The process behind a tab: starts server and page, hands `tell` what they are, ends them with the client.
    ready(api, about) says which session and folder the tab has; for a spare that is when a tab takes it."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    server = page = None
    pane, about = env.get("TMUX_PANE"), {}

    def end(*_):
        hide_page(pane, about.get("page"))
        stop(server, page)
        os._exit(0)

    signal.signal(signal.SIGTERM, end)
    try:
        for attempt in range(START_TRIES):
            server, page, about = start(folder, env, log)
            api = Api(about["url"], about["password"])
            connect_claude(api, folder)
            try:
                answer = ready(api, about)
                break
            except FAILURES as e:
                # A fresh server sometimes never answers its first requests for a folder (seen while other tabs
                # start: nothing in its log), and a new one does: once more with a new server, the prompt kept.
                warn("opencode: new server did not answer (%s), attempt %d of %d",
                                                    e, attempt + 1, START_TRIES)
                stop(server, page)
                server = page = None
                if attempt + 1 == START_TRIES:
                    raise
        if answer is None:   # a spare nobody needs any more
            end()
        os.write(tell, json.dumps({**about, **answer}).encode())
        os.close(tell)
        prompt = answer.get("prompt") or prompt
        try:
            if prompt:
                wait_for_page(page)
                send_prompt(api, answer["session"], answer["folder"], prompt)
        except FAILURES as e:   # the tab is there, without its first prompt: say so in the log, never silently
            warn("opencode: first prompt not sent to %s: %s", answer["session"], e)
        try:
            models_loaded(api, answer["folder"])
            save_models(api, answer["folder"])
        except FAILURES:
            pass
        while not gone(client, 60) and server.poll() is None:
            pass
    except Failed as e:
        os.write(tell, json.dumps({"error": str(e)}).encode())
    except Exception as e:   # noqa: BLE001  the client waits for an answer
        try:
            os.write(tell, json.dumps({"error": f"OpenCode did not start: {e}"}).encode())
        except OSError:
            pass
    end()


def run(folder: str, env: dict[str, str], ready, prompt: str | None = None) -> int:
    """Start all of a tab and become its terminal client."""
    prepare()
    log = home() / "run" / f"server-{(env.get('TMUX_PANE') or str(os.getpid())).lstrip('%')}.log"
    client = os.getpid()
    listen, tell = os.pipe()
    if os.fork() == 0:
        os.close(listen)
        os.setpgid(0, 0)
        try:
            watch(client, tell, folder, env, log, prompt, ready)
        finally:
            os._exit(0)
    os.close(tell)
    with os.fdopen(listen, "rb") as pipe:
        answer = json.loads(pipe.read() or b"{}")
    if "session" not in answer:
        if answer.get("error"):
            print(f"agent-tower: {answer['error']}", file=sys.stderr)
        return 1
    try:
        os.chdir(answer["folder"])
    except OSError:
        pass   # the session's folder is gone; OpenCode says so
    program = binary()
    os.execve(program, ["opencode", "--server", answer["url"], "-s", answer["session"]],
              {**env, "OPENCODE_PASSWORD": answer["password"], "OPENCODE_CONFIG_DIR": str(home() / "config"),
               "OPENCODE_DISABLE_AUTOUPDATE": "1"})


# ------------------------------------------------------------------ the command ----

def parse(args: list[str]) -> dict | None:
    """What the Tower's own start lines use. None: something else (a subcommand, a flag of OpenCode's), which then goes
    to OpenCode as it is."""
    names = {"-s": "session", "--session": "session", "-m": "model", "--model": "model", "--prompt": "prompt",
             "-p": "prompt"}
    found: dict = {}
    rest = iter(args)
    for arg in rest:
        flag, attached, value = arg.partition("=")
        if flag not in names:
            return None
        found[names[flag]] = value if attached else next(rest, "")
    return found


def main(args: list[str]) -> int:
    if args[:1] == ["--tower-install"]:
        return install()
    if args[:1] == ["--tower-spare"]:
        return spare()
    if args[:1] == ["--tower-take"]:
        return take(json.load(sys.stdin))
    if args[:1] == ["--tower-keep"]:
        return keep()
    asked = parse(args)
    if asked is None:
        prepare()
        program = binary()
        os.execve(program, ["opencode", *args], environment(os.environ.get("OPENCODE_PASSWORD") or secrets.token_hex(16)))
    env = dict(os.environ)
    title, view = env.pop("AGENT_TOWER_TITLE", None), env.pop("AGENT_TOWER_OPENCODE_VIEW", None)
    session, here = asked.get("session"), os.getcwd()
    print("Starting OpenCode…", flush=True)

    def ready(api: Api, about: dict) -> dict:
        folder = here
        if session:
            try:
                folder = api(f"/api/session/{session}")["data"]["location"]["directory"]
            except urllib.error.HTTPError:
                raise Failed(f"OpenCode has no session {session}") from None
        made = session or new_session(api, here, title, asked.get("model"))
        tell_plugin(env.get("TMUX_PANE"), made)
        show_page(env.get("TMUX_PANE"), about["page"], made, view)
        return {"session": made, "folder": folder}

    return run(here, env, ready, asked.get("prompt"))


def has_session(session: str) -> bool:
    """Whether OpenCode 2 has it, or will after the first copy."""
    places = [(database(), "session_v2"), (database(), "session")] if database().exists() else [(old_database(), "session")]
    for path, table in places:
        try:
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)) as db:
                if db.execute(f"SELECT 1 FROM {table} WHERE id = ?", (session,)).fetchone():
                    return True
        except sqlite3.Error:
            continue
    return False


# ------------------------------------------------------------------ the spare ----

def spares() -> Path:
    return home() / "run/spares"


def stamp() -> str:
    """The code a spare runs: one from before an update is not used."""
    return "-".join(str(int(p.stat().st_mtime)) for p in (Path(__file__), PAGE, PLUGIN, GUI / "init.js")) + f"-{binary()}"


def wanted() -> bool:
    """Worth its memory (about 360 MB): some tab shows OpenCode's page."""
    try:
        return "session=ses_" in tmux("list-windows", "-a", "-F", "#{@web}")
    except (subprocess.SubprocessError, OSError):
        return False


def spare() -> int:
    """`agent-tower opencode --tower-spare`, in a pane of SPARE_SESSION: everything a tab needs, waiting for one."""
    env = dict(os.environ)
    pane = env["TMUX_PANE"]
    folder = str(Path.home())

    def ready(api: Api, about: dict) -> dict | None:
        try:
            models_loaded(api, folder)
            save_models(api, folder)
        except FAILURES:
            pass
        name = pane.lstrip("%")
        offer, go = spares() / f"{name}.json", spares() / f"{name}.go"
        go.unlink(missing_ok=True)
        write(offer, json.dumps({**about, "pane": pane, "stamp": stamp()}), 0o600)
        return wait_to_be_taken(offer, go, client)

    client = os.getpid()
    spares().mkdir(mode=0o700, parents=True, exist_ok=True)
    return run(folder, env, ready)


def wait_to_be_taken(offer: Path, go: Path, client: int, every: float = 60) -> dict | None:
    """A spare's wait: the tab that takes it writes `go`. None when no tab will: its pane is gone (closed by hand, or by a
    take() that found it from before an update and dropped its offer), or no tab shows OpenCode any more."""
    checked = time.monotonic()
    while not go.exists():
        if gone(client, 0.05):   # nobody can show it: the offer goes, a take() that has it already finds no pane
            offer.unlink(missing_ok=True)
            return None
        if time.monotonic() - checked > every:
            checked = time.monotonic()
            if not wanted():
                try:
                    offer.rename(offer.with_suffix(".taken"))   # not while a tab takes it
                except FileNotFoundError:
                    continue
                offer.with_suffix(".taken").unlink()
                return None
    answer = json.loads(go.read_text())
    go.unlink()
    return answer


def sweep_spares(panes: set[str], only: set[int] | None = None) -> int:
    """Ends spares whose pane is gone, as a spare now does by itself (wait_to_be_taken): one from before that fix waited
    forever, its server running (one per update, each with its file watchers). Returns how many."""
    ended = 0
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or (only is not None and int(proc.name) not in only):
            continue
        try:
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            if b"--tower-spare" not in argv or b"opencode" not in argv:
                continue
            env = dict(line.partition(b"=")[::2] for line in (proc / "environ").read_bytes().split(b"\0") if line)
            pane = env.get(b"TMUX_PANE", b"").decode()
            if pane and pane not in panes:
                os.kill(int(proc.name), signal.SIGTERM)   # the watcher stops its server and page (watch's end)
                (spares() / f"{pane.lstrip('%')}.json").unlink(missing_ok=True)
                ended += 1
        except (OSError, ValueError):
            continue
    return ended


def keep() -> int:
    """`agent-tower opencode --tower-keep`: start a spare, unless there is one, or one is starting."""
    try:
        if live := set(tmux("list-panes", "-a", "-F", "#{pane_id}").split()):
            sweep_spares(live)
    except (subprocess.SubprocessError, OSError):
        pass
    if not binary() or os.environ.get("AGENT_TOWER_OPENCODE_SPARE") == "0" or not wanted():
        return 0
    try:
        panes = tmux("list-panes", "-s", "-t", f"={SPARE_SESSION}", "-F", "#{pane_id}").split()
    except (subprocess.SubprocessError, OSError):
        panes = []
    if panes:
        return 0
    # Like a tab the Tower opens, it is a shell afterwards, in the folder the tab got.
    command = (f"{shlex.quote(shutil.which('agent-tower') or sys.argv[0])} opencode --tower-spare; "
               'at=$(tmux show-options -pqv -t "$TMUX_PANE" @opencode_folder); [ -n "$at" ] || exit; '
               'cd "$at"; exec "${SHELL:-bash}"')
    tmux("new-session", "-d", "-s", SPARE_SESSION, "-n", "opencode", "-x", "80", "-y", "50", "-c", str(Path.home()),
         "sh", "-m", "-c", command)   # -m: a job of its own, so tmux sees OpenCode and its folder
    return 0


def take(asked: dict) -> int:
    """`agent-tower opencode --tower-take`, a tab's wishes on stdin: gives it the spare and prints its window, or
    returns 1 and has changed nothing (window_bar.open_opencode then starts one the slow way)."""
    if not binary():
        return 1
    for offer in sorted(spares().glob("*.json")):
        mine = offer.with_suffix(".taken")
        try:
            offer.rename(mine)
        except FileNotFoundError:
            continue   # another tab was faster
        about = json.loads(mine.read_text())
        mine.unlink()
        pane = about["pane"]
        try:
            if about["stamp"] != stamp():
                raise ValueError("from before an update")
            window = tmux("display-message", "-p", "-t", pane, "#{window_id}")
            session = new_session(Api(about["url"], about["password"]), asked["folder"], asked.get("title"),
                                  asked.get("model"))
        except (*FAILURES, subprocess.SubprocessError):
            subprocess.run(["tmux", "kill-pane", "-t", pane], capture_output=True)
            continue
        go = offer.with_suffix(".go")
        write(go, json.dumps({"session": session, "folder": asked["folder"], "prompt": asked.get("prompt")}), 0o600)
        tell_plugin(pane, session)
        show_page(pane, about["page"], session, asked.get("view"))
        tmux("set-option", "-p", "-t", pane, "@opencode_folder", asked["folder"], ";",
             "rename-window", "-t", window, "--", asked["label"], ";",
             "move-window", "-a", "-s", window, "-t", asked["after"], ";",
             "select-window", "-t", f"={asked['tmux']}:{window}")
        print(window)
        return 0
    return 1
