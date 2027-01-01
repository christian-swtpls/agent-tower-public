from agent_tower import store
from conftest import hook


def test_codex_pane_controls_follow_the_terminal_thread(conn):
    terminal = {"codex": True, "pid": 901, "tmux_pane": "%4"}
    store.ingest_hook(conn, hook("SessionStart", sid="old"), terminal)
    store.ingest_hook(conn, hook("SessionStart", sid="new"), terminal)
    assert store.get_agent(conn, "old")["tmux_pane"] is None
    assert store.get_agent(conn, "new")["tmux_pane"] == "%4"

    store.ingest_hook(conn, hook("SessionEnd", sid="old"), terminal)
    assert store.get_agent(conn, "new")["pid"] == 901
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="new", prompt="continue"),
                      {"codex": True, "tmux_pane": "%4"})
    row = store.get_agent(conn, "new")
    assert row["pid"] is None and row["tmux_pane"] is None


def test_session_lifecycle(conn):
    store.ingest_hook(conn, hook("SessionStart", source="startup"), {"pid": 123, "tmux_pane": "%4"}, ts=100)
    a = store.get_agent(conn, "s1")
    assert a["status"] == "starting" and a["pid"] == 123 and a["tmux_pane"] == "%4"
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="fix the bug"), ts=101)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "pytest"}, tool_use_id="t1"), ts=102)
    a = store.get_agent(conn, "s1")
    assert a["status"] == "working" and a["last_tool"] == "Bash" and a["last_tool_detail"] == "pytest"
    store.ingest_hook(conn, hook("PostToolUseFailure", tool_name="Bash", tool_input={}, tool_use_id="t1", error="boom"), ts=103)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="done"), ts=104)
    a = store.get_agent(conn, "s1")
    assert a["status"] == "idle" and a["tool_failures"] == 1 and a["last_tool_error"] == "boom"
    assert a["ended_at"] is None  # silence/Stop never completes a session
    store.ingest_hook(conn, hook("SessionEnd", reason="prompt_input_exit"), ts=105)
    a = store.get_agent(conn, "s1")
    assert a["status"] == "completed" and a["end_reason"] == "prompt_input_exit"
    assert conn.execute("select count(*) from events").fetchone()[0] == 6


def test_duplicate_events_are_idempotent(conn):
    p = hook("PostToolUse", tool_name="Read", tool_input={"file_path": "/x"}, tool_use_id="t9")
    store.ingest_hook(conn, p, ts=200.1)
    store.ingest_hook(conn, p, ts=200.5)
    assert conn.execute("select count(*) from events").fetchone()[0] == 1
    assert store.get_agent(conn, "s1")["tool_calls"] == 1


def test_malformed_payload_is_stored_not_raised(conn):
    assert store.ingest_hook(conn, {"hook_event_name": "PreToolUse"}) is None
    assert conn.execute("select summary from events").fetchone()[0].startswith("malformed")


def test_unknown_event_and_missing_fields(conn):
    store.ingest_hook(conn, {"hook_event_name": "SomethingNew", "session_id": "s2"})
    assert store.get_agent(conn, "s2") is not None


def test_subagent_parent_relationship(conn):
    store.ingest_hook(conn, hook("SessionStart", source="startup"), ts=1)
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a1", agent_type="Explore"), ts=2)
    store.ingest_hook(conn, hook("PreToolUse", agent_id="a1", agent_type="Explore", tool_name="Grep",
                                 tool_input={"pattern": "foo"}, tool_use_id="x"), ts=3)
    sub = store.get_agent(conn, "s1/a1")
    assert sub["parent_key"] == "s1" and sub["kind"] == "subagent" and sub["last_tool"] == "Grep"
    parent = store.get_agent(conn, "s1")
    assert parent["last_tool"] is None and parent["last_activity_at"] == 3
    store.ingest_hook(conn, hook("SubagentStop", agent_id="a1", agent_type="Explore", last_assistant_message="found"), ts=4)
    assert store.get_agent(conn, "s1/a1")["status"] == "completed"
    assert store.get_agent(conn, "s1")["status"] != "completed"
    assert [c["key"] for c in store.get_children(conn, "s1")] == ["s1/a1"]


