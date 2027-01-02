import os
from datetime import datetime

import pytest

from agent_tower import cron

SID = "e97b9fa8-df86-4180-9eb2-23706fd7528d"


# ------------------------------------------------------------------ parser ----

def test_fields_lists_ranges_steps_and_names():
    s = cron.parse("*/15 8-10,22 1,15 jan-mar,dec mon-fri")
    assert s.minutes == {0, 15, 30, 45}
    assert s.hours == {8, 9, 10, 22}
    assert s.doms == {1, 15}
    assert s.months == {1, 2, 3, 12}
    assert s.dows == {1, 2, 3, 4, 5}
    assert cron.parse("5/20 * * * *").minutes == {5, 25, 45}
    assert cron.parse("0 9-17/4 * * *").hours == {9, 13, 17}
    assert cron.parse("@daily").expr == "0 0 * * *"


def test_day_of_week_7_is_sunday():
    assert cron.parse("0 0 * * 7").dows == {0}
    assert cron.parse("0 0 * * 5-7").dows == {5, 6, 0}
    sunday = datetime(2026, 12, 13, 0, 0)   # a Sunday
    assert cron.parse("0 0 * * 7").matches(sunday) and cron.parse("0 0 * * 0").matches(sunday)
    assert not cron.parse("0 0 * * 1").matches(sunday)


@pytest.mark.parametrize("expr", ["", "* * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *",
                                  "* * * * 8", "5-1 * * * *", "*/0 * * * *", "a * * * *", ", * * * *"])
def test_bad_expressions_are_refused(expr):
    with pytest.raises(cron.CronError):
        cron.parse(expr)


def test_day_of_month_and_week_both_restricted_means_either():
    s = cron.parse("0 12 1 * mon")
    assert s.matches(datetime(2026, 12, 1, 12, 0))    # the 1st (a Tuesday)
    assert s.matches(datetime(2026, 12, 7, 12, 0))    # a Monday
    assert not s.matches(datetime(2026, 12, 8, 12, 0))
    # A stepped star still counts as unrestricted (as in Vixie cron): only Mondays on odd days.
    odd_mondays = cron.parse("0 12 */2 * mon")
    assert odd_mondays.matches(datetime(2026, 12, 7, 12, 0)) and not odd_mondays.matches(datetime(2026, 12, 14, 12))


def test_next_run_month_and_day_edges():
    nxt = cron.parse("0 8 * * 1-5").next_after
    assert nxt(datetime(2026, 12, 11, 8, 0, 30)) == datetime(2026, 12, 14, 8, 0)    # Friday 08:00 -> Monday
    assert nxt(datetime(2026, 12, 11, 7, 59, 59)) == datetime(2026, 12, 11, 8, 0)
    assert cron.parse("30 23 31 * *").next_after(datetime(2026, 11, 15)) == datetime(2026, 12, 31, 23, 30)
    assert cron.parse("0 0 1 1 *").next_after(datetime(2026, 12, 31, 23, 59)) == datetime(2027, 1, 1, 0, 0)
    assert cron.parse("0 0 29 2 *").next_after(datetime(2026, 3, 1)) == datetime(2028, 2, 29, 0, 0)
    assert cron.parse("0 0 30 2 *").next_after(datetime(2026, 3, 1)) is None
    assert cron.parse("*/5 * * * *").next_after(datetime(2026, 12, 13, 10, 58)) == datetime(2026, 12, 13, 11, 0)


@pytest.mark.parametrize("expr, gap", [
    ("* * 20 * *", 60), ("* * 1 1 *", 60), ("* * 29 2 *", 60), ("*/5 * * * *", 300), ("0 * * * *", 3600),
    ("0,59 0,23 * * *", 60),           # 23:59 then 00:00 the next day
    ("0,59 0,23 1 * *", 59 * 60),      # one day a month: no run across midnight
    ("0 8,20 * * 1-5", 12 * 3600), ("0 8 * * *", None), ("0 8 1 1 *", None), ("* * 30 2 *", None)])
def test_the_shortest_gap_ignores_how_far_off_the_day_is(expr, gap):
    assert cron.shortest_gap_s(expr, datetime(2027, 1, 2, 12, 0)) == gap


# ------------------------------------------------------------------ jobs.toml ----

def test_a_bad_entry_is_reported_and_the_others_still_load(tmp_path):
    path = tmp_path / "jobs.toml"
    path.write_text(f'''
[[job]]
name = "morning board"
when = "0 8 * * 1-5"
folder = "~/work"
prompt = "/board-upkeep audit"

[[job]]
name = "broken"
when = "0 25 * * *"
prompt = "x"

[[job]]
name = "errors"
when = "0 */4 * * *"
session = "{SID}"
prompt = "check"

[[job]]
name = "no session"
mode = "resume"
when = "@hourly"
prompt = "x"

[[job]]
name = "morning board"
when = "@daily"
prompt = "twice"
''')
    jobs, problems = cron.load_jobs(path)
    assert [(j.name, j.mode) for j in jobs] == [("morning board", "open"), ("errors", "resume")]
    assert len(problems) == 3
    assert "broken" in problems[0] and "hour" in problems[0]
    assert "session" in problems[1] and "twice" in problems[2] or "used twice" in problems[2]


def test_unreadable_toml_is_a_problem_not_a_crash(tmp_path):
    path = tmp_path / "jobs.toml"
    path.write_text("[[job]\nname=")
    jobs, problems = cron.load_jobs(path)
    assert jobs == [] and len(problems) == 1


def test_add_remove_pause_round_trip(tmp_path):
    path = tmp_path / "jobs.toml"
    assert cron.add_job("hi", "0 8 * * *", 'say "hi"\nand stop', folder="~/work", path=path)["ok"]
    assert cron.add_job("err", "0 */4 * * *", "look", session=SID, path=path)["job"]["mode"] == "resume"
    assert not cron.add_job("bad", "99 * * * *", "x", path=path)["ok"]
    assert cron.add_job("hi", "30 8 * * *", "replaced", path=path)["ok"]   # same name: replaced
    jobs, problems = cron.load_jobs(path)
    assert problems == [] and [(j.name, j.when, j.prompt) for j in jobs] == [
        ("hi", "30 8 * * *", "replaced"), ("err", "0 */4 * * *", "look")]   # replaced where it stood
    assert cron.pause_job("err", path=path)["ok"] and cron.load_jobs(path)[0][1].paused
    assert cron.pause_job("err", False, path=path)["ok"] and not cron.load_jobs(path)[0][0].paused
    assert cron.remove_job("hi", path=path)["ok"] and not cron.remove_job("hi", path=path)["ok"]
    assert [j.name for j in cron.load_jobs(path)[0]] == ["err"]


