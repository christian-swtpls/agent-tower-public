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


def claude_pid() -> int | None:
    return agent_pid()


def calling_session(conn) -> str | None:
    from .store import find_session_by_pid

    pid = claude_pid()
    return find_session_by_pid(conn, pid) if pid else os.environ.get("CODEX_THREAD_ID")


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
        if opencode and payload.get("opencode_elsewhere"):
            # Another tab's session, run on this tab's server (prompted from here): this process and pane are not its.
            ctx.update(pid=None, tmux_pane=None, elsewhere=True)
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
        if opencode and ev == "SessionStart":
            from . import opencode_context
            try:
                about = opencode_context.build(payload.get("cwd"), ctx["tmux_pane"])
                text = f"{about}\n\n{text}" if text else about
            except Exception:
                log.exception("opencode session context failed")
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
        if key and not codex and ev in ("Stop", "Notification", "PermissionRequest"):   # Claude and opencode
            try:
                from . import push
                push.after_hook(conn, key, ev, payload, t0)
            except Exception:
                log.exception("push trigger failed")
        conn.close()
        log.debug("%s %s in %.0fms", ev, key, (time.time() - t0) * 1000)
    except Exception:
        log.exception("hook %s failed", ev)
    return 0


if __name__ == "__main__":
    sys.exit(main())
