"""Cron runs' summary and suggested actions (#43): report validation, a choice, its delivery and handover, push."""
import json
from datetime import datetime
import os

import pytest

from agent_tower import cron, cron_tidy, push
from test_cron import SID, BUSY, FakeTmux, IDLE, job, prompt_of
from test_push import Service, browser, decrypt

ACTIONS = [{"label": "Reply yes to Cristina", "kind": "do", "instruction": "In chat 7 reply to Cristina: 'Yes, Sunday 17:00 works.'"},
           {"label": "Open the listing", "kind": "link", "url": "https://example.com/listing/1"},
           {"label": "Not now", "kind": "dismiss", "id": "later"},
           {"label": "Decline all", "kind": "do", "instruction": "Decline the three offers politely.", "primary": True}]


CRISTINA = [{"id": "cristina", "what": "Cristina: offers 900", "actions": ACTIONS}]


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


def acts(cfg, item=""):
    """{action id: state} of a focuson's actions (the patrol's own by default)."""
    st = cron.read_state(cfg.home)["hi"]
    actions = st.get("job_actions") or [] if item == "" else \
        next(f for f in st["focusons"] if f["id"] == item)["actions"]
    return {a["id"]: a["state"] for a in actions}


def focusons(cfg, now=1200.0):
    return cron.listing(cfg.home, FakeTmux(), now=now)["jobs"][0]["focusons"]


def job_actions(cfg, now=1200.0):
    return cron.listing(cfg.home, FakeTmux(), now=now)["jobs"][0]["job_actions"]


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
    assert rep["summary"] == "Cristina offers 900.\nTwo more." and "actions" not in rep
    assert out["open_actions"] == 4
    own = job_actions(cfg)   # no items: the job's own actions
    assert own[0]["label"] == "Decline all"
    assert [a["id"] for a in own] == ["a4", "a1", "a2", "later"]
    assert all(a["state"] == "open" and a["offered"] == 1100.0 for a in own)
    listed = cron.listing(cfg.home, FakeTmux(), now=1200.0)
    assert listed["open_actions"] == 4 and listed["jobs"][0]["focusons"] == []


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
    out = cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=spawn)
    assert out["ok"] and out["decision"]["n"] == 1 and out["decision"]["status"] == "pending"
    assert out["decision"]["instruction"].startswith("In chat 7") and out["decision"]["summary"].startswith("Cristina")
    assert calls == [("deliver", "hi", "1")]
    assert acts(cfg) == {"a1": "chosen", "a2": "open", "later": "open", "a4": "open"}
    again = cron.choose(cfg.home, "hi", "", "a1", now=1201.0, spawn=spawn)
    assert not again["ok"] and again["gone"] and "Already decided: 'Reply yes to Cristina'" in again["text"]
    assert len(calls) == 1
    assert cron.listing(cfg.home, FakeTmux(), now=1300.0)["open_actions"] == 3
    second = cron.choose(cfg.home, "hi", "", "a4", now=1202.0, spawn=spawn)
    assert second["ok"] and second["decision"]["n"] == 2 and calls[-1] == ("deliver", "hi", "2")
    assert "decided #1" in (cfg.home / cron.LOG_FILE).read_text()


def test_a_dismiss_is_one_button_too(cfg, jobs):
    reported(cfg)
    cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=lambda *a: None)
    assert cron.choose(cfg.home, "hi", "", "later", now=1201.0, spawn=lambda *a: None)["ok"]
    assert acts(cfg) == {"a1": "chosen", "a2": "open", "later": "chosen", "a4": "open"}   # the job item stays


def test_a_report_without_items_leaves_the_items_and_actions_as_they_are(cfg, jobs):
    reported(cfg)
    cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=lambda *a: None)
    # The run did the reply and reports again, without items or actions: the other three stay clickable.
    cron.report(cfg.home, "hi", "ok", "Reply to Cristina staged", now=1300.0)
    assert acts(cfg) == {"a1": "chosen", "a2": "open", "later": "open", "a4": "open"}
    assert cron.listing(cfg.home, FakeTmux(), now=1400.0)["open_actions"] == 3
    assert cron.choose(cfg.home, "hi", "", "a4", now=1400.0, spawn=lambda *a: None)["ok"]
    # A run that reports the picture (items=[]) puts them away.
    cron.record_run(cfg.home, "hi", 2000.0, session="s2", result="started", mode="open")
    out = cron.report(cfg.home, "hi", "ok", "all quiet", now=2100.0, items=[])
    assert out["open_actions"] == 0 and cron.listing(cfg.home, FakeTmux(), now=2200.0)["open_actions"] == 0


def test_dismiss_and_link_are_recorded_but_start_nothing(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", "", "later", now=1200.0, spawn=spawn)
    assert out["ok"] and out["decision"]["status"] == "done" and not calls


def test_something_else_sends_the_users_own_words(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    assert not cron.choose(cfg.home, "hi", "", cron.OTHER, text="  ", spawn=spawn)["ok"]
    out = cron.choose(cfg.home, "hi", "", cron.OTHER, text="Ask Cristina for 950 instead", now=1200.0, spawn=spawn)
    assert out["ok"] and out["decision"]["text"] == "Ask Cristina for 950 instead" and calls
    text = cron.decision_message("hi", out["decision"])
    assert text.startswith("[action #1 · hi] On your suggested actions the user wrote instead: Ask Cristina for 950")


def test_an_expired_action_is_refused(cfg, jobs):
    reported(cfg, actions=[{"label": "Accept", "kind": "do", "instruction": "say yes", "until": 1150.0},
                           {"label": "Later", "kind": "dismiss", "until": "2999-01-01T00:00"}])
    calls, spawn = spawned()
    listed = cron.listing(cfg.home, FakeTmux(), now=1200.0)
    assert [a["state"] for a in listed["jobs"][0]["job_actions"]] == ["expired", "open"]
    assert listed["open_actions"] == 1
    out = cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=spawn)
    assert not out["ok"] and "Too late" in out["text"] and not calls
    assert cron.choose(cfg.home, "hi", "", "a2", now=1200.0, spawn=spawn)["ok"]


def test_a_stale_report_asks_first(cfg, jobs):
    reported(cfg)
    calls, spawn = spawned()
    cron.record_run(cfg.home, "hi", 2000.0, session="s2", result="started")   # a newer run started since
    out = cron.choose(cfg.home, "hi", "", "a1", now=2100.0, spawn=spawn)
    assert not out["ok"] and out["stale"] and "newer run" in out["text"] and "Still do it?" in out["text"]
    assert not calls and acts(cfg)["a1"] == "open"
    assert cron.choose(cfg.home, "hi", "", "a1", confirm=True, now=2100.0, spawn=spawn)["ok"]


def test_notes_edited_by_hand_after_the_report_also_ask_first(cfg, jobs):
    reported(cfg, notes="from the run")
    cron.set_notes(cfg.home, "hi", "the piano is sold", now=1500.0)
    out = cron.choose(cfg.home, "hi", "", "a1", now=1600.0, spawn=lambda *a: None)
    assert out["stale"] and "edited by hand" in out["text"]


def test_a_new_report_replaces_the_open_actions_of_the_one_before(cfg, jobs):
    reported(cfg)
    reported(cfg, at=2100.0, run_at=2000.0, session="s2", actions=ACTIONS[:1])
    assert acts(cfg) == {"a1": "open"} and job_actions(cfg, 2200.0)[0]["offered"] == 2100.0
    out = cron.choose(cfg.home, "hi", "", "later", confirm=True, now=2200.0, spawn=lambda *a: None)
    assert not out["ok"] and "does not exist" in out["text"]
    assert cron.listing(cfg.home, FakeTmux(), now=2200.0)["open_actions"] == 1


# ---- delivery and handover -----------------------------------------------------------------------------------------

def test_a_do_choice_is_typed_into_the_runs_open_tab(cfg, jobs, monkeypatch):
    reported(cfg)
    cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=lambda *a: None)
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


