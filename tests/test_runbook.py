"""Runbooks (runbook.py): the order, the lock on a changed step, one run per click, what a cut-off run leaves behind,
what the agent is told, and the browser bar's side."""
import json
import os
import shutil
import subprocess
import sys
import time
from http import HTTPStatus
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import cli, db, inbox, runbook, store, tabs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402

from test_browser import post  # noqa: E402


def step(title, command="true", **more):
    return {"title": title, "what": f"does {title}", "rollback": "nothing to take back", "command": command, **more}


@pytest.fixture
def told():
    calls = []
    return calls, lambda *args: calls.append(args)


@pytest.fixture
def book(conn, tmp_path):
    """A list of three steps the user has on screen."""
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    r = runbook.offer(conn, "s1", "Release", [step("one"), step("two"), step("three")], cwd=str(tmp_path))
    runbook.show(conn, r["id"], seen=True)
    return r["id"]


def view(conn, book_id, n):
    return runbook.show(conn, book_id)["steps"][n - 1]


def click(conn, book_id, n, start=lambda *a: None, **kw):
    s = view(conn, book_id, n)
    return runbook.run(conn, book_id, s["id"], kw.pop("fingerprint", s["fingerprint"]), by="Mac Chrome", start=start, **kw)


def last_run(conn):
    return conn.execute("SELECT * FROM runbook_log ORDER BY id DESC LIMIT 1").fetchone()


def ran(conn, book_id, n, state="done", code=0):
    """Click step n, and let it end."""
    assert click(conn, book_id, n)["ok"]
    run_id = last_run(conn)["id"]
    assert runbook.claim(conn, run_id, os.getpid())["title"]
    assert runbook.finish(conn, run_id, state, code=code, spawn=lambda *a: None)


def notes(conn, key="s1"):
    return [n["body"] for n in inbox.by_session(conn).get(key, {"open": []})["open"]]


# ---------------------------------------------------------------- order


def test_steps_run_in_order_and_success_unlocks_the_next(conn, book):
    assert notes(conn) == ["Step 1 is ready to run: one"]
    assert "not the current step" in click(conn, book, 2)["text"]
    ran(conn, book, 1)
    assert notes(conn) == ["Step 2 is ready to run: two"]
    assert "not the current step" in click(conn, book, 1)["text"]   # done is done
    ran(conn, book, 2)
    ran(conn, book, 3)
    assert runbook.load(conn, book)["state"] == "finished" and notes(conn) == []
    assert runbook.by_session(conn)["s1"]["state"] == "finished"


@pytest.mark.parametrize("state, code", [("failed", 1), ("unknown", None)])
def test_a_step_that_did_not_succeed_stops_the_list(conn, book, state, code):
    ran(conn, book, 1, state, code)
    assert not click(conn, book, 2)["ok"]
    assert runbook.by_session(conn)["s1"]["state"] == state
    ran(conn, book, 1)   # the user runs it again
    assert click(conn, book, 2)["ok"]


def test_only_a_stopped_step_can_be_skipped(conn, book, told):
    calls, spawn = told
    assert not runbook.skip(conn, book, view(conn, book, 1)["id"], spawn=spawn)["ok"]
    ran(conn, book, 1, "failed", 2)
    assert runbook.skip(conn, book, view(conn, book, 1)["id"], by="Mac Chrome", spawn=spawn)["ok"]
    assert calls == [("tell", str(book))]
    assert click(conn, book, 2)["ok"]


def test_a_held_step_waits_for_the_agents_check(conn, tmp_path):
    steps = [step("one"), step("two", hold="the health page is green")]
    r = runbook.offer(conn, "s1", "Release", steps, cwd=str(tmp_path))
    runbook.show(conn, r["id"], seen=True)
    ran(conn, r["id"], 1)
    assert notes(conn) == [] and runbook.by_session(conn)["s1"]["state"] == "held"
    assert "agent checks" in click(conn, r["id"], 2)["text"]
    runbook.offer(conn, "s1", "Release", [step("one"), step("two")], cwd=str(tmp_path))
    assert click(conn, r["id"], 2)["ok"]   # lifting the hold changes nothing the user read


# ---------------------------------------------------------------- one run per click


def test_a_second_click_starts_nothing(conn, book):
    started = []
    s = view(conn, book, 1)
    for _ in range(2):
        runbook.run(conn, book, s["id"], s["fingerprint"], start=lambda *a: started.append(a) and None)
    assert len(started) == 1
    run_id = last_run(conn)["id"]
    assert runbook.claim(conn, run_id, os.getpid())
    assert runbook.claim(conn, run_id, os.getpid()) is None   # nor does a second process in the pane
    assert "already running" in click(conn, book, 1)["text"]


