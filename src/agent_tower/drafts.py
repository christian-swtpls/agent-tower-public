"""Message drafts: a message an agent wrote for the user (a Slack reply, a DM) beside the session's terminal.

The agent puts it there with the `draft_message` MCP tool (or `agent-tower drafts add`) and keeps working. The browser
bar shows each draft in a panel beside the session (browser/drafts-panel.js): its title, who it is for, the text to
edit, and Copy, Stage and Done. Stage types one line into the session (opencode: hands it to the Tower's plugin), the
same way the answers to questions arrive (questions.py):

  [stage draft #12] to DM Jason Bryant: sounds good - ship it tomorrow

and the agent calls its own Slack draft tool with that text, then reports how it went with `draft_result`, which the
panel shows. Several drafts can be open per session; the newest comes first.

  draft     shown, waiting for the user
  staging   the user pressed Stage: typed into the session once it is idle, then waiting for the agent's report
  shortening  the user pressed Shorter: "[shorten draft #12] …" typed the same way; the agent rewrites it with
            draft_message and the same id, which makes it a draft again
  staged    the agent staged it (with a link, if it had one)
  failed    staging failed: the agent's reason, or the line could not be typed. Stage again after fixing it
  done      put away by the user, or withdrawn or replaced by the agent
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
import sys
import time

from . import questions, tabs

log = logging.getLogger("agent_tower.drafts")

MAX_OPEN = 20
LIMITS = {"title": 80, "to": 120, "note": 300, "reason": 400, "text": 12000}
TYPED_LIMIT = 500        # longer, or several lines: the typed line says how to read the text instead
DELIVER_TIMEOUT_S = 4 * 3600
CHECK_S = 20
STUCK_S = 600            # staging this long with no report from the agent: Stage may be pressed again
KEEP_S = 30 * 86400
OPEN = ("draft", "staging", "shortening", "staged", "failed")
SENT = {"staging": "stage", "shortening": "shorten"}   # states the user asked the agent for something in
CHANNEL = re.compile(r"[A-Z0-9]{6,20}")
THREAD = re.compile(r"[0-9]{9,11}\.[0-9]{1,8}")


def _line(value, limit: int) -> str:
    text = " ".join("".join(c if c.isprintable() or c.isspace() else " " for c in str(value or "")).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _text(value, limit: int = LIMITS["text"]) -> str:
    """Message text: lines and tabs kept, other control characters dropped, trailing space trimmed."""
    text = "".join(c for c in str(value or "").replace("\r\n", "\n") if c.isprintable() or c in "\n\t")
    return "\n".join(line.rstrip() for line in text.strip().split("\n"))[:limit]


def _link(value) -> str | None:
    link = str(value or "").strip()
    return link if re.fullmatch(r"https://[^\s<>\"']{1,500}", link) else None


def clean(drafts) -> list[dict]:
    """The drafts as stored; ValueError says what is wrong with them, in words the agent can act on."""
    if not isinstance(drafts, list):
        raise ValueError("drafts must be a list")
    out = []
    for n, d in enumerate(drafts, 1):
        if not isinstance(d, dict):
            raise ValueError(f"draft {n} must be an object with title, to and text")
        text = _text(d.get("text"))
        if not text:
            raise ValueError(f"draft {n} needs a `text`")
        # The names `drafts show --json` gives (target, channel_id) work too, so a draft read back can be sent again.
        target = _line(d.get("to") or d.get("target"), LIMITS["to"])
        if not target:
            raise ValueError(f"draft {n} needs a `to`: who it is for, in words (\"DM Jason Bryant\", \"#prod-ai thread\")")
        channel = str(d.get("slack_channel_id") or d.get("channel_id") or "").strip() or None
        if channel and not CHANNEL.fullmatch(channel):
            raise ValueError(f"draft {n}: slack_channel_id looks like C0123ABCD or D0123ABCD")
        thread = str(d.get("thread_ts") or "").strip() or None
        if thread and not THREAD.fullmatch(thread):
            raise ValueError(f"draft {n}: thread_ts looks like 1734567890.123456")
        draft_id = d.get("id")
        if draft_id is not None and (type(draft_id) is not int or draft_id < 1):
            raise ValueError(f"draft {n}: id is the number of a draft you put there before")
        first = text.split("\n", 1)[0]
        out.append({"id": draft_id, "title": _line(d.get("title"), LIMITS["title"]) or _line(first, 40),
                    "target": target, "channel_id": channel, "thread_ts": thread,
                    "note": _line(d.get("note"), LIMITS["note"]) or None, "text": text})
    return out


def load(conn: sqlite3.Connection, draft_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM message_drafts WHERE id=?", (draft_id,)).fetchone()
    return dict(row) if row else None


def open_drafts(conn: sqlite3.Connection, key: str) -> list[dict]:
    """The session's drafts on screen, newest first."""
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM message_drafts WHERE session_key=? AND state IN {OPEN} ORDER BY id DESC", (key,))]


