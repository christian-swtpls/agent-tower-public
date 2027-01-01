from agent_tower import store, view
from conftest import hook


def test_status_derivation(conn, cfg):
    store.ingest_hook(conn, hook("PreToolUse", sid="w", tool_name="Bash", tool_input={}, tool_use_id="1"), ts=999)
    # the call finished: "stale" means no events with nothing running (an open call is in_tool, not stale)
    store.ingest_hook(conn, hook("PostToolUse", sid="w", tool_name="Bash", tool_input={}, tool_use_id="1"), ts=1000)
    store.ingest_hook(conn, hook("Stop", sid="i"), ts=1000)
    store.ingest_hook(conn, hook("PreToolUse", sid="b", tool_name="Bash", tool_input={}, tool_use_id="2"), ts=1000)
    store.add_blocker(conn, "b", "waiting on review", ts=1000)
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="e", prompt="x"), ts=999)
    store.ingest_hook(conn, hook("SessionEnd", sid="e", reason="other"), ts=1000)
    roots = {v.key: v for v in view.load(conn, cfg, now=1010)}
    assert roots["w"].status == "working" and roots["i"].status == "idle"
    assert roots["b"].status == "blocked" and roots["e"].status == "completed"
    later = {v.key: v for v in view.load(conn, cfg, now=1000 + cfg.stale_after_s + 1)}
    assert later["w"].status == "stale"
    assert later["i"].status == "idle"  # idle is not stale
    assert later["e"].status == "completed"


def test_dead_process_detected(conn, cfg):
    store.ingest_hook(conn, hook("PreToolUse", sid="d", tool_name="Bash", tool_input={}, tool_use_id="1"),
                      {"pid": 999999999}, ts=1000)
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "dead"


def test_forest_and_counts(conn, cfg):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Plan"), ts=2)
    roots = view.load(conn, cfg, now=3)
    assert len(roots) == 1 and roots[0].children[0].key == "s1/a" and roots[0].running_children == 1
    assert view.counts(roots)["active"] == 2


def test_cycle_does_not_hide_sessions(conn, cfg):
    store.ingest_hook(conn, hook("SessionStart"))
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"))
    conn.execute("update agents set parent_key='s1/a' where key='s1'")  # legacy bad data
    keys = set()
    def walk(vs):
        for v in vs:
            keys.add(v.key); walk(v.children)
    walk(view.load(conn, cfg))
    assert keys == {"s1", "s1/a"}


def test_parent_with_working_children_is_working(conn, cfg):
    store.ingest_hook(conn, hook("PreToolUse", agent_id="a", agent_type="general-purpose",
                                 tool_name="Bash", tool_input={}, tool_use_id="1"), ts=1000)
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "working" and v.children[0].status == "working"


def test_empty_ended_sessions_hidden(conn, cfg):
    store.ingest_hook(conn, hook("SessionStart", sid="noise"), ts=1)
    store.ingest_hook(conn, hook("SessionEnd", sid="noise", reason="other"), ts=2)
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="real", prompt="hi"), ts=1)
    store.ingest_hook(conn, hook("SessionEnd", sid="real", reason="other"), ts=2)
    assert [v.key for v in view.load(conn, cfg, now=3)] == ["real"]


BG = [{"id": "a", "type": "monitor", "status": "running", "description": "live updates for artifact https://x"},
      {"id": "b", "type": "shell", "status": "running", "description": "Wait for the first runs on sync-03de27d"}]


def test_background_work_is_not_idle(conn, cfg, monkeypatch):
    store.ingest_hook(conn, hook("Stop", background_tasks=BG), ts=1000)
    monkeypatch.setattr(view, "child_shells", lambda pid: None)   # unknown: trust the list
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "background" and v.is_active
    assert [t["description"] for t in v.background] == ["Wait for the first runs on sync-03de27d"]
    monkeypatch.setattr(view, "child_shells", lambda pid: 0)      # no live shells: the list is stale
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "idle"


def test_an_opencode_shell_counts_while_its_command_runs_under_opencode_pty(conn, cfg, monkeypatch):
    """OpenCode's shells run under its opencode-pty daemon, not under the session's process: a watcher showed ✓."""
    sh = [{"id": "sh_1", "type": "shell", "status": "running", "description": "/tmp/watch.sh", "command": "/tmp/watch.sh"},
          {"id": "sh_2", "type": "shell", "status": "running", "description": "build",
           "command": "cd x && make\necho done"}]
    store.ingest_hook(conn, hook("Stop", sid="ses_abc", background_tasks=sh), ts=1000)
    monkeypatch.setattr(view, "child_shells", lambda pid: 0)   # nothing under the session's process: not the test
    monkeypatch.setattr(view, "pty_commands", lambda: [["bash", "/tmp/watch.sh"], ["/bin/bash"]])   # after an exec
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "background" and [t["id"] for t in v.background] == ["sh_1"]
    monkeypatch.setattr(view, "pty_commands", lambda: [["/usr/bin/bash", "-c", "cd x && make\necho done"]])
    (v,) = view.load(conn, cfg, now=1001)
    assert [t["id"] for t in v.background] == ["sh_2"]
    monkeypatch.setattr(view, "pty_commands", lambda: [])   # both ended: finished
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "idle"


