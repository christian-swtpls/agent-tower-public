"""Message drafts (drafts.py): putting drafts beside the session, Stage typed into it once, the agent's report, the bar."""
import json
import sys
from http import HTTPStatus
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import cli, drafts, store, tabs, view

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402

from test_browser import post  # noqa: E402

JASON = {"title": "Reply to Jason", "to": "DM Jason Bryant", "text": "sounds good - ship it tomorrow",
         "slack_channel_id": "D0123ABCD"}
THREAD = {"title": "Rollout note", "to": "#prod-ai thread", "text": "rolled out…\n- seqrec at 100%\n- no alarms",
          "note": "Check the numbers first", "slack_channel_id": "C0123ABCD", "thread_ts": "1734567890.123456"}


@pytest.fixture
def spawned():
    calls = []
    return calls, lambda *args: calls.append(args)


@pytest.fixture
def pane(conn, monkeypatch):
    """Session s1 runs Claude in pane %5."""
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    state = {"command": "claude"}
    monkeypatch.setattr(tabs, "tmux", lambda *args: state["command"] + "\n" if args[0] == "display" else "")
    return state


def test_drafts_show_newest_first_and_the_tab_offers_them(conn):
    first = drafts.add(conn, "s1", [JASON], now=10)["ids"][0]
    r = drafts.add(conn, "s1", [THREAD, {"to": "DM Ana", "text": "hi"}], now=20)
    assert r["open_drafts"] == 3
    shown = drafts.open_drafts(conn, "s1")
    assert [d["title"] for d in shown] == ["Rollout note", "hi", "Reply to Jason"]   # the first one given on top
    assert shown[-1]["id"] == first and shown[0]["thread_ts"] == "1734567890.123456"
    offer = drafts.by_session(conn)["s1"]
    assert offer["count"] == 3 and offer["ids"] == [d["id"] for d in shown]


def test_an_id_rewrites_that_draft_and_replace_puts_the_others_away(conn):
    old, kept = drafts.add(conn, "s1", [JASON, THREAD], now=10)["ids"]
    drafts.result(conn, kept, False, reason="older draft exists", now=11)
    r = drafts.add(conn, "s1", [{**THREAD, "id": kept, "text": "shorter"}], replace=True, now=12)
    assert r["ids"] == [kept] and drafts.load(conn, old)["state"] == "done"
    d = drafts.load(conn, kept)
    assert (d["text"], d["state"], d["error"]) == ("shorter", "draft", None)
    with pytest.raises(ValueError, match="not open"):
        drafts.add(conn, "s1", [{**JASON, "id": old}])
    with pytest.raises(ValueError, match="not open"):
        drafts.add(conn, "s2", [{**JASON, "id": kept}])   # another session's
    assert drafts.add(conn, "s1", [], replace=True) == {"ok": True, "withdrawn": True}
    assert drafts.by_session(conn) == {}


@pytest.mark.parametrize("bad", [
    "text", [{}], [{"to": "DM x"}], [{"text": "hi"}], [{"to": "DM x", "text": " \n "}],
    [{**JASON, "slack_channel_id": "#general"}], [{**JASON, "thread_ts": "yesterday"}], [{**JASON, "id": "3"}],
    [JASON] * 21])
def test_bad_drafts_are_refused_and_leave_nothing_behind(conn, bad):
    with pytest.raises(ValueError):
        drafts.add(conn, "s1", bad)
    assert drafts.by_session(conn) == {} and not conn.in_transaction


def test_text_keeps_its_lines_but_no_control_characters(conn):
    d = drafts.load(conn, drafts.add(conn, "s1", [{**JASON, "text": "a\x1b[31m  \r\nb\x03\tc  "}])["ids"][0])
    assert d["text"] == "a[31m\nb\tc"


def test_stage_is_taken_once_and_typed_as_one_line(conn, spawned):
    calls, spawn = spawned
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert drafts.stage(conn, draft_id, "sounds good - ship it monday", now=100, spawn=spawn)["ok"]
    assert not drafts.stage(conn, draft_id, "again", now=101, spawn=spawn)["ok"]   # on its way already
    assert calls == [("deliver", str(draft_id))]
    assert drafts.message(drafts.load(conn, draft_id)) == (
        f"[stage draft #{draft_id}] to DM Jason Bryant: sounds good - ship it monday")
    assert drafts.stage(conn, draft_id, "stuck? again", now=100 + drafts.STUCK_S, spawn=spawn)["ok"]


