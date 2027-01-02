"""`agent-tower hook` — entry point invoked by Claude Code and Codex hooks, and by the Tower's opencode plugin.

Contract: read one JSON payload on stdin, persist it, exit 0. Never raise,
never print anything except (for SessionStart/SubagentStart) the supervisor
context block. Imports are kept minimal for fast startup.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time


OPENCODE_NAMES = ("opencode", "opencode.exe")   # the npm package's binary is opencode.exe behind an opencode link


def agent_pid(*, codex: bool = False, opencode: bool = False) -> int | None:
    """Find the agent process. A headless Codex server is shared across threads. opencode runs its plugins in its
    own process, which starts the hook directly, so it is the parent. Codex and opencode count only with a
    terminal: a headless one (`opencode run` from another agent's shell tool, say) inherits that agent's TMUX_PANE,
    and the Tower must never type into the wrong pane."""
    names = OPENCODE_NAMES if opencode else ("codex",) if codex else ("claude",)
    pid = os.getppid()
    for _ in range(12):
        if pid <= 1:
            return None
        try:
            with open(f"/proc/{pid}/stat") as f:
                s = f.read()
        except OSError:
            return None
        comm = s[s.index("(") + 1 : s.rindex(")")]
        fields = s[s.rindex(")") + 2 :].split()
        if comm in names:
            return pid if not (codex or opencode) or int(fields[4]) else None  # tty_nr
        pid = int(fields[1])
    return None


SESSION_OPTION = "@opencode_session"   # the session a tab shows (opencode2.tell_plugin sets it on the tab's pane)


def opencode_panes() -> dict[str, tuple[int, str]] | None:
    """pane -> (pane_pid, the OpenCode session it shows) for every live tmux pane; None when tmux can't be asked."""
    try:
        r = subprocess.run(["tmux", "list-panes", "-a", "-F", f"#{{pane_id}}\t#{{pane_pid}}\t#{{{SESSION_OPTION}}}"],
                           capture_output=True, text=True, timeout=1)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    out = {}
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[1].isdigit():
            out[parts[0]] = (int(parts[1]), parts[2].strip())
    return out


def _proc_table() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, comm) of every process this one can see."""
    table = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return table
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                s = f.read()
        except OSError:
            continue
        comm = s[s.index("(") + 1 : s.rindex(")")]
        table[int(name)] = (int(s[s.rindex(")") + 2 :].split()[1]), comm)
    return table


def _argv(pid: int) -> list[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().decode("utf-8", "replace").split("\0")
    except OSError:
        return []


def pane_server(pane_pid: int, table: dict[int, tuple[int, str]] | None = None) -> int | None:
    """The `opencode serve` that runs a tab's sessions: a descendant of the pane's process (opencode2.py: client ->
    watcher -> serve). Else the pane's own opencode process (1.x: one process does both), else None."""
    table = _proc_table() if table is None else table
    children: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        children.setdefault(ppid, []).append(pid)
    todo, seen = [pane_pid], set()
    while todo:
        pid = todo.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        if pid != pane_pid and table.get(pid, (0, ""))[1] in OPENCODE_NAMES and "serve" in _argv(pid):
            return pid
        todo.extend(children.get(pid, ()))
    return pane_pid if table.get(pane_pid, (0, ""))[1] in OPENCODE_NAMES else None


def opencode_claims(session_id: str | None, own_pane: str | None) -> tuple[dict[str, int | None] | None, str | None]:
    """(pane -> its server's pid, for every live pane that shows `session_id`; the session `own_pane` shows).
    (None, None) when tmux can't be asked. The server is looked up only for other panes: the hook's own is known."""
    panes = opencode_panes()
    if panes is None or not session_id:
        return None, None
    claims: dict[str, int | None] = {}
    table = None
    for pane, (pane_pid, sid) in panes.items():
        if sid != session_id:
            continue
        if pane == own_pane:
            claims[pane] = None
            continue
        table = _proc_table() if table is None else table
        claims[pane] = pane_server(pane_pid, table)
    shows = panes.get(own_pane, (0, ""))[1] if own_pane else None
    return claims, shows or None


def claude_pid() -> int | None:
    return agent_pid()


def calling_session(conn) -> str | None:
    from .store import find_session_by_pid

    pid = claude_pid()
    if pid:
        return find_session_by_pid(conn, pid)
    # OpenCode's shell tool says whose command it is: a web tab has no pane to find it by (web_tabs.py).
    opencode = os.environ.get("OPENCODE_SESSION_ID") or ""
    if opencode.startswith("ses_"):
        row = conn.execute("SELECT key FROM agents WHERE session_id=? AND ended_at IS NULL ORDER BY last_hook_at DESC"
                           " LIMIT 1", (opencode,)).fetchone()
        if row:
            return row["key"]
    return os.environ.get("CODEX_THREAD_ID")


def git_branch(cwd: str | None) -> str | None:
    if not cwd:
        return None
    try:
        r = subprocess.run(["git", "-C", cwd, "branch", "--show-current"],
                           capture_output=True, text=True, timeout=0.5)
        return r.stdout.strip() or None
    except Exception:
        return None


