"""Tail training logs on disk and turn epoch lines into runs (no LLM, no changes to the training code).

Configured by `log_watch` entries (config.toml `[[log_watch]]`); the default matches logs written
as `[<seconds>s] epoch <n> ... val NDCG@10 <x>` lines:

    [[log_watch]]
    glob = "~/training-logs/log_train_*.txt"   # or set log_glob in config.toml
    run_id = "log_train_(?P<id>.+)\\.txt$"          # regex on the file name
    epoch = "^\\[(?P<sec>\\d+)s\\] epoch (?P<epoch>-?\\d+)\\b"
    metrics = [["val_ndcg10", "prod50 pools (\\d+\\.\\d+)"], ["val_ndcg10", "val NDCG@10 (\\d+\\.\\d+)"], ...]
    done = "^best val NDCG@10"
    failed = "Traceback|out of memory|CUDA error"
    link = "View run (?P<name>\\S+) .*? at: (?P<url>\\S+)"
    primary = "val_ndcg10"

Epochs are reported as completed-epoch counts (log epoch + 1, so the start-value line `epoch -1` is 0),
matching MLflow's step numbering. Timestamps come from the `[Ns]` prefix anchored to the file's mtime,
so a run discovered late still gets correct per-epoch timing.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field

from . import runs

log = logging.getLogger("agent_tower.logwatch")

NUM = r"(-?\d+(?:\.\d+)?(?:e-?\d+)?)"

DEFAULT_WATCHES = [{
    "glob": "~/training-logs/log_train_*.txt",   # config.log_glob overrides
    "run_id": r"log_train_(?P<id>.+)\.txt$",
    "epoch": r"^\[(?P<sec>\d+)s\] epoch (?P<epoch>-?\d+)\b",
    "metrics": [
        ["val_ndcg10", r"prod50 pools " + NUM],            # selection metric in current logs
        ["val_ndcg10", r"val NDCG@10 " + NUM],              # older logs: single val NDCG
        ["val_ndcg10_harness", r"harness pool " + NUM],
        ["val_ndcg10_warm", r"\(warm " + NUM],
        ["val_ndcg10_cold", r"cold " + NUM + r","],
        ["loss", r"(?<![_\w])loss " + NUM],
        ["val_loss", r"val_loss " + NUM],
    ],
    "done": r"^best val NDCG@10",
    "failed": r"Traceback|out of memory|CUDA error|non-finite",
    "link": r"View run (?P<name>\S+) .*?at: (?P<url>\S+)",
    "epochs_arg": r"--epochs[ =](?P<n>\d+)",
    "primary": "val_ndcg10",
    "max_age_h": 72,
}]


@dataclass
class Watch:
    glob: str
    run_id: re.Pattern
    epoch: re.Pattern
    metrics: list[tuple[str, re.Pattern]]
    done: re.Pattern | None
    failed: re.Pattern | None
    link: re.Pattern | None
    epochs_arg: re.Pattern | None
    primary: str | None
    max_age_h: float
    stale_fail_s: float = 600

    @classmethod
    def from_dict(cls, d: dict) -> "Watch":
        c = lambda k: re.compile(d[k]) if d.get(k) else None  # noqa: E731
        return cls(glob=d["glob"], run_id=re.compile(d.get("run_id") or r"(?P<id>[^/]+)$"),
                   epoch=re.compile(d["epoch"]), metrics=[(n, re.compile(p)) for n, p in d.get("metrics", [])],
                   done=c("done"), failed=c("failed"), link=c("link"), epochs_arg=c("epochs_arg"),
                   primary=d.get("primary"), max_age_h=float(d.get("max_age_h", 72)))


@dataclass
class Parsed:
    epochs: list[dict] = field(default_factory=list)   # {"epoch", "sec", metrics...}
    done: bool = False
    failed: str | None = None
    link: str | None = None
    name: str | None = None


def parse(text: str, w: Watch) -> Parsed:
    out = Parsed()
    for line in text.splitlines():
        line = line.strip()
        m = w.epoch.search(line)
        if m:
            row = {"epoch": int(m.group("epoch")) + 1,
                   "sec": int(m.group("sec")) if "sec" in m.groupdict() and m.group("sec") else None}
            for name, pat in w.metrics:
                if name in row:
                    continue  # first matching pattern wins
                mm = pat.search(line)
                if mm:
                    try:
                        row[name] = float(mm.group(1))
                    except ValueError:
                        pass
            out.epochs.append(row)
            continue
        if w.done and w.done.search(line):
            out.done = True
        if w.failed and not out.failed and w.failed.search(line):
            out.failed = line[:200]
        if w.link and not out.link:
            mm = w.link.search(line)
            if mm:
                out.link = mm.groupdict().get("url") or mm.group(0)
                out.name = mm.groupdict().get("name")
    return out


def _owner(conn: sqlite3.Connection, run_id: str, w: Watch, job_start: float | None) -> tuple[str | None, int | None]:
    """The session that launched the run: its last tool call mentioning the run id before the job
    started. Mentions after the start are someone reading the log, not the owner."""
    rows = conn.execute(
        "SELECT ts, session_id, payload FROM events WHERE event_type='PreToolUse' AND payload LIKE ?"
        " ORDER BY ts", (f"%{run_id}%",)).fetchall()
    if not rows:
        return None, None
    if job_start is None:
        launch = rows[0]
    else:
        before = [r for r in rows if r["ts"] <= job_start + 120]
        if not before:
            return None, None  # only later readers mention it (e.g. launched before the tower was installed)
        launch = before[-1]
    total = None
    if w.epochs_arg:
        for r in ([launch] + rows):
            try:
                cmd = json.dumps(json.loads(r["payload"]).get("tool_input", {}))
            except Exception:
                cmd = r["payload"] or ""
            m = w.epochs_arg.search(cmd)
            if m and r["session_id"] == launch["session_id"]:
                total = int(m.group("n"))
                break
    return launch["session_id"], total


def ensure_state(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS log_files (path TEXT PRIMARY KEY, run_id TEXT, size INTEGER,"
                 " mtime REAL, last_epoch INTEGER, status TEXT)")


def scan(conn: sqlite3.Connection, watches: list[dict], now_ts: float | None = None) -> int:
    """Read new/changed log files; report new epochs and end states. Returns number of points reported."""
    now_ts = now_ts or time.time()
    ensure_state(conn)
    n = 0
    for wd in watches:
        try:
            w = Watch.from_dict(wd)
        except Exception as e:
            log.warning("bad log_watch entry %r: %s", wd, e)
            continue
        for path in glob.glob(os.path.expanduser(w.glob)):
            try:
                st = os.stat(path)
            except OSError:
                continue
            if now_ts - st.st_mtime > w.max_age_h * 3600:
                continue
            prev = conn.execute("SELECT * FROM log_files WHERE path=?", (path,)).fetchone()
            stale = now_ts - st.st_mtime > w.stale_fail_s
            if prev and prev["size"] == st.st_size and prev["mtime"] == st.st_mtime and (
                    prev["status"] != "running" or not stale):
                continue
            m = w.run_id.search(os.path.basename(path))
            if not m:
                continue
            run_id = m.groupdict().get("id") or m.group(0)
            try:
                with open(path, errors="replace") as f:
                    p = parse(f.read(), w)
            except OSError:
                continue
            last_epoch = prev["last_epoch"] if prev else None
            if prev and st.st_size < (prev["size"] or 0):
                last_epoch = None  # file was rewritten (relaunch)
            max_sec = max((e["sec"] for e in p.epochs if e["sec"] is not None), default=None)
            job_start = st.st_mtime - max_sec if max_sec is not None else None
            session, total = _owner(conn, run_id, w, job_start)
            for e in p.epochs:
                if last_epoch is not None and e["epoch"] <= last_epoch:
                    continue
                ts = st.st_mtime - (max_sec - e["sec"]) if (max_sec is not None and e["sec"] is not None) else now_ts
                metrics = {k: v for k, v in e.items() if k not in ("epoch", "sec")}
                runs.report(conn, run_id, reporter=session, name=p.name, epoch=e["epoch"], total_epochs=total,
                            metrics=metrics, primary_metric=w.primary, link=p.link, source="log", ts=ts)
                last_epoch = e["epoch"]
                n += 1
            status = "running"
            if p.done:
                status = "finished"
            elif p.failed and stale:
                status = "failed"  # a relaunch overwrites an old crash log, so wait until it goes quiet
            changed_status = status != "running" and (not prev or prev["status"] != status)
            if changed_status or (prev is None and not p.epochs):
                # end state, or a fresh log with no epochs yet (run is starting up)
                runs.report(conn, run_id, reporter=session, name=p.name, link=p.link, total_epochs=total,
                            primary_metric=w.primary, source="log",
                            status=status if changed_status else None,
                            note={"finished": "training done (best val line in log)",
                                  "failed": p.failed}.get(status), ts=st.st_mtime)
            conn.execute("INSERT OR REPLACE INTO log_files(path, run_id, size, mtime, last_epoch, status)"
                         " VALUES (?,?,?,?,?,?)", (path, run_id, st.st_size, st.st_mtime, last_epoch, status))
    return n