def test_a_tab_whose_agent_predates_the_towers_code_gets_nothing_typed_a_fresh_run_takes_it(cfg, jobs, monkeypatch):
    reported(cfg)
    cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    monkeypatch.setattr(cron, "find_session", lambda db, sid: {"tmux_pane": "%7", "pid": os.getpid(), "ended_at": None}
                        if sid == SID else None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    monkeypatch.setattr(cron, "pane_outdated", lambda pane, tmux: pane == "%7")
    assert cron.deliver(cfg.home, cfg.db, "hi", 1, tmux, type_text=lambda *a, **k: pytest.fail("typed")) == "queued"
    assert cron.read_state(cfg.home)["hi"]["run_requested"]
    assert "predates the Tower's code" in "".join(cron.read_log(cfg.home, 5))


def test_pane_outdated_compares_the_agents_start_with_the_code():
    me = cron.process_started(os.getpid())
    assert me and abs(me - __import__("time").time()) < 24 * 3600
    tmux = lambda *a: str(os.getpid())
    assert cron.pane_outdated("%1", tmux) == (me < cron.code_time())
    assert cron.pane_outdated("%1", lambda *a: "") is False   # no pane pid: type as before


def test_with_the_tab_closed_a_fresh_run_is_queued_and_gets_the_choice(cfg, jobs, tmp_path, monkeypatch):
    reported(cfg)
    cron.choose(cfg.home, "hi", "", "a1", text="be friendly", now=1200.0, spawn=lambda *a: None)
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
    cron.choose(cfg.home, "hi", "", "later", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=3000.0)
    prompt = prompt_of(tmux)
    assert "Earlier decisions of the user" in prompt and "never ask again or contradict" in prompt
    assert "chose 'Not now' (drop)" in prompt and "Do it first" not in prompt
    assert 'focusons=[{"id"' in prompt and 'summary="' in prompt   # every run is told


def test_the_focusons_are_handed_on_to_the_next_run(cfg, jobs, tmp_path):
    reported(cfg, actions=None, focusons=[{"id": "cristina", "what": "Cristina: offers 900", "actions": ACTIONS[:1]},
                                          {"id": "jonas", "what": "Jonas: maybe Sunday"},
                                          {"id": "oleksii", "what": "Oleksii: ping", "actions": [ACTIONS[2]]}])
    cron.choose(cfg.home, "hi", "oleksii", "later", now=1200.0, spawn=lambda *a: None)
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=3000.0)
    prompt = prompt_of(tmux)
    assert "The focusons the user has now" in prompt and "under the same id" in prompt
    assert '- id "cristina" [open] Cristina: offers 900' in prompt and '- id "jonas" [open] Jonas: maybe Sunday' in prompt
    assert '- id "oleksii" [dropped by the user: do not raise it again' in prompt


def test_a_resume_job_is_told_too(cfg):
    st = {"decisions": [{"n": 2, "label": "Go", "kind": "do", "instruction": "do it", "at": 5.0, "status": "pending"}]}
    text = cron.with_report_hint("hi", "check", st)
    assert "Do it first" in text and "#2" in text and "summary=" in text


def test_a_long_decision_is_typed_as_a_pointer(cfg, jobs, capsys):
    reported(cfg, actions=[{"label": "Write", "kind": "do", "instruction": "x" * 1500}])
    d = cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=lambda *a: None)["decision"]
    text = cron.decision_message("hi", d)
    assert len(text) < cron.TYPED_MAX + 200 and "agent-tower cron decision hi 1" in text
    assert "x" * 1500 in cron.decision_message("hi", d, full=True)


def test_a_removed_job_archives_its_decisions(cfg, jobs):
    reported(cfg)
    cron.choose(cfg.home, "hi", "", "later", now=1200.0, spawn=lambda *a: None)
    cron.remove_job("hi", jobs, home=cfg.home)
    [archived] = [json.loads(line) for line in (cfg.home / cron.REMOVED_FILE).read_text().splitlines()]
    assert archived["decisions"][0]["label"] == "Not now"


def test_tidy_keeps_a_tab_whose_actions_wait(cfg, jobs):
    reported(cfg)
    st = cron.read_state(cfg.home)["hi"]
    assert len(cron.open_choices(st, now=1200.0, offered=1100.0)) == 4
    assert not cron.open_choices(st, now=1200.0, offered=999.0)   # another run's report


# ---- push ----------------------------------------------------------------------------------------------------------

def test_push_shows_the_top_actions_and_a_tap_chooses(cfg, jobs, conn):
    key, auth, sub = browser()
    push.subscribe(conn, sub, label="phone")
    reported(cfg, actions=None, focusons=CRISTINA)
    svc = Service()
    out = push.cron_push(conn, cfg.home, "hi", 1100.0, post=svc)
    assert out["ok"]
    msg = json.loads(decrypt(svc.calls[0][1], key, auth))
    assert msg["title"] == "◷ hi" and msg["cron"] == "hi" and msg["url"] == "/#cron=hi"
    assert msg["body"] == "Cristina: offers 900"   # one focuson opened: its what
    # primary first; the link needs a page, so it is left to the card
    assert [a["title"] for a in msg["actions"]] == ["Decline all", "Reply yes to Cristina"]
    assert [a["action"] for a in msg["actions"]] == ["cron:0", "cron:1"]
    calls, spawn = spawned()
    tap = push.press(conn, msg["id"], "cron:0", now=1200.0, spawn=spawn, home=cfg.home)
    assert tap["ok"] and calls == [("deliver", "hi", "1")]
    d = cron.find_decision(cfg.home, "hi", 1)
    assert d["by"] == "push" and d["action"] == "a4" and d["focuson"] == "cristina"
    assert not push.press(conn, msg["id"], "cron:1", now=1201.0, spawn=spawn, home=cfg.home)["ok"]


def test_a_stale_push_button_sends_the_user_to_the_card(cfg, jobs, conn):
    push.subscribe(conn, browser()[2], label="phone")
    reported(cfg, actions=None, focusons=CRISTINA)
    svc = Service()
    push.cron_push(conn, cfg.home, "hi", 1100.0, post=svc)
    push_id = conn.execute("SELECT MAX(id) FROM push_log").fetchone()[0]
    cron.record_run(cfg.home, "hi", 2000.0, session="s2", result="started")
    tap = push.press(conn, push_id, "cron:0", now=2100.0, spawn=lambda *a: None, home=cfg.home)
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
    assert set(acts(cfg).values()) == {"open"}   # the actions still wait
    assert cron.choose(cfg.home, "hi", "", "a1", now=1300.0, spawn=spawn)["ok"]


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
    assert cron.choose(cfg.home, "hi", "", "later", now=1150.0, spawn=lambda *a: None)["ok"]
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
    assert "chose 'Not now' (drop)" in prompt                                     # earlier decisions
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

