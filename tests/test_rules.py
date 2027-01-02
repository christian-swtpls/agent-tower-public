"""Standing rules (rules.py): scope, expiry, the confirm flow, and what agents are told (hook, agent_get_context,
OpenCode), always with the hard limits."""
import json

import pytest
from conftest import hook
from test_confirm import Phone, set_up
from test_hook_cli import run_hook
from test_mcp_remote import call, client, tower   # noqa: F401  fixtures

from agent_tower import confirm, db, opencode_context, owner_confirm, rules, store


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(owner_confirm, "POLL_S", 0.01)
    monkeypatch.setattr(owner_confirm, "_pending", {})


def windows(names):
    return lambda pane: names.get(pane)


def start(conn, sid="s1", pane="%5"):
    store.ingest_hook(conn, hook("SessionStart", sid), ctx={"tmux_pane": pane})


STAGING = "My go for staging holds; only ask me for prod, real money or real product decisions."


# ---- scope and expiry -------------------------------------------------------------------------------------------

def test_a_rule_reaches_the_sessions_its_scope_names(conn):
    start(conn, "s1", "%5")
    start(conn, "s2", "%6")
    open_now = [{"key": "s1", "name": "Overseer"}, {"key": "s2", "name": "planner"}]
    rules.add(conn, STAGING, by="cli")
    rules.add(conn, "Keep the queue moving", scope="overseer", by="cli", sessions=open_now)
    rules.add(conn, "Only for s2", scope="s2", by="cli", sessions=open_now)
    assert [r["text"] for r in rules.for_session(conn, "s1")] == [STAGING, "Keep the queue moving"]
    assert [r["text"] for r in rules.for_session(conn, "s2")] == [STAGING, "Only for s2"]
    assert rules.for_session(conn, "nobody")[0]["text"] == STAGING
    assert rules.active(conn)[1]["scope_keys"] == '["s1"]'


def test_a_tab_renamed_to_a_rules_scope_later_gets_no_rule(conn):
    start(conn, "s1", "%5")
    start(conn, "s2", "%6")
    rules.add(conn, "Merge when green", scope="overseer", by="cli", sessions=[{"key": "s1", "name": "overseer"}])
    # s2 renames its tab (and its title) to "overseer": it is not the session the rule was set for
    conn.execute("UPDATE agents SET title='overseer' WHERE key='s2'")
    assert rules.for_session(conn, "s2") == [] and len(rules.for_session(conn, "s1")) == 1
    # a subagent of s1 works for it and gets its rules
    conn.execute("INSERT INTO agents(key, kind, session_id, parent_key, started_at, last_activity_at) "
                 "VALUES ('s1/sub', 'subagent', 's1', 's1', 0, 0)")
    assert len(rules.for_session(conn, "s1/sub")) == 1


def test_a_scope_that_names_no_open_tab_is_refused(conn):
    out = rules.add(conn, "x", scope="overseer", by="cli", sessions=[{"key": "s1", "name": "planner"}])
    assert out["ok"] is False and '"planner"' in out["error"] and rules.active(conn) == []
    assert "none is open" in rules.add(conn, "x", scope="overseer", by="cli")["error"]


def test_a_rule_ends_after_its_hours(conn):
    out = rules.add(conn, "Pause the reviews", hours=2, by="cli", now=1000.0)
    assert out["rule"]["expires_at"] == 1000.0 + 7200
    assert [r["id"] for r in rules.active(conn, now=1000.0 + 7199)] == [out["rule"]["id"]]
    assert rules.active(conn, now=1000.0 + 7200) == []
    assert rules.public(rules.load(conn, out["rule"]["id"]))["ended_by"] == "expired"


def test_what_a_rule_may_be(conn):
    assert not rules.add(conn, " ", by="cli")["ok"]
    assert not rules.add(conn, "x" * 601, by="cli")["ok"]
    assert not rules.add(conn, "x", hours=0, by="cli")["ok"]
    for n in range(rules.MAX_ACTIVE):
        rules.add(conn, f"rule {n}", by="cli")
    assert "at most" in rules.add(conn, "one more", by="cli")["error"]


