import json

from agent_tower import reopen, store

OLD = 900_000.0              # the tmux server that went away started here
START = 1_000_000.0          # the running tmux server started here
NOW = START + 60
SID = "e97b9fa8-df86-4180-9eb2-23706fd7528d"
SID2 = "a9f57eb9-401d-4955-8473-7a43dc59086a"
SID3 = "56c37500-bf12-4d1d-afb3-5da6a617554c"


def agent(conn, sid, *, pane="%5", pid=4242, ended=None, title="piano", folder=None, transcript=None,
          parent=None, agent_id=None):
    key = sid if not agent_id else f"{sid}:{agent_id}"
    store.ensure_agent(conn, key, sid, OLD + 10, agent_id=agent_id, project_path=folder)
    conn.execute("UPDATE agents SET tmux_pane=?, pid=?, ended_at=?, title=?, transcript_path=?, parent_key=?"
                 " WHERE key=?", (pane, pid, ended, title, transcript, parent, key))
    conn.commit()


class FakeTmux:
    def __init__(self, start=START, session="main"):
        self.start, self.session, self.calls = start, session, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("display-message", "-p"):
            return f"{self.start}\n" if args[-1] == "#{start_time}" else f"{self.session}\n"
        if args[0] == "new-window":
            return f"@{len(self.calls)}\n"
        return ""

    def typed(self):
        return [c[-1] for c in self.calls if c[0] == "send-keys" and c[-2] == "-l"]

    def windows(self):
        return [c for c in self.calls if c[0] == "new-window"]


def live(monkeypatch, *pids):
    monkeypatch.setattr(reopen, "pid_alive", lambda pid: pid in pids)


def test_reopens_exactly_what_the_old_server_had_open(conn, cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1,0")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    cfg.reopen_after_restart = True
    agent(conn, SID, title="Clavinova on willhaben", folder=str(tmp_path), pid=11)
    agent(conn, SID2, title="delegated tab", pid=12, parent="11111111-1111-1111-1111-111111111111")
    agent(conn, SID3, title="closed without SessionEnd", pid=13)          # process gone: not open
    agent(conn, "22222222-2222-2222-2222-222222222222", title="ended", pid=14, ended=OLD + 20)
    agent(conn, "33333333-3333-3333-3333-333333333333", title="headless", pid=15, pane=None)
    agent(conn, SID, agent_id="sub1", parent=SID, title="a subagent", pid=16)
    live(monkeypatch, 11, 12, 14, 15, 16)
    reopen.snapshot(conn, cfg, FakeTmux(start=OLD), now=OLD + 100)      # the old server's last refresh

    tmux = FakeTmux()
    assert reopen.reopen_once(cfg, tmux, now=NOW, running=set()) == ["Clavinova on willhaben", "delegated tab"]
    new = tmux.windows()[0]
    assert new[new.index("-n") + 1] == "Clavinova on willhaben" and new[new.index("-c") + 1] == str(tmp_path)
    assert new[new.index("-t") + 1] == "=main:" and "-d" in new
    assert tmux.typed() == [f"claude --resume {SID}", f"claude --resume {SID2}"]
    assert json.loads((cfg.home / reopen.MARKER).read_text())["opened"] == sorted([SID, SID2])

    # The dashboard restarts under the same server: nothing twice.
    again = FakeTmux()
    assert reopen.reopen_once(cfg, again, now=NOW + 5, running=set()) == [] and again.windows() == []


def test_later_snapshots_keep_the_old_servers_list(conn, cfg, monkeypatch):
    monkeypatch.setenv("TMUX", "x")
    agent(conn, SID, pid=11)
    live(monkeypatch, 11)
    reopen.snapshot(conn, cfg, FakeTmux(start=OLD), now=OLD + 100)
    live(monkeypatch)                                                    # after the restart: old pids mean nothing
    reopen.snapshot(conn, cfg, FakeTmux(), now=START + 30)
    reopen.snapshot(conn, cfg, FakeTmux(), now=START + 60)
    assert [t["session_id"] for t in reopen.lost_tabs(cfg, START, NOW, running=set())] == [SID]


def test_by_hand_skips_running_and_already_reopened(conn, cfg, monkeypatch):
    monkeypatch.setenv("TMUX", "x")
    agent(conn, SID, pid=11)
    agent(conn, SID2, pid=12)
    live(monkeypatch, 11, 12)
    reopen.snapshot(conn, cfg, FakeTmux(start=OLD), now=OLD + 100)
    first = FakeTmux()
    assert len(reopen._reopen(cfg, START, NOW, first, running={SID2})) == 1      # SID2 was resumed by hand
    # Run by hand a moment later, while the reopened claude (SID) is still loading: no second tab.
    assert reopen.lost_tabs(cfg, START, NOW + 5, running={SID2}) == []


def test_old_snapshots_and_missing_ones_reopen_nothing(conn, cfg, monkeypatch):
    agent(conn, SID, pid=11)
    live(monkeypatch, 11)
    assert reopen.lost_tabs(cfg, START, NOW, running=set()) == []                  # no snapshot yet
    monkeypatch.setenv("TMUX", "x")
    reopen.snapshot(conn, cfg, FakeTmux(start=OLD), now=NOW - cfg.reopen_max_age_s - 1)
    assert reopen.lost_tabs(cfg, START, NOW, running=set()) == []


def test_codex_detected_by_rollout_file_wherever_codex_home_is():
    tab = {"session_id": SID, "transcript_path": "/home/u/.config/codex/sessions/2026/12/12/rollout-2026-x.jsonl"}
    assert reopen.resume_command(tab) == f"codex resume {SID}"
    assert reopen.resume_command({"session_id": SID, "transcript_path": None}) == f"claude --resume {SID}"


def test_running_sessions_reads_claude_command_lines(tmp_path):
    for pid, comm, args in ((1, "claude", ["claude", "--resume", SID]), (2, "bash", ["vim", SID2]),
                            (3, "codex", ["codex", "resume", SID3])):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "cmdline").write_bytes("\0".join(args).encode() + b"\0")
    (tmp_path / "self").mkdir()
    assert reopen.running_sessions(tmp_path) == {SID, SID3}