def test_types_survive_the_file_and_an_edit_from_the_form(cfg, jobs, tmp_path):
    typed_job(tmp_path, free_actions=True)
    assert "actions = [{ type = \"draft\"" in cron.jobs_path().read_text()
    out = cron.save_job({"old_name": "hi", "name": "hi", "when": "0 9 * * *", "prompt": "p", "mode": "open",
                         "folder": str(tmp_path)})
    assert out["ok"] and out["job"]["action_types"][0]["type"] == "draft" and out["job"]["free_actions"] is True
    assert cron.report(cfg.home, "hi", "ok", "x", actions=[{"label": "Own idea", "kind": "do", "instruction": "x"}])["ok"]


def test_any_action_may_link_to_where_its_subject_lives(cfg, jobs):
    reported(cfg, actions=[{"label": "Reply", "kind": "do", "instruction": "x", "url": "https://slack.com/t",
                            "source": "thread"}])
    assert job_actions(cfg)[0]["url"] == "https://slack.com/t"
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
    reported(cfg, actions=DRAFTED)
    own = job_actions(cfg)
    assert own[0]["draft"] == "yep - on it\nwill send numbers by tomorrow"
    assert "draft" not in own[1]   # only a do action has one
    long = [{**DRAFTED[0], "draft": "x" * (cron.DRAFT_MAX + 50)}]
    reported(cfg, actions=long, at=1200.0)
    assert len(job_actions(cfg, 1300.0)[0]["draft"]) == cron.DRAFT_MAX


def test_staging_an_edited_draft_keeps_both_texts_and_the_typed_line_points_to_it(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=spawn, draft="yep - on it\nfriday latest")
    d = out["decision"]
    assert out["ok"] and d["draft"] == "yep - on it\nfriday latest" and d["drafted"].endswith("by tomorrow")
    typed = cron.decision_message("hi", d)
    assert "\n" not in typed and "agent-tower cron decision hi 1" in typed and "approved" in typed
    full = cron.decision_message("hi", d, full=True)
    assert full.endswith("The text to stage:\nyep - on it\nfriday latest") and "word for word" in full
    same = cron.choose(cfg.home, "hi", "", "a2", now=1201.0, spawn=spawn)["decision"]
    assert "draft" not in same
    assert "stage exactly this text" in cron.decisions_text(cron.read_state(cfg.home)["hi"])


def test_unedited_draft_is_staged_as_written(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    d = cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=spawned()[1])["decision"]
    assert d["draft"].endswith("by tomorrow") and "drafted" not in d


