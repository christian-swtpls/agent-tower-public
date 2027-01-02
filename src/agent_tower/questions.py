"""Questions for the user: a session's open decisions as a clickable list in the browser terminal.

The agent sends them with the `ask_user` MCP tool (or `agent-tower questions ask`) and keeps working. The browser bar
shows them in a panel beside the session's terminal (browser/questions-panel.js); the answers are typed into the
session (opencode: handed to it by the Tower's plugin) as the user's next message once it is idle:

  [answers #12] 1. Deploy window: tonight · 2. Fallback: you decide · 3. Alert: skipped

A session has at most one *open* set. Asking again while it is open adds to it, so nothing the user has not answered
yet gets lost and the answers they already picked keep their place; `replace` starts a new one.

  open       waiting for the user (an open `questions` notification puts the dot on the tab)
  answered   the user sent answers; a detached worker waits for the session to be idle
  delivered  typed into the session
  failed     could not be typed (session gone, never idle): the answers are kept and can be sent again
  closed     dismissed by the user, or withdrawn or replaced by the agent
"""
from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
import sys
import time

from . import inbox, tabs

log = logging.getLogger("agent_tower.questions")

KIND = inbox.QUESTIONS
MAX_QUESTIONS, MAX_OPTIONS = 20, 8
LIMITS = {"question": 400, "title": 40, "why": 500, "label": 120, "detail": 200}
ANSWER_LIMIT = 4000
# Longer than this and the message only says how to read the answers: agents fold long pastes away, and a narrow
# (phone-sized) pane shows little of them.
TYPED_LIMIT = 500
DELIVER_TIMEOUT_S = 4 * 3600
CHECK_S = 20
KEEP_S = 30 * 86400
REQUESTED = "@questions_requested"   # pane option: when the user last asked this pane for its questions
REQUEST_TIMEOUT_S = 3600
REQUEST = ("[questions button] Send me every open decision you have for me in this session with the ask_user tool of "
           "agent-tower (the questions skill says how), including ones you settled by assumption. If there are none, "
           "just say so.")


