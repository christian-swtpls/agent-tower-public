"""Chrome tool calls per session, for the browser terminal's "which agent opened this tab".

Chrome never records which DevTools client opened a page, but the hooks already log every chrome-devtools MCP call
(and every `tower-link`, which opens a page) with its start and end. The browser terminal notes when each page first
appears and gives it to the session whose call was running then.
"""
from __future__ import annotations

import json
import re
import sqlite3

CHROME_TOOL = re.compile(r"^mcp__(?:.*_)?chrome-devtools__(\w+)$")
URL = re.compile(r"https?://[^\s'\"<>]+")


def calls(conn: sqlite3.Connection, since: float) -> list[dict]:
    """Chrome calls that started at or after `since`, oldest first:
    {"session", "pane", "tool", "start", "end" (None while running), "url" (None if the call names none)}."""
    rows = conn.execute(
        "SELECT e.ts, e.session_id, e.event_type, e.tool_use_id, e.payload, a.tmux_pane FROM events e "
        "LEFT JOIN agents a ON a.key = e.session_id "
        "WHERE e.ts >= ? AND e.tool_use_id IS NOT NULL "
        "AND e.event_type IN ('PreToolUse', 'PostToolUse', 'PostToolUseFailure') "
        "AND (e.payload LIKE '%chrome-devtools%' OR e.payload LIKE '%tower-link%') ORDER BY e.ts", (since,))
    found: dict[str, dict] = {}
    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            continue
        name = payload.get("tool_name") or ""
        args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        match = CHROME_TOOL.match(name)
        if match:
            tool, url = match[1], args.get("url") if isinstance(args.get("url"), str) else None
        elif name == "Bash" and "tower-link" in str(args.get("command", "")):
            link = URL.search(str(args["command"]))
            tool, url = "tower-link", link[0] if link else None
        else:
            continue
        call = found.setdefault(row["tool_use_id"], {"session": row["session_id"], "pane": row["tmux_pane"],
                                                     "tool": tool, "start": None, "end": None, "url": url})
        if row["event_type"] == "PreToolUse":
            call["start"] = row["ts"]
        else:
            call["end"] = row["ts"]
    return [call for call in found.values() if call["start"] is not None]


def sessions_state(conn: sqlite3.Connection, keys: list[str], since: float) -> dict:
    """{session: {"ended": bool, "last_chrome": unix time or None}} for the sessions that own Chrome tabs.

    `last_chrome` is the session's (or its subagents') latest chrome-devtools call after `since`. The browser terminal
    closes a session's tabs once it ended, or once it has not used Chrome for a while. Unknown keys are left out."""
    out = {}
    for key in keys[:200]:
        a = conn.execute("SELECT ended_at FROM agents WHERE key=?", (key,)).fetchone()
        if not a:
            continue
        r = conn.execute(
            "SELECT max(ts) FROM events WHERE agent_key BETWEEN ? AND ? AND ts>? AND event_type='PreToolUse' "
            "AND instr(payload, '\"tool_name\": \"mcp__chrome-devtools__')>0", (key, key + "/~", since)).fetchone()
        out[key] = {"ended": a["ended_at"] is not None, "last_chrome": r[0]}
    return out
