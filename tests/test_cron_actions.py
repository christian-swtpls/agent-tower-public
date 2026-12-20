"""Cron runs' summary and suggested actions (#43): report validation, a choice, its delivery and handover, push."""
import json
import os

import pytest

from agent_tower import cron, cron_tidy, push
from test_cron import SID, BUSY, FakeTmux, IDLE, job, prompt_of
from test_push import Service, browser, decrypt

ACTIONS = [{"label": "Reply yes to Cristina", "kind": "do", "instruction": "In chat 7 reply to Cristina: 'Yes, Sunday 17:00 works.'"},
           {"label": "Open the listing", "kind": "link", "url": "https://example.com/listing/1"},
           {"label": "Not now", "kind": "dismiss", "id": "later"},
           {"label": "Decline all", "kind": "do", "instruction": "Decline the three offers politely.", "primary": True}]


@pytest.fixture
def jobs(cfg, tmp_path, monkeypatch):
    path = tmp_path / "jobs.toml"
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(path))
    cron.add_job("hi", "0 8 * * *", "say hi and stop", folder=str(tmp_path))
    return path


def reported(cfg, at=1100.0, actions=ACTIONS, run_at=1000.0, session=SID, **kw):
    cron.record_run(cfg.home, "hi", run_at, session=session, result="started", mode="open")
    out = cron.report(cfg.home, "hi", "warn", "3 offers for the piano", now=at, summary="Cristina offers 900.\nTwo more.",
                      actions=actions, **kw)
    assert out["ok"], out
    return out


def spawned():
    calls = []
    return calls, lambda *args: calls.append(args)


# ---- report validation ---------------------------------------------------------------------------------------------

def test_summary_and_actions_are_optional_and_old_reports_still_render(cfg, jobs):
    assert cron.report(cfg.home, "hi", "ok", "nothing new", now=10.0)["ok"]
    old = {"status": "ok", "message": "from before #43", "at": 5.0}   # a stored report of the old shape
    cron.update_state(cfg.home, "hi", report=old, runs=[{"at": 4.0, "report": old}])
    listed = cron.listing(cfg.home, FakeTmux(), now=20.0)
    item = listed["jobs"][0]
    assert item["report"] == old and item["runs"][0]["report"] == old
    assert item["open_actions"] == 0 and listed["open_actions"] == 0


def test_a_report_keeps_summary_and_actions_primary_first(cfg, jobs):
    out = reported(cfg)
    rep = out["report"]
    assert rep["summary"] == "Cristina offers 900.\nTwo more."
    assert [a["label"] for a in rep["actions"]][0] == "Decline all"
    assert [a["id"] for a in rep["actions"]] == ["a4", "a1", "a2", "later"]
    assert all(a["state"] == "open" for a in rep["actions"])
    listed = cron.listing(cfg.home, FakeTmux(), now=1200.0)
    assert listed["open_actions"] == 4 and listed["jobs"][0]["runs"][0]["report"]["actions"][0]["id"] == "a4"


@pytest.mark.parametrize("bad, why", [
    ([{"kind": "do", "instruction": "x"}], "needs a label"),
    ([{"label": "Go", "kind": "do"}], "needs an instruction"),
    ([{"label": "Go", "kind": "link", "url": "javascript:alert(1)"}], "http(s) url"),
    ([{"label": "Go", "kind": "launch"}], "kind must be"),
    ([{"label": "A", "id": "x"}, {"label": "B", "id": "x"}], "unique"),
    ([{"label": str(i)} for i in range(cron.ACTIONS_MAX + 1)], f"at most {cron.ACTIONS_MAX}"),
    ([{"label": "Go", "until": "next week"}], "until must be"),
    ("not json", "list of objects"),
])
def test_bad_actions_are_refused_and_nothing_is_stored(cfg, jobs, bad, why):
    out = cron.report(cfg.home, "hi", "warn", "x", actions=bad)
    assert not out["ok"] and why in out["error"] and "nothing was stored" in out["error"]
    assert "report" not in cron.read_state(cfg.home).get("hi", {})


def test_the_mcp_tool_takes_summary_and_actions_and_pushes(cfg, jobs, monkeypatch):
    from agent_tower import mcp_server
    monkeypatch.setattr(mcp_server, "cfg", cfg)
    pushed = []
    monkeypatch.setattr(mcp_server.push, "spawn", lambda *args: pushed.append(args))
    out = mcp_server.cron_jobs(None, action="report", name="hi", status="ok", message="m", summary="s")
    assert out["ok"] and out["report"]["summary"] == "s" and not pushed
    out = mcp_server.cron_jobs(None, action="report", name="hi", status="warn", message="m", actions=ACTIONS[:1])
    assert out["ok"] and pushed == [("cron", "hi", repr(out["report"]["at"]))]
    assert "summary" in mcp_server.cron_jobs.__doc__ and "actions" in mcp_server.cron_jobs.__doc__


# ---- choosing ------------------------------------------------------------------------------------------------------

