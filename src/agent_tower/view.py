"""Read model for the dashboard: load agents and derive display status.

Display status combines observed state, liveness and explicit blockers:
  completed  session ended (SessionEnd / SubagentStop) — never inferred from silence
  dead       pid known, process gone, no SessionEnd   (terminated unexpectedly)
  blocked    agent reported an unresolved blocker
  waiting    agent is waiting on a permission prompt / input dialog
  stale      claims to be working but no events for > stale_after_s
  working    tool/prompt activity
  idle       turn finished, waiting for the user
  starting   session registered, no prompt yet
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sqlite3
import time
from dataclasses import dataclass, field

from . import codex_panes
from .config import Config

STATUS_STYLE = {
    "working": ("●", "bold green"),
    "waiting": ("◆", "bold yellow"),
    "blocked": ("!", "bold red"),
    "stale": ("!", "bold magenta"),
    "dead": ("×", "bold red"),
    "idle": ("○", "cyan"),
    "background": ("◐", "green"),
    "starting": ("◌", "blue"),
    "completed": ("✓", "dim green"),
    "failed": ("×", "red"),
    "unknown": ("?", "dim"),
}

FILTERS = ["all", "needs-you", "active", "attention", "working", "background", "waiting", "blocked", "stale", "idle", "completed"]
SORTS = ["activity", "started", "project"]


@dataclass
class AgentView:
    row: dict
    status: str
    age: float
    quiet: bool
    alive: bool | None
    objective: str | None
    original_objective: str | None
    open_blockers: list[dict] = field(default_factory=list)
    children: list["AgentView"] = field(default_factory=list)
    running_children: int = 0
    signals: list = field(default_factory=list)
    background: list = field(default_factory=list)   # verified-running background tasks
    # oldest tool call of the current turn still running: {"tool", "detail", "since"} (None if none)
    in_tool: dict | None = None
    # seconds since the agent's last report, set only when that report is out of date
    # (older than report_stale_after_s and tool calls finished since)
    report_stale_s: float | None = None
    codex_name: str | None = None

    @property
    def key(self) -> str:
        return self.row["key"]

    @property
    def is_active(self) -> bool:
        return self.status not in ("completed", "dead", "failed")

    @property
    def needs_user(self) -> bool:
        """Top-level session that can't go on without the user: a permission prompt or question is open,
        it is blocked, or its turn ended and it said what it needs (waiting_for). Background work
        keeps it off the list, since it is still busy."""
        if self.row["kind"] != "session" or not self.is_active:
            return False
        if self.status in ("waiting", "blocked"):
            return True
        return self.status == "idle" and bool(self.row["waiting_for"]) and not self.background


def pid_alive(pid: int | None) -> bool | None:
    if not pid:
        return None
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip() in {"claude", "codex", "opencode", "opencode.exe"}
    except OSError:
        return False


def child_shells(pid: int | None) -> int | None:
    """Number of live shell processes directly under the session's claude process (None if unknown)."""
    if not pid:
        return None
    n = 0
    try:
        for tid in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{tid}/children") as f:
                for c in f.read().split():
                    try:
                        with open(f"/proc/{c}/comm") as g:
                            if g.read().strip() in ("bash", "sh", "zsh"):
                                n += 1
                    except OSError:
                        pass
    except OSError:
        return None
    return n


def pty_commands(proc: str = "/proc") -> list[list[str]] | None:
    """argv of every live process directly under an opencode-pty daemon (OpenCode's shells); None without /proc.
    Read at most once a second: a refresh asks for every idle OpenCode session."""
    now = time.monotonic()
    if proc == "/proc" and _PTY_CACHE[0] > now - 1:
        return _PTY_CACHE[1]
    out: list[list[str]] | None = []
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        out = None
        pids = []
    for p in pids:
        try:
            with open(f"{proc}/{p}/comm") as f:
                if f.read().strip() != "opencode-pty":
                    continue
            for tid in os.listdir(f"{proc}/{p}/task"):
                with open(f"{proc}/{p}/task/{tid}/children") as f:
                    for c in f.read().split():
                        try:
                            with open(f"{proc}/{c}/cmdline", "rb") as g:
                                argv = [a.decode(errors="replace") for a in g.read().split(b"\0") if a]
                        except OSError:
                            continue
                        if argv:
                            out.append(argv)
        except OSError:
            continue
    if proc == "/proc":
        _PTY_CACHE[:] = [now, out]
    return out


_PTY_CACHE: list = [float("-inf"), None]
SHELLS = ("bash", "sh", "zsh")


SEPARATORS = {"&&", "||", ";", "&", "|", ";;", "(", ")"}
WRAPPERS = {"exec", "nohup", "command", "builtin", "env", "nice", "setsid", "stdbuf", "ionice"}


