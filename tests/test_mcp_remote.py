"""The Tower's remote MCP (mcp_remote.py): the token, the mode, the tools a chat bot gets, and what it writes into tabs."""
import json
import os
import stat
import time

import pytest
from conftest import hook
from starlette.testclient import TestClient

from agent_tower import drafts, mcp_remote, messages, questions, store, tabs, view

OC = "ses_abc"


@pytest.fixture
def tower(conn, monkeypatch):
    """s1 runs Claude in %5 (tab "planner"), ses_abc OpenCode in %6 ("collections"); workers are only recorded."""
    panes = {"%5": "claude", "%6": "opencode"}
    names = {"%5": "planner", "%6": "collections"}
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=time.time())
    store.ingest_hook(conn, hook("SessionStart", OC), ctx={"tmux_pane": "%6", "opencode": True, "pid": 77}, ts=time.time())
    monkeypatch.setattr(view, "pid_alive", lambda pid: pid != 999999999 if pid else None)
    monkeypatch.setattr(tabs, "agent_in", panes.get)
    monkeypatch.setattr(view, "tmux_window_names", lambda *a: names)
    spawned = []
    monkeypatch.setattr(messages, "_spawn", spawned.append)
    monkeypatch.setattr(questions, "_spawn", lambda *a: spawned.append(a))
    monkeypatch.setattr(drafts, "_spawn", lambda *a: spawned.append(a))
    return spawned


@pytest.fixture
def client(cfg, tower):
    with TestClient(mcp_remote.app(cfg), base_url="http://tower") as c:
        yield c


def token(cfg):
    return mcp_remote.settings(cfg.home)["token"]


def call(client, cfg, tool, args=None, *, who="Claude Desktop", auth=None):
    r = client.post(f"/mcp?client={who}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": tool, "arguments": args or {}}},
                    headers={"Authorization": auth or f"Bearer {token(cfg)}", "Accept": "application/json, text/event-stream"})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def test_only_the_token_gets_in(cfg, client):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    accept = {"Accept": "application/json, text/event-stream"}
    assert client.post("/mcp", json=body, headers=accept).status_code == 401
    assert client.post("/mcp", json=body, headers=accept | {"Authorization": "Bearer atw_wrong"}).status_code == 401
    r = client.post("/mcp", json=body, headers=accept | {"Authorization": f"Bearer {token(cfg)}"})
    assert r.status_code == 200
    assert [t["name"] for t in r.json()["result"]["tools"]] == list(mcp_remote.TOOLS)
    old = token(cfg)
    mcp_remote.rotate(cfg.home)
    assert client.post("/mcp", json=body, headers=accept | {"Authorization": f"Bearer {old}"}).status_code == 401
    assert stat.S_IMODE(os.stat(cfg.home / mcp_remote.SETTINGS_FILE).st_mode) == 0o600


def test_off_refuses_everything_and_read_only_every_action(cfg, client, tower):
    mcp_remote.set_mode(cfg.home, "off")
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": f"Bearer {token(cfg)}", "Accept": "application/json"})
    assert r.status_code == 503
    mcp_remote.set_mode(cfg.home, "read")
    assert [s["name"] for s in call(client, cfg, "sessions")["sessions"]] == ["planner", "collections"]
    out = call(client, cfg, "message", {"to": "planner", "text": "hi"})
    assert out == {"ok": False, "error": "the Tower's MCP is read-only: the user can change that in Tower control → MCP"}
    assert tower == [] and not list(cfg.home.glob("prompts/*"))


def test_a_message_says_it_is_the_chat_bot_and_not_the_user(conn, cfg, client, tower):
    out = call(client, cfg, "message", {"to": "collections", "text": "how far are you?"})
    assert out["ok"] and out["to"] == "collections" and tower == [OC]
    got = []
    messages.deliver(conn, cfg.home, OC, type_text=lambda pane, text, **kw: got.append((pane, text)) or True)
    assert got == [("%6", '[message #1 from "Claude Desktop", the user\'s chat bot over the Tower\'s MCP, not the user; '
                           'answer in your reply, it reads your last message] how far are you?')]
    store.ingest_hook(conn, hook("UserPromptSubmit", OC, prompt=got[0][1]))
    assert store.get_agent(conn, OC)["last_prompt"] is None   # no turn of the user
    sent = call(client, cfg, "recent_messages")["messages"]
    assert [(m["to_name"], m["state"]) for m in sent] == [("collections", "delivered")]