def test_a_choice_leaves_the_other_actions_open_and_is_taken_once(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=spawn)
    assert out["ok"] and out["decision"]["n"] == 1 and out["decision"]["status"] == "pending"
    assert out["decision"]["instruction"].startswith("In chat 7") and out["decision"]["summary"].startswith("Cristina")
    assert calls == [("deliver", "hi", "1")]
    st = cron.read_state(cfg.home)["hi"]
    for rep in (st["report"], st["runs"][-1]["report"]):   # both stored copies
        assert {a["id"]: a["state"] for a in rep["actions"]} == {"a1": "chosen", "a2": "open", "later": "open",
                                                                 "a4": "open"}
    again = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1201.0, spawn=spawn)
    assert not again["ok"] and again["gone"] and "Already decided: 'Reply yes to Cristina'" in again["text"]
    assert len(calls) == 1
    assert cron.listing(cfg.home, FakeTmux(), now=1300.0)["open_actions"] == 3
    second = cron.choose(cfg.home, "hi", 1100.0, "a4", now=1202.0, spawn=spawn)
    assert second["ok"] and second["decision"]["n"] == 2 and calls[-1] == ("deliver", "hi", "2")
    assert "decided #1" in (cfg.home / cron.LOG_FILE).read_text()


def test_a_dismiss_is_one_button_too(cfg, jobs):
    reported(cfg)
    cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=lambda *a: None)
    assert cron.choose(cfg.home, "hi", 1100.0, "later", now=1201.0, spawn=lambda *a: None)["ok"]
    states = {a["id"]: a["state"] for a in cron.read_state(cfg.home)["hi"]["report"]["actions"]}
    assert states == {"a1": "chosen", "a2": "open", "later": "chosen", "a4": "open"}


def test_the_same_run_answering_a_choice_keeps_the_open_actions(cfg, jobs):
    reported(cfg)
    cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=lambda *a: None)
    # The run did the reply and reports again, without new actions: the other three stay clickable.
    out = cron.report(cfg.home, "hi", "ok", "Reply to Cristina staged", now=1300.0)
    assert {a["id"]: a["state"] for a in out["report"]["actions"]} == {"a1": "chosen", "a2": "open", "later": "open",
                                                                       "a4": "open"}
    assert cron.listing(cfg.home, FakeTmux(), now=1400.0)["open_actions"] == 3
    assert cron.choose(cfg.home, "hi", 1300.0, "a4", now=1400.0, spawn=lambda *a: None)["ok"]
    # A new run starts clean.
    cron.record_run(cfg.home, "hi", 2000.0, session="s2", result="started", mode="open")
    assert "actions" not in cron.report(cfg.home, "hi", "ok", "all quiet", now=2100.0)["report"]