def _words(command: str) -> list[str]:
    """The words of what runs after bash execs the command's last simple command (`cd x && nohup make` runs `make`),
    or [] when bash does not exec it: the last command is a pipeline stage, has a redirection, or runs with `&`.
    Those stay `bash -c <command>`, which _shell_alive matches exactly."""
    lex = shlex.shlex(command.replace("\n", " ;\n"), posix=True, punctuation_chars=";&|<>()")
    lex.whitespace_split, lex.commenters = True, "#"
    try:
        tokens = list(lex)
    except ValueError:
        return []
    while tokens and tokens[-1] == ";":
        tokens.pop()
    last, before = [], None
    for t in tokens:
        if t in SEPARATORS:
            last, before = [], t
        else:
            last.append(t)
    if not last or before == "|" or any(set(t) <= set("<>&") and ("<" in t or ">" in t) for t in last):
        return []
    while last and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", last[0]) or last[0] in WRAPPERS):
        word = last.pop(0)
        if word == "nice" and last[:1] == ["-n"]:
            last = last[2:]
        while word in ("env", "nice", "stdbuf", "ionice", "setsid") and last and last[0].startswith("-"):
            last.pop(0)
    return last


def _shell_alive(task: dict, running: list[list[str]]) -> bool:
    """A shell OpenCode listed still runs: a pty process is `bash -c <the command>`, or is the command itself after
    bash exec'd it (`python3 -m foo`; a script run by its shebang's interpreter; npm, which renames itself to one
    string). Whole commands and whole words only: a substring match made `ls` match `/bin/false`."""
    command = (task.get("command") or "").strip()
    if not command:
        return True   # nothing to match on: trust OpenCode's list, as for subagents
    base = lambda a: [os.path.basename(a[0]), *a[1:]] if a else []
    words = _words(command)
    for argv in running:
        if len(argv) >= 3 and os.path.basename(argv[0]) in SHELLS and argv[1] == "-c" and argv[2].strip() == command:
            return True
        if not words:
            continue
        if base(argv) == base(words) or " ".join(argv) == " ".join(words):
            return True
        if "/" in words[0] and len(argv) > 1 and argv[1:] == words:   # ./x.py or /tmp/x.sh through its shebang
            return True
    return False


# How a background subagent is listed in background_tasks: Claude Code says "subagent"; "agent" is kept as well.
AGENT_TASK_TYPES = ("agent", "subagent")


def verified_background(r: dict) -> list[dict]:
    """Background tasks listed at the last turn end that are plausibly still running.
    Shell/monitor tasks are capped by the live shells under the claude process; agents are trusted."""
    if not r.get("background") or r.get("ended_at"):
        return []
    try:
        tasks = json.loads(r["background"])
    except Exception:
        return []
    procs = [t for t in tasks if t.get("type") not in AGENT_TASK_TYPES]
    agents = [t for t in tasks if t.get("type") in AGENT_TASK_TYPES]
    if str(r.get("session_id") or "").startswith("ses_"):
        # OpenCode: its shells run under an opencode-pty daemon, not under the session's process, so counting that
        # process's children found none and a running watcher showed as finished. Match each shell's command instead.
        running = pty_commands()
        return [t for t in procs if running is None or _shell_alive(t, running)] + agents
    live = child_shells(r.get("pid"))
    if live is not None:
        procs = procs[:live]
    return procs + agents


# Tools that block on the user: while one is open the session is waiting on you, not working.
USER_INPUT_TOOLS = ("AskUserQuestion", "ExitPlanMode")


def open_tool(conn: sqlite3.Connection, key: str) -> dict | None:
    """Oldest tool call of the current turn with a PreToolUse but no PostToolUse(Failure) yet.

    The turn starts at the agent's last Stop or real user prompt, so calls left open by an
    interrupt (Esc) in an earlier turn don't count."""
    tools = open_tools(conn, key, limit=1)
    return tools[0] if tools else None


def open_tools(conn: sqlite3.Connection, key: str, limit: int = 50) -> list[dict]:
    """Tool calls of the current turn still running, oldest first (see open_tool)."""
    from .store import SYNTHETIC_PROMPT_PREFIXES
    boundary = 0.0
    for e in conn.execute("SELECT event_type, summary, ts FROM events WHERE agent_key=? AND event_type IN"
                          " ('Stop', 'UserPromptSubmit') ORDER BY id DESC LIMIT 20", (key,)):
        if e["event_type"] == "Stop" or not (e["summary"] or "")[len("prompt: "):].lstrip().startswith(
                SYNTHETIC_PROMPT_PREFIXES):
            boundary = e["ts"]
            break
    out = []
    for e in conn.execute(
            "SELECT ts, summary FROM events p WHERE p.agent_key=? AND p.event_type='PreToolUse' AND p.ts>=?"
            " AND p.tool_use_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM events q WHERE q.tool_use_id=p.tool_use_id"
            " AND q.event_type IN ('PostToolUse', 'PostToolUseFailure')) ORDER BY p.ts LIMIT ?",
            (key, boundary, limit)):
        tool, _, detail = (e["summary"] or "").partition(": ")
        out.append({"tool": tool, "detail": detail or None, "since": e["ts"]})
    return out


