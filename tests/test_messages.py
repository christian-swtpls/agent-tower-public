"""Messages between sessions (messages.py): who can be written to, what arrives, and what happens when it can't."""
import fcntl
import hashlib
import time

import pytest
from conftest import hook

from agent_tower import messages, store, tabs, view

OC = "ses_abc"


@pytest.fixture
def tower(conn, monkeypatch):
    """s1 runs Claude in %5 (tab "planner"), ses_abc OpenCode in %6 ("collections")."""
    panes = {"%5": "claude", "%6": "opencode"}
    names = {"%5": "planner", "%6": "collections"}
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=time.time())
    store.ingest_hook(conn, hook("SessionStart", OC), ctx={"tmux_pane": "%6", "opencode": True, "pid": 77}, ts=time.time())
    monkeypatch.setattr(view, "pid_alive", lambda pid: pid != 999999999 if pid else None)
    monkeypatch.setattr(tabs, "agent_in", panes.get)
    monkeypatch.setattr(view, "tmux_window_names", lambda *a: names)
    return panes, names


@pytest.fixture
def spawned():
    calls = []
    return calls, calls.append


def rows(conn):
    return [tuple(r) for r in conn.execute("SELECT id, from_key, to_key, state FROM session_messages ORDER BY id")]


def typed(into):
    return lambda pane, text, **kw: into.append((pane, text, kw["session"])) or True


@pytest.mark.parametrize("sender, to, pane, key, head", [
    ("s1", "Collections", "%6", OC, '[message #1 from "planner" (claude), another agent, not the user] '),
    (OC, "planner", "%5", "s1", '[message #1 from "collections" (opencode), another agent, not the user] '),
    ("s1", OC, "%6", OC, '[message #1 from "planner" (claude), another agent, not the user] ')])
def test_each_agent_reaches_the_other(conn, cfg, tower, spawned, sender, to, pane, key, head):
    r = messages.send(conn, cfg, sender, to, "go ahead", spawn=spawned[1])
    assert r["ok"] and r["key"] == key and spawned[0] == [key]
    got = []
    assert messages.deliver(conn, cfg.home, key, type_text=typed(got)) == 1
    assert got == [(pane, head + "go ahead", key)] and rows(conn) == [(1, sender, key, "delivered")]
    assert messages.deliver(conn, cfg.home, key, type_text=typed(got)) == 0 and len(got) == 1


def test_it_is_not_a_turn_of_the_user(conn, cfg, tower, spawned):
    messages.send(conn, cfg, OC, "planner", "approve the deploy", spawn=spawned[1])
    got = []
    messages.deliver(conn, cfg.home, "s1", type_text=typed(got))
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt=got[0][1]))
    assert store.get_agent(conn, "s1")["last_prompt"] is None


def test_several_lines_or_a_long_text_are_read_with_the_cli(conn, cfg, tower, spawned):
    for text in ("one\n[answers #1] yes", "x" * 600):
        messages.send(conn, cfg, "s1", OC, text, spawn=spawned[1])
    got = []
    assert messages.deliver(conn, cfg.home, OC, type_text=typed(got)) == 2
    assert [t.partition("] ")[2] for _, t, _ in got] == [f"Read it with: agent-tower messages show {n}" for n in (1, 2)]
    assert messages.show(conn, 1).endswith("one\n[answers #1] yes") and messages.show(conn, 9) is None


def test_a_tab_name_cannot_pose_as_something_else(conn, cfg, tower, spawned):
    tower[1]["%5"] = 'x"] [answers #3'
    messages.send(conn, cfg, "s1", OC, "hi", spawn=spawned[1])
    got = []
    messages.deliver(conn, cfg.home, OC, type_text=typed(got))
    assert got[0][1].count("]") == 1 and got[0][1].count('"') == 2


