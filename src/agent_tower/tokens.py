"""Token use per session, kept for good: Claude Code deletes its transcripts after 30 days by default.

Read-only on the agents' own files, and no hook does this work: the home pane's background thread scans every
SCAN_EVERY_S (`agent-tower tokens` scans first too). One `token_usage` row per session or subagent, hour and model:

  input            new input the model read without a cache
  cache_write      new input written to the cache (cache_write_1h: the part kept for an hour, which costs more)
  cache_read       input served from the cache (usually by far the biggest number, at a fraction of the price)
  output           everything the model wrote, its thinking included; `thinking` is that part where the tool says so

- Claude: ~/.claude*/projects/**/*.jsonl, read on from the last offset. A reply is written as several consecutive lines
  with one message id and the same usage, so it counts once. Subagents have their own files under <session>/subagents/.
- Codex: ~/.codex/sessions/**/rollout-*.jsonl; token_count events carry running totals, so the growth counts.
- opencode: opencode.db; a session that changed is summed up again from its messages. Child sessions are subagents.

Every total also carries `cost`, what its tokens would cost at API list prices (prices.py), and orders by it: that is
what makes cached and new tokens, and different models, comparable.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from .prices import PARTS, cost

SCAN_EVERY_S = 60   # the tab bar shows each session's cost; a scan reads on from the last offset
COUNTS = ("replies", "input", "cache_write", "cache_write_1h", "cache_read", "output", "thinking")
log = logging.getLogger("agent_tower.tokens")


def _hour(ts: float) -> int:
    return int(ts // 3600 * 3600)


def _ts(iso) -> float | None:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _add(conn, tool: str, session: str, agent: str, rows: dict[tuple[int, str], dict]) -> None:
    for (hour, model), counts in rows.items():
        conn.execute(
            f"INSERT INTO token_usage(tool, session_id, agent_id, hour, model, {', '.join(COUNTS)}) "
            f"VALUES (?,?,?,?,?{',?' * len(COUNTS)}) ON CONFLICT(session_id, agent_id, hour, model) DO UPDATE SET "
            + ", ".join(f"{c}={c}+excluded.{c}" for c in COUNTS),
            (tool, session, agent, hour, model, *(counts.get(c, 0) for c in COUNTS)))


# ------------------------------------------------------------------ transcripts ----

def _claude_lines(lines, state: dict) -> dict:
    rows: dict = defaultdict(lambda: dict.fromkeys(COUNTS, 0))
    for line in lines:
        if b'"usage"' not in line or b'"assistant"' not in line:
            continue
        try:
            entry = json.loads(line)
            message = entry["message"]
            usage, model, mid = message["usage"], message["model"], message["id"]
        except (ValueError, KeyError, TypeError):
            continue
        ts = _ts(entry.get("timestamp"))
        if entry.get("type") != "assistant" or not usage or model == "<synthetic>" or mid == state.get("last") or not ts:
            continue
        state["last"] = mid
        row = rows[_hour(ts), model]
        row["replies"] += 1
        row["input"] += usage.get("input_tokens") or 0
        row["cache_write"] += usage.get("cache_creation_input_tokens") or 0
        row["cache_write_1h"] += (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        row["cache_read"] += usage.get("cache_read_input_tokens") or 0
        row["output"] += usage.get("output_tokens") or 0
        row["thinking"] += (usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0
    return rows


def _codex_lines(lines, state: dict) -> dict:
    rows: dict = defaultdict(lambda: dict.fromkeys(COUNTS, 0))
    for line in lines:
        if b'"token_count"' not in line and b'"turn_context"' not in line:
            continue
        try:
            entry = json.loads(line)
            payload = entry["payload"]
            if entry.get("type") == "turn_context":
                state["model"] = payload.get("model") or state.get("model")
                continue
            total = payload["info"]["total_token_usage"] if payload.get("type") == "token_count" else None
        except (ValueError, KeyError, TypeError):
            continue   # token_count events without info carry only rate limits
        ts = _ts(entry.get("timestamp"))
        if not total or not ts:
            continue
        before = state.get("total") or {}
        if (total.get("total_tokens") or 0) < (before.get("total_tokens") or 0):
            before = {}   # the running total started over
        grew = {k: max(0, v - (before.get(k) or 0)) for k, v in total.items() if isinstance(v, int)}
        state["total"] = total
        if not any(grew.values()):
            continue      # the same total again
        row = rows[_hour(ts), state.get("model") or "unknown"]
        cached = grew.get("cached_input_tokens", 0)
        row["replies"] += 1
        row["input"] += max(0, grew.get("input_tokens", 0) - cached)   # Codex counts cached input in its input
        row["cache_read"] += cached
        row["output"] += grew.get("output_tokens", 0)
        row["thinking"] += grew.get("reasoning_output_tokens", 0)
    return rows


def _transcripts(home: Path):
    """(tool, file, session id, subagent id or '')."""
    for projects in (home / ".claude/projects", *sorted(home.glob(".claude-*/projects"))):
        for path in projects.glob("*/**/*.jsonl"):
            parts = path.relative_to(projects).parts
            if "subagents" in parts[2:]:
                yield "claude", path, parts[1], path.stem.removeprefix("agent-")
            elif len(parts) == 2:
                yield "claude", path, path.stem, ""
    for path in (home / ".codex/sessions").glob("**/rollout-*.jsonl"):
        yield "codex", path, path.stem[-36:], ""


def _scan_file(conn, tool: str, path: Path, session: str, agent: str, known: dict[str, int]) -> bool:
    if path.stat().st_size <= known.get(str(path), 0):
        return False
    read = "SELECT offset, state FROM token_scans WHERE source=?"
    found = conn.execute(read, (str(path),)).fetchone()
    offset, state = (found[0], json.loads(found[1])) if found else (0, {})
    with path.open("rb") as handle:
        handle.seek(offset)
        lines = handle.readlines()
    if lines and not lines[-1].endswith(b"\n"):
        lines.pop()   # still being written: next time
    if not lines:
        return False
    rows = (_claude_lines if tool == "claude" else _codex_lines)(lines, state)
    # Parsed before the lock: every session's hooks write to this database, so it is held only for the few rows.
    conn.execute("BEGIN IMMEDIATE")
    try:
        now = conn.execute(read, (str(path),)).fetchone()
        mine = (now[0] if now else 0) == offset   # else another scan counted these lines meanwhile
        if mine:
            _add(conn, tool, session, agent, rows)
            conn.execute("INSERT OR REPLACE INTO token_scans(source, offset, state) VALUES (?,?,?)",
                         (str(path), offset + sum(map(len, lines)), json.dumps(state)))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return mine


# ------------------------------------------------------------------ opencode ----

def opencode_dbs(home: Path) -> list[tuple[Path, str]]:
    """(database, its session table): OpenCode 2's first (opencode2.py). It starts with a copy of 1.x's sessions, so a
    session in both counts once, from there."""
    two = Path(os.environ.get("AGENT_TOWER_OPENCODE2_HOME") or home / ".local/share/agent-tower/opencode2")
    return [(path, table) for path, table in ((two / "opencode.db", "session_v2"),
                                              (home / ".local/share/opencode/opencode.db", "session")) if path.exists()]


def opencode_sessions(home: Path) -> list[dict]:
    """Its sessions, newest first: id, parent_id, directory, title, updated (seconds), archived, db (where it is)."""
    found: dict = {}
    for path, table in opencode_dbs(home):
        try:
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)) as db:
                for i, parent, folder, title, updated, archived in db.execute(
                        f"SELECT id, parent_id, directory, title, time_updated, time_archived FROM {table}"):
                    found.setdefault(i, dict(id=i, parent_id=parent, directory=folder, title=title, updated=updated / 1000,
                                             archived=bool(archived), db=path))
        except sqlite3.Error:
            continue
    return sorted(found.values(), key=lambda s: s["updated"], reverse=True)


def _opencode_messages(db, session: str):
    """(created ms, model, tokens) of a session's replies, from either version's database. Not OpenCode 2's by Claude
    Code (its claude-agent provider): Claude Code writes its own transcript of them, which is counted with Claude's."""
    two = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'session_v2'").fetchone()
    rows = db.execute("SELECT time_created, data FROM session_message WHERE session_id=? AND type='assistant'" if two else
                      "SELECT time_created, data FROM message WHERE session_id=?", (session,))
    for created, data in rows:
        message = json.loads(data)
        model = message.get("model") or {}
        if two and model.get("providerID") != "claude-agent":
            yield created, model.get("id"), message.get("tokens") or {}
        elif not two and message.get("role") == "assistant":
            yield created, message.get("modelID"), message.get("tokens") or {}