def test_notification_permission_sets_waiting(conn):
    store.ingest_hook(conn, hook("Notification", notification_type="permission_prompt", message="Claude needs permission to use Bash"))
    a = store.get_agent(conn, "s1")
    assert a["status"] == "waiting" and a["observed_wait"].startswith("permission")
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_use_id="q"))
    assert store.get_agent(conn, "s1")["status"] == "working"


def test_hook_tasks(conn):
    store.ingest_hook(conn, hook("TaskCreated", task_id="7", task_subject="write tests"))
    store.ingest_hook(conn, hook("TaskCompleted", task_id="7", task_subject="write tests"))
    rows = conn.execute("select status from tasks").fetchall()
    assert [r[0] for r in rows] == ["completed"]


def test_objective_is_immutable_and_revisions_tracked(conn):
    store.register(conn, "s1", "ship feature X", "tests pass")
    r = store.register(conn, "s1", "something else")
    assert r["registered"] is False
    store.status_update(conn, "s1", objective_change="ship X and Y", objective_change_reason="user asked")
    c = store.get_context(conn, "s1")
    assert c["original_objective"] == "ship feature X"
    assert c["current_objective"] == "ship X and Y"
    assert [x["reason"] for x in c["objective_revisions"]] == ["original", "re-registered with different objective", "user asked"]


def test_reported_state_kept_separate_from_observed(conn):
    store.ingest_hook(conn, hook("Stop"), ts=1)
    store.status_update(conn, "s1", status="working", current_task="refactor", next_action="run tests", ts=2)
    a = store.get_agent(conn, "s1")
    assert a["status"] == "idle" and a["reported_status"] == "working"
    assert a["current_task"] == "refactor" and a["next_action"] == "run tests"


def test_blocker_and_resume(conn):
    store.add_blocker(conn, "s1", "need prod creds")
    c = store.get_context(conn, "s1")
    assert len(c["open_blockers"]) == 1 and c["state"]["reported_status"] == "blocked"
    assert store.resume(conn, "s1", "got creds")["resolved_blockers"] == 1
    assert store.get_context(conn, "s1")["open_blockers"] == []


def test_context_block_survives_compaction(conn):
    store.ingest_hook(conn, hook("SessionStart", source="startup"))
    store.register(conn, "s1", "migrate the DB")
    store.status_update(conn, "s1", current_task="writing migration 3")
    store.ingest_hook(conn, hook("PreCompact", trigger="auto"))
    store.ingest_hook(conn, hook("SessionStart", source="compact"))
    txt = store.context_block(conn, "s1")
    assert "migrate the DB" in txt and "writing migration 3" in txt and "`s1`" in txt


def test_pid_lookup(conn):
    store.ingest_hook(conn, hook("SessionStart", sid="old"), {"pid": 55}, ts=1)
    store.ingest_hook(conn, hook("SessionStart", sid="new"), {"pid": 55}, ts=2)
    assert store.find_session_by_pid(conn, 55) == "new"


def test_parent_cycles_rejected(conn):
    store.ingest_hook(conn, hook("SessionStart"))
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"))
    # subagent got its keys backwards: tries to make the session its own child
    store.register(conn, "s1", "x", parent_key="s1/a")
    store.register(conn, "s1/a", "y", parent_key="s1/a")
    assert store.get_agent(conn, "s1")["parent_key"] is None
    assert store.get_agent(conn, "s1/a")["parent_key"] == "s1"


def test_resolve_tool_use_identifies_subagent(conn):
    store.ingest_hook(conn, hook("PreToolUse", agent_id="a", agent_type="Explore",
                                 tool_name="mcp__agent-tower__agent_register", tool_input={}, tool_use_id="toolu_X"))
    assert store.resolve_tool_use(conn, "toolu_X") == "s1/a"
    assert store.get_agent(conn, "s1/a")["last_tool"] == "agent-tower:agent_register"


def test_synthetic_prompts_do_not_rename_session(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="fix the login bug"))
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt='<agent-message from="x"> report'))
    a = store.get_agent(conn, "s1")
    assert a["first_prompt"] == "fix the login bug" and a["last_prompt"] == "fix the login bug"


