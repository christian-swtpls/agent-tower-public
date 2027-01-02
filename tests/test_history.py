"""A session's timeline (history.py, the remote MCP's session_history), built from fixture events."""
import time

import pytest

from agent_tower import history, questions, store
from conftest import hook

T0 = 1_700_000_000.0


def at(seconds):
    return time.strftime("%H:%M", time.localtime(T0 + seconds))


AGENTS = {"claude": ({"tmux_pane": "%5"}, "s1"),
          "codex": ({"codex": True, "tmux_pane": "%4"}, "019a-codex"),
          "opencode": ({"opencode": True, "tmux_pane": "%6"}, "ses_abc")}


def session(conn, agent):
    """One hour: a turn held 5 min by a permission prompt, a reported wait, the user's answer 18 min later, a reply,
    20 min idle, the chat bot's message, 11 min idle. Only events each agent's hooks (or OpenCode's plugin) send."""
    ctx, sid = AGENTS[agent]

    def ev(name, seconds, **kw):
        store.ingest_hook(conn, hook(name, sid, **kw), ctx=dict(ctx), ts=T0 + seconds)

    ev("SessionStart", 0, source="startup")
    ev("UserPromptSubmit", 10, prompt="fix the build")
    ev("PreToolUse", 20, tool_name="Bash", tool_input={"command": "make"}, tool_use_id="a")
    ev("PermissionRequest", 30, tool_name="Bash", tool_input={"command": "rm -rf build"})
    ev("PreToolUse", 330, tool_name="Bash", tool_input={"command": "rm -rf build"}, tool_use_id="b")
    store.status_update(conn, sid, waiting_for="the user to pick a branch", ts=T0 + 400)
    ev("Stop", 420, last_assistant_message="Build fixed.\nWhich branch?")
    ev("UserPromptSubmit", 1500, prompt="main")
    ev("Stop", 1600, last_assistant_message="Pushed.")
    ev("UserPromptSubmit", 2800, prompt='[message #3 from "Claude Desktop", the user\'s chat bot over the Tower\'s MCP,'
                                        ' not the user; answer in your reply] status?')
    ev("Stop", 2830, last_assistant_message="All green.")
    return sid


@pytest.mark.parametrize("agent", ["claude", "codex", "opencode"])
def test_every_turn_and_every_gap_over_five_minutes(conn, agent):
    key = session(conn, agent)
    out = history.build(conn, key, 60, now=T0 + 3500)
    assert out["timeline"] == [
        f"{at(0)} session started (startup)",
        f"{at(10)} ▶ from the user: fix the build",
        f"{at(30)} ? permission prompt: Bash: rm -rf build",
        f"{at(330)} ? answered after 5m00s",
        f"{at(400)} ⧗ waits for: the user to pick a branch",
        f"{at(420)} ■ turn ended after 6m50s, 2 tools: Build fixed.",
        f"{at(420)} · waiting on the user 18m",
        f"{at(1500)} ▶ from the user: main",
        f"{at(1500)} ⧗ the user answered what it waited for",
        f"{at(1600)} ■ turn ended after 1m40s, 0 tools: Pushed.",
        f"{at(1600)} · idle 20m",
        f'{at(2800)} ▶ message #3 from chat bot "Claude Desktop": status?',
        f"{at(2830)} ■ turn ended after 30s, 0 tools: All green.",
        f"{at(2830)} · idle 11m"]
    assert out["totals_s"] == {"working": 240, "waiting_on_user": 1380, "idle": 1880}
    assert out["summary"] == (f"last 60 min: working 4m00s, waiting on the user 23m, idle 31m; 3 turns; longest idle 20m"
                              f" from {at(1600)}, after: turn ended: Pushed.")


def test_a_turn_running_into_the_window_and_one_still_running(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="long job"), ts=T0 - 600)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={}), ts=T0 + 100)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Done."), ts=T0 + 200)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt='[message #9 from "planner" (claude), another agent, '
                                                           'not the user] go on'), ts=T0 + 260)
    out = history.build(conn, "s1", 10, now=T0 + 400)   # the window starts at T0-200
    assert out["timeline"] == [
        f"{at(-200)} ▶ (before the window) from the user: long job",
        f"{at(200)} ■ turn ended after 6m40s, 1 tool: Done.",
        f'{at(260)} ▶ message #9 from tab "planner": go on',
        f"{at(400)} … still working, 2m20s so far, 0 tools"]
    assert out["totals_s"] == {"working": 540, "waiting_on_user": 0, "idle": 60}


