import json
import subprocess
import sys

import agent_tower
from agent_tower import db

# Subprocesses run the code under test, not whichever agent_tower is installed on the machine.
SRC = str(__import__("pathlib").Path(agent_tower.__file__).resolve().parents[1])


def run_hook(cfg, stdin, *args, reporting=True):
    config = cfg.home / "config.toml"
    config.write_text("reporting = true\n" if reporting else "")
    return subprocess.run([sys.executable, "-m", "agent_tower.cli", "hook", *args], input=stdin, capture_output=True,
                          text=True, env={"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": SRC,
                                          "AGENT_TOWER_CONFIG": str(config), "AGENT_TOWER_PLANNING": "1"}, timeout=20)


def test_hook_never_fails(cfg):
    for bad in ["", "not json", "[1,2]", json.dumps({"hook_event_name": "Stop"})]:
        r = run_hook(cfg, bad)
        assert r.returncode == 0 and r.stdout == ""


def test_session_start_injects_context(cfg):
    r = run_hook(cfg, json.dumps({"hook_event_name": "SessionStart", "session_id": "abc", "source": "startup", "cwd": "/tmp"}))
    out = json.loads(r.stdout)
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "`abc`" in out["hookSpecificOutput"]["additionalContext"]
    assert db.connect(cfg.db).execute("select count(*) from agents").fetchone()[0] == 1


def test_session_start_says_nothing_with_reporting_off(cfg):
    start = json.dumps({"hook_event_name": "SessionStart", "session_id": "abc", "source": "startup", "cwd": "/tmp"})
    assert run_hook(cfg, start, reporting=False).stdout == ""
    codex = json.loads(run_hook(cfg, start.replace("abc", "cdx"), "--codex", reporting=False).stdout)
    assert "`cdx`" in codex["hookSpecificOutput"]["additionalContext"]


def test_codex_hook_tracks_thread_without_requiring_a_turn_report(cfg, conn):
    from agent_tower import store, view

    def send(event, **fields):
        payload = dict(hook_event_name=event, session_id="codex-thread", **fields)
        result = run_hook(cfg, json.dumps(payload), "--codex")
        assert result.returncode == 0
        return result.stdout

    assert "agent_key=`codex-thread`" in json.loads(send("SessionStart"))["hookSpecificOutput"]["additionalContext"]
    send("UserPromptSubmit", prompt="run the checks")
    send("PreToolUse", tool_name="Bash", tool_use_id="1", tool_input={"command": "run checks"})
    assert send("PermissionRequest", tool_name="Bash", tool_input={"command": "run checks"}) == ""
    assert view.load(conn, cfg)[0].status == "waiting"
    send("PostToolUse", tool_name="Bash", tool_use_id="1")
    assert json.loads(send("Stop", last_assistant_message="All checks passed")) == {}
    row = store.get_agent(conn, "codex-thread")
    assert (row["status"], row["last_message"], row["tool_calls"], row["pid"]) == ("idle", "All checks passed", 1, None)
    send("SessionEnd", reason="other")
    assert view.load(conn, cfg)[0].status == "completed"


def test_cli_register_and_update_with_explicit_session(cfg):
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": SRC}
    run = lambda *a: subprocess.run([sys.executable, "-m", "agent_tower.cli", *a], capture_output=True, text=True,  # noqa: E731
                                    env=env, timeout=20)
    assert run("register", "ship it", "--session", "sX").returncode == 0
    assert run("update", "--task", "testing", "--next", "merge", "--session", "sX").returncode == 0
    a = db.connect(cfg.db).execute("select current_task, next_action from agents where key='sX'").fetchone()
    assert tuple(a) == ("testing", "merge")
    r = run("register", "no session")   # not under a claude process, no --session
    assert r.returncode == 1 and "--session" in r.stderr


def test_status_json_snapshot(cfg):
    from agent_tower import store
    conn = db.connect(cfg.db)
    store.ingest_hook(conn, {"hook_event_name": "UserPromptSubmit", "session_id": "j1", "prompt": "do x", "cwd": "/p"})
    store.add_blocker(conn, "j1", "need creds")
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": SRC}
    r = subprocess.run([sys.executable, "-m", "agent_tower.cli", "status", "--json"], capture_output=True, text=True,
                       env=env, timeout=20)
    d = json.loads(r.stdout)
    assert d["sessions"][0]["key"] == "j1" and d["sessions"][0]["status"] == "blocked"
    assert d["sessions"][0]["needs_user"] is True and d["sessions"][0]["nav_pane"] is None
    assert d["attention"][0]["blockers"] == ["need creds"]


