"""Which tab an OpenCode session belongs to (store.opencode_owner, hook.opencode_claims).

In OpenCode 2 any tab's server can run any session's turn (one shared database): the overseer prompts a delegated
tab's session, an automation fires, a post reaches the local API. The hook only knows the server that fired. The
session belongs to the tab whose pane shows it (@opencode_session), read live from tmux.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from contextlib import closing
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_tower import db, hook as hookmod, mcp_server, reopen, store
from conftest import hook

A, B = "ses_overseer", "ses_kid"


def oc(pid, pane, claims, shows=None, **extra):
    """An OpenCode hook's ctx as hook.main builds it: the firing server, the panes that show the session."""
    return {"opencode": True, "pid": pid, "tmux_pane": pane, "claims": claims, "pane_shows": shows,
            "fired_by": {"pid": pid, "agent_pid": pid, "pane": pane}, **extra}


def both_tabs(conn):
    """Tab %1 (server 100) shows the overseer's session A, tab %2 (server 200) shows the kid's session B."""
    store.ingest_hook(conn, hook("SessionStart", session_id=A), ts=10, ctx=oc(100, "%1", {"%1": None}, A))
    store.ingest_hook(conn, hook("SessionStart", session_id=B), ts=11, ctx=oc(200, "%2", {"%2": None}, B))


def where(conn, key):
    a = store.get_agent(conn, key)
    return a["pid"], a["tmux_pane"], a["ended_at"]


# (a) ---------------------------------------------------------------------------------------------------------------

def test_a_turn_run_on_another_tabs_server_stays_with_the_tab_that_shows_it(conn):
    both_tabs(conn)
    from_a = oc(100, "%1", {"%2": 200}, A)   # server A fires B's events; pane %2 shows B
    for ev, extra in (("UserPromptSubmit", {"prompt": "From the overseer: go"}), ("PreToolUse", {"tool_name": "Bash"}),
                      ("Stop", {})):
        store.ingest_hook(conn, hook(ev, session_id=B, **extra), ts=20, ctx=from_a)
    assert where(conn, B) == (200, "%2", None)
    assert where(conn, A) == (100, "%1", None)            # A keeps its own pane: no eviction by B's events
    assert store.get_agent(conn, B)["last_prompt"] == "From the overseer: go"
    assert store.find_session_by_pid(conn, 100) == A


def test_a_session_whose_record_lost_its_pane_gets_it_back_from_the_pane_that_shows_it(conn):
    both_tabs(conn)
    conn.execute("UPDATE agents SET pid=NULL, tmux_pane=NULL WHERE key=?", (B,))   # what older code left behind
    store.ingest_hook(conn, hook("PreToolUse", session_id=B, tool_name="Bash"), ts=20, ctx=oc(100, "%1", {"%2": 200}, A))
    assert where(conn, B) == (200, "%2", None)
    assert where(conn, A) == (100, "%1", None)


def test_the_pane_is_kept_when_its_server_cannot_be_found(conn):
    both_tabs(conn)
    store.ingest_hook(conn, hook("PreToolUse", session_id=B, tool_name="Bash"), ts=20, ctx=oc(100, "%1", {"%2": None}, A))
    assert where(conn, B) == (200, "%2", None)


def test_the_fired_by_process_is_kept_in_the_stored_payload(conn):
    both_tabs(conn)
    store.ingest_hook(conn, hook("PreToolUse", session_id=B, tool_name="Bash", tool_use_id="t1"), ts=20,
                      ctx=oc(100, "%1", {"%2": 200}, A))
    p = json.loads(conn.execute("SELECT payload FROM events WHERE tool_use_id='t1'").fetchone()[0])
    assert p["_fired_by"] == {"pid": 100, "agent_pid": 100, "pane": "%1"} and p["session_id"] == B


def test_fired_by_is_not_part_of_the_dedupe_key(conn):
    p = hook("PostToolUse", tool_name="Read", tool_input={}, tool_use_id="t9")
    assert store.ingest_hook(conn, p, {"fired_by": {"pid": 1, "pane": "%1"}}, ts=100)
    store.ingest_hook(conn, p, {"fired_by": {"pid": 2, "pane": "%2"}}, ts=100.5)   # the hook installed twice
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 1


