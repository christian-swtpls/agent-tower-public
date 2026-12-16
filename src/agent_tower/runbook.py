"""Runbooks: commands an agent prepared and the user starts, one after the other, from a panel in the browser terminal.

For the steps an agent should not start by itself (a deploy, a release, anything hard to undo). The agent sends the
list with the `show_runbook` MCP tool (or `agent-tower runbook offer`); the panel (browser/runbook-panel.js) shows what
each step does, how to take it back and the exact command, with a Run button on the current step only. A click runs
that one step in a tmux pane under the session's, where the user can watch it, answer a prompt or press Ctrl-C.
The exit code decides: 0 unlocks the next step, anything else stops the list. The agent is told by a message typed into
its session, "[steps #12] …", once it is idle.

Not the plan pane (plan.py): a plan is what the *agent* does, with the status it reports. Here the *user* starts the
steps and the status is measured.

  todo       not started; only the first step that is not done or skipped can be run
  starting   clicked, its terminal is opening
  running    the command runs (`agent-tower runbook exec` in the pane)
  done       exit code 0
  failed     another exit code
  unknown    it was cut off (pane closed, machine restarted): nobody knows how far it got
  skipped    the user passed over a failed or unknown step

What the click covers: the fingerprint of the step (its texts, command, folder and the content of the files the command
names). The panel sends the one it showed; the step does not start if it is not the current one, or differs from what
the user had in front of them before and has not confirmed since. Scripts that those files call are not covered.

"Only the user starts a step" is a convention that prevents accidents, NOT a security boundary. There is no tool for it
and the CLI refuses inside an agent's process tree, but an agent runs as the same Unix user as the Tower: it could
write to this database, send the request the browser sends, or run the command itself. docs/runbook.md says what a real
boundary would take.

The command's output is never stored: the panel reads the last lines from the live pane. The command, who clicked, when
and the exit code are kept for KEEP_S.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import inbox, questions, tabs

log = logging.getLogger("agent_tower.runbook")

KIND = inbox.RUNBOOK
MAX_STEPS = 30
LIMITS = {"title": 80, "what": 600, "rollback": 600, "risk": 24, "hold": 200}
COMMAND_LIMIT = 4000
KEEP_S = 30 * 86400
START_S = 20                 # a clicked step whose command has not started after this long never will
PAST = ("done", "skipped")
ACTIVE = ("starting", "running")
STOPPED = ("failed", "unknown")
OUTPUT_LINES = 14
FILE_TEXT_LIMIT = 20_000
BIG_FILE = 2_000_000
SCRIPTS = (".sh", ".bash", ".zsh", ".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".sql")
PRIVATE = ("env", "secret", "credential", "password", "token", ".pem", ".key", "id_rsa", "id_ed25519")
TELL_TIMEOUT_S = 4 * 3600
GONE_TIMEOUT_S = 600         # after a restart the session's tab may come back
PANE_OPTION, RUN_OPTION = "@runbook", "@runbook_run"
USER_ONLY = "Only the user starts, confirms or skips steps, from the panel in the browser terminal."


# ---------------------------------------------------------------- the list, as the agent sends it


def _command(value, n: int) -> str:
    text = str(value or "").replace("\r\n", "\n").strip()
    if not text:
        raise ValueError(f"step {n} needs a `command`")
    if len(text) > COMMAND_LIMIT:
        raise ValueError(f"step {n}: the command is longer than {COMMAND_LIMIT} characters, put it in a script file")
    if any(not c.isprintable() and c not in "\n\t" for c in text):   # what the user reads must be what runs
        raise ValueError(f"step {n}: the command has invisible characters")
    return text


def clean(steps, default_cwd: str) -> list[dict]:
    """The steps as stored; ValueError says what is wrong with them, in words the agent can act on."""
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise ValueError(f"steps must be a list of at most {MAX_STEPS}")
    out, seen = [], set()
    for n, s in enumerate(steps, 1):
        if not isinstance(s, dict):
            raise ValueError(f"step {n} must be an object with `title`, `what` and `command`")
        step = {name: questions._line(s.get(name), limit) for name, limit in LIMITS.items()}
        for name in ("title", "what", "rollback"):
            if not step[name]:
                raise ValueError(f"step {n} needs `{name}`" + (
                    ": how to take it back, or that it can't be" if name == "rollback" else ""))
        if step["title"].lower() in seen:
            raise ValueError(f"step {n}: another step is called {step['title']!r} too")
        seen.add(step["title"].lower())
        step["command"] = _command(s.get("command"), n)
        step["cwd"] = str(Path(str(s.get("cwd") or default_cwd)).expanduser())
        if not Path(step["cwd"]).is_dir():
            raise ValueError(f"step {n}: no such folder: {step['cwd']}")
        files = s.get("files") or []
        if not isinstance(files, list) or len(files) > 20:
            raise ValueError(f"step {n}: files must be a list of at most 20 paths")
        step["files"] = [_path(f, step["cwd"]) for f in files]
        for path in step["files"]:
            if not os.path.isfile(path):
                raise ValueError(f"step {n}: no such file: {path}")
        step["hide_output"] = s.get("hide_output") is True
        out.append(step)
    return out


def _path(token, folder: str) -> str:
    return os.path.normpath(os.path.join(folder, os.path.expanduser(os.path.expandvars(str(token)))))


def files_of(step: dict) -> list[str]:
    """The files whose content belongs to the step: `files`, and those its command names (not ones it writes to)."""
    try:
        lexer = shlex.shlex(step["command"], posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = step["command"].split()
    folder, found, before, writes = step["cwd"], list(step["files"]), "", False
    for token in tokens:
        if token and set(token) <= set("();<>|&"):
            writes = ">" in token
        elif before == "cd":
            folder = _path(token, folder)
        elif token == "tee":
            writes = True
        elif writes:
            writes = token.startswith("-")   # tee -a FILE
        else:
            for part in {token, token.partition("=")[2], token.lstrip("@")}:
                path = _path(part, folder) if part else ""
                if path and path not in found and os.path.isfile(path):
                    found.append(path)
        before = token
    return found


def _hash(path: str) -> str:
    try:
        stat = os.stat(path)
        if stat.st_size > BIG_FILE:
            return f"{stat.st_size}-{stat.st_mtime_ns}"
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def covers(step: dict) -> dict:
    """What a click on Run covers, and its fingerprint."""
    files = {path: _hash(path) for path in files_of(step)}
    parts = {name: step[name] for name in ("title", "what", "rollback", "risk", "command", "cwd")} | {"files": files}
    return parts | {"fingerprint": hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]}


def _script(path: str) -> dict:
    """A script the command names, with its text for the user to read. Other files only by name: they may hold secrets."""
    name, text, cut = os.path.basename(path).lower(), None, False
    try:
        with open(path, "rb") as f:
            data = f.read(FILE_TEXT_LIMIT + 1)
        if (name.endswith(SCRIPTS) or data.startswith(b"#!")) and not any(word in name for word in PRIVATE) \
                and b"\0" not in data:
            cut = len(data) > FILE_TEXT_LIMIT
            text = data[:FILE_TEXT_LIMIT].decode("utf-8", "replace")
    except OSError:
        pass
    return {"path": path, "text": text, "cut": cut}


# ---------------------------------------------------------------- reading


def _steps(conn: sqlite3.Connection, book_id: int) -> list[dict]:
    rows = conn.execute("SELECT s.*, r.started_at, r.ended_at, r.exit_code, r.error, r.clicked_by, r.clicked_at, r.pane"
                        " FROM runbook_steps s LEFT JOIN runbook_log r ON r.id=s.run_id"
                        " WHERE s.runbook_id=? ORDER BY s.pos", (book_id,))
    return [{**json.loads(r["spec"]), **{k: r[k] for k in r.keys() if k != "spec"},
             "shown": json.loads(r["shown"]) if r["shown"] else None} for r in rows]


def load(conn: sqlite3.Connection, book_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM runbooks WHERE id=?", (book_id,)).fetchone()
    return {**dict(row), "steps": _steps(conn, book_id)} if row else None


def current_step(book: dict) -> dict | None:
    return next((s for s in book["steps"] if s["state"] not in PAST), None)


def _current_book(conn: sqlite3.Connection, key: str) -> dict | None:
    row = conn.execute("SELECT id FROM runbooks WHERE session_key=? AND state='open' ORDER BY id DESC LIMIT 1",
                       (key,)).fetchone()
    return load(conn, row["id"]) if row else None


def by_session(conn: sqlite3.Connection) -> dict[str, dict]:
    """Session key -> what its tab needs to know about its runbook: {id, total, done, state, step, title}. state:
    ready | held | starting | running | failed | unknown | finished."""
    out: dict[str, dict] = {}
    try:
        books = conn.execute("SELECT id, session_key FROM runbooks WHERE state IN ('open','finished') ORDER BY id").fetchall()
    except sqlite3.OperationalError:   # a read-only connection to a database older than the table
        return out
    if books:
        reconcile(conn)
    for row in books:
        book = load(conn, row["id"])
        step = current_step(book)
        state = "finished" if step is None else step["state"] if step["state"] != "todo" else \
            "held" if step["hold"] else "ready"
        out[row["session_key"]] = {"id": row["id"], "total": len(book["steps"]), "state": state,
                                   "done": sum(s["state"] in PAST for s in book["steps"]),
                                   "step": step["pos"] if step else None, "title": step["title"] if step else book["title"],
                                   "version": book["version"]}
    return out


def show(conn: sqlite3.Connection, book_id: int, *, seen: bool = False) -> dict:
    """The panel's view. `seen`: the user has it on screen, so what it says now is what they agreed to look at; a step
    that changes or appears after that has to be confirmed (`ack`)."""
    reconcile(conn)
    book = load(conn, book_id)
    if book is None or book["state"] == "closed":
        return {"ok": False, "gone": True, "text": "This list of steps is closed."}
    now_step, steps = current_step(book), []
    for s in book["steps"]:
        now = covers(s)
        if seen and s["shown"] is None:
            conn.execute("UPDATE runbook_steps SET shown=? WHERE id=? AND shown IS NULL", (json.dumps(now), s["id"]))
            s["shown"] = now
        was = s["shown"]
        step = {k: s[k] for k in ("id", "pos", "title", "what", "rollback", "command", "cwd", "risk", "hold", "state",
                                  "exit_code", "error", "clicked_by", "clicked_at", "started_at", "ended_at", "hide_output")}
        step |= {"current": s is now_step, "fingerprint": now["fingerprint"], "changed": None}
        if s["state"] not in PAST + ACTIVE:
            step["files"] = [_script(path) for path in now["files"]]
            if was and was["fingerprint"] != now["fingerprint"]:
                step["changed"] = {"new": True} if not was.get("command") else {
                    "new": False, "command": was["command"] if was["command"] != now["command"] else None,
                    "texts": [k for k in ("what", "rollback", "risk", "cwd") if was[k] != now[k]],
                    "files": sorted(p for p in {**was["files"], **now["files"]} if was["files"].get(p) != now["files"].get(p))}
        if s["state"] in ("running", *STOPPED):
            step["output"] = None if s["hide_output"] else output(s["pane"], s["run_id"])
        steps.append(step)
    return {"ok": True, "id": book["id"], "title": book["title"], "state": book["state"], "version": book["version"],
            "unseen": any(s["shown"] is None for s in book["steps"]), "now": time.time(), "steps": steps}


def output(pane: str | None, run_id: int | None) -> str | None:
    """The last lines the step wrote, from its pane; None once the pane is gone or shows another step."""
    if not pane or tabs.tmux("show-options", "-pqv", "-t", pane, RUN_OPTION).strip() != str(run_id):
        return None
    lines = [line.rstrip() for line in tabs.tmux("capture-pane", "-p", "-J", "-S", "-300", "-t", pane).splitlines()]
    start = max((i for i, line in enumerate(lines) if line.startswith(_header(run_id))), default=-1)
    lines = [line for line in lines[start + 1:] if not line.startswith("Pane is dead")]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(line[:400] for line in lines[-OUTPUT_LINES:])


def _header(run_id: int | None) -> str:
    return f"── run {run_id} "


# ---------------------------------------------------------------- changing


def _note(conn: sqlite3.Connection, book_id: int, now: float) -> None:
    """The dot on the session's tab: open while the list waits for the user."""
    book = load(conn, book_id)
    inbox.resolve(conn, book["session_key"], now, (KIND,))
    step = current_step(book) if book["state"] == "open" else None
    if step is None or step["state"] in ACTIVE or (step["state"] == "todo" and step["hold"]):
        return
    text = {"todo": "is ready to run", "failed": "failed", "unknown": "was cut off"}[step["state"]]
    inbox.add(conn, book["session_key"], KIND, f"Step {step['pos']} {text}: {step['title']}", now)