def test_files_changed(conn):
    for i in range(2):
        store.ingest_hook(conn, hook("PostToolUse", tool_name="Edit", tool_input={"file_path": "/p/a.py"}, tool_use_id=f"e{i}"))
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Write", tool_input={"file_path": "/p/b.py"}, tool_use_id="w"))
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Read", tool_input={"file_path": "/p/c.py"}, tool_use_id="r"))
    rows = dict(conn.execute("select path, edits from files_changed").fetchall())
    assert rows == {"/p/a.py": 2, "/p/b.py": 1}


def test_agent_waiting_for_survives_turn_end_and_clears_on_prompt(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ts=1)
    store.status_update(conn, "s1", status="waiting", waiting_for="go for fix 3 deploy", ts=2)
    store.ingest_hook(conn, hook("PostToolUse", tool_name="mcp__agent-tower__agent_status_update", tool_input={},
                                 tool_use_id="u"), ts=3)
    store.ingest_hook(conn, hook("Stop"), ts=4)
    a = store.get_agent(conn, "s1")
    assert a["waiting_for"] == "go for fix 3 deploy" and a["observed_wait"] == "user (turn finished)"
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go ahead"), ts=5)
    assert store.get_agent(conn, "s1")["waiting_for"] is None


def test_synthetic_prompt_keeps_agent_waiting_for(conn):
    store.status_update(conn, "s1", status="waiting", waiting_for="deploy go", ts=1)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="<task-notification> shell done"), ts=2)
    assert store.get_agent(conn, "s1")["waiting_for"] == "deploy go"


BGT = [{"id": "t1", "type": "shell", "status": "running", "description": "wait equiv", "command": "until ! pgrep -f equiv.py"}]


def test_handed_back_subagent_keeps_only_its_own_tasks(conn):
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="general-purpose"), ts=1)
    store.ingest_hook(conn, hook("PreToolUse", agent_id="a", agent_type="general-purpose", tool_name="Bash",
                                 tool_use_id="x", tool_input={"command": "until ! pgrep -f equiv.py",
                                                              "run_in_background": True}), ts=1.5)
    store.ingest_hook(conn, hook("SubagentStart", agent_id="b", agent_type="Explore"), ts=1.6)
    store.ingest_hook(conn, hook("SubagentStop", agent_id="b", agent_type="Explore", background_tasks=BGT), ts=1.7)
    assert store.get_agent(conn, "s1/b")["status"] == "completed"           # doesn't own t1
    store.ingest_hook(conn, hook("SubagentStop", agent_id="a", agent_type="general-purpose", background_tasks=BGT), ts=2)
    a = store.get_agent(conn, "s1/a")
    assert a["status"] == "background" and a["ended_at"] is None
    store.ingest_hook(conn, hook("Stop", background_tasks=BGT), ts=3)        # still running
    assert store.get_agent(conn, "s1/a")["status"] == "background"
    assert store.get_agent(conn, "s1")["background"] is None                # the task is the child's, not main's
    store.ingest_hook(conn, hook("Stop", background_tasks=[]), ts=4)         # done
    a = store.get_agent(conn, "s1/a")
    assert a["status"] == "completed" and a["ended_at"] == 4


def test_subagent_handback_completes_without_subagent_stop(conn):
    store.ingest_hook(conn, hook("SubagentStart", agent_id="w", agent_type="web-fetch"), ts=1)
    store.ingest_hook(conn, hook("PostToolUse", agent_id="w", agent_type="web-fetch", tool_name="SubagentHandback",
                                 tool_input={"message": "both papers read"}, tool_use_id="h"), ts=2)
    a = store.get_agent(conn, "s1/w")
    assert a["status"] == "completed" and a["ended_at"] == 2 and a["last_message"] == "both papers read"
    # a follow-up message to the same subagent reopens it
    store.ingest_hook(conn, hook("PreToolUse", agent_id="w", agent_type="web-fetch", tool_name="WebFetch",
                                 tool_input={"url": "https://x"}, tool_use_id="f"), ts=3)
    a = store.get_agent(conn, "s1/w")
    assert a["status"] == "working" and a["ended_at"] is None