def test_dismiss_and_link_are_recorded_but_start_nothing(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", 1100.0, "later", now=1200.0, spawn=spawn)
    assert out["ok"] and out["decision"]["status"] == "done" and not calls


def test_something_else_sends_the_users_own_words(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    assert not cron.choose(cfg.home, "hi", 1100.0, cron.OTHER, text="  ", spawn=spawn)["ok"]
    out = cron.choose(cfg.home, "hi", 1100.0, cron.OTHER, text="Ask Cristina for 950 instead", now=1200.0, spawn=spawn)
    assert out["ok"] and out["decision"]["text"] == "Ask Cristina for 950 instead" and calls
    text = cron.decision_message("hi", out["decision"])
    assert text.startswith("[action #1 · hi] On your suggested actions the user wrote instead: Ask Cristina for 950")


def test_an_expired_action_is_refused(cfg, jobs):
    reported(cfg, actions=[{"label": "Accept", "kind": "do", "instruction": "say yes", "until": 1150.0},
                           {"label": "Later", "kind": "dismiss", "until": "2999-01-01T00:00"}])
    calls, spawn = spawned()
    listed = cron.listing(cfg.home, FakeTmux(), now=1200.0)
    assert [a["state"] for a in listed["jobs"][0]["report"]["actions"]] == ["expired", "open"]
    assert listed["open_actions"] == 1
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=spawn)
    assert not out["ok"] and "Too late" in out["text"] and not calls
    assert cron.choose(cfg.home, "hi", 1100.0, "a2", now=1200.0, spawn=spawn)["ok"]


def test_a_stale_report_asks_first(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    cron.record_run(cfg.home, "hi", 2000.0, session="s2", result="started")   # a newer run started since
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", now=2100.0, spawn=spawn)
    assert not out["ok"] and out["stale"] and "newer run" in out["text"] and "Still do it?" in out["text"]
    assert not calls and cron.read_state(cfg.home)["hi"]["report"]["actions"][1]["state"] == "open"
    assert cron.choose(cfg.home, "hi", 1100.0, "a1", confirm=True, now=2100.0, spawn=spawn)["ok"]


def test_notes_edited_by_hand_after_the_report_also_ask_first(cfg, jobs):
    reported(cfg, notes="from the run")
    cron.set_notes(cfg.home, "hi", "the piano is sold", now=1500.0)
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1600.0, spawn=lambda *a: None)
    assert out["stale"] and "edited by hand" in out["text"]


def test_a_new_report_replaces_the_open_actions_of_the_one_before(cfg, jobs):
    reported(cfg)
    reported(cfg, at=2100.0, run_at=2000.0, session="s2", actions=ACTIONS[:1])
    st = cron.read_state(cfg.home)["hi"]
    assert all(a["state"] == "replaced" for a in st["runs"][0]["report"]["actions"])
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", confirm=True, now=2200.0, spawn=lambda *a: None)
    assert not out["ok"] and "replaced" in out["text"]
    assert cron.listing(cfg.home, FakeTmux(), now=2200.0)["open_actions"] == 1


# ---- delivery and handover -----------------------------------------------------------------------------------------

def test_a_do_choice_is_typed_into_the_runs_open_tab(cfg, jobs, monkeypatch):
    reported(cfg)
    cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    monkeypatch.setattr(cron, "find_session", lambda db, sid: {"tmux_pane": "%7", "pid": os.getpid(), "ended_at": None}
                        if sid == SID else None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    typed = []
    assert cron.deliver(cfg.home, cfg.db, "hi", 1, tmux, type_text=lambda pane, text, timeout: typed.append((pane, text))
                        or True) == "sent"
    [(pane, text)] = typed
    assert pane == "%7" and text.startswith("[action #1 · hi] You chose: Reply yes to Cristina. Instruction: In chat 7")
    assert "\n" not in text and "go for exactly that" in text
    assert cron.find_decision(cfg.home, "hi", 1)["status"] == "sent"
    assert cron.deliver(cfg.home, cfg.db, "hi", 1, tmux, type_text=lambda *a, **k: True) == "gone"   # once
    assert cron_tidy.ACTION_PROMPT and text.startswith(cron_tidy.ACTION_PROMPT)


def test_with_the_tab_closed_a_fresh_run_is_queued_and_gets_the_choice(cfg, jobs, tmp_path, monkeypatch):
    reported(cfg)
    cron.choose(cfg.home, "hi", 1100.0, "a1", text="be friendly", now=1200.0, spawn=lambda *a: None)
    monkeypatch.setattr(cron, "find_session", lambda db, sid: None)
    assert cron.deliver(cfg.home, cfg.db, "hi", 1, FakeTmux(), type_text=lambda *a, **k: pytest.fail("typed")) \
        == "queued"
    st = cron.read_state(cfg.home)["hi"]
    assert st["run_requested"] and st["decisions"][0]["status"] == "queued"
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=3000.0)
    prompt = prompt_of(tmux)
    assert "not carried out yet. Do it first" in prompt
    assert "#1" in prompt and "'Reply yes to Cristina'" in prompt and "In chat 7 reply to Cristina" in prompt
    assert "their note: be friendly" in prompt and "Cristina offers 900." in prompt
    assert prompt.index("Do it first") < prompt.index("Task:\nsay hi and stop")
    assert cron.find_decision(cfg.home, "hi", 1)["status"] == "handed"


def test_the_decision_reaches_every_later_run_as_settled(cfg, jobs, tmp_path):
    reported(cfg)
    cron.choose(cfg.home, "hi", 1100.0, "later", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=3000.0)
    prompt = prompt_of(tmux)
    assert "Earlier decisions of the user" in prompt and "never ask again or contradict" in prompt
    assert "chose 'Not now' (dismiss)" in prompt and "Do it first" not in prompt
    assert 'actions=[{"label"' in prompt and 'summary="' in prompt   # every run is told to send them


def test_unanswered_actions_are_handed_on_to_the_next_run(cfg, jobs, tmp_path):
    reported(cfg)
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=3000.0)
    prompt = prompt_of(tmux)
    assert "has not answered yet" in prompt and "- Reply yes to Cristina (do): In chat 7" in prompt


def test_a_resume_job_is_told_too(cfg):
    st = {"decisions": [{"n": 2, "label": "Go", "kind": "do", "instruction": "do it", "at": 5.0, "status": "pending"}]}
    text = cron.with_report_hint("hi", "check", st)
    assert "Do it first" in text and "#2" in text and "summary=" in text


def test_a_long_decision_is_typed_as_a_pointer(cfg, jobs, capsys):
    reported(cfg, actions=[{"label": "Write", "kind": "do", "instruction": "x" * 1500}])
    d = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=lambda *a: None)["decision"]
    text = cron.decision_message("hi", d)
    assert len(text) < cron.TYPED_MAX + 200 and "agent-tower cron decision hi 1" in text
    assert "x" * 1500 in cron.decision_message("hi", d, full=True)


def test_a_removed_job_archives_its_decisions(cfg, jobs):
    reported(cfg)
    cron.choose(cfg.home, "hi", 1100.0, "later", now=1200.0, spawn=lambda *a: None)
    cron.remove_job("hi", jobs, home=cfg.home)
    [archived] = [json.loads(line) for line in (cfg.home / cron.REMOVED_FILE).read_text().splitlines()]
    assert archived["decisions"][0]["label"] == "Not now"


def test_tidy_keeps_a_tab_whose_actions_wait(cfg):
    rep = cron.clean_report({"status": "ok", "message": "", "at": 1.0,
                             "actions": [{"id": "a1", "label": "x", "kind": "dismiss", "state": "open"}]})
    assert cron.open_actions(rep)


# ---- push ----------------------------------------------------------------------------------------------------------