def test_status_json_lists_delegated_tabs_apart_from_subagents(cfg):
    from agent_tower import store
    conn = db.connect(cfg.db)
    store.ingest_hook(conn, {"hook_event_name": "UserPromptSubmit", "session_id": "sup", "prompt": "lead"},
                      {"tmux_pane": "%1"})
    store.ingest_hook(conn, {"hook_event_name": "UserPromptSubmit", "session_id": "kid", "prompt": "brief"},
                      {"tmux_pane": "%2", "delegated_by": "sup"})
    store.ingest_hook(conn, {"hook_event_name": "SubagentStart", "session_id": "sup", "agent_id": "a1"})
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": SRC}
    r = subprocess.run([sys.executable, "-m", "agent_tower.cli", "status", "--json"], capture_output=True, text=True,
                       env=env, timeout=20)
    sessions = {s["key"]: s for s in json.loads(r.stdout)["sessions"]}
    assert sessions["kid"]["delegated_by"] == "sup" and sessions["sup"]["delegated_by"] is None
    assert [(d["key"], d["kind"], d["nav_pane"]) for d in sessions["sup"]["delegated"]] == [("kid", "delegated", "%2")]
    assert [c["key"] for c in sessions["sup"]["children"]] == ["sup/a1"]


def test_whoami_finds_the_session_by_pane(cfg):
    from agent_tower import store
    conn = db.connect(cfg.db)
    store.ingest_hook(conn, {"hook_event_name": "SessionStart", "session_id": "w1"}, {"tmux_pane": "%7"})
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": SRC}
    run = lambda *a: subprocess.run([sys.executable, "-m", "agent_tower.cli", "whoami", *a], capture_output=True,
                                    text=True, env=env, timeout=20)
    assert run("--pane", "%7").stdout.strip() == "w1"
    assert run("--pane", "%8").returncode == 1


PLAN = "# Plan\n\n1. Write hello.py\n2. Write the test\n3. Run both\n"


def _approved(sid="p1", tool="ExitPlanMode"):
    return json.dumps({"hook_event_name": "PostToolUse", "session_id": sid, "cwd": "/tmp", "tool_name": tool,
                       "tool_use_id": "t1", "tool_input": {}, "tool_response": {"plan": PLAN}})


def test_an_approved_plan_tells_the_agent_to_track_its_steps(cfg):
    out = json.loads(run_hook(cfg, _approved()).stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse"
    text = out["additionalContext"]
    assert "1. Write hello.py 2. Write the test 3. Run both" in text and "TodoWrite" in text


def test_no_nudge_for_other_tools_or_with_the_pane_off(cfg):
    assert run_hook(cfg, _approved(tool="Bash")).stdout == ""
    config = cfg.home / "config.toml"
    config.write_text("reporting = true\nplan_mode_pane = false\n")
    r = subprocess.run([sys.executable, "-m", "agent_tower.cli", "hook"], input=_approved("p2"), capture_output=True,
                       text=True, env={"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": SRC,
                                       "AGENT_TOWER_CONFIG": str(config)}, timeout=20)
    assert r.stdout == ""


def test_opencode_hook_tracks_a_session_through_a_turn(cfg, conn):
    from agent_tower import store, view

    def send(event, **fields):
        payload = dict(hook_event_name=event, session_id="ses_oc1", cwd="/work/repo", **fields)
        result = run_hook(cfg, json.dumps(payload), "--opencode")
        assert result.returncode == 0
        return result.stdout

    out = json.loads(send("SessionStart", source="startup", model="opencode/big-pickle"))
    assert "`ses_oc1`" in out["hookSpecificOutput"]["additionalContext"]
    turn = json.loads(send("UserPromptSubmit", prompt="run the checks", session_title="checks"))
    assert turn["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    send("PreToolUse", tool_name="Bash", tool_use_id="c1", tool_input={"command": "make check"})
    send("PermissionRequest", tool_name="Bash", tool_input={"command": "make check"})
    assert view.load(conn, cfg)[0].status == "waiting"
    send("PostToolUse", tool_name="Bash", tool_use_id="c1", tool_input={"command": "make check"})
    send("PreToolUse", tool_name="TodoWrite", tool_use_id="c2",
         tool_input={"todos": [{"content": "Run checks", "status": "completed", "priority": "high"}]})
    send("PostToolUse", tool_name="TodoWrite", tool_use_id="c2",
         tool_input={"todos": [{"content": "Run checks", "status": "completed", "priority": "high"}]})
    # Stop never blocks for a missing report: opencode can't be asked again from a hook.
    assert send("Stop", last_assistant_message="All checks passed") == ""
    row = store.get_agent(conn, "ses_oc1")
    assert (row["status"], row["last_message"], row["tool_calls"], row["title"], row["model"]) \
        == ("idle", "All checks passed", 2, "checks", "opencode/big-pickle")
    assert row["project_path"] == "/work/repo"
    send("SessionEnd", reason="exit")
    assert view.load(conn, cfg)[0].status == "completed"


def test_opencode_subagent_is_a_child_of_its_session(cfg, conn):
    from agent_tower import store

    def send(event, **fields):
        assert run_hook(cfg, json.dumps(dict(hook_event_name=event, session_id="ses_root", **fields)),
                        "--opencode").returncode == 0

    send("SessionStart", source="startup")
    send("SubagentStart", agent_id="ses_child", agent_type="general")
    send("PreToolUse", agent_id="ses_child", tool_name="Bash", tool_input={"command": "ls"})
    send("SubagentStop", agent_id="ses_child", last_assistant_message="3 files")
    child = store.get_agent(conn, store.agent_key("ses_root", "ses_child"))
    assert child["parent_key"] == "ses_root" and child["status"] == "completed" and child["last_message"] == "3 files"
