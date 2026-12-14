import json

import pytest

from agent_tower import plan, store
from conftest import hook


def steps(conn, key="s1"):
    row = conn.execute("SELECT steps FROM plans WHERE agent_key=?", (key,)).fetchone()
    return [(s["title"], s["status"]) for s in json.loads(row["steps"])] if row else []


def test_parse_accepts_dicts_strings_and_markers():
    assert plan.parse_steps([{"step": "a", "status": "completed"}, {"content": "b", "status": "in_progress"},
                             {"title": "c"}]) == [
        {"title": "a", "status": "done"}, {"title": "b", "status": "now"}, {"title": "c", "status": "todo"}]
    assert plan.parse_steps("[x] read\n[>] build\n[ ] ship\n[!] wait") == [
        {"title": "read", "status": "done"}, {"title": "build", "status": "now"},
        {"title": "ship", "status": "todo"}, {"title": "wait", "status": "blocked"}]
    assert plan.parse_steps('[{"step": "a", "status": "done"}]') == [{"title": "a", "status": "done"}]
    with pytest.raises(ValueError):
        plan.parse_steps({"step": "a"})


def test_merge_keeps_timings_finished_steps_and_marks_dropped(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    store.status_update(conn, "s1", plan_steps=[
        {"step": "read", "status": "now"}, {"step": "local suite", "status": "todo"},
        {"step": "deploy", "status": "todo"}], ts=10)
    store.status_update(conn, "s1", plan_steps=[
        {"step": "deploy", "status": "now"}, {"step": "proof", "status": "todo"}], ts=20)
    # "read" was running but never finished and is left out, so it is dropped like "local suite"
    assert steps(conn) == [("read", "dropped"), ("local suite", "dropped"), ("deploy", "now"), ("proof", "todo")]
    store.status_update(conn, "s1", plan_steps=[
        {"step": "read", "status": "done"}, {"step": "deploy", "status": "done"},
        {"step": "proof", "status": "now"}], ts=30)
    got = {s["title"]: s for s in json.loads(conn.execute("SELECT steps FROM plans").fetchone()[0])}
    assert got["deploy"]["started_at"] == 20 and got["deploy"]["done_at"] == 30
    assert got["local suite"]["status"] == "dropped"
    rev = json.loads(conn.execute("SELECT revision FROM plans").fetchone()[0])
    assert rev["at"] == 20 and rev["added"] == 1 and rev["dropped"] == 2  # the last change that added/dropped


def test_finished_steps_left_out_stay_done(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    store.status_update(conn, "s1", plan_steps=["[x] a", "[>] b", "[ ] c"], ts=10)
    store.status_update(conn, "s1", plan_steps=["[>] c"], ts=20)
    assert steps(conn) == [("a", "done"), ("b", "dropped"), ("c", "now")]


def test_empty_plan_clears_and_bad_plan_writes_nothing(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    store.status_update(conn, "s1", plan_steps=["[>] a"], ts=10)
    with pytest.raises(ValueError):
        store.status_update(conn, "s1", current_task="x", plan_steps={"not": "a list"}, ts=11)
    assert store.get_agent(conn, "s1")["current_task"] is None
    store.status_update(conn, "s1", plan_steps=[], ts=12)
    assert steps(conn) == []


def test_todowrite_and_update_plan_hooks_feed_the_plan(conn):
    store.ingest_hook(conn, hook("PostToolUse", tool_name="TodoWrite", tool_use_id="t1", tool_input={"todos": [
        {"content": "fix", "status": "completed", "activeForm": "Fixing"},
        {"content": "test", "status": "in_progress", "activeForm": "Testing"}]}), ts=5)
    assert steps(conn) == [("fix", "done"), ("test", "now")]
    store.ingest_hook(conn, hook("PostToolUse", sid="c1", tool_name="update_plan", tool_use_id="t2",
                                 tool_input={"plan": [{"step": "one", "status": "pending"}]}), ts=6)
    assert steps(conn, "c1") == [("one", "todo")]
    assert conn.execute("SELECT source FROM plans WHERE agent_key='c1'").fetchone()[0] == "update_plan"


def test_view_flags_needs_you_stale_and_falls_back_without_a_plan(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    store.register(conn, "s1", "Ship the fix", ts=1)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "deploy.sh"},
                                 tool_use_id="t1"), ts=12)
    store.status_update(conn, "s1", status="working", plan_steps=["[x] read", "[>] deploy", "[ ] proof"], ts=10)
    v = plan.view(conn, "s1", now=15)
    assert v["objective"] == "Ship the fix" and (v["done"], v["total"]) == (1, 3) and v["worst"] == "now"
    now_step = v["steps"][1]
    assert now_step["activity"] == "Bash deploy.sh" and now_step["events"][0][1].startswith("Bash")

    assert plan.view(conn, "s1", now=12 + plan.STALE_AFTER + 60)["steps"][1]["status"] == "stale"

    store.status_update(conn, "s1", status="waiting", waiting_for="gcloud login", ts=20)
    v = plan.view(conn, "s1", now=21)
    assert v["needs_you"] and v["steps"][1]["status"] == "blocked" and v["steps"][1]["note"] == "gcloud login"

    store.ingest_hook(conn, hook("SessionStart", sid="s2"), ts=1)
    store.task_complete(conn, "s2", "matched cards", ts=5)
    store.status_update(conn, "s2", current_task="check staging", next_action="flag moves", ts=6)
    v = plan.view(conn, "s2", now=7)
    assert not v["has_plan"] and [(s["title"], s["status"]) for s in v["steps"]] == [
        ("matched cards", "done"), ("check staging", "now"), ("flag moves", "todo")]
    assert set(plan.agents_with_plans(conn, now=30)) == {"s1", "s2"}
    assert plan.agents_with_plans(conn, now=30 + plan.ACTIVE_WITHIN) == []


def test_pane_renders_a_plan(cfg, conn):
    from agent_tower import planpane
    import asyncio

    store.ingest_hook(conn, hook("SessionStart"), {"tmux_pane": "%7"}, ts=1)
    store.register(conn, "s1", "Ship the fix")
    store.status_update(conn, "s1", plan_steps=["[x] read the issue", "[>] deploy", "[ ] proof"])

    async def go():
        app = planpane.PlanPane(cfg, None, "%7")
        app._tmux_mark = lambda v: None
        async with app.run_test(size=(46, 30)) as pilot:
            await pilot.pause()
            ws = list(app.query(planpane.Step))
            assert [w.step["status"] for w in ws] == ["done", "now", "todo"]
            assert app.sel == "s1"
            await pilot.press("down", "enter")
            await pilot.pause()
            assert any(w.expanded for w in app.query(planpane.Step))

    asyncio.run(go())


# ---------------------------------------------------------------- plan mode (Claude Code's /plan)

PLAN_MD = """# Rename the plan skill

## Context
Why we do it.

1. **Rename** `skills/plan` to `skills/side-plan`:
   1. a nested item is no step
2. Open the pane in [plan mode](https://example.com)
```
3. a numbered line in a code fence is no step
```
3. Tests

## Verification
"""


def test_from_markdown_takes_top_level_numbered_items_else_h2_headings():
    assert [s["step"] for s in plan.from_markdown(PLAN_MD)] == [
        "Rename `skills/plan` to `skills/side-plan`", "Open the pane in plan mode", "Tests"]
    assert plan.from_markdown("# T\n## Context\n## 1. Do A\n### detail\n## Verify ##\n") == [
        {"step": "Context", "status": "todo"}, {"step": "Do A", "status": "todo"},
        {"step": "Verify", "status": "todo"}]
    assert plan.from_markdown("just prose") == [] and plan.from_markdown(None) == []
    many = "\n".join(f"{i}. step {i}" for i in range(1, 60))
    assert len(plan.from_markdown(many)) == plan.MAX_STEPS
    assert len(plan.from_markdown("1. " + "x" * 500)[0]["step"]) == plan.MD_STEP_LIMIT
    # the lead of an item (not when it is under 8 characters); dunders and dotted names stay whole
    assert [s["step"] for s in plan.from_markdown(
        "1. Run and verify: run `python3 hello.py` and expect hello.\n"
        "2. Add an `if __name__ == \"__main__\"` guard to hello.py. Then more.\n"
        "3. **Rename** — the skill\n4. Do it. Now\n")] == [
        "Run and verify", 'Add an `if __name__ == "__main__"` guard to hello.py', "Rename — the skill", "Do it. Now"]


def test_approved_exit_plan_becomes_todo_steps_and_todowrite_takes_over(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    # PostToolUse for an approved ExitPlanMode: tool_input is empty, the plan is in tool_response
    store.ingest_hook(conn, hook("PostToolUse", tool_name="ExitPlanMode", tool_input={}, tool_use_id="t1",
                                 tool_response={"plan": PLAN_MD, "filePath": "/p.md"}), ts=10)
    assert steps(conn) == [("Rename `skills/plan` to `skills/side-plan`", "todo"),
                           ("Open the pane in plan mode", "todo"), ("Tests", "todo")]
    assert conn.execute("SELECT source FROM plans").fetchone()[0] == "ExitPlanMode"
    store.ingest_hook(conn, hook("PostToolUse", tool_name="TodoWrite", tool_use_id="t2", tool_input={"todos": [
        {"content": "Rename `skills/plan` to `skills/side-plan`", "status": "in_progress"},
        {"content": "Tests", "status": "pending"}]}), ts=20)
    assert steps(conn)[0] == ("Rename `skills/plan` to `skills/side-plan`", "now")
    # PreToolUse (not yet approved) and plans without steps change nothing
    store.ingest_hook(conn, hook("PreToolUse", tool_name="ExitPlanMode", tool_use_id="t3",
                                 tool_input={"plan": "1. other"}), ts=30)
    store.ingest_hook(conn, hook("PostToolUse", tool_name="ExitPlanMode", tool_use_id="t4", tool_input={},
                                 tool_response={"plan": "no steps here"}), ts=31)
    assert steps(conn)[0] == ("Rename `skills/plan` to `skills/side-plan`", "now")


TMUX = {"tmux_pane": "%7", "plan_mode_pane": True}


def ev(conn, n, mode, ctx=None, **kw):
    ctx = dict(TMUX if ctx is None else ctx)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt=f"p{n}", permission_mode=mode, **kw), ctx, ts=n)
    return ctx.get("open_plan_pane")


