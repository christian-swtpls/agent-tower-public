"""Which agent opened each Chrome page: browser_calls (agent-tower side) and tab_owners (browser terminal side)."""
import json
import sys
from pathlib import Path

import pytest

from agent_tower import browser_calls, store
from conftest import hook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import tab_owners  # noqa: E402
import window_bar  # noqa: E402

A = "A" * 32
B = "B" * 32
C = "C" * 32


def call(session, start, end, url=None, pane=None):
    return {"session": session, "pane": pane or f"%{session}", "tool": "new_page", "start": start, "end": end,
            "url": url}


# --- agent-tower: Chrome calls from the hook log ------------------------------------------------------------------

def test_browser_calls_pairs_pre_and_post_and_skips_other_tools(conn):
    store.ingest_hook(conn, hook("SessionStart", sid="s1"), ctx={"tmux_pane": "%7"}, ts=90)
    new_page = dict(tool_name="mcp__chrome-devtools__new_page", tool_input={"url": "https://example.com/a"})
    store.ingest_hook(conn, hook("PreToolUse", sid="s1", tool_use_id="t1", **new_page), ts=100)
    store.ingest_hook(conn, hook("PostToolUse", sid="s1", tool_use_id="t1", **new_page), ts=101.5)
    link = dict(tool_name="Bash", tool_input={"command": "tower-link 'https://example.org/login?x=1'"})
    store.ingest_hook(conn, hook("PreToolUse", sid="s1", tool_use_id="t2", **link), ts=110)
    other = dict(tool_name="Bash", tool_input={"command": "echo chrome-devtools"})
    store.ingest_hook(conn, hook("PreToolUse", sid="s1", tool_use_id="t3", **other), ts=111)
    found = browser_calls.calls(conn, since=95)
    assert found == [
        {"session": "s1", "pane": "%7", "tool": "new_page", "start": 100, "end": 101.5, "url": "https://example.com/a"},
        {"session": "s1", "pane": "%7", "tool": "tower-link", "start": 110, "end": None,
         "url": "https://example.org/login?x=1"},
    ]
    assert browser_calls.calls(conn, since=105)[0]["tool"] == "tower-link"


# --- browser terminal: deciding the owner -------------------------------------------------------------------------

def test_page_seen_during_one_agents_call_is_its_own():
    owner = tab_owners.decide({"seen": 101, "url": "https://x.test/"}, [call("s1", 100, 101.2)], now=110)
    assert owner == {"session": "s1", "pane": "%s1"}


def test_page_seen_with_no_call_running_is_yours_but_only_after_hooks_had_time():
    page = {"seen": 200, "url": "https://x.test/"}
    calls = [call("s1", 100, 101)]
    assert tab_owners.decide(page, calls, now=200.5) is None
    assert tab_owners.decide(page, calls, now=210) == "you"


def test_running_call_makes_the_page_wait_then_owns_it():
    page = {"seen": 101, "url": "https://x.test/"}
    assert tab_owners.decide(page, [call("s1", 100, None)], now=105) is None
    assert tab_owners.decide(page, [call("s1", 100, None)], now=101 + tab_owners.SETTLE_S + 1) == \
        {"session": "s1", "pane": "%s1"}


def test_two_agents_at_once_the_url_decides_else_unsure():
    calls = [call("s1", 100, 103, "https://a.test/x?q=1"), call("s2", 100.5, 103, "https://b.test/y")]
    page = {"seen": 102, "url": "https://b.test/y?redirected=1"}
    assert tab_owners.decide(page, calls, now=120) == {"session": "s2", "pane": "%s2"}
    assert tab_owners.decide({"seen": 102, "url": "https://c.test/"}, calls, now=120) == {"unsure": ["%s1", "%s2"]}


# --- browser terminal: polling Chrome -----------------------------------------------------------------------------

