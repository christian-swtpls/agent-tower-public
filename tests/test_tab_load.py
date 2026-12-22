"""What each tab uses (browser/tab_load.py, /system-load?by=tab)."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import tab_load  # noqa: E402
import window_bar  # noqa: E402


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name, value in (("_baseline", None), ("_reading", None), ("_sizes", {}), ("_worktrees", {}), ("_measuring", None)):
        monkeypatch.setattr(tab_load, name, value)
    monkeypatch.setattr(tab_load, "SAMPLE_S", 0)


def fake_proc(root, pid, parent, jiffies=0, start=5, mem=0, cmd="", env="", comm="node"):
    folder = root / str(pid)
    folder.mkdir(exist_ok=True)
    fields = ["S", str(parent), *["0"] * 9, str(jiffies), "0", *["0"] * 6, str(start)]
    (folder / "stat").write_text(f"{pid} ({comm}) {' '.join(fields)}\n")
    (folder / "smaps_rollup").write_text(f"Pss: 999999 kB\nPss_Anon: {mem} kB\nPss_File: 5000 kB\nPss_Shmem: 24 kB\n")
    (folder / "cmdline").write_bytes(cmd.replace(" ", "\0").encode())
    (folder / "environ").write_bytes(env.replace(" ", "\0").encode())


def test_processes_count_for_the_pane_they_descend_from():
    procs = {1: (0, 1, 0), 10: (1, 1, 0), 11: (10, 1, 0), 12: (11, 1, 0), 20: (1, 1, 0), 21: (20, 1, 0), 30: (1, 1, 0),
             40: (1, 1, 0), 41: (40, 1, 0)}
    owner = tab_load.assign(procs, {10: "@1", 99: "@9"}, {20}, lambda pid: "@2" if pid == 40 else None)
    assert owner == {1: None, 10: "@1", 11: "@1", 12: "@1", 20: "chrome", 21: "chrome", 30: None, 40: "@2", 41: "@2"}


def test_assign_survives_a_parent_loop():
    assert tab_load.assign({5: (6, 1, 0), 6: (5, 1, 0)}, {}, set(), lambda pid: None) == {5: None, 6: None}


def test_usage_shares_the_machine_between_tabs_chrome_and_the_rest(monkeypatch, tmp_path):
    monkeypatch.setattr(tab_load, "PROC", tmp_path)
    (tmp_path / "stat").write_text("cpu 100 0 0 900 0 0 0 0\n")
    fake_proc(tmp_path, 1, 0)
    fake_proc(tmp_path, 10, 1, jiffies=50, mem=1000, comm="a) b (c")
    fake_proc(tmp_path, 20, 1, jiffies=10, mem=2000, cmd=f"chrome --remote-debugging-port={tab_load.CHROME_PORT}")
    fake_proc(tmp_path, 30, 1, jiffies=5, mem=10, env="TMUX=/tmp/tmux-1000/default,77,0 TMUX_PANE=%3")
    fake_proc(tmp_path, 31, 1, jiffies=5, mem=10, env="TMUX=/tmp/tmux-1000/default,66,0 TMUX_PANE=%3")   # an older tmux
    panes = [("@1", "%1", 10), ("@3", "%3", 98)]
    tab_load.usage(panes, "77")

    (tmp_path / "stat").write_text("cpu 180 0 0 1020 0 0 0 0\n")   # 200 jiffies later, 80 of them busy
    fake_proc(tmp_path, 10, 1, jiffies=70, mem=1000, comm="a) b (c")
    fake_proc(tmp_path, 12, 10, jiffies=10, start=900, mem=500)    # new since the last reading
    fake_proc(tmp_path, 20, 1, jiffies=30, mem=2000, cmd=f"chrome --remote-debugging-port={tab_load.CHROME_PORT}")
    monkeypatch.setattr(tab_load, "_reading", None)
    seen = tab_load.usage(panes, "77")
    assert seen["busy"] == 40
    assert seen["rows"]["@1"] == {"cpu": 15.0, "mem_kb": 1548}
    assert seen["rows"]["chrome"] == {"cpu": 10.0, "mem_kb": 2024}
    assert seen["rows"]["@3"] == {"cpu": 0.0, "mem_kb": 34}
    assert tab_load.usage(panes, "77") is seen   # a second page shares the reading


def wait_until_measured(dirs):
    for _ in range(200):
        rows, measuring = tab_load.folders(dirs)
        if not measuring:
            return rows
        time.sleep(0.02)
    raise AssertionError("still measuring")


def test_folders_lists_checkouts_once_and_who_works_in_them(monkeypatch, tmp_path):
    repo, inner, cache = tmp_path / "repo", tmp_path / "repo/.trees/[x]", tmp_path / "cache"
    for folder in (repo / ".git", repo / "src", inner, cache):
        folder.mkdir(parents=True)
    (inner / ".git").write_text("gitdir: elsewhere")
    (repo / "big").write_bytes(b"x" * 300_000)
    (inner / "big").write_bytes(b"x" * 900_000)
    monkeypatch.setattr(tab_load, "cache_folders", lambda: [str(cache)])
    monkeypatch.setattr(tab_load, "worktrees", lambda top: [str(repo), str(inner)])
    rows = wait_until_measured({"@1": {str(repo / "src")}, "@2": {str(inner)}, "@3": {"/"}})
    assert [(r["path"], r["cache"], r["windows"]) for r in rows] == [
        (str(inner), False, ["@2"]), (str(repo), False, ["@1"]), (str(cache), True, [])]
    assert rows[0]["kb"] >= 870 and 290 <= rows[1]["kb"] < 600   # the worktree inside is not counted twice


def test_other_workspaces_are_one_row_without_names(monkeypatch):
    monkeypatch.setattr(window_bar, "session_workspaces", lambda: {"main": "", "second": "", "client": "/w/client"})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *a: "77\n" if a[0] == "display-message" else
                        "@1\t%1\t10\tmain\tbuild\n@1\t%1\t10\tmain__abcd1234\tbuild\n@2\t%2\t20\tsecond\tdocs\n"
                        "@3\t%3\t30\tclient\tsecret-project\n")
    rows = {"@1": {"cpu": 10.0, "mem_kb": 2**20}, "@3": {"cpu": 5.0, "mem_kb": 2**19}, "chrome": {"cpu": 1.0, "mem_kb": 0},
            None: {"cpu": 2.0, "mem_kb": 2**20}}
    monkeypatch.setattr(tab_load, "usage", lambda panes, server: {
        "rows": rows, "busy": 30.0, "dirs": {"@1": {"/r"}, "@3": {"/w/client"}}})
    asked = []
    monkeypatch.setattr(tab_load, "folders", lambda dirs: asked.append(dirs) or (
        [{"path": str(Path.home() / "r"), "kb": 2**21, "cache": False, "windows": ["@1"]}], False))
    monkeypatch.setattr(window_bar, "system_memory_and_disk", lambda: {"mem_gb": [4.0, 8.0], "disk_gb": [10.0, 20.0]})
    seen = window_bar.load_by_tab("main__abcd1234")
    assert [(t["name"], t["here"], t["cpu"], t["mem_gb"]) for t in seen["tabs"]] == [("build", True, 10.0, 1.0), ("docs", False, 0, 0.0)]
    assert seen["elsewhere"] == {"cpu": 5.0, "mem_gb": 0.5}
    assert seen["rest"] == {"cpu": 14.0, "mem_gb": 2.5}
    assert seen["folders"] == [{"path": "~/r", "gb": 2.0, "cache": False, "tabs": ["build"]}] and seen["disk_rest_gb"] == 8.0
    assert asked == [{"@1": {"/r"}}] and "secret-project" not in str(seen)


def test_a_dagu_run_counts_for_the_tab_that_started_it(monkeypatch, tmp_path):
    import sqlite3
    with sqlite3.connect(tmp_path / "dagu.db") as d:
        d.execute("CREATE TABLE dagu_panels(session_key TEXT, run_id TEXT)")
        d.execute("INSERT INTO dagu_panels VALUES ('s1', 'run1')")
    with sqlite3.connect(tmp_path / "tower.db") as t:
        t.execute("CREATE TABLE agents(key TEXT, tmux_pane TEXT)")
        t.execute("INSERT INTO agents VALUES ('s1', '%7')")
    lines = {10: "dagu start-all --port 1", 11: "/x/bin/dagu start --params-stdin -q --run-id=run1 --source-file=g.yaml",
             12: "/x/bin/dagu start -q --run-id=other", 13: "node test.js"}
    monkeypatch.setattr(tab_load, "command_line", lambda pid: lines.get(pid, ""))
    procs = {10: (1, 0, 0), 11: (10, 0, 0), 12: (10, 0, 0), 13: (11, 0, 0)}
    assert tab_load.dagu_panes(procs, home=tmp_path) == {11: "%7"}   # a run no session opened stays unowned
    owner = tab_load.assign(procs, {}, set(), lambda pid: {"%7": "@3"}.get(tab_load.dagu_panes(procs, home=tmp_path).get(pid)))
    assert owner[13] == "@3" and owner[11] == "@3" and owner[10] is None and owner[12] is None


def test_dagu_panes_without_databases_is_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(tab_load, "command_line", lambda pid: "dagu start --run-id=r")
    assert tab_load.dagu_panes({1: (0, 0, 0)}, home=tmp_path) == {}