def test_push_shows_the_top_actions_and_a_tap_chooses(cfg, jobs, conn):
    key, auth, sub = browser()
    push.subscribe(conn, sub, label="phone")
    reported(cfg)
    svc = Service()
    out = push.cron_push(conn, cfg.home, "hi", 1100.0, post=svc)
    assert out["ok"]
    msg = json.loads(decrypt(svc.calls[0][1], key, auth))
    assert msg["title"] == "⏰ hi" and msg["cron"] == "hi" and msg["url"] == "/#cron=hi"
    # primary first; the link needs a page, so it is left to the card
    assert [a["action"] for a in msg["actions"]] == ["cron:a4", "cron:a1"]
    calls, spawn = spawned()
    tap = push.press(conn, msg["id"], "cron:a4", now=1200.0, spawn=spawn, home=cfg.home)
    assert tap["ok"] and calls == [("deliver", "hi", "1")]
    assert cron.find_decision(cfg.home, "hi", 1)["by"] == "push"
    assert not push.press(conn, msg["id"], "cron:a1", now=1201.0, spawn=spawn, home=cfg.home)["ok"]


def test_a_stale_push_button_sends_the_user_to_the_card(cfg, jobs, conn):
    push.subscribe(conn, browser()[2], label="phone")
    reported(cfg)
    svc = Service()
    push.cron_push(conn, cfg.home, "hi", 1100.0, post=svc)
    push_id = conn.execute("SELECT MAX(id) FROM push_log").fetchone()[0]
    cron.record_run(cfg.home, "hi", 2000.0, session="s2", result="started")
    tap = push.press(conn, push_id, "cron:a4", now=2100.0, spawn=lambda *a: None, home=cfg.home)
    assert not tap["ok"] and "Open its card" in tap["text"]
    assert cron.read_state(cfg.home)["hi"].get("decisions") is None


# ---- follow-up (#45) -----------------------------------------------------------------------------------------------

def test_a_follow_up_is_a_decision_with_or_without_a_report_and_closes_nothing(cfg, jobs):
    calls, spawn = spawned()
    assert not cron.follow_up(cfg.home, "hi", "   ", spawn=spawn)["ok"] and not calls
    assert cron.follow_up(cfg.home, "gone", "what?", spawn=spawn)["gone"]
    out = cron.follow_up(cfg.home, "hi", "What did Jonas answer?", now=900.0, spawn=spawn)   # no report yet
    assert out["ok"] and out["decision"]["n"] == 1 and calls == [("deliver", "hi", "1")]
    reported(cfg)
    out = cron.follow_up(cfg.home, "hi", "Lower the price to 850", now=1200.0, spawn=spawn)
    d = out["decision"]
    assert d["n"] == 2 and d["action"] == cron.FOLLOWUP and d["status"] == "pending"
    assert d["text"] == "Lower the price to 850" and d["summary"].startswith("Cristina offers 900.")
    st = cron.read_state(cfg.home)["hi"]
    assert st["decision_seq"] == 2 and [x["n"] for x in st["decisions"]] == [1, 2]
    assert all(a["state"] == "open" for a in st["report"]["actions"])   # the report's actions still wait
    assert cron.choose(cfg.home, "hi", 1100.0, "a1", now=1300.0, spawn=spawn)["ok"]


def test_the_cli_takes_a_follow_up_on_stdin(cfg, jobs, monkeypatch, capsys):
    import io
    import argparse
    monkeypatch.setattr(cron, "_spawn", lambda *a: None)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"text": "status?"})))
    args = argparse.Namespace(action="followup", name="hi", extra=None)
    assert cron.cli(cfg, args) == 0
    assert json.loads(capsys.readouterr().out)["decision"]["text"] == "status?"