def test_a_step_whose_terminal_did_not_open_goes_back(conn, book):
    assert "no room" in click(conn, book, 1, start=lambda *a: "no room")["text"]
    assert view(conn, book, 1)["state"] == "todo" and click(conn, book, 1)["ok"]
    runbook.reconcile(conn, now=time.time() + runbook.START_S + 5)   # opened, but the command never started
    assert view(conn, book, 1)["state"] == "todo"
    assert runbook.claim(conn, last_run(conn)["id"], os.getpid()) is None   # and it can't start late


# ---------------------------------------------------------------- the lock on a changed step


def test_a_step_that_changed_locks_until_the_user_looked(conn, book, tmp_path):
    old = view(conn, book, 1)
    runbook.offer(conn, "s1", "Release", [step("one", "false"), step("two"), step("three")], cwd=str(tmp_path))
    assert "changed since you looked" in runbook.run(conn, book, old["id"], old["fingerprint"])["text"]
    now = view(conn, book, 1)
    assert now["changed"] == {"new": False, "command": "true", "texts": [], "files": []}
    # Having the new fingerprint is not enough: the page may have redrawn itself under the user's finger.
    assert "changed since you looked" in click(conn, book, 1)["text"]
    assert not runbook.ack(conn, book, old["id"], old["fingerprint"])["ok"]
    assert runbook.ack(conn, book, now["id"], now["fingerprint"])["ok"]
    assert view(conn, book, 1)["changed"] is None and click(conn, book, 1)["ok"]


@pytest.mark.parametrize("field", ["what", "rollback", "risk"])
def test_a_changed_text_locks_too(conn, book, tmp_path, field):
    runbook.offer(conn, "s1", "Release", [step("one") | {field: "other"}, step("two"), step("three")], cwd=str(tmp_path))
    assert view(conn, book, 1)["changed"]["texts"] == [field]
    assert not click(conn, book, 1)["ok"]


def test_a_changed_script_locks(conn, tmp_path):
    script = tmp_path / "deploy.sh"
    script.write_text("echo one\n")
    r = runbook.offer(conn, "s1", "Release", [step("one", "bash deploy.sh > deploy.log")], cwd=str(tmp_path))
    shown = runbook.show(conn, r["id"], seen=True)["steps"][0]
    assert shown["files"] == [{"path": str(script), "text": "echo one\n", "cut": False}]
    (tmp_path / "deploy.log").write_text("what it writes is not part of it")
    assert view(conn, r["id"], 1)["changed"] is None
    script.write_text("echo two\n")
    assert view(conn, r["id"], 1)["changed"]["files"] == [str(script)]
    assert not runbook.run(conn, r["id"], shown["id"], shown["fingerprint"])["ok"]


def test_a_script_that_changes_between_the_click_and_the_start_does_not_run(conn, tmp_path):
    script = tmp_path / "deploy.sh"
    script.write_text("echo one\n")
    r = runbook.offer(conn, "s1", "Release", [step("one", "bash deploy.sh")], cwd=str(tmp_path))
    runbook.show(conn, r["id"], seen=True)
    assert click(conn, r["id"], 1)["ok"]
    script.write_text("touch ran\n")
    assert runbook.execute(conn, last_run(conn)["id"], spawn=lambda *a: None) == 1
    assert view(conn, r["id"], 1)["state"] == "todo" and not (tmp_path / "ran").exists()


def test_a_step_added_to_a_list_on_screen_has_to_be_read(conn, book, tmp_path):
    runbook.offer(conn, "s1", "Release", [step("zero"), step("one"), step("two")], cwd=str(tmp_path))
    assert view(conn, book, 1)["changed"] == {"new": True} and not click(conn, book, 1)["ok"]
    assert view(conn, book, 2)["changed"] is None   # known, only further down


