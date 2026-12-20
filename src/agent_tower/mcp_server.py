"""`agent-tower mcp` — stdio MCP server for Claude Code and Codex.

Identity: Claude Code spawns this server as a child of the session's `claude`
process, and hooks record that pid, so the default `agent_key` is the most
recent session seen with our parent pid. Subagents share the process, so they
must pass the `agent_key` given to them in their injected context.
Codex callers pass their hook-provided `agent_key` to identify the thread.
opencode starts this server from its own process too, and the Tower's opencode plugin records that pid, so the
same default applies to opencode sessions.
"""
from __future__ import annotations

import logging
import os
import time
from contextlib import closing

from mcp.server.mcpserver import Context, MCPServer

from . import db, push, runs, store
from .config import load_config, setup_logging
from .hook import claude_pid

cfg = load_config()
setup_logging(cfg)
mcp = MCPServer("agent-tower", instructions=(
    "Supervisor for Claude Code and Codex sessions. Register your objective once with agent_register, "
    "keep current_task/next_action fresh with agent_status_update, report blockers and resumptions. "
    "Codex callers and subagents pass the key from their [agent-tower] context. "
    "For Claude Code main sessions, agent_key defaults to the calling session."
))

_PID: int | None = claude_pid() or os.getppid()
log = logging.getLogger("agent_tower.mcp")


def _conn():
    return closing(db.connect(cfg.db))


def _tool_use_id(ctx: Context | None) -> str | None:
    try:
        meta = ctx.request_context.meta or {}
        return meta.get("claudecode/toolUseId") if isinstance(meta, dict) else getattr(meta, "claudecode/toolUseId", None)
    except Exception:
        return None


def _key(conn, agent_key: str | None, ctx: Context | None = None) -> str:
    """Caller identity, most reliable first:
    1. the PreToolUse hook event with the same tool_use_id (exact: session or subagent)
    2. agent_key passed by the agent
    3. the latest session seen with our parent claude pid
    """
    tuid = _tool_use_id(ctx) if _PID is not None else None
    if tuid:
        for _ in range(15):  # the sync hook normally commits before we are called
            k = store.resolve_tool_use(conn, tuid)
            if k:
                if agent_key and agent_key != k:
                    log.info("caller %s claimed agent_key %s; using hook identity", k, agent_key)
                return k
            time.sleep(0.1)
    if agent_key:
        return agent_key
    k = store.find_session_by_pid(conn, _PID) if _PID is not None else None
    if not k:
        raise ValueError("Pass the agent_key from your [agent-tower] hook context or your session ID.")
    return k


def _adopt(conn, k: str) -> None:
    """Sessions with no hook events (claude -p, hooks off) get our claude pid so they can be watched and killed."""
    if _PID is None:
        return
    try:
        store.adopt_process(conn, k, claude_pid(), os.environ.get("TMUX_PANE"))
    except Exception:
        log.exception("adopt_process failed for %s", k)


@mcp.tool()
def agent_register(ctx: Context, objective: str, success_criteria: str | None = None,
                   parent_agent_key: str | None = None, agent_key: str | None = None) -> dict:
    """Register the original objective (immutable once set) and success criteria for this session or subagent."""
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        out = {"agent_key": k, **store.register(conn, k, objective, success_criteria, parent_agent_key)}
        _adopt(conn, k)
        return out


@mcp.tool()
def agent_status_update(ctx: Context, status: str | None = None, current_task: str | None = None,
                        next_action: str | None = None, waiting_for: str | None = None,
                        progress_summary: str | None = None, objective_change: str | None = None,
                        objective_change_reason: str | None = None, plan: list[dict | str] | None = None,
                        agent_key: str | None = None) -> dict:
    """Update self-reported state. status: starting|working|waiting|blocked|reviewing|completed|failed|unknown.
    Use objective_change (+reason) to explicitly revise the current objective; the original is never replaced.
    Pass waiting_for="" to clear it.
    plan: optional, your whole step list for work with 3+ steps, sent when it changes:
    [{"step": "Deploy to test5", "status": "done|now|todo|blocked"}]. Omit to keep it; [] clears it."""
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        before = (store.get_agent(conn, k) or {"reported_status": None})["reported_status"]
        out = {"agent_key": k, **store.status_update(
            conn, k, status=status, current_task=current_task, next_action=next_action, waiting_for=waiting_for,
            progress_summary=progress_summary, objective_change=objective_change,
            objective_change_reason=objective_change_reason, plan_steps=plan)}
        _adopt(conn, k)
        if status in ("blocked", "failed") and before != status:   # once per change, not on every report
            _ping(conn, k, "blocked", f"{status.capitalize()}: {waiting_for or current_task or progress_summary or ''}")
        return out


