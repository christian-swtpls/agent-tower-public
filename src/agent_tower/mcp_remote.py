"""The Tower's remote MCP: the user's own chat bot (Claude Desktop, LM Studio, Cursor, Open WebUI, any MCP client) sees
and steers the tower's sessions over Streamable HTTP at <tower>/mcp.

`agent-tower mcp` (mcp_server.py) is for the agents in the tabs: stdio, one per session, and its tools describe the
calling session. This one is for someone outside: it is no session, so its tools are the user's view of the tower
(the sessions, what waits on the user, patrols) and a few of the user's actions (write to a tab, answer its
questions, stage its drafts, open a tab, push a notification). It never kills, closes or approves anything, and what
it writes into a tab says it came from the chat bot, not the user (messages.REMOTE).

  where     a Unix socket ($TOWER_STATE/mcp.sock); Caddy routes /mcp to it, past the page's own sign-in (the
            container's password, the host's Tailscale login), since the token below is this route's sign-in
  token     every request carries `Authorization: Bearer <token>` (mcp-remote.json, mode 600; Tower control → MCP
            shows it and makes a new one)
  mode      act (default) | read (the act tools refuse) | off (every request is refused), set in Tower control → MCP
  log       each call: when, client, tool, arguments, outcome (mcp-remote.jsonl, the newest LOG_KEEP)
  server    the home pane runs it in a thread (start_background), one per tower (a lock), like the cron scheduler;
            `agent-tower mcp-remote serve` runs it alone. Stateless HTTP with JSON answers: a restart loses nothing.

The client names itself with `?client=<name>` on the URL (or an X-Tower-Client header), which the log and the
messages it writes show; else its User-Agent.

A new tab opens where the user looks: an OpenCode tab in the web app while it is the start page (that app lists only
the tabs it opened itself), else a tmux window in the tower's session; `where()` says where a session's tab is shown.
"""
from __future__ import annotations

import contextvars
import fcntl
import functools
import inspect
import json
import logging
import os
import re
import secrets
import shlex
import socket
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs

log = logging.getLogger("agent_tower.mcp_remote")

SETTINGS_FILE = "mcp-remote.json"
LOG_FILE = "mcp-remote.jsonl"
LOCK_FILE = "mcp-remote.lock"
LOG_KEEP = 300
LOG_SHOWN = 60
ARGS_CLIP = 240
MODES = ("act", "read", "off")
PATH = "/mcp"
CLIENT_LIMIT = 40
WAIT_LIMIT_S = 120
POLL_S = 2
SCREEN_LINES = 60
TEXT_CLIP = 4000

_client: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_remote_client", default="chat bot")


def socket_path() -> Path:
    return Path(os.environ.get("TOWER_STATE") or Path.home() / ".local/share/browser-tmux") / "mcp.sock"


# ---------------------------------------------------------------- settings: mode and token


def _new_token() -> str:
    return "atw_" + secrets.token_urlsafe(32)


def settings(home: Path) -> dict:
    """{"mode", "token"}; written once with a fresh token (mode 600) when there is none."""
    path = Path(home) / SETTINGS_FILE
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    changed = False
    if data.get("mode") not in MODES:
        data["mode"], changed = "act", True
    if not isinstance(data.get("token"), str) or len(data["token"]) < 20:
        data["token"], data["token_at"], changed = _new_token(), time.time(), True
    if changed:
        _write(path, data)
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


PUBLIC = re.compile(r"https://[a-z0-9.-]+\.[a-z]{2,}")


def set_public(home: Path, url: str) -> dict:
    """The public address Claude's connectors (and so the phone apps) reach the tower at, e.g.
    https://tower-mcp.example.ts.net: their OAuth sign-in is issued for it. Empty: none."""
    url = (url or "").strip().rstrip("/").removesuffix("/mcp")
    if url and not PUBLIC.fullmatch(url):
        return {"ok": False, "error": "an https address with no port and no path, e.g. https://tower-mcp.example.ts.net"}
    data = settings(home)
    data["public_url"] = url
    _write(Path(home) / SETTINGS_FILE, data)
    return {"ok": True, "public_url": url, "connector_url": f"{url}{PATH}" if url else None,
            "note": "the server picks it up within a minute"}


def set_mode(home: Path, mode: str) -> dict:
    if mode not in MODES:
        return {"ok": False, "error": f"mode is one of {', '.join(MODES)}"}
    data = settings(home)
    data["mode"] = mode
    _write(Path(home) / SETTINGS_FILE, data)
    return {"ok": True, "mode": mode}


def rotate(home: Path) -> dict:
    """A new token: every client with the old one is refused from now on."""
    data = settings(home)
    data["token"], data["token_at"] = _new_token(), time.time()
    _write(Path(home) / SETTINGS_FILE, data)
    return {"ok": True, "token": data["token"]}


# ---------------------------------------------------------------- the call log


