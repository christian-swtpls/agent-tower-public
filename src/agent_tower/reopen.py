"""Reopen the agent tabs that were open when the tmux server went away (a container restart, a crash, a reboot).

A Docker tower starts tmux with only the Tower and a shell: every Claude or Codex tab is gone. So the dashboard keeps
a snapshot of the tabs that are alive (`open-tabs.json` in the Tower's home, rewritten on every refresh: top-level
sessions in a tmux pane whose claude/codex process runs). When it starts under a new tmux server, `reopen_once`
reopens the tabs of the last snapshot taken under the previous server, each in its own folder under its old name
(`claude --resume <id>` / `codex resume <id>` / `opencode -s <id>` typed into the tab's shell, as the browser
terminal's Resume picker does), and skips any session that already runs again. A resumed session only loads its conversation and waits:
nothing runs unasked.

Only the snapshot counts, never the DB alone: a tab closed with kill-window or a crashed agent sends no SessionEnd,
and pids from before a restart are reused by new processes, so the DB cannot tell what was open when tmux died.

Once per tmux server: `reopened.json` holds the server start time it ran for and the sessions it opened. Host
installs have their own restore (`restore/`, tmux-resurrect), so this is on by default only in the Docker image;
`reopen_after_restart = true|false` in config.toml decides otherwise.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .config import Config, workspace_for
from .view import pid_alive

log = logging.getLogger("agent_tower")

SNAPSHOT = "open-tabs.json"
PREVIOUS = "open-tabs.previous.json"   # the last snapshot of the tmux server before this one
MARKER = "reopened.json"
IMAGE_ROOT = Path("/opt/agent-tower/docker")   # present only inside the Docker image
# Claude and Codex use UUIDs, opencode ses_<letters and digits>
SESSION_ID = re.compile(r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_[0-9A-Za-z]{1,64})$")
AGENT_COMMS = ("claude", "codex", "opencode", "opencode.exe")   # npm's opencode binary is opencode.exe
FIELDS = ("session_id", "title", "first_prompt", "project_path", "transcript_path")

Tmux = Callable[..., str]


def run_tmux(*args: str) -> str:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=True, timeout=10).stdout


def enabled(cfg: Config) -> bool:
    if cfg.reopen_after_restart is not None:
        return bool(cfg.reopen_after_restart)
    return IMAGE_ROOT.is_dir()


def tool_of(tab) -> str:
    """opencode ids start with ses_; Codex transcripts are <CODEX_HOME>/sessions/YYYY/MM/DD/rollout-*.jsonl,
    wherever CODEX_HOME is."""
    if str(tab.get("session_id") or "").startswith("ses_"):
        return "opencode"
    return "codex" if Path(tab.get("transcript_path") or "").name.startswith("rollout-") else "claude"


def tab_name(tab) -> str:
    """The session's title, else its first prompt, made tmux-safe and cut to 48 characters (as the Resume picker)."""
    text = tab.get("title") or tab.get("first_prompt") or tool_of(tab)
    text = re.sub(r"[;\x00-\x1f\x7f]+", " ", " ".join(text.split())).strip()
    return (text[:47] + "…") if len(text) > 48 else (text or tool_of(tab))


def resume_command(tab) -> str:
    sid = tab["session_id"]
    # OpenCode on its page first, as the new-tab form opens it (AGENT_TOWER_OPENCODE_VIEW, read by the plugin)
    return {"codex": "codex resume", "opencode": "AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode -s"}.get(
        tool_of(tab), "claude --resume") + f" {sid}"


def shown_sessions(tmux: Tmux = run_tmux) -> set[str]:
    """OpenCode sessions a live pane shows (@opencode_session, set when its tab opened it). The Tower's record of a
    session's pane can be cleared by another tab's server running its turn; the pane option is not."""
    try:
        out = tmux("list-panes", "-a", "-F", "#{pane_id}\t#{@opencode_session}")
    except (subprocess.SubprocessError, OSError):
        return set()
    return {sid.strip() for _, _, sid in (line.partition("\t") for line in (out or "").splitlines())
            if sid.strip().startswith("ses_") and SESSION_ID.match(sid.strip())}


