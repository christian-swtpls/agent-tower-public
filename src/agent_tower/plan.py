"""Agent plans: the step list behind the plan pane (`agent-tower plan`).

Sources, all full lists (each one replaces the last, merged by step title):
  * `agent_status_update(plan=[...])`: the tower's own protocol, sent with the end-of-turn update
  * Claude Code's `TodoWrite` and Codex's `update_plan`, read from PostToolUse hooks
  * the plan the user approves when Claude Code leaves plan mode (`ExitPlanMode`), as `todo` steps

Merging keeps when each step started and finished, keeps finished steps an agent leaves out of a later list, and
marks unfinished steps that disappeared as `dropped`, so the pane can show how the plan changed.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from typing import Any

STATUSES = ("done", "now", "todo", "blocked", "dropped")
_ALIASES = {
    "done": "done", "completed": "done", "complete": "done", "finished": "done", "x": "done", "✓": "done",
    "now": "now", "in_progress": "now", "in-progress": "now", "active": "now", "doing": "now", "current": "now",
    "todo": "todo", "pending": "todo", "next": "todo", "open": "todo", "": "todo",
    "blocked": "blocked", "waiting": "blocked",
    "dropped": "dropped", "cancelled": "dropped", "canceled": "dropped", "skipped": "dropped",
}
MAX_STEPS = 40
TITLE_LIMIT = 200
STALE_AFTER = 600          # seconds without any event while a step is running
ACTIVE_WITHIN = 6 * 3600   # agents quiet for longer get no tab in the pane
PLAN_TOOLS = ("TodoWrite", "update_plan")
EXIT_PLAN_TOOL = "ExitPlanMode"
MD_STEP_LIMIT = 100        # steps cut from plan Markdown: an item's lead ("Run and verify: …"), this long at most


def norm_status(s: Any) -> str:
    return _ALIASES.get(str(s or "").strip().lower(), "todo")


def parse_steps(raw: Any) -> list[dict]:
    """Accept what agents send: [{"step"|"title"|"content": ..., "status": ...}], or strings.

    A string may start with a marker: "[x] title" / "x title" done, "[>] title" / "> title" now, "[ ] title" todo."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [ln for ln in raw.splitlines() if ln.strip()]
    if not isinstance(raw, list):
        raise ValueError("plan must be a list of steps")
    out: list[dict] = []
    for item in raw[:MAX_STEPS]:
        if isinstance(item, dict):
            title = item.get("step") or item.get("title") or item.get("content") or item.get("subject")
            status = norm_status(item.get("status"))
        else:
            title, status = _parse_marked(str(item))
        title = " ".join(str(title or "").split())[:TITLE_LIMIT]
        if title:
            out.append({"title": title, "status": status})
    return out


def _parse_marked(s: str) -> tuple[str, str]:
    t = s.strip()
    for marks, status in ((("[x]", "[X]", "✓ ", "x "), "done"), (("[>]", "> ", "● "), "now"),
                          (("[!]", "! "), "blocked"), (("[ ]", "○ ", "- "), "todo")):
        for m in marks:
            if t.startswith(m):
                return t[len(m):].strip(), status
    return t, "todo"


def _k(title: str) -> str:
    return title.strip().lower()