@mcp.tool()
def agent_task_complete(ctx: Context, task: str, outcome: str | None = None, success: bool = True,
                        agent_key: str | None = None) -> dict:
    """Record a completed (or failed, success=false) piece of work and its outcome."""
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        return {"agent_key": k, **store.task_complete(conn, k, task, outcome, success)}


@mcp.tool()
def agent_get_context(ctx: Context, agent_key: str | None = None) -> dict:
    """Original + current objective, parent objective, current state, outstanding tasks and open blockers."""
    with _conn() as conn:
        return store.get_context(conn, _key(conn, agent_key, ctx))


@mcp.tool()
def agent_get_children(ctx: Context, agent_key: str | None = None) -> list[dict]:
    """Subagents belonging to this session, with their objectives and status."""
    with _conn() as conn:
        return store.get_children(conn, _key(conn, agent_key, ctx))


@mcp.tool()
def agent_add_blocker(ctx: Context, description: str, agent_key: str | None = None) -> dict:
    """Explicitly report a blocker (shows the agent as blocked until agent_resume)."""
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        out = {"agent_key": k, **store.add_blocker(conn, k, description)}
        _ping(conn, k, "blocked", f"Blocked: {description}")
        return out


@mcp.tool()
def agent_resume(ctx: Context, note: str | None = None, agent_key: str | None = None) -> dict:
    """Report resumption after waiting or being blocked; resolves open blockers."""
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        return {"agent_key": k, **store.resume(conn, k, note)}


@mcp.tool()
def run_progress(ctx: Context, run_id: str, epoch: int | None = None, total_epochs: int | None = None,
                 metrics: dict[str, float] | None = None, status: str | None = None, name: str | None = None,
                 step: int | None = None, primary_metric: str | None = None, higher_is_better: bool | None = None,
                 target: float | None = None, link: str | None = None, note: str | None = None,
                 agent_key: str | None = None) -> dict:
    """Report progress of a training run (e.g. a SageMaker/MLflow job you launched or are watching).
    Call once per check with the latest epoch and metrics, e.g.
    run_progress(run_id="M12", epoch=3, total_epochs=20, metrics={"val_ndcg10": 0.212, "loss": 1.83},
                 primary_metric="val_ndcg10", target=0.210, link="<job or mlflow url>").
    status: running | finished | failed | stopped (set when the run ends; note= says why).
    Only send numbers you actually read from logs; never estimate."""
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        prev = conn.execute("SELECT status FROM runs WHERE run_id=?", (store.clip(run_id, 200),)).fetchone()
        out = runs.report(conn, run_id, reporter=k, name=name, epoch=epoch, total_epochs=total_epochs, step=step,
                           metrics=metrics, status=status, primary_metric=primary_metric,
                           higher_is_better=higher_is_better, target=target, link=link, note=note)
        if status in ("finished", "failed", "stopped") and (prev is None or prev["status"] != status):
            shown = ", ".join(f"{m} {v:.4g}" for m, v in list((metrics or {}).items())[:3])
            _ping(conn, k, "run", f"Run {name or run_id} {status}" + (f": {shown}" if shown else "")
                  + (f" ({note})" if note else ""))
        return out


def _ping(conn, k: str, kind: str, detail: str) -> None:
    try:
        push.after_report(conn, runs._top_session(conn, k) or k, kind, detail)
    except Exception:
        log.exception("push trigger failed for %s", k)


def _session(conn, k: str) -> str:
    return runs._top_session(conn, k) or k


@mcp.tool()
def agent_set_tab(ctx: Context, name: str, agent_key: str | None = None) -> dict:
    """Name this session's browser tab and session title (2-5 words, e.g. "count-paper figures").

    Call it when the tab still has a placeholder name (claude, codex, a guess from the first prompt) or when
    your work moves to a different topic. Not every turn. The tab changes now; /rename is typed into your prompt
    once your turn ends. A tab the user named by hand keeps its name, and in a tab shared by several agents
    only your session title changes."""
    from . import tabs
    with _conn() as conn:
        k = _key(conn, agent_key, ctx)
        if "/" in k:
            return {"ok": False, "reason": "only the main session names its tab"}
        row = store.get_agent(conn, k)
        pane = (row["tmux_pane"] if row else None) or os.environ.get("TMUX_PANE")
        return tabs.set_tab(pane, name)