def test_files_a_command_names(tmp_path):
    for name in ("a.sh", "b.json", "c.txt", "sub/d.py", "out.log", "e.sql"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")

    def found(command):
        s = runbook.clean([step("x", command)], str(tmp_path))[0]
        return [os.path.relpath(p, tmp_path) for p in runbook.files_of(s)]
    assert found("bash a.sh --config=b.json && cat c.txt") == ["a.sh", "b.json", "c.txt"]
    assert found("cd sub && python d.py") == ["sub/d.py"]
    assert found("./a.sh 2>&1 | tee -a out.log") == ["a.sh"]
    assert found("psql -f e.sql >> out.log") == ["e.sql"]
    assert found("echo 'unbalanced") == []


def test_files_that_may_hold_secrets_are_named_not_shown(tmp_path):
    for name in ("app.env", "token.sh", "notes.txt"):
        (tmp_path / name).write_text("#!/bin/sh\nSECRET=1\n" if name != "notes.txt" else "plain")
        assert runbook._script(str(tmp_path / name))["text"] is None


# ---------------------------------------------------------------- what the agent sends


@pytest.mark.parametrize("bad, words", [
    ({"title": "x", "command": "true", "rollback": "r"}, "needs `what`"),
    ({"title": "x", "what": "w", "command": "true"}, "how to take it back"),
    ({"title": "x", "what": "w", "rollback": "r"}, "needs a `command`"),
    (step("x", "echo ‮txt.sh"), "invisible characters"),
    (step("x", cwd="/no/such/folder"), "no such folder"),
    (step("x", files=["gone.sh"]), "no such file"),
])
def test_a_bad_step_is_explained(conn, tmp_path, bad, words):
    with pytest.raises(ValueError, match=words):
        runbook.offer(conn, "s1", "t", [bad], cwd=str(tmp_path))


def test_steps_that_ran_stay_and_a_failed_one_takes_a_new_command(conn, book, tmp_path):
    ran(conn, book, 1)
    ran(conn, book, 2, "failed", 1)

    def offer(*steps):
        return runbook.offer(conn, "s1", "Release", list(steps), cwd=str(tmp_path))
    with pytest.raises(ValueError, match="already ran"):
        offer(step("two"), step("three"))
    with pytest.raises(ValueError, match="can't change"):
        offer(step("one", "false"), step("two"), step("three"))
    with pytest.raises(ValueError, match="already ran"):   # a failure can't be dropped from view
        offer(step("one"), step("three"))
    assert offer(step("one"), step("two", "echo fixed"), step("three"))["id"] == book
    assert not click(conn, book, 2)["ok"]
    s = view(conn, book, 2)
    runbook.ack(conn, book, s["id"], s["fingerprint"])
    ran(conn, book, 2)
    assert click(conn, book, 3)["ok"]


def test_withdrawing_is_refused_while_a_step_runs(conn, book, told):
    click(conn, book, 1)
    with pytest.raises(ValueError, match="running"):
        runbook.offer(conn, "s1", "", [])
    assert not runbook.dismiss(conn, book, spawn=told[1])["ok"]
    runbook.claim(conn, last_run(conn)["id"], os.getpid())
    runbook.finish(conn, last_run(conn)["id"], "done", code=0, spawn=told[1])
    assert runbook.offer(conn, "s1", "", [])["withdrawn"]
    assert runbook.by_session(conn) == {} and notes(conn) == []
    assert runbook.show(conn, book)["gone"]


# ---------------------------------------------------------------- restarts


def test_a_run_whose_process_is_gone_has_an_unknown_outcome(conn, book, told):
    calls, spawn = told
    click(conn, book, 1)
    child = subprocess.Popen(["sleep", "30"])
    runbook.claim(conn, last_run(conn)["id"], child.pid)
    runbook.reconcile(conn, spawn=spawn)
    assert view(conn, book, 1)["state"] == "running"   # a restart of the tower's own services changes nothing
    child.kill()
    child.wait()
    runbook.reconcile(conn, spawn=spawn)
    s = view(conn, book, 1)
    assert s["state"] == "unknown" and "cut off" in s["error"] and calls == [("tell", str(book))]
    assert notes(conn) == ["Step 1 was cut off: one"] and not click(conn, book, 2)["ok"]


def test_a_pid_taken_by_another_process_is_not_the_run(conn, book, told):
    click(conn, book, 1)
    runbook.claim(conn, last_run(conn)["id"], os.getpid())
    conn.execute("UPDATE runbook_log SET born='1 another-boot'")
    runbook.reconcile(conn, spawn=told[1])
    assert view(conn, book, 1)["state"] == "unknown"


# ---------------------------------------------------------------- telling the agent


def test_the_agent_hears_once_about_everything_that_ended(conn, cfg, book, monkeypatch):
    monkeypatch.setattr(runbook.questions, "pane_of", lambda c, k: "%5")
    ran(conn, book, 1)
    ran(conn, book, 2, "failed", 3)
    typed = []

    def type_text(pane, text, **kw):
        typed.append((pane, text))
        return len(typed) > 1   # busy the first time
    assert runbook.tell(conn, cfg.home, book, type_text=type_text)
    assert len(typed) == 2 and typed[1] == ("%5", f"[steps #{book}] Step 1 (one) succeeded, exit 0, 0 s. "
                                                  "Step 2 (two) FAILED, exit 3, 0 s. The list is stopped.")
    assert runbook.tell(conn, cfg.home, book, type_text=type_text) and len(typed) == 2


def test_the_agent_hears_that_the_user_closed_the_list(conn, cfg, book, monkeypatch, told):
    monkeypatch.setattr(runbook.questions, "pane_of", lambda c, k: "%5")
    monkeypatch.setattr(tabs, "tmux", lambda *a: "")
    assert runbook.dismiss(conn, book, spawn=told[1])["ok"]
    typed = []
    runbook.tell(conn, cfg.home, book, type_text=lambda pane, text, **kw: typed.append(text) or True)
    assert typed == [f"[steps #{book}] The user closed the list; the steps left will not run."]


# ---------------------------------------------------------------- a real terminal


@pytest.fixture
def terminal(conn, cfg, monkeypatch, tmp_path):
    """A tmux server of its own, with session s1's pane in it."""
    if not shutil.which("tmux"):
        pytest.skip("no tmux")
    sockets = Path("/tmp") / f"rb-{os.getpid()}-{time.monotonic_ns()}"   # tmp_path is too long for a socket
    sockets.mkdir()
    monkeypatch.setenv("TMUX_TMPDIR", str(sockets))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setattr(tabs, "agent_in", lambda pane: "claude")
    monkeypatch.setattr(runbook, "_spawn", lambda *a: None)
    subprocess.run(["tmux", "-f", "/dev/null", "new-session", "-d", "-x", "160", "-y", "50", "-s", "t", "cat"], check=True)
    pane = tabs.tmux("list-panes", "-a", "-F", "#{pane_id}").strip()
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": pane}, ts=1)
    yield pane
    subprocess.run(["tmux", "kill-server"], check=False)
    shutil.rmtree(sockets, ignore_errors=True)


def wait_for(check, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(.1)
    return False


def start(conn, tmp_path, *steps):
    book_id = runbook.offer(conn, "s1", "Release", list(steps), cwd=str(tmp_path))["id"]
    runbook.show(conn, book_id, seen=True)
    return book_id


def click_for_real(conn, book_id, n):
    s = view(conn, book_id, n)
    return runbook.run(conn, book_id, s["id"], s["fingerprint"], by="Mac Chrome")


def test_a_click_runs_the_command_in_one_pane_under_the_agent(conn, terminal, tmp_path):
    book_id = start(conn, tmp_path, step("one", "pwd; echo hello"), step("two", "echo bye; exit 4"))
    assert click_for_real(conn, book_id, 1)["ok"]
    assert wait_for(lambda: view(conn, book_id, 1)["state"] == "done")
    assert click_for_real(conn, book_id, 2)["ok"]
    assert wait_for(lambda: view(conn, book_id, 2)["state"] == "failed")
    s = view(conn, book_id, 2)
    assert s["exit_code"] == 4 and "bye" in s["output"] and "hello" not in s["output"]
    assert len(tabs.tmux("list-panes", "-a", "-F", "#{pane_id}").split()) == 2
    stored = "\n".join(str(tuple(r)) for t in ("runbook_log", "runbook_steps", "events") for r in conn.execute(f"SELECT * FROM {t}"))
    assert str(tmp_path) + "\n" not in stored and "bye\n" not in stored   # the output is in the pane only


def test_closing_the_pane_mid_step_leaves_the_outcome_unknown(conn, terminal, tmp_path):
    book_id = start(conn, tmp_path, step("one", "sleep 30"), step("two"))
    click_for_real(conn, book_id, 1)
    assert wait_for(lambda: view(conn, book_id, 1)["state"] == "running")
    tabs.tmux("kill-pane", "-t", runbook._find_pane("s1"))
    assert wait_for(lambda: view(conn, book_id, 1)["state"] == "unknown")
    assert view(conn, book_id, 1)["output"] is None and not click(conn, book_id, 2)["ok"]
    conn.execute("UPDATE runbook_steps SET spec=replace(spec, 'sleep 30', 'true')")
    s = view(conn, book_id, 1)
    runbook.ack(conn, book_id, s["id"], s["fingerprint"])
    assert click_for_real(conn, book_id, 1)["ok"]   # in a new pane
    assert wait_for(lambda: view(conn, book_id, 1)["state"] == "done")


def test_stop_reaches_the_command_and_prompts_can_be_answered(conn, terminal, tmp_path):
    book_id = start(conn, tmp_path, step("one", "read -p 'go on? ' a; test \"$a\" = y"), step("two", "sleep 30"))
    click_for_real(conn, book_id, 1)
    assert wait_for(lambda: "go on?" in (view(conn, book_id, 1).get("output") or ""))
    tabs.tmux("send-keys", "-t", runbook._find_pane("s1"), "y", "Enter")
    assert wait_for(lambda: view(conn, book_id, 1)["state"] == "done")
    click_for_real(conn, book_id, 2)
    assert wait_for(lambda: view(conn, book_id, 2)["state"] == "running")
    time.sleep(.5)
    assert runbook.control(conn, book_id, "stop")["ok"]
    assert wait_for(lambda: view(conn, book_id, 2)["state"] == "failed")
    assert view(conn, book_id, 2)["exit_code"] == 130


def test_hidden_output_stays_in_the_terminal(conn, terminal, tmp_path):
    book_id = start(conn, tmp_path, step("one", "echo private; exit 1", hide_output=True))
    click_for_real(conn, book_id, 1)
    assert wait_for(lambda: view(conn, book_id, 1)["state"] == "failed")
    assert view(conn, book_id, 1)["output"] is None


# ---------------------------------------------------------------- the CLI and the browser bar


def test_the_cli_refuses_the_users_clicks_inside_an_agent(conn, cfg, book, monkeypatch, capsys):
    import io
    s = view(conn, book, 1)
    for action in ("run", "ack", "skip", "dismiss"):
        monkeypatch.setattr(runbook, "in_agent", lambda: True)
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"step": s["id"], "fingerprint": s["fingerprint"]})))
        assert cli.main(["runbook", action, str(book)]) == 1
        assert "Only the user" in json.loads(capsys.readouterr().out)["text"]
    assert view(conn, book, 1)["state"] == "todo"


