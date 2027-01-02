import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_tower import push, store
from conftest import hook


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def browser():
    """A fake browser subscription: its private key and the subscription JSON it would send."""
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    return key, auth, {"endpoint": "https://push.example.com/send/abc", "keys": {"p256dh": b64(pub), "auth": b64(auth)}}


def decrypt(body, key, auth):
    """The browser's side of RFC 8291."""
    salt, idlen = body[:16], body[20]
    as_public, ciphertext = body[21:21 + idlen], body[21 + idlen:]
    ua_public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = push._hmac(push._hmac(auth, shared), b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    prk = push._hmac(salt, ikm)
    cek = push._hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = push._hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    plain = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


class Service:
    """Records what would have been POSTed to the push service."""
    def __init__(self, status=201):
        self.status, self.calls = status, []

    def __call__(self, endpoint, body, headers):
        self.calls.append((endpoint, body, headers))
        return self.status


def test_encrypt_roundtrip():
    key, auth, sub = browser()
    body = push.encrypt(b'{"hi":1}', sub["keys"]["p256dh"], sub["keys"]["auth"])
    assert int.from_bytes(body[16:20], "big") == 4096 and body[20] == 65
    assert decrypt(body, key, auth) == b'{"hi":1}'


def test_vapid_key_is_private_and_signs(cfg):
    pub = push.public_key(cfg.home)
    assert push.key_path(cfg.home).stat().st_mode & 0o777 == 0o600
    assert push.public_key(cfg.home) == pub   # created once, reused
    header = push.vapid_header(cfg.home, "https://fcm.googleapis.com/fcm/send/x", now=1000)
    token, k = header.removeprefix("vapid t=").split(", k=")
    assert k == pub
    head, claims, sig = token.split(".")
    assert json.loads(unb64(claims)) == {"aud": "https://fcm.googleapis.com", "exp": 1000 + 12 * 3600,
                                         "sub": push.SUBJECT}
    verifier = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(pub))
    raw = unb64(sig)
    verifier.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                    f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_subscribe_rejects_junk(conn):
    with pytest.raises(ValueError):
        push.subscribe(conn, {"endpoint": "http://insecure", "keys": {"p256dh": "a", "auth": "b"}})
    assert push.count_subscriptions(conn) == 0


def test_notify_sends_encrypted_and_rate_limits(conn, cfg):
    key, auth, sub = browser()
    push.subscribe(conn, sub, label="phone")
    assert push.subscribe(conn, sub, label="phone")["devices"] == 1   # same endpoint again: still one device
    svc = Service()
    r = push.notify(conn, cfg.home, "hello", title="t", session_key="s1", post=svc, now=1000)
    assert r["ok"] and r["sent"] == 1
    endpoint, body, headers = svc.calls[0]
    assert headers["Content-Encoding"] == "aes128gcm" and headers["Authorization"].startswith("vapid t=")
    msg = json.loads(decrypt(body, key, auth))
    assert msg["title"] == "t" and msg["body"] == "hello"
    # same session and kind within a minute: skipped; force sends anyway
    assert not push.notify(conn, cfg.home, "again", session_key="s1", post=svc, now=1030)["ok"]
    assert push.notify(conn, cfg.home, "again", session_key="s1", post=svc, now=1030, force=True)["ok"]
    # the same text later is still a duplicate for 10 minutes
    assert "same message" in push.notify(conn, cfg.home, "hello", session_key="s1", post=svc, now=1200)["reason"]


def test_gone_subscription_is_removed(conn, cfg):
    push.subscribe(conn, browser()[2])
    r = push.notify(conn, cfg.home, "x", post=Service(410))
    assert r["sent"] == 0 and push.count_subscriptions(conn) == 0


def test_no_devices_says_how(conn, cfg):
    assert "Notifications" in push.notify(conn, cfg.home, "x")["reason"]