def test_quotes_and_newlines_survive_the_rewrite(tmp_path):
    path = tmp_path / "jobs.toml"
    prompt = 'say "hi" \\ then\nstop\ttab é'
    cron.add_job("q", "@daily", prompt, path=path)
    assert cron.load_jobs(path)[0][0].prompt == prompt


# ------------------------------------------------------------------ running ----

class FakeTmux:
    """Records calls; `panes` maps pane -> (command, screen)."""

    def __init__(self, session="main"):
        self.session, self.calls, self.panes = session, [], {}
        self.windows = ""   # list-windows answer: "#{window_id}\t#{@cron}\t#{window_name}" rows

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "new-window":
            n = len([c for c in self.calls if c[0] == "new-window"])
            pane = f"%9{n}"
            self.panes[pane] = ("bash", "$ ")
            return f"@9{n}\t{pane}\n"
        if args[0] == "display-message":
            target = args[args.index("-t") + 1] if "-t" in args else None
            fmt = args[-1]
            if fmt == "#{session_name}":
                return self.session + "\n"
            if target not in self.panes:
                raise cron.subprocess.CalledProcessError(1, "tmux")
            if fmt == "#{window_id}":
                return "@5\n"
            return f"{target}\t{self.panes[target][0]}\n"
        if args[0] == "capture-pane":
            return self.panes[args[args.index("-t") + 1]][1]
        if args[0] == "list-windows":
            return self.windows
        return ""

    def typed(self):
        return [c[-1] for c in self.calls if c[0] == "send-keys" and "-l" in c]


IDLE = "some output\n\x1b[0m❯ \x1b[2mTry something\x1b[0m\n"
BUSY = "· Thinking… (esc to interrupt)\n❯ \n"


def job(**kw):
    raw = {"name": "hi", "when": "0 8 * * *", "prompt": "say hi and stop", **kw}
    j, problem = cron.validate(raw, 1)
    assert problem is None
    return j


def test_open_starts_claude_in_a_new_background_tab(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("TMUX_PANE", raising=False)
    tmux = FakeTmux()
    runner = cron.Runner(cfg.home, cfg.db, tmux)
    what = runner.run(job(folder=str(tmp_path)), now=1000.0)
    assert what.startswith("started")
    new = next(c for c in tmux.calls if c[0] == "new-window")
    assert "-d" in new and new[new.index("-t") + 1] == "=_patrols:" and new[new.index("-c") + 1] == str(tmp_path)
    assert new[new.index("-n") + 1] == "◷ hi"
    [command] = tmux.typed()
    [run] = cron.read_state(cfg.home)["hi"]["runs"]
    assert run["at"] == 1000.0 and run["result"] == what
    assert command.startswith(f"claude --session-id {run['session']} -n '◷ hi' \"$(cat ") and "cron-prompts" in command
    prompt_file = command.split("cat ")[1].split(";")[0].strip("'")
    assert open(prompt_file).read() == cron.fresh_prompt("hi", "say hi and stop", {})
    st = cron.read_state(cfg.home)["hi"]
    assert st["pane"] == "%91" and st["last_run"] == 1000.0
    assert "started" in (cfg.home / cron.LOG_FILE).read_text()


def test_open_in_a_missing_folder_fails_without_a_tab(cfg, tmp_path):
    tmux = FakeTmux()
    what = cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path / "gone")))
    assert what.startswith("failed") and not [c for c in tmux.calls if c[0] == "new-window"]


def test_a_run_is_skipped_while_the_previous_one_works(cfg, tmp_path):
    tmux = FakeTmux()
    runner = cron.Runner(cfg.home, cfg.db, tmux)
    j = job(folder=str(tmp_path))
    runner.run(j, now=1000.0)
    tmux.panes["%91"] = ("claude", BUSY)
    assert runner.run(j, now=1000.0 + 3600).startswith("skipped")
    assert len([c for c in tmux.calls if c[0] == "new-window"]) == 1
    tmux.panes["%91"] = ("claude", IDLE)            # finished its turn: the next run goes ahead
    assert runner.run(j, now=1000.0 + 7200).startswith("started")
    del tmux.panes["%92"]                           # tab closed: done as well
    assert runner.run(j, now=1000.0 + 9000).startswith("started")
    log = (cfg.home / cron.LOG_FILE).read_text()
    assert log.count("skipped") == 1 and log.count("started") == 3
    assert cron.read_state(cfg.home)["hi"]["result"].startswith("started")


def test_a_tab_just_opened_counts_as_working(cfg, tmp_path):
    tmux = FakeTmux()
    runner = cron.Runner(cfg.home, cfg.db, tmux)
    runner.run(job(folder=str(tmp_path)), now=1000.0)
    tmux.panes["%91"] = ("claude", "starting…")
    assert runner.run(job(folder=str(tmp_path)), now=1030.0).startswith("skipped")


def record(monkeypatch, **row):
    monkeypatch.setattr(cron, "find_session", lambda db, sid: row or None)


