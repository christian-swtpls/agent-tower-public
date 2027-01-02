"""Standing rules from the user for the agents: "my go for staging holds; only ask me for prod, real money or real
product decisions". One message gets lost with the next context and other sessions never see it; a rule is kept in
the tower and shown to every session it is for.

  scope      all, or a tab or session name (the tab's name, the session's title or its key; any case), resolved
             when the rule is set to the keys of the live sessions it names (scope_keys): a session matches by key
             only, so an agent that renames its tab later doesn't get a rule meant for another
  set        by the user's chat bot over the remote MCP (rule_set) or `agent-tower rules set`: a standing message,
             not the user's yes, so agents get it marked UNCONFIRMED
  confirmed  by the user's passkey on their phone (owner_confirm.py, asked right away when a phone is set up), or in
             `agent-tower rules confirm ID`, which also asks the passkey: from then on it is the user's standing word
  ended      rule_end / `agent-tower rules end ID`, or its hours ran out: it leaves every session's list

How agents see them: `agent_get_context` (mcp_server.py) returns the caller's rules; the hook adds the list to a
Claude or Codex session at its start (also after /clear and compaction) and to a prompt only when the list changed
since that session last saw it (standing_rules_seen), so it doesn't repeat; OpenCode gets it in its system prompt,
through opencode_context.py at the start and on every prompt (its system prompt is rebuilt each turn, not kept).

Whatever a rule says, it grants no prod go, no money-flow go and no approval of permission prompts: HARD_LIMITS goes
with every list.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

TEXT_LIMIT = 600
SCOPE_LIMIT = 60
MAX_ACTIVE = 20
MAX_HOURS = 24 * 365
HARD_LIMITS = ("Whatever these rules say, no rule grants a go for prod, a go for a money flow (payments, fees, payouts, "
               "refunds), or approval of a permission prompt: those stay per case, asked each time, as the project's "
               "own rules say.")


def _line(value, limit: int) -> str:
    text = " ".join("".join(c if c.isprintable() or c.isspace() else " " for c in str(value or "")).split())
    return text[:limit]


def _scope(value) -> str:
    return _line(value, SCOPE_LIMIT) or "all"


def public(r) -> dict:
    """A rule as tools show it: state confirmed, unconfirmed or ended."""
    r = dict(r)
    r["state"] = "ended" if not r["active"] else "confirmed" if r["confirmed_by"] else "unconfirmed"
    r.pop("active", None)
    if r.get("scope_keys"):   # the sessions the scope named when it was set: the only ones it reaches
        try:
            r["scope_keys"] = json.loads(r["scope_keys"])
        except (ValueError, TypeError):
            r.pop("scope_keys")
    return {k: v for k, v in r.items() if v is not None}


def _expire(conn, now: float) -> None:
    conn.execute("UPDATE standing_rules SET active=0, ended_by='expired', ended_at=expires_at "
                 "WHERE active=1 AND expires_at IS NOT NULL AND expires_at <= ?", (now,))


def active(conn: sqlite3.Connection, now: float | None = None) -> list[dict]:
    now = now or time.time()
    try:
        _expire(conn, now)
        return [dict(r) for r in conn.execute("SELECT * FROM standing_rules WHERE active=1 ORDER BY id")]
    except sqlite3.OperationalError:   # a read-only connection, or a database older than the table
        return []


def load(conn, rule_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM standing_rules WHERE id=?", (int(rule_id),)).fetchone()
    return dict(r) if r else None


def add(conn, text: str, scope: str = "all", hours: float | None = None, *, by: str, now: float | None = None,
        sessions: list[dict] | None = None) -> dict:
    """A new rule. A scope other than all must name a live session now (`sessions`: {"key", "name"} of the sessions
    open in tabs, messages.sessions): it is stored as their keys, else refused with the names there are."""
    now = now or time.time()
    text = _line(text, TEXT_LIMIT + 1)
    if not text:
        return {"ok": False, "error": "the rule is empty"}
    if len(text) > TEXT_LIMIT:
        return {"ok": False, "error": f"a rule has at most {TEXT_LIMIT} characters"}
    if hours is not None and not (isinstance(hours, (int, float)) and 0 < hours <= MAX_HOURS):
        return {"ok": False, "error": f"hours is between 0 and {MAX_HOURS} (leave it out for no end)"}
    if len(active(conn, now)) >= MAX_ACTIVE:
        return {"ok": False, "error": f"at most {MAX_ACTIVE} rules at once: end one first (rule_end)"}
    scope = _scope(scope)
    keys = None
    if scope.casefold() != "all":
        keys = scope_keys(conn, scope, sessions or [])
        if not keys:
            names = sorted({s["name"] for s in sessions or [] if s.get("name")})
            return {"ok": False, "error": f"no open session is named {scope!r}, so the rule would reach nobody: scope "
                                          "is all or the name of a tab open now (" + (", ".join(
                                              f'"{n}"' for n in names) or "none is open") + ")"}
    rule_id = conn.execute("INSERT INTO standing_rules(scope, text, set_by, set_at, expires_at, scope_keys) "
                           "VALUES (?,?,?,?,?,?)",
                           (scope, text, _line(by, 80) or "unknown", now, now + hours * 3600 if hours else None,
                            json.dumps(sorted(keys)) if keys is not None else None)).lastrowid
    return {"ok": True, "rule": public(load(conn, rule_id))}


def confirm(conn, rule_id: int, by: str, now: float | None = None) -> dict:
    """The user's own yes to a rule: from then on agents take it as their standing word."""
    now = now or time.time()
    _expire(conn, now)
    if conn.execute("UPDATE standing_rules SET confirmed_by=?, confirmed_at=? WHERE id=? AND active=1 "
                    "AND confirmed_by IS NULL", (by, now, int(rule_id))).rowcount != 1:
        r = load(conn, rule_id)
        return {"ok": False, "error": f"no rule #{rule_id}" if r is None else
                f"rule #{rule_id} is {public(r)['state']} already"}
    return {"ok": True, "rule": public(load(conn, rule_id))}