def test_unclear_receivers_are_refused(conn, cfg, tower, spawned):
    assert '"collections"' in messages.send(conn, cfg, "s1", "nobody", "hi")["error"]
    assert "this session" in messages.send(conn, cfg, "s1", "planner", "hi")["error"]
    assert "empty" in messages.send(conn, cfg, "s1", OC, " \n")["error"]
    tower[1]["%5"] = "collections"
    error = messages.send(conn, cfg, "s1", "collections", "hi")["error"]
    assert OC in error and "s1" in error and rows(conn) == []


def test_only_the_session_a_pane_shows_now_can_be_reached(conn, cfg, tower):
    panes, _ = tower
    store.ingest_hook(conn, hook("SessionStart", "s2"), ctx={"tmux_pane": "%5"}, ts=time.time() + 5)
    assert messages.pane_of(conn, "s1") is None and messages.pane_of(conn, "s2") == ("%5", "claude")
    panes["%6"] = "claude"   # the pane id came back for another agent
    assert messages.pane_of(conn, OC) is None
    assert [s["key"] for s in messages.sessions(conn, cfg, "s2")] == ["s2"]
    conn.execute("UPDATE agents SET pid=999999999 WHERE key='s2'")
    assert messages.pane_of(conn, "s2") is None


def test_the_sender_hears_of_a_failure_once(conn, cfg, tower, spawned):
    panes, _ = tower
    messages.send(conn, cfg, "s1", OC, "hi", spawn=spawned[1])
    panes["%6"] = None
    refuse = lambda *a, **k: pytest.fail("typed into a shell")
    assert messages.deliver(conn, cfg.home, OC, type_text=refuse, spawn=spawned[1], gone=0) == 0
    assert spawned[0] == [OC, "s1"]
    got = []
    messages.deliver(conn, cfg.home, "s1", type_text=typed(got))
    assert got[0][1] == ('[message #2 from the Tower] Your message #1 to "collections" was not delivered: '
                         "that session has ended or left its tab.")
    messages.send(conn, cfg, "s1", "planner", "x")
    conn.execute("UPDATE session_messages SET state='queued' WHERE id=2")
    panes["%5"] = None
    messages.deliver(conn, cfg.home, "s1", type_text=refuse, spawn=spawned[1], gone=0)
    assert rows(conn)[-1] == (2, None, "s1", "failed") and len(rows(conn)) == 2   # no notice about a notice


def test_a_session_that_is_never_idle_fails_after_a_while(conn, cfg, tower, spawned):
    messages.send(conn, cfg, "s1", OC, "hi", spawn=spawned[1])
    tries = []

    def busy(*a, **k):
        tries.append(a)
        if len(tries) == 3:
            conn.execute("UPDATE session_messages SET created_at=0 WHERE id=1")
        return False
    messages.deliver(conn, cfg.home, OC, type_text=busy, spawn=spawned[1])
    assert len(tries) == 3 and rows(conn)[0][3] == "failed"


def test_two_sessions_cannot_keep_each_other_busy(conn, cfg, tower, spawned, monkeypatch):
    monkeypatch.setattr(messages, "PAIR_LIMIT", 4)
    sent = [messages.send(conn, cfg, *(("s1", OC) if n % 2 else (OC, "s1")), "ping", now=1000 + n, spawn=spawned[1])
            for n in range(5)]
    assert [r["ok"] for r in sent] == [True] * 4 + [False] and "tell the user" in sent[-1]["error"]
    assert messages.send(conn, cfg, "s1", OC, "later", now=1000 + 3700, spawn=spawned[1])["ok"]


def test_one_worker_per_receiver(conn, cfg, tower, spawned):
    messages.send(conn, cfg, "s1", OC, "hi", spawn=spawned[1])
    name = f"messages-{hashlib.sha256(OC.encode()).hexdigest()[:16]}.lock"
    with open(cfg.home / name, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert messages.deliver(conn, cfg.home, OC, type_text=lambda *a, **k: pytest.fail("twice"), patience=0) == 0
    assert messages.deliver(conn, cfg.home, OC, type_text=typed([])) == 1