def test_rules_set_list_clear_and_everyone(conn):
    push.set_rules(conn, "s1", ["done"], delay_s=5, now=1000)
    push.set_rules(conn, "*", ["blocked"], now=1000)
    assert push.rule_for(conn, "s1", "done", now=1001)["delay_s"] == 5
    assert push.rule_for(conn, "s2", "blocked", now=1001)["session_key"] == "*"
    assert push.rule_for(conn, "s2", "done", now=1001) is None
    assert {r["kind"] for r in push.list_rules(conn, "s1", now=1001)} == {"done", "blocked"}
    assert push.rule_for(conn, "s1", "done", now=1000 + 25 * 3600) is None   # expired after 24 h
    with pytest.raises(ValueError):
        push.set_rules(conn, "s1", ["nope"])
    push.clear_rules(conn, "s1")
    assert push.rule_for(conn, "s1", "done", now=1001) is None


def test_hook_trigger():
    assert push.hook_trigger("Stop", {}) == "done"
    assert push.hook_trigger("Stop", {"agent_id": "a"}) is None   # subagents never ping
    assert push.hook_trigger("Notification", {"notification_type": "permission_prompt"}) == "input"
    assert push.hook_trigger("Notification", {"notification_type": "idle_prompt"}) is None
    assert push.hook_trigger("PreToolUse", {}) is None


def test_done_check_fires_only_if_nobody_answered(conn, cfg):
    push.subscribe(conn, browser()[2])
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ts=990)
    store.ingest_hook(conn, hook("Stop", last_assistant_message="All done."), ts=1000)
    push.set_rules(conn, "s1", ["done"], once=True)
    svc = Service()
    r = push.check(conn, cfg.home, "s1", "done", since=1000, post=svc)
    assert r["ok"], r
    msg = svc.calls[0][1]
    assert msg  # encrypted
    assert push.rule_for(conn, "s1", "done") is None   # once: gone after its push
    # the user answered before the delay ran out: no push
    push.set_rules(conn, "s1", ["done"])
    store.ingest_hook(conn, hook("Stop"), ts=2000)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="next"), ts=2010)
    assert push.check(conn, cfg.home, "s1", "done", since=2000, post=svc)["reason"] == "the session moved on"


def test_input_check_needs_open_prompt(conn, cfg):
    push.subscribe(conn, browser()[2])
    push.set_rules(conn, "s1", ["input"])
    store.ingest_hook(conn, hook("Notification", notification_type="permission_prompt",
                                 message="Claude needs permission to use Bash"), ts=1000)
    svc = Service()
    assert push.check(conn, cfg.home, "s1", "input", since=1000, post=svc)["ok"]
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={}), ts=1100)
    assert not push.check(conn, cfg.home, "s1", "input", since=1000, post=svc)["ok"]


def test_after_hook_spawns_only_with_a_rule(conn, monkeypatch):
    calls = []
    monkeypatch.setattr(push, "spawn", lambda *a: calls.append(a))
    store.ingest_hook(conn, hook("Stop"), ts=1000)
    push.after_hook(conn, "s1", "Stop", {}, 1000)
    assert calls == []
    push.set_rules(conn, "s1", ["done"], delay_s=7)
    push.after_hook(conn, "s1", "Stop", {}, 1000)
    assert calls == [("check", "s1", "done", "1000", "7.0")]


def test_click_url_keeps_window_id_readable(conn, cfg, monkeypatch):
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    monkeypatch.setattr(push, "tab_of", lambda c, k: {"session": "main", "window": "@12", "name": "agent"})
    svc = Service()
    push.notify(conn, cfg.home, "x", session_key="s1", post=svc)
    msg = json.loads(decrypt(svc.calls[0][1], key, auth))
    assert msg["url"] == "/?arg=main#window=@12"   # the page matches #window=@<n>


def test_rule_pushes_repeat_their_text_next_turn(conn, cfg):
    push.subscribe(conn, browser()[2])
    svc = Service()
    assert push.notify(conn, cfg.home, "Turn finished: train", session_key="s1", kind="done", post=svc, now=1000)["ok"]
    assert push.notify(conn, cfg.home, "Turn finished: train", session_key="s1", kind="done", post=svc, now=1300)["ok"]


