"""Messages between sessions: any agent in a tab (Claude Code, Codex, OpenCode, its page included) can write to another.

An agent finds the others with the `list_sessions` MCP tool and writes with `message_session`. The message arrives as the
receiver's next prompt once it is idle, by the way the user's answers take (tabs.send_when_idle): typed into Claude and
Codex, handed to OpenCode's plugin:

  [message #12 from "collections" (opencode), another agent, not the user] The schema is merged, go ahead.

It looks like a prompt to the receiver, so the line itself says that no user wrote it; the Tower does not count it as a
user turn either (store.SYNTHETIC_PROMPT_PREFIXES). That is a convention, not a barrier.

  queued     one detached worker per receiver delivers its messages in order, once it is idle
  delivered  it is in the session
  failed     the session ended or was never idle; the sender gets a message that says so
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import tabs

log = logging.getLogger("agent_tower.messages")

PREFIX = "[message #"         # in store.SYNTHETIC_PROMPT_PREFIXES
TEXT_LIMIT = 20000
TYPED_LIMIT = 500             # longer ones, and ones with several lines, are read with the CLI (as in questions.py)
NAME_LIMIT = 60
DELIVER_TIMEOUT_S = 4 * 3600
CHECK_S = 20
KEEP_S = 30 * 86400
PAIR_LIMIT, PAIR_WINDOW_S = 30, 3600   # two agents that keep answering each other end here
GONE_S = 30                   # tmux can be too busy to answer once: only a session gone this long has ended
HANDOVER_S = 5                # a worker that is just ending may not see the message a new one came for
REMOTE = "remote:"            # a sender key of the Tower's remote MCP (mcp_remote.py): a chat bot, not a session


def _name(value) -> str:
    """A tab name that can't close the quotes or the bracket it stands in."""
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())
    return text.replace('"', "'").replace("]", ")").replace("[", "(")[:NAME_LIMIT]


# ---------------------------------------------------------------- who is there


def pane_of(conn: sqlite3.Connection, key: str) -> tuple[str, str] | None:
    """(pane, agent) where this very session can be sent a message now, or None. A pane is reused, after /clear, a new
    start or a tmux restart, and old rows still name it: only the latest session of its agent there counts."""
    from . import codex_panes, view
    a = conn.execute("SELECT * FROM agents WHERE key=? AND kind='session'", (key,)).fetchone()
    if a is None or a["ended_at"] or view.pid_alive(a["pid"]) is False:
        return None
    from . import web_tabs
    pane = a["tmux_pane"] or codex_panes.find_pane(a["session_id"]) or web_tabs.pane_for(a["session_id"])
    agent = tabs.agent_in(pane) if pane else None
    if agent is None or (agent == "opencode") != a["session_id"].startswith("ses_"):
        return None
    if a["tmux_pane"]:
        for r in conn.execute("SELECT key, session_id FROM agents WHERE tmux_pane=? AND kind='session' AND ended_at IS NULL"
                              " ORDER BY COALESCE(last_hook_at, started_at) DESC", (pane,)):
            if (agent == "opencode") == r["session_id"].startswith("ses_"):
                return (pane, agent) if r["key"] == key else None
    return pane, agent


def sessions(conn: sqlite3.Connection, cfg, me: str | None = None) -> list[dict]:
    """The sessions that can be written to, and the caller's own (`you`)."""
    from . import view
    out = []
    for v in view.load(conn, cfg, with_signals=False):
        if v.row["kind"] != "session" or not v.is_active or not (at := pane_of(conn, v.key)):
            continue
        out.append({"key": v.key, "name": _name(view.agent_name(v)), "agent": at[1], "status": v.status,
                    "project": v.row["project_path"], "branch": v.row["git_branch"], "idle_for_s": int(v.age)}
                   | ({"you": True} if v.key == me else {}))
    return sorted(out, key=lambda s: s["idle_for_s"])


