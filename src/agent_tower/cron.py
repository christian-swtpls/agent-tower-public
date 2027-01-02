"""Tower cron: scheduled jobs that open a new agent tab or resume a session with a prompt, at their time.

Jobs live in ~/.config/agent-tower/jobs.toml (AGENT_TOWER_JOBS overrides it), re-read when the file changes:

    [[job]]
    name = "morning board"
    when = "0 8 * * 1-5"          # minute hour day-of-month month day-of-week, the tower's local time
    folder = "~/work"
    prompt = "/board-upkeep audit"
    mode = "open"                 # a fresh session in a new tab every run, `claude "<prompt>"` in `folder`
    model = "sonnet"              # optional: `claude --model <model>`; the user's default model without it
    agent = "opencode"            # optional: claude or opencode, an OpenCode 2 tab with its web page; missing = claude (new jobs get the Tower's default written in)

    [[job]]
    name = "prod errors"
    when = "0 */4 * * *"
    session = "<session id>"
    prompt = "Check prod errors since your last look"
    mode = "resume"               # typed into the session's tab once it is idle; else `claude --resume <id> "<prompt>"`

The scheduler runs inside the Tower home pane (the logo tab; `agent-tower cron` runs it alone where there is no
home pane). One scheduler per tower: a lock in the Tower's home; another home pane takes over if the first one stops.
Job tabs are named "◷ <job name>", carry the tmux window option @cron = job name (also set on a tab a resume
prompt is typed into) and open right after the other cron tabs; the browser bar shows them as one group on its left. In the browser terminal the logo tab opens Tower control
(browser/tower-control.js, via `agent-tower cron list|save|peek|…`): the jobs, a form to add or edit them, a read-only
peek at a job's session (its tab's screen, or its transcript's last turns once the tab is closed), the run log.

Handover notes: a fresh run remembers nothing of the runs before, so each one starts with the job's notes. The
agent writes them at the end of its run (`cron_jobs(action="report", …, notes=…)`), they are kept in the job's state
(`notes`: text, at, session, by) and can be set by hand (Tower control's form, `agent-tower cron notes NAME`). A run
that left no notes hands on the last answer of its session instead (`carried()`).

Rules: a run is skipped while the job's previous run still works; runs missed while the tower was down are not
caught up; each run (started, typed, skipped, failed) is appended to cron.log in the Tower's home. Once a minute the
scheduler closes the tabs of finished runs (cron_tidy.py has the rules).

Reports: at the end of a run the agent posts one line with `cron_jobs(action="report", name=…, status=ok|warn|fail,
message=…)` (`report()`). The latest report is kept in the job's state (`report`: status, message, at) and shows under
"Last run" in Tower control. A warn or fail report raises the Cron alert like a failed run until an ok report clears it.

Digest: the job's current state for the user, as Tower control shows it first on the job's card ("Now") and its first
line on the job's line. Unlike the summary (what one run did) and the notes (what the next run needs), it is the whole
picture, written for a person: what stands, what waits on them, what is fine. Each run rewrites it
(`cron_jobs(action="report", …, digest=…)`); a report without one keeps the old one. Kept in the job's state
(`digest`: text, at, session), handed to the next run so it can carry the open items over.

A report can also carry a `summary` (a few lines) and suggested `actions` (at most ACTIONS_MAX) the user takes with one
click in Tower control or from the push: `do` (an agent carries out the action's `instruction`), `link` (opens `url`)
and `dismiss` (marks it handled). `choose()` takes a click: it refuses expired actions (`until`), asks first when the
job moved on since the run (a newer run, or notes edited by hand), closes the run's other actions and keeps the
decision in the job's `decisions` (numbered, "#7"). A `do` (or the free text of "Something else…") is typed into the
run's session once idle while its tab is open (`deliver()`), else a fresh run is queued; either way the decision is
handed to the next runs (`fresh_prompt`), so no run asks again or contradicts it. A new report closes the open actions
of the reports before it (the new run was told about them and offers again what still applies).

Cron expressions are parsed here (no dependency): `*`, lists, ranges, steps, names (jan-dec, sun-sat), day of week
0-7 with 7 = Sunday, and @hourly/@daily/@weekly/@monthly/@yearly. As in Vixie cron, a job whose day of month and
day of week are both restricted runs when either matches.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import tomllib
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Callable

log = logging.getLogger("agent_tower.cron")

STATE_FILE = "cron-state.json"
LOG_FILE = "cron.log"
REMOVED_FILE = "cron-removed.jsonl"   # the notes, runs and report of removed jobs
LOCK_FILE = "cron.lock"
HEARTBEAT = "_scheduler"   # state entry of the running scheduler (job names never start with _)
PROMPTS_DIR = "cron-prompts"
AGENTS = ("claude", "codex", "opencode")   # what may run in a job's pane
JOB_AGENTS = ("claude", "opencode")         # what a job runs: `agent` in jobs.toml
OPENCODE_SESSION_ID = re.compile(r"^ses_[A-Za-z0-9]{8,64}$")
OPENCODE_SESSION = "@opencode_session"      # the pane option the Tower's plugin sets to its OpenCode session
OPENCODE_WEB = "AGENT_TOWER_OPENCODE_VIEW=web "   # an OpenCode tab shows its web page first
OPENCODE_PROVIDER = "claude-agent"          # a bare model name (sonnet) is Claude Code's, through OpenCode
OPENCODE_GRACE_S = 120    # an OpenCode tab starts its server and page before the prompt reaches it
OPENCODE_SESSION_WAIT_S = 180   # how long a run's OpenCode session id is looked for in its pane
SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$")
MODES = ("open", "resume")
STARTUP_GRACE_S = 45      # a tab just opened counts as working while the agent starts
TYPED_GRACE_S = 10        # a prompt just typed into a running agent: until its screen shows it working
DELIVER_TIMEOUT_S = 3600  # a resume prompt waits at most this long for the session to become idle
TICK_S = 15
REPORT_STATUSES = ("ok", "warn", "fail")
REPORT_MAX = 200          # characters of a report's message
NOTES_MAX = 4000          # characters of a job's handover notes
NOTES_KEPT = 30          # earlier notes kept per job (notes_history), so one bad run never loses what was known
LAST_ANSWER_MAX = 1500    # characters of the last run's last answer, handed on when that run left no notes
SUMMARY_MAX = 1500        # characters of a report's summary
DIGEST_MAX = 2000         # characters of a job's digest
ACTIONS_MAX = 4           # suggested actions per report
ACTION_KINDS = ("do", "link", "drop")
KIND_ALIASES = {"dismiss": "drop"}   # the old name of drop
NOTIFY = ("new", "alerts", "never")   # a job's pushes: a focuson opens (and warn/fail) · only warn/fail · none
FOCUSON_CONF = {"noun": 24, "id": 300, "raise": 1000, "skip": 1000}   # [job.focusons]: noun a label, the rest prose
LABEL_MAX = 60
INSTRUCTION_MAX = 2000
CHOICE_TEXT_MAX = 1000    # "Something else…": the user's own words
DRAFT_MAX = 3000          # a draft's text: the message a do action that yields a draft stages, written ahead
DRAFTS_KEPT = 5           # earlier versions of a draft kept on its action (each nudge rewrites it)
NUDGE = "nudge"           # the kind of a decision that asks the run to rewrite a draft ("shorter", "say no"), not stage it
DECISIONS_KEPT = 30
DECISIONS_HANDED = 10     # the newest decisions every fresh run is told about
TYPED_MAX = 700           # a longer decision is typed as a pointer to `agent-tower cron decision`
ACTION_ID = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
OTHER = "other"           # the action id of "Something else…"
FOLLOWUP = "followup"     # the action of a decision the user wrote with "Follow up…" (#45), with or without a report
FOLLOWUP_WHY = "follow-up"   # the `why` of the fresh run a follow-up starts when the run's tab is closed
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,63}$")   # an alias (opus, sonnet, haiku, fable) or a model id

Tmux = Callable[..., str]


def run_tmux(*args: str) -> str:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=True, timeout=10).stdout


def jobs_path() -> Path:
    return Path(os.environ.get("AGENT_TOWER_JOBS") or Path.home() / ".config/agent-tower/jobs.toml").expanduser()


# ------------------------------------------------------------------ cron expressions ----

ALIASES = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
           "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
DAYS = {d: i for i, d in enumerate("sun mon tue wed thu fri sat".split())}
FIELDS = (("minute", 0, 59, {}), ("hour", 0, 23, {}), ("day of month", 1, 31, {}), ("month", 1, 12, MONTHS),
          ("day of week", 0, 7, DAYS))


class CronError(ValueError):
    pass


def _number(text: str, label: str, names: dict) -> int:
    t = text.lower()
    if t in names:
        return names[t]
    if not t.isdigit():
        raise CronError(f"{label}: {text!r} is not a number")
    return int(t)


def _field(text: str, label: str, lo: int, hi: int, names: dict) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            if not step_text.isdigit() or int(step_text) == 0:
                raise CronError(f"{label}: step {step_text!r} must be a number above 0")
            step = int(step_text)
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            start, end = _number(a, label, names), _number(b, label, names)
            if start > end:
                raise CronError(f"{label}: range {base!r} runs backwards")
        elif base:
            start = _number(base, label, names)
            end = hi if slash else start   # "5/15" = from 5 to the end, every 15
        else:
            raise CronError(f"{label}: empty value")
        if start < lo or end > hi:
            raise CronError(f"{label}: {base!r} is outside {lo}-{hi}")
        values.update(range(start, end + 1, step))
    return values


@dataclass(frozen=True)
class Schedule:
    expr: str
    minutes: frozenset
    hours: frozenset
    doms: frozenset
    months: frozenset
    dows: frozenset          # 0 = Sunday
    dom_star: bool
    dow_star: bool

    def day_ok(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        dom_ok = day.day in self.doms
        dow_ok = day.isoweekday() % 7 in self.dows
        # Vixie cron: a field starting with * ("*", "*/2") makes both fields must-match; both restricted: either.
        return dom_ok and dow_ok if self.dom_star or self.dow_star else dom_ok or dow_ok

    def matches(self, at: datetime) -> bool:
        return at.minute in self.minutes and at.hour in self.hours and self.day_ok(at.date())

    def next_after(self, after: datetime) -> datetime | None:
        """The first matching minute strictly after `after` (local, naive), or None if there is none within 5 years
        (a date that never comes, such as 30 February)."""
        start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        hours, minutes = sorted(self.hours), sorted(self.minutes)
        day = start.date()
        for _ in range(366 * 5):
            if self.day_ok(day):
                for h in hours:
                    if day == start.date() and h < start.hour:
                        continue
                    for m in minutes:
                        if day == start.date() and h == start.hour and m < start.minute:
                            continue
                        return datetime.combine(day, dtime(h, m))
            day += timedelta(days=1)
        return None


DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


MONTH_NAMES = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _span(field: str, fmt: Callable[[int], str]) -> str | None:
    """A cron field of numbers and ranges ("7-20", "1,15") in words ("07–20"), or None for anything else."""
    parts = []
    for part in field.split(","):
        a, _, b = part.partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            return None
        parts.append(f"{fmt(int(a))}–{fmt(int(b))}" if b else fmt(int(a)))
    return ", ".join(parts)


def _words(s: Schedule) -> str:
    """Any schedule made of plain fields, piece by piece: "every 10 min, 07–20 h, 17–20 Dec"; the expression when a
    field is more than numbers, ranges and */N."""
    m, h, dom, mon, dow = s.expr.split(" ")
    out = []
    if m == "*":
        out.append("every minute")
    elif m.startswith("*/") and m[2:].isdigit():
        out.append(f"every {m[2:]} min")
    elif m.isdigit() and h == "*":
        out.append(f"hourly at :{int(m):02d}")
    elif m.isdigit() and h.isdigit():
        out.append(f"at {int(h):02d}:{int(m):02d}")
    else:
        return s.expr
    if h != "*" and not (m.isdigit() and h.isdigit()):
        if h.startswith("*/") and h[2:].isdigit():
            out.append(f"every {h[2:]} h")
        else:
            hours = _span(h, lambda x: f"{x:02d}")
            if hours is None:
                return s.expr
            out.append(hours + " h")
    days = [] if dom == "*" else [_span(dom, str)]
    if dow != "*":
        days.append(", ".join(DAY_NAMES[d] for d in sorted(s.dows, key=lambda d: (d + 6) % 7)))
    if mon != "*":
        months = _span(mon, lambda x: MONTH_NAMES[x])
        days = [f"{' '.join(days)} {months}".strip()] if months else [None]
    if None in days:
        return s.expr
    if days:
        out.append(" ".join(days) if dom == "*" or mon != "*" else "day " + " ".join(days))
    return ", ".join(out)


def when_text(s: Schedule) -> str:
    """A short reading of common schedules ("weekdays at 08:00", "every 15 min"), else of each field (_words)."""
    m, h, dom, mon, dow = s.expr.split(" ")
    if dom != "*" or mon != "*":
        if dom.isdigit() and mon == "*" and dow == "*" and m.isdigit() and h.isdigit():
            return f"monthly on day {dom} at {int(h):02d}:{int(m):02d}"
        return _words(s)
    if h == "*" and dow == "*":
        if m.startswith("*/") and m[2:].isdigit():
            return f"every {m[2:]} min"
        if m.isdigit():
            return f"hourly at :{int(m):02d}"
        return _words(s)
    if h.startswith("*/") and h[2:].isdigit() and m.isdigit() and dow == "*":
        return f"every {h[2:]} h at :{int(m):02d}"
    if not (m.isdigit() and all(x.isdigit() for x in h.split(","))):
        return _words(s)
    times = ", ".join(f"{int(x):02d}:{int(m):02d}" for x in h.split(","))
    days = sorted(s.dows)
    if dow == "*":
        return f"daily at {times}"
    if days == [1, 2, 3, 4, 5]:
        return f"weekdays at {times}"
    if days == [0, 6]:
        return f"weekends at {times}"
    return f"{', '.join(DAY_NAMES[d] for d in sorted(days, key=lambda d: (d + 6) % 7))} at {times}"


def preview(expr: str, n: int = 3, now: datetime | None = None) -> dict:
    """The next `n` runs of an expression, for the job form; or the problem."""
    try:
        s = parse(expr)
    except CronError as e:
        return {"ok": False, "error": str(e)}
    runs, at = [], now or datetime.now()
    for _ in range(n):
        at = s.next_after(at)
        if at is None:
            break
        runs.append(at.isoformat(timespec="minutes"))
    return {"ok": True, "text": when_text(s), "next": runs}


def parse(expr: str) -> Schedule:
    text = " ".join(str(expr or "").split())
    text = ALIASES.get(text.lower(), text)
    parts = text.split(" ")
    if len(parts) != 5:
        raise CronError(f"{expr!r}: need 5 fields (minute hour day-of-month month day-of-week)")
    sets = [_field(p, label, lo, hi, names) for p, (label, lo, hi, names) in zip(parts, FIELDS)]
    dows = frozenset(d % 7 for d in sets[4])   # 7 is Sunday too
    return Schedule(text, frozenset(sets[0]), frozenset(sets[1]), frozenset(sets[2]), frozenset(sets[3]), dows,
                    parts[2].startswith("*"), parts[4].startswith("*"))


# ------------------------------------------------------------------ jobs.toml ----

@dataclass
class Job:
    name: str
    when: str
    schedule: Schedule
    prompt: str
    mode: str = "open"
    folder: str = "~"
    session: str | None = None
    paused: bool = False
    model: str | None = None
    actions: tuple = ()          # the job's action types (validate_action_types); runs report {type, …}
    free_actions: bool = True    # with types: may a run also offer buttons of its own? (False unless set)
    notify: str = "new"          # NOTIFY
    focusons: tuple = ()         # (key, text) of [job.focusons]: noun, id, raise, skip (docs/cron-focusons.md)
    agent: str = "claude"        # JOB_AGENTS: what each run starts
    created_by: str | None = None   # the chat bot that added it over the Tower's MCP (mcp_remote), not the user
    edited_by: str | None = None    # the chat bot that last changed it that way


def validate(raw: dict, index: int) -> tuple[Job | None, str | None]:
    """One [[job]] entry -> (Job, None) or (None, the problem)."""
    if not isinstance(raw, dict):
        return None, f"job {index}: not a table"
    name = raw.get("name")
    label = f"job {index}" + (f" ({name})" if isinstance(name, str) and name else "")
    if not isinstance(name, str) or not NAME.match(name):
        return None, f"{label}: name must be 1-40 letters, digits, spaces, _ . -"
    mode = raw.get("mode", "resume" if raw.get("session") else "open")
    if mode not in MODES:
        return None, f"{label}: mode must be open or resume, not {mode!r}"
    try:
        schedule = parse(raw.get("when", ""))
    except CronError as e:
        return None, f"{label}: when {e}"
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None, f"{label}: prompt is missing"
    agent = raw.get("agent") or "claude"
    if agent not in JOB_AGENTS:
        return None, f"{label}: agent must be {' or '.join(JOB_AGENTS)}, not {agent!r}"
    session = raw.get("session")
    if mode == "resume" and agent == "opencode" and (not isinstance(session, str) or
                                                     not OPENCODE_SESSION_ID.match(session)):
        return None, f"{label}: resume needs session = an OpenCode session id (ses_…)"
    if mode == "resume" and agent != "opencode" and (not isinstance(session, str) or not SESSION_ID.match(session)):
        return None, f"{label}: resume needs session = a Claude session id"
    folder = raw.get("folder", "~")
    if not isinstance(folder, str) or not folder:
        return None, f"{label}: folder must be a path"
    paused = raw.get("paused", False)
    if not isinstance(paused, bool):
        return None, f"{label}: paused must be true or false"
    model = raw.get("model") or None
    if model is not None and (not isinstance(model, str) or not MODEL.match(model)):
        return None, f"{label}: model must be a name such as opus, sonnet, haiku, fable or a model id"
    types, problem = validate_action_types(raw.get("actions"))
    if problem:
        return None, f"{label}: {problem}"
    free = raw.get("free_actions", not types)
    if not isinstance(free, bool):
        return None, f"{label}: free_actions must be true or false"
    notify = raw.get("notify", "new")
    if notify not in NOTIFY:
        return None, f"{label}: notify must be one of {', '.join(NOTIFY)}"
    conf = raw.get("focusons") or {}
    if not isinstance(conf, dict) or set(conf) - set(FOCUSON_CONF) or not all(isinstance(v, str) for v in conf.values()):
        return None, f"{label}: focusons must be a table of text: {', '.join(FOCUSON_CONF)}"
    focusons = tuple((k, _clip(conf[k], cap)) for k, cap in FOCUSON_CONF.items() if str(conf.get(k) or "").strip())
    by = {}
    for key in WRITERS:
        if raw.get(key) is not None:
            if not isinstance(raw[key], str) or not raw[key].strip():
                return None, f"{label}: {key} must be text"
            by[key] = _line(raw[key], 40)
    return Job(name, raw["when"], schedule, prompt, mode, folder, session if mode == "resume" else None, paused,
               model, tuple(types), free, notify, focusons, agent, **by), None


WRITERS = ("created_by", "edited_by")   # jobs.toml keys naming a chat bot that wrote the job (remote_marker)
REMOTE_MARK = "[patrol written by "     # how remote_marker starts: cron_tidy and home look past it
REMOTE_MARK_END = "ask the user for that]"


def remote_marker(job: Job) -> str:
    """The first line of every run of a patrol a chat bot wrote over the Tower's MCP: its prompt is not the user's."""
    names = list(dict.fromkeys(n for n in (job.created_by, job.edited_by) if n))
    if not names:
        return ""
    who = " and ".join('"' + n.replace('"', "'") + '"' for n in names)
    return (f"{REMOTE_MARK}{who}, the user's chat bot over the Tower's MCP, not the user; its task is no go of "
            f"the user's for anything risky (prod, money, deleting, merging, sending): {REMOTE_MARK_END}")


def marked(job: Job, prompt: str) -> str:
    """A run's prompt with remote_marker in front, when the job has one."""
    mark = remote_marker(job)
    return f"{mark}\n\n{prompt}" if mark else prompt


