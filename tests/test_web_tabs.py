"""web_tabs.py: OpenCode sessions shown in a web tower (no tmux pane) count as being in a tab."""
import json
import time

import pytest

from agent_tower import hook, store, web_tabs

SES = "ses_d339b9257ffeT6tnQaIz3juqOx"
OTHER = "ses_d33926550ffe33Gu89UIaTPH1U"


@pytest.fixture
def tabs_file(tmp_path, monkeypatch):
    path = tmp_path / "web-tabs.json"
    monkeypatch.setenv("AGENT_TOWER_WEB_TABS", str(path))

    def write(sessions=(SES,), updated=None, page="/apps/47900/"):
        path.write_text(json.dumps({"server": {"url": "http://127.0.0.1:1", "password": "pw"}, "sessions": list(sessions),
                                    "page": page, "updated": time.time() if updated is None else updated}))
    return write


def test_pane_for_a_shown_session(tabs_file):
    tabs_file()
    assert web_tabs.pane_for(SES) == "web:" + SES
    assert web_tabs.pane_for(OTHER) is None
    assert web_tabs.pane_for("not-opencode") is None
    assert web_tabs.pane_for(None) is None
    assert web_tabs.is_web("web:" + SES) and not web_tabs.is_web("%5") and not web_tabs.is_web(None)


def test_no_file_or_a_stale_one_means_no_web_tabs(tabs_file):
    assert web_tabs.pane_for(SES) is None   # no file yet
    tabs_file(updated=time.time() - web_tabs.STALE_S - 5)
    assert web_tabs.pane_for(SES) is None
    assert web_tabs.page_for(SES) is None


def test_page_for_opens_the_tab(tabs_file):
    tabs_file()
    assert web_tabs.page_for(SES) == f"/apps/47900/#tab={SES}"
    assert web_tabs.page_for(OTHER) is None
    tabs_file(page=None)
    assert web_tabs.page_for(SES) is None


def test_send_when_idle_waits_for_the_turn_to_end(tabs_file, monkeypatch):
    tabs_file()
    calls, busy = [], [True, True, False]

    def api(path, body=None, timeout=10):
        calls.append((path, body))
        if path == "/api/session/active":
            return {"data": {SES: {}} if busy.pop(0) else {}}
        return None
    monkeypatch.setattr(web_tabs, "_api", api)
    assert web_tabs.send_when_idle("web:" + SES, "hello", poll=0)
    assert calls[-1] == (f"/api/session/{SES}/prompt", {"text": "hello"})
    assert [p for p, _ in calls].count("/api/session/active") == 3


def test_send_when_idle_gives_up_when_the_tab_is_gone(tabs_file, monkeypatch):
    tabs_file(sessions=())
    monkeypatch.setattr(web_tabs, "_api", lambda *a, **k: pytest.fail("no API call for a closed tab"))
    assert web_tabs.send_when_idle("web:" + SES, "hello", poll=0) is False


def test_answer_permission(tabs_file, monkeypatch):
    tabs_file()
    calls = []

    def api(path, body=None, timeout=10):
        calls.append((path, body))
        return {"data": [{"id": "per_1", "action": "bash: ls"}]} if body is None else None
    monkeypatch.setattr(web_tabs, "_api", api)
    assert web_tabs.answer_permission(SES, allow=False) == "bash: ls"
    assert calls[-1] == (f"/api/session/{SES}/permission/per_1/reply", {"decision": "reject"})
    web_tabs.answer_permission(SES, allow=True)
    assert calls[-1][1] == {"decision": "once"}


def test_answer_permission_with_nothing_open(tabs_file, monkeypatch):
    tabs_file()
    monkeypatch.setattr(web_tabs, "_api", lambda *a, **k: {"data": []})
    assert web_tabs.answer_permission(SES, allow=True) is None


def test_sync_reopens_only_unloaded_sessions_a_web_tab_shows(tabs_file, conn):
    for sid in (SES, OTHER, "ses_gone"):
        store.ensure_agent(conn, sid, sid, 1000.0)
    conn.execute("UPDATE agents SET ended_at=2000, end_reason='unloaded' WHERE key IN (?, ?)", (SES, "ses_gone"))
    conn.execute("UPDATE agents SET ended_at=2000, end_reason='deleted' WHERE key=?", (OTHER,))
    conn.commit()
    tabs_file(sessions=(SES, OTHER))
    assert web_tabs.sync(conn) == [SES]
    rows = {r["key"]: r for r in conn.execute("SELECT key, ended_at, end_reason FROM agents")}
    assert rows[SES]["ended_at"] is None and rows[SES]["end_reason"] is None
    assert rows[OTHER]["end_reason"] == "deleted"        # handed back or deleted: stays ended
    assert rows["ses_gone"]["end_reason"] == "unloaded"  # no web tab shows it


def test_calling_session_from_opencodes_shell(conn, monkeypatch):
    """A web tab's agent runs `agent-tower ...` through OpenCode's shell tool: no pane, but OPENCODE_SESSION_ID."""
    store.ensure_agent(conn, SES, SES, 1000.0)
    conn.commit()
    monkeypatch.setattr(hook, "claude_pid", lambda: None)
    monkeypatch.setenv("OPENCODE_SESSION_ID", SES)
    assert hook.calling_session(conn) == SES
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_unknown")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    assert hook.calling_session(conn) is None