def test_a_nudge_asks_for_a_new_draft_and_redraft_replaces_it(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    calls, spawn = spawned()
    out = cron.nudge(cfg.home, "hi", "", "a1", "shorter", now=1200.0, spawn=spawn)
    d = out["decision"]
    assert out["ok"] and d["kind"] == cron.NUDGE and d["text"] == "shorter, fewer words" and calls == [("deliver", "hi", "1")]
    typed = cron.decision_message("hi", d)
    assert typed.startswith("[redraft #1 · hi]") and 'action="redraft"' in typed
    assert "Stage and send nothing" in typed
    assert cron.decision_message("hi", d, full=True).endswith("The current draft:\n" + DRAFTED[0]["draft"])
    assert set(acts(cfg).values()) == {"open"}   # a nudge chooses nothing
    bad = cron.set_drafts(cfg.home, "hi", [{"item": "", "id": "a2", "draft": "x"}], now=1300.0)
    assert not bad["ok"] and "/a1" in bad["error"]
    out = cron.set_drafts(cfg.home, "hi", json.dumps([{"item": "", "id": "a1", "draft": "on it - friday"}]), now=1300.0)
    assert out["ok"] and out["redrafted"] == ["/a1"]
    a = job_actions(cfg, 1300.0)[0]
    assert a["draft"] == "on it - friday" and a["drafts"] == [DRAFTED[0]["draft"]]
    # without the item: the one open action with a draft that has this id
    assert cron.set_drafts(cfg.home, "hi", [{"id": "a1", "draft": "on it"}], now=1350.0)["ok"]
    assert job_actions(cfg, 1350.0)[0]["drafts"][-1] == "on it - friday"
    nudged = cron.find_decision(cfg.home, "hi", 1)
    assert nudged["status"] == "done" and nudged["result"]["message"] == "rewritten"
    # staging now stages the new text
    staged = cron.choose(cfg.home, "hi", "", "a1", now=1400.0, spawn=spawn)["decision"]
    assert staged["draft"] == "on it"


def test_a_nudge_on_a_chosen_or_draftless_action_is_refused(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    calls, spawn = spawned()
    assert not cron.nudge(cfg.home, "hi", "", "a2", "shorter", spawn=spawn)["ok"]
    assert not cron.nudge(cfg.home, "hi", "", "a1", "  ", spawn=spawn)["ok"]
    cron.choose(cfg.home, "hi", "", "a1", now=1200.0, spawn=spawn)
    out = cron.nudge(cfg.home, "hi", "", "a1", "shorter", spawn=spawn)
    assert not out["ok"] and "chosen" in out["text"]


def test_a_fresh_run_is_told_about_a_pending_nudge(cfg, jobs):
    reported(cfg, actions=DRAFTED)
    cron.nudge(cfg.home, "hi", "", "a1", "say no", now=1200.0, spawn=spawned()[1])
    text = cron.decisions_text(cron.read_state(cfg.home)["hi"])
    assert "asked to rewrite the draft" in text and "say no" in text and "stage nothing" in text


DIGEST = "4 threads wait on you\nWaiting on you:\n- NEW Roneet: stack your PR on his\n- Jason: the cube as marts\nComing up:\n- Pashka: next week"


def test_waiting_items_come_from_the_waiting_group_only(cfg, jobs):
    items = cron.waiting_items({"text": DIGEST})
    assert [(i["key"], i["new"]) for i in items] == [("roneet", True), ("jason", False)]
    assert items[0]["text"] == "Roneet: stack your PR on his"


def test_waiting_on_your_reply_is_a_waiting_group_too(cfg, jobs):
    items = cron.waiting_items({"text": "head\nWaiting on your reply:\n- Jason: cube\nDraft staged, not sent:\n- Roneet: PR"})
    assert [i["key"] for i in items] == ["jason"]


def raised(cfg, fs, at, status="ok", **kw):
    out = cron.report(cfg.home, "hi", status, "x", now=at, focusons=fs, **kw)
    assert out["ok"], out
    return out


def view(cfg, now):
    return {f["id"]: f for f in focusons(cfg, now)}


def F(fid, what, actions=(), **kw):
    return {"id": fid, "what": what, "actions": [dict(a) for a in actions], **kw}


JASON, RONEET = F("jason", "Jason: the cube as marts"), F("roneet", "Roneet: stack your PR on his")


# ---- an old-style report (digest + loose actions) ----------------------------------------------------------------

def test_an_old_digest_raises_only_its_waiting_rows(cfg, jobs):
    assert cron.report(cfg.home, "hi", "ok", "x", now=1000.0, digest=DIGEST)["ok"]
    rows = view(cfg, 1100.0)
    assert set(rows) == {"roneet", "jason"} and all(f["state"] == "open" and f["new"] for f in rows.values())
    assert rows["roneet"]["what"] == "Roneet: stack your PR on his"   # information (Pashka) is not a focuson
    assert cron.listing(cfg.home, FakeTmux(), now=1100.0)["waiting"] == 2


def test_actions_go_on_the_waiting_rows_they_answer(cfg, jobs):
    actions = [{"label": "Plan the stack (Roneet)", "kind": "do", "instruction": "x"},
               {"label": "Draft a reply", "kind": "do", "instruction": "y", "for": "Jason"},
               {"label": "Not now", "kind": "dismiss"}]
    reported(cfg, actions=actions, digest=DIGEST)
    rows = {f["id"]: [a["id"] for a in f["actions"]] for f in focusons(cfg, 1300.0)}
    assert rows == {"roneet": ["a1"], "jason": ["a2"]}
    assert [a["label"] for a in job_actions(cfg, 1300.0)] == ["Not now"]   # names no one: the patrol's own
    assert "for" not in view(cfg, 1300.0)["jason"]["actions"][0]


def test_an_action_on_a_row_of_any_group_raises_it(cfg, jobs):
    reported(cfg, actions=[{"label": "Investigate", "kind": "do", "instruction": "look", "for": "parity"},
                           {"label": "Dashboard", "kind": "link", "url": "https://example.com/d"}],
             digest="Fine, parity open\nToday:\n- drift 1.4%: fine\n- NEW parity: 3 rows\nWatch:\n- Mon sample")
    item = cron.listing(cfg.home, FakeTmux(), now=1200.0)["jobs"][0]
    assert [(f["id"], [a["id"] for a in f["actions"]]) for f in item["focusons"]] == [("parity", ["a1"])]
    assert [a["label"] for a in item["job_actions"]] == ["Dashboard"] and item["waiting"] == 1
    cron.choose(cfg.home, "hi", "parity", "a1", now=1300.0, spawn=spawned()[1])
    after = cron.listing(cfg.home, FakeTmux(), now=1400.0)["jobs"][0]
    assert after["waiting"] == 0 and after["focusons"][0]["state"] == "working"


# ---- merge: the Tower owns a focuson's state --------------------------------------------------------------------

DO = {"id": "a1", "label": "Draft a reply", "kind": "do", "instruction": "x", "type": "draft"}


def test_a_new_focuson_opens_and_an_open_one_takes_the_new_words_but_keeps_its_mute():
    first = cron.merge_focusons([], [F("jason", "Jason: cube", [DO])], 100.0)
    f = first[0]
    assert f["state"] == "open" and f["raised_at"] == 100.0 and f["actions"][0]["offered"] == 100.0
    f["mute"] = {"until": 9999.0, "text": "Jason: cube", "at": 150.0}
    again = cron.merge_focusons(first, [F("jason", "Jason: cube, and dbt?", [DO], why="he asked twice")], 200.0)[0]
    assert again["state"] == "open" and again["raised_at"] == 100.0 and again["at"] == 200.0
    assert again["what"] == "Jason: cube, and dbt?" and again["why"] == "he asked twice"
    assert again["mute"]["until"] == 9999.0 and again["actions"][0]["offered"] == 200.0


def test_a_working_focuson_stays_working_raised_or_left_out():
    fs = cron.merge_focusons([], [F("jason", "Jason: cube", [DO])], 100.0)
    fs[0]["state"] = "working"
    assert cron.merge_focusons(fs, [F("jason", "Jason: other words")], 200.0)[0]["state"] == "working"
    left = cron.merge_focusons(fs, [], 300.0)[0]
    assert left["state"] == "working" and left["what"] == "Jason: cube"


def test_a_done_focuson_stays_done_until_raised_with_another_what():
    fs = cron.merge_focusons([], [F("jason", "Jason: cube", [DO])], 100.0)
    fs[0].update(state="done", done_at=150.0, result={"status": "ok", "summary": "staged"})
    same = cron.merge_focusons(fs, [F("jason", "Jason: cube", [DO])], 200.0)[0]
    assert same["state"] == "done" and same["result"]["summary"] == "staged"
    assert cron.merge_focusons(fs, [], 200.0)[0]["state"] == "done"   # left out: stays done
    changed = cron.merge_focusons(fs, [F("jason", "Jason: and the PR?", [DO])], 300.0)[0]
    assert changed["state"] == "open" and changed["raised_at"] == 300.0 and "result" not in changed


def test_a_dropped_focuson_stays_closed_while_the_same_and_reopens_when_it_changes():
    fs = cron.merge_focusons([], [F("oleksii", "Oleksii: ping")], 100.0)
    fs[0].update(state="closed", closed_by="user", closed_at=150.0)
    same = cron.merge_focusons(fs, [F("oleksii", "Oleksii: ping")], 200.0)[0]
    assert same["state"] == "closed" and same["closed_at"] == 150.0
    changed = cron.merge_focusons(fs, [F("oleksii", "Oleksii: pinged again")], 300.0)[0]
    assert changed["state"] == "open" and "closed_by" not in changed


def test_one_left_out_closes_and_raised_again_opens_and_closed_ones_are_forgotten_in_time():
    fs = cron.merge_focusons([], [F("a", "A"), F("b", "B")], 100.0)
    later = cron.merge_focusons(fs, [F("b", "B")], 200.0)
    a = next(f for f in later if f["id"] == "a")
    assert a["state"] == "closed" and a["closed_by"] == "run" and a["closed_at"] == 200.0
    back = next(f for f in cron.merge_focusons(later, [F("a", "A"), F("b", "B")], 300.0) if f["id"] == "a")
    assert back["state"] == "open" and back["raised_at"] == 300.0   # closed by the run, not the user: opens
    gone = cron.merge_focusons(later, [F("b", "B")], 200.0 + cron.GONE_KEPT_S + 1)
    assert [f["id"] for f in gone] == ["b"]
    dropped = [{**later[0], "closed_by": "user"}, later[1]]   # a long-forgotten drop opens again when raised
    assert cron.merge_focusons(dropped, [F("a", "A")], 200.0 + cron.GONE_KEPT_S + 1)[0]["state"] == "open"


def test_focuson_state_shows_muted_and_past_the_deadline_closed():
    f = {"id": "x", "what": "X", "state": "open"}
    assert cron.focuson_state(f, 100.0) == "open"
    assert cron.focuson_state({**f, "mute": {"until": 200.0, "at": 50.0}}, 100.0) == "muted"
    assert cron.focuson_state({**f, "mute": {"until": 200.0, "at": 50.0}}, 300.0) == "open"
    assert cron.focuson_state({**f, "mute": {"until": None, "text": "X"}}, 9e9) == "muted"   # until it changes
    assert cron.focuson_state({**f, "mute": {"until": None, "text": "old"}}, 1.0) == "open"
    assert cron.focuson_state({**f, "by": 150.0}, 100.0) == "open"
    assert cron.focuson_state({**f, "by": 150.0}, 200.0) == "closed"
    assert cron.focuson_state({**f, "state": "working", "by": 150.0}, 200.0) == "working"


def test_a_report_takes_a_deadline_and_refuses_bad_focusons(cfg, jobs):
    raised(cfg, [F("jason", "Jason: cube", by="2030-01-01T10:00:00")], 1000.0)
    f = cron.read_state(cfg.home)["hi"]["focusons"][0]
    assert f["by"] == datetime(2030, 1, 1, 10).timestamp()
    for bad, why in (([{"why": "x"}], "needs what"), ([F("a", "A"), F("a", "B")], "unique"),
                     ([F("a", "A", by="soon")], "by must be"), ([F("a", "A", url="ftp://x")], "url"),
                     ([F(str(n), str(n)) for n in range(cron.FOCUSONS_MAX + 1)], "at most"), ("nope", "list")):
        out = cron.report(cfg.home, "hi", "ok", "x", now=1100.0, focusons=bad)
        assert not out["ok"] and why in out["error"] and "nothing was stored" in out["error"], (bad, out)


# ---- choosing on a focuson ---------------------------------------------------------------------------------------

LINK = {"label": "Open the thread", "kind": "link", "url": "https://slack.com/t"}
DROP = {"label": "Drop", "kind": "drop"}


def test_a_do_makes_it_working_a_drop_closes_it_and_a_link_changes_nothing(cfg, jobs):
    raised(cfg, [F("jason", "Jason: cube", [ACTIONS[0], LINK, DROP]), F("oleksii", "Oleksii: ping", [LINK, DROP])],
           1000.0)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", "oleksii", "a1", now=1100.0, spawn=spawn)   # the link
    assert out["ok"] and out["text"] == "Opened." and not calls
    assert view(cfg, 1100.0)["oleksii"]["state"] == "open" and acts(cfg, "oleksii")["a1"] == "open"
    out = cron.choose(cfg.home, "hi", "oleksii", "a2", now=1200.0, spawn=spawn)   # the drop
    assert out["ok"] and out["text"] == "Dropped." and out["decision"]["kind"] == "drop" and not calls
    assert out["decision"]["focuson"] == "oleksii" and out["decision"]["what"] == "Oleksii: ping"
    o = cron.read_state(cfg.home)["hi"]["focusons"][1]
    assert o["state"] == "closed" and o["closed_by"] == "user" and o["closed_at"] == 1200.0
    assert view(cfg, 1200.0)["oleksii"]["state"] == "closed" and not view(cfg, 1200.0)["oleksii"]["shown"]
    out = cron.choose(cfg.home, "hi", "jason", "a1", now=1300.0, spawn=spawn)     # the do
    assert out["ok"] and calls == [("deliver", "hi", "3")]
    assert view(cfg, 1300.0)["jason"]["state"] == "working" and view(cfg, 1300.0)["jason"]["shown"]
    assert acts(cfg, "jason") == {"a1": "chosen", "a2": "open", "a3": "open"}
    assert cron.listing(cfg.home, FakeTmux(), now=1300.0)["waiting"] == 0
    assert not cron.choose(cfg.home, "hi", "nobody", "a1", now=1300.0, spawn=spawn)["ok"]


def test_every_open_focuson_can_be_marked_done_by_the_user_whatever_its_actions(cfg, jobs):
    raised(cfg, [F("alessio", "Alessio: send the staged draft", [LINK])], 1000.0)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", "alessio", cron.RESOLVE, now=1100.0, spawn=spawn)
    assert out["ok"] and out["text"] == "Marked done." and not calls
    v = view(cfg, 1100.0)["alessio"]
    assert v["state"] == "done" and v["shown"] and v["result"]["summary"] == "You marked it done"
    assert cron.listing(cfg.home, FakeTmux(), now=1100.0)["waiting"] == 0
    assert not cron.choose(cfg.home, "hi", "alessio", cron.RESOLVE, now=1200.0, spawn=spawn)["ok"]   # once
    assert "marked it done" in cron.decisions_text(cron.read_state(cfg.home)["hi"])
    raised(cfg, [F("alessio", "Alessio: send the staged draft", [LINK])], 2000.0)   # the same: stays done
    assert view(cfg, 2000.0)["alessio"]["state"] == "done"
    raised(cfg, [F("alessio", "Alessio: replied, asks again", [LINK])], 3000.0)     # something new: open again
    assert view(cfg, 3000.0)["alessio"]["state"] == "open"


def test_work_on_it_opens_a_session_takes_it_off_the_board_and_its_report_makes_it_done(cfg, jobs, monkeypatch):
    raised(cfg, [F("jason", "Jason: cube metrics as marts?", [ACTIONS[0]])], 1000.0)
    calls, spawn = spawned()
    out = cron.choose(cfg.home, "hi", "jason", cron.SESSION, now=1100.0, spawn=spawn)
    assert out["ok"] and calls == [("worksession", "hi", "1")]
    v = view(cfg, 1100.0)["jason"]
    assert v["state"] == "working" and v["working_by"] == "session"
    assert cron.listing(cfg.home, FakeTmux(), now=1100.0)["waiting"] == 0   # off the board
    assert not cron.choose(cfg.home, "hi", "jason", cron.SESSION, now=1150.0, spawn=spawn)["ok"]   # once
    tmux = FakeTmux()
    monkeypatch.setattr(cron, "current_session", lambda tmux: "main")
    typed = []
    def fake(*args):
        if args[0] == "new-window":
            assert "-d" not in args and "◷ Jason" in args
            return "@9\t%9"
        typed.append(args)
        return ""
    assert cron.open_work_session(cfg.home, "hi", 1, fake) == "sent"
    d = cron.find_decision(cfg.home, "hi", 1)
    assert d["status"] == "sent" and d["pane"] == "%9" and d["window"] == "@9" and d["session"]
    assert ("set-option", "-w", "-t", "@9", "@cron_by_hand", "1") in typed
    command = next(a[-1] for a in typed if a[0] == "send-keys" and a[-1] != "Enter")
    assert command.startswith(f"claude --session-id {d['session']}")
    brief = cron.work_brief("hi", cron.read_state(cfg.home)["hi"], view(cfg, 1100.0)["jason"], 1)
    assert "Jason: cube metrics as marts?" in brief and "decision=1" in brief and "Slack only as drafts" in brief
    assert cron.open_work_session(cfg.home, "hi", 1, fake) == "gone"   # once
    # a patrol run's report is not the session's evidence
    cron.report(cfg.home, "hi", "ok", "nothing new", now=1200.0, summary="s")
    assert view(cfg, 1200.0)["jason"]["state"] == "working"
    assert "took it on in a session" in cron.decisions_text(cron.read_state(cfg.home)["hi"])
    assert "it is not carried out yet" not in cron.decisions_text(cron.read_state(cfg.home)["hi"])   # not the run's to do
    cron.report(cfg.home, "hi", "ok", "Replied to Jason in his thread", now=1300.0, url="https://x/p1", decision=1,
                summary="Said yes to marts; waiting on him for the access.")
    j = view(cfg, 1300.0)["jason"]
    assert j["state"] == "done" and j["result"]["summary"] == "Replied to Jason in his thread"
    assert j["result"]["handover"] == "Said yes to marts; waiting on him for the access."
    st = cron.read_state(cfg.home)["hi"]
    assert st["report"]["message"] == "nothing new" and st["report"]["summary"] == "s"   # the patrol's stay
    text = cron.decisions_text(st)
    assert "Replied to Jason in his thread <https://x/p1>" in text and "its handover: Said yes to marts" in text


def test_a_work_session_closed_without_a_report_puts_its_focuson_back_on_the_board(cfg, jobs):
    raised(cfg, [F("jason", "Jason: cube metrics as marts?", [ACTIONS[0]])], 1000.0)
    cron.choose(cfg.home, "hi", "jason", cron.SESSION, now=1100.0, spawn=lambda *a: None)
    cron._set_decision(cfg.home, "hi", 1, status="sent", pane="%9", window="@9", session="s-1")
    tmux = FakeTmux()
    tmux.panes["%9"] = ("claude", IDLE)
    assert cron.tidy_work_sessions(cfg.home, tmux) == []   # still open
    del tmux.panes["%9"]
    assert cron.tidy_work_sessions(cfg.home, tmux) == ["hi#1"]
    j = view(cfg, 1200.0)["jason"]
    assert j["state"] == "open" and j["note"] == "worked on in a session, not finished" and j["worked_in"] == "s-1"
    assert cron.listing(cfg.home, FakeTmux(), now=1200.0)["waiting"] == 1
    assert cron.tidy_work_sessions(cfg.home, tmux) == []   # once


def test_a_kind_dismiss_is_read_as_drop(cfg, jobs):
    raised(cfg, [F("oleksii", "Oleksii: ping", [{"label": "Not now", "kind": "dismiss"}])], 1000.0)
    assert view(cfg, 1100.0)["oleksii"]["actions"][0]["kind"] == "drop"
    assert cron.choose(cfg.home, "hi", "oleksii", "a1", now=1100.0, spawn=spawned()[1])["text"] == "Dropped."


def test_the_patrols_own_actions_are_kept_apart_and_chosen_with_no_focuson(cfg, jobs):
    raised(cfg, [JASON], 1000.0, actions=[{"label": "Dashboard", "kind": "link", "url": "https://example.com/d"},
                                          {"label": "Rerun the check", "kind": "do", "instruction": "rerun"}])
    assert [a["label"] for a in job_actions(cfg)] == ["Dashboard", "Rerun the check"]
    assert all(f["id"] != cron.JOB_ITEM for f in focusons(cfg))
    out = cron.choose(cfg.home, "hi", "", "a2", now=1100.0, spawn=spawned()[1])
    assert out["ok"] and out["decision"]["focuson"] == cron.JOB_ITEM and "what" not in out["decision"]
    assert view(cfg, 1100.0)["jason"]["state"] == "open"   # no focuson moved
    raised(cfg, [JASON], 1200.0)   # the next report with focusons and no own actions: they are gone
    assert job_actions(cfg, 1300.0) == []


# ---- evidence: what a do action did comes back on its focuson -----------------------------------------------------

def test_the_evidence_of_a_choice_makes_its_focuson_done(cfg, jobs):
    draft = {"label": "Draft a reply", "kind": "do", "instruction": "Stage a draft", "yields": "draft"}
    reported(cfg, actions=None, focusons=[F("jason", "Jason: cube", [draft]), F("alessio", "Alessio: numbers", [draft])])
    out = cron.choose(cfg.home, "hi", "jason", "a1", now=1200.0, spawn=lambda *a: None)
    assert out["decision"]["yields"] == "draft"
    message = cron.decision_message("hi", out["decision"])
    assert "It yields a draft: your evidence must link to it" in message and "preview=" in message
    cron.choose(cfg.home, "hi", "alessio", "a1", now=1201.0, spawn=lambda *a: None)
    assert not cron.report(cfg.home, "hi", "ok", "x", now=1250.0, url="javascript:alert(1)")["ok"]
    cron.report(cfg.home, "hi", "ok", "Jason draft staged", now=1300.0, url="https://slack.com/archives/C1/p1",
                preview="yep - on it")
    first, second = cron.read_state(cfg.home)["hi"]["decisions"]
    evidence = {"status": "ok", "summary": "Jason draft staged", "at": 1300.0, "link": "https://slack.com/archives/C1/p1",
                "preview": "yep - on it", "session": SID}
    assert first["status"] == "done" and first["result"] == evidence
    assert "result" not in second   # the oldest running choice gets the report; the next report is the second's
    rows = view(cfg, 1400.0)
    assert rows["jason"]["state"] == "done" and rows["jason"]["result"] == evidence and rows["jason"]["shown"]
    assert rows["alessio"]["state"] == "working"
    assert not view(cfg, 1300.0 + cron.DONE_SHOWN_S + 1)["jason"]["shown"]   # done folds after a while
    cron.report(cfg.home, "hi", "ok", "Alessio draft staged", now=1400.0)
    a = view(cfg, 1500.0)["alessio"]
    assert a["state"] == "done" and a["result"]["summary"] == "Alessio draft staged" and "link" not in a["result"]
    assert a["result"]["session"] == SID   # no link: the session that did it is the fallback
    headline = cron.read_state(cfg.home)["hi"]["report"]
    assert headline["message"] != "Alessio draft staged"   # evidence alone leaves the patrol's headline as it was


def test_a_failed_choice_opens_its_focuson_again_with_the_error(cfg, jobs):
    reported(cfg, actions=None, focusons=[F("jason", "Jason: cube", [ACTIONS[0]])])
    cron.choose(cfg.home, "hi", "jason", "a1", now=1200.0, spawn=lambda *a: None)
    cron.report(cfg.home, "hi", "fail", "Slack refused the draft", now=1300.0)
    f = view(cfg, 1400.0)["jason"]
    assert f["state"] == "open" and f["error"] == "Slack refused the draft" and f["actions"][0]["state"] == "open"
    assert cron.listing(cfg.home, FakeTmux(), now=1400.0)["waiting"] == 1
    cron.choose(cfg.home, "hi", "jason", "a1", now=1500.0, spawn=lambda *a: None)   # try again
    assert "error" not in cron.read_state(cfg.home)["hi"]["focusons"][0]


# ---- notify: when a patrol pushes ---------------------------------------------------------------------------------

@pytest.mark.parametrize("notify, pushes", [
    ("new", [True, False, True]), ("alerts", [False, False, True]), ("never", [False, False, False])])
def test_notify_says_when_a_report_pushes(cfg, jobs, tmp_path, notify, pushes):
    assert cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path), notify=notify)["ok"]
    got = [raised(cfg, [JASON], 1000.0)["push"],                                  # a focuson opens
           raised(cfg, [JASON], 1100.0)["push"],                                  # the same again: nothing new
           raised(cfg, [JASON], 1200.0, status="warn")["push"]]                   # an alert
    assert got == pushes