def test_closed_tab_closes_its_pages_now_and_once_undecided_ones_settle(tmp_path):
    pages = [{"id": A, "url": "https://a.test/", "title": "A"}]
    clock = [100.0]
    closed = []
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages,
                               clock=lambda: clock[0], close=closed.append)
    owners.calls = lambda since: [call("s1", 104, 105.5, pane="%3"), call("s2", 106, 106.5, pane="%3"),
                                  call("s3", 106, 106.5, pane="%4"), call("s9", 106, 106.5, pane="%9")]
    owners.poll()                                         # A was open before the service started: never closed
    pages.append({"id": B, "url": "https://b.test/", "title": "B"})   # opened by %3
    clock[0] = 105.0
    owners.poll()
    clock[0] = 110.0
    owners.poll()
    pages.append({"id": C, "url": "https://c.test/", "title": "C"})   # unsure between %3, %4 and %9
    clock[0] = 106.2
    owners.poll()
    owners.close_for_panes(["%3", "%4"])                  # C is still undecided here
    assert closed == [B]
    clock[0] = 112.0
    owners.poll()                                         # C settles as unsure, but %9 is still open
    assert C not in closed
    owners.close_for_panes(["%9"])
    assert closed[-1] == C and A not in closed
    clock[0] = 112.0 + tab_owners.CLOSED_KEEP_S + 1
    pages.append({"id": "D" * 32, "url": "https://d.test/", "title": "D"})
    owners.calls = lambda since: [call("s1", 172, 173, pane="%3")]
    owners.poll()
    clock[0] += 10
    owners.poll()                                         # long after the close: %3 no longer claims pages
    assert "D" * 32 not in closed


def test_owners_poll_keeps_pages_open_at_start_unknown_and_saves(tmp_path):
    pages = [{"id": A, "url": "https://old.test/", "title": "Old"}]
    clock = [100.0]
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages, clock=lambda: clock[0])
    owners.calls = lambda since: [call("s1", 104, 105.5)]
    owners.poll()                                   # first poll: A was already open
    pages.append({"id": B, "url": "https://new.test/", "title": "New"})
    clock[0] = 105.0
    owners.poll()                                   # B shows up during s1's call; the call is logged as ended
    clock[0] = 110.0
    owners.poll()
    by_id = {page["id"]: page for page in owners.snapshot()}
    assert by_id[A]["owner"] is None and by_id[A]["seen"] is None
    assert by_id[B]["owner"] == {"session": "s1", "pane": "%s1"}
    saved = json.loads((tmp_path / "owners.json").read_text())
    assert saved[B]["owner"]["session"] == "s1"
    # A restart keeps the owner of a page that is still open; closed pages are dropped.
    pages.pop(0)
    again = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages, clock=lambda: 120.0)
    again.poll()
    assert [page["id"] for page in again.snapshot()] == [B]
    assert again.snapshot()[0]["owner"]["pane"] == "%s1"


def test_tab_actions_only_touch_open_pages(monkeypatch):
    sent = []
    monkeypatch.setattr(tab_owners, "chrome_command", lambda command, target: sent.append((command, target)))
    monkeypatch.setattr(window_bar.owners, "snapshot", lambda: [{"id": A}, {"id": B}])
    for bad in ({"action": "open", "ids": [A]}, {"action": "close", "ids": []}, {"action": "close", "ids": ["x"]},
                {"action": "activate", "ids": [A, B]}, {"action": "close", "ids": [A + "/../json/new"]}):
        with pytest.raises(ValueError):
            window_bar.chrome_tab_action(bad)
    assert sent == []
    window_bar.chrome_tab_action({"action": "close", "ids": [A, C]})
    assert sent == [("close", A)]


