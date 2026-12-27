"""Event store + current-state projection.

Every write goes through `record_event` (append to `events`, idempotent via
dedupe_key) and then updates the projection tables in the same transaction.

Two information sources are kept apart:
  * observed  — hooks: `agents.status`, last_tool*, tool counters, lifecycle
  * reported  — MCP:   `agents.reported_status`, current_task, next_action, ...
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from . import inbox, plan

OBSERVED_STATUSES = ("starting", "working", "idle", "waiting", "completed", "failed", "unknown")
REPORTED_STATUSES = ("starting", "working", "waiting", "blocked", "reviewing", "completed", "failed", "unknown")

TEXT_LIMIT = 2000
SIDE_PLAN_OFF = re.compile(r"^\s*/side-plan\s+off\b")
SYNTHETIC_PROMPT_PREFIXES = ("<agent-message", "<task-notification", "<system-reminder", "[SYSTEM NOTIFICATION", "[dagu #",
                             "[message #")


def now() -> float:
    return time.time()


def clip(s: Any, n: int = TEXT_LIMIT) -> str | None:
    if s is None:
        return None
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def one_line(s: Any, n: int = 160) -> str | None:
    if s is None:
        return None
    return clip(" ".join(str(s).split()), n)


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def agent_key(session_id: str, agent_id: str | None) -> str:
    return f"{session_id}/{agent_id}" if agent_id else session_id


def dedupe_key(source: str, event_type: str, payload: dict, ts: float) -> str:
    """Identical payloads within the same 2-second bucket are the same event
    (protects against the hook being installed twice). Hooks carry no event id."""
    canon = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(f"{source}|{event_type}|{int(ts // 2)}|{canon}".encode()).hexdigest()


def insert_event(
    conn: sqlite3.Connection,
    *,
    ts: float,
    agent: str | None,
    session_id: str | None,
    event_type: str,
    source: str,
    summary: str | None,
    payload: dict | None,
    dedupe: str | None = None,
    tool_use_id: str | None = None,
) -> bool:
    """Returns False if the event was a duplicate."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO events(ts, agent_key, session_id, event_type, source, summary, payload, dedupe_key,"
        " tool_use_id) VALUES (?,?,?,?,?,?,?,?,?)",
        (ts, agent, session_id, event_type, source, one_line(summary, 300),
         json.dumps(payload, default=str) if payload is not None else None, dedupe, tool_use_id),
    )
    return cur.rowcount == 1


def ensure_agent(
    conn: sqlite3.Connection,
    key: str,
    session_id: str,
    ts: float,
    *,
    agent_id: str | None = None,
    agent_type: str | None = None,
    parent_key: str | None = None,
    project_path: str | None = None,
) -> None:
    kind = "subagent" if agent_id else "session"
    conn.execute(
        "INSERT OR IGNORE INTO agents(key, session_id, agent_id, agent_type, parent_key, kind, project_path,"
        " started_at, last_activity_at, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (key, session_id, agent_id, agent_type, parent_key, kind, project_path, ts, ts,
         "working" if agent_id else "starting"),
    )


