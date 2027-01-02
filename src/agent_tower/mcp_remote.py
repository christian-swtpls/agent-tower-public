"""The Tower's remote MCP: the user's own chat bot (Claude Desktop, LM Studio, Cursor, Open WebUI, any MCP client) sees
and steers the tower's sessions over Streamable HTTP at <tower>/mcp.

`agent-tower mcp` (mcp_server.py) is for the agents in the tabs: stdio, one per session, and its tools describe the
calling session. This one is for someone outside: it is no session, so its tools are the user's view of the tower
(the sessions, a session's recent timeline (history.py), what waits on the user, patrols, the GitHub board) and a
few of the user's actions (write to a tab, answer its questions, press a patrol's choices, stage its drafts, open a
tab, set up and change patrols, move a board card to a column the tower allows, push a notification, watch a tab: one
push when it replies, asks or is blocked, push.set_watch, set standing rules, stop a working session's turn). It
never kills, closes or approves anything: `interrupt` stops a turn as Esc would (OpenCode: its API), the agent and its
tab stay, and it refuses while a deploy, migration or release runs ([mcp_remote].no_interrupt) or a permission prompt
shows. What it writes into a tab (a new tab's first prompt too), or on an issue, says it came from the chat bot, not
the user (messages.REMOTE, board.move); so do the answers and patrol choices it sends (questions.sender_note,
cron.decision_message: no go of the user's for anything risky) and every run of a patrol it wrote
(cron.remote_marker), which runs at most every 5 minutes and is pushed to the user with a Pause button when it is
added, changed or resumed (it resumes only what a chat bot paused). An answer or choice about prod, money or a
decision the agent marked `confirm` waits for the user's own passkey yes on their phone before it counts
(owner_confirm.py); without that yes nothing is delivered, and a patrol choice whose action changed meanwhile is not
pressed.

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
import errno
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
WAIT_LIMIT_S = 300   # a wait's cap unless mcp-remote.json says `wait_limit_s`; just under the connectors' own limit
WAIT_LIMIT_RANGE = (30, 900)
WAIT_RECENT_S = 3600   # wait_for_any with no list: the sessions this client wrote to this long ago at most
POLL_S = 2
SCREEN_LINES = 60
TEXT_CLIP = 4000
PATROL_MIN_GAP_S = 300   # a patrol a chat bot writes runs at most every 5 min: every run costs tokens like a session
RUNS_SHOWN = 20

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


def wait_limit(home: Path) -> int:
    """How long one wait may run: `wait_limit_s` in mcp-remote.json (clamped to WAIT_LIMIT_RANGE), else WAIT_LIMIT_S.
    It has to stay under how long Claude's connectors let one tool call run (docs/remote-mcp.md)."""
    try:
        n = int(settings(home).get("wait_limit_s") or WAIT_LIMIT_S)
    except (TypeError, ValueError):
        n = WAIT_LIMIT_S
    return max(WAIT_LIMIT_RANGE[0], min(n, WAIT_LIMIT_RANGE[1]))