def _clip(value, limit: int = ARGS_CLIP) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def record(home: Path, entry: dict) -> None:
    path = Path(home) / LOG_FILE
    try:
        with path.open("a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if path.stat().st_size > LOG_KEEP * 600:
            lines = path.read_text().splitlines()[-LOG_KEEP:]
            path.write_text("\n".join(lines) + "\n")
    except OSError:
        log.exception("could not write the MCP call log")


def calls(home: Path, n: int = LOG_SHOWN) -> list[dict]:
    """The newest calls first."""
    try:
        lines = (Path(home) / LOG_FILE).read_text().splitlines()[-n:]
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# ---------------------------------------------------------------- the tools


def client_name(headers: dict[str, str], query: str) -> str:
    """What the client calls itself: ?client=, X-Tower-Client, else its User-Agent (up to the version)."""
    asked = (parse_qs(query).get("client") or [""])[0] or headers.get("x-tower-client", "")
    if not asked:
        agent = headers.get("user-agent", "")
        asked = re.split(r"[/(;]", agent, maxsplit=1)[0] if agent else ""
    text = " ".join("".join(c if c.isprintable() else " " for c in asked).split())
    return text[:CLIENT_LIMIT] or "chat bot"


def sender_key(client: str) -> str:
    from .messages import REMOTE
    return REMOTE + (re.sub(r"[^a-z0-9]+", "-", client.casefold()).strip("-") or "chat-bot")


TOOLS: dict[str, str] = {}   # tool name -> read | act (in the order they are made)
TOOL_DOCS: dict[str, str] = {}   # tool name -> its first sentence (an MCP Bundle's manifest lists them)


def build(cfg):
    """A fresh MCP server with the remote tools (each start of the HTTP app needs its own)."""
    from mcp.server.mcpserver import MCPServer

    from . import db, drafts, messages, questions, store, view

    home = Path(cfg.home)
    server = MCPServer("agent-tower", **_auth(cfg), instructions=(
        "The user's Agent Tower: the coding agents (Claude Code, Codex, OpenCode) running in its tabs. You act for the "
        "user from outside the tower. Start with `sessions` or `waiting_on_me`. To get something done, write to a "
        "session with `message` (it arrives once that session is idle), then `wait_for_reply` or read it later with "
        "`session`. What you write arrives marked as from the user's chat bot, not as the user: an agent will not take "
        "it as the user's yes to something risky. Never answer a question for the user that the user didn't decide."))

    def tool(kind: str):
        def wrap(fn):
            TOOLS[fn.__name__] = kind
            first = re.split(r"(?<=\.)\s", " ".join((inspect.getdoc(fn) or "").split()), maxsplit=1)[0]
            TOOL_DOCS[fn.__name__] = first.split(": ", 1)[0].rstrip(".") + "."

            def before(kwargs):
                mode = settings(home)["mode"]
                refused = None
                if mode == "off" or (kind == "act" and mode != "act"):
                    refused = {"ok": False, "error": f"the Tower's MCP is {'off' if mode == 'off' else 'read-only'}: "
                                                     "the user can change that in Tower control → MCP"}
                return time.time(), {"at": time.time(), "client": _client.get(), "tool": fn.__name__, "kind": kind,
                                     "args": _clip({k: v for k, v in kwargs.items() if v not in (None, False)})}, refused

            def after(entry, started, result=None, error=None):
                entry["ms"] = int((time.time() - started) * 1000)
                if error is not None:
                    entry["ok"], entry["error"] = False, _clip(str(error), 300)
                else:
                    entry["ok"] = not (isinstance(result, dict) and result.get("ok") is False)
                    if not entry["ok"]:
                        entry["error"] = _clip(str(result.get("error") or result.get("text") or ""), 300)
                record(home, entry)

            if inspect.iscoroutinefunction(fn):
                @functools.wraps(fn)
                async def run(**kwargs):
                    started, entry, refused = before(kwargs)
                    if refused:
                        after(entry, started, refused)
                        return refused
                    try:
                        result = await fn(**kwargs)
                    except Exception as error:
                        after(entry, started, error=error)
                        raise
                    after(entry, started, result)
                    return result
            else:
                @functools.wraps(fn)
                def run(**kwargs):
                    started, entry, refused = before(kwargs)
                    if refused:
                        after(entry, started, refused)
                        return refused
                    try:
                        result = fn(**kwargs)
                    except Exception as error:
                        after(entry, started, error=error)
                        raise
                    after(entry, started, result)
                    return result
            server.add_tool(run, name=fn.__name__, description=inspect.getdoc(fn))
            return fn
        return wrap

    def conn():
        return closing(db.connect(cfg.db))

    def there(c) -> list[dict]:
        return messages.sessions(c, cfg)

    def find(c, to: str) -> dict:
        return messages.find(there(c), to)

    # ------------------------------------------------------------ read

    @tool("read")
    def sessions() -> dict:
        """The agent sessions open in the tower's tabs: name (the tab's), key, agent (claude, codex, opencode), status
        (working, idle, waiting = needs the user, blocked, background), what it works on, what it waits for, project,
        branch, seconds since it last did something, and where the user sees its tab (visible, view, link: a path on
        the tower's own address; visible=false with a reason when the tower shows it in no tab). `tower` says which
        tower answered. Use a name or key with the other tools."""
        with conn() as c:
            rows = {r["key"]: r for r in c.execute("SELECT * FROM agents WHERE kind='session' AND ended_at IS NULL")}
            objectives = {r["agent_key"]: r["current"] for r in c.execute("SELECT agent_key, current FROM objectives")}
            out = []
            for s in there(c):
                r = rows.get(s["key"])
                at = messages.pane_of(c, s["key"])
                out.append(s | {k: v for k, v in {
                    "objective": objectives.get(s["key"]),
                    "task": r and r["current_task"], "waiting_for": r and (r["waiting_for"] or r["observed_wait"]),
                    "last_prompt": r and _clip(r["last_prompt"] or "", 200)}.items() if v}
                    | (where(at[0]) if at else {"visible": False, "reason": "it is in no tab"}))
        return {"ok": True, "tower": tower_info(cfg), "sessions": out}

    @tool("read")
    def session(to: str, screen: bool = False) -> dict:
        """One session in detail: its objective, task, next step, what it waits for, its last prompt and its last
        reply (what it said when its turn ended), open questions and drafts for the user. screen=true adds the last
        lines of its tab's terminal (what the user would see there; an OpenCode tab shows its web page instead).
        Also where the user sees its tab (visible, view, link) and which tower answered (`tower`)."""
        with conn() as c:
            try:
                s = find(c, to)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            r = store.get_agent(c, s["key"])
            o = c.execute("SELECT current, success_criteria FROM objectives WHERE agent_key=?", (s["key"],)).fetchone()
            q = questions.open_set(c, s["key"])
            d = drafts.open_drafts(c, s["key"])
            pane = messages.pane_of(c, s["key"])
            at = pane if screen and pane and not pane[0].startswith("web:") else None
        s = s | (where(pane[0]) if pane else {"visible": False, "reason": "it is in no tab"}) | {"tower": tower_info(cfg)}
        out = s | {k: v for k, v in {
            "objective": o and o["current"], "success_criteria": o and o["success_criteria"],
            "task": r["current_task"], "next_action": r["next_action"], "progress": r["progress_summary"],
            "waiting_for": r["waiting_for"] or r["observed_wait"], "last_prompt": _clip(r["last_prompt"] or "", 1500),
            "last_reply": r["last_message"],
            "open_questions": q and {"id": q["id"], "questions": q["questions"]},
            "open_drafts": d and [drafts.public(x) for x in d]}.items() if v} | {"ok": True}
        if at:
                try:
                    text = subprocess.run(["tmux", "capture-pane", "-p", "-J", "-t", at[0], "-S", f"-{SCREEN_LINES}"],
                                          capture_output=True, text=True, timeout=10).stdout
                    out["screen"] = "\n".join(text.rstrip("\n").splitlines()[-SCREEN_LINES:])
                except (subprocess.SubprocessError, OSError):
                    pass
        return out

    @tool("read")
    def waiting_on_me() -> dict:
        """Everything that waits on the user now: sessions that need them (a permission prompt, a question, blocked,
        or done and waiting), their open question lists (answer with answer_questions) and message drafts (stage with
        stage_draft), and what the patrols raised."""
        with conn() as c:
            views = [v for v in view.load(c, cfg, with_signals=False) if v.needs_user]
            names = {s["key"]: s["name"] for s in there(c)}
            out: dict = {"ok": True, "sessions": [
                {"name": names.get(v.key) or view.agent_name(v), "key": v.key, "status": v.status,
                 "waiting_for": v.row["waiting_for"] or v.row.get("observed_wait"),
                 "task": v.row["current_task"]} for v in views]}
            out["questions"] = []
            for key in questions.by_session(c):   # only those of sessions still open in a tab
                q = questions.open_set(c, key) if key in names else None
                if q:
                    out["questions"].append({"session": names.get(key, key), "key": key, "id": q["id"],
                                             "questions": q["questions"]})
            out["drafts"] = [{"session": names.get(key, key), **drafts.public(d)}
                             for key in drafts.by_session(c) if key in names for d in drafts.open_drafts(c, key)]
        out["patrols"] = [{"patrol": j["name"], "focusons": j["focusons"]} for j in _patrols(cfg) if j.get("focusons")]
        return out

    @tool("read")
    def patrols() -> dict:
        """The patrols (scheduled agent runs) of the tower: name, schedule, paused, the latest run's report and the
        focusons (what each raised for the user)."""
        return {"ok": True, "patrols": _patrols(cfg)}

    @tool("read")
    def recent_messages(limit: int = 20) -> dict:
        """The messages this chat bot wrote to sessions, newest first, with whether each arrived (queued, delivered,
        failed)."""
        with conn() as c:
            rows = c.execute("SELECT id, created_at, to_name, to_key, state, delivered_at, error, text FROM "
                             "session_messages WHERE from_key LIKE ? ORDER BY id DESC LIMIT ?",
                             (messages.REMOTE + "%", max(1, min(int(limit), 100)))).fetchall()
        return {"ok": True, "messages": [dict(r) | {"text": _clip(r["text"], 300)} for r in rows]}

    @tool("read")
    async def wait_for_reply(to: str, timeout_s: int = 60) -> dict:
        """Wait (up to timeout_s, at most 120) until the session has taken your latest message and finished its turn,
        then return its reply. If it is still working, you get done=false: call again, or read it later with
        `session`."""
        import anyio
        deadline = time.monotonic() + max(1, min(int(timeout_s), WAIT_LIMIT_S))
        while True:
            with conn() as c:
                try:
                    s = find(c, to)
                except ValueError as error:
                    return {"ok": False, "error": str(error)}
                m = c.execute("SELECT id, state, delivered_at, error FROM session_messages WHERE to_key=? AND "
                              "from_key LIKE ? ORDER BY id DESC LIMIT 1", (s["key"], messages.REMOTE + "%")).fetchone()
                r = store.get_agent(c, s["key"])
            if m and m["state"] == "failed":
                return {"ok": False, "error": f"message #{m['id']} was not delivered: {m['error']}"}
            done = (m is None or m["state"] == "delivered") and r["status"] not in ("working", "starting") and (
                m is None or (r["last_activity_at"] or 0) > (m["delivered_at"] or 0) + 1)
            if done or time.monotonic() >= deadline:
                return {"ok": True, "done": done, "name": s["name"], "status": r["status"],
                        "message": m and {"id": m["id"], "state": m["state"]},
                        "reply": r["last_message"] if done else None,
                        **({} if done else {"waiting_for": "the session to take the message and finish its turn"})}
            await anyio.sleep(POLL_S)

    # ------------------------------------------------------------ act

    @tool("act")
    def message(to: str, text: str) -> dict:
        """Write to a session (by tab name or key from `sessions`). It arrives as that session's next prompt once it
        is idle, marked as from the user's chat bot. Then wait_for_reply, or read its reply later with `session`."""
        client = _client.get()
        with conn() as c:
            return messages.send(c, cfg, sender_key(client), to, text, sender_name=client)

    @tool("act")
    def answer_questions(id: int, answers: list[dict]) -> dict:
        """Answer an open question list (id and questions from waiting_on_me or session), as the user would by
        clicking. One answer per question, in order: {"picked": [option index, ...], "text": "optional note"},
        {"choice": "you"} (the agent decides), {"choice": "skip"}, or {"choice": "more", "text": "what is unclear"}.
        Only send what the user told you to answer."""
        with conn() as c:
            return questions.send(c, int(id), answers)

    @tool("act")
    def stage_draft(id: int, text: str | None = None, shorter: bool = False) -> dict:
        """Stage a message draft (id from waiting_on_me or session): the session stages it in Slack, as with the
        panel's Stage button. text: the edited text (default: the draft as it is). shorter=true asks the agent for a
        shorter version instead. Only when the user said so."""
        with conn() as c:
            d = drafts.load(c, int(id))
            if d is None:
                return {"ok": False, "error": f"no draft #{id}"}
            return drafts.stage(c, int(id), text if text is not None else d["text"], shorten=shorter)

    @tool("act")
    def new_tab(prompt: str, agent: str | None = None, folder: str | None = None, name: str | None = None,
                model: str | None = None) -> dict:
        """Open a new agent tab in the tower with `prompt` as its first prompt. agent: claude or opencode (default:
        the tower's default); folder: where it works (default ~/work, else home); name: the tab's name; model:
        optional (e.g. sonnet). It opens where the user looks (an OpenCode tab in the web app while that is the start
        page, else a tab in the terminal tower) and returns its link (a path on the tower's own address) to hand to the
        user; its session shows in `sessions` once it has started."""
        return _new_tab(cfg, prompt, agent, folder, name, model)

    @tool("act")
    def notify(message: str, title: str | None = None) -> dict:
        """Push a notification to the user's phone and browsers (the tower's notification devices)."""
        from . import push
        with conn() as c:
            return push.notify(c, home, message, title=title or "Chat bot", kind="manual")

    from urllib.parse import parse_qs

    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

    from . import mcp_oauth
    page_headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}

    @server.custom_route(PATH + "/approve", methods=["GET"])
    async def approve_page(request):
        # Over the tailnet, Tailscale says who is here: they answer on this page. Anyone else gets the code to approve
        # in Tower control.
        rid = request.query_params.get("id", "")
        who = mcp_oauth.tailnet_visitor(request.headers)
        ask = who and rid and mcp_oauth.request(home, rid)
        if ask:   # same-origin referrers, so the form's POST carries a real Origin (no-referrer makes it "null")
            return HTMLResponse(mcp_oauth.allow_page(rid, ask["client"], who, settings(home)["mode"]),
                                headers=page_headers | {"Referrer-Policy": "same-origin"})
        return HTMLResponse(mcp_oauth.PAGE, headers=page_headers)

    @server.custom_route(PATH + "/approve/decide", methods=["POST"])
    async def approve_decide(request):
        who = mcp_oauth.tailnet_visitor(request.headers)
        # Only this tower's own page may post here: the Origin is ours, or (an older page, a privacy setting) "null"
        # while the browser itself says the request came from the same origin.
        origin = (request.headers.get("origin") or "").rstrip("/")
        site = request.headers.get("sec-fetch-site")
        same = (not origin or origin == issuer(cfg) or (origin == "null" and site == "same-origin")) \
            and site in (None, "same-origin")
        if not who or not same:
            return HTMLResponse("<h1>Not allowed here</h1><p>Approve this sign-in in Tower control → MCP.</p>",
                                status_code=403, headers=page_headers)
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode(errors="replace")).items()}
        rid = form.get("id", "")
        done = mcp_oauth.decide(home, rid, form.get("allow") == "1", by=who["login"])
        back = mcp_oauth.answer_for(home, rid).get("redirect") if done.get("ok") else None
        if not back:
            return HTMLResponse(f"<h1>{done.get('error') or 'This sign-in is no longer open.'}</h1>",
                                status_code=400, headers=page_headers)
        log.info("connection %s by %s on the page", "allowed" if form.get("allow") == "1" else "denied", who["login"])
        return RedirectResponse(back, status_code=303, headers=page_headers)

    @server.custom_route(PATH + "/approve/status", methods=["GET"])
    async def approve_status(request):
        rid = request.query_params.get("id", "")
        return JSONResponse(mcp_oauth.answer_for(home, rid) if rid else {"state": "gone"},
                            headers={"Cache-Control": "no-store"})

    return server


