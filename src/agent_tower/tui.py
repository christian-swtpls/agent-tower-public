"""Textual dashboard. Read-only against SQLite; safe to restart any time."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
from collections import Counter
import time
from datetime import datetime

from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, DataTable, Footer, Static, TabbedContent, TabPane

from . import db, runs, sysinfo, view
from .bird import Bird, Sprites
from .config import Config, load_config, setup_logging, workspace_for
from .signals import LEVEL_STYLE
from .runs import RunView
from .view import STATUS_STYLE, AgentView, human_age

CSS = """
Screen { background: $surface; }
#header { height: 1; padding: 0 1; background: $panel; }
#actions { height: 1; padding: 0 1; background: $panel; }
#actions Button { margin: 0 1 0 0; }
#actions.-compact { padding: 0; }
#actions.-compact Button { width: 1fr; margin: 0; padding: 0; min-width: 0; }
#btn-kill { color: $error; }
#overview-row { height: 1fr; }
#bird { width: 20; height: 8; margin: 0 1; }
#agents { height: auto; min-height: 3; max-height: 50%; }   /* fits its rows; scrolls past half the screen */
#agents.-full { height: 1fr; max-height: 100%; }             /* detail hidden: list takes the screen */
#detail { height: 1fr; border-top: heavy $primary 40%; }
#detail.-hidden { display: none; }
DataTable > .datatable--cursor { background: $primary 35%; }
DataTable > .datatable--header { background: $panel; color: $text-muted; text-style: bold; }
#overview { padding: 0 1; }
#events { height: 1fr; }
#empty { padding: 2 4; color: $text-muted; }
#system-header { height: 1; padding: 0 1; background: $panel; }
#system { height: 1fr; }
"""


SYSTEM_REFRESH_S = 60
LEVEL_ROW_STYLE = {"warn": "bold yellow", "info": "dim", "ok": ""}


def tab_strip(active: str) -> Text:
    """'Agents | System' switch shown at the left of both headers (key y)."""
    t = Text(no_wrap=True)
    for name in ("Agents", "System"):
        t.append(f" {name} ", style="bold reverse" if name == active else "dim")
    t.append(" (y) ", style="dim")
    return t


class SystemScreen(Screen):
    """Second tab: the tower's code version and updates, seed repos, skills, memory, plugins, sign-ins."""
    BINDINGS = [Binding("y", "app.pop_screen", "agents"), Binding("escape", "app.pop_screen", "agents", show=False),
                Binding("r", "reload", "check now"), Binding("q", "app.quit", "quit")]

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[sysinfo.Row] = []
        self.loaded_at: float | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="system-header")
        yield DataTable(id="system", cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#system", DataTable)
        for label in ("section", "item", "updated", "detail"):
            table.add_column(label, key=label)
        self.render_rows()
        self.load()
        self.set_interval(SYSTEM_REFRESH_S, self.load)
        self.set_interval(5, self.render_header)

    def action_reload(self) -> None:
        for cache in (sysinfo.Paths().release_cache, sysinfo.Paths().access_cache):
            cache.unlink(missing_ok=True)
        self.load()

    def load(self) -> None:
        self.run_worker(self._collect, thread=True, exclusive=True, group="sysinfo")

    def _collect(self) -> None:
        rows = sysinfo.collect()
        self.app.call_from_thread(self._loaded, rows)

    def _loaded(self, rows: list[sysinfo.Row]) -> None:
        self.rows, self.loaded_at = rows, time.time()
        self.render_rows()

    def render_header(self) -> None:
        t = tab_strip("System")
        if self.loaded_at is None:
            t.append("  checking…", style="dim")
        else:
            warn = sum(1 for r in self.rows if r.level == "warn")
            t.append(f"  ⚑ {warn} to look at" if warn else "  all fine", style="bold yellow" if warn else "green")
            t.append(f"   checked {human_age(time.time() - self.loaded_at)} ago · r = check now", style="dim")
        self.query_one("#system-header", Static).update(t)

    def render_rows(self) -> None:
        self.render_header()
        table = self.query_one("#system", DataTable)
        table.clear()
        now, section = time.time(), None
        for i, r in enumerate(self.rows):
            style = LEVEL_ROW_STYLE.get(r.level, "")
            head = r.section.upper() if r.section != section else ""
            section = r.section
            age = f"{human_age(now - r.updated_at)} ago" if r.updated_at else ""
            table.add_row(Text(head, style="bold"), Text(r.item, style=style), Text(age, style="dim"),
                          Text(r.detail, style=style), key=str(i))


# (label, min width, flex weight); weight 0 = fixed
COLUMN_SPEC = [("status", 13, 0), ("last", 5, 0), ("agent", 18, 3), ("project", 12, 2), ("objective", 18, 4),
               ("reported task", 16, 4), ("next", 12, 3), ("attention", 14, 3), ("observed", 16, 3)]
COLUMN_KEYS = tuple(label for label, _, _ in COLUMN_SPEC)
COMPACT_WIDTH = 72
MEDIUM_COLUMN_SPEC = [
    ("status", 13, 0), ("last", 5, 0), ("agent", 12, 3),
    ("reported task", 16, 4), ("attention", 12, 3),
]
LARGE_COLUMN_SPEC = [
    ("status", 13, 0), ("last", 5, 0), ("agent", 14, 3), ("project", 9, 2),
    ("reported task", 15, 4), ("next", 10, 3), ("attention", 12, 3),
]


def column_widths(total: int) -> dict[str, int]:
    if total >= 144:
        spec = COLUMN_SPEC
    elif total >= 96:
        spec = LARGE_COLUMN_SPEC
    elif total >= COMPACT_WIDTH:
        spec = MEDIUM_COLUMN_SPEC
    else:
        spec = [("status", 12, 0), ("agent", 8, 2)]
        if total >= 36:
            spec.append(("reported task", 8, 3))
    pad = 2 * len(spec) + 2  # cell padding and room for a scrollbar
    base = sum(minimum for _, minimum, _ in spec)
    extra = max(0, total - pad - base)
    weights = sum(weight for _, _, weight in spec)
    return {label: minimum + (extra * weight) // weights for label, minimum, weight in spec}


class AgentTable(DataTable):
    """The agents list. Double-click a row to jump to that session's tmux pane (same as g)."""

    _last_row_click: tuple[str, float] | None = None

    async def _on_click(self, event: events.Click) -> None:
        await super()._on_click(event)   # moves the cursor to the clicked row first
        row = event.style.meta.get("row")
        previous = self._last_row_click
        self._last_row_click = None
        if event.button != 1 or row is None or not self.is_valid_row_index(row):
            return
        key = self.ordered_rows[row].key.value
        if key is None:
            return
        # Textual's click chain requires the exact same terminal cell.
        if previous and previous[0] == key and event.time - previous[1] <= self.app.CLICK_CHAIN_TIME_THRESHOLD:
            self.app.selected = key
            self.app.action_goto_pane()
        else:
            self._last_row_click = (key, event.time)


def styled_status(v: AgentView) -> Text:
    if v.needs_user:
        return Text(" ◆ NEEDS YOU ", style="bold black on yellow")
    icon, style = STATUS_STYLE.get(v.status, ("?", "dim"))
    t = Text(f"{icon} {v.status}", style=style)
    if v.quiet:
        t.append(" …", style="yellow")
    return t


RUN_STYLE = {"running": ("◷", "bold green"), "stalled": ("⚠", "bold magenta"), "finished": ("✓", "dim green"),
             "failed": ("✗", "bold red"), "stopped": ("■", "dim"), "lost": ("?", "dim")}


def run_status(rv: RunView) -> Text:
    icon, style = RUN_STYLE.get(rv.status, ("?", "dim"))
    return Text(f"{icon} {'training' if rv.status == 'running' else rv.status}", style=style)


def dim(s: str | None, fallback: str = "—") -> Text:
    return Text(s, overflow="ellipsis", no_wrap=True) if s else Text(fallback, style="dim")


class BirdView(Static):
    """The tower mascot (drinking bird) in the detail pane; acts out the whole tower's mood."""

    FPS = 8
    MIN_TERMINAL_WIDTH = 100

    def __init__(self, **kw):
        super().__init__(**kw)
        self.sprites = Sprites()
        self.bird = Bird(self.sprites)
        self.demo: str | None = None        # forced mood (b key) for previewing drawings
        self.enabled = True
        self._last = None

    def on_mount(self) -> None:
        self.scale = 2 if self.app.cfg.bird_scale >= 2 else 1
        self.styles.width = 20 * self.scale
        self.styles.height = 8 * self.scale
        self.set_interval(1 / self.FPS, self.tick)
        self.set_interval(1.0, self.reload_sprites)

    def reload_sprites(self) -> None:
        """Hot-reload hand-drawn sheets (save in Piskel -> bird updates within a second)."""
        if self.sprites.reload():
            self._last = None
            if self.sprites.error:
                self.app.notify(f"bird sprites: {self.sprites.error}", severity="warning", timeout=4)

    def tick(self) -> None:
        if not self.display:
            return
        self.bird.advance(1 / self.FPS)
        k = (self.bird.mood, self.bird.key())
        if k != self._last:                       # idle/still frames cost nothing
            self._last = k
            self.update(self.bird.render_frame(self.scale))

    def update_visibility(self, width: int) -> None:
        self.display = self.enabled and width >= self.MIN_TERMINAL_WIDTH


STATUS_REPORT_PROMPT = ("[agent-tower] Status check: call agent_status_update now with status, current_task, "
                        "next_action and waiting_for (CLI fallback: agent-tower update), then carry on.")

# (button id, label, action) for the clickable action bar under the header
ACTIONS = [("goto", "▶ go to pane", "goto_pane"), ("continue", "↵ continue", "nudge_continue"),
           ("report", "? status report", "nudge_report"), ("needs", "◆ needs you", "needs_you"),
           ("kill", "✕ kill", "kill"), ("refresh", "⟳ refresh", "refresh")]
COMPACT_ACTION_LABELS = {"goto": "Go", "continue": "Next", "report": "Ask",
                         "needs": "Need", "kill": "Kill", "refresh": "Sync"}


class Tower(App):
    TITLE = "agent tower"
    CSS = CSS
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("f", "cycle_filter", "filter"),
        Binding("n", "needs_you", "needs you"),
        Binding("s", "cycle_sort", "sort"),
        Binding("space", "toggle_children", "fold"),
        Binding("z", "toggle_all", "fold all"),
        Binding("d", "toggle_detail", "detail"),
        Binding("e", "events", "events"),
        Binding("o", "overview", "overview", show=False),
        Binding("g", "goto_pane", "go to pane"),
        Binding("c", "nudge_continue", "continue"),
        Binding("p", "nudge_report", "status report"),
        Binding("k", "kill", "kill (kk)"),
        Binding("h", "toggle_hidden", "show finished"),
        Binding("r", "refresh", "refresh", show=False),
        Binding("a", "toggle_anim", "animation", show=False),
        Binding("b", "bird_demo", "bird demo", show=False),
        Binding("y", "system", "system"),
        *[Binding(str(i + 1), f"set_filter({i})", show=False) for i in range(len(view.FILTERS))],
    ]

    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        self.conn = db.connect(cfg.db)
        self.workspace: str | None = None   # None = every session; "" = outside all cfg.workspaces
        self.flt = "all"
        self.sort = "activity"
        self.collapsed: set[str] = set()
        self.show_old = False
        self.roots: list[AgentView] = []
        self.by_key: dict[str, AgentView] = {}
        self.runs: list[RunView] = []
        self.runs_by_key: dict[str, RunView] = {}
        self.selected: str | None = None
        self._agent_columns: tuple[str, ...] = ()
        self._compact = False
        self._sig = None
        self._detail_sig = None
        self._notice: tuple[float, str | None] = (0.0, None)

    def compose(self) -> ComposeResult:
        yield Static(id="header")
        with Horizontal(id="actions"):
            for bid, label, _ in ACTIONS:
                b = Button(label, id=f"btn-{bid}", compact=True)
                b.can_focus = False      # keep keyboard focus on the table
                yield b
        yield AgentTable(id="agents", cursor_type="row", zebra_stripes=True)
        with Vertical(id="detail"):
            with TabbedContent(initial="tab-overview"):
                with TabPane("Overview", id="tab-overview"):
                    with Horizontal(id="overview-row"):
                        yield VerticalScroll(Static(id="overview"))
                        yield BirdView(id="bird")
                with TabPane("Events", id="tab-events"):
                    yield DataTable(id="events", cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        ev = self.query_one("#events", DataTable)
        for label in ("time", "src", "event", "summary"):
            ev.add_column(label, key=label)
        self.layout_width(self.size.width)
        self.refresh_data()
        self.set_interval(self.cfg.refresh_s, self.refresh_data)
        self.maybe_backup()
        self.set_interval(3600, self.maybe_backup)
        self.check_release()
        self.set_interval(600, self.check_release)
        if self.cfg.watches:
            self.scan_logs()
            self.set_interval(self.cfg.log_scan_s, self.scan_logs)

    def scan_logs(self) -> None:
        """Pick up training-log epochs (see logwatch.py). Never lets a bad log break the dashboard."""
        try:
            from . import logwatch
            if logwatch.scan(self.conn, self.cfg.watches):
                self._sig = None
        except Exception as e:
            self.notify(f"log scan failed: {e}", severity="warning", timeout=3)

    def maybe_backup(self) -> None:
        """Daily online backup while the dashboard is open (keeps `backups_keep`)."""
        try:
            d = self.cfg.backup_dir
            newest = max((p.stat().st_mtime for p in d.glob("tower-*.db")), default=0) if d.exists() else 0
            if time.time() - newest > 86400:
                db.backup(self.conn, d, self.cfg.backups_keep)
        except Exception as e:
            self.notify(f"backup failed: {e}", severity="warning")

    @staticmethod
    def size_columns(table: DataTable, widths: dict[str, int]) -> None:
        for key, width in widths.items():
            col = table.columns.get(key)
            if col:
                col.width = width
                col.auto_width = False
        table._require_update_dimensions = True
        table.refresh()

    def layout_width(self, width: int) -> None:
        compact = width < COMPACT_WIDTH
        if compact != self._compact:
            self._compact = compact
            self._detail_sig = None
            self.query_one("#actions").set_class(compact, "-compact")
            for bid, label, _ in ACTIONS:
                self.query_one(f"#btn-{bid}", Button).label = COMPACT_ACTION_LABELS[bid] if compact else label
            self.query_one(Footer).compact = compact

        agents = self.query_one("#agents", DataTable)
        widths = column_widths(width)
        if tuple(widths) != self._agent_columns:
            self._agent_columns = tuple(widths)
            agents.clear(columns=True)
            for key, size in widths.items():
                title = "task" if key == "reported task" and compact else key
                agents.add_column(title, width=size, key=key)
            self._sig = None
        else:
            self.size_columns(agents, widths)

        source, event = (4, 8) if compact else (5, 20)
        self.size_columns(self.query_one("#events", DataTable), {
            "time": 8, "src": source, "event": event, "summary": max(3, width - 18 - source - event),
        })
        self.query_one(BirdView).update_visibility(width)

    def on_resize(self, event) -> None:
        self.layout_width(event.size.width)
        self.render_header()
        self.render_table()
        self.render_detail()

    # ------------------------------------------------------------ data ----
    def run_visible(self, rv: RunView) -> bool:
        if rv.is_active:
            return True
        return self.show_old or time.time() - rv.row["updated_at"] < self.cfg.hide_ended_after_s

    def visible(self) -> list[tuple[AgentView | RunView, int]]:
        out: list[tuple[AgentView | RunView, int]] = []
        runs_by_session: dict[str, list[RunView]] = {}
        for rv in self.runs:
            if self.run_visible(rv):
                runs_by_session.setdefault(rv.row["session_key"] or "", []).append(rv)
        placed: set[str] = set()
        key = view.sort_key(self.sort)

        def keep(v: AgentView) -> bool:
            return (self.show_old or v.is_active
                    or (self.flt == "completed" and v.row["kind"] == "session"))

        def walk(vs: list[AgentView], depth: int):
            for v in sorted(vs, key=key) if depth == 0 else vs:
                sub_match = any(view.matches(c, self.flt) and keep(c) for c in v.children)
                if not keep(v) and not sub_match:
                    continue
                if not view.matches(v, self.flt) and not sub_match:
                    continue
                out.append((v, depth))
                if v.key not in self.collapsed:
                    walk(v.children, depth + 1)
                    for rv in runs_by_session.get(v.key, []):
                        out.append((rv, depth + 1))
                        placed.add(rv.key)
                else:
                    placed.update(rv.key for rv in runs_by_session.get(v.key, []))
        walk(self.roots, 0)
        if self.flt in ("all", "active", "attention"):
            for rv in self.runs:  # runs whose session is unknown or filtered out
                if rv.key not in placed and self.run_visible(rv) and (
                        self.flt != "attention" or rv.status in ("stalled", "failed")):
                    out.append((rv, 0))
        return out

    def in_workspace(self, v: AgentView) -> bool:
        """Sessions in this dashboard's workspace (see Config.workspaces); all of them when it has none."""
        if self.workspace is None:
            return True
        return workspace_for(v.row.get("project_path"), self.cfg.workspaces) == self.workspace

    def hidden_window(self, v: AgentView) -> bool:
        """Live sessions in a tmux window listed in cfg.tower_hide_windows (e.g. the supervisor)."""
        hide = {w.lower() for w in self.cfg.tower_hide_windows or []}
        pane = v.row.get("tmux_pane")
        if not hide or not pane or v.row.get("ended_at"):
            return False
        return view.tmux_window_names().get(pane, "").strip().lower() in hide

    def refresh_data(self) -> None:
        if isinstance(self.screen, SystemScreen):
            return   # the Agents tab's widgets live on the default screen; catch up when it is back
        try:
            self.roots = [v for v in view.load(self.conn, self.cfg)
                          if not self.hidden_window(v) and self.in_workspace(v)]
        except Exception as e:  # db locked / mid-migration: try again next tick
            self.notify(f"load failed: {e}", severity="warning", timeout=2)
            return
        try:
            self.runs = runs.load(self.conn)
        except Exception:
            self.runs = []
        if self.workspace is not None:   # a run belongs to its session's workspace
            shown = {v.key for v in self.roots} | {c.key for v in self.roots for c in v.children}
            self.runs = [rv for rv in self.runs if (rv.row["session_key"] or "") in shown
                         or (not rv.row["session_key"] and self.workspace == "")]
        self.runs_by_key = {rv.key: rv for rv in self.runs}
        self.by_key = {}

        def index(vs):
            for v in vs:
                self.by_key[v.key] = v
                index(v.children)
        index(self.roots)
        self.render_header()
        self.render_table()
        self.render_detail()

    def update_notice(self) -> str | None:
        """'↑ v0.7.0' when a newer release is out (from the System tab's cached check), re-read every 30 s."""
        at, notice = self._notice
        if time.monotonic() - at > 30:
            try:
                notice = sysinfo.update_notice()
            except Exception:
                notice = None
            self._notice = (time.monotonic(), notice)
        return notice

    def check_release(self) -> None:
        """Keep the update notice current even if the System tab is never opened (network at most hourly)."""
        def work() -> None:
            try:
                p = sysinfo.Paths()
                rc = sysinfo.running_code(p)
                sysinfo.latest_release(p, time.time(), current=rc["ref"], image=rc["image"])
            except Exception:
                pass
        self.run_worker(work, thread=True, exclusive=True, group="release")

    def action_system(self) -> None:
        self.push_screen(SystemScreen())

    def check_action(self, action: str, parameters) -> bool | None:
        # The Agents tab's keys (kill, continue, ...) act on the selected agent: off while the System tab shows.
        if isinstance(self.screen, SystemScreen) and action not in ("quit", "pop_screen", "system"):
            return False
        return True

    def render_header(self) -> None:
        c = view.counts(self.roots)
        bird = self.query_one(BirdView)
        if bird.demo is None:
            bird.bird.set_mood(c["needs_user"], c.get("working", 0), c.get("background", 0))
        header = self.query_one("#header", Static)
        t = Text(no_wrap=True, overflow="ellipsis")
        if self._compact:
            t.append(" ▲ TOWER ", style="bold reverse")
            if self.update_notice():
                t.append(" ↑ ", style="bold black on cyan")
            if c["needs_user"]:
                t.append(f" ◆ {c['needs_user']} need you ", style="bold black on yellow")
            t.append(f"  {c['active']} active", style="bold")
            if self.flt != "all":
                t.append(f"  {self.flt} ", style="bold black on yellow")
            header.update(t)
            return

        t.append(" ▲ AGENT TOWER ", style="bold reverse")
        t.append_text(tab_strip("Agents"))
        notice = self.update_notice()
        if notice:
            t.append(f" {notice} ", style="bold black on cyan")
        if self.workspace:
            t.append(f" {Path(self.workspace).name} ", style="bold black on cyan")
        if c["needs_user"]:
            t.append(f"  ◆ {c['needs_user']} NEED YOU (n) ", style="bold black on yellow")
        else:
            t.append("  nothing needs you ", style="dim")
        t.append(f"  {c['active']} active ", style="bold")
        for name in ("working", "background", "waiting", "blocked", "stale", "dead", "idle", "completed"):
            icon, style = STATUS_STYLE[name]
            n = c.get(name, 0)
            t.append(f"  {icon} {n} {name}", style=style if n else "dim")
        training = sum(1 for rv in self.runs if rv.status == "running")
        stalled = sum(1 for rv in self.runs if rv.status in ("stalled", "failed") and
                      time.time() - rv.row["updated_at"] < self.cfg.hide_ended_after_s)
        att = c["attention"] + stalled
        if training or stalled:
            t.append(f"   ◷ {training} training", style="bold green" if training else "dim")
        t.append(f"   ⚑ {att} need attention", style="bold yellow" if att else "dim")
        if not self.show_old and self.flt != "completed":
            hidden = sum(1 for v in self.by_key.values() if not v.is_active)
            if hidden:
                t.append(f"   {hidden} finished hidden (h)", style="dim")
        if self.flt != "all":
            shown = {v.key for v, _ in self.visible() if isinstance(v, AgentView)}
            off = sum(1 for k, v in self.by_key.items() if k not in shown and (self.show_old or v.is_active))
            t.append(f"  FILTER: {self.flt}", style="bold black on yellow")
            t.append(f" {off} hidden · press 1 for all ", style="black on yellow")
        t.append(f"   sort:{self.sort}", style="italic dim")
        t.append(f"   {datetime.now():%H:%M:%S}", style="dim")
        header.update(t)

    def add_agent_cells(self, table: DataTable, row_key: str, *cells) -> None:
        row = dict(zip(COLUMN_KEYS, cells, strict=True))
        table.add_row(*(row[key] for key in self._agent_columns), key=row_key)

    def render_table(self) -> None:
        t = self.query_one("#agents", DataTable)
        rows = self.visible()
        names = {v.key: view.agent_name(v) for v, _ in rows if isinstance(v, AgentView)}
        sig = [(v.key, v.status, int(time.time() - v.row["updated_at"]), v.row["metrics"], depth)
               if isinstance(v, RunView) else
               (v.key, names[v.key], v.status, v.quiet, tuple(v.signals), v.row["last_activity_at"], v.row["last_update"], v.objective,
                v.row["last_tool_detail"], int(v.age), v.key in self.collapsed, depth,
                int(v.report_stale_s or 0) // 60, (v.in_tool or {}).get("since"), v.needs_user) for v, depth in rows]
        if sig == self._sig:
            return
        self._sig = sig
        cur_key = self.selected
        t.clear()
        for v, depth in rows:
            if isinstance(v, RunView):
                self.add_run_row(t, v, depth)
                continue
            r = v.row
            if depth:
                name = Text("  " * (depth - 1) + " └ ", style="dim")
                name.append(names[v.key], style="italic")
            else:
                fold = "▸ " if v.key in self.collapsed and v.children else ("▾ " if v.children else "  ")
                name = Text(fold, style="dim")
                name.append(names[v.key], style="bold")
                if v.children:
                    name.append(f" [{v.running_children}/{len(v.children)}]", style="cyan")
            wait = None
            top = next((x for x in v.signals if x.code not in ("needs-input", "children", "waiting-child")), None)
            if v.open_blockers:
                wait = Text("■ " + v.open_blockers[-1]["description"], style="red", overflow="ellipsis", no_wrap=True)
            elif v.background:
                first = v.background[0]
                more = f" +{len(v.background) - 1}" if len(v.background) > 1 else ""
                wait = Text(f"◐ {first.get('type')}: {first.get('description')}{more}", style="green",
                            overflow="ellipsis", no_wrap=True)
            elif v.status == "waiting" and r["observed_wait"]:
                wait = Text(r["observed_wait"], style="yellow", overflow="ellipsis", no_wrap=True)
            elif r["waiting_for"]:   # what the agent says it needs beats a generic "turn finished"
                wait = Text("◇ " + r["waiting_for"], style="yellow" if v.status == "idle" else "dim",
                            overflow="ellipsis", no_wrap=True)
            elif r["observed_wait"] and v.status in ("idle", "waiting"):
                wait = Text(r["observed_wait"], style="dim", overflow="ellipsis", no_wrap=True)
            elif top is not None:
                wait = Text(f"⚑ {top.text}", style=LEVEL_STYLE[top.level], overflow="ellipsis", no_wrap=True)
            elif v.running_children and v.status in ("working", "idle"):
                wait = Text(f"{v.running_children} subagent(s)", style="cyan")
            obs = None
            running = time.time() - v.in_tool["since"] if v.in_tool else 0
            if v.in_tool and running >= 30:   # one tool call still running: say so, and for how long
                obs = Text(f"⏳ {human_age(running)} {v.in_tool['tool']}", style="bold cyan")
                if v.in_tool["detail"]:
                    obs.append(f" {v.in_tool['detail']}", style="cyan")
                obs.overflow = "ellipsis"
                obs.no_wrap = True
            elif r["last_tool"]:
                obs = Text(f"{r['last_tool']}", style="bold dim")
                if r["last_tool_detail"]:
                    obs.append(f" {r['last_tool_detail']}", style="dim")
                obs.overflow = "ellipsis"
                obs.no_wrap = True
            age = Text(human_age(v.age), style="magenta" if v.status == "stale" else ("yellow" if v.quiet else "dim"))
            task = dim(r["current_task"])
            if v.report_stale_s and r["current_task"]:   # the agent's summary is behind what it is doing
                task = Text(f"↻{human_age(v.report_stale_s)} ", style="yellow", overflow="ellipsis", no_wrap=True)
                task.append(r["current_task"], style="dim italic")
            self.add_agent_cells(t, v.key, styled_status(v), age, name, dim(view.project_label(r)),
                                 dim(v.original_objective, "(not registered)"), task,
                                 dim(r["next_action"]), wait or dim(None), obs or dim(None))
        if rows:
            keys = [v.key for v, _ in rows]
            idx = keys.index(cur_key) if cur_key in keys else 0
            t.move_cursor(row=idx, animate=False)
            self.selected = keys[idx]
        else:
            self.selected = None

    def add_run_row(self, t: DataTable, rv: RunView, depth: int) -> None:
        r = rv.row
        name = Text("  " * max(0, depth - 1) + (" └ " if depth else "  "), style="dim")
        name.append("◷ " + (r["name"] or r["run_id"]), style="bold green" if rv.is_active else "")
        bar = Text()
        if r["epoch"] is not None:
            bar.append(f"{r['epoch']}/{r['total_epochs'] or '?'} ", style="bold")
            bar.append(runs.progress_bar(r["epoch"], r["total_epochs"], 8), style="green")
        elif r["step"] is not None:
            bar.append(f"step {r['step']}")
        spark = Text(runs.sparkline(runs.series(self.conn, r["run_id"], rv.pm)) if rv.pm else "", style="cyan")
        timing = None
        if rv.eta_s is not None:
            timing = f"ETA {human_age(rv.eta_s)} · {human_age(rv.epoch_s)}/ep"
        elif rv.epoch_s:
            timing = f"{human_age(rv.epoch_s)}/epoch"
        att = None
        if rv.signals:
            level, text = rv.signals[0]
            att = Text(f"⚑ {text}", style=LEVEL_STYLE[level], overflow="ellipsis", no_wrap=True)
        others = "  ".join(f"{k} {runs.fmt_metric(v)}" for k, v in rv.latest.items() if k != rv.pm)
        age = Text(human_age(time.time() - r["updated_at"]), style="magenta" if rv.status == "stalled" else "dim")
        best = Text(runs.describe_short(rv), overflow="ellipsis", no_wrap=True,
                    style="bold green" if rv.beat_target else "")
        self.add_agent_cells(t, rv.key, run_status(rv), age, name, bar, best, spark,
                             dim(timing), att or dim(None), dim(others or None))

    @on(DataTable.RowHighlighted, "#agents")
    def _highlight(self, ev: DataTable.RowHighlighted) -> None:
        if ev.row_key and ev.row_key.value != self.selected:
            self.selected = ev.row_key.value
            self._detail_sig = None
            self.render_detail()

    def render_detail(self) -> None:
        rv = self.runs_by_key.get(self.selected or "")
        if rv is not None:
            sig = (rv.key, rv.row["updated_at"], rv.status, int(time.time()) // 5)
            if sig != self._detail_sig:
                self._detail_sig = sig
                self.query_one("#overview", Static).update(self.run_overview(rv))
                self.render_run_events(rv)
            return
        v = self.by_key.get(self.selected or "")
        ov = self.query_one("#overview", Static)
        if not v:
            sig = ("empty", bool(self.roots))
            if sig != self._detail_sig:
                self._detail_sig = sig
                self.query_one("#events", DataTable).clear()
                message = ("No matching sessions." if self.roots
                           else "No sessions yet. Start Claude Code or Codex with the Agent Tower hooks installed.")
                ov.update(Text(message, style="dim"))
            return
        sig = (v.key, view.agent_name(v), v.row["last_activity_at"], v.row["last_report_at"], v.status, int(v.age) // 5, len(v.background),
               tuple(v.signals), v.running_children)
        if sig == self._detail_sig:
            return
        self._detail_sig = sig
        ov.update(self.overview(v))
        self.render_events(v)

    def needs_you_panel(self, v: AgentView) -> Panel | None:
        """What the session is asking you, shown first in the detail pane: blocker, open prompt or
        question, what it said it is waiting for, and the end of its last message (where the question
        usually is)."""
        if not v.needs_user:
            return None
        r = v.row
        t = Text()

        def line(label: str, body: str, style: str = "") -> None:
            if t:
                t.append("\n")
            t.append(f"{label:<10}", style="bold yellow")
            t.append(body, style=style)

        for b in v.open_blockers:
            line("blocked", b["description"], "red")
        if v.in_tool and v.in_tool["tool"] in view.USER_INPUT_TOOLS:
            line("asking", f"{v.in_tool['tool']}  {v.in_tool['detail'] or ''}")
        elif v.status == "waiting" and r["observed_wait"]:
            line("prompt", r["observed_wait"])
        if r["waiting_for"]:
            line("needs", r["waiting_for"], "bold")
        if r["last_message"]:
            msg = r["last_message"].strip()
            tail = msg if len(msg) <= 600 else "…" + msg[-600:]
            line("last said", tail, "italic")
        if not t:
            line("needs", "turn finished; no question recorded (g to go to the pane)", "dim")
        return Panel(t, title="[bold black on yellow] ◆ NEEDS YOU [/]", title_align="left",
                     border_style="yellow", padding=(0, 1))

    def overview(self, v: AgentView) -> Group:
        r = v.row
        c = self.conn
        obj = c.execute("SELECT * FROM objectives WHERE agent_key=?", (v.key,)).fetchone()
        revs = c.execute("SELECT * FROM objective_revisions WHERE agent_key=? ORDER BY id", (v.key,)).fetchall()
        tasks = c.execute("SELECT * FROM tasks WHERE agent_key=? ORDER BY id DESC LIMIT 12", (v.key,)).fetchall()

        head = Text()
        head.append_text(styled_status(v))
        head.append(f"  {view.agent_name(v)}", style="bold")
        head.append(f"   {r['key']}", style="dim")
        if r["tmux_pane"]:
            head.append(f"   tmux {r['tmux_pane']}", style="cyan")
        if r["pid"]:
            head.append(f"   pid {r['pid']}{'' if v.alive else ' (gone)'}", style="dim" if v.alive else "red")

        o = Table.grid(padding=(0, 1))
        o.add_column(style="bold", width=12 if self._compact else 18)
        o.add_column(ratio=1)
        o.add_row("Original objective", Text(obj["original"]) if obj else Text("not registered", style="dim"))
        if obj and obj["current"] != obj["original"]:
            o.add_row("Current objective", Text(obj["current"], style="yellow"))
        if obj and obj["success_criteria"]:
            o.add_row("Success criteria", obj["success_criteria"])
        if len(revs) > 1:
            o.add_row("Revisions", Text("\n".join(f"{datetime.fromtimestamp(x['at']):%m-%d %H:%M} {x['objective']}"
                                                  f"  ({x['reason'] or ''})" for x in revs[1:]), style="dim"))
        parent = self.by_key.get(r["parent_key"] or "")
        if parent:
            o.add_row("Parent", f"{view.agent_name(parent)}  ({parent.status})  {parent.objective or ''}")

        rep = Table.grid(padding=(0, 1))
        rep.add_column(style="dim", width=12)
        rep.add_column(ratio=1)
        rep.add_row("status", r["reported_status"] or "—")
        rep.add_row("task", r["current_task"] or "—")
        rep.add_row("next", r["next_action"] or "—")
        rep.add_row("waiting", r["waiting_for"] or "—")
        rep.add_row("progress", r["progress_summary"] or "—")
        if v.report_stale_s:
            rep.add_row("updated", Text(f"{human_age(v.report_stale_s)} ago · out of date (tools ran since)",
                                        style="bold yellow"))
        else:
            rep.add_row("updated", human_age(time.time() - r["last_report_at"]) + " ago" if r["last_report_at"] else "never")
        if r["last_message"]:
            rep.add_row("last said", Text(" ".join(r["last_message"].split())[:240], style="italic"))
        if v.open_blockers:
            rep.add_row(Text("BLOCKED", style="bold red"),
                        Text("\n".join(b["description"] for b in v.open_blockers), style="red"))

        ob = Table.grid(padding=(0, 1))
        ob.add_column(style="dim", width=12)
        ob.add_column(ratio=1)
        if v.background:
            ob.add_row("background", Text("\n".join(f"◐ {t.get('type')}: {t.get('description')}" for t in v.background),
                                          style="green"))
        elif r["observed_wait"]:
            ob.add_row("waiting on", r["observed_wait"])
        ob.add_row("state", f"{r['status']}" + ("  (no events for " + human_age(v.age) + ")" if v.quiet else ""))
        if v.in_tool:
            ob.add_row("running", Text(f"{v.in_tool['tool']} for {human_age(time.time() - v.in_tool['since'])}"
                                       f"  {v.in_tool['detail'] or ''}", style="cyan"))
        ob.add_row("last tool", f"{r['last_tool'] or '—'}  {r['last_tool_detail'] or ''}")
        ob.add_row("last ok", human_age(time.time() - r["last_tool_ok_at"]) + " ago" if r["last_tool_ok_at"] else "—")
        ob.add_row("tools", f"{r['tool_calls']} calls, {r['tool_failures']} failed")
        if r["last_tool_error"]:
            ob.add_row("last error", Text(r["last_tool_error"], style="red"))
        ob.add_row("project", f"{r['project_path'] or '—'}  {('@' + r['git_branch']) if r['git_branch'] else ''}")
        ob.add_row("started", f"{datetime.fromtimestamp(r['started_at']):%m-%d %H:%M}  ({human_age(time.time() - r['started_at'])})")
        if r["ended_at"]:
            ob.add_row("ended", f"{datetime.fromtimestamp(r['ended_at']):%m-%d %H:%M}  reason={r['end_reason']}")
        if r["last_prompt"]:
            ob.add_row("last prompt", Text(" ".join(r["last_prompt"].split())[:300], style="italic"))

        reported = Text("AGENT SAYS", style="bold underline")
        observed = Text("OBSERVED (hooks)", style="bold underline")
        if self._compact:
            activity = Group(reported, rep, Text(), observed, ob)
        else:
            cols = Table.grid(expand=True, padding=(0, 3))
            cols.add_column(ratio=1)
            cols.add_column(ratio=1)
            cols.add_row(reported, observed)
            cols.add_row(rep, ob)
            activity = cols

        parts = [head, Text()]
        ask = self.needs_you_panel(v)
        if ask is not None:
            parts += [ask, Text()]
        parts += [o, Text()]
        if v.signals:
            st = Text()
            for x in v.signals:
                st.append(f"⚑ {x.code:<13}", style=LEVEL_STYLE[x.level])
                st.append(f" {x.text}\n")
            parts += [Text("SIGNALS", style="bold underline"), st]
        parts.append(activity)
        if v.children:
            ch = Table(box=None, padding=(0, 1), show_header=True, header_style="dim")
            for col in ("", "subagent", "objective / task", "last"):
                ch.add_column(col)
            for x in v.children:
                icon, style = STATUS_STYLE.get(x.status, ("?", ""))
                ch.add_row(Text(icon, style=style), x.row["agent_type"] or "subagent",
                           x.objective or x.row["current_task"] or (x.row["last_tool_detail"] or ""),
                           human_age(x.age))
            agg = Counter(x.status for x in v.children)
            summary = "  ".join(f"{STATUS_STYLE[k][0]} {n} {k}" for k, n in agg.most_common())
            parts += [Text(), Text(f"SUBAGENTS  {summary}", style="bold underline"), ch]
        files = c.execute("SELECT path, edits, last_at FROM files_changed WHERE agent_key=? ORDER BY last_at DESC",
                          (v.key,)).fetchall()
        if files:
            home = os.path.expanduser("~")
            proj = (r["project_path"] or "").rstrip("/") + "/"
            ft = Text()
            for f in files[:15]:
                path = f["path"]
                path = path[len(proj):] if proj != "/" and path.startswith(proj) else path.replace(home, "~", 1)
                ft.append(f"{f['edits']:>3}× ", style="dim")
                ft.append(path)
                ft.append(f"  {human_age(time.time() - f['last_at'])} ago\n", style="dim")
            if len(files) > 15:
                ft.append(f"… {len(files) - 15} more\n", style="dim")
            parts += [Text(), Text(f"FILES CHANGED  {len(files)} (Edit/Write only)", style="bold underline"), ft]
        if tasks:
            tt = Text()
            for x in tasks:
                mark = {"completed": ("✓", "green"), "failed": ("✗", "red")}.get(x["status"], ("○", "yellow"))
                tt.append(f"{mark[0]} ", style=mark[1])
                tt.append(x["title"])
                if x["outcome"]:
                    tt.append(f" — {x['outcome']}", style="dim")
                tt.append("\n")
            parts += [Text(), Text("TASKS", style="bold underline"), tt]
        return Group(*parts)

    def run_overview(self, rv: RunView) -> Group:
        r = rv.row
        head = Text()
        head.append_text(run_status(rv))
        head.append(f"  {r['name'] or r['run_id']}", style="bold")
        if r["name"] and r["name"] != r["run_id"]:
            head.append(f"   {r['run_id']}", style="dim")
        owner = self.by_key.get(r["session_key"] or "")
        if owner:
            head.append(f"   session: {view.agent_name(owner)}", style="cyan")
        info = Table.grid(padding=(0, 1))
        info.add_column(style="bold", width=14)
        info.add_column(ratio=1)
        if r["epoch"] is not None:
            info.add_row("Progress", f"{runs.progress_bar(r['epoch'], r['total_epochs'], 30)}  epoch {r['epoch']}"
                                     f"/{r['total_epochs'] or '?'}" + (f"  step {r['step']}" if r["step"] else ""))
        if rv.epoch_s:
            info.add_row("Timing", f"{human_age(rv.epoch_s)} per epoch" +
                         (f", ETA {human_age(rv.eta_s)}" if rv.eta_s is not None else ""))
        info.add_row("Started", f"{datetime.fromtimestamp(r['started_at']):%m-%d %H:%M}  "
                                f"(last update {human_age(time.time() - r['updated_at'])} ago)")
        if r["target"] is not None:
            info.add_row("Score to beat", Text(f"{r['primary_metric']} {runs.fmt_metric(r['target'])}" +
                                               ("  ✓ beaten" if rv.beat_target else ""),
                                               style="bold green" if rv.beat_target else ""))
        if r["link"]:
            info.add_row("Link", Text(r["link"], style="underline cyan"))
        if r["note"]:
            info.add_row("Note", r["note"])
        mt = Table(box=None, padding=(0, 2), header_style="dim")
        for col in ("metric", "latest", "best", "@epoch", "trend"):
            mt.add_column(col)
        names = sorted(rv.latest, key=lambda k: (k != rv.pm, k))
        for k in names:
            b = rv.best.get(k) or {}
            mt.add_row(Text(k, style="bold" if k == rv.pm else ""), runs.fmt_metric(rv.latest.get(k)),
                       runs.fmt_metric(b.get("value")), str(b.get("epoch") if b.get("epoch") is not None else "—"),
                       Text(runs.sparkline(runs.series(self.conn, r["run_id"], k), 40), style="cyan"))
        parts = [head, Text(), info, Text()]
        if rv.signals:
            st = Text()
            for level, text in rv.signals:
                st.append(f"⚑ {text}\n", style=LEVEL_STYLE[level])
            parts += [Text("SIGNALS", style="bold underline"), st]
        parts += [Text("METRICS", style="bold underline"), mt]
        return Group(*parts)

    def render_run_events(self, rv: RunView) -> None:
        t = self.query_one("#events", DataTable)
        t.clear()
        rows = self.conn.execute("SELECT ts, epoch, step, metrics FROM run_points WHERE run_id=? ORDER BY id DESC"
                                 " LIMIT 300", (rv.row["run_id"],)).fetchall()
        for p in rows:
            import json as _json
            m = _json.loads(p["metrics"] or "{}")
            t.add_row(Text(f"{datetime.fromtimestamp(p['ts']):%H:%M:%S}", style="dim"), Text("run", style="green"),
                      f"epoch {p['epoch']}" if p["epoch"] is not None else f"step {p['step'] or ''}",
                      "  ".join(f"{k}={runs.fmt_metric(v)}" for k, v in m.items()))

    def render_events(self, v: AgentView) -> None:
        t = self.query_one("#events", DataTable)
        t.clear()
        keys = [v.key] + [c.key for c in v.children]
        q = ",".join("?" * len(keys))
        rows = self.conn.execute(
            f"SELECT ts, source, event_type, summary, agent_key FROM events WHERE agent_key IN ({q})"
            " ORDER BY ts DESC LIMIT 300", keys).fetchall()
        colors = {"hook": "blue", "mcp": "green", "inferred": "magenta"}
        for e in rows:
            et = Text(e["event_type"], style="red" if "Failure" in e["event_type"] else "")
            summ = e["summary"] or ""
            if e["agent_key"] != v.key:
                summ = f"[{self.by_key[e['agent_key']].row['agent_type'] if e['agent_key'] in self.by_key else 'sub'}] " + summ
            t.add_row(Text(f"{datetime.fromtimestamp(e['ts']):%H:%M:%S}", style="dim"),
                      Text(e["source"], style=colors.get(e["source"], "")), et, summ)

    # --------------------------------------------------------- actions ----
    def _rerender(self):
        self._sig = None
        self.refresh_data()

    def action_cycle_filter(self):
        self.flt = view.FILTERS[(view.FILTERS.index(self.flt) + 1) % len(view.FILTERS)]
        self._rerender()

    def action_needs_you(self):
        self.flt = "all" if self.flt == "needs-you" else "needs-you"
        self._rerender()

    def action_set_filter(self, i: int):
        self.flt = view.FILTERS[i]
        self._rerender()

    def action_cycle_sort(self):
        self.sort = view.SORTS[(view.SORTS.index(self.sort) + 1) % len(view.SORTS)]
        self._rerender()

    def action_toggle_children(self):
        k = self.selected
        if k in self.runs_by_key:
            k = self.runs_by_key[k].row["session_key"]
        if k and k in self.by_key:
            v = self.by_key[k]
            if not v.children and v.row["parent_key"]:
                k = v.row["parent_key"]
                self.selected = k
            self.collapsed ^= {k}
            self._rerender()

    def action_toggle_all(self):
        parents = {k for k, v in self.by_key.items() if v.children}
        self.collapsed = set() if self.collapsed >= parents else parents
        self._rerender()

    def action_toggle_hidden(self):
        self.show_old = not self.show_old
        self.notify("showing finished sessions, subagents and runs" if self.show_old
                    else "hiding finished (h to show)", timeout=2)
        self._rerender()

    def action_toggle_detail(self):
        hidden = self.query_one("#detail").toggle_class("-hidden").has_class("-hidden")
        self.query_one("#agents").set_class(hidden, "-full")

    def action_events(self):
        self.query_one("#detail").remove_class("-hidden")
        self.query_one("#agents").remove_class("-full")
        self.query_one(TabbedContent).active = "tab-events"

    def action_overview(self):
        self.query_one(TabbedContent).active = "tab-overview"

    DEMO_MOODS = [None, "working", "background", "idle", "needs"]

    def action_bird_demo(self):
        """b cycles the bird through every mood (to preview Piskel drawings), then back to live."""
        bv = self.query_one(BirdView)
        bv.demo = self.DEMO_MOODS[(self.DEMO_MOODS.index(bv.demo) + 1) % len(self.DEMO_MOODS)]
        if bv.demo:
            bv.bird.set_mood(bv.demo == "needs", 2 if bv.demo == "working" else 0, 1 if bv.demo == "background" else 0)
        self.notify(f"bird: {bv.demo or 'live mood'}", timeout=2)
        self._rerender()

    def action_toggle_anim(self):
        b = self.query_one(BirdView)
        b.enabled = not b.enabled
        b.update_visibility(self.size.width)
        b._last = None

    def action_refresh(self):
        self._rerender()

    def _selected_session(self) -> AgentView | None:
        """The top-level session behind the selected row (runs and subagents map to their session)."""
        sel = self.selected or ""
        if sel in self.runs_by_key:
            sel = self.runs_by_key[sel].row["session_key"] or ""
        v = self.by_key.get(sel)
        while v and v.row["kind"] == "subagent" and v.row["parent_key"] in self.by_key:
            v = self.by_key[v.row["parent_key"]]
        return v

    def action_kill(self):
        """Press k twice within 3s to send SIGTERM to the selected agent process."""
        v = self._selected_session()
        pid = v.row["pid"] if v else None
        if not v or not pid or not v.alive:
            self._kill_armed = None
            why = ("no dedicated agent process recorded" if v and not pid
                   else "its agent process is already gone" if v else "no session selected")
            self.notify(f"can't kill: {why}", severity="warning")
            return
        name = v.original_objective or v.key
        armed = getattr(self, "_kill_armed", None)
        if not armed or armed[0] != v.key or time.time() - armed[1] > 3:
            self._kill_armed = (v.key, time.time())
            self.notify(f"press k (or kill) again to kill pid {pid}: {name[:60]}", severity="warning", timeout=3)
            return
        self._kill_armed = None
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            self.notify(f"kill {pid}: {e}", severity="error")
            return
        self.notify(f"sent SIGTERM to pid {pid} ({name[:60]})", timeout=4)
        self._rerender()

    @on(Button.Pressed, "#actions Button")
    def _action_button(self, event: Button.Pressed) -> None:
        action = {f"btn-{bid}": a for bid, _, a in ACTIONS}.get(event.button.id or "")
        if action:
            getattr(self, f"action_{action}")()

    def _send_to_pane(self, text: str, what: str) -> None:
        """Type `text` and Enter into the selected session's pane."""
        v = self._selected_session()
        pane = v.row["tmux_pane"] if v else None
        if not v or not pane or v.alive is False:
            why = ("no session selected" if not v else "no tmux pane known for this session" if not pane
                   else "its agent process is gone")
            self.notify(f"can't send {what}: {why}", severity="warning")
            return
        r = subprocess.run(["tmux", "send-keys", "-t", pane, "-l", text], capture_output=True, text=True)
        if r.returncode == 0:
            r = subprocess.run(["tmux", "send-keys", "-t", pane, "Enter"], capture_output=True, text=True)
        if r.returncode:
            self.notify(f"tmux: {r.stderr.strip()}", severity="error")
            return
        name = v.original_objective or v.key
        self.notify(f"sent {what} to {pane} ({name[:50]})", timeout=3)

    def action_nudge_continue(self):
        self._send_to_pane("continue", "continue")

    def action_nudge_report(self):
        self._send_to_pane(STATUS_REPORT_PROMPT, "status report request")

    def action_goto_pane(self):
        if not os.environ.get("TMUX"):
            self.notify("dashboard is not inside tmux", severity="warning")
            return
        v = self._selected_session()
        pane = v.row["tmux_pane"] if v and v.is_active else None
        if v and v.is_active and not pane:
            from .codex_panes import find_pane

            pane = find_pane(v.row["session_id"])
        if not pane:
            self.notify("no tmux pane known for this session", severity="warning")
            return
        r = subprocess.run(["tmux", "switch-client", "-t", pane], capture_output=True, text=True)
        if r.returncode == 0:
            subprocess.run(["tmux", "select-window", "-t", pane], capture_output=True)
            subprocess.run(["tmux", "select-pane", "-t", pane], capture_output=True)
        else:
            self.notify(f"tmux: {r.stderr.strip()}", severity="error")


def run(cfg: Config | None = None, all_workspaces: bool = False) -> None:
    cfg = cfg or load_config()
    setup_logging(cfg)
    tower = Tower(cfg)
    # Started inside a configured workspace folder: only its sessions; elsewhere: everything outside them.
    if cfg.workspaces and not all_workspaces:
        tower.workspace = workspace_for(os.getcwd(), cfg.workspaces)
    tower.run()


if __name__ == "__main__":
    run()