def test_closed_pages_leave_the_list_at_once_not_at_the_next_poll(tmp_path, monkeypatch):
    """"Close all" redraws the menu right after closing: the list it reads must already be without those pages."""
    pages = [{"id": key, "url": f"https://example.com/{key[0]}", "title": key[0]} for key in (A, B, C)]
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages, clock=lambda: 100.0)
    owners.poll()
    sent = []
    monkeypatch.setattr(window_bar, "owners", owners)
    monkeypatch.setattr(tab_owners, "chrome_command", lambda command, target: sent.append((command, target)))
    window_bar.chrome_tab_action({"action": "close", "ids": [A, B]})   # Chrome closes them; no poll yet
    assert sent == [("close", A), ("close", B)]
    assert [page["id"] for page in owners.snapshot()] == [C]
    assert set(json.loads((tmp_path / "owners.json").read_text())) == {C}
    window_bar.chrome_tab_action({"action": "activate", "ids": [C]})
    assert [page["id"] for page in owners.snapshot()] == [C]          # showing a page keeps it listed


def test_a_close_chrome_refuses_keeps_the_page_listed(tmp_path, monkeypatch):
    pages = [{"id": A, "url": "https://example.com/", "title": "A"}]
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages, clock=lambda: 100.0)
    owners.poll()
    monkeypatch.setattr(window_bar, "owners", owners)

    def refuse(command, target):
        raise OSError("Chrome said no")
    monkeypatch.setattr(tab_owners, "chrome_command", refuse)
    with pytest.raises(OSError):
        window_bar.chrome_tab_action({"action": "close", "ids": [A]})   # the server answers 503
    assert [page["id"] for page in owners.snapshot()] == [A]


# --- surer owners: tower-link's own record, and the page that opened a popup ---------------------------------------

@pytest.fixture(autouse=True)
def no_real_chrome(monkeypatch):
    """Owners asks Chrome for openers by default: never reach a real Chrome from the tests."""
    monkeypatch.setattr(tab_owners, "chrome_openers", lambda: {})


def test_read_links_keeps_valid_lines_and_later_ones_win(tmp_path):
    log = tmp_path / "link-owners.jsonl"
    log.write_text("\n".join([
        json.dumps({"id": A, "pane": "%1", "session": "s1"}),
        "not json",
        json.dumps({"id": "bad", "pane": "%2"}),
        json.dumps({"id": B, "pane": ""}),
        json.dumps({"id": A, "pane": "%3", "session": ""}),
    ]))
    assert tab_owners.read_links(log) == {A: {"session": None, "pane": "%3", "link": True}}
    assert tab_owners.read_links(tmp_path / "missing") == {}


def test_tower_link_record_beats_timing_and_arrives_late(tmp_path):
    pages = [{"id": A, "url": "https://claude.ai/artifact/x?via=auto_preview", "title": "Sign in"}]
    clock = [100.0]
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: [], clock=lambda: clock[0])
    owners.calls = lambda since: []
    owners.poll()                                   # service up, no pages yet
    owners.pages = lambda: pages
    clock[0] = 101.0
    owners.poll()
    clock[0] = 110.0
    owners.poll()                                   # no Chrome call ran: timing says "you"
    assert owners.snapshot()[0]["owner"] == "you"
    (tmp_path / "link-owners.jsonl").write_text(json.dumps({"id": A, "pane": "%4", "session": "s4"}) + "\n")
    owners.poll()                                   # tower-link's record wins
    assert owners.snapshot()[0]["owner"] == {"session": "s4", "pane": "%4", "link": True}
    assert json.loads((tmp_path / "owners.json").read_text())[A]["owner"]["pane"] == "%4"


def test_popup_takes_its_openers_owner(tmp_path):
    pages = [{"id": A, "url": "https://app.test/", "title": "App"}]
    clock = [100.0]
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: [], clock=lambda: clock[0],
                               openers=lambda: {B: A})
    owners.calls = lambda since: [call("s1", 100.5, 101.5, pane="%1")]
    owners.poll()
    owners.pages = lambda: pages
    clock[0] = 101.0
    owners.poll()
    clock[0] = 105.0
    owners.poll()                                   # A belongs to s1 by timing
    pages.append({"id": B, "url": "https://accounts.test/signin", "title": "Sign in"})   # popup, no call running
    clock[0] = 200.0
    owners.poll()                                   # takes A's owner at once, no waiting for hooks
    by_id = {page["id"]: page for page in owners.snapshot()}
    assert by_id[B]["owner"] == {"session": "s1", "pane": "%1"}


