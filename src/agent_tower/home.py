"""`agent-tower` (no arguments): the home pane in the tower tab.

The browser tabs carry each session's state, so the tower tab shows the workspace:

  header      seed and tower version, one line;  sign-ins on one line
  NEEDS YOU   open prompts and unread finished turns across tabs (the hooks' notifications)
  SKILLS      skills changed in the last 14 days: + new, ~ changed, × removed
  CHANGES     seed commits (guide, memory, handover), tower updates, local memory edits not in the seed
              both sections name each row's source: seed (the team seed), tower, local, or the repo it lives in
  REPOS       the workspace's git checkouts: branch, uncommitted files, ahead/behind
  NO TAB      live or dead sessions that have no tab, to resume from the bar

Lines newer than the last time you had this tab open are marked ●. `agent-tower system` has the full System view
and `agent-tower ui` (or d here) the old session dashboard.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import subscriptions, sysinfo

DAYS = 14
REFRESH_S = 30
NETWORK_EVERY_S = 600   # sign-in and release checks go over the network: not on every refresh

BOLD, DIM, YELLOW, RED, GREEN, RESET = "\x1b[1m", "\x1b[2m", "\x1b[33m", "\x1b[31m", "\x1b[32m", "\x1b[0m"


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _git(folder: Path, *args: str) -> str:
    return sysinfo._out("git", "-C", str(folder), *args) or ""


def _log(folder: Path, since_days: int, *paths: str) -> list[dict]:
    """Commits in the last `since_days`: ts, subject and [(status, path)], newest first."""
    out = _git(folder, "log", f"--since={since_days} days ago", "--format=@@commit %ct %s", "--name-status",
               "--", *paths)
    commits = []
    for block in out.split("@@commit ")[1:]:   # not \x1e: str.strip() eats it as whitespace
        head, _, rest = block.partition("\n")
        ts, _, subject = head.partition(" ")
        files = []
        for line in rest.splitlines():
            status, *paths = line.split("\t")
            if status[:1] == "R" and len(paths) == 2:    # a rename: the old path is gone, the new one is added
                files += [("D", paths[0]), ("A", paths[1])]
            elif paths:
                files.append((status, paths[-1]))
        commits.append({"ts": float(ts), "subject": subject.strip(), "files": files})
    return commits


# ------------------------------------------------------------------ sections ----

def header(p: sysinfo.Paths, now: float, network: bool) -> list[str]:
    seeds = [r for r in sysinfo.seed_rows(p) if r.level != "info"]   # not "(none)", nor old seeds left behind
    code = sysinfo.code_rows(p, now, check_release=network)
    update = next((r for r in code if r.item.startswith("update ")), None)
    rc = sysinfo.running_code(p)
    follows = sysinfo.followed(p)
    tower = (rc["ref"] or "unknown") + (f" {DIM}(follows {follows}){RESET}" if follows and follows != rc["ref"] else "")
    seed = " · ".join((YELLOW + "! " if s.level == "warn" else "") + f"{s.item.split('/')[-1]}@{s.detail}"
                      + (RESET if s.level == "warn" else "") for s in seeds) or "no seed"
    line = f"{BOLD}WORKSPACE{RESET}  seed {seed}  {DIM}│{RESET}  tower {tower}"
    if update:
        line += f"  {YELLOW}{update.item.removeprefix('update ')} out: {update.detail}{RESET}"
    access = sysinfo.access_rows(p, now, check=network)
    signs = "   ".join(f"{a.item} {GREEN + '✓' if a.level == 'ok' else RED + '×'}{RESET} {DIM}{a.detail}{RESET}"
                       for a in access)
    return [line, f"{BOLD}SIGN-INS{RESET}   {signs or DIM + 'not checked yet' + RESET}"]


_PANES: tuple[float, frozenset | None] = (0.0, None)


def live_panes() -> frozenset | None:
    """Every tmux pane that exists, from one `tmux list-panes -a` (kept for a second), or None without tmux. Tower
    control asks about ~100 sessions at once, and one tmux call per session took a third of a second."""
    global _PANES
    if time.monotonic() - _PANES[0] > 1:
        from . import push
        out = push._tmux("list-panes", "-a", "-F", "#{pane_id}")
        _PANES = (time.monotonic(), frozenset(out.split()) if out else None)
    return _PANES[1]


def open_tab(conn, key: str) -> dict | None:
    """The session's tab while it is open: the session has not ended, its pane still exists, and no later session
    took that pane over (tmux reuses pane ids). None for a closed tab."""
    from . import push
    row = conn.execute("SELECT tmux_pane, started_at, ended_at FROM agents WHERE key=?", (key,)).fetchone()
    if not row or not row["tmux_pane"] or row["ended_at"]:
        return None
    panes = live_panes()
    if panes is not None and row["tmux_pane"] not in panes:
        return None   # its pane is gone: no need to ask tmux about it
    newer = conn.execute("SELECT 1 FROM agents WHERE tmux_pane=? AND key<>? AND started_at>? LIMIT 1",
                         (row["tmux_pane"], key, row["started_at"] or 0)).fetchone()
    if newer:
        return None
    tab = push.tab_of(conn, key)
    return tab if tab.get("window") else None


CLOCKS = ("◷", "⏰")   # cron.CLOCKS: the name of every tab a patrol opens starts with one
# How the prompt of a patrol's run (cron.fresh_prompt, cron.remote_marker in front of it when a chat bot wrote the
# patrol) and of a work session on a focuson (cron.work_brief) starts
PATROL_PROMPTS = ("(Scheduled run of cron job", "[work session #", "[patrol written by ")


def needs_you(conn) -> list[dict]:
    """Open prompts and unread finished turns of sessions whose tab is still open, with that tab. A closed tab's
    notes (background runs, tabs closed since) are not waiting on anyone here."""
    from . import inbox
    out, tabs = [], {}
    for n in inbox.recent(conn, 100, unread_only=True):
        key = n["session_key"]
        if key not in tabs:
            tabs[key] = open_tab(conn, key)
        # A patrol's tab ("⏰ …") reaches the user through its focusons, and through the Patrols tab when it waits
        # for input: its turns are not theirs to read here.
        if tabs[key] and not str(tabs[key]["name"] or "").startswith(CLOCKS):
            out.append({**n, "tab": tabs[key]["name"], "window": tabs[key]["window"]})
    return out


RECENT = 10


def _tool(row) -> str:
    transcript = row["transcript_path"] or ""
    if "/.codex" in transcript or "/sessions/rollout-" in transcript:
        return "codex"
    return "opencode" if row["session_id"].startswith("ses_") else "claude"


def recent_sessions(conn, home: Path, limit: int = RECENT) -> list[dict]:
    """The sessions you worked in last, newest first, with their tab while it is open and their token totals.
    Left out: headless runs (no tab), sessions without a prompt, closed ones whose transcript is gone, and patrol
    runs."""
    from . import tokens
    found = {}
    for r in conn.execute("SELECT * FROM agents WHERE kind='session' AND tmux_pane IS NOT NULL "
                          "AND first_prompt IS NOT NULL ORDER BY last_activity_at DESC LIMIT ?", (limit * 3,)):
        tab, tool = open_tab(conn, r["key"]), _tool(r)
        if not tab and tool == "claude" and not Path(r["transcript_path"] or "/nowhere").exists():
            continue
        prompt = " ".join(r["first_prompt"].split())
        if prompt.startswith(PATROL_PROMPTS) or str((tab or {}).get("name") or r["title"] or "").startswith(CLOCKS):
            continue   # a patrol's run: it reaches the user through its focusons, not as a session to go back to
        found[r["session_id"]] = {
            "id": r["session_id"], "tool": tool, "at": r["last_activity_at"], "tab": tab and tab["name"],
            "window": tab and tab["window"], "name": r["title"] or prompt[:60],
            "body": prompt[:200] if r["title"] else ""}   # what it was about: a closed one's last words may be a hook's
    opencode = tokens.opencode_sessions(home)   # also those from before the Tower's opencode plugin
    for s in opencode:
        if s["archived"] and not (found.get(s["id"]) or {}).get("tab"):
            found.pop(s["id"], None)            # archived: the Resume list has it no more
    # patrol runs have no tmux tab in the web app, so they only show up here: their title starts with the clock too
    for s in [s for s in opencode if not s["parent_id"] and not s["archived"]
              and not str(s["title"] or "").startswith(CLOCKS)][:limit]:
        if s["id"] not in found:
            found[s["id"]] = {"id": s["id"], "tool": "opencode", "at": s["updated"], "tab": None, "window": None,
                              "name": s["title"], "body": ""}
    rows = sorted(found.values(), key=lambda r: -r["at"])[:limit]
    used = tokens.by_session(conn, [r["id"] for r in rows])
    return [{**r, "tokens": used.get(r["id"])} for r in rows]


def source_of(p: sysinfo.Paths, root: Path) -> str:
    """Where a skill or change comes from: the team seed, the tower's own code, or the repo's folder name."""
    root = root.resolve()
    if root == (p.base / "code").resolve():
        return "tower"
    if any(root == d.resolve() for d in sysinfo.seed_dirs(p)):
        return "seed"
    return root.name


def skill_changes(p: sysinfo.Paths, now: float, days: int = DAYS) -> list[dict]:
    """One row per skill changed in the git repos the installed skills come from: ✚ added, ✱ changed, ✖ removed.
    Each row says where the skill comes from (`source_of`, or local for a folder that is in no repo)."""
    folder = p.claude / "skills"
    dirs: dict[Path, set[str]] = {}   # repo root -> the folders in it that hold skills (skills, seed/skills, …)
    local = []
    live, code = (p.base / "live").resolve(), p.base / "code"
    if folder.is_dir():
        for entry in folder.iterdir():
            target = entry.resolve()
            root = _git(target, "rev-parse", "--show-toplevel") if target.is_dir() else ""
            if root:
                dirs.setdefault(Path(root), set()).add(str(target.parent.relative_to(Path(root).resolve())))
            elif target.is_relative_to(live) and (code / ".git").exists():
                # the tower's own skills: live/ is a copy without history, code/ is its checkout
                dirs.setdefault(code, set()).add(str(target.parent.relative_to(live)))
            elif not entry.is_symlink() and (target / "SKILL.md").exists():
                local.append(entry)
    found: dict[str, dict] = {}
    for root in sorted(dirs):
        source = source_of(p, root)
        for c in _log(root, days, *sorted(dirs[root])):          # newest first: the first sighting wins
            for status, path in c["files"]:
                skills_dir = next((d for d in dirs[root] if path.startswith(d + "/")), None)
                parts = path[len(skills_dir) + 1:].split("/") if skills_dir else []
                if len(parts) < 2:
                    continue
                row = found.setdefault(parts[0], {"skill": parts[0], "ts": c["ts"], "subject": c["subject"],
                                                  "repo": root.name, "source": source, "mark": "~"})
                if path.endswith("/SKILL.md") and status.startswith("D") and row["ts"] == c["ts"]:
                    row["mark"] = "×"
                elif path.endswith("/SKILL.md") and status.startswith("A") and row["mark"] != "×":
                    row["mark"] = "+"
    for entry in local:
        changed = sysinfo._last_change(entry)
        if changed and now - changed < days * 86400:
            found.setdefault(entry.name, {"skill": entry.name, "ts": changed, "subject": "edited on this tower",
                                          "repo": "local", "source": "local", "mark": "~"})
    return sorted(found.values(), key=lambda r: -r["ts"])


def other_changes(p: sysinfo.Paths, now: float, days: int = DAYS) -> list[dict]:
    """Seed commits (not skills), tower code updates and local memory edits, newest first, each with its source."""
    rows = []
    for folder in (d for d in sysinfo.seed_dirs(p) if (d / ".git").exists()):
        for c in _log(folder, days):
            paths = [path for _, path in c["files"]]
            if paths and all(path.startswith("skills/") or "/skills/" in path for path in paths):
                continue   # listed under SKILLS
            kind = "memory" if paths and all("memory/" in path for path in paths) else "commit"
            rows.append({"ts": c["ts"], "kind": kind, "source": "seed", "text": c["subject"]})
    commit = p.base / "live" / "commit"
    if commit.exists() and now - commit.stat().st_mtime < days * 86400:
        version, short = sysinfo.running_code(p)["version"] or "?", commit.read_text().strip()[:7]
        rows.append({"ts": commit.stat().st_mtime, "kind": "code", "source": "tower",
                     "text": f"updated to {version}" + (f" ({short})" if short != version else "")})
    seed_notes = {m.name: m for d in sysinfo.seed_dirs(p) for m in d.glob("**/memory/*.md") if m.name != "MEMORY.md"}
    projects = p.claude / "projects"
    if projects.is_dir():
        for memory in projects.glob("*/memory/*.md"):
            if memory.name == "MEMORY.md":
                continue
            changed = memory.stat().st_mtime
            if now - changed >= days * 86400:
                continue
            project = memory.parent.parent.name.replace("-home-user-", "")[:24]
            note = seed_notes.get(memory.name)
            if note is not None and _same(note, memory):
                continue   # the tower's copy of a seed note: the seed commit is the row
            where = "edited copy of a seed note" if note is not None else "not in the seed"
            rows.append({"ts": changed, "kind": "memory", "source": "local", "text": memory.stem,
                         "note": f"({project}, {where})"})
    return sorted(rows, key=lambda r: -r["ts"])


def _same(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def repos(workspaces: list[Path]) -> list[dict]:
    """Main checkouts (not worktrees) directly under the workspace folders."""
    rows = []
    for ws in workspaces:
        if not ws.is_dir():
            continue
        for folder in sorted(ws.iterdir()):
            if not (folder / ".git").is_dir():
                continue
            branch = _git(folder, "branch", "--show-current") or "(detached)"
            dirty = len([line for line in _git(folder, "status", "--porcelain").splitlines() if line.strip()])
            counts = _git(folder, "rev-list", "--left-right", "--count", "@{u}...HEAD").split()
            behind, ahead = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
            rows.append({"name": folder.name, "branch": branch, "dirty": dirty, "ahead": ahead, "behind": behind})
    return rows


def no_tab(conn, cfg) -> list[dict]:
    """Sessions the Tower knows that have no tab: dead ones (resume them) and live ones outside tmux."""
    from . import view
    rows = []
    for v in view.load(conn, cfg):
        if v.row["kind"] != "session" or v.status in ("completed", "failed"):
            continue
        if v.status == "dead" or not v.row["tmux_pane"]:
            rows.append({"name": view.agent_name(v), "status": v.status, "age": v.age, "id": v.row["session_id"],
                         "tool": _tool(v.row)})
    return rows


def scheduled(cfg, now: float, width: int = 120) -> list[str]:
    """SCHEDULED: the next cron runs and failures of the last day; nothing when there are no jobs."""
    if cfg is None:
        return []
    from datetime import datetime

    from . import cron
    try:
        s = cron.summary(cfg.home, datetime.fromtimestamp(now))
    except Exception:   # noqa: BLE001  the home pane must draw
        return []
    if not s["jobs"] and not s["problems"]:
        return []
    paused = f", {s['paused']} paused" if s["paused"] else ""
    lines = [f"{BOLD}SCHEDULED{RESET}  {DIM}{s['jobs']} patrol(s){paused} · Tower control (logo tab) · agent-tower cron list"
             f"{RESET}"]
    for at, name in s["upcoming"][:4]:
        lines.append(f"   {at:%a %H:%M}  {name[:width - 15]}")
    for ts, name, result in s["failures"][:3]:
        lines.append(f" {RED}×{RESET} {name[:22]:22} {_age(now - ts):>4}  {result[:width - 32]}")
    for p in s["problems"][:2]:
        lines.append(f" {YELLOW}!{RESET} {p[:width - 4]}")
    return lines + [""]


# ------------------------------------------------------------------ screen ----

def render(conn, p: sysinfo.Paths, now: float, network: bool, width: int = 120, cfg=None,
           since: float | None = None) -> str:
    """The whole pane; lines newer than `since` (the last time the tab was looked at) get a ● mark."""
    def new(ts):
        return f"{BOLD}●{RESET}" if since is not None and ts > since else " "

    lines = header(p, now, network) + [""]
    notes = needs_you(conn) if conn is not None else []
    lines.append(f"{BOLD}NEEDS YOU{RESET}" + ("" if notes else f"  {DIM}nothing open or unread{RESET}"))
    for n in notes[:8]:
        mark = f"{YELLOW}◆{RESET}" if n["kind"] in ("permission", "question", "questions", "dagu") else "●"
        lines.append(f" {mark} {n['tab'][:22]:22} {_age(now - n['created_at']):>4}  {(n['body'] or '')[:width - 36]}")
    lines.append("")

    seed_names = [d.name.split("__")[-1] for d in sysinfo.seed_dirs(p)]
    legend = f"{DIM}from: {GREEN}seed{RESET}{DIM} = {', '.join(seed_names) or 'no seed'} (whole team) · tower = " \
             f"agent-tower · local = this machine only{RESET}"

    def src(source, w):
        return f"{GREEN}{source[:w]:{w}}{RESET}" if source == "seed" else f"{DIM}{source[:w]:{w}}{RESET}"

    skills = skill_changes(p, now)
    sw = min(20, max([6] + [len(s["source"]) for s in skills[:8]]))
    lines.append(f"{BOLD}SKILLS{RESET}  {DIM}changed in the last {DAYS} days{RESET}"
                 + ("" if skills else f"  {DIM}none{RESET}"))
    for s in skills[:8]:
        lines.append(f"{new(s['ts'])} {s['mark']} {s['skill'][:20]:20} {src(s['source'], sw)} "
                     f"{_age(now - s['ts']):>4}  {s['subject'][:width - 37 - sw]}")
    lines.append("")

    changes = other_changes(p, now)
    lines.append(f"{BOLD}RECENT CHANGES{RESET}" + ("" if changes else f"  {DIM}none{RESET}"))
    # local notes come in bursts and would push the seed's commits off the pane: at most 3, the rest counted
    local = [c for c in changes if c["source"] == "local"]
    shown = [c for c in changes if c["source"] != "local" or c in local[:3]][:8]
    for c in shown:
        text = (c["text"] + (f"  {c['note']}" if c.get("note") else ""))[:width - 29]
        head, sep, note = text.partition("  (")   # dim the note; cut before colouring, never inside an escape
        lines.append(f"{new(c['ts'])}   {src(c['source'], 6)} {c['kind']:7} {_age(now - c['ts']):>4}  "
                     f"{head}" + (f"  {DIM}({note}{RESET}" if sep and c.get("note") else ""))
    if len(local) > 3:
        lines.append(f"    {DIM}+ {len(local) - 3} more local memory notes, not in the seed{RESET}")
    if skills or changes:
        lines.append(f"   {legend}")
    lines.append("")

    workspaces = [Path(w).expanduser() for w in (cfg.workspaces or ["~/work"])] if cfg is not None else []
    rs = repos(workspaces)
    if rs:
        lines.append(f"{BOLD}REPOS{RESET}")
        for r in rs:
            state = []
            if r["dirty"]:
                state.append(f"{YELLOW}{r['dirty']} uncommitted{RESET}")
            if r["ahead"]:
                state.append(f"↑{r['ahead']}")
            if r["behind"]:
                state.append(f"↓{r['behind']}")
            lines.append(f"   {r['name'][:22]:22} {r['branch'][:28]:28} {'  '.join(state) or DIM + 'clean' + RESET}")
        lines.append("")

    lines += scheduled(cfg, now, width)

    tabless = no_tab(conn, cfg) if conn is not None and cfg is not None else []
    if tabless:
        lines.append(f"{BOLD}NO TAB{RESET}  {DIM}resume from the tab bar's Resume list{RESET}")
        for s in tabless[:6]:
            mark = f"{RED}×{RESET}" if s["status"] == "dead" else "◌"
            lines.append(f" {mark} {s['name'][:30]:30} {s['status']:10} {_age(s['age'])}")
        lines.append("")

    lines.append(f"{DIM}● new since you last looked · Enter: refresh · n: recheck sign-ins · d: session dashboard · "
                 f"q: quit · agent-tower system: full system view{RESET}")
    return "\n".join(lines)


def as_json(cfg, now: float | None = None) -> dict:
    """The home pane's sections as data, for Tower control in the browser (`agent-tower home --json`). Uses the
    cached release and sign-in checks only, so it answers fast; the terminal home pane refreshes them."""
    from . import db
    now = now or time.time()
    p = sysinfo.Paths()
    conn = db.connect(cfg.db) if Path(cfg.db).exists() else None
    out: dict = {"now": now}

    def part(name, fn):
        try:
            out[name] = fn()
        except Exception as e:   # noqa: BLE001  one broken part must not hide the others
            out[name] = None
            out.setdefault("errors", []).append(f"{name}: {type(e).__name__}: {e}"[:300])

    def tower():
        rc = sysinfo.running_code(p)
        update = next((r for r in sysinfo.code_rows(p, now, check_release=False) if r.item.startswith("update ")),
                      None)
        return {"ref": rc["ref"], "version": rc["version"], "follows": sysinfo.followed(p),
                "update": {"item": update.item.removeprefix("update "), "detail": update.detail} if update else None,
                "seeds": [{"name": s.item.split("/")[-1], "ref": s.detail, "level": s.level}
                          for s in sysinfo.seed_rows(p) if s.level != "info"]}
    part("tower", tower)
    part("access", lambda: [{"name": a.item, "detail": a.detail, "level": a.level, "checked_at": a.updated_at}
                            for a in sysinfo.access_rows(p, now, check=False)])
    part("subscriptions", lambda: subscriptions.collect(p.home, p.base, now))
    part("needs_you", lambda: [{"tab": n["tab"], "window": n["window"], "kind": n["kind"], "body": n["body"],
                                "created_at": n["created_at"], "session": n["session_key"]}
                               for n in (needs_you(conn) if conn else [])][:30])
    part("recent", lambda: recent_sessions(conn, p.home) if conn else [])
    part("no_tab", lambda: [{**r, "age": round(r["age"] or 0)} for r in (no_tab(conn, cfg) if conn else [])])
    part("skills", lambda: skill_changes(p, now))
    part("changes", lambda: other_changes(p, now))
    workspaces = [Path(w).expanduser() for w in (cfg.workspaces or ["~/work"])]
    part("repos", lambda: repos(workspaces))
    out["days"] = DAYS
    if conn is not None:
        conn.close()
    return out


SEEN_FILE = "home-seen.json"


def _visible() -> bool:
    """This pane's tab is the active one in a tmux view someone is attached to."""
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return True
    try:
        window = subprocess.run(["tmux", "display", "-p", "-t", pane, "#{window_id}"], capture_output=True,
                                text=True, timeout=2).stdout.strip()
        rows = subprocess.run(["tmux", "list-windows", "-a", "-F", "#{session_attached} #{window_active} #{window_id}"],
                              capture_output=True, text=True, timeout=2).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return True
    for row in rows:
        parts = row.split()
        if len(parts) == 3 and parts[0] != "0" and parts[1] == "1" and parts[2] == window:
            return True
    return False


