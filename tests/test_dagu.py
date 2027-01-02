import pytest

from agent_tower import dagu, db, inbox, store


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_DAGU_URL", "http://127.0.0.1:18090/apps/18090")
    conn = db.connect(tmp_path / "t.db")
    store.ingest_hook(conn, {"hook_event_name": "SessionStart", "session_id": "s", "cwd": "/tmp"}, {"tmux_pane": "%1"})
    monkeypatch.setattr(dagu.questions, "pane_of", lambda conn, key: "%1")
    return conn


@pytest.fixture
def own(tmp_path):
    return dagu.store_in(tmp_path)


def test_only_a_local_dagu_under_its_web_tab_path(monkeypatch):
    for url, ok in (("http://127.0.0.1:18090/apps/18090", True), ("http://127.0.0.1:18090/apps/18091", False),
                    ("http://example.com:18090/apps/18090", False), ("", False)):
        monkeypatch.setenv("AGENT_TOWER_DAGU_URL", url)
        assert (dagu.base() is not None) == ok


def test_open_refuses_without_dagu_or_with_a_path_for_a_name(conn, own, tmp_path, monkeypatch):
    assert not dagu.open_for(conn, own, "s", "../x")["ok"]
    monkeypatch.delenv("AGENT_TOWER_DAGU_URL")
    monkeypatch.setattr(dagu, "load_config", lambda: type("C", (), {"home": tmp_path}))
    assert "no Dagu" in dagu.open_for(conn, own, "s", "d")["error"]


def test_a_failing_push_does_not_stop_the_watcher(conn, tmp_path, monkeypatch):
    def down(dag, run):
        raise OSError("Dagu restarts")
    monkeypatch.setattr(dagu, "asks", down)
    dagu.ping(conn, tmp_path, "s", "d", {"run": "r", "step": "go"})


def test_open_passes_plain_values_to_the_run(conn, own, monkeypatch):
    calls = []
    monkeypatch.setattr(dagu, "api", lambda path, body=None: calls.append((path, body)) or {})
    monkeypatch.setattr(dagu.questions, "pane_of", lambda conn, key: "%1")
    monkeypatch.setattr(dagu.subprocess, "Popen", lambda *a, **k: None)
    assert dagu.open_for(conn, own, "s", "d", start=True, params=["EXT=chat", "REF=origin/x"])["ok"]
    assert calls[-1] == ("/dags/d/start", {"params": "EXT=chat REF=origin/x"})
    for bad in (["EXT=a b"], ['X="1"'], ["nope"], ["X=$(id)"]):
        assert not dagu.open_for(conn, own, "s", "d", start=True, params=bad)["ok"]
    assert not dagu.open_for(conn, own, "s", "d", params=["EXT=chat"])["ok"]


T0 = "2026-01-01T12:00:00Z"


class Dagu:
    """Dagu's API with the runs a test wants: {run: (workflow, state, waiting or running step, params)}."""

    def __init__(self, monkeypatch):
        self.runs, self.asked, self.started = {}, [], []
        monkeypatch.setattr(dagu, "api", self)
        monkeypatch.setattr(dagu.subprocess, "Popen", lambda *a, **k: None)
        monkeypatch.setattr(dagu.push, "notify", lambda *a, **k: None)
        monkeypatch.setattr(dagu, "SETTLE_S", 0)

    def __call__(self, path, body=None):
        self.asked.append(path)
        if path.endswith("/start"):
            run = f"new{len(self.started)}"
            self.started.append(path)
            self.runs[run] = (path.split("/")[2], "running", "a", (body or {}).get("params", ""))
            return {"dagRunId": run}
        if path.startswith("/dag-runs?"):
            dag = path.split("name=")[1].split("&")[0]
            return {"dagRuns": [{"name": d, "dagRunId": run, "startedAt": dagu.dt.datetime.now(dagu.dt.timezone.utc).isoformat(),
                                 "statusLabel": state} for run, (d, state, *_) in self.runs.items() if d == dag]}
        if path.startswith("/dag-runs/"):
            _, state, step, params = self.runs[path.rsplit("/", 1)[1]]
            nodes = [{"step": {"id": "x"}, "statusLabel": "succeeded"}, {"step": {"name": step}, "statusLabel": state}]
            return {"dagRunDetails": {"statusLabel": state, "nodes": nodes, "params": params}}
        return {}


def turn(conn, own, home, steps, sent):
    """The watcher, with one of `steps` done before each look; after the last one its rows are closed."""
    steps = list(steps)

    def sleep(_):
        if steps:
            steps.pop(0)()
        else:
            dagu.close(conn, own, "s")
    old, dagu.time.sleep = dagu.time.sleep, sleep
    try:
        dagu.watch(conn, own, home, "s", type_text=lambda pane, text, **_: sent.append(text) or True, poll=0)
    finally:
        dagu.time.sleep = old