def report_stale_for(a: dict, now: float, cfg: Config) -> float | None:
    """Age of the agent's last report if it is out of date, else None.

    Out of date = older than report_stale_after_s *and* the agent finished tool calls afterwards,
    so a report made just before one long tool call is not flagged."""
    rep = a.get("last_report_at")
    if not rep or a.get("ended_at"):
        return None
    if now - rep > cfg.report_stale_after_s and (a.get("last_tool_ok_at") or 0) > rep + 60:
        return now - rep
    return None


def derive_status(a: dict, has_blocker: bool, alive: bool | None, now: float, cfg: Config,
                  in_tool: dict | None = None) -> tuple[str, bool]:
    age = now - (a["last_activity_at"] or a["started_at"])
    if a["ended_at"]:
        return ("failed" if a["status"] == "failed" else "completed"), False
    if a["kind"] == "session" and alive is False:
        return "dead", False
    if a["kind"] == "subagent" and alive is False:
        return "dead", False
    if has_blocker or a["reported_status"] == "blocked":
        return "blocked", False
    st = a["status"] or "unknown"
    if st == "waiting":
        return "waiting", False
    if st == "working" and in_tool:
        if in_tool["tool"] in USER_INPUT_TOOLS:
            return "waiting", False
        if now - in_tool["since"] <= cfg.in_tool_max_s:
            return "working", False   # one long tool call: no events while it runs, but it is busy
    if st in ("working", "starting") and age > cfg.stale_after_s:
        return ("stale" if st == "working" else "idle"), False
    quiet = st == "working" and age > cfg.quiet_after_s
    return st, quiet