def run(cfg) -> int:
    """Redraw every REFRESH_S seconds; Enter refreshes, n rechecks sign-ins, d opens the dashboard, q quits."""
    import select
    import termios
    import tty

    from . import db
    p = sysinfo.Paths()
    conn = db.connect(cfg.db) if Path(cfg.db).exists() else None
    from . import reopen
    reopen.reopen_once(cfg)   # tabs lost to a container restart come back once
    from .cron import start_background
    start_background(cfg)   # cron jobs (cron.py): one scheduler per tower, the first home pane holds it
    from . import tokens
    tokens.start_background(cfg, p.home)   # token use per session, before the agents delete their transcripts
    from . import mcp_remote
    mcp_remote.start_background(cfg)   # the MCP for the user's own chat bot (Tower control → MCP)
    seen_path = Path(cfg.home) / SEEN_FILE
    try:
        seen = float(json.loads(seen_path.read_text())["seen_at"])
    except (OSError, ValueError, KeyError, TypeError):
        seen = time.time()
    since, was_visible, last_network = seen, False, 0.0
    interactive = sys.stdin.isatty()
    saved = termios.tcgetattr(sys.stdin) if interactive else None
    try:
        if interactive:
            tty.setcbreak(sys.stdin)
        while True:
            now = time.time()
            visible = _visible()
            if visible and not was_visible:
                since = seen            # marks what came in while nobody was looking
            if visible:
                seen = now
                try:
                    seen_path.write_text(json.dumps({"seen_at": seen}))
                except OSError:
                    pass
            was_visible = visible
            network = now - last_network >= NETWORK_EVERY_S
            if network:
                last_network = now
            reopen.snapshot(conn, cfg)   # what is open now, for the reopen after the next restart
            width, height = os.get_terminal_size() if interactive else (120, 10_000)
            lines = render(conn, p, now, network, width, cfg=cfg, since=since).split("\n")
            if len(lines) > height - 1:   # keep the top on screen; the key line stays last
                lines = lines[: height - 2] + lines[-1:]
            sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(lines))
            sys.stdout.flush()
            if not interactive:
                time.sleep(REFRESH_S)
                continue
            ready, _, _ = select.select([sys.stdin], [], [], REFRESH_S)
            key = sys.stdin.read(1) if ready else ""
            if key == "q":
                return 0
            if key == "d":
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
                from .tui import run as dashboard
                dashboard(cfg)   # its own screen; back here when it quits
                tty.setcbreak(sys.stdin)
            elif key == "n":
                last_network = 0.0
    except KeyboardInterrupt:
        return 0
    finally:
        if saved is not None:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