def test_a_push_on_its_way_counts_for_the_limits(conn, cfg):
    push.subscribe(conn, browser()[2])
    conn.execute("INSERT INTO push_log(ts, session_key, kind, body, sent) VALUES (1000, 's1', 'blocked', 'b', -1)")
    r = push.notify(conn, cfg.home, "Blocked: x", session_key="s1", kind="blocked", post=Service(), now=1001)
    assert "less than 60s" in r["reason"]


def test_failed_send_does_not_count(conn, cfg):
    push.subscribe(conn, browser()[2])
    push.notify(conn, cfg.home, "a", session_key="s1", kind="done", post=Service(500), now=1000)
    assert push.notify(conn, cfg.home, "a", session_key="s1", kind="done", post=Service(), now=1001)["ok"]


def test_session_can_mute_an_everyone_rule(conn):
    push.set_rules(conn, "*", ["done", "input"])
    r = push.clear_rules(conn, "s1")
    assert sorted(r["muted_everyone_rules"]) == ["done", "input"]
    assert push.rule_for(conn, "s1", "done") is None and push.rule_for(conn, "s2", "done") is not None
    push.set_rules(conn, "s1", ["done"])           # turning it on again in that session lifts the mute
    assert push.rule_for(conn, "s1", "done")["session_key"] == "s1"
    assert push.rule_for(conn, "s1", "input") is None


def test_once_rule_is_claimed_and_kept_if_nothing_went_out(conn, cfg):
    store.ingest_hook(conn, hook("Stop"), ts=1000)
    push.set_rules(conn, "s1", ["done"], once=True)
    assert not push.fire(conn, cfg.home, "s1", "done")["ok"]   # no device: nothing sent
    assert push.rule_for(conn, "s1", "done") is not None       # so the rule stays
    push.subscribe(conn, browser()[2])
    assert push.fire(conn, cfg.home, "s1", "done", post=Service())["ok"]
    assert push.rule_for(conn, "s1", "done") is None


def test_key_creation_race_uses_one_key(cfg, monkeypatch):
    real_link = push.os.link

    def racing_link(src, dst):   # another process links its key first; ours loses
        real_link(src, dst)
        raise FileExistsError

    monkeypatch.setattr(push.os, "link", racing_link)
    first = push.public_key(cfg.home)
    assert push.public_key(cfg.home) == first
    assert not list(cfg.home.glob(".vapid.pem.*"))   # no temp file left behind


def test_hook_module_avoids_urllib_request():
    import subprocess, sys
    code = "import sys; import agent_tower.push; print('urllib.request' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "False"


def test_off_all_and_unknown_kinds(conn):
    push.set_rules(conn, "s1", ["input", "done"])
    assert push.clear_rules(conn, "s1", ["all"])["removed"] == 2   # the CLI passes "all" through
    with pytest.raises(ValueError):
        push.clear_rules(conn, "s1", ["nope"])


def test_mcp_pings_only_when_status_changes(cfg, monkeypatch):
    from contextlib import closing
    from agent_tower import db, mcp_server
    monkeypatch.setattr(mcp_server, "cfg", cfg)
    monkeypatch.setattr(mcp_server, "_conn", lambda: closing(db.connect(cfg.db)))
    monkeypatch.setattr(mcp_server, "_key", lambda conn, k, ctx=None: "s1")
    monkeypatch.setattr(mcp_server, "_adopt", lambda conn, k: None)
    pings = []
    monkeypatch.setattr(mcp_server, "_ping", lambda conn, k, kind, detail: pings.append((kind, detail)))
    mcp_server.agent_status_update(None, status="blocked", current_task="need creds")
    mcp_server.agent_status_update(None, status="blocked", current_task="still need creds")
    assert [p[0] for p in pings] == ["blocked"]
    pings.clear()
    for _ in range(3):   # a watcher repeating the final status
        mcp_server.run_progress(None, run_id="M21", status="finished", metrics={"ndcg": 0.21})
    assert [p[0] for p in pings] == ["run"]


# ---------------------------------------------------------------- buttons


def sent_message(svc, key, auth, i=-1):
    return json.loads(decrypt(svc.calls[i][1], key, auth))