def open_now(conn, shown: set[str] | frozenset = frozenset()) -> list[dict]:
    """Top-level sessions alive in a tmux pane right now (same PID namespace, so the pid check holds), and OpenCode
    sessions a live pane shows (`shown`), whatever their record says."""
    shown = set(shown)
    marks = ",".join("?" * len(shown))
    rows = conn.execute("SELECT * FROM agents WHERE kind='session' AND ((ended_at IS NULL AND tmux_pane IS NOT NULL)"
                        + (f" OR session_id IN ({marks})" if shown else "") + ") ORDER BY started_at",
                        tuple(shown)).fetchall()
    return [{f: r[f] for f in FIELDS} for r in rows
            if SESSION_ID.match(r["session_id"] or "") and (r["session_id"] in shown or pid_alive(r["pid"]))]


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def snapshot(conn, cfg: Config, tmux: Tmux = run_tmux, now: float | None = None) -> None:
    """Record the tabs alive now under this tmux server. Called on every dashboard refresh; never raises."""
    try:
        if conn is None or not os.environ.get("TMUX"):
            return
        start, path = server_start(tmux), Path(cfg.home) / SNAPSHOT
        last = _read(path)
        if last.get("tmux_start") not in (None, start):
            _write(Path(cfg.home) / PREVIOUS, last)   # keep what the old server had open, for reopen
        _write(path, {"tmux_start": start, "at": time.time() if now is None else now, "tabs": open_now(conn, shown_sessions(tmux))})
    except Exception as e:   # noqa: BLE001
        log.debug("reopen snapshot failed: %s", e)


def running_sessions(proc: Path = Path("/proc")) -> set[str]:
    """Session ids on the command line of a running agent (`claude --resume <id>`, `codex resume <id>`,
    `opencode -s <id>`)."""
    found = set()
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            if (d / "comm").read_text().strip() not in AGENT_COMMS:
                continue
            args = (d / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        found.update(a for a in args if SESSION_ID.match(a))
    return found


def lost_tabs(cfg: Config, start: float, now: float, workspace: str | None = None,
              running: set[str] | None = None) -> list[dict]:
    """The tabs of the last snapshot taken under an earlier tmux server, minus those that run again."""
    snap = _read(Path(cfg.home) / SNAPSHOT)
    if snap.get("tmux_start") == start:
        snap = _read(Path(cfg.home) / PREVIOUS)   # this server's snapshots started already: use the old server's
    try:
        if float(snap["tmux_start"]) == start or float(snap["at"]) < now - cfg.reopen_max_age_s:
            return []   # no snapshot of an earlier server, or taken too long ago
    except (KeyError, TypeError, ValueError):
        return []
    running = running_sessions() if running is None else running
    done = set(_read(Path(cfg.home) / MARKER).get("opened") or []) if _same_server(cfg, start) else set()
    out = []
    for tab in snap.get("tabs") or []:
        sid = tab.get("session_id") or ""
        if not SESSION_ID.match(sid) or sid in running or sid in done:
            continue
        if workspace is not None and workspace_for(tab.get("project_path"), cfg.workspaces) != workspace:
            continue   # another workspace's tabs live in its own tmux session
        out.append(tab)
    return out


def _same_server(cfg: Config, start: float) -> bool:
    try:
        return float(_read(Path(cfg.home) / MARKER)["tmux_start"]) == start
    except (KeyError, TypeError, ValueError):
        return False


def folder_of(tab) -> str:
    """The session's last folder, or where it started when that is gone (a worktree its agent removed). Home only as
    the last resort: there Claude stops at its "trust this folder" question and the tab never comes back."""
    from .cron import transcript_cwd
    for folder in (tab.get("project_path"), transcript_cwd(tab["session_id"])):
        if folder and Path(folder).is_dir():
            return folder
    return str(Path.home())


def open_tabs(tabs, tmux_session: str, tmux: Tmux = run_tmux) -> list[dict]:
    """One tab per session at the end of `tmux_session`, without switching to it. Returns the tabs opened."""
    opened = []
    shown = shown_sessions(tmux)   # a pane shows it already (restore/, or opened by hand): not a second tab
    for tab in tabs:
        if tab["session_id"] in shown:
            continue
        folder = folder_of(tab)
        name = tab_name(tab)
        try:
            window = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", f"={tmux_session}:",
                          "-n", name, "-c", folder).strip()
            # Typed into the tab's shell, so the tab stays open when the agent exits.
            tmux("send-keys", "-t", window, "-l", resume_command(tab))
            tmux("send-keys", "-t", window, "Enter")
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("reopen: could not open %s (%s): %s", tab["session_id"], name, e)
            continue
        opened.append(tab)
    return opened


