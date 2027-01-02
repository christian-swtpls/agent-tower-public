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
    monkeypatch.setattr(mcp_remote, "_tmux", FakeTmux({"%5": ("main__v1", "@5", ""),
                                                       "%6": ("main", "@6", "/apps/4100/?session=ses_abc")}))
    return spawned


class FakeTmux:
    """The tmux calls mcp_remote makes, on a few known panes: pane -> (session, window, @web). new-window adds one."""

    def __init__(self, panes, web_after: int = 0):
        self.panes, self.options, self.calls, self.web_after = dict(panes), {}, [], web_after

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "display-message":
            target = args[args.index("-t") + 1]
            if target not in self.panes:
                raise mcp_remote.subprocess.CalledProcessError(1, "tmux")
            session, window, web = self.panes[target]
            return f"{session}\t{window}\t{web}\n" if "#{window_id}" in args[-1] else f"{session}\n"
        if args[0] == "new-window":
            n = len(self.panes) + 20
            self.panes[f"%{n}"] = (args[args.index("-t") + 1].strip("=:"), f"@{n}", "")
            return f"@{n}\t%{n}\n"
        if args[0] == "set-option":
            self.options[(args[3], args[4])] = args[5]
            return ""
        if args[0] == "show-options":
            polls = sum(1 for c in self.calls if c[0] == "show-options")
            return "/apps/4200/?session=ses_new\n" if self.web_after and polls >= self.web_after else ""
        return ""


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
    asked = questions.ask(conn, "s1", [{"title": "Tidy", "question": "Tidy up now?",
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


# ---------------------------------------------------------------- Claude's connectors: OAuth (mcp_oauth.py)

PUBLIC = "https://tower-mcp.example.ts.net"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture
def public(cfg, tower, monkeypatch):
    from agent_tower import push
    pushed = []
    monkeypatch.setattr(push, "notify", lambda conn, home, body, **kw: pushed.append(body) or {"ok": True})
    assert mcp_remote.set_public(cfg.home, PUBLIC + "/mcp")["public_url"] == PUBLIC
    with TestClient(mcp_remote.app(cfg), base_url=PUBLIC) as c:
        yield c, pushed


def sign_in(c, cfg, allow=True):
    """What Claude does: discover, register, send the user to approve, swap the code for tokens."""
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlsplit

    from agent_tower import mcp_oauth
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401 and f'resource_metadata="{PUBLIC}/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"]
    meta = c.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == PUBLIC + "/mcp" and meta["authorization_servers"] == [PUBLIC]
    server = c.get("/.well-known/oauth-authorization-server").json()
    assert server["registration_endpoint"] == PUBLIC + "/register" and "S256" in server["code_challenge_methods_supported"]
    client = c.post("/register", json={"client_name": "Claude", "redirect_uris": [CALLBACK],
                                       "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
                                       "response_types": ["code"]}).json()
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get("/authorize", params={"response_type": "code", "client_id": client["client_id"], "redirect_uri": CALLBACK,
                                    "code_challenge": challenge, "code_challenge_method": "S256", "state": "st8",
                                    "resource": PUBLIC + "/mcp"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith(PUBLIC + "/mcp/approve?id=")
    rid = parse_qs(urlsplit(r.headers["location"]).query)["id"][0]
    assert "Approve in your tower" in c.get("/mcp/approve", params={"id": rid}).text
    waiting = c.get("/mcp/approve/status", params={"id": rid}).json()
    assert waiting["state"] == "pending" and waiting["client"] == "Claude"
    [ask] = mcp_oauth.pending(cfg.home)
    assert ask["code"] == waiting["code"] and ask["id"] == rid
    assert mcp_oauth.decide(cfg.home, rid, allow)["ok"]
    back = c.get("/mcp/approve/status", params={"id": rid}).json()
    query = parse_qs(urlsplit(back["redirect"]).query)
    assert back["redirect"].startswith(CALLBACK) and query["state"] == ["st8"]
    assert c.get("/mcp/approve/status", params={"id": rid}).json()["state"] == "done"   # handed back once
    if not allow:
        return client, query, None
    tokens = c.post("/token", data={"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": CALLBACK,
                                    "client_id": client["client_id"], "code_verifier": verifier})
    assert tokens.status_code == 200, tokens.text
    return client, query, tokens.json()


def test_claude_signs_in_once_the_user_approves_its_code(cfg, public):
    c, pushed = public
    client, query, tokens = sign_in(c, cfg)
    assert len(pushed) == 1 and "Claude wants to use your tower, code" in pushed[0]
    auth = {"Authorization": f"Bearer {tokens['access_token']}", "Accept": "application/json, text/event-stream"}
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sessions", "arguments": {}}},
               headers=auth)
    assert r.status_code == 200 and json.loads(r.json()["result"]["content"][0]["text"])["ok"]
    assert mcp_remote.calls(cfg.home)[0]["client"] == "Claude"
    # the code works once
    again = c.post("/token", data={"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": CALLBACK,
                                   "client_id": client["client_id"], "code_verifier": "v" * 64})
    assert again.status_code == 400
    # refresh: new tokens, the old refresh token is spent
    fresh = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                                   "client_id": client["client_id"]})
    assert fresh.status_code == 200 and fresh.json()["refresh_token"] != tokens["refresh_token"]
    assert c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                                  "client_id": client["client_id"]}).status_code == 400
    # the laptop token still works on the same endpoint
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                  headers=auth | {"Authorization": f"Bearer {token(cfg)}"}).status_code == 200
    # revoking the connection stops its tokens at once
    from agent_tower import mcp_oauth
    [grant] = mcp_oauth.grants(cfg.home)
    assert grant["client"] == "Claude" and mcp_oauth.revoke(cfg.home, grant["id"])["ok"]
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                  headers=auth | {"Authorization": f"Bearer {fresh.json()['access_token']}"}).status_code == 401


def test_a_denied_sign_in_gets_no_code(cfg, public):
    c, _ = public
    _, query, _ = sign_in(c, cfg, allow=False)
    assert query["error"] == ["access_denied"] and "code" not in query


