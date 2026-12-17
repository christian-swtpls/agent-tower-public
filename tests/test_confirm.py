"""confirm.py against a simulated phone: a real ES256 key that signs as a browser's passkey does."""
import hashlib
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_tower import confirm

sys.path.insert(0, str(Path(__file__).parent.parent / "browser"))

HOST = "tower.example.ts.net"
FLAGS = confirm.USER_PRESENT | confirm.USER_VERIFIED


class Phone:
    def __init__(self, host=HOST, name=b"a-credential-id!"):
        self.key, self.host, self.name = ec.generate_private_key(ec.SECP256R1()), host, name

    def client(self, kind, challenge, **more):
        return json.dumps({"type": kind, "challenge": challenge, "origin": f"https://{self.host}", "crossOrigin": False, **more}).encode()

    def auth(self, flags, host=None):
        return hashlib.sha256((host or self.host).encode()).digest() + bytes([flags]) + bytes(4)

    def make(self, asked, flags=FLAGS | 0x40):
        auth = self.auth(flags) + bytes(16) + len(self.name).to_bytes(2, "big") + self.name + b"cose"
        public = self.key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return {"credential": confirm._b64(self.name), "client": confirm._b64(self.client("webauthn.create", asked["challenge"])),
                "auth": confirm._b64(auth), "public": confirm._b64(public)}

    def sign(self, asked, flags=FLAGS, host=None, **more):
        client, auth = self.client("webauthn.get", asked["challenge"], **more), self.auth(flags, host)
        signature = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"credential": confirm._b64(self.name), "client": confirm._b64(client), "auth": confirm._b64(auth), "signature": confirm._b64(signature)}


def set_up(home, phone):
    asked, _ = confirm.create(home, "add", "set up", label="my phone")
    return confirm.answer(home, asked, phone.make(confirm.show(home, asked)))["key"]


def ask(home, accept, reply, text="Deploy 1a2b?", wait=5.0):
    """`confirm ask`, with `reply(id)` as what happens once the notification is out."""
    sent = []

    def send(body, path):
        sent.append((body, path))
        threading.Thread(target=reply, args=(path.split("id=")[1],)).start()
        return {"ok": True}
    return confirm.ask(home, text, accept, send, wait=wait, poll=.01), sent


def test_the_phone_is_set_up_once_and_then_says_yes(tmp_path, capsys):
    phone = Phone()
    key = set_up(tmp_path, phone)
    assert confirm.FINGERPRINT.fullmatch(key) and list(confirm.keys(tmp_path)) == [key]
    code, sent = ask(tmp_path, [key], lambda i: confirm.answer(tmp_path, i, phone.sign(confirm.show(tmp_path, i))))
    assert code == 0 and sent[0][0] == "Deploy 1a2b?" and sent[0][1].startswith("/push/confirm?id=")
    out = capsys.readouterr()
    assert "Confirmed on the phone (my phone): Deploy 1a2b?" in out.out and f"https://{HOST}/push/confirm?id=" in out.err


def test_no_and_no_answer_are_not_a_yes(tmp_path, capsys):
    key = set_up(tmp_path, Phone())
    assert ask(tmp_path, [key], lambda i: confirm.answer(tmp_path, i, {"no": True}))[0] == 1
    assert ask(tmp_path, [key], lambda i: None, wait=.05)[0] == 1
    assert "answer was no" in (err := capsys.readouterr().err) and "No answer in time" in err


def test_an_answer_written_into_the_file_is_checked_by_the_command(tmp_path, capsys):
    phone = Phone()
    key = set_up(tmp_path, phone)
    old, _ = confirm.create(tmp_path, "ask", "Deploy 1a2b?", allow=[confirm._b64(phone.name)])
    earlier = phone.sign(confirm.show(tmp_path, old))   # a real yes, to the same words asked before

    def forge(answer):
        return lambda i: confirm._write(confirm._path(tmp_path, i, "answer"), answer)
    for answer in ({"ok": True}, {"key": key}, {}, earlier, {**earlier, "signature": None}):
        assert ask(tmp_path, [key], forge(answer))[0] == 1
    assert capsys.readouterr().err.count("does not count") == 5


def test_a_changed_question_file_does_not_change_what_was_confirmed(tmp_path):
    phone = Phone()
    key = set_up(tmp_path, phone)

    def swap(i):   # the phone shows and signs something harmless
        path = confirm._path(tmp_path, i)
        confirm._write(path, {**confirm._read(path), "text": "Make tea?"})
        confirm.answer(tmp_path, i, phone.sign(confirm.show(tmp_path, i)))
    assert ask(tmp_path, [key], swap)[0] == 1


def test_another_key_counts_only_where_it_is_accepted(tmp_path, capsys):
    mine, other = Phone(), Phone(name=b"another-one-here")
    key, stranger = set_up(tmp_path, mine), set_up(tmp_path, other)
    assert key != stranger

    def reply(i):
        with pytest.raises(confirm.Refused, match="not one that may answer"):
            confirm.answer(tmp_path, i, other.sign(confirm.show(tmp_path, i)))
        confirm._write(confirm._path(tmp_path, i, "answer"), other.sign(confirm.show(tmp_path, i)))
    assert ask(tmp_path, [key], reply)[0] == 1
    # the accepted name on a file with a different key in it: the name is made from the key
    path = confirm.folder(tmp_path) / f"key-{key}.json"
    confirm._write(path, confirm._read(confirm.folder(tmp_path) / f"key-{stranger}.json"))
    assert ask(tmp_path, [key], lambda i: None)[0] == 2