def update_agent(conn: sqlite3.Connection, key: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE agents SET {cols} WHERE key=?", (*fields.values(), key))


def get_agent(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM agents WHERE key=?", (key,)).fetchone()


# ---------------------------------------------------------------- hooks ----

def short_tool(name: str | None) -> str | None:
    if name and name.startswith("mcp__"):
        parts = name.split("__", 2)
        return f"{parts[1]}:{parts[2]}" if len(parts) == 3 else name
    return name


HANDBACK_TOOL = "SubagentHandback"   # a subagent's final message to its parent

FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def _changed_path(tool_name: str | None, tool_input) -> str | None:
    if tool_name in FILE_TOOLS and isinstance(tool_input, dict):
        return tool_input.get("file_path") or tool_input.get("notebook_path")
    return None


PASSIVE_TASK_PREFIXES = ("live updates for artifact",)


def background_json(tasks) -> str | None:
    """Running background tasks from a Stop payload, minus passive listeners (artifact live updates)."""
    if not isinstance(tasks, list):
        return None
    keep = [{"type": t.get("type"), "description": one_line(t.get("description"), 120), "id": t.get("id"),
             "command": t.get("command")}
            for t in tasks if isinstance(t, dict) and t.get("status", "running") == "running"
            and not str(t.get("description") or "").startswith(PASSIVE_TASK_PREFIXES)]
    return json.dumps(keep) if keep else None


def attribute_tasks(conn, session_id: str, tasks) -> list[tuple[dict, str | None]]:
    """Pair each running, non-passive background task with the agent that started it: the session or
    subagent whose tool call used exactly that command (Bash run_in_background / Monitor). Unknown -> None."""
    keep = json.loads(background_json(tasks) or "[]")
    if not keep:
        return []
    cmds = {t["command"] for t in keep if t.get("command")}
    owner: dict[str, str] = {}
    if cmds:
        for r in conn.execute("SELECT agent_key, payload FROM events WHERE session_id=? AND event_type='PreToolUse'"
                              " ORDER BY id DESC LIMIT 3000", (session_id,)):
            try:
                c = (json.loads(r["payload"]).get("tool_input") or {}).get("command")
            except Exception:
                continue
            if c in cmds and c not in owner:
                owner[c] = r["agent_key"]
    return [(t, owner.get(t.get("command"))) for t in keep]


def _settle_children(conn, session_id: str, pairs, ts: float) -> None:
    """At a session Stop: handed-back subagents keep only tasks they still own; none left -> completed."""
    for c in conn.execute("SELECT key FROM agents WHERE parent_key=? AND status='background' "
                          "AND end_reason='handed_back'", (session_id,)).fetchall():
        owned = [t for t, o in pairs if o == c["key"]]
        if owned:
            update_agent(conn, c["key"], background=json.dumps(owned))
        else:
            update_agent(conn, c["key"], status="completed", ended_at=ts, end_reason="subagent_stop", background=None)


def tool_detail(tool_name: str | None, tool_input: Any) -> str | None:
    if not isinstance(tool_input, dict):
        return None
    for k in ("command", "file_path", "notebook_path", "pattern", "url", "query", "description", "prompt", "skill"):
        v = tool_input.get(k)
        if v:
            return one_line(v, 200)
    return one_line(json.dumps(tool_input, default=str), 200)


def opencode_owner(ctx: dict) -> tuple[str, int | None, str | None]:
    """Whose OpenCode event this is: (how, pid, pane).

    In OpenCode 2 any tab's server can run any session's turn (one shared database: a session prompted from another
    tab, an automation, a post to the local API), and the hook only knows the server that fired. The tab that owns a
    session is the one whose pane shows it (@opencode_session, `ctx["claims"]`: pane -> that pane's server pid, read
    live by hook.opencode_claims). how:
      own       the firing server's pane shows it, or nobody's does and the firing pane shows no other session
                (OpenCode 1.x, or a session not opened through the Tower): the firing pid and pane, as before
      adopted   nobody's pane shows it, but the firing pane shows another session: still the firing tab's (a /new in
                its TUI looks the same as an automation), but it must not take the pane from the session shown there
      resolved  exactly one other pane shows it: that pane and its server
      foreign   two or more other panes show it (or tmux could not be asked and the plugin said so): touch nothing
    """
    pid, pane, claims = ctx.get("pid"), ctx.get("tmux_pane"), ctx.get("claims")
    if claims is None:   # tmux could not be asked: the plugin's word (opencode_elsewhere), else the firing process
        return ("foreign", None, None) if ctx.get("elsewhere") else ("own", pid, pane)
    if pane and pane in claims:
        return "own", pid, pane
    if not claims:
        return ("adopted" if ctx.get("pane_shows") else "own"), pid, pane
    if len(claims) == 1:
        (only, server), = claims.items()
        return "resolved", server, only
    return "foreign", None, None


def _ends_here(row, how: str, ctx: dict, p: dict) -> bool:
    """Whether an OpenCode SessionEnd may end (or, "unloaded", idle) the session: only from its own tab's server.
    "deleted" counts from anywhere: the session is gone from the shared database, whoever saw it go."""
    if p.get("reason") == "deleted":
        return True
    if how in ("resolved", "foreign"):
        return False   # another tab shows it: it ends with that tab
    if how == "own" and ctx.get("claims"):
        return True    # the firing pane shows it
    # Nobody's pane shows it: only the server in the pane the record holds may end it (or any, without a pane).
    return row is None or not row["tmux_pane"] or row["tmux_pane"] == ctx.get("tmux_pane")


def ingest_hook(conn: sqlite3.Connection, p: dict, ctx: dict | None = None, ts: float | None = None) -> str | None:
    """Apply one agent hook payload. Returns the agent key touched (or None).

    `ctx` carries process info gathered by the hook runner (pid, tmux_pane, git_branch, plan_mode_pane).
    Unknown events are stored raw and otherwise ignored. When the session has just entered plan mode and its plan
    pane should open, this sets ctx["open_plan_pane"] to its tmux pane; the hook runner opens it.
    """
    ts = now() if ts is None else ts
    ctx = ctx or {}
    ev = str(p.get("hook_event_name") or "Unknown")
    sid = p.get("session_id")
    if not sid:
        insert_event(conn, ts=ts, agent=None, session_id=None, event_type=ev, source="hook",
                     summary="malformed: no session_id", payload=p, dedupe=dedupe_key("hook", ev, p, ts))
        return None
    sid = str(sid)
    aid = p.get("agent_id")
    aid = str(aid) if aid else None
    # TaskCreated/Completed carry agent_id meaning "task owner", treat the same.
    key = agent_key(sid, aid)
    parent = sid if aid else None

    with tx(conn):
        # The process that fired it rides along in the stored payload (not in the dedupe key): who said what stays
        # provable later, and the MCP server finds its OpenCode caller by it (find_running_call).
        stored = {**p, "_fired_by": ctx["fired_by"]} if ctx.get("fired_by") else p
        if not insert_event(conn, ts=ts, agent=key, session_id=sid, event_type=ev, source="hook",
                            summary=_summarize(ev, p), payload=stored, dedupe=dedupe_key("hook", ev, p, ts),
                            tool_use_id=p.get("tool_use_id")):
            return key  # duplicate
        ensure_agent(conn, sid, sid, ts, project_path=p.get("cwd"))
        if aid:
            ensure_agent(conn, key, sid, ts, agent_id=aid, agent_type=p.get("agent_type"),
                         parent_key=parent, project_path=p.get("cwd"))

        common: dict[str, Any] = {"last_activity_at": ts, "last_hook_at": ts}
        if p.get("transcript_path") and not aid:
            common["transcript_path"] = p["transcript_path"]
        if p.get("permission_mode"):
            common["permission_mode"] = p["permission_mode"]
        if p.get("session_title") and not aid:
            common["title"] = one_line(p["session_title"], 120)
        # opencode's plugin was unloaded: the server unloads an instance idle for about an hour while its tab runs on,
        # and opencode exiting looks the same. Not an end: the session stays, idle, with its pid and pane; a dead pid
        # shows it gone (view.pid_alive), and its next event loads the plugin again. Without a pid (headless) nothing
        # would show it gone, so there it ends.
        unloaded = (ev == "SessionEnd" and bool(ctx.get("opencode")) and p.get("reason") == "unloaded" and not aid
                    and bool((get_agent(conn, key) or {"pid": None})["pid"]))
        how = opid = opane = None
        if ctx.get("opencode") and not ctx.get("codex") and not aid:
            how, opid, opane = opencode_owner(ctx)
            if ev == "SessionEnd" and not _ends_here(get_agent(conn, key), how, ctx, p):
                return key   # another tab's session, seen from this server: it ends with its own tab
            if how in ("resolved", "foreign"):
                ctx["owner_pane"] = opane   # hook.py builds OpenCode's session context for the owner's pane
        if not aid and not unloaded:
            if how == "foreign":
                # shown by several other tabs, or tmux unknown and the plugin said "elsewhere": all stays, unless the
                # session was deleted (_ends_here)
                if ev == "SessionEnd":
                    common.update(pid=None, tmux_pane=None)
            elif how == "resolved":
                # Another tab's session, run on this server: it keeps (or gets) the pane that shows it. No eviction:
                # that pane's own events do that.
                if ev == "SessionEnd":   # only "deleted" gets here (_ends_here): gone, it lets go of its pane
                    common.update(pid=None, tmux_pane=None)
                else:
                    row0 = get_agent(conn, key)
                    keep = row0["pid"] if row0 and row0["tmux_pane"] == opane else None
                    common.update(pid=opid or keep, tmux_pane=opane)
            elif ctx.get("codex") or ctx.get("opencode"):
                pid = ctx.get("pid") if ev != "SessionEnd" else None
                if pid and how != "adopted":
                    # A terminal can be reused for a new thread (opencode: /new, or picking another session).
                    # Keep controls on its latest one. OpenCode: only from the pane that shows this session (or
                    # none at all): an "adopted" one must not take the pane from the session shown there.
                    conn.execute("UPDATE agents SET pid=NULL, tmux_pane=NULL WHERE pid=? AND key!=?", (pid, sid))
                if pid or not ctx.get("opencode") or ev == "SessionEnd":
                    common.update(pid=pid, tmux_pane=ctx.get("tmux_pane") if pid else None)
                # else an opencode event without a terminal (a headless `opencode run -s` of this session): the
                # tab's known pid and pane stay
            else:
                for field in ("pid", "tmux_pane"):
                    if ctx.get(field):
                        common[field] = ctx[field]
            if ctx.get("git_branch"):
                common["git_branch"] = ctx["git_branch"]
            parent_session = ctx.get("delegated_by")
            if parent_session and parent_session != sid and not conn.execute(
                    "SELECT delegated_by FROM agents WHERE key=?", (sid,)).fetchone()["delegated_by"]:
                common["delegated_by"] = str(parent_session)[:200]   # first seen wins
        if p.get("cwd"):
            common["project_path"] = p["cwd"]

        row = get_agent(conn, key)
        reopen = {"ended_at": None, "end_reason": None} if row and row["ended_at"] and ev not in ("SessionEnd", "SubagentStop") else {}

        f: dict[str, Any] = {}
        if ev == "SessionStart":
            f = {"status": "idle" if p.get("source") in ("resume", "clear", "compact") else "starting",
                 "ended_at": None, "end_reason": None}
            if ctx.get("codex") and p.get("source") == "compact" and row:
                f["status"] = row["status"]
            if p.get("model"):
                f["model"] = p["model"] if isinstance(p["model"], str) else json.dumps(p["model"])
        elif ev == "UserPromptSubmit":
            f = {"status": "working", "observed_wait": None}
            prompt = str(p.get("prompt") or "")
            # also fires for subagent hand-backs, task notifications and other sessions' messages
            if prompt and not prompt.lstrip().startswith(SYNTHETIC_PROMPT_PREFIXES):
                f["last_prompt"] = clip(prompt, 1000)
                f["waiting_for"] = None  # the user answered; what the agent waited for is stale
                if row is None or not row["first_prompt"]:
                    f["first_prompt"] = clip(prompt, 300)
                if not aid and SIDE_PLAN_OFF.match(prompt):
                    f["side_plan"] = "off"   # no plan pane for plan mode in this session any more
        elif ev == "PreToolUse":
            f = {"status": "working", "last_tool": short_tool(p.get("tool_name")),
                 "last_tool_detail": tool_detail(p.get("tool_name"), p.get("tool_input")),
                 "last_tool_at": ts, "observed_wait": None}
        elif ev == "PostToolUse":
            f = {"status": "working", "last_tool": short_tool(p.get("tool_name")), "last_tool_ok_at": ts,
                 "tool_calls": (row["tool_calls"] if row else 0) + 1, "observed_wait": None}
            if aid and p.get("tool_name") == HANDBACK_TOOL:
                # Subagents now return their result through this tool, and SubagentStop does not
                # always follow; without this the row stays "working" and goes stale forever.
                # A later SubagentStop (background tasks it still owns) or new activity reopens it.
                ti = p.get("tool_input")
                msg = ti.get("message") if isinstance(ti, dict) else None
                f.update(status="completed", ended_at=ts, end_reason="handed_back", background=None,
                         **({"last_message": clip(msg, 1500)} if msg else {}))
            steps = plan.from_tool(p.get("tool_name"), p.get("tool_input"))
            if steps is None:   # an approved plan from plan mode: its steps, to do, until a TodoWrite takes over
                steps = plan.from_exit_plan(p.get("tool_name"), p.get("tool_input"), p.get("tool_response"))
            if steps is not None and plan.planning_on(conn, key):
                try:
                    plan.set_plan(conn, key, steps, p.get("tool_name"), ts)
                    if p.get("tool_name") == plan.EXIT_PLAN_TOOL and ctx is not None and steps:
                        ctx["approved_steps"] = [s["title"] for s in plan.parse_steps(steps)]
                except ValueError:
                    pass
            path = _changed_path(p.get("tool_name"), p.get("tool_input"))
            if path:
                conn.execute(
                    "INSERT INTO files_changed(agent_key, path, tool, edits, first_at, last_at) VALUES (?,?,?,1,?,?)"
                    " ON CONFLICT(agent_key, path) DO UPDATE SET edits=edits+1, last_at=excluded.last_at,"
                    " tool=excluded.tool", (key, path, p.get("tool_name"), ts, ts))
        elif ev == "PostToolUseFailure":
            f = {"status": "working", "last_tool": short_tool(p.get("tool_name")),
                 "last_tool_error": one_line(p.get("error"), 300),
                 "tool_calls": (row["tool_calls"] if row else 0) + 1,
                 "tool_failures": (row["tool_failures"] if row else 0) + 1}
        elif ev in ("Stop", "Interrupt"):
            pairs = attribute_tasks(conn, sid, p.get("background_tasks"))
            mine = [t for t, owner in pairs if owner in (None, sid)]
            f = {"status": "idle", "observed_wait": "user (interrupted)" if ev == "Interrupt" else "user (turn finished)",
                 "background": json.dumps(mine) if mine else None}
            if ev == "Stop":
                f["last_message"] = clip(p.get("last_assistant_message"), 1500)
            if not aid:
                _settle_children(conn, sid, pairs, ts)
        elif ev == "PermissionRequest":
            detail = tool_detail(p.get("tool_name"), p.get("tool_input")) or p.get("tool_name") or "tool"
            f = {"status": "waiting", "observed_wait": f"permission: {detail}"}
        elif ev == "Notification":
            nt = p.get("notification_type") or ""
            msg = one_line(p.get("message"), 200)
            if nt in ("permission_prompt", "elicitation_dialog"):
                f = {"status": "waiting", "observed_wait": f"{'permission' if nt == 'permission_prompt' else 'input'}: {msg}"}
            elif nt == "idle_prompt":
                f = {"status": "idle", "observed_wait": "user (idle)"}
            elif nt == "subagent_permission":   # opencode: a subagent's prompt blocks the whole session
                f = {"status": "waiting", "observed_wait": f"permission (subagent): {msg}"}
            elif nt in ("permission_answered", "question_answered"):   # ... and it was answered in the TUI
                f = {"status": "working", "observed_wait": None}
        elif ev == "SubagentStart":
            pass  # ensure_agent above created it as working
        elif ev == "SubagentStop":
            # SubagentStop fires on hand-back; the subagent may still be waiting on background work it
            # started (Claude shows "waiting on N shells"). Keep it as background while it owns tasks.
            msg = clip(p.get("last_assistant_message"), 1500)
            owned = [t for t, owner in attribute_tasks(conn, sid, p.get("background_tasks")) if owner == key]
            if owned:
                f = {"status": "background", "ended_at": None, "end_reason": "handed_back", "last_message": msg,
                     "background": json.dumps(owned)}
            else:
                f = {"status": "completed", "ended_at": ts, "end_reason": "subagent_stop", "last_message": msg,
                     "background": None}
        elif unloaded:
            f = {"status": "idle", "background": None}   # see above: not an end
        elif ev == "SessionEnd":
            f = {"status": "completed", "ended_at": ts, "end_reason": p.get("reason") or "other",
                 "observed_wait": None, "background": None}
        elif ev == "TaskCreated":
            conn.execute(
                "INSERT INTO tasks(agent_key, ext_id, title, status, outcome, source, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (key, p.get("task_id"), one_line(p.get("task_subject") or "task", 300), "open",
                 None, "hook", ts))
        elif ev == "TaskCompleted":
            cur = conn.execute(
                "UPDATE tasks SET status='completed', completed_at=? WHERE agent_key=? AND ext_id=? AND status='open'",
                (ts, key, p.get("task_id")))
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO tasks(agent_key, ext_id, title, status, source, created_at, completed_at)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (key, p.get("task_id"), one_line(p.get("task_subject") or "task", 300), "completed", "hook", ts, ts))

        if _entered_plan_mode(p, ctx, row, aid) and "side_plan" not in f:
            f["side_plan"] = "opened"
            ctx["open_plan_pane"] = ctx["tmux_pane"]

        # SubagentStart/Stop arrive with the parent's session_id and the child's agent_id;
        # the parent must not inherit the child's terminal state.
        update_agent(conn, key, **{**common, **reopen, **f})
        if not aid:
            prompt = str(p.get("prompt") or "")
            detail = tool_detail(p.get("tool_name"), p.get("tool_input")) if ev == "PermissionRequest" else None
            try:   # notifications must never cost the event itself
                inbox.on_hook(conn, key, ev, p, ts, detail=detail,
                              real_prompt=bool(prompt) and not prompt.lstrip().startswith(SYNTHETIC_PROMPT_PREFIXES))
            except sqlite3.Error:
                logging.getLogger("agent_tower.store").exception("notifications failed for %s %s", key, ev)
        if aid:
            # child activity counts as (indirect) parent activity
            update_agent(conn, sid, last_activity_at=ts)
    return key