def test_only_claudes_callback_may_register(cfg, public):
    c, _ = public
    r = c.post("/register", json={"client_name": "x", "redirect_uris": ["https://evil.example/cb"],
                                  "token_endpoint_auth_method": "none"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"


# ---------------------------------------------------------------- Tailscale as the sign-in (tailnet_visitor)

ME = "me@example.com"
TAILNET = {"Tailscale-User-Login": ME, "Tailscale-User-Name": "Me Myself", "X-Forwarded-For": "127.0.0.1"}


def start_sign_in(c):
    """Claude's half up to the browser landing on /mcp/approve; returns (client, verifier, request id)."""
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlsplit
    client = c.post("/register", json={"client_name": "Claude", "redirect_uris": [CALLBACK],
                                       "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
                                       "response_types": ["code"]}).json()
    verifier = "w" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get("/authorize", params={"response_type": "code", "client_id": client["client_id"], "redirect_uri": CALLBACK,
                                    "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1",
                                    "resource": PUBLIC + "/mcp"}, follow_redirects=False)
    return client, verifier, parse_qs(urlsplit(r.headers["location"]).query)["id"][0]


def test_over_the_tailnet_the_user_allows_on_the_page_itself(cfg, public, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from agent_tower import mcp_oauth
    monkeypatch.delenv("TOWER_LOGINS", raising=False)
    c, _ = public
    client, verifier, rid = start_sign_in(c)
    page = c.get("/mcp/approve", params={"id": rid}, headers=TAILNET).text
    assert "Claude wants to use your tower" in page and "Me Myself" in page and 'value="' + rid + '"' in page
    r = c.post("/mcp/approve/decide", data={"id": rid, "allow": "1"}, headers=TAILNET | {"Origin": PUBLIC},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(CALLBACK)
    query = parse_qs(urlsplit(r.headers["location"]).query)
    assert query["state"] == ["s1"]
    tokens = c.post("/token", data={"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": CALLBACK,
                                    "client_id": client["client_id"], "code_verifier": verifier})
    assert tokens.status_code == 200, tokens.text
    [grant] = mcp_oauth.grants(cfg.home)
    assert grant["by"] == ME
    # the answer is given once
    assert c.post("/mcp/approve/decide", data={"id": rid, "allow": "1"}, headers=TAILNET).status_code == 400


def test_deny_on_the_page_sends_claude_access_denied(cfg, public, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    monkeypatch.delenv("TOWER_LOGINS", raising=False)
    c, _ = public
    _, _, rid = start_sign_in(c)
    r = c.post("/mcp/approve/decide", data={"id": rid, "allow": "0"}, headers=TAILNET, follow_redirects=False)
    assert r.status_code == 303 and parse_qs(urlsplit(r.headers["location"]).query)["error"] == ["access_denied"]


@pytest.mark.parametrize("headers", [
    {},                                                                   # no Tailscale at all
    TAILNET | {"Tailscale-Funnel-Request": "?1"},                         # from the internet, through Funnel
    {k: v for k, v in TAILNET.items() if k != "X-Forwarded-For"},         # not through the local proxy
    TAILNET | {"X-Forwarded-For": "172.17.0.1"},                          # a published port / the host's proxy
    TAILNET | {"Tailscale-User-Login": "someone@else.com"},               # not in TOWER_LOGINS
])
def test_anyone_else_gets_the_code_page_and_cannot_decide(cfg, public, monkeypatch, headers):
    from agent_tower import mcp_oauth
    monkeypatch.setenv("TOWER_LOGINS", f"{ME}, other@example.com")
    c, _ = public
    _, _, rid = start_sign_in(c)
    page = c.get("/mcp/approve", params={"id": rid}, headers=headers).text
    assert "Approve in your tower" in page and "approve/decide" not in page
    assert c.post("/mcp/approve/decide", data={"id": rid, "allow": "1"}, headers=headers).status_code == 403
    assert mcp_oauth.request(cfg.home, rid) is not None   # still waiting: nothing was decided


def test_a_form_posted_from_another_site_is_refused(cfg, public, monkeypatch):
    monkeypatch.delenv("TOWER_LOGINS", raising=False)
    c, _ = public
    _, _, rid = start_sign_in(c)
    r = c.post("/mcp/approve/decide", data={"id": rid, "allow": "1"}, headers=TAILNET | {"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = c.post("/mcp/approve/decide", data={"id": rid, "allow": "1"},
               headers=TAILNET | {"Origin": "null", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


def test_chrome_posting_origin_null_from_the_page_itself_is_fine(cfg, public, monkeypatch):
    """What Chrome sent on a real phone when the page had Referrer-Policy: no-referrer."""
    monkeypatch.delenv("TOWER_LOGINS", raising=False)
    c, _ = public
    _, _, rid = start_sign_in(c)
    page = c.get("/mcp/approve", params={"id": rid}, headers=TAILNET)
    assert page.headers["referrer-policy"] == "same-origin"
    r = c.post("/mcp/approve/decide", data={"id": rid, "allow": "1"},
               headers=TAILNET | {"Origin": "null", "Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(CALLBACK)


def test_tower_control_gets_the_add_to_claude_link_and_its_qr(cfg, public):
    from urllib.parse import parse_qs, urlsplit
    st = mcp_remote.status(cfg)
    q = parse_qs(urlsplit(st["add_link"]).query)
    assert st["add_link"].startswith("https://claude.ai/customize/connectors?")
    assert q == {"modal": ["add-custom-connector"], "connectorName": ["Agent Tower"], "connectorUrl": [PUBLIC + "/mcp"]}
    assert st["add_qr"].startswith("<svg")


def test_the_public_address_is_an_https_origin(cfg):
    assert mcp_remote.set_public(cfg.home, "http://x.ts.net")["ok"] is False
    assert mcp_remote.set_public(cfg.home, "https://x.ts.net:8443")["ok"] is False
    assert mcp_remote.set_public(cfg.home, "https://tower-mcp.example.ts.net/mcp")["connector_url"] == PUBLIC + "/mcp"
    assert mcp_remote.set_public(cfg.home, "")["public_url"] == ""


def test_sessions_say_which_tower_answered_and_where_each_tab_is(cfg, client, tower):
    mcp_remote.set_public(cfg.home, "https://tower-mcp.example.ts.net")
    out = call(client, cfg, "sessions")
    assert out["tower"] == {"hostname": mcp_remote.socket.gethostname(),
                            "public_url": "https://tower-mcp.example.ts.net", "start_page": "terminal"}
    by = {s["name"]: s for s in out["sessions"]}
    # A browser view (main__v1) is the base session's; an OpenCode tab's link is its own page
    assert by["planner"]["link"] == "/?arg=main#window=@5"
    assert by["collections"]["link"] == "/apps/4100/?session=ses_abc" and by["collections"]["visible"] is True
    one = call(client, cfg, "session", {"to": "planner"})
    assert one["visible"] is True and one["tower"]["hostname"] == out["tower"]["hostname"]


def test_a_session_without_a_window_the_page_lists_is_not_visible(cfg, client, tower):
    mcp_remote._tmux.panes["%5"] = ("_patrols", "@5", "")
    del mcp_remote._tmux.panes["%6"]
    by = {s["name"]: s for s in call(client, cfg, "sessions")["sessions"]}
    assert by["planner"]["visible"] is False and "_patrols" in by["planner"]["reason"]
    assert (by["collections"]["visible"], by["collections"]["reason"]) == (False, "it has no tmux window (no tab to open)")


def test_new_tab_opens_a_marked_window_in_the_towers_session_and_links_it(cfg, tower, monkeypatch):
    monkeypatch.delenv("TOWER_SESSION", raising=False)
    monkeypatch.setenv("TMUX_PANE", "%5")   # the home pane, seen through a browser view
    fake = mcp_remote._tmux
    out = mcp_remote._new_tab(cfg, "look at the board", "claude", str(cfg.home), "board check", None, wait=0)
    assert out["ok"] and out["session_tmux"] == "main" and out["visible"] is True
    new = [c for c in fake.calls if c[0] == "new-window"][0]
    assert new[new.index("-t") + 1] == "=main:" and "-d" in new
    window = out["window"]
    assert fake.options[(window, mcp_remote.MARK)] == "chat bot"
    assert out["link"] == f"/?arg=main#window={window}"
    typed = [c for c in fake.calls if c[0] == "send-keys" and "-l" in c][0][-1]
    assert typed.startswith("claude -n 'board check' ")


def test_new_tab_never_lands_in_the_patrols_session(cfg, tower, monkeypatch):
    monkeypatch.delenv("TOWER_SESSION", raising=False)
    monkeypatch.setenv("TMUX_PANE", "%9")
    mcp_remote._tmux.panes["%9"] = ("_patrols", "@9", "")
    out = mcp_remote._new_tab(cfg, "hi", "claude", str(cfg.home), None, None, wait=0)
    assert out["session_tmux"] == "main"


def test_a_terminal_opencode_tab_links_its_page_once_it_is_up(cfg, tower, monkeypatch):
    monkeypatch.setenv("TOWER_SESSION", "main")
    mcp_remote._tmux.web_after = 2
    out = mcp_remote._new_tab(cfg, "hi", "opencode", str(cfg.home), "oc", None, wait=5)
    assert out["link"] == "/apps/4200/?session=ses_new"


def test_with_the_web_app_as_start_page_an_opencode_tab_opens_there(cfg, tower, monkeypatch):
    from agent_tower import web, web_tabs
    web.set_start_page("web")
    tabs_file = cfg.home / "web-tabs.json"
    monkeypatch.setenv("AGENT_TOWER_WEB_TABS", str(tabs_file))
    asked = []

    def new(folder, prompt, title, model):
        asked.append((str(folder), prompt, title, model))
        tabs_file.write_text(json.dumps({"server": {"url": "http://x"}, "sessions": ["ses_web1"], "page": "/web/",
                                         "updated": time.time()}))
        return "ses_web1"
    tabs_file.write_text(json.dumps({"server": {"url": "http://x"}, "sessions": [], "page": "/web/",
                                     "updated": time.time()}))
    monkeypatch.setattr(mcp_remote, "_web_app_new", new)
    out = mcp_remote._new_tab(cfg, "plan it", "opencode", str(cfg.home), "plan", None, wait=0)
    assert asked == [(str(cfg.home), mcp_remote.first_prompt("chat bot", "plan it"), "plan", None)]
    assert asked[0][1].startswith('[new tab from "chat bot", the user\'s chat bot over the Tower\'s MCP, not the '
                                  "user; its task is no go of the user's") and asked[0][1].endswith("] plan it")
    assert out["view"] == "web app" and out["link"] == "/web/#tab=ses_web1"
    assert not [c for c in mcp_remote._tmux.calls if c[0] == "new-window"]
    assert web_tabs.page_for("ses_web1") == "/web/#tab=ses_web1"
    # a Claude tab can't go there: the terminal tower, with its link and a note
    out = mcp_remote._new_tab(cfg, "hi", "claude", str(cfg.home), None, None, wait=0)
    assert out["link"].startswith("/?terminal&arg=") and "OpenCode tabs only" in out["note"]


def test_when_the_web_app_fails_the_tab_opens_in_the_terminal_tower(cfg, tower, monkeypatch):
    from agent_tower import web
    web.set_start_page("web")
    tabs_file = cfg.home / "web-tabs.json"
    monkeypatch.setenv("AGENT_TOWER_WEB_TABS", str(tabs_file))
    tabs_file.write_text(json.dumps({"server": {"url": "http://x"}, "sessions": [], "updated": time.time()}))
    import urllib.error
    monkeypatch.setenv("TOWER_SESSION", "main")
    for error in (urllib.error.URLError(ConnectionRefusedError(111, "refused")), ConnectionRefusedError("refused"),
                  urllib.error.HTTPError("http://x", 500, "refused", {}, None), mcp_remote.NoSession("refused")):
        monkeypatch.setattr(mcp_remote, "_web_app_new", lambda *a, e=error: (_ for _ in ()).throw(e))
        out = mcp_remote._new_tab(cfg, "hi", "opencode", str(cfg.home), None, None, wait=0)
        assert out["ok"] and out["window"] and "refused" in out["note"], error


def test_a_slow_web_app_gets_no_second_tab_in_the_terminal(cfg, tower, monkeypatch):
    import socket
    import urllib.error
    from agent_tower import web
    web.set_start_page("web")
    tabs_file = cfg.home / "web-tabs.json"
    monkeypatch.setenv("AGENT_TOWER_WEB_TABS", str(tabs_file))
    tabs_file.write_text(json.dumps({"server": {"url": "http://x"}, "sessions": [], "updated": time.time()}))
    for error in (TimeoutError("timed out"), socket.timeout("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
        monkeypatch.setattr(mcp_remote, "_web_app_new", lambda *a, e=error: (_ for _ in ()).throw(e))
        out = mcp_remote._new_tab(cfg, "hi", "opencode", str(cfg.home), None, None, wait=0)
        assert out["ok"] and "it may still open: check sessions" in out["note"] and "window" not in out
    assert not [c for c in mcp_remote._tmux.calls if c[0] == "new-window"]


def test_a_terminal_tabs_first_prompt_says_it_came_from_the_chat_bot(cfg, tower, monkeypatch):
    monkeypatch.setenv("TOWER_SESSION", "main")
    mcp_remote._new_tab(cfg, "look at the board", "claude", str(cfg.home), "board", None, wait=0)
    from agent_tower import cron
    [path] = (cfg.home / cron.PROMPTS_DIR).glob("mcp-remote-*.txt")
    assert path.read_text() == mcp_remote.first_prompt("chat bot", "look at the board")


# ---------------------------------------------------------------- changes: what happened since a cursor


def kinds(out):
    return [(x.get("session") or x.get("patrol"), x["kind"]) for x in out["changes"]]


def test_changes_round_trip_and_an_empty_result(conn, cfg, client):
    first = call(client, cfg, "changes")
    assert first["ok"] and first["cursor"].startswith("c1.") and "note" not in first
    assert ("planner", "session_started") in kinds(first)   # the fixture's sessions started in the last 15 min
    again = call(client, cfg, "changes", {"since": first["cursor"]})
    assert again["changes"] == [] and "more" not in again
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Deployed to test3.\nAll green."))
    out = call(client, cfg, "changes", {"since": again["cursor"]})
    [turn] = out["changes"]
    assert (turn["session"], turn["key"], turn["kind"], turn["text"]) == ("planner", "s1", "turn_ended",
                                                                          "Deployed to test3. All green.")
    assert call(client, cfg, "changes", {"since": out["cursor"]})["changes"] == []


def test_changes_takes_a_garbled_cursor_as_none_and_says_so(cfg, client):
    for bad in ("nonsense", "c1.!!!", "c1.e30", mcp_remote._encode({"e": "x"})):
        out = call(client, cfg, "changes", {"since": bad})
        assert out["ok"] and "not understood" in out["note"] and out["cursor"].startswith("c1.")


def test_changes_covers_every_kind(conn, cfg, client, monkeypatch):
    from agent_tower import cron
    now = time.time()
    state = {"inbox": {"focusons": [{"id": "t1", "what": "Reply to Jo", "state": "open", "raised_at": now - 5000,
                                     "at": now - 5000}]}}
    monkeypatch.setattr(cron, "read_state", lambda home: state)
    start = call(client, cfg, "changes")["cursor"]
    # hook events
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Which box?"), ts=now + 1)
    store.ingest_hook(conn, hook("PermissionRequest", OC, tool_name="Bash", tool_input={"command": "rm -rf x"}),
                      ctx={"opencode": True, "pid": 77, "tmux_pane": "%6"}, ts=now + 2)
    store.ingest_hook(conn, hook("Notification", OC, notification_type="permission_prompt",
                                 message="Claude needs your permission to use Bash"),
                      ctx={"opencode": True, "pid": 77, "tmux_pane": "%6"}, ts=now + 3)   # the same prompt: one entry
    store.add_blocker(conn, "s1", "needs the staging key", ts=now + 4)
    store.resume(conn, "s1", "got it", ts=now + 5)
    store.ingest_hook(conn, hook("SessionStart", "s9", source="startup"), ts=now + 6)
    store.ingest_hook(conn, hook("SessionEnd", "s9", reason="prompt_input_exit"), ts=now + 7)
    store.ingest_hook(conn, hook("SessionStart", "s1", source="compact"), ts=now + 7.5)   # no new session
    # questions, drafts, messages
    q = questions.ask(conn, "s1", [{"title": "Box", "question": "Which box?", "options": [{"label": "test3"}]}])
    drafts.add(conn, OC, [{"title": "Reply to Jo", "to": "DM Jo", "text": "on it"}])
    call(client, cfg, "message", {"to": "planner", "text": "hi"})
    call(client, cfg, "message", {"to": "collections", "text": "hi"})
    call(client, cfg, "message", {"to": "planner", "text": "hi"}, who="Cursor")   # another client's: not listed
    mid = call(client, cfg, "changes", {"since": start})
    got = kinds(mid)
    for want in [("planner", "turn_ended"), ("collections", "permission_prompt"), ("planner", "blocked"),
                 ("planner", "unblocked"), ("s9", "session_started"), ("s9", "session_ended"),
                 ("planner", "question_opened"), ("collections", "draft_opened")]:
        assert want in got, (want, got)
    assert got.count(("collections", "permission_prompt")) == 1 and ("planner", "session_started") not in got
    assert not any(k.startswith("message_") or k == "patrol_focuson" for _, k in got)   # still queued; an old focuson
    assert mid["changes"] == sorted(mid["changes"], key=lambda x: -x["at"])   # newest first
    # later: an answer, a delivery, a failure, a reworded focuson
    questions.send(conn, q["id"], [{"picked": [0]}])
    conn.execute("UPDATE session_messages SET state='delivered', delivered_at=? WHERE to_key='s1' AND from_key=?",
                 (time.time(), mcp_remote.sender_key("Claude Desktop")))
    conn.execute("UPDATE session_messages SET state='failed', error='that session has ended' WHERE to_key=?", (OC,))
    state["inbox"]["focusons"][0]["what"] = "Reply to Jo today"
    out = call(client, cfg, "changes", {"since": mid["cursor"]})
    assert sorted(kinds(out)) == sorted([("planner", "question_answered"), ("planner", "message_delivered"),
                                         ("collections", "message_failed"), ("inbox", "patrol_focuson")])
    fail = next(x for x in out["changes"] if x["kind"] == "message_failed")
    assert "that session has ended" in fail["text"] and fail["id"]
    assert call(client, cfg, "changes", {"since": out["cursor"]})["changes"] == []


def test_changes_keeps_an_answer_and_a_delivery_that_committed_late(conn, cfg, client):
    q = questions.ask(conn, "s1", [{"title": "Box", "question": "Which box?", "options": [{"label": "test3"}]}])
    call(client, cfg, "message", {"to": "planner", "text": "hi"})
    before = time.time() - 2   # the writers took their time before the cursor was made ...
    cur = call(client, cfg, "changes")["cursor"]
    # ... and committed after it
    conn.execute("UPDATE question_sets SET state='answered', answers='[]', answered_at=? WHERE id=?", (before, q["id"]))
    conn.execute("UPDATE session_messages SET state='delivered', delivered_at=?", (before,))
    out = call(client, cfg, "changes", {"since": cur})
    assert sorted(kinds(out)) == [("planner", "message_delivered"), ("planner", "question_answered")]
    assert call(client, cfg, "changes", {"since": out["cursor"]})["changes"] == []


def test_changes_stays_small(conn, cfg, client):
    start = call(client, cfg, "changes")["cursor"]
    for i in range(70):
        store.ingest_hook(conn, hook("Stop", last_assistant_message=f"turn {i} " + "x" * 500), ts=time.time() + i)
    out = call(client, cfg, "changes", {"since": start})
    assert len(out["changes"]) == mcp_remote.CHANGES_MAX and out["more"] is True
    assert out["changes"][0]["text"].startswith("turn 69") and all(len(x["text"]) <= mcp_remote.CHANGE_CLIP
                                                                   for x in out["changes"])


def test_changes_is_quick_on_a_busy_tower(conn, cfg, tower):
    now = time.time()
    for n in range(20):
        for i in range(500):
            store.insert_event(conn, ts=now - 3600 + i, agent=f"s{n}", session_id=f"s{n}", event_type="PreToolUse",
                               source="hook", summary="Bash: ls", payload={})
    cur = mcp_remote._changes(conn, cfg, None, "Claude Desktop")["cursor"]
    for n in range(20):
        store.ingest_hook(conn, hook("Stop", f"s{n}", last_assistant_message="done"))
    started = time.perf_counter()
    out = mcp_remote._changes(conn, cfg, cur, "Claude Desktop")
    assert len(out["changes"]) == 20 and time.perf_counter() - started < 0.2


class Pushes:
    """Records what would have gone to the push service (one subscribed device)."""
    def __init__(self, conn):
        from agent_tower import push
        from test_push import browser
        push.subscribe(conn, browser()[2])
        self.sent = []

    def __call__(self, endpoint, body, headers):
        self.sent.append(body)
        return 201


@pytest.fixture
def pushes(conn, monkeypatch):
    from agent_tower import push
    monkeypatch.setattr(push, "tab_of", lambda c, k: {"name": {"s1": "planner", OC: "collections"}.get(k, k)})
    logged = []
    monkeypatch.setattr(push, "notify", lambda *a, **kw: logged.append((a[2], kw)) or {"ok": True, "sent": 1})
    spawned = []
    monkeypatch.setattr(push, "spawn", lambda *a: spawned.append(a))
    return logged, spawned


def test_notify_on_reply_pushes_once_for_the_turn_that_took_the_message(conn, cfg, client, pushes):
    from agent_tower import push
    logged, spawned = pushes
    out = call(client, cfg, "message", {"to": "planner", "text": "deploy?", "notify_on": ["reply"]})
    assert out["ok"] and [(w["on"], w["by"]) for w in out["watch"]] == [("reply", "Claude Desktop")]
    assert [w["on"] for w in call(client, cfg, "session", {"to": "planner"})["watches"]] == ["reply"]
    assert [(w["session"], w["on"]) for w in call(client, cfg, "waiting_on_me")["watches"]] == [("planner", "reply")]
    # the turn that was running when the message came ends first: not the one that took it
    t = time.time()
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Earlier work done."), ts=t)
    push.after_hook(conn, "s1", "Stop", {}, t)
    assert spawned == [("watch", "s1", "done", repr(t), "5.0")]
    assert push.check_watch(conn, cfg.home, "s1", "done", t, now=t + 5)["reason"] == "no done watch due"
    # it takes the message, and that turn ends: one push, titled with the client's name
    conn.execute("UPDATE session_messages SET state='delivered', delivered_at=?", (t + 2,))
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="[message #1 …] deploy?"), ts=t + 3)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Deployed to staging.\nAll green."), ts=t + 30)
    assert push.check_watch(conn, cfg.home, "s1", "done", t + 30, now=t + 35)["ok"]
    assert logged == [("planner replied: Deployed to staging.",
                       {"title": "Claude Desktop", "session_key": "s1", "kind": "done", "post": push._post,
                        "now": t + 35})]
    # later turns: nothing, and the watch is gone
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="more"), ts=t + 40)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Again."), ts=t + 60)
    assert not push.check_watch(conn, cfg.home, "s1", "done", t + 60, now=t + 65)["ok"]
    assert len(logged) == 1 and push.watches(conn) == []
    assert "watches" not in call(client, cfg, "session", {"to": "planner"})


def test_watch_without_a_message_expires_and_can_be_removed(conn, cfg, client, pushes):
    from agent_tower import push
    logged, spawned = pushes
    out = call(client, cfg, "watch", {"to": "collections", "on": ["reply", "blocked"], "hours": 1})
    assert out["ok"] and {w["on"] for w in out["watch"]} == {"reply", "blocked"}
    assert call(client, cfg, "watch", {"to": "collections", "on": ["nope"]})["ok"] is False
    assert call(client, cfg, "message", {"to": "planner", "text": "x", "notify_on": ["later"]})["ok"] is False
    # a blocker fires at once, from a detached worker
    push.after_report(conn, OC, "blocked", "Blocked: needs the staging key")
    assert spawned == [("watch-fire", OC, "blocked", "Blocked: needs the staging key")]
    assert push.fire_watches(conn, cfg.home, OC, "blocked", "Blocked: needs the staging key")["ok"]
    assert logged[-1][0] == "collections: Blocked: needs the staging key"
    # an hour later the reply watch is gone by itself
    later = time.time() + 3601
    assert push.watches(conn, OC, now=later) == []
    assert push.fire_watches(conn, cfg.home, OC, "done", now=later)["ok"] is False
    call(client, cfg, "watch", {"to": "collections", "on": ["reply"]})
    assert call(client, cfg, "watch", {"to": "collections", "on": []})["watch"] == []


def test_a_question_watch_takes_the_place_of_the_usual_question_push(conn, cfg, client, pushes):
    from agent_tower import push
    logged, _ = pushes
    call(client, cfg, "watch", {"to": "planner", "on": ["question"]})
    questions.ask(conn, "s1", [{"title": "Deploy", "question": "Deploy now?"}])
    push.question_push(conn, cfg.home, "s1", "1 question for you · Deploy now?")
    push.question_push(conn, cfg.home, "s1", "1 question for you · Deploy now?")
    [(body, watched), (again, usual)] = logged
    assert body == "planner asks 1 question for you · Deploy now?"
    assert (watched["title"], watched["kind"], watched["panel"], watched["actions"]) == (
        "Claude Desktop", "question", "questions", [])
    assert again == "1 question for you · Deploy now?" and "title" not in usual   # used up: the usual push again


def test_a_muted_session_gets_no_watch_push_and_the_watch_is_used_up(conn, cfg, tower):
    from agent_tower import push
    svc = Pushes(conn)
    t = time.time()
    push.set_watch(conn, "s1", ["reply"], "Claude Desktop", now=t)
    conn.execute("INSERT INTO push_mutes(session_key, until) VALUES ('s1', ?)", (t + 3600,))
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Done."), ts=t + 1)
    out = push.check_watch(conn, cfg.home, "s1", "done", t + 1, post=svc, now=t + 6)
    assert "muted" in out["results"][0]["reason"] and svc.sent == []
    assert push.watches(conn, now=t + 6) == []
    # the limits hold too: a second watch within the minute of a push to the same session and kind is skipped
    conn.execute("DELETE FROM push_mutes")
    push.set_watch(conn, "s1", ["reply"], "Claude Desktop", now=t)
    assert push.fire_watches(conn, cfg.home, "s1", "done", post=svc, now=t + 10)["ok"]
    push.set_watch(conn, "s1", ["reply"], "Cursor", now=t)
    assert "less than 60s" in push.fire_watches(conn, cfg.home, "s1", "done", post=svc,
                                               now=t + 20)["results"][0]["reason"]
    assert len(svc.sent) == 1


@pytest.mark.parametrize("hours", [float("nan"), float("inf"), "soon"])
def test_a_watch_for_no_number_of_hours_lasts_24(conn, tower, hours):
    from agent_tower import push
    [w] = push.set_watch(conn, "s1", ["reply"], "Claude Desktop", hours=hours, now=1000.0)
    assert w["expires_in_h"] == 24.0


# ---------------------------------------------------------------- waits: wait_for_any, the cap, what a session does


def waiting(client, cfg, tool, args):
    """Start a wait in a thread; join() gives its answer and how long it took."""
    import threading
    box = {}

    def run():
        started = time.monotonic()
        box["out"] = call(client, cfg, tool, args)
        box["s"] = time.monotonic() - started
    t = threading.Thread(target=run)
    t.start()
    time.sleep(.4)   # the wait has taken its cursor
    return lambda: (t.join(10), box)[1]


@pytest.mark.parametrize("value, cap", [(None, 300), (600, 600), (5, 30), (5000, 900), ("x", 300)])
def test_the_wait_cap_is_a_setting_within_bounds(cfg, value, cap):
    data = mcp_remote.settings(cfg.home)
    if value is not None:
        data["wait_limit_s"] = value
    mcp_remote._write(cfg.home / mcp_remote.SETTINGS_FILE, data)
    assert mcp_remote.wait_limit(cfg.home) == cap


def test_a_wait_that_runs_out_says_what_the_sessions_do(conn, cfg, client):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="run the suite"))
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "npm test -- --watch=false"}))
    store.status_update(conn, "s1", current_task="fix the login test")
    out = call(client, cfg, "wait_for_any", {"to": ["planner"], "timeout_s": 1})
    assert out["done"] is False and out["changes"] == [] and out["cursor"].startswith("c1.")
    [now] = out["now"]
    assert (now["name"], now["status"], now["task"]) == ("planner", "working", "fix the login test")
    assert now["tool"].startswith("Bash: npm test") and now["tool_for_s"] >= 0
    call(client, cfg, "message", {"to": "planner", "text": "status?"})
    late = call(client, cfg, "wait_for_reply", {"to": "planner", "timeout_s": 1})
    assert late["done"] is False and late["now"]["tool"].startswith("Bash: npm test")


def test_the_waits_poll_off_the_event_loop_and_read_no_patrols(conn, cfg, client, monkeypatch):
    import asyncio
    where = []
    real = messages.find

    def find(there, to):
        try:
            asyncio.get_running_loop()
            where.append("event loop")
        except RuntimeError:
            where.append("thread")
        return real(there, to)
    monkeypatch.setattr(messages, "find", find)
    monkeypatch.setattr(mcp_remote, "_open_focusons", lambda *a: pytest.fail("a wait on sessions read the cron state"))
    call(client, cfg, "message", {"to": "planner", "text": "status?"})
    call(client, cfg, "wait_for_reply", {"to": "planner", "timeout_s": 1})
    call(client, cfg, "wait_for_any", {"to": ["planner"], "timeout_s": 1})
    assert where and set(where) == {"thread"}


def test_wait_for_any_needs_sessions(cfg, client):
    out = call(client, cfg, "wait_for_any", {"timeout_s": 1})
    assert out["ok"] is False and "name the sessions" in out["error"]
    assert "no session 'nobody'" in call(client, cfg, "wait_for_any", {"to": ["nobody"], "timeout_s": 1})["error"]


def test_a_stop_ends_the_wait_within_a_poll(conn, cfg, client, monkeypatch):
    monkeypatch.setattr(mcp_remote, "POLL_S", .2)
    store.ingest_hook(conn, hook("Stop", OC, last_assistant_message="old turn"),
                      ctx={"opencode": True, "pid": 77, "tmux_pane": "%6"})   # before the wait: not counted
    done = waiting(client, cfg, "wait_for_any", {"to": ["planner", "collections"], "timeout_s": 20})
    stopped = time.monotonic()
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Tests pass."))
    box = done()
    out = box["out"]
    assert out["done"] is True and [(x["session"], x["kind"], x["text"]) for x in out["changes"]] == [
        ("planner", "turn_ended", "Tests pass.")]
    assert time.monotonic() - stopped < 2
    assert call(client, cfg, "changes", {"since": out["cursor"]})["changes"] == []   # the cursor goes on


def test_a_question_ends_a_wait_on_the_sessions_written_to(conn, cfg, client, monkeypatch):
    monkeypatch.setattr(mcp_remote, "POLL_S", .2)
    call(client, cfg, "message", {"to": "collections", "text": "which box?"})
    done = waiting(client, cfg, "wait_for_any", {"timeout_s": 20})
    store.ingest_hook(conn, hook("Stop", last_assistant_message="not watched"))   # planner: not written to
    questions.ask(conn, OC, [{"title": "Box", "question": "test3 or test4?", "options": [{"label": "test3"}]}])
    out = done()["out"]
    assert out["done"] is True and [(x["session"], x["kind"]) for x in out["changes"]] == [
        ("collections", "question_opened")]


def test_a_failed_message_ends_the_wait(conn, cfg, client, tower, monkeypatch):
    monkeypatch.setattr(mcp_remote, "POLL_S", .2)
    call(client, cfg, "message", {"to": "planner", "text": "hi"})
    done = waiting(client, cfg, "wait_for_any", {"to": ["planner"], "timeout_s": 20})
    messages.deliver(conn, cfg.home, "s1", type_text=lambda *a, **k: pytest.fail("typed"), spawn=tower.append,
                     timeout=-1)
    out = done()["out"]
    [x] = out["changes"]
    assert out["done"] is True and x["kind"] == "message_failed" and "was never idle" in x["text"]


def test_the_desktop_bridge_outlasts_the_longest_wait():
    import re
    ms = int(re.search(r"const TIMEOUT_MS = (\d+)", mcp_remote.BRIDGE.read_text())[1])
    assert ms > mcp_remote.WAIT_LIMIT_RANGE[1] * 1000


def test_session_history_is_a_short_timeline_with_a_summary(conn, cfg, client):
    now = time.time()
    store.ingest_hook(conn, hook("UserPromptSubmit", OC, prompt="plan the collections"), ctx={"opencode": True},
                      ts=now - 900)
    store.ingest_hook(conn, hook("Stop", OC, last_assistant_message="Planned.\nDetails below."), ctx={"opencode": True},
                      ts=now - 840)
    out = call(client, cfg, "session_history", {"to": "collections", "since_minutes": 20})
    assert out["ok"] and (out["name"], out["agent"]) == ("collections", "opencode")
    assert [line[6:] for line in out["timeline"]] == [   # the fixture's tab opened before: the last line
        "▶ from the user: plan the collections", "■ turn ended after 1m00s, 0 tools: Planned.", "· idle 14m",
        "session started (startup)"]
    assert "working 1m00s" in out["summary"] and "longest idle 14m" in out["summary"]
    assert call(client, cfg, "session_history", {"to": "nobody"})["ok"] is False


# ---------------------------------------------------------------- patrols (cron.py) written by the chat bot


@pytest.fixture
def patrol_pushes(monkeypatch):
    from agent_tower import push
    sent = []
    monkeypatch.setattr(push, "notify", lambda conn, home, body, **kw: sent.append((body, kw)) or {"ok": True})
    return sent


def test_the_chat_bot_adds_edits_pauses_resumes_and_removes_a_patrol(cfg, client, patrol_pushes):
    from agent_tower import cron
    out = call(client, cfg, "patrol_add", {"name": "overseer watch", "when": "*/5 * * * *",
                                           "prompt": "Check the overseer.\nNudge it if it idles.", "agent": "claude"})
    assert out["ok"] and out["job"]["created_by"] == "Claude Desktop" and out["job"]["mode"] == "open"
    [raw] = cron.read_raw()
    assert raw["created_by"] == "Claude Desktop" and "edited_by" not in raw
    [(body, kw)] = patrol_pushes
    assert body == "Claude Desktop added patrol 'overseer watch', every 5 min: Check the overseer."
    assert kw["force"] and kw["actions"] == [["patrol-pause", "Pause it"]] and json.loads(kw["about"]) == {
        "patrol": "overseer watch"}
    again = call(client, cfg, "patrol_add", {"name": "overseer watch", "when": "0 8 * * *", "prompt": "x"})
    assert not again["ok"] and "patrol_edit" in again["error"]

    out = call(client, cfg, "patrol_edit", {"name": "overseer watch", "when": "*/10 * * * *"}, who="Cursor")
    assert out["ok"] and out["job"]["when"] == "*/10 * * * *" and out["job"]["prompt"].startswith("Check the overseer")
    [raw] = cron.read_raw()
    assert (raw["created_by"], raw["edited_by"]) == ("Claude Desktop", "Cursor")
    assert patrol_pushes[-1][0].startswith("Cursor changed patrol 'overseer watch', every 10 min")
    [listed] = call(client, cfg, "patrols")["patrols"]
    assert (listed["created_by"], listed["edited_by"]) == ("Claude Desktop", "Cursor")

    assert call(client, cfg, "patrol_pause", {"name": "overseer watch"})["paused"] is True
    assert cron.load_jobs()[0][0].paused and cron.read_raw()[0]["paused_by"] == "chat bot Claude Desktop"
    pushes = len(patrol_pushes)
    assert call(client, cfg, "patrol_resume", {"name": "overseer watch"})["paused"] is False
    assert not cron.load_jobs()[0][0].paused and "paused_by" not in cron.read_raw()[0]
    [(body, kw)] = patrol_pushes[pushes:]   # a resume is pushed like an add, with its Pause button
    assert body.startswith("Claude Desktop resumed patrol 'overseer watch'") and kw["actions"] == [["patrol-pause",
                                                                                                    "Pause it"]]
    assert call(client, cfg, "patrol_remove", {"name": "overseer watch"})["ok"]
    assert cron.read_raw() == []
    assert not call(client, cfg, "patrol_edit", {"name": "overseer watch", "prompt": "y"})["ok"]


def test_a_patrol_the_user_paused_stays_paused_for_the_chat_bot(cfg, client, patrol_pushes):
    from agent_tower import cron
    call(client, cfg, "patrol_add", {"name": "watch", "when": "*/10 * * * *", "prompt": "Check it."})
    patrol_pushes.clear()
    assert cron.pause_job("watch")["ok"]   # the user: Tower control, the push's Pause button, the CLI
    out = call(client, cfg, "patrol_resume", {"name": "watch"})
    assert out["ok"] is False and "paused by the user" in out["error"] and cron.load_jobs()[0][0].paused
    # a chat bot's pause on top keeps it the user's; an edit keeps who paused it
    call(client, cfg, "patrol_pause", {"name": "watch"})
    call(client, cfg, "patrol_edit", {"name": "watch", "prompt": "Check it twice."})
    assert cron.read_raw()[0]["paused_by"] == "user"
    assert call(client, cfg, "patrol_resume", {"name": "watch"})["ok"] is False
    assert not any("resumed" in body for body, _ in patrol_pushes)
    assert cron.pause_job("watch", False)["ok"] and not cron.load_jobs()[0][0].paused   # the user resumes it


def test_a_renamed_patrol_keeps_who_wrote_and_paused_it(cfg, client, patrol_pushes, tmp_path):
    from agent_tower import cron
    call(client, cfg, "patrol_add", {"name": "watch", "when": "*/10 * * * *", "prompt": "Check it."})
    call(client, cfg, "patrol_edit", {"name": "watch", "prompt": "Check it."}, who="Cursor")
    call(client, cfg, "patrol_pause", {"name": "watch"})
    assert cron.save_job({"old_name": "watch", "name": "watch 2", "when": "*/10 * * * *", "prompt": "Check it.",
                          "mode": "open", "folder": "~", "paused": True})["ok"]
    [raw] = cron.read_raw()
    assert (raw["name"], raw["created_by"], raw["edited_by"], raw["paused_by"]) == (
        "watch 2", "Claude Desktop", "Cursor", "chat bot Claude Desktop")


@pytest.mark.parametrize("when", ["* * * * *", "*/2 * * * *", "*/7 * * * *", "0,1 9 * * *", "58 * * * *,",
                                  "* * 20 * *", "* * 1 1 *", "* * 29 2 *", "0,59 0,23 * * *"])
def test_a_remote_patrol_runs_at_most_every_5_minutes(cfg, client, patrol_pushes, when):
    from agent_tower import cron
    out = call(client, cfg, "patrol_add", {"name": "busy", "when": when, "prompt": "check"})
    assert out["ok"] is False and cron.read_raw() == [] and patrol_pushes == []


def test_the_5_minute_limit_also_holds_for_edits(cfg, client, patrol_pushes):
    from agent_tower import cron
    cron.add_job("mine", "* * * * *", "the user's own", folder="~")
    out = call(client, cfg, "patrol_edit", {"name": "mine", "prompt": "rewritten"})
    assert not out["ok"] and "5 minutes" in out["error"] and cron.read_raw()[0]["prompt"] == "the user's own"
    assert call(client, cfg, "patrol_add", {"name": "ok", "when": "*/5 8-18 * * 1-5", "prompt": "check"})["ok"]
    assert call(client, cfg, "patrol_add", {"name": "hourly", "when": "0 * * * *", "prompt": "check"})["ok"]


def test_read_mode_refuses_every_patrol_change(cfg, client, patrol_pushes):
    from agent_tower import cron
    cron.add_job("mine", "0 8 * * *", "the user's own", folder="~")
    mcp_remote.set_mode(cfg.home, "read")
    for tool, args in (("patrol_add", {"name": "x", "when": "0 9 * * *", "prompt": "p"}),
                       ("patrol_edit", {"name": "mine", "prompt": "p"}), ("patrol_pause", {"name": "mine"}),
                       ("patrol_resume", {"name": "mine"}), ("patrol_remove", {"name": "mine"})):
        assert "read-only" in call(client, cfg, tool, args)["error"]
    [raw] = cron.read_raw()
    assert raw == {"name": "mine", "when": "0 8 * * *", "mode": "open", "folder": "~", "prompt": "the user's own"} \
        and patrol_pushes == []
    assert call(client, cfg, "patrol_runs", {"name": "mine"}) == {"ok": True, "name": "mine", "runs": []}


def test_every_run_of_a_remote_patrol_carries_the_marker(cfg, client, patrol_pushes, tmp_path):
    from test_cron import FakeTmux
    from agent_tower import cron
    call(client, cfg, "patrol_add", {"name": "watch", "when": "*/15 * * * *", "prompt": "Check it.",
                                     "agent": "claude", "folder": str(tmp_path)})
    [job] = cron.load_jobs()[0]
    tmux = FakeTmux()
    assert cron.Runner(cfg.home, cfg.db, tmux).run(job, now=1000.0).startswith("started")
    [command] = tmux.typed()
    text = open(command.split("cat ")[1].split(";")[0].strip("'")).read()
    first, rest = text.split("\n\n", 1)
    assert first.startswith('[patrol written by "Claude Desktop", the user\'s chat bot over the Tower\'s MCP, not the '
                            "user; ") and first.endswith("]")
    assert rest == cron.fresh_prompt("watch", "Check it.", {}) and cron.unmarked(text) == rest
    # an edit in Tower control (save_job) or by an agent (add_job) keeps the mark
    cron.save_job({"old_name": "watch", "name": "watch", "when": "*/15 * * * *", "prompt": "Check it twice.",
                   "mode": "open", "folder": str(tmp_path)})
    [job] = cron.load_jobs()[0]
    assert job.created_by == "Claude Desktop" and cron.remote_marker(job) == first
    # a resumed job types one line: the marker leads it too
    resumed, _ = cron.validate({"name": "r", "when": "0 8 * * *", "prompt": "go", "mode": "resume",
                                "session": "e97b9fa8-df86-4180-9eb2-23706fd7528d", "edited_by": "Cursor"}, 1)
    assert cron.Runner._resume_prompt(resumed, {}, "scheduled").startswith('[patrol written by "Cursor"')
    # a job nobody remote wrote gets none
    plain, _ = cron.validate({"name": "p", "when": "0 8 * * *", "prompt": "go"}, 1)
    assert cron.marked(plain, "x") == "x"


def test_patrol_runs_gives_the_reports_and_cost(conn, cfg, client, patrol_pushes):
    from agent_tower import cron
    call(client, cfg, "patrol_add", {"name": "watch", "when": "0 * * * *", "prompt": "Check it."})
    cron.record_run(cfg.home, "watch", 1000.0, session="sess-a", result="started",
                    report={"status": "warn", "message": "1 waits on you", "summary": "looked at 3", "at": 1100.0})
    cron.record_run(cfg.home, "watch", 2000.0, session="sess-b", result="started")
    conn.execute("INSERT INTO token_usage(tool, session_id, agent_id, hour, model, replies, input, cache_write, "
                 "cache_write_1h, cache_read, output, thinking) VALUES ('claude', 'sess-a', '', 0, "
                 "'claude-sonnet-4-6', 1, 1000000, 0, 0, 0, 0, 0)")
    out = call(client, cfg, "patrol_runs", {"name": "watch", "n": 5})
    newest, oldest = out["runs"]
    assert newest["at"] == 2000.0 and "report" not in newest and "cost_usd" not in newest
    assert oldest["report"] == {"status": "warn", "message": "1 waits on you", "summary": "looked at 3"}
    assert oldest["cost_usd"] > 0
    assert not call(client, cfg, "patrol_runs", {"name": "nope"})["ok"]


# ---------------------------------------------------------------- interrupt


@pytest.fixture
def stops(conn, cfg, tower, monkeypatch):
    """Both sessions working; Esc and OpenCode's API recorded instead of sent, pushes recorded."""
    from agent_tower import push
    now = time.time()
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="build it"), ts=now)
    store.ingest_hook(conn, hook("UserPromptSubmit", OC, prompt="build it"), ts=now)
    done = {"keys": [], "api": [], "pushed": [], "screen": "✻ Working… (esc to interrupt)"}
    monkeypatch.setattr(mcp_remote, "_tmux", lambda *a: done["screen"] if a[0] == "capture-pane"
                        else done["keys"].append(a) or "")
    server = {"url": "http://127.0.0.1:4100", "password": "pw"}
    monkeypatch.setattr(mcp_remote, "opencode_servers", lambda: [{"url": "http://127.0.0.1:4000", "password": "x"},
                                                                  server])

    def api(s, path, body=None):
        done["api"].append((s["url"], path, body))
        if path == "/api/session/active":
            return {"data": {OC: {}} if s is server else {}}
        return None
    monkeypatch.setattr(mcp_remote, "_opencode_api", api)
    monkeypatch.setattr(push, "notify", lambda c, home, body, **kw: done["pushed"].append((body, kw)) or {"ok": True})
    return done


def test_interrupt_sends_esc_to_claude_then_the_reason(conn, cfg, client, tower, stops):
    out = call(client, cfg, "interrupt", {"to": "planner", "reason": "the check waits on nothing; stop and report"})
    assert out["ok"] and out["stopped"] == "planner" and out["agent"] == "claude"
    assert stops["keys"] == [("send-keys", "-t", "%5", "Escape")] and stops["api"] == []
    assert tower == ["s1"]   # the reason goes as a message, marked as the chat bot's
    m = conn.execute("SELECT from_key, text FROM session_messages").fetchone()
    assert m["from_key"].startswith(messages.REMOTE) and "the check waits on nothing" in m["text"]
    [(body, kw)] = stops["pushed"]
    assert body == "Claude Desktop stopped planner: the check waits on nothing; stop and report" and kw["force"]


def test_interrupt_stops_opencode_through_the_server_that_runs_it(conn, cfg, client, tower, stops):
    out = call(client, cfg, "interrupt", {"to": "collections", "reason": "wrong branch"})
    assert out["ok"] and out["agent"] == "opencode" and stops["keys"] == []
    assert stops["api"][-1] == ("http://127.0.0.1:4100", f"/api/session/{OC}/interrupt", {})
    assert not any(path.endswith("/interrupt") for url, path, _ in stops["api"] if url.endswith(":4000"))
    assert tower == [OC]


def test_interrupt_refuses_an_idle_session_and_a_second_stop(conn, cfg, client, tower, stops):
    store.ingest_hook(conn, hook("Stop", last_assistant_message="done"), ts=time.time())
    out = call(client, cfg, "interrupt", {"to": "planner", "reason": "x"})
    assert not out["ok"] and "nothing to stop" in out["error"] and stops["keys"] == []
    assert call(client, cfg, "interrupt", {"to": "collections", "reason": "x"})["ok"]
    store.ingest_hook(conn, hook("UserPromptSubmit", OC, prompt="again"), ts=time.time())
    again = call(client, cfg, "interrupt", {"to": "collections", "reason": "x"})
    assert not again["ok"] and "at most once every 2 minutes" in again["error"]
    assert len([p for _, p, _ in stops["api"] if p.endswith("/interrupt")]) == 1


def test_interrupt_refuses_while_a_deploy_runs(conn, cfg, client, tower, stops):
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_use_id="t1",
                                 tool_input={"command": "npx directus-deploy apply --target staging"}), ts=time.time())
    out = call(client, cfg, "interrupt", {"to": "planner", "reason": "too slow"})
    assert not out["ok"] and "guarded step" in out["error"] and "deploy" in out["error"] and stops["keys"] == []
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Bash", tool_use_id="t1",
                                 tool_input={"command": "npx directus-deploy apply --target staging"}), ts=time.time())
    assert call(client, cfg, "interrupt", {"to": "planner", "reason": "too slow"})["ok"]