def test_a_failed_message_tells_no_tab(conn, cfg, client, tower):
    call(client, cfg, "message", {"to": "planner", "text": "hi"})
    tower.clear()
    messages.deliver(conn, cfg.home, "s1", type_text=lambda *a, **k: pytest.fail("typed"), spawn=tower.append,
                     timeout=-1)
    assert tower == []   # the chat bot reads it with recent_messages
    assert call(client, cfg, "recent_messages")["messages"][0]["state"] == "failed"


def test_wait_for_reply_returns_the_reply_once_the_turn_ended(conn, cfg, client):
    call(client, cfg, "message", {"to": "planner", "text": "status?"})
    out = call(client, cfg, "wait_for_reply", {"to": "planner", "timeout_s": 1})
    assert out["done"] is False and out["reply"] is None
    now = time.time()
    conn.execute("UPDATE session_messages SET state='delivered', delivered_at=?", (now - 10,))
    store.ingest_hook(conn, hook("Stop", last_assistant_message="All green."), ts=now)
    out = call(client, cfg, "wait_for_reply", {"to": "planner", "timeout_s": 1})
    assert out["done"] is True and out["reply"] == "All green."


def test_questions_and_drafts_wait_on_the_user_and_can_be_answered(conn, cfg, client, tower):
    asked = questions.ask(conn, "s1", [{"title": "Deploy", "question": "Deploy now?",
                                        "options": [{"label": "Yes"}, {"label": "No"}]}])
    drafts.add(conn, OC, [{"title": "Reply to Jo", "to": "DM Jo", "text": "on it"}])
    waiting = call(client, cfg, "waiting_on_me")
    assert [(q["session"], q["id"]) for q in waiting["questions"]] == [("planner", asked["id"])]
    [d] = waiting["drafts"]
    assert d["session"] == "collections"
    assert call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [1]}]})["ok"]
    assert questions.load(conn, asked["id"])["state"] == "answered"
    assert call(client, cfg, "stage_draft", {"id": d["id"]})["ok"]
    assert drafts.load(conn, d["id"])["staged_text"] == "on it"


def test_every_call_is_logged_with_its_client(cfg, client):
    call(client, cfg, "sessions", who="LM%20Studio")
    call(client, cfg, "session", {"to": "nobody"})
    newest, oldest = mcp_remote.calls(cfg.home)
    assert (oldest["client"], oldest["tool"], oldest["ok"]) == ("LM Studio", "sessions", True)
    assert (newest["client"], newest["tool"], newest["ok"]) == ("Claude Desktop", "session", False)
    assert newest["args"] == '{"to": "nobody"}' and "no session 'nobody'" in newest["error"]


@pytest.mark.parametrize("headers, query, name", [
    ({}, "client=Claude%20Desktop", "Claude Desktop"),
    ({"x-tower-client": "Cursor"}, "", "Cursor"),
    ({"user-agent": "node-fetch/1.0 (+x)"}, "", "node-fetch"),
    ({}, "client=%1b%5b31mbad", "[31mbad"),
    ({}, "", "chat bot")])
def test_the_client_names_itself(headers, query, name):
    assert mcp_remote.client_name(headers, query) == name


def test_status_for_tower_control(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("TOWER_STATE", str(tmp_path / "state"))
    st = mcp_remote.status(cfg)
    assert st["mode"] == "act" and st["token"].startswith("atw_") and st["running"] is False
    assert {t["kind"] for t in st["tools"]} == {"read", "act"} and st["path"] == "/mcp"


def test_the_claude_desktop_bundle_runs_the_bridge_with_this_tower(cfg):
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(mcp_remote.bundle(cfg, "https://tower.example.ts.net/mcp")))
    assert {"manifest.json", "server/index.js"} <= set(z.namelist())
    m = json.loads(z.read("manifest.json"))
    assert m["manifest_version"] == "0.3" and m["server"]["type"] == "node"
    assert m["server"]["mcp_config"]["env"] == {"TOWER_URL": "https://tower.example.ts.net/mcp", "TOWER_TOKEN": token(cfg),
                                                "TOWER_CLIENT": "Claude Desktop"}
    assert [t["name"] for t in m["tools"]] == list(mcp_remote.TOOLS) and all(t["description"] for t in m["tools"])
    assert z.read("server/index.js") == mcp_remote.BRIDGE.read_bytes()
