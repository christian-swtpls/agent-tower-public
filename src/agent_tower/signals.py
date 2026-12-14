"""Heuristic supervision signals derived from observed + reported history.

Each signal is (level, code, text), level in {"info", "warn", "alert"}. These are
hints for a human, not judgements, and there is deliberately no "% complete":
we have no defensible basis for one.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass

from .config import Config


@dataclass(frozen=True)
class Signal:
    level: str
    code: str
    text: str


LEVEL_ORDER = {"alert": 0, "warn": 1, "info": 2}
LEVEL_STYLE = {"alert": "bold red", "warn": "yellow", "info": "cyan"}

# thresholds live in Config (loop_window, loop_repeats, fail_streak, no_progress_s,
# conflict_idle_s, unregistered_s) and can be set in config.toml


def _hms(s: float) -> str:
    s = int(s)
    return f"{s // 60}m" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}"


def compute(conn: sqlite3.Connection, v, parent, now: float, cfg: Config) -> list[Signal]:
    """`v` is a view.AgentView, `parent` its parent AgentView or None."""
    r = v.row
    out: list[Signal] = []
    if not v.is_active:
        return out

    recent = conn.execute(
        "SELECT event_type, summary, ts, source FROM events WHERE agent_key=? ORDER BY id DESC LIMIT 60",
        (v.key,)).fetchall()
    tools = [e for e in recent if e["event_type"] == "PreToolUse"][:cfg.loop_window]
    results = [e for e in recent if e["event_type"] in ("PostToolUse", "PostToolUseFailure")]

    # repeating the same action
    if len(tools) >= cfg.loop_repeats:
        (summary, n), = Counter(e["summary"] for e in tools).most_common(1)
        if n >= cfg.loop_repeats and not summary.startswith("agent-tower:"):
            out.append(Signal("warn", "loop", f"repeated {n}× in last {len(tools)} calls: {summary[:80]}"))

    # failure streak
    streak = 0
    for e in results:
        if e["event_type"] != "PostToolUseFailure":
            break
        streak += 1
    if streak >= cfg.fail_streak:
        out.append(Signal("alert", "failing", f"{streak} tool failures in a row"))

    # reported vs observed conflicts
    rep = r["reported_status"]
    last_report = r["last_report_at"] or 0
    last_tool = r["last_tool_at"] or 0
    if rep == "working" and v.status == "idle" and now - (r["last_hook_at"] or 0) > cfg.conflict_idle_s:
        out.append(Signal("warn", "conflict", f"says working, but idle for {_hms(now - r['last_hook_at'])}"))
    if rep in ("completed", "blocked", "waiting") and last_tool > last_report + 60 and v.status == "working":
        out.append(Signal("info", "conflict", f"reported {rep}, still running tools since"))

    # no meaningful progress: lots of activity, nothing completed or re-reported in a long while
    progress_marks = [e["ts"] for e in recent if e["event_type"] in ("agent_task_complete", "agent_register",
                                                                     "agent_resume", "TaskCompleted")]
    last_progress = max(progress_marks + [last_report, r["started_at"]])
    if v.status == "working" and now - last_progress > cfg.no_progress_s and now - last_tool < 5 * 60:
        out.append(Signal("warn", "no-progress", f"no reported progress for {_hms(now - last_progress)} "
                                                 f"while still active"))

    # objective protocol not followed
    o = conn.execute("SELECT 1 FROM objectives WHERE agent_key=?", (v.key,)).fetchone()
    if not o and r["kind"] == "session" and r["first_prompt"] and now - r["started_at"] > cfg.unregistered_s:
        out.append(Signal("info", "unregistered", "no objective registered"))

    # parent / child
    if r["kind"] == "subagent" and parent is not None and not parent.is_active:
        out.append(Signal("alert", "orphan", f"parent session is {parent.status}"))
    if v.running_children:
        names = ", ".join(sorted({c.row["agent_type"] or "subagent" for c in v.children if c.is_active}))
        if v.status == "working" and (r["last_tool"] in ("Agent", "Task")):
            out.append(Signal("info", "waiting-child", f"waiting on {v.running_children} subagent(s): {names}"))
        else:
            out.append(Signal("info", "children", f"{v.running_children} subagent(s) running: {names}"))
    if v.status == "waiting":
        out.append(Signal("alert", "needs-input", r["observed_wait"] or "needs input"))

    out.sort(key=lambda s: LEVEL_ORDER[s.level])
    return out