def human_age(s: float) -> str:
    s = max(0, int(s))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h{(s % 3600) // 60:02d}"
    return f"{s // 86400}d"


def load(conn: sqlite3.Connection, cfg: Config, now: float | None = None,
         with_signals: bool = True) -> list[AgentView]:
    """All agents as a forest (top-level sessions with nested children)."""
    now = now or time.time()
    rows = [dict(r) for r in conn.execute("SELECT * FROM agents")]
    parents = {r["parent_key"] for r in rows if r["parent_key"]}
    # ended without ever doing anything (e.g. `claude mcp get` spawned by doctor): noise
    rows = [r for r in rows if not (r["ended_at"] and r["kind"] == "session" and not r["first_prompt"]
                                    and not r["tool_calls"] and not r["last_report_at"]
                                    and r["key"] not in parents)]
    codex_names = codex_panes.thread_names(r["session_id"] for r in rows if r["kind"] == "session")
    objs = {r["agent_key"]: dict(r) for r in conn.execute("SELECT * FROM objectives")}
    blockers: dict[str, list[dict]] = {}
    for b in conn.execute("SELECT * FROM blockers WHERE resolved_at IS NULL"):
        blockers.setdefault(b["agent_key"], []).append(dict(b))
    session_alive: dict[str, bool | None] = {}
    for r in rows:
        if r["kind"] == "session":
            session_alive[r["key"]] = pid_alive(r["pid"])
    views: dict[str, AgentView] = {}
    for r in rows:
        alive = session_alive.get(r["key"]) if r["kind"] == "session" else session_alive.get(r["parent_key"] or "")
        in_tool = None
        if r["status"] == "working" and not r["ended_at"]:
            try:
                in_tool = open_tool(conn, r["key"])
            except Exception:   # a display hint must never break the dashboard
                in_tool = None
        st, quiet = derive_status(r, bool(blockers.get(r["key"])), alive, now, cfg, in_tool)
        if st == "waiting" and in_tool and in_tool["tool"] in USER_INPUT_TOOLS and not r.get("observed_wait"):
            r["observed_wait"] = f"input: {in_tool['tool']}"
        if r["kind"] == "session":
            bg = verified_background(r) if st == "idle" else []
        else:
            bg = json.loads(r["background"]) if st == "background" and r.get("background") else []
        if bg:
            st = "background"   # turn ended, but work it started is still running and will wake it
        o = objs.get(r["key"])
        views[r["key"]] = AgentView(
            row=r, status=st, age=now - (r["last_activity_at"] or r["started_at"]), quiet=quiet, alive=alive,
            objective=o["current"] if o else None, original_objective=o["original"] if o else None,
            open_blockers=blockers.get(r["key"], []), background=bg,
            in_tool=in_tool if st in ("working", "waiting") else None,
            codex_name=codex_names.get(r["session_id"]) if r["kind"] == "session" else None,
            report_stale_s=report_stale_for(r, now, cfg) if st not in ("completed", "dead", "failed") else None)
    roots: list[AgentView] = []

    def in_cycle(k: str) -> bool:
        seen, cur = set(), k
        while cur and cur in views:
            if cur in seen:
                return True
            seen.add(cur)
            cur = views[cur].row["parent_key"]
        return False

    for v in views.values():
        pk = v.row["parent_key"]
        if pk and pk in views and pk != v.key and not in_cycle(v.key):
            views[pk].children.append(v)
        else:
            roots.append(v)
    for v in views.values():
        v.children.sort(key=lambda c: c.row["started_at"])
        v.running_children = sum(1 for c in v.children if c.is_active)
        if v.status in ("starting", "unknown") and any(c.status == "working" for c in v.children):
            v.status = "working"  # e.g. session predates install; its subagents prove it is busy
        elif v.status == "idle" and any(c.status in ("working", "background") for c in v.children):
            v.status = "background"  # its subagents are still working and will wake it
    if with_signals:
        from . import signals
        for v in views.values():
            parent = views.get(v.row["parent_key"] or "")
            try:
                v.signals = signals.compute(conn, v, parent, now, cfg)
            except Exception:  # a heuristic must never break the dashboard
                v.signals = []
    return roots


def counts(roots: list[AgentView]) -> dict[str, int]:
    c = {k: 0 for k in STATUS_STYLE}
    c["active"] = 0
    c["attention"] = 0
    c["needs_user"] = 0

    def walk(vs):
        for v in vs:
            c[v.status] = c.get(v.status, 0) + 1
            if v.is_active:
                c["active"] += 1
            if v.needs_user:
                c["needs_user"] += 1
            if any(s.level in ("alert", "warn") for s in v.signals):
                c["attention"] += 1
            walk(v.children)
    walk(roots)
    return c


def matches(v: AgentView, flt: str) -> bool:
    if flt == "all":
        return True
    if flt == "active":
        return v.is_active
    if flt == "needs-you":
        return v.needs_user
    if flt == "attention":
        return v.status in ("blocked", "waiting", "stale", "dead") or any(
            s.level in ("alert", "warn") for s in v.signals)
    if flt == "working":
        return v.status in ("working", "background")   # busy, whether in a turn or in background work
    if flt == "completed":
        return v.status in ("completed", "dead", "failed")
    return v.status == flt


def sort_key(sort: str):
    """Sessions that need the user always come first, then the chosen order."""
    if sort == "started":
        return lambda v: (not v.needs_user, -v.row["started_at"])
    if sort == "project":
        return lambda v: (not v.needs_user, v.row["project_path"] or "", -v.row["last_activity_at"])
    return lambda v: (not v.needs_user, -v.row["last_activity_at"])


GENERIC_WINDOW_NAMES = {"bash", "zsh", "sh", "claude", "codex", "python", "python3", "node", "tmux", "", "uv"}
_tmux_cache: tuple[float, dict[str, str]] = (0.0, {})


def tmux_window_names(max_age_s: float = 5.0) -> dict[str, str]:
    """pane id -> window name for every tmux pane (cached; empty if tmux isn't running)."""
    global _tmux_cache
    if time.time() - _tmux_cache[0] < max_age_s:
        return _tmux_cache[1]
    names: dict[str, str] = {}
    try:
        import subprocess
        out = subprocess.run(["tmux", "list-panes", "-a", "-F", "#{pane_id}\t#{window_name}"],
                             capture_output=True, text=True, timeout=1).stdout
        for line in out.splitlines():
            pane, _, name = line.partition("\t")
            names[pane] = name
    except Exception:
        pass
    _tmux_cache = (time.time(), names)
    return names


def agent_name(v: AgentView) -> str:
    r = v.row
    if r["kind"] == "subagent":
        return f"{r['agent_type'] or 'subagent'}"
    if v.codex_name:
        return v.codex_name
    win = tmux_window_names().get(r.get("tmux_pane") or "") if not r.get("ended_at") else None
    if win and win.strip().lower() not in GENERIC_WINDOW_NAMES:
        return win   # what the user calls it
    if r["title"]:
        return r["title"]
    prompt = r.get("first_prompt") or r.get("last_prompt")
    if prompt:
        return " ".join(prompt.split())[:40]
    return r["session_id"][:8]


def project_label(r: dict) -> str:
    p = r["project_path"] or ""
    home = os.path.expanduser("~")
    if p.startswith(home):
        p = "~" + p[len(home):]
    base = p.rstrip("/").split("/")[-1] or p
    return base + (f" @{r['git_branch']}" if r.get("git_branch") else "")
