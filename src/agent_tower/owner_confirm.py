"""The user's own yes for what the remote MCP's chat bot may not decide alone: a go for prod, anything that moves real
money, a real product decision. A voice assistant can mishear, and a chat bot's word is not the user's.

The remote MCP (mcp_remote.py) hands such a step here instead of doing it. This asks the user on the phone through
confirm.py (a passkey: fingerprint, face or the phone's code, which no agent can give) with the exact text of what is
about to happen, and does the step only after a yes that verifies. A no, no answer within WAIT_S, or an answer that
does not verify does nothing: the panel or focuson stays as it was. The tool returns at once with
`pending_confirmation`; a thread in the server waits for the phone.

What needs it (`hits`): a question the agent asked with `confirm: true` (ask_user), or any text that names one of the
words in config `[mcp_remote].confirm_words` (DEFAULT_WORDS, also for an empty list), as a whole word of letters, in
any case ("_" and digits end a word, so prod_deploy and deploy2prod count; product and paymentsheet don't).

Which phone counts: every key registered with `agent-tower confirm add`, or only the fingerprints in
`[mcp_remote].confirm_keys` when set. Trust assumption: registering a key needs a passkey made on a device, but an
agent that drives a browser with a software authenticator could register one of its own, and agents can edit the
config. So this stops a chat bot that misheard or overstepped, not an agent set on going around it (as confirm.py
says: whoever can change this code can leave the question out). Pin confirm_keys to the phone's key for more.

The question, its random number and the step to run live only in this process's memory: a restart of the server
forgets them, and then nothing is done (ask again).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from . import confirm

log = logging.getLogger("agent_tower.owner_confirm")

DEFAULT_WORDS = ("prod", "production", "live", "payment", "payments", "refund", "refunds", "payout", "payouts",
                 "stripe", "money", "merge", "master", "release", "deploy", "delete", "send", "publish",
                 # German
                 "Produktion", "Prod", "Zahlung", "Zahlungen", "Auszahlung", "Rückerstattung", "Erstattung", "Geld",
                 "Veröffentlichen", "löschen")
LETTER = r"[^\W\d_]"   # a word is letters only: "_" and digits part words ("prod_deploy", "deploy2prod")
WAIT_S = confirm.WAIT_S
POLL_S = 1.0
KEEP = 50   # finished confirmations kept for `state`
COOLDOWN_S = 60    # one question per target this often: a chat bot can't flood the phone with pushes
MAX_WAITING = 5    # confirmations waiting on the phone at once, over all targets

_lock = threading.Lock()
_pending: dict[str, dict] = {}   # request id -> {"id", "target", "text", "state", "at", "result"?}


def _section(cfg) -> dict:
    data = getattr(cfg, "mcp_remote", None)
    return data if isinstance(data, dict) else {}


def words(cfg) -> list[str]:
    """The words that make a step wait for the user's yes: config confirm_words (a list, or one comma-separated
    string), else DEFAULT_WORDS (also when the config's list is empty: an empty list must not switch the check off)."""
    given = _section(cfg).get("confirm_words")
    if isinstance(given, str):
        given = given.split(",")
    if not isinstance(given, list):
        return list(DEFAULT_WORDS)
    return [w for w in (" ".join(str(x).split()) for x in given) if w] or list(DEFAULT_WORDS)


def hits(texts, cfg=None, *, word_list: list[str] | None = None) -> list[str]:
    """The confirm words found in `texts` (whole words of letters, any case: "_" and digits part words), in the order
    of the list, each once."""
    found: list[str] = []
    joined = "\n".join(str(t or "") for t in texts)
    for w in word_list if word_list is not None else words(cfg):
        body = r"\s+".join(re.escape(part) for part in w.split())
        if w.casefold() not in {x.casefold() for x in found} and \
                re.search(rf"(?<!{LETTER}){body}(?!{LETTER})", joined, re.IGNORECASE):
            found.append(w)
    return found


def question_reasons(q: dict, cfg) -> list[str]:
    """Why an answer to question `q` needs the user's yes (empty: it doesn't)."""
    out = ["the agent asked for the user's own yes"] if q.get("confirm") is True else []
    texts = [q.get("question"), q.get("title"), q.get("why")]
    texts += [x for o in q.get("options") or [] for x in (o.get("label"), o.get("detail"))]
    return out + [f"mentions {w!r}" for w in hits(texts, cfg)]


def accepted(cfg) -> dict[str, dict]:
    """Fingerprint -> key of the phones whose yes counts (see the module doc)."""
    known = confirm.keys(Path(cfg.home))
    pinned = _section(cfg).get("confirm_keys")
    if isinstance(pinned, str):
        pinned = [pinned]
    if isinstance(pinned, list) and pinned:
        known = {k: v for k, v in known.items() if k in {str(p).strip() for p in pinned}}
    return known


def state(target: str) -> dict | None:
    """The newest confirmation for `target` (e.g. "questions:12"): id, state (waiting, running, done, failed, no,
    timeout, refused, replaced), when it was asked, and what the step answered once it ran."""
    with _lock:
        found = [e for e in _pending.values() if e["target"] == target]
    if not found:
        return None
    e = max(found, key=lambda x: x["at"])
    return {k: e[k] for k in ("id", "state", "at", "text", "result") if k in e}


def ask(cfg, target: str, text: str, do: Callable[[], dict], *, notify=None, wait: float | None = None,
        poll: float | None = None) -> dict:
    """Ask the user on the phone whether `text` may happen, and run `do()` after a verified yes. Returns at once:
    {"ok": True, "pending_confirmation": id, ...}, or ok False when no phone can answer, the text is too long, the
    same target was asked less than COOLDOWN_S ago, or MAX_WAITING questions already wait."""
    home = Path(cfg.home)
    keys = accepted(cfg)
    if not keys:
        return {"ok": False, "needs_confirmation": True,
                "error": "this needs the user's own yes on their phone, and no phone is set up for it: the user runs "
                         "`agent-tower confirm add` once (docs/confirm.md), or answers in Tower control"}
    if not text.strip() or len(text) > confirm.TEXT_LIMIT:
        return {"ok": False, "needs_confirmation": True,
                "error": f"this needs the user's own yes, and its text is longer than the phone shows "
                         f"({confirm.TEXT_LIMIT} characters): shorten the notes, or let the user answer in Tower control"}
    wait = WAIT_S if wait is None else wait
    with _lock:
        now = time.time()
        last = max((e["at"] for e in _pending.values() if e["target"] == target), default=None)
        if last is not None and now - last < COOLDOWN_S:
            return {"ok": False, "needs_confirmation": True, "retry_after_s": int(COOLDOWN_S - (now - last)) + 1,
                    "error": f"the user was asked about this {int(now - last)} s ago: at most one question per item "
                             f"every {COOLDOWN_S} s, so the phone isn't flooded. Wait for their answer (`panel`)"}
        waiting = [e for e in _pending.values() if e["state"] == "waiting" and e["target"] != target]
        if len(waiting) >= MAX_WAITING:
            return {"ok": False, "needs_confirmation": True,
                    "error": f"{len(waiting)} questions already wait on the user's phone (at most {MAX_WAITING}): "
                             "wait until they answer them, or let them answer in Tower control"}
        # still under the lock, so two calls at once can't both pass the checks
        rid, nonce = confirm.create(home, "ask", text, wait=wait, allow=[k["credential"] for k in keys.values()])
        until = time.time() + wait
        entry = {"id": rid, "target": target, "text": text, "state": "waiting", "at": time.time()}
        for old in _pending.values():   # one question per target: a newer answer replaces the one still asked
            if old["target"] == target and old["state"] == "waiting":
                old["state"] = "replaced"
        _pending[rid] = entry
        for gone in sorted((e for e in _pending.values() if e["state"] != "waiting"), key=lambda e: e["at"])[:-KEEP]:
            _pending.pop(gone["id"], None)
    path = f"/push/confirm?id={rid}"
    sent = (notify or _notify)(cfg, text, path)

    def run():
        given = confirm.wait_for(home, rid, until, POLL_S if poll is None else poll)
        with _lock:
            if entry["state"] != "waiting":   # replaced meanwhile: that yes was for other words
                return
            if given is None or given.get("no"):
                entry["state"] = "timeout" if given is None else "no"
                return
            try:
                confirm.verify(given, text, nonce, keys)
            except (confirm.Refused, KeyError, TypeError) as error:
                entry.update(state="refused", result={"ok": False, "error": str(error)})
                return
            entry["state"] = "running"
        try:
            result = do()
        except Exception as error:   # noqa: BLE001  told through state(), never lost in a thread
            log.exception("confirmed step failed: %s", target)
            result = {"ok": False, "error": f"{type(error).__name__}: {error}"}
        with _lock:
            entry.update(state="done" if result.get("ok") else "failed", result=result)

    entry["thread"] = threading.Thread(target=run, name=f"confirm-{target}", daemon=True)
    entry["thread"].start()
    hosts = sorted({k["host"] for k in keys.values()})
    return {"ok": True, "pending_confirmation": rid, "confirm_url": f"https://{hosts[0]}{path}",
            "notified": bool(sent.get("ok")),
            "text": "This needs the user's own yes: tell them to confirm on their phone (passkey). Nothing happens "
                    "before that yes; with a no, or after 15 minutes without an answer, it stays open. "
                    "Check with `panel` (or `patrols`) whether it went through."}


def _notify(cfg, text: str, path: str) -> dict:
    from . import db, push
    try:
        with closing(db.connect(cfg.db)) as c:
            return push.notify(c, Path(cfg.home), text, title="Your OK?", kind="confirm", force=True, url=path)
    except Exception as error:   # noqa: BLE001  the chat bot has the address as well
        return {"ok": False, "reason": f"{type(error).__name__}: {error}"}