def test_the_bar_passes_clicks_on_from_its_own_page_only(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append((args[1:], json.loads(kw["input"])))
        return subprocess.CompletedProcess(args, 0, stdout='{"ok": true, "text": "Started"}')
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    body = {"action": "run", "id": 3, "step": 7, "fingerprint": "f"}
    assert post("/runbook", body, origin="https://evil.example")[0] == HTTPStatus.FORBIDDEN and not calls
    assert post("/runbook", body)[0] == HTTPStatus.OK
    assert calls[0][0] == ["runbook", "run", "3"] and calls[0][1]["step"] == 7 and calls[0][1]["fingerprint"] == "f"
    for bad in ({"action": "exec", "id": 3}, {"action": "run", "id": "3; rm"}, {"action": "offer", "id": 3}):
        assert post("/runbook", bad)[0] == HTTPStatus.BAD_REQUEST
    assert len(calls) == 1


def test_both_front_doors_route_the_endpoint():
    root = Path(__file__).resolve().parents[1]
    for name in ("browser/Caddyfile", "docker/Caddyfile"):
        assert " /runbook " in (root / name).read_text()


def test_a_running_step_shows_the_tab_as_working(conn, cfg, book, capsys):
    click(conn, book, 1)
    runbook.claim(conn, last_run(conn)["id"], os.getpid())
    assert cli.main(["status", "--json"]) == 0
    session = json.loads(capsys.readouterr().out)["sessions"][0]
    assert session["runbook"]["state"] == "running"
    assert "▶ Step 1: one" in window_bar.running_lines(session)
    assert cli.hook_state(type("V", (), {"status": "idle", "row": {"status": "idle"}, "in_tool": None, "background": [],
                                         "running_children": 0})(), None, session["runbook"]) == "background"


def test_an_old_database_gets_the_tables(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    assert runbook.by_session(conn) == {}


def test_a_steps_message_is_not_a_prompt_the_user_wrote(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="release 1.8 please"), ts=5)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="[steps #1] Step 1 (one) succeeded, exit 0, 3 s."), ts=6)
    row = conn.execute("SELECT last_prompt, status FROM agents WHERE key='s1'").fetchone()
    assert row["last_prompt"] == "release 1.8 please" and row["status"] == "working"