def test_passive_monitors_only_is_idle(conn, cfg):
    store.ingest_hook(conn, hook("Stop", background_tasks=BG[:1]), ts=1000)
    (v,) = view.load(conn, cfg, now=1001)
    assert v.status == "idle"


def test_background_cleared_on_session_end(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="x"), ts=999)
    store.ingest_hook(conn, hook("Stop", background_tasks=BG), ts=1000)
    store.ingest_hook(conn, hook("SessionEnd", reason="other"), ts=1001)
    (v,) = view.load(conn, cfg, now=1002)
    assert v.status == "completed" and v.background == []



def test_name_prefers_tmux_window(conn, cfg, monkeypatch):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="You are a new Claude session started from x"),
                      {"tmux_pane": "%65"}, ts=1)
    monkeypatch.setattr(view, "tmux_window_names", lambda: {"%65": "long-seq"})
    (v,) = view.load(conn, cfg, now=2)
    assert view.agent_name(v) == "long-seq"
    monkeypatch.setattr(view, "tmux_window_names", lambda: {"%65": "bash"})
    assert view.agent_name(v).startswith("You are a new")



def test_idle_parent_with_busy_child_is_background(conn, cfg):
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="general-purpose"), ts=1)
    store.ingest_hook(conn, hook("Stop"), ts=2)
    (v,) = view.load(conn, cfg, now=3)
    assert v.status == "background" and v.children[0].status == "working"


def _pre(conn, sid, tid, ts, tool="Bash", cmd="sleep"):
    store.ingest_hook(conn, hook("PreToolUse", sid=sid, tool_name=tool, tool_input={"command": cmd},
                                 tool_use_id=tid), ts=ts)


def _post(conn, sid, tid, ts, tool="Bash"):
    store.ingest_hook(conn, hook("PostToolUse", sid=sid, tool_name=tool, tool_input={}, tool_use_id=tid), ts=ts)


def test_long_tool_call_is_working_not_stale(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="l", prompt="go"), ts=990)
    _pre(conn, "l", "t1", 1000, tool="mcp__aws__run_script", cmd="long job")
    t = 1000 + cfg.stale_after_s + 60
    (v,) = view.load(conn, cfg, now=t)
    assert v.status == "working" and not v.quiet
    assert v.in_tool["tool"] == "aws:run_script" and v.in_tool["since"] == 1000
    # past the cap it is treated as hung and goes stale
    (v,) = view.load(conn, cfg, now=1000 + cfg.in_tool_max_s + 1)
    assert v.status == "stale"
    # once it finishes, nothing is in flight
    _post(conn, "l", "t1", t, tool="mcp__aws__run_script")
    (v,) = view.load(conn, cfg, now=t + 1)
    assert v.status == "working" and v.in_tool is None


def test_parallel_calls_report_the_oldest_open_one(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="p", prompt="go"), ts=990)
    _pre(conn, "p", "a", 1000, cmd="long")
    _pre(conn, "p", "b", 1001, cmd="short")
    _post(conn, "p", "b", 1002)
    (v,) = view.load(conn, cfg, now=1000 + cfg.stale_after_s + 60)
    assert v.status == "working" and v.in_tool["detail"] == "long"


def test_interrupted_call_from_earlier_turn_is_ignored(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="x", prompt="first"), ts=990)
    _pre(conn, "x", "old", 1000)                       # interrupted with Esc: no PostToolUse
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="x", prompt="second"), ts=1100)
    (v,) = view.load(conn, cfg, now=1100 + cfg.stale_after_s + 1)
    assert v.in_tool is None and v.status == "stale"
    # a synthetic prompt (task notification) does not start a new turn
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="x", prompt="third"), ts=1200)
    _pre(conn, "x", "live", 1201)
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="x", prompt="<task-notification>done"), ts=1202)
    (v,) = view.load(conn, cfg, now=1203)
    assert v.in_tool and v.in_tool["since"] == 1201