def doing(row) -> dict:
    """What a session does now, for a wait that ran out: its status, task and the start of its current tool call."""
    out = {"status": row["status"], "task": row["current_task"]}
    if row["status"] in ("working", "starting") and row["last_tool"]:
        out["tool"] = _clip(f"{row['last_tool']}: {row['last_tool_detail'] or ''}".rstrip(": "), 120)
        if row["last_tool_at"]:
            out["tool_for_s"] = max(0, int(time.time() - row["last_tool_at"]))
    return {k: v for k, v in out.items() if v not in (None, "")}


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

    from . import db, drafts, messages, owner_confirm, push, questions, store, view

    home = Path(cfg.home)
    server = MCPServer("agent-tower", **_auth(cfg), instructions=(
        "The user's Agent Tower: the coding agents (Claude Code, Codex, OpenCode) running in its tabs. You act for the "
        "user from outside the tower. Start with `sessions` or `waiting_on_me`. To find out what happened since you "
        "last looked, call `changes` with the cursor it gave you last time instead of polling `sessions`. To get "
        "something done, write to a session with `message` (it arrives once that session is idle), then "
        "`wait_for_reply` (one session) or `wait_for_any` (the first of several to end a turn, ask or get stuck), or "
        "read it later with `session`; for longer waits, `notify_on` pushes the user's phone instead. What you write "
        "arrives marked as from the user's chat bot, not as the user: an agent will not take it as the user's yes to "
        "something risky. Never answer a question for the user that the user didn't decide."))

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
        reply (what it said when its turn ended), open questions and drafts for the user, the active watches (pushes
        set with message notify_on or watch). screen=true adds the last lines of its tab's terminal (what the user
        would see there; an OpenCode tab shows its web page instead). Also where the user sees its tab (visible,
        view, link) and which tower answered (`tower`)."""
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
            w = push.watches(c, s["key"])
        s = s | (where(pane[0]) if pane else {"visible": False, "reason": "it is in no tab"}) | {"tower": tower_info(cfg)}
        out = s | {k: v for k, v in {
            "objective": o and o["current"], "success_criteria": o and o["success_criteria"],
            "task": r["current_task"], "next_action": r["next_action"], "progress": r["progress_summary"],
            "waiting_for": r["waiting_for"] or r["observed_wait"], "last_prompt": _clip(r["last_prompt"] or "", 1500),
            "last_reply": r["last_message"],
            "open_questions": q and {"id": q["id"], "questions": q["questions"]},
            "open_drafts": d and [drafts.public(x) for x in d], "watches": w}.items() if v} | {"ok": True}
        if at:
                try:
                    text = subprocess.run(["tmux", "capture-pane", "-p", "-J", "-t", at[0], "-S", f"-{SCREEN_LINES}"],
                                          capture_output=True, text=True, timeout=10).stdout
                    out["screen"] = "\n".join(text.rstrip("\n").splitlines()[-SCREEN_LINES:])
                except (subprocess.SubprocessError, OSError):
                    pass
        return out

    @tool("read")
    def session_history(to: str, since_minutes: int = 60) -> dict:
        """A session's timeline over the last since_minutes (default 60, at most 1440), oldest first, one HH:MM line
        each: prompts and who sent them, turns with their length, tool calls and first line of the reply, permission
        prompts and questions and when they were answered, what it said it waits for, blockers, idle gaps over 5 min.
        The summary says how long it worked, waited on the user and sat idle, and what came before its longest idle
        gap. Use it for "why did X stall?"."""
        from . import history
        from .cron import CLOCKS
        with conn() as c:
            try:
                s = find(c, to)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            patrol = next((s["name"][len(m):].strip() for m in CLOCKS if s["name"].startswith(m)), None)
            out = history.build(c, s["key"], max(1, min(int(since_minutes), 1440)), patrol=patrol)
        return {"ok": True, "name": s["name"], "key": s["key"], "agent": s.get("agent")} | out

    @tool("read")
    def waiting_on_me() -> dict:
        """Everything that waits on the user now: sessions that need them (a permission prompt, a question, blocked,
        or done and waiting), their open question lists (answer with answer_questions) and message drafts (stage with
        stage_draft), what the patrols raised, and the active watches (pushes the user gets when a session replies,
        asks or is blocked)."""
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
                                             "questions": q["questions"], "needs_confirmation": any(
                                                 owner_confirm.question_reasons(x, cfg) for x in q["questions"])})
            out["drafts"] = [{"session": names.get(key, key), **drafts.public(d)}
                             for key in drafts.by_session(c) if key in names for d in drafts.open_drafts(c, key)]
            out["watches"] = [w | {"session": names[w["session"]], "key": w["session"]}
                              for w in push.watches(c) if w["session"] in names]
        out["patrols"] = [{"patrol": j["name"], "focusons": j["focusons"]} for j in _patrols(cfg) if j.get("focusons")]
        return out

    @tool("read")
    def patrols() -> dict:
        """The patrols (scheduled agent runs) of the tower: name, schedule, paused, the latest run's report and the
        focusons (what each raised for the user)."""
        return {"ok": True, "patrols": _patrols(cfg)}

    @tool("read")
    def changes(since: str | None = None) -> dict:
        """What changed in the tower since `since` (the cursor the last call gave you; none: the last 15 minutes),
        newest first: turns that ended (with the start of the reply), questions opened or answered, drafts opened,
        permission prompts, sessions blocked or unblocked, started or ended, your messages delivered or failed, and new
        or changed patrol focusons. Keep the returned `cursor` and pass it next time. At most 50 entries; more=true
        when older ones were cut."""
        with conn() as c:
            names = {s["key"]: s["name"] for s in there(c)}
            return _changes(c, cfg, since, _client.get(), names=names)

    @tool("read")
    def panel(id: int, kind: str | None = None) -> dict:
        """One question list or message draft by its number (#12 in "[answers #12]" or "[stage draft #12]"), also
        of a session whose tab is closed: its session, state (open, answered, delivered, failed, closed; a draft's
        shown, staging, staged, …), the questions or the text, and whether an answer needs the user's own yes on
        their phone (needs_confirmation, with why) and how that stands. kind: "questions" or "draft" (default: the
        question list, else the draft)."""
        if kind not in (None, "questions", "draft"):
            return {"ok": False, "error": 'kind is "questions" or "draft"'}
        with conn() as c:
            s = questions.load(c, int(id)) if kind != "draft" else None
            d = drafts.load(c, int(id)) if kind == "draft" or (kind is None and s is None) else None
            if s is None and d is None:
                return {"ok": False, "error": f"no {'draft' if kind == 'draft' else 'question list'} #{id}"}
            item = s or d
            names = {x["key"]: x["name"] for x in there(c)}
            out = {"ok": True, "kind": "questions" if s else "draft", "id": int(id), "key": item["session_key"],
                   "session": names.get(item["session_key"]), "in_tab": item["session_key"] in names}
            if d is not None:
                return out | drafts.public(d) | {"needs_confirmation": False}
            why = [f"question {n}: {r}" for n, q in enumerate(s["questions"], 1)
                   for r in owner_confirm.question_reasons(q, cfg)]
            out |= {"state": s["state"], "created_at": s["created_at"], "questions": s["questions"],
                    "needs_confirmation": bool(why)}
            if why:
                out["why"] = why
            if s["answers"]:
                out["answered"] = [questions.answer_text(q, a) for q, a in zip(s["questions"], s["answers"])]
            if s["error"]:
                out["error"] = s["error"]
            if kind is None and drafts.load(c, int(id)) is not None:
                out["also"] = f"draft #{id} exists too: panel(id={id}, kind=\"draft\")"
        pending = owner_confirm.state(f"questions:{int(id)}")
        if pending:
            out["confirmation"] = pending
        return out

    @tool("read")
    def rules(scope: str | None = None) -> dict:
        """The user's standing rules for the agents (set with rule_set): id, scope (all, or a tab or session name),
        text, state (confirmed by the user, or unconfirmed), who set it, when it ends. scope: only the rules for that
        name (and those for all)."""
        from . import rules as standing
        with conn() as c:
            found = standing.active(c)
        if scope:
            wanted = {" ".join(scope.split()).casefold()}
            found = [r for r in found if standing.matches(r, wanted)]
        out = []
        for r in found:
            item = standing.public(r)
            pending = owner_confirm.state(f"rule:{r['id']}")
            if pending and not r["confirmed_by"]:
                item["confirmation"] = pending
            out.append(item)
        return {"ok": True, "rules": out, "hard_limits": standing.HARD_LIMITS}

    @tool("act")
    def rule_set(text: str, scope: str = "all", hours: float | None = None) -> dict:
        """Set a standing rule for the agents, e.g. "my go for staging holds; only ask me for prod, real money or real
        product decisions". scope: all (default), or the name of a tab open now (e.g. overseer): it reaches the
        sessions that name means now, and no session that takes the name later; hours: it ends by itself after this
        long (default: until rule_end). Those sessions see it on their next prompt (scope all: new ones too, at their
        start). It stays UNCONFIRMED (agents take it as your message, not the user's word) until the user
        confirms it with a passkey on their phone (asked right away when a phone is set up). No rule can grant a
        prod go, a money go or a permission approval. Only set what the user told you to."""
        from . import rules as standing
        with conn() as c:
            out = standing.add(c, text, scope, hours, by=f"chat bot {_client.get()}", sessions=there(c))
        if not out["ok"]:
            return out
        rule = out["rule"]
        words = f"Standing rule #{rule['id']} for {'all sessions' if rule['scope'] == 'all' else rule['scope']}" + (
            f" ({hours:g} h)" if hours else "") + f": {rule['text']}"

        def confirmed():
            with conn() as c2:
                return standing.confirm(c2, rule["id"], "passkey")
        asked = owner_confirm.ask(cfg, f"rule:{rule['id']}", words, confirmed)
        if asked.get("ok"):
            return asked | {"rule": rule, "text": "Set, unconfirmed: agents see it marked so. " + asked["text"]}
        return {"ok": True, "rule": rule, "text": "Set, unconfirmed: agents see it marked so until the user confirms "
                "it with a passkey, and no phone is set up for that yet: the user runs `agent-tower confirm add` once, "
                "then `agent-tower rules confirm " + str(rule["id"]) + "`."}

    @tool("act")
    def rule_end(id: int) -> dict:
        """End a standing rule (id from `rules`): it leaves every session's list on their next prompt."""
        from . import rules as standing
        with conn() as c:
            return standing.end(c, int(id), f"chat bot {_client.get()}")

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
    def board(column: str | None = None, repo: str | None = None, limit: int = 50) -> dict:
        """The cards on the tower's GitHub board ([issues].project in its config), in board order: ref (app#812),
        kind, title, state, column, assignees, labels, last update. column: only that column (e.g. "Ready for
        staging"); repo: only that repo (an alias such as app, or owner/repo); limit: at most 100."""
        from . import board as board_mod
        return board_mod.board(column, repo, limit)

    @tool("read")
    def issue(ref: str) -> dict:
        """One issue or PR: title, state, board column, labels, assignees, its last 3 comments (clipped) and the PRs
        that close it or the issues it closes. ref always names its repo: app#812, owner/repo#812 or the GitHub
        link; a bare #812 is no ref."""
        from . import board as board_mod
        return board_mod.issue(ref)

    @tool("read")
    async def wait_for_reply(to: str, timeout_s: int = 60) -> dict:
        """Wait (up to timeout_s, default 60; the tower caps it, at 5 minutes unless its owner set another) until the
        session has taken your latest message and finished its turn, then return its reply. If it is still working,
        you get done=false with what it is doing now: call again, or read it later with `session`."""
        import anyio
        deadline = time.monotonic() + max(1, min(int(timeout_s), wait_limit(home)))

        def look() -> dict | None:   # one poll, in a worker thread: the DB and tmux never block the event loop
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
                        **({} if done else {"waiting_for": "the session to take the message and finish its turn",
                                            "now": doing(r)})}
            return None
        while True:
            out = await anyio.to_thread.run_sync(look)
            if out is not None:
                return out
            await anyio.sleep(POLL_S)

    @tool("read")
    async def wait_for_any(to: list[str] | None = None, timeout_s: int = 60) -> dict:
        """Wait until any of the sessions in `to` (tab names or keys; none: every session you wrote to in the last
        hour) ends a turn, opens a question, gets blocked or asks for a permission, or one of your messages to them
        fails. Up to timeout_s (default 60; the tower caps it, at 5 minutes unless its owner set another). Returns
        what happened (as `changes` does) and a `cursor`: go on with changes(since=cursor). If nothing happened, you
        get done=false with what each session is doing now."""
        import anyio
        deadline = time.monotonic() + max(1, min(int(timeout_s), wait_limit(home)))
        client = _client.get()

        def begin() -> dict:   # in a worker thread, as every poll below
            with conn() as c:
                names = {s["key"]: s["name"] for s in there(c)}
                if to:
                    try:
                        keys = {find(c, t)["key"] for t in to}
                    except ValueError as error:
                        return {"ok": False, "error": str(error)}
                else:
                    keys = {r[0] for r in c.execute("SELECT DISTINCT to_key FROM session_messages WHERE from_key=? "
                                                    "AND created_at > ?", (sender_key(client), time.time() - WAIT_RECENT_S))}
                    if not keys:
                        return {"ok": False, "error": "you wrote to no session in the last hour: name the sessions in `to`"}
                cursor = _changes(c, cfg, None, client, keys=keys, kinds=TURN_KINDS, names=names)["cursor"]   # from now
            return {"ok": True, "names": names, "keys": keys, "cursor": cursor}
        first = await anyio.to_thread.run_sync(begin)
        if not first["ok"]:
            return first
        names, keys, cursor = first["names"], first["keys"], first["cursor"]

        def look() -> tuple[dict, dict] | None:
            with conn() as c:
                out = _changes(c, cfg, cursor, client, keys=keys, kinds=TURN_KINDS, names=names)
                if out["changes"] or time.monotonic() >= deadline:
                    return out, {k: store.get_agent(c, k) for k in keys}
            return None
        while True:
            got = await anyio.to_thread.run_sync(look)
            if got is not None:
                out, rows = got
                break
            await anyio.sleep(POLL_S)
        sessions = [{"name": names.get(k) or (r and r["title"]) or k[:8], "key": k, **(doing(r) if r else {})}
                    for k, r in rows.items()]
        done = bool(out["changes"])
        return {"ok": True, "done": done, "cursor": out["cursor"], "changes": out["changes"],
                **({"more": True} if out.get("more") else {}),
                **({} if done else {"now": sorted(sessions, key=lambda x: x["name"])})}

    # ------------------------------------------------------------ act

    @tool("act")
    def message(to: str, text: str, notify_on: list[str] | None = None) -> dict:
        """Write to a session (by tab name or key from `sessions`). It arrives as that session's next prompt once it
        is idle, marked as from the user's chat bot. Then wait_for_reply, or read its reply later with `session`.
        notify_on: push the user's phone once when that session "reply" (ends the turn that took this message),
        "question" (asks them something or hits a permission prompt) or "blocked"; e.g. ["reply", "question"]. The
        push is titled with your name, so the user knows to come back to you. It lasts 24 h."""
        client = _client.get()
        bad = [w for w in notify_on or [] if w not in push.WATCH_ON]
        if bad:
            return {"ok": False, "error": f"notify_on is some of {', '.join(push.WATCH_ON)}"}
        with conn() as c:
            out = messages.send(c, cfg, sender_key(client), to, text, sender_name=client)
            if out.get("ok") and notify_on:
                out["watch"] = push.set_watch(c, out["key"], notify_on, client, message_id=out["id"])
        return out

    @tool("act")
    def watch(to: str, on: list[str], hours: float = 24) -> dict:
        """Push the user's phone once when a session next "reply" (ends a turn), "question" (asks them something or
        hits a permission prompt) or "blocked", without writing to it; e.g. watch("overseer", ["reply"]) for "tell
        me when the overseer stops". Titled with your name; lasts `hours` (default 24, at most 72). on=[] removes
        your watches on that session."""
        bad = [w for w in on if w not in push.WATCH_ON]
        if bad:
            return {"ok": False, "error": f"on is some of {', '.join(push.WATCH_ON)}"}
        with conn() as c:
            try:
                s = find(c, to)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            return {"ok": True, "name": s["name"], "key": s["key"],
                    "watch": push.set_watch(c, s["key"], on, _client.get(), hours=hours),
                    "devices": push.count_subscriptions(c)}

    @tool("act")
    def answer_questions(id: int, answers: list[dict]) -> dict:
        """Answer an open question list (id and questions from waiting_on_me, session or panel), as the user would by
        clicking. One answer per question, in order: {"picked": [option index, ...], "text": "optional note"},
        {"choice": "you"} (the agent decides), {"choice": "skip"}, or {"choice": "more", "text": "what is unclear"}.
        Only send what the user told you to answer. A list that needs the user's own yes (panel says
        needs_confirmation: prod, money, a product decision) is not sent yet: you get pending_confirmation, the user
        confirms the exact answers on their phone, and only then the agent gets them. Tell the user to confirm."""
        client = _client.get()
        with conn() as c:
            s = questions.load(c, int(id))
            fit = questions.check(s, answers)
            if not fit["ok"]:
                return fit
            why = _confirm_reasons(s, fit["answers"])
            if not why:
                return questions.send(c, int(id), answers, by=f"{questions.BY_CHAT_BOT} {client}")
            name = _session_name(c, s["session_key"])
        # each answer quoted, and no "·" or quote of the chat bot's own, so a note can't pass for more answers
        text = f"Answer {name}'s questions #{id}: " + " · ".join(
            f"{n}. {q['title']}: " + '"' + " ".join(questions.answer_text(q, a).replace("·", "-")
                                                     .replace('"', "'").split()) + '"'
            for n, (q, a) in enumerate(zip(s["questions"], fit["answers"]), 1))

        def deliver():
            with conn() as c2:
                return questions.send(c2, int(id), answers, by=f"{questions.BY_PASSKEY}, via {questions.BY_CHAT_BOT} {client}")
        return owner_confirm.ask(cfg, f"questions:{int(id)}", text, deliver) | {"why": why}

    def _confirm_reasons(s: dict, answers: list[dict]) -> list[str]:
        out = []
        for n, (q, a) in enumerate(zip(s["questions"], answers), 1):
            out += [f"question {n}: {r}" for r in owner_confirm.question_reasons(q, cfg)]
            out += [f"answer {n}: mentions {w!r}" for w in owner_confirm.hits([a.get("text")], cfg)]
        return out

    def _session_name(c, key: str) -> str:
        return next((s["name"] for s in there(c) if s["key"] == key), key)

    @tool("act")
    def patrol_choice(patrol: str, focuson: str, action: str, text: str | None = None, confirm: bool = False) -> dict:
        """Press a focuson's action of a patrol, as the user's click on its button in Tower control does (patrol,
        focuson and action ids from `patrols`; focuson "" for the patrol's own actions). action "other" with `text`
        is "Something else…"; "resolve" marks the focuson done, "session" opens a tab to work on it. When the patrol
        moved on since the action was offered you get stale=true: ask the user, then call again with confirm=true.
        An action about prod or money needs the user's own yes on their phone (pending_confirmation), as in
        answer_questions: the phone shows the action's instruction and draft too, and the press is refused if the
        action changed or the patrol moved on before the user's yes. Only press what the user told you to."""
        from . import confirm as phone
        from . import cron
        who = f"{cron.BY_CHAT_BOT} {_client.get()}"

        def snapshot() -> dict | None:   # what the user's yes is about: it must still be so when the yes comes
            st = cron.read_state(home).get(patrol)
            if not isinstance(st, dict):
                return None
            f, a = cron.find_action(st, focuson, action)
            rep = st.get("report") if isinstance(st.get("report"), dict) else {}
            return {"what": (f or {}).get("what"), "why": (f or {}).get("why"), "label": (a or {}).get("label"),
                    "instruction": (a or {}).get("instruction"), "draft": (a or {}).get("draft"),
                    "offered": (a or {}).get("offered", rep.get("at")), "state": (a or {}).get("state"),
                    "stale": cron.stale_reason(st, cron._num((a or {}).get("offered", rep.get("at"))))}
        before = snapshot()
        if before is None:
            return {"ok": False, "error": f"no patrol {patrol!r} (names from `patrols`)"}
        why = [f"mentions {w!r}" for w in owner_confirm.hits(
            [before["what"], before["why"], before["label"], before["instruction"], before["draft"], text], cfg)]
        if not why:
            return cron.choose(home, patrol, focuson, action, text=text, confirm=bool(confirm), by=who)
        if before["stale"] and action not in (cron.RESOLVE, cron.SESSION):
            return {"ok": False, "stale": True, "why": why,
                    "text": f"State changed since this was offered ({before['stale']}): this needs the user's own yes, "
                            "and a stale one can't be confirmed from the phone. Let the user choose in Tower control."}
        label = before["label"] or {"other": "Something else", "resolve": "Done", "session": "Work on it"}.get(action, action)
        words = f"Press {label!r} on {before['what'] or 'its own actions'!r} of patrol {patrol}" + (
            f". Instruction: {before['instruction']}" if before["instruction"] else "") + (
            f". Text to stage: «{before['draft']}»" if before["draft"] else "") + (f". Note: {text}" if text else "")
        if len(words) > phone.TEXT_LIMIT:
            return {"ok": False, "needs_confirmation": True, "why": why,
                    "error": f"this needs the user's own yes, and the action with its instruction and draft is longer "
                             f"than the phone shows ({phone.TEXT_LIMIT} characters): let the user choose in Tower control"}

        def confirmed() -> dict:
            now = snapshot()
            if now != before:
                return {"ok": False, "changed": True,
                        "error": "the action changed after the user's yes was asked (its text, draft, state, or a newer "
                                 "run): nothing was pressed. Ask again"}
            return cron.choose(home, patrol, focuson, action, text=text, confirm=False, by=f"{cron.BY_PASSKEY}, via {who}")
        return owner_confirm.ask(cfg, f"patrol:{patrol}:{focuson}:{action}", words, confirmed) | {"why": why}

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
    def patrol_add(name: str, when: str, prompt: str, agent: str | None = None, model: str | None = None,
                   folder: str | None = None) -> dict:
        """Add a patrol: an agent run on a schedule, each run a fresh session that gets `prompt` as its task and
        reports what needs the user (see `patrols`). when: cron in the tower's local time ("minute hour day-of-month
        month day-of-week", e.g. "*/10 8-20 * * 1-5"), at most every 5 minutes; agent: claude or opencode (default:
        the tower's default); model: optional (e.g. sonnet); folder: where it runs (default ~). Every run costs
        tokens like a normal session: only add what the user asked for. Each run is told the task came from you,
        not the user, and the user gets a push with a Pause button."""
        from . import cron
        client = _client.get()
        if not isinstance(name, str) or not cron.NAME.match(name):
            return {"ok": False, "error": "name must be 1-40 letters, digits, spaces, _ . -"}
        if any(isinstance(r, dict) and r.get("name") == name for r in cron.read_raw()):
            return {"ok": False, "error": f"a patrol named {name!r} exists already: change it with patrol_edit"}
        too_often = _too_often(when)
        if too_often:
            return {"ok": False, "error": too_often}
        if agent is not None and agent not in cron.JOB_AGENTS:
            return {"ok": False, "error": f"agent is {' or '.join(cron.JOB_AGENTS)}"}
        out = cron.add_job(name, when, prompt, mode="open", folder=folder or "~", model=model or None, agent=agent,
                           created_by=client)
        if out.get("ok"):
            _patrol_push(client, name, False, out["job"])
        return out

    @tool("act")
    def patrol_edit(name: str, when: str | None = None, prompt: str | None = None, model: str | None = None) -> dict:
        """Change a patrol's schedule (when, at most every 5 minutes), task (prompt) or model ("default" for the
        tower's default); what is left out stays. Its runs are told from then on that you changed it, and the user
        gets a push with a Pause button."""
        from . import cron
        client = _client.get()
        before = next((r for r in cron.read_raw() if isinstance(r, dict) and r.get("name") == name), None)
        if before is None:
            return {"ok": False, "error": f"no patrol named {name!r}"}
        if when is None and prompt is None and model is None:
            return {"ok": False, "error": "nothing to change: pass when, prompt or model"}
        too_often = _too_often(when if when is not None else before.get("when", ""))
        if too_often:
            return {"ok": False, "error": too_often}
        if model is None:
            model = before.get("model")
        out = cron.add_job(name, when if when is not None else before.get("when", ""),
                           prompt if prompt is not None else before.get("prompt", ""), mode=before.get("mode"),
                           folder=before.get("folder"), session=before.get("session"),
                           paused=bool(before.get("paused")), model=None if model in (None, "", "default") else model,
                           actions=before.get("actions"), free_actions=before.get("free_actions"),
                           notify=before.get("notify"), focusons=before.get("focusons"),
                           agent=before.get("agent") or "claude", edited_by=client)
        if out.get("ok"):
            _patrol_push(client, name, True, out["job"])
        return out

    @tool("act")
    def patrol_pause(name: str) -> dict:
        """Pause a patrol: it doesn't run until patrol_resume."""
        from . import cron
        return cron.pause_job(name, True, by=f"{cron.BY_CHAT_BOT} {_client.get()}")

    @tool("act")
    def patrol_resume(name: str) -> dict:
        """Let a paused patrol run on its schedule again. Only one a chat bot paused: a patrol the user (or an agent)
        paused stays paused until the user resumes it in Tower control. The user gets a push with a Pause button."""
        from . import cron
        client = _client.get()
        job = next((r for r in cron.read_raw() if isinstance(r, dict) and r.get("name") == name), None)
        out = cron.pause_job(name, False, resume_if=lambda by: cron.chooser(by) == cron.BY_CHAT_BOT)
        if out.get("ok") and out.get("was_paused") and job:
            _patrol_push(client, name, True, job, verb="resumed")
        return out

    @tool("act")
    def patrol_remove(name: str) -> dict:
        """Remove a patrol, with its notes and open focusons. Only when the user said so; patrol_pause keeps it."""
        from . import cron
        return cron.remove_job(name, home=home)

    @tool("read")
    def patrol_runs(name: str, n: int = 5) -> dict:
        """A patrol's last n runs (at most 20), newest first: when, what happened, its report (status, message,
        summary) and what the run cost at API list prices where the tower counted its tokens."""
        from . import cron, tokens
        if not any(j.name == name for j in cron.load_jobs()[0]):
            return {"ok": False, "error": f"no patrol named {name!r}"}
        runs = list(reversed(cron.clean_runs((cron.read_state(home).get(name) or {}).get("runs"))))
        runs = runs[:max(1, min(int(n), RUNS_SHOWN))]
        with conn() as c:
            used = tokens.by_session(c, {r["session"] for r in runs if r.get("session")})
        out = []
        for r in runs:
            rep = cron.clean_report(r.get("report")) or {}
            total = used.get(r.get("session"))
            out.append({k: v for k, v in {
                "at": r["at"], "result": r.get("result"), "session": r.get("session"),
                "report": rep and {k: rep.get(k) for k in ("status", "message", "summary") if rep.get(k)},
                "cost_usd": round(tokens.usd(total), 4) if total else None,
                "unpriced_tokens": total and total.get("unpriced") or None}.items() if v not in (None, {}, "")})
        return {"ok": True, "name": name, "runs": out}

    def _too_often(when: str) -> str | None:
        from . import cron
        try:
            gap = cron.shortest_gap_s(when or "")
        except cron.CronError as error:
            return f"when {error}"
        if gap is not None and gap < PATROL_MIN_GAP_S:
            return (f"{when!r} runs every {int(gap // 60) or 1} min at times: a patrol you write runs at most every "
                    f"{PATROL_MIN_GAP_S // 60} minutes (e.g. */5), since every run costs tokens like a session")
        return None

    def _patrol_push(client: str, name: str, edited: bool, job: dict, verb: str | None = None) -> None:
        from . import cron, push
        try:
            text = cron.when_text(cron.parse(job.get("when", "")))
        except cron.CronError:
            text = job.get("when", "")
        try:
            with conn() as c:
                push.patrol_written(c, home, name, client, edited, text, job.get("prompt", ""), verb=verb)
        except Exception:   # noqa: BLE001  the patrol is written; a failed push must not hide that
            log.exception("patrol push failed")

    @tool("act")
    def card_move(ref: str, column: str, comment: str | None = None) -> dict:
        """Move a card on the tower's GitHub board to another column, only when the user said so. Only the columns
        the tower allows ([issues].movable; the error names them) are possible. comment: optional, posted on the
        issue or PR, signed as coming from you on the user's word."""
        from . import board as board_mod
        return board_mod.move(ref, column, comment, client=_client.get())

    @tool("act")
    def interrupt(to: str, reason: str) -> dict:
        """Stop a working session's current turn (as Esc in its tab would) and give it `reason` as its next prompt, so
        it knows why and what to do instead. The tab and the agent stay open. Only for a session that is working, at
        most once per session every 2 minutes, never while it runs a deploy, migration or release; the user gets a
        push saying you did it. Only when the user asked for it or the session is clearly stuck."""
        client = _client.get()
        reason = " ".join(str(reason or "").split())
        if not reason:
            return {"ok": False, "error": "say why (reason): the session gets it as its next prompt"}
        with conn() as c:
            try:
                s = find(c, to)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            return _interrupt(c, cfg, s, client, reason)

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


# ---------------------------------------------------------------- changes: what happened since a cursor
#
# The cursor is opaque to the client: "c1." + base64url of {"e": events.id, "m": session_messages.id,
# "q": question_sets.id, "d": message_drafts.id, "t": when it was made, "p": this client's messages still queued then,
# "a"/"l": the newest answered_at / delivered_at its snapshot held, "f": short hashes of the open focusons}. Rows that
# only ever get added are found by id; answers and deliveries by their time past "a"/"l" (not "t": a late commit may
# carry an older time); failures (which have no time) by "p"; a focuson that is new or reworded by its hash.

CHANGES_FIRST_S = 15 * 60   # no cursor: this far back
CHANGES_MAX = 50
CHANGE_CLIP = 160
CURSOR_PREFIX = "c1."
FOCUSON_HASHES = 200
TURN_KINDS = ("turn_ended", "question_opened", "permission_prompt", "blocked", "message_failed", "session_ended")


def _encode(cur: dict) -> str:
    import base64
    raw = json.dumps(cur, separators=(",", ":")).encode()
    return CURSOR_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(text) -> dict | None:
    """The cursor's fields, or None for a missing or garbled one."""
    import base64
    if not isinstance(text, str) or not text.startswith(CURSOR_PREFIX):
        return None
    body = text[len(CURSOR_PREFIX):]
    try:
        cur = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, TypeError):
        return None
    if not isinstance(cur, dict):
        return None
    try:
        out = {k: int(cur[k]) for k in ("e", "m", "q", "d")} | {"t": float(cur["t"])}
        out["p"] = [int(x) for x in cur.get("p") or []]
        out["a"] = float(cur.get("a", out["t"]))   # the newest answered_at / delivered_at seen (older cursors: t)
        out["l"] = float(cur.get("l", out["t"]))
        out["f"] = [str(x) for x in cur["f"]] if isinstance(cur.get("f"), list) else None
    except (KeyError, ValueError, TypeError):
        return None
    return out


