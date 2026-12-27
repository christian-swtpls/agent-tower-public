import sys
import time
from pathlib import Path

from agent_tower import cli, inbox, push, store, tabs, view
from conftest import hook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402


def rows(conn, **where):
    sql = "SELECT * FROM notifications" + (" WHERE " + " AND ".join(f"{k}=?" for k in where) if where else "")
    return [dict(r) for r in conn.execute(sql + " ORDER BY id", tuple(where.values()))]


def test_gist_is_the_last_question_else_the_first_line():
    message = "**Done.** Tests pass.\n\n```\nwhat? not this?\n```\nShould I open the PR? It is small."
    assert inbox.gist(message) == "Should I open the PR?"
    assert inbox.gist("Two things. Which one do you want? Or both?") == "Or both?"
    assert inbox.gist("## Summary\n- fixed the bug") == "Summary"
    assert inbox.gist(None) == ""


def test_permission_prompt_opens_once_and_closes_when_the_tool_runs(conn):
    store.ingest_hook(conn, hook("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf build"}), ts=10)
    store.ingest_hook(conn, hook("Notification", notification_type="permission_prompt",
                                 message="Claude needs your permission to use Bash"), ts=11)
    [row] = rows(conn)
    assert row["kind"] == "permission" and row["tool"] == "Bash" and "rm -rf build" in row["body"]
    assert inbox.by_session(conn)["s1"]["open"][0]["since"] == 10
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Read", tool_input={}), ts=12)   # another tool
    assert rows(conn)[0]["resolved_at"] is None
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Bash", tool_input={}), ts=13)
    assert rows(conn)[0]["resolved_at"] == 13
    assert "s1" not in inbox.by_session(conn)


def test_question_tool_opens_a_question_with_its_text(conn):
    store.ingest_hook(conn, hook("PreToolUse", tool_name="AskUserQuestion",
                                 tool_input={"questions": [{"question": "Which scope?"}]}), ts=5)
    assert inbox.by_session(conn)["s1"]["open"] == [{"kind": "question", "body": "Which scope?", "since": 5}]
    store.ingest_hook(conn, hook("PostToolUse", tool_name="AskUserQuestion", tool_input={}), ts=6)
    assert "s1" not in inbox.by_session(conn)


def test_finished_turn_is_unread_until_the_user_answers_and_only_the_newest_counts(conn):
    store.ingest_hook(conn, hook("Stop", last_assistant_message="First. Go on?"), ts=1)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="<task-notification>x</task-notification>"), ts=2)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Second: ship it?"), ts=3)
    notes = inbox.by_session(conn)["s1"]
    assert notes["unread"] == 1 and notes["unread_body"] == "Second: ship it?" and notes["open"] == []
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="yes"), ts=4)
    assert "s1" not in inbox.by_session(conn)
    assert [r["read_at"] for r in rows(conn, kind="turn_done")] == [4]


def test_turn_end_closes_open_prompts_and_subagents_write_nothing(conn):
    store.ingest_hook(conn, hook("PermissionRequest", tool_name="Bash", tool_input={"command": "x"}), ts=1)
    store.ingest_hook(conn, hook("Stop", agent_id="a1", last_assistant_message="sub done?"), ts=2)
    assert len(rows(conn)) == 1
    store.ingest_hook(conn, hook("Interrupt"), ts=3)
    assert rows(conn)[0]["resolved_at"] == 3


def test_mark_read_and_status_snapshot_state(conn, cfg):
    store.ingest_hook(conn, hook("SessionStart", source="startup"), {"tmux_pane": "%5"}, ts=1)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ts=2)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="ExitPlanMode", tool_input={}), ts=3)
    [s] = cli.snapshot(conn, cfg, view.load(conn, cfg))["sessions"]
    assert s["state"] == "needs_you" and s["notifications"]["open"][0]["body"] == "Plan ready for your approval"
    store.ingest_hook(conn, hook("PostToolUse", tool_name="ExitPlanMode", tool_input={}), ts=4)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="All done."), ts=5)
    assert inbox.mark_read(conn, ["s1"], 6) == 1 and inbox.mark_read(conn, ["s1"], 7) == 0


def test_pushes_are_kept_on_the_notification_they_were_about(conn, cfg):
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Merge it?"), ts=1)
    push.notify(conn, cfg.home, "Asks: Merge it?", session_key="s1", kind="done", now=2)
    assert rows(conn, kind="turn_done")[0]["push"] == "off: no device"
    push.notify(conn, cfg.home, "Run finished", session_key="s1", kind="manual", now=3)
    [ping] = rows(conn, kind="ping")
    assert ping["body"] == "Run finished" and inbox.by_session(conn)["s1"]["unread"] == 2