def server_start(tmux: Tmux = run_tmux) -> float:
    return float(tmux("display-message", "-p", "#{start_time}").strip())


def current_session(tmux: Tmux = run_tmux) -> str:
    pane = os.environ.get("TMUX_PANE")
    args = ("display-message", "-p", *(("-t", pane) if pane else ()), "#{session_name}")
    return tmux(*args).strip()


def _workspace(cfg: Config) -> str | None:
    return workspace_for(os.getcwd(), cfg.workspaces) if cfg.workspaces else None


def _reopen(cfg: Config, start: float, now: float, tmux: Tmux, running: set[str] | None) -> list[dict]:
    tabs = lost_tabs(cfg, start, now, _workspace(cfg), running)
    done = set(_read(Path(cfg.home) / MARKER).get("opened") or []) if _same_server(cfg, start) else set()
    # Marked before opening: a crash halfway must not open the same tabs again.
    _write(Path(cfg.home) / MARKER, {"tmux_start": start, "at": now,
                                     "opened": sorted(done | {t["session_id"] for t in tabs})})
    return open_tabs(tabs, current_session(tmux), tmux)


def reopen_once(cfg: Config, tmux: Tmux = run_tmux, now: float | None = None,
                running: set[str] | None = None) -> list[str]:
    """Reopen the lost tabs if this tmux server has not had its reopen yet. Never raises: the dashboard must start."""
    try:
        if not enabled(cfg) or not os.environ.get("TMUX"):
            return []
        start = server_start(tmux)
        if _same_server(cfg, start):
            return []
        opened = _reopen(cfg, start, time.time() if now is None else now, tmux, running)
        if opened:
            log.info("reopen: %d tab(s) after a tmux restart: %s", len(opened),
                     ", ".join(tab_name(t) for t in opened))
        return [tab_name(t) for t in opened]
    except Exception as e:   # noqa: BLE001
        log.warning("reopen failed: %s", e)
        return []


def describe(tabs) -> str:
    return "\n".join(f"{tab_name(t)}\t{t.get('project_path')}\t{resume_command(t)}" for t in tabs) \
        or "nothing to reopen"


def cli(cfg: Config, dry_run: bool, tmux: Tmux = run_tmux) -> int:
    """`agent-tower reopen`: what the dashboard does after a restart, by hand (tabs it already opened are skipped)."""
    if not os.environ.get("TMUX"):
        print("agent-tower reopen: run it inside the tower's tmux session")
        return 1
    start, now = server_start(tmux), time.time()
    if dry_run:
        print(describe(lost_tabs(cfg, start, now, _workspace(cfg))))
        return 0
    opened = _reopen(cfg, start, now, tmux, None)
    print("\n".join(f"reopened {tab_name(t)}" for t in opened) or "nothing to reopen")
    return 0