def issuer(cfg) -> str:
    return settings(Path(cfg.home)).get("public_url") or "http://localhost"


def _auth(cfg) -> dict:
    """The library's OAuth (mcp_oauth.py) for Claude's connectors; the laptop token is accepted by the same check."""
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions

    from . import mcp_oauth
    home = Path(cfg.home)
    base = issuer(cfg)

    def asked(code: str, client: str) -> None:
        from . import db, push
        with closing(db.connect(cfg.db)) as c:
            push.notify(c, home, f"{client} wants to use your tower, code {code}: approve in Tower control → MCP",
                        title="Approve a connection", kind="manual", force=True)

    provider = mcp_oauth.Provider(home, base, lambda: settings(home)["token"], on_request=asked,
                                  on_client=lambda name: _client.set(name))
    return {"auth_server_provider": provider, "auth": AuthSettings(
        issuer_url=base, resource_server_url=base + PATH, validate_token_resource=False,
        client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=mcp_oauth.SCOPES,
                                                              default_scopes=mcp_oauth.SCOPES),
        revocation_options=RevocationOptions(enabled=True))}


def _patrols(cfg) -> list[dict]:
    from . import cron
    try:
        data = cron.listing(Path(cfg.home), db_path=cfg.db)
    except Exception:   # noqa: BLE001  a broken jobs file must not break the other tools
        log.exception("cron listing failed")
        return []
    out = []
    for j in data.get("jobs") or []:
        report = j.get("report") or {}
        out.append({k: v for k, v in {
            "name": j.get("name"), "when": j.get("when"), "paused": j.get("paused"), "next": j.get("next_run"),
            "report": report and {"status": report.get("status"), "message": report.get("message"), "at": report.get("at")},
            "focusons": [{"id": f.get("id"), "what": f.get("what"), "by": f.get("by"), "url": f.get("url")}
                         for f in j.get("focusons") or []]}.items() if v not in (None, [], {})})
    return out