def permission(conn, command, ts=1000):
    store.ingest_hook(conn, hook("PermissionRequest", tool_name="Bash", tool_input={"command": command}),
                      ctx={"tmux_pane": "%5"}, ts=ts)


@pytest.fixture
def pane(monkeypatch):
    """The session's tmux pane: what capture-pane shows, and the keys sent to it."""
    state = {"screen": " Do you want to proceed?\n ❯ 1. Yes\n   2. Yes, and don't ask again\n   3. No\n", "keys": []}

    def tmux(*args):
        if args[0] == "capture-pane":
            return state["screen"]
        if args[0] == "send-keys":
            state["keys"].append(args[-1])
        return ""
    monkeypatch.setattr(push, "_tmux", tmux)
    return state


def test_permission_push_offers_allow_only_for_a_whole_command(conn, cfg, pane):
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    push.set_rules(conn, "s1", ["input"])
    permission(conn, "rm -rf build")
    svc = Service()
    assert push.check(conn, cfg.home, "s1", "input", since=1000, post=svc, now=1030)["ok"]
    msg = sent_message(svc, key, auth)
    assert msg["body"] == "Needs you: Bash: rm -rf build"     # the command, not Claude's generic prose
    assert [a["action"] for a in msg["actions"]] == ["allow", "deny"] and msg["id"]
    permission(conn, "x" * 300, ts=2000)                       # cut in the push: the user can't see what they allow
    push.check(conn, cfg.home, "s1", "input", since=2000, post=svc, now=2030)
    assert [a["action"] for a in sent_message(svc, key, auth)["actions"]] == ["deny", "mute"]


def test_allow_answers_only_the_prompt_still_open(conn, cfg, pane):
    push.subscribe(conn, browser()[2])
    permission(conn, "ls")
    push_id = push.notify(conn, cfg.home, "Needs you: Bash: ls", session_key="s1", kind="input", post=Service(),
                          now=1030) and conn.execute("SELECT max(id) FROM push_log").fetchone()[0]
    pane["screen"] = "some other prompt"
    assert not push.press(conn, push_id, "allow", now=1040)["ok"] and pane["keys"] == []
    pane["screen"] = " Bash command\n rm -rf /\n Do you want to proceed?\n ❯ 1. Yes\n"   # another command
    assert not push.press(conn, push_id, "allow", now=1045)["ok"] and pane["keys"] == []
    pane["screen"] = " Bash command\n ls\n Do you want to proceed?\n ❯ 1. Yes\n"
    r = push.press(conn, push_id, "allow", now=1050)
    assert r["ok"] and pane["keys"] == ["Enter"]
    second = push.press(conn, push_id, "deny", now=1051)              # Deny went with Allow: one answer per push
    assert not second["ok"] and "already answered" in second["text"]
    assert pane["keys"] == ["Enter"]                           # one answer per push


def test_deny_refused_once_the_session_moved_on(conn, cfg, pane):
    push.subscribe(conn, browser()[2])
    permission(conn, "ls")
    push.notify(conn, cfg.home, "Needs you: Bash: ls", session_key="s1", kind="input", post=Service(), now=1030)
    push_id = conn.execute("SELECT max(id) FROM push_log").fetchone()[0]
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}), ts=1040)
    assert "no longer open" in push.press(conn, push_id, "deny", now=1050)["text"] and pane["keys"] == []


def test_mute_silences_the_session_for_an_hour(conn, cfg):
    push.subscribe(conn, browser()[2])
    store.ingest_hook(conn, hook("Stop"), ctx={"tmux_pane": "%5"}, ts=1000)
    push.notify(conn, cfg.home, "Turn finished", session_key="s1", kind="done", post=Service(), now=1000)
    push_id = conn.execute("SELECT max(id) FROM push_log").fetchone()[0]
    assert push.press(conn, push_id, "mute", now=1010)["ok"]
    assert "muted" in push.notify(conn, cfg.home, "later", session_key="s1", kind="done", post=Service(),
                                  now=2000)["reason"]
    assert push.notify(conn, cfg.home, "after", session_key="s1", kind="done", post=Service(), now=1010 + 3601)["ok"]