def test_a_follow_up_is_typed_into_the_last_runs_open_tab(cfg, jobs, monkeypatch):
    reported(cfg)
    cron.follow_up(cfg.home, "hi", "What did Jonas answer?", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    monkeypatch.setattr(cron, "find_session", lambda db, sid: {"tmux_pane": "%7", "pid": os.getpid(), "ended_at": None}
                        if sid == SID else None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    typed = []
    assert cron.deliver(cfg.home, cfg.db, "hi", 1, tmux,
                        type_text=lambda pane, text, timeout: typed.append((pane, text)) or True) == "sent"
    [(pane, text)] = typed
    assert pane == "%7" and text.startswith("[follow-up #1 · hi] The user asks, with this job as context: What did")
    assert "\n" not in text and 'cron_jobs(action="report", name="hi"' in text
    assert text.startswith(cron_tidy.FOLLOWUP_PROMPT)
    assert cron.find_decision(cfg.home, "hi", 1)["status"] == "sent"
    assert "x" * 900 in cron.decision_message("hi", {**cron.find_decision(cfg.home, "hi", 1), "text": "x" * 900},
                                              full=True)
    assert "agent-tower cron decision hi 1" in cron.decision_message("hi", {"n": 1, "action": cron.FOLLOWUP,
                                                                              "text": "x" * 900})


def test_with_the_tab_closed_a_follow_up_starts_a_fresh_session_with_the_job_as_context(cfg, jobs, tmp_path,
                                                                                       monkeypatch):
    reported(cfg)
    assert cron.choose(cfg.home, "hi", 1100.0, "later", now=1150.0, spawn=lambda *a: None)["ok"]
    cron.set_notes(cfg.home, "hi", "Cristina: 900, Sunday 17:00 open.", now=1160.0)
    cron.follow_up(cfg.home, "hi", "Lower the price to 850 and tell everyone", now=1200.0, spawn=lambda *a: None)
    monkeypatch.setattr(cron, "find_session", lambda db, sid: None)
    assert cron.deliver(cfg.home, cfg.db, "hi", 2, FakeTmux(), type_text=lambda *a, **k: pytest.fail("typed")) \
        == "queued"
    st = cron.read_state(cfg.home)["hi"]
    assert st["run_requested"] and st["run_why"] == cron.FOLLOWUP_WHY
    tmux = FakeTmux()
    fired = cron.Scheduler(cron.Runner(cfg.home, cfg.db, tmux), jobs).tick(now=3000.0)
    assert fired and "started (follow-up)" in fired[0][1]
    prompt = prompt_of(tmux)
    assert prompt.startswith(cron_tidy.cron.FOLLOWUP_HEAD) and "NOT its scheduled run" in prompt
    assert "Task:\nsay hi and stop" not in prompt                                   # the task, but only as context
    assert "for context only (do not run it again unless the user asks for that):\nsay hi and stop" in prompt
    assert "Cristina: 900, Sunday 17:00 open." in prompt                           # notes
    assert "3 offers for the piano" in prompt and "Cristina offers 900." in prompt  # the last report
    assert "chose 'Not now' (dismiss)" in prompt                                  # earlier decisions
    assert prompt.count("Lower the price to 850") == 1                            # the text once, as the task
    assert prompt.index("Lower the price") > prompt.index("for context only")
    assert "your task" in prompt and 'cron_jobs(action="report", name="hi"' in prompt
    assert cron.find_decision(cfg.home, "hi", 2)["status"] == "handed"
    assert not cron.read_state(cfg.home)["hi"].get("run_requested")
    assert cron.listing(cfg.home, FakeTmux(), now=3000.0)["jobs"][0]["decisions"][0]["action"] == cron.FOLLOWUP


def test_a_follow_up_waits_while_a_run_works_and_is_dropped_once_a_run_took_it(cfg, jobs, tmp_path, monkeypatch):
    cron.follow_up(cfg.home, "hi", "status?", now=1200.0, spawn=lambda *a: None)
    monkeypatch.setattr(cron, "find_session", lambda db, sid: None)
    cron.deliver(cfg.home, cfg.db, "hi", 1, FakeTmux())
    cron.update_state(cfg.home, "hi", pane="%9", started=0.0)
    tmux = FakeTmux()
    tmux.panes["%9"] = ("claude", BUSY)
    sched = cron.Scheduler(cron.Runner(cfg.home, cfg.db, tmux), jobs)
    assert sched.tick(now=3000.0) == []                       # queued, not skipped
    st = cron.read_state(cfg.home)["hi"]
    assert st["run_requested"] and "skipped" not in st
    cron.hand_over(cfg.home, "hi", 3010.0)                    # the working run's successor got it in its prompt
    tmux.panes["%9"] = ("claude", IDLE)
    assert sched.tick(now=3020.0) == [] and not cron.read_state(cfg.home)["hi"].get("run_requested")


def test_a_scheduled_run_after_a_follow_up_is_told_about_it(cfg, jobs, tmp_path):
    cron.follow_up(cfg.home, "hi", "Also ask about the bench", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=3000.0)
    prompt = prompt_of(tmux)
    assert "asked as a follow-up: Also ask about the bench" in prompt and "Do it first" in prompt
    assert "Task:\nsay hi and stop" in prompt


def test_a_resume_job_gets_the_follow_up_not_its_prompt(cfg):
    st = {"decisions": [{"n": 3, "action": cron.FOLLOWUP, "text": "status?", "at": 5.0, "status": "queued"}]}
    text = cron.Runner._resume_prompt(job(session=SID, mode="resume"), st, cron.FOLLOWUP_WHY)
    assert text.startswith(cron.FOLLOWUP_HEAD) and "status?" in text and "say hi and stop" not in text
    assert text.count("status?") == 1


def test_tidy_does_not_count_a_follow_up_as_taking_over(cfg):
    for prefix in (cron_tidy.FOLLOWUP_PROMPT, cron.FOLLOWUP_HEAD):
        assert prefix.startswith(("[", "("))


# ---- mutes (🔕 in Tower control) -----------------------------------------------------------------------------------

DIGEST = "4 threads wait on you\nWaiting on you:\n- NEW Roneet: stack your PR on his\n- Jason: the cube as marts\nComing up:\n- Pashka: next week"


def test_waiting_items_come_from_the_waiting_group_only(cfg, jobs):
    items = cron.waiting_items({"text": DIGEST})
    assert [(i["key"], i["new"]) for i in items] == [("roneet", True), ("jason", False)]
    assert items[0]["text"] == "Roneet: stack your PR on his"


def test_a_muted_row_hides_for_its_time_and_a_new_item_comes_through(cfg, jobs):
    cron.set_digest(cfg.home, "hi", DIGEST, now=1000.0)
    assert cron.mute(cfg.home, "hi", "Jason: anything", minutes=60, now=1000.0)["ok"]   # the key is the name
    assert cron.mute(cfg.home, "hi", "Roneet: x", minutes=60, now=1000.0)["ok"]
    listed = cron.listing(cfg.home, FakeTmux(), now=1100.0)
    rows = {w["key"]: w for w in listed["jobs"][0]["waiting"]}
    assert rows["jason"]["muted"]["until"] == 1000.0 + 3600 and rows["roneet"]["muted"]   # muted while NEW: holds
    assert listed["waiting"] == 0
    cron.set_digest(cfg.home, "hi", DIGEST, now=1050.0)   # a later run marks Roneet NEW again: it comes through
    assert cron.listing(cfg.home, FakeTmux(), now=1100.0)["waiting"] == 1
    assert cron.listing(cfg.home, FakeTmux(), now=1000.0 + 3601)["waiting"] == 2   # time is up
    assert not cron.mute(cfg.home, "hi", "x", minutes=7)["ok"]


def test_until_it_changes_holds_while_the_text_stays(cfg, jobs):
    cron.set_digest(cfg.home, "hi", DIGEST, now=1000.0)
    assert cron.mute(cfg.home, "hi", "jason", change=True, now=1000.0)["ok"]
    assert cron.listing(cfg.home, FakeTmux(), now=99999.0)["jobs"][0]["waiting"][1]["muted"]["until"] is None
    cron.set_digest(cfg.home, "hi", DIGEST.replace("the cube as marts", "gave you dbt access"), now=2000.0)
    assert cron.listing(cfg.home, FakeTmux(), now=2001.0)["jobs"][0]["waiting"][1]["muted"] is None
    assert cron.mute(cfg.home, "hi", "jason", minutes=10, now=2001.0)["ok"]
    assert cron.mute(cfg.home, "hi", "jason", minutes=0, now=2002.0)["ok"]   # unmute
    assert cron.listing(cfg.home, FakeTmux(), now=2003.0)["jobs"][0]["mutes"] == {}


def test_a_muted_job_leaves_the_counts_and_holds_its_pushes(cfg, jobs, conn):
    reported(cfg)
    cron.set_digest(cfg.home, "hi", DIGEST, now=1100.0)
    assert cron.listing(cfg.home, FakeTmux(), now=1200.0)["open_actions"] == 4
    assert cron.mute(cfg.home, "hi", minutes=60, now=1200.0)["ok"]
    listed = cron.listing(cfg.home, FakeTmux(), now=1300.0)
    assert listed["jobs"][0]["muted"] and listed["open_actions"] == 0 and listed["waiting"] == 0 and listed["failed"] == 0
    assert listed["jobs"][0]["open_actions"] == 4   # the card still offers them
    svc = Service()
    out = push.notify(conn, cfg.home, "hi", title="⏰ hi", post=svc, now=1300.0)
    assert not out["ok"] and "muted" in out["reason"] and not svc.calls
    assert "muted 60 min: the job" in (cfg.home / cron.LOG_FILE).read_text()


def test_actions_go_on_the_waiting_rows_they_answer(cfg, jobs):
    actions = [{"label": "Plan the stack (Roneet)", "kind": "do", "instruction": "x"},
               {"label": "Draft a reply", "kind": "do", "instruction": "y", "for": "Jason"},
               {"label": "Not now", "kind": "dismiss"}]
    reported(cfg, actions=actions)
    cron.set_digest(cfg.home, "hi", DIGEST, now=1200.0)
    rows = {w["key"]: w["actions"] for w in cron.listing(cfg.home, FakeTmux(), now=1300.0)["jobs"][0]["waiting"]}
    assert rows == {"roneet": ["a1"], "jason": ["a2"]}   # "Not now" names no one: it stays on the card
    assert cron.read_state(cfg.home)["hi"]["report"]["actions"][1]["for"] == "Jason"


def test_the_next_report_is_the_result_of_the_running_choice_with_its_link(cfg, jobs):
    actions = [{"label": "Draft a reply to Jason", "kind": "do", "instruction": "Stage a draft", "yields": "draft"},
               {"label": "Draft a reply to Alessio", "kind": "do", "instruction": "Stage another"}]
    reported(cfg, actions=actions)
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=lambda *a: None)
    assert out["decision"]["yields"] == "draft"
    assert "It yields a draft: report url=" in cron.decision_message("hi", out["decision"])
    cron.choose(cfg.home, "hi", 1100.0, "a2", now=1201.0, spawn=lambda *a: None)
    assert not cron.report(cfg.home, "hi", "ok", "x", now=1250.0, url="javascript:alert(1)")["ok"]
    cron.report(cfg.home, "hi", "ok", "Jason draft staged", now=1300.0, url="https://slack.com/archives/C1/p1")
    first, second = cron.read_state(cfg.home)["hi"]["decisions"]
    assert first["status"] == "done" and first["result"] == {"status": "ok", "message": "Jason draft staged", "at": 1300.0,
                                                             "url": "https://slack.com/archives/C1/p1"}
    assert "result" not in second   # the oldest running choice gets the report; the next report is the second's
    cron.report(cfg.home, "hi", "ok", "Alessio draft staged", now=1400.0)
    assert cron.read_state(cfg.home)["hi"]["decisions"][1]["result"]["message"] == "Alessio draft staged"


TYPES = [{"type": "draft", "label": "Draft a reply", "kind": "do", "yields": "draft", "source": "thread",
          "instruction": "Stage a Slack DRAFT only, never send."},
         {"type": "drop", "label": "Drop", "kind": "dismiss"}]


def typed_job(tmp_path, **kw):
    out = cron.add_job("hi", "0 8 * * *", "say hi and stop", folder=str(tmp_path), actions=TYPES, **kw)
    assert out["ok"], out


def test_a_jobs_action_types_fill_in_its_runs_actions(cfg, jobs, tmp_path):
    typed_job(tmp_path)
    job = cron.load_jobs()[0][0]
    assert [t["type"] for t in job.actions] == ["draft", "drop"] and job.free_actions is False
    out = reported(cfg, actions=[{"type": "draft", "for": "Jason", "instruction": "Thread C1/1.2; gist: yes",
                                  "url": "https://slack.com/archives/C1/p12"}, {"type": "drop", "for": "Oleksii"}])
    a, b = out["report"]["actions"]
    assert a["label"] == "Draft a reply" and a["kind"] == "do" and a["yields"] == "draft" and a["source"] == "thread"
    assert a["instruction"] == "Stage a Slack DRAFT only, never send. Thread C1/1.2; gist: yes"
    assert a["url"] == "https://slack.com/archives/C1/p12" and b["kind"] == "dismiss" and b["for"] == "Oleksii"
    bad = cron.report(cfg.home, "hi", "ok", "x", actions=[{"type": "send", "instruction": "x"}])
    assert not bad["ok"] and "draft, drop" in bad["error"]
    free = cron.report(cfg.home, "hi", "ok", "x", actions=[{"label": "Own idea", "kind": "do", "instruction": "x"}])
    assert not free["ok"] and "pass type=" in free["error"]
    assert "This job's action types" in cron.report_how("hi") and "Offer no other actions" in cron.report_how("hi")


def test_types_survive_the_file_and_an_edit_from_the_form(cfg, jobs, tmp_path):
    typed_job(tmp_path, free_actions=True)
    assert "actions = [{ type = \"draft\"" in cron.jobs_path().read_text()
    out = cron.save_job({"old_name": "hi", "name": "hi", "when": "0 9 * * *", "prompt": "p", "mode": "open",
                         "folder": str(tmp_path)})
    assert out["ok"] and out["job"]["action_types"][0]["type"] == "draft" and out["job"]["free_actions"] is True
    assert cron.report(cfg.home, "hi", "ok", "x", actions=[{"label": "Own idea", "kind": "do", "instruction": "x"}])["ok"]


def test_any_action_may_link_to_where_its_subject_lives(cfg, jobs):
    out = reported(cfg, actions=[{"label": "Reply", "kind": "do", "instruction": "x", "url": "https://slack.com/t",
                                  "source": "thread"}])
    assert out["report"]["actions"][0]["url"] == "https://slack.com/t"
    assert not cron.report(cfg.home, "hi", "ok", "x", actions=[{"label": "R", "kind": "do", "instruction": "x",
                                                               "url": "ftp://x"}])["ok"]


def test_an_edit_keeps_the_job_in_its_place(cfg, jobs, tmp_path):
    cron.add_job("later", "0 9 * * *", "p", folder=str(tmp_path))
    cron.add_job("hi", "0 7 * * *", "edited", folder=str(tmp_path))
    assert [j.name for j in cron.load_jobs()[0]] == ["hi", "later"]


# ---- drafts: written by the run, read, edited, rewritten and staged in Tower control -----------------------------------

DRAFTED = [{"label": "Draft a reply to Alessio", "kind": "do", "instruction": "Stage a Slack draft in thread X.",
            "yields": "draft", "for": "Alessio", "draft": "yep - on it\nwill send numbers by tomorrow"},
           {"label": "Drop", "kind": "dismiss"}]


def test_a_do_action_carries_its_draft_with_line_breaks(cfg, jobs):
    rep = reported(cfg, actions=DRAFTED)["report"]
    assert rep["actions"][0]["draft"] == "yep - on it\nwill send numbers by tomorrow"
    assert "draft" not in rep["actions"][1]   # only a do action has one
    long = [{**DRAFTED[0], "draft": "x" * (cron.DRAFT_MAX + 50)}]
    assert len(reported(cfg, actions=long, at=1200.0)["report"]["actions"][0]["draft"]) == cron.DRAFT_MAX


def test_staging_an_edited_draft_keeps_both_texts_and_the_typed_line_points_to_it(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=spawn, draft="yep - on it\nfriday latest")
    d = out["decision"]
    assert out["ok"] and d["draft"] == "yep - on it\nfriday latest" and d["drafted"].endswith("by tomorrow")
    typed = cron.decision_message("hi", d)
    assert "\n" not in typed and "agent-tower cron decision hi 1" in typed and "approved" in typed
    full = cron.decision_message("hi", d, full=True)
    assert full.endswith("The text to stage:\nyep - on it\nfriday latest") and "word for word" in full
    same = cron.choose(cfg.home, "hi", 1100.0, "a2", now=1201.0, spawn=spawn)["decision"]
    assert "draft" not in same
    assert "stage exactly this text" in cron.decisions_text(cron.read_state(cfg.home)["hi"])


def test_unedited_draft_is_staged_as_written(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    d = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=spawned()[1])["decision"]
    assert d["draft"].endswith("by tomorrow") and "drafted" not in d


def test_a_nudge_asks_for_a_new_draft_and_redraft_replaces_it(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    calls, spawn = spawned()
    out = cron.nudge(cfg.home, "hi", 1100.0, "a1", "shorter", now=1200.0, spawn=spawn)
    d = out["decision"]
    assert out["ok"] and d["kind"] == cron.NUDGE and d["text"] == "shorter, fewer words" and calls == [("deliver", "hi", "1")]
    typed = cron.decision_message("hi", d)
    assert typed.startswith("[redraft #1 · hi]") and 'action="redraft"' in typed
    assert "Stage and send nothing" in typed
    assert cron.decision_message("hi", d, full=True).endswith("The current draft:\n" + DRAFTED[0]["draft"])
    st = cron.read_state(cfg.home)["hi"]
    assert all(a["state"] == "open" for a in st["report"]["actions"])   # a nudge chooses nothing
    # a report in between (the run's answer) gives no result to the nudge: it is not a do choice
    bad = cron.set_drafts(cfg.home, "hi", [{"id": "a2", "draft": "x"}], now=1300.0)
    assert not bad["ok"] and "a1" in bad["error"]
    out = cron.set_drafts(cfg.home, "hi", json.dumps([{"id": "a1", "draft": "on it - friday"}]), now=1300.0)
    assert out["ok"] and out["redrafted"] == ["a1"]
    st = cron.read_state(cfg.home)["hi"]
    for rep in (st["report"], st["runs"][-1]["report"]):
        a = rep["actions"][0]
        assert a["draft"] == "on it - friday" and a["drafts"] == [DRAFTED[0]["draft"]]
    nudged = cron.find_decision(cfg.home, "hi", 1)
    assert nudged["status"] == "done" and nudged["result"]["message"] == "rewritten"
    # staging now stages the new text
    staged = cron.choose(cfg.home, "hi", 1100.0, "a1", now=1400.0, spawn=spawn)["decision"]
    assert staged["draft"] == "on it - friday"


def test_a_nudge_on_a_chosen_or_draftless_action_is_refused(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    calls, spawn = spawned()
    assert not cron.nudge(cfg.home, "hi", 1100.0, "a2", "shorter", spawn=spawn)["ok"]
    assert not cron.nudge(cfg.home, "hi", 1100.0, "a1", "  ", spawn=spawn)["ok"]
    cron.choose(cfg.home, "hi", 1100.0, "a1", now=1200.0, spawn=spawn)
    out = cron.nudge(cfg.home, "hi", 1100.0, "a1", "shorter", spawn=spawn)
    assert not out["ok"] and "chosen" in out["text"]


def test_a_fresh_run_is_told_about_a_pending_nudge(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    cron.nudge(cfg.home, "hi", 1100.0, "a1", "say no", now=1200.0, spawn=spawned()[1])
    text = cron.decisions_text(cron.read_state(cfg.home)["hi"])
    assert "asked to rewrite the draft" in text and "say no" in text and "stage nothing" in text


def test_a_draft_job_asks_its_runs_to_write_drafts(cfg, jobs, tmp_path):
    types = [{"type": "draft", "label": "Draft a reply", "kind": "do", "yields": "draft", "instruction": "Slack draft only."}]
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path), actions=types)
    assert "pass it as draft=" in cron.report_how("hi")
    rep = reported(cfg, actions=[{"type": "draft", "for": "Alessio", "instruction": "thread X", "draft": "yep"}])["report"]
    assert rep["actions"][0]["draft"] == "yep" and rep["actions"][0]["yields"] == "draft"


def test_waiting_on_your_reply_is_a_waiting_group_too(cfg, jobs):
    items = cron.waiting_items({"text": "head\nWaiting on your reply:\n- Jason: cube\nDraft staged, not sent:\n- Roneet: PR"})
    assert [i["key"] for i in items] == ["jason"]


def test_an_action_goes_on_its_item_in_any_group_and_makes_it_wait(cfg, jobs):
    reported(cfg, actions=[{"label": "Investigate", "kind": "do", "instruction": "look", "for": "parity"},
                           {"label": "Dashboard", "kind": "link", "url": "https://example.com/d"}],
             digest="Fine, parity open\nToday:\n- drift 1.4%: fine\n- NEW parity: 3 rows\nWatch:\n- Mon sample")
    item = cron.listing(cfg.home, FakeTmux(), now=1200.0)["jobs"][0]
    assert [(i["key"], i["actions"]) for i in item["digest_items"]] == [("drift 1.4%", []), ("parity", ["a1"]),
                                                                         ("mon sample", [])]
    assert [w["key"] for w in item["waiting"]] == ["parity"]   # waits on the user while its action is open
    cron.choose(cfg.home, "hi", 1100.0, "a1", now=1300.0, spawn=spawned()[1])
    assert cron.listing(cfg.home, FakeTmux(), now=1400.0)["jobs"][0]["waiting"] == []