def test_interrupt_refuses_while_a_subagent_or_child_session_deploys_even_for_long(conn, cfg, client, tower, stops):
    cfg.in_tool_max_s = 60   # the guard has its own look-back: a deploy may run for hours
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_use_id="t2", agent_id="a1",
                                 tool_input={"command": "./release.sh"}), ts=time.time() - 3 * 3600)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="and the docs"), ts=time.time())   # working now
    out = call(client, cfg, "interrupt", {"to": "planner", "reason": "too slow"})
    assert not out["ok"] and "'release'" in out["error"] and stops["keys"] == []
    # an OpenCode child session with its own ses_ id, under collections
    store.ingest_hook(conn, hook("PreToolUse", "ses_child", tool_name="bash", tool_use_id="t3",
                                 tool_input={"command": "npm run migrate"}), ctx={"opencode": True}, ts=time.time())
    conn.execute("UPDATE agents SET parent_key=? WHERE key='ses_child'", (OC,))
    out = call(client, cfg, "interrupt", {"to": "collections", "reason": "too slow"})
    assert not out["ok"] and "'migrate'" in out["error"] and not any(p.endswith("/interrupt") for _, p, _ in stops["api"])


def test_interrupt_sends_no_esc_onto_a_permission_prompt(conn, cfg, client, tower, stops):
    stops["screen"] = "Bash command\n  rm -rf build\nDo you want to proceed?\n❯ 1. Yes\n  2. No"
    out = call(client, cfg, "interrupt", {"to": "planner", "reason": "stop"})
    assert not out["ok"] and "permission prompt is open" in out["error"] and stops["keys"] == [] and tower == []
    stops["screen"] = "Would you like to run the following command?\n  $ make deploy"
    assert "permission prompt" in call(client, cfg, "interrupt", {"to": "planner", "reason": "stop"})["error"]