def test_resume_types_into_the_open_tab_once_idle(cfg, monkeypatch):
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    record(monkeypatch, tmux_pane="%7", pid=os.getpid(), project_path="/x", ended_at=None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    delivered = []
    runner = cron.Runner(cfg.home, cfg.db, tmux, deliver=lambda pane, text: delivered.append((pane, text)) or True,
                         background=False)
    what = runner.run(job(session=SID, mode="resume", prompt="look\nagain"), now=2000.0)
    assert what.startswith("typed") and delivered[0][0] == "%7" and delivered[0][1].startswith("look again (Scheduled")
    assert "\n" not in delivered[0][1]
    assert not [c for c in tmux.calls if c[0] == "new-window"]
    assert cron.read_state(cfg.home)["hi"]["pending"] is False
    assert cron.read_state(cfg.home)["hi"]["runs"] == [{"at": 2000.0, "session": SID, "result": what, "mode": "resume"}]


def test_resume_waiting_for_idle_blocks_the_next_run(cfg, monkeypatch):
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", BUSY)
    record(monkeypatch, tmux_pane="%7", pid=1, project_path="/x", ended_at=None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    cron.update_state(cfg.home, "hi", pending=True, pending_pid=os.getpid(), pane="%7", last_run=1.0)
    runner = cron.Runner(cfg.home, cfg.db, tmux, deliver=lambda *a: pytest.fail("typed twice"), background=False)
    assert runner.run(job(session=SID, mode="resume"), now=5000.0).startswith("skipped")


def test_a_failed_resume_delivery_does_not_block_the_next_runs(cfg, tmp_path, monkeypatch):
    # The tab stayed busy (a half-typed prompt in its input box reads as busy forever): the delivery fails, and the
    # job must not count that tab as its running run, or every later run is skipped as "still working".
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", BUSY)
    record(monkeypatch, tmux_pane="%7", pid=os.getpid(), project_path="/x", ended_at=None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    runner = cron.Runner(cfg.home, cfg.db, tmux, deliver=lambda pane, text: False, background=False)
    assert runner.run(job(session=SID, mode="resume"), now=2000.0).startswith("failed")
    st = cron.read_state(cfg.home)["hi"]
    assert st["pane"] is None and st["pending"] is False
    assert cron.still_working(st, tmux, 9000.0) is None
    opened = cron.Runner(cfg.home, cfg.db, tmux, background=False).run(job(folder=str(tmp_path)), now=9000.0)
    assert not opened.startswith("skipped"), opened


def test_resume_with_the_tab_closed_opens_claude_resume_in_its_folder(cfg, tmp_path, monkeypatch):
    tmux = FakeTmux()
    record(monkeypatch, tmux_pane="%7", pid=123, project_path=str(tmp_path), ended_at=None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: False)   # the session's claude is gone
    what = cron.Runner(cfg.home, cfg.db, tmux).run(job(session=SID, mode="resume"), now=3000.0)
    assert what.startswith("resumed")
    new = next(c for c in tmux.calls if c[0] == "new-window")
    assert new[new.index("-c") + 1] == str(tmp_path)
    assert new[new.index("-n") + 1].startswith("◷ ")
    assert tmux.typed()[0].startswith(f"claude --resume {SID} \"$(cat ")


def ended_record(monkeypatch, tmp_path, **over):
    row = dict(session_id=SID, tmux_pane="%7", pid=4242, project_path=str(tmp_path), ended_at=1000.0, pid_owner=SID)
    row.update(over)
    record(monkeypatch, **row)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    monkeypatch.setattr(cron, "proc_started_at", lambda pid: 500.0)
    monkeypatch.setattr(cron, "pid_in_pane", lambda pid, pane, tmux: (pid, pane) == (4242, "%7"))


def run_resume(cfg, tmux):
    delivered = []
    runner = cron.Runner(cfg.home, cfg.db, tmux, deliver=lambda pane, text: delivered.append((pane, text)) or True,
                         background=False)
    return runner.run(job(session=SID, mode="resume"), now=2000.0), delivered


def test_resume_types_into_the_open_tab_after_a_spurious_session_end(cfg, tmp_path, monkeypatch):
    """SessionEnd (reason "other") arrives while the session keeps running: still its open tab, no second resume."""
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    ended_record(monkeypatch, tmp_path)
    what, delivered = run_resume(cfg, tmux)
    assert what.startswith("typed") and delivered
    assert not [c for c in tmux.calls if c[0] == "new-window"]


@pytest.mark.parametrize("over, why", [
    (dict(pid_owner="other-session"), "/clear or /resume moved the process to another session"),
    (dict(), "pid reused: the process started after the end"),
    (dict(pid=9999), "the pid does not run in that pane"),
])
def test_resume_of_an_ended_session_that_no_longer_runs_there_opens_a_new_tab(cfg, tmp_path, monkeypatch, over, why):
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    ended_record(monkeypatch, tmp_path, **over)
    if not over:
        monkeypatch.setattr(cron, "proc_started_at", lambda pid: 1500.0)
    what, delivered = run_resume(cfg, tmux)
    assert what.startswith("resumed"), why
    assert not delivered and [c for c in tmux.calls if c[0] == "new-window"]


def test_find_session_reports_who_holds_the_pid_now(tmp_path):
    """Session A ended, then session B started in the same claude process: A's record names B as the pid owner."""
    from agent_tower import db
    path = tmp_path / "t.db"
    conn = db.connect(path)
    cols = "key, session_id, kind, pid, tmux_pane, started_at, last_activity_at, last_hook_at, ended_at"
    conn.execute(f"INSERT INTO agents ({cols}) VALUES ('a', 'A', 'session', 77, '%7', 1, 10, 10, 11)")
    assert cron.find_session(path, "A")["pid_owner"] == "A"
    conn.execute(f"INSERT INTO agents ({cols}) VALUES ('b', 'B', 'session', 77, '%7', 12, 13, 13, NULL)")
    conn.close()
    a = cron.find_session(path, "A")
    assert (a["session_id"], a["pid_owner"], a["ended_at"]) == ("A", "B", 11)


def test_pid_in_pane_walks_up_to_the_pane_shell(monkeypatch):
    me, parent = os.getpid(), os.getppid()
    assert cron.pid_in_pane(me, "%7", lambda *a: f"{parent}\n")
    assert cron.pid_in_pane(me, "%7", lambda *a: f"{me}\n")
    assert not cron.pid_in_pane(parent, "%7", lambda *a: f"{me}\n")
    assert not cron.pid_in_pane(me, "%7", lambda *a: "")


def test_proc_started_at_is_in_the_past():
    import time
    started = cron.proc_started_at(os.getpid())
    assert started is not None and started <= time.time() + 1
    assert cron.proc_started_at(None) is None


def test_resume_of_an_unknown_session_fails(cfg, monkeypatch):
    record(monkeypatch)
    monkeypatch.setattr(cron, "transcript_cwd", lambda sid: None)
    tmux = FakeTmux()
    assert cron.Runner(cfg.home, cfg.db, tmux).run(job(session=SID, mode="resume")).startswith("failed")
    assert not [c for c in tmux.calls if c[0] == "new-window"]


# ------------------------------------------------------------------ scheduler ----

def ts(*args):
    return datetime(*args).timestamp()


def scheduler(cfg, tmp_path, ran):
    path = tmp_path / "jobs.toml"
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path), path=path)
    runner = cron.Runner(cfg.home, cfg.db, FakeTmux())
    runner.run = lambda j, now=None, why="scheduled": ran.append((j.name, now, why)) or "started"
    return cron.Scheduler(runner, path)


def test_scheduler_fires_once_in_its_minute_and_never_catches_up(cfg, tmp_path):
    ran = []
    s = scheduler(cfg, tmp_path, ran)
    assert s.tick(ts(2026, 12, 14, 7, 59, 50)) == []
    assert s.tick(ts(2026, 12, 14, 8, 0, 5)) == [("hi", "started")]
    assert s.tick(ts(2026, 12, 14, 8, 0, 20)) == []      # same minute
    # The tower was down from 07:00 to 09:00 the next day: 08:00 is not run late.
    assert s.tick(ts(2026, 12, 15, 9, 0, 5)) == []
    assert s.tick(ts(2026, 12, 16, 8, 0, 1)) == [("hi", "started")]
    assert len(ran) == 2


def test_a_restarted_scheduler_does_not_rerun_the_same_minute(cfg, tmp_path):
    ran = []
    scheduler(cfg, tmp_path, ran).tick(ts(2026, 12, 14, 8, 0, 5))
    scheduler(cfg, tmp_path, ran).tick(ts(2026, 12, 14, 8, 0, 40))
    assert len(ran) == 1


def test_paused_jobs_do_not_run_and_edits_are_picked_up(cfg, tmp_path):
    ran = []
    s = scheduler(cfg, tmp_path, ran)
    cron.pause_job("hi", path=tmp_path / "jobs.toml")
    os.utime(tmp_path / "jobs.toml", (1, 1))   # a different mtime even within the same second
    assert s.tick(ts(2026, 12, 14, 8, 0, 5)) == []


def test_run_now_is_queued_for_the_scheduler(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    ran = []
    s = scheduler(cfg, tmp_path, ran)
    assert cron.request_run(cfg.home, "hi", now=ts(2026, 12, 14, 10, 0))["warning"]   # no scheduler yet
    assert not cron.request_run(cfg.home, "nope")["ok"]
    s.tick(ts(2026, 12, 14, 10, 0, 7))
    assert ran == [("hi", ts(2026, 12, 14, 10, 0, 7), "by hand")]
    s.tick(ts(2026, 12, 14, 10, 0, 22))
    assert len(ran) == 1
    assert cron.scheduler_alive(cfg.home, ts(2026, 12, 14, 10, 0, 30))


def test_listing_and_summary(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    cron.add_job("later", "0 20 * * *", "x", folder=str(tmp_path))
    now = ts(2026, 12, 14, 12, 0)
    cron.update_state(cfg.home, "hi", last_run=now - 60, result="failed (scheduled): boom", pane="%1")
    out = cron.listing(cfg.home, FakeTmux(), now=now)
    assert [j["name"] for j in out["jobs"]] == ["hi", "later"] and out["failed"] == 1
    assert out["jobs"][0]["next_run"] == "2026-12-15T08:00" and out["jobs"][0]["window"] is None
    s = cron.summary(cfg.home, datetime.fromtimestamp(now))
    assert [name for _, name in s["upcoming"]] == ["later", "hi"] and len(s["failures"]) == 1


def test_home_pane_shows_scheduled_only_with_jobs(cfg, tmp_path, monkeypatch):
    from agent_tower import home
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    now = ts(2026, 12, 14, 12, 0)
    assert home.scheduled(cfg, now) == []
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    lines = home.scheduled(cfg, now)
    assert "SCHEDULED" in lines[0] and "hi" in lines[1] and "08:00" in lines[1]


# ------------------------------------------------------------------ Tower control ----

@pytest.mark.parametrize("expr,text", [("0 8 * * 1-5", "weekdays at 08:00"), ("*/15 * * * *", "every 15 min"),
                                       ("0 */4 * * *", "every 4 h at :00"), ("30 9 * * mon,wed", "Mon, Wed at 09:30"),
                                       ("0 8,18 * * *", "daily at 08:00, 18:00"), ("0 10 * * 6,7", "weekends at 10:00"),
                                       ("0 0 1 * *", "monthly on day 1 at 00:00"), ("5 * * * *", "hourly at :05"),
                                       ("0 0 1 1 *", "at 00:00, 1 Jan"),
                                       ("*/10 7-20 17-20 12 *", "every 10 min, 07–20 h, 17–20 Dec"),
                                       ("*/5 9-17 * * 1-5", "every 5 min, 09–17 h, Mon, Tue, Wed, Thu, Fri"),
                                       ("0 9 1,15 * *", "at 09:00, day 1, 15"), ("1-5 * * * *", "1-5 * * * *")])
def test_schedules_read_as_words(expr, text):
    assert cron.when_text(cron.parse(expr)) == text


def test_preview_shows_next_runs_or_the_problem():
    out = cron.preview("0 8 * * 1-5", now=datetime(2026, 12, 11, 9, 0))
    assert out == {"ok": True, "text": "weekdays at 08:00",
                   "next": ["2026-12-14T08:00", "2026-12-15T08:00", "2026-12-16T08:00"]}
    assert not cron.preview("0 25 * * *")["ok"]


def test_save_adds_edits_and_renames_without_clobbering(tmp_path):
    path = tmp_path / "jobs.toml"
    assert cron.save_job({"name": "a", "when": "@daily", "mode": "open", "folder": "~", "prompt": "x",
                          "session": "ignored for open"}, path)["ok"]
    assert cron.save_job({"name": "b", "when": "@daily", "prompt": "y"}, path)["ok"]
    assert not cron.save_job({"old_name": "a", "name": "b", "when": "@daily", "prompt": "x"}, path)["ok"]
    assert cron.save_job({"old_name": "a", "name": "a2", "when": "0 9 * * *", "prompt": "x2", "paused": True},
                         path)["ok"]
    jobs = {j.name: j for j in cron.load_jobs(path)[0]}
    assert set(jobs) == {"a2", "b"} and jobs["a2"].paused and jobs["a2"].when == "0 9 * * *"
    assert "session =" not in path.read_text()
    assert not cron.save_job({"name": "c", "when": "nope", "prompt": "x"}, path)["ok"]


def test_log_entries_newest_first(cfg):
    cron.write_log(cfg.home, "hi", "started (scheduled) in a new tab @1 %1", ts(2026, 12, 14, 8, 0))
    cron.write_log(cfg.home, "morning board", "skipped (scheduled): previous run still working", ts(2026, 12, 15, 8, 0))
    out = cron.log_entries(cfg.home)
    assert [(e["job"], e["kind"]) for e in out] == [("morning board", "skipped"), ("hi", "started")]
    assert out[1]["detail"] == "(scheduled) in a new tab @1 %1"


def test_bird_frames_for_the_browser(tmp_path):
    from agent_tower import bird
    drawn = bird.frames_json()                     # the sheets that ship in assets/
    assert drawn["drawn"] and drawn["dip"] and len(drawn["dip"][0]) == 16 and len(drawn["dip"][0][0]) == 20
    pixels = {p for frame in drawn["dip"] for row in frame for p in row}
    assert None in pixels and all(p is None or (p.startswith("#") and len(p) == 7) for p in pixels)
    fallback = bird.frames_json(tmp_path)          # no sheets: the rotated sprite over one dip
    assert not fallback["drawn"] and len(fallback["dip"]) == 12 and len(fallback["needs"]) == 2
    assert fallback["dip"][0] != fallback["dip"][6]


def test_the_scheduler_shows_as_running_before_the_first_job(cfg, tmp_path):
    # A session that adds the first job asks right away whether a scheduler runs: it must already say yes.
    s = cron.Scheduler(cron.Runner(cfg.home, cfg.db, FakeTmux()), tmp_path / "jobs.toml")
    s.tick(ts(2026, 12, 14, 8, 0, 5))
    assert cron.scheduler_alive(cfg.home, ts(2026, 12, 14, 8, 0, 20))


def test_an_every_minute_job_runs_every_minute_once_its_tab_is_idle(cfg, tmp_path):
    # The start-up grace is shorter than a minute: an idle tab from the last run never blocks the next one.
    tmux = FakeTmux()
    runner = cron.Runner(cfg.home, cfg.db, tmux)
    j = job(folder=str(tmp_path), when="* * * * *")
    runner.run(j, now=1000.0)
    tmux.panes["%91"] = ("claude", IDLE)
    assert runner.run(j, now=1060.0).startswith("started")


def test_a_typed_prompt_gets_a_short_grace_not_the_start_up_one(cfg, monkeypatch):
    # Found in the end-to-end check: a run typed into an idle tab blocked "Run now" for 90 s.
    tmux = FakeTmux()
    tmux.panes["%7"] = ("claude", IDLE)
    record(monkeypatch, tmux_pane="%7", pid=os.getpid(), project_path="/x", ended_at=None)
    monkeypatch.setattr(cron, "proc_alive", lambda pid: True)
    runner = cron.Runner(cfg.home, cfg.db, tmux, deliver=lambda pane, text: True, background=False)
    j = job(session=SID, mode="resume")
    assert runner.run(j, now=2000.0).startswith("typed")
    assert runner.run(j, now=2005.0).startswith("skipped")     # its screen may not show the turn yet
    assert runner.run(j, now=2015.0).startswith("typed")       # idle 15 s later: done, the next run goes ahead


def test_tab_name_puts_a_clock_in_front_of_the_job_name():
    assert cron.tab_name("willhaben-piano-inbox") == "◷ willhaben-piano-inbox"
    assert cron.tab_name("") == "◷ cron"


def test_tab_name_never_doubles_the_clock():
    assert cron.tab_name("◷ willhaben-piano-inbox") == "◷ willhaben-piano-inbox"
    assert cron.tab_name("⏰ willhaben-piano-inbox") == "◷ willhaben-piano-inbox"   # the older mark is replaced
    assert cron.tab_name("◷willhaben") == "◷ willhaben"
    assert cron.tab_name("⏰\ufe0f x") == "◷ x"


def test_a_long_tab_name_is_cut_to_48_characters_and_keeps_the_clock():
    name = cron.tab_name("x" * 60)
    assert len(name) == 48 and name.startswith("◷ ") and name.endswith("…")
    assert len(cron.tab_name("y" * 46)) == 48 and cron.tab_name("y" * 46) == "◷ " + "y" * 46


def test_a_run_opens_in_the_hidden_patrol_session_not_among_your_tabs(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("TMUX_PANE", raising=False)
    tmux = FakeTmux()
    tmux.windows = "@1\t\tTower\n@3\t\tmy tab\n"
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=1000.0)
    new = next(c for c in tmux.calls if c[0] == "new-window")
    assert "-d" in new and new[new.index("-t") + 1] == f"={cron.PATROL_SESSION}:" and "-a" not in new
    assert ("set-option", "-w", "-t", "@91", "@cron", "hi") in tmux.calls


def test_the_first_run_makes_the_hidden_patrol_session(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("TMUX_PANE", raising=False)
    class NoSession(FakeTmux):
        def __call__(self, *args):
            if args[0] == "has-session":
                self.calls.append(args)
                raise cron.subprocess.CalledProcessError(1, "tmux")
            if args[0] == "new-session":
                self.calls.append(args)
                self.panes["%80"] = ("bash", "$ ")
                return "@80\t%80\n"
            return super().__call__(*args)
    tmux = NoSession()
    what = cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=1000.0)
    assert what.startswith("started") and "@80 %80" in what
    new = next(c for c in tmux.calls if c[0] == "new-session")
    assert "-d" in new and new[new.index("-s") + 1] == cron.PATROL_SESSION and new[new.index("-n") + 1] == "◷ hi"
    assert not [c for c in tmux.calls if c[0] == "new-window"]


def test_peek_shows_the_open_tabs_screen(cfg, tmp_path, monkeypatch):
    path = tmp_path / "jobs.toml"
    cron.add_job("hi", "@daily", "say hi", folder=str(tmp_path), path=path)
    cron.update_state(cfg.home, "hi", pane="%5", last_run=1000.0)
    tmux = FakeTmux()
    tmux.panes["%5"] = ("claude", "line 1\nline 2\n\n")
    out = cron.peek(cfg.home, "hi", tmux, path=path)
    assert out["source"] == "screen" and out["text"] == "line 1\nline 2" and out["pane"] == "%5"
    capture = next(c for c in tmux.calls if c[0] == "capture-pane")
    assert "-e" not in capture and capture[capture.index("-S") + 1] == f"-{cron.PEEK_LINES}"


def test_peek_falls_back_to_the_transcript_once_the_tab_is_closed(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(cron.Path, "home", lambda: tmp_path)
    sid = "11111111-2222-3333-4444-555555555555"
    folder = tmp_path / ".claude/projects/-x"
    folder.mkdir(parents=True)
    rows = [{"type": "user", "message": {"content": "check the inbox"}, "timestamp": "2026-12-13T08:00:00Z"},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "2 new messages"}]}},
            {"type": "user", "isMeta": True, "message": {"content": "meta"}}]
    (folder / f"{sid}.jsonl").write_text("\n".join(cron.json.dumps(r) for r in rows))
    path = tmp_path / "jobs.toml"
    cron.add_job("inbox", "@daily", "check", session=sid, path=path)
    out = cron.peek(cfg.home, "inbox", FakeTmux(), path=path)
    assert out["source"] == "transcript" and out["session"] == sid
    assert [(t["role"], t["text"]) for t in out["turns"]] == [("user", "check the inbox"),
                                                              ("assistant", "⚙ Bash\n2 new messages")]