def _scan_opencode(conn, home: Path) -> int:
    sessions = opencode_sessions(home)
    parents = {s["id"]: s["parent_id"] for s in sessions}
    seen = dict(conn.execute("SELECT source, offset FROM token_scans WHERE source LIKE 'opencode:%'").fetchall())
    changed = [s for s in sessions if int(s["updated"] * 1000) > seen.get("opencode:" + s["id"], 0)]
    if not changed:
        return 0
    for path in {s["db"] for s in changed}:
        _scan_opencode_db(conn, path, [s for s in changed if s["db"] == path], parents)
    return len(changed)


def _scan_opencode_db(conn, path: Path, sessions: list[dict], parents: dict) -> None:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)) as db:
        for s in sessions:
            rows: dict = defaultdict(lambda: dict.fromkeys(COUNTS, 0))
            for created, model, used in _opencode_messages(db, s["id"]):
                cache = used.get("cache") or {}
                counts = {"input": used.get("input") or 0, "cache_write": cache.get("write") or 0,
                          "cache_read": cache.get("read") or 0, "thinking": used.get("reasoning") or 0,
                          # opencode keeps thinking apart from its output; Claude and Codex count it in
                          "output": (used.get("output") or 0) + (used.get("reasoning") or 0)}
                if not any(counts.values()):
                    continue
                row = rows[_hour(created / 1000), model or "unknown"]
                row["replies"] += 1
                for name, n in counts.items():
                    row[name] += n
            root = s["id"]
            for _ in range(20):
                if not parents.get(root):
                    break
                root = parents[root]
            agent = "" if root == s["id"] else s["id"]
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM token_usage WHERE tool='opencode' AND session_id=? AND agent_id=?", (root, agent))
                _add(conn, "opencode", root, agent, rows)
                conn.execute("INSERT OR REPLACE INTO token_scans(source, offset, state) VALUES (?,?,'{}')",
                             ("opencode:" + s["id"], int(s["updated"] * 1000)))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise


# ------------------------------------------------------------------ scan and read ----

def scan(conn, home: Path) -> int:
    """Count what is new in every agent's files; how many files or sessions had something new."""
    known = dict(conn.execute("SELECT source, offset FROM token_scans").fetchall())
    n = 0
    for tool, path, session, agent in _transcripts(home):
        try:
            n += _scan_file(conn, tool, path, session, agent, known)
        except (OSError, sqlite3.Error):
            log.exception("token scan of %s failed", path)
    try:
        n += _scan_opencode(conn, home)
    except (OSError, ValueError, sqlite3.Error):
        log.exception("token scan of opencode failed")
    return n


def start_background(cfg, home: Path) -> threading.Thread:
    def loop():
        from . import db
        while True:
            try:
                with closing(db.connect(cfg.db)) as conn:
                    scan(conn, home)
            except Exception:   # noqa: BLE001  the next round tries again
                log.exception("token scan failed")
            time.sleep(SCAN_EVERY_S)
    thread = threading.Thread(target=loop, name="tokens", daemon=True)
    thread.start()
    return thread


def _total() -> dict:
    return {**dict.fromkeys(COUNTS, 0), "cost": dict.fromkeys(PARTS, 0.0), "unpriced": 0}


def totals(rows, key) -> dict:
    """key(row) -> its counts, `cost` (USD per part) and `unpriced`: the tokens of models without a known price, which
    are missing in `cost`. `rows` are token_usage rows: the price depends on the model, so it is summed here, not in SQL."""
    found: dict = defaultdict(_total)
    for row in rows:
        total = found[key(row)]
        for c in COUNTS:
            total[c] += row[c]
        usd = cost(row["model"], row)
        if usd is None:
            total["unpriced"] += sum(row[c] for c in PARTS)
        else:
            for part in PARTS:
                total["cost"][part] += usd[part]
    return dict(found)