def test_openers_failing_falls_back_to_timing(tmp_path):
    def broken():
        raise tab_owners.cdp.CDPError("down")
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: [], clock=lambda: 100.0,
                               openers=broken)
    owners.calls = lambda since: []
    owners.poll()
    owners.pages = lambda: [{"id": A, "url": "https://x.test/", "title": "X"}]
    owners.clock = lambda: 101.0
    owners.poll()
    owners.clock = lambda: 110.0
    owners.poll()
    assert owners.snapshot()[0]["owner"] == "you"


def test_chrome_pages_unescapes_titles(monkeypatch):
    """/json/list HTML-escapes titles; chrome_pages() returns them as plain text, and a null title as ""."""
    import io
    body = json.dumps([
        {"id": A, "type": "page", "url": "https://a.test/", "title": "what&#39;s missing (S &amp; S)"},
        {"id": B, "type": "page", "url": "https://b.test/", "title": None},
        {"id": C, "type": "service_worker", "url": "https://c.test/", "title": "worker"},
    ]).encode()
    monkeypatch.setattr(tab_owners.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(body))
    assert tab_owners.chrome_pages() == [
        {"id": A, "url": "https://a.test/", "title": "what's missing (S & S)"},
        {"id": B, "url": "https://b.test/", "title": ""},
    ]


def test_a_tab_closed_outside_the_menu_closes_its_pages(tmp_path):
    pages = []
    clock = [100.0]
    closed = []
    live = [{"%1", "%3"}]
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages,
                               clock=lambda: clock[0], close=closed.append, live_panes=lambda: live[0])
    owners.calls = lambda since: [call("s1", 104, 104.5, pane="%3")]
    owners.poll()
    pages.append({"id": B, "url": "https://b.test/", "title": "B"})   # opened by %3
    clock[0] = 105.0
    owners.poll()
    clock[0] = 110.0
    owners.poll()
    assert closed == []
    live[0] = None                        # tmux can't be asked: nothing counts as gone
    clock[0] = 111.0
    owners.poll()
    assert closed == []
    live[0] = {"%1"}                      # %3's tab went away (the agent exited, `exit`, kill-window)
    clock[0] = 112.0
    owners.poll()
    assert closed == [B]


def test_panes_never_seen_alive_do_not_close_pages(tmp_path):
    """After a reboot the saved owners name pane ids from the last run: they were never seen alive here."""
    pages = [{"id": B, "url": "https://b.test/", "title": "B"}]
    (tmp_path / "owners.json").write_text(json.dumps({B: {"seen": 50.0, "owner": {"session": "s1", "pane": "%3"}}}))
    closed = []
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages,
                               clock=lambda: 100.0, close=closed.append, live_panes=lambda: {"%7"})
    owners.poll()
    owners.poll()
    assert closed == []


# --- rules: cap per session, lifetime ------------------------------------------------------------------------------

def owned(tmp_path, entries, **kw):
    """Owners with saved pages {id: (seen, owner)} already open, so no timing is needed."""
    (tmp_path / "owners.json").write_text(json.dumps({k: {"seen": s, "owner": o} for k, (s, o) in entries.items()}))
    pages = [{"id": k, "url": f"https://{k[:4].lower()}.test/", "title": k[:4]} for k in entries]
    closed = []
    owners = tab_owners.Owners(tmp_path / "owners.json", tower="unused", pages=lambda: pages, close=closed.append,
                               live_panes=lambda: {"%1", "%2"}, **kw)
    owners.calls = lambda since: []
    return owners, pages, closed