def test_ask_user_question_is_waiting(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="q", prompt="go"), ts=990)
    _pre(conn, "q", "ask", 1000, tool="AskUserQuestion", cmd="")
    (v,) = view.load(conn, cfg, now=1300)
    assert v.status == "waiting" and v.row["observed_wait"] == "input: AskUserQuestion"


def test_report_out_of_date_only_when_work_continued(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="r", prompt="go"), ts=990)
    store.status_update(conn, "r", status="working", current_task="eval on val", ts=1000)
    late = 1000 + cfg.report_stale_after_s + 120
    # one long call started right after the report: the report still describes it
    _pre(conn, "r", "long", 1010)
    (v,) = view.load(conn, cfg, now=late)
    assert v.report_stale_s is None
    # tool calls finished well after the report: it is out of date
    _post(conn, "r", "long", 1500)
    (v,) = view.load(conn, cfg, now=late)
    assert v.report_stale_s == late - 1000
    # a fresh report clears it
    store.status_update(conn, "r", current_task="writing results", ts=late)
    (v,) = view.load(conn, cfg, now=late + 5)
    assert v.report_stale_s is None


def test_background_subagents_count_as_subagents_not_shells(conn, cfg, monkeypatch):
    """Claude Code lists them as type "subagent": not capped by the live shells, not in the ⚙ count."""
    from agent_tower import cli
    tasks = [{"id": i, "type": "subagent", "status": "running", "description": i} for i in ("a", "b")]
    store.ingest_hook(conn, hook("Stop", background_tasks=tasks), ts=1000)
    monkeypatch.setattr(view, "child_shells", lambda pid: 0)
    [v] = view.load(conn, cfg, now=1001)
    assert v.status == "background" and len(v.background) == 2
    assert cli.running(conn, v) == {"tools": 0, "subagents": 2}


def test_an_opencode_shell_matches_whole_commands_only():
    alive = lambda command, *running: view._shell_alive({"command": command}, list(running))
    assert alive("ls", ["/usr/bin/bash", "-c", "ls"])
    assert not alive("ls", ["/usr/bin/bash", "-c", "/bin/false"])            # a substring matched before
    assert not alive("make", ["cmake", ".."])
    assert not alive("bash x.sh", ["/bin/bash"])                              # an interactive shell is not it
    assert not alive("curl localhost:8000/x", ["python3", "-m", "http.server", "8000"])   # shared words
    assert alive("cd /repo && python3 -m foo", ["/usr/bin/python3", "-m", "foo"])  # exec'd last command
    assert alive("/tmp/watch.sh", ["bash", "/tmp/watch.sh"])                  # a script with a shebang
    assert alive("FOO=1 exec uv run x", ["uv", "run", "x"])
    assert not alive("cd /repo && python3 -m foo", ["python3", "-m", "bar"])
    assert alive("", ["anything"])                                            # no command: trust the list
    # What bash leaves running (checked with bash 5.2), from the review.
    assert alive("cd x && nohup sleep 5", ["sleep", "5"])
    assert alive("env FOO=1 nice -n 5 python3 x.py", ["python3", "x.py"])
    assert alive("sleep 1 && sleep 5 # wait", ["sleep", "5"])
    assert alive("sleep 1 && python3 -c 'a;b'", ["python3", "-c", "a;b"])
    assert alive("cd x && FOO='a && b' sleep 5", ["sleep", "5"])
    assert alive("cd /repo && npm run dev", ["npm run dev"])                  # npm renames itself
    assert alive("cd /r && ./serve.py", ["/usr/bin/python3", "./serve.py"])   # a script through its shebang
    assert not alive("git log | less", ["less"])                              # a pipeline stage is not exec'd
    assert alive("git log | less", ["/usr/bin/bash", "-c", "git log | less"])
    assert not alive("x > out.log 2>&1", ["x"])                               # a redirection: bash stays
    assert alive("uv run x.py > out.log 2>&1", ["bash", "-c", "uv run x.py > out.log 2>&1"])


def test_pty_commands_reads_only_children_of_opencode_pty(tmp_path):
    def proc(pid, comm, argv=(), children=()):
        d = tmp_path / str(pid)
        (d / "task" / str(pid)).mkdir(parents=True)
        (d / "comm").write_text(comm + "\n")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (d / "task" / str(pid) / "children").write_text(" ".join(map(str, children)))
    proc(10, "opencode-pty", children=[11])
    proc(11, "bash", ["bash", "/tmp/watch.sh"])
    proc(20, "claude", children=[21])
    proc(21, "bash", ["bash", "-c", "sleep 9"])
    assert view.pty_commands(str(tmp_path)) == [["bash", "/tmp/watch.sh"]]
    assert view.pty_commands(str(tmp_path / "none")) is None
