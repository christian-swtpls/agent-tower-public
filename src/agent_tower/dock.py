"""The Tower's side panels inside OpenCode 2's own dock (opencode2_gui/): what they show for one session, and what the
user does there.

OpenCode's page draws the panels itself, from a GUI plugin (opencode2_gui/init.js). That plugin can't reach the Tower:
it calls the Tower's server plugin (opencode2_plugin.js) through OpenCode's RPC, which runs `agent-tower dock`:

  agent-tower dock state SESSION     -> {"ok", "questions", "drafts", "plan", "version"}, as JSON
  agent-tower dock act SESSION       -> {"ok", "text"}; the action as JSON on stdin:
      {"panel": "questions", "action": "send", "id": 12, "answers": [...]}   also resend, dismiss
      {"panel": "drafts", "action": "stage", "id": 7, "text": "..."}          also shorten, done

The same Tower functions as the browser's HTML panels (questions.py, drafts.py, plan.py), so both stay one product.
An action is only taken for the session that asks: a set or draft of another session is refused.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys

from . import drafts, plan, questions


def _questions(conn: sqlite3.Connection, key: str) -> dict | None:
    """The set the dock offers: the open one, else one whose answers could not be delivered."""
    offered = questions.by_session(conn).get(key)
    if not offered:
        return None
    s = questions.load(conn, offered["id"])
    return {"id": s["id"], "state": s["state"], "questions": s["questions"], "error": s["error"],
            "answered": [questions.answer_text(q, a) for q, a in zip(s["questions"], s["answers"])]
            if s["answers"] else None}


def _plan(conn: sqlite3.Connection, key: str) -> dict | None:
    v = plan.view(conn, key)
    if not v or not v["steps"]:
        return None
    return {k: v[k] for k in ("objective", "source", "revision", "done", "total", "worst", "needs_you")} | {
        "steps": [{k: s[k] for k in ("title", "status", "time", "note", "activity")} for s in v["steps"]]}


def state(conn: sqlite3.Connection, key: str) -> dict:
    out = {"ok": True, "session": key, "questions": _questions(conn, key),
           "drafts": [drafts.public(d) for d in drafts.open_drafts(conn, key)],
           "plan": _plan(conn, key)}
    # The page redraws only when this changes.
    out["version"] = hashlib.sha1(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return out


def act(conn: sqlite3.Connection, key: str, action: dict, *, spawn=None) -> dict:
    if not isinstance(action, dict):
        return {"ok": False, "text": "Unknown action."}
    panel, what, item = action.get("panel"), action.get("action"), action.get("id")
    if type(item) is not int or item < 1:
        return {"ok": False, "text": "Unknown item."}
    if panel == "questions":
        s = questions.load(conn, item)
        if s is None or s["session_key"] != key:
            return {"ok": False, "gone": True, "text": "These questions are not this session's."}
        if what == "send":
            return questions.send(conn, item, action.get("answers"), spawn=spawn)
        if what == "resend":
            return questions.resend(conn, item, spawn=spawn)
        if what == "dismiss":
            return questions.dismiss(conn, item)
    elif panel == "drafts":
        d = drafts.load(conn, item)
        if d is None or d["session_key"] != key:
            return {"ok": False, "gone": True, "text": "This draft is not this session's."}
        if what in ("stage", "shorten"):
            return drafts.stage(conn, item, action.get("text"), shorten=what == "shorten", spawn=spawn)
        if what == "done":
            return drafts.done(conn, item)
    return {"ok": False, "text": "Unknown action."}


def cli(cfg, args) -> int:
    from . import db
    conn = db.connect(cfg.db)
    if args.action == "state":
        result = state(conn, args.session)
    else:
        try:
            action = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            action = None
        result = act(conn, args.session, action)
    print(json.dumps(result))
    return 0 if result.get("ok") else 1