def _touch(conn: sqlite3.Connection, book_id: int, now: float) -> None:
    conn.execute("UPDATE runbooks SET version=version+1 WHERE id=?", (book_id,))
    book = load(conn, book_id)
    if book["state"] in ("open", "finished"):
        conn.execute("UPDATE runbooks SET state=? WHERE id=?", ("open" if current_step(book) else "finished", book_id))
    _note(conn, book_id, now)


def offer(conn: sqlite3.Connection, key: str, title: str, steps, *, cwd: str | None = None,
          now: float | None = None) -> dict:
    """Show the user this list of steps, or bring the open one up to date: always the whole list. Steps that ran stay
    as they are and come first; a failed one may come with another command. [] withdraws the list."""
    now = now or time.time()
    steps = clean(steps, cwd or str(Path.home()))
    reconcile(conn)

    def work():
        book = _current_book(conn, key)
        if not steps:
            if book and any(s["state"] in ACTIVE for s in book["steps"]):
                raise ValueError("a step is running: the list can't be withdrawn now")
            if book:
                _close(conn, book, now)
            return {"ok": True, "withdrawn": bool(book)}
        if book is None:
            conn.execute("DELETE FROM runbook_log WHERE runbook_id IN (SELECT id FROM runbooks WHERE created_at < ?)", (now - KEEP_S,))
            conn.execute("DELETE FROM runbook_steps WHERE runbook_id IN (SELECT id FROM runbooks WHERE created_at < ?)", (now - KEEP_S,))
            conn.execute("DELETE FROM runbooks WHERE created_at < ?", (now - KEEP_S,))
            for row in conn.execute("SELECT id FROM runbooks WHERE session_key=? AND state='finished'", (key,)).fetchall():
                conn.execute("UPDATE runbooks SET state='closed', closed_at=? WHERE id=?", (now, row["id"]))
            book_id = conn.execute("INSERT INTO runbooks(session_key, created_at, title, state, version)"
                                   " VALUES (?,?,?,'open',0)", (key, now, "")).lastrowid
            old = []
        else:
            book_id, old = book["id"], book["steps"]
        begun = [s for s in old if s["state"] != "todo"]
        for n, s in enumerate(begun):
            new = steps[n] if n < len(steps) else None
            if new is None or new["title"] != s["title"]:
                raise ValueError(f"step {n + 1} ({s['title']!r}, {s['state']}) already ran: keep it at its place in the list")
            if s["state"] not in STOPPED and new["command"] != s["command"]:
                raise ValueError(f"step {n + 1} ({s['title']!r}) is {s['state']}: its command can't change any more")
        known = {s["title"]: s for s in old}
        looked = any(s["shown"] for s in old)
        keep = []
        for n, step in enumerate(steps, 1):
            before = known.get(step["title"])
            if before is None:
                # New in a list the user already had on screen: they confirm it before it can run.
                shown = json.dumps({"fingerprint": ""}) if looked else None
                keep.append(conn.execute("INSERT INTO runbook_steps(runbook_id, pos, spec, state, shown)"
                                         " VALUES (?,?,?,'todo',?)", (book_id, n, json.dumps(step), shown)).lastrowid)
                continue
            keep.append(before["id"])
            if before["state"] in PAST + ACTIVE:
                continue
            conn.execute("UPDATE runbook_steps SET pos=?, spec=? WHERE id=?", (n, json.dumps(step), before["id"]))
        conn.execute(f"DELETE FROM runbook_steps WHERE runbook_id=? AND id NOT IN ({','.join('?' * len(keep))})",
                     (book_id, *keep))
        conn.execute("UPDATE runbooks SET title=? WHERE id=?",
                     (questions._line(title, LIMITS["title"]) or (book["title"] if book else "") or "Steps to run", book_id))
        _touch(conn, book_id, now)
        step = current_step(load(conn, book_id))
        return {"ok": True, "id": book_id, "steps": len(steps), "current": step["title"] if step else None}
    return questions._transaction(conn, work)


