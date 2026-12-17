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


def test_newest_ignores_older_runs(conn, monkeypatch):
    runs = [{"name": "d", "dagRunId": "old", "startedAt": "2026-01-01T00:00:00Z"},
            {"name": "d", "dagRunId": "new", "startedAt": "2026-01-02T00:00:00Z"}]
    nodes = [{"step": {"id": "a"}, "statusLabel": "succeeded"}, {"step": {"name": "go"}, "statusLabel": "waiting"}]
    monkeypatch.setattr(dagu, "api", lambda path, body=None: {"dagRuns": runs} if "?" in path
                        else {"dagRunDetails": {"statusLabel": "waiting", "nodes": nodes}})
    assert dagu.newest("d", dagu._when("2026-01-01T12:00:00Z")) == {"run": "new", "state": "waiting", "done": 1, "total": 2, "step": "go"}
    assert dagu.newest("d", dagu._when("2026-01-03T00:00:00Z")) is None


def test_a_waiting_step_is_no_news_while_another_still_runs(monkeypatch):
    """Dagu refuses answers until nothing runs any more, so the panel must not ask yet. Names win over ids."""
    nodes = [{"step": {"id": "ok", "name": "Your OK"}, "statusLabel": "waiting"},
             {"step": {"id": "build", "name": "Build the web app"}, "statusLabel": "running"}]
    monkeypatch.setattr(dagu, "api", lambda path, body=None:
                        {"dagRuns": [{"name": "d", "dagRunId": "r", "startedAt": "2026-01-01T12:00:00Z"}]} if "?" in path
                        else {"dagRunDetails": {"statusLabel": "running", "nodes": nodes}})
    now = dagu.newest("d", dagu._when("2026-01-01T12:00:00Z"))
    assert (now["state"], now["step"]) == ("running", "Build the web app")


def test_watch_tells_the_tab_and_the_agent_once_per_state(conn, own, tmp_path, monkeypatch):
    own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at) VALUES ('s','d',1)")
    states = [dict(run="r", state=s, total=2, step=step, done=n) for s, step, n in
              (("running", "a", 0), ("waiting", "go", 1), ("waiting", "go", 1), ("succeeded", None, 2))]
    sent, opened, pushed = [], [], []
    monkeypatch.setattr(dagu, "asks", lambda dag, run: "Release now?")
    monkeypatch.setattr(dagu.push, "notify", lambda conn, home, body, **kw: pushed.append((body, kw["session_key"])))

    def newest(dag, since):
        opened.append([n["body"] for n in inbox.by_session(conn).get("s", {}).get("open", [])])
        if not states:
            dagu.close(conn, own, "s")
            return None
        return states.pop(0)
    monkeypatch.setattr(dagu, "newest", newest)
    dagu.watch(conn, own, tmp_path, 1, type_text=lambda pane, text, **_: sent.append(text) or True, poll=0)
    assert sent == ['[dagu #1] d waits for the user at "go", 1 of 2 steps done.', "[dagu #1] d succeeded, 2 of 2 steps done. Run r."]
    assert pushed == [("d: Release now?", "s")]
    assert opened == [[], [], ["d waits for you: go"], ["d waits for you: go"], []]
    assert all(text.startswith(store.SYNTHETIC_PROMPT_PREFIXES) for text in sent)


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


def test_opened_again_it_shows_the_run_still_going(conn, own, monkeypatch):
    """Or the panel says "no new run yet" over a run that waits for the user, without its question."""
    monkeypatch.setattr(dagu.subprocess, "Popen", lambda *a, **k: None)
    run = {"name": "d", "dagRunId": "r", "startedAt": "2026-01-01T12:00:00Z", "statusLabel": "waiting"}
    monkeypatch.setattr(dagu, "api", lambda path, body=None: {"dagRuns": [run]} if "?" in path else {})
    opened = lambda: own.execute("SELECT opened_at FROM dagu_panels ORDER BY id DESC").fetchone()[0]
    assert dagu.open_for(conn, own, "s", "d")["ok"] and opened() == dagu._when(run["startedAt"])
    run["statusLabel"] = "failed"
    assert dagu.open_for(conn, own, "s", "d")["ok"] and opened() > dagu._when(run["startedAt"])


def test_a_run_from_yesterday_is_still_found(monkeypatch):
    """Dagu lists only today's runs unless it is told since when: one that waits over midnight would be lost."""
    asked = []
    monkeypatch.setattr(dagu, "api", lambda path, body=None: asked.append(path) or {"dagRuns": []})
    dagu.newest("d", 1_000_000_000)
    dagu.going("d")
    since = [int(path.split("fromDate=")[1]) for path in asked]
    assert since[0] <= 1_000_000_000 - 86400 and since[1] <= dagu.time.time() - 86400


def test_the_watcher_ends_with_its_session(conn, own, tmp_path, monkeypatch):
    own.execute("INSERT INTO dagu_panels(session_key, dag, opened_at) VALUES ('s','d',1)")
    monkeypatch.setattr(dagu, "GONE_S", -1)
    monkeypatch.setattr(dagu.questions, "pane_of", lambda conn, key: None)
    dagu.watch(conn, own, tmp_path, 1, poll=0, timeout=5)
    assert own.execute("SELECT closed_at FROM dagu_panels").fetchone()[0]
