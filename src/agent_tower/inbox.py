"""Notifications: what each session asked of the user, and whether the user has seen it.

Written by hooks only (except `questions`), never from an agent's own reports, so they hold without the agent's cooperation.

  permission  a permission prompt is open (PermissionRequest, or a permission_prompt Notification)
  question    the agent asked through AskUserQuestion or ExitPlanMode, or an MCP elicitation dialog is open
  turn_done   a turn finished; the body is the agent's last question, else the first line of its last message
  questions   the agent sent the user a list of questions (questions.py, the ask_user tool); the one kind no hook
              writes or closes: it outlives turns, until the user answers or dismisses it or the agent withdraws it
  ping        a push the agent sent itself (notify_user)

permission, question and questions stay *open* until answered (resolved_at): they put the dot on the session's tab.
turn_done and ping stay *unread* until the user has the tab open (read_at): they make the tab bold.
Rows older than KEEP_S are deleted.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Iterable

BLOCKING = ("permission", "question")
DAGU = "dagu"             # a Dagu workflow beside the session waits for the user (dagu.py)
QUESTIONS = "questions"   # not in BLOCKING: a finished turn or a new prompt must not close it
UNREAD = ("turn_done", "ping")
INPUT_TOOLS = ("AskUserQuestion", "ExitPlanMode")
# A subagent's permission prompt, shown on its main session (opencode: the TUI is blocked on it). Pushes about it
# offer Deny only: the command is the subagent's, and nothing on the main session names it.
SUBAGENT_PERMISSION = "Subagent permission: "
KEEP_S = 30 * 86400
BODY_LIMIT = 200

_MARKUP = re.compile(r"[*_`]+|^\s*(?:#+|[-*>]|\d+[.)])\s+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _clip(text: str | None, n: int = BODY_LIMIT) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _plain(line: str) -> str:
    return _clip(_MARKUP.sub("", line.strip()))


def gist(message: str | None) -> str:
    """One line for a finished turn: the last question the agent asked, else its first line."""
    lines, fenced = [], False
    for line in str(message or "").splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced and line.strip() and not line.lstrip().startswith("|"):
            lines.append(line)
    for line in reversed(lines):
        asked = [s for s in _SENTENCE.split(_plain(line)) if s.endswith("?")]
        if asked:
            return asked[-1]
    return _plain(lines[0]) if lines else ""


def add(conn: sqlite3.Connection, key: str, kind: str, body: str | None, ts: float,
        tool: str | None = None, push: str | None = None) -> int:
    cur = conn.execute("INSERT INTO notifications(created_at, session_key, kind, tool, body, push) VALUES (?,?,?,?,?,?)",
                       (ts, key, kind, tool, _clip(body), push))
    if cur.lastrowid % 200 == 0:
        conn.execute("DELETE FROM notifications WHERE created_at < ?", (ts - KEEP_S,))
    return cur.lastrowid


def resolve(conn: sqlite3.Connection, key: str, ts: float, kinds: Iterable[str] = BLOCKING,
            tool: str | None = None) -> int:
    """Close open prompts of `kinds`; with `tool`, only permission prompts for that tool (or for an unknown one)."""
    kinds = tuple(kinds)
    sql = (f"UPDATE notifications SET resolved_at=? WHERE session_key=? AND resolved_at IS NULL"
           f" AND kind IN ({','.join('?' * len(kinds))})")
    args: list = [ts, key, *kinds]
    if tool is not None:
        sql += " AND (tool IS NULL OR tool=?)"
        args.append(tool)
    return conn.execute(sql, args).rowcount


def mark_read(conn: sqlite3.Connection, keys: Iterable[str], ts: float) -> int:
    keys = [k for k in keys if k]
    if not keys:
        return 0
    return conn.execute(f"UPDATE notifications SET read_at=? WHERE read_at IS NULL AND kind IN ('turn_done','ping')"
                        f" AND session_key IN ({','.join('?' * len(keys))})", (ts, *keys)).rowcount


def _open_prompt(conn, key: str, kind: str, body: str, ts: float, tool: str | None) -> None:
    """One open row per prompt: a Notification that follows its PermissionRequest only refreshes the text."""
    row = conn.execute("SELECT id FROM notifications WHERE session_key=? AND kind=? AND resolved_at IS NULL"
                       " AND (tool IS ? OR tool IS NULL OR ? IS NULL) ORDER BY id DESC LIMIT 1",
                       (key, kind, tool, tool)).fetchone()
    if row:
        if tool is not None:   # the PermissionRequest knows the tool; a Notification only has prose
            conn.execute("UPDATE notifications SET body=?, tool=? WHERE id=?", (_clip(body), tool, row["id"]))
        return
    add(conn, key, kind, body, ts, tool=tool)


def _question_text(tool: str | None, tool_input) -> str:
    if tool == "ExitPlanMode":
        return "Plan ready for your approval"
    if isinstance(tool_input, dict):
        questions = tool_input.get("questions")
        if isinstance(questions, list) and questions and isinstance(questions[0], dict):
            return str(questions[0].get("question") or "A question for you")
    return "A question for you"


def on_hook(conn: sqlite3.Connection, key: str, ev: str, p: dict, ts: float, *, real_prompt: bool = False,
            detail: str | None = None) -> None:
    """Update a main session's notifications for one hook event. Runs inside the caller's transaction."""
    tool = p.get("tool_name")
    if ev == "PermissionRequest":
        _open_prompt(conn, key, "permission", f"Permission: {detail or tool or 'a tool'}", ts, tool)
    elif ev == "Notification":
        nt, msg = p.get("notification_type"), p.get("message")
        if nt == "permission_prompt":
            _open_prompt(conn, key, "permission", msg or "Permission needed", ts, None)
        elif nt == "elicitation_dialog":
            _open_prompt(conn, key, "question", msg or "A question for you", ts, None)
        elif nt == "subagent_permission":
            _open_prompt(conn, key, "permission", SUBAGENT_PERMISSION + (msg or "a tool"), ts, None)
        elif nt == "permission_answered":
            resolve(conn, key, ts, ("permission",))
        elif nt == "question_answered":   # opencode: a question (a form in OpenCode 2) was answered or dismissed
            resolve(conn, key, ts, ("question",))
    elif ev == "PreToolUse" and tool in INPUT_TOOLS:
        _open_prompt(conn, key, "question", _question_text(tool, p.get("tool_input")), ts, tool)
    elif ev in ("PostToolUse", "PostToolUseFailure"):
        resolve(conn, key, ts, ("permission",), tool=tool)
        if tool in INPUT_TOOLS:
            resolve(conn, key, ts, ("question",))
    elif ev == "UserPromptSubmit" and real_prompt:
        # The user is typing into this session, so they have seen everything it said.
        resolve(conn, key, ts)
        mark_read(conn, [key], ts)
    elif ev in ("Stop", "Interrupt", "SessionEnd"):
        resolve(conn, key, ts)
        if ev == "Stop":
            # Only the newest finished turn matters: an older one the user never opened is dropped.
            conn.execute("DELETE FROM notifications WHERE session_key=? AND kind='turn_done' AND read_at IS NULL",
                         (key,))
            add(conn, key, "turn_done", gist(p.get("last_assistant_message")) or "Turn finished", ts)


def by_session(conn: sqlite3.Connection, keys: Iterable[str] | None = None) -> dict[str, dict]:
    """Session key -> {"open": [{kind, body, since}], "unread": n, "unread_body", "unread_at"}; only keys with any."""
    keys = None if keys is None else [k for k in keys if k]
    if keys == []:
        return {}
    where = "" if keys is None else f" AND session_key IN ({','.join('?' * len(keys))})"
    out: dict[str, dict] = {}

    def entry(key):
        return out.setdefault(key, {"open": [], "unread": 0, "unread_body": None, "unread_at": None})
    for r in conn.execute("SELECT session_key, kind, body, created_at FROM notifications"
                          f" WHERE resolved_at IS NULL AND kind IN ('permission','question','questions','dagu'){where} ORDER BY id",
                          keys or ()):
        entry(r["session_key"])["open"].append({"kind": r["kind"], "body": r["body"], "since": r["created_at"]})
    for r in conn.execute("SELECT session_key, body, created_at FROM notifications"
                          f" WHERE read_at IS NULL AND kind IN ('turn_done','ping'){where} ORDER BY id",
                          keys or ()):
        e = entry(r["session_key"])
        e["unread"] += 1
        e["unread_body"], e["unread_at"] = r["body"], r["created_at"]
    return out


def recent(conn: sqlite3.Connection, limit: int = 30, unread_only: bool = False) -> list[dict]:
    """Newest first, for the 🔔 inbox: unread or still open, or everything with unread_only=False."""
    where = " WHERE (read_at IS NULL AND kind IN ('turn_done','ping')) OR (resolved_at IS NULL AND kind IN" \
            " ('permission','question','questions','dagu'))" if unread_only else ""
    return [dict(r) for r in conn.execute(f"SELECT * FROM notifications{where} ORDER BY id DESC LIMIT ?", (limit,))]


def latest(conn: sqlite3.Connection, key: str, kinds: Iterable[str]) -> sqlite3.Row | None:
    kinds = tuple(kinds)
    return conn.execute(f"SELECT * FROM notifications WHERE session_key=? AND kind IN ({','.join('?' * len(kinds))})"
                        " ORDER BY id DESC LIMIT 1", (key, *kinds)).fetchone()
