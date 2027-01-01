"""Closing the tabs of finished cron runs (cron_tidy.py)."""
import subprocess

import pytest

from agent_tower import cron, cron_tidy, store

T0 = 1_800_000_000.0
PROMPT = cron.with_report_hint("hourly", "look for work")
IDLE = "some output\n\x1b[0m❯ \x1b[2mTry something\x1b[0m\n"


class Tmux:
    def __init__(self):
        self.panes, self.killed = {}, []

    def add(self, pane, name="⏰ hourly", panes=1, viewers=0, needs_you="", screen=IDLE, by_hand="", session="",
            command="claude", activity=T0):
        self.panes[pane] = [f"@{pane[1:]}\t{panes}\t{viewers}\t{pane}\t{needs_you}\t{by_hand}\t{session}\t"
                            f"{command}\t{int(activity)}\t{name}", screen, command]

    def __call__(self, *args):
        if args[0] == "list-panes":
            return "".join(row + "\n" for row, *_ in self.panes.values()) * 2   # two sessions of one group
        pane = args[args.index("-t") + 1]
        if pane not in self.panes:
            raise subprocess.CalledProcessError(1, "tmux")
        if args[0] == "capture-pane":
            return self.panes[pane][1]
        if args[0] == "kill-pane":
            self.killed.append(pane)
            del self.panes[pane]
            return ""
        if "#{pane_tty}" in args:
            return ""
        return f"{pane}\t{self.panes[pane][2]}\n"


@pytest.fixture
def tmux():
    return Tmux()


def hook(conn, sid, pane, event, ts, **fields):
    store.ingest_hook(conn, {"session_id": sid, "hook_event_name": event, "cwd": "/w", **fields},
                      {"pid": 1, "tmux_pane": pane}, ts)


def run(cfg, conn, tmux, n, at=T0, report="ok", says="No new mails.", mode=None, **tab):
    """A finished run: started at `at`, done a minute later. `mode`: the job's mode as the run recorded it."""
    sid, pane = f"sid-{n}", f"%{n}"
    cron.record_run(cfg.home, "hourly", at, session=sid, result="started", **({"mode": mode} if mode else {}))
    hook(conn, sid, pane, "SessionStart", at, source="startup")
    hook(conn, sid, pane, "UserPromptSubmit", at + 1, prompt=PROMPT)
    if report:
        cron.record_run(cfg.home, "hourly", at, report={"status": report, "message": "", "at": at + 50})
    hook(conn, sid, pane, "Stop", at + 60, last_assistant_message=says)
    tmux.add(pane, **tab)
    return sid, pane


def tidy(cfg, tmux, now, in_pane=lambda *a: True):
    cron_tidy.tidy(cfg.home, cfg.db, tmux, now, in_pane)
    return tmux.killed


def test_a_clean_run_closes_ten_minutes_after_it_finished(cfg, conn, tmux):
    run(cfg, conn, tmux, 1)
    assert tidy(cfg, tmux, T0 + 60 + 599) == []
    assert tidy(cfg, tmux, T0 + 60 + 600) == ["%1"]
    assert "hourly  closed its tab @1: reported ok" in (cfg.home / cron.LOG_FILE).read_text()


def test_a_fresh_session_run_closes_once_it_reported_ok(cfg, conn, tmux):
    run(cfg, conn, tmux, 1, mode="open")
    assert tidy(cfg, tmux, T0 + 61) == ["%1"]
    assert "hourly  closed its tab @1: reported ok" in (cfg.home / cron.LOG_FILE).read_text()


def test_a_tab_you_reopened_from_tower_control_is_never_closed(cfg, conn, tmux):
    run(cfg, conn, tmux, 1, mode="open")
    tmux.panes["%1"][0] = tmux.panes["%1"][0].replace("\t\t\tclaude\t", "\t1\t\tclaude\t")   # @cron_by_hand
    assert tidy(cfg, tmux, T0 + 61) == [] and tidy(cfg, tmux, T0 + 2 * 86400) == []


def test_a_run_without_a_recorded_mode_takes_the_jobs_mode(cfg, conn, tmux):
    cron.add_job("hourly", "0 * * * *", "look for work", mode="open", folder=str(cfg.home))
    run(cfg, conn, tmux, 1)
    assert tidy(cfg, tmux, T0 + 61) == ["%1"]


def test_a_resume_job_still_waits_ten_minutes(cfg, conn, tmux):
    run(cfg, conn, tmux, 1, mode="resume")
    assert tidy(cfg, tmux, T0 + 61) == []
    assert tidy(cfg, tmux, T0 + 60 + 600) == ["%1"]


@pytest.mark.parametrize("kw", [{"report": "warn"}, {"report": "fail"}, {"report": None},
                                {"says": "Found it.\n\nShould I deploy it?"}])