def test_the_mcp_tool_pushes_only_when_the_report_says_so(cfg, jobs, monkeypatch):
    from agent_tower import mcp_server
    monkeypatch.setattr(mcp_server, "cfg", cfg)
    pushed = []
    monkeypatch.setattr(mcp_server.push, "spawn", lambda *args: pushed.append(args))
    out = mcp_server.cron_jobs(None, action="report", name="hi", status="ok", message="m", focusons=[JASON])
    assert out["ok"] and len(pushed) == 1
    mcp_server.cron_jobs(None, action="report", name="hi", status="ok", message="m", focusons=[JASON])
    assert len(pushed) == 1


# ---- mutes ---------------------------------------------------------------------------------------------------------

def test_a_muted_focuson_hides_for_its_time_and_leaves_the_count(cfg, jobs):
    raised(cfg, [JASON, RONEET], 1000.0)
    assert cron.mute(cfg.home, "hi", "jason", minutes=60, now=1000.0)["ok"]
    rows = view(cfg, 1001.0)
    assert rows["jason"]["state"] == "muted" and rows["jason"]["muted"]["until"] == 1000.0 + 3600
    assert rows["jason"]["shown"] and cron.listing(cfg.home, FakeTmux(), now=1001.0)["waiting"] == 1
    raised(cfg, [JASON, RONEET], 1500.0)   # raised again: the mute holds
    assert view(cfg, 1501.0)["jason"]["state"] == "muted"
    assert cron.listing(cfg.home, FakeTmux(), now=1000.0 + 3601)["waiting"] == 2   # time is up
    assert not cron.mute(cfg.home, "hi", "nobody", minutes=60)["ok"]
    assert not cron.mute(cfg.home, "hi", "jason", minutes=7)["ok"]