def test_agent_buttons_come_back_as_the_next_message(conn, cfg):
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    store.ingest_hook(conn, hook("Stop"), ctx={"tmux_pane": "%5"}, ts=1000)
    svc = Service()
    push.notify(conn, cfg.home, "Arm A done. Launch arm B?", session_key="s1", post=svc, now=1000,
                buttons=["Launch arm B", "Stop", "third is dropped"])
    msg = sent_message(svc, key, auth)
    assert [(a["action"], a["title"]) for a in msg["actions"]] == [("say:0", "Launch arm B"), ("say:1", "Stop")]
    typed = []
    r = push.press(conn, msg["id"], "say:0", now=1010, spawn=lambda pane, text: typed.append((pane, text)))
    assert r["ok"] and typed == [("%5", '[notification button] Launch arm B (on: "Arm A done. Launch arm B?")')]
    assert not push.press(conn, msg["id"], "say:1", now=1011, spawn=lambda *a: typed.append(a))["ok"]
    assert len(typed) == 1


def test_unknown_push_or_button_does_nothing(conn):
    assert not push.press(conn, 999, "allow")["ok"]


def test_allow_from_pre_tool_use_when_claude_sends_only_a_generic_notification(conn, cfg, pane):
    """What Claude Code 2.1.337 sends: PreToolUse with the command, then Notification permission_prompt."""
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    cmd = "touch /tmp/allowed.txt"
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ctx={"tmux_pane": "%5"}, ts=990)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": cmd}, tool_use_id="t1"), ts=1000)
    store.ingest_hook(conn, hook("Notification", notification_type="permission_prompt",
                                 message="Claude needs your permission"), ts=1001)
    svc = Service()
    push.set_rules(conn, "s1", ["input"])
    assert push.check(conn, cfg.home, "s1", "input", since=1001, post=svc, now=1030)["ok"]
    msg = sent_message(svc, key, auth)
    assert msg["body"] == f"Needs you: Bash: {cmd}" and [a["action"] for a in msg["actions"]] == ["allow", "deny"]
    pane["screen"] = f" Bash command\n {cmd}\n Do you want to proceed?\n ❯ 1. Yes\n   4. No\n"
    assert push.press(conn, msg["id"], "allow", now=1040)["ok"] and pane["keys"] == ["Enter"]
    # two tool calls waiting at once: which one is on screen is unknown, so no Allow
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "a"}, tool_use_id="t2"), ts=2000)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "b"}, tool_use_id="t3"), ts=2001)
    assert push._pending_tool(conn, "s1") is None


# opencode 1.19.6's permission dialog, as `tmux capture-pane -e` shows it: "Allow once" highlighted (its own
# background and colour), the other two options in the shared dim style.
OC_ROW_ONCE = ("\x1b[48;5;232m  \x1b[38;5;215m\x1b[48;5;233m┃\x1b[38;5;15m\x1b[48;5;234m  \x1b[48;5;215m "
               "\x1b[38;5;232mAllow once\x1b[38;5;15m \x1b[48;5;234m  \x1b[38;5;8mAllow always\x1b[38;5;15m   "
               "\x1b[38;5;8mReject\x1b[38;5;15m      \x1b[38;5;255menter \x1b[38;5;8mconfirm")
OC_ROW_REJECT = ("  ┃  \x1b[48;5;234m  \x1b[38;5;8mAllow once\x1b[38;5;15m   \x1b[38;5;8mAllow always\x1b[38;5;15m "
                 "\x1b[48;5;215m \x1b[38;5;232mReject\x1b[38;5;15m ")


def oc_screen(command, row=OC_ROW_ONCE):
    return f"  ┃  △ Permission required\n  ┃    # Shell command\n  ┃  $ {command}\n{row}\n"


