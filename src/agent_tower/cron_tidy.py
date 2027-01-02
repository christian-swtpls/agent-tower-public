"""Close the tabs of finished cron runs, so hourly jobs don't pile up tabs.

The scheduler (cron.py) calls `tidy` once a minute. It looks at cron tabs only (a window name that starts with ◷ (or the older ⏰), which
is also what the browser terminal lists as cron tabs, so a tab reopened after a restart counts too) and decides from
what the hooks recorded, not from the job's prompt. Nothing is lost with the tab: the report stays with the job, and
the session can be read (Peek) and resumed.

  clean run       reported ok and its last message asks nothing: a fresh-session (`open`) run's tab closes at the
                  next tidy (the session can be reopened from the job's runs), a `resume` job's tab CLEAN_S after it
                  finished
  any other run   warn, fail, no report, a question at the end, or suggested actions nobody chose yet (a choice is
                  typed into this tab while it is open): closed READ_S after the user looked at it,
                  else UNREAD_S after it finished, and at once when KEEP_PER_JOB newer ones of that job are open

  no agent      the tab is back at its shell with no live agent (it never started, e.g. OpenCode found no file
                watchers left, or it exited) and quiet for DEAD_S: closed, as nothing runs there

Never closed: a tab you reopened from Tower control (@cron_by_hand), a tab somebody looks at, one with more than one pane, one whose agent works, has background work, waits
for the user (permission, question, waiting_for, @needs_you) or has text in its input box, and one where the user typed
a prompt after the run's own: that is the user's conversation now.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Callable

from . import cron, inbox
from .store import SYNTHETIC_PROMPT_PREFIXES
from .tabs import SHELLS

log = logging.getLogger("agent_tower.cron")

CLEAN_S = 10 * 60
READ_S = 3600
UNREAD_S = 24 * 3600
KEEP_PER_JOB = 3
DEAD_S = 10 * 60   # a cron tab back at its shell this long, with no live agent, closes
RUN_PROMPT = "(Scheduled run of cron job "   # cron.with_report_hint's last line: this prompt came from cron
ACTION_PROMPT = "[action #"                  # cron.decision_message: the user's click, typed in by cron
FOLLOWUP_PROMPT = "[follow-up #"             # cron.decision_message: the user's follow-up, typed in by cron


def cron_panes(tmux: cron.Tmux) -> list[dict]:
    """The panes of cron tabs that nobody looks at, only of tabs with a single pane."""
    rows = tmux("list-panes", "-a", "-F", "#{window_id}\t#{window_panes}\t#{window_active_clients}\t#{pane_id}\t"
                                          "#{@needs_you}\t#{@cron_by_hand}\t#{@opencode_session}\t"
                                          "#{pane_current_command}\t#{window_activity}\t#{window_name}").splitlines()
    out = {}
    for row in rows:   # a window shows once per tmux session of the group (one per open browser page)
        window, panes, viewers, pane, needs_you, by_hand, session, command, activity, name = \
            (row.split("\t", 9) + [""] * 10)[:10]
        # A tab you reopened from Tower control (@cron_by_hand) is yours: it stays until you close it.
        if name.lstrip().startswith(cron.CLOCKS) and panes == "1" and viewers == "0" and not needs_you.strip() \
                and by_hand.strip() != "1":
            out[pane] = {"window": window, "pane": pane, "name": name, "session": session.strip(),
                         "command": command.strip(), "activity": int(activity) if activity.strip().isdigit() else None}
    return list(out.values())


def _dead(pane: dict, now: float) -> bool:
    """A cron tab back at its shell and quiet for DEAD_S: its agent never started or exited (closing checks again
    that no agent runs behind the shell)."""
    return pane.get("command") in SHELLS and pane.get("activity") is not None and now - pane["activity"] >= DEAD_S


def taken_over(conn: sqlite3.Connection, key: str) -> bool:
    """True when the latest real prompt is not cron's: the user typed into the session after the run started."""
    for row in conn.execute("SELECT payload FROM events WHERE agent_key=? AND event_type='UserPromptSubmit'"
                            " ORDER BY id DESC", (key,)):
        try:
            prompt = cron.unmarked(str(json.loads(row["payload"]).get("prompt") or "").lstrip())
        except (TypeError, ValueError, AttributeError):
            return True
        if prompt and not prompt.startswith(SYNTHETIC_PROMPT_PREFIXES):
            return RUN_PROMPT not in prompt and not prompt.startswith((ACTION_PROMPT, FOLLOWUP_PROMPT,
                                                                       cron.FOLLOWUP_HEAD))
    return True   # no prompt seen: not known to be a cron run


def run_of(state: dict, session: str, removed: dict | None = None) -> tuple[str | None, dict]:
    """The job and the newest recorded run of a session (a job keeps its last cron.RUNS_KEPT runs; `removed`: the runs
    of removed jobs, cron.removed_runs)."""
    runs = [(job, st.get("runs")) for job, st in state.items() if isinstance(st, dict)]
    runs += list((removed or {}).items())
    found = [(cron._num(run.get("at")), job, run) for job, job_runs in runs
             for run in cron.clean_runs(job_runs) if run.get("session") == session]
    _, job, run = max(found, key=lambda f: f[0], default=(0, None, {}))
    return job, run


