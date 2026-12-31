"""Web tabs: OpenCode sessions shown in a web tower (one OpenCode server, no tmux; spikes/tower-web) instead of a tmux
pane. The web tower writes which sessions it shows, and how to reach their server, to web-tabs.json in the Tower's
home; this module lets the rest of the Tower treat such a session like one in a tab:

  pane_for(session)   "web:<session>" when the session is shown in a web tab, else None (a "pane" everywhere else)
  is_web(pane)        whether a pane is such a "web:" one
  send_when_idle()    the user's next message, sent through OpenCode's API once the session is idle (no typing)

web-tabs.json: {"server": {"url": "http://127.0.0.1:47811", "password": "..."}, "sessions": ["ses_...", ...],
"page": "/apps/47900/" (the web tower's address under the front door), "updated": <unix time>}. A file older than STALE_S counts as gone (the web tower rewrites it while it runs).
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.request
from pathlib import Path

PREFIX = "web:"
STALE_S = 120


def _file() -> Path:
    from .config import load_config
    return Path(os.environ.get("AGENT_TOWER_WEB_TABS") or load_config().home / "web-tabs.json")


def _read() -> dict:
    try:
        data = json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or time.time() - float(data.get("updated") or 0) > STALE_S:
        return {}
    return data


def pane_for(session: str | None) -> str | None:
    if not session or not session.startswith("ses_"):
        return None
    return PREFIX + session if session in (_read().get("sessions") or []) else None


def page_for(session: str | None) -> str | None:
    """The address that opens this session's tab in the web tower (a push's tap), or None."""
    page = _read().get("page")
    if not page or not pane_for(session):
        return None
    return f"{page}#tab={session}"


def is_web(pane: str | None) -> bool:
    return bool(pane) and str(pane).startswith(PREFIX)


def _api(path: str, body: dict | None = None, timeout: float = 10):
    server = _read().get("server") or {}
    if not server.get("url"):
        raise OSError("no web tower")
    request = urllib.request.Request(server["url"] + path, headers={
        "authorization": "Basic " + base64.b64encode(f"opencode:{server.get('password', '')}".encode()).decode()})
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("content-type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        text = answer.read()
    return json.loads(text) if text else None


def send_when_idle(pane: str, text: str, timeout: float = 4 * 3600, session: str | None = None, poll: float = 1) -> bool:
    """Once the session runs no turn (OpenCode's /api/session/active), its next prompt is `text`. False when the web
    tab went away or the session stayed busy until `timeout`."""
    session = session or pane[len(PREFIX):]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pane_for(session) is None:
            return False
        try:
            if session not in ((_api("/api/session/active") or {}).get("data") or {}):
                _api(f"/api/session/{session}/prompt", {"text": text})
                return True
        except OSError:
            pass
        time.sleep(poll)
    return False


def answer_permission(session: str, allow: bool) -> str | None:
    """Answer the session's open permission prompt (a push's Allow / Deny): "once" or "reject" through OpenCode's API.
    Returns what it asked about, or None when nothing is open (or the web tower is gone)."""
    try:
        asked = (_api(f"/api/session/{session}/permission") or {}).get("data") or []
    except (OSError, ValueError):
        return None
    if not asked:
        return None
    first = asked[0]
    try:
        _api(f"/api/session/{session}/permission/{first['id']}/reply", {"decision": "once" if allow else "reject"})
    except (OSError, ValueError, KeyError):
        return None
    return str(first.get("action") or first.get("permission") or "")


def sync(conn) -> list[str]:
    """Sessions a web tab shows are live: one only unloaded (its server restarted, the plugin's SessionEnd at exit) is
    open again, as after a resume in a tmux tab. Others (deleted, handed back) stay ended. Returns the keys reopened."""
    import time as _time
    opened = []
    for session in _read().get("sessions") or []:
        row = conn.execute("SELECT key FROM agents WHERE session_id=? AND kind='session' AND ended_at IS NOT NULL "
                           "AND end_reason='unloaded'", (session,)).fetchone()
        if row:
            conn.execute("UPDATE agents SET ended_at=NULL, end_reason=NULL, status='idle', last_activity_at=? WHERE key=?",
                         (_time.time(), row["key"]))
            opened.append(row["key"])
    return opened


def cli(cfg, args) -> int:
    from . import db
    if args.action == "sync":
        conn = db.connect(cfg.db)
        print(json.dumps({"ok": True, "reopened": sync(conn)}))
        return 0
    return 2