def test_peek_of_an_unknown_job_fails(cfg, tmp_path):
    assert not cron.peek(cfg.home, "nope", FakeTmux(), path=tmp_path / "jobs.toml")["ok"]


# ------------------------------------------------------------------ run reports ----

def test_a_report_is_stored_and_listed(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    cron.add_job("quiet", "0 9 * * *", "x", folder=str(tmp_path))
    now = ts(2026, 12, 14, 12, 0)
    out = cron.report(cfg.home, "hi", "OK", "all\n  green " + "x" * 300, now=now)
    assert out["ok"] and out["report"]["status"] == "ok"
    listed = {j["name"]: j for j in cron.listing(cfg.home, FakeTmux(), now=now + 60)["jobs"]}
    rep = listed["hi"]["report"]
    assert rep["at"] == now and rep["message"].startswith("all green x") and "\n" not in rep["message"]
    assert len(rep["message"]) == cron.REPORT_MAX and rep["message"].endswith("…")
    assert "report" not in listed["quiet"]          # a job without a report shows nothing new
    assert cron.log_entries(cfg.home)[0]["kind"] == "reported"
    # The latest report wins; a run's own state is untouched.
    cron.update_state(cfg.home, "hi", last_run=now, result="started (scheduled)")
    cron.report(cfg.home, "hi", "warn", "2 cards stale", now=now + 120)
    st = cron.read_state(cfg.home)["hi"]
    assert st["report"]["message"] == "2 cards stale" and st["result"] == "started (scheduled)"


@pytest.mark.parametrize("name,status", [("hi", "bad"), ("hi", ""), ("hi", None), ("nope", "ok")])
def test_a_report_with_a_bad_status_or_unknown_job_is_refused(cfg, tmp_path, monkeypatch, name, status):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    out = cron.report(cfg.home, name, status, "msg")
    assert not out["ok"] and ("status" in out["error"] if name == "hi" else "no job named" in out["error"])
    assert "report" not in cron.read_state(cfg.home).get(name, {})


def test_warn_and_fail_reports_raise_the_cron_alert_and_ok_clears_it(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    cron.add_job("other", "0 9 * * *", "x", folder=str(tmp_path))
    now = ts(2026, 12, 14, 12, 0)

    def failed(at):
        return cron.listing(cfg.home, FakeTmux(), now=at)["failed"]

    assert failed(now) == 0
    cron.report(cfg.home, "hi", "warn", "slow", now=now)
    assert failed(now) == 1
    cron.report(cfg.home, "other", "fail", "broke", now=now)
    assert failed(now) == 2
    assert {name for _, name, _ in cron.summary(cfg.home, datetime.fromtimestamp(now))["failures"]} == {"hi", "other"}
    assert failed(now + 3 * 24 * 3600) == 2         # stays until an ok report, however old
    # A failed run and a fail report of the same job count once.
    cron.update_state(cfg.home, "other", last_run=now, result="failed (scheduled): boom")
    assert failed(now) == 2
    cron.report(cfg.home, "hi", "ok", "fine again", now=now + 60)
    assert failed(now + 60) == 1
    cron.report(cfg.home, "other", "ok", "", now=now + 25 * 3600)
    assert failed(now + 25 * 3600) == 0


def test_the_mcp_tool_reports(cfg, tmp_path, monkeypatch):
    from agent_tower import mcp_server
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    monkeypatch.setattr(mcp_server, "cfg", cfg)
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    out = mcp_server.cron_jobs(None, action="report", name="hi", status="fail", message="prod errors: 3")
    assert out["ok"] and cron.read_state(cfg.home)["hi"]["report"]["status"] == "fail"
    assert not mcp_server.cron_jobs(None, action="report", name="hi", status="maybe")["ok"]
    assert not mcp_server.cron_jobs(None, action="report", status="ok")["ok"]


def test_a_run_is_told_its_job_name_and_to_report():
    text = cron.with_report_hint("morning board", "check the board\n")
    assert text.startswith("check the board\n\n(Scheduled run of cron job 'morning board'")
    assert 'cron_jobs(action="report", name="morning board"' in text


def test_summary_lists_a_job_once_and_survives_a_malformed_report(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("a", "0 8 * * *", "x", folder=str(tmp_path))
    cron.add_job("b", "0 8 * * *", "x", folder=str(tmp_path))
    now = ts(2026, 12, 14, 12, 0)
    cron.update_state(cfg.home, "a", last_run=now - 60, result="failed (scheduled): boom")
    cron.report(cfg.home, "a", "fail", "bad", now=now)
    cron.update_state(cfg.home, "b", report={"status": "warn", "message": "odd", "at": "yesterday"})
    failures = cron.summary(cfg.home, datetime.fromtimestamp(now))["failures"]
    assert [(name, text) for _, name, text in failures] == [("a", "fail: bad"), ("b", "warn: odd")]
    listed = {j["name"]: j for j in cron.listing(cfg.home, FakeTmux(), now=now)["jobs"]}
    assert listed["b"]["report"]["at"] == 0
    cron.update_state(cfg.home, "b", report="garbage")
    assert "report" not in {j["name"]: j for j in cron.listing(cfg.home, FakeTmux(), now=now)["jobs"]}["b"]


def test_rename_keeps_the_report_and_remove_drops_it(cfg, tmp_path, monkeypatch):
    path = tmp_path / "jobs.toml"
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(path))
    cron.add_job("old", "0 8 * * *", "x", folder=str(tmp_path))
    cron.report(cfg.home, "old", "warn", "slow", now=100.0)
    out = cron.save_job({"old_name": "old", "name": "new", "when": "0 8 * * *", "prompt": "x", "mode": "open",
                         "folder": str(tmp_path)}, path, home=cfg.home)
    assert out["ok"] and cron.read_state(cfg.home)["new"]["report"]["message"] == "slow"
    assert "old" not in cron.read_state(cfg.home)
    assert cron.remove_job("new", path, home=cfg.home)["ok"]
    cron.add_job("new", "0 8 * * *", "x", folder=str(tmp_path))
    assert cron.listing(cfg.home, FakeTmux(), now=200.0)["failed"] == 0


def test_the_last_runs_are_kept_with_their_session_and_report(cfg, tmp_path, monkeypatch):
    path = tmp_path / "jobs.toml"
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(path))
    cron.add_job("hi", "0 8 * * *", "x", folder=str(tmp_path))
    cron.report(cfg.home, "hi", "ok", "before any run")
    assert cron.read_state(cfg.home)["hi"].get("runs", []) == []
    for i in range(cron.RUNS_KEPT + 2):
        cron.Runner(cfg.home, cfg.db, FakeTmux()).run(job(folder=str(tmp_path)), now=1000.0 * (i + 1))
        cron.report(cfg.home, "hi", "ok", f"run {i}")
    [listed] = cron.listing(cfg.home, FakeTmux(), now=99999.0)["jobs"]
    runs = listed["runs"]
    assert len(runs) == cron.RUNS_KEPT and [r["report"]["message"] for r in runs[:2]] == [
        f"run {cron.RUNS_KEPT + 1}", f"run {cron.RUNS_KEPT}"]
    assert len({r["session"] for r in runs}) == cron.RUNS_KEPT   # a session of its own for every run
    cron.update_state(cfg.home, "hi", runs=["junk", {"at": "x"}, {"at": 5.0}])
    assert cron.listing(cfg.home, FakeTmux())["jobs"][0]["runs"] == [{"at": 5.0, "report": None}]
    assert cron.remove_job("hi", path, home=cfg.home)["ok"] and "runs" not in cron.read_state(cfg.home)["hi"]


def prompt_of(tmux):
    command = tmux.typed()[-1]
    return open(command.split("cat ")[1].split(";")[0].strip("'")).read()


def test_a_model_is_passed_to_claude_and_a_bad_one_refused(cfg, tmp_path, monkeypatch):
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path), model="sonnet"), now=1000.0)
    assert " --model sonnet -n " in tmux.typed()[-1]
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path), name="other"), now=1000.0)
    assert "--model" not in tmux.typed()[-1]
    assert cron.validate({"name": "x", "when": "0 8 * * *", "prompt": "p", "model": "opus; rm -rf"}, 1)[0] is None
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    assert cron.add_job("m", "0 8 * * *", "p", folder=str(tmp_path), model="claude-haiku-5-5")["job"]["model"] \
        == "claude-haiku-5-5"
    assert cron.load_jobs()[0][0].model == "claude-haiku-5-5"