def test_off_outside_the_image_unless_configured(conn, cfg, monkeypatch, tmp_path):
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setattr(reopen, "IMAGE_ROOT", tmp_path / "no-image")
    agent(conn, SID, pid=11)
    live(monkeypatch, 11)
    reopen.snapshot(conn, cfg, FakeTmux(start=OLD), now=OLD + 100)
    tmux = FakeTmux()
    assert reopen.reopen_once(cfg, tmux, now=NOW, running=set()) == [] and tmux.calls == []
    cfg.reopen_after_restart = True
    assert len(reopen.reopen_once(cfg, tmux, now=NOW, running=set())) == 1


def test_never_raises(cfg, monkeypatch):
    monkeypatch.setenv("TMUX", "x")
    cfg.reopen_after_restart = True

    def broken(*args):
        raise OSError("no server")
    assert reopen.reopen_once(cfg, broken, now=NOW) == []
    reopen.snapshot(None, cfg, broken)


def test_tab_names_are_tmux_safe():
    tab = {"title": None, "first_prompt": "fix; the\nthing " + "x" * 80, "transcript_path": None}
    name = reopen.tab_name(tab)
    assert ";" not in name and "\n" not in name and len(name) == 48 and name.endswith("…")


def test_opencode_tabs_are_reopened_with_opencode(conn, cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1,0")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    cfg.reopen_after_restart = True
    oc = "ses_d8a376556ffe7BQMreYZVkeA0A"
    agent(conn, SID, title="claude tab", pid=11)
    agent(conn, oc, title="opencode tab", folder=str(tmp_path), pid=12)
    live(monkeypatch, 11, 12)
    assert [t["session_id"] for t in reopen.open_now(conn)] == [SID, oc]
    reopen.snapshot(conn, cfg, FakeTmux(start=OLD), now=OLD + 100)
    tmux = FakeTmux()
    assert reopen.reopen_once(cfg, tmux, now=NOW, running={SID}) == ["opencode tab"]   # the claude one runs again
    assert tmux.typed() == [f"AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode -s {oc}"]
    assert reopen.tool_of({"session_id": oc}) == "opencode" and not reopen.SESSION_ID.match("ses_x; rm -rf ~")


def test_running_opencode_sessions_are_not_reopened_twice(tmp_path):
    proc = tmp_path / "proc"
    for pid, comm, args in [("10", "opencode", ["opencode", "-s", "ses_abc123"]), ("11", "bash", ["ses_zzz"])]:
        (proc / pid).mkdir(parents=True)
        (proc / pid / "comm").write_text(comm + "\n")
        (proc / pid / "cmdline").write_bytes("\0".join(args).encode() + b"\0")
    assert reopen.running_sessions(proc) == {"ses_abc123"}


def test_a_removed_folder_reopens_where_the_session_started(tmp_path, monkeypatch):
    """Agents remove their worktree when done; in the home folder Claude would stop at its trust question."""
    start = tmp_path / "work"
    start.mkdir()
    transcript = tmp_path / ".claude/projects/-work" / f"{SID}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "user", "cwd": str(start)}) + "\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    gone = {"session_id": SID, "project_path": str(tmp_path / "gone")}
    assert reopen.folder_of(gone) == str(start)
    assert reopen.folder_of({**gone, "project_path": str(transcript.parent)}) == str(transcript.parent)
    assert reopen.folder_of({**gone, "session_id": SID2}) == str(tmp_path)