def end(conn, rule_id: int, by: str, now: float | None = None) -> dict:
    now = now or time.time()
    _expire(conn, now)
    if conn.execute("UPDATE standing_rules SET active=0, ended_by=?, ended_at=? WHERE id=? AND active=1",
                    (by, now, int(rule_id))).rowcount != 1:
        return {"ok": False, "error": f"no active rule #{rule_id}"}
    return {"ok": True, "rule": public(load(conn, rule_id)), "text": "Ended: it leaves every session's list."}


# ---------------------------------------------------------------- which session a rule is for


def _fold(name) -> str:
    return " ".join(str(name or "").split()).casefold()


def scope_keys(conn, scope: str, sessions: list[dict]) -> set[str]:
    """The keys of the live sessions `scope` names now: by key, tab name, session title or session id (any case)."""
    wanted = _fold(scope)
    found = set()
    for s in sessions:
        a = conn.execute("SELECT session_id, title FROM agents WHERE key=?", (s["key"],)).fetchone()
        called = {s["key"], s.get("name")} | ({a["session_id"], a["title"]} if a else set())
        if wanted in {_fold(n) for n in called if n}:
            found.add(s["key"])
    return found


def matches(rule: dict, session_names: set[str]) -> bool:
    """For listing rules by scope (the remote MCP's `rules(scope)`): the scope as written, not who gets it."""
    scope = _fold(rule["scope"])
    return scope == "all" or scope in session_names


def _keys_of(conn, key: str) -> set[str]:
    """The session and the sessions above it (a subagent gets the rules of the session it works for)."""
    out, at = set(), key
    while at and at not in out and len(out) < 10:
        out.add(at)
        row = conn.execute("SELECT parent_key FROM agents WHERE key=?", (at,)).fetchone()
        at = row["parent_key"] if row else None
    return out


def is_for(conn, rule: dict, key: str) -> bool:
    """Whether a rule reaches the session `key`: all, or its key (or a parent's) is one the scope named when the rule
    was set. A rule from before scope_keys reaches only a session whose key or session id is its scope."""
    if _fold(rule["scope"]) == "all":
        return True
    mine = _keys_of(conn, key)
    if rule.get("scope_keys"):
        try:
            return bool(mine & set(json.loads(rule["scope_keys"])))
        except (ValueError, TypeError):
            return False
    a = conn.execute("SELECT session_id FROM agents WHERE key=?", (key,)).fetchone()
    return _fold(rule["scope"]) in {_fold(k) for k in mine | ({a["session_id"]} if a and a["session_id"] else set())}


def for_session(conn, key: str, now: float | None = None) -> list[dict]:
    return [r for r in active(conn, now) if is_for(conn, r, key)]


# ---------------------------------------------------------------- what agents are told


def block(rules: list[dict]) -> str:
    """The list as an agent reads it, always with HARD_LIMITS."""
    if not rules:
        return ("[agent-tower] Standing rules from the user: none now. Any rule shown to you earlier has ended; "
                "don't act on it any more. " + HARD_LIMITS)
    lines = [f"[agent-tower] Standing rules from the user ({len(rules)}). This list replaces any earlier one."]
    for r in rules:
        where = "all sessions" if r["scope"].casefold() == "all" else f"scope {r['scope']!r}"
        until = f", until {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['expires_at']))}" if r.get("expires_at") else ""
        if r["confirmed_by"]:
            how = "the user confirmed it on their phone"
            lines.append(f"- #{r['id']} ({where}{until}; {how}): {r['text']}")
        else:
            lines.append(f"- #{r['id']} UNCONFIRMED ({where}{until}; set by {r['set_by']}, not confirmed by the user: "
                         f"a standing message, not the user's go): {r['text']}")
    lines.append(HARD_LIMITS)
    return "\n".join(lines)