def test_a_fresh_session_run_that_is_not_ok_keeps_its_tab(cfg, conn, tmux, kw):
    run(cfg, conn, tmux, 1, mode="open", **kw)
    assert tidy(cfg, tmux, T0 + 3600) == []


@pytest.mark.parametrize("tab", [{"viewers": 1}, {"needs_you": "paste the code"}, {"screen": "❯ half a sentence\n"}])
def test_a_fresh_session_run_that_needs_input_keeps_its_tab(cfg, conn, tmux, tab):
    run(cfg, conn, tmux, 1, mode="open", **tab)
    assert tidy(cfg, tmux, T0 + 3600) == []


def test_a_run_pushed_out_of_the_kept_runs_is_still_found(cfg, conn, tmux):
    run(cfg, conn, tmux, 1, mode="open")
    for n in range(2, cron.RUNS_KEPT + 1):
        cron.record_run(cfg.home, "hourly", T0 + n, session=f"other-{n}", result="started", mode="open")
    assert tidy(cfg, tmux, T0 + 61) == ["%1"]


def test_the_tab_of_a_removed_jobs_run_closes_too(cfg, conn, tmux):
    run(cfg, conn, tmux, 1, mode="open")
    cron.drop_history(cfg.home, "hourly")
    assert tidy(cfg, tmux, T0 + 61) == ["%1"]


@pytest.mark.parametrize("kw", [{"report": "warn"}, {"report": "fail"}, {"report": None},
                                {"says": "Found it.\n\nShould I deploy it?"}, {"says": "Should I " + "x" * 300 + "?"}])
def test_other_runs_wait_until_they_were_looked_at_or_a_day(cfg, conn, tmux, kw):
    sid, _ = run(cfg, conn, tmux, 1, **kw)
    assert tidy(cfg, tmux, T0 + 23 * 3600) == []
    conn.execute("UPDATE notifications SET read_at=? WHERE session_key=?", (T0 + 23 * 3600, sid))
    conn.commit()
    assert tidy(cfg, tmux, T0 + 23 * 3600 + 3599) == []
    assert tidy(cfg, tmux, T0 + 24 * 3600) == ["%1"]


def test_an_unread_run_closes_after_a_day(cfg, conn, tmux):
    run(cfg, conn, tmux, 1, report="warn")
    assert tidy(cfg, tmux, T0 + 60 + 24 * 3600) == ["%1"]


def test_at_most_three_open_runs_per_job_the_newest(cfg, conn, tmux):
    for n in range(1, 6):
        run(cfg, conn, tmux, n, at=T0 + n * 3600, report="warn")
    assert sorted(tidy(cfg, tmux, T0 + 6 * 3600)) == ["%1", "%2"]


@pytest.mark.parametrize("tab", [{"viewers": 1}, {"panes": 2}, {"needs_you": "paste the code"},
                                 {"name": "my own tab"}, {"screen": "❯ half a sentence\n"},
                                 {"screen": "· Thinking… (esc to interrupt)\n❯ \n"}])
def test_tabs_that_are_never_closed(cfg, conn, tmux, tab):
    run(cfg, conn, tmux, 1, **tab)
    assert tidy(cfg, tmux, T0 + 9 * 86400) == []


def test_a_tab_the_user_typed_into_stays_until_the_next_run_in_it(cfg, conn, tmux):
    sid, pane = run(cfg, conn, tmux, 1)
    hook(conn, sid, pane, "UserPromptSubmit", T0 + 100, prompt="why didn't you start?")
    hook(conn, sid, pane, "Stop", T0 + 120, last_assistant_message="Because.")
    assert tidy(cfg, tmux, T0 + 9 * 86400) == []
    run(cfg, conn, tmux, 1, at=T0 + 10 * 86400)   # a resume job types its prompt into the same session
    assert tidy(cfg, tmux, T0 + 10 * 86400 + 660) == ["%1"]


def test_a_wake_up_is_not_the_user(cfg, conn, tmux):
    sid, pane = run(cfg, conn, tmux, 1)
    hook(conn, sid, pane, "UserPromptSubmit", T0 + 100, prompt="<task-notification>done</task-notification>")
    hook(conn, sid, pane, "Stop", T0 + 120, last_assistant_message="All updated.")
    assert tidy(cfg, tmux, T0 + 120 + 600) == ["%1"]


def test_open_prompts_background_work_and_waiting_for_keep_the_tab(cfg, conn, tmux):
    a, b, c = (run(cfg, conn, tmux, n)[0] for n in (1, 2, 3))
    hook(conn, a, "%1", "PermissionRequest", T0 + 100, tool_name="Bash", tool_input={"command": "x"})
    conn.execute("UPDATE agents SET background='[{}]' WHERE key=?", (b,))
    conn.execute("UPDATE agents SET waiting_for='User: A or B' WHERE key=?", (c,))
    conn.commit()
    assert tidy(cfg, tmux, T0 + 9 * 86400) == []


