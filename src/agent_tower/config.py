"""Configuration: paths and thresholds.

Overridable via env vars (AGENT_TOWER_HOME, AGENT_TOWER_DB) or
~/.config/agent-tower/config.toml.
"""
from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("agent_tower")


def _default_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "agent-tower"


CONFIG_FILE = Path(os.environ.get("AGENT_TOWER_CONFIG", Path.home() / ".config" / "agent-tower" / "config.toml"))


@dataclass
class Config:
    home: Path = field(default_factory=_default_home)
    db_path: Path | None = None
    # A session with no events for this long is shown as stale.
    stale_after_s: int = 15 * 60
    # What a new tab, patrol or /delegate starts when nothing says: "" = OpenCode (web page first) when OpenCode 2 is
    # installed, else Claude (opencode2.default_agent). "claude", "codex" or "opencode" picks one.
    default_agent: str = ""
    # Step lists (the Plan panel and pill) for a session that has not been switched by its Plan panel's button. Off: no
    # steps shown, and agents don't send any (plan.planning_on).
    planning: bool = False
    # Working sessions with no events for this long get a "quiet" warning.
    quiet_after_s: int = 3 * 60
    # Finished training runs older than this are hidden from the default view.
    hide_ended_after_s: int = 10 * 60
    refresh_s: float = 1.0
    # signal thresholds (see signals.py)
    loop_window: int = 12
    loop_repeats: int = 4
    fail_streak: int = 3
    no_progress_s: int = 30 * 60
    conflict_idle_s: int = 5 * 60
    unregistered_s: int = 3 * 60
    # A reported task older than this, with tool calls finished since, is shown as out of date.
    report_stale_after_s: int = 10 * 60
    # A tool call still open (PreToolUse without PostToolUse) keeps a session "working" rather than
    # stale for up to this long; beyond it, it is treated as hung/interrupted and goes stale.
    in_tool_max_s: int = 60 * 60
    backups_keep: int = 7
    # Sessions running in tmux windows with these names are left out of the dashboard (and the
    # bird's mood): the supervisor watches the tower, it isn't work to supervise.
    tower_hide_windows: list = field(default_factory=lambda: ["supervisor"])
    # Folders that are workspaces of their own (e.g. a second identity's projects). A dashboard started
    # inside one shows only its sessions; started anywhere else it shows everything outside them.
    workspaces: list = field(default_factory=list)
    # Bird mascot size: 1 = half-block pixels (20x8 cells), 2 = solid square pixels (40x16 cells).
    bird_scale: int = 2
    # Agents report objective, task and blockers to the Tower (the session dashboard, `agent-tower ui`). Off by
    # default: the browser tabs and the home pane run on hooks alone, so agents get no reporting rules, reminders
    # or forced reports. The MCP tools still work for agents that call them.
    reporting: bool = False
    # With reporting on: force a status report at the end of a user turn that sent none (Stop hook blocks once):
    #   "work" (default) = only turns with >= enforce_min_tools tool calls or longer than enforce_min_s
    #   (pure Q&A turns don't change the task, so no report is needed); "always" = every real user
    #   turn; "off" = never.
    enforce_updates: str = "work"
    enforce_min_tools: int = 1
    enforce_min_s: int = 120
    # Open the plan pane beside a Claude Code session (in tmux) when it enters plan mode, once per session.
    # AGENT_TOWER_PLAN_MODE_PANE=0 in a session's environment turns it off for that session.
    plan_mode_pane: bool = True
    # Reopen the agent tabs that were open when the tmux server went away (reopen.py), once per tmux server, when
    # the dashboard starts. None = on in the Docker image only (host installs use restore/, tmux-resurrect).
    reopen_after_restart: bool | None = None
    # No reopen if the last snapshot of open tabs is older than this (the tower was down for days).
    reopen_max_age_s: int = 72 * 60 * 60
    # training-log tailing (logwatch.py); [] disables. log_glob points the default watch elsewhere.
    log_watch: list | None = None   # None = logwatch.DEFAULT_WATCHES
    log_glob: str | None = None
    log_scan_s: float = 15.0
    # [mcp_remote] in config.toml. confirm_words (owner_confirm.py): the words that make an answer over the remote MCP
    # wait for the user's passkey yes (default owner_confirm.DEFAULT_WORDS); confirm_keys: the key fingerprints that may
    # give it (default: every key `agent-tower confirm add` registered). no_interrupt: words that, in a session's
    # running tool call, make the remote MCP's `interrupt` refuse (default mcp_remote.NO_INTERRUPT).
    mcp_remote: dict = field(default_factory=dict)

    @property
    def watches(self) -> list:
        if self.log_watch is None:
            from .logwatch import DEFAULT_WATCHES
            if self.log_glob:
                return [{**DEFAULT_WATCHES[0], "glob": self.log_glob}]
            return DEFAULT_WATCHES
        return self.log_watch

    @property
    def db(self) -> Path:
        return self.db_path or (self.home / "tower.db")

    @property
    def log_path(self) -> Path:
        return self.home / "tower.log"

    @property
    def backup_dir(self) -> Path:
        return self.home / "backups"


def workspace_for(path: str | os.PathLike | None, roots: list) -> str:
    """The configured workspace folder `path` lies in, or "" for everything outside them."""
    if not path:
        return ""
    p = Path(path).expanduser().resolve()
    best = ""
    for root in roots or []:
        r = Path(root).expanduser().resolve()
        if (p == r or r in p.parents) and len(str(r)) > len(best):
            best = str(r)
    return best


def load_config() -> Config:
    cfg = Config()
    try:
        if CONFIG_FILE.exists():
            data = tomllib.loads(CONFIG_FILE.read_text())
            for k, v in data.items():
                if k in ("home", "db_path"):
                    v = Path(v).expanduser()
                if hasattr(cfg, k):
                    setattr(cfg, k, v)
    except Exception as e:  # bad config must never break hooks
        log.warning("ignoring bad config %s: %s", CONFIG_FILE, e)
    if os.environ.get("AGENT_TOWER_HOME"):
        cfg.home = Path(os.environ["AGENT_TOWER_HOME"]).expanduser()
    if os.environ.get("AGENT_TOWER_DB"):
        cfg.db_path = Path(os.environ["AGENT_TOWER_DB"]).expanduser()
    return cfg


def setup_logging(cfg: Config, level: int = logging.INFO) -> None:
    cfg.home.mkdir(parents=True, exist_ok=True)
    h = logging.FileHandler(cfg.log_path)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(process)d %(name)s %(message)s"))
    root = logging.getLogger("agent_tower")
    if not root.handlers:
        root.addHandler(h)
    root.setLevel(level)