TAB_NAME = re.compile(r"[^\w .,:+#@()'-]+")
WEB_LINK_WAIT_S = 8     # how long new_tab waits for a terminal OpenCode tab's page (@web) before it answers without it
HIDDEN_SESSIONS = ("_patrols", "_signins")   # tmux sessions the tower's page never lists (cron.PATROL_SESSION, sign-ins)
MARK = "@remote_mcp"    # window option on a tab new_tab opened: the client that asked for it


def tower_info(cfg) -> dict:
    """Which tower answers: its hostname, its public address (if any) and what its address opens (start page)."""
    from . import web
    return {"hostname": socket.gethostname(), "public_url": settings(Path(cfg.home)).get("public_url") or None,
            "start_page": web.start_page()}


def _web_app_up() -> bool:
    """The web app is the start page and runs (it rewrites web-tabs.json while it does)."""
    from . import web, web_tabs
    return web.start_page() == "web" and bool((web_tabs._read().get("server") or {}).get("url"))


def _terminal_link(session: str, window: str) -> str:
    """The terminal tower's address for one tab (as a push's click-through), relative to the tower's address."""
    from urllib.parse import quote

    from . import web
    return ("/?terminal&arg=" if web.start_page() == "web" else "/?arg=") + quote(session) + "#window=" + quote(window, safe="@")