@pytest.mark.parametrize("how, why", [
    ({"flags": confirm.USER_PRESENT}, "did not check who"), ({"host": "evil.example"}, "another address"),
    ({"origin": "https://evil.example"}, "another address"), ({"origin": f"http://{HOST}"}, "secure page"),
    ({"crossOrigin": True}, "something else"), ({"type": "webauthn.create"}, "something else"), ({"challenge": "AAAA"}, "another question")])
def test_what_the_phone_did_not_check_or_sign_for_this_page_is_refused(tmp_path, how, why):
    phone = Phone()
    set_up(tmp_path, phone)
    asked, _ = confirm.create(tmp_path, "ask", "Deploy?", allow=[confirm._b64(phone.name)])
    with pytest.raises(confirm.Refused, match=why):
        kind = {k: v for k, v in how.items() if k in ("type", "challenge")}
        if kind:   # signed correctly, over the wrong contents
            make = phone.client
            phone.client = lambda k, c, **more: make(kind.get("type", k), kind.get("challenge", c), **more)
            how = {}
        confirm.answer(tmp_path, asked, phone.sign(confirm.show(tmp_path, asked), **how))
    broken = phone.sign(confirm.show(tmp_path, asked)) if not kind else None
    if broken:
        broken["signature"] = broken["signature"][:-4] + "AAAA"
        with pytest.raises(confirm.Refused):
            confirm.answer(tmp_path, asked, broken)
    assert confirm.show(tmp_path, asked)["open"]   # a wrong answer leaves the question open


def test_a_question_is_answered_once_and_only_in_time(tmp_path):
    phone = Phone()
    set_up(tmp_path, phone)
    asked, _ = confirm.create(tmp_path, "ask", "Deploy?", allow=[confirm._b64(phone.name)])
    confirm.answer(tmp_path, asked, phone.sign(confirm.show(tmp_path, asked)))
    with pytest.raises(confirm.Refused, match="no longer open"):
        confirm.answer(tmp_path, asked, {"no": True})
    late, _ = confirm.create(tmp_path, "ask", "Deploy?", wait=-1, allow=[confirm._b64(phone.name)])
    with pytest.raises(confirm.Refused, match="no longer open"):
        confirm.answer(tmp_path, late, phone.sign(confirm.show(tmp_path, late)))
    for bad in ("", "../../tower", "x" * 22 + "/", None):
        with pytest.raises(confirm.Refused, match="no such question"):
            confirm.show(tmp_path, bad)


def test_set_up_takes_only_a_key_the_phone_checked(tmp_path):
    phone = Phone()
    asked, _ = confirm.create(tmp_path, "add", "set up")
    shown = confirm.show(tmp_path, asked)
    rsa = {**phone.make(shown), "public": confirm._b64(b"nonsense")}
    for answer, why in ((phone.make(shown, flags=0x41), "did not check who"), (rsa, "not a key"),
                        ({**phone.make(shown), "credential": "AAAA"}, "not the key the phone made"), ({}, "base64url")):
        with pytest.raises(confirm.Refused, match=why):
            confirm.answer(tmp_path, asked, answer)
    assert confirm.keys(tmp_path) == {}


def test_the_command_line(cfg, tmp_path, capsys, monkeypatch):
    from agent_tower.cli import main
    for bad in (["ask", "Deploy?"], ["ask", "Deploy?", "--key", "nope"], ["ask", "Deploy?", "--key", "0" * 32], ["ask", " ", "--key", "0" * 32]):
        assert main(["confirm", *bad]) == 2
    key = set_up(tmp_path, Phone())
    capsys.readouterr()
    assert main(["confirm", "keys"]) == 0 and key in capsys.readouterr().out
    asked, _ = confirm.create(tmp_path, "ask", "Deploy?")
    assert main(["confirm", "show", asked]) == 0 and json.loads(capsys.readouterr().out)["text"] == "Deploy?"
    assert main(["confirm", "show", "x" * 22]) == 1 and "no such question" in capsys.readouterr().out


def test_old_questions_go_and_keys_stay(tmp_path):
    import os
    key = set_up(tmp_path, Phone())
    old, _ = confirm.create(tmp_path, "ask", "old")
    for path in confirm.folder(tmp_path).iterdir():
        os.utime(path, (time.time() - 2 * confirm.KEEP_S,) * 2)
    confirm.create(tmp_path, "ask", "new")
    assert not confirm._path(tmp_path, old).exists() and key in confirm.keys(tmp_path)


def test_the_page_passes_only_a_plain_id_to_the_command(monkeypatch):
    import window_bar
    ran = []
    monkeypatch.setattr(window_bar.subprocess, "run", lambda args, **kw: ran.append(args) or type("R", (), {"stdout": "{}", "returncode": 0})())
    for bad in ("", "--key", "a b", "-" + "x" * 21, "x" * 23, None):
        assert window_bar.tower_confirm("show", bad)[0] == 404
    assert not ran and window_bar.tower_confirm("show", "x" * 22)[0] == 200 and ran[0][-2:] == ["show", "x" * 22]


def test_the_notification_opens_the_page(conn, tmp_path):
    from agent_tower import push
    seen = []
    conn.execute("INSERT INTO push_subscriptions(endpoint, p256dh, auth, created_at) VALUES ('https://push.example/1','x','y',1)")
    original, push.send_all = push.send_all, lambda c, h, message, post: seen.append(message) or {"sent": 1, "failed": 0}
    try:
        for n in "ab":
            assert push.notify(conn, tmp_path, "Deploy?", kind="confirm", force=True, url=f"/push/confirm?id={n}")["ok"]
    finally:
        push.send_all = original
    assert seen[0]["url"] == "/push/confirm?id=a" and seen[0]["tag"] != seen[1]["tag"]   # one does not replace the other