def test_a_fresh_run_starts_with_the_notes_of_the_run_before(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=1000.0)
    first = prompt_of(tmux)
    assert "fresh session" in first and "No handover notes yet" in first and "Task:\nsay hi and stop" in first
    assert 'notes="<handover for the next run>"' in first and "(Scheduled run of cron job 'hi'" in first
    out = cron.report(cfg.home, "hi", "ok", "done", now=1100.0, notes="Kathrin holds the piano until Sunday.")
    session = cron.read_state(cfg.home)["hi"]["runs"][-1]["session"]
    assert out["notes"]["session"] == session and out["notes"]["by"] == "run"
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=2000.0)
    second = prompt_of(tmux)
    assert "Handover notes (from a run" in second and "Kathrin holds the piano until Sunday." in second
    assert "left no notes" not in second
    # a report without notes keeps the old ones
    cron.report(cfg.home, "hi", "ok", "nothing new", now=2100.0)
    assert cron.read_state(cfg.home)["hi"]["notes"]["text"] == "Kathrin holds the piano until Sunday."
    listed = cron.listing(cfg.home, FakeTmux(), now=2200.0)["jobs"][0]
    assert listed["notes"]["text"].startswith("Kathrin")


def test_a_run_without_notes_hands_on_its_last_answer(cfg, tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(cron.Path, "home", classmethod(lambda cls: tmp_path))
    cron.update_state(cfg.home, "hi", notes={"text": "old notes", "at": 10.0, "by": "hand"},
                      runs=[{"at": 500.0, "session": SID}])
    folder = tmp_path / ".claude/projects/-x"
    folder.mkdir(parents=True)
    lines = [{"type": "user", "message": {"content": "go"}},
             {"type": "assistant", "message": {"content": [{"type": "text", "text": "Andrea answered: Monday 18:00."},
                                                          {"type": "tool_use", "name": "Bash"}]}}]
    (folder / f"{SID}.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    text = cron.fresh_prompt("hi", "check", cron.read_state(cfg.home)["hi"])
    assert "Handover notes (set by hand" in text and "old notes" in text
    assert "left no notes. Its last answer was:\nAndrea answered: Monday 18:00." in text and "⚙" not in text


def test_notes_by_hand_from_the_form_and_the_mcp_tool(cfg, tmp_path, monkeypatch):
    from agent_tower import mcp_server
    path = tmp_path / "jobs.toml"
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(path))
    monkeypatch.setattr(mcp_server, "cfg", cfg)
    base = {"name": "hi", "when": "0 8 * * *", "prompt": "x", "mode": "open", "folder": str(tmp_path)}
    assert cron.save_job({**base, "notes": "seeded"}, path, home=cfg.home)["ok"]
    assert cron.read_state(cfg.home)["hi"]["notes"]["by"] == "hand"
    cron.report(cfg.home, "hi", "ok", "", notes="from the run")
    assert cron.save_job({**base, "old_name": "hi", "notes": "from the run"}, path, home=cfg.home)["ok"]
    assert cron.read_state(cfg.home)["hi"]["notes"]["by"] == "run"   # unchanged text is no edit
    assert mcp_server.cron_jobs(None, action="notes", name="hi", notes="")["notes"] is None
    assert "notes" not in cron.listing(cfg.home, FakeTmux())["jobs"][0]
    assert not mcp_server.cron_jobs(None, action="notes", name="nope", notes="x")["ok"]
    cron.set_notes(cfg.home, "hi", "y" * (cron.NOTES_MAX + 50))
    assert len(cron.read_state(cfg.home)["hi"]["notes"]["text"]) == cron.NOTES_MAX
    assert cron.remove_job("hi", path, home=cfg.home)["ok"] and "notes" not in cron.read_state(cfg.home)["hi"]


def test_replaced_notes_are_kept_and_a_removed_jobs_history_is_archived(cfg, tmp_path, monkeypatch):
    import json
    path = tmp_path / "jobs.toml"
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(path))
    cron.add_job("hi", "0 8 * * *", "x", folder=str(tmp_path))
    cron.set_notes(cfg.home, "hi", "Kathrin: Sun 17-19, Unteramlach 90", now=1.0)
    cron.report(cfg.home, "hi", "ok", "", notes="bad run forgot everything", now=2.0)
    cron.set_notes(cfg.home, "hi", "", now=3.0)
    st = cron.read_state(cfg.home)["hi"]
    assert st["notes"] is None
    assert [h["text"] for h in st["notes_history"]] == ["Kathrin: Sun 17-19, Unteramlach 90", "bad run forgot everything"]
    cron.set_notes(cfg.home, "hi", "again", now=4.0)
    listed = cron.listing(cfg.home, FakeTmux(), now=5.0)["jobs"][0]
    assert listed["notes_history"][0]["text"] == "bad run forgot everything"
    for i in range(cron.NOTES_KEPT + 5):
        cron.set_notes(cfg.home, "hi", f"n{i}")
    assert len(cron.read_state(cfg.home)["hi"]["notes_history"]) == cron.NOTES_KEPT
    assert cron.remove_job("hi", path, home=cfg.home)["ok"]
    [archived] = [json.loads(line) for line in (cfg.home / cron.REMOVED_FILE).read_text().splitlines()]
    assert archived["job"] == "hi" and archived["notes"]["text"] == f"n{cron.NOTES_KEPT + 4}"
    assert len(archived["notes_history"]) == cron.NOTES_KEPT