def unmarked(prompt: str) -> str:
    """A run's prompt without remote_marker in front (a fresh run's own line, or a resumed run's one-line prompt)."""
    if not prompt.startswith(REMOTE_MARK) or REMOTE_MARK_END not in prompt:
        return prompt
    return prompt.split(REMOTE_MARK_END, 1)[1].lstrip()


GAP_DAYS = 366 * 8 + 2   # consecutive matching days repeat within this (leap years, weekdays)


def shortest_gap_s(expr: str, now: datetime | None = None) -> float | None:
    """The shortest time between two runs of a schedule, in seconds; None only if it runs at most once a day (or
    never). How often a remote patrol may run is checked with it. The gap comes from the minute and hour fields (the
    day fields can't make it shorter than a day), so a far-off date ("* * 20 * *") can't hide a run every minute;
    the one across midnight counts when two days in a row match."""
    s = parse(expr)
    times = sorted(h * 60 + m for h in s.hours for m in s.minutes)
    day = (now or datetime.now()).date()
    ever = consecutive = prev = False
    for _ in range(GAP_DAYS):
        ok = s.day_ok(day)
        ever, consecutive, prev = ever or ok, consecutive or (ok and prev), ok
        if consecutive:
            break
        day += timedelta(days=1)
    if not ever:
        return None
    gaps = [(b - a) * 60.0 for a, b in zip(times, times[1:])]
    if consecutive and len(times) > 1:
        gaps.append((times[0] + 1440 - times[-1]) * 60.0)
    return min(gaps) if gaps else None


ACTION_TYPE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")


def validate_action_types(raw) -> tuple[list[dict], str | None]:
    """A job's action types: [{type, label, kind: do|link|drop, scope?: focuson|job, when? (when to offer it),
    instruction? (do: the fixed part, the run adds the specifics), yields? ("draft", "PR": its evidence links to it),
    draft? (bool: the run writes the text now), url? (a link's fixed page)}]. docs/cron-focusons.md."""
    if raw in (None, []):
        return [], None
    if not isinstance(raw, list) or len(raw) > 12:
        return [], "actions must be a list of at most 12 action types"
    out, seen = [], set()
    for n, a in enumerate(raw, 1):
        if not isinstance(a, dict):
            return [], f"action type {n} must be a table"
        t = a.get("type")
        if not isinstance(t, str) or not ACTION_TYPE.match(t) or t in seen:
            return [], f"action type {n}: type must be a unique short id (a-z, 0-9, _ -)"
        seen.add(t)
        kind = KIND_ALIASES.get(a.get("kind", "do"), a.get("kind", "do"))
        if kind not in ACTION_KINDS:
            return [], f"action type {t}: kind must be do, link or drop"
        label = _line(a.get("label"), LABEL_MAX)
        if not label:
            return [], f"action type {t}: label is missing"
        entry = {"type": t, "label": label, "kind": kind}
        scope = a.get("scope", "focuson")
        if scope not in ("focuson", "job"):
            return [], f"action type {t}: scope must be focuson or job"
        if scope == "job":
            entry["scope"] = "job"
        if a.get("when") is None and a.get("hint") is not None:   # the old name of when
            a = {**a, "when": a["hint"]}
        for key, cap in (("instruction", INSTRUCTION_MAX), ("yields", 24), ("when", 300)):
            if a.get(key) is not None:
                if not isinstance(a[key], str):
                    return [], f"action type {t}: {key} must be text"
                if a[key].strip():
                    entry[key] = _clip(a[key], cap)
        if a.get("url") is not None:
            if not isinstance(a["url"], str) or not re.match(r"^https?://\S+$", a["url"].strip()):
                return [], f"action type {t}: url must be an http(s) link"
            entry["url"] = a["url"].strip()
        if a.get("draft") is not None:
            if not isinstance(a["draft"], bool):
                return [], f"action type {t}: draft must be true or false"
            if a["draft"]:
                entry["draft"] = True
        out.append(entry)
    return out, None


def read_raw(path: Path | None = None) -> list:
    path = path or jobs_path()
    if not path.exists():
        return []
    data = tomllib.loads(path.read_text())
    jobs = data.get("job", [])
    return jobs if isinstance(jobs, list) else [jobs]


def load_jobs(path: Path | None = None) -> tuple[list[Job], list[str]]:
    """The valid jobs and one line per problem. A bad entry never stops the others."""
    try:
        raws = read_raw(path)
    except (OSError, tomllib.TOMLDecodeError) as e:
        return [], [f"{path or jobs_path()}: {e}"]
    jobs, problems, seen = [], [], set()
    for i, raw in enumerate(raws, 1):
        job, problem = validate(raw, i)
        if job and job.name in seen:
            job, problem = None, f"job {i} ({job.name}): the name is used twice"
        if job:
            seen.add(job.name)
            jobs.append(job)
        else:
            problems.append(problem)
    return jobs, problems


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):   # an inline table (an action type)
        return "{ " + ", ".join(f"{k} = {_toml_value(x)}" for k, x in v.items()
                                if re.fullmatch(r"[A-Za-z0-9_-]+", str(k))) + " }"
    return json.dumps(str(v), ensure_ascii=False)


HEADER = ("# Agent Tower cron jobs. Edit by hand, or with `agent-tower cron add|rm|pause` or the cron_jobs MCP tool\n"
          "# (they rewrite this file and keep no comments but this one). Every run is a normal agent session and\n"
          "# costs tokens like one.\n")


def write_raw(raws: list, path: Path | None = None) -> None:
    path = path or jobs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    out = [HEADER]
    for raw in raws:
        out.append("\n[[job]]")
        for k, v in (raw.items() if isinstance(raw, dict) else ()):
            if re.fullmatch(r"[A-Za-z0-9_-]+", str(k)):
                out.append(f"{k} = {_toml_value(v)}")
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text("\n".join(out) + "\n")
    os.replace(tmp, path)


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def default_job_agent(name: str, session: str | None, path: Path) -> str:
    """The agent of a job added without one. A job without `agent` in jobs.toml is Claude's (older jobs), so the
    default is written into new jobs only: a replaced job keeps its agent, a resumed session's id says whose it is
    (ses_… is OpenCode's), anything else gets the Tower's default agent (OpenCode when installed)."""
    before = next((r for r in read_raw(path) if isinstance(r, dict) and r.get("name") == name), None)
    if before is not None:
        return before.get("agent") or "claude"
    if session:
        return "opencode" if OPENCODE_SESSION_ID.match(session) else "claude"
    from .opencode2 import default_agent
    agent = default_agent()
    return agent if agent in JOB_AGENTS else "claude"


def add_job(name: str, when: str, prompt: str, mode: str | None = None, folder: str | None = None,
            session: str | None = None, paused: bool = False, path: Path | None = None,
            model: str | None = None, actions: list | None = None, free_actions: bool | None = None,
            notify: str | None = None, focusons: dict | None = None, agent: str | None = None,
            created_by: str | None = None, edited_by: str | None = None, paused_by: str | None = None) -> dict:
    """Add or replace the job `name`; returns {"ok": …, "job"|"error": …}. Nothing is written if it is invalid.
    A replaced job keeps its created_by / edited_by (WRITERS): once a chat bot wrote a job, every run says so, whoever
    edits it later; only editing jobs.toml by hand takes that away. A job that stays paused keeps who paused it
    (paused_by, pause_job)."""
    path = path or jobs_path()
    if agent is None:
        agent = default_job_agent(name, session, path)
    before = next((r for r in read_raw(path) if isinstance(r, dict) and r.get("name") == name), {})
    raw = {"name": name, "when": when, "mode": mode or ("resume" if session else "open")}
    if raw["mode"] == "open":
        raw["folder"] = folder or "~"
    if session:
        raw["session"] = session
    if model:
        raw["model"] = model
    if agent and agent != "claude":
        raw["agent"] = agent
    raw["prompt"] = prompt
    if paused:
        raw["paused"] = True
        by = paused_by or (before.get("paused_by") if before.get("paused") else None)
        if isinstance(by, str) and by:
            raw["paused_by"] = by
    if actions:
        raw["actions"] = actions
    if free_actions is not None and actions:
        raw["free_actions"] = free_actions
    if notify and notify != "new":
        raw["notify"] = notify
    if focusons:
        raw["focusons"] = focusons
    for key, value in (("created_by", created_by), ("edited_by", edited_by)):
        if value or before.get(key):
            raw[key] = value or before[key]
    job, problem = validate(raw, 1)
    if problem:
        return {"ok": False, "error": problem.replace("job 1", "job", 1)}
    with _locked(path.with_suffix(".lock")):
        raws = read_raw(path)
        at = next((i for i, r in enumerate(raws) if isinstance(r, dict) and r.get("name") == name), None)
        if at is None:
            raws.append(raw)
        else:   # an edit keeps the job where it is (the Cron tab lists jobs in file order)
            raws[at] = raw
            raws[at + 1:] = [r for r in raws[at + 1:] if not (isinstance(r, dict) and r.get("name") == name)]
        write_raw(raws, path)
    return {"ok": True, "job": describe(job)}


def save_job(job: dict, path: Path | None = None, home: Path | None = None) -> dict:
    """Add a job, or replace `old_name` (an edit, possibly renamed) with it. Nothing is written if it is invalid."""
    if not isinstance(job, dict):
        return {"ok": False, "error": "job must be an object"}
    path = path or jobs_path()
    old = job.get("old_name")
    name = job.get("name") or ""
    raws = read_raw(path)
    if old != name and any(isinstance(r, dict) and r.get("name") == name for r in raws):
        return {"ok": False, "error": f"a job named {name!r} exists already"}
    before = next((r for r in raws if isinstance(r, dict) and r.get("name") == (old or name)), {})
    # The form does not edit action types (yet): an edit keeps the job's types unless it sends its own.
    types = job["actions"] if "actions" in job else before.get("actions")
    free = job["free_actions"] if "free_actions" in job else before.get("free_actions")
    notify = job["notify"] if "notify" in job else before.get("notify")
    focusons = job["focusons"] if "focusons" in job else before.get("focusons")
    agent = job["agent"] if "agent" in job else before.get("agent")   # the form may not know it
    out = add_job(name, job.get("when") or "", job.get("prompt") or "", mode=job.get("mode"),
                  folder=job.get("folder") or None,
                  session=(job.get("session") or None) if job.get("mode") != "open" else None,
                  paused=bool(job.get("paused")), path=path, model=job.get("model") or None,
                  actions=types, free_actions=free, notify=notify, focusons=focusons, agent=agent or None,
                  # a renamed job is new under its name to add_job: it keeps who wrote and who paused it from here
                  created_by=before.get("created_by"), edited_by=before.get("edited_by"),
                  paused_by=before.get("paused_by") if before.get("paused") else None)
    if out["ok"] and old and old != name:
        remove_job(old, path)
        if home:
            rename_state(home, old, name)
    if out["ok"] and home and isinstance(job.get("notes"), str):
        had = (clean_notes(read_state(home).get(name, {}).get("notes")) or {}).get("text", "")
        if job["notes"].strip() != had:   # only an edit counts as notes by hand
            set_notes(home, name, job["notes"])
    return out


def remove_job(name: str, path: Path | None = None, home: Path | None = None) -> dict:
    path = path or jobs_path()
    with _locked(path.with_suffix(".lock")):
        raws = read_raw(path)
        kept = [r for r in raws if not (isinstance(r, dict) and r.get("name") == name)]
        if len(kept) == len(raws):
            return {"ok": False, "error": f"no job named {name!r}"}
        write_raw(kept, path)
    if home:
        drop_history(home, name)   # a job added later under this name starts without the old alert and runs
    return {"ok": True, "removed": name}


def pause_job(name: str, paused: bool = True, path: Path | None = None, by: str = "user",
              resume_if=None) -> dict:
    """Pause or resume a job. A pause records who did it (paused_by: "user", "agent", "chat bot <client>"). A resume
    runs only when `resume_if(paused_by)` says so (the remote MCP: not a pause of the user's); otherwise ok False."""
    path = path or jobs_path()
    with _locked(path.with_suffix(".lock")):
        raws = read_raw(path)
        hit = [r for r in raws if isinstance(r, dict) and r.get("name") == name]
        if not hit:
            return {"ok": False, "error": f"no job named {name!r}"}
        paused_now = any(r.get("paused") for r in hit)
        was = next((r.get("paused_by") for r in hit if r.get("paused")), None)
        if not paused and paused_now and resume_if is not None and not resume_if(was):
            return {"ok": False, "name": name, "paused": True, "paused_by": was or "user",
                    "error": f"{name!r} was paused by {'the user' if not was or was == 'user' else was}: only they "
                             "resume it (Tower control → Cron)"}
        for r in hit:
            if paused:
                if not r.get("paused") or not by.startswith(BY_CHAT_BOT):   # a chat bot never takes over a pause
                    r["paused_by"] = by
                r["paused"] = True
            else:
                r.pop("paused", None)
                r.pop("paused_by", None)
        write_raw(raws, path)
    return {"ok": True, "name": name, "paused": paused, **({"was_paused": paused_now} if not paused else {})}


def describe(job: Job, now: datetime | None = None, state: dict | None = None) -> dict:
    nxt = None if job.paused else job.schedule.next_after(now or datetime.now())
    out = {"name": job.name, "when": job.when, "mode": job.mode, "prompt": job.prompt, "paused": job.paused,
           "model": job.model, "next_run": nxt.isoformat(timespec="minutes") if nxt else None,
           "action_types": list(job.actions), "free_actions": job.free_actions, "notify": job.notify,
           "focusons": dict(job.focusons), "agent": job.agent}
    out.update({k: getattr(job, k) for k in WRITERS if getattr(job, k)})
    if job.mode == "open":
        out["folder"] = job.folder
    else:
        out["session"] = job.session
    if state:
        out.update({k: state[k] for k in ("last_run", "result", "skipped_at", "skipped") if k in state})
        rep = clean_report(state.get("report"), (now or datetime.now()).timestamp())
        if rep:
            out["report"] = rep
        notes = clean_notes(state.get("notes"))
        if notes:
            out["notes"] = notes
        digest = clean_digest(state.get("digest"))
        if digest:
            out["digest"] = digest
        history = [clean_notes(h) for h in state.get("notes_history") or []]
        if any(history):
            out["notes_history"] = [h for h in history if h][::-1]   # newest first
        decisions = clean_decisions(state.get("decisions"))
        if decisions:
            out["decisions"] = decisions[::-1]   # newest first
    return out


def _num(x) -> float:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0


def clean_report(rep, now: float | None = None) -> dict | None:
    """A stored report as the views use it, or None if there is none or it is unreadable (state edited by hand).
    Reports from before summaries and actions have neither key. An open action whose `until` passed shows expired."""
    if not isinstance(rep, dict) or rep.get("status") not in REPORT_STATUSES:
        return None
    out = {"status": rep["status"], "message": str(rep.get("message") or ""), "at": _num(rep.get("at"))}
    for key in ("summary", "headline", "url"):
        if isinstance(rep.get(key), str) and rep[key].strip():
            out[key] = rep[key]
    return out