def _entered_plan_mode(p: dict, ctx: dict, row: sqlite3.Row | None, aid: str | None) -> bool:
    """A Claude Code session in tmux whose permission mode turned to `plan` with this event (no hook fires on
    `/plan` or Shift+Tab, so the first event after it tells), and whose pane was never opened for it nor turned off."""
    if aid or ctx.get("codex") or not ctx.get("tmux_pane") or not ctx.get("plan_mode_pane"):
        return False
    if p.get("permission_mode") != "plan":
        return False
    return not (row and (row["permission_mode"] == "plan" or row["side_plan"]))


def _summarize(ev: str, p: dict) -> str:
    if ev in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        d = tool_detail(p.get("tool_name"), p.get("tool_input")) or ""
        s = f"{short_tool(p.get('tool_name'))}: {d}"
        if ev == "PostToolUseFailure":
            s += f"  × {one_line(p.get('error'), 120)}"
        return s
    if ev == "UserPromptSubmit":
        return f"prompt: {p.get('prompt')}"
    if ev == "SessionStart":
        return f"source={p.get('source')}"
    if ev == "SessionEnd":
        return f"reason={p.get('reason')}"
    if ev == "Notification":
        return f"{p.get('notification_type')}: {p.get('message')}"
    if ev in ("SubagentStart", "SubagentStop"):
        return f"{p.get('agent_type')} {p.get('agent_id')}"
    if ev in ("TaskCreated", "TaskCompleted"):
        return f"{p.get('task_subject')}"
    if ev in ("PreCompact", "PostCompact"):
        return f"trigger={p.get('trigger')}"
    if ev == "Stop":
        return f"{one_line(p.get('last_assistant_message'), 200) or ''}"
    return ev