def rows(own):
    return [(r["dag"], r["run_id"], r["state"]) for r in own.execute("SELECT * FROM dagu_panels WHERE closed_at IS NULL ORDER BY id")]


def test_a_waiting_step_is_no_news_while_another_still_runs(monkeypatch):
    """Dagu refuses answers until nothing runs any more, so the panel must not ask yet. Names win over ids."""
    nodes = [{"step": {"id": "ok", "name": "Your OK"}, "statusLabel": "waiting"},
             {"step": {"id": "build", "name": "Build the web app"}, "statusLabel": "running"}]
    monkeypatch.setattr(dagu, "api", lambda path, body=None: {"dagRunDetails": {"statusLabel": "running", "nodes": nodes}})
    now = dagu.look("d", "r")
    assert (now["state"], now["step"], now["ended"]) == ("running", "Build the web app", None)


def test_several_runs_each_with_their_own_news(conn, own, tmp_path, monkeypatch):
    """Two runs of one workflow and one of another: opening the next one must not lose the first."""
    d, sent = Dagu(monkeypatch), []
    for name, params in (("deploy", ["EXT=geo"]), ("deploy", ["EXT=map"]), ("tests", [])):
        assert dagu.open_for(conn, own, "s", name, start=True, params=params)["ok"]
    assert [r[:2] for r in rows(own)] == [("deploy", "new0"), ("deploy", "new1"), ("tests", "new2")]
    questions_open = lambda: [n["body"] for n in inbox.by_session(conn).get("s", {}).get("open", [])]
    seen = []

    def to(run, state, step="go"):
        return lambda: d.runs.__setitem__(run, (d.runs[run][0], state, step, d.runs[run][3]))
    both = lambda: (to("new0", "waiting")(), to("new1", "waiting")())
    turn(conn, own, tmp_path, [both, lambda: seen.append(questions_open()), to("new0", "succeeded"), lambda: None,
                               lambda: seen.append(questions_open()), to("new2", "failed", "t"), lambda: None], sent)
    assert sorted(seen[0]) == ["Dagu waits for you: go · deploy EXT=geo", "Dagu waits for you: go · deploy EXT=map"]
    assert seen[1] == ["Dagu waits for you: go · deploy EXT=map"]   # geo's answer did not close map's question
    assert sent == ['[dagu #1] deploy EXT=geo waits for the user at "go", 1 of 2 steps done.',
                    '[dagu #2] deploy EXT=map waits for the user at "go", 1 of 2 steps done.',
                    "[dagu #1] deploy EXT=geo succeeded, 2 of 2 steps done. Run new0.",
                    '[dagu #3] tests failed at "t", 1 of 2 steps done. Run new2.']
    assert all(text.startswith(store.SYNTHETIC_PROMPT_PREFIXES) for text in sent)
    assert questions_open() == []


def test_a_run_started_in_dagus_page_gets_its_own_row(conn, own, tmp_path, monkeypatch):
    d = Dagu(monkeypatch)
    dagu.open_for(conn, own, "s", "d")               # nothing runs yet: the row waits for the first run
    assert rows(own) == [("d", None, None)]
    found = []
    turn(conn, own, tmp_path, [lambda: d.runs.update(a=("d", "running", "x", "")), lambda: found.append(rows(own)),
                               lambda: d.runs.update(b=("d", "running", "x", "")), lambda: None, lambda: None,
                               lambda: found.append(rows(own))], [])
    assert [r[1] for r in found[0]] == ["a"] and [r[1] for r in found[1]] == ["a", "b"]


def test_another_sessions_run_is_not_taken(conn, own, tmp_path, monkeypatch):
    d = Dagu(monkeypatch)
    dagu.open_for(conn, own, "s", "d", start=True)
    d.runs["theirs"] = ("d", "running", "x", "")
    own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, run_id) VALUES ('other','d',1,'theirs')")
    found = []
    turn(conn, own, tmp_path, [lambda: None, lambda: None, lambda: found.append(dagu.by_session(tmp_path))], [])
    assert [f["run"] for f in found[0]["s"]] == ["new0"]


def test_opened_again_it_keeps_the_row_of_the_run_still_going(conn, own, monkeypatch):
    """Or the panel says "no new run yet" over a run that waits for the user, without its question."""
    d = Dagu(monkeypatch)
    d.runs["r"] = ("d", "waiting", "go", "")
    first = dagu.open_for(conn, own, "s", "d")
    assert first["ok"] and dagu.open_for(conn, own, "s", "d")["id"] == first["id"] and rows(own) == [("d", "r", None)]