def _focuson_hash(job: str, f: dict) -> str:
    import hashlib
    return hashlib.sha256(f"{job}|{f.get('id')}|{f.get('what')}".encode()).hexdigest()[:8]


def _open_focusons(home: Path, now: float) -> list[tuple[str, dict]]:
    """(patrol, focuson) of every focuson open now, from the cron state (no tmux, no jobs file)."""
    from . import cron
    try:
        state = cron.read_state(home)
    except Exception:   # noqa: BLE001  a broken state file must not break the tool
        log.exception("cron state unreadable")
        return []
    return [(str(job), f) for job, st in state.items() if isinstance(st, dict)
            for f in cron.live_focusons(st) if cron.focuson_state(f, now) == "open"]


def _event_change(ev: str, summary: str | None, payload: str | None) -> tuple[str, str] | None:
    """(kind, text) of a stored event the client cares about, else None."""
    def p() -> dict:
        try:
            data = json.loads(payload or "{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    if ev == "Stop":
        return "turn_ended", summary or ""
    if ev == "PermissionRequest":
        return "permission_prompt", summary or "a permission prompt"
    if ev == "Notification":
        data = p()
        if data.get("notification_type") == "permission_prompt":
            return "permission_prompt", str(data.get("message") or summary or "")
        return None
    if ev == "agent_add_blocker":
        return "blocked", summary or ""
    if ev == "agent_status_update" and p().get("status") in ("blocked", "failed"):
        return "blocked", summary or ""
    if ev == "agent_resume":
        return "unblocked", summary or ""
    if ev == "SessionStart":
        return None if p().get("source") == "compact" else ("session_started", summary or "")
    if ev == "SessionEnd":
        return None if p().get("reason") == "unloaded" else ("session_ended", summary or "")
    return None


CHANGE_EVENTS = ("Stop", "PermissionRequest", "Notification", "agent_add_blocker", "agent_status_update",
                 "agent_resume", "SessionStart", "SessionEnd")


def _changes(conn, cfg, since: str | None, client: str, *, keys: set[str] | None = None,
            kinds: tuple[str, ...] | None = None, names: dict[str, str] | None = None,
            now: float | None = None) -> dict:
    """What changed in the tower since the cursor `since` (none or garbled: the last CHANGES_FIRST_S), newest first,
    and the cursor to pass next time. keys/kinds narrow it (wait_for_any); names maps keys to tab names."""
    now = time.time() if now is None else now
    home = Path(cfg.home)
    me = sender_key(client)
    cur = _decode(since)
    note = None if since in (None, "") or cur else \
        f"the cursor was not understood: this is the last {CHANGES_FIRST_S // 60} minutes instead"
    conn.execute("BEGIN")   # one snapshot: the new cursor and the entries agree
    try:
        top = conn.execute(
            "SELECT (SELECT COALESCE(MAX(id), 0) FROM events), (SELECT COALESCE(MAX(id), 0) FROM session_messages), "
            "(SELECT COALESCE(MAX(id), 0) FROM question_sets), (SELECT COALESCE(MAX(id), 0) FROM message_drafts)"
        ).fetchone()
        if cur is None:
            t0 = now - CHANGES_FIRST_S
            first = conn.execute(
                "SELECT (SELECT COALESCE(MAX(id), 0) FROM events WHERE ts < ?), "
                "(SELECT COALESCE(MAX(id), 0) FROM session_messages WHERE created_at < ?), "
                "(SELECT COALESCE(MAX(id), 0) FROM question_sets WHERE created_at < ?), "
                "(SELECT COALESCE(MAX(id), 0) FROM message_drafts WHERE created_at < ?)", (t0,) * 4).fetchone()
            cur = {"e": first[0], "m": first[1], "q": first[2], "d": first[3], "t": t0, "p": [], "f": None,
                   "a": t0, "l": t0}
        # Answers and deliveries are found by their time, which their writer took before it committed: a row that
        # commits after this snapshot may carry a time older than `now`. So the next cursor starts at the newest time
        # this snapshot holds, not at now, and such a row is still newer than it.
        seen_a, seen_l = conn.execute(
            "SELECT (SELECT MAX(answered_at) FROM question_sets), "
            "(SELECT MAX(delivered_at) FROM session_messages WHERE from_key = ?)", (me,)).fetchone()
        out: list[dict] = []
        q = ",".join("?" * len(CHANGE_EVENTS))
        for r in conn.execute(f"SELECT id, ts, agent_key, event_type, summary, payload FROM events WHERE id > ? AND "
                              f"id <= ? AND event_type IN ({q}) AND agent_key NOT LIKE '%/%' ORDER BY id",
                              (cur["e"], top[0], *CHANGE_EVENTS)):
            got = _event_change(r["event_type"], r["summary"], r["payload"])
            if got and r["agent_key"]:
                out.append({"key": r["agent_key"], "kind": got[0], "at": r["ts"], "text": got[1]})
        for r in conn.execute("SELECT id, session_key, created_at, questions FROM question_sets WHERE id > ? AND id <= ?",
                              (cur["q"], top[2])):
            try:
                n = len(json.loads(r["questions"]))
            except (ValueError, TypeError):
                n = 0
            out.append({"key": r["session_key"], "kind": "question_opened", "at": r["created_at"], "id": r["id"],
                        "text": f"{n} question{'s' * (n != 1)} for the user (set #{r['id']})"})
        for r in conn.execute("SELECT id, session_key, answered_at FROM question_sets WHERE answered_at > ?", (cur["a"],)):
            out.append({"key": r["session_key"], "kind": "question_answered", "at": r["answered_at"], "id": r["id"],
                        "text": f"question set #{r['id']} answered"})
        for r in conn.execute("SELECT id, session_key, created_at, title, target FROM message_drafts WHERE id > ? AND "
                              "id <= ?", (cur["d"], top[3])):
            out.append({"key": r["session_key"], "kind": "draft_opened", "at": r["created_at"], "id": r["id"],
                        "text": f"draft #{r['id']} to {r['target']}: {r['title']}"})
        for r in conn.execute("SELECT id, to_key, to_name, created_at, delivered_at, state, error FROM session_messages "
                              "WHERE from_key = ? AND (delivered_at > ? OR (state = 'failed' AND (id > ? OR id IN "
                              f"({','.join('?' * len(cur['p'])) or 'NULL'}))))", (me, cur["l"], cur["m"], *cur["p"])):
            if r["id"] > top[1]:
                continue
            if r["state"] == "failed":
                out.append({"key": r["to_key"], "kind": "message_failed", "at": r["created_at"], "id": r["id"],
                            "text": f"message #{r['id']} not delivered: {r['error'] or 'no reason given'}"})
            elif (r["delivered_at"] or 0) > cur["l"]:
                out.append({"key": r["to_key"], "kind": "message_delivered", "at": r["delivered_at"], "id": r["id"],
                            "text": f"message #{r['id']} arrived"})
        pending = [r[0] for r in conn.execute("SELECT id FROM session_messages WHERE from_key = ? AND state = 'queued' "
                                              "ORDER BY id DESC LIMIT 50", (me,))]
    finally:
        conn.execute("COMMIT")
    hashes = []
    # a patrol is no session: a wait on sessions leaves them out, so it reads no cron state (and keeps the old hashes)
    for job, f in (_open_focusons(home, now) if keys is None else ()):
        h = _focuson_hash(job, f)
        hashes.append(h)
        fresh = h not in cur["f"] if cur["f"] is not None else float(f.get("raised_at") or 0) > cur["t"]
        if fresh:
            out.append({"patrol": job, "kind": "patrol_focuson", "at": float(f.get("at") or now),
                        "id": f.get("id"), "text": str(f.get("what") or "")})
    # a PermissionRequest and the Notification about the same prompt are one entry
    out.sort(key=lambda x: x["at"])
    seen: dict[str, float] = {}
    kept = []
    for x in out:
        if x["kind"] == "permission_prompt":
            if x["at"] - seen.get(x["key"], -1e18) < 10:
                continue
            seen[x["key"]] = x["at"]
        kept.append(x)
    kept = [x for x in kept if (keys is None or x.get("key") in keys) and (kinds is None or x["kind"] in kinds)]
    kept.reverse()
    names = names or {}
    unknown = {x["key"] for x in kept if x.get("key") and x["key"] not in names}
    if unknown:
        q = ",".join("?" * len(unknown))
        for r in conn.execute(f"SELECT key, title FROM agents WHERE key IN ({q})", tuple(unknown)):
            names.setdefault(r["key"], r["title"] or r["key"][:8])
    entries = [{k: v for k, v in {
        "session": names.get(x["key"], x["key"][:8]) if x.get("key") else None, "key": x.get("key"),
        "patrol": x.get("patrol"), "kind": x["kind"], "at": round(x["at"], 1), "id": x.get("id"),
        "text": _clip(" ".join(str(x["text"] or "").split()), CHANGE_CLIP)}.items() if v is not None}
        for x in kept[:CHANGES_MAX]]
    cursor = _encode({"e": top[0], "m": top[1], "q": top[2], "d": top[3], "t": round(now, 3), "p": pending,
                      "a": max(cur["a"], seen_a or 0), "l": max(cur["l"], seen_l or 0),
                      "f": hashes[:FOCUSON_HASHES] if keys is None else cur["f"]})
    return {"ok": True, "cursor": cursor, "changes": entries, **({"more": True} if len(kept) > CHANGES_MAX else {}),
            **({"note": note} if note else {})}


def _patrols(cfg) -> list[dict]:
    from . import cron
    try:
        data = cron.listing(Path(cfg.home), db_path=cfg.db)
    except Exception:   # noqa: BLE001  a broken jobs file must not break the other tools
        log.exception("cron listing failed")
        return []
    from . import owner_confirm

    def actions(found: list, name: str, fid: str) -> list[dict]:   # the open ones, for patrol_choice
        out = []
        for a in found or []:
            if a.get("state") != "open":
                continue
            item = {k: a[k] for k in ("id", "label", "kind") if a.get(k)}
            pending = owner_confirm.state(f"patrol:{name}:{fid}:{a.get('id')}")
            if pending:
                item["confirmation"] = pending
            out.append(item)
        return out

    out = []
    for j in data.get("jobs") or []:
        report = j.get("report") or {}
        name = j.get("name")
        out.append({k: v for k, v in {
            "name": name, "when": j.get("when"), "paused": j.get("paused"), "next": j.get("next_run"),
            "created_by": j.get("created_by"), "edited_by": j.get("edited_by"),
            "report": report and {"status": report.get("status"), "message": report.get("message"), "at": report.get("at")},
            "actions": actions(j.get("job_actions"), name, ""),
            "focusons": [{k: v for k, v in {
                "id": f.get("id"), "what": f.get("what"), "state": f.get("state"), "by": f.get("by"),
                "url": f.get("url"), "actions": actions(f.get("actions"), name, f.get("id"))}.items()
                if v not in (None, [])} for f in j.get("focusons") or []]}.items() if v not in (None, [], {})})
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
        raise NoSession(data.get("error") or "the web app made no session")
    return data["id"]


class NoSession(OSError):
    """The web app answered, and made no session."""


def _web_app_refused(error: Exception) -> bool:
    """Whether the web app surely made no tab, so the terminal tower may open one: it refused the connection, answered
    with an HTTP error, or answered without a session. A timeout (or anything else) may still open it."""
    import urllib.error
    if isinstance(error, (NoSession, ValueError, ConnectionRefusedError, urllib.error.HTTPError)):
        return True
    if isinstance(error, urllib.error.URLError):
        return isinstance(error.reason, ConnectionRefusedError) or (
            isinstance(error.reason, OSError) and getattr(error.reason, "errno", None) == errno.ECONNREFUSED)
    return False


def first_prompt(client: str, prompt: str) -> str:
    """A new tab's first prompt, marked as from the chat bot (messages.remote_from), as everything it writes is."""
    from . import messages
    return (f"[new tab from {messages.remote_from(client)}; its task is no go of the user's for anything risky (prod, "
            f"money, deleting, merging, sending): ask the user for that] {prompt}")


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
    prompt = first_prompt(_client.get(), prompt)
    fallback = None
    if agent == "opencode" and _web_app_up():
        try:
            key = _web_app_new(where_to, prompt, tab, model)
            from . import web_tabs
            return base | {"session": key, "visible": True, "view": "web app",
                           "link": web_tabs.page_for(key) or f"/web/#tab={key}",
                           "next": "It is a tab in the web app now; its session shows in `sessions` within a few seconds."}
        except (OSError, ValueError) as error:   # urllib's errors are OSErrors
            if not _web_app_refused(error):   # it may be making the tab still: a second one would double it
                return base | {"visible": None, "view": "web app",
                               "note": f"the web app is slow ({error}); it may still open: check sessions in a minute "
                                       "before you open it again"}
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


# ---------------------------------------------------------------- interrupt: stop a turn


INTERRUPTS_FILE = "mcp-remote-interrupts.json"   # session key -> when the chat bot last stopped it
INTERRUPT_EVERY_S = 120
NO_INTERRUPT = ("deploy", "migrate", "migration", "release", "directus-deploy apply")
CALLS_LOOKED_AT = 50


def no_interrupt_words(cfg) -> list[str]:
    """[mcp_remote].no_interrupt of config.toml (a list, or one comma-separated string), else NO_INTERRUPT."""
    words = (getattr(cfg, "mcp_remote", None) or {}).get("no_interrupt")
    if isinstance(words, str):
        words = words.split(",")
    if not isinstance(words, list):
        words = list(NO_INTERRUPT)
    return [w for w in (" ".join(str(x).split()).casefold() for x in words) if w]


GUARD_LOOK_BACK_S = 6 * 3600   # how far back guarded_call looks for a call still running: a deploy can take hours


def _family(conn, key: str, session_id: str) -> tuple[set[str], set[str]]:
    """(session ids, agent keys) of a session and everything under it: its subagents (session_id/agent_id, same
    session id) and child sessions with their own id (an OpenCode child ses_…, a session registered under it)."""
    ids, keys, todo = {session_id}, {key}, [key]
    while todo and len(keys) < 200:
        for r in conn.execute("SELECT key, session_id FROM agents WHERE parent_key=?", (todo.pop(),)).fetchall():
            if r["key"] not in keys:
                keys.add(r["key"])
                ids.add(r["session_id"])
                todo.append(r["key"])
    return {i for i in ids if i}, keys


def guarded_call(conn, cfg, session_id: str, words: list[str], now: float | None = None,
                 key: str | None = None) -> str | None:
    """A tool call of the session, one of its subagents or a child session (key: the session's) that still runs
    (PreToolUse, no PostToolUse yet, in the last GUARD_LOOK_BACK_S) and names one of `words`: its summary, else
    None. A half-finished deploy is worse than a slow one."""
    now = time.time() if now is None else now
    if not words:
        return None
    ids, keys = _family(conn, key or session_id, session_id)
    qi, qk = ",".join("?" * len(ids)), ",".join("?" * len(keys))
    rows = conn.execute(f"SELECT id, session_id, agent_key, tool_use_id, summary, payload FROM events WHERE "
                        f"(session_id IN ({qi}) OR agent_key IN ({qk})) AND event_type='PreToolUse' AND ts>=? "
                        "ORDER BY id DESC LIMIT ?",
                        (*ids, *keys, now - GUARD_LOOK_BACK_S, CALLS_LOOKED_AT)).fetchall()
    for r in rows:
        post = "event_type IN ('PostToolUse','PostToolUseFailure')"
        ended = (f"SELECT 1 FROM events WHERE tool_use_id=? AND {post} LIMIT 1", (r["tool_use_id"],)) \
            if r["tool_use_id"] else (   # no call id: any later end of the same agent's call counts
                f"SELECT 1 FROM events WHERE session_id=? AND agent_key IS ? AND id>? AND {post} LIMIT 1",
                (r["session_id"], r["agent_key"], r["id"]))
        if conn.execute(*ended).fetchone():
            continue
        try:
            p = json.loads(r["payload"] or "{}")
            text = f"{p.get('tool_name') or ''} {json.dumps(p.get('tool_input'), ensure_ascii=False)}"
        except ValueError:
            text = r["summary"] or ""
        text = " ".join(text.split()).casefold()
        if hit := next((w for w in words if w in text), None):
            return f"{_clip(r['summary'] or text, 160)} (names {hit!r})"
    return None


def opencode_servers(proc: Path = Path("/proc")) -> list[dict]:
    """The OpenCode 2 servers a session's turn may run on: the web tower's (web_tabs.py) and every `opencode serve
    --port N` of this user, found as web_app/elsewhere.mjs finds them; the password is in the server's environment."""
    from . import web_tabs
    found = []
    if (web := web_tabs._read().get("server") or {}).get("url"):
        found.append({"url": web["url"], "password": web.get("password", "")})
    try:
        names = [p for p in proc.iterdir() if p.name.isdigit()]
    except OSError:
        return found
    for p in names:
        try:
            argv = (p / "cmdline").read_bytes().decode(errors="replace").split("\0")
            if "serve" not in argv or "--port" not in argv or "opencode" not in Path(argv[0]).name:
                continue
            env = dict(kv.partition("=")[::2] for kv in (p / "environ").read_bytes().decode(errors="replace").split("\0")
                       if "=" in kv)
            port = int(argv[argv.index("--port") + 1])
            password = env.get("OPENCODE_PASSWORD") or env.get("OPENCODE_SERVER_PASSWORD")
        except (OSError, ValueError, IndexError):
            continue   # gone, or another user's
        url = f"http://127.0.0.1:{port}"
        if password and all(s["url"] != url for s in found):
            found.append({"url": url, "password": password})
    return found


def _opencode_api(server: dict, path: str, body: dict | None = None):
    from .opencode2 import Api
    return Api(server["url"], server["password"])(path, body, timeout=5)


def opencode_interrupt(session_id: str, servers: list[dict] | None = None, api=None) -> str | None:
    """Stop the session's turn through OpenCode's API, on the server that runs it (/api/session/active). None when
    done, else why not."""
    api = api or _opencode_api
    for server in opencode_servers() if servers is None else servers:
        try:
            active = (api(server, "/api/session/active") or {}).get("data") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if session_id in active:
            try:
                api(server, f"/api/session/{session_id}/interrupt", {})
            except (OSError, ValueError) as error:
                return f"OpenCode did not stop it: {error}"
            return None
    return ("no OpenCode 2 server runs a turn of this session right now, so there is nothing to stop "
            "(an OpenCode 1.x tab can't be stopped this way)")


def _stop_turn(pane: str, agent: str, session_id: str) -> str | None:
    """Claude Code and Codex: Esc in the pane (what stops their turn by hand), unless a permission prompt shows
    there right then: Esc would answer it (deny), which is the user's to do. OpenCode: its API, no keystrokes."""
    from . import push
    if agent == "opencode":
        return opencode_interrupt(session_id)
    try:
        screen = _tmux("capture-pane", "-p", "-t", pane)
    except (subprocess.SubprocessError, OSError) as error:
        return f"its screen could not be read, so no key was sent: {error}"
    if push.permission_on_screen(screen):
        return ("a permission prompt is open in its tab right now, and Esc would answer it: that is the user's to "
                "answer. Tell the user")
    try:
        _tmux("send-keys", "-t", pane, "Escape")
    except (subprocess.SubprocessError, OSError) as error:
        return f"the key could not be sent: {error}"
    return None


def _interrupt(c, cfg, s: dict, client: str, reason: str, now: float | None = None) -> dict:
    from . import messages, push, store
    now = time.time() if now is None else now
    name = s["name"]
    text = f"I stopped your turn (interrupt). Why, and what to do now: {reason}"
    if len(text) > messages.TEXT_LIMIT:
        return {"ok": False, "error": f"the reason is too long (at most {messages.TEXT_LIMIT - 60} characters)"}
    if s["status"] == "waiting":
        return {"ok": False, "error": f"{name} waits on the user (a permission prompt or a question), no turn runs: "
                                      "tell the user, or answer its questions if the user decided"}
    if s["status"] != "working":
        return {"ok": False, "error": f"{name} is {s['status']}: no turn runs, nothing to stop. "
                                      "Write to it with `message` instead"}
    row = store.get_agent(c, s["key"])
    at = messages.pane_of(c, s["key"])
    if row is None or at is None:
        return {"ok": False, "error": f"{name} can't be reached in a tab"}
    if hit := guarded_call(c, cfg, row["session_id"], no_interrupt_words(cfg), now, key=s["key"]):
        return {"ok": False, "error": f"{name} runs a guarded step right now: {hit}. Stopping that half-way is worse "
                                      "than waiting, so only the user stops it, in the tab"}
    home = Path(cfg.home)
    path = home / INTERRUPTS_FILE
    with open(home / (INTERRUPTS_FILE + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            last = json.loads(path.read_text())
        except (OSError, ValueError):
            last = {}
        last = {k: v for k, v in last.items() if isinstance(v, (int, float)) and now - v < INTERRUPT_EVERY_S} \
            if isinstance(last, dict) else {}
        if s["key"] in last:
            return {"ok": False, "error": f"{name} was stopped {int(now - last[s['key']])} s ago: at most once "
                                          f"every {INTERRUPT_EVERY_S // 60} minutes per session"}
        if why := _stop_turn(at[0], at[1], row["session_id"]):
            return {"ok": False, "error": f"{name} was not stopped: {why}"}
        last[s["key"]] = now
        _write(path, last)
    sent = messages.send(c, cfg, sender_key(client), s["key"], text, sender_name=client)
    push.notify(c, home, f"{client} stopped {name}: {reason}", title="Chat bot stopped a turn",
                session_key=s["key"], kind="manual", force=True)
    if not sent.get("ok"):   # stopped all the same: say so, and why the reason did not go
        return {"ok": True, "stopped": name, "agent": at[1], "message": None,
                "warning": f"its turn stopped, but the reason was not sent: {sent.get('error')}"}
    return {"ok": True, "stopped": name, "agent": at[1], "message": sent["id"],
            "next": "The reason arrives as its next prompt; wait_for_reply to see what it does."}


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
BUNDLE_VERSION = "1.0.1"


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