def test_until_it_changes_holds_while_the_what_stays(cfg, jobs):
    raised(cfg, [JASON], 1000.0)
    assert cron.mute(cfg.home, "hi", "jason", change=True, now=1000.0)["ok"]
    raised(cfg, [JASON], 1500.0)
    assert view(cfg, 99999.0)["jason"]["muted"]["until"] is None
    raised(cfg, [F("jason", "Jason: gave you dbt access")], 2000.0)
    assert view(cfg, 2001.0)["jason"]["state"] == "open" and view(cfg, 2001.0)["jason"]["muted"] is None
    assert cron.mute(cfg.home, "hi", "jason", minutes=10, now=2001.0)["ok"]
    assert cron.mute(cfg.home, "hi", "jason", minutes=0, now=2002.0)["ok"]   # unmute
    assert "mute" not in cron.read_state(cfg.home)["hi"]["focusons"][0]


# ---- config: notify, [job.focusons], action types ----------------------------------------------------------------

def test_notify_and_the_focusons_table_are_checked_and_kept(cfg, jobs, tmp_path):
    conf = {"noun": "thread", "id": "its permalink", "raise": "someone waits on a reply", "skip": "FYIs"}
    out = cron.add_job("hi", "0 8 * * *", "p", folder=str(tmp_path), notify="alerts", focusons=conf)
    assert out["ok"], out
    j = cron.load_jobs()[0][0]
    assert j.notify == "alerts" and dict(j.focusons) == conf
    how = cron.report_how("hi")
    assert "each focuson is about one: thread" in how and "never raise one for: FYIs" in how
    kept = cron.save_job({"old_name": "hi", "name": "hi", "when": "0 9 * * *", "prompt": "p", "mode": "open",
                          "folder": str(tmp_path)})
    assert kept["ok"] and kept["job"]["notify"] == "alerts" and kept["job"]["focusons"]["noun"] == "thread"
    assert not cron.add_job("hi", "0 8 * * *", "p", folder=str(tmp_path), notify="loud")["ok"]
    assert not cron.add_job("hi", "0 8 * * *", "p", folder=str(tmp_path), focusons={"noun": ["x"]})["ok"]