def test_set_tab_renames_a_one_agent_tab_and_leaves_locked_and_shared_tabs(monkeypatch):
    calls, spawned = [], []
    windows = {"%1": "@1\t\tclaude", "%2": "@2\t1\tmine", "%3": "@3\t\tpair"}
    commands = {"@1": "claude\nbash\n", "@2": "claude\n", "@3": "claude\ncodex\n"}

    def fake_tmux(*args):
        calls.append(args)
        if args[0] == "display":
            return windows.get(args[3], "") + "\n"
        if args[0] == "list-panes":
            return commands[args[2]]
        return ""
    monkeypatch.setattr(tabs, "tmux", fake_tmux)
    monkeypatch.setattr(tabs, "spawn_rename", lambda pane, name: spawned.append((pane, name)))

    assert tabs.set_tab("%1", "count paper")["renamed_tab"] is True
    assert ("rename-window", "-t", "@1", "--", "count paper") in calls and spawned == [("%1", "count paper")]
    locked = tabs.set_tab("%2", "other")
    assert locked["ok"] is False and "by hand" in locked["reason"] and len(spawned) == 1
    shared = tabs.set_tab("%3", "reviewer")
    assert shared["ok"] and shared["renamed_tab"] is False and shared["tab"] == "pair" and spawned[-1] == ("%3", "reviewer")
    assert tabs.set_tab("%1", "a;b")["ok"] is False and tabs.set_tab(None, "x")["ok"] is False


def test_set_tab_names_an_opencode_session_through_its_pane_option(monkeypatch):
    calls, spawned = [], []

    def fake_tmux(*args):
        calls.append(args)
        if args[0] == "display":
            return "opencode\n" if args[-1] == "#{pane_current_command}" else "@1\t\topencode\n"
        return "opencode\nbash\n" if args[0] == "list-panes" else ""
    monkeypatch.setattr(tabs, "tmux", fake_tmux)
    monkeypatch.setattr(tabs, "spawn_rename", lambda pane, name: spawned.append((pane, name)))
    got = tabs.set_tab("%7", "fix feed")
    assert got["ok"] and got["renamed_tab"] and "within a few seconds" in got["session_title"]
    assert ("set-option", "-p", "-t", "%7", "@opencode_title", "fix feed") in calls and spawned == []


def test_bar_shows_the_most_urgent_state_and_marks_the_viewed_tab_read(monkeypatch):
    monkeypatch.setattr(window_bar, "_pane_info", {
        "%1": {"key": "a", "state": "working", "open": [], "unread": 0, "unread_body": None, "tool": "Bash pytest",
               "tools": 2, "subagents": 1},
        "%2": {"key": "b", "state": "idle", "open": [], "unread": 1, "unread_body": "Ship it?", "tool": ""},
        "%3": {"key": "c", "state": "needs_you", "open": ["Permission: rm x"], "unread": 0, "unread_body": None,
               "tool": ""}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ["%1", "%2"], "@2": ["%3"]})
    assert window_bar.tab_state("s", "@1") == {"state": "working", "background": False, "line": "Ship it?", "last": "", "unread": True,
                                               "questions": None, "drafts": None, "speech": None, "score": None, "dagu": None, "signin": None, "agent": True, "keys": ["b"],
                                               "tools": 2, "subagents": 1, "shell": False, "running": [], "doing": "⚙ Bash pytest"}
    assert window_bar.tab_state("s", "@2")["line"] == "Permission: rm x"

    read = []
    monkeypatch.setattr(window_bar, "mark_read", read.extend)
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    monkeypatch.setattr(window_bar, "window_models", lambda session: {})
    monkeypatch.setattr(window_bar, "chrome_tab_counts", lambda: {})
    monkeypatch.setattr(window_bar, "tower_update_label", lambda: None)
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "@1\t1\t1\t2\t\tclaude\t\t\t\t\twork\n@2\t2\t0\t1\t\tclaude\t\t\t\t\tother\n")
    shown = window_bar.windows("s")
    assert read == [] and "keys" not in shown[0] and shown[0]["unread"] is True
    window_bar.windows("s", viewing=True)
    assert read == ["b"]


def test_tower_tab_stays_pinned_first(monkeypatch):
    calls = []
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: calls.append(args) or "")
    current = [{"id": "@0", "home": True, "active": False}, {"id": "@1", "active": True}, {"id": "@2", "active": False}]
    window_bar.reorder_window("s", current, 0, 2)
    assert calls == []
    window_bar.reorder_window("s", current, 2, 0)
    assert calls[0][:6] == ("swap-window", "-d", "-s", "=s:@2", "-t", "=s:@1")
    assert not any("=s:@0" in call for call in calls[0][:-2])


def test_running_counts_open_tool_calls_and_subagents(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), {"tmux_pane": "%5"}, ts=time.time() - 5)
    for i, tool in enumerate(("Bash", "Read", "Agent")):
        store.ingest_hook(conn, hook("PreToolUse", tool_name=tool, tool_input={}, tool_use_id=f"t{i}"),
                          ts=time.time() - 4 + i * 0.1)
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a1", agent_type="Explore"), ts=time.time() - 3)
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Read", tool_input={}, tool_use_id="t1"), ts=time.time() - 2)
    [s] = cli.snapshot(conn, cfg, view.load(conn, cfg))["sessions"]
    assert s["running"] == {"tools": 1, "subagents": 1}