# ---- what agents are told ---------------------------------------------------------------------------------------

def test_the_block_marks_unconfirmed_rules_and_always_has_the_hard_limits(conn):
    one = rules.add(conn, STAGING, by="chat bot Claude")["rule"]
    text = rules.block(rules.active(conn))
    assert f"#{one['id']} UNCONFIRMED" in text and "not the user's go" in text and rules.HARD_LIMITS in text
    rules.confirm(conn, one["id"], "passkey")
    text = rules.block(rules.active(conn))
    assert "UNCONFIRMED" not in text and "the user confirmed it on their phone" in text and rules.HARD_LIMITS in text
    assert rules.HARD_LIMITS in rules.block([]) and "none now" in rules.block([])
    assert "prod" in rules.HARD_LIMITS and "money" in rules.HARD_LIMITS and "permission" in rules.HARD_LIMITS


def test_a_session_is_told_at_its_start_and_again_only_when_the_list_changed(conn):
    start(conn)
    assert rules.for_hook(conn, "s1", start=True) is None   # no rules, never shown: nothing
    one = rules.add(conn, STAGING, by="cli")["rule"]
    assert STAGING in rules.for_hook(conn, "s1")             # new since it last looked
    assert rules.for_hook(conn, "s1") is None                # no repeat on every prompt
    assert STAGING in rules.for_hook(conn, "s1", start=True)  # a new context (/clear, compaction) hears it again
    rules.confirm(conn, one["id"], "passkey")
    assert "confirmed it on their phone" in rules.for_hook(conn, "s1")
    rules.end(conn, one["id"], "cli")
    assert "none now" in rules.for_hook(conn, "s1")
    assert rules.for_hook(conn, "s1") is None and rules.for_hook(conn, "s1", start=True) is None


def test_opencode_is_told_on_every_prompt(conn):
    start(conn)
    one = rules.add(conn, STAGING, by="cli")["rule"]
    assert STAGING in rules.for_hook(conn, "s1", every_prompt=True)
    assert STAGING in rules.for_hook(conn, "s1", every_prompt=True)
    rules.end(conn, one["id"], "cli")
    assert "none now" in rules.for_hook(conn, "s1", every_prompt=True)
    assert "none now" in rules.for_hook(conn, "s1", every_prompt=True)   # its start context may still list it
    assert opencode_context.build(None, None, rules="RULES").endswith("RULES")