def test_questions_blockers_and_an_interrupt(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="deploy"), ts=T0)
    qid = questions.ask(conn, "s1", [{"title": "Window", "question": "Deploy tonight?"}], now=T0 + 60)["id"]
    store.add_blocker(conn, "s1", "needs the staging key", ts=T0 + 70)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Asked."), ts=T0 + 80)
    questions.send(conn, qid, [{"choice": "you"}])
    conn.execute("UPDATE question_sets SET answered_at=? WHERE id=?", (T0 + 900, qid))
    store.resume(conn, "s1", "key is there", ts=T0 + 950)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt=f"[answers #{qid}] 1. Window: you decide"), ts=T0 + 960)
    store.ingest_hook(conn, hook("Interrupt"), ts=T0 + 1000)
    out = history.build(conn, "s1", 30, now=T0 + 1100)
    lines = [line[6:] for line in out["timeline"]]
    assert lines == [
        "▶ from the user: deploy",
        f"? asked the user 1 question (#{qid}): Window",
        "⛔ blocker: needs the staging key",
        "■ turn ended after 1m20s, 0 tools: Asked.",
        "· waiting on the user 13m",
        f"? questions #{qid} answered after 14m",
        "⛔ blocker resolved: key is there",
        f"▶ answers #{qid} from the user (questions panel)",
        "■ interrupted after 40s, 0 tools"]
    assert out["totals_s"] == {"working": 120, "waiting_on_user": 820, "idle": 160}


def test_an_opencode_question_answered_on_the_page(conn):
    ctx = {"opencode": True, "tmux_pane": "%6"}
    store.ingest_hook(conn, hook("UserPromptSubmit", "ses_abc", prompt="plan it"), ctx=dict(ctx), ts=T0)
    store.ingest_hook(conn, hook("Notification", "ses_abc", notification_type="elicitation_dialog",
                                 message="Which database?"), ctx=dict(ctx), ts=T0 + 30)
    store.ingest_hook(conn, hook("Notification", "ses_abc", notification_type="question_answered", message="replied"),
                      ctx=dict(ctx), ts=T0 + 400)
    store.ingest_hook(conn, hook("Stop", "ses_abc", last_assistant_message="Planned."), ctx=dict(ctx), ts=T0 + 500)
    lines = [line[6:] for line in history.build(conn, "ses_abc", 10, now=T0 + 500)["timeline"]]
    assert lines == ["▶ from the user: plan it", "? question: Which database?", "? answered after 6m10s",
                     "■ turn ended after 8m20s, 0 tools: Planned."]


def test_many_turns_fit_in_about_sixty_lines(conn):
    for i in range(40):
        store.ingest_hook(conn, hook("UserPromptSubmit", prompt=f"step {i}"), ts=T0 + i * 60)
        store.ingest_hook(conn, hook("Stop", last_assistant_message=f"did {i}"), ts=T0 + i * 60 + 30)
    out = history.build(conn, "s1", 60, now=T0 + 2400)
    assert len(out["timeline"]) == 40   # one line a turn
    assert out["timeline"][0] == f"{at(0)} turn 30s, 0 tools · from the user: step 0 → did 0"
    for i in range(40, 80):
        store.ingest_hook(conn, hook("UserPromptSubmit", prompt=f"step {i}"), ts=T0 + i * 60)
        store.ingest_hook(conn, hook("Stop", last_assistant_message=f"did {i}"), ts=T0 + i * 60 + 30)
    out = history.build(conn, "s1", 90, now=T0 + 4800)
    assert len(out["timeline"]) == history.LINES + 1
    assert out["timeline"][0].startswith("(… 25 earlier lines left out")
    assert out["timeline"][-1].endswith("→ did 79")


def test_a_quiet_session_and_prompt_sources():
    assert history.prompt_from("[notification button] Ship it (on: \"x\")").startswith("a notification button")
    assert history.prompt_from("<task-notification>…") == "a background task's notification"
    assert history.prompt_from("check the queue", patrol="staging") == "patrol staging: check the queue"
    assert history.prompt_from("[action #4 · staging] You chose Merge") == \
        "the user's choice on patrol staging: You chose Merge"


def test_a_patrol_run_ends_with_its_session(conn):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="Check the mails.\n(Scheduled run of cron job 'mails'. "
                                                           "When you are done, report)"), ts=T0)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="No new mails."), ts=T0 + 30)
    store.ingest_hook(conn, hook("SessionEnd", reason="other"), ts=T0 + 40)
    out = history.build(conn, "s1", 60, now=T0 + 3000)
    assert [line[6:] for line in out["timeline"]] == [
        "▶ patrol mails's run: Check the mails.", "■ turn ended after 30s, 0 tools: No new mails.",
        "session ended (other)"]
    assert out["totals_s"]["idle"] == 10   # not the 49 min after its end
    assert history.build(conn, "s1", 30, now=T0 + 7200)["summary"].startswith(f"the session ended at {at(40)}")


def test_nothing_recorded(conn):
    assert history.build(conn, "nobody", 60, now=T0)["summary"] == "nothing recorded in the last 60 min"