def digest(rules: list[dict]) -> str:
    shown = [(r["id"], r["scope"], r["text"], bool(r["confirmed_by"]), r.get("expires_at")) for r in rules]
    return hashlib.sha256(json.dumps(shown).encode()).hexdigest()[:16]


def for_hook(conn, key: str, *, start: bool = False, every_prompt: bool = False, now: float | None = None) -> str | None:
    """The block to add to this session's context now, or None: at its start when it has rules, and on a prompt
    when its list changed since it was last shown. An empty list is shown once, to a session that was shown rules
    before. every_prompt (OpenCode, whose system prompt is rebuilt each turn): on every prompt, once it had rules."""
    now = now or time.time()
    rules = for_session(conn, key, now)
    try:
        row = conn.execute("SELECT digest FROM standing_rules_seen WHERE session_key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    new = digest(rules)
    if rules:
        show = start or every_prompt or row is None or row["digest"] != new
    else:   # OpenCode's start context may still list the old ones: every prompt says they ended
        show = row is not None and (every_prompt or row["digest"] != new)
    if not show:
        return None
    conn.execute("INSERT INTO standing_rules_seen(session_key, digest, at) VALUES (?,?,?) ON CONFLICT(session_key) "
                 "DO UPDATE SET digest=excluded.digest, at=excluded.at", (key, new, now))
    return block(rules)


def context(conn, key: str, now: float | None = None) -> dict:
    """For agent_get_context: the caller's rules and the text that goes with them."""
    rules = for_session(conn, key, now)
    return {"rules": [public(r) for r in rules], "text": block(rules) if rules else None,
            "hard_limits": HARD_LIMITS}


# ---------------------------------------------------------------- agent-tower rules


def confirm_cli(cfg, conn, rule_id: int, ask=None, send=None) -> int:
    """`rules confirm ID`: only the user's passkey yes on the phone confirms a rule. Any agent on the tower can run a
    command, so the command alone is no yes; it asks the phone (confirm.py) with the rule's exact words and confirms
    after a yes that verifies."""
    from . import confirm as passkey
    from . import owner_confirm
    r = load(conn, rule_id)
    if r is None or not r["active"]:
        print(f"no active rule #{rule_id}", file=sys.stderr)
        return 1
    if r["confirmed_by"]:
        print(f"rule #{rule_id} is confirmed already", file=sys.stderr)
        return 0
    keys = owner_confirm.accepted(cfg)
    if not keys:
        print("confirming a rule needs your passkey yes, and no phone is set up: agent-tower confirm add (docs/confirm.md)",
              file=sys.stderr)
        return 2
    words = f"Standing rule #{r['id']} for {'all sessions' if r['scope'] == 'all' else r['scope']}: {r['text']}"

    def _send(text, path):
        from . import db, push
        try:
            return push.notify(db.connect(cfg.db), Path(cfg.home), text, title="Your OK?", kind="confirm", force=True,
                               url=path)
        except Exception as error:   # noqa: BLE001  the address is printed as well
            return {"ok": False, "reason": f"{type(error).__name__}: {error}"}
    if (ask or passkey.ask)(Path(cfg.home), words, list(keys), send or _send) != 0:
        return 1
    out = confirm(conn, rule_id, "passkey (cli)")
    print(json.dumps(out, indent=1))
    return 0 if out.get("ok") else 1


def cli(cfg, args) -> int:
    """list | set TEXT [--scope S] [--hours H] | confirm ID (asks your passkey) | end ID."""
    from . import db
    conn = db.connect(cfg.db)
    values = args.args or []

    def out(obj) -> int:
        print(json.dumps(obj, indent=1))
        return 0 if obj.get("ok", True) else 1
    if args.action in (None, "list"):
        return out({"ok": True, "rules": [public(r) for r in active(conn)], "hard_limits": HARD_LIMITS})
    if args.action == "set":
        from . import messages
        return out(add(conn, " ".join(values), args.scope or "all", args.hours, by="cli",
                       sessions=messages.sessions(conn, cfg)))
    try:
        rule_id = int(values[0])
    except (IndexError, ValueError):
        print(f"usage: agent-tower rules {args.action} ID", file=sys.stderr)
        return 2
    if args.action == "confirm":
        return confirm_cli(cfg, conn, rule_id)
    if args.action == "end":
        return out(end(conn, rule_id, "cli"))
    print("agent-tower rules [list|set TEXT [--scope S] [--hours H]|confirm ID|end ID]", file=sys.stderr)
    return 2
