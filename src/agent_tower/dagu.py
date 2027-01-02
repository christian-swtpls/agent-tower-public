"""Dagu workflows beside a session (prototype): Dagu's own page in the side panel, its state on the session's tab, and a
message to the agent when a run waits for a person or ends.

Dagu (https://github.com/dagucloud/dagu) runs on 127.0.0.1 under the base path /apps/<port>, so the browser terminal
serves it like any web tab, behind the tower's own sign-in. AGENT_TOWER_DAGU_URL or the file dagu-url in the Tower's
home says where, for example
http://127.0.0.1:18090/apps/18090 (Dagu started with DAGU_PORT=18090 DAGU_BASE_PATH=/apps/18090).

A session can have several runs at once, one row each (dagu_panels). A row follows one run: the one started with it, else
the one still going, else the next one anybody starts. A run started in Dagu's page gets a row of its own beside the
session that shows its workflow. One watcher per session (`agent-tower dagu watch KEY`) follows them all. Nothing is approved from here: that is a click in Dagu's page. It is a convention, like the steps panel: whoever can
reach Dagu's API can approve too.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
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
LOOK_S = 30                # a run that ended is looked at this often: it can be repeated
TIDY_S = 3600             # a run that went well leaves by itself after this, unless it is the only one
SETTLE_S = 15             # a run nobody has a row for is somebody's `open --start` that is just being written down
WATCH_S = 7 * 24 * 3600   # a question can wait over a weekend
GONE_S = 600              # a session without a tab for this long is over (a tower restart gives it back sooner)


TABLE = """CREATE TABLE IF NOT EXISTS dagu_panels (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_key TEXT NOT NULL, dag TEXT NOT NULL, opened_at REAL NOT NULL, closed_at REAL,
    run_id TEXT, state TEXT, total INTEGER, step TEXT, done INTEGER, params TEXT, ended_at REAL)"""   # the run, as last seen
LATER = {"params": "TEXT", "ended_at": "REAL"}   # columns a database from before several runs per session lacks


def store_in(home) -> sqlite3.Connection:
    """The panels' own database: while this is a prototype, the Tower's migrations stay out of it."""
    own = sqlite3.connect(Path(home) / "dagu.db", timeout=10, isolation_level=None)
    own.row_factory = sqlite3.Row
    own.execute(TABLE)
    have = {row["name"] for row in own.execute("PRAGMA table_info(dagu_panels)")}
    for name in LATER.keys() - have:
        try:
            own.execute(f"ALTER TABLE dagu_panels ADD COLUMN {name} {LATER[name]}")
        except sqlite3.OperationalError:
            pass   # another process was faster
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
        body = response.read()
    return json.loads(body) if body.strip() else {}   # stop and approve answer with nothing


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


def look(dag: str, run: str) -> dict:
    """One run as it is now: {run, state, done, total, step, params, ended}."""
    details = api(f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}")["dagRunDetails"]
    nodes = [(n["step"].get("name") or n["step"]["id"], n.get("statusLabel")) for n in details.get("nodes") or []]
    # Dagu takes an answer only once nothing runs any more: until then the running step is the news, not the waiting one.
    order = ("running", "waiting", "failed") if details["statusLabel"] == "running" else ("waiting", "failed", "rejected", "running")
    front = next((name for want in order for name, state in nodes if state == want), None)
    return {"run": run, "state": details["statusLabel"], "total": len(nodes), "step": front,
            "done": sum(state in ("succeeded", "skipped", "partially_succeeded") for _, state in nodes),
            "params": details.get("params") or "",
            "ended": (_when(details.get("finishedAt")) or time.time()) if details["statusLabel"] in ENDED else None}


def going(dag: str) -> str | None:
    """The newest run of `dag`, if it has not ended: a workflow opened again goes on showing it."""
    run = max(listed(dag, time.time()), key=lambda r: _when(r.get("startedAt")), default=None)
    return run["dagRunId"] if run and run.get("statusLabel") in ("queued", "running", "waiting") else None


def since(dag: str, start: float) -> list[str]:
    """The runs of `dag` started from then on, oldest first."""
    runs = [r for r in listed(dag, start) if _when(r.get("startedAt")) >= start - 2]
    return [r["dagRunId"] for r in sorted(runs, key=lambda r: _when(r.get("startedAt")))]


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


def by_session(home) -> dict[str, list[dict]]:
    """Session key -> the runs beside it, oldest first, for its tab and the panel."""
    path = urllib.parse.urlsplit(base() or "").path
    if not path or not (Path(home) / "dagu.db").exists():
        return {}
    with closing(store_in(home)) as own:
        rows = own.execute("SELECT * FROM dagu_panels WHERE closed_at IS NULL ORDER BY id").fetchall()
        keys = sorted({r["session_key"] for r in rows})
        every = own.execute(f"SELECT * FROM dagu_panels WHERE session_key IN ({','.join('?' * len(keys))})",
                            keys).fetchall() if keys else []
    found: dict[str, list[dict]] = {}
    for r in rows:
        found.setdefault(r["session_key"], []).append(
            {"id": r["id"], "dag": r["dag"], "run": r["run_id"], "state": r["state"], "done": r["done"], "total": r["total"],
             "step": r["step"], "params": r["params"] or "", "path": f"{path}/dags/{r['dag']}",
             "superseded": superseded(r, every)})
    return found


def superseded(row, rows) -> bool:
    """A run that did not go well and no longer says how things stand: another run of the same workflow with the same
    values, beside the same session (also one put away), is going now, or went well after it ended. Two starts seconds
    apart, where the second stops at "target busy" while the first succeeds, are the usual case."""
    if row["state"] not in ENDED or row["state"] in ("succeeded", "partially_succeeded"):
        return False
    same = [o for o in rows if o["id"] != row["id"] and o["session_key"] == row["session_key"] and o["dag"] == row["dag"]
            and (o["params"] or "") == (row["params"] or "")]
    ended = row["ended_at"] or 0
    return any(o["state"] not in ENDED and o["run_id"] and o["id"] > row["id"] for o in same) or any(
        o["state"] in ("succeeded", "partially_succeeded") and (o["ended_at"] or 0) >= ended for o in same)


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
        run = api(f"/dags/{dag}/start", {"params": " ".join(params)} if params else {}).get("dagRunId") if start else going(dag)
    except (OSError, ValueError) as error:   # HTTPError is an OSError
        return {"ok": False, "error": f"Dagu: {error}"}
    # The same run opened again, and a workflow opened without a run so far, keep their one row.
    same = own.execute("SELECT id FROM dagu_panels WHERE session_key=? AND dag=? AND closed_at IS NULL AND run_id IS ?",
                       (key, dag, run)).fetchone()
    waits = own.execute("SELECT id FROM dagu_panels WHERE session_key=? AND dag=? AND closed_at IS NULL AND run_id IS NULL",
                        (key, dag)).fetchone()
    if same:
        panel = same["id"]
    elif waits:
        panel = waits["id"]
        own.execute("UPDATE dagu_panels SET run_id=?, params=? WHERE id=?", (run, " ".join(params), panel))
    else:
        panel = own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, run_id, params) VALUES (?,?,?,?,?)",
                            (key, dag, now, run, " ".join(params))).lastrowid
    subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())", "dagu", "watch",
                      key], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
    return {"ok": True, "id": panel, "next": "The user sees the workflow beside this terminal. Never approve a step yourself. "
            f"End your turn: a message starting [dagu #{panel}] says when it waits for them or ended."}


def close(conn: sqlite3.Connection, own: sqlite3.Connection, key: str, dag: str | None = None) -> dict:
    """Away with the session's rows, or with those of one workflow. The runs go on."""
    for row in own.execute("SELECT * FROM dagu_panels WHERE session_key=? AND closed_at IS NULL AND (? IS NULL OR dag=?)",
                           (key, dag, dag)).fetchall():
        shut(conn, own, row)
    return {"ok": True}


