"""Dagu workflows beside a session (prototype): Dagu's own page in the side panel, its state on the session's tab, and a
message to the agent when a run waits for a person or ends.

Dagu (https://github.com/dagucloud/dagu) runs on 127.0.0.1 under the base path /apps/<port>, so the browser terminal
serves it like any web tab, behind the tower's own sign-in. AGENT_TOWER_DAGU_URL or the file dagu-url in the Tower's
home says where, for example
http://127.0.0.1:18090/apps/18090 (Dagu started with DAGU_PORT=18090 DAGU_BASE_PATH=/apps/18090).

A watcher (`agent-tower dagu watch ID`) follows the newest run of the workflow since it was opened here, or the one
still going then, whoever started it. Nothing is approved from here: that is a click in Dagu's page. It is a convention, like the steps panel: whoever can
reach Dagu's API can approve too.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path

from . import inbox, push, questions, tabs
from .config import load_config

log = logging.getLogger(__name__)
KIND = inbox.DAGU
NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}")
PARAM = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_./:@+-]*")   # no spaces or quotes: Dagu splits one string
ENDED = ("succeeded", "partially_succeeded", "failed", "aborted", "cancelled", "canceled", "rejected", "error")
POLL_S = 2
WATCH_S = 7 * 24 * 3600   # a question can wait over a weekend
GONE_S = 600              # a session without a tab for this long is over (a tower restart gives it back sooner)


TABLE = """CREATE TABLE IF NOT EXISTS dagu_panels (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_key TEXT NOT NULL, dag TEXT NOT NULL, opened_at REAL NOT NULL, closed_at REAL,
    run_id TEXT, state TEXT, total INTEGER, step TEXT, done INTEGER)"""   # the newest run, as last seen


def store_in(home) -> sqlite3.Connection:
    """The panels' own database: while this is a prototype, the Tower's migrations stay out of it."""
    own = sqlite3.connect(Path(home) / "dagu.db", timeout=10, isolation_level=None)
    own.row_factory = sqlite3.Row
    own.execute(TABLE)
    return own


def base() -> str | None:
    """Where Dagu answers, with its base path; None: this tower has no Dagu."""
    url = os.environ.get("AGENT_TOWER_DAGU_URL")
    if url is None:
        try:
            url = (load_config().home / "dagu-url").read_text().strip()
        except OSError:
            return None
    url = url.rstrip("/")
    return url if re.fullmatch(r"http://127\.0\.0\.1:(\d{4,5})/apps/\1", url) else None


def api(path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(f"{base()}/api/v1{path}", data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def _when(text: str | None) -> float:
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def listed(dag: str, since: float) -> list[dict]:
    """The runs of `dag`. Asked from well before `since`: without a date Dagu lists only those of today, and a repeated run
    keeps the day it was first started."""
    runs = api(f"/dag-runs?name={urllib.parse.quote(dag)}&fromDate={int(since - WATCH_S)}").get("dagRuns") or []
    return [r for r in runs if r.get("name") == dag]


def newest(dag: str, since: float) -> dict | None:
    """The newest run of `dag` since then: {run, state, done, total, step}."""
    runs = [r for r in listed(dag, since) if _when(r.get("startedAt")) >= since - 2]
    if not runs:
        return None
    run = max(runs, key=lambda r: _when(r.get("startedAt")))["dagRunId"]
    details = api(f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}")["dagRunDetails"]
    nodes = [(n["step"].get("name") or n["step"]["id"], n.get("statusLabel")) for n in details.get("nodes") or []]
    # Dagu takes an answer only once nothing runs any more: until then the running step is the news, not the waiting one.
    order = ("running", "waiting", "failed") if details["statusLabel"] == "running" else ("waiting", "failed", "rejected", "running")
    front = next((name for want in order for name, state in nodes if state == want), None)
    return {"run": run, "state": details["statusLabel"], "total": len(nodes), "step": front,
            "done": sum(state in ("succeeded", "skipped", "partially_succeeded") for _, state in nodes)}


def going(dag: str) -> float | None:
    """When the newest run of `dag` started, if it has not ended: a panel opened again goes on showing it."""
    run = max(listed(dag, time.time()), key=lambda r: _when(r.get("startedAt")), default=None)
    return _when(run.get("startedAt")) or None if run and run.get("statusLabel") in ("queued", "running", "waiting") else None


def asks(dag: str, run: str) -> str | None:
    """What the waiting step of a run asks the user, in its own words."""
    nodes = api(f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}")["dagRunDetails"].get("nodes") or []
    step = next((n["step"] for n in nodes if n.get("statusLabel") == "waiting"), {})
    return (step.get("humanTask") or step.get("approval") or {}).get("prompt")


def ping(conn: sqlite3.Connection, home, key: str, dag: str, now: dict) -> None:
    """The user may have walked away from a run they started: their phone says what it asks. Never stops the watcher."""
    try:
        push.notify(conn, Path(home), f"{dag}: {asks(dag, now['run']) or now['step']}", session_key=key, kind="workflow")
    except Exception:
        log.exception("no push for %s", dag)


def by_session(home) -> dict[str, dict]:
    """Session key -> the workflow beside it, for its tab and the panel."""
    path = urllib.parse.urlsplit(base() or "").path
    if not path or not (Path(home) / "dagu.db").exists():
        return {}
    with closing(store_in(home)) as own:
        rows = own.execute("SELECT * FROM dagu_panels WHERE closed_at IS NULL ORDER BY id").fetchall()
    return {r["session_key"]: {"id": r["id"], "dag": r["dag"], "run": r["run_id"], "state": r["state"], "done": r["done"],
                               "total": r["total"], "step": r["step"], "path": f"{path}/dags/{r['dag']}"}
            for r in rows}


def open_for(conn: sqlite3.Connection, own: sqlite3.Connection, key: str, dag: str, *, start: bool = False, params=()) -> dict:
    if base() is None:
        return {"ok": False, "error": "this tower has no Dagu (AGENT_TOWER_DAGU_URL)"}
    if not NAME.fullmatch(dag or ""):
        return {"ok": False, "error": "that is not a workflow name"}
    if not all(PARAM.fullmatch(p) for p in params) or (params and not start):
        return {"ok": False, "error": "--param is NAME=VALUE with a plain value, together with --start"}
    if questions.pane_of(conn, key) is None:
        return {"ok": False, "error": "this session has no tab in the browser terminal"}
    try:
        api(f"/dags/{dag}")
        now = time.time()
        if start:
            api(f"/dags/{dag}/start", {"params": " ".join(params)} if params else {})
        else:
            now = going(dag) or now
    except (OSError, ValueError) as error:   # HTTPError is an OSError
        return {"ok": False, "error": f"Dagu: {error}"}
    close(conn, own, key)
    panel = own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at) VALUES (?,?,?)", (key, dag, now)).lastrowid
    subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())", "dagu", "watch",
                      str(panel)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
    return {"ok": True, "id": panel, "next": "The user sees the workflow beside this terminal. Never approve a step yourself. "
            f"End your turn: a message starting [dagu #{panel}] says when it waits for them or ended."}


def close(conn: sqlite3.Connection, own: sqlite3.Connection, key: str) -> dict:
    own.execute("UPDATE dagu_panels SET closed_at=? WHERE session_key=? AND closed_at IS NULL", (time.time(), key))
    inbox.resolve(conn, key, time.time(), (KIND,))
    return {"ok": True}


def message(panel: int, dag: str, now: dict) -> str:
    how = f"{now['done']} of {now['total']} steps done"
    if now["state"] == "waiting":
        return f"[dagu #{panel}] {dag} waits for the user at \"{now['step']}\", {how}."
    at = f" at \"{now['step']}\"" if now["step"] and now["state"] != "succeeded" else ""
    return f"[dagu #{panel}] {dag} {now['state']}{at}, {how}. Run {now['run']}."


def watch(conn: sqlite3.Connection, own: sqlite3.Connection, home, panel: int, *, type_text=tabs.send_when_idle, poll: float = POLL_S,
          timeout: float = WATCH_S) -> None:
    """The detached worker of one panel, until it is closed or its session is gone."""
    with open(home / f"dagu-{panel}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        until, owed, there = time.monotonic() + timeout, None, time.monotonic()
        while time.monotonic() < until:
            row = own.execute("SELECT * FROM dagu_panels WHERE id=? AND closed_at IS NULL", (panel,)).fetchone()
            if row is None:
                return
            key = row["session_key"]
            if questions.pane_of(conn, key):
                there = time.monotonic()
            elif time.monotonic() - there > GONE_S:
                close(conn, own, key)
                return
            try:
                now = newest(row["dag"], row["opened_at"])
            except (OSError, ValueError, KeyError):
                now = None   # Dagu restarts or is busy: what was known stays
            if now and tuple(now.values()) != (row["run_id"], row["state"], row["total"], row["step"], row["done"]):
                own.execute("UPDATE dagu_panels SET run_id=?, state=?, total=?, step=?, done=? WHERE id=?",
                             (*now.values(), panel))
                if (now["run"], now["state"]) != (row["run_id"], row["state"]):
                    inbox.resolve(conn, key, time.time(), (KIND,))
                    if now["state"] == "waiting":
                        inbox.add(conn, key, KIND, f"{row['dag']} waits for you: {now['step']}", time.time())
                        ping(conn, home, key, row["dag"], now)
                    owed = message(panel, row["dag"], now) if now["state"] in (*ENDED, "waiting") else None
            if owed:
                pane = questions.pane_of(conn, key)
                agent = conn.execute("SELECT session_id FROM agents WHERE key=?", (key,)).fetchone()
                if pane and type_text(pane, owed, timeout=poll * 2, session=agent["session_id"]):
                    owed = None
            time.sleep(poll)


def cli(cfg, args) -> int:
    from . import db, runs
    from .cli import whoami
    conn, own = db.connect(cfg.db), store_in(cfg.home)
    if args.action == "watch":
        watch(conn, own, cfg.home, int(args.name))
        return 0
    key = args.session or whoami(conn)
    if not key:
        result = {"ok": False, "error": "no session found: pass --session <key>"}
    else:
        key = runs._top_session(conn, key) or key
        result = close(conn, own, key) if args.action == "close" else open_for(conn, own, key, args.name, start=args.start, params=args.param)
    print(json.dumps(result, indent=1))
    return 0 if result["ok"] else 1