@mcp.tool()
def notify_user(ctx: Context, message: str, title: str | None = None, buttons: list[str] | None = None,
                agent_key: str | None = None) -> dict:
    """Send a push notification to the user's phone and browsers (the browser terminal's 🔔 devices).
    Use it when a condition the user asked to be pinged about is met (see the /pingme skill), e.g.
    notify_user(message="val_ndcg10 hit 0.214 at epoch 7 (target 0.21)"). Keep it to one short line; the
    title defaults to this session's tab name. Rate-limited per session; the result says if it was skipped.
    buttons: up to 2 short labels for a quick go/no-go, e.g. ["Launch arm B", "Stop"]. A tap arrives in this
    session as the user's next message: "[notification button] Launch arm B (on: "...")". Many devices show no
    buttons (iPhone, Safari), so the message must work without them; never offer one for something irreversible."""
    with _conn() as conn:
        k = _session(conn, _key(conn, agent_key, ctx))
        return push.notify(conn, cfg.home, message, title=title, session_key=k, kind="manual", buttons=buttons)


@mcp.tool()
def ask_user(ctx: Context, questions: list[dict | str], replace: bool = False, agent_key: str | None = None) -> dict:
    """Show the user a list of questions as a clickable panel beside this session's terminal (see the questions skill).
    Use it when you have two or more decisions for them, or when they ask for your open questions. It returns at once
    and blocks nothing: go on with work that doesn't depend on the answers, or end your turn. The answers arrive as the
    user's next message: "[answers #12] 1. Deploy window: tonight · 2. Fallback: you decide · 3. Alert: skipped".
    Each question: {"title": "Deploy window" (1-3 words, names it in the answers), "question": "When should it go out?",
    "why": one line the user needs to decide, "options": [{"label", "detail", "recommended": true}], "multi": false}.
    They can always type their own answer, skip, or leave it to you, so don't add such options; no options makes it a
    text question. Recommend at most one option (several with multi), and only if you mean it.
    Calling again while questions are open adds to them; replace=true starts over, with [] it withdraws them (do that
    when the user answered in the chat)."""
    from . import questions as q
    with _conn() as conn:
        return q.ask_for(conn, _session(conn, _key(conn, agent_key, ctx)), questions, replace=replace, push=push)


@mcp.tool()
def ping_rules(ctx: Context, on: list[str] | None = None, off: list[str] | None = None, delay_s: float | None = None,
               once: bool = False, hours: float | None = 24, note: str | None = None, everyone: bool = False,
               agent_key: str | None = None) -> dict:
    """Set, clear or list when this session pushes a notification to the user without being asked each time.
    kinds: input (a permission prompt or question still open after delay_s, default 30), done (turn finished and
    no reply within delay_s, default 60), blocked (blocker reported or status blocked/failed), run (a training
    run you report on ended). on=[...] sets rules, off=[...] removes them (off=["all"] removes every rule of
    this session), neither lists them. once: drop the rule after its first push. hours: expiry (None = never).
    everyone=true applies to every session instead of this one."""
    with _conn() as conn:
        k = "*" if everyone else _session(conn, _key(conn, agent_key, ctx))
        out: dict = {"session": k}
        if off:
            out.update(push.clear_rules(conn, k, off))
        if on:
            out.update(push.set_rules(conn, k, on, delay_s=delay_s, once=once, hours=hours, note=note))
        out["rules"] = push.list_rules(conn, None if everyone else k)
        out["devices"] = push.count_subscriptions(conn)
        if not out["devices"]:
            out["warning"] = "no device has notifications on yet: tab menu → 🔔 Notifications on this device"
        return out