@pytest.fixture
def oc_pane(monkeypatch):
    """An opencode pane: tmux reports its command, capture-pane shows `screen` (Esc swaps in the reject box)."""
    state = {"screen": oc_screen("ls"), "keys": []}

    def tmux(*args):
        if args[0] == "display":
            return "opencode"
        if args[0] == "capture-pane":
            return state["screen"] if "-e" in args else push.SGR.sub("", state["screen"])
        if args[0] == "send-keys":
            state["keys"].append(args[-1])
            if args[-1] == "Escape" and state.get("esc_opens_reject", True):
                state["screen"] = "  ┃  △ Reject permission\n  ┃  Tell OpenCode what to do differently\n"
        return ""
    monkeypatch.setattr(push, "_tmux", tmux)
    return state


def test_opencode_allow_selected_reads_the_highlight():
    assert push.opencode_allow_selected(oc_screen("ls"))
    assert not push.opencode_allow_selected(oc_screen("ls", OC_ROW_REJECT))
    assert not push.opencode_allow_selected(push.SGR.sub("", oc_screen("ls")))   # no styles: can't tell, so no
    assert not push.opencode_allow_selected("nothing here")


def _oc_push(conn, cfg, command="ls"):
    push.subscribe(conn, browser()[2])
    permission(conn, command)
    push.notify(conn, cfg.home, f"Needs you: Bash: {command}", session_key="s1", kind="input", post=Service(),
                now=1030)
    return conn.execute("SELECT max(id) FROM push_log").fetchone()[0]


def test_opencode_allow_presses_enter_on_the_highlighted_allow_once(conn, cfg, oc_pane):
    push_id = _oc_push(conn, cfg)
    oc_pane["screen"] = oc_screen("rm -rf /")                              # another command
    assert not push.press(conn, push_id, "allow", now=1040)["ok"] and oc_pane["keys"] == []
    oc_pane["screen"] = oc_screen("ls", OC_ROW_REJECT)                      # the user moved to Reject
    assert not push.press(conn, push_id, "allow", now=1041)["ok"] and oc_pane["keys"] == []
    oc_pane["screen"] = oc_screen("ls")
    r = push.press(conn, push_id, "allow", now=1050)
    assert r["ok"] and r["text"].endswith("allowed.") and oc_pane["keys"] == ["Enter"]
    assert not push.press(conn, push_id, "deny", now=1051)["ok"] and oc_pane["keys"] == ["Enter"]


def test_opencode_deny_is_escape_then_enter_in_the_reject_box(conn, cfg, oc_pane):
    push_id = _oc_push(conn, cfg)
    r = push.press(conn, push_id, "deny", now=1050)
    assert r["ok"] and r["text"].endswith("denied.") and oc_pane["keys"] == ["Escape", "Enter"]


def test_opencode_deny_never_presses_enter_without_the_reject_box(conn, cfg, oc_pane, monkeypatch):
    monkeypatch.setattr(push.time, "sleep", lambda s: None)
    oc_pane["esc_opens_reject"] = False
    push_id = _oc_push(conn, cfg)
    r = push.press(conn, push_id, "deny", now=1050)
    assert not r["ok"] and oc_pane["keys"] == ["Escape"]


def test_opencode_allow_needs_the_pushs_whole_command_inside_the_dialog(conn, cfg, oc_pane):
    long = "python3 -m pytest tests/test_feed.py -k cache --maxfail=1 && echo done-with-the-feed-checks"
    push_id = _oc_push(conn, cfg, long)
    assert conn.execute("SELECT asked FROM push_buttons WHERE push_id=?", (push_id,)).fetchone()[0] == long
    # the same first 40 characters, a different end: refused
    oc_pane["screen"] = oc_screen(long[:40] + " && rm -rf ~")
    assert not push.press(conn, push_id, "allow", now=1040)["ok"] and oc_pane["keys"] == []
    # the push's command on screen, but above the dialog (scrollback), and another command in the dialog: refused
    oc_pane["screen"] = f"  $ {long}\n" + oc_screen("rm -rf ~")
    assert not push.press(conn, push_id, "allow", now=1041)["ok"] and oc_pane["keys"] == []
    # the whole command, wrapped inside the dialog's box: allowed
    wrapped = f"{long[:50]}\n  ┃  {long[50:]}"
    oc_pane["screen"] = oc_screen(wrapped)
    assert push.press(conn, push_id, "allow", now=1050)["ok"] and oc_pane["keys"] == ["Enter"]