@pytest.mark.parametrize("bad, why", [
    ({"scope": "everything"}, "scope must be"), ({"url": "ftp://x"}, "url must be"), ({"draft": "yes"}, "draft must be"),
    ({"kind": "launch"}, "kind must be"), ({"when": 3}, "when must be text")])
def test_bad_action_types_are_refused(bad, why):
    types, err = cron.validate_action_types([{"type": "t", "label": "T", **bad}])
    assert not types and why in err


def test_action_types_take_scope_url_draft_when_and_the_old_names():
    types, err = cron.validate_action_types([
        {"type": "dash", "label": "Dashboard", "kind": "link", "scope": "job", "url": "https://example.com/d"},
        {"type": "draft", "label": "Draft a reply", "draft": True, "hint": "someone waits on a reply", "source": "x"},
        {"type": "drop", "label": "Drop", "kind": "dismiss", "scope": "focuson"}])
    assert err is None
    assert types == [{"type": "dash", "label": "Dashboard", "kind": "link", "scope": "job", "url": "https://example.com/d"},
                     {"type": "draft", "label": "Draft a reply", "kind": "do", "when": "someone waits on a reply",
                      "draft": True},
                     {"type": "drop", "label": "Drop", "kind": "drop"}]


TYPES = [{"type": "draft", "label": "Draft a reply", "kind": "do", "yields": "draft", "draft": True,
          "instruction": "Stage a Slack DRAFT only, never send."},
         {"type": "drop", "label": "Drop", "kind": "dismiss"},
         {"type": "dash", "label": "Dashboard", "kind": "link", "scope": "job", "url": "https://example.com/d"}]


def typed_job(tmp_path, **kw):
    out = cron.add_job("hi", "0 8 * * *", "say hi and stop", folder=str(tmp_path), actions=TYPES, **kw)
    assert out["ok"], out


def test_a_patrols_action_types_fill_in_its_runs_actions(cfg, jobs, tmp_path):
    typed_job(tmp_path)
    job = cron.load_jobs()[0][0]
    assert [t["type"] for t in job.actions] == ["draft", "drop", "dash"] and job.free_actions is False
    reported(cfg, actions=[{"type": "dash"}], focusons=[{"id": "jason", "what": "Jason: the cube", "actions": [
        {"type": "draft", "instruction": "Thread C1/1.2; gist: yes", "url": "https://slack.com/archives/C1/p12",
         "draft": "yep"}, {"type": "drop"}]}])
    a, b = view(cfg, 1200.0)["jason"]["actions"]
    assert a["label"] == "Draft a reply" and a["kind"] == "do" and a["yields"] == "draft" and a["draft"] == "yep"
    assert a["instruction"] == "Stage a Slack DRAFT only, never send. Thread C1/1.2; gist: yes"
    assert a["url"] == "https://slack.com/archives/C1/p12" and b["kind"] == "drop"
    assert job_actions(cfg)[0]["url"] == "https://example.com/d"   # the type's fixed page
    bad = cron.report(cfg.home, "hi", "ok", "x", actions=[{"type": "send", "instruction": "x"}])
    assert not bad["ok"] and "draft, drop" in bad["error"]
    bad = cron.report(cfg.home, "hi", "ok", "x", focusons=[{"what": "T", "actions": [{"type": "send"}]}])
    assert not bad["ok"] and "focuson 1 (T)" in bad["error"] and "draft, drop" in bad["error"]
    free = cron.report(cfg.home, "hi", "ok", "x", actions=[{"label": "Own idea", "kind": "do", "instruction": "x"}])
    assert not free["ok"] and "pass type=" in free["error"]
    how = cron.report_how("hi")
    assert "Its action types" in how and "Offer no other actions" in how and "pass draft=" in how
    assert 'dash: "Dashboard" (link, once for the patrol)' in how