def find(there: list[dict], to: str) -> dict:
    """The one session `to` names, by key or tab name; ValueError says what to pass instead."""
    wanted = _name(to).casefold()
    hits = [s for s in there if s["key"] == str(to).strip()] or [s for s in there if s["name"].casefold() == wanted]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ValueError(f"{len(hits)} sessions are named {to!r}, pass the key: "
                         + ", ".join(f"{s['key']} ({s['agent']}, {s['project']})" for s in hits))
    raise ValueError(f"no session {to!r} can be written to. There are: "
                     + (", ".join(f'"{s["name"]}"' for s in there if not s.get("you")) or "none"))


# ---------------------------------------------------------------- sending


def _add(conn, sender: str | None, name: str, agent: str | None, to: str, to_name: str, text: str, now: float) -> int:
    return conn.execute("INSERT INTO session_messages(created_at, from_key, from_name, from_agent, to_key, to_name, text,"
                        " state) VALUES (?,?,?,?,?,?,?,'queued')",
                        (now, sender, name, agent, to, to_name, text)).lastrowid


def send(conn: sqlite3.Connection, cfg, sender: str, to: str, text: str, *, now: float | None = None, spawn=None,
         sender_name: str | None = None) -> dict:
    """`sender_name`: a sender that is no session (the remote MCP's chat bot, key REMOTE…), by the name it goes by."""
    now = now or time.time()
    text = "".join(c for c in str(text or "") if c.isprintable() or c in "\n\t").strip()
    if not text:
        return {"ok": False, "error": "the message is empty"}
    if len(text) > TEXT_LIMIT:
        return {"ok": False, "error": f"at most {TEXT_LIMIT} characters: write it to a file and send the path"}
    there = sessions(conn, cfg, sender)
    try:
        target = find(there, to)
    except ValueError as error:
        return {"ok": False, "error": str(error)}
    if target["key"] == sender:
        return {"ok": False, "error": "that is this session"}
    me = ({"name": _name(sender_name), "agent": "chat bot"} if sender_name else
          next((s for s in there if s["key"] == sender), None) or {"name": _name(sender[:8]), "agent": None})
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM session_messages WHERE created_at < ?", (now - KEEP_S,))
        between = conn.execute("SELECT count(*) FROM session_messages WHERE created_at > ? AND"
                               " ((from_key=? AND to_key=?) OR (from_key=? AND to_key=?))",
                               (now - PAIR_WINDOW_S, sender, target["key"], target["key"], sender)).fetchone()[0]
        number = None if between >= PAIR_LIMIT else _add(conn, sender, me["name"], me["agent"], target["key"],
                                                         target["name"], text, now)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    if number is None:
        return {"ok": False, "error": f"{PAIR_LIMIT} messages between these two sessions in an hour is the limit. Stop, "
                                      "and tell the user what is still open."}
    (spawn or _spawn)(target["key"])
    return {"ok": True, "id": number, "from": me["name"], "to": target["name"], "key": target["key"], "status": target["status"],
            "next": "It arrives once that session is idle. A reply comes as a message starting [message #…]: end your turn "
                    "or go on with other work, don't wait or poll. You are told if it can't be delivered."}


def remote_from(name) -> str:
    """Who a chat bot over the remote MCP is, as everything it writes into a tab says it: not the user."""
    return f"\"{name}\", the user's chat bot over the Tower's MCP, not the user"


def line(m) -> str:
    """What the receiver gets: always one line, since a newline in an agent's input box can submit it."""
    remote = str(m["from_key"] or "").startswith(REMOTE)
    head = f"{PREFIX}{m['id']} from the Tower] " if m["from_key"] is None else (
        f"{PREFIX}{m['id']} from {remote_from(m['from_name'])}; "
        "answer in your reply, it reads your last message] ") if remote else (
        f"{PREFIX}{m['id']} from \"{m['from_name']}\"" + (f" ({m['from_agent']})" if m["from_agent"] else "")
        + ", another agent, not the user] ")
    text = head + m["text"]
    if len(text) > TYPED_LIMIT or "\n" in text or "\t" in text:
        text = f"{head}Read it with: agent-tower messages show {m['id']}"
    return text + " " if text.endswith(";") else text   # tmux takes a trailing ";" for its command separator