def where(pane: str) -> dict:
    """Where the owner sees the tab of `pane`: {"visible", "view" (web app | terminal tower), "link"} or
    {"visible": False, "reason"}. Links are relative to the tower's own address (the public one serves only /mcp)."""
    from . import web, web_tabs
    if web_tabs.is_web(pane):
        page = web_tabs.page_for(pane[len(web_tabs.PREFIX):])
        return {"visible": True, "view": "web app", "link": page} if page else \
            {"visible": False, "reason": "its web app tab is gone (the web app is not running)"}
    try:
        line = _tmux("display-message", "-p", "-t", pane, "#{session_name}\t#{window_id}\t#{@web}").rstrip("\n")
    except (subprocess.SubprocessError, OSError):
        line = ""
    parts = line.split("\t")
    if len(parts) != 3 or not parts[1].startswith("@"):
        return {"visible": False, "reason": "it has no tmux window (no tab to open)"}
    session, window, page = parts[0].split("__", 1)[0], parts[1], parts[2]
    if session in HIDDEN_SESSIONS or session.startswith("_"):
        return {"visible": False, "reason": f"its window is in the tmux session {session}, which the tower's page does "
                                            "not list (a patrol run: the user brings it in from the Patrols page)"}
    out = {"visible": True, "view": "terminal tower", "link": page or _terminal_link(session, window), "window": window}
    if web.start_page() == "web":
        out["note"] = "the start page is the web app, which lists this tab only under Open…; the link opens it"
    return out