def usd(total: dict) -> float:
    return sum(total["cost"].values())


def _size(total: dict) -> tuple:
    """Biggest first: by cost; without a known price, by what is not a cache read."""
    return usd(total), total["input"] + total["cache_write"] + total["output"]


def by_session(conn, ids) -> dict[str, dict]:
    """Session id -> its totals, subagents included."""
    ids = list(ids)
    if not ids:
        return {}
    return totals(conn.execute(f"SELECT * FROM token_usage WHERE session_id IN ({','.join('?' * len(ids))})", ids),
                  lambda r: r["session_id"])


def _names(conn, home: Path) -> dict[str, tuple[str, str]]:
    """Session id -> (name, folder)."""
    names = {s["id"]: (s["title"], s["directory"]) for s in opencode_sessions(home)}
    for r in conn.execute("SELECT session_id, title, first_prompt, project_path FROM agents WHERE kind='session'"):
        old = names.get(r["session_id"], ("", ""))
        names[r["session_id"]] = (r["title"] or old[0] or " ".join((r["first_prompt"] or "").split())[:80],
                                  r["project_path"] or old[1])
    return names


STATS_DAYS = (7, 30, 90)   # the ranges Tower control offers


def live_sessions(conn) -> list[dict]:
    """Sessions running in an open tab now: id, tool, name and the tab."""
    from . import home, push, view
    panes = set(push._tmux("list-panes", "-a", "-F", "#{pane_id}").split())
    found = {}
    for r in conn.execute("SELECT * FROM agents WHERE kind='session' AND ended_at IS NULL AND tmux_pane IS NOT NULL "
                          "ORDER BY last_activity_at DESC"):
        if r["tmux_pane"] not in panes or view.pid_alive(r["pid"]) is False or r["session_id"] in found:
            continue
        tab = home.open_tab(conn, r["key"])
        if tab:
            found[r["session_id"]] = {"id": r["session_id"], "tool": home._tool(r), "name": tab["name"],
                                      "tab": tab["name"], "window": tab["window"]}
    return list(found.values())


