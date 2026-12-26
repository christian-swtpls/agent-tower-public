"""Patrols with agent = "opencode": each run an OpenCode 2 tab (`agent-tower opencode`), idle from the Tower's record."""
import sqlite3

import pytest

from agent_tower import cron
from test_cron import FakeTmux, job

SES = "ses_d54152fc6ffe8fcJ0Uz76L686M"


class OcTmux(FakeTmux):
    """FakeTmux that also answers the pane option the Tower's plugin sets (@opencode_session)."""

    def __init__(self):
        super().__init__()
        self.options = {}

    def __call__(self, *args):
        if args[0] == "show-options":
            return self.options.get((args[args.index("-t") + 1], args[-1]), "")
        return super().__call__(*args)


def agents_db(path, **row):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS agents (session_id, status, observed_wait, waiting_for, background,"
                     " last_activity_at, tmux_pane, kind, parent_key, ended_at, key)")
        conn.execute("DELETE FROM agents")
        if row:
            conn.execute("INSERT INTO agents VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (row.get("session_id", SES), row.get("status", "working"), row.get("observed_wait"), None, 0,
                          1.0, row.get("pane", "%91"), "session", None, row.get("ended_at"), row.get("session_id", SES)))


def test_agent_is_validated_kept_and_described(tmp_path):
    path = tmp_path / "jobs.toml"
    assert cron.add_job("oc", "0 8 * * *", "look", folder="~/work", model="sonnet", agent="opencode", path=path)["ok"]
    assert cron.add_job("cc", "0 9 * * *", "look", path=path)["ok"]
    assert 'agent = "opencode"' in path.read_text() and path.read_text().count("agent =") == 1   # claude: the default
    oc, cc = cron.load_jobs(path)[0]
    assert (oc.agent, cc.agent) == ("opencode", "claude")
    assert cron.describe(oc)["agent"] == "opencode"
    bad = cron.add_job("x", "0 8 * * *", "look", agent="gemini", path=path)
    assert not bad["ok"] and "agent must be claude or opencode" in bad["error"]
    # resume takes the id of the agent's own kind
    assert cron.add_job("r", "0 8 * * *", "look", session=SES, agent="opencode", path=path)["ok"]
    assert not cron.add_job("r2", "0 8 * * *", "look", session=SES, agent="claude", path=path)["ok"]
    # without an agent the session's id says whose it is
    assert cron.add_job("r3", "0 8 * * *", "look", session=SES, path=path)["ok"]
    assert {j.name: j.agent for j in cron.load_jobs(path)[0]}["r3"] == "opencode"


def test_an_edit_from_the_form_keeps_the_agent(tmp_path):
    path = tmp_path / "jobs.toml"
    cron.add_job("oc", "0 8 * * *", "look", agent="opencode", path=path)
    assert cron.save_job({"name": "oc", "old_name": "oc", "when": "0 9 * * *", "prompt": "look again",
                          "mode": "open"}, path=path)["ok"]   # the form sends no agent
    [oc] = cron.load_jobs(path)[0]
    assert oc.agent == "opencode" and oc.when == "0 9 * * *"


def test_opencode_model_names():
    assert cron.opencode_model(None) == ""
    assert cron.opencode_model("sonnet") == " -m claude-agent/sonnet"
    assert cron.opencode_model("opencode/big-pickle") == " -m opencode/big-pickle"