def _tab_session(cfg) -> str:
    """The tmux session new tabs go into: $TOWER_SESSION, else the home pane's own (by $TMUX_PANE, so tmux never picks
    the most recently used session, which may be _patrols), else main. A browser view (main__<id>) counts as its base."""
    if os.environ.get("TOWER_SESSION"):
        return os.environ["TOWER_SESSION"]
    pane = os.environ.get("TMUX_PANE")
    try:
        name = _tmux("display-message", "-p", "-t", pane, "#{session_name}").strip() if pane else ""
    except (subprocess.SubprocessError, OSError):
        name = ""
    name = name.split("__", 1)[0]
    return name if name and name not in HIDDEN_SESSIONS and not name.startswith("_") else "main"


def _web_app_new(folder: Path, prompt: str, title: str, model: str | None) -> str:
    """A new tab in the web app, as its own New tab makes one (POST /web/api/new): its session id."""
    import urllib.request

    from . import cron, web
    body = {"folder": str(folder), "prompt": prompt, "title": title}
    if model:
        body["model"] = model if "/" in model else f"{cron.OPENCODE_PROVIDER}/{model}"
    req = urllib.request.Request(f"http://127.0.0.1:{web.PORT}{web.PREFIX}/api/new", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as answer:
        data = json.loads(answer.read() or b"{}")
    if not str(data.get("id") or "").startswith("ses_"):
        raise OSError(data.get("error") or "the web app made no session")
    return data["id"]


def _new_tab(cfg, prompt: str, agent: str | None, folder: str | None, name: str | None, model: str | None,
             wait: float = WEB_LINK_WAIT_S) -> dict:
    """Open the tab where the owner looks: an OpenCode tab in the web app while it is the start page (the web app lists
    only the tabs it opened), else a tmux window in the tower's session, which the tab bar shows on its next poll."""
    from . import cron
    from .opencode2 import default_agent
    prompt = str(prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "the prompt is empty"}
    agent = agent or default_agent()
    if agent not in ("claude", "opencode"):
        return {"ok": False, "error": "agent is claude or opencode"}
    where_to = Path(folder or "~/work").expanduser()
    if not where_to.is_dir():
        if folder:
            return {"ok": False, "error": f"no folder {folder}"}
        where_to = Path.home()
    tab = " ".join(TAB_NAME.sub(" ", name or "chat bot").split())[:30] or "chat bot"
    base = {"ok": True, "tab": tab, "agent": agent, "folder": str(where_to), "tower": tower_info(cfg)}
    fallback = None
    if agent == "opencode" and _web_app_up():
        try:
            key = _web_app_new(where_to, prompt, tab, model)
            from . import web_tabs
            return base | {"session": key, "visible": True, "view": "web app",
                           "link": web_tabs.page_for(key) or f"/web/#tab={key}",
                           "next": "It is a tab in the web app now; its session shows in `sessions` within a few seconds."}
        except (OSError, ValueError) as error:   # urllib's errors are OSErrors
            fallback = f"the web app could not open it ({error}), so it opened in the terminal tower"
    words = cron.prompt_arg(Path(cfg.home), "mcp-remote", prompt)
    if agent == "opencode":
        command = (f"{cron.OPENCODE_WEB}AGENT_TOWER_TITLE={shlex.quote(tab)} agent-tower opencode"
                   f"{cron.opencode_model(model)} --prompt {words}")
    else:
        command = "claude" + (f" --model {shlex.quote(model)}" if model else "") + f" -n {shlex.quote(tab)} {words}"
    try:
        session = _tab_session(cfg)
        out = _tmux("new-window", "-d", "-P", "-F", "#{window_id}\t#{pane_id}", "-t", f"={session}:", "-n", tab,
                    "-c", str(where_to)).strip()
        window, _, pane = out.partition("\t")
        _tmux("set-option", "-w", "-t", window, MARK, _client.get())
        _tmux("send-keys", "-t", pane, "-l", command)
        _tmux("send-keys", "-t", pane, "Enter")
    except (subprocess.SubprocessError, OSError) as error:
        return {"ok": False, "error": f"the tab could not open: {error}"}
    page = _wait_for_page(window, wait) if agent == "opencode" else ""
    seen = where(pane)
    out = base | {"window": window, "pane": pane, "session_tmux": session, **seen}
    if page:
        out["link"] = page
    if agent == "claude" and _web_app_up():
        out["note"] = "the web app shows OpenCode tabs only: this Claude tab is in the terminal tower (the link)"
    if fallback:
        out["note"] = fallback
    out["next"] = "Its session shows in `sessions` under this name within a few seconds."
    return out


def _wait_for_page(window: str, wait: float, poll: float = 0.5) -> str:
    """A terminal OpenCode tab's page (its window's @web, set once its server is up), or "" after `wait` seconds."""
    deadline = time.monotonic() + wait
    while True:
        try:
            page = _tmux("show-options", "-wqv", "-t", window, "@web").strip()
        except (subprocess.SubprocessError, OSError):
            page = ""
        if page or time.monotonic() >= deadline:
            return page
        time.sleep(poll)


def _tmux(*args: str) -> str:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=True, timeout=10).stdout