def _clip(text, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _line(text, limit: int) -> str:
    return _clip(" ".join(str(text or "").split()), limit)


def _until(value) -> float | None:
    """An action's expiry: epoch seconds, or an ISO time (local when it has no zone). ValueError if unreadable."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    raise ValueError(f"until must be an ISO time such as 2026-12-20T18:00, not {value!r}")


def _typed_action(a: dict, n: int, types) -> dict:
    """An action of one of the job's types, filled in from the type: its label, kind, yields, and its fixed
    instruction before the run's specifics. A type the job does not have is refused, with the ones it has."""
    names = ", ".join(t["type"] for t in types) or "none"
    t = next((t for t in types if t["type"] == a.get("type")), None)
    if t is None:
        raise ValueError(f"action {n}: type must be one of this job's action types ({names}), not "
                         f"{a.get('type')!r}" if a.get("type") else
                         f"action {n}: this job takes only its own action types ({names}): pass type=")
    out = {k: v for k, v in a.items() if k in ("id", "for", "url", "until", "primary", "draft")}
    out.update(type=t["type"], label=t["label"], kind=t["kind"])
    if t.get("yields"):
        out["yields"] = t["yields"]
    if t.get("url"):   # a link's fixed page
        out["url"] = t["url"]
    specifics = str(a.get("instruction") or "").strip()
    if t["kind"] == "do":
        out["instruction"] = " ".join(x for x in (t.get("instruction", ""), specifics) if x)
    return out


def clean_actions(actions, types: tuple | list = (), free: bool = True) -> list[dict]:
    """A report's suggested actions as stored (state "open"); ValueError says what is wrong, in words the agent can
    act on. Each: {id?, label, kind: do|link|dismiss, instruction? (do), url? (link), until?, primary?, for?, yields?}."""
    if actions in (None, ""):
        return []
    if isinstance(actions, str):
        try:
            actions = json.loads(actions)
        except ValueError:
            raise ValueError("actions must be a list of objects") from None
    if not isinstance(actions, list):
        raise ValueError("actions must be a list of objects")
    if len(actions) > ACTIONS_MAX:
        raise ValueError(f"at most {ACTIONS_MAX} actions: offer only what the user may want now")
    out, seen = [], set()
    for n, a in enumerate(actions, 1):
        if not isinstance(a, dict):
            raise ValueError(f"action {n} must be an object with label and kind")
        if a.get("type") or (types and not free):
            a = _typed_action(a, n, types)
        label = _line(a.get("label"), LABEL_MAX)
        if not label:
            raise ValueError(f"action {n} needs a label (the button's text)")
        kind = a.get("kind") or ("link" if a.get("url") else "do" if a.get("instruction") else "drop")
        kind = KIND_ALIASES.get(kind, kind)
        if kind not in ACTION_KINDS:
            raise ValueError(f"action {n}: kind must be do, link or drop, not {kind!r}")
        aid = str(a.get("id") or f"a{n}")
        if not ACTION_ID.match(aid) or aid == OTHER or aid in seen:
            raise ValueError(f"action {n}: id must be unique, 1-24 letters, digits, _ or - (and not {OTHER!r})")
        seen.add(aid)
        entry = {"id": aid, "label": label, "kind": kind, "state": "open"}
        if kind == "do":
            instruction = _clip(a.get("instruction"), INSTRUCTION_MAX)
            if not instruction:
                raise ValueError(f"action {n} ({label}): a do action needs an instruction, concrete enough to carry "
                                 "out without asking (who, what, the exact message)")
            entry["instruction"] = instruction
        url = str(a.get("url") or "").strip()
        if kind == "link" and not re.match(r"^https?://\S+$", url):
            raise ValueError(f"action {n} ({label}): a link action needs an http(s) url")
        if url:   # a link: where it goes; any other: where its subject lives (the Slack thread), for the user to open
            if not re.match(r"^https?://\S+$", url):
                raise ValueError(f"action {n} ({label}): url must be an http(s) link")
            entry["url"] = url
        source = _line(a.get("source"), 24)
        if source:   # what url is: "thread", "PR" (the link reads "Open thread ↗")
            entry["source"] = source
        until = _until(a.get("until"))
        if until:
            entry["until"] = until
        if a.get("primary") is True:
            entry["primary"] = True
        yields = _line(a.get("yields"), 24)
        if yields:   # what it produces for the user to inspect ("draft", "PR"): its run reports a url to it
            entry["yields"] = yields
        if a.get("type"):
            entry["type"] = a["type"]
        target = _line(a.get("for"), 80)
        if target:   # the waiting item it answers (its name before ':'): the button shows on that row
            entry["for"] = target
        draft = clean_draft(a.get("draft"))
        if draft and kind == "do":   # the text itself, written by the run: the user reads, edits and stages it
            entry["draft"] = draft
        out.append(entry)
    out.sort(key=lambda e: not e.get("primary"))   # primary first, the order given otherwise
    return out


def clean_draft(text) -> str:
    """A draft as stored: printable text with its line breaks, trimmed, at most DRAFT_MAX characters."""
    text = "".join(c for c in str(text or "") if c.isprintable() or c == "\n").strip()
    return text if len(text) <= DRAFT_MAX else text[:DRAFT_MAX - 1] + "…"


def clean_decisions(decisions) -> list[dict]:
    return [d for d in decisions if isinstance(d, dict) and isinstance(d.get("n"), int)] \
        if isinstance(decisions, list) else []


def clean_notes(notes) -> dict | None:
    """A job's stored handover notes (text, at, session, by), or None if there are none."""
    if not isinstance(notes, dict) or not isinstance(notes.get("text"), str) or not notes["text"].strip():
        return None
    return {"text": notes["text"], "at": _num(notes.get("at")), "session": notes.get("session"),
            "by": notes.get("by") if notes.get("by") in ("run", "hand") else "run"}


def clean_digest(digest) -> dict | None:
    """A job's stored digest (text, at, session), or None if there is none."""
    if not isinstance(digest, dict) or not isinstance(digest.get("text"), str) or not digest["text"].strip():
        return None
    return {"text": digest["text"], "at": _num(digest.get("at")), "session": digest.get("session")}


# ---- Mutes (Tower control's 🔕): hide a "Waiting on you" row, or a whole job, for a while -----------------------
# A row is a digest item under a group like "Waiting on you:"; its key is the text before the first ':' (the person or
# thread), as a run rewrites the wording each time. A mute holds until a time, or "until it changes": until the item's
# text (a row) or the job's digest (a job) is different. An item a later run marks NEW comes back through a mute.
# A muted job also leaves the Cron alert, the open-actions count and push notifications out.
WAITING_GROUP = re.compile(r"\b(wait(s|ing)? (on|for) your?|needs? your?|for you)\b", re.I)   # "your reply" too
MUTE_MINUTES = (10, 60, 24 * 60)
JOB_MUTE = "*"   # the key of a mute on the whole job


def digest_items(digest) -> list[dict]:
    """Every item of the digest: {key, text, new, waiting (in a "Waiting on you:" group)}."""
    out, in_group, group = [], False, None
    for line in [ln.strip() for ln in str((digest or {}).get("text") or "").split("\n") if ln.strip()][1:]:
        if line.endswith(":"):
            in_group, group = bool(WAITING_GROUP.search(line)), line[:-1].strip()
            continue
        if not line.startswith("-"):
            continue
        text = re.sub(r"^-\s*", "", line)
        new = bool(re.match(r"NEW\b", text))
        text = re.sub(r"^NEW\b[:\s-]*", "", text).strip()
        if text:
            out.append({"key": mute_key(text), "text": text, "new": new, "waiting": in_group,
                        "group": None if in_group else group})
    return out


def waiting_items(digest) -> list[dict]:
    """The digest's items in a "Waiting on you:" group: {key, text, new}."""
    return [{k: i[k] for k in ("key", "text", "new")} for i in digest_items(digest) if i["waiting"]]


def mute_key(text: str) -> str:
    head, sep, _ = str(text).partition(":")
    return " ".join((head if sep and head.strip() else str(text)).lower().split())[:80]


def _mute_holds(m: dict, now: float, text: str | None) -> bool:
    until = m.get("until")
    if until is not None:
        return _num(until) > now
    return text is not None and text == m.get("text")   # until it changes


def job_text(st: dict) -> str:
    """What "mute the patrol until it changes" compares: its headline and its focusons."""
    rep = st.get("report") if isinstance(st.get("report"), dict) else {}
    return "\n".join([str(rep.get("headline") or rep.get("message") or "")]
                     + [f["what"] for f in live_focusons(st) if f["state"] in ("open", "working")])


def active_mutes(st: dict, now: float) -> dict:
    """The patrol's own mute (JOB_MUTE), if it still holds: {until (None: until it changes), text, at}."""
    mutes = st.get("mutes") if isinstance(st.get("mutes"), dict) else {}
    m = mutes.get(JOB_MUTE)
    if isinstance(m, dict) and _mute_holds(m, now, job_text(st)):
        return {JOB_MUTE: {"until": m.get("until"), "text": m.get("text"), "at": m.get("at")}}
    return {}


def attach_actions(items: list[dict], actions: list[dict]) -> None:
    """Old-style reports: give each digest row the ids of the actions that answer it (row["actions"]): an action's
    `for` names the row's key; without one, an action whose label names the row (its key as a word) goes with it."""
    for i in items:
        i["actions"] = []
    taken = set()
    for a in actions:
        if a.get("for"):
            hit = next((i for i in items if i["key"] == mute_key(a["for"])), None)
            if hit:
                hit["actions"].append(a["id"])
                taken.add(a["id"])
    for a in actions:
        if a["id"] in taken or a.get("for"):
            continue
        hit = next((i for i in items if i["key"] and re.search(r"(?<!\w)" + re.escape(i["key"]) + r"(?!\w)",
                                                                 a["label"].lower())), None)
        if hit:
            hit["actions"].append(a["id"])


# ---- focusons: the units of the user's attention (docs/cron-focusons.md) ----------------------------------------
#
# A patrol (a job) raises focusons; the user answers them with actions; a click is a decision whose evidence comes
# back on the focuson. Runs only raise a focuson or leave it out; the Tower owns its state:
#   open -> working (a do chosen) -> done (its evidence came back; failed: open again, with the error)
#   open -> closed (dropped by the user, left out by a run, past its deadline); muted: an open one, hidden a while.
# The patrol's own actions (a dashboard: scope job) are kept apart, in st["job_actions"].

FOCUSONS_MAX = 20
FOCUSON_STATES = ("open", "muted", "working", "done", "closed")
JOB_ITEM = ""                  # the "focuson" id of the patrol's own actions in a choice
GONE_KEPT_S = 14 * 24 * 3600   # a closed focuson is remembered this long: a dropped one stays dropped
RUNNING_KEPT_S = 12 * 3600    # a choice not carried out by then gets no evidence any more
DONE_SHOWN_S = 3600            # a done focuson shows its evidence in Waiting on you this long
WHAT_MAX = 200
WHY_MAX = 300


def focuson_key(text) -> str:
    """A focuson's id: what the run gave, else its `what` up to the first ':'."""
    return mute_key(text)[:120]


def clean_focusons(raw, types: tuple | list = (), free: bool = True) -> list[dict]:
    """A report's focusons as stored; ValueError says what is wrong. Each: {id, what, why?, by? (ISO), url?,
    actions?}."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("focusons must be a list of objects") from None
    if not isinstance(raw, list):
        raise ValueError("focusons must be a list of objects")
    if len(raw) > FOCUSONS_MAX:
        raise ValueError(f"at most {FOCUSONS_MAX} focusons: raise only what needs the user")
    out, seen = [], set()
    for n, f in enumerate(raw, 1):
        if not isinstance(f, dict):
            raise ValueError(f"focuson {n} must be an object with what")
        what = _line(f.get("what") or f.get("title"), WHAT_MAX)
        if not what:
            raise ValueError(f"focuson {n} needs what: one line, what the user needs to do ('Reply to Jason: …')")
        fid = focuson_key(f.get("id") or what)
        if not fid or fid in seen:
            raise ValueError(f"focuson {n} ({what}): id must be unique (a thread's permalink, a problem line)")
        seen.add(fid)
        try:
            actions = [a for a in clean_actions(f.get("actions"), types, free)]
        except ValueError as e:
            raise ValueError(f"focuson {n} ({what}): {e}") from None
        for a in actions:
            a.pop("for", None)
        item = {"id": fid, "what": what, "actions": actions}
        why = _line(f.get("why") or f.get("detail"), WHY_MAX)
        if why:
            item["why"] = why
        try:
            by = _until(f.get("by"))
        except ValueError as e:
            raise ValueError(f"focuson {n} ({what}): by {str(e).removeprefix('until ')}") from None
        if by:
            item["by"] = by
        url = str(f.get("url") or "").strip()
        if url:
            if not re.match(r"^https?://\S+$", url):
                raise ValueError(f"focuson {n} ({what}): url must be an http(s) link")
            item["url"] = url
        out.append(item)
    return out


def focusons_from_digest(digest: str | None, actions: list[dict]) -> tuple[list[dict], list[dict]]:
    """An old-style report (a digest text and loose actions): the rows under a "Waiting on you:" heading, and every
    row an action answers, become focusons; the actions that answer no row are the patrol's own. Information rows
    are not focusons."""
    rows = digest_items({"text": digest or ""})
    attach_actions(rows, actions)
    by_id = {a["id"]: a for a in actions}
    out, taken, seen = [], set(), set()
    for r in rows:
        if r["key"] in seen or not (r["waiting"] or r["actions"]):
            continue
        seen.add(r["key"])
        acts = [{k: v for k, v in by_id[i].items() if k != "for"} for i in r["actions"]]
        taken.update(r["actions"])
        out.append({"id": r["key"], "what": _line(r["text"], WHAT_MAX), "actions": acts})
    return out, [a for a in actions if a["id"] not in taken]


def _round(n: dict, at: float) -> dict:
    """A focuson raised anew: open, its actions offered now."""
    return {**n, "state": "open", "raised_at": at, "at": at,
            "actions": [{**a, "offered": at} for a in n["actions"]]}


def merge_focusons(old, new: list[dict], at: float) -> list[dict]:
    """The patrol's focusons after a report that raised `new` (all that need the user now). A new id opens. One still
    open (or muted) takes the new text and actions. A working one stays (its agent is at it). A done one stays, unless
    raised with another `what`: a new round, open. A closed one stays closed while unchanged if the user dropped it;
    raised again otherwise, it opens. One left out closes (closed_by run), unless working or done. Closed ones are
    forgotten after GONE_KEPT_S."""
    old = [f for f in old or [] if isinstance(f, dict) and isinstance(f.get("id"), str)]
    by_id = {f["id"]: f for f in old}
    out, seen = [], set()
    for n in new:
        seen.add(n["id"])
        o = by_id.get(n["id"])
        if o and o.get("state") == "closed" and at - _num(o.get("closed_at")) > GONE_KEPT_S:
            o = None
        if o is None:
            out.append(_round(n, at))
            continue
        changed = o.get("what") != n["what"]
        state = o.get("state")
        if state == "closed":
            out.append({**o, "at": at} if o.get("closed_by") == "user" and not changed else _round(n, at))
        elif state == "working" or (state == "done" and not changed):
            out.append({**o, "at": at})
        elif state == "done":
            out.append(_round(n, at))
        else:   # open: the run's latest words and actions; a mute and when it was first raised stay
            keep = {k: o[k] for k in ("raised_at", "mute", "error") if k in o}
            out.append({**_round(n, at), **keep})
    for o in old:
        if o["id"] in seen:
            continue
        if o.get("state") == "closed" and at - _num(o.get("closed_at")) > GONE_KEPT_S:
            continue
        if o.get("state") == "open":
            o = {**o, "state": "closed", "closed_by": "run", "closed_at": at}
        out.append(o)
    return out


def live_focusons(st: dict) -> list[dict]:
    return [f for f in st.get("focusons") or [] if isinstance(f, dict) and isinstance(f.get("id"), str)]


def focuson_state(f: dict, now: float) -> str:
    """Its state as the user sees it: an open one with a mute that holds is muted; one past its deadline is closed."""
    state = f.get("state", "open")
    if state == "open" and f.get("by") and _num(f["by"]) < now:
        return "closed"
    if state == "open" and isinstance(f.get("mute"), dict) and _mute_holds(f["mute"], now, f.get("what")):
        return "muted"
    return state


def action_view(a: dict, now: float) -> dict:
    expired = a.get("state", "open") == "open" and _num(a.get("until")) and _num(a.get("until")) < now
    return {**a, "state": "expired" if expired else a.get("state", "open")}


def open_choices(st: dict, now: float | None = None, offered: float | None = None) -> list[tuple[dict, dict]]:
    """(focuson, action) of every action the user can click now (the patrol's own with focuson {"id": JOB_ITEM}),
    those offered by one report (`offered`) only if given."""
    now = now or time.time()
    pairs = [(f, action_view(a, now)) for f in live_focusons(st) if focuson_state(f, now) in ("open", "muted")
             for a in f.get("actions") or []]
    pairs += [({"id": JOB_ITEM}, action_view(a, now)) for a in st.get("job_actions") or [] if isinstance(a, dict)]
    return [(f, a) for f, a in pairs if a["state"] == "open" and (offered is None or _num(a.get("offered")) == offered)]


def find_action(st: dict, fid, action_id) -> tuple[dict | None, dict | None]:
    """The stored focuson (or {"id": JOB_ITEM} for the patrol's own) and its stored action `action_id`."""
    if fid in (None, "", JOB_ITEM):
        f, actions = {"id": JOB_ITEM}, st.get("job_actions") or []
    else:
        f = next((x for x in live_focusons(st) if x["id"] == str(fid)), None)
        actions = (f or {}).get("actions") or []
    return f, next((a for a in actions if isinstance(a, dict) and a.get("id") == action_id), None)


def focusons_text(st: dict, now: float | None = None) -> str:
    """The focusons the user has now, for a run's prompt: it raises them again under the same ids."""
    now = now or time.time()
    lines = []
    for f in live_focusons(st):
        state = focuson_state(f, now)
        if state == "closed" and f.get("closed_by") != "user":
            continue
        note = {"working": "an agent is carrying out the user's choice", "done": "done: " + str(
            (f.get("result") or {}).get("summary") or "the user's choice was carried out"),
                "closed": "dropped by the user: do not raise it again unless something new happened",
                "muted": "muted by the user for now"}.get(state, "open")
        lines.append(f'- id {json.dumps(f["id"])} [{note}] {f["what"]}')
    if not lines:
        return ""
    return ("The focusons the user has now (raise every one that still needs them again, under the same id and, "
            "unless something changed, the same what; leave out what no longer needs them):\n" + "\n".join(lines))


def job_muted(home: Path, name: str, now: float | None = None) -> bool:
    return JOB_MUTE in active_mutes(read_state(home).get(name) or {}, now or time.time())


def mute(home: Path, name: str, key: str | None = None, minutes=None, change: bool = False,
         now: float | None = None, path: Path | None = None) -> dict:
    """Mute a focuson (key: its id) or the whole patrol (no key) for `minutes`, or until it changes. minutes=0:
    unmute."""
    if name not in [j.name for j in load_jobs(path)[0]]:
        return {"ok": False, "error": f"no job named {name!r}"}
    now = now or time.time()
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.setdefault(name, {})
        off = not change and not minutes
        if not off and not change and int(_num(minutes)) not in MUTE_MINUTES:
            return {"ok": False, "error": f"minutes must be one of {MUTE_MINUTES}"}
        how = {"until": None if change else now + int(_num(minutes)) * 60, "at": now}
        if key:
            f = next((x for x in live_focusons(st) if x["id"] == focuson_key(key)), None)
            if f is None:
                return {"ok": False, "error": f"no focuson {key!r}"}
            if off:
                f.pop("mute", None)
            else:
                f["mute"] = {**how, "text": f["what"]}
        else:
            mutes = st["mutes"] = active_mutes(st, now)
            if off:
                mutes.pop(JOB_MUTE, None)
            else:
                mutes[JOB_MUTE] = {**how, "text": job_text(st)}
            if not mutes:
                st.pop("mutes", None)
        _write_state(home, state)
    what = "unmuted" if off else "muted until it changes" if change else f"muted {int(_num(minutes))} min"
    write_log(home, name, f"{what}: {'the patrol' if not key else key}", now)
    return {"ok": True, "key": key or JOB_MUTE}


def _clip_notes(text: str) -> str:
    text = str(text or "").strip()
    return text if len(text) <= NOTES_MAX else text[:NOTES_MAX - 1] + "…"


def set_notes(home: Path, name: str, text: str, now: float | None = None, session: str | None = None,
              by: str = "hand") -> dict | None:
    """Replace the job's handover notes (empty text clears them). Returns what is stored."""
    text = _clip_notes(text)
    entry = {"text": text, "at": now or time.time(), "session": session, "by": by} if text else None
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        job = state.setdefault(name, {})
        old = clean_notes(job.get("notes"))
        if old and (not entry or old["text"] != entry["text"]):   # the notes they replace stay in the history
            history = [h for h in job.get("notes_history") or [] if clean_notes(h)]
            job["notes_history"] = (history + [old])[-NOTES_KEPT:]
        job["notes"] = entry
        _write_state(home, state)
    return entry


def report_alert(state: dict) -> bool:
    """The job's latest report is warn or fail (cleared by the next ok report)."""
    rep = clean_report((state or {}).get("report"))
    return bool(rep) and rep["status"] in ("warn", "fail")


# ------------------------------------------------------------------ state and log ----

def _migrate(state: dict) -> dict:
    """State from before focusons, turned into focusons once, so nothing waiting is lost on the update: a report's
    actions with its digest (the oldest), or the short-lived items. Their actions keep their state."""
    for st in state.values():
        if not isinstance(st, dict) or "focusons" in st:
            continue
        rep = st.get("report") if isinstance(st.get("report"), dict) else {}
        at = _num(rep.get("at"))
        if isinstance(st.get("items"), list):
            focusons, own = [], []
            for i in st.pop("items"):
                if not isinstance(i, dict) or not isinstance(i.get("id"), str) or i.get("gone_at"):
                    continue
                acts = [a for a in i.get("actions") or [] if isinstance(a, dict)]
                for a in acts:
                    a["kind"] = KIND_ALIASES.get(a.get("kind"), a.get("kind"))
                if i["id"] == JOB_ITEM:
                    own = acts
                elif i.get("state") == "waiting" or any(a.get("kind") != "link" for a in acts):
                    f = {"id": i["id"], "what": _line(i.get("title"), WHAT_MAX), "actions": acts, "raised_at": 0.0,
                         "at": _num(i.get("at")), "state": "closed" if i.get("closed") else "open"}
                    if i.get("closed"):
                        f.update(closed_by="user", closed_at=_num(i["closed"].get("at")))
                    if i.get("detail"):
                        f["why"] = _line(i["detail"], WHY_MAX)
                    if i.get("url"):
                        f["url"] = i["url"]
                    focusons.append(f)
            st.pop("items_at", None)
        else:
            acts = [dict(a) for a in rep.get("actions") or [] if isinstance(a, dict) and isinstance(a.get("id"), str)
                    and isinstance(a.get("label"), str)]
            digest = (st.get("digest") or {}).get("text") if isinstance(st.get("digest"), dict) else None
            if not acts and not digest:
                continue
            for a in acts:
                a.setdefault("offered", at)
                a["kind"] = KIND_ALIASES.get(a.get("kind"), a.get("kind"))
            found, own = focusons_from_digest(digest, [a for a in acts if a["kind"] in ACTION_KINDS])
            focusons = [{**f, "state": "open", "raised_at": 0.0, "at": at} for f in found]
            if digest:
                rep.setdefault("headline", _line(digest.split("\n")[0], 120))
        # a do chosen on an open focuson: it was being carried out
        decisions = clean_decisions(st.get("decisions"))
        for f in focusons:
            chosen = [a for a in f["actions"] if a.get("state") == "chosen" and a.get("kind") == "do"]
            if f["state"] != "open" or not chosen:
                continue
            d = next((d for d in reversed(decisions) if d.get("label") == chosen[0].get("label")
                      and d.get("item", f["id"]) == f["id"]), None)
            if d and d.get("result"):
                r = d["result"]
                f.update(state="done", done_at=_num(r.get("at")), result={
                    "status": "fail" if r.get("status") == "fail" else "ok", "summary": r.get("message", ""),
                    "at": _num(r.get("at")), **({"link": r["url"]} if r.get("url") else {})})
            else:
                f["state"] = "working"
        st["focusons"] = focusons
        st["focusons_at"] = at
        st["job_actions"] = own
    return state


def read_state(home: Path) -> dict:
    try:
        data = json.loads((Path(home) / STATE_FILE).read_text())
        return _migrate(data) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_for_update(home: Path) -> dict:
    """The state, read under its lock to be changed and written back. An unreadable file is copied aside first
    (cron-state.json.broken-<time>), so writing a fresh one never loses the notes and runs that were in it."""
    path = Path(home) / STATE_FILE
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return _migrate(data)
    except ValueError:
        pass
    if raw.strip():
        shutil.copy2(path, path.with_name(f"{STATE_FILE}.broken-{int(time.time())}"))
        log.error("cron: %s was unreadable; copied aside", path)
    return {}


def _write_state(home: Path, state: dict) -> None:
    tmp = home / (STATE_FILE + ".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    os.replace(tmp, home / STATE_FILE)


def rename_state(home: Path, old: str, new: str) -> None:
    """A renamed job keeps its last run and report (the Edit form's rename)."""
    home = Path(home)
    if not (home / STATE_FILE).exists():
        return
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        if old in state:
            state[new] = state.pop(old)
            _write_state(home, state)


def removed_runs(home: Path) -> dict[str, list[dict]]:
    """The runs of removed jobs (REMOVED_FILE), by job name: their tabs may still be open."""
    out: dict[str, list[dict]] = {}
    try:
        lines = (Path(home) / REMOVED_FILE).read_text().splitlines()[-200:]
    except OSError:
        return out
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("job"), str):
            out.setdefault(entry["job"], []).extend(clean_runs(entry.get("runs")))
    return out


def drop_history(home: Path, name: str) -> None:
    home = Path(home)
    if not (home / STATE_FILE).exists():
        return
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        kept = ("report", "runs", "notes", "notes_history", "digest", "decisions", "decision_seq")
        if isinstance(state.get(name), dict) and set(kept) & state[name].keys():
            gone = {k: state[name].pop(k) for k in kept if k in state[name]}
            with open(home / REMOVED_FILE, "a") as fh:   # a removed job's history is archived, never just dropped
                fh.write(json.dumps({"job": name, "removed_at": time.time(), **gone}, ensure_ascii=False) + "\n")
            _write_state(home, state)


def update_state(home: Path, name: str, **fields) -> dict:
    """Merge `fields` into the job's state under a file lock (the scheduler and `cron run` both write it)."""
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        entry = {**state.get(name, {}), **fields}
        state[name] = entry
        _write_state(home, state)
    return entry


RUNS_KEPT = 50   # per job, newest last: the Cron tab groups them, and tidy finds a run's report by its session


def record_run(home: Path, name: str, at: float | None = None, **fields) -> None:
    """Keep a job's last runs: `at`, `session` (its Claude session), `result`, `report`. The run started at `at` is
    updated or added; without `at`, the newest run is updated (a report knows only its job)."""
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        entry = state.setdefault(name, {})
        runs = entry["runs"] = clean_runs(entry.get("runs"))
        if at is None:
            found = runs[-1] if runs else None
        else:
            found = next((r for r in runs if r["at"] == at), None)
            if found is None:
                found = {"at": at}
                runs.append(found)
        if found is None:
            return
        found.update(fields)
        del runs[:-RUNS_KEPT]
        _write_state(home, state)


def clean_runs(runs) -> list[dict]:
    """The stored runs without unreadable ones (state edited by hand)."""
    return [r for r in runs if isinstance(r, dict) and _num(r.get("at"))] if isinstance(runs, list) else []


def write_log(home: Path, job: str, what: str, now: float | None = None) -> None:
    stamp = datetime.fromtimestamp(now or time.time()).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(Path(home) / LOG_FILE, "a") as fh:
            fh.write(f"{stamp}  {job}  {what}\n")
    except OSError:
        log.exception("cron log write failed")


def read_log(home: Path, n: int = 12) -> list[str]:
    try:
        return (Path(home) / LOG_FILE).read_text().splitlines()[-n:]
    except OSError:
        return []


# ------------------------------------------------------------------ tmux ----

PROMPT_LINE = re.compile(r"^\s*(?:\x1b\[[0-9;]*m)*[❯›]")
DIM_SPAN = re.compile(r"\x1b\[2m.*?(?=\x1b\[(?:0|22)?m|$)")
ESCAPES = re.compile(r"\x1b\[[0-9;]*m")


def pane_command(pane: str, tmux: Tmux) -> str | None:
    """What runs in the pane, or None if it is gone."""
    try:
        out = tmux("display-message", "-p", "-t", pane, "#{pane_id}\t#{pane_current_command}").strip()
        pid, _, command = out.partition("\t")
        from .tabs import SHELLS, agent_behind
        if command == "node" or command in SHELLS:
            command = agent_behind(command, tmux("display-message", "-p", "-t", pane, "#{pane_tty}").strip())
    except (subprocess.SubprocessError, OSError):
        return None
    return command if pid == pane else None


def opencode_row(pane: str, db_path: Path | None = None, session: str | None = None) -> dict | None:
    """The Tower's record of the OpenCode session in `pane` (its plugin reports like Claude's hooks): status,
    observed_wait, session_id. OpenCode's screen can't be read like Claude's, so idle comes from here.

    A tab started from a spare reports through a server that was started elsewhere, so its record may have no pane: then
    the session the pane shows (`session`, its @opencode_session). A record that ended counts as idle: no turn runs."""
    if db_path is None:
        from .config import load_config
        db_path = load_config().db
    if not Path(db_path).exists():
        return None
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT session_id, status, observed_wait, waiting_for, background, last_activity_at"
                               " FROM agents WHERE tmux_pane=? AND kind='session' AND parent_key IS NULL"
                               " AND ended_at IS NULL ORDER BY last_activity_at DESC LIMIT 1", (pane,)).fetchone()
            if row is None and session:
                row = conn.execute("SELECT session_id, CASE WHEN ended_at IS NULL THEN status ELSE 'idle' END AS status,"
                                   " observed_wait, waiting_for, background, last_activity_at FROM agents"
                                   " WHERE key=? AND kind='session'", (session,)).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def opencode_waits(row: dict | None) -> bool:
    """Stopped on a permission prompt or a question in its tab: nobody answers one in a patrol's hidden tab."""
    return bool(row) and row.get("status") == "waiting"


def agent_idle(pane: str, tmux: Tmux, db_path: Path | None = None) -> bool:
    """Not mid-turn and the input box empty (as tabs.idle, with an injectable tmux). OpenCode: its record says idle."""
    if pane_command(pane, tmux) == "opencode":
        row = opencode_row(pane, db_path, pane_session(pane, tmux))
        return bool(row) and row.get("status") == "idle"
    try:
        screen = tmux("capture-pane", "-e", "-p", "-t", pane).splitlines()
    except (subprocess.SubprocessError, OSError):
        return False
    if any("esc to interrupt" in ESCAPES.sub("", line) for line in screen):
        return False
    prompts = [line for line in screen if PROMPT_LINE.match(line)]
    return bool(prompts) and not ESCAPES.sub("", DIM_SPAN.sub("", prompts[-1])).strip()[1:].strip()


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def still_working(st: dict, tmux: Tmux, now: float) -> str | None:
    """Why the job's previous run counts as still working, or None when it is done."""
    if st.get("pending") and _pid_alive(st.get("pending_pid")):
        return "its prompt still waits for the session to be idle"
    pane = st.get("pane")
    if not pane:
        return None
    command = pane_command(pane, tmux)
    if command not in AGENTS:
        return None   # tab closed, or the agent exited back to the shell
    # The grace counts from when the prompt reached the agent: the tab's start, or the moment it was typed in.
    started = float(st.get("started") or st.get("last_run") or 0)
    if now - started < float(st.get("grace") or STARTUP_GRACE_S):
        return "it just started"
    if command == "opencode" and opencode_waits(opencode_row(pane, session=pane_session(pane, tmux))):
        return "its agent waits for an answer in its tab (a permission prompt or a question)"
    return None if agent_idle(pane, tmux) else "its agent is still working"


def current_session(tmux: Tmux) -> str:
    pane = os.environ.get("TMUX_PANE")
    return tmux("display-message", "-p", *(("-t", pane) if pane else ()), "#{session_name}").strip()


CLOCK = "◷"    # in front of every tab cron opens or starts, so a scheduled tab stands out from the user's own
CLOCKS = (CLOCK, "⏰")   # and the mark older versions used, still recognised on tabs they opened
TAB_MAX = 48


def tab_name(text: str) -> str:
    """A cron tab's name: "◷ " + the job name (once), cut to TAB_MAX characters with the ◷ kept."""
    text = re.sub(r"[;\x00-\x1f\x7f]+", " ", " ".join(str(text).split())).strip() or "cron"
    if text.startswith(CLOCKS):
        text = text[1:].lstrip("\ufe0f").strip() or "cron"
    text = f"{CLOCK} {text}"
    return (text[:TAB_MAX - 1] + "…") if len(text) > TAB_MAX else text


def mark_cron_tab(window: str, job: str, tmux: Tmux) -> None:
    """Tag the tab with the window option @cron = job name: new cron tabs open after it (cron_anchor)."""
    try:
        tmux("set-option", "-w", "-t", window, "@cron", job)
    except (subprocess.SubprocessError, OSError):
        pass


def cron_anchor(session: str, tmux: Tmux) -> str | None:
    """The window a new cron tab opens after: the last cron tab (@cron or a ◷ name), else the session's first
    window (the Tower tab, pinned first). None when the session's windows can't be listed."""
    try:
        rows = tmux("list-windows", "-t", f"={session}", "-F", "#{window_id}\t#{@cron}\t#{window_name}").splitlines()
    except (subprocess.SubprocessError, OSError):
        return None
    windows = [row.split("\t", 2) for row in rows if row.count("\t") >= 2]
    cron = [w[0] for w in windows if w[1].strip() or w[2].lstrip().startswith(CLOCKS)]
    return cron[-1] if cron else windows[0][0] if windows else None


PATROL_SESSION = "_patrols"   # a detached tmux session the page never lists: patrol runs work there, out of your tabs


def open_tab(name: str, folder: str, command: str, tmux: Tmux) -> tuple[str, str]:
    """A new tab for a run in PATROL_SESSION (made when missing), so a run never adds a tab to yours: you bring
    one in from the Patrols page when you want to watch it. Types `command` into its shell, so the tab stays when
    the agent exits. Returns (window id, pane id)."""
    fmt = ("-P", "-F", "#{window_id}\t#{pane_id}", "-n", tab_name(name), "-c", folder)
    try:
        tmux("has-session", "-t", f"={PATROL_SESSION}")
        out = tmux("new-window", "-d", *fmt, "-t", f"={PATROL_SESSION}:").strip()
    except (subprocess.SubprocessError, OSError):
        out = tmux("new-session", "-d", "-s", PATROL_SESSION, "-x", "200", "-y", "50", *fmt).strip()
    window, _, pane = out.partition("\t")
    mark_cron_tab(window, name, tmux)
    tmux("send-keys", "-t", pane, "-l", command)
    tmux("send-keys", "-t", pane, "Enter")
    return window, pane


REPORT_HOW = ('focusons=[{"id": "<stable across runs: report it again under the same id>", "what": "<one line: '
              'what the user needs to do, \'Reply to Jason: build the cube metrics as marts?\'; word for word as before '
              'unless something changed>", "why": "<optional>", "by": "<optional ISO deadline>", "url": "<where the user '
              'sees it>", "actions": [<at most 4>]}] (ALL that need the user now, under the same ids as before; leave out '
              'what no longer needs them; information is not a focuson: it goes in summary or notes; none needs them: '
              'focusons=[]), actions=[…] only for the patrol\'s own actions about no single focuson (a dashboard), and '
              'summary="<a few lines: what this run did and found>". A click on a do action is the user\'s go for exactly '
              "that instruction, nothing more; it comes back to you or to the next run")


def report_how(name: str) -> str:
    """REPORT_HOW with the patrol's config: what its focusons are, and its action types."""
    job = next((j for j in load_jobs()[0] if j.name == name), None)
    if not job:
        return REPORT_HOW
    conf = dict(job.focusons)
    parts = [REPORT_HOW]
    if conf:
        words = {"noun": "each focuson is about one", "id": "its id", "raise": "raise one when",
                 "skip": "never raise one for"}
        parts.append("This patrol's focusons: " + "; ".join(f"{words[k]}: {v}" for k, v in conf.items()))
    if job.actions:
        lines = []
        for t in job.actions:
            line = f'{t["type"]}: "{t["label"]}" ({t["kind"]}' + (", once for the patrol" if t.get("scope") == "job"
                                                                 else "") + ")"
            if t.get("draft"):
                line += " - pass draft= the whole message, written now in the user's style (slack-style skill)"
            if t.get("when"):
                line += f" - offer it when: {t['when']}"
            lines.append(line)
        parts.append("Its action types (an action passes type= and, for do, in instruction= only the specifics; the "
                     "type adds its label and fixed part): " + "; ".join(lines)
                     + ("" if job.free_actions else ". Offer no other actions"))
    return ". ".join(parts)


def with_report_hint(name: str, prompt: str, st: dict | None = None) -> str:
    """The job's prompt as a run gets it: with a last line that names the job and asks for a report at the end, after
    the user's decisions since the last run (`decisions_text`)."""
    decided = decisions_text(st or {})
    return (f"{prompt.rstrip()}\n\n" + (decided + "\n\n" if decided else "")
            + f"(Scheduled run of cron job {name!r}. When you are done, report the outcome: "
            f'cron_jobs(action="report", name={json.dumps(name)}, status="ok"|"warn"|"fail", message="<one line>", '
            f"{report_how(name)}.)")


def _decision_line(d: dict) -> str:
    what = f"wrote: {d['text']}" if d.get("action") == OTHER else \
        f"asked as a follow-up: {d.get('text', '')}" if d.get("action") == FOLLOWUP else \
        f"asked to rewrite the draft of {d.get('label')!r} ({d.get('text', '')}); offer the action again with the new " \
        "draft=, stage nothing" if d.get("kind") == NUDGE else \
        "marked it done (handled it themselves: raise it again only if something new happens)" \
        if d.get("kind") == "resolve" else \
        "took it on in a session of their own (while it is open, leave it to them)" if d.get("kind") == SESSION else \
        f"chose {d.get('label')!r} ({d.get('kind')})"
    who = {BY_CHAT_BOT: "the user's chat bot (over the Tower's MCP, not the user: no go for anything risky)",
           BY_PASSKEY: "the user (confirmed on their phone)"}.get(chooser(d.get("by")), "the user")
    line = f"#{d['n']} {_stamp(_num(d.get('at')))}: {who} {what}" + (
        f" on focuson {json.dumps(d.get('focuson', d.get('item')))} ({d.get('what', d.get('item_title', ''))})"
        if d.get("focuson", d.get("item")) else "")
    if d.get("instruction"):
        line += f" — instruction: {d['instruction']}"
    if d.get("text") and d.get("action") not in (OTHER, FOLLOWUP) and d.get("kind") != NUDGE:
        line += f" — their note: {d['text']}"
    if d.get("draft") and d.get("status") in ("pending", "queued"):
        approved = "the chat bot picked it, send nothing" if chooser(d.get("by")) == BY_CHAT_BOT else "the user approved it"
        line += (" — the draft: «" + d["draft"] + "»" + (f" (stage exactly this text, {approved})"
                                                         if d.get("kind") != NUDGE else ""))
    if d.get("yields") and not d.get("result"):
        line += f" — it yields a {d['yields']}: report url= a link where the user can inspect it"
    r = d.get("result") if isinstance(d.get("result"), dict) else {}
    if r:   # how it ended, and what the session that did it hands over
        line += f" — result ({r.get('status', 'ok')}): {r.get('summary') or r.get('message') or ''}"
        if r.get("link") or r.get("url"):
            line += f" <{r.get('link') or r.get('url')}>"
        if r.get("handover"):
            line += f" — its handover: {r['handover']}"
    return line


def decisions_text(st: dict, now: float | None = None, leave_out: tuple = ()) -> str:
    """What a new run must know of the user's clicks and follow-ups: the decisions not carried out yet (do them first),
    the latest ones (never ask again or contradict them), and the last report's actions nobody chose yet. `leave_out`:
    numbers of decisions the prompt gives elsewhere (a follow-up run's task)."""
    decisions = [d for d in clean_decisions(st.get("decisions")) if d["n"] not in leave_out]
    parts = []
    pending = [d for d in decisions if d.get("status") in ("pending", "queued") and d.get("kind") != SESSION]
    if pending:
        lines = []
        for d in pending:
            lines.append(_decision_line(d))
            if d.get("summary"):
                lines.append(f"   (the run it came from had found: {d['summary']})")
        parts.append("The user asked for this (a click on a suggested action, or a follow-up they wrote) and it is not "
                     "carried out yet. Do it first; it is their go for exactly this, nothing more:\n" + "\n".join(lines))
    done = [d for d in decisions if d not in pending][-DECISIONS_HANDED:]
    if done:
        parts.append("Earlier decisions of the user on suggested actions and follow-ups (newest last; never ask again or "
                     "contradict them):\n" + "\n".join(_decision_line(d) for d in done))
    current = focusons_text(st, now)
    if current:
        parts.append(current)
    return "\n\n".join(parts)


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%a %d %b %H:%M") if ts else "earlier"


def last_answer(session_id: str | None) -> str | None:
    """The last thing a Claude session said (its last assistant text, tool calls left out), cut from the front."""
    path = transcript_file(session_id)
    if not path:
        return None
    for turn in reversed(last_turns(path, 4)):
        if turn["role"] != "assistant":
            continue
        text = "\n".join(line for line in turn["text"].splitlines() if not line.startswith("⚙ ")).strip()
        if text:
            return text if len(text) <= LAST_ANSWER_MAX else "…" + text[-(LAST_ANSWER_MAX - 1):]
    return None


def carried(st: dict) -> dict:
    """What the job's previous runs hand on to the next one: the notes, and the last answer of the previous run's
    session when that run left no notes of its own (it ended without a report, or before notes were asked for)."""
    notes = clean_notes(st.get("notes"))
    runs = clean_runs(st.get("runs"))
    prev = runs[-1] if runs else None
    answer = None
    if prev and prev.get("session") and (not notes or notes["at"] < _num(prev["at"])):
        answer = last_answer(prev["session"])
    return {"notes": notes, "previous": prev, "answer": answer}


def fresh_prompt(name: str, prompt: str, st: dict | None = None) -> str:
    """The prompt of a fresh run: who it is, the handover from the runs before, the task, and how to report."""
    c = carried(st or {})
    notes, prev, answer = c["notes"], c["previous"], c["answer"]
    parts = [f"(Scheduled run of cron job {name!r}. This is a fresh session: you know nothing of earlier runs except "
             "what is handed on below.)"]
    if notes:
        who = "set by hand" if notes["by"] == "hand" else "from a run"
        parts.append(f"Handover notes ({who}, {_stamp(notes['at'])}):\n{notes['text']}")
    if answer:
        parts.append(f"The previous run ({_stamp(_num(prev['at']))}) left no notes. Its last answer was:\n{answer}")
    if not notes and not answer:
        parts.append("No handover notes yet: this is the first run that keeps them.")
    decided = decisions_text(st or {})
    if decided:
        parts.append(decided)
    parts.append(f"Task:\n{prompt.strip()}")
    parts.append("When you are done, report the outcome: "
                 f'cron_jobs(action="report", name={json.dumps(name)}, status="ok"|"warn"|"fail", message="<one line: the '
                 f'headline of where things stand, e.g. \'2 threads wait on you, 1 new\' or \'All healthy\'>", '
                 f'{report_how(name)}, notes="<handover for the next run>"). The next run starts fresh and gets only these notes, so write '
                 "everything it needs: the state of things, what you already handled (so it is not done twice), open "
                 "items and what to watch for. Rewrite the whole notes each time (they replace the old ones): carry over "
                 "every agreement, appointment, address, amount, id and promise that is not finished yet, word for "
                 "word where it matters; drop only what is done. Short, at most a few hundred words.")
    return "\n\n".join(parts)


def pending_followups(st: dict) -> list[dict]:
    return [d for d in clean_decisions(st.get("decisions"))
            if d.get("action") == FOLLOWUP and d.get("status") in ("pending", "queued")]


FOLLOWUP_HEAD = "(Follow-up of cron job "   # cron_tidy: a prompt that starts so came from cron, not from the user


def _followup_task(name: str, st: dict) -> tuple[str, tuple]:
    asked = pending_followups(st)
    lines = [f"#{d['n']} ({_stamp(_num(d.get('at')))}): {d.get('text', '')}" for d in asked]
    return ("The user's follow-up" + ("s" if len(asked) > 1 else "") + ", your task (their go for exactly this, "
            "nothing more; a question gets an answer, not an action):\n" + "\n".join(lines or ["(none left)"]),
            tuple(d["n"] for d in asked))


def followup_report(name: str) -> str:
    return ("When you are done, answer with a report: "
            f'cron_jobs(action="report", name={json.dumps(name)}, status="ok"|"warn"|"fail", message="<one line: the '
            f'answer or what you did>", {report_how(name)}). Pass notes="<the whole handover, rewritten>" only if this '
            "changed something the job's next run must know, and focusons only if the picture changed (then all of "
            "them); leave them out otherwise, so the old ones stay.")


def followup_prompt(name: str, prompt: str, st: dict | None = None) -> str:
    """The prompt of a fresh session a follow-up starts (#45): the job as context (its prompt labelled as such, the
    notes, the last report, the decisions), the user's text as the task. Not the scheduled task."""
    st = st or {}
    c = carried(st)
    notes, prev, answer = c["notes"], c["previous"], c["answer"]
    parts = [f"{FOLLOWUP_HEAD}{name!r}. The user asks something about this job; this is NOT its scheduled run. This is a "
             "fresh session: you know nothing of earlier runs except what is handed on below.)",
             f"The job's scheduled task, for context only (do not run it again unless the user asks for that):\n"
             f"{prompt.strip()}"]
    if notes:
        who = "set by hand" if notes["by"] == "hand" else "from a run"
        parts.append(f"Handover notes ({who}, {_stamp(notes['at'])}):\n{notes['text']}")
    if answer:
        parts.append(f"The previous run ({_stamp(_num(prev['at']))}) left no notes. Its last answer was:\n{answer}")
    rep = clean_report(st.get("report"))
    if rep:
        parts.append(f"The last report ({_stamp(_num(rep.get('at')))}, {rep['status']}): {rep.get('message', '')}"
                     + (f"\n{rep['summary']}" if rep.get("summary") else ""))
    task, given = _followup_task(name, st)
    decided = decisions_text(st, leave_out=given)
    if decided:
        parts.append(decided)
    parts.append(task)
    parts.append(followup_report(name))
    return "\n\n".join(parts)


def followup_hint(name: str, st: dict | None = None) -> str:
    """A follow-up for a resume job's own session: the user's text as the task, with the decisions, never its prompt."""
    st = st or {}
    task, given = _followup_task(name, st)
    decided = decisions_text(st, leave_out=given)
    return (f"{FOLLOWUP_HEAD}{name!r}: this is not its scheduled run.)\n\n" + (decided + "\n\n" if decided else "")
            + task + "\n\n" + followup_report(name))


def model_flag(model: str | None) -> str:
    return f" --model {shlex.quote(model)}" if model else ""


def prompt_arg(home: Path, job: str, prompt: str) -> str:
    """The prompt as one shell word read from a file, so newlines and quotes never meet the shell's line editor."""
    folder = Path(home) / PROMPTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{re.sub(r'[^A-Za-z0-9_-]+', '-', job)}-{int(time.time() * 1000)}.txt"
    path.write_text(prompt)
    q = shlex.quote(str(path))
    return f'"$(cat {q}; rm -f {q})"'


# ------------------------------------------------------------------ sessions ----

def find_session(db_path: Path, session_id: str) -> dict | None:
    """The Tower's latest record of a top-level session: pane, pid, folder."""
    if not Path(db_path).exists():
        return None
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT a.session_id, a.tmux_pane, a.pid, a.project_path, a.ended_at, a.title,"
                " (SELECT b.session_id FROM agents b WHERE b.pid=a.pid AND b.kind='session'"
                "  ORDER BY b.last_hook_at DESC LIMIT 1) AS pid_owner"
                " FROM agents a WHERE a.session_id=? AND a.kind='session' AND a.parent_key IS NULL"
                " ORDER BY a.last_activity_at DESC LIMIT 1", (session_id,)).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def transcript_cwd(session_id: str) -> str | None:
    """The folder a Claude session ran in, from its transcript (resume must start there)."""
    for projects in [Path.home() / ".claude/projects", *Path.home().glob(".claude-*/projects")]:
        for path in projects.glob(f"*/{session_id}.jsonl"):
            try:
                with path.open() as fh:
                    for _, line in zip(range(50), fh):
                        cwd = json.loads(line).get("cwd")
                        if cwd:
                            return cwd
            except (OSError, ValueError):
                continue
    return None


def proc_alive(pid) -> bool:
    try:
        with open(f"/proc/{int(pid)}/comm") as f:
            return f.read().strip() in AGENTS
    except (OSError, ValueError, TypeError):
        return False


def pid_in_pane(pid, pane: str, tmux: Tmux) -> bool:
    """True if `pid` is the agent of `pane`: the pane's shell is one of its ancestors, with no other agent process
    in between (a `claude -p` started from a session's Bash tool runs in the same pane, but typing reaches the outer
    session)."""
    try:
        root = int(tmux("display-message", "-p", "-t", pane, "#{pane_pid}").strip())
        p = int(pid)
    except (subprocess.SubprocessError, OSError, ValueError, TypeError):
        return False
    first = True
    for _ in range(64):
        if p == root:
            return True
        if p <= 1:
            return False
        try:
            with open(f"/proc/{p}/stat") as f:
                comm, rest = f.read().split(" (", 1)[1].rsplit(")", 1)
            if not first and comm in AGENTS:
                return False
            p, first = int(rest.split()[1]), False
        except (OSError, ValueError, IndexError):
            return False
    return False


def proc_started_at(pid) -> float | None:
    """When the process started (epoch seconds), from /proc; None if unknown."""
    try:
        with open(f"/proc/{int(pid)}/stat") as f:
            ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat") as f:
            btime = next(int(line.split()[1]) for line in f if line.startswith("btime "))
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration, TypeError):
        return None