def test_a_run_from_yesterday_is_still_found(monkeypatch):
    """Dagu lists only today's runs unless it is told since when: one that waits over midnight would be lost."""
    d = Dagu(monkeypatch)
    dagu.since("d", 1_000_000_000)
    dagu.going("d")
    asked = [int(path.split("fromDate=")[1]) for path in d.asked]
    assert asked[0] <= 1_000_000_000 - 86400 and asked[1] <= dagu.time.time() - 86400


def test_the_watcher_ends_with_its_session(conn, own, tmp_path, monkeypatch):
    own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at) VALUES ('s','d',1)")
    monkeypatch.setattr(dagu, "GONE_S", -1)
    monkeypatch.setattr(dagu.questions, "pane_of", lambda conn, key: None)
    dagu.watch(conn, own, tmp_path, "s", poll=0, timeout=5)
    assert rows(own) == []


def test_only_a_run_that_ended_is_put_away(conn, own, tmp_path):
    for state in ("running", "waiting", "failed"):
        own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, run_id, state) VALUES ('s','d',1,?,?)", (state, state))
    assert [dagu.dismiss(conn, own, n)["ok"] for n in (1, 2, 3, 99)] == [False, False, True, True]
    assert [r[1] for r in rows(own)] == ["running", "waiting"]


def test_a_run_that_went_well_leaves_by_itself_but_never_the_last(conn, own, tmp_path, monkeypatch):
    Dagu(monkeypatch)
    for run in ("a", "b"):
        own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, run_id, state, ended_at) VALUES ('s','d',?,?,'succeeded',1)", (dagu.time.time(), run))
    found = []
    monkeypatch.setattr(dagu, "follow", lambda *a: None)
    turn(conn, own, tmp_path, [lambda: found.append([r[1] for r in rows(own)])], [])
    assert found == [["b"]]


def test_a_database_from_before_several_runs(tmp_path):
    old = dagu.sqlite3.connect(tmp_path / "dagu.db")
    old.execute("CREATE TABLE dagu_panels (id INTEGER PRIMARY KEY AUTOINCREMENT, session_key TEXT NOT NULL, dag TEXT NOT NULL,"
                " opened_at REAL NOT NULL, closed_at REAL, run_id TEXT, state TEXT, total INTEGER, step TEXT, done INTEGER)")
    old.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, run_id) VALUES ('s','d',1,'r')")
    old.commit()
    for _ in range(2):
        row = dagu.store_in(tmp_path).execute("SELECT * FROM dagu_panels").fetchone()
    assert (row["run_id"], row["params"], row["ended_at"]) == ("r", None, None)


def test_a_failed_run_a_later_run_replaced_no_longer_counts(tmp_path, monkeypatch):
    """The 17:25 case: two starts 2 s apart, the second aborted at "target busy" while the first succeeded; then a
    deploy of another extension runs. Only a failure nothing replaced still says how things stand."""
    monkeypatch.setenv("AGENT_TOWER_DAGU_URL", "http://127.0.0.1:18095/apps/18095")
    own = dagu.store_in(tmp_path)

    def row(dag, params, state, opened, ended=None, closed=None, run="r"):
        own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at, closed_at, run_id, state, params, ended_at) "
                    "VALUES ('s1', ?, ?, ?, ?, ?, ?, ?)", (dag, opened, closed, f"{run}{opened}", state, params, ended))
    row("to-staging", "PR=1", "failed", 1, ended=2)
    row("to-staging", "PR=1", "succeeded", 3, ended=4, closed=5)          # put away, still replaces the failure
    row("to-staging", "PR=2", "failed", 6, ended=7)                       # nothing replaced it
    row("deploy-extension", "EXT=sendcloud", "succeeded", 10, ended=200)
    row("deploy-extension", "EXT=sendcloud", "aborted", 12, ended=16)
    row("deploy-extension", "EXT=map", "failed", 20, ended=30)
    row("deploy-extension", "EXT=map", "running", 40)
    got = {(r["dag"], r["params"], r["state"]): r["superseded"] for r in dagu.by_session(tmp_path)["s1"]}
    assert got == {("to-staging", "PR=1", "failed"): True, ("to-staging", "PR=2", "failed"): False,
                   ("deploy-extension", "EXT=sendcloud", "succeeded"): False,
                   ("deploy-extension", "EXT=sendcloud", "aborted"): True,
                   ("deploy-extension", "EXT=map", "failed"): True, ("deploy-extension", "EXT=map", "running"): False}