def by_session(conn: sqlite3.Connection) -> dict[str, dict]:
    """Session key -> what its tab offers: how many drafts, and id:state:updated of each (the panel reloads when it
    changes)."""
    out: dict[str, dict] = {}
    try:
        rows = conn.execute(f"SELECT id, session_key, state, updated_at FROM message_drafts WHERE state IN {OPEN}"
                            " ORDER BY id DESC").fetchall()
    except sqlite3.OperationalError:   # a read-only connection to a database older than the table
        return out
    try:
        opens = dict(conn.execute("SELECT session_key, at FROM draft_panel_opens").fetchall())
    except sqlite3.OperationalError:   # older than that table only: the drafts still show
        opens = {}
    for r in rows:
        s = out.setdefault(r["session_key"], {"count": 0, "ids": [], "key": ""})
        s["count"] += 1
        s["ids"].append(r["id"])
        s["key"] += f"{'' if not s['key'] else ','}{r['id']}:{r['state']}:{r['updated_at']:.3f}"
    for key, s in out.items():
        s["open"] = opens.get(key)   # the panel opens again when this is new to it, also after the user closed it
    return out


def reopen(conn: sqlite3.Connection, key: str, *, now: float | None = None) -> dict:
    """Have the session's drafts panel open again in the browser, without changing a draft."""
    now = now or time.time()
    if not open_drafts(conn, key):
        return {"ok": False, "error": "this session has no open drafts: put one there with draft_message"}
    conn.execute("INSERT INTO draft_panel_opens(session_key, at) VALUES (?,?)"
                 " ON CONFLICT(session_key) DO UPDATE SET at=excluded.at", (key, now))
    return {"ok": True, "text": "The drafts panel opens again in the user's tab."}