def shut(conn: sqlite3.Connection, own: sqlite3.Connection, row) -> None:
    own.execute("UPDATE dagu_panels SET closed_at=? WHERE id=?", (time.time(), row["id"]))
    settled(conn, row)


def settled(conn: sqlite3.Connection, row) -> None:
    """This run's question is answered or gone; another run's stays open."""
    inbox.resolve(conn, row["session_key"], time.time(), (KIND,), tool=f"run:{row['id']}")


def dismiss(conn: sqlite3.Connection, own: sqlite3.Connection, panel: int) -> dict:
    """The user's ✕ on a run that has ended."""
    row = own.execute("SELECT * FROM dagu_panels WHERE id=? AND closed_at IS NULL", (panel,)).fetchone()
    if row is None:
        return {"ok": True}
    if row["state"] not in ENDED:
        return {"ok": False, "error": "this run is still going"}
    shut(conn, own, row)
    return {"ok": True}


# ---------------------------------------------------------------- one run, step by step (OpenCode's dock, dock.py)

DONE = ("succeeded", "skipped", "partially_succeeded")
LOG_LINES = 40


def _secs(node: dict) -> float | None:
    """How long a step took, or has taken so far."""
    start = _when(node.get("startedAt"))
    if not start:
        return None
    end = _when(node.get("finishedAt")) or (time.time() if node.get("statusLabel") in ("running", "waiting") else 0)
    return round(end - start, 1) if end >= start else None