def test_empty_or_put_away_drafts_are_not_staged(conn, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert not drafts.stage(conn, draft_id, "  ", spawn=spawned[1])["ok"]
    assert drafts.done(conn, draft_id)["ok"] and not drafts.done(conn, draft_id)["ok"]
    assert drafts.stage(conn, draft_id, "hi", spawn=spawned[1])["gone"] and spawned[0] == []


def test_long_or_multiline_text_is_read_with_the_cli_instead(conn, spawned, cfg, capsys):
    draft_id = drafts.add(conn, "s1", [THREAD])["ids"][0]
    drafts.stage(conn, draft_id, THREAD["text"] + "\n- edited", spawn=spawned[1])
    typed = drafts.message(drafts.load(conn, draft_id))
    assert "\n" not in typed and f"agent-tower drafts show {draft_id}" in typed and "#prod-ai thread" in typed
    args = type("A", (), {"action": "show", "args": [str(draft_id)], "json": False})
    assert drafts.cli(cfg, args) == 0
    out = capsys.readouterr().out
    assert "thread_ts: 1734567890.123456" in out and out.endswith("exactly):\n" + THREAD["text"] + "\n- edited\n")


def test_a_trailing_semicolon_is_not_eaten_by_tmux(conn, spawned):
    draft_id = drafts.add(conn, "s1", [{**JASON, "text": "ok;"}])["ids"][0]
    drafts.stage(conn, draft_id, "ok;", spawn=spawned[1])
    assert drafts.message(drafts.load(conn, draft_id)).endswith("; ")


def test_delivery_types_into_the_session_and_says_when_it_could_not(conn, pane, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert not drafts.deliver(conn, draft_id, type_text=lambda *a, **k: pytest.fail("not staged yet"))
    drafts.stage(conn, draft_id, "hi jason", spawn=spawned[1])
    typed = []

    def type_text(ok):
        return lambda pane, text, timeout, session: typed.append((pane, text)) or ok
    assert not drafts.deliver(conn, draft_id, type_text=type_text(False), timeout=0)
    d = drafts.load(conn, draft_id)
    assert d["state"] == "failed" and "never idle" in d["error"]
    drafts.stage(conn, draft_id, "hi jason", spawn=spawned[1])
    assert drafts.deliver(conn, draft_id, type_text=type_text(True))
    assert typed[-1] == ("%5", f"[stage draft #{draft_id}] to DM Jason Bryant: hi jason")
    assert drafts.load(conn, draft_id)["state"] == "staging"   # until the agent reports


def test_a_shell_left_after_the_agent_never_gets_the_text(conn, pane, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    drafts.stage(conn, draft_id, "rm -rf /", spawn=spawned[1])
    pane["command"] = "bash"
    assert not drafts.deliver(conn, draft_id, type_text=lambda *a, **k: pytest.fail("typed into a shell"))
    assert drafts.load(conn, draft_id)["error"].startswith("the session is gone")


def test_the_agent_reports_staged_with_a_link_or_failed_with_a_reason(conn, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    drafts.stage(conn, draft_id, "hi", spawn=spawned[1])
    assert not drafts.result(conn, draft_id, False)["ok"]   # a reason is needed
    assert drafts.result(conn, draft_id, False, reason="an older draft exists in this DM")["ok"]
    assert drafts.load(conn, draft_id)["error"] == "an older draft exists in this DM"
    assert not drafts.result(conn, draft_id, True, key="s2")["ok"]   # not that session's draft
    assert drafts.result(conn, draft_id, True, link="https://sweatpals.slack.com/archives/D0123ABCD", key="s1")["ok"]
    d = drafts.load(conn, draft_id)
    assert (d["state"], d["link"], d["error"]) == ("staged", "https://sweatpals.slack.com/archives/D0123ABCD", None)
    drafts.result(conn, draft_id, True, link="javascript:alert(1)")
    assert drafts.load(conn, draft_id)["link"] is None


def test_a_session_without_a_tab_is_told_to_put_it_in_its_reply(conn, pane):
    assert drafts.add_for(conn, "s1", [JASON])["ok"]
    pane["command"] = "node"
    assert "in your reply" in drafts.add_for(conn, "s1", [JASON])["error"]


def test_status_json_and_the_tab_carry_the_drafts(conn, pane, cfg, monkeypatch):
    ids = drafts.add(conn, "s1", [JASON, THREAD])["ids"]
    snap = cli.snapshot(conn, cfg, view.load(conn, cfg))
    assert snap["sessions"][0]["drafts"]["ids"] == sorted(ids, reverse=True)
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ("%5", "%6"), "@2": ("%7",)})
    monkeypatch.setattr(window_bar, "_pane_info", {
        "%5": {"key": "s1", "state": "idle", "open": [], "unread": 0, "drafts": {"count": 1, "ids": [4], "key": "4:draft:1"}},
        "%6": {"key": "s2", "state": "idle", "open": [], "unread": 0, "drafts": {"count": 1, "ids": [9], "key": "9:staged:2"}}})
    assert window_bar.tab_state("s", "@1")["drafts"] == {"count": 2, "ids": [9, 4], "key": "4:draft:1,9:staged:2"}
    assert window_bar.tab_state("s", "@2")["drafts"] is None


def test_endpoint_checks_the_origin_and_passes_only_known_actions(monkeypatch):
    ran = []

    def run(args, **kw):
        ran.append((args[1:], json.loads(kw["input"])))
        return type("R", (), {"stdout": json.dumps({"ok": True, "text": "staging"}), "returncode": 0})
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    body = {"action": "stage", "id": 3, "text": "hi"}
    assert post("/drafts", body, origin="https://evil.example")[0] == HTTPStatus.FORBIDDEN
    for bad in ({"action": "deliver", "id": 3}, {"action": "result", "id": 3}, {"action": "show", "id": 3},
                {"action": "stage", "id": "3", "text": "x"}, {"action": "stage", "id": True, "text": "x"},
                {"action": "stage", "id": 3}, {"action": "done"}):
        assert post("/drafts", bad)[0] == HTTPStatus.BAD_REQUEST
    assert ran == []
    assert post("/drafts", body) == (HTTPStatus.OK, {"ok": True, "text": "staging"})
    assert post("/drafts", {"action": "done", "id": 3})[0] == HTTPStatus.OK
    assert ran == [(["drafts", "stage", "3"], {"text": "hi"}), (["drafts", "done", "3"], {"text": None})]
    assert window_bar.tower_drafts("show", [3, 1])[0] == HTTPStatus.OK
    assert ran[-1][0] == ["drafts", "show", "3", "1", "--json"]