def test_open_starts_opencode_and_learns_its_session(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("TMUX_PANE", raising=False)
    tmux = OcTmux()
    tmux.options[("%91", cron.OPENCODE_SESSION)] = SES
    runner = cron.Runner(cfg.home, cfg.db, tmux, background=False)
    what = runner.run(job(folder=str(tmp_path), agent="opencode", model="sonnet"), now=1000.0)
    assert what.startswith("started") and "OpenCode" in what
    [command] = tmux.typed()
    assert command.startswith("AGENT_TOWER_OPENCODE_VIEW=web AGENT_TOWER_TITLE='◷ hi' agent-tower opencode"
                              " -m claude-agent/sonnet --prompt \"$(cat ")
    prompt_file = command.split("cat ")[1].split(";")[0].strip("'")
    assert open(prompt_file).read() == cron.fresh_prompt("hi", "say hi and stop", {})
    st = cron.read_state(cfg.home)["hi"]
    assert st["pane"] == "%91" and st["grace"] == cron.OPENCODE_GRACE_S
    assert st["runs"][-1]["session"] == SES   # learnt from the tab: tidy, decisions and follow-ups find the run


def test_a_tab_that_never_reports_its_session_is_logged(cfg, tmp_path):
    runner = cron.Runner(cfg.home, cfg.db, OcTmux(), background=False)
    runner._learn_session(job(agent="opencode"), "%91", 1000.0, wait=0, poll=0)
    assert "reported no session" in (cfg.home / cron.LOG_FILE).read_text()
    assert "session" not in (cron.read_state(cfg.home).get("hi", {}).get("runs") or [{}])[-1]


@pytest.mark.parametrize("status, wait, busy", [
    ("working", None, "still working"),
    ("waiting", "permission: Bash", "waits for an answer"),
    ("idle", "user (turn finished)", None),
])
def test_an_opencode_run_counts_as_working_from_its_record(cfg, tmp_path, monkeypatch, status, wait, busy):
    agents_db(cfg.db, status=status, observed_wait=wait)
    monkeypatch.setattr(cron, "opencode_row", lambda pane, db_path=None, session=None, _r=cron.opencode_row: _r(pane, cfg.db, session))
    tmux = OcTmux()
    tmux.panes["%91"] = ("opencode", "")
    st = {"pane": "%91", "started": 1000.0, "grace": cron.OPENCODE_GRACE_S}
    assert cron.still_working(st, tmux, 1000.0 + 60) == "it just started"
    got = cron.still_working(st, tmux, 1000.0 + 600)
    assert (got is None) if busy is None else (busy in got)


def test_opencode_without_a_record_is_not_idle(cfg):
    tmux = OcTmux()
    tmux.panes["%91"] = ("opencode", "")
    agents_db(cfg.db)   # no row for the pane
    assert not cron.agent_idle("%91", tmux, cfg.db)


@pytest.mark.parametrize("status, ended, idle", [("working", None, False), ("idle", None, True), ("working", 5.0, True)])
def test_a_record_without_its_pane_is_found_by_the_panes_session(cfg, status, ended, idle):
    # a tab started from a spare: its plugin reported through a server started elsewhere, so the record has no pane
    tmux = OcTmux()
    tmux.panes["%91"] = ("opencode", "")
    agents_db(cfg.db, status=status, pane=None, ended_at=ended)
    assert not cron.agent_idle("%91", tmux, cfg.db)   # the pane shows no session yet
    tmux.options[("%91", cron.OPENCODE_SESSION)] = SES
    assert cron.agent_idle("%91", tmux, cfg.db) is idle   # a record that ended: no turn runs


def test_resume_with_the_tab_closed_opens_that_opencode_session(cfg, tmp_path, monkeypatch):
    tmux = OcTmux()
    monkeypatch.setattr(cron, "find_session", lambda db, sid: {"tmux_pane": "%7", "pid": 1, "ended_at": None,
                                                              "project_path": str(tmp_path)})
    monkeypatch.setattr(cron, "proc_alive", lambda pid: False)
    what = cron.Runner(cfg.home, cfg.db, tmux).run(job(session=SES, mode="resume", agent="opencode"), now=3000.0)
    assert what.startswith("resumed")
    assert tmux.typed()[0].startswith(f"AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode -s {SES} --prompt \"$(cat ")
    assert cron.read_state(cfg.home)["hi"]["grace"] == cron.OPENCODE_GRACE_S