def _transaction(conn: sqlite3.Connection, work):
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work()
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def add(conn: sqlite3.Connection, key: str, drafts, *, replace: bool = False, now: float | None = None) -> dict:
    """Put `drafts` beside the session. One with the `id` of an open draft of this session replaces its content (it
    is a draft again); `replace` puts the other open ones away first; replace with no drafts withdraws them all."""
    now = now or time.time()
    drafts = clean(drafts)
    if not drafts and not replace:
        raise ValueError("no drafts given (replace=true with an empty list withdraws the open ones)")

    def work():
        mine = {d["id"]: d for d in open_drafts(conn, key)}
        for d in drafts:
            if d["id"] is not None and d["id"] not in mine:
                raise ValueError(f"draft #{d['id']} is not open in this session: leave out `id` to add a new one")
        kept = {d["id"] for d in drafts if d["id"] is not None}
        if replace:
            conn.execute(f"UPDATE message_drafts SET state='done', closed_at=? WHERE session_key=? AND state IN {OPEN}"
                         f" AND id NOT IN ({','.join('?' * len(kept))})", (now, key, *kept))
        new = sum(d["id"] is None for d in drafts)
        if (len(kept) if replace else len(mine)) + new > MAX_OPEN:
            raise ValueError(f"at most {MAX_OPEN} open drafts: put old ones away with replace=true")
        conn.execute("DELETE FROM message_drafts WHERE state='done' AND updated_at < ?", (now - KEEP_S,))
        ids = []
        for d in reversed(drafts):   # the first one given ends up newest, on top
            fields = (d["title"], d["target"], d["channel_id"], d["thread_ts"], d["note"], d["text"])
            if d["id"] is not None:
                conn.execute("UPDATE message_drafts SET title=?, target=?, channel_id=?, thread_ts=?, note=?, text=?,"
                             " state='draft', staged_text=NULL, link=NULL, error=NULL, updated_at=? WHERE id=?", (*fields, now, d["id"]))
                ids.append(d["id"])
            else:
                ids.append(conn.execute(
                    "INSERT INTO message_drafts(session_key, created_at, updated_at, title, target, channel_id,"
                    " thread_ts, note, text, state) VALUES (?,?,?,?,?,?,?,?,?,'draft')", (key, now, now, *fields)).lastrowid)
        if not drafts:
            return {"ok": True, "withdrawn": True}
        return {"ok": True, "ids": ids[::-1], "open_drafts": len(open_drafts(conn, key))}
    return _transaction(conn, work)


def message(d: dict) -> str:
    """What Stage (or Shorter) types into the session: always one line, since a newline in an agent's input box can
    submit it."""
    text = d["staged_text"] or d["text"]
    verb = SENT.get(d["state"], "stage")
    head = f"[{verb} draft #{d['id']}] to {d['target']}"
    typed = f"{head}: {text}"
    if len(typed) > TYPED_LIMIT or "\n" in text or "\t" in text:
        typed = f"{head}. Read the text to {verb} with: agent-tower drafts show {d['id']}"
    return typed + " " if typed.endswith(";") else typed   # tmux takes a trailing ";" for its command separator


def render(d: dict) -> str:
    """`agent-tower drafts show`: the draft for the agent, with the text exactly as it is to be staged."""
    lines = [f"Draft #{d['id']} ({d['state']}): {d['title']}", f"To: {d['target']}"]
    if d["channel_id"]:
        lines.append(f"slack_channel_id: {d['channel_id']}")
    if d["thread_ts"]:
        lines.append(f"thread_ts: {d['thread_ts']}")
    if d["link"]:
        lines.append(f"Staged: {d['link']}")
    if d["error"]:
        lines.append(f"Failed: {d['error']}")
    which = {"shortening": "Text the user wants shorter", "staging": "Text the user staged"}.get(
        d["state"], "Text as the user last sent it") if d["staged_text"] else "Text"
    return "\n".join(lines) + f"\n{which} (everything below this line, exactly):\n" + (d["staged_text"] or d["text"])


def stage(conn: sqlite3.Connection, draft_id: int, text, *, now: float | None = None, spawn=None,
          shorten: bool = False) -> dict:
    """The user's Stage (or Shorter): keep the text as they edited it and have it typed into the session once it is
    idle."""
    now = now or time.time()
    text = _text(text)
    state = "shortening" if shorten else "staging"

    def work():
        d = load(conn, draft_id)
        if d is None or d["state"] not in OPEN:
            return {"ok": False, "gone": True, "text": "This draft was put away. Nothing was sent to the agent."}
        if not text:
            return {"ok": False, "text": "The text is empty. Nothing was sent to the agent."}
        if d["state"] in SENT and now - d["updated_at"] < STUCK_S:
            return {"ok": False, "text": "The agent has this draft already. Wait for it, or try again in a few minutes."}
        conn.execute("UPDATE message_drafts SET state=?, staged_text=?, link=NULL, error=NULL, updated_at=?"
                     " WHERE id=?", (state, text, now, draft_id))
        return {"ok": True, "text": ("Shortening" if shorten else "Staging") + ": the agent gets it as soon as it is idle."}
    result = _transaction(conn, work)
    if result["ok"]:
        (spawn or _spawn)("deliver", str(draft_id))
    return result