# (b) ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cleared", [False, True])
def test_unloaded_from_a_server_that_does_not_show_it_leaves_the_session_open(conn, cleared):
    both_tabs(conn)
    if cleared:   # older code had already cleared its pid: an "unloaded" then counted as a real end
        conn.execute("UPDATE agents SET pid=NULL WHERE key=?", (B,))
    store.ingest_hook(conn, hook("SessionEnd", session_id=B, reason="unloaded"), ts=30, ctx=oc(100, "%1", {"%2": 200}, A))
    a = store.get_agent(conn, B)
    assert a["ended_at"] is None and a["status"] != "completed" and a["tmux_pane"] == "%2"
    assert where(conn, A) == (100, "%1", None)


def test_unloaded_from_a_headless_server_leaves_a_shown_session_alone(conn):
    both_tabs(conn)
    store.ingest_hook(conn, hook("SessionEnd", session_id=B, reason="unloaded"), ts=30, ctx=oc(None, None, {"%2": 200}))
    assert where(conn, B) == (200, "%2", None)


def test_unloaded_nobody_shows_only_ends_from_the_pane_the_record_holds(conn):
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_x"), ts=10, ctx=oc(300, "%3", {}, None))
    conn.execute("UPDATE agents SET pid=NULL WHERE key='ses_x'")
    store.ingest_hook(conn, hook("SessionEnd", session_id="ses_x", reason="unloaded"), ts=30, ctx=oc(None, None, {}))
    assert store.get_agent(conn, "ses_x")["ended_at"] is None   # a server elsewhere: not its end
    store.ingest_hook(conn, hook("SessionEnd", session_id="ses_x", reason="unloaded"), ts=40, ctx=oc(300, "%3", {}))
    assert store.get_agent(conn, "ses_x")["ended_at"] == 40     # its own pane's server: no pid, so it ends


def test_its_own_server_unloading_keeps_it_idle_and_a_delete_ends_it_from_anywhere(conn):
    both_tabs(conn)
    store.ingest_hook(conn, hook("SessionEnd", session_id=B, reason="unloaded"), ts=30, ctx=oc(200, "%2", {"%2": None}, B))
    assert where(conn, B) == (200, "%2", None) and store.get_agent(conn, B)["status"] == "idle"
    store.ingest_hook(conn, hook("SessionEnd", session_id=B, reason="deleted"), ts=40, ctx=oc(100, "%1", {"%2": 200}, A))
    a = store.get_agent(conn, B)
    assert (a["status"], a["end_reason"], a["pid"], a["tmux_pane"]) == ("completed", "deleted", None, None)
    assert where(conn, A) == (100, "%1", None)


# (c) ---------------------------------------------------------------------------------------------------------------

def test_two_panes_show_it_events_from_a_third_server_are_foreign(conn):
    both_tabs(conn)
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_four"), ts=12, ctx=oc(400, "%4", {"%4": None}, "ses_four"))
    two = {"%2": 200, "%3": 300}
    store.ingest_hook(conn, hook("PreToolUse", session_id=B, tool_name="Bash"), ts=20, ctx=oc(400, "%4", two, "ses_four"))
    store.ingest_hook(conn, hook("SessionEnd", session_id=B, reason="unloaded"), ts=21, ctx=oc(400, "%4", two, "ses_four"))
    assert where(conn, B) == (200, "%2", None)
    assert where(conn, "ses_four") == (400, "%4", None)
    assert store.get_agent(conn, B)["last_tool"] == "Bash"   # its activity still counts


def test_two_panes_show_it_events_from_one_of_them_are_its_own(conn):
    both_tabs(conn)
    two = {"%2": None, "%3": None}
    store.ingest_hook(conn, hook("PreToolUse", session_id=B, tool_name="Bash"), ts=20, ctx=oc(300, "%3", two, B))
    assert where(conn, B) == (300, "%3", None)


def test_opencode_owner_decisions():
    assert store.opencode_owner(oc(1, "%1", {"%1": None})) == ("own", 1, "%1")
    assert store.opencode_owner(oc(1, "%1", {"%1": None, "%2": 2})) == ("own", 1, "%1")
    assert store.opencode_owner(oc(1, "%1", {"%2": 2})) == ("resolved", 2, "%2")
    assert store.opencode_owner(oc(1, "%1", {"%2": 2, "%3": 3})) == ("foreign", None, None)
    assert store.opencode_owner(oc(1, "%1", {}, None)) == ("own", 1, "%1")          # 1.x, or not opened by the Tower
    assert store.opencode_owner(oc(1, "%1", {}, "ses_t")) == ("adopted", 1, "%1")   # the pane shows another session
    no_tmux = {"opencode": True, "pid": 1, "tmux_pane": "%1"}
    assert store.opencode_owner(no_tmux) == ("own", 1, "%1")
    assert store.opencode_owner({**no_tmux, "elsewhere": True}) == ("foreign", None, None)