def test_an_unreadable_state_file_is_copied_aside_before_it_is_written(cfg):
    (cfg.home / cron.STATE_FILE).write_text('{"hi": {"notes": {"text": "precious"')
    cron.update_state(cfg.home, "hi", last_run=1.0)
    [broken] = list(cfg.home.glob(cron.STATE_FILE + ".broken-*"))
    assert "precious" in broken.read_text()
    assert cron.read_state(cfg.home)["hi"]["last_run"] == 1.0


def test_runs_with_the_same_status_in_a_row_are_one_group():
    def r(at, status=None, message="", result="started"):
        return {"at": at, "result": result, **({"report": {"status": status, "message": message, "at": at}} if status else {})}
    runs = [r(10, "ok", "nothing new"), r(9, "ok", "nothing older"), r(8, "warn", "mail bounced"),
            r(7, "ok", "x"), r(6, "ok", "y"), r(5, "ok", "z"), r(4), r(3, result="failed (scheduled): no folder"),
            r(2, result="failed (by hand): no folder")]
    groups = cron.group_runs(runs)
    assert [(g["status"], g["count"], g["first"], g["last"], g["message"]) for g in groups] == [
        ("ok", 2, 9, 10, "nothing new"), ("warn", 1, 8, 8, "mail bounced"), ("ok", 3, 5, 7, "x"),
        ("none", 1, 4, 4, "started"), ("failed", 2, 2, 3, "failed (scheduled): no folder")]
    assert [run["at"] for run in groups[2]["runs"]] == [7, 6, 5]
    assert cron.group_runs([]) == []


