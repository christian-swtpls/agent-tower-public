"""`agent-tower hook --chrome-guard`: agents navigate and close only the Chrome tabs they opened.

A synchronous PreToolUse hook on chrome-devtools `navigate_page` / `close_page`. Those tools name a page by the
`pageId` the session's own chrome-devtools server gave it, so the guard maps it to a real Chrome tab through the
session's latest page list (`## Pages` / `5: Title (url)` in a recorded tool response), Chrome's own list (title and
url) and the browser terminal's owner file (which session or "you" opened each tab).

It only refuses when it is sure: every Chrome tab matching that title and url belongs to the user or to another
session. Anything unclear (no list yet, a tab nobody owns, duplicates with mixed owners, Chrome or a file not
answering) lets the call through. It never raises and never blocks for long.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

GUARDED = ("mcp__chrome-devtools__navigate_page", "mcp__chrome-devtools__close_page")
CDP = os.environ.get("BROWSER_TMUX_CDP", "http://127.0.0.1:9222")
OWNERS_FILE = Path(os.environ.get("BROWSER_TMUX_TAB_OWNERS",
                                  Path.home() / ".local/share/browser-tmux/tab-owners.json"))
LIST_WINDOW_S = 6 * 3600
_LINE = re.compile(r"^(\d+): (.*) \((\S+)\)((?: isolatedContext=\S+)?(?: \[selected\])?)\s*$")


def parse_pages(text: str) -> dict[int, tuple[str, str]]:
    """`## Pages` block of a chrome-devtools response -> {pageId: (title, url)}."""
    if "## Pages" not in text:
        return {}
    out = {}
    for line in text.split("## Pages", 1)[1].splitlines():
        if line.startswith("## "):
            break
        m = _LINE.match(line.strip())
        if m:
            out[int(m.group(1))] = (m.group(2), m.group(3))
    return out


def _response_text(resp) -> str:
    if isinstance(resp, str):
        return resp
    if isinstance(resp, list):
        return "\n".join(x.get("text", "") for x in resp if isinstance(x, dict))
    if isinstance(resp, dict):
        return _response_text(resp.get("content")) if "content" in resp else json.dumps(resp)
    return ""


def latest_pages(conn: sqlite3.Connection, session_id: str, now: float) -> dict[int, tuple[str, str]]:
    # the session and its subagents (keys "sid" and "sid/agent"), which share its chrome-devtools server;
    # page ids only grow there, so an older list still names a page right
    rows = conn.execute(
        "SELECT payload FROM events WHERE agent_key BETWEEN ? AND ? AND ts>? AND event_type='PostToolUse' "
        "AND instr(payload, '\"tool_name\": \"mcp__chrome-devtools__')>0 ORDER BY ts DESC LIMIT 40",
        (session_id, session_id + "/~", now - LIST_WINDOW_S)).fetchall()
    for r in rows:
        try:
            p = json.loads(r[0])
        except ValueError:
            continue
        if not str(p.get("tool_name", "")).startswith("mcp__chrome-devtools__"):
            continue
        pages = parse_pages(_response_text(p.get("tool_response")))
        if pages:
            return pages
    return {}


def chrome_targets(timeout: float = 1.0) -> list[dict]:
    with urllib.request.urlopen(f"{CDP}/json/list", timeout=timeout) as r:
        return [t for t in json.load(r) if t.get("type") == "page"]


def owners() -> dict:
    return json.loads(OWNERS_FILE.read_text())


def decide(payload: dict, conn: sqlite3.Connection, targets=None, owner_map=None,
           now: float | None = None) -> str | None:
    """The reason to refuse this call, or None to let it through."""
    targets, owner_map = targets or chrome_targets, owner_map or owners
    tool = payload.get("tool_name")
    ti = payload.get("tool_input") or {}
    sid = payload.get("session_id")
    if tool not in GUARDED or not sid or not isinstance(ti, dict) or not isinstance(ti.get("pageId"), int):
        return None
    now = time.time() if now is None else now
    page = latest_pages(conn, str(sid), now).get(ti["pageId"])
    if not page:
        return None
    title, url = page
    matches = [t["id"] for t in targets() if t.get("url") == url and t.get("title") == title]
    if not matches:
        return None
    om = owner_map()
    found = []
    for tid in matches:
        o = (om.get(tid) or {}).get("owner")
        if o == "you":
            found.append("you")
        elif isinstance(o, dict) and o.get("session") and "unsure" not in o:
            found.append("mine" if o["session"] == sid else "other")
        else:
            return None        # a tab nobody owns yet, or unsure: no grounds to refuse
    if "mine" in found or not found:
        return None
    verb = "close" if tool.endswith("close_page") else "navigate"
    whose = "the user's own tab" if set(found) == {"you"} else "a tab another agent opened"
    return (f"Page {ti['pageId']} ({title or url}) is {whose}: agents {verb} only the Chrome tabs they opened. "
            "Open your own with new_page (or reuse one of yours), or ask the user if you really need that tab.")


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if payload.get("tool_name") not in GUARDED:
            return 0
        from .config import load_config
        db = load_config().db
        if not db.exists():
            return 0
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            reason = decide(payload, conn)
        finally:
            conn.close()
        if reason:
            sys.stdout.write(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
    except Exception:
        pass   # never get in the way because of the guard itself
    return 0