def finished_run(conn: sqlite3.Connection, pane: str, state: dict, removed: dict | None = None,
                 modes: dict | None = None, session: str | None = None) -> dict | None:
    """The finished run in a pane, or None while it works, waits for the user, or is the user's own by now.

    An OpenCode tab may have a record without its pane (started from a spare, or ended when its server unloaded the
    plugin): then the session the pane shows (`session`, its @opencode_session), an ended record counting as idle."""
    row = conn.execute("SELECT * FROM agents WHERE tmux_pane=? AND kind='session' AND parent_key IS NULL"
                       " AND ended_at IS NULL ORDER BY last_activity_at DESC LIMIT 1", (pane,)).fetchone()
    shown = None
    if row is None and session:
        shown = conn.execute("SELECT *, CASE WHEN ended_at IS NULL THEN status ELSE 'idle' END AS shown_status"
                             " FROM agents WHERE key=? AND kind='session' AND parent_key IS NULL", (session,)).fetchone()
        row = shown
    status = row and (row["shown_status"] if shown else row["status"])
    if not row or status != "idle" or row["background"] or row["waiting_for"]:
        return None
    key = row["key"]
    if inbox.by_session(conn, [key]).get(key, {}).get("open") or taken_over(conn, key):
        return None
    job, run = run_of(state, row["session_id"], removed)
    report = cron.clean_report(run.get("report"))
    turn = inbox.latest(conn, key, ("turn_done",))
    # Its suggested actions wait for the user: a click is typed in here.
    waits = bool(report) and bool(cron.open_choices((state or {}).get(job) or {}, offered=report["at"]))
    if turn and turn["created_at"] < cron._num(run.get("at")):
        turn = None   # of an earlier run in the same session; this one was cut off (a restart)
    return {"pid": row["pid"], "key": key, "by_session": shown is not None, "job": job, "status": report["status"] if report else None,
            "mode": run.get("mode") or (modes or {}).get(job),
            "finished": turn["created_at"] if turn else row["last_activity_at"],
            "read": turn["read_at"] if turn else None,
            "asks": waits or not turn or _asks(str(turn["body"] or ""), row["last_message"])}


def _asks(gist: str, message: str | None) -> bool:
    """The turn ended with a question (inbox.gist picks it). A gist cut at its limit lost its "?": see the message."""
    return gist.rstrip().endswith("?") or (gist.endswith("…") and "?" in str(message or "")[-1000:])


def due(run: dict, newer: int, now: float) -> str | None:
    """Why the tab of a finished run closes now, or None. `newer`: open tabs of later runs of the same job that are
    not clean either."""
    if run["status"] == "ok" and not run["asks"]:
        if run.get("mode") == "open":
            return "reported ok"
        return "reported ok" if now - run["finished"] >= CLEAN_S else None
    if run["read"] and now - run["read"] >= READ_S:
        return "you looked at it"
    if now - run["finished"] >= UNREAD_S:
        return f"finished over {UNREAD_S // 3600} h ago"
    return f"{newer} newer runs are open" if newer >= KEEP_PER_JOB else None


def tidy(home: Path, db_path: Path, tmux: cron.Tmux, now: float,
         in_pane: Callable[[int, str, cron.Tmux], bool] = cron.pid_in_pane) -> list[str]:
    """Close the cron tabs that are due. Returns the names of the closed tabs."""
    if not Path(db_path).exists():
        return []
    panes = cron_panes(tmux)
    if not panes:
        return []
    state = cron.read_state(home)
    busy = {st.get("pane") for name, st in state.items() if isinstance(st, dict) and st.get("pane")
            and any(p["pane"] == st["pane"] for p in panes) and cron.still_working(st, tmux, now)}
    removed = cron.removed_runs(home)
    modes = {job.name: job.mode for job in cron.load_jobs()[0]}
    runs, dead = [], []
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        for pane in panes:
            run = None if pane["pane"] in busy else finished_run(conn, pane["pane"], state, removed, modes,
                                                                  pane.get("session"))
            # Pane ids start again after a restart, so the recorded pane alone could be another tab's. A session the
            # pane itself shows (its @opencode_session) is that pane's: an OpenCode tab's process chain (server under
            # agent-tower under the `opencode` client) never passes in_pane, which stops at the client.
            if run is None and pane["pane"] not in busy and _dead(pane, now):
                dead.append(pane)
                continue
            if run and (run["by_session"] or (pane.get("session") and pane["session"] == run["key"])
                        or in_pane(run["pid"], pane["pane"], tmux)):
                runs.append({**pane, **run, "job": run["job"] or pane["name"]})
    closed, kept = [], {}
    for pane in dead:
        if cron.pane_command(pane["pane"], tmux) not in SHELLS:
            continue   # an agent started there after all
        job = pane["name"].lstrip().lstrip("".join(cron.CLOCKS)).strip() or pane["name"]
        try:
            tmux("kill-pane", "-t", pane["pane"])
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("cron: could not close %s: %s", pane["name"], e)
            continue
        cron.write_log(home, job, f"closed its tab {pane['window']}: no agent runs in it (it never started, or exited)",
                       now)
        closed.append(pane["name"])
    for run in sorted(runs, key=lambda r: -r["finished"]):
        why = due(run, kept.get(run["job"], 0), now)
        if not why:
            if run["status"] != "ok" or run["asks"]:
                kept[run["job"]] = kept.get(run["job"], 0) + 1
            continue
        if not cron.agent_idle(run["pane"], tmux):
            continue   # mid-turn after all, or text in its input box
        try:
            tmux("kill-pane", "-t", run["pane"])
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("cron: could not close %s: %s", run["name"], e)
            continue
        cron.write_log(home, run["job"], f"closed its tab {run['window']}: {why}", now)
        closed.append(run["name"])
    return closed