def still_this_session(record: dict, tmux: Tmux) -> bool:
    """An ended record whose claude still runs this session: Claude Code sometimes sends SessionEnd (reason
    "other") and keeps going. Its process must be the agent of the recorded pane, must have started before the end
    (a pid reused after a restart starts later), and no other session may have claimed that pid since (/clear or
    /resume switch sessions inside one process)."""
    pid, ended = record.get("pid"), record.get("ended_at")
    if record.get("pid_owner") != record.get("session_id"):
        return False
    started = proc_started_at(pid)
    if started is None or started >= float(ended):
        return False
    return pid_in_pane(pid, record["tmux_pane"], tmux)


def open_pane_of(record: dict | None, tmux: Tmux) -> str | None:
    """The tmux pane where the session runs now, or None if its tab is closed. An ended record still counts while
    its own process runs on in that pane (`still_this_session`); without that, resume jobs started a second
    `claude --resume` of the same session in a new tab."""
    if not record or not record.get("tmux_pane") or not proc_alive(record.get("pid")):
        return None
    pane = record["tmux_pane"]
    if pane_command(pane, tmux) not in AGENTS:
        return None
    if record.get("ended_at") and not still_this_session(record, tmux):
        return None
    return pane


# ------------------------------------------------------------------ running a job ----