def _close(conn, book: dict, now: float) -> None:
    conn.execute("UPDATE runbooks SET state='closed', closed_at=?, version=version+1 WHERE id=?", (now, book["id"]))
    inbox.resolve(conn, book["session_key"], now, (KIND,))


def _refuse(text: str, **more) -> dict:
    return {"ok": False, "text": text, **more}


def _pick(conn, book_id: int, step_id) -> tuple[dict | None, dict | None, dict | None]:
    """(book, its current step, why the click can't count)."""
    book = load(conn, book_id)
    if book is None or book["state"] != "open":
        return book, None, _refuse("This list of steps is closed. Nothing was started.", gone=True)
    step = current_step(book)
    if step["id"] != step_id:
        return book, step, _refuse("That is not the current step any more. Nothing was started.", stale=True)
    if step["state"] in ACTIVE:
        return book, step, _refuse("This step is already running.", stale=True)
    return book, step, None


def run(conn: sqlite3.Connection, book_id: int, step_id: int, fingerprint: str, *, by: str = "", now: float | None = None,
        start=None) -> dict:
    """The user's click: start the current step, if it is the one they saw. Taken once."""
    now = now or time.time()
    reconcile(conn)

    def work():
        book, step, refused = _pick(conn, book_id, step_id)
        if refused:
            return refused
        if step["state"] == "todo" and step["hold"]:
            return _refuse(f"Not yet: the agent checks something first ({step['hold']}).", stale=True)
        cover = covers(step)
        if fingerprint != cover["fingerprint"] or not step["shown"] or step["shown"]["fingerprint"] != fingerprint:
            return _refuse("This step changed since you looked at it. Nothing was started.", stale=True)
        run_id = conn.execute("INSERT INTO runbook_log(runbook_id, step_id, kind, command, fingerprint, clicked_by,"
                              " clicked_at, state, previous) VALUES (?,?,'run',?,?,?,?,'starting',?)",
                              (book_id, step["id"], step["command"], fingerprint, by[:60], now, step["state"])).lastrowid
        conn.execute("UPDATE runbook_steps SET state='starting', run_id=? WHERE id=?", (run_id, step["id"]))
        _touch(conn, book_id, now)
        return {"ok": True, "run": run_id, "key": book["session_key"], "cwd": step["cwd"], "text": f"Started: {step['title']}"}
    result = questions._transaction(conn, work)
    if not result["ok"]:
        return result
    error = (start or _start)(conn, result["key"], result["run"], result["cwd"])
    if error:
        _not_started(conn, result["run"], error)
        return _refuse(f"Not started: {error}.")
    return {"ok": True, "text": result["text"]}