# ---------------------------------------------------------------- HTTP


class Gate:
    """ASGI in front of the MCP app: the mode and the client's name. The token (or an OAuth one) is checked by the
    library, through mcp_oauth.Provider.load_access_token."""

    def __init__(self, app, home: Path):
        self.app, self.home = app, Path(home)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        if settings(self.home)["mode"] == "off":
            return await _refuse(send, 503, "The Tower's MCP is off (Tower control → MCP).")
        _client.set(client_name(headers, (scope.get("query_string") or b"").decode("latin-1")))
        return await self.app(scope, receive, send)


async def _refuse(send, status: int, text: str) -> None:
    body = json.dumps({"error": text}).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def app(cfg):
    from mcp.server.transport_security import TransportSecuritySettings
    server = build(cfg)
    # Caddy (and Tailscale or the container's port) sit in front and the token is checked here: no Host check.
    inner = server.streamable_http_app(streamable_http_path=PATH, stateless_http=True, json_response=True,
                                       transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    return Gate(inner, Path(cfg.home))


def listening(path: Path | None = None) -> bool:
    path = path or socket_path()
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(1)
        try:
            s.connect(str(path))
            return True
        except OSError:
            return False


def serve(cfg, path: Path | None = None) -> None:
    """Serve on the socket until the process ends (raises when it can't)."""
    import uvicorn
    path = path or socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not listening(path):
        path.unlink()
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    os.chmod(path, 0o600)
    server = uvicorn.Server(uvicorn.Config(app(cfg), log_level="warning", lifespan="on", access_log=False))
    served = issuer(cfg)

    def watch():   # a new public address: stop, and loop() starts again with it
        while not server.should_exit:
            time.sleep(5)
            if issuer(cfg) != served:
                log.info("public address changed: restarting the remote MCP")
                server.should_exit = True
    threading.Thread(target=watch, name="mcp-remote-watch", daemon=True).start()
    log.info("remote MCP on %s (issuer %s)", path, served)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
        if path.exists():
            path.unlink()


def _hold_lock(home: Path):
    f = open(Path(home) / LOCK_FILE, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def loop(cfg, stop: threading.Event | None = None) -> None:
    """Hold the tower's lock when it is free and serve; again after a failure. Never raises."""
    stop = stop or threading.Event()
    lock = None
    while not stop.is_set():
        try:
            lock = lock or _hold_lock(Path(cfg.home))
            if lock is not None:
                settings(Path(cfg.home))   # the token exists before the first client asks
                serve(cfg)
        except Exception:   # noqa: BLE001
            log.exception("remote MCP stopped")
        stop.wait(1 if lock is not None else 30)


def start_background(cfg) -> threading.Thread | None:
    """The home pane serves the remote MCP in a thread (one per tower: the first home pane holds the lock)."""
    if os.environ.get("AGENT_TOWER_MCP_REMOTE") == "off":
        return None
    thread = threading.Thread(target=loop, args=(cfg,), name="mcp-remote", daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------- agent-tower mcp-remote


CLAUDE_ADD = "https://claude.ai/customize/connectors"
CONNECTOR_NAME = "Agent Tower"


def add_to_claude(connector_url: str, name: str = CONNECTOR_NAME) -> str:
    """claude.ai's own link that opens "Add custom connector" with the name and URL filled in (anthropics/claude-ai-mcp
    #74); Claude asks the user to check the URL before adding. It works in a phone's browser too."""
    from urllib.parse import urlencode
    return f"{CLAUDE_ADD}?" + urlencode({"modal": "add-custom-connector", "connectorName": name,
                                         "connectorUrl": connector_url})


def _qr_svg(url: str) -> str | None:
    try:
        from .qr_panel import svg
        return svg(url)
    except Exception:   # noqa: BLE001  a QR that can't be drawn leaves the link
        log.exception("QR for the connector link failed")
        return None


def status(cfg) -> dict:
    """For Tower control → MCP."""
    home = Path(cfg.home)
    st = settings(home)
    if not TOOLS:
        build(cfg)
    from . import mcp_oauth
    public = st.get("public_url") or ""
    add = add_to_claude(f"{public}{PATH}") if public else None
    from . import ts_node
    node = ts_node.progress()
    if node and node.get("login_url"):
        node["login_qr"] = _qr_svg(node["login_url"])
    return {"mode": st["mode"], "token": st["token"], "token_at": st.get("token_at"), "path": PATH, "node": node,
            "public_url": public, "connector_url": f"{public}{PATH}" if public else None,
            "add_link": add, "add_qr": _qr_svg(add) if add else None,
            "tailnet_logins": sorted(mcp_oauth.allowed_logins()),
            "pending": mcp_oauth.pending(home), "grants": mcp_oauth.grants(home),
            "running": listening(), "socket": str(socket_path()),
            "tools": [{"name": n, "kind": k} for n, k in TOOLS.items()], "calls": calls(home)}


BRIDGE = Path(__file__).parent / "assets" / "mcp_bridge.js"
ICON = Path(__file__).parent / "assets" / "bird_idle.png"
BUNDLE_VERSION = "1.0.0"


def manifest(url: str, token: str) -> dict:
    """An MCP Bundle's manifest: Claude Desktop runs the bridge with its own Node, so the computer needs nothing."""
    return {
        "manifest_version": "0.3",
        "name": "agent-tower",
        "display_name": "Agent Tower",
        "version": BUNDLE_VERSION,
        "description": "Your Agent Tower: see the sessions in its tabs and what waits on you, write to a tab, answer its "
                       "questions, stage its drafts.",
        "author": {"name": "Agent Tower"},
        "icon": "icon.png",
        "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
            "command": "node", "args": ["${__dirname}/server/index.js"],
            "env": {"TOWER_URL": url, "TOWER_TOKEN": token, "TOWER_CLIENT": "Claude Desktop"}}},
        "tools": [{"name": n, "description": TOOL_DOCS.get(n, n)} for n in TOOLS],
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"node": ">=18.0.0"}},
    }