def test_a_session_nobody_shows_does_not_take_the_pane_from_the_one_shown_there(conn):
    both_tabs(conn)
    store.ingest_hook(conn, hook("UserPromptSubmit", session_id="ses_auto", prompt="nightly"), ts=20,
                      ctx=oc(100, "%1", {}, A))   # an automation (or a /new) on server A
    assert where(conn, A) == (100, "%1", None)
    assert where(conn, "ses_auto") == (100, "%1", None)


def test_a_new_session_in_a_pane_that_shows_nothing_still_takes_it_over(conn):
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_old"), ts=10, ctx=oc(500, "%5", {}, None))
    store.ingest_hook(conn, hook("SessionStart", session_id="ses_new"), ts=11, ctx=oc(500, "%5", {}, None))
    assert where(conn, "ses_old")[:2] == (None, None) and where(conn, "ses_new")[:2] == (500, "%5")


# hook.py: reading the claims ----------------------------------------------------------------------------------------

def test_claims_come_from_the_panes_and_their_servers(monkeypatch):
    monkeypatch.setattr(hookmod, "opencode_panes",
                        lambda: {"%1": (10, A), "%2": (20, B), "%3": (30, B), "%4": (40, "")})
    table = {10: (1, "opencode"), 20: (1, "opencode"), 21: (20, "python3"), 22: (21, "opencode"),
             23: (21, "opencode"), 30: (1, "bash")}
    monkeypatch.setattr(hookmod, "_proc_table", lambda: table)
    argv = {22: ["opencode", "--server", "u", "-s", B], 23: ["opencode", "serve", "--port", "1"]}
    monkeypatch.setattr(hookmod, "_argv", lambda pid: argv.get(pid, []))
    claims, shows = hookmod.opencode_claims(B, "%1")
    assert claims == {"%2": 23, "%3": None} and shows == A   # %2: its serve; %3: no opencode at all
    claims, shows = hookmod.opencode_claims(B, "%2")
    assert claims == {"%2": None, "%3": None} and shows == B  # the hook's own pane: its server is the firing one
    assert hookmod.pane_server(10, table) == 10               # 1.x: the pane's own opencode does both
    monkeypatch.setattr(hookmod, "opencode_panes", lambda: None)
    assert hookmod.opencode_claims(B, "%1") == (None, None)


def test_the_hook_resolves_the_owner_live(cfg, monkeypatch):
    """hook.main for an OpenCode event fired by server A for session B, which pane %2 shows."""
    monkeypatch.setattr(hookmod, "agent_pid", lambda **kw: 100)
    monkeypatch.setenv("TMUX_PANE", "%1")
    monkeypatch.setattr(hookmod, "opencode_claims", lambda sid, pane: ({"%2": 200}, A) if sid == B else ({"%1": None}, A))
    monkeypatch.setattr(hookmod, "git_branch", lambda cwd: None)
    import io
    import sys

    def fire(p):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(p)))
        hookmod.main(opencode=True)
    fire({"hook_event_name": "SessionStart", "session_id": A, "source": "startup"})
    fire({"hook_event_name": "UserPromptSubmit", "session_id": B, "prompt": "go", "opencode_elsewhere": True})
    fire({"hook_event_name": "SessionEnd", "session_id": B, "reason": "unloaded"})
    with closing(db.connect(cfg.db)) as conn:
        assert where(conn, A) == (100, "%1", None)
        assert where(conn, B) == (200, "%2", None)
        fired = json.loads(conn.execute("SELECT payload FROM events WHERE event_type='UserPromptSubmit'").fetchone()[0])
        assert fired["_fired_by"]["agent_pid"] == 100 and fired["_fired_by"]["pane"] == "%1"


# (d) ---------------------------------------------------------------------------------------------------------------

@pytest.fixture
def window_bar(monkeypatch):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
    import window_bar as wb
    return wb