def ack(conn: sqlite3.Connection, book_id: int, step_id: int, fingerprint: str) -> dict:
    """The user looked at what changed in the current step."""
    def work():
        _, step, refused = _pick(conn, book_id, step_id)
        if refused:
            return refused
        now = covers(step)
        if now["fingerprint"] != fingerprint:
            return _refuse("It changed again. Have another look.", stale=True)
        conn.execute("UPDATE runbook_steps SET shown=? WHERE id=?", (json.dumps(now), step["id"]))
        return {"ok": True, "text": ""}
    return questions._transaction(conn, work)


def skip(conn: sqlite3.Connection, book_id: int, step_id: int, *, by: str = "", now: float | None = None, spawn=None) -> dict:
    now = now or time.time()

    def work():
        _, step, refused = _pick(conn, book_id, step_id)
        if refused:
            return refused
        if step["state"] not in STOPPED:
            return _refuse("Only a step that failed or was cut off can be skipped.")
        conn.execute("INSERT INTO runbook_log(runbook_id, step_id, kind, clicked_by, clicked_at, ended_at, state)"
                     " VALUES (?,?,'skip',?,?,?,'skipped')", (book_id, step["id"], by[:60], now, now))
        conn.execute("UPDATE runbook_steps SET state='skipped' WHERE id=?", (step["id"],))
        _touch(conn, book_id, now)
        return {"ok": True, "text": f"Skipped: {step['title']}"}
    return _told(questions._transaction(conn, work), book_id, spawn)