def test_opencode_highlight_is_read_from_the_dialogs_own_options_row():
    stray = OC_ROW_ONCE + "\n"        # an options-looking row above the dialog (scrollback)
    screen = stray + oc_screen("ls", OC_ROW_REJECT)
    assert not push.opencode_allow_selected(screen)
    assert push.opencode_dialog(screen)[0].endswith("Permission required")
    narrow = "  ┃  △ Permission required\n  ┃  $ ls\n Allow once\n Allow always\n Reject\n"   # phone-width layout
    assert push.opencode_dialog(narrow) is None and not push.opencode_allow_selected(narrow)


def test_a_newer_permission_prompt_makes_an_older_push_stale(conn, cfg, oc_pane):
    push_id = _oc_push(conn, cfg, "ls")
    permission(conn, "rm -rf ~", ts=1035)                     # a second prompt queued after the push
    oc_pane["screen"] = oc_screen("ls")
    r = push.press(conn, push_id, "allow", now=1040)
    assert not r["ok"] and "no longer open" in r["text"] and oc_pane["keys"] == []


def _subagent_prompt(conn, ts=1000):
    """What the opencode plugin sends when a task subagent asks: the subagent's PermissionRequest, and a
    Notification on the main session (the TUI is blocked). The main session's pending call is the task itself."""
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ctx={"tmux_pane": "%5"}, ts=ts - 10)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Task", tool_input={"description": "list files"},
                                 tool_use_id="k1"), ts=ts - 5)
    store.ingest_hook(conn, hook("PermissionRequest", agent_id="ses_child", tool_name="Bash",
                                 tool_input={"command": "ls"}), ts=ts)
    store.ingest_hook(conn, hook("Notification", notification_type="subagent_permission", message="Bash: ls"),
                      ctx={"tmux_pane": "%5"}, ts=ts + 0.01)


def test_a_subagents_prompt_makes_the_session_wait_and_push_with_deny_only(conn, cfg, oc_pane):
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    _subagent_prompt(conn)
    row = store.get_agent(conn, "s1")
    assert (row["status"], row["observed_wait"]) == ("waiting", "permission (subagent): Bash: ls")
    assert push.hook_trigger("Notification", {"notification_type": "subagent_permission"}) == "input"
    svc = Service()
    push.set_rules(conn, "s1", ["input"])
    assert push.check(conn, cfg.home, "s1", "input", since=1000.01, post=svc, now=1030)["ok"]
    msg = sent_message(svc, key, auth)
    assert msg["body"] == "Needs you: Subagent: Bash: ls"
    assert [a["action"] for a in msg["actions"]] == ["deny", "mute"]    # never Allow: not the main session's call
    assert not push.press(conn, msg["id"], "allow", now=1040)["ok"] and oc_pane["keys"] == []
    r = push.press(conn, msg["id"], "deny", now=1041)
    assert r["ok"] and oc_pane["keys"] == ["Escape", "Enter"]


def test_a_subagents_prompt_answered_in_the_tui_clears_the_session(conn, cfg):
    _subagent_prompt(conn)
    store.ingest_hook(conn, hook("Notification", notification_type="permission_answered", message="once"),
                      ctx={"tmux_pane": "%5"}, ts=1020)
    row = store.get_agent(conn, "s1")
    assert row["status"] == "working" and row["observed_wait"] is None
    assert conn.execute("SELECT count(*) FROM notifications WHERE session_key='s1' AND kind='permission'"
                        " AND resolved_at IS NULL").fetchone()[0] == 0
    assert push._moved_on(conn, "s1", 1010)


def test_an_opencode_question_answered_on_the_page_clears_the_session_at_once(conn, cfg):
    store.ingest_hook(conn, hook("SessionStart", source="startup"), ctx={"tmux_pane": "%5"}, ts=1000)
    store.ingest_hook(conn, hook("Notification", notification_type="elicitation_dialog",
                                 message="Allow OpenCode to search the web?"), ctx={"tmux_pane": "%5"}, ts=1010)
    assert store.get_agent(conn, "s1")["status"] == "waiting"
    store.ingest_hook(conn, hook("Notification", notification_type="question_answered", message="replied"),
                      ctx={"tmux_pane": "%5"}, ts=1020)
    row = store.get_agent(conn, "s1")
    assert row["status"] == "working" and row["observed_wait"] is None
    assert conn.execute("SELECT count(*) FROM notifications WHERE session_key='s1' AND kind='question'"
                        " AND resolved_at IS NULL").fetchone()[0] == 0
    assert push._moved_on(conn, "s1", 1010)


