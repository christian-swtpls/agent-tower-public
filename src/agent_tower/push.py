"""Web Push notifications to the browser terminal, and the ping rules that trigger them.

Sending follows RFC 8030 (Web Push), RFC 8291 (payload encryption, aes128gcm) and RFC 8292 (VAPID), using only
`cryptography` (already installed with mcp, via pyjwt[crypto]) and urllib. The VAPID key is created on first use and kept at <home>/vapid.pem (mode 0600).

A ping rule (`ping_rules`) says when a session wants a push:
  input    a permission prompt or question is still open after delay_s
  done     the turn finished and nobody answered within delay_s
  blocked  the agent reported a blocker, or status blocked / failed
  run      a training run it reports on ended (finished / failed / stopped)
session_key '*' applies the rule to every session. A watch (`push_watches`, set by the remote MCP's chat bot with
`message(notify_on=...)` or `watch`) is a one-time rule of its own, titled with the client's name: reply (done),
question (input, and its question sets) or blocked. It never touches the session's ping rules. Hooks never send anything themselves: they start a detached
`agent-tower push check|fire` so a slow push service can never hold up a session.

Questions (`ask_user`, questions.py) push without a rule: kind `question`, once per set of new questions, with no
buttons. The message carries `panel: "questions"` (and `&panel=questions` in its URL), so a tap opens that tab with
its questions panel open, also when the user had closed it.

Buttons (at most two; Chrome on Android and macOS shows them, Safari and iOS don't, so every push must make sense
without them). The service worker posts a tap to the browser terminal, which runs `agent-tower push button`:
  allow / deny  answer the permission prompt the push is about: Enter on its preselected "1. Yes", or Esc. Only
                while that prompt is still on the pane; Allow only when the push shows the whole command.
                opencode: Enter on its highlighted "Allow once"; Deny is Esc, then Enter on its "Reject permission"
  mute          no pushes from that session for MUTE_S
  say:N         the agent's own button (notify_user buttons=[...]): its label is typed into the session as the
                user's next message once the session is idle
  cron:ID       a suggested action of a cron run's report (`cron_push`): cron.choose, as a click in Tower control
                would. push_buttons.asked holds {"job", "run"} for these. A tap on the body opens the job's card.
  patrol-pause  pause the patrol a chat bot just added or changed over the Tower's MCP (`patrol_written`);
                push_buttons.asked holds {"patrol"}
"""
from __future__ import annotations

import base64
import json
import math
import re
import logging
import os
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

from . import inbox

log = logging.getLogger("agent_tower.push")

KINDS = ("input", "done", "blocked", "run")
DEFAULT_DELAY_S = {"input": 30.0, "done": 60.0, "blocked": 0.0, "run": 0.0}
SUBJECT = "mailto:agent-tower@users.noreply.github.com"   # VAPID contact; push services want mailto: or https:
MIN_GAP_S = 60.0          # one push per session and kind per minute
DUPLICATE_S = 600.0       # the same text for the same session again within 10 min is dropped
MAX_PER_HOUR = 30         # across everything, so a runaway loop can't flood the phone
TTL_S = 6 * 3600
BODY_LIMIT = 180
MAX_BUTTONS = 2           # what Chrome shows (Notification.maxActions)
BUTTON_LIMIT = 24         # characters of a button label
MUTE_S = 3600.0
BUTTON_FRESH_S = 3600.0   # a prompt button older than this does nothing (the prompt is long gone)
PROMPT_OPEN = re.compile(r"Do you want to")             # Claude's permission dialog
PROMPT_YES = re.compile(r"❯\s*1\.\s*Yes\b")            # ... with the cursor on its first option, "1. Yes"
OPENCODE_COMMANDS = ("opencode", "opencode.exe")
OPENCODE_PROMPT_OPEN = re.compile(r"Permission required")
OPENCODE_REJECTING = re.compile(r"Reject permission")       # what Esc opens: Enter there rejects
SGR = re.compile(r"\x1b\[[0-9;]*m")
OPENCODE_OPTIONS = ("Allow once", "Allow always", "Reject")


CODEX_PROMPT_OPEN = re.compile(r"Would you like to (run|make|apply|allow)")   # Codex's approval dialog


def permission_on_screen(screen: str) -> bool:
    """A permission prompt is open on a pane's screen (Claude's, Codex's or OpenCode's dialog): Esc there answers it."""
    plain = SGR.sub("", screen or "")
    return bool(PROMPT_OPEN.search(plain) or CODEX_PROMPT_OPEN.search(plain) or opencode_dialog(plain))


def opencode_dialog(screen: str) -> list[str] | None:
    """The lines of opencode's open permission dialog: from its last "Permission required" through the row of its
    three options. None when there is no such block (no dialog, or a layout that splits the options, as on a
    narrow phone-width terminal: then nothing is answered from a push)."""
    lines = screen.splitlines()
    starts = [i for i, line in enumerate(lines) if OPENCODE_PROMPT_OPEN.search(SGR.sub("", line))]
    if not starts:
        return None
    for j in range(starts[-1], len(lines)):
        if all(option in SGR.sub("", lines[j]) for option in OPENCODE_OPTIONS):
            return lines[starts[-1]:j + 1]
    return None


def opencode_dialog_shows(screen: str, asked: str | None) -> bool:
    """The whole of `asked` (a command or file) is inside the open dialog. Compared without whitespace and borders,
    since a long command wraps inside the dialog's box."""
    block = opencode_dialog(screen)
    if not block or not asked or not asked.strip():
        return False
    text = "".join(re.sub(r"[┃│]", "", SGR.sub("", line)) for line in block[:-1])
    return re.sub(r"\s+", "", asked) in re.sub(r"\s+", "", text)


def opencode_allow_selected(screen: str) -> bool:
    """True when opencode's open permission dialog highlights "Allow once". The highlight is a colour, so compare:
    the selected option is styled differently from the two others, which share the unselected style (any theme)."""
    block = opencode_dialog(screen)
    for line in block[-1:] if block else []:
        last = {}
        for option in OPENCODE_OPTIONS:
            m = re.search(r"((?:\x1b\[[0-9;]*m|\s)*)" + re.escape(option), line)
            styles = SGR.findall(m.group(1)) if m else []
            last[option] = styles[-1] if styles else None
        return last["Allow once"] != last["Allow always"] and last["Allow always"] == last["Reject"]
    return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ---------------------------------------------------------------- keys


