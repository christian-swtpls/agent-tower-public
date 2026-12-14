import json

from agent_tower import chrome_guard, installer, store
from conftest import hook

PAGES = ("## Pages\n1: Admin (https://staging.test/dashboard)\n4: Mail (https://mail.test/) [selected]\n"
         "7: Login (https://app.test/login) isolatedContext=iso-1\n9: Dup (https://dup.test/)\n")
T = {"admin": "A" * 32, "mail": "B" * 32, "login": "C" * 32, "dup1": "D" * 32, "dup2": "E" * 32}
TARGETS = [{"type": "page", "id": T["admin"], "title": "Admin", "url": "https://staging.test/dashboard"},
           {"type": "page", "id": T["mail"], "title": "Mail", "url": "https://mail.test/"},
           {"type": "page", "id": T["login"], "title": "Login", "url": "https://app.test/login"},
           {"type": "page", "id": T["dup1"], "title": "Dup", "url": "https://dup.test/"},
           {"type": "page", "id": T["dup2"], "title": "Dup", "url": "https://dup.test/"}]
OWNERS = {T["admin"]: {"owner": {"session": "s2", "pane": "%2"}}, T["mail"]: {"owner": "you"},
          T["login"]: {"owner": {"session": "s1", "pane": "%1"}},
          T["dup1"]: {"owner": "you"}, T["dup2"]: {"owner": {"session": "s1", "pane": "%1"}}}


def seed(conn):
    store.ingest_hook(conn, hook("PostToolUse", sid="s1", tool_use_id="t1", tool_name="mcp__chrome-devtools__list_pages",
                                 tool_input={}, tool_response=[{"type": "text", "text": PAGES}]), ts=100)


def ask(conn, tool, page, sid="s1"):
    p = {"tool_name": f"mcp__chrome-devtools__{tool}", "session_id": sid, "tool_input": {"pageId": page}}
    return chrome_guard.decide(p, conn, targets=lambda: TARGETS, owner_map=lambda: OWNERS, now=200)


def test_parse_pages_reads_ids_titles_urls():
    assert chrome_guard.parse_pages(PAGES) == {1: ("Admin", "https://staging.test/dashboard"),
                                              4: ("Mail", "https://mail.test/"), 7: ("Login", "https://app.test/login"),
                                              9: ("Dup", "https://dup.test/")}
    assert chrome_guard.parse_pages("no pages here") == {}
    assert chrome_guard.parse_pages("## Pages\n3: A (b) title (https://x.test/)\n## Other\n5: X (https://y/)") == {
        3: ("A (b) title", "https://x.test/")}


def test_refuses_other_agents_and_user_tabs_allows_own_and_unclear(conn):
    seed(conn)
    assert "another agent" in ask(conn, "navigate_page", 1)
    assert "user's own tab" in ask(conn, "close_page", 4) and "close only" in ask(conn, "close_page", 4)
    assert ask(conn, "navigate_page", 7) is None          # its own tab
    assert ask(conn, "navigate_page", 9) is None          # same title+url, mixed owners: can't tell
    assert ask(conn, "navigate_page", 42) is None         # not in its list
    assert ask(conn, "select_page", 1) is None            # selecting (reading) is not guarded
    assert ask(conn, "navigate_page", 1, sid="s9") is None   # s9 never listed pages


def test_subagents_share_the_sessions_page_list(conn):
    seed(conn)
    p = {"tool_name": "mcp__chrome-devtools__navigate_page", "session_id": "s1", "agent_id": "sub",
         "tool_input": {"pageId": 7}}
    assert chrome_guard.decide(p, conn, targets=lambda: TARGETS, owner_map=lambda: OWNERS, now=200) is None


def test_main_never_fails_and_prints_deny_json(conn, cfg, monkeypatch, capsys):
    seed(conn)
    monkeypatch.setattr(chrome_guard, "chrome_targets", lambda timeout=1.0: TARGETS)
    monkeypatch.setattr(chrome_guard, "owners", lambda: OWNERS)
    monkeypatch.setattr("time.time", lambda: 200.0)
    payload = {"tool_name": "mcp__chrome-devtools__navigate_page", "session_id": "s1", "tool_input": {"pageId": 1}}
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(payload)))
    assert chrome_guard.main() == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "another agent" in out["permissionDecisionReason"]

    def boom(timeout=1.0):
        raise OSError("chrome down")
    monkeypatch.setattr(chrome_guard, "chrome_targets", boom)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(payload)))
    assert chrome_guard.main() == 0 and capsys.readouterr().out == ""


def test_installer_adds_a_synchronous_guard_hook():
    s = installer.add_hooks({}, "/bin/agent-tower")
    guard = [g for g in s["hooks"]["PreToolUse"] if g.get("matcher") == installer.CHROME_GUARD_TOOLS]
    assert len(guard) == 1 and guard[0]["hooks"][0]["command"] == "/bin/agent-tower hook --chrome-guard"
    assert "async" not in guard[0]["hooks"][0]
    assert installer.remove_hooks(s) == {}