def dismiss(conn: sqlite3.Connection, book_id: int, *, by: str = "", now: float | None = None, spawn=None) -> dict:
    """Close the list. The agent is told, unless every step was done."""
    now = now or time.time()
    reconcile(conn)

    def work():
        book = load(conn, book_id)
        if book is None or book["state"] == "closed":
            return _refuse("This list of steps is closed already.", gone=True)
        if any(s["state"] in ACTIVE for s in book["steps"]):
            return _refuse("A step is running. Stop it first.")
        if book["state"] == "open":
            conn.execute("INSERT INTO runbook_log(runbook_id, kind, clicked_by, clicked_at, ended_at, state)"
                         " VALUES (?,'dismiss',?,?,?,'dismissed')", (book_id, by[:60], now, now))
        _close(conn, book, now)
        return {"ok": True, "text": "Steps closed.", "key": book["session_key"]}
    result = questions._transaction(conn, work)
    if result["ok"]:
        pane = _find_pane(result.pop("key"))
        if pane:
            tabs.tmux("kill-pane", "-t", pane)
    return _told(result, book_id, spawn)


def _told(result: dict, book_id: int, spawn) -> dict:
    if result["ok"]:
        (spawn or _spawn)("tell", str(book_id))
    return result


# ---------------------------------------------------------------- running


def _find_pane(key: str) -> str | None:
    rows = tabs.tmux("list-panes", "-a", "-F", "#{pane_id}\t#{" + PANE_OPTION + "}").splitlines()
    return next((pane for pane, _, owner in (row.partition("\t") for row in rows) if owner == key), None)


def _self(*args: str) -> list[str]:
    return [sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())", "runbook", *args]