# ------------------------------------------------------------------ MCP ----

def _mcp_event(conn, key: str, ev: str, summary: str, payload: dict, ts: float) -> None:
    row = get_agent(conn, key)
    insert_event(conn, ts=ts, agent=key, session_id=row["session_id"] if row else None,
                 event_type=ev, source="mcp", summary=summary, payload=payload)
    update_agent(conn, key, last_report_at=ts, last_activity_at=ts)


def ensure_known(conn, key: str, ts: float) -> None:
    """MCP call for a session the hooks have not seen yet (e.g. started before install)."""
    if "/" in key:
        sid, aid = key.split("/", 1)
        ensure_agent(conn, sid, sid, ts)
        ensure_agent(conn, key, sid, ts, agent_id=aid, parent_key=sid)
    else:
        ensure_agent(conn, key, key, ts)


def register(conn, key: str, objective: str, success_criteria: str | None = None,
             parent_key: str | None = None, ts: float | None = None) -> dict:
    ts = now() if ts is None else ts
    objective = clip(objective)
    with tx(conn):
        ensure_known(conn, key, ts)
        existing = conn.execute("SELECT * FROM objectives WHERE agent_key=?", (key,)).fetchone()
        if parent_key and _valid_parent(conn, key, parent_key):
            update_agent(conn, key, parent_key=parent_key)
        if existing:
            # original objective is immutable; a different text becomes a revision
            if objective != existing["current"]:
                _revise(conn, key, objective, "re-registered with different objective", ts)
            if success_criteria:
                conn.execute("UPDATE objectives SET success_criteria=?, updated_at=? WHERE agent_key=?",
                             (clip(success_criteria), ts, key))
            _mcp_event(conn, key, "agent_register", "re-register (original kept)", {"objective": objective}, ts)
            return {"registered": False, "original_objective": existing["original"],
                    "note": "original objective already registered and is immutable",
                    "planning": plan.planning_on(conn, key)}
        conn.execute(
            "INSERT INTO objectives(agent_key, original, current, success_criteria, parent_agent_key, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (key, objective, objective, clip(success_criteria), parent_key, ts, ts))
        conn.execute("INSERT INTO objective_revisions(agent_key, objective, reason, at) VALUES (?,?,?,?)",
                     (key, objective, "original", ts))
        _mcp_event(conn, key, "agent_register", f"objective: {objective}",
                   {"objective": objective, "success_criteria": success_criteria, "parent": parent_key}, ts)
        planning = plan.planning_on(conn, key)
    return {"registered": True, "original_objective": objective, "planning": planning}


def _valid_parent(conn, key: str, parent_key: str) -> bool:
    """Reject self-parenting and cycles (agents do get their keys backwards)."""
    if parent_key == key or parent_key.startswith(key + "/"):
        return False
    a = get_agent(conn, key)
    if a and a["kind"] == "session" and "/" in parent_key:
        return False  # a top-level session cannot be the child of a subagent
    seen, cur = {key}, parent_key
    while cur:
        if cur in seen:
            return False
        seen.add(cur)
        row = get_agent(conn, cur)
        cur = row["parent_key"] if row else None
    return True


def resolve_tool_use(conn, tool_use_id: str) -> str | None:
    r = conn.execute("SELECT agent_key FROM events WHERE tool_use_id=? AND event_type='PreToolUse' LIMIT 1",
                     (tool_use_id,)).fetchone()
    return r["agent_key"] if r else None


def _revise(conn, key: str, objective: str, reason: str | None, ts: float) -> None:
    conn.execute("UPDATE objectives SET current=?, updated_at=? WHERE agent_key=?", (objective, ts, key))
    conn.execute("INSERT INTO objective_revisions(agent_key, objective, reason, at) VALUES (?,?,?,?)",
                 (key, objective, clip(reason, 500), ts))


def status_update(conn, key: str, *, status: str | None = None, current_task: str | None = None,
                  next_action: str | None = None, waiting_for: str | None = None,
                  progress_summary: str | None = None, objective_change: str | None = None,
                  objective_change_reason: str | None = None, plan_steps: Any = None,
                  ts: float | None = None) -> dict:
    ts = now() if ts is None else ts
    if status and status not in REPORTED_STATUSES:
        raise ValueError(f"status must be one of {REPORTED_STATUSES}")
    if plan_steps is not None:
        plan.parse_steps(plan_steps)   # a malformed plan fails the call before anything is written
    with tx(conn):
        ensure_known(conn, key, ts)
        f: dict[str, Any] = {}
        if status:
            f["reported_status"] = status
        if current_task is not None:
            f["current_task"] = clip(current_task, 500)
        if next_action is not None:
            f["next_action"] = clip(next_action, 500)
        if waiting_for is not None:
            f["waiting_for"] = clip(waiting_for, 500) or None
        if progress_summary is not None:
            f["progress_summary"] = clip(progress_summary, 1500)
        parts = [f"{k}={one_line(v, 60)}" for k, v in f.items()]
        f["last_update"] = one_line("; ".join(parts), 500)
        update_agent(conn, key, **f)
        if objective_change:
            if conn.execute("SELECT 1 FROM objectives WHERE agent_key=?", (key,)).fetchone():
                _revise(conn, key, clip(objective_change), objective_change_reason, ts)
            else:
                conn.execute(
                    "INSERT INTO objectives(agent_key, original, current, created_at, updated_at) VALUES (?,?,?,?,?)",
                    (key, clip(objective_change), clip(objective_change), ts, ts))
        planning = plan_steps is None or plan.planning_on(conn, key)
        if plan_steps is not None and planning:
            steps = plan.set_plan(conn, key, plan_steps, "agent_status_update", ts)
            parts.append(f"plan={sum(s['status'] == 'done' for s in steps)}/"
                         f"{sum(s['status'] != 'dropped' for s in steps)}")
        elif plan_steps is not None:
            parts.append("plan not kept (planning off)")
        _mcp_event(conn, key, "agent_status_update", "; ".join(parts),
                   {k: v for k, v in dict(status=status, current_task=current_task, next_action=next_action,
                                          waiting_for=waiting_for, progress_summary=progress_summary,
                                          objective_change=objective_change, plan=plan_steps).items()
                    if v is not None}, ts)
    return {"ok": True} if planning else {"ok": True, "plan": plan.OFF_NOTE}


def task_complete(conn, key: str, task: str, outcome: str | None = None, success: bool = True,
                  ts: float | None = None) -> dict:
    ts = now() if ts is None else ts
    with tx(conn):
        ensure_known(conn, key, ts)
        conn.execute(
            "INSERT INTO tasks(agent_key, title, status, outcome, source, created_at, completed_at) VALUES (?,?,?,?,?,?,?)",
            (key, clip(task, 500), "completed" if success else "failed", clip(outcome, 1500), "mcp", ts, ts))
        _mcp_event(conn, key, "agent_task_complete", f"{'✓' if success else '×'} {task}",
                   {"task": task, "outcome": outcome, "success": success}, ts)
    return {"ok": True}


def add_blocker(conn, key: str, description: str, ts: float | None = None) -> dict:
    ts = now() if ts is None else ts
    with tx(conn):
        ensure_known(conn, key, ts)
        cur = conn.execute("INSERT INTO blockers(agent_key, description, created_at) VALUES (?,?,?)",
                           (key, clip(description, 1000), ts))
        update_agent(conn, key, reported_status="blocked")
        _mcp_event(conn, key, "agent_add_blocker", description, {"description": description}, ts)
    return {"ok": True, "blocker_id": cur.lastrowid}


def resume(conn, key: str, note: str | None = None, ts: float | None = None) -> dict:
    ts = now() if ts is None else ts
    with tx(conn):
        ensure_known(conn, key, ts)
        n = conn.execute("UPDATE blockers SET resolved_at=?, resolution=? WHERE agent_key=? AND resolved_at IS NULL",
                         (ts, clip(note, 500), key)).rowcount
        update_agent(conn, key, reported_status="working", waiting_for=None)
        _mcp_event(conn, key, "agent_resume", note or "resumed", {"note": note, "resolved_blockers": n}, ts)
    return {"ok": True, "resolved_blockers": n}


def get_context(conn, key: str) -> dict:
    a = get_agent(conn, key)
    obj = conn.execute("SELECT * FROM objectives WHERE agent_key=?", (key,)).fetchone()
    parent_key = (a["parent_key"] if a else None) or (obj["parent_agent_key"] if obj else None)
    pobj = conn.execute("SELECT * FROM objectives WHERE agent_key=?", (parent_key,)).fetchone() if parent_key else None
    tasks = conn.execute("SELECT title, status, outcome FROM tasks WHERE agent_key=? ORDER BY id", (key,)).fetchall()
    blockers = conn.execute("SELECT id, description, created_at FROM blockers WHERE agent_key=? AND resolved_at IS NULL",
                            (key,)).fetchall()
    revs = conn.execute("SELECT objective, reason, at FROM objective_revisions WHERE agent_key=? ORDER BY id",
                        (key,)).fetchall()
    return {
        "agent_key": key,
        "known": a is not None,
        "original_objective": obj["original"] if obj else None,
        "current_objective": obj["current"] if obj else None,
        "success_criteria": obj["success_criteria"] if obj else None,
        "objective_revisions": [dict(r) for r in revs],
        "parent_key": parent_key,
        "parent_objective": pobj["current"] if pobj else None,
        "state": {k: a[k] for k in ("reported_status", "current_task", "next_action", "waiting_for",
                                    "progress_summary", "status")} if a else None,
        "outstanding_tasks": [dict(t) for t in tasks if t["status"] == "open"],
        "completed_tasks": [dict(t) for t in tasks if t["status"] != "open"][-20:],
        "open_blockers": [dict(b) for b in blockers],
    }


def get_children(conn, key: str) -> list[dict]:
    rows = conn.execute(
        "SELECT a.key, a.agent_type, a.status, a.reported_status, a.current_task, a.started_at, a.ended_at,"
        " o.current AS objective FROM agents a LEFT JOIN objectives o ON o.agent_key=a.key"
        " WHERE a.parent_key=? ORDER BY a.started_at", (key,)).fetchall()
    return [dict(r) for r in rows]


def adopt_process(conn, key: str, pid: int | None, tmux_pane: str | None) -> bool:
    """Give a hook-less session (seen only through MCP calls) the MCP server's claude pid and tmux pane,
    so the dashboard can tell whether it is alive and kill it. Only fills empty fields, only for
    top-level sessions, and never takes a pid that another session already holds."""
    a = get_agent(conn, key)
    if not pid or not a or a["kind"] != "session" or a["pid"]:
        return False
    if conn.execute("SELECT 1 FROM agents WHERE pid=? AND key!=?", (pid, key)).fetchone():
        return False
    with tx(conn):
        update_agent(conn, key, pid=pid, **({"tmux_pane": tmux_pane} if tmux_pane and not a["tmux_pane"] else {}))
    return True


RUNNING_CALL_S = 120   # how far back an OpenCode MCP caller's PreToolUse may be


def find_running_call(conn, server_pid: int, tool_name: str | None, now: float | None = None) -> str | None:
    """The agent (session or subagent) whose call of one of the Tower's MCP tools runs right now on the OpenCode
    server `server_pid`: its PreToolUse was fired by that server (`_fired_by`, ingest_hook) and has no PostToolUse yet.
    `tool_name` (Claude's name, mcp__agent-tower__<tool>) narrows it when known. Newest first. OpenCode sends no call
    id to MCP servers, so two sessions on one server calling the same Tower tool at the same moment stay ambiguous."""
    now = time.time() if now is None else now
    rows = conn.execute(
        "SELECT agent_key, tool_use_id FROM events WHERE ts>=? AND event_type='PreToolUse'"
        " AND json_extract(payload, '$._fired_by.pid')=?"
        " AND json_extract(payload, '$.tool_name') LIKE 'mcp\\_\\_agent-tower\\_\\_%' ESCAPE '\\'"
        " AND (? IS NULL OR json_extract(payload, '$.tool_name')=?) ORDER BY id DESC LIMIT 20",
        (now - RUNNING_CALL_S, server_pid, tool_name, tool_name)).fetchall()
    for r in rows:
        if r["tool_use_id"] and conn.execute(
                "SELECT 1 FROM events WHERE tool_use_id=? AND event_type IN ('PostToolUse','PostToolUseFailure')"
                " LIMIT 1", (r["tool_use_id"],)).fetchone():
            continue   # that call is over
        return r["agent_key"]
    return None


def find_session_by_pid(conn, pid: int) -> str | None:
    r = conn.execute("SELECT key FROM agents WHERE pid=? AND kind='session' ORDER BY last_hook_at DESC LIMIT 1",
                     (pid,)).fetchone()
    return r["key"] if r else None


def context_block(conn, key: str, *, explicit_key: bool = False) -> str:
    """Text injected into the agent's context on SessionStart/SubagentStart (incl. after compaction)."""
    c = get_context(conn, key)
    if explicit_key:
        lines = [f"[agent-tower] Pass agent_key=`{key}` to agent-tower MCP tools. "
                 "Register your objective once, report blockers as they arise, and use agent_status_update "
                 "to report your current task and next action before ending a turn. "
                 f"If MCP is unavailable, run agent-tower register or update with --session `{key}`."]
    else:
        lines = [f"[agent-tower] Supervisor key `{key}` (agent-tower MCP tools identify you automatically;"
                 " agent_key is optional)."]
    if c["original_objective"]:
        lines.append(f"Original objective (immutable): {c['original_objective']}")
        if c["current_objective"] != c["original_objective"]:
            lines.append(f"Current objective: {c['current_objective']}")
        st = c["state"] or {}
        if st.get("current_task"):
            lines.append(f"Last reported task: {st['current_task']}")
        if st.get("next_action"):
            lines.append(f"Last reported next action: {st['next_action']}")
        if c["open_blockers"]:
            lines.append("Open blockers: " + "; ".join(b["description"] for b in c["open_blockers"]))
    else:
        lines.append("No objective registered yet: call agent_register once you know the user's goal.")
    return "\n".join(lines)


def turn_reminder(conn, key: str) -> str:
    """One line injected at the start of every user turn (keeps the objective in view cheaply)."""
    o = conn.execute("SELECT original, current FROM objectives WHERE agent_key=?", (key,)).fetchone()
    if not o:
        return "[agent-tower] No objective registered for this session yet: call agent_register once the goal is clear."
    a = get_agent(conn, key)
    s = f"[agent-tower] Original objective: {one_line(o['original'], 200)}"
    if o["current"] != o["original"]:
        s += f" | current: {one_line(o['current'], 160)}"
    if a and a["current_task"]:
        s += f" | last reported task: {one_line(a['current_task'], 120)}"
    return s


REPORT_EVENTS = ("agent_status_update", "agent_register", "agent_task_complete", "agent_add_blocker",
                 "agent_resume", "run_progress")


def missing_update(conn, key: str, payload: dict, mode: str = "work", min_tools: int = 1,
                   min_s: int = 120) -> str | None:
    """At a main-session Stop: the reason to make Claude report before stopping, or None.

    Only for turns started by a real user prompt, only once per turn (stop_hook_active), and only
    when no report (MCP or CLI) arrived since that prompt."""
    if mode == "off" or payload.get("stop_hook_active") or payload.get("agent_id"):
        return None
    turn = None
    for e in conn.execute("SELECT ts, summary FROM events WHERE agent_key=? AND event_type='UserPromptSubmit'"
                          " ORDER BY id DESC LIMIT 20", (key,)):
        text = (e["summary"] or "").removeprefix("prompt: ").lstrip()
        if not text.startswith(SYNTHETIC_PROMPT_PREFIXES):
            turn = e["ts"]
            break
        if turn is None:
            return None  # the latest turn was a wake-up (task notification / hand-back), not the user
    if turn is None:
        return None
    q = ",".join("?" * len(REPORT_EVENTS))
    if conn.execute(f"SELECT 1 FROM events WHERE agent_key=? AND ts>=? AND event_type IN ({q}) LIMIT 1",
                    (key, turn, *REPORT_EVENTS)).fetchone():
        return None
    if mode == "work":
        tools = conn.execute("SELECT count(*) FROM events WHERE agent_key=? AND ts>=? AND event_type='PreToolUse'",
                             (key, turn)).fetchone()[0]
        if tools < min_tools and now() - turn < min_s:
            return None
    registered = conn.execute("SELECT 1 FROM objectives WHERE agent_key=?", (key,)).fetchone()
    call = "agent_status_update(status, current_task, next_action, waiting_for)"
    cli = "agent-tower update --status .. --task '..' --next '..'"
    if not registered:
        call = "agent_register(objective) then " + call
        cli = "agent-tower register '<objective>' then " + cli
    return (f"[agent-tower] No status report this turn. Call {call} once, then stop "
            f"without repeating your answer. (No agent-tower MCP tools? Run: {cli})")