def test_subagent_stop_after_handback_keeps_owned_background_open(conn):
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="general-purpose"), ts=1)
    store.ingest_hook(conn, hook("PreToolUse", agent_id="a", agent_type="general-purpose", tool_name="Bash",
                                 tool_use_id="x", tool_input={"command": "until ! pgrep -f equiv.py",
                                                              "run_in_background": True}), ts=1.5)
    store.ingest_hook(conn, hook("PostToolUse", agent_id="a", agent_type="general-purpose",
                                 tool_name="SubagentHandback", tool_input={"message": "m"}, tool_use_id="h"), ts=2)
    assert store.get_agent(conn, "s1/a")["status"] == "completed"
    store.ingest_hook(conn, hook("SubagentStop", agent_id="a", agent_type="general-purpose", background_tasks=BGT), ts=2.1)
    a = store.get_agent(conn, "s1/a")
    assert a["status"] == "background" and a["ended_at"] is None
    store.ingest_hook(conn, hook("Stop", background_tasks=[]), ts=3)
    assert store.get_agent(conn, "s1/a")["status"] == "completed"


def test_migration_closes_handed_back_working_subagents(tmp_path):
    from agent_tower import db
    conn = db.connect(tmp_path / "t.db")
    store.ingest_hook(conn, hook("SubagentStart", agent_id="w"), ts=1)
    conn.execute("UPDATE agents SET last_tool='SubagentHandback', status='working' WHERE key='s1/w'")
    conn.execute("PRAGMA user_version=7")
    db.migrate(conn)
    a = store.get_agent(conn, "s1/w")
    assert a["status"] == "completed" and a["ended_at"] == 1 and a["end_reason"] == "handed_back"


def test_migration_13_closes_handed_back_subagents_left_by_older_code(tmp_path):
    from agent_tower import db
    conn = db.connect(tmp_path / "t.db")
    for aid in ("w", "i", "bg"):
        store.ingest_hook(conn, hook("SubagentStart", agent_id=aid), ts=1)
    conn.execute("UPDATE agents SET last_tool='SubagentHandback', status='working', last_activity_at=5 WHERE key='s1/w'")
    conn.execute("UPDATE agents SET last_tool='SubagentHandback', status='idle', last_activity_at=6 WHERE key='s1/i'")
    conn.execute("UPDATE agents SET last_tool='SubagentHandback', status='working', background='[\"b1\"]' WHERE key='s1/bg'")
    conn.execute("PRAGMA user_version=10")
    db.migrate(conn)
    w, i, bg = (store.get_agent(conn, k) for k in ("s1/w", "s1/i", "s1/bg"))
    assert (w["status"], w["ended_at"], w["end_reason"]) == ("completed", 5, "handed_back")
    assert (i["status"], i["ended_at"]) == ("completed", 6)
    assert bg["status"] == "working" and bg["ended_at"] is None   # still owns background work


def test_plain_subagent_stop_completes(conn):
    store.ingest_hook(conn, hook("SubagentStop", agent_id="b", agent_type="Explore"), ts=2)
    assert store.get_agent(conn, "s1/b")["status"] == "completed"


def test_adopt_process_fills_hookless_session_only(conn):
    store.register(conn, "hookless", "remember ALPHA")          # MCP-only: no pid
    assert store.adopt_process(conn, "hookless", 999, "%5")
    a = store.get_agent(conn, "hookless")
    assert (a["pid"], a["tmux_pane"]) == (999, "%5")
    assert not store.adopt_process(conn, "hookless", 1000, "%6")  # never overwrites
    store.register(conn, "other", "x")
    assert not store.adopt_process(conn, "other", 999, None)     # pid already held by another session


def test_delegated_by_is_recorded_once_from_the_hook_context(conn):
    store.ingest_hook(conn, hook("SessionStart", sid="sup"), {"pid": 10, "tmux_pane": "%1"})
    store.ingest_hook(conn, hook("SessionStart", sid="kid"), {"pid": 11, "tmux_pane": "%2", "delegated_by": "sup"})
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="kid", prompt="go"),
                      {"pid": 11, "tmux_pane": "%2", "delegated_by": "other"})
    assert store.get_agent(conn, "kid")["delegated_by"] == "sup"   # first seen wins
    store.ingest_hook(conn, hook("SessionStart", sid="self"), {"pid": 12, "delegated_by": "self"})
    assert store.get_agent(conn, "self")["delegated_by"] is None   # never its own supervisor
    store.ingest_hook(conn, hook("SubagentStart", sid="kid", agent_id="a1"), {"delegated_by": "sup"})
    assert store.get_agent(conn, "kid/a1")["delegated_by"] is None   # subagents keep parent_key only