def key_path(home: Path) -> Path:
    return home / "vapid.pem"


def _private_key(home: Path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    path = key_path(home)
    if not path.exists():
        # Written whole to a temp file, then linked into place: a second process creating it at the same time
        # loses the link and uses the winner's key, and nobody ever reads a half-written file.
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def _raw_public(key) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_key(home: Path) -> str:
    """The VAPID public key as the browser's applicationServerKey (base64url, uncompressed P-256 point)."""
    return _b64(_raw_public(_private_key(home)))


def vapid_header(home: Path, endpoint: str, now: float | None = None) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    key = _private_key(home)
    u = urllib.parse.urlsplit(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": SUBJECT}
    signing = (_b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode()) + "."
               + _b64(json.dumps(claims, separators=(",", ":")).encode()))
    r, s = decode_dss_signature(key.sign(signing.encode(), ec.ECDSA(hashes.SHA256())))
    token = signing + "." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={token}, k={_b64(_raw_public(key))}"


# ---------------------------------------------------------------- encryption (RFC 8291)


def _hmac(key: bytes, data: bytes) -> bytes:
    import hmac
    import hashlib

    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(plaintext: bytes, p256dh: str, auth: str, *, salt: bytes | None = None, sender=None) -> bytes:
    """One aes128gcm record for a subscription's keys. `salt` and `sender` are for tests only."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    ua_public = _unb64(p256dh)
    auth_secret = _unb64(auth)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    as_public = _raw_public(sender)
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    shared = sender.exchange(ec.ECDH(), peer)
    ikm = _hmac(_hmac(auth_secret, shared), b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    salt = salt or os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    body = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + body


# ---------------------------------------------------------------- subscriptions


def subscribe(conn: sqlite3.Connection, sub: dict, label: str | None = None, ts: float | None = None) -> dict:
    endpoint = sub.get("endpoint")
    keys = sub.get("keys") or {}
    if not (isinstance(endpoint, str) and endpoint.startswith("https://")
            and isinstance(keys.get("p256dh"), str) and isinstance(keys.get("auth"), str)):
        raise ValueError("not a push subscription")
    conn.execute(
        "INSERT INTO push_subscriptions(endpoint, p256dh, auth, label, created_at) VALUES (?,?,?,?,?)"
        " ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh, auth=excluded.auth, label=excluded.label,"
        " last_error=NULL",
        (endpoint, keys["p256dh"], keys["auth"], (label or "")[:120] or None, ts or time.time()))
    return {"ok": True, "devices": count_subscriptions(conn)}


def unsubscribe(conn: sqlite3.Connection, endpoint: str) -> dict:
    n = conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,)).rowcount
    return {"ok": True, "removed": n, "devices": count_subscriptions(conn)}


def count_subscriptions(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]


def subscriptions(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM push_subscriptions ORDER BY created_at").fetchall()


# ---------------------------------------------------------------- sending


def _post(endpoint: str, body: bytes, headers: dict, timeout: float = 10) -> int:
    import urllib.error   # here, not at the top: hooks import this module and must start fast
    import urllib.request

    req = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def send_all(conn, home: Path, message: dict, post=_post) -> dict:
    """Encrypt `message` (JSON) for every device and send it. Gone subscriptions (404/410) are dropped."""
    data = json.dumps(message, separators=(",", ":")).encode()
    sent = failed = 0
    errors = []
    for sub in subscriptions(conn):
        try:
            body = encrypt(data, sub["p256dh"], sub["auth"])
            status = post(sub["endpoint"], body, {
                "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                "TTL": str(TTL_S), "Urgency": "high", "Authorization": vapid_header(home, sub["endpoint"])})
        except Exception as e:   # one bad device must not stop the others
            status, err = 0, f"{type(e).__name__}: {e}"
        else:
            err = None if 200 <= status < 300 else f"HTTP {status}"
        if err is None:
            sent += 1
            conn.execute("UPDATE push_subscriptions SET last_ok_at=?, last_error=NULL WHERE endpoint=?",
                         (time.time(), sub["endpoint"]))
        elif status in (404, 410):
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (sub["endpoint"],))
            errors.append(f"{sub['label'] or 'device'}: gone, removed")
        else:
            failed += 1
            conn.execute("UPDATE push_subscriptions SET last_error=? WHERE endpoint=?", (err[:300], sub["endpoint"]))
            errors.append(f"{sub['label'] or 'device'}: {err}")
            log.warning("push to %s failed: %s", sub["label"] or sub["endpoint"][:40], err)
    return {"sent": sent, "failed": failed, "errors": errors}


# push_log.sent: -1 while a push is on its way (it counts for the limits already), then the devices reached.
def _skip_reason(conn, session_key: str | None, kind: str, body: str, now: float) -> str | None:
    if session_key and conn.execute("SELECT 1 FROM push_mutes WHERE session_key=? AND until>?",
                                    (session_key, now)).fetchone():
        return "muted from a notification button"
    if conn.execute("SELECT COUNT(*) FROM push_log WHERE ts>? AND sent!=0", (now - 3600,)).fetchone()[0] >= MAX_PER_HOUR:
        return f"over {MAX_PER_HOUR} pushes in the last hour"
    if session_key is None:
        return None
    if conn.execute("SELECT 1 FROM push_log WHERE session_key=? AND kind=? AND ts>? AND sent!=0",
                    (session_key, kind, now - MIN_GAP_S)).fetchone():
        return f"a {kind} push for this session went out less than {MIN_GAP_S:.0f}s ago"
    # Only what agents write themselves repeats by mistake; a rule's text (same task, same prompt) legitimately
    # repeats on the next turn.
    if kind not in KINDS and conn.execute("SELECT 1 FROM push_log WHERE session_key=? AND body=? AND ts>? AND sent!=0",
                                          (session_key, body, now - DUPLICATE_S)).fetchone():
        return "the same message went out in the last 10 minutes"
    return None


def _open_permission(conn, key: str) -> sqlite3.Row | None:
    """The session's open permission prompt that names its tool (a PermissionRequest), if any."""
    return conn.execute("SELECT * FROM notifications WHERE session_key=? AND kind='permission' AND resolved_at IS NULL"
                        " AND tool IS NOT NULL ORDER BY id DESC LIMIT 1", (key,)).fetchone()


def _pending_tool(conn, key: str) -> tuple[str, str] | None:
    """(tool, what it does) of the one tool call this session started and that has not finished: the tool a
    permission prompt is for when Claude sent only a generic Notification. None if there are none or several."""
    from .store import tool_detail
    last_prompt = conn.execute("SELECT max(ts) FROM events WHERE agent_key=? AND event_type='UserPromptSubmit'",
                               (key,)).fetchone()[0] or 0
    pending = conn.execute(
        "SELECT payload FROM events e WHERE agent_key=? AND event_type='PreToolUse' AND ts>=? AND tool_use_id IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM events f WHERE f.agent_key=e.agent_key AND f.tool_use_id=e.tool_use_id"
        " AND f.event_type IN ('PostToolUse', 'PostToolUseFailure'))", (key, last_prompt)).fetchall()
    if len(pending) != 1:
        return None
    try:
        p = json.loads(pending[0]["payload"])
    except (TypeError, ValueError):
        return None
    detail = tool_detail(p.get("tool_name"), p.get("tool_input"))
    return (p.get("tool_name"), detail) if p.get("tool_name") and detail else None


def _asked(conn, key: str) -> tuple[str, str] | None:
    """(tool, command or file) of the session's open permission prompt, if the tower knows it. A subagent's prompt
    shown on the session (opencode) is ("Subagent", what it asks)."""
    sub = conn.execute("SELECT body FROM notifications WHERE session_key=? AND kind='permission' AND resolved_at IS NULL"
                       " AND body LIKE ? ORDER BY id DESC LIMIT 1", (key, inbox.SUBAGENT_PERMISSION + "%")).fetchone()
    if sub is not None:
        return "Subagent", sub["body"].removeprefix(inbox.SUBAGENT_PERMISSION)
    perm = _open_permission(conn, key)
    if perm is not None:
        return perm["tool"], (perm["body"] or "").removeprefix("Permission: ")
    if conn.execute("SELECT 1 FROM notifications WHERE session_key=? AND kind='permission' AND resolved_at IS NULL",
                    (key,)).fetchone():
        return _pending_tool(conn, key)
    return None


def _buttons(conn, session_key: str | None, kind: str, body: str, whole: bool, labels: list[str] | None) -> list:
    """[[action, title], ...] for a push; `whole` says the body was not cut to BODY_LIMIT."""
    if labels:
        clean = [" ".join(str(label).split())[:BUTTON_LIMIT] for label in labels]
        return [[f"say:{i}", label] for i, label in enumerate(clean) if label][:MAX_BUTTONS]
    if not session_key or kind == "test":
        return []
    if kind == "input":
        asked = _asked(conn, session_key)
        if asked is not None:
            # Allow only when the user can read what they allow: the whole command, in the push itself. Never for a
            # subagent's prompt: the main session's pending call is the subagent itself, not what it asks.
            if asked[0] != "Subagent" and whole and not asked[1].endswith("…") and asked[1] in body:
                return [["allow", "Allow"], ["deny", "Deny"]]
            return [["deny", "Deny"], ["mute", "Mute 1h"]]
    return [["mute", "Mute 1h"]]


def notify(conn, home: Path, body: str, *, title: str | None = None, session_key: str | None = None,
           kind: str = "manual", force: bool = False, post=_post, now: float | None = None,
           buttons: list[str] | None = None, url: str | None = None, actions: list | None = None,
           about: str | None = None, cron: str | None = None, panel: str | None = None) -> dict:
    """Push one notification to every subscribed device, unless rate limits say no (force skips them).
    `buttons`: up to two labels the agent offers (see the module doc); other pushes get theirs by kind.
    `url`: a page of the tower a tap opens instead of the terminal (confirm.py).
    `panel`: a panel of the tab a tap opens as well ("questions")."""
    now = now or time.time()
    body = " ".join(str(body or "").split())
    whole = len(body) <= BODY_LIMIT
    body = body[:BODY_LIMIT] or "(no message)"
    where = tab_of(conn, session_key) if session_key else {}
    title = (title or where.get("name") or "Agent Tower")[:80]
    # A cron job muted in Tower control (🔕): its runs' pushes wait until the mute ends.
    job = cron or next((n.strip()[1:].lstrip("\ufe0f").strip() for n in (where.get("name"), title)
                        if n and n.strip().startswith(("◷", "⏰"))), None)
    if job and not force and home is not None:
        from . import cron as cron_mod
        if cron_mod.job_muted(home, job, now):
            _record(conn, session_key, kind, body, now, "muted: patrol muted in Tower control")
            return {"ok": False, "sent": 0, "reason": f"patrol {job!r} is muted"}
    if not count_subscriptions(conn):
        _record(conn, session_key, kind, body, now, "off: no device")
        return {"ok": False, "sent": 0, "reason": "no device has notifications on (tab menu → Notifications)"}
    # Check the limits and reserve the push_log row in one write transaction, so two detached workers started
    # together (a blocker plus status blocked, say) can't both pass the limits before either has logged.
    conn.execute("BEGIN IMMEDIATE")
    try:
        reason = None if force else _skip_reason(conn, session_key, kind, body, now)
        actions = [] if reason else (actions[:MAX_BUTTONS] if actions is not None
                                     else _buttons(conn, session_key, kind, body, whole, buttons))
        row = None if reason else conn.execute(
            "INSERT INTO push_log(ts, session_key, kind, title, body, sent, failed) VALUES (?,?,?,?,?,-1,0)",
            (now, session_key, kind, title, body)).lastrowid
        if actions:
            asked = _asked(conn, session_key) if any(a == "allow" for a, _ in actions) else None
            conn.execute("INSERT INTO push_buttons(push_id, buttons, asked) VALUES (?,?,?)",
                         (row, json.dumps(actions), about if about is not None else asked[1] if asked else None))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    if reason:
        _record(conn, session_key, kind, body, now, f"skipped: {reason}")
        return {"ok": False, "sent": 0, "reason": f"skipped: {reason}"}
    page, url = url, "/"
    if not page and where.get("page"):   # a session in a web tower's tab (web_tabs.py): its tab there
        page = where["page"] + (f"&panel={urllib.parse.quote(panel)}" if panel else "")
    if where.get("session"):
        url = "/?arg=" + urllib.parse.quote(where["session"])
    if where.get("window"):
        url += "#window=" + urllib.parse.quote(where["window"], safe="@")
        if panel:
            url += "&panel=" + urllib.parse.quote(panel)
    message = {"title": title, "body": body, "url": page or url, "tag": f"{session_key or 'tower'}:{kind}" + (f":{page}" if page else ""),
               "window": where.get("window"), "session": where.get("session"), "id": row,
               "actions": [{"action": action, "title": label} for action, label in actions]}
    if cron:
        message["cron"] = cron
    if panel:
        message["panel"] = panel
    try:
        result = send_all(conn, home, message, post=post)
    except BaseException:
        conn.execute("UPDATE push_log SET sent=0 WHERE id=?", (row,))
        raise
    conn.execute("UPDATE push_log SET sent=?, failed=? WHERE id=?", (result["sent"], result["failed"], row))
    _record(conn, session_key, kind, body, now,
            f"sent {result['sent']}" + (f", {result['failed']} failed" if result.get("failed") else ""))
    return {"ok": result["sent"] > 0, **result}


def _record(conn, session_key: str | None, kind: str, body: str, now: float, outcome: str) -> None:
    """Keep the push on the session's notifications: on the prompt or finished turn it was about, or as a ping."""
    if not session_key:
        return
    try:
        target = inbox.latest(conn, session_key, (*inbox.BLOCKING, inbox.QUESTIONS) if kind == "input"
                              else (inbox.QUESTIONS,) if kind == "question" else ("turn_done",)) \
            if kind in ("input", "done", "question") else None
        if target is not None:
            conn.execute("UPDATE notifications SET push=? WHERE id=?", (outcome, target["id"]))
        else:
            inbox.add(conn, session_key, "ping", body, now, push=outcome)
    except sqlite3.Error:
        log.exception("could not record the push for %s", session_key)


# ---------------------------------------------------------------- where a session lives


def _tmux(*args: str) -> str:
    try:
        r = subprocess.run(("tmux", *args), capture_output=True, text=True, timeout=2)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def tab_of(conn, session_key: str) -> dict:
    """The session's tmux tab: name, window id and base session (for the click-through URL)."""
    row = conn.execute("SELECT a.tmux_pane, a.title, a.project_path, o.current FROM agents a"
                       " LEFT JOIN objectives o ON o.agent_key=a.key WHERE a.key=?", (session_key,)).fetchone()
    if not row:
        return {}
    out: dict[str, Any] = {}
    if row["tmux_pane"]:
        line = _tmux("display-message", "-p", "-t", row["tmux_pane"], "#{session_name}\t#{window_id}\t#{window_name}")
        parts = line.split("\t")
        if len(parts) == 3:
            out = {"session": parts[0].split("__", 1)[0], "window": parts[1], "name": parts[2]}
    else:
        from . import web_tabs
        page = web_tabs.page_for(session_key)
        if page:
            out["page"] = page
    if not out.get("name"):
        out["name"] = row["title"] or (Path(row["project_path"]).name if row["project_path"] else None) \
            or (row["current"] or "")[:60] or session_key[:8]
    return out


# ---------------------------------------------------------------- ping rules


def set_rules(conn, session_key: str, kinds: list[str], *, delay_s: float | None = None, once: bool = False,
              hours: float | None = 24, note: str | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    bad = [k for k in kinds if k not in KINDS]
    if bad or not kinds:
        raise ValueError(f"kinds must be some of {', '.join(KINDS)}")
    for kind in kinds:
        conn.execute("DELETE FROM ping_rules WHERE session_key=? AND kind=?", (session_key, f"-{kind}"))
        delay = DEFAULT_DELAY_S[kind] if delay_s is None else max(0.0, float(delay_s))
        conn.execute(
            "INSERT INTO ping_rules(session_key, kind, delay_s, once, note, created_at, expires_at)"
            " VALUES (?,?,?,?,?,?,?) ON CONFLICT(session_key, kind) DO UPDATE SET delay_s=excluded.delay_s,"
            " once=excluded.once, note=excluded.note, created_at=excluded.created_at, expires_at=excluded.expires_at",
            (session_key, kind, delay, int(once), (note or "")[:300] or None, now, now + hours * 3600 if hours else None))
    return {"ok": True, "rules": list_rules(conn, session_key, now=now)}


def clear_rules(conn, session_key: str, kinds: list[str] | None = None, now: float | None = None) -> dict:
    """Remove a session's rules. For a single session this also mutes the everyone ('*') rules of those kinds,
    so "stop pinging me" holds in that session even when a rule for every session exists."""
    kinds = [k for k in (kinds or []) if k != "all"] if kinds and "all" not in kinds else list(KINDS)
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        raise ValueError(f"kinds must be some of {', '.join(KINDS)} (or all)")
    marks = ",".join("?" * len(kinds))
    n = conn.execute(f"DELETE FROM ping_rules WHERE session_key=? AND kind IN ({marks})", (session_key, *kinds)).rowcount
    muted = []
    if session_key != "*":
        for (kind,) in conn.execute(f"SELECT kind FROM ping_rules WHERE session_key='*' AND kind IN ({marks})",
                                    kinds).fetchall():
            conn.execute("INSERT OR REPLACE INTO ping_rules(session_key, kind, delay_s, once, created_at)"
                         " VALUES (?,?,0,0,?)", (session_key, f"-{kind}", now or time.time()))
            muted.append(kind)
    return {"ok": True, "removed": n, **({"muted_everyone_rules": muted} if muted else {})}


def list_rules(conn, session_key: str | None = None, now: float | None = None) -> list[dict]:
    now = now or time.time()
    conn.execute("DELETE FROM ping_rules WHERE expires_at IS NOT NULL AND expires_at<?", (now,))
    q, args = "SELECT * FROM ping_rules", ()
    if session_key:
        q, args = q + " WHERE session_key IN (?, '*')", (session_key,)
    return [{"session": r["session_key"], "kind": r["kind"].lstrip("-"),
             **({"muted": True} if r["kind"].startswith("-") else {}),
             "delay_s": r["delay_s"], "once": bool(r["once"]),
             "note": r["note"], "expires_in_h": round((r["expires_at"] - now) / 3600, 1) if r["expires_at"] else None}
            for r in conn.execute(q + " ORDER BY session_key, kind", args)]


def rule_for(conn, session_key: str, kind: str, now: float | None = None) -> sqlite3.Row | None:
    """This session's own rule for `kind`, else the everyone rule ('*')."""
    now = now or time.time()
    if conn.execute("SELECT 1 FROM ping_rules WHERE session_key=? AND kind=?", (session_key, f"-{kind}")).fetchone():
        return None   # this session turned the everyone rule off
    return conn.execute(
        "SELECT * FROM ping_rules WHERE kind=? AND session_key IN (?, '*')"
        " AND (expires_at IS NULL OR expires_at>=?) ORDER BY session_key='*' LIMIT 1",
        (kind, session_key, now)).fetchone()


def has_rules(conn) -> bool:
    return conn.execute("SELECT 1 FROM ping_rules LIMIT 1").fetchone() is not None


# ---------------------------------------------------------------- watches (the remote MCP's chat bot)

# What a watch is on, in the remote tools' words, and the rule kind each uses.
WATCH_ON = {"reply": "done", "question": "input", "blocked": "blocked"}
WATCH_WORD = {kind: word for word, kind in WATCH_ON.items()}
# The owner is away from the tab, so a watch fires sooner than a ping rule; a short delay still drops a turn that
# ends only to take the next queued message at once.
WATCH_DELAY_S = {"done": 5.0, "input": 10.0, "blocked": 0.0}
WATCH_MAX_H = 72.0


def set_watch(conn, session_key: str, on: list[str], client: str, *, hours: float = 24,
              message_id: int | None = None, now: float | None = None) -> list[dict]:
    """A one-time push to the owner, titled `client`, when the session ends a turn (reply), asks (question) or is
    blocked. `message_id`: reply waits for the turn that took that message. Replaces this client's watch of the same
    kind on that session; `on=[]` removes this client's watches there."""
    now = now or time.time()
    bad = [w for w in on if w not in WATCH_ON]
    if bad:
        raise ValueError(f"on is some of {', '.join(WATCH_ON)}")
    try:
        hours = float(hours)
    except (TypeError, ValueError):
        hours = 24.0
    if not math.isfinite(hours):   # NaN would store a watch that never ends (NaN compares false)
        hours = 24.0
    hours = min(max(hours, 0.05), WATCH_MAX_H)
    if not on:
        conn.execute("DELETE FROM push_watches WHERE session_key=? AND client=?", (session_key, client))
    for word in dict.fromkeys(on):
        conn.execute(
            "INSERT INTO push_watches(session_key, kind, client, message_id, created_at, expires_at) VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(session_key, kind, client) DO UPDATE SET message_id=excluded.message_id,"
            " created_at=excluded.created_at, expires_at=excluded.expires_at",
            (session_key, WATCH_ON[word], client, message_id if word == "reply" else None, now, now + hours * 3600))
    return watches(conn, session_key, now=now)


def watches(conn, session_key: str | None = None, now: float | None = None) -> list[dict]:
    """The active watches (expired ones are dropped), oldest first."""
    now = now or time.time()
    conn.execute("DELETE FROM push_watches WHERE expires_at<?", (now,))
    q, args = "SELECT * FROM push_watches", ()
    if session_key:
        q, args = q + " WHERE session_key=?", (session_key,)
    return [{"session": r["session_key"], "on": WATCH_WORD[r["kind"]], "by": r["client"],
             **({"message": r["message_id"]} if r["message_id"] else {}),
             "expires_in_h": round((r["expires_at"] - now) / 3600, 1)}
            for r in conn.execute(q + " ORDER BY id", args)]


def _watch_rows(conn, key: str, kind: str, now: float | None = None) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM push_watches WHERE session_key=? AND kind=? AND expires_at>=? ORDER BY id",
                        (key, kind, now or time.time())).fetchall()


def _watch_waits(conn, w, since: float) -> bool:
    """A reply watch whose message had not arrived when this turn ended: the turn was an earlier one."""
    if w["kind"] != "done" or not w["message_id"]:
        return False
    m = conn.execute("SELECT state, delivered_at FROM session_messages WHERE id=?", (w["message_id"],)).fetchone()
    return m is not None and (m["state"] != "delivered" or (m["delivered_at"] or 0) > since)


def _watch_body(conn, key: str, kind: str, detail: str | None) -> str:
    name = tab_of(conn, key).get("name") or key[:8]
    a = conn.execute("SELECT last_message, observed_wait FROM agents WHERE key=?", (key,)).fetchone()
    if kind == "done":
        first = next((line.strip() for line in ((a and a["last_message"]) or "").splitlines() if line.strip()), "")
        return f"{name} replied: {first}" if first else f"{name} finished its turn"
    if kind == "input":
        if detail:
            return f"{name} asks {detail}"
        asked = _asked(conn, key)
        if asked is not None:
            return f"{name} needs you: {asked[0]}: {asked[1]}"
        return f"{name} needs you: " + ((a and a["observed_wait"]) or "a prompt is open").split(": ", 1)[-1]
    return f"{name}: {detail}" if detail else f"{name} is blocked"


def fire_watches(conn, home: Path, key: str, kind: str, detail: str | None = None, *, since: float | None = None,
                 post=_post, now: float | None = None) -> dict:
    """Send the session's watches of `kind`, one push each, and drop them: a watch pushes once, also when the push was
    skipped (muted, rate limit, no device). The session's mute and the push limits apply as for any push."""
    results = []
    for w in _watch_rows(conn, key, kind, now=now):
        if w["message_id"] and conn.execute("SELECT 1 FROM session_messages WHERE id=? AND state='failed'",
                                            (w["message_id"],)).fetchone():
            conn.execute("DELETE FROM push_watches WHERE id=?", (w["id"],))   # no turn will take it
            continue
        if since is not None and _watch_waits(conn, w, since):
            continue
        if not conn.execute("DELETE FROM push_watches WHERE id=?", (w["id"],)).rowcount:
            continue   # another worker sent it
        body = _watch_body(conn, key, kind, detail)
        extra = {"actions": [], "panel": "questions"} if kind == "input" and detail else {}
        results.append(notify(conn, home, body, title=w["client"], session_key=key,
                              kind="question" if extra else kind, post=post, now=now, **extra))
    if not results:
        return {"ok": False, "sent": 0, "reason": f"no {kind} watch due"}
    return {"ok": any(r.get("ok") for r in results), "sent": sum(r.get("sent", 0) for r in results),
            "results": results}


def check_watch(conn, home: Path, key: str, kind: str, since: float, *, post=_post, now: float | None = None) -> dict:
    """Run after the watch's delay: push only if the session is still where the event left it (as check())."""
    a = conn.execute("SELECT status, ended_at FROM agents WHERE key=?", (key,)).fetchone()
    if a is None or a["ended_at"]:
        return {"ok": False, "reason": "session gone"}
    if _moved_on(conn, key, since):
        return {"ok": False, "reason": "the session moved on"}
    if kind == "input" and a["status"] != "waiting":
        return {"ok": False, "reason": "no prompt open any more"}
    if kind == "done" and a["status"] != "idle":
        return {"ok": False, "reason": "not idle"}
    return fire_watches(conn, home, key, kind, since=since, post=post, now=now)


def has_watch(conn, key: str, kind: str) -> bool:
    try:
        return bool(_watch_rows(conn, key, kind))
    except sqlite3.OperationalError:   # a DB from before the table (a hook racing the migration)
        return False


def hook_trigger(ev: str, p: dict) -> str | None:
    """Which delayed check a main-session hook event should start, if any."""
    if p.get("agent_id"):
        return None
    if ev == "Stop":
        return "done"
    if ev == "PermissionRequest":
        return "input"
    if ev == "Notification" and p.get("notification_type") in ("permission_prompt", "elicitation_dialog",
                                                                 "subagent_permission"):
        return "input"
    return None


def _moved_on(conn, key: str, since: float) -> bool:
    """Anything happened in the session after `since` other than notifications about the same prompt. A newer
    permission prompt counts (the push was about an earlier one), and so does a subagent's prompt (opencode)."""
    return conn.execute(
        "SELECT 1 FROM events WHERE agent_key=? AND source='hook' AND ts>?"
        " AND (event_type != 'Notification'"
        "      OR CASE WHEN json_valid(payload) THEN json_extract(payload, '$.notification_type') END"
        "         IN ('subagent_permission', 'permission_answered', 'question_answered'))"
        " LIMIT 1", (key, since + 1e-3)).fetchone() is not None


def _detail(conn, key: str, kind: str, detail: str | None) -> str:
    a = conn.execute("SELECT * FROM agents WHERE key=?", (key,)).fetchone()
    if detail:
        return detail
    if a is None:
        return kind
    if kind == "input":
        asked = _asked(conn, key)
        if asked is not None:   # names the command; observed_wait may be Claude's generic prose
            return f"Needs you: {asked[0]}: {asked[1]}"
        return "Needs you: " + (a["observed_wait"] or "a prompt is open").split(": ", 1)[-1]
    if kind == "done":
        if a["waiting_for"]:
            return "Waiting for you: " + a["waiting_for"]
        turn = inbox.latest(conn, key, ("turn_done",))
        if turn is not None and turn["body"] and turn["body"].endswith("?"):
            return "Asks: " + turn["body"]
        return "Turn finished: " + (a["current_task"] or (turn["body"] if turn is not None else None)
                                    or a["last_message"] or "ready for your next message")
    return kind


def _fire(conn, home: Path, key: str, kind: str, detail: str | None, post=_post, now: float | None = None) -> dict:
    rule = rule_for(conn, key, kind, now=now)
    if rule is None:
        return {"ok": False, "reason": f"no {kind} rule"}
    if rule["once"] and not conn.execute("DELETE FROM ping_rules WHERE id=?", (rule["id"],)).rowcount:
        return {"ok": False, "reason": "another worker took this once-rule"}
    body = _detail(conn, key, kind, detail)
    if rule["note"]:
        body = f"{body} ({rule['note']})"
    result = notify(conn, home, body, session_key=key, kind=kind, post=post, now=now)
    if rule["once"] and not result.get("sent"):   # nothing went out: keep the rule for next time
        conn.execute("INSERT OR IGNORE INTO ping_rules(session_key, kind, delay_s, once, note, created_at, expires_at)"
                     " VALUES (?,?,?,?,?,?,?)", tuple(rule[c] for c in ("session_key", "kind", "delay_s", "once",
                                                                         "note", "created_at", "expires_at")))
    return result


def check(conn, home: Path, key: str, kind: str, since: float, *, post=_post, now: float | None = None) -> dict:
    """Run after the rule's delay: push only if the session is still where the event left it."""
    a = conn.execute("SELECT status, ended_at FROM agents WHERE key=?", (key,)).fetchone()
    if a is None or a["ended_at"]:
        return {"ok": False, "reason": "session gone"}
    if _moved_on(conn, key, since):
        return {"ok": False, "reason": "the session moved on"}
    if kind == "input" and a["status"] != "waiting":
        return {"ok": False, "reason": "no prompt open any more"}
    if kind == "done" and a["status"] != "idle":
        return {"ok": False, "reason": "not idle"}
    return _fire(conn, home, key, kind, None, post=post, now=now)


def fire(conn, home: Path, key: str, kind: str, detail: str | None = None, *, post=_post) -> dict:
    return _fire(conn, home, key, kind, detail, post=post)


# ---------------------------------------------------------------- buttons


def press(conn, push_id: int, action: str, *, now: float | None = None, spawn=None, home: Path | None = None) -> dict:
    """A notification button was tapped. Acts only if the push offered that button and, for a prompt's buttons,
    only while that prompt is still open on the session's pane. The result's `text` is shown on failure."""
    now = now or time.time()
    row = conn.execute("SELECT l.*, b.buttons, b.asked FROM push_log l JOIN push_buttons b ON b.push_id=l.id"
                       " WHERE l.id=?",
                       (push_id,)).fetchone()
    offered = dict(json.loads(row["buttons"] or "[]")) if row is not None and row["buttons"] else {}
    if action not in offered:
        if row is not None and row["buttons"] is not None and (action in ("allow", "deny") or action.startswith("say:")):
            return {"ok": False, "text": f"{row['title']}: already answered from this notification. Nothing more was sent."}
        return {"ok": False, "text": "That button is no longer active."}
    key = row["session_key"]
    if action.startswith("cron:"):
        return _press_cron(conn, push_id, row, offered, action, now, home, spawn)
    if action == PATROL_PAUSE:
        return _press_patrol_pause(conn, push_id, row, offered)
    if action == "mute":
        conn.execute("INSERT INTO push_mutes(session_key, until) VALUES (?,?)"
                     " ON CONFLICT(session_key) DO UPDATE SET until=excluded.until", (key, now + MUTE_S))
        return {"ok": True, "text": f"No notifications from {row['title']} for {MUTE_S / 3600:.0f} h."}
    a = conn.execute("SELECT * FROM agents WHERE key=?", (key,)).fetchone()
    from . import web_tabs
    pane = (a["tmux_pane"] or web_tabs.pane_for(a["session_id"])) if a is not None else None
    if a is None or a["ended_at"] or not pane:
        return {"ok": False, "text": f"{row['title']}: the session is gone."}
    if action.startswith("say:"):
        if not _use(conn, push_id, row["buttons"], offered):
            return {"ok": False, "text": "That button was already used."}
        text = f'[notification button] {offered[action]} (on: "{row["body"]}")'
        (spawn or _spawn_type)(pane, text)
        return {"ok": True, "text": f"{row['title']} gets \"{offered[action]}\" as your next message."}
    if action not in ("allow", "deny"):
        return {"ok": False, "text": "Unknown button."}
    asked = _asked(conn, key)
    if now - row["ts"] > BUTTON_FRESH_S or a["status"] != "waiting" or _moved_on(conn, key, row["ts"]) \
            or asked is None:
        return {"ok": False, "text": f"{row['title']}: that prompt is no longer open. Nothing was answered."}
    if web_tabs.is_web(pane):   # no screen to read: OpenCode's API says what is open and takes the answer
        if not _use(conn, push_id, row["buttons"], offered):
            return {"ok": False, "text": "That button was already used."}
        if web_tabs.answer_permission(a["session_id"], action == "allow") is None:
            return {"ok": False, "text": f"{row['title']}: that prompt is no longer open. Nothing was answered."}
        return {"ok": True, "text": f"{row['title']}: {'allowed' if action == 'allow' else 'denied'}."}
    if _tmux("display", "-p", "-t", pane, "#{pane_current_command}") in OPENCODE_COMMANDS:
        return _press_opencode(conn, push_id, row, offered, pane, action, asked)
    screen = _tmux("capture-pane", "-p", "-t", pane)
    flat = " ".join(screen.split())
    shows = " ".join(asked[1].split())[:40] in flat   # the start of the command: long ones wrap on screen
    if not PROMPT_OPEN.search(screen) or (action == "allow" and not (PROMPT_YES.search(screen) and shows)):
        return {"ok": False, "text": f"{row['title']}: the prompt on screen isn't the one notified. Open the tab."}
    if not _use(conn, push_id, row["buttons"], offered):
        return {"ok": False, "text": "That button was already used."}
    _tmux("send-keys", "-t", pane, "Enter" if action == "allow" else "Escape")
    return {"ok": True, "text": f"{row['title']}: {'allowed' if action == 'allow' else 'denied'}."}


def _press_cron(conn, push_id: int, row, offered: dict, action: str, now: float, home: Path | None, spawn) -> dict:
    from . import cron
    try:
        about = json.loads(row["asked"] or "{}")
    except ValueError:
        about = {}
    if home is None or not isinstance(about, dict) or not about.get("job"):
        return {"ok": False, "text": "That button is no longer active."}
    if not _use(conn, push_id, row["buttons"], offered):
        return {"ok": False, "text": "That button was already used."}
    acts = about.get("acts") or []
    try:
        item, act = acts[int(action.split(":", 1)[1])]
    except (ValueError, IndexError, TypeError):
        return {"ok": False, "text": "That button is no longer active."}
    out = cron.choose(home, about["job"], item, act, now=now, by="push", spawn=spawn)
    if out.get("stale"):
        conn.execute("UPDATE push_buttons SET buttons=? WHERE push_id=?", (row["buttons"], push_id))   # still usable
        return {"ok": False, "text": f"{about['job']}: {out['text']} Open its card in Tower control to decide."}
    return {"ok": bool(out.get("ok")), "text": f"{about['job']}: {out.get('text', '')}"}


PATROL_PAUSE = "patrol-pause"


def patrol_written(conn, home: Path, job: str, client: str, edited: bool, when: str, prompt: str,
                   post=_post, verb: str | None = None) -> dict:
    """A chat bot added, changed or resumed (verb) a patrol over the Tower's MCP (mcp_remote): tell the user, with its
    schedule and the first line of its prompt, and a button that pauses it. Always sent (force): it runs unattended."""
    first = next((line.strip() for line in str(prompt or "").splitlines() if line.strip()), "")
    body = f"{client} {verb or ('changed' if edited else 'added')} patrol {job!r}, {when}: {first}"
    return notify(conn, home, body, title="◷ Patrol by your chat bot", kind="patrol", force=True, post=post,
                  actions=[[PATROL_PAUSE, "Pause it"]], about=json.dumps({"patrol": job}), cron=job,
                  url="/#cron=" + urllib.parse.quote(job))


def _press_patrol_pause(conn, push_id: int, row, offered: dict) -> dict:
    from . import cron
    try:
        job = (json.loads(row["asked"] or "{}") or {}).get("patrol")
    except (ValueError, AttributeError):
        job = None
    if not job:
        return {"ok": False, "text": "That button is no longer active."}
    if not _use(conn, push_id, row["buttons"], offered):
        return {"ok": False, "text": "That button was already used."}
    out = cron.pause_job(job)
    return {"ok": bool(out.get("ok")), "text": f"Patrol {job!r} paused." if out.get("ok") else out.get("error", "")}


def cron_push(conn, home: Path, job: str, run_at: float, post=_post) -> dict:
    """A patrol's run opened focusons, or reported warn/fail: push its headline, with the actions of what it opened as
    buttons (do and drop; a link needs a page, so it is on the card only). A tap on the body opens its card."""
    from . import cron
    st = cron.read_state(home).get(job) or {}
    view = cron.clean_report(st.get("report"))
    if not view:
        return {"ok": False, "sent": 0, "reason": "no report"}
    pairs = [(f, a) for f, a in cron.open_choices(st, offered=float(run_at)) if f["id"] != cron.JOB_ITEM]
    if not pairs and not cron.report_alert(st):
        return {"ok": False, "sent": 0, "reason": "nothing new"}
    tapped = [(f, a) for f, a in pairs if a["kind"] != "link"][:MAX_BUTTONS]
    buttons = [[f"cron:{n}", a["label"][:BUTTON_LIMIT]] for n, (f, a) in enumerate(tapped)]
    opened = {f["id"]: f["what"] for f, a in pairs}
    body = (next(iter(opened.values())) if len(opened) == 1 else view.get("headline") or view["message"]
            or f"{len(opened)} focusons")
    return notify(conn, home, body, title=f"◷ {job}", kind="cron", post=post, actions=buttons,
                  about=json.dumps({"job": job, "run": view["at"], "acts": [[f["id"], a["id"]] for f, a in tapped]}),
                  cron=job, url="/#cron=" + urllib.parse.quote(job))


def _press_opencode(conn, push_id: int, row, offered: dict, pane: str, action: str, asked) -> dict:
    styled = _tmux("capture-pane", "-e", "-p", "-t", pane)
    # Allow: the push's own command, whole, inside the open dialog, with "Allow once" highlighted in it. Never for a
    # subagent's prompt (only Deny is offered for one).
    allowed = (asked[0] != "Subagent" and opencode_dialog_shows(styled, row["asked"])
               and opencode_allow_selected(styled))
    if opencode_dialog(styled) is None or (action == "allow" and not allowed):
        return {"ok": False, "text": f"{row['title']}: the prompt on screen isn't the one notified. Open the tab."}
    if not _use(conn, push_id, row["buttons"], offered):
        return {"ok": False, "text": "That button was already used."}
    if action == "allow":
        _tmux("send-keys", "-t", pane, "Enter")
        return {"ok": True, "text": f"{row['title']}: allowed."}
    _tmux("send-keys", "-t", pane, "Escape")
    for _ in range(10):   # Esc opens "Reject permission" (room for feedback); Enter there rejects
        time.sleep(0.1)
        if OPENCODE_REJECTING.search(_tmux("capture-pane", "-p", "-t", pane)):
            _tmux("send-keys", "-t", pane, "Enter")
            return {"ok": True, "text": f"{row['title']}: denied."}
    return {"ok": False, "text": f"{row['title']}: opencode didn't show its reject box. Open the tab."}


def _use(conn, push_id: int, was: str, offered: dict) -> bool:
    """Take the push's answer buttons away, once: a second tap (or the other button) must never answer a later
    prompt or send twice. Mute stays. False if another tap got there first."""
    left = json.dumps([[k, v] for k, v in offered.items() if k == "mute"])
    return conn.execute("UPDATE push_buttons SET buttons=? WHERE push_id=? AND buttons=?",
                        (left, push_id, was)).rowcount == 1


def _spawn_type(pane: str, text: str) -> None:
    """Type `text` into the pane once its agent is idle, from a detached worker (it may wait for the turn to end)."""
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "push", "type", pane, text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start the typing worker for %s", pane)


# ---------------------------------------------------------------- detached workers


def spawn(*args: str) -> None:
    """Start `agent-tower push <args>` detached, so the hook or MCP call returns at once."""
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "push", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start push %s", args[:1])


def after_hook(conn, key: str, ev: str, p: dict, ts: float, *, rules: bool = True) -> None:
    """Called by the hook runner: schedule a delayed check when a rule or a watch wants one. rules=False: watches only
    (Codex, which has no ping rules)."""
    kind = hook_trigger(ev, p)
    if not kind:
        return
    if has_watch(conn, key, kind):
        spawn("watch", key, kind, repr(ts), repr(WATCH_DELAY_S[kind]))
    if not rules or not has_rules(conn):
        return
    rule = rule_for(conn, key, kind)
    if rule is not None:
        spawn("check", key, kind, repr(ts), repr(rule["delay_s"]))


def question_push(conn, home: Path, key: str, body: str, *, post=_post, now: float | None = None) -> dict:
    """The push for questions a session just asked (`ask_user`): only while its set is still open, so questions
    withdrawn before the detached worker got here ping nobody. No buttons; a tap opens the questions panel."""
    try:
        still_open = conn.execute("SELECT 1 FROM question_sets WHERE session_key=? AND state='open'",
                                  (key,)).fetchone()
    except sqlite3.OperationalError:
        still_open = None
    if not still_open:
        return {"ok": False, "sent": 0, "reason": "the questions are no longer open"}
    if has_watch(conn, key, "input"):   # the chat bot watches: its push, titled with its name, instead of the usual
        return fire_watches(conn, home, key, "input", body or "questions", post=post, now=now)
    return notify(conn, home, body, session_key=key, kind="question", post=post, now=now, actions=[],
                  panel="questions")


def after_questions(key: str, body: str) -> None:
    """Called by ask_user when it added questions: push them from a detached worker, so the tool returns at once."""
    spawn("question", key, body[:BODY_LIMIT])


def after_report(conn, key: str, kind: str, detail: str) -> None:
    """Called after an MCP report (blocker, failed status, run ended): push now when a rule wants it."""
    if has_rules(conn) and rule_for(conn, key, kind) is not None:
        spawn("fire", key, kind, detail[:BODY_LIMIT])
    if has_watch(conn, key, kind):
        spawn("watch-fire", key, kind, detail[:BODY_LIMIT])