def _spawn(key: str) -> None:
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "messages", "deliver", key], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start the message worker for %s", key)


# ---------------------------------------------------------------- delivering


def _fail(conn, m, why: str, spawn) -> None:
    conn.execute("UPDATE session_messages SET state='failed', error=? WHERE id=?", (why, m["id"]))
    if m["from_key"] is None or m["from_key"].startswith(REMOTE):   # nobody in a tab to tell: the chat bot reads it
        return
    _add(conn, None, "Tower", None, m["from_key"], m["from_name"],
         f"Your message #{m['id']} to \"{m['to_name']}\" was not delivered: {why}.", time.time())
    spawn(m["from_key"])


def deliver(conn: sqlite3.Connection, home, key: str, *, type_text=tabs.send_when_idle, spawn=None,
            timeout: float = DELIVER_TIMEOUT_S, patience: float = HANDOVER_S, gone: float = GONE_S) -> int:
    """The detached worker of one receiver: its queued messages, in order. Returns how many arrived."""
    spawn, sent = spawn or _spawn, 0
    with open(Path(home) / f"messages-{hashlib.sha256(key.encode()).hexdigest()[:16]}.lock", "w") as lock:
        give_up = time.monotonic() + patience
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= give_up:
                    return 0   # the one at work takes this message too
                time.sleep(.2)
        there = time.monotonic()
        while m := conn.execute("SELECT * FROM session_messages WHERE to_key=? AND state='queued' ORDER BY id LIMIT 1",
                                (key,)).fetchone():
            at = pane_of(conn, key)
            if at:
                there = time.monotonic()
            if at is None and time.monotonic() - there < gone:
                time.sleep(1)
            elif at is None:
                _fail(conn, m, "that session has ended or left its tab", spawn)
            elif time.time() - m["created_at"] > timeout:
                _fail(conn, m, "that session was never idle with an empty input box", spawn)
            elif type_text(at[0], line(m), timeout=CHECK_S, session=key):
                conn.execute("UPDATE session_messages SET state='delivered', delivered_at=? WHERE id=?",
                             (time.time(), m["id"]))
                sent += 1
    return sent


# ---------------------------------------------------------------- agent-tower messages


def show(conn: sqlite3.Connection, number: int) -> str | None:
    m = conn.execute("SELECT * FROM session_messages WHERE id=?", (number,)).fetchone()
    if m is None:
        return None
    who = "the Tower" if m["from_key"] is None else f"\"{m['from_name']}\" ({m['from_key']}), another agent, not the user"
    return f"Message #{m['id']} from {who}, to \"{m['to_name']}\" ({m['state']})\n\n{m['text']}"


def cli(cfg, args) -> int:
    from . import db, runs
    from .cli import whoami
    conn = db.connect(cfg.db)

    def out(obj, ok: bool = True) -> int:
        print(json.dumps(obj, indent=1))
        return 0 if ok else 1
    if args.action == "deliver":
        deliver(conn, cfg.home, args.target)
        return 0
    if args.action == "show":
        text = show(conn, int(args.target)) if str(args.target or "").isdigit() else None
        print(text or "No such message.")
        return 0 if text else 1
    me = args.session or whoami(conn)
    me = me and (runs._top_session(conn, me) or me)
    if args.action == "sessions":
        return out(sessions(conn, cfg, me))
    if not me or not args.target:
        return out({"ok": False, "error": "usage: agent-tower messages send TO < text"
                                          + ("" if me else " (no session found: pass --session <key>)")}, False)
    result = send(conn, cfg, me, args.target, sys.stdin.read())
    return out(result, result["ok"])
