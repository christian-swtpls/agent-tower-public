import os
import time

from agent_tower import logwatch, runs, store
from conftest import hook

LOG = """reps_dataset: x
[155s] epoch -1 (= A0' start): val NDCG@10 0.6047
[801s] epoch 0: loss 7.3676  val NDCG@10 harness pool 0.7316 (start 0.4172), prod50 pools 0.7072 (warm 0.7501, cold 0.6492, start 0.4223, SELECTION) [cold queries by model]  val_loss 2.3962  alpha 0.151
[1077s] epoch 1: loss 6.2387  val NDCG@10 harness pool 0.7357 (start 0.4172), prod50 pools 0.7109 (warm 0.7567, cold 0.6490, start 0.4223, SELECTION) [cold queries by model]  val_loss 2.4075
"""
OLD_STYLE = "[300s] epoch 3: loss 5.1  val NDCG@10 0.7077 (start 0.6)\n"


def watch(tmp_path, **kw):
    return [{**logwatch.DEFAULT_WATCHES[0], "glob": str(tmp_path / "log_train_*.txt"), **kw}]


def test_parse_current_and_old_formats():
    w = logwatch.Watch.from_dict(logwatch.DEFAULT_WATCHES[0])
    p = logwatch.parse(LOG + "best val NDCG@10 (prod50 pools) 0.7109\n🏃 View run E65c tag at: https://x/runs/1\n", w)
    assert [e["epoch"] for e in p.epochs] == [0, 1, 2]
    e1 = p.epochs[1]
    assert e1["val_ndcg10"] == 0.7072 and e1["val_ndcg10_harness"] == 0.7316 and e1["loss"] == 7.3676
    assert e1["val_loss"] == 2.3962 and e1["val_ndcg10_warm"] == 0.7501 and e1["val_ndcg10_cold"] == 0.6492
    assert p.epochs[0] == {"epoch": 0, "sec": 155, "val_ndcg10": 0.6047}
    assert p.done and p.name == "E65c" and p.link == "https://x/runs/1"
    (e,) = logwatch.parse(OLD_STYLE, w).epochs
    assert e == {"epoch": 4, "sec": 300, "loss": 5.1, "val_ndcg10": 0.7077}


def test_scan_incremental_timing_and_owner(conn, tmp_path):
    f = tmp_path / "log_train_a1v9.txt"
    f.write_text(LOG)
    mt = time.time()
    os.utime(f, (mt, mt))
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_use_id="L",
                                 tool_input={"command": "python launch.py --tag a1v9 --epochs 20"}), ts=mt - 1200)
    assert logwatch.scan(conn, watch(tmp_path)) == 3
    assert logwatch.scan(conn, watch(tmp_path)) == 0          # unchanged file: nothing new
    (rv,) = runs.load(conn)
    assert rv.row["session_key"] == "s1" and rv.row["total_epochs"] == 20 and rv.row["epoch"] == 2
    assert abs(rv.epoch_s - 461) < 1e-6   # median of 646 s and 276 s, from the [Ns] stamps
    with open(f, "a") as fh:
        fh.write("[1354s] epoch 2: loss 6.09  val NDCG@10 harness pool 0.73 (x), prod50 pools 0.7111 (warm 0.75, cold 0.64, s)\n")
    assert logwatch.scan(conn, watch(tmp_path)) == 1
    (rv,) = runs.load(conn)
    assert rv.row["epoch"] == 3 and rv.best["val_ndcg10"]["value"] == 0.7111


def test_scan_end_states(conn, tmp_path):
    f = tmp_path / "log_train_done.txt"
    f.write_text(LOG + "best val NDCG@10 (prod50 pools) 0.7109 vs start\n")
    logwatch.scan(conn, watch(tmp_path))
    g = tmp_path / "log_train_boom.txt"
    g.write_text(LOG + "Traceback (most recent call last):\n")
    old = time.time() - 1200
    os.utime(g, (old, old))
    logwatch.scan(conn, watch(tmp_path))
    st = {rv.row["run_id"]: rv.status for rv in runs.load(conn)}
    assert st == {"done": "finished", "boom": "failed"}


def test_old_files_ignored(conn, tmp_path):
    f = tmp_path / "log_train_ancient.txt"
    f.write_text(LOG)
    old = time.time() - 100 * 3600
    os.utime(f, (old, old))
    assert logwatch.scan(conn, watch(tmp_path)) == 0


def test_owner_is_launcher_not_later_reader(conn, tmp_path):
    f = tmp_path / "log_train_a1v7.txt"
    f.write_text(LOG)
    mt = time.time()
    os.utime(f, (mt, mt))
    start = mt - 1077
    store.ingest_hook(conn, hook("PreToolUse", sid="launcher", tool_name="Bash", tool_use_id="a",
                                 tool_input={"command": "launch --tag a1v7 --epochs 12"}), ts=start - 60)
    store.ingest_hook(conn, hook("PreToolUse", sid="reader", tool_name="Bash", tool_use_id="b",
                                 tool_input={"command": "tail log_train_a1v7.txt"}), ts=mt)
    logwatch.scan(conn, watch(tmp_path))
    (rv,) = runs.load(conn)
    assert rv.row["session_key"] == "launcher" and rv.row["total_epochs"] == 12


def test_no_owner_when_only_readers(conn, tmp_path):
    f = tmp_path / "log_train_a1v8.txt"
    f.write_text(LOG)
    store.ingest_hook(conn, hook("PreToolUse", sid="reader", tool_name="Bash", tool_use_id="c",
                                 tool_input={"command": "grep epoch log_train_a1v8.txt"}))
    logwatch.scan(conn, watch(tmp_path))
    (rv,) = runs.load(conn)
    assert rv.row["session_key"] is None