def merge(old: list[dict], new: list[dict], ts: float) -> tuple[list[dict], dict | None]:
    """New list wins on order and status. Returns (steps, revision or None when no step was added or dropped)."""
    prev = {_k(s["title"]): s for s in old}
    seen: set[str] = set()
    merged: list[dict] = []
    for s in new:
        k = _k(s["title"])
        if k in seen:
            continue
        seen.add(k)
        o = prev.get(k, {})
        st = s["status"]
        step = {"title": s["title"], "status": st,
                "started_at": o.get("started_at"), "done_at": o.get("done_at") if st == "done" else None}
        if st in ("now", "blocked", "done") and not step["started_at"]:
            step["started_at"] = ts
        if st == "done" and not step["done_at"]:
            step["done_at"] = ts
        merged.append(step)

    # steps the new list left out: finished ones stay done, unfinished ones become dropped, at their old place
    added = sum(1 for s in merged if _k(s["title"]) not in prev)
    dropped = 0
    survivors = {_k(s["title"]): i for i, s in enumerate(merged)}
    anchor = -1
    inserts: list[tuple[int, dict]] = []
    for o in old:
        k = _k(o["title"])
        if k in survivors:
            anchor = survivors[k]
            continue
        keep = dict(o)
        if o["status"] not in ("done", "dropped"):
            keep["status"] = "dropped"
            keep["dropped_at"] = ts
            dropped += 1
        inserts.append((anchor, keep))
    for offset, (anchor, step) in enumerate(inserts):
        merged.insert(anchor + 1 + offset, step)
    revision = {"at": ts, "added": added, "dropped": dropped} if old and (added or dropped) else None
    return merged[: MAX_STEPS * 2], revision


def set_plan(conn: sqlite3.Connection, key: str, raw: Any, source: str, ts: float | None = None) -> list[dict]:
    """Store an agent's new step list (call inside the caller's transaction). An empty list clears the plan."""
    ts = time.time() if ts is None else ts
    new = parse_steps(raw)
    if not new:
        conn.execute("DELETE FROM plans WHERE agent_key=?", (key,))
        return []
    row = conn.execute("SELECT steps, revision FROM plans WHERE agent_key=?", (key,)).fetchone()
    old = json.loads(row["steps"]) if row else []
    steps, revision = merge(old, new, ts)
    rev = json.dumps(revision) if revision else (row["revision"] if row else None)
    conn.execute(
        "INSERT INTO plans(agent_key, steps, source, updated_at, revision) VALUES (?,?,?,?,?)"
        " ON CONFLICT(agent_key) DO UPDATE SET steps=excluded.steps, source=excluded.source,"
        " updated_at=excluded.updated_at, revision=excluded.revision",
        (key, json.dumps(steps), source, ts, rev))
    return steps


def from_tool(tool_name: str | None, tool_input: Any) -> list | None:
    """The step list inside a TodoWrite / update_plan call, or None."""
    if tool_name not in PLAN_TOOLS or not isinstance(tool_input, dict):
        return None
    items = tool_input.get("todos") if tool_name == "TodoWrite" else tool_input.get("plan")
    return items if isinstance(items, list) else None


_NUMBERED = re.compile(r"^(\d{1,3})[.)]\s+(\S.*)$")      # "1. step" at the start of the line, not indented
_HEADING = re.compile(r"^##\s+(\S.*?)\s*#*\s*$")          # "## Step", not "#" or "###"
_FENCE = re.compile(r"^\s*(```|~~~)")


def _md_title(s: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)                  # [text](url) -> text
    s = re.sub(r"(\*\*|~~)(.+?)\1", r"\2", s)                        # **bold**, ~~strike~~ (not __: __name__)
    s = re.sub(r"^\d{1,3}[.)]\s+", "", s.strip())                    # "## 1. Rename" -> "Rename"
    s = " ".join(s.split())
    m = re.search(r"(:|\.| —| -) ", s)                                # "Run and verify: run …" -> "Run and verify"
    if m and m.start() >= 8:
        s = s[: m.start()]
    s = s.rstrip(":.")
    return s if len(s) <= MD_STEP_LIMIT else s[: MD_STEP_LIMIT - 1].rstrip() + "…"


def from_markdown(md: Any) -> list[dict]:
    """Steps from a plan in Markdown: its top-level numbered items, or its `##` headings when it has none.

    Lines inside code fences don't count. Every step is `todo`; at most MAX_STEPS."""
    if not isinstance(md, str):
        return []
    numbered: list[str] = []
    headings: list[str] = []
    fenced = False
    for line in md.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _NUMBERED.match(line)
        if m:
            numbered.append(m.group(2))
            continue
        m = _HEADING.match(line)
        if m:
            headings.append(m.group(1))
    titles = [t for t in (_md_title(x) for x in (numbered or headings)) if t]
    return [{"step": t, "status": "todo"} for t in titles[:MAX_STEPS]]


