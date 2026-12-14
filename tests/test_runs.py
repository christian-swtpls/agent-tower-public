import subprocess
import sys

from agent_tower import db, runs, store
from conftest import hook


def test_report_tracks_latest_best_and_points(conn):
    runs.report(conn, "M1", epoch=1, total_epochs=10, metrics={"val_ndcg10": 0.20, "loss": 2.0}, target=0.21, ts=100)
    runs.report(conn, "M1", epoch=2, metrics={"val_ndcg10": 0.22, "loss": 1.5}, ts=200)
    runs.report(conn, "M1", epoch=3, metrics={"val_ndcg10": 0.21, "loss": 1.4}, ts=300)
    (rv,) = runs.load(conn, now_ts=310)
    assert rv.pm == "val_ndcg10" and rv.latest["val_ndcg10"] == 0.21
    assert rv.best["val_ndcg10"] == {"value": 0.22, "epoch": 2, "step": None}
    assert rv.best["loss"]["value"] == 1.4  # loss: lower is better
    assert rv.beat_target is True and rv.epoch_s == 100
    assert rv.eta_s == 7 * 100 - 10
    assert runs.series(conn, "M1", "val_ndcg10") == [0.20, 0.22, 0.21]


def test_lower_is_better_primary(conn):
    runs.report(conn, "L", metrics={"val_loss": 1.0}, ts=1)
    runs.report(conn, "L", metrics={"val_loss": 0.8}, ts=2)
    runs.report(conn, "L", metrics={"val_loss": 0.9}, ts=3)
    (rv,) = runs.load(conn, now_ts=4)
    assert rv.best["val_loss"]["value"] == 0.8


def test_stall_detection(conn):
    for e in range(4):
        runs.report(conn, "S", epoch=e, total_epochs=10, metrics={"val_x": e}, ts=1000 + e * 600)
    (rv,) = runs.load(conn, now_ts=1000 + 3 * 600 + 700)
    assert rv.status == "running"
    (rv,) = runs.load(conn, now_ts=1000 + 3 * 600 + 1300)
    assert rv.status == "stalled" and rv.signals[0][0] == "alert"


def test_finish_and_fail(conn):
    runs.report(conn, "F", epoch=1, metrics={"val_x": 1}, ts=1)
    runs.report(conn, "F", status="failed", note="OOM", ts=2)
    (rv,) = runs.load(conn, now_ts=3)
    assert rv.status == "failed" and not rv.is_active and "OOM" in rv.signals[0][1]


def test_run_attaches_to_top_session_via_watcher_subagent(conn):
    store.ingest_hook(conn, hook("SubagentStart", agent_id="w", agent_type="general-purpose"))
    res = runs.report(conn, "M2", reporter="s1/w", epoch=1, metrics={"val_ndcg10": 0.1})
    assert res["session"] == "s1"


def test_nan_and_garbage_metrics_dropped(conn):
    runs.report(conn, "G", metrics={"a": "nan", "b": "x", "c": "1.5"}, ts=1)
    (rv,) = runs.load(conn, now_ts=2)
    assert rv.latest == {"c": 1.5}


def test_cli_never_fails(cfg):
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, "-m", "agent_tower.cli", "run", "C1", "--epoch", "2/5", "-m", "val_auc=0.7",
                        "--target", "0.69"], capture_output=True, text=True, env=env, timeout=20)
    assert r.returncode == 0 and '"ok": true' in r.stdout
    r = subprocess.run([sys.executable, "-m", "agent_tower.cli", "run", "C1", "--epoch", "notanumber"],
                       capture_output=True, text=True, env=env, timeout=20)
    assert r.returncode == 0 and "ignored error" in r.stderr
    (rv,) = runs.load(db.connect(cfg.db))
    assert rv.row["epoch"] == 2 and rv.row["total_epochs"] == 5


def test_lost_after_hours(conn):
    runs.report(conn, "Q", epoch=1, metrics={"val_x": 1}, ts=0)
    (rv,) = runs.load(conn, now_ts=4 * 3600)
    assert rv.status == "lost" and not rv.is_active