def _human(step: dict) -> bool:
    return bool(step.get("humanTask") or step.get("approval"))


def _first(params: str) -> str:
    return next(iter((params or "").split()), "")


def last_times(dag: str, run: str, params: str, began: float) -> dict[str, float]:
    """Step name -> how long it took last time: earlier runs of the workflow, first those with the same first input (as
    the HTML panel). A step that never got through has none; one that waits for a person says nothing by its time."""
    runs = [r for r in api(f"/dags/{urllib.parse.quote(dag)}/dag-runs").get("dagRuns") or []
            if r.get("dagRunId") != run and r.get("finishedAt") and (not began or _when(r["finishedAt"]) <= began)]
    runs.sort(key=lambda r: (_first(r.get("params")) != _first(params), -_when(r.get("finishedAt"))))
    found: dict[str, float] = {}
    for r in runs:
        for n in r.get("nodes") or []:
            name = n["step"].get("name") or n["step"].get("id")
            took = _secs(n)
            if n.get("statusLabel") in ("succeeded", "partially_succeeded") and took is not None and not _human(n["step"]):
                found.setdefault(name, took)
    return found


def detail(home, dag: str, run: str, state: str | None = None) -> dict:
    """The run for the dock: every step with its state, its time and last time, in Dagu's order (what has not started is
    still to come), and the question of the step that waits. A run that ended is kept in a file: it no longer changes,
    unless it is retried. A retry keeps the run's id, so `state` (what the watcher sees now) decides: a run that runs
    again drops its file and is read from Dagu."""
    keep = Path(home) / "dagu-runs" / f"{hashlib.sha256(f'{dag}/{run}'.encode()).hexdigest()[:20]}.json"
    if state is not None and state not in ENDED:
        keep.unlink(missing_ok=True)
    else:
        try:
            return json.loads(keep.read_text())
        except (OSError, ValueError):
            pass
    details = api(f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}")["dagRunDetails"]
    nodes = details.get("nodes") or []
    began = min((_when(n.get("startedAt")) for n in nodes if n.get("startedAt")), default=0)
    past_file = keep.with_suffix(".last")
    try:
        past = json.loads(past_file.read_text())
    except (OSError, ValueError):
        past = last_times(dag, run, details.get("params") or "", began)
        past_file.parent.mkdir(parents=True, exist_ok=True)
        past_file.write_text(json.dumps(past))
    steps, question = [], None
    for n in nodes:
        step, state = n["step"], n.get("statusLabel") or "not_started"
        name = step.get("name") or step.get("id")
        start = _when(n.get("startedAt"))
        # "at": seconds from the run's first start to this step's, for its bar on the timeline
        steps.append({"id": step.get("id") or name, "name": name, "state": state, "took": _secs(n),
                      "at": round(start - began, 1) if start and began else None,
                      "last": past.get(name), "asks": _human(step)})
        if state == "waiting" and question is None:
            task = step.get("humanTask") or {}
            question = {"step": step.get("id") or name, "name": name,
                        "prompt": task.get("prompt") or (step.get("approval") or {}).get("prompt") or f"{name} waits for you.",
                        # a task or approval with fields to fill in is answered in Dagu's page; a plain one here
                        "plain": not task.get("form") and not any((step.get("approval") or {}).get(k)
                                                                  for k in ("input", "inputs", "required", "form")),
                        "kind": "task" if step.get("humanTask") else "approval",
                        # Dagu takes the answer only once nothing else in the run runs
                        "ready": details.get("statusLabel") == "waiting"}
    out = {"steps": steps, "question": question, "params": details.get("params") or ""}
    if details.get("statusLabel") in ENDED:
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text(json.dumps(out))
        past_file.unlink(missing_ok=True)
    return out