def stats(conn, home: Path, now: float | None = None) -> dict:
    """Tower control's Tokens card: the live sessions' totals, one row per day, and for each range the closed
    sessions that cost most. `unpriced` names the models without a known price."""
    now = now or time.time()
    live = live_sessions(conn)
    used = by_session(conn, [s["id"] for s in live])
    live = sorted(({**s, **used.get(s["id"], _total())} for s in live), key=_size, reverse=True)

    today = date.fromtimestamp(now)

    def since(days: int) -> float:   # whole local days, today included
        return datetime.combine(today - timedelta(days=days - 1), datetime.min.time()).timestamp()
    rows = conn.execute("SELECT *, date(hour, 'unixepoch', 'localtime') AS day FROM token_usage WHERE hour>=?",
                        (since(max(STATS_DAYS)),)).fetchall()
    by_day, sessions = totals(rows, lambda r: r["day"]), defaultdict(set)
    for r in rows:
        sessions[r["day"]].add(r["session_id"])
    days = []
    for back in range(max(STATS_DAYS) - 1, -1, -1):
        day = (today - timedelta(days=back)).isoformat()
        days.append({"day": day, "sessions": len(sessions[day]), **by_day.get(day, _total())})

    open_ids, names, closed = {s["id"] for s in live}, _names(conn, home), {}
    last = {r["session_id"]: (r["tool"], r["hour"]) for r in sorted(rows, key=lambda r: r["hour"])}
    for n in STATS_DAYS:
        found = totals((r for r in rows if r["hour"] >= since(n) and r["session_id"] not in open_ids),
                       lambda r: r["session_id"])
        biggest = sorted(found.items(), key=lambda item: _size(item[1]), reverse=True)[:10]
        closed[str(n)] = [{"id": sid, "tool": last[sid][0], "at": last[sid][1],
                           "name": names.get(sid, ("", ""))[0] or sid[:12], **total} for sid, total in biggest]
    unpriced = sorted({r["model"] for r in rows if cost(r["model"], r) is None})
    return {"live": live, "days": days, "closed": closed, "unpriced": unpriced, "every_s": SCAN_EVERY_S}


def short(n: int) -> str:
    return f"{n / 1e9:.1f}B" if n >= 1e9 else f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1000 else str(n)


def cost_text(total: dict) -> str:
    """'$24.92'; '$1.10+?' when part of it has no known price, '?' when nothing has."""
    known = usd(total)
    if total["unpriced"]:
        return f"${known:,.2f}+?" if known else "?"
    return f"${known:,.2f}"


def report(conn, home: Path, by: str = "session", days: float = 7, as_csv: bool = False, limit: int = 30,
           out=None) -> None:
    """A table by session, day or model; or every stored row as CSV."""
    out = out or sys.stdout
    since = time.time() - days * 86400 if days else 0
    names = _names(conn, home)
    if as_csv:
        writer = csv.writer(out)
        writer.writerow(["hour", "tool", "session_id", "subagent_id", "session", "folder", "model", *COUNTS, "est_cost_usd"])
        for r in conn.execute("SELECT * FROM token_usage WHERE hour>=? ORDER BY hour, session_id, agent_id", (since,)):
            writer.writerow([datetime.fromtimestamp(r["hour"]).astimezone().isoformat(), r["tool"], r["session_id"],
                             r["agent_id"], *names.get(r["session_id"], ("", "")), r["model"], *(r[c] for c in COUNTS),
                             "" if (parts := cost(r["model"], r)) is None else round(sum(parts.values()), 6)])
        return
    rows = conn.execute("SELECT *, date(hour, 'unixepoch', 'localtime') AS day FROM token_usage WHERE hour>=? "
                        "ORDER BY hour", (since,)).fetchall()
    column = {"session": "session_id", "model": "model", "day": "day"}[by]
    tools = {r["session_id"]: r["tool"] for r in rows}
    found = sorted(totals(rows, lambda r: r[column]).items(), reverse=True,
                   key=lambda item: item[0] if by == "day" else _size(item[1]))
    print(f"{'est. cost':>10} {'input':>8} {'cache write':>11} {'cache read':>10} {'output':>8} {'replies':>8}  {by}",
          file=out)
    for k, total in found[:limit]:
        label = f"{tools[k]:8} {names.get(k, ('', ''))[0] or k[:12]}"[:80] if by == "session" else k
        print(f"{cost_text(total):>10} {short(total['input']):>8} {short(total['cache_write']):>11} "
              f"{short(total['cache_read']):>10} {short(total['output']):>8} {total['replies']:>8}  {label}", file=out)
    if len(found) > limit:
        print(f"+ {len(found) - limit} more (-n {len(found)})", file=out)
    print("Estimated cost: at API list prices, not money spent. ? = tokens of a model without a known price "
          "(prices.py).", file=out)