def test_an_unloaded_opencode_plugin_keeps_the_session_and_its_pane(conn):
    # OpenCode 2's server unloads an instance idle for about an hour while its tab runs on: not an end
    ctx = {"opencode": True, "pid": 4242, "tmux_pane": "%7"}
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_u"), ts=100, ctx=ctx)
    store.ingest_hook(conn, hook("SessionEnd", session_id="ses_u", reason="unloaded"), ts=200, ctx=ctx)
    a = store.get_agent(conn, "ses_u")
    assert (a["status"], a["ended_at"], a["pid"], a["tmux_pane"]) == ("idle", None, 4242, "%7")
    store.ingest_hook(conn, hook("SessionEnd", session_id="ses_u", reason="deleted"), ts=300, ctx=ctx)
    a = store.get_agent(conn, "ses_u")
    assert (a["status"], a["end_reason"], a["pid"]) == ("completed", "deleted", None)


def test_an_unloaded_headless_opencode_ends(conn):
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_h"), ts=100, ctx={"opencode": True, "pid": None})
    store.ingest_hook(conn, hook("SessionEnd", session_id="ses_h", reason="unloaded"), ts=200,
                      ctx={"opencode": True, "pid": None})
    assert store.get_agent(conn, "ses_h")["status"] == "completed"


def test_another_tabs_opencode_session_keeps_its_own_pid_and_pane(conn):
    # The overseer prompts a delegated tab's session (tools.opencode.session.prompt): that turn runs on the overseer's
    # server, whose plugin marks it opencode_elsewhere. Neither session may take the other's pid and pane (2026-12-25:
    # the child was listed under "overseer" and messages to the overseer landed in the child).
    own = {"opencode": True, "pid": 100, "tmux_pane": "%1"}
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_boss"), ts=10, ctx=own)
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_kid"), ts=11,
                      ctx={"opencode": True, "pid": 200, "tmux_pane": "%2", "delegated_by": "ses_boss"})
    seen_from_boss = {"opencode": True, "pid": None, "tmux_pane": None, "elsewhere": True}
    for ev, extra in (("UserPromptSubmit", {"prompt": "From the overseer: go"}), ("PreToolUse", {"tool_name": "Bash"}),
                      ("Stop", {}), ("SessionEnd", {"reason": "unloaded"})):
        store.ingest_hook(conn, hook(ev, session_id="ses_kid", **extra), ts=20, ctx=seen_from_boss)
    store.ingest_hook(conn, hook("PreToolUse", session_id="ses_boss", tool_name="Bash"), ts=30, ctx=own)
    boss, kid = store.get_agent(conn, "ses_boss"), store.get_agent(conn, "ses_kid")
    assert (boss["pid"], boss["tmux_pane"]) == (100, "%1")
    assert (kid["pid"], kid["tmux_pane"], kid["ended_at"]) == (200, "%2", None)
    assert kid["last_prompt"] == "From the overseer: go"   # its activity is still recorded


def test_an_opencode_event_without_a_terminal_keeps_the_known_pane(conn):
    tab = {"opencode": True, "pid": 300, "tmux_pane": "%3"}
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_t"), ts=10, ctx=tab)
    store.ingest_hook(conn, hook("UserPromptSubmit", session_id="ses_t", prompt="beat"), ts=20,
                      ctx={"opencode": True, "pid": None, "tmux_pane": None})   # e.g. a headless `opencode run -s`
    a = store.get_agent(conn, "ses_t")
    assert (a["pid"], a["tmux_pane"], a["last_prompt"]) == (300, "%3", "beat")
    store.ingest_hook(conn, hook("SessionEnd", session_id="ses_t", reason="deleted"), ts=30,
                      ctx={"opencode": True, "pid": None, "tmux_pane": None})
    assert store.get_agent(conn, "ses_t")["pid"] is None   # an end still lets go of them