# ---- state from before focusons -----------------------------------------------------------------------------------

def test_an_old_report_and_digest_become_focusons_once(cfg, jobs):
    rep = {"status": "warn", "message": "m", "at": 500.0,
           "actions": [{"id": "a1", "label": "Draft a reply", "kind": "do", "instruction": "x", "for": "Jason",
                        "state": "chosen"},
                       {"id": "a2", "label": "Plan (Roneet)", "kind": "do", "instruction": "y", "state": "chosen"},
                       {"id": "a3", "label": "Dashboard", "kind": "link", "url": "https://x.y", "state": "open"}]}
    decisions = [{"n": 1, "label": "Plan (Roneet)", "kind": "do", "item": "roneet", "at": 510.0, "status": "done",
                  "result": {"status": "ok", "message": "planned", "at": 520.0, "url": "https://x.y/pr"}}]
    cron.update_state(cfg.home, "hi", report=rep, digest={"text": DIGEST, "at": 500.0}, decisions=decisions)
    st = cron.read_state(cfg.home)["hi"]
    fs = {f["id"]: f for f in st["focusons"]}
    assert set(fs) == {"roneet", "jason"}                                    # Pashka was information
    assert fs["jason"]["state"] == "working" and fs["jason"]["actions"][0]["offered"] == 500.0
    assert fs["roneet"]["state"] == "done" and fs["roneet"]["result"] == {
        "status": "ok", "summary": "planned", "at": 520.0, "link": "https://x.y/pr"}
    assert [a["label"] for a in st["job_actions"]] == ["Dashboard"] and st["focusons_at"] == 500.0
    assert st["report"]["headline"] == "4 threads wait on you"
    cron.update_state(cfg.home, "hi", note="x")   # written back once; read again it is the same
    assert cron.read_state(cfg.home)["hi"]["focusons"] == st["focusons"]


def test_the_short_lived_items_become_focusons(cfg, jobs):
    items = [{"id": "", "title": "", "actions": [{"id": "a1", "label": "Dashboard", "kind": "link", "url": "https://d"}]},
             {"id": "jason", "title": "Jason: cube", "detail": "dbt?", "state": "waiting", "at": 400.0, "actions": []},
             {"id": "drift", "title": "drift fine", "state": "info", "actions": []},
             {"id": "oleksii", "title": "Oleksii: ping", "closed": {"by": "user", "at": 450.0},
              "actions": [{"id": "a1", "label": "Drop", "kind": "dismiss", "state": "chosen"}]},
             {"id": "old", "title": "Old", "state": "waiting", "gone_at": 300.0, "actions": []}]
    cron.update_state(cfg.home, "hi", items=items, items_at=400.0)
    st = cron.read_state(cfg.home)["hi"]
    fs = {f["id"]: f for f in st["focusons"]}
    assert set(fs) == {"jason", "oleksii"} and "items" not in st and "items_at" not in st
    assert fs["jason"]["state"] == "open" and fs["jason"]["why"] == "dbt?"
    assert fs["oleksii"]["state"] == "closed" and fs["oleksii"]["closed_by"] == "user"
    assert fs["oleksii"]["actions"][0]["kind"] == "drop"
    assert [a["label"] for a in st["job_actions"]] == ["Dashboard"]


def _work_session_ready(cfg, monkeypatch):
    raised(cfg, [F("jason", "Jason: cube metrics as marts?", [ACTIONS[0]])], 1000.0)
    calls, spawn = spawned()
    assert cron.choose(cfg.home, "hi", "jason", cron.SESSION, now=1100.0, spawn=spawn)["ok"]
    monkeypatch.setattr(cron, "current_session", lambda tmux: "main")


def _fake_tmux(typed, session=None):
    def fake(*args):
        if args[0] == "new-window":
            return "@9\t%9"
        if args[0] == "show-options":
            return session or ""
        typed.append(args)
        return ""
    return fake


def test_work_on_it_of_an_opencode_patrol_opens_opencode_on_its_web_page_and_learns_its_session(
        cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi and stop", folder=str(tmp_path), agent="opencode", model="sonnet")
    _work_session_ready(cfg, monkeypatch)
    typed = []
    assert cron.open_work_session(cfg.home, "hi", 1, _fake_tmux(typed, "ses_0123456789abcdefABCDEF")) == "sent"
    command = next(a[-1] for a in typed if a[0] == "send-keys" and a[-1] != "Enter")
    assert command.startswith("AGENT_TOWER_OPENCODE_VIEW=web AGENT_TOWER_TITLE='◷ Jason' agent-tower opencode"
                              " -m claude-agent/sonnet --prompt \"$(cat ")
    assert "claude --session-id" not in command
    d = cron.find_decision(cfg.home, "hi", 1)
    assert d["status"] == "sent" and d["pane"] == "%9" and d["session"] == "ses_0123456789abcdefABCDEF"


def test_work_on_it_of_an_opencode_patrol_without_a_session_yet_still_opens(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi and stop", folder=str(tmp_path), agent="opencode")
    _work_session_ready(cfg, monkeypatch)
    assert cron.open_work_session(cfg.home, "hi", 1, _fake_tmux([]), wait=0) == "sent"
    d = cron.find_decision(cfg.home, "hi", 1)
    assert d["status"] == "sent" and not d.get("session")


def test_work_on_it_of_a_patrol_gone_from_jobs_toml_takes_the_towers_default(cfg, jobs, monkeypatch):
    _work_session_ready(cfg, monkeypatch)
    jobs.write_text("")
    monkeypatch.setenv("AGENT_TOWER_DEFAULT_AGENT", "opencode")
    monkeypatch.setattr("agent_tower.opencode2.binary", lambda: "/bin/true")
    typed = []
    assert cron.open_work_session(cfg.home, "hi", 1, _fake_tmux(typed), wait=0) == "sent"
    command = next(a[-1] for a in typed if a[0] == "send-keys" and a[-1] != "Enter")
    assert command.startswith("AGENT_TOWER_OPENCODE_VIEW=web AGENT_TOWER_TITLE=")


def test_tidy_looks_past_the_chat_bots_mark_on_a_follow_up(conn):
    from conftest import hook

    from agent_tower import store
    j, _ = cron.validate({"name": "hi", "when": "0 8 * * *", "prompt": "p", "created_by": "Claude"}, 1)
    for prompt, taken in ((cron.marked(j, cron.followup_hint("hi", {})), False), ("the user typed", True)):
        store.ingest_hook(conn, hook("UserPromptSubmit", "s9", prompt=prompt))
        assert cron_tidy.taken_over(conn, "s9") is taken