def _start(conn: sqlite3.Connection, key: str, run_id: int, cwd: str) -> str | None:
    """Run `runbook exec` in the session's steps pane, opened under the agent's if needed. Returns what went wrong."""
    pane = _find_pane(key)
    if pane is None:
        agent = questions.pane_of(conn, key)
        if agent is None:
            return "the agent's tab is gone"
        pane = tabs.tmux("split-window", "-v", "-d", "-l", "35%", "-t", agent, "-P", "-F", "#{pane_id}", "sleep 60").strip()
        if not pane:
            return "no room for a terminal pane in the agent's tab"
        tabs.tmux("set-option", "-p", "-t", pane, PANE_OPTION, key)
        tabs.tmux("set-option", "-p", "-t", pane, "remain-on-exit", "on")
        tabs.tmux("set-option", "-p", "-t", pane, "remain-on-exit-format", "")   # not "Pane is dead"
    tabs.tmux("set-option", "-p", "-t", pane, RUN_OPTION, str(run_id))
    conn.execute("UPDATE runbook_log SET pane=? WHERE id=?", (pane, run_id))
    # tmux starts the command with the server's environment, not ours: say which tower this is.
    env = [x for name in ("AGENT_TOWER_HOME", "AGENT_TOWER_DB", "AGENT_TOWER_CONFIG", "PYTHONPATH") if name in os.environ
           for x in ("-e", f"{name}={os.environ[name]}")]
    try:
        r = subprocess.run(["tmux", "respawn-pane", "-k", "-t", pane, "-c", cwd, *env, shlex.join(_self("exec", str(run_id)))],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "tmux did not answer"
    return None if r.returncode == 0 else "its terminal pane could not be opened"


def _not_started(conn, run_id: int, error: str) -> None:
    """Back to where the step was before the click: its command never ran."""
    def work():
        row = conn.execute("SELECT * FROM runbook_log WHERE id=? AND state='starting'", (run_id,)).fetchone()
        if row is None:
            return
        now = time.time()
        conn.execute("UPDATE runbook_log SET state='not_started', error=?, ended_at=?, reported_at=? WHERE id=?",
                     (error, now, now, run_id))
        conn.execute("UPDATE runbook_steps SET state=? WHERE id=?", (row["previous"], row["step_id"]))
        _touch(conn, row["runbook_id"], now)
    questions._transaction(conn, work)


def _born(pid: int | None) -> str | None:
    """When the process started, in ticks since boot, and which boot: tells it from a later one with its pid."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        fields = stat[stat.rindex(")") + 2:].split()
        if fields[0] == "Z":
            return None
        return fields[19] + " " + Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except (OSError, ValueError, IndexError):
        return None


def reconcile(conn: sqlite3.Connection, *, now: float | None = None, spawn=None) -> None:
    """Steps that say they run but don't: the machine or the pane went away without a word."""
    now = now or time.time()
    for row in conn.execute("SELECT * FROM runbook_log WHERE state IN ('starting','running')").fetchall():
        if row["state"] == "starting":
            if now - row["clicked_at"] > START_S:
                _not_started(conn, row["id"], "its terminal did not start")
        elif _born(row["pid"]) != row["born"]:
            finish(conn, row["id"], "unknown", error="it was cut off: the machine or its terminal went away", spawn=spawn)


def finish(conn: sqlite3.Connection, run_id: int, state: str, *, code: int | None = None, error: str | None = None,
           now: float | None = None, spawn=None) -> bool:
    now = now or time.time()

    def work():
        row = conn.execute("SELECT * FROM runbook_log WHERE id=? AND state='running'", (run_id,)).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE runbook_log SET state=?, exit_code=?, error=?, ended_at=? WHERE id=?",
                     (state, code, error, now, run_id))
        conn.execute("UPDATE runbook_steps SET state=? WHERE id=?", (state, row["step_id"]))
        _touch(conn, row["runbook_id"], now)
        return row["runbook_id"]
    book_id = questions._transaction(conn, work)
    if book_id is not None:
        (spawn or _spawn)("tell", str(book_id))
    return book_id is not None


def claim(conn: sqlite3.Connection, run_id: int, pid: int) -> dict | None:
    """The pane's side of a click: the step to run, once, and only if it is still the one the user clicked on."""
    def work():
        row = conn.execute("SELECT r.*, s.spec, s.pos FROM runbook_log r JOIN runbook_steps s ON s.id=r.step_id"
                           " WHERE r.id=? AND r.state='starting'", (run_id,)).fetchone()
        if row is None:
            return None
        step = json.loads(row["spec"]) | {"pos": row["pos"]}
        if covers(step)["fingerprint"] != row["fingerprint"]:
            return {"changed": True}
        conn.execute("UPDATE runbook_log SET state='running', started_at=?, pid=?, born=? WHERE id=?",
                     (time.time(), pid, _born(pid), run_id))
        conn.execute("UPDATE runbook_steps SET state='running' WHERE id=?", (row["step_id"],))
        _touch(conn, row["runbook_id"], time.time())
        return step
    return questions._transaction(conn, work)