def test_each_tab_beyond_the_cap_closes_the_sessions_oldest(tmp_path):
    ids = ["%032X" % i for i in range(1, 10)]
    s1 = {"session": "s1", "pane": "%1"}
    entries = {ids[0]: (10, s1), ids[1]: (30, s1), ids[2]: (20, s1), ids[3]: (40, s1),
               ids[4]: (5, "you"), ids[5]: (6, {"session": "s1", "pane": "%1", "link": True})}
    clock = [100.0]
    owners, pages, closed = owned(tmp_path, entries, clock=lambda: clock[0], cap=3, idle_s=0)
    owners.poll()
    assert closed == []                            # 4 tabs already open at start: nobody is swept mid-task
    pages.append({"id": ids[6], "url": "https://new.test/", "title": "new"})
    owners.calls = lambda since: [call("s1", 101, 101.5, pane="%1")]
    clock[0] = 101.2
    owners.poll()
    clock[0] = 106.0
    owners.poll()                                  # the new tab is s1's: one in, the oldest (seen 10) out
    assert closed == [ids[0]]
    owners.poll()                                  # Chrome hasn't closed it yet: not closed twice, nothing more
    assert closed == [ids[0]]
    assert ids[4] not in closed and ids[5] not in closed     # "you" and the sign-in link are never capped


def test_cap_zero_turns_the_cap_off(tmp_path):
    s1 = {"session": "s1", "pane": "%1"}
    entries = {"%032X" % i: (i, s1) for i in range(1, 6)}
    owners, _, closed = owned(tmp_path, entries, clock=lambda: 100.0, cap=0, idle_s=0)
    owners.poll()
    assert closed == []


def test_tabs_close_when_their_session_ended_or_went_quiet(tmp_path):
    s1, s2, s3 = ({"session": s, "pane": "%1"} for s in ("s1", "s2", "s3"))
    entries = {A: (100, s1), B: (100, s2), C: (100, s3)}
    clock = [200.0]
    owners, _, closed = owned(tmp_path, entries, clock=lambda: clock[0], cap=0, idle_s=3600)
    asked = []

    def sessions(keys, since):
        asked.append((keys, since))
        return {"s1": {"ended": True, "last_chrome": 150}, "s2": {"ended": False, "last_chrome": None}}

    owners.sessions = sessions
    owners.poll()
    assert closed == [A] and asked == [(["s1", "s2", "s3"], 200.0 - 3600)]   # s3 unknown to the tower: kept
    clock[0] = 230.0
    owners.poll()                                  # checked once a minute only
    assert len(asked) == 1
    clock[0] = 100 + 3600 + 61                     # s2 opened its tab at 100 and never used Chrome since
    owners.poll()
    assert B in closed and C not in closed


def test_lifetime_keeps_everything_when_the_tower_does_not_answer(tmp_path):
    owners, _, closed = owned(tmp_path, {A: (1, {"session": "s1", "pane": "%1"})}, clock=lambda: 1e6, cap=0,
                              idle_s=60)
    owners.sessions = lambda keys, since: None
    owners.poll()
    assert closed == []


def test_sessions_state_reports_ended_and_last_chrome_call(conn):
    from agent_tower import browser_calls
    store.ingest_hook(conn, hook("SessionStart", sid="s1"), ts=90)
    nav = dict(tool_name="mcp__chrome-devtools__navigate_page", tool_input={"pageId": 1})
    store.ingest_hook(conn, hook("PreToolUse", sid="s1", tool_use_id="t1", **nav), ts=100)
    store.ingest_hook(conn, hook("PreToolUse", sid="s1", tool_use_id="t2", agent_id="sub",
                                 **dict(nav, tool_input={"pageId": 2})), ts=120)
    store.ingest_hook(conn, hook("PreToolUse", sid="s1", tool_use_id="t3", tool_name="Bash",
                                 tool_input={"command": "ls"}), ts=130)
    store.ingest_hook(conn, hook("SessionStart", sid="s2"), ts=90)
    store.ingest_hook(conn, hook("SessionEnd", sid="s2", reason="clear"), ts=95)
    got = browser_calls.sessions_state(conn, ["s1", "s2", "nope"], since=50)
    assert got == {"s1": {"ended": False, "last_chrome": 120}, "s2": {"ended": True, "last_chrome": None}}
    assert browser_calls.sessions_state(conn, ["s1"], since=125)["s1"]["last_chrome"] is None
