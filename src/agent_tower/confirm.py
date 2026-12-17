"""A yes that only the user can give: `agent-tower confirm ask "Deploy X?"` asks on their phone and waits for a passkey
(fingerprint, face or the phone's code). The private key never leaves the phone, so no agent can answer, unlike a button.

`ask` checks the signature itself, against what it keeps in memory: the exact text, a fresh random number, the key it was
told to accept. The files here only carry the question to the page (browser/confirm.html) and the answer back, so editing
them gives no yes. Each yes counts once, for one text.

What it can't do: whoever can change this code, or the script that calls it, can leave the question out. And an agent can
register a key of its own; so a script names the key it accepts (`--key`, printed by `add`) and keeps that name somewhere
changes are reviewed. Register on the phone itself: a passkey made in a browser that agents drive is no protection.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
from pathlib import Path

ID = re.compile(r"[A-Za-z0-9_-]{22}")
FINGERPRINT = re.compile(r"[0-9a-f]{32}")
WAIT_S = 15 * 60
KEEP_S = 24 * 3600
POLL_S = 1
TEXT_LIMIT = 1000
USER_PRESENT, USER_VERIFIED = 0x01, 0x04


class Refused(ValueError):
    """The answer is not the user's yes to this question."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text) -> bytes:
    if not isinstance(text, str) or len(text) > 8192 or not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise Refused("not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError as error:
        raise Refused("not base64url") from error


def folder(home: Path) -> Path:
    path = Path(home) / "confirm"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _write(path: Path, data) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def keys(home: Path) -> dict[str, dict]:
    """Fingerprint -> key. The fingerprint is made from the key here, never read from the file."""
    found = {}
    for path in folder(home).glob("key-*.json"):
        key = _read(path)
        try:
            found[fingerprint(_unb64(key["public"]))] = key
        except (TypeError, KeyError, Refused):
            continue
    return found


def fingerprint(public: bytes) -> str:
    return hashlib.sha256(public).hexdigest()[:32]


def challenge(nonce: bytes, text: str) -> bytes:
    """What the phone signs: this text, asked this once."""
    return hashlib.sha256(nonce + text.encode()).digest()


def _client(data: bytes, kind: str, expected: bytes) -> str:
    """The host name the answer was given on, once the browser's own account of it fits the question."""
    try:
        client = json.loads(data)
        origin = urllib.parse.urlsplit(client["origin"])
        signed = _unb64(client["challenge"])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise Refused("not a browser's answer") from error
    if client.get("type") != kind or client.get("crossOrigin"):
        raise Refused("an answer to something else")
    if not secrets.compare_digest(signed, expected):
        raise Refused("an answer to another question")
    if not origin.hostname or (origin.scheme != "https" and origin.hostname != "localhost"):
        raise Refused("not given on a secure page")
    return origin.hostname


def _checked_by_phone(auth: bytes, host: str) -> None:
    if len(auth) < 37 or auth[:32] != hashlib.sha256(host.encode()).digest():
        raise Refused("given for another address")
    if not (auth[32] & USER_PRESENT and auth[32] & USER_VERIFIED):
        raise Refused("the phone did not check who it was (fingerprint, face or code)")


def _load(public: bytes):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_der_public_key

    try:
        key = load_der_public_key(public)
    except Exception as error:   # what it raises depends on how the bytes are broken
        raise Refused("not a key") from error
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise Refused("only ES256 keys")
    return key


def verify(answer: dict, text: str, nonce: bytes, accepted: dict[str, dict]) -> str:
    """The fingerprint of the accepted key that signed a yes to exactly this question. Anything else is Refused."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    name = next((f for f, key in accepted.items() if key.get("credential") == answer.get("credential")), None)
    if name is None:
        raise Refused("this phone is not one that may answer")
    client, auth = _unb64(answer.get("client")), _unb64(answer.get("auth"))
    host = _client(client, "webauthn.get", challenge(nonce, text))
    if host != accepted[name].get("host"):
        raise Refused("given on another address than the key was made for")
    _checked_by_phone(auth, host)
    try:
        _load(_unb64(accepted[name]["public"])).verify(
            _unb64(answer.get("signature")), auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as error:
        raise Refused("the signature is wrong") from error
    return name


def register(home: Path, request: dict, answer: dict) -> str:
    """Keep the key a phone just made, and say its fingerprint."""
    client, auth, public = (_unb64(answer.get(k)) for k in ("client", "auth", "public"))
    host = _client(client, "webauthn.create", challenge(_unb64(request["nonce"]), request["text"]))
    _checked_by_phone(auth, host)
    _load(public)
    size = int.from_bytes(auth[53:55], "big") if len(auth) > 55 else 0
    if not size or _b64(auth[55:55 + size]) != answer.get("credential"):
        raise Refused("not the key the phone made")
    name = fingerprint(public)
    _write(folder(home) / f"key-{name}.json", {"public": _b64(public), "credential": answer["credential"], "host": host,
                                              "label": str(request.get("label") or "")[:80], "created": time.time()})
    return name


# ---------------------------------------------------------------- the question, between the command and the page


def _path(home: Path, request_id: str, part: str = "ask") -> Path:
    if not isinstance(request_id, str) or not ID.fullmatch(request_id):
        raise Refused("no such question")
    return folder(home) / f"{part}-{request_id}.json"


def create(home: Path, kind: str, text: str, *, wait: float = WAIT_S, allow=(), label: str = "") -> tuple[str, bytes]:
    for old in folder(home).glob("a*-*.json"):   # ask-, answer-
        try:
            if time.time() - old.stat().st_mtime > KEEP_S:
                old.unlink()
        except OSError:
            pass   # another command was faster
    nonce = secrets.token_bytes(32)
    while (request_id := secrets.token_urlsafe(16)).startswith("-"):   # the page hands it to a command line
        pass
    _write(_path(home, request_id), {"kind": kind, "text": text, "nonce": _b64(nonce), "until": time.time() + wait,
                                     "allow": list(allow), "label": label})
    return request_id, nonce


def show(home: Path, request_id: str) -> dict:
    """What the page needs to ask. `open` False: answered, or too late."""
    request = _read(_path(home, request_id))
    if request is None:
        raise Refused("no such question")
    answered = _path(home, request_id, "answer").exists()
    return {"kind": request["kind"], "text": request["text"], "allow": request["allow"],
            "open": not answered and time.time() < request["until"], "answered": answered, "until": request["until"],
            "challenge": _b64(challenge(_unb64(request["nonce"]), request["text"]))}


def answer(home: Path, request_id: str, given: dict) -> dict:
    """The page's answer, checked here so the phone hears at once what is wrong. The command checks it again."""
    if not show(home, request_id)["open"]:
        raise Refused("this question is no longer open")
    request = _read(_path(home, request_id))
    result = {}
    if given.get("no") is True:
        given = {"no": True}
    elif request["kind"] == "add":
        result["key"] = register(home, request, given)
        given = {"key": result["key"]}
    else:
        accepted = {name: key for name, key in keys(home).items() if key.get("credential") in request["allow"]}
        verify(given, request["text"], _unb64(request["nonce"]), accepted)
        given = {k: given[k] for k in ("credential", "client", "auth", "signature")}
    _write(_path(home, request_id, "answer"), given)
    return {"ok": True, **result}


def wait_for(home: Path, request_id: str, until: float, poll: float = POLL_S) -> dict | None:
    while time.time() < until:
        found = _read(_path(home, request_id, "answer"))
        if found is not None:
            return found
        time.sleep(poll)
    return None


# ---------------------------------------------------------------- commands


def ask(home: Path, text: str, accept, send, *, wait: float = WAIT_S, poll: float = POLL_S) -> int:
    """0: the user said yes on an accepted phone. 1: no, too late, or an answer that does not hold."""
    if not text.strip() or len(text) > TEXT_LIMIT:
        print(f"the question must have 1 to {TEXT_LIMIT} characters", file=sys.stderr)
        return 2
    known = keys(home)
    accepted = {name: known[name] for name in accept if name in known}
    if not accepted:
        print("none of the accepted keys is on this tower: agent-tower confirm keys", file=sys.stderr)
        return 2
    request_id, nonce = create(home, "ask", text, wait=wait, allow=[key["credential"] for key in accepted.values()])
    until = time.time() + wait
    path = f"/push/confirm?id={request_id}"
    for host in sorted({key["host"] for key in accepted.values()}):
        print(f"Waiting for the OK on the phone: https://{host}{path}", file=sys.stderr, flush=True)
    sent = send(text, path)
    if not sent.get("ok"):
        print(f"No notification went out ({sent.get('reason') or sent.get('errors')}): open the address above on the phone", file=sys.stderr, flush=True)
    given = wait_for(home, request_id, until, poll)
    if given is None or given.get("no"):
        print("The answer was no." if given else "No answer in time.", file=sys.stderr)
        return 1
    try:
        name = verify(given, text, nonce, accepted)
    except (Refused, KeyError, TypeError) as error:
        print(f"That answer does not count: {error}", file=sys.stderr)
        return 1
    print(f"Confirmed on the phone ({accepted[name].get('label') or name}): {text}")
    return 0


def add(home: Path, label: str, send, *, wait: float = WAIT_S, poll: float = POLL_S) -> int:
    request_id, _ = create(home, "add", "Use this phone to confirm what agents may not decide", wait=wait, label=label)
    path = f"/push/confirm?id={request_id}"
    print(f"On the phone, open the tower's address with {path}", file=sys.stderr, flush=True)
    send("Set up this phone to confirm steps", path)
    given = wait_for(home, request_id, time.time() + wait, poll)
    if not given or given.get("no"):
        print("Nothing was set up.", file=sys.stderr)
        return 1
    print(given["key"])
    return 0


def cli(cfg, args) -> int:
    home = Path(cfg.home)

    def send(text, path):
        from . import db, push
        try:
            return push.notify(db.connect(cfg.db), home, text, title="Your OK?", kind="confirm", force=True, url=path)
        except Exception as error:   # the address is printed as well
            return {"ok": False, "reason": f"{type(error).__name__}: {error}"}

    if args.action == "ask":
        if len(args.args) != 1 or not args.key or not all(FINGERPRINT.fullmatch(k) for k in args.key) or not 1 <= args.minutes <= 120:
            print('agent-tower confirm ask "TEXT" --key KEY [--key KEY] [--minutes 1..120]', file=sys.stderr)
            return 2
        return ask(home, args.args[0], args.key, send, wait=args.minutes * 60)
    if args.action == "add":
        return add(home, " ".join(args.args), send, wait=args.minutes * 60)
    if args.action == "keys":
        for name, key in keys(home).items():
            print(f"{name}  {key.get('label') or '-'}  {key.get('host')}")
        return 0
    try:   # the two the page uses, through browser/window_bar.py
        request_id = args.args[0] if args.args else ""
        if args.action == "show":
            print(json.dumps(show(home, request_id)))
        else:
            given = json.load(sys.stdin)
            print(json.dumps(answer(home, request_id, given if isinstance(given, dict) else {})))
    except (Refused, KeyError, TypeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    return 0
