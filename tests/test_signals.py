from agent_tower import store, view
from conftest import hook


def sigs(conn, cfg, now, key="s1"):
    by = {}

    def walk(vs):
        for v in vs:
            by[v.key] = v
            walk(v.children)
    walk(view.load(conn, cfg, now=now))
    return {s.code: s for s in by[key].signals}


def tool(conn, ts, cmd, i, sid="s1", fail=False, **kw):
    store.ingest_hook(conn, hook("PreToolUse", sid=sid, tool_name="Bash", tool_input={"command": cmd}, tool_use_id=f"t{i}", **kw), ts=ts)
    ev = "PostToolUseFailure" if fail else "PostToolUse"
    extra = {"error": "exit 1"} if fail else {}
    store.ingest_hook(conn, hook(ev, sid=sid, tool_name="Bash", tool_input={"command": cmd}, tool_use_id=f"t{i}", **extra, **kw), ts=ts + 0.5)


def test_loop_and_failure_streak(conn, cfg):
    for i in range(5):
        tool(conn, 1000 + i * 3, "pytest -x", i, fail=True)
    s = sigs(conn, cfg, 1020)
    assert "loop" in s and "failing" in s and s["failing"].level == "alert"


def test_no_loop_for_varied_work(conn, cfg):
    for i in range(8):
        tool(conn, 1000 + i * 3, f"cat file{i}", i)
    assert "loop" not in sigs(conn, cfg, 1030)


def test_reported_working_but_idle_conflict(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ts=1000)
    store.status_update(conn, "s1", status="working", current_task="x", ts=1001)
    store.ingest_hook(conn, hook("Stop"), ts=1002)
    assert "conflict" in sigs(conn, cfg, 1002 + 6 * 60)


def test_no_progress(conn, cfg):
    store.register(conn, "s1", "obj", ts=0)
    for i in range(3):
        tool(conn, 3000 + i * 10, f"step {i}", i)
    assert "no-progress" in sigs(conn, cfg, 3040)
    store.task_complete(conn, "s1", "did a thing", ts=3035)
    assert "no-progress" not in sigs(conn, cfg, 3040)


def test_unregistered_and_orphan(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="do stuff"), ts=1000)
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"), ts=1001)
    assert "unregistered" in sigs(conn, cfg, 1000 + 4 * 60)
    assert "children" in sigs(conn, cfg, 1002)
    store.ingest_hook(conn, hook("SessionEnd", reason="other"), ts=1003)
    assert "orphan" in sigs(conn, cfg, 1004, key="s1/a")


def test_attention_filter(conn, cfg):
    store.ingest_hook(conn, hook("Notification", notification_type="permission_prompt", message="Bash?"), ts=1000)
    (v,) = view.load(conn, cfg, now=1001)
    assert view.matches(v, "attention") and "needs-input" in {s.code for s in v.signals}


def test_thresholds_configurable(conn, cfg):
    cfg.fail_streak = 10
    for i in range(5):
        tool(conn, 1000 + i * 3, f"x{i}", i, fail=True)
    assert "failing" not in sigs(conn, cfg, 1020)