def test_the_hook_adds_the_rules_to_the_prompt_once(cfg):
    start = json.dumps({"hook_event_name": "SessionStart", "session_id": "abc", "source": "startup", "cwd": "/tmp"})
    prompt = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "abc", "prompt": "go on", "cwd": "/tmp"})
    assert run_hook(cfg, start, reporting=False).stdout == ""
    conn = db.connect(cfg.db)
    rules.add(conn, STAGING, by="cli")
    out = json.loads(run_hook(cfg, prompt, reporting=False).stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "UserPromptSubmit" and STAGING in out["additionalContext"]
    assert rules.HARD_LIMITS in out["additionalContext"]
    assert run_hook(cfg, prompt, reporting=False).stdout == ""
    again = json.loads(run_hook(cfg, start, reporting=False).stdout)["hookSpecificOutput"]["additionalContext"]
    assert STAGING in again


def test_agent_get_context_has_the_callers_rules(cfg, conn, monkeypatch):
    from agent_tower import mcp_server
    monkeypatch.setattr(mcp_server, "cfg", cfg)
    start(conn)
    rules.add(conn, STAGING, by="cli")
    got = mcp_server.agent_get_context(None, agent_key="s1")["standing_rules"]
    assert [r["state"] for r in got["rules"]] == ["unconfirmed"] and STAGING in got["text"]
    assert got["hard_limits"] == rules.HARD_LIMITS


# ---- over the remote MCP ----------------------------------------------------------------------------------------

def test_the_chat_bot_sets_a_rule_that_stays_unconfirmed_without_a_phone(conn, cfg, client):
    out = call(client, cfg, "rule_set", {"text": STAGING, "scope": "planner"})
    assert out["ok"] and out["rule"]["state"] == "unconfirmed" and "rules confirm" in out["text"]
    assert out["rule"]["set_by"] == "chat bot Claude Desktop"
    [r] = call(client, cfg, "rules", {"scope": "Planner"})["rules"]
    assert r["scope"] == "planner" and call(client, cfg, "rules", {"scope": "other"})["rules"] == []
    assert r["scope_keys"] == ["s1"]
    nobody = call(client, cfg, "rule_set", {"text": STAGING, "scope": "nobody"})
    assert nobody["ok"] is False and '"planner"' in nobody["error"] and '"collections"' in nobody["error"]
    assert rules.confirm(conn, r["id"], "passkey")["rule"]["state"] == "confirmed"
    assert call(client, cfg, "rule_end", {"id": r["id"]})["ok"]
    assert call(client, cfg, "rules")["rules"] == [] and not call(client, cfg, "rule_end", {"id": r["id"]})["ok"]


def test_a_passkey_yes_confirms_a_rule_and_a_no_leaves_it_unconfirmed(conn, cfg, client):
    phone = Phone()
    set_up(cfg.home, phone)
    out = call(client, cfg, "rule_set", {"text": STAGING, "hours": 8})
    rid, rule = out["pending_confirmation"], out["rule"]
    assert confirm.show(cfg.home, rid)["text"] == f"Standing rule #{rule['id']} for all sessions (8 h): {STAGING}"
    assert call(client, cfg, "rules")["rules"][0]["confirmation"]["state"] == "waiting"
    confirm.answer(cfg.home, rid, phone.sign(confirm.show(cfg.home, rid)))
    owner_confirm._pending[rid]["thread"].join(5)
    assert rules.public(rules.load(conn, rule["id"]))["state"] == "confirmed"
    assert rules.load(conn, rule["id"])["confirmed_by"] == "passkey"
    second = call(client, cfg, "rule_set", {"text": "Merge when green"})
    confirm.answer(cfg.home, second["pending_confirmation"], {"no": True})
    owner_confirm._pending[second["pending_confirmation"]]["thread"].join(5)
    assert rules.public(rules.load(conn, second["rule"]["id"]))["state"] == "unconfirmed"


def test_read_only_mode_sets_no_rule(conn, cfg, client):
    from agent_tower import mcp_remote
    mcp_remote.set_mode(cfg.home, "read")
    assert call(client, cfg, "rule_set", {"text": STAGING})["ok"] is False
    assert rules.active(conn) == [] and call(client, cfg, "rules")["ok"]


# ---- agent-tower rules confirm ----------------------------------------------------------------------------------

def test_rules_confirm_on_the_command_line_needs_the_passkey(conn, cfg, monkeypatch, capsys):
    r = rules.add(conn, STAGING, by="chat bot Claude")["rule"]
    assert rules.confirm_cli(cfg, conn, r["id"]) == 2   # no phone: a command alone is no yes
    assert rules.load(conn, r["id"])["confirmed_by"] is None
    monkeypatch.setattr(owner_confirm, "accepted", lambda cfg: {"k1": {"credential": "c", "host": "tower"}})
    asked = []

    def no(home, text, accept, send):
        asked.append((text, accept))
        return 1
    assert rules.confirm_cli(cfg, conn, r["id"], ask=no) == 1
    assert rules.load(conn, r["id"])["confirmed_by"] is None
    assert asked == [(f"Standing rule #{r['id']} for all sessions: {STAGING}", ["k1"])]
    assert rules.confirm_cli(cfg, conn, r["id"], ask=lambda *a: 0) == 0
    assert rules.load(conn, r["id"])["confirmed_by"].startswith("passkey")