def test_the_resume_picker_marks_a_session_a_pane_shows_as_open(window_bar, monkeypatch):
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))   # the Tower's record lost its pane
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "%1\tses_overseer\n%2\tses_kid\n%3\t\n"
                        if args[0] == "list-panes" else "")
    seen = {}
    monkeypatch.setattr(window_bar.resume, "all_sessions", lambda open_ids: seen.setdefault("ids", open_ids) and [])
    window_bar.resume_sessions()
    assert seen["ids"] == {A, B}
    assert window_bar.live_sessions() == {A: "%1", B: "%2"}


def test_resuming_a_session_a_pane_shows_goes_to_that_tab(window_bar, monkeypatch):
    calls = []
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    monkeypatch.setattr(window_bar, "pane_exists", lambda pane: pane == "%2")
    monkeypatch.setattr(window_bar, "windows", lambda session: [])

    def tmux(*args):
        calls.append(args)
        if args[0] == "list-panes":
            return "%2\tses_kid\n"
        return "s\t@2\tkid\n" if args[0] == "display-message" else ""
    monkeypatch.setattr(window_bar, "run_tmux", tmux)
    status, _ = window_bar.resume_session("s", "@1", {"tool": "opencode", "id": B})
    assert status == HTTPStatus.OK
    assert ("select-window", "-t", "=s:@2") in calls and not any(c[0] == "new-window" for c in calls)


def test_reopen_snapshots_a_shown_session_and_never_opens_it_twice(conn, cfg, monkeypatch, tmp_path):
    store.ensure_agent(conn, B, B, 10, project_path=str(tmp_path))
    conn.execute("UPDATE agents SET pid=NULL, tmux_pane=NULL, ended_at=20 WHERE key=?", (B,))   # wrongly ended
    conn.commit()
    monkeypatch.setattr(reopen, "pid_alive", lambda pid: False)
    assert reopen.open_now(conn) == []
    assert [t["session_id"] for t in reopen.open_now(conn, {B})] == [B]
    calls = []

    def tmux(*args):
        calls.append(args)
        return "%2\tses_kid\n" if args[0] == "list-panes" else "@9\n"
    assert reopen.open_tabs([{"session_id": B, "title": "kid", "project_path": str(tmp_path)}], "main", tmux) == []
    assert not any(c[0] == "new-window" for c in calls)
    assert reopen.shown_sessions(tmux) == {B}


# (e) ---------------------------------------------------------------------------------------------------------------

def pre(conn, sid, tool, tuid, server, ts, aid=None, claims=None):
    p = hook("PreToolUse", session_id=sid, tool_name=f"mcp__agent-tower__{tool}", tool_input={}, tool_use_id=tuid,
             **({"agent_id": aid} if aid else {}))
    store.ingest_hook(conn, p, ctx=oc(server, "%1", claims), ts=ts)


def test_the_running_call_on_a_server_names_its_session(conn):
    pre(conn, A, "notify_user", "c1", 100, ts=1000)
    pre(conn, B, "message_session", "c2", 100, ts=1001)          # B's turn runs on A's server
    pre(conn, "ses_other", "message_session", "c3", 300, ts=1002)  # another server
    assert store.find_running_call(conn, 100, "mcp__agent-tower__message_session", now=1003) == B
    assert store.find_running_call(conn, 100, "mcp__agent-tower__notify_user", now=1003) == A
    assert store.find_running_call(conn, 100, None, now=1003) == B
    store.ingest_hook(conn, hook("PostToolUse", session_id=B, tool_name="mcp__agent-tower__message_session",
                                 tool_input={}, tool_use_id="c2"), ctx=oc(100, "%1", None) | {"claims": None}, ts=1004)
    assert store.find_running_call(conn, 100, None, now=1005) == A                  # B's call is over
    assert store.find_running_call(conn, 100, None, now=1000 + store.RUNNING_CALL_S + 10) is None
    pre(conn, B, "agent_status_update", "c4", 100, ts=1006, aid="ses_sub")
    assert store.find_running_call(conn, 100, "mcp__agent-tower__agent_status_update", now=1007) == f"{B}/ses_sub"