def test_entering_plan_mode_opens_the_pane_once(conn):
    assert ev(conn, 1, "default") is None
    assert ev(conn, 2, "plan") == "%7"          # default -> plan
    assert ev(conn, 3, "plan") is None          # still plan
    assert ev(conn, 4, "acceptEdits") is None
    assert ev(conn, 5, "plan") is None          # opened once already this session
    assert store.get_agent(conn, "s1")["side_plan"] == "opened"


def test_first_event_already_in_plan_mode_opens_it(conn):
    assert ev(conn, 1, "plan") == "%7"


def test_plan_mode_pane_skipped_after_off_opt_out_outside_tmux_and_for_subagents(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="/side-plan off", permission_mode="default"), TMUX, ts=1)
    assert store.get_agent(conn, "s1")["side_plan"] == "off"
    assert ev(conn, 2, "plan") is None
    assert store.get_agent(conn, "s1")["side_plan"] == "off"
    assert ev(conn, 1, "plan", ctx={"tmux_pane": "%7", "plan_mode_pane": False}, sid="s2") is None
    assert ev(conn, 1, "plan", ctx={"plan_mode_pane": True}, sid="s3") is None
    assert ev(conn, 1, "plan", ctx={**TMUX, "codex": True}, sid="s4") is None
    store.ingest_hook(conn, hook("PreToolUse", sid="s5", agent_id="a1", tool_name="Read", tool_input={},
                                 permission_mode="plan"), ctx := dict(TMUX), ts=1)
    assert "open_plan_pane" not in ctx


def test_open_beside_never_opens_twice(monkeypatch):
    from agent_tower import plantmux
    calls = []
    panes = {"list-panes": "%1 \n%9 %7"}

    def fake(*args):
        calls.append(args)
        return panes.get(args[0], "%10" if args[0] == "split-window" else "")
    monkeypatch.setattr(plantmux, "_tmux", fake)
    assert plantmux.open_beside("%7") is None                # %9 is already its plan pane
    assert not any(c[0] == "split-window" for c in calls)
    assert plantmux.open_beside("%1") == "%10"
    assert ("set", "-p", "-t", "%10", plantmux.PANE_OPT, "%1") in calls


def test_nudge_lists_the_titles_in_order_and_caps_them():
    text = plan.nudge(["A", "B", "C"])
    assert "1. A 2. B 3. C" in text and "exactly these titles" in text
    assert f"{plan.MAX_STEPS}. s" in plan.nudge(["s"] * (plan.MAX_STEPS + 5))
    assert f"{plan.MAX_STEPS + 1}. s" not in plan.nudge(["s"] * (plan.MAX_STEPS + 5))
