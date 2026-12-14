import json
import subprocess
import sys

from agent_tower import db, store
from conftest import hook


def turn(conn, prompt="do the thing", ts=1000, tools=0):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt=prompt), ts=ts)
    for i in range(tools):
        store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": f"c{i}"},
                                     tool_use_id=f"{ts}-{i}"), ts=ts + 1 + i)


def test_asks_once_when_no_report(conn):
    turn(conn, tools=1)
    reason = store.missing_update(conn, "s1", {"session_id": "s1"})
    assert reason and "agent_register" in reason and "agent-tower update" in reason
    # loop guard: the follow-up stop is never blocked
    assert store.missing_update(conn, "s1", {"session_id": "s1", "stop_hook_active": True}) is None


def test_no_ask_after_report(conn):
    store.register(conn, "s1", "obj", ts=900)
    turn(conn)
    store.status_update(conn, "s1", current_task="x", ts=1005)
    assert store.missing_update(conn, "s1", {}) is None


def test_report_from_previous_turn_does_not_count(conn):
    store.register(conn, "s1", "obj", ts=900)
    store.status_update(conn, "s1", current_task="old", ts=950)
    turn(conn, ts=1000, tools=1)
    r = store.missing_update(conn, "s1", {})
    assert r and "agent_register" not in r.split("If the")[0]   # registered: only asks for the update


def test_wakeup_turns_and_subagents_exempt(conn):
    turn(conn, prompt='<task-notification> shell finished', ts=1000)
    assert store.missing_update(conn, "s1", {}) is None
    turn(conn, ts=1100, tools=1)
    assert store.missing_update(conn, "s1", {"agent_id": "a"}) is None


def test_work_mode_skips_talk_only_turns(conn):
    turn(conn, ts=store.now(), tools=0)
    assert store.missing_update(conn, "s1", {}) is None                       # default "work": talk only
    assert store.missing_update(conn, "s1", {}, mode="always")
    turn(conn, ts=store.now() + 1, tools=1)
    assert store.missing_update(conn, "s1", {})
    assert store.missing_update(conn, "s1", {}, mode="off") is None


def test_hook_blocks_stop_with_json(cfg):
    (cfg.home / "config.toml").write_text("reporting = true\n")
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "AGENT_TOWER_CONFIG": str(cfg.home / "config.toml")}
    run = lambda p: subprocess.run([sys.executable, "-m", "agent_tower.cli", "hook"], input=json.dumps(p),  # noqa: E731
                                   capture_output=True, text=True, env=env, timeout=20)
    run({"hook_event_name": "UserPromptSubmit", "session_id": "h1", "prompt": "go", "cwd": "/p"})
    run({"hook_event_name": "PreToolUse", "session_id": "h1", "tool_name": "Bash", "tool_use_id": "t",
         "tool_input": {"command": "ls"}, "cwd": "/p"})
    out = json.loads(run({"hook_event_name": "Stop", "session_id": "h1", "cwd": "/p"}).stdout)
    assert out["decision"] == "block" and "agent_status_update" in out["reason"]
    r = run({"hook_event_name": "Stop", "session_id": "h1", "cwd": "/p", "stop_hook_active": True})
    assert r.stdout == "" and r.returncode == 0
    n = db.connect(cfg.db).execute("select count(*) from events where event_type='enforce_update'").fetchone()[0]
    assert n == 1


def test_no_forced_report_with_reporting_off(cfg):
    (cfg.home / "config.toml").write_text("")
    env = {"AGENT_TOWER_HOME": str(cfg.home), "PATH": "/usr/bin:/bin", "AGENT_TOWER_CONFIG": str(cfg.home / "config.toml")}
    run = lambda p: subprocess.run([sys.executable, "-m", "agent_tower.cli", "hook"], input=json.dumps(p),  # noqa: E731
                                   capture_output=True, text=True, env=env, timeout=20)
    assert run({"hook_event_name": "UserPromptSubmit", "session_id": "h1", "prompt": "go", "cwd": "/p"}).stdout == ""
    run({"hook_event_name": "PreToolUse", "session_id": "h1", "tool_name": "Bash", "tool_use_id": "t",
         "tool_input": {"command": "ls"}, "cwd": "/p"})
    assert run({"hook_event_name": "Stop", "session_id": "h1", "cwd": "/p"}).stdout == ""