def from_exit_plan(tool_name: str | None, tool_input: Any, tool_response: Any = None) -> list | None:
    """The steps of a plan approved with ExitPlanMode, or None. PostToolUse carries the plan in `tool_response`
    (its `tool_input` is empty); PreToolUse has it in `tool_input`."""
    if tool_name != EXIT_PLAN_TOOL:
        return None
    for src in (tool_response, tool_input):
        if isinstance(src, dict) and isinstance(src.get("plan"), str) and src["plan"].strip():
            return from_markdown(src["plan"]) or None
    return None


def nudge(titles: list[str]) -> str:
    """What the agent is told right after the user approves a plan: keep these exact titles in TodoWrite, so the
    pane's steps tick off instead of being dropped for a list with other names."""
    steps = " ".join(f"{i}. {t}" for i, t in enumerate(titles[:MAX_STEPS], 1))
    return ("[agent-tower] The approved plan is in the user's plan pane as: " + steps + " Track it with TodoWrite "
            "using exactly these titles: one in_progress at a time, completed when it is done. Change a title or add "
            "a step only when the plan itself changes.")


# ---------------------------------------------------------------- view model (read side, used by the pane)

def _dur(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    m = int(seconds // 60)
    if m < 1:
        return "<1m"
    if m < 60:
        return f"{max(m, 0)}m"
    return f"{m // 60}h{m % 60:02d}"


def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


OFF_NOTE = ("Planning is off for this session: the step list was not kept. Don't send `plan` until the user turns "
            "planning on in the Plan panel (you get a message then).")


def planning_default() -> bool:
    """config.planning, or AGENT_TOWER_PLANNING (1/0) over it."""
    env = os.environ.get("AGENT_TOWER_PLANNING")
    if env is not None:
        return env.strip().lower() in ("1", "true", "on", "yes")
    try:
        from .config import load_config
        return bool(load_config().planning)
    except Exception:   # a bad config must never break a hook
        return False


def planning_on(conn: sqlite3.Connection, key: str, default: bool | None = None) -> bool:
    """Whether this session keeps and shows step lists: its Plan panel's button, else config.planning (off)."""
    row = conn.execute("SELECT planning FROM agents WHERE key=?", (key.split("/", 1)[0],)).fetchone()
    if row and row["planning"] in ("on", "off"):
        return row["planning"] == "on"
    return planning_default() if default is None else default


def set_planning(conn: sqlite3.Connection, key: str, on: bool) -> None:
    conn.execute("UPDATE agents SET planning=? WHERE key=?", ("on" if on else "off", key))


def view(conn: sqlite3.Connection, key: str, now: float | None = None) -> dict | None:
    """Everything the pane draws for one agent, or None if the agent is unknown or its planning is off."""
    now = time.time() if now is None else now
    a = conn.execute("SELECT * FROM agents WHERE key=?", (key,)).fetchone()
    if not a or not planning_on(conn, key):
        return None
    obj = conn.execute("SELECT current FROM objectives WHERE agent_key=?", (key,)).fetchone()
    row = conn.execute("SELECT * FROM plans WHERE agent_key=?", (key,)).fetchone()
    blocker = conn.execute("SELECT description FROM blockers WHERE agent_key=? AND resolved_at IS NULL"
                           " ORDER BY id DESC LIMIT 1", (key,)).fetchone()
    need = (blocker["description"] if blocker else None) or a["waiting_for"]
    waiting = bool(need) or a["reported_status"] in ("waiting", "blocked")
    idle_for = now - (a["last_activity_at"] or now)
    activity = " ".join(x for x in (a["last_tool"], a["last_tool_detail"]) if x) or None

    if row:
        steps = json.loads(row["steps"])
        source = f"{row['source']} · {_hhmm(row['updated_at'])}"
        revision = None
        if row["revision"]:
            r = json.loads(row["revision"])
            revision = f"plan changed {_hhmm(r['at'])} · +{r['added']}, −{r['dropped']}"
    else:   # no list: done / now / next from the tower's own reports
        steps = [{"title": t["title"], "status": "done", "started_at": None, "done_at": t["completed_at"]}
                 for t in reversed(conn.execute(
                     "SELECT title, completed_at FROM tasks WHERE agent_key=? AND status='completed'"
                     " ORDER BY completed_at DESC LIMIT 3", (key,)).fetchall())]
        if a["current_task"]:
            steps.append({"title": a["current_task"], "status": "now", "started_at": a["last_report_at"]})
        if a["next_action"]:
            steps.append({"title": a["next_action"], "status": "todo"})
        source, revision = "no list · status reports", None

    out_steps = []
    for s in steps:
        st = s["status"]
        started, done = s.get("started_at"), s.get("done_at")
        note = None
        if st in ("now", "blocked") and waiting:
            st, note = "blocked", need or "waiting for you"
        elif st == "now" and a["status"] == "working" and idle_for > STALE_AFTER:
            st, note = "stale", f"No events for {_dur(idle_for)}."
        elif st == "blocked":
            note = need
        time_s = _dur((done or now) - started) if started and st != "todo" and st != "dropped" else ""
        out_steps.append({
            "title": s["title"], "status": st, "time": time_s, "note": note,
            "activity": activity if st == "now" else None,
            "events": _events(conn, key, started, done or now) if started and st != "dropped" else [],
            "subs": _subs(conn, key, started, done or now) if started and st != "dropped" else [],
        })
    counted = [s for s in out_steps if s["status"] != "dropped"]
    done_n = sum(s["status"] == "done" for s in counted)
    states = {s["status"] for s in out_steps}
    worst = next((k for k in ("blocked", "stale", "now") if k in states), "done" if counted else "todo")
    return {
        "key": key,
        "name": a["title"] or (a["project_path"] or key).rstrip("/").split("/")[-1],
        "objective": (obj["current"] if obj else None) or a["first_prompt"] or "",
        "source": source, "revision": revision,
        "needs_you": waiting, "steps": out_steps, "done": done_n, "total": len(counted), "worst": worst,
        "has_plan": bool(row),
    }


def _events(conn, key: str, t0: float, t1: float, limit: int = 5) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT ts, summary FROM events WHERE agent_key=? AND event_type='PreToolUse' AND ts BETWEEN ? AND ?"
        " ORDER BY ts DESC LIMIT ?", (key, t0, t1, limit)).fetchall()
    return [(_hhmm(r["ts"]), r["summary"] or "") for r in reversed(rows)]


def _subs(conn, key: str, t0: float, t1: float) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT a.agent_type, a.started_at, a.ended_at, o.current FROM agents a"
        " LEFT JOIN objectives o ON o.agent_key=a.key"
        " WHERE a.parent_key=? AND a.started_at BETWEEN ? AND ? ORDER BY a.started_at", (key, t0, t1)).fetchall()
    out = []
    for r in rows[:4]:
        label = ": ".join(x for x in (r["agent_type"] or "subagent", r["current"]) if x)
        out.append((label, _dur((r["ended_at"] or time.time()) - r["started_at"])))
    return out


def agents_with_plans(conn: sqlite3.Connection, now: float | None = None) -> list[str]:
    """Live main sessions worth a tab: active in the last ACTIVE_WITHIN, with a plan or at least a current task.

    Sessions that never sent SessionEnd stay open in the DB for days; the activity window keeps them out."""
    now = time.time() if now is None else now
    rows = conn.execute(
        "SELECT a.key FROM agents a LEFT JOIN plans p ON p.agent_key=a.key"
        " WHERE a.kind='session' AND a.ended_at IS NULL AND a.last_activity_at > ?"
        " AND (p.agent_key IS NOT NULL OR a.current_task IS NOT NULL)"
        " ORDER BY a.started_at", (now - ACTIVE_WITHIN,)).fetchall()
    return [r["key"] for r in rows]
