"""Read aloud: a short spoken reply an agent sends to the user's browser (the `speak` MCP tool, `agent-tower speech say`).

Only when the user's prompt clearly asks for something they can hear ("read it to me", "tell me out loud", "I'm
driving"). The text is kept in `<home>/speech.json` (the newest few, a day at most); `agent-tower status --json` gives
each session its newest one as {"id", "at"}, the browser bar puts it on the session's tab, and the page
(browser/speech-panel.js) reads it with the browser's own speech engine on the one device the user is on (POST /speech
claims it), with Replay and Stop in a pill on that tab.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

MAX_CHARS = 4000
KEEP = 30
KEEP_S = 86400
FRESH_S = 600   # the tab offers a spoken reply this long (the page plays it only while it is new)


def _path(home: Path) -> Path:
    return Path(home) / "speech.json"


@contextmanager
def _locked(home: Path):
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield path


def _read(path: Path) -> list[dict]:
    try:
        items = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("id"), int)] if isinstance(items, list) else []


_LINK = re.compile(r"\[([^\]\n]+)\]\((?:[^)\s]+)\)")
_URL = re.compile(r"<?https?://[^\s<>]+>?")
_FENCE = re.compile(r"```.*?```", re.S)


def spoken(text) -> str:
    """The text as it should be heard: markdown marks, code blocks and links taken out, one paragraph per line."""
    text = "".join(c for c in str(text or "").replace("\r\n", "\n") if c.isprintable() or c in "\n\t")
    text = _FENCE.sub(" (code left out) ", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = re.sub(r"`([^`\n]*)`", r"\1", text)
    text = re.sub(r"(\*\*|__|~~)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)\*(?!\w)", r"\1", text)
    lines = []
    for line in text.split("\n"):
        line = re.sub(r"^\s{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", "", line)
        line = re.sub(r"^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-*:?\s*$", "", line)   # a table's --- row
        if "|" in line:   # a table row: its cells as a list
            line = ", ".join(cell.strip() for cell in line.split("|") if cell.strip())
        line = " ".join(line.split())
        if line:
            lines.append(line)
    return "\n".join(lines)


def say(home: Path, key: str, text, *, now: float | None = None) -> dict:
    """Keep `text` for the session's tab to read aloud: {"ok", "id"}, or {"ok": False, "error"} in words to act on."""
    words = spoken(text)
    if not words:
        return {"ok": False, "error": "nothing to say: `text` is empty once markdown is taken out"}
    if len(words) > MAX_CHARS:
        return {"ok": False, "error": f"too long to listen to ({len(words)} characters, at most {MAX_CHARS}): "
                                      "say the gist in a few sentences"}
    now = now or time.time()
    with _locked(home) as path:
        items = [i for i in _read(path) if now - i.get("at", 0) < KEEP_S]
        # Tenths of a second since 1970, and always above the last: never the id of an older reply, even after the
        # file was cleared or its replies aged out, so a browser that played an old one never skips a new one.
        new_id = max(max((i["id"] for i in items), default=0) + 1, int(now * 10))
        items = (items + [{"id": new_id, "key": key, "text": words, "at": now}])[-KEEP:]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items))
        os.replace(tmp, path)
    return {"ok": True, "id": new_id, "note": "the user's browser reads it aloud now; put the same words in your reply"}


def get(home: Path, speech_id: int) -> dict | None:
    return next((i for i in _read(_path(home)) if i["id"] == speech_id), None)


def by_session(home: Path, *, now: float | None = None) -> dict[str, dict]:
    """Session key -> its newest spoken reply of the last FRESH_S: {"id", "at"}."""
    now = now or time.time()
    out: dict[str, dict] = {}
    for i in _read(_path(home)):
        if now - i.get("at", 0) < FRESH_S and isinstance(i.get("key"), str):
            if i["id"] > out.get(i["key"], {}).get("id", 0):
                out[i["key"]] = {"id": i["id"], "at": i["at"]}
    return out


# ---------------------------------------------------------------- agent-tower speech


def cli(cfg, args) -> int:
    def out(obj) -> int:
        print(json.dumps(obj, indent=1))
        return 0 if obj.get("ok", True) else 1
    if args.action == "say":
        import sys
        from . import db, runs
        from .cli import whoami
        conn = db.connect(cfg.db)
        key = args.session or whoami(conn)
        if not key:
            return out({"ok": False, "error": "no session found: pass --session <key>"})
        text = " ".join(args.args) if args.args else sys.stdin.read()
        return out(say(cfg.home, runs._top_session(conn, key) or key, text))
    try:
        (speech_id,) = (int(a) for a in args.args)
    except ValueError:
        return out({"ok": False, "error": "usage: agent-tower speech show ID"})
    found = get(cfg.home, speech_id)
    if not found:
        return out({"ok": False, "gone": True, "error": "no such spoken reply"})
    if args.json:
        return out({"ok": True, **{k: found[k] for k in ("id", "key", "text", "at")}})
    print(found["text"])
    return 0