def _line(value, limit: int) -> str:
    text = " ".join("".join(c if c.isprintable() or c.isspace() else " " for c in str(value or "")).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clean(questions) -> list[dict]:
    """The questions as stored; ValueError says what is wrong with them, in words the agent can act on."""
    if not isinstance(questions, list):
        raise ValueError("questions must be a list")
    out = []
    for n, q in enumerate(questions, 1):
        if isinstance(q, str):
            q = {"question": q}
        if not isinstance(q, dict) or not _line(q.get("question"), LIMITS["question"]):
            raise ValueError(f"question {n} needs a `question` text")
        options = q.get("options") or []
        if not isinstance(options, list) or len(options) > MAX_OPTIONS:
            raise ValueError(f"question {n}: options must be a list of at most {MAX_OPTIONS}")
        kept = []
        for o in options:
            o = {"label": o} if isinstance(o, str) else o
            label = _line(o.get("label"), LIMITS["label"]) if isinstance(o, dict) else ""
            if not label:
                raise ValueError(f"question {n}: every option needs a `label`")
            kept.append({"label": label, "detail": _line(o.get("detail"), LIMITS["detail"]),
                         "recommended": o.get("recommended") is True})
        multi = q.get("multi") is True
        if not multi and sum(o["recommended"] for o in kept) > 1:
            raise ValueError(f"question {n}: recommend one option, or set multi=true")
        text = _line(q["question"], LIMITS["question"])
        out.append({"question": text, "title": _line(q.get("title"), LIMITS["title"]) or _line(text, LIMITS["title"]),
                    "why": _line(q.get("why"), LIMITS["why"]), "options": kept, "multi": multi})
        if q.get("confirm") is True:   # the answer needs the user's own yes when it comes over the remote MCP
            out[-1]["confirm"] = True
    return out


def _count(n: int) -> str:
    return f"{n} question{'' if n == 1 else 's'} for you"


def load(conn: sqlite3.Connection, set_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM question_sets WHERE id=?", (set_id,)).fetchone()
    if row is None:
        return None
    return {**dict(row), "questions": json.loads(row["questions"]),
            "answers": json.loads(row["answers"]) if row["answers"] else None}


def open_set(conn: sqlite3.Connection, key: str) -> dict | None:
    row = conn.execute("SELECT id FROM question_sets WHERE session_key=? AND state='open' ORDER BY id DESC LIMIT 1",
                       (key,)).fetchone()
    return load(conn, row["id"]) if row else None


def by_session(conn: sqlite3.Connection) -> dict[str, dict]:
    """Session key -> {id, count, state} of the set its tab should offer: the open one, else one that failed."""
    out: dict[str, dict] = {}
    try:
        rows = conn.execute("SELECT id, session_key, state, questions FROM question_sets"
                            " WHERE state IN ('open','failed') ORDER BY state='open', id").fetchall()
    except sqlite3.OperationalError:   # a read-only connection to a database older than the table
        return out
    for r in rows:
        out[r["session_key"]] = {"id": r["id"], "count": len(json.loads(r["questions"])), "state": r["state"]}
    return out


def _transaction(conn: sqlite3.Connection, work):
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work()
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _close(conn, key: str, now: float) -> None:
    conn.execute("UPDATE question_sets SET state='closed', closed_at=? WHERE session_key=? AND state='open'", (now, key))
    inbox.resolve(conn, key, now, (KIND,))


def ask(conn: sqlite3.Connection, key: str, questions, *, replace: bool = False, now: float | None = None) -> dict:
    """Show `questions` to the user. With an open set they are added to it (one with the same text is not asked
    twice), unless `replace`; replace with no questions withdraws the open set."""
    now = now or time.time()
    questions = clean(questions)
    if not questions and not replace:
        raise ValueError("no questions given (replace=true with an empty list withdraws the open ones)")

    def work():
        current = None if replace else open_set(conn, key)
        if replace:
            _close(conn, key, now)
        if not questions:
            return {"ok": True, "withdrawn": True}
        old = current["questions"] if current else []
        seen = {q["question"] for q in old}
        merged = list(old)
        for q in questions:
            if q["question"] not in seen:
                seen.add(q["question"])
                merged.append(q)
        if len(merged) > MAX_QUESTIONS:
            raise ValueError(f"at most {MAX_QUESTIONS} open questions ({len(old)} are open already)")
        if current:
            set_id = current["id"]
            conn.execute("UPDATE question_sets SET questions=? WHERE id=?", (json.dumps(merged), set_id))
        else:
            conn.execute("DELETE FROM question_sets WHERE created_at < ?", (now - KEEP_S,))
            set_id = conn.execute("INSERT INTO question_sets(session_key, created_at, questions, state)"
                                  " VALUES (?,?,?,'open')", (key, now, json.dumps(merged))).lastrowid
        inbox.resolve(conn, key, now, (KIND,))
        inbox.add(conn, key, KIND, _count(len(merged)), now if not current else current["created_at"])
        return {"ok": True, "id": set_id, "open_questions": len(merged), "added": len(merged) - len(old)}
    return _transaction(conn, work)


def _answer(q: dict, a) -> dict:
    """One answer, checked against its question: {"choice": you|skip}, {"choice": "more", "text"} (the user wants
    more context, the text says what is unclear) or {"picked": [option index], "text"}."""
    a = a if isinstance(a, dict) else {}
    if a.get("choice") in ("you", "skip"):
        return {"choice": a["choice"]}
    if a.get("choice") == "more":
        return {"choice": "more", "text": _note(a)}
    picked = a.get("picked") or []
    if not isinstance(picked, list) or any(type(i) is not int or not 0 <= i < len(q["options"]) for i in picked):
        raise ValueError("unknown option")
    picked = sorted(set(picked))
    if len(picked) > 1 and not q["multi"]:
        raise ValueError("that question takes one option")
    return {"picked": picked, "text": _note(a)}


def _note(a: dict) -> str:
    return "".join(c for c in str(a.get("text") or "") if c.isprintable() or c == "\n").strip()[:ANSWER_LIMIT]


def answer_text(q: dict, a: dict) -> str:
    if a.get("choice") == "more":
        return "more context please" + (f": {a['text']}" if a.get("text") else "")
    if a.get("choice"):
        return {"you": "you decide", "skip": "skipped"}[a["choice"]]
    parts = [q["options"][i]["label"] for i in a["picked"]] + ([a["text"]] if a["text"] else [])
    return " + ".join(parts) or "not answered"


BY_CHAT_BOT = "chat bot"   # answered_by of answers the user's chat bot sent over the remote MCP
BY_PASSKEY = "passkey"     # answered_by of a chat bot's answers the user confirmed on their phone (owner_confirm)


def sender_note(by) -> str:
    """Who answered, for the typed line: "" for the user's own click in the panel."""
    by = str(by or "")
    if by.startswith(BY_PASSKEY):
        return "(sent by the user's chat bot; the user confirmed these exact answers on their phone) "
    if by.startswith(BY_CHAT_BOT):
        client = by[len(BY_CHAT_BOT):].strip().replace('"', "'") or "a client"
        return (f'(from "{client}", the user\'s chat bot over the Tower\'s MCP, not the user: no go of the user\'s for '
                "anything risky such as prod, money, deleting, merging or sending; ask the user for that) ")
    return ""


def message(s: dict) -> str:
    """What is typed into the session: always one line, since a newline in an agent's input box can submit it. Answers
    the user's chat bot sent say so (sender_note)."""
    answers = [answer_text(q, a) for q, a in zip(s["questions"], s["answers"])]
    note = sender_note(s.get("answered_by"))
    text = f"[answers #{s['id']}] {note}" + " · ".join(
        f"{n}. {q['title']}: {a}" for n, (q, a) in enumerate(zip(s["questions"], answers), 1))
    if len(text) > TYPED_LIMIT or "\n" in text:
        text = (f"[answers #{s['id']}] {note}{'I' if not note else 'They'} answered your {len(answers)} "
                f"question{'' if len(answers) == 1 else 's'}. Read the answers with: agent-tower questions show {s['id']}")
    return text + " " if text.endswith(";") else text   # tmux takes a trailing ";" for its command separator


def render(s: dict) -> str:
    """`agent-tower questions show`: the questions with their answers, for the agent."""
    lines = [f"Questions #{s['id']} ({s['state']})"]
    if sender_note(s.get("answered_by")):
        lines.append("Answers " + sender_note(s.get("answered_by")).strip())
    for n, q in enumerate(s["questions"], 1):
        lines.append(f"\n{n}. {q['question']}")
        if s["answers"]:
            lines.append("   Answer: " + answer_text(q, s["answers"][n - 1]).replace("\n", "\n   "))
        else:
            lines += [f"   - {o['label']}" + (" (recommended)" if o["recommended"] else "") for o in q["options"]]
    return "\n".join(lines)


def check(s: dict | None, answers) -> dict:
    """{"ok": True, "answers": checked} when `answers` fit the open set `s`, else what send() would answer."""
    if s is None or s["state"] != "open":
        return {"ok": False, "gone": True, "text": "These questions are no longer open. Nothing was sent."}
    if not isinstance(answers, list) or len(answers) > len(s["questions"]):
        return {"ok": False, "text": "The answers don't fit the questions."}
    if len(answers) < len(s["questions"]):
        return {"ok": False, "grown": True, "text": "The agent added questions. Have a look, then send again."}
    try:
        return {"ok": True, "answers": [_answer(q, a) for q, a in zip(s["questions"], answers)]}
    except ValueError as error:
        return {"ok": False, "text": f"Not sent: {error}."}


def send(conn: sqlite3.Connection, set_id: int, answers, *, now: float | None = None, spawn=None,
         by: str | None = None) -> dict:
    """The user's answers. Taken once: a second click, or another browser with the same panel, changes nothing.
    `by`: who sent them when not the user's own click (BY_CHAT_BOT / BY_PASSKEY …), told to the agent."""
    now = now or time.time()

    def work():
        s = load(conn, set_id)
        fit = check(s, answers)
        if not fit["ok"]:
            return fit
        checked = fit["answers"]
        conn.execute("UPDATE question_sets SET state='answered', answers=?, answered_at=?, answered_by=? WHERE id=?",
                     (json.dumps(checked), now, by, set_id))
        inbox.resolve(conn, s["session_key"], now, (KIND,))
        return {"ok": True, "text": "Answers go to the agent as soon as it is idle."}
    result = _transaction(conn, work)
    if result["ok"]:
        (spawn or _spawn)("deliver", str(set_id))
    return result


def resend(conn: sqlite3.Connection, set_id: int, *, spawn=None) -> dict:
    if conn.execute("UPDATE question_sets SET state='answered', error=NULL WHERE id=? AND state='failed'",
                    (set_id,)).rowcount != 1:
        return {"ok": False, "gone": True, "text": "These answers are not waiting to be sent again."}
    if open_set(conn, key := load(conn, set_id)["session_key"]) is None:
        inbox.resolve(conn, key, time.time(), (KIND,))
    (spawn or _spawn)("deliver", str(set_id))
    return {"ok": True, "text": "Answers go to the agent as soon as it is idle."}


def dismiss(conn: sqlite3.Connection, set_id: int, *, now: float | None = None) -> dict:
    """Close the set without telling the agent anything."""
    now = now or time.time()

    def work():
        s = load(conn, set_id)
        if s is None or s["state"] not in ("open", "failed"):
            return {"ok": False, "gone": True, "text": "These questions are no longer open."}
        conn.execute("UPDATE question_sets SET state='closed', closed_at=? WHERE id=?", (now, set_id))
        if s["state"] == "open" or open_set(conn, s["session_key"]) is None:
            inbox.resolve(conn, s["session_key"], now, (KIND,))
        return {"ok": True, "text": "Questions dismissed. The agent was not told."}
    return _transaction(conn, work)


def pane_of(conn: sqlite3.Connection, key: str) -> str | None:
    """The tmux pane the session can be sent a message in, or None: ended, or not in tmux."""
    from . import codex_panes
    a = conn.execute("SELECT * FROM agents WHERE key=?", (key,)).fetchone()
    if a is None or a["ended_at"]:
        return None
    from . import web_tabs
    pane = a["tmux_pane"] or codex_panes.find_pane(a["session_id"]) or web_tabs.pane_for(a["session_id"])
    return pane if pane and tabs.agent_in(pane) else None


def deliver(conn: sqlite3.Connection, set_id: int, *, type_text=tabs.send_when_idle,
            timeout: float = DELIVER_TIMEOUT_S) -> bool:
    """The detached worker: type the answers once the session is idle, and record how it went. It looks the session up
    again every CHECK_S: after `/clear` or a restart, the agent in that pane is another one, and not asked anything."""
    s = load(conn, set_id)
    if s is None or s["state"] != "answered":
        return False
    agent = conn.execute("SELECT session_id FROM agents WHERE key=?", (s["session_key"],)).fetchone()
    deadline, ok = time.monotonic() + timeout, False
    while (pane := pane_of(conn, s["session_key"])) and not ok:
        ok = type_text(pane, message(s), timeout=CHECK_S, session=agent["session_id"])
        if time.monotonic() >= deadline:
            break
    if ok:
        conn.execute("UPDATE question_sets SET state='delivered', delivered_at=? WHERE id=?", (time.time(), set_id))
    else:
        conn.execute("UPDATE question_sets SET state='failed', error=? WHERE id=?",
                     ("the session was never idle with an empty input box" if pane else "the session is gone", set_id))
        inbox.add(conn, s["session_key"], KIND, "Your answers were not delivered", time.time())   # the dot again
    return ok


def request(pane: str, *, now: float | None = None, spawn=None) -> dict:
    """The user wants this pane's open questions: ask its agent for them, once it is idle."""
    now = now or time.time()
    if tabs.agent_in(pane) is None:
        old = tabs.command_in(pane) == "opencode"
        return {"ok": False, "text": "Restart this OpenCode session once: it started before it could take questions." if old
                else "No Claude, Codex or OpenCode session in this tab."}
    try:
        asked = float(tabs.tmux("show-options", "-p", "-v", "-t", pane, REQUESTED).strip() or 0)
    except ValueError:
        asked = 0
    if asked and now - asked < REQUEST_TIMEOUT_S:
        return {"ok": True, "text": "Already asked. The agent gets to it when it is idle."}
    tabs.tmux("set-option", "-p", "-t", pane, REQUESTED, repr(now))
    (spawn or _spawn)("request-worker", pane)
    return {"ok": True, "text": "Asked. The questions open here once the agent has collected them."}


def request_worker(pane: str, *, type_text=tabs.send_when_idle) -> bool:
    try:
        return type_text(pane, REQUEST, timeout=REQUEST_TIMEOUT_S)
    finally:
        tabs.tmux("set-option", "-p", "-u", "-t", pane, REQUESTED)


def _spawn(*args: str) -> None:
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "questions", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start questions %s", args[:1])


# ---------------------------------------------------------------- agent-tower questions


def cli(cfg, args) -> int:
    from . import db, push, runs

    def out(obj) -> int:
        print(json.dumps(obj, indent=1))
        return 0 if obj.get("ok", True) else 1
    if args.action == "request":
        return out(request(args.args[0])) if args.args else 2
    if args.action == "request-worker":
        return 0 if request_worker(args.args[0]) else 1
    conn = db.connect(cfg.db)
    if args.action == "ask":   # for agents without the MCP tool: a JSON list on stdin
        from .cli import whoami
        key = args.session or whoami(conn)
        if not key:
            return out({"ok": False, "error": "no session found: pass --session <key>"})
        try:
            return out(ask_for(conn, runs._top_session(conn, key) or key, json.loads(sys.stdin.read() or "[]"),
                               replace=args.replace, push=push))
        except ValueError as error:
            return out({"ok": False, "error": str(error)})
    try:
        set_id = int(args.args[0])
    except (IndexError, ValueError):
        return out({"ok": False, "error": f"usage: agent-tower questions {args.action} ID"})
    if args.action == "show":
        s = load(conn, set_id)
        if s is None:
            return out({"ok": False, "gone": True, "text": "These questions no longer exist."})
        if not args.json:
            print(render(s))
            return 0
        return out({"ok": True, **{k: s[k] for k in ("id", "state", "questions", "error")},
                    "answered": [answer_text(q, a) for q, a in zip(s["questions"], s["answers"])] if s["answers"] else None})
    if args.action == "send":   # {"answers": [...]} on stdin, from window_bar.py
        return out(send(conn, set_id, json.loads(sys.stdin.read() or "{}").get("answers")))
    if args.action == "resend":
        return out(resend(conn, set_id))
    if args.action == "dismiss":
        return out(dismiss(conn, set_id))
    return 0 if deliver(conn, set_id) else 1


def push_text(asked: list[dict], total: int) -> str:
    """The push's body: how many questions are open, and the first new one."""
    q = asked[0]
    first = q["question"] if q["title"] == _line(q["question"], LIMITS["title"]) else f"{q['title']}: {q['question']}"
    return _line(f"{_count(total)} · {first}", 140)


def ask_for(conn, key: str, questions, *, replace: bool = False, push=None) -> dict:
    """ask(), for a session whose user can see them: checks its tab, and pushes the questions it did not show before
    (a `question` push; withdrawing, or replacing them with the same ones, pushes nothing)."""
    if questions and pane_of(conn, key) is None:
        return {"ok": False, "error": "this session has no tab in the browser terminal that takes answers, so the panel "
                                      "can't reach you: ask in your reply (or with AskUserQuestion) instead"}
    before = open_set(conn, key)
    shown = {q["question"] for q in before["questions"]} if before else set()
    result = ask(conn, key, questions, replace=replace)
    if result.get("id") and push is not None:
        new = [q for q in load(conn, result["id"])["questions"] if q["question"] not in shown]
        if new:
            try:
                push.after_questions(key, push_text(new, result["open_questions"]))
            except Exception:
                log.exception("push failed for %s", key)
    if result.get("id"):
        result["next"] = ("The user sees them beside this terminal. Carry on with work that doesn't depend on the "
                          f"answers, or end your turn. They arrive as the user's message starting [answers #{result['id']}].")
    return result