def done(conn: sqlite3.Connection, draft_id: int, *, now: float | None = None) -> dict:
    """Put the draft away without telling the agent anything."""
    now = now or time.time()
    if conn.execute(f"UPDATE message_drafts SET state='done', closed_at=?, updated_at=? WHERE id=? AND state IN {OPEN}",
                    (now, now, draft_id)).rowcount != 1:
        return {"ok": False, "gone": True, "text": "This draft was already put away."}
    return {"ok": True, "text": "Draft put away. The agent was not told."}


def result(conn: sqlite3.Connection, draft_id: int, staged: bool, *, link=None, reason=None, key: str | None = None,
           now: float | None = None) -> dict:
    """The agent's report on staging: staged (with the link to it) or failed (with a reason the user can act on)."""
    now = now or time.time()
    d = load(conn, draft_id)
    if d is None or d["state"] not in OPEN or (key and d["session_key"] != key):
        return {"ok": False, "error": f"draft #{draft_id} is not open in this session"}
    reason = _line(reason, LIMITS["reason"])
    if not staged and not reason:
        return {"ok": False, "error": "say why it failed in `reason`, in words the user can act on"}
    conn.execute("UPDATE message_drafts SET state=?, link=?, error=?, updated_at=? WHERE id=?",
                 ("staged" if staged else "failed", _link(link) if staged else None, None if staged else reason,
                  now, draft_id))
    return {"ok": True, "id": draft_id, "state": "staged" if staged else "failed"}


def deliver(conn: sqlite3.Connection, draft_id: int, *, type_text=tabs.send_when_idle,
            timeout: float = DELIVER_TIMEOUT_S) -> bool:
    """The detached worker: type the stage line once the session is idle (looked up again every CHECK_S, as for the
    answers to questions: after `/clear` the agent in that pane is another one)."""
    d = load(conn, draft_id)
    if d is None or d["state"] not in SENT:
        return False
    agent = conn.execute("SELECT session_id FROM agents WHERE key=?", (d["session_key"],)).fetchone()
    deadline, ok = time.monotonic() + timeout, False
    while (pane := questions.pane_of(conn, d["session_key"])) and not ok:
        if (load(conn, draft_id) or {}).get("updated_at") != d["updated_at"]:
            return False   # put away, or staged again meanwhile: that one has its own worker
        ok = type_text(pane, message(d), timeout=CHECK_S, session=agent["session_id"] if agent else None)
        if time.monotonic() >= deadline:
            break
    if not ok:
        error = ("the session was never idle with an empty input box" if pane else "the session is gone") \
            + ", so the agent did not get it"
        conn.execute(f"UPDATE message_drafts SET state='failed', error=?, updated_at=? WHERE id=? AND state IN {tuple(SENT)}"
                     " AND updated_at=?", (error, time.time(), draft_id, d["updated_at"]))
    return ok


def _spawn(*args: str) -> None:
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "drafts", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start drafts %s", args[:1])


def add_for(conn, key: str, drafts, *, replace: bool = False) -> dict:
    """add(), for a session whose user can see the panel."""
    if drafts and questions.pane_of(conn, key) is None:
        return {"ok": False, "error": "this session has no tab in the browser terminal, so the panel can't reach the "
                                      "user: put the draft in your reply instead"}
    out = add(conn, key, drafts, replace=replace)
    if out.get("ids"):
        out["next"] = ("The user sees the drafts beside this terminal and can copy them. Stage pressed there arrives "
                       "as the user's message starting [stage draft #N]: then call your Slack draft tool with that "
                       "text and report with draft_result. [shorten draft #N]: rewrite it shorter and call "
                       "draft_message with that id.")
    return out