def step_log(dag: str, run: str, step: str, lines: int = LOG_LINES) -> str:
    """The last lines of a step's output."""
    answer = api(f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}/steps/{urllib.parse.quote(step)}/log"
                 f"?tail={lines}")
    return str(answer.get("content") or "")


def answer(dag: str, run: str, step: str, kind: str = "task") -> None:
    """The user's OK to a plain question (a human task or an approval without fields): the run goes on."""
    where = f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}"
    api(f"{where}/steps/{urllib.parse.quote(step)}/approve" if kind == "approval"
        else f"{where}/human-tasks/{urllib.parse.quote(step)}/complete", {})


def stop(dag: str, run: str) -> None:
    api(f"/dag-runs/{urllib.parse.quote(dag)}/{urllib.parse.quote(run)}/stop", {})


def name_of(dag: str, params: str) -> str:
    """What tells this run from others of its workflow: "deploy-extension EXT=map"."""
    first = next(iter((params or "").split()), "")
    return f"{dag} {first}" if first.partition("=")[2].strip('"') else dag


def message(panel: int, dag: str, now: dict) -> str:
    how, what = f"{now['done']} of {now['total']} steps done", name_of(dag, now.get("params"))
    if now["state"] == "waiting":
        return f"[dagu #{panel}] {what} waits for the user at \"{now['step']}\", {how}."
    at = f" at \"{now['step']}\"" if now["step"] and now["state"] != "succeeded" else ""
    return f"[dagu #{panel}] {what} {now['state']}{at}, {how}. Run {now['run']}."


def adopt(own: sqlite3.Connection, key: str, rows, looked: dict) -> None:
    """Runs of this session's workflows that nobody has a row for, such as one started in Dagu's page."""
    known = {r["run_id"] for r in own.execute("SELECT run_id FROM dagu_panels WHERE run_id IS NOT NULL")}
    for dag in {r["dag"] for r in rows}:
        mine = [r for r in rows if r["dag"] == dag]
        unbound = next((r for r in mine if r["run_id"] is None), None)
        for run in since(dag, min(r["opened_at"] for r in mine)):
            if run in known:
                continue
            if unbound is not None:
                own.execute("UPDATE dagu_panels SET run_id=? WHERE id=?", (run, unbound["id"]))
                unbound = None
            elif time.time() - looked.setdefault(run, time.time()) >= SETTLE_S:
                own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, run_id) SELECT ?,?,?,? WHERE NOT EXISTS"
                            " (SELECT 1 FROM dagu_panels WHERE run_id=?)", (key, dag, time.time(), run, run))