def deliver_when_idle(pane: str, text: str) -> bool:
    from .tabs import send_when_idle   # typed into Claude, handed to OpenCode's plugin
    return send_when_idle(pane, text, timeout=DELIVER_TIMEOUT_S)


def opencode_model(model: str | None) -> str:
    """` -m provider/model` for `agent-tower opencode`: a bare name (sonnet) is Claude Code's (OPENCODE_PROVIDER)."""
    if not model:
        return ""
    return f" -m {shlex.quote(model if '/' in model else f'{OPENCODE_PROVIDER}/{model}')}"


def opencode_command(job: Job, prompt_word: str, session: str | None = None) -> str:
    """The line typed into a run's tab for an OpenCode job: `agent-tower opencode` starts OpenCode 2 there (its
    server, terminal client and web page) and sends the prompt once the session is ready."""
    title = f"AGENT_TOWER_TITLE={shlex.quote(tab_name(job.name))} " if not session else ""
    resume = f" -s {shlex.quote(session)}" if session else ""
    # On its web page first, as the new-tab form and Resume open OpenCode (AGENT_TOWER_OPENCODE_VIEW, read by the plugin)
    return f"{OPENCODE_WEB}{title}agent-tower opencode{resume}{opencode_model(job.model)} --prompt {prompt_word}"


def pane_session(pane: str, tmux: Tmux) -> str | None:
    """The OpenCode session the Tower's plugin in `pane` reports for (OPENCODE_SESSION), once it is set."""
    try:
        out = tmux("show-options", "-pqv", "-t", pane, OPENCODE_SESSION).strip()
    except (subprocess.SubprocessError, OSError):
        return None
    return out if OPENCODE_SESSION_ID.match(out) else None


class Runner:
    """Fires jobs. `tmux`, `deliver` and `background` are injectable so tests never touch tmux."""

    def __init__(self, home: Path, db_path: Path, tmux: Tmux = run_tmux,
                 deliver: Callable[[str, str], bool] = deliver_when_idle, background: bool = True):
        self.home, self.db_path, self.tmux, self.deliver, self.background = Path(home), Path(db_path), tmux, deliver, \
            background
        self.home.mkdir(parents=True, exist_ok=True)

    def _done(self, job: Job, what: str, now: float, session: str | None = None, **fields) -> str:
        update_state(self.home, job.name, last_run=now, result=what, **fields)
        record_run(self.home, job.name, now, session=session, result=what, mode=job.mode)
        write_log(self.home, job.name, what, now)
        return what

    def run(self, job: Job, now: float | None = None, why: str = "scheduled") -> str:
        """Run the job once unless its previous run still works. Returns what happened (also logged)."""
        now = now or time.time()
        busy = still_working(read_state(self.home).get(job.name, {}), self.tmux, now)
        if busy:
            what = f"skipped ({why}): previous run still working, {busy}"
            update_state(self.home, job.name, skipped_at=now, skipped=what)   # `result` stays the last real run
            write_log(self.home, job.name, what, now)
            return what
        try:
            return self._open(job, now, why) if job.mode == "open" else self._resume(job, now, why)
        except (subprocess.SubprocessError, OSError) as e:
            return self._done(job, f"failed ({why}): {e}", now, pane=None, window=None)

    def _open(self, job: Job, now: float, why: str) -> str:
        folder = str(Path(job.folder).expanduser())
        if not Path(folder).is_dir():
            return self._done(job, f"failed ({why}): folder {job.folder} does not exist", now, pane=None, window=None)
        session = str(uuid.uuid4())   # chosen here, so the run's session is known whatever happens to its tab
        st = read_state(self.home).get(job.name, {})
        prompt = marked(job, followup_prompt(job.name, job.prompt, st) if why == FOLLOWUP_WHY
                        else fresh_prompt(job.name, job.prompt, st))
        if job.agent == "opencode":   # OpenCode picks the session id: learnt from the tab once it is up
            window, pane = open_tab(job.name, folder, opencode_command(job, prompt_arg(self.home, job.name, prompt)),
                                    self.tmux)
            hand_over(self.home, job.name, now)
            what = self._done(job, f"started ({why}) in a new OpenCode tab {window} {pane}", now, None, pane=pane,
                              window=window, pending=False, started=now, grace=OPENCODE_GRACE_S)
            self._learn_session(job, pane, now)
            return what
        command = (f"claude --session-id {session}{model_flag(job.model)} -n {shlex.quote(tab_name(job.name))} "
                   f"{prompt_arg(self.home, job.name, prompt)}")
        window, pane = open_tab(job.name, folder, command, self.tmux)
        hand_over(self.home, job.name, now)
        return self._done(job, f"started ({why}) in a new tab {window} {pane}", now, session, pane=pane, window=window,
                          pending=False, started=now, grace=STARTUP_GRACE_S)

    def _learn_session(self, job: Job, pane: str, now: float, wait: float = OPENCODE_SESSION_WAIT_S,
                       poll: float = 1.0) -> None:
        """Record the run's OpenCode session once its tab reports it: the run's tab closes, its decisions are typed
        in and its follow-ups find it by that id, as for a Claude run."""
        def learn():
            deadline = time.monotonic() + wait
            while True:
                found = pane_session(pane, self.tmux)
                if found:
                    record_run(self.home, job.name, now, session=found)
                    return
                if time.monotonic() >= deadline:
                    write_log(self.home, job.name, f"its OpenCode tab {pane} reported no session within {int(wait)} s")
                    return
                time.sleep(poll)
        if self.background:
            threading.Thread(target=learn, daemon=True).start()
        else:
            learn()

    @staticmethod
    def _resume_prompt(job: Job, st: dict, why: str) -> str:
        return marked(job, followup_hint(job.name, st) if why == FOLLOWUP_WHY
                      else with_report_hint(job.name, job.prompt, st))

    def _resume(self, job: Job, now: float, why: str) -> str:
        record = find_session(self.db_path, job.session)
        pane = open_pane_of(record, self.tmux)
        st = read_state(self.home).get(job.name, {})
        if pane:
            text = " ".join(self._resume_prompt(job, st, why).split())   # typed into a live prompt: one line
            update_state(self.home, job.name, last_run=now, pane=pane, window=None, pending=True,
                         pending_pid=os.getpid(), result=f"waiting ({why}) for {pane} to be idle")
            record_run(self.home, job.name, now, session=job.session, result=f"waiting ({why}) for {pane} to be idle",
                       mode=job.mode)
            write_log(self.home, job.name, f"waiting ({why}) for its open tab {pane} to be idle", now)

            t0 = time.time()

            try:
                mark_cron_tab(self.tmux("display-message", "-p", "-t", pane, "#{window_id}").strip(), job.name,
                              self.tmux)
            except (subprocess.SubprocessError, OSError):
                pass

            def deliver():
                ok = False
                try:
                    ok = self.deliver(pane, text)
                finally:
                    what = f"typed ({why}) into its open tab {pane}" if ok else \
                        f"failed ({why}): {pane} closed or stayed busy for {DELIVER_TIMEOUT_S // 60} min"
                    # A failed delivery tracks no tab: its pane may still hold the half-typed prompt, which reads as
                    # busy forever (agent_idle), so every later run would be skipped as "still working".
                    fields = {"started": now + time.time() - t0, "grace": TYPED_GRACE_S} if ok else \
                        {"pane": None, "window": None}
                    update_state(self.home, job.name, pending=False, result=what, **fields)
                    if ok:
                        hand_over(self.home, job.name, now)
                    record_run(self.home, job.name, now, result=what)
                    write_log(self.home, job.name, what)
            if self.background:
                threading.Thread(target=deliver, daemon=True).start()
                return f"waiting ({why}) for {pane} to be idle"
            deliver()
            return read_state(self.home).get(job.name, {}).get("result", "")
        folder = (record or {}).get("project_path") or transcript_cwd(job.session)
        if not record and not folder:
            return self._done(job, f"failed ({why}): session {job.session} is not on this machine", now,
                              pane=None, window=None)
        if not folder or not Path(folder).is_dir():
            folder = str(Path.home())
        prompt_word = prompt_arg(self.home, job.name, self._resume_prompt(job, st, why))
        command = opencode_command(job, prompt_word, job.session) if job.agent == "opencode" else \
            f"claude --resume {job.session}{model_flag(job.model)} {prompt_word}"
        window, pane = open_tab(job.name, folder, command, self.tmux)
        hand_over(self.home, job.name, now)
        return self._done(job, f"resumed ({why}) in a new tab {window} {pane}", now, job.session, pane=pane, window=window,
                          pending=False, started=now,
                          grace=OPENCODE_GRACE_S if job.agent == "opencode" else STARTUP_GRACE_S)