SLACK_ARCHIVES = re.compile(r"https://([a-z0-9-]+)\.slack\.com/archives/([A-Z0-9]+)(?:[/?#].*)?")
SLACK_CLIENT = re.compile(r"https://app\.slack\.com/client/(T[A-Z0-9]+)/([A-Z0-9]+)(?:[/?#].*)?")


def open_link(d: dict) -> str | None:
    """Where the panel's Open in Slack button goes: the draft's conversation, in its thread for a thread reply (where
    the staged draft sits in the reply box). Built from the staged link when there is one, else from the channel id.
    Only Slack addresses: the link comes from an agent."""
    channel, ts, link = d.get("channel_id"), d.get("thread_ts"), d.get("link") or ""
    if m := SLACK_ARCHIVES.fullmatch(link):
        if ts:
            return f"https://{m[1]}.slack.com/archives/{m[2]}/p{ts.replace('.', '')}?thread_ts={ts}&cid={m[2]}"
        return f"https://{m[1]}.slack.com/archives/{m[2]}"
    if m := SLACK_CLIENT.fullmatch(link):
        return f"https://app.slack.com/client/{m[1]}/{m[2]}" + (f"/thread/{m[2]}-{ts}" if ts else "")
    if channel and CHANNEL.fullmatch(channel):
        return f"https://slack.com/app_redirect?channel={channel}"
    return None


def public(d: dict) -> dict:
    out = {k: d[k] for k in ("id", "state", "title", "target", "channel_id", "thread_ts", "note", "text",
                             "staged_text", "link", "error", "created_at", "updated_at")}
    out["open_link"] = open_link(d)
    return out


# ---------------------------------------------------------------- agent-tower drafts


def cli(cfg, args) -> int:
    from . import db, runs

    def out(obj) -> int:
        print(json.dumps(obj, indent=1))
        return 0 if obj.get("ok", True) else 1
    conn = db.connect(cfg.db)
    if args.action in ("add", "open"):   # add: for agents without the MCP tool, a JSON list on stdin
        from .cli import whoami
        key = args.session or whoami(conn)
        if not key:
            return out({"ok": False, "error": "no session found: pass --session <key>"})
        if args.action == "open":
            return out(reopen(conn, runs._top_session(conn, key) or key))
        try:
            return out(add_for(conn, runs._top_session(conn, key) or key, json.loads(sys.stdin.read() or "[]"),
                               replace=args.replace))
        except ValueError as error:
            return out({"ok": False, "error": str(error)})
    try:
        ids = [int(a) for a in args.args]
        if not ids or (args.action != "show" and len(ids) != 1):
            raise ValueError
    except ValueError:
        return out({"ok": False, "error": f"usage: agent-tower drafts {args.action} ID"})
    if args.action == "show":
        found = [d for d in map(lambda i: load(conn, i), ids) if d]
        if args.json:   # the panel: only drafts still on screen
            return out({"ok": True, "drafts": [public(d) for d in found if d["state"] in OPEN]})
        if not found:
            return out({"ok": False, "gone": True, "error": "no such draft"})
        print("\n\n".join(render(d) for d in found))
        return 0
    if args.action in ("stage", "shorten"):   # {"text": ...} on stdin, from window_bar.py
        return out(stage(conn, ids[0], json.loads(sys.stdin.read() or "{}").get("text"), shorten=args.action == "shorten"))
    if args.action == "done":
        return out(done(conn, ids[0]))
    if args.action == "result":
        if args.staged == args.failed:
            return out({"ok": False, "error": "pass --staged [--link URL] or --failed --reason TEXT"})
        return out(result(conn, ids[0], args.staged, link=args.link, reason=args.reason))
    return 0 if deliver(conn, ids[0]) else 1