def follow(conn: sqlite3.Connection, own: sqlite3.Connection, home, row) -> str | None:
    """One row brought up to date; what to tell the agent, if its run now waits or ended."""
    now = look(row["dag"], row["run_id"])
    if tuple(now[k] for k in ("state", "total", "step", "done", "params")) != \
            (row["state"], row["total"], row["step"], row["done"], row["params"]):
        own.execute("UPDATE dagu_panels SET state=?, total=?, step=?, done=?, params=?, ended_at=? WHERE id=?",
                    (now["state"], now["total"], now["step"], now["done"], now["params"], now["ended"], row["id"]))
    if now["state"] == row["state"] and (now["state"] != "waiting" or now["step"] == row["step"]):
        return None
    settled(conn, row)
    if now["state"] == "waiting":
        # What waits comes first: the tab card shows only the start of this line, and a run name alone looks like
        # a yellow tab with no reason.
        inbox.add(conn, row["session_key"], KIND, f"Dagu waits for you: {now['step']} · {name_of(row['dag'], now['params'])}", time.time(),
                  tool=f"run:{row['id']}")
        ping(conn, home, row["session_key"], row["dag"], now)
    return message(row["id"], row["dag"], now) if now["state"] in (*ENDED, "waiting") else None


def watch(conn: sqlite3.Connection, own: sqlite3.Connection, home, key: str, *, type_text=tabs.send_when_idle,
          poll: float = POLL_S, timeout: float = WATCH_S, patience: float = 10) -> None:
    """The detached worker of one session, until its last row is closed or the session is gone."""
    with open(Path(home) / f"dagu-{hashlib.sha256(key.encode()).hexdigest()[:16]}.lock", "w") as lock:
        give_up = time.monotonic() + patience   # one that is just ending does not see the row this one came for
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= give_up:
                    return
                time.sleep(.2)
        until, there = time.monotonic() + timeout, time.monotonic()
        owed: dict[int, str] = {}      # row -> news the agent has not had yet
        looked: dict = {}              # row -> when it was last looked at; run -> when it was first seen
        while time.monotonic() < until:
            rows = own.execute("SELECT * FROM dagu_panels WHERE session_key=? AND closed_at IS NULL ORDER BY id", (key,)).fetchall()
            if not rows:
                return
            if questions.pane_of(conn, key):
                there = time.monotonic()
            elif time.monotonic() - there > GONE_S:
                close(conn, own, key)
                return
            for row in rows:
                if row["state"] == "succeeded" and row["ended_at"] and time.time() - row["ended_at"] > TIDY_S and row["id"] != rows[-1]["id"]:
                    shut(conn, own, row)
                    continue
                if row["run_id"] is None or (row["state"] in ENDED and time.monotonic() - looked.get(row["id"], -LOOK_S) < LOOK_S):
                    continue
                looked[row["id"]] = time.monotonic()
                try:
                    news = follow(conn, own, home, row)
                except (OSError, ValueError, KeyError, sqlite3.OperationalError):
                    continue   # Dagu restarts or is busy: what was known stays
                if news:
                    owed[row["id"]] = news
            try:
                adopt(own, key, rows, looked)
            except (OSError, ValueError, KeyError, sqlite3.OperationalError):
                pass
            for panel, text in list(owed.items()):
                pane = questions.pane_of(conn, key)
                agent = conn.execute("SELECT session_id FROM agents WHERE key=?", (key,)).fetchone()
                if pane and type_text(pane, text, timeout=poll * 2, session=agent["session_id"]):
                    del owed[panel]
            time.sleep(poll)


def cli(cfg, args) -> int:
    from . import db, runs
    from .cli import whoami
    conn, own = db.connect(cfg.db), store_in(cfg.home)
    if args.action == "watch":
        watch(conn, own, cfg.home, args.name)
        return 0
    if args.action == "dismiss":
        result = dismiss(conn, own, int(args.name))
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    key = args.session or whoami(conn)
    if not key:
        result = {"ok": False, "error": "no session found: pass --session <key>"}
    else:
        key = runs._top_session(conn, key) or key
        result = close(conn, own, key, args.name) if args.action == "close" else open_for(conn, own, key, args.name, start=args.start, params=args.param)
    print(json.dumps(result, indent=1))
    return 0 if result["ok"] else 1