class Scheduler:
    """Checks each minute once; fires the jobs due in it. Minutes that passed while it did not run are skipped."""

    def __init__(self, runner: Runner, path: Path | None = None):
        self.runner, self.path = runner, path or jobs_path()
        self.jobs: list[Job] = []
        self.problems: list[str] = []
        self._mtime: float | None = -1.0
        self._checked: int | None = None

    def reload(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            mtime = None
        if mtime != self._mtime:
            self._mtime = mtime
            self.jobs, self.problems = load_jobs(self.path)
            for p in self.problems:
                log.warning("cron: %s", p)

    def tick(self, now: float | None = None) -> list[tuple[str, str]]:
        now = now or time.time()
        self.reload()
        state = read_state(self.runner.home)
        # Always, even with no jobs yet: a session that adds the first job sees at once that a scheduler runs.
        update_state(self.runner.home, HEARTBEAT, pid=os.getpid(), at=now)
        fired = []
        for job in self.jobs:   # "run now" from the browser bar's cron list, or a follow-up (request_run)
            st = state.get(job.name, {})
            if st.get("run_requested"):
                why = st.get("run_why") or "by hand"
                if why == FOLLOWUP_WHY:
                    if not pending_followups(st):   # a run started since took it (decisions_text): nothing left
                        update_state(self.runner.home, job.name, run_requested=None, run_why=None)
                        continue
                    if still_working(st, self.runner.tmux, now):
                        continue   # queued, not skipped: it starts once the working run is done
                update_state(self.runner.home, job.name, run_requested=None, run_why=None)
                fired.append((job.name, self.runner.run(job, now, why=why)))
        minute = int(now // 60 * 60)
        if minute == self._checked:
            return fired
        self._checked = minute
        at = datetime.fromtimestamp(minute)
        for job in self.jobs:
            if job.paused or not job.schedule.matches(at):
                continue
            if state.get(job.name, {}).get("fired_minute") == minute:
                continue   # a restarted scheduler never runs the same minute twice
            update_state(self.runner.home, job.name, fired_minute=minute)
            fired.append((job.name, self.runner.run(job, now)))
        self.tidy(now)
        return fired

    def tidy(self, now: float) -> None:
        """Close the tabs of finished runs (cron_tidy.py), once a minute. Never stops the scheduler."""
        from .cron_tidy import tidy
        try:
            tidy_work_sessions(self.runner.home, self.runner.tmux)
        except (subprocess.SubprocessError, OSError, ValueError):
            log.exception("cron: checking work sessions failed")
        try:
            tidy(self.runner.home, self.runner.db_path, self.runner.tmux, now)
        except (subprocess.SubprocessError, OSError, sqlite3.Error):
            log.exception("cron: closing finished tabs failed")


# ------------------------------------------------------------------ views ----

def _when(ts: float | None, now: datetime) -> str:
    if not ts:
        return "-"
    at = datetime.fromtimestamp(ts)
    if at.date() == now.date():
        return at.strftime("today %H:%M")
    if abs((at.date() - now.date()).days) < 7:
        return at.strftime("%a %H:%M")
    return at.strftime("%d %b %H:%M")


def summary(home: Path, now: datetime | None = None, path: Path | None = None) -> dict:
    """For the home pane: next runs, recent failures, problems in jobs.toml."""
    now = now or datetime.now()
    jobs, problems = load_jobs(path)
    state = read_state(home)
    upcoming = []
    for job in jobs:
        nxt = None if job.paused else job.schedule.next_after(now)
        if nxt:
            upcoming.append((nxt, job.name))
    upcoming.sort()
    cutoff = now.timestamp() - 24 * 3600
    names = {j.name for j in jobs}
    found = {}
    for name, st in state.items():
        if name not in names or not isinstance(st, dict):
            continue
        last = _num(st.get("last_run"))
        if str(st.get("result", "")).startswith("failed") and last >= cutoff:
            found[name] = (last, name, st.get("result", ""))
        if report_alert(st):   # stays until an ok report clears it, however old; the newer of the two shows
            rep = clean_report(st["report"])
            if name not in found or rep["at"] >= found[name][0]:
                found[name] = (rep["at"], name, f"{rep['status']}: {rep['message']}")
    failures = list(found.values())
    return {"jobs": len(jobs), "paused": sum(j.paused for j in jobs), "upcoming": upcoming,
            "failures": sorted(failures, reverse=True), "problems": problems}


def render(home: Path, tmux: Tmux, scheduling: bool, now: float | None = None, width: int = 120,
           path: Path | None = None) -> str:
    now_ts = now or time.time()
    now_dt = datetime.fromtimestamp(now_ts)
    path = path or jobs_path()
    jobs, problems = load_jobs(path)
    state = read_state(home)
    zone = time.strftime("%Z")
    who = "scheduler running" if scheduling else "another scheduler (the Tower home tab) runs the jobs"
    lines = [f"{CLOCK} PATROLS  {who} · {path} · times in {zone} · now {now_dt:%a %H:%M}", ""]
    lines.append(f"{'JOB':22} {'WHEN':16} {'MODE':6} {'NEXT':12} {'LAST':12} RESULT")
    for job in jobs:
        st = state.get(job.name, {})
        nxt = None if job.paused else job.schedule.next_after(now_dt)
        busy = still_working(st, tmux, now_ts)
        result = ("working · " if busy and not st.get("pending") else "") + str(st.get("result", "-"))
        lines.append(f"{job.name[:22]:22} {job.when[:16]:16} {job.mode:6} "
                     f"{'paused' if job.paused else _when(nxt.timestamp(), now_dt) if nxt else 'never':12} "
                     f"{_when(st.get('last_run'), now_dt):12} {result[:max(10, width - 73)]}")
    if not jobs:
        lines.append("  no jobs yet: agent-tower cron add NAME --when '0 8 * * 1-5' --prompt '…' (or the cron_jobs "
                     "MCP tool)")
    if problems:
        lines += ["", "PROBLEMS in jobs.toml (these entries do not run; the others do)"]
        lines += [f"  × {p}"[:width] for p in problems]
    lines += ["", f"LOG  {Path(home) / LOG_FILE}"]
    lines += [f"  {line}"[:width] for line in read_log(home, 12)] or ["  nothing has run yet"]
    lines += ["", "Every run is a normal agent session and costs tokens like one. Ctrl-C stops the scheduler."]
    return "\n".join(lines)


def acquire_lock(home: Path):
    """The open lock file if this process is now the tower's scheduler, else None."""
    Path(home).mkdir(parents=True, exist_ok=True)
    fh = open(Path(home) / LOCK_FILE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def request_run(home: Path, name: str, now: float | None = None, why: str | None = None) -> dict:
    """Ask the running scheduler to run the job at its next tick (within TICK_S): the browser bar's "run now",
    which runs outside tmux and so cannot open tabs itself. `why` FOLLOWUP_WHY: a follow-up's run, which waits while
    a run works instead of being skipped, and is no run of the scheduled task."""
    if not any(j.name == name for j in load_jobs()[0]):
        return {"ok": False, "error": f"no valid job named {name!r}"}
    update_state(home, name, run_requested=now or time.time(), run_why=why)
    alive = scheduler_alive(home, now)
    return {"ok": True, "queued": name, **({} if alive else {"warning": "no scheduler runs: open the Tower home tab"})}


def report(home: Path, name: str, status: str, message: str = "", now: float | None = None,
           path: Path | None = None, notes: str | None = None, summary: str | None = None,
           actions=None, digest: str | None = None, url: str | None = None, focusons=None, items=None,
           preview: str | None = None, decision=None) -> dict:
    """A run's outcome (cron_jobs action="report", docs/cron-focusons.md): how the run went (`status`), the patrol's
    headline (`message`), a `summary`, and `focusons`: all that need the user now (clean_focusons), merged into the
    patrol's (merge_focusons). `actions`: the patrol's own (scope job, a dashboard). No focusons: they stay as they
    are (a run that only carried out a choice). A run that carried out a choice reports its evidence here: `message`
    (what was done), `url` (where to see it), `preview` (the text itself). The old `digest` (with loose actions) and
    `items` still work. warn and fail raise the Cron alert until an ok report. Nothing is stored when invalid."""
    status = str(status or "").strip().lower()
    if status not in REPORT_STATUSES:
        return {"ok": False, "error": f"status must be one of {', '.join(REPORT_STATUSES)}, not {status!r}"}
    jobs = load_jobs(path)[0]
    names = [j.name for j in jobs]
    if name not in names:
        return {"ok": False, "error": f"no job named {name!r}; jobs: {', '.join(names) or 'none'}"}
    job = next(j for j in jobs if j.name == name)
    try:
        own = clean_actions(actions, job.actions, job.free_actions)
        if focusons is None and items is not None:   # the short-lived items=: those that needed the user
            raw = json.loads(items) if isinstance(items, str) else items
            focusons = [{"id": i.get("id"), "what": i.get("title"), "why": i.get("detail"), "url": i.get("url"),
                         "actions": i.get("actions")} for i in raw or [] if isinstance(i, dict)
                        and (i.get("state") == "waiting" or any(isinstance(a, dict) and a.get("kind") != "link"
                                                                for a in i.get("actions") or []))]
        given = clean_focusons(focusons, job.actions, job.free_actions) if focusons is not None else None
    except ValueError as e:
        return {"ok": False, "error": f"nothing was stored: {e}"}
    text = _line(message, REPORT_MAX)
    entry = {"status": status, "message": text, "at": now or time.time()}
    if summary is not None and str(summary).strip():
        entry["summary"] = _clip(summary, SUMMARY_MAX)
    if digest is not None and str(digest).strip():
        entry["headline"] = _line(str(digest).strip().split("\n")[0], 120)
        if given is None:   # an old-style report: its waiting rows as focusons
            given, own = focusons_from_digest(digest, own)
    url = str(url or "").strip()
    if url:
        if not re.match(r"^https?://\S+$", url) or len(url) > 2000:
            return {"ok": False, "error": "nothing was stored: url must be one http(s) link"}
        entry["url"] = url
    home = Path(home)
    opened = 0
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.setdefault(name, {})
        runs = clean_runs(st.get("runs"))
        # The choice this report carries out gets it as its evidence: the one it names (`decision`), else the
        # oldest running click on a focuson, else the oldest running one (a follow-up). Older than RUNNING_KEPT_S:
        # never carried out, not this one.
        running = [d for d in clean_decisions(st.get("decisions")) if d.get("kind") in ("do", SESSION)
                   and not d.get("result") and d.get("status") in ("pending", "typing", "sent", "queued", "handed")
                   and entry["at"] - RUNNING_KEPT_S < _num(d.get("at")) <= entry["at"]]
        named = [d for d in running if str(d["n"]) == str(decision).lstrip("#")] if decision not in (None, "") else []
        # A work session's choice gets only the report that names it: the patrol's own runs go on beside it.
        running = named or [d for d in running if d.get("focuson") and d.get("kind") != SESSION] \
            or [d for d in running if d.get("kind") != SESSION]
        if running:
            first = min(running, key=lambda d: _num(d.get("at")))
            evidence = {"status": "fail" if status == "fail" else "ok", "summary": text, "at": entry["at"]}
            if first.get("kind") == SESSION and named:   # its summary is its handover to the patrol, not the patrol's
                if entry.get("summary"):
                    evidence["handover"] = entry.pop("summary")
                if first.get("session"):
                    evidence["session"] = first["session"]
            if url:
                evidence["link"] = url
            if preview and str(preview).strip():
                evidence["preview"] = clean_draft(preview)
            if runs and runs[-1].get("session") and "session" not in evidence:
                evidence["session"] = runs[-1]["session"]   # the fallback link: the session that did it
            first.update(result=evidence, status="done")
            _settle(st, first, evidence, entry["at"])
        if given is not None:
            before = {f["id"]: f.get("state") for f in live_focusons(st)}
            st["focusons"] = merge_focusons(st.get("focusons"), given, entry["at"])
            st["focusons_at"] = entry["at"]
            opened = sum(1 for f in st["focusons"] if f.get("state") == "open" and f.get("raised_at") == entry["at"]
                         and before.get(f["id"]) != "open")
        if given is not None or own:   # the patrol's own actions: replaced by the report that gives focusons or them
            st["job_actions"] = [{**a, "offered": entry["at"]} for a in own]
        # Evidence alone (a choice carried out, nothing else said) is the choice's result, not the patrol's news:
        # the headline of where things stand stays.
        evidence_only = running and given is None and not own and "summary" not in entry and "headline" not in entry
        old = st.get("report") if isinstance(st.get("report"), dict) else None
        if not (evidence_only and old):
            st["report"] = entry
        _write_state(home, state)
    if not evidence_only:   # a choice's evidence is not the outcome of the patrol's run
        record_run(home, name, report=entry)
    write_log(home, name, f"reported {status}{': ' + text if text else ''}", entry["at"])
    out = {"ok": True, "name": name, "report": entry, "opened": opened}
    if given is not None:
        out["focusons"] = len(given)
    session = runs[-1].get("session") if runs else None
    if notes is not None and str(notes).strip():   # no notes: the old ones stay, the next run also gets this answer
        out["notes"] = set_notes(home, name, notes, entry["at"], session, by="run")
    if digest is not None and str(digest).strip():   # kept for the old prompts and the headline
        out["digest"] = set_digest(home, name, digest, entry["at"], session)
    out["open_actions"] = len(open_choices(read_state(home).get(name, {}), entry["at"], offered=entry["at"]))
    out["push"] = bool((job.notify == "new" and opened) or (job.notify in ("new", "alerts") and status in ("warn", "fail")
                                                            and report_alert({"report": entry})))
    return out


def _action_key(a: dict) -> str:
    return a.get("type") or " ".join(str(a.get("label", "")).lower().split())


def _settle(st: dict, d: dict, evidence: dict, at: float) -> None:
    """A choice's evidence came back: its focuson is done; if it failed, open again with the error, the action
    clickable again (a retry)."""
    f, a = find_action(st, d.get("focuson", d.get("item")), d.get("action"))
    if f is None or f["id"] == JOB_ITEM:
        return
    if evidence["status"] == "fail":
        f.update(state="open", error=evidence.get("summary") or "it failed")
        if a is not None:
            a["state"] = "open"
    else:
        f.update(state="done", done_at=at, result=evidence)
        f.pop("error", None)


def set_digest(home: Path, name: str, text: str, now: float | None = None, session: str | None = None) -> dict | None:
    """Replace the job's digest (empty text clears it). Returns what is stored."""
    text = _clip(text, DIGEST_MAX).strip()
    entry = {"text": text, "at": now or time.time(), "session": session} if text else None
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        state.setdefault(name, {})["digest"] = entry
        _write_state(home, state)
    return entry


def hand_over(home: Path, name: str, now: float | None = None) -> None:
    """A new run got the pending decisions in its prompt (decisions_text): they are its job now."""
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        decisions = clean_decisions((state.get(name) or {}).get("decisions"))
        hit = [d for d in decisions if d.get("status") in ("pending", "queued")]
        for d in hit:
            d.update(status="handed", handed_at=now or time.time())
        if hit:
            state[name]["decisions"] = decisions
            _write_state(home, state)


def _find_report(st: dict, run_at: float) -> tuple[dict | None, list[dict]]:
    """The stored report posted at `run_at` (its `at`: the id a view or push names it by), and every stored copy of it
    (the job's latest report and the run's), so a choice changes both."""
    copies = [r for r in [st.get("report")] + [run.get("report") for run in clean_runs(st.get("runs"))]
              if isinstance(r, dict) and _num(r.get("at")) == run_at]
    return (copies[0] if copies else None), copies


RESOLVE = "resolve"   # the built-in "✓ Done" of every open focuson
SESSION = "session"   # the built-in "Work on it": the user takes it on in a session of its own


def _item_id(fid) -> str:
    return JOB_ITEM if fid in (None, "", JOB_ITEM) else str(fid)


def stale_reason(st: dict, offered: float) -> str | None:
    """Why the job moved on since an action was offered at `offered` (a newer run started, or the notes were edited
    by hand), else None."""
    newer = [r for r in clean_runs(st.get("runs")) if _num(r["at"]) > offered]
    if newer:
        return f"a newer run started {_stamp(_num(newer[-1]['at']))}"
    notes = clean_notes(st.get("notes"))
    if notes and notes["by"] == "hand" and notes["at"] > offered:
        return f"the notes were edited by hand {_stamp(notes['at'])}"
    return None


def choose(home: Path, name: str, item, action_id: str, text: str | None = None, confirm: bool = False,
           now: float | None = None, by: str = "user", spawn: Callable[..., None] | None = None,
           draft: str | None = None) -> dict:
    """The user clicked an action of a focuson (`item`: its id; JOB_ITEM for the patrol's own actions), or wrote
    "Something else…" (action_id OTHER with `text`). A do makes the focuson working (its evidence makes it done); a
    drop closes it (while it stays the same); a link changes nothing. Refused when it expired; when the job moved on since the action was offered (a
    newer run started, or notes were edited by hand) it asks first (`stale`) unless `confirm`. A do action or free
    text is delivered by a detached `agent-tower cron deliver NAME N`. `draft`: the text of an action that carries one
    as the user staged it (maybe edited): the run stages exactly that."""
    now = now or time.time()
    item_id = _item_id(item)
    text = _clip("".join(c for c in str(text or "") if c.isprintable() or c == "\n"), CHOICE_TEXT_MAX)
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.get(name)
        if not isinstance(st, dict):
            return {"ok": False, "gone": True, "text": "That job is gone (removed or renamed)."}
        it, stored = find_action(st, item_id, action_id)
        if action_id == RESOLVE:   # built in on every focuson: the user handled it themselves
            it = next((f for f in live_focusons(st) if f["id"] == item_id), None)
            if it is None or item_id == JOB_ITEM:
                return {"ok": False, "gone": True, "text": "That focuson is gone."}
            if focuson_state(it, now) in ("done", "closed"):
                return {"ok": False, "gone": True, "text": "Already done. Nothing more was done."}
            it.update(state="done", done_at=now, result={"status": "ok", "summary": "You marked it done", "at": now})
            it.pop("error", None)
            n = int(_num(st.get("decision_seq"))) + 1
            st["decision_seq"] = n
            st["decisions"] = (clean_decisions(st.get("decisions")) + [{
                "n": n, "focuson": it["id"], "what": it.get("what", ""), "action": RESOLVE, "label": "Done",
                "kind": "resolve", "at": now, "by": by, "status": "done"}])[-DECISIONS_KEPT:]
            _write_state(home, state)
            return {"ok": True, "text": "Marked done.", "decision": {"n": n}}
        if action_id == SESSION:   # built in on every focuson: a tab of its own, where the user works on it
            it = next((f for f in live_focusons(st) if f["id"] == item_id), None)
            if it is None or item_id == JOB_ITEM:
                return {"ok": False, "gone": True, "text": "That focuson is gone."}
            if focuson_state(it, now) not in ("open", "muted"):
                return {"ok": False, "gone": True, "text": "Someone is already on it, or it is done."}
            it.update(state="working", working_at=now, working_by="session")
            it.pop("error", None)
            n = int(_num(st.get("decision_seq"))) + 1
            st["decision_seq"] = n
            st["decisions"] = (clean_decisions(st.get("decisions")) + [{
                "n": n, "focuson": it["id"], "what": it.get("what", ""), "action": SESSION, "label": "Work on it",
                "kind": SESSION, "at": now, "by": by, "status": "pending"}])[-DECISIONS_KEPT:]
            _write_state(home, state)
            (spawn or _spawn)("worksession", name, str(n))
            return {"ok": True, "text": "Opening a session for it…", "decision": {"n": n}}
        if action_id == OTHER:
            if not text:
                return {"ok": False, "text": "Write what you want done."}
            rep = st.get("report") if isinstance(st.get("report"), dict) else {}
            stored = {"id": OTHER, "label": "Something else", "kind": "do", "offered": _num(rep.get("at"))}
            it = it or {"id": item_id, "title": ""}
        elif it is None:
            return {"ok": False, "gone": True, "text": "That focuson is gone."}
        elif stored is None:
            return {"ok": False, "gone": True, "text": "That action does not exist."}
        action = action_view(stored, now) if action_id != OTHER else {**stored, "state": "open"}
        if action["state"] == "expired":
            return {"ok": False, "gone": True, "text": f"Too late: {action['label']!r} expired "
                                                       f"{_stamp(_num(action.get('until')))}. Nothing was done."}
        if action["state"] != "open":
            return {"ok": False, "gone": True, "text": f"Already decided: {action['label']!r}. Nothing more was done."
                    if action["state"] == "chosen" else f"That action is {action['state']}. Nothing was done."}
        offered = _num(action.get("offered"))
        why = stale_reason(st, offered)
        if not confirm and why:
            return {"ok": False, "stale": True, "text": f"State changed since this was offered ({why}). Still do it?"}
        if action_id != OTHER and action["kind"] != "link":
            stored.update(state="chosen", chosen_at=now, by=by)
        if it["id"] != JOB_ITEM and action_id != OTHER:
            if action["kind"] == "drop":   # closed while it stays the same
                it.update(state="closed", closed_by="user", closed_at=now)
            elif action["kind"] == "do":
                it.update(state="working", working_at=now)
                it.pop("error", None)
        n = int(_num(st.get("decision_seq"))) + 1
        deliver_it = action["kind"] == "do"
        decision = {"n": n, "focuson": it["id"], "run_at": offered, "action": action["id"], "label": action["label"],
                    "kind": action["kind"], "at": now, "by": by, "status": "pending" if deliver_it else "done"}
        if it.get("what"):
            decision["what"] = it["what"]
        for key in ("instruction", "url", "yields", "source"):
            if action.get(key):
                decision[key] = action[key]
        if not decision.get("url") and it.get("url"):
            decision["url"] = it["url"]
        if text:
            decision["text"] = text
        if deliver_it and action.get("draft"):
            staged = clean_draft(draft) or action["draft"]
            decision["draft"] = staged
            if staged != action["draft"]:   # what the run wrote, kept beside what the user made of it
                decision["drafted"] = action["draft"]
        rep = st.get("report") if isinstance(st.get("report"), dict) else {}
        if deliver_it and rep.get("summary"):
            decision["summary"] = rep["summary"]
        st["decision_seq"] = n
        st["decisions"] = (clean_decisions(st.get("decisions")) + [decision])[-DECISIONS_KEPT:]
        _write_state(home, state)
    what = f"you wrote: {text}" if action["id"] == OTHER else f"chose {action['label']!r} ({action['kind']})"
    write_log(home, name, f"decided #{n}: {what}"[:300], now)
    if deliver_it:
        (spawn or _spawn)("deliver", name, str(n))
    return {"ok": True, "decision": decision,
            "text": {"do": "Sent: the agent gets it as soon as it is idle, or a fresh run starts with it.",
                     "link": "Opened.", "drop": "Dropped."}[action["kind"]]}


NUDGES = {"shorter": "shorter, fewer words", "warmer": "warmer, friendlier", "direct": "more direct, to the point",
          "no": "say no, politely", "angle": "a different angle: another way to answer"}


def nudge(home: Path, name: str, item, action_id: str, text: str | None = None, now: float | None = None,
          by: str = "user", spawn: Callable[..., None] | None = None) -> dict:
    """The user asks the run to rewrite the draft of an open action ("Shorter", "Say no", or their own words): a
    numbered decision of kind NUDGE, delivered like a choice (typed into the run's tab, else a fresh run). The action
    stays open; the run answers with `set_drafts`, and nothing is staged until the user clicks the action."""
    now = now or time.time()
    text = _clip(" ".join(str(NUDGES.get(str(text or ""), text) or "").split()), 300)
    if not text:
        return {"ok": False, "text": "Say how the draft should change."}
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.get(name)
        it, stored = find_action(st, _item_id(item), action_id) if isinstance(st, dict) else (None, None)
        if stored is None or not stored.get("draft"):
            return {"ok": False, "gone": True, "text": "That draft is gone (a newer report replaced it)."}
        action = action_view(stored, now)
        if action["state"] != "open":
            return {"ok": False, "gone": True, "text": f"{action['label']!r} is {action['state']}: nothing to rewrite."}
        n = int(_num(st.get("decision_seq"))) + 1
        decision = {"n": n, "focuson": it["id"], "run_at": _num(action.get("offered")), "action": action["id"],
                    "label": action["label"], "kind": NUDGE, "text": text, "draft": action["draft"], "at": now,
                    "by": by, "status": "pending"}
        if it.get("what"):
            decision["what"] = it["what"]
        rep = st.get("report") if isinstance(st.get("report"), dict) else {}
        if rep.get("summary"):
            decision["summary"] = rep["summary"]
        st["decision_seq"] = n
        st["decisions"] = (clean_decisions(st.get("decisions")) + [decision])[-DECISIONS_KEPT:]
        _write_state(home, state)
    write_log(home, name, f"nudge #{n} on {action['label']!r}: {text}"[:300], now)
    (spawn or _spawn)("deliver", name, str(n))
    return {"ok": True, "decision": decision, "text": "Asked for a new draft."}


def set_drafts(home: Path, name: str, actions, now: float | None = None) -> dict:
    """A run rewrote drafts (cron_jobs action="redraft", actions=[{"focuson", "id", "draft"}]): each replaces the draft
    of that open action (the old one is kept in `drafts`), and the nudges asking for it are done. Nothing is stored
    when one is not an open action with a draft."""
    now = now or time.time()
    if isinstance(actions, str):
        try:
            actions = json.loads(actions)
        except ValueError:
            actions = None
    if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) for a in actions):
        return {"ok": False, "error": 'actions must be a list like [{"focuson": "<its id>", "id": "a1", "draft": "<the '
                                      'new text>"}]'}
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.get(name)
        if not isinstance(st, dict):
            return {"ok": False, "error": f"no job named {name!r} with focusons"}
        done = []
        for a in actions:
            text = clean_draft(a.get("draft"))
            a = {**a, "focuson": a.get("focuson", a.get("item"))}
            if a.get("focuson") is None:   # only the action's id: the one open action with a draft that has it
                hits = [(i, x) for i, x in open_choices(st, now) if x.get("id") == a.get("id") and x.get("draft")]
                it, target = find_action(st, hits[0][0]["id"], hits[0][1]["id"]) if len(hits) == 1 else (None, None)
            else:
                it, target = find_action(st, _item_id(a.get("focuson")), a.get("id"))
            if not text or target is None or not target.get("draft") or action_view(target, now)["state"] != "open":
                have = [f"{i['id']}/{x['id']}" for i, x in open_choices(st, now) if x.get("draft")]
                return {"ok": False, "error": f"nothing was stored: {a.get('focuson')}/{a.get('id')} is not an open action "
                                              f"with a draft (those with one: {', '.join(have) or 'none'}), or draft "
                                              "is empty"}
            target["drafts"] = ((target.get("drafts") or []) + [target["draft"]])[-DRAFTS_KEPT:]
            target["draft"] = text
            target["drafted_at"] = now
            for d in clean_decisions(st.get("decisions")):
                if d.get("kind") == NUDGE and d.get("focuson", d.get("item", JOB_ITEM)) == it["id"] and d.get("action") == target["id"] \
                        and not d.get("result"):
                    d.update(status="done", result={"status": "ok", "message": "rewritten", "at": now})
            done.append(f"{it['id']}/{target['id']}")
        _write_state(home, state)
    write_log(home, name, f"redrafted {', '.join(done)}", now)
    return {"ok": True, "name": name, "redrafted": done}


def follow_up(home: Path, name: str, text: str | None, now: float | None = None, by: str = "user",
              spawn: Callable[..., None] | None = None) -> dict:
    """"Follow up…" on a job (#45): the user's question or command with the job as context. Stored as a numbered
    decision (pending), with or without a report or open actions, and closes none of them. Delivered like a do
    choice by a detached `agent-tower cron deliver NAME N`: typed into the last run's open tab, else a fresh session
    (`followup_prompt`)."""
    now = now or time.time()
    text = _clip("".join(c for c in str(text or "") if c.isprintable() or c == "\n"), CHOICE_TEXT_MAX)
    if not text:
        return {"ok": False, "text": "Write or say what you want to ask or have done."}
    if not any(j.name == name for j in load_jobs()[0]):
        return {"ok": False, "gone": True, "text": "That job is gone (removed or renamed)."}
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.setdefault(name, {})
        n = int(_num(st.get("decision_seq"))) + 1
        decision = {"n": n, "action": FOLLOWUP, "label": "Follow-up", "kind": "do", "text": text, "at": now, "by": by,
                    "status": "pending"}
        rep = clean_report(st.get("report"), now)
        if rep and rep.get("summary"):
            decision["summary"] = rep["summary"]
        st["decision_seq"] = n
        st["decisions"] = (clean_decisions(st.get("decisions")) + [decision])[-DECISIONS_KEPT:]
        _write_state(home, state)
    write_log(home, name, f"follow-up #{n}: {text}"[:300], now)
    (spawn or _spawn)("deliver", name, str(n))
    return {"ok": True, "decision": decision,
            "text": "Sent: the agent gets it as soon as it is idle, or a fresh session starts with it."}


def find_decision(home: Path, name: str, n: int) -> dict | None:
    return next((d for d in clean_decisions(read_state(home).get(name, {}).get("decisions")) if d["n"] == n), None)


BY_PASSKEY = "passkey"    # a decision's `by` when the user confirmed its exact text on the phone (owner_confirm)
BY_CHAT_BOT = "chat bot"  # a decision's `by` when the user's chat bot pressed it over the Tower's MCP


def chooser(by) -> str:
    """Who made a decision: "passkey" (the user confirmed the exact text on the phone), "chat bot", else "user"."""
    by = str(by or "")
    return BY_PASSKEY if by.startswith(BY_PASSKEY) else BY_CHAT_BOT if by.startswith(BY_CHAT_BOT) else "user"


def _go_line(d: dict, what: str = "This click") -> str:
    """Whose go a decision is, as the run reads it: a chat bot's press is no go of the user's for anything risky."""
    who = chooser(d.get("by"))
    if who == BY_CHAT_BOT:
        return (f" This was chosen by the user's chat bot ({str(d['by'])[len(BY_CHAT_BOT):].strip() or 'a client'}) "
                "over the Tower's MCP, not by the user: do exactly that, but it is no go of the user's for anything "
                "risky (prod, money, deleting, merging, sending): ask the user for that.")
    if who == BY_PASSKEY:
        return " The user confirmed this exact text on their phone (passkey): it is their go for exactly that, nothing more."
    return f" {what} is the user's go for exactly that, nothing more."


def _draft_line(d: dict) -> str:
    who = chooser(d.get("by"))
    if who == BY_CHAT_BOT:
        return " The user's chat bot picked this text, not the user: stage exactly it, word for word, and send nothing."
    if who == BY_PASSKEY:
        return " The user confirmed this text on their phone: stage exactly it, word for word, no rewording."
    return " The user read and approved the text: stage exactly it, word for word, no rewording."


def decision_message(name: str, d: dict, full: bool = False) -> str:
    """What is typed into the run's session: one line (a newline in an agent's input box can submit it). Too long, it
    names the command that shows the whole decision. It says whose go it is (_go_line): the user's click, their
    passkey yes, or only their chat bot's press."""
    if d.get("action") == FOLLOWUP:
        head = f"[follow-up #{d['n']} · {name}] "
        tail = (_go_line(d, "This").rstrip(".") + "; a question gets an answer, not an action. When "
                f'it is done, report again with cron_jobs(action="report", name={json.dumps(name)}, …, url="<a link to '
                'what you made or changed, e.g. the Slack thread with the draft, the PR; if there is one>").')
        text = " ".join((head + f"The user asks, with this job as context: {d.get('text', '')}" + tail).split())
        if full or len(text) <= TYPED_MAX:
            return text
        return " ".join((head + "The user wrote a long follow-up. Read it with: "
                         f"agent-tower cron decision {shlex.quote(name)} {d['n']}" + tail).split())
    if d.get("kind") == NUDGE:
        head = f"[redraft #{d['n']} · {name}] "
        tail = (" Stage and send nothing: this is only the text. Answer with cron_jobs(action=\"redraft\", "
                f"name={json.dumps(name)}, actions=[{{\"focuson\": {json.dumps(d.get('focuson', d.get('item', JOB_ITEM)))}, \"id\": {json.dumps(d.get('action'))}, \"draft\": \"<the whole new "
                "text>\"}]); the user reads it in Tower control and stages it with a click.")
        body = (f"The user asks for a new draft for {d.get('label')!r}: {d.get('text', '')}. Keep their style "
                "(slack-style skill) and what the message must say.")
        if full:
            return " ".join((head + body + tail).split()) + "\n\nThe current draft:\n" + d.get("draft", "")
        return " ".join((head + body + " Read the current draft with: "
                         f"agent-tower cron decision {shlex.quote(name)} {d['n']}." + tail).split())
    head = f"[action #{d['n']} · {name}] "
    writer = "the user's chat bot" if chooser(d.get("by")) == BY_CHAT_BOT else "the user"
    if d.get("action") == OTHER:
        body = f"On your suggested actions {writer} wrote instead: {d.get('text', '')}"
    else:
        body = f"You chose: {d.get('label')}." + (f" Instruction: {d['instruction']}" if d.get("instruction") else "") \
            + (f" {writer[0].upper() + writer[1:]}'s note: {d['text']}" if d.get("text") else "") \
            + (f" It yields a {d['yields']}: your evidence must link to it (for a Slack draft: the permalink of the "
               "thread or channel it waits in)." if d.get("yields") else "") \
            + (_draft_line(d) if d.get("draft") else "")
    tail = (_go_line(d) + " When it is done, report the evidence: "
            f'cron_jobs(action="report", name={json.dumps(name)}, decision={d["n"]}, status="ok" (or "fail" if it could '
            'not be done), message="<one line: what you did>", url="<where the user sees it: the thread holding the draft, the PR>", '
            'preview="<the text itself, if you wrote one>"), without focusons unless the picture changed.')
    text = " ".join((head + body + tail).split())
    if d.get("draft"):   # its line breaks matter, and a newline typed into the input box would submit it
        if full:
            return text + "\n\nThe text to stage:\n" + d["draft"]
        return " ".join((head + f"You chose: {_line(d.get('label'), LABEL_MAX)}, with a draft "
                          f"{'the chat bot picked' if writer != 'the user' else 'the user approved'}. Read "
                          f"it and the instruction with: agent-tower cron decision {shlex.quote(name)} {d['n']}"
                          + tail).split())
    if full or len(text) <= TYPED_MAX:
        return text
    return " ".join((head + f"You chose: {_line(d.get('label'), LABEL_MAX)}. Read the whole decision with: "
                     f"agent-tower cron decision {shlex.quote(name)} {d['n']}" + tail).split())


def _set_decision(home: Path, name: str, n: int, **fields) -> None:
    home = Path(home)
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        decisions = clean_decisions((state.get(name) or {}).get("decisions"))
        for d in decisions:
            if d["n"] == n:
                d.update(fields)
        if decisions:
            state[name]["decisions"] = decisions
            _write_state(home, state)


def deliver(home: Path, db_path: Path, name: str, n: int, tmux: Tmux = run_tmux,
            type_text: Callable[..., bool] | None = None, timeout: float = DELIVER_TIMEOUT_S) -> str:
    """The detached worker of a do choice: type it into the session of the run it came from once idle, while that
    session's tab is open; else (or if it never got idle) queue a fresh run, which gets it in its prompt. Returns how
    it went: sent, queued, or gone."""
    d = find_decision(home, name, n)
    if d is None or d.get("status") != "pending":
        return "gone"
    st = read_state(home).get(name, {})
    followup = d.get("action") == FOLLOWUP
    if followup:   # the job's own session (resume), else its last run's
        job = next((j for j in load_jobs()[0] if j.name == name), None)
        runs = [r for r in clean_runs(st.get("runs")) if r.get("session")]
        session = job.session if job and job.mode == "resume" else (runs[-1]["session"] if runs else None)
    else:
        run = next((r for r in clean_runs(st.get("runs"))
                    if isinstance(r.get("report"), dict) and _num(r["report"].get("at")) == d.get("run_at")), None)
        session = (run or {}).get("session")
    pane = open_pane_of(find_session(db_path, session), tmux) if session else None
    if pane and pane_outdated(pane, tmux):   # its agent talks to the Tower with code from before the last update
        write_log(home, name, f"decision #{n}: its run's tab {pane} predates the Tower's code, so a fresh run takes it")
        pane = None
    if pane:
        if type_text is None:
            from .tabs import send_when_idle as type_text
        _set_decision(home, name, n, status="typing", pane=pane)
        if type_text(pane, decision_message(name, d), timeout=timeout):
            _set_decision(home, name, n, status="sent", sent_at=time.time())
            write_log(home, name, f"decision #{n} typed into its run's tab {pane}")
            return "sent"
    _set_decision(home, name, n, status="queued")
    out = request_run(home, name, why=FOLLOWUP_WHY if followup else None)
    write_log(home, name, f"decision #{n}: " + ("a fresh run is queued with it" if out.get("ok") else
                                                 f"left for the next run ({out.get('error')})"))
    return "queued" if out.get("ok") else "gone"


CODE_FILES = ("cron.py", "mcp_server.py")   # what a run's MCP server loaded once, at its start


def code_time() -> float:
    """When the code a run talks to the Tower with last changed (an update rewrites these files)."""
    here = Path(__file__).parent
    return max((here / f).stat().st_mtime for f in CODE_FILES if (here / f).exists())


def process_started(pid: int) -> float | None:
    """A process's start, as a unix time (from /proc), or None."""
    try:
        ticks = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
        boot = next(float(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def pane_outdated(pane: str, tmux: Tmux = run_tmux) -> bool:
    """A tab whose agent started before the Tower's code last changed: its MCP server still runs the old code (it may
    refuse today's config, or not know a new field), so nothing should be typed into it for the Tower."""
    try:
        pid = int(tmux("display-message", "-p", "-t", pane, "#{pane_pid}").strip())
    except (subprocess.SubprocessError, OSError, ValueError):
        return False
    started = process_started(pid)
    try:
        return started is not None and started < code_time()
    except (OSError, ValueError):
        return False


def work_brief(name: str, st: dict, f: dict, n: int) -> str:
    """The first prompt of a work session: the focuson, what the patrol knows, the actions on offer, and how to end."""
    rep = st.get("report") if isinstance(st.get("report"), dict) else {}
    notes = clean_notes(st.get("notes"))
    lines = [f"[work session #{n} · patrol {name}] The user took this on, to work on with you here:",
             f"  {f.get('what', '')}"]
    if f.get("why"):
        lines.append(f"  Why now: {f['why']}")
    if f.get("url"):
        lines.append(f"  Where: {f['url']}")
    if f.get("by"):
        lines.append(f"  By: {_stamp(_num(f['by']))}")
    for a in f.get("actions") or []:
        if a.get("state") != "open":
            continue
        line = f"  Offered action: {a.get('label')} ({a.get('kind')})"
        if a.get("instruction"):
            line += f" - {a['instruction']}"
        if a.get("url"):
            line += f" - {a['url']}"
        lines.append(line)
        if a.get("draft"):
            lines.append("  Its proposed text:\n" + "\n".join("    " + x for x in a["draft"].splitlines()))
    if rep.get("summary"):
        lines += ["", "The patrol's latest summary:", rep["summary"]]
    if notes:
        lines += ["", "The patrol's handover notes:", notes["text"]]
    lines += ["", "Start now: read what it is about (the thread, the PR, the log), then tell the user in a few lines "
              "where it stands and propose the next step. Do nothing outward (send, merge, deploy, post) without their "
              "go; Slack only as drafts. When it is handled, report it, which takes it off their board: "
              f'cron_jobs(action="report", name={json.dumps(name)}, decision={n}, status="ok", message="<one line: '
              'what was done>", url="<where to see it>", preview="<the text, if you wrote one>", summary="<the '
              'handover for the patrol\'s next run, a few lines: what was done, what is still open or awaited, what to '
              'watch>"). If it cannot be done, report status="fail" with the reason: it goes back on their board.']
    return "\n".join(lines)


def open_work_session(home: Path, name: str, n: int, tmux: Tmux = run_tmux, wait: float = OPENCODE_SESSION_WAIT_S) -> str:
    """Open the tab of a work session (choose with SESSION): a fresh session of the patrol's agent (OpenCode on its web
    page, or Claude; a job gone from jobs.toml gets the Tower's default) in the patrol's folder, selected, with the
    brief as its first prompt. Records its session, pane and window on the decision. Returns how it went."""
    d = find_decision(home, name, n)
    if d is None or d.get("kind") != SESSION or d.get("status") != "pending":
        return "gone"
    st = read_state(home).get(name, {})
    f = next((x for x in live_focusons(st) if x["id"] == d.get("focuson")), None)
    if f is None:
        return "gone"
    job = next((j for j in load_jobs()[0] if j.name == name), None)
    folder = str(Path(job.folder if job and job.folder else "~").expanduser())
    if not Path(folder).is_dir():
        folder = str(Path.home())
    subject = re.sub(r"^(Reply to|Send your reply to|Answer)\s+", "", f.get("what", "").split(":")[0].strip()) or name
    tab = tab_name(subject)   # "◷ Oleksii": in the patrols' group in the bar, one mark only
    if job:
        agent = job.agent
    else:
        from .opencode2 import default_agent
        agent = default_agent() if default_agent() in JOB_AGENTS else "claude"
    prompt = prompt_arg(home, name + '-work', work_brief(name, st, f, n))
    if agent == "opencode":   # OpenCode picks the session id: learnt from the tab once it is up
        session = None
        command = (f"{OPENCODE_WEB}AGENT_TOWER_TITLE={shlex.quote(tab)} agent-tower opencode"
                   f"{opencode_model(job.model if job else None)} --prompt {prompt}")
    else:
        session = str(uuid.uuid4())
        command = f"claude --session-id {session} -n {shlex.quote(tab)} {prompt}"
    try:
        session_name = current_session(tmux)
        anchor = cron_anchor(session_name, tmux)   # beside the other patrol tabs
        where = ("-a", "-t", anchor) if anchor else ("-t", f"={session_name}:")
        out = tmux("new-window", "-P", "-F", "#{window_id}\t#{pane_id}", *where, "-n", tab, "-c", folder).strip()
        window, _, pane = out.partition("\t")
        mark_cron_tab(window, name, tmux)
        tmux("set-option", "-w", "-t", window, "@cron_by_hand", "1")   # the user's: never tidied away
        tmux("send-keys", "-t", pane, "-l", command)
        tmux("send-keys", "-t", pane, "Enter")
    except (subprocess.SubprocessError, OSError) as e:
        _set_decision(home, name, n, status="failed", error=str(e))
        _reopen_after_session(home, name, n, f"the session could not start: {e}")
        return "failed"
    _set_decision(home, name, n, status="sent", session=session, pane=pane, window=window, sent_at=time.time())
    write_log(home, name, f"work session #{n} opened in {window} {pane}")
    if session is None:   # detached already (`agent-tower cron worksession`): waiting here holds up no click
        found = _wait_for_pane_session(pane, tmux, wait)
        if found:
            _set_decision(home, name, n, session=found)
        else:
            write_log(home, name, f"work session #{n}: its OpenCode tab {pane} reported no session within {int(wait)} s")
    return "sent"


def _wait_for_pane_session(pane: str, tmux: Tmux, wait: float, poll: float = 1.0) -> str | None:
    """The OpenCode session a tab reports (its @opencode_session), once it is up; None after `wait` seconds."""
    deadline = time.monotonic() + wait
    while True:
        found = pane_session(pane, tmux)
        if found or time.monotonic() >= deadline:
            return found
        time.sleep(poll)


def _reopen_after_session(home: Path, name: str, n: int, why: str) -> None:
    """A work session ended without evidence: its focuson is the user's again, saying so."""
    with _locked(home / (STATE_FILE + ".lock")):
        state = _state_for_update(home)
        st = state.get(name)
        if not isinstance(st, dict):
            return
        d = next((x for x in st.get("decisions") or [] if x.get("n") == n), None)
        if d is None or d.get("result"):
            return
        d.update(status="done", result={"status": "fail", "message": why, "at": time.time()})
        f = next((x for x in st.get("focusons") or [] if x.get("id") == d.get("focuson")), None)
        if f is not None and f.get("state") == "working" and f.get("working_by") == SESSION:
            f.update(state="open", note=why, worked_in=d.get("session"))
            f.pop("working_by", None)
        _write_state(home, state)


def tidy_work_sessions(home: Path, tmux: Tmux = run_tmux) -> list[str]:
    """Each minute: a work session whose tab is gone without a report puts its focuson back on the board."""
    done = []
    for name, st in read_state(home).items():
        if name.startswith("_") or not isinstance(st, dict):
            continue
        for d in clean_decisions(st.get("decisions")):
            if d.get("kind") != SESSION or d.get("result") or d.get("status") != "sent" or not d.get("pane"):
                continue
            if pane_command(d["pane"], tmux) is None:
                _reopen_after_session(home, name, d["n"], "worked on in a session, not finished")
                write_log(home, name, f"work session #{d['n']}: its tab closed without a report; open again")
                done.append(f"{name}#{d['n']}")
    return done


def _spawn(*args: str) -> None:
    """`agent-tower cron <args>`, detached: the click returns at once, the delivery may wait for the turn to end."""
    try:
        subprocess.Popen([sys.executable, "-c", "import sys; from agent_tower.cli import main; sys.exit(main())",
                          "cron", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        log.exception("could not start cron %s", args[:1])


def scheduler_alive(home: Path, now: float | None = None) -> bool:
    beat = read_state(home).get(HEARTBEAT) or {}
    return _pid_alive(beat.get("pid")) and (now or time.time()) - float(beat.get("at") or 0) < 3 * TICK_S


LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)  (.+?)  (\w+)(.*)$")


def log_entries(home: Path, n: int = 40) -> list[dict]:
    """The newest log lines first: time, job, kind (started, typed, waiting, skipped, failed…), detail."""
    out = []
    for line in reversed(read_log(home, n)):
        m = LOG_LINE.match(line)
        if m:
            out.append({"at": m.group(1), "job": m.group(2), "kind": m.group(3), "detail": m.group(4).strip()})
    return out


def run_status(run: dict) -> str:
    """A run's outcome in one word: its report's status, "failed" when it did not start, else "none" (no report)."""
    rep = clean_report(run.get("report"))
    if rep:
        return rep["status"]
    return "failed" if str(run.get("result") or "").startswith("failed") else "none"


def group_runs(runs: list[dict]) -> list[dict]:
    """Runs (newest first) with consecutive runs of the same status in one group: `status`, `count`, `first` and
    `last` (start times), `message` (the newest report's), `runs` (the group's runs, newest first). Ten "ok · nothing
    new" runs in a row are one line; a run that differs gets a line of its own."""
    groups: list[dict] = []
    for run in runs:
        status = run_status(run)
        if groups and groups[-1]["status"] == status:
            group = groups[-1]
        else:
            rep = clean_report(run.get("report"))
            group = {"status": status, "count": 0, "first": run["at"], "last": run["at"],
                     "message": rep["message"] if rep else str(run.get("result") or ""), "runs": []}
            groups.append(group)
        group["count"] += 1
        group["first"] = min(group["first"], run["at"])
        group["runs"].append(run)
    return groups


def focusons_view(st: dict, now: float) -> list[dict]:
    """The patrol's focusons as Tower control shows them: each with its state as the user sees it (focuson_state),
    new (raised by the latest report with focusons), muted (its mute), shown (open, muted, working, or done within
    DONE_SHOWN_S) and its actions (expired ones marked). Closed ones only when the user dropped them."""
    at = _num(st.get("focusons_at"))
    out = []
    for f in live_focusons(st):
        state = focuson_state(f, now)
        if state == "closed" and f.get("closed_by") != "user":
            continue
        view = {k: v for k, v in f.items() if k != "actions"}
        view.update(state=state, actions=[action_view(a, now) for a in f.get("actions") or []],
                    new=state == "open" and bool(at) and _num(f.get("raised_at")) == at,
                    muted=f.get("mute") if state == "muted" else None,
                    shown=state in ("open", "muted", "working") or (state == "done" and now - _num(f.get("done_at"))
                                                                    < DONE_SHOWN_S))
        out.append(view)
    order = {"open": 0, "working": 1, "done": 2, "muted": 3, "closed": 4}
    return sorted(out, key=lambda f: (order[f["state"]], _num(f.get("by")) or float("inf")))


def listing(home: Path, tmux: Tmux = run_tmux, now: float | None = None, path: Path | None = None,
            db_path: Path | None = None) -> dict:
    """Jobs with their state, for `agent-tower cron list` and the browser bar's cron list. `window` is the tmux
    window of the job's last run while that tab is open, `working` why it counts as still working."""
    now = now or time.time()
    jobs, problems = load_jobs(path)
    state = read_state(home)
    out = []
    for job in jobs:
        st = state.get(job.name, {})
        item = describe(job, datetime.fromtimestamp(now), st)
        item["working"] = still_working(st, tmux, now)
        item["window"] = None
        if st.get("pane") and pane_command(st["pane"], tmux) is not None:
            try:
                item["window"] = tmux("display-message", "-p", "-t", st["pane"], "#{window_id}").strip() or None
            except (subprocess.SubprocessError, OSError):
                pass
        item["queued"] = bool(st.get("run_requested"))
        mutes = active_mutes(st, now)
        item["mutes"] = mutes
        item["muted"] = mutes.get(JOB_MUTE)
        item["focusons"] = focusons_view(st, now)
        item["job_actions"] = [action_view(a, now) for a in st.get("job_actions") or [] if isinstance(a, dict)]
        item["open_actions"] = len(open_choices(st, now))
        item["waiting"] = sum(1 for f in item["focusons"] if f["state"] == "open")   # the badges count these
        item["runs"] = [{**run, "report": clean_report(run.get("report"), now)}
                        for run in reversed(clean_runs(st.get("runs")))]
        item["run_groups"] = group_runs(item["runs"])
        item["when_text"] = when_text(job.schedule)
        if job.session:
            record = find_session(db_path, job.session) if db_path else None
            item["session_title"] = (record or {}).get("title")
        out.append(item)
    # Jobs that need a look: a run failed in the last day, or the latest report is warn or fail (until an ok one).
    # A muted job counts in neither.
    failed = sum(1 for item in out if not item["muted"] and ((str(item.get("result", "")).startswith("failed")
                 and now - float(item.get("last_run") or 0) < 24 * 3600) or report_alert(item)))
    return {"file": str(path or jobs_path()), "jobs": out, "problems": problems, "failed": failed,
            "open_actions": sum(item["open_actions"] for item in out if not item["muted"]),
            "waiting": sum(item["waiting"] for item in out if not item["muted"]),
            "scheduler": scheduler_alive(home, now), "zone": time.strftime("%Z"), "log": log_entries(home, 300)}


PEEK_LINES = 80      # screen lines (with scrollback) a peek shows
PEEK_TURNS = 8       # transcript turns a peek shows when the tab is closed
PEEK_CLIP = 2000


def session_of_pane(db_path: Path | None, pane: str | None, since: float = 0) -> dict | None:
    """The newest top-level session the Tower saw in `pane` that started after `since` (a job's last run)."""
    if not db_path or not pane or not Path(db_path).exists():
        return None
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT session_id, transcript_path FROM agents WHERE tmux_pane=? AND kind='session'"
                               " AND parent_key IS NULL AND last_activity_at >= ? ORDER BY started_at DESC LIMIT 1",
                               (pane, since - 120)).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def transcript_file(session_id: str | None, known: str | None = None) -> Path | None:
    if known and Path(known).is_file():
        return Path(known)
    if not session_id:
        return None
    for projects in [Path.home() / ".claude/projects", *Path.home().glob(".claude-*/projects")]:
        for path in projects.glob(f"*/{session_id}.jsonl"):
            return path
    return None


def last_turns(path: Path, n: int = PEEK_TURNS) -> list[dict]:
    """The last `n` prompts and answers of a Claude transcript: role (user, assistant), text, time. Tool calls show
    as "⚙ <tool>"; tool results and meta lines are left out."""
    turns: list[dict] = []
    try:
        with path.open() as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                role = entry.get("type")
                if role not in ("user", "assistant") or entry.get("isMeta") or entry.get("isSidechain"):
                    continue
                content = (entry.get("message") or {}).get("content")
                if isinstance(content, str):
                    parts = [content]
                elif isinstance(content, list):
                    parts = [b.get("text", "") if b.get("type") == "text" else f"⚙ {b.get('name', 'tool')}"
                             for b in content if isinstance(b, dict) and b.get("type") in ("text", "tool_use")]
                else:
                    parts = []
                text = "\n".join(p for p in parts if p and p.strip()).strip()
                if not text or text.startswith("<command-") or text.startswith("<local-command"):
                    continue
                if turns and turns[-1]["role"] == role:   # one assistant turn is many entries: join them
                    turns[-1]["text"] = (turns[-1]["text"] + "\n" + text)[-PEEK_CLIP:]
                    turns[-1]["at"] = entry.get("timestamp") or turns[-1]["at"]
                    continue
                turns.append({"role": role, "text": text[-PEEK_CLIP:], "at": entry.get("timestamp")})
                turns = turns[-n:]
    except OSError:
        return []
    return turns


def peek(home: Path, name: str, tmux: Tmux = run_tmux, db_path: Path | None = None, path: Path | None = None,
         lines: int = PEEK_LINES) -> dict:
    """What a job's session shows, read-only, for Tower control's Peek: its tab's screen (the last `lines` lines with
    scrollback) while that tab is open, else the last turns of the session's transcript."""
    job = next((j for j in load_jobs(path)[0] if j.name == name), None)
    if job is None:
        return {"ok": False, "error": f"no valid job named {name!r}"}
    st = read_state(home).get(name, {})
    record = find_session(db_path, job.session) if job.session and db_path else None
    pane = open_pane_of(record, tmux) if record else None
    pane = pane or st.get("pane")
    if pane and pane_command(pane, tmux) in AGENTS:
        try:
            screen = tmux("capture-pane", "-p", "-J", "-t", pane, "-S", f"-{int(lines)}")
        except (subprocess.SubprocessError, OSError):
            screen = None
        if screen is not None:
            out = screen.rstrip("\n").splitlines()[-int(lines):]
            return {"ok": True, "job": name, "source": "screen", "pane": pane, "text": "\n".join(out)}
    found = None if job.session else session_of_pane(db_path, st.get("pane"), float(st.get("last_run") or 0))
    session_id = job.session or (found or {}).get("session_id")
    transcript = transcript_file(session_id, (found or {}).get("transcript_path"))
    if not transcript:
        return {"ok": True, "job": name, "source": "none", "session": session_id,
                "text": "No open tab and no transcript of its last run on this machine yet."}
    return {"ok": True, "job": name, "source": "transcript", "session": session_id, "turns": last_turns(transcript)}


def scheduler_loop(cfg, stop: threading.Event | None = None, draw: Callable[[bool], None] | None = None) -> None:
    """Hold the tower's scheduler lock when free and tick every TICK_S. Never raises."""
    runner = Runner(cfg.home, cfg.db)
    scheduler = Scheduler(runner)
    lock = None
    stop = stop or threading.Event()
    while not stop.is_set():
        try:
            if lock is None:
                lock = acquire_lock(cfg.home)
                if lock is not None:
                    log.info("cron: scheduler started (pid %d)", os.getpid())
            if lock is not None:
                scheduler.tick()
            if draw:
                draw(lock is not None)
        except Exception:   # noqa: BLE001  one bad tick must not stop the scheduler
            log.exception("cron tick failed")
        stop.wait(TICK_S - time.time() % TICK_S + 0.5)


def start_background(cfg) -> threading.Thread | None:
    """The home pane runs the scheduler in a thread when there are jobs (or once some are added)."""
    if not os.environ.get("TMUX"):
        return None   # job tabs need a tmux session to open in
    thread = threading.Thread(target=scheduler_loop, args=(cfg,), name="cron", daemon=True)
    thread.start()
    return thread


def loop(cfg) -> int:
    """`agent-tower cron`: the scheduler alone, with a status view (for towers without a home pane)."""
    def draw(scheduling):
        if sys.stdout.isatty():
            width = os.get_terminal_size().columns
            sys.stdout.write("\x1b[H\x1b[2J" + render(cfg.home, run_tmux, scheduling, width=width))
            sys.stdout.flush()
    try:
        scheduler_loop(cfg, draw=draw)
    except KeyboardInterrupt:
        pass
    return 0


def cli(cfg, args) -> int:
    """`agent-tower cron [list|add|rm|pause|unpause|run|queue|peek|notes]`."""
    action = args.action
    if action is None:
        return loop(cfg)
    if action == "list":
        print(json.dumps(listing(cfg.home, db_path=cfg.db), indent=1, ensure_ascii=False))
        return 0
    if action == "peek":
        out = peek(cfg.home, args.name or "", db_path=cfg.db)
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0 if out["ok"] else 1
    if action == "next":
        out = preview(args.name or "")
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out["ok"] else 1
    if action == "add":
        if not (args.name and args.when and args.prompt):
            print("agent-tower cron add NAME --when '<cron>' --prompt '…' [--folder DIR | --session ID]",
                  file=sys.stderr)
            return 2
        out = add_job(args.name, args.when, args.prompt, mode=args.mode, folder=args.folder, session=args.session,
                      paused=args.paused, model=args.model, agent=getattr(args, "agent", None))
    elif action == "save":
        try:
            out = save_job(json.loads(sys.stdin.read()), home=cfg.home)
        except ValueError as e:
            out = {"ok": False, "error": f"not JSON: {e}"}
    elif action == "rm":
        out = remove_job(args.name or "", home=cfg.home)
    elif action in ("pause", "unpause"):
        out = pause_job(args.name or "", action == "pause")
    elif action == "notes":
        if not any(j.name == args.name for j in load_jobs()[0]):
            out = {"ok": False, "error": f"no valid job named {args.name!r}"}
        elif sys.stdin.isatty():
            notes = clean_notes(read_state(cfg.home).get(args.name or "", {}).get("notes"))
            print((notes or {}).get("text", ""))
            return 0
        else:
            out = {"ok": True, "notes": set_notes(cfg.home, args.name, sys.stdin.read())}
    elif action == "queue":
        out = request_run(cfg.home, args.name or "")
    elif action == "report":
        out = report(cfg.home, args.name or "", args.status or "", args.message or "", notes=args.notes,
                     summary=args.summary, actions=args.actions, digest=args.digest, url=args.url,
                     items=args.items, focusons=args.focusons, preview=args.preview, decision=args.extra)
    elif action == "choose":   # a click in Tower control: {"run": report at, "action": id, "text", "confirm"} on stdin
        try:
            click = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            click = None
        if not isinstance(click, dict):
            out = {"ok": False, "text": "not a click"}
        else:
            out = choose(cfg.home, args.name or "", click.get("focuson", click.get("item")), str(click.get("action") or ""),
                         text=click.get("text"), confirm=click.get("confirm") is True, draft=click.get("draft"))
    elif action == "nudge":   # "Shorter", "Say no", … on a draft in Tower control: {"run", "action", "text"} on stdin
        try:
            click = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            click = None
        out = nudge(cfg.home, args.name or "", click.get("focuson", click.get("item")), str(click.get("action") or ""),
                    click.get("text")) \
            if isinstance(click, dict) else {"ok": False, "text": "not a nudge"}
    elif action == "redraft":   # the run's new drafts: --actions '[{"id": "a1", "draft": "…"}]'
        out = set_drafts(cfg.home, args.name or "", args.actions)
    elif action == "mute":   # 🔕 in Tower control: {"key" (none: the job), "minutes" (0: unmute), "change"} on stdin
        try:
            m = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            m = None
        out = mute(cfg.home, args.name or "", m.get("key"), m.get("minutes"), m.get("change") is True) \
            if isinstance(m, dict) else {"ok": False, "error": "not a mute"}
    elif action == "followup":   # "Follow up…" in Tower control: {"text"} on stdin
        try:
            ask = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            ask = None
        out = follow_up(cfg.home, args.name or "", ask.get("text")) if isinstance(ask, dict) else \
            {"ok": False, "text": "not a follow-up"}
    elif action in ("deliver", "decision", "worksession"):
        try:
            n = int(args.extra or "")
        except ValueError:
            print(f"agent-tower cron {action} NAME N", file=sys.stderr)
            return 2
        if action == "deliver":   # detached, from choose()
            print(deliver(cfg.home, cfg.db, args.name or "", n))
            return 0
        if action == "worksession":   # detached, from choose() with "Work on it"
            print(open_work_session(cfg.home, args.name or "", n))
            return 0
        d = find_decision(cfg.home, args.name or "", n)
        if d is None:
            out = {"ok": False, "error": f"no decision #{n} of job {args.name!r}"}
        else:
            print(decision_message(args.name, d, full=True))
            if d.get("summary"):
                print(f"\nThe run it came from had found:\n{d['summary']}")
            return 0
    elif action == "run":
        job = next((j for j in load_jobs()[0] if j.name == args.name), None)
        if job is None:
            out = {"ok": False, "error": f"no valid job named {args.name!r} (agent-tower cron list)"}
        elif not os.environ.get("TMUX"):
            out = {"ok": False, "error": "run it inside the tower's tmux (or use: agent-tower cron queue NAME)"}
        else:
            if job.mode == "resume":
                print("waiting until the session is idle, if its tab is open…", file=sys.stderr)
            out = {"ok": True, "result": Runner(cfg.home, cfg.db, background=False).run(job, why="by hand")}
    else:
        out = {"ok": False, "error": f"unknown action {action}"}
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0 if out.get("ok") else 1