def test_the_listing_groups_a_jobs_runs(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "*/10 * * * *", "x", folder=str(tmp_path))
    for i in range(12):
        cron.Runner(cfg.home, cfg.db, FakeTmux()).run(job(folder=str(tmp_path)), now=1000.0 * (i + 1))
        cron.report(cfg.home, "hi", "fail" if i == 5 else "ok", f"run {i}")
    [listed] = cron.listing(cfg.home, FakeTmux(), now=99999.0)["jobs"]
    assert [(g["status"], g["count"], g["message"]) for g in listed["run_groups"]] == [
        ("ok", 6, "run 11"), ("fail", 1, "run 5"), ("ok", 5, "run 4")]


def test_the_focusons_are_kept_listed_and_handed_to_the_next_run(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    tmux = FakeTmux()
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=1000.0)
    first = prompt_of(tmux)
    assert 'focusons=[{"id": "<stable' in first and "The focusons the user has now" not in first
    digest = "1 offer waits on you\nWaiting on you:\n- NEW Cristina offers 900 for the piano"
    out = cron.report(cfg.home, "hi", "warn", "1 offer", now=1100.0, digest=digest)
    session = cron.read_state(cfg.home)["hi"]["runs"][-1]["session"]
    assert out["digest"] == {"text": digest, "at": 1100.0, "session": session}   # still kept, as old reports did
    assert out["report"]["headline"] == "1 offer waits on you" and out["opened"] == 1
    cron.Runner(cfg.home, cfg.db, tmux).run(job(folder=str(tmp_path)), now=2000.0)
    second = prompt_of(tmux)
    assert "The focusons the user has now" in second
    assert '- id "cristina offers 900 for the piano" [open] Cristina offers 900 for the piano' in second
    # a report without focusons (or a digest) keeps them; the listing carries them
    cron.report(cfg.home, "hi", "ok", "nothing new", now=2100.0)
    listed = cron.listing(cfg.home, FakeTmux(), now=2200.0)["jobs"][0]
    assert listed["digest"]["text"] == digest
    assert [(f["what"], f["state"]) for f in listed["focusons"]] == [("Cristina offers 900 for the piano", "open")]
    assert listed["waiting"] == 1
    # a long digest is clipped, an empty one clears it
    assert len(cron.set_digest(cfg.home, "hi", "x" * 5000)["text"]) == cron.DIGEST_MAX
    assert cron.set_digest(cfg.home, "hi", "  ") is None
    assert "digest" not in cron.listing(cfg.home, FakeTmux(), now=2300.0)["jobs"][0]


def test_a_follow_up_may_update_the_digest_and_a_removed_job_archives_it(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    cron.add_job("hi", "0 8 * * *", "say hi", folder=str(tmp_path))
    assert "focusons only if the picture changed" in cron.followup_report("hi")
    cron.set_digest(cfg.home, "hi", "All quiet", now=10.0)
    cron.remove_job("hi", home=cfg.home)
    assert "digest" not in cron.read_state(cfg.home).get("hi", {})
    archived = (cfg.home / cron.REMOVED_FILE).read_text()
    assert "All quiet" in archived