def test_mcp_names_its_opencode_caller_by_session_not_by_the_latest_on_its_server(conn, monkeypatch):
    both_tabs(conn)
    monkeypatch.setattr(mcp_server, "_PID", 100)
    monkeypatch.setattr(mcp_server, "_OPENCODE", True)
    monkeypatch.setattr(mcp_server.time, "sleep", lambda s: None)
    # B's turn on server A: its hook is the latest with pid 100's server, but A holds pid 100
    pre(conn, B, "agent_status_update", "c9", 100, ts=store.now(), claims={"%2": 200})
    assert where(conn, A) == (100, "%1", None)   # still A's server's own session
    ctx = SimpleNamespace(request_context=SimpleNamespace(meta=None, params={"name": "agent_status_update"}))
    assert mcp_server._key(conn, None, ctx) == B
    assert mcp_server._key(conn, A, ctx) == B   # a wrong agent_key loses to the hook identity
    ctx.request_context.params = {"name": "notify_user"}   # no open call of that tool: the old fallback
    assert mcp_server._key(conn, None, ctx) == A


# (f) ---------------------------------------------------------------------------------------------------------------

def test_claude_and_codex_ignore_opencode_claims(conn):
    claims = {"claims": {"%9": 900}, "pane_shows": "x"}
    store.ingest_hook(conn, hook("SessionStart", session_id="c1"), {"pid": 11, "tmux_pane": "%4", **claims})
    assert where(conn, "c1") == (11, "%4", None)
    store.ingest_hook(conn, hook("SessionStart", session_id="x1"), {"codex": True, "pid": 12, "tmux_pane": "%5", **claims})
    store.ingest_hook(conn, hook("SessionStart", session_id="x2"), {"codex": True, "pid": 12, "tmux_pane": "%5", **claims})
    assert where(conn, "x1")[:2] == (None, None) and where(conn, "x2")[:2] == (12, "%5")
    store.ingest_hook(conn, hook("SessionEnd", session_id="c1", reason="other"), {"pid": 11, "tmux_pane": "%4", **claims})
    assert store.get_agent(conn, "c1")["status"] == "completed"


def test_mcp_keeps_the_pid_fallback_for_claude(conn, monkeypatch):
    store.ingest_hook(conn, hook("SessionStart", session_id="c1"), {"pid": 11, "tmux_pane": "%4"})
    monkeypatch.setattr(mcp_server, "_PID", 11)
    monkeypatch.setattr(mcp_server, "_OPENCODE", False)
    assert mcp_server._key(conn, None, None) == "c1"


# the plugin ---------------------------------------------------------------------------------------------------------

NODE = shutil.which("node")
PLUGIN = Path(__file__).resolve().parents[1] / "src" / "agent_tower" / "opencode_plugin.js"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_plugin_counts_a_session_as_its_own_when_its_pane_is_one_of_several():
    js = """
import { AgentTower } from %s
const { createTower } = AgentTower.internals
const out = {}
for (const pane of ["%%2", "%%3", "%%4"]) {
  const sent = []
  const tmux = async (args) => args[0] === "list-panes" ? "%%2\\tses_kid\\n%%3\\tses_kid\\n%%4\\tses_four\\n" : ""
  const tower = createTower({ run: async (p) => { sent.push(p); return "" }, runSync: () => {}, env: { TMUX_PANE: pane }, tmux })
  await tower.refreshClaims()
  await tower["chat.message"]({ sessionID: "ses_kid" }, { message: { role: "user" }, parts: [{ type: "text", text: "go" }] })
  await tower.flush()
  out[pane] = sent.map((p) => !!p.opencode_elsewhere)
}
console.log(JSON.stringify(out))
""" % json.dumps(PLUGIN.as_uri())
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"%2": [False, False], "%3": [False, False], "%4": [True, True]}


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_plugin_waits_for_the_pretooluse_of_the_towers_own_tools():
    js = """
import { AgentTower } from %s
const { createTower } = AgentTower.internals
const log = []
const run = async (p) => { await new Promise((r) => setTimeout(r, 50)); log.push("hook " + p.tool_name); return "" }
const tower = createTower({ run, runSync: () => {}, env: {}, tmux: async () => "" })
await tower["tool.execute.before"]({ sessionID: "ses_a", tool: "agent-tower_notify_user", callID: "c1" }, { args: {} })
log.push("tool runs")
await tower["tool.execute.before"]({ sessionID: "ses_a", tool: "bash", callID: "c2" }, { args: { command: "ls" } })
log.push("bash runs")
await tower.flush()
console.log(JSON.stringify(log))
""" % json.dumps(PLUGIN.as_uri())
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    log = json.loads(r.stdout)
    assert log.index("hook mcp__agent-tower__notify_user") < log.index("tool runs")
    assert log.index("bash runs") < log.index("hook Bash")   # other tools don't wait