def execute(conn: sqlite3.Connection, run_id: int, *, spawn=None) -> int:
    """`agent-tower runbook exec` in the steps pane: run the command on this terminal and record how it ended."""
    closed = []
    signal.signal(signal.SIGINT, lambda *_: None)   # Ctrl-C is for the command; a handler, unlike SIG_IGN, is not inherited
    for name in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(name, lambda *_: closed.append(True))
    step = claim(conn, run_id, os.getpid())
    if step is None:
        print("This step is not waiting to be started. Nothing was run.")
        return 1
    if step.get("changed"):
        _not_started(conn, run_id, "it changed at the moment you clicked")
        print("This step changed at the moment you clicked. Nothing was run.")
        return 1
    print(f"{_header(run_id)}· step {step['pos']}: {step['title']}\n$ {step['command']}\n", flush=True)
    try:
        child = subprocess.Popen(["bash", "-lc", step["command"]], cwd=step["cwd"])
    except OSError as error:
        finish(conn, run_id, "failed", code=127, error=f"could not start: {error.strerror}", spawn=spawn)
        return 127
    while True:
        try:
            code = child.wait(timeout=.3)
            break
        except subprocess.TimeoutExpired:
            if closed:
                break
    if closed or (child.returncode == -signal.SIGHUP):
        finish(conn, run_id, "unknown", error="its terminal pane was closed while it ran", spawn=spawn)
        return 129
    code = 128 - code if code < 0 else code
    finish(conn, run_id, "done" if code == 0 else "failed", code=code, spawn=spawn)
    print(f"\n── {'done' if code == 0 else 'failed'}, exit code {code}", flush=True)
    return code


def control(conn: sqlite3.Connection, book_id: int, action: str) -> dict:
    """stop: Ctrl-C in the running step's pane. terminal: put the cursor there, to answer a prompt."""
    book = load(conn, book_id)
    step = next((s for s in book["steps"] if s["state"] == "running"), None) if book else None
    if step is None:
        return _refuse("No step is running.", stale=True)
    if action == "stop":
        tabs.tmux("send-keys", "-t", step["pane"], "C-c")
        return {"ok": True, "text": "Ctrl-C sent."}
    tabs.tmux("select-pane", "-t", step["pane"])
    return {"ok": True, "text": ""}


# ---------------------------------------------------------------- telling the agent


def _took(row) -> str:
    s = int((row["ended_at"] or 0) - (row["started_at"] or row["ended_at"] or 0))
    return f"{s} s" if s < 60 else f"{s // 60} min {s % 60} s"


def message(book: dict, rows: list[dict]) -> str:
    """What is typed into the session: always one line, like the questions' answers."""
    steps = {s["id"]: s for s in book["steps"]}
    said = []
    for r in rows:
        s = steps.get(r["step_id"])
        name = f"Step {s['pos']} ({s['title']})" if s else "A step"
        said.append({"done": f"{name} succeeded, exit 0, {_took(r)}",
                     "failed": f"{name} FAILED, exit {r['exit_code']}, {_took(r)}",
                     "unknown": f"{name} has an UNKNOWN outcome: {r['error']}",
                     "skipped": f"{name} was skipped by the user",
                     "dismissed": "The user closed the list; the steps left will not run"}[r["state"]])
    step = current_step(book)
    if book["state"] == "closed":
        after = ""
    elif step is None:
        after = "All steps are through."
    elif step["state"] in STOPPED:
        after = "The list is stopped."
    elif step["state"] in ACTIVE:
        after = f"Step {step['pos']} is running."
    elif step["hold"]:
        after = f"Step {step['pos']} is locked until you checked: {step['hold']}"
    else:
        after = f"Step {step['pos']} waits for the user."
    text = f"[steps #{book['id']}] " + ". ".join(said[-4:]) + ". " + after
    if len(text) > questions.TYPED_LIMIT:
        text = text[: questions.TYPED_LIMIT - 1] + "…"
    text = text.strip()
    return text + " " if text.endswith(";") else text   # tmux takes a trailing ";" for its command separator