# ---------------------------------------------------------------- questions (ask_user)


def test_question_push_opens_the_questions_panel_without_buttons(conn, cfg, monkeypatch):
    from agent_tower import questions
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    monkeypatch.setattr(push, "tab_of", lambda c, k: {"session": "main", "window": "@12", "name": "deploy tab"})
    svc = Service()
    assert "no longer open" in push.question_push(conn, cfg.home, "s1", "1 question", post=svc, now=1000)["reason"]
    questions.ask(conn, "s1", [{"title": "Alert", "question": "Who gets the alert?"}], now=1000)
    assert push.question_push(conn, cfg.home, "s1", "1 question for you · Alert: Who?", post=svc, now=1000)["ok"]
    msg = sent_message(svc, key, auth)
    assert msg["title"] == "deploy tab" and msg["body"] == "1 question for you · Alert: Who?"
    assert msg["panel"] == "questions" and msg["actions"] == []
    assert msg["url"] == "/?arg=main#window=@12&panel=questions" and msg["tag"] == "s1:question"
    # the usual limits: one per session and kind a minute, and the same text not again for 10 minutes
    assert "less than 60s" in push.question_push(conn, cfg.home, "s1", "other", post=svc, now=1030)["reason"]
    assert "same message" in push.question_push(conn, cfg.home, "s1", "1 question for you · Alert: Who?",
                                                post=svc, now=1200)["reason"]
    # kept on the questions notification, not as a separate ping
    rows = conn.execute("SELECT kind, push FROM notifications WHERE session_key='s1'").fetchall()
    assert [(r["kind"], r["push"]) for r in rows] == [("questions", rows[0]["push"])]


def test_other_pushes_carry_no_panel(conn, cfg, monkeypatch):
    key, auth, sub = browser()
    push.subscribe(conn, sub)
    monkeypatch.setattr(push, "tab_of", lambda c, k: {"session": "main", "window": "@12", "name": "agent"})
    svc = Service()
    push.notify(conn, cfg.home, "x", session_key="s1", post=svc)
    assert "panel" not in sent_message(svc, key, auth)


def test_after_questions_pushes_from_a_detached_worker(monkeypatch):
    calls = []
    monkeypatch.setattr(push, "spawn", lambda *a: calls.append(a))
    push.after_questions("s1", "x" * 500)
    assert calls == [("question", "s1", "x" * push.BODY_LIMIT)]


def test_a_patrol_the_chat_bot_wrote_is_pushed_with_a_pause_button(conn, cfg):
    from agent_tower import cron
    key, auth, sub = browser()
    push.subscribe(conn, sub, label="phone")
    cron.add_job("watch", "*/10 * * * *", "Check the overseer.\nMore.", folder="~", created_by="Claude")
    svc = Service()
    for _ in range(2):   # sent even inside the rate limits
        r = push.patrol_written(conn, cfg.home, "watch", "Claude", False, "every 10 minutes", "\nCheck the overseer.\nMore.",
                                post=svc)
        assert r["ok"]
    msg = json.loads(decrypt(svc.calls[-1][1], key, auth))
    assert msg["body"] == "Claude added patrol 'watch', every 10 minutes: Check the overseer."
    assert msg["actions"] == [{"action": "patrol-pause", "title": "Pause it"}] and msg["cron"] == "watch"
    out = push.press(conn, msg["id"], "patrol-pause", home=cfg.home)
    assert out == {"ok": True, "text": "Patrol 'watch' paused."} and cron.load_jobs()[0][0].paused
    assert not push.press(conn, msg["id"], "patrol-pause", home=cfg.home)["ok"]   # once