def test_no_interrupt_words_come_from_the_config(cfg):
    assert "deploy" in mcp_remote.no_interrupt_words(cfg)
    cfg.mcp_remote = {"no_interrupt": "Seed, Backfill "}
    assert mcp_remote.no_interrupt_words(cfg) == ["seed", "backfill"]


def test_interrupt_is_an_action_read_mode_refuses(cfg, client, stops):
    mcp_remote.set_mode(cfg.home, "read")
    out = call(client, cfg, "interrupt", {"to": "planner", "reason": "x"})
    assert not out["ok"] and "read-only" in out["error"] and stops["keys"] == []


def test_opencode_servers_are_found_in_proc(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_WEB_TABS", str(tmp_path / "no-web-tabs.json"))   # no web tower
    def proc(pid, argv, env):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes("\0".join(argv).encode() + b"\0")
        (d / "environ").write_bytes("\0".join(f"{k}={v}" for k, v in env.items()).encode() + b"\0")
    proc(10, ["/opt/oc/opencode", "serve", "--hostname", "127.0.0.1", "--port", "4100"], {"OPENCODE_PASSWORD": "pw"})
    proc(11, ["/usr/bin/python", "serve", "--port", "9"], {"OPENCODE_PASSWORD": "no"})
    proc(12, ["opencode", "--server", "http://127.0.0.1:4100", "-s", OC], {"OPENCODE_PASSWORD": "pw"})
    assert mcp_remote.opencode_servers(tmp_path) == [{"url": "http://127.0.0.1:4100", "password": "pw"}]