def tell(conn: sqlite3.Connection, home: Path, book_id: int, *, type_text=tabs.send_when_idle,
         timeout: float = TELL_TIMEOUT_S, gone: float = GONE_TIMEOUT_S, poll: float = 5) -> bool:
    """The detached worker: one message about everything that ended since the last one, once the session is idle. One
    worker at a time per list, so two messages never mix in the input box."""
    with open(Path(home) / f"runbook-{book_id}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        deadline, gone_at = time.monotonic() + timeout, time.monotonic() + gone
        while time.monotonic() < deadline:
            rows = [dict(r) for r in conn.execute("SELECT * FROM runbook_log WHERE runbook_id=? AND ended_at IS NOT NULL"
                                                  " AND reported_at IS NULL ORDER BY id", (book_id,))]
            if not rows:
                return True
            book = load(conn, book_id)
            pane = questions.pane_of(conn, book["session_key"])
            if pane is None:
                if time.monotonic() >= gone_at:
                    return False
                time.sleep(poll)
                continue
            gone_at = time.monotonic() + gone
            agent = conn.execute("SELECT session_id FROM agents WHERE key=?", (book["session_key"],)).fetchone()
            if type_text(pane, message(book, rows), timeout=questions.CHECK_S, session=agent["session_id"]):
                conn.executemany("UPDATE runbook_log SET reported_at=? WHERE id=?", [(time.time(), r["id"]) for r in rows])
    return False


def _spawn(*args: str) -> None:
    try:
        subprocess.Popen(_self(*args), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start runbook %s", args[:1])


# ---------------------------------------------------------------- agent-tower runbook


def render(book: dict) -> str:
    """`agent-tower runbook show`: for the agent."""
    lines = [f"Steps #{book['id']}: {book['title']} ({book['state']})"]
    for s in book["steps"]:
        how = [s["state"]]
        if s["state"] in ("done", "failed", "unknown"):
            how += [f"exit {s['exit_code']}" if s["exit_code"] is not None else s["error"] or "", _took(s)]
        if s["state"] == "todo" and s["hold"]:
            how.append(f"locked until you checked: {s['hold']}")
        if s["clicked_by"]:
            how.append(f"started by {s['clicked_by']}")
        lines.append(f"\n{s['pos']}. {s['title']} [{', '.join(filter(None, how))}]\n   $ " + s["command"].replace("\n", "\n     "))
    return "\n".join(lines)


def offer_for(conn, key: str, title: str, steps, *, push=None) -> dict:
    """offer(), for a session whose user can see it."""
    if steps and questions.pane_of(conn, key) is None:
        return {"ok": False, "error": "this session has no tab in the browser terminal, so the panel can't reach the user: "
                                      "ask them to run the commands themselves"}
    agent = conn.execute("SELECT project_path FROM agents WHERE key=?", (key,)).fetchone()
    cwd = agent["project_path"] if agent and agent["project_path"] and os.path.isdir(agent["project_path"]) else None
    result = offer(conn, key, title, steps, cwd=cwd)
    if not result.get("id"):
        return result
    if push is not None:
        try:
            push.after_report(conn, key, "input", "Steps ready to run: " + (load(conn, result["id"])["title"]))
        except Exception:
            log.exception("push failed for %s", key)
    result["next"] = ("The user sees the steps beside this terminal and starts them. Never run them yourself. End your "
                      f"turn: each result arrives as a message starting [steps #{result['id']}].")
    return result


def in_agent() -> bool:
    from .hook import agent_pid
    return any(agent_pid(**kind) for kind in ({}, {"codex": True}, {"opencode": True}))


def cli(cfg, args) -> int:
    from . import db, push, runs

    def out(obj) -> int:
        print(json.dumps(obj, indent=1))
        return 0 if obj.get("ok", True) else 1
    conn = db.connect(cfg.db)
    if args.action == "offer":   # for agents without the MCP tool: {"title", "steps"} on stdin
        from .cli import whoami
        key = args.session or whoami(conn)
        if not key:
            return out({"ok": False, "error": "no session found: pass --session <key>"})
        try:
            data = json.loads(sys.stdin.read() or "{}")
            if not isinstance(data, dict) or "steps" not in data:
                raise ValueError('expected {"title": ..., "steps": [...]}')
            return out(offer_for(conn, runs._top_session(conn, key) or key, data.get("title"), data["steps"], push=push))
        except ValueError as error:
            return out({"ok": False, "error": str(error)})
    if not (args.id or "").isdecimal():
        return out({"ok": False, "error": f"usage: agent-tower runbook {args.action} ID"})
    book_id = int(args.id)
    if args.action == "exec":
        return execute(conn, book_id)
    if args.action == "tell":
        return 0 if tell(conn, cfg.home, book_id) else 1
    if args.action == "show":
        if args.json:
            return out(show(conn, book_id, seen=args.seen and not in_agent()))
        reconcile(conn)
        book = load(conn, book_id)
        print(render(book) if book else "No such list of steps.")
        return 0 if book else 1
    if in_agent():
        return out(_refuse(USER_ONLY))
    data = json.loads(sys.stdin.read() or "{}")   # from window_bar.py
    step, by = data.get("step"), str(data.get("by") or "")
    if args.action == "run":
        return out(run(conn, book_id, step, data.get("fingerprint"), by=by))
    if args.action == "ack":
        return out(ack(conn, book_id, step, data.get("fingerprint")))
    if args.action == "skip":
        return out(skip(conn, book_id, step, by=by))
    if args.action == "dismiss":
        return out(dismiss(conn, book_id, by=by))
    return out(control(conn, book_id, args.action))