def test_a_run_cut_off_by_a_restart_closes_after_a_day(cfg, conn, tmux):
    run(cfg, conn, tmux, 1)
    hook(conn, "sid-1", "%1", "UserPromptSubmit", T0 + 3600, prompt=PROMPT)
    cron.record_run(cfg.home, "hourly", T0 + 3600, session="sid-1", result="typed")
    hook(conn, "sid-1", "%1", "SessionStart", T0 + 3700, source="resume")
    assert tidy(cfg, tmux, T0 + 3700 + 3600) == []
    assert tidy(cfg, tmux, T0 + 3700 + 86400) == ["%1"]


def test_a_pane_id_reused_after_a_restart_is_left_alone(cfg, conn, tmux):
    run(cfg, conn, tmux, 1)
    assert tidy(cfg, tmux, T0 + 9 * 86400, in_pane=lambda *a: False) == []


def test_the_scheduler_tidies_and_survives_a_failure(cfg, conn, tmux, monkeypatch):
    calls = []

    def boom(*args):
        calls.append(args)
        raise OSError("no tmux")
    monkeypatch.setattr(cron_tidy, "tidy", boom)
    scheduler = cron.Scheduler(cron.Runner(cfg.home, cfg.db, tmux, background=False))
    scheduler.tick(T0)
    scheduler.tick(T0 + 15)   # same minute
    scheduler.tick(T0 + 60)
    assert len(calls) == 2


def test_an_opencode_run_whose_record_lost_its_pane_closes_by_the_session_its_pane_shows(cfg, conn, tmux):
    # A patrol tab from a spare, or one whose record ended when OpenCode's server unloaded the plugin: no pane on record
    sid, pane = run(cfg, conn, tmux, 1, mode="open")
    store.ingest_hook(conn, {"session_id": sid, "hook_event_name": "SessionEnd", "cwd": "/w", "reason": "exit"},
                      {"pid": 1, "tmux_pane": pane, "opencode": True}, T0 + 70)
    assert conn.execute("SELECT tmux_pane FROM agents WHERE key=?", (sid,)).fetchone()[0] is None
    assert tidy(cfg, tmux, T0 + 80, in_pane=lambda *a: False) == []          # nothing ties the record to the pane
    tmux.add(pane, session=sid)                                               # the pane's @opencode_session
    assert tidy(cfg, tmux, T0 + 80, in_pane=lambda *a: False) == ["%1"]


def test_a_pane_showing_a_working_opencode_session_stays(cfg, conn, tmux):
    sid, pane = run(cfg, conn, tmux, 1, mode="open")
    conn.execute("UPDATE agents SET tmux_pane=NULL, status='working' WHERE key=?", (sid,))
    conn.commit()
    tmux.add(pane, session=sid)
    assert tidy(cfg, tmux, T0 + 80) == []


def test_an_opencode_run_closes_by_the_session_its_pane_shows_though_its_process_is_not_the_panes(cfg, conn, tmux):
    # OpenCode's server runs under agent-tower under the `opencode` client: in_pane stops at the client
    sid, pane = run(cfg, conn, tmux, 1, mode="open")
    tmux.add(pane, session=sid)
    assert tidy(cfg, tmux, T0 + 80, in_pane=lambda *a: False) == ["%1"]


def test_a_pane_showing_another_session_is_not_closed_by_it(cfg, conn, tmux):
    sid, pane = run(cfg, conn, tmux, 1, mode="open")
    tmux.add(pane, session="ses_somebodyelse123")
    assert tidy(cfg, tmux, T0 + 80, in_pane=lambda *a: False) == []


def test_a_cron_tab_whose_agent_never_started_closes_once_quiet(cfg, conn, tmux):
    # "Too many OpenCode tabs are open": the run's tab is back at its shell, no agent, no record
    tmux.add("%7", name="◷ hourly", command="bash", activity=T0)
    assert tidy(cfg, tmux, T0 + cron_tidy.DEAD_S - 5) == []        # may still be starting
    assert tidy(cfg, tmux, T0 + cron_tidy.DEAD_S) == ["%7"]
    assert "no agent runs in it" in (cfg.home / "cron.log").read_text()


@pytest.mark.parametrize("tab", [{"by_hand": "1"}, {"viewers": 1}, {"panes": 2}, {"name": "my shell"},
                                 {"command": "claude"}])
def test_shell_tabs_that_are_left_alone(cfg, conn, tmux, tab):
    tmux.add("%7", **{"name": "◷ hourly", "command": "bash", "activity": T0, **tab})
    assert tidy(cfg, tmux, T0 + 86400) == []