def bundle(cfg, url: str) -> bytes:
    """The .mcpb file for Tower control's "Add to Claude Desktop": a zip of the manifest, the bridge and an icon."""
    import io
    import zipfile
    if not TOOLS:
        build(cfg)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest(url, settings(Path(cfg.home))["token"]), indent=2))
        z.write(BRIDGE, "server/index.js")
        if ICON.exists():
            z.write(ICON, "icon.png")
    return data.getvalue()


def cli(cfg, args) -> int:
    home = Path(cfg.home)
    if args.action == "bundle":
        if not re.fullmatch(r"https?://[^\s/?#]+/mcp", args.url or ""):
            print("usage: agent-tower mcp-remote bundle --url https://<tower>/mcp > agent-tower.mcpb")
            return 2
        import sys
        sys.stdout.buffer.write(bundle(cfg, args.url))
        return 0
    if args.action == "serve":
        lock = _hold_lock(home)
        if lock is None:
            print("another process serves the remote MCP already (the home pane)")
            return 1
        settings(home)
        while True:
            serve(cfg)   # returns when the public address changed
    if args.action == "node":
        from . import ts_node
        if args.value == "setup":
            return ts_node.setup(home, args.hostname or "tower-mcp")
        out = (ts_node.off() if args.value == "off" else ts_node.start_setup(args.hostname or "tower-mcp")
               if args.value == "start" else ts_node.status())
    elif args.action == "mode":
        out = set_mode(home, args.value or "")
    elif args.action == "rotate":
        out = rotate(home)
    elif args.action == "public":
        out = set_public(home, args.value or "")
    elif args.action in ("approve", "deny"):
        from . import mcp_oauth
        out = mcp_oauth.decide(home, args.value or "", args.action == "approve")
    elif args.action == "revoke":
        from . import mcp_oauth
        out = mcp_oauth.revoke(home, args.value or "")
    elif args.action == "calls":
        out = {"ok": True, "calls": calls(home)}
    else:
        out = status(cfg)
    print(json.dumps(out, indent=None if args.json else 1))
    return 0 if out.get("ok", True) else 1