def main(*, codex: bool = False, opencode: bool = False) -> int:
    t0 = time.time()
    from .config import load_config, setup_logging

    cfg = load_config()
    try:
        setup_logging(cfg)
    except Exception:
        pass
    import logging

    log = logging.getLogger("agent_tower.hook")
    raw = ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
    except Exception as e:
        log.warning("malformed hook payload (%s): %r", e, raw[:500])
        payload = {"hook_event_name": "Malformed", "raw": raw[:5000]}
    ev = payload.get("hook_event_name")
    try:
        from . import db, store

        pid = agent_pid(codex=codex, opencode=opencode)
        ctx = {"pid": pid, "tmux_pane": os.environ.get("TMUX_PANE") if pid or not (codex or opencode) else None,
               "codex": codex, "opencode": opencode}
        # Who fired this event, kept in its stored payload (store._fired_by): attribution stays provable later, and
        # the MCP server finds its OpenCode caller by it (mcp_server._opencode_caller).
        ctx["fired_by"] = {"pid": os.getppid(), "agent_pid": pid, "pane": os.environ.get("TMUX_PANE")}
        if opencode:
            # In OpenCode 2 any tab's server can run any session's turn (one shared database): the session belongs to
            # the tab whose pane shows it (@opencode_session), not to the server that fired (store.opencode_owner).
            if payload.get("opencode_elsewhere"):
                ctx["elsewhere"] = True   # the plugin's view; only used when tmux can't be asked
            if not payload.get("agent_id"):
                claims, shows = opencode_claims(payload.get("session_id"), ctx["tmux_pane"])
                if claims is not None:
                    ctx.update(claims=claims, pane_shows=shows)
        if not codex and os.environ.get("AGENT_TOWER_PARENT"):
            ctx["delegated_by"] = os.environ["AGENT_TOWER_PARENT"]   # started by /delegate from that session
        if ev in ("SessionStart", "UserPromptSubmit"):
            ctx["git_branch"] = git_branch(payload.get("cwd"))
        if not (codex or opencode):
            ctx["plan_mode_pane"] = cfg.plan_mode_pane and os.environ.get("AGENT_TOWER_PLAN_MODE_PANE", "1") not in (
                "0", "off", "false", "no")
        conn = db.connect(cfg.db)
        key = store.ingest_hook(conn, payload, ctx, ts=t0)
        text = None
        if key and ev in ("SessionStart", "SubagentStart"):
            if cfg.reporting:
                text = store.context_block(conn, key, explicit_key=codex)
            elif codex:   # Codex callers identify themselves by key (agent_set_tab, notify_user)
                text = f"[agent-tower] For agent-tower MCP calls pass agent_key=`{key}`."
        elif key and ev == "UserPromptSubmit" and not payload.get("agent_id") and cfg.reporting:
            text = store.turn_reminder(conn, key)
            if codex:
                text += (f" For agent-tower MCP calls pass agent_key=`{key}`. "
                         "Report current_task and next_action with agent_status_update before ending the turn.")
        elif key and ev == "PostToolUse" and not codex and ctx.get("approved_steps") and ctx.get("plan_mode_pane"):
            from . import plan
            text = plan.nudge(ctx["approved_steps"])
        standing = None   # the user's standing rules (rules.py): at the start, and on a prompt when they changed
        if key and ev in ("SessionStart", "UserPromptSubmit") and not payload.get("agent_id"):
            try:
                from . import rules
                # OpenCode rebuilds its system prompt every turn from the hooks' latest context: give it every time
                standing = rules.for_hook(conn, key, start=ev == "SessionStart", every_prompt=opencode)
            except Exception:
                log.exception("standing rules failed")
        if opencode and ev == "SessionStart":
            from . import opencode_context
            try:
                about = opencode_context.build(payload.get("cwd"), ctx.get("owner_pane", ctx["tmux_pane"]),
                                               rules=standing)
                text = f"{about}\n\n{text}" if text else about
                standing = None
            except Exception:
                log.exception("opencode session context failed")
        if standing:
            text = f"{text}\n\n{standing}" if text else standing
        if text:
            out = {"hookSpecificOutput": {"hookEventName": ev, "additionalContext": text}}
            sys.stdout.write(json.dumps(out))
        if codex and ev in ("Stop", "SubagentStop"):
            sys.stdout.write("{}")
        if key and ev == "Stop" and not (codex or opencode) and cfg.reporting:   # only Claude can be asked again
            reason = store.missing_update(conn, key, payload, cfg.enforce_updates, cfg.enforce_min_tools,
                                          cfg.enforce_min_s)
            if reason:
                store.insert_event(conn, ts=time.time(), agent=key, session_id=payload.get("session_id"),
                                   event_type="enforce_update", source="inferred",
                                   summary="turn ended without a report; asked for one", payload=None)
                sys.stdout.write(json.dumps({"decision": "block", "reason": reason}))
        if ctx.get("open_plan_pane"):   # the session just entered plan mode: show its plan pane beside it
            try:
                from . import plantmux
                plantmux.open_beside(ctx["open_plan_pane"])
            except Exception:
                log.exception("opening the plan pane failed")
        if key and ev in ("Stop", "Notification", "PermissionRequest"):   # rules: Claude and opencode; watches: all
            try:
                from . import push
                push.after_hook(conn, key, ev, payload, t0, rules=not codex)
            except Exception:
                log.exception("push trigger failed")
        conn.close()
        log.debug("%s %s in %.0fms", ev, key, (time.time() - t0) * 1000)
    except Exception:
        log.exception("hook %s failed", ev)
    return 0


if __name__ == "__main__":
    sys.exit(main())
