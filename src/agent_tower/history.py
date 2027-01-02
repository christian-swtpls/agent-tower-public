"""A session's recent timeline, for the remote MCP's `session_history`: "why did it stall in the last hour?".

Oldest first, one line per thing that happened, each starting HH:MM (local time):
  ▶  a prompt came in, and from whom: the user, another tab, the chat bot, a patrol, the questions panel, a
     background task's notification
  ■  the turn ended (or was interrupted), with its length, its tool calls and the first line of its reply
  ?  a permission prompt or the agent's own question opened, and when it was answered
  ⧗  what the agent said it waits for (agent_status_update waiting_for), as it changed
  ⛔ a blocker opened or was resolved
  ·  idle: more than IDLE_GAP_S between the end of a turn and the next prompt, with nothing open for the user
Then a summary: time working, waiting on the user (prompts, questions, a reported wait), idle, and the longest idle gap
with what came before it.

Source: the `events` table (the hooks' UserPromptSubmit, Stop, Interrupt, PreToolUse, PermissionRequest and
Notification; the MCP's agent_status_update), `question_sets` and `blockers`. Claude, Codex and OpenCode write the same
events: OpenCode's plugin maps chat.message, session.idle, session.error (aborted), tool.execute.before,
permission.asked/replied and question.asked/replied onto them (opencode_plugin.js, opencode2_plugin.js), so one
walk serves all three. A turn whose end was never seen (a plugin reloaded mid-turn) ends at the next prompt.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time

IDLE_GAP_S = 300
LINES = 55          # the timeline's lines at most; the summary comes on top
CLIP = 90
TURN_EVENTS = ("UserPromptSubmit", "Stop", "Interrupt")
ASKING = ("permission_prompt", "elicitation_dialog", "subagent_permission")
ANSWERED = ("permission_answered", "question_answered")
# Events that show a permission prompt or an agent's question was answered (or the session moved past it).
MOVED_ON = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit", "Stop", "Interrupt", "SessionEnd")
MESSAGE = re.compile(r'\[message #(\d+) from "([^"]*)"([^\]]*)\]\s*(.*)', re.S)
ANSWERS = re.compile(r"\[answers #(\d+)\]")
PATROL_CHOICE = re.compile(r"\[(?:action|redraft) #\d+ · ([^\]]+)\]")
PATROL_RUN = re.compile(r"\(Scheduled run of cron job (['\"])(.+?)\1")   # cron.py's run prompt (cron_tidy.RUN_PROMPT)


def hhmm(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def span(seconds: float) -> str:
    """4m12s, 1h05m, 40s."""
    s = int(max(0, seconds))
    if s >= 3600:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m{s % 60:02d}s" if s < 600 else f"{s // 60}m"
    return f"{s}s"


def _clip(text, n: int = CLIP) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _first_line(text) -> str:
    return _clip(next((line for line in str(text or "").splitlines() if line.strip()), ""))


def prompt_from(prompt: str, patrol: str | None = None) -> str:
    """Who a prompt came from, and its start: 'from the user: …', 'from tab "x": …', 'from chat bot "x": …'."""
    text = str(prompt or "").strip()
    m = MESSAGE.match(text)
    if m:
        who = "chat bot" if "chat bot" in m.group(3) else "tab"
        return f'message #{m.group(1)} from {who} "{m.group(2)}": {_clip(m.group(4), 70)}'
    m = ANSWERS.match(text)
    if m:
        return f"answers #{m.group(1)} from the user (questions panel)"
    m = PATROL_CHOICE.match(text)
    if m:
        return f"the user's choice on patrol {m.group(1).strip()}: {_clip(text[m.end():], 60)}"
    if text.startswith(("[stage draft", "[shorten draft")):
        return "a draft button from the user (drafts panel)"
    if text.startswith("[notification button]"):
        return f"a notification button from the user: {_clip(text[len('[notification button]'):], 60)}"
    if text.startswith(("<task-notification", "<agent-message", "[SYSTEM NOTIFICATION", "[dagu #")):
        return "a background task's notification"
    if text.startswith("<system-reminder"):
        return "a system reminder"
    m = PATROL_RUN.search(text)
    if m:
        rest = _clip(text[:m.start()] if m.start() > 0 else "", 60)
        return f"patrol {m.group(2)}'s run" + (f": {rest}" if rest else "")
    if patrol:
        return f"patrol {patrol}: {_clip(text, 70)}"
    return f"from the user: {_clip(text, 70)}"


def _payload(row) -> dict:
    try:
        p = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        return {}
    return p if isinstance(p, dict) else {}


def _table(conn, sql: str, args: tuple) -> list[sqlite3.Row]:
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:   # an old DB without the table
        return []


def _merge(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(x for x in spans if x[1] > x[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _overlap(spans: list[tuple[float, float]], start: float, end: float) -> float:
    return sum(max(0.0, min(end, b) - max(start, a)) for a, b in spans)


def _from_user(source: str) -> bool:
    return source.startswith(("from the user", "answers #", "a notification button", "a draft button",
                              "the user's choice"))


def build(conn, key: str, since_minutes: int = 60, *, now: float | None = None, patrol: str | None = None) -> dict:
    """The timeline and summary of session `key` over the last `since_minutes`. `patrol`: the job's name when the
    session is a patrol's tab, so its plain prompts show as the patrol's."""
    now = now or time.time()
    minutes = max(1, int(since_minutes))
    since = now - minutes * 60
    lines: list[tuple[float, int, str]] = []   # (ts, order, text); order keeps a turn's end before the next prompt

    def add(ts: float, text: str, order: int = 1) -> None:
        lines.append((max(ts, since), order, text))

    rows = conn.execute("SELECT id, event_type, ts, summary, payload FROM events WHERE agent_key=? AND ts>=? AND ts<=?"
                        " ORDER BY ts, id", (key, since, now)).fetchall()
    tools = [r[0] for r in conn.execute(
        "SELECT ts FROM events WHERE (agent_key=? OR agent_key LIKE ?) AND event_type='PreToolUse' AND ts>=?",
        (key, key + "/%", since))]
    before = conn.execute(
        "SELECT event_type, ts, summary, payload FROM events WHERE agent_key=? AND ts<? AND event_type IN"
        f" ({','.join('?' * len(TURN_EVENTS))}) ORDER BY ts DESC LIMIT 1", (key, since, *TURN_EVENTS)).fetchone()
    reported = conn.execute(
        "SELECT ts, event_type, payload FROM events WHERE agent_key=? AND ts<? AND (event_type='agent_resume' OR"
        " (event_type='agent_status_update' AND json_valid(payload) AND json_extract(payload, '$.waiting_for') IS NOT NULL)"
        " OR (event_type='UserPromptSubmit')) ORDER BY ts DESC LIMIT 20", (key, since)).fetchall()
    sets = _table(conn, "SELECT id, created_at, questions, answered_at, closed_at FROM question_sets WHERE session_key=?"
                        " AND created_at<=? AND COALESCE(answered_at, closed_at, ?)>=?", (key, now, now, since))
    blockers = _table(conn, "SELECT description, created_at, resolved_at, resolution FROM blockers WHERE agent_key=?"
                            " AND created_at<=? AND COALESCE(resolved_at, ?)>=?", (key, now, now, since))
    if not rows and before is None and not sets and not blockers:
        return {"ok": True, "timeline": [], "summary": f"nothing recorded in the last {minutes} min"}
    ended = conn.execute("SELECT ended_at, end_reason FROM agents WHERE key=?", (key,)).fetchone()
    if not rows and ended is not None and ended["ended_at"] and ended["ended_at"] < since:
        return {"ok": True, "timeline": [], "summary": f"the session ended at {hhmm(ended['ended_at'])}"
                                                       f" ({ended['end_reason'] or 'other'}), before the window"}

    # What the user was asked outside the turns: question sets and the agent's reported waits.
    asked: list[tuple[float, float]] = []
    for q in sets:
        end = q["answered_at"] or q["closed_at"] or now
        asked.append((q["created_at"], end))
        try:
            qs = json.loads(q["questions"] or "[]")
        except ValueError:
            qs = []
        first = (qs[0].get("title") or qs[0].get("question")) if qs and isinstance(qs[0], dict) else ""
        if q["created_at"] >= since:
            add(q["created_at"], f"? asked the user {len(qs)} question{'' if len(qs) == 1 else 's'} (#{q['id']}):"
                                 f" {_clip(first, 60)}")
        if q["answered_at"] and q["answered_at"] <= now:
            add(q["answered_at"], f"? questions #{q['id']} answered after {span(q['answered_at'] - q['created_at'])}")
        elif q["closed_at"] and q["closed_at"] <= now:
            add(q["closed_at"], f"? questions #{q['id']} withdrawn")
    for b in blockers:
        if b["created_at"] >= since:
            add(b["created_at"], f"⛔ blocker: {_clip(b['description'])}")
        if b["resolved_at"] and b["resolved_at"] <= now:
            add(b["resolved_at"], "⛔ blocker resolved" + (f": {_clip(b['resolution'], 60)}" if b["resolution"] else ""))

    waiting_for, wait_from = None, None
    for r in reported:   # the newest of these before the window says whether a reported wait was still on
        if r["event_type"] == "agent_status_update":
            waiting_for = _payload(r).get("waiting_for") or None
            wait_from = since if waiting_for else None
            break
        if r["event_type"] == "agent_resume" or _from_user(prompt_from(_payload(r).get("prompt"), patrol)):
            break

    def wait_ends(ts: float) -> None:
        nonlocal waiting_for, wait_from
        if wait_from is not None:
            asked.append((wait_from, ts))
        waiting_for, wait_from = None, None

    turns: list[dict] = []
    prompts: list[tuple[float, float]] = []   # permission prompts and the agent's own questions, open → answered
    prompt_open: float | None = None
    if before is not None and before["event_type"] == "UserPromptSubmit":
        turns.append({"start": since, "from": "(before the window) " + prompt_from(_payload(before).get("prompt"), patrol)})
    last_end = before["ts"] if before is not None and before["event_type"] != "UserPromptSubmit" else None
    last_what = ("turn ended: " + (_first_line(before["summary"]) or "(no reply)")) if last_end else "the window's start"
    gaps: list[tuple[float, float, str]] = []
    if last_end is None and not turns:   # nothing before: idle from the window's start, or from the session's first event
        last_end = rows[0]["ts"] if rows and before is None else since

    for e in rows:
        ev, ts = e["event_type"], e["ts"]
        p = _payload(e) if ev in ("Notification", "UserPromptSubmit", "Stop", "agent_status_update",
                                  "PermissionRequest", "SessionStart", "SessionEnd") else {}
        nt = p.get("notification_type") if ev == "Notification" else None
        if prompt_open is not None and (ev in MOVED_ON or nt in ANSWERED):
            prompts.append((prompt_open, ts))
            add(ts, f"? {'dropped (interrupted)' if ev == 'Interrupt' else 'answered'} after {span(ts - prompt_open)}", 0)
            prompt_open = None
        turn = turns[-1] if turns and "end" not in turns[-1] else None
        if ev == "UserPromptSubmit":
            if turn is not None:   # the turn before never said it ended
                turn.update(end=ts, how="turn ended (end not seen)", reply=None)
                last_end, last_what = ts, "a turn whose end was not seen"
            if last_end is not None:
                gaps.append((last_end, ts, last_what))
            last_end = None
            source = prompt_from(p.get("prompt"), patrol)
            if _from_user(source):
                if waiting_for:
                    add(ts, "⧗ the user answered what it waited for")
                wait_ends(ts)
            turns.append({"start": ts, "from": source})
        elif ev in ("Stop", "Interrupt") and turn is not None:
            reply = _first_line(p.get("last_assistant_message")) if ev == "Stop" else None
            turn.update(end=ts, how="turn ended" if ev == "Stop" else "interrupted", reply=reply)
            last_end = ts
            last_what = f"{turn['how']}: {reply}" if reply else turn["how"]
        elif (ev == "PermissionRequest" or nt in ASKING) and prompt_open is None:
            prompt_open = ts
            if ev == "PermissionRequest":
                from .store import tool_detail
                what = f"{p.get('tool_name') or 'tool'}: {tool_detail(p.get('tool_name'), p.get('tool_input')) or ''}"
            else:
                what = p.get("message") or nt
            add(ts, f"? {'question' if nt == 'elicitation_dialog' else 'permission prompt'}: {_clip(what, 70)}")
        elif ev == "agent_status_update" and "waiting_for" in p:
            new = p.get("waiting_for") or None
            if new != waiting_for:
                add(ts, f"⧗ waits for: {_clip(new, 70)}" if new else "⧗ waits for nothing now")
                wait_ends(ts)
                if new:
                    waiting_for, wait_from = new, ts
        elif ev == "agent_resume":
            wait_ends(ts)
        elif ev == "SessionStart" and p.get("source") in ("startup", "resume", None):
            add(ts, f"session started ({p.get('source') or 'startup'})")
        elif ev == "SessionEnd" and p.get("reason") != "unloaded":   # OpenCode's unload is no end (store.py)
            add(ts, f"session ended ({p.get('reason') or 'other'})")
            if turn is not None:
                turn.update(end=ts, how="session ended", reply=None)
            elif last_end is not None:
                gaps.append((last_end, ts, last_what))
            last_end = None
    if prompt_open is not None:
        prompts.append((prompt_open, now))
        add(now, f"? still open, {span(now - prompt_open)} so far", 2)
    wait_ends(now)
    if turns and "end" not in turns[-1]:
        turns[-1]["running"] = True
        turns[-1]["end"] = now
    elif last_end is not None and last_end < now:
        gaps.append((last_end, now, last_what))

    prompts, asked = _merge(prompts), _merge(asked)
    working = waiting = idle = 0.0
    longest: tuple[float, float, str] | None = None
    for t in turns:
        n = sum(1 for x in tools if t["start"] <= x <= t["end"])
        length = t["end"] - t["start"]
        held = _overlap(prompts, t["start"], t["end"])
        working += length - held
        waiting += held
        count = f"{n} tool{'' if n == 1 else 's'}"
        t["line_start"] = (t["start"], 0, f"▶ {t['from']}")
        if t.get("running"):
            t["line_end"] = (now, 2, f"… still working, {span(length)} so far, {count}")
        else:
            t["line_end"] = (t["end"], 0, f"■ {t['how']} after {span(length)}, {count}"
                                          + (f": {t['reply']}" if t.get("reply") else ""))
        t["line_one"] = (t["start"], 0, f"{'… ' if t.get('running') else ''}turn {span(length)}, {count} · "
                                        f"{_clip(t['from'], 60)}" + (f" → {_clip(t['reply'], 50)}" if t.get("reply") else ""))
    for start, end, what in gaps:
        start = max(start, since)
        user = min(end - start, _overlap(asked, start, end) + _overlap(prompts, start, end))
        rest = end - start - user
        waiting += user
        idle += rest
        if rest > IDLE_GAP_S:
            add(start, f"· idle {span(rest)}" + (f" (and {span(user)} waiting on the user)" if user >= 60 else ""), 1)
            if longest is None or rest > longest[0]:
                longest = (rest, start, what)
        elif user > IDLE_GAP_S:
            add(start, f"· waiting on the user {span(user)}", 1)

    # Two lines a turn while they fit, else one; the newest kept if even that is too long.
    full = sorted(lines + [t[k] for t in turns for k in ("line_start", "line_end")], key=lambda x: (x[0], x[1]))
    if len(full) > LINES:
        full = sorted(lines + [t["line_one"] for t in turns], key=lambda x: (x[0], x[1]))
    left_out = max(0, len(full) - LINES)
    shown = [f"{hhmm(ts)} {text}" for ts, _, text in full[left_out:]]
    if left_out:
        shown.insert(0, f"(… {left_out} earlier lines left out: ask for fewer minutes)")
    summary = (f"last {minutes} min: working {span(working)}, waiting on the user {span(waiting)}, idle {span(idle)}"
               f"; {len(turns)} turn{'' if len(turns) == 1 else 's'}")
    if longest:
        summary += f"; longest idle {span(longest[0])} from {hhmm(longest[1])}, after: {_clip(longest[2], 100)}"
    return {"ok": True, "timeline": shown, "summary": summary,
            "totals_s": {"working": round(working), "waiting_on_user": round(waiting), "idle": round(idle)}}
