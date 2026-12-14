"""Training runs (MLflow-style): epochs, metrics, best vs target, stall detection.

Runs are reported either by an agent (MCP `run_progress`) or by any script via
`agent-tower run ...` (no LLM, e.g. from mlflow_logs.py). Each run is attached
to the top-level Claude session that launched it, when that can be determined.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

from .store import clip, ensure_known, get_agent, insert_event, now, one_line, tx

RUN_STATUSES = ("running", "finished", "failed", "stopped")


def _top_session(conn, key: str | None) -> str | None:
    seen = set()
    while key and key not in seen:
        seen.add(key)
        a = get_agent(conn, key)
        if not a or not a["parent_key"]:
            return key
        key = a["parent_key"]
    return key


def _lower_is_better(metric: str) -> bool:
    m = metric.lower()
    return any(x in m for x in ("loss", "error", "rmse", "mae", "perplexity", "latency"))


def _num(v: Any) -> float | None:
    try:
        f = float(v)
        return f if f == f else None  # drop NaN
    except (TypeError, ValueError):
        return None


def report(conn: sqlite3.Connection, run_id: str, *, reporter: str | None = None, name: str | None = None,
           epoch: int | None = None, total_epochs: int | None = None, step: int | None = None,
           metrics: dict | None = None, status: str | None = None, primary_metric: str | None = None,
           higher_is_better: bool | None = None, target: float | None = None, link: str | None = None,
           note: str | None = None, source: str = "mcp", ts: float | None = None) -> dict:
    ts = now() if ts is None else ts
    if status and status not in RUN_STATUSES:
        raise ValueError(f"status must be one of {RUN_STATUSES}")
    metrics = {str(k): f for k, v in (metrics or {}).items() if (f := _num(v)) is not None}
    run_id = clip(run_id, 200)
    with tx(conn):
        if reporter:
            ensure_known(conn, reporter, ts)
        session = _top_session(conn, reporter)
        r = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if r is None:
            conn.execute(
                "INSERT INTO runs(run_id, session_key, reporter_key, name, status, started_at, updated_at, metrics, best)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, session, reporter, clip(name or run_id, 200), "running", ts, ts, "{}", "{}"))
            r = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        latest = json.loads(r["metrics"] or "{}")
        best = json.loads(r["best"] or "{}")
        pm = primary_metric or r["primary_metric"]
        if not pm and metrics:
            pm = next((k for k in metrics if k.lower().startswith("val")), next(iter(metrics)))
        hib = higher_is_better if higher_is_better is not None else (
            bool(r["higher_is_better"]) if r["higher_is_better"] is not None else (not _lower_is_better(pm) if pm else True))
        for k, v in metrics.items():
            latest[k] = v
            better_hi = not _lower_is_better(k) if k != pm else hib
            b = best.get(k)
            if b is None or (v > b["value"] if better_hi else v < b["value"]):
                best[k] = {"value": v, "epoch": epoch, "step": step}
        f: dict[str, Any] = {"updated_at": ts, "metrics": json.dumps(latest), "best": json.dumps(best),
                             "primary_metric": pm, "higher_is_better": int(hib)}
        if session and not r["session_key"]:
            f["session_key"] = session
        if reporter and not r["reporter_key"]:
            f["reporter_key"] = reporter
        if name:
            f["name"] = clip(name, 200)
        if epoch is not None:
            if r["epoch"] is None or epoch != r["epoch"]:
                f["epoch_changed_at"] = ts
            f["epoch"] = epoch
        if total_epochs is not None:
            f["total_epochs"] = total_epochs
        if step is not None:
            f["step"] = step
        if target is not None:
            f["target"] = target
        if link:
            f["link"] = clip(link, 500)
        if note is not None:
            f["note"] = clip(note, 500)
        if status:
            f["status"] = status
            f["ended_at"] = ts if status != "running" else None
        elif r["status"] != "running" and (epoch is not None or metrics):
            f["status"], f["ended_at"] = "running", None  # resumed
        conn.execute(f"UPDATE runs SET {', '.join(k + '=?' for k in f)} WHERE run_id=?", (*f.values(), run_id))
        if metrics or epoch is not None or step is not None:
            conn.execute("INSERT INTO run_points(run_id, ts, epoch, step, metrics) VALUES (?,?,?,?,?)",
                         (run_id, ts, epoch, step, json.dumps(metrics)))
        summary = " ".join(filter(None, [
            run_id, f"ep {epoch}/{total_epochs or r['total_epochs'] or '?'}" if epoch is not None else None,
            " ".join(f"{k}={v:.4g}" for k, v in list(metrics.items())[:4]) or None, status]))
        insert_event(conn, ts=ts, agent=session or reporter, session_id=session.split("/")[0] if session else None,
                     event_type="run_progress", source=source, summary=summary,
                     payload={"run_id": run_id, "epoch": epoch, "total_epochs": total_epochs, "step": step,
                              "metrics": metrics, "status": status, "note": note})
        if session:
            conn.execute("UPDATE agents SET last_activity_at=max(last_activity_at, ?) WHERE key=?", (ts, session))
    return {"ok": True, "run_id": run_id, "session": session, "best": best.get(pm) if pm else None}


# ------------------------------------------------------------------ view ----

@dataclass
class RunView:
    row: dict
    latest: dict
    best: dict
    status: str               # running | stalled | finished | failed | stopped
    epoch_s: float | None     # median seconds per epoch
    eta_s: float | None
    beat_target: bool | None
    signals: list[tuple[str, str]] = field(default_factory=list)   # (level, text)

    @property
    def key(self) -> str:
        return "run:" + self.row["run_id"]

    @property
    def pm(self) -> str | None:
        return self.row["primary_metric"]

    @property
    def is_active(self) -> bool:
        return self.status in ("running", "stalled")


def epoch_durations(points: list[sqlite3.Row]) -> list[float]:
    """Seconds between the first report of consecutive epochs."""
    firsts: dict[int, float] = {}
    for p in points:
        if p["epoch"] is not None and p["epoch"] not in firsts:
            firsts[p["epoch"]] = p["ts"]
    eps = sorted(firsts)
    return [(firsts[b] - firsts[a]) / max(1, b - a) for a, b in zip(eps, eps[1:]) if firsts[b] > firsts[a]]


def load(conn: sqlite3.Connection, now_ts: float | None = None, stall_min_s: float = 600,
         stall_factor: float = 2.0, lost_after_s: float = 3 * 3600) -> list[RunView]:
    now_ts = now_ts or time.time()
    out = []
    for r in conn.execute("SELECT * FROM runs ORDER BY updated_at DESC"):
        r = dict(r)
        pts = conn.execute("SELECT ts, epoch FROM run_points WHERE run_id=? ORDER BY id", (r["run_id"],)).fetchall()
        durs = epoch_durations(pts)
        med = statistics.median(durs) if durs else None
        status = r["status"]
        sig: list[tuple[str, str]] = []
        since_epoch = now_ts - (r["epoch_changed_at"] or r["started_at"])
        since_update = now_ts - r["updated_at"]
        if status == "running" and since_update > lost_after_s:
            status = "lost"   # nothing heard for hours: the job or its log sync is gone
            sig.append(("info", f"no updates for {int(since_update // 3600)}h; treated as ended"))
        elif status == "running":
            limit = max(stall_min_s, stall_factor * med) if med else max(stall_min_s, 1800)
            if since_epoch > limit and since_update > stall_min_s / 2:
                status = "stalled"
                sig.append(("alert", f"no new epoch for {int(since_epoch // 60)}m"
                                     + (f" (usual {int(med // 60)}m)" if med else "")))
            elif since_epoch > limit:
                sig.append(("warn", f"epoch {r['epoch']} taking {int(since_epoch // 60)}m"
                                    + (f" (usual {int(med // 60)}m)" if med else "")))
        if status == "failed":
            sig.append(("alert", "run failed" + (f": {r['note']}" if r["note"] else "")))
        eta = None
        if status in ("running", "stalled") and med and r["total_epochs"] and r["epoch"] is not None:
            eta = max(0.0, (r["total_epochs"] - r["epoch"]) * med - since_epoch)
        latest = json.loads(r["metrics"] or "{}")
        best = json.loads(r["best"] or "{}")
        beat = None
        pm = r["primary_metric"]
        if r["target"] is not None and pm and pm in best:
            b = best[pm]["value"]
            beat = b > r["target"] if r["higher_is_better"] else b < r["target"]
            if beat:
                sig.append(("info", f"best {pm} {b:.4g} beats target {r['target']:.4g}"))
        out.append(RunView(row=r, latest=latest, best=best, status=status, epoch_s=med, eta_s=eta,
                           beat_target=beat, signals=sig))
    return out


SPARK = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float], width: int = 24) -> str:
    vals = [v for v in values if v is not None][-width:]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return SPARK[3] * len(vals)
    return "".join(SPARK[int((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in vals)


def series(conn: sqlite3.Connection, run_id: str, metric: str, limit: int = 200) -> list[float]:
    """Last value per epoch (or per point when epochs are absent)."""
    rows = conn.execute("SELECT epoch, metrics FROM run_points WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    by_epoch: dict = {}
    free: list[float] = []
    for r in rows:
        v = json.loads(r["metrics"] or "{}").get(metric)
        if v is None:
            continue
        if r["epoch"] is None:
            free.append(v)
        else:
            by_epoch[r["epoch"]] = v
    vals = [by_epoch[k] for k in sorted(by_epoch)] if by_epoch else free
    return vals[-limit:]


def progress_bar(epoch: int | None, total: int | None, width: int = 10) -> str:
    if epoch is None or not total:
        return ""
    frac = max(0.0, min(1.0, epoch / total))
    full = int(frac * width)
    return "█" * full + "░" * (width - full)


def fmt_metric(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:.4f}" if abs(v) < 10 else f"{v:.4g}"


def describe_short(rv: RunView) -> str:
    pm = rv.pm
    if not pm:
        return ""
    s = f"{pm} {fmt_metric(rv.latest.get(pm))}"
    if pm in rv.best:
        s += f" (best {fmt_metric(rv.best[pm]['value'])})"
    if rv.row["target"] is not None:
        s += f" vs {fmt_metric(rv.row['target'])}"
    return one_line(s, 120)