@mcp.tool()
def cron_jobs(ctx: Context, action: str = "list", name: str | None = None, when: str | None = None,
              prompt: str | None = None, mode: str | None = None, folder: str | None = None,
              session: str | None = None, status: str | None = None, message: str | None = None,
              notes: str | None = None, model: str | None = None, summary: str | None = None,
              items: list[dict] | None = None, actions: list[dict] | None = None, digest: str | None = None,
              url: str | None = None, agent_key: str | None = None) -> dict:
    """Scheduled jobs of this tower (Tower control, the browser bar's logo tab), for "every morning do X".
    action: list | add | remove | pause | unpause | report | notes | redraft.
    A job watches items (a thread, a metric, a PR); an item may have actions (buttons); a click is a decision.
    report: at the END of every run: name (the job), status ok | warn | fail (how the run went), message (one line:
    the headline of where things stand, e.g. "2 threads wait on you, 1 new"), summary (a few lines on what this run did
    and found), notes (the handover for the next run, a fresh session that gets only these notes; they replace the old
    ones, up to 4000 characters) and items: the whole current picture, which replaces the old one. Each item:
    {"id": stable across runs (a thread's permalink or ts, a name: report it again under the same id), "title": one
    line, who or what first ("Jason: asks about the cube metrics"), "detail"?, "state": "waiting" (the user must act)
    | "info" | "watch" | "done", "group"? (a heading for info items, e.g. "Coming up"), "url"? (where the user sees it:
    the Slack thread's permalink), "actions"?: [...]}. An item without actions is just information. Actions, at most 4
    per item: [{"label": "Reply yes to Cristina", "kind": "do", "instruction": "In chat X reply to Cristina: '…'",
    "primary": true}, {"label": "Open the listing", "kind": "link", "url": "https://…"}, {"label": "Drop", "kind":
    "dismiss"}]. kind do: an agent carries out `instruction` (concrete: who, what, the exact message; it must work
    without asking), link: opens url, dismiss: drops the item (it stays dropped while it is the same). Optional
    "until" (ISO time: too late after it) and "yields" (what it produces for the user to inspect, e.g. "draft", "PR":
    whoever carries it out reports url= a link to it). A do action that yields a message carries "draft": the whole
    text, written now in the user's style, so they read and edit it before choosing; their click stages exactly that
    text. A click on do is the user's go for exactly that instruction; it is typed into your session if it is still
    open ("[action #N · job] You chose: …"), else the next run gets it. Every later run is told the items and the
    user's decisions; never ask again or contradict them. actions= (outside items): only the job's own actions about
    no single item (a dashboard). url: a link to what this run made or changed (the Slack thread holding a draft, a
    PR), shown on the choice it carried out. A report without items leaves the items as they are (e.g. a run that only
    carried out a choice). digest= is the old way (a text) and still works.
    redraft: when the user asks for a new version of a draft ("[redraft #N · job] … shorter"), answer with
    actions=[{"item": "<the item's id>", "id": "<the action's id>", "draft": "<the whole new text>"}]; stage nothing.
    add with actions=[{"type": "draft", "label": "Draft a reply", "kind": "do", "yields": "draft", "instruction":
    "<the fixed part, e.g. stage a Slack draft only, never send>", "hint": "<when to offer it>"}, …]: the job's action
    types; its runs then give an item's actions as {"type": "draft", "instruction": "<only the specifics>"}.
    e.g. cron_jobs(action="report", name="morning board", status="ok", message="2 cards stale", summary="…",
    notes="…", items=[{"id": "q1-plan", "title": "Q1 plan: no update for 9 days", "state": "waiting", "actions": […]},
    {"id": "hiring", "title": "Hiring: 4 days", "state": "watch"}]). A run's prompt names its job. warn and fail flag
    the Cron tab until an ok report.
    notes: set a job's handover notes by hand (notes="" clears them), e.g. to seed a new job with what it must know.
    add: name, when (cron in the tower's local time: "minute hour day-of-month month day-of-week", e.g.
    "0 8 * * 1-5"), prompt, optional model (opus, sonnet, haiku, fable or a model id; default: the user's default),
    and mode="open" (default: a fresh session in a new tab in `folder`, default ~, every run, started with the
    handover notes of the run before). mode="resume" with session="this" or a session id keeps one long session
    instead (typed into its tab once idle, or resumed in a new tab); prefer open. Adding an existing name replaces it.
    A run is skipped while the previous one still works; missed runs are not caught up. Every run costs tokens
    like a normal session: only add jobs the user asked for."""
    from . import cron
    if action == "list":
        return cron.listing(cfg.home, db_path=cfg.db)
    if not name:
        return {"ok": False, "error": "name is required"}
    if action == "add":
        if session == "this":
            with _conn() as conn:
                row = store.get_agent(conn, _session(conn, _key(conn, agent_key, ctx)))
            if row is None:
                return {"ok": False, "error": "the Tower does not know this session yet; pass its session id"}
            session = row["session_id"]
        return cron.add_job(name, when or "", prompt or "", mode=mode, folder=folder, session=session, model=model,
                            actions=actions or None)   # with add: the job's action types
    if action == "remove":
        return cron.remove_job(name, home=cfg.home)
    if action in ("pause", "unpause"):
        return cron.pause_job(name, action == "pause")
    if action == "report":
        out = cron.report(cfg.home, name, status or "", message or "", notes=notes, summary=summary,
                          actions=actions, digest=digest, url=url, items=items)
        if out.get("ok") and out.get("open_actions"):
            push.spawn("cron", name, repr(out["report"]["at"]))   # the top actions as notification buttons
        return out
    if action == "redraft":
        return cron.set_drafts(cfg.home, name, actions)
    if action == "notes":
        if not any(j.name == name for j in cron.load_jobs()[0]):
            return {"ok": False, "error": f"no valid job named {name!r}"}
        return {"ok": True, "name": name, "notes": cron.set_notes(cfg.home, name, notes or "")}
    return {"ok": False, "error": f"unknown action {action!r}: list, add, remove, pause, unpause, report, notes, "
                                 "redraft"}


def main(*, codex: bool = False) -> None:
    global _PID
    if codex:
        _PID = None
    mcp.run()
