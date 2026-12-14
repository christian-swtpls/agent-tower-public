"""`agent-tower plan`: the plan pane. A Textual view of one agent's steps, refreshed from the DB every second.

Off until you open it: `agent-tower plan --toggle` splits it beside the agent's tmux pane and closes it again.
Bind it once in ~/.tmux.conf:  bind P run-shell "agent-tower plan --toggle --pane '#{pane_id}'"
"""
from __future__ import annotations

import os
import subprocess
from contextlib import closing

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from . import db, plan
from .plantmux import toggle  # noqa: F401  (the tmux side lives there, free of Textual, for hooks)

C = {
    "done": "#5cc48d", "now": "#6aa8ff", "todo": "#5a606c", "stale": "#e8a33d",
    "blocked": "#f07272", "dropped": "#5a606c", "text": "#e6e8ec", "muted": "#9aa1ad",
    "dim": "#7c8491", "rail": "#2e333d",
}
ICON = {"done": "✓", "now": "●", "todo": "○", "stale": "◷", "blocked": "!", "dropped": "◌"}


def agent_in_pane(conn, pane: str | None) -> str | None:
    if not pane:
        return None
    r = conn.execute("SELECT key FROM agents WHERE tmux_pane=? AND kind='session' AND ended_at IS NULL"
                     " ORDER BY last_hook_at DESC LIMIT 1", (pane,)).fetchone()
    return r["key"] if r else None


# ---------------------------------------------------------------- rendering helpers

def wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        while len(w) > width:              # a single very long word (a path, a URL)
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(w[:width])
            w = w[width:]
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        lines.append(cur)
    return lines or [""]


def cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(n - 1, 0)] + "…"


def bar(done: int, total: int, width: int, color: str) -> Text:
    filled = round(width * done / total) if total else 0
    t = Text("━" * filled, style=color)
    t.append("━" * (width - filled), style=C["rail"])
    return t


class Tabs(Static):
    def show(self, views: list[dict], sel: str | None):
        """One line: the selected agent by name first, then the others as dots with counts, `+N` past the edge."""
        w = max(20, self.size.width or 40)
        order = [v for v in views if v["key"] == sel] + [v for v in views if v["key"] != sel]
        t = Text()
        for i, v in enumerate(order):
            chip = Text(" ● ", style=C.get(v["worst"], C["todo"]))
            if v["key"] == sel:
                chip.append(cut(v["name"], 22) + " ", style=f"bold underline {C['text']}")
            chip.append(f"{v['done']}/{v['total']}", style=C["muted"] if v["key"] == sel else C["dim"])
            if v["needs_you"]:
                chip.append("!", style=f"bold {C['blocked']}")
            rest = len(order) - i - 1
            if i and len(t) + len(chip) + (len(f" +{rest}") if rest else 0) > w:
                t.append(f" +{len(order) - i}", style=C["dim"])
                break
            t.append_text(chip)
        self.update(t)


class Header(Static):
    def show(self, v: dict | None, show_dropped: bool):
        w = max(20, self.size.width or 40)
        t = Text()
        if not v:
            t.append("PLAN\n", style=f"bold {C['muted']}")
            t.append("No agent in this pane yet. ←/→ shows other agents.", style=C["dim"])
            self.update(t)
            return
        src = cut(v["source"], w - 6)
        t.append("PLAN", style=f"bold {C['muted']}")
        t.append(" " * max(1, w - 4 - len(src)) + src + "\n", style=C["dim"])
        for line in wrap(v["objective"], w)[:3]:
            t.append(line + "\n", style=f"bold {C['text']}")
        label = f"  {v['done']} of {v['total']}"
        t.append_text(bar(v["done"], v["total"], max(4, w - len(label)), C["done"]))
        t.append(label, style=C["muted"])
        if v["revision"]:
            t.append("\n" + v["revision"], style=C["dim"])
            t.append(" · d " + ("hide" if show_dropped else "show"), style=C["dim"])
        self.update(t)


class Step(Widget, can_focus=True):
    DEFAULT_CSS = """
    Step { height: auto; padding: 0 1; }
    Step:focus { outline-left: tall #6aa8ff; }
    Step:hover { outline-left: tall #3a404b; }
    """

    def __init__(self, step: dict, last: bool, expanded: bool):
        super().__init__()
        self.step, self.last, self.expanded, self.frame = step, last, expanded, 0

    def on_click(self):
        self.app.toggle_step(self)

    def render(self) -> Text:
        s, st = self.step, self.step["status"]
        w = max(20, self.size.width or 40)
        rail = Text("│ ", style=C["done"] if st == "done" else C["rail"]) if not self.last else Text("  ")
        icon = "◉" if st == "now" and self.frame % 2 else ICON.get(st, "○")
        title_style = {"done": C["text"], "todo": C["muted"], "dropped": f"strike {C['dim']}"}.get(
            st, f"bold {C['text']}")
        time_col = C[st] if st in ("stale", "blocked") else C["muted"]
        tw = w - 2 - len(s["time"]) - 1
        t = Text()
        for i, line in enumerate(wrap(s["title"], tw)):
            t.append_text(Text(icon + " ", style=f"bold {C.get(st, C['todo'])}") if i == 0 else rail.copy())
            t.append(line, style=title_style)
            if i == 0 and s["time"]:
                t.append(" " * (tw - len(line) + 1) + s["time"], style=time_col)
            t.append("\n")
        body = w - 4
        if s.get("note"):
            for line in wrap(s["note"], body)[:4]:
                t.append_text(rail.copy())
                t.append("  " + line + "\n", style="#f5a3a3" if st == "blocked" else "#f0c27a")
        if s.get("activity"):
            t.append_text(rail.copy())
            t.append("  › ", style=C["now"])
            t.append(cut(s["activity"], body - 2) + "\n", style="#c9cdd4")
        for label, tm in s.get("subs") or []:
            lab = cut("↳ " + label, body - len(tm) - 1)
            t.append_text(rail.copy())
            t.append("  " + lab + " " * max(1, body - len(lab) - len(tm)) + tm + "\n", style=C["muted"])
        if self.expanded:
            for at, ev in s.get("events") or []:
                t.append_text(rail.copy())
                t.append(f"  {at} ", style=C["dim"])
                t.append(cut(ev, body - 7) + "\n", style=C["muted"])
            if not s.get("events"):
                t.append_text(rail.copy())
                t.append("  no tool calls recorded\n", style=C["dim"])
        if not self.last:
            t.append_text(rail.copy())
        t.rstrip()
        return t


# ---------------------------------------------------------------- the app

class PlanPane(App):
    CSS = """
    Screen { background: ansi_default; color: #e6e8ec; }
    Tabs { height: auto; background: ansi_default; }
    Header { height: auto; padding: 1 1; border-bottom: solid #262a33; }
    #steps { padding: 1 0; }
    #help { dock: bottom; height: 1; color: #7c8491; background: ansi_default; padding: 0 1; }
    """
    BINDINGS = [
        Binding("left", "agent(-1)", show=False), Binding("right", "agent(1)", show=False),
        Binding("up", "focus_previous", show=False), Binding("down", "focus_next", show=False),
        Binding("enter", "toggle", show=False), Binding("d", "dropped", show=False),
        Binding("h", "home", show=False), Binding("q", "quit", show=False),
    ]

    def __init__(self, cfg, session: str | None, pane: str | None):
        super().__init__(ansi_color=True)
        self.cfg, self.fixed, self.pane = cfg, session, pane
        self.sel: str | None = None
        self.home: str | None = None
        self.show_dropped = True
        self.expanded: set[tuple[str, str]] = set()
        self.frame = 0
        self.titles: tuple = ()

    def compose(self) -> ComposeResult:
        yield Tabs()
        yield Header()
        yield VerticalScroll(id="steps")
        yield Static("←→ agent  ↑↓ step  ⏎ open  d dropped  q close", id="help")

    def on_mount(self):
        self.reload()
        self.set_interval(1.0, self.reload)
        self.set_interval(0.6, self.pulse)

    def on_resize(self):
        self.call_after_refresh(self.reload)

    def _views(self) -> tuple[list[dict], dict | None]:
        if not self.cfg.db.exists():
            return [], None
        with closing(db.connect(self.cfg.db, readonly=True)) as conn:
            self.home = self.fixed or agent_in_pane(conn, self.pane) or self.home
            keys = plan.agents_with_plans(conn)
            if self.home and self.home not in keys:
                keys.insert(0, self.home)
            if self.sel not in keys:
                self.sel = self.home if self.home in keys else (keys[0] if keys else None)
            views = [v for v in (plan.view(conn, k) for k in keys) if v]
        cur = next((v for v in views if v["key"] == self.sel), None)
        return views, cur

    def reload(self):
        views, v = self._views()
        self.query_one(Tabs).show(views, self.sel)
        self.query_one(Header).show(v, self.show_dropped)
        steps = [s for s in (v["steps"] if v else []) if self.show_dropped or s["status"] != "dropped"]
        titles = (self.sel, tuple((s["title"], s["status"]) for s in steps))
        box = self.query_one("#steps", VerticalScroll)
        if titles == self.titles:                      # same steps: update in place, keep focus and scroll
            for w, s in zip(box.query(Step), steps):
                w.step = s
                w.refresh(layout=True)
            return
        focused = self.focused.step["title"] if isinstance(self.focused, Step) else None
        self.titles = titles
        box.remove_children()
        widgets = [Step(s, i == len(steps) - 1, (self.sel, s["title"]) in self.expanded) for i, s in enumerate(steps)]
        box.mount_all(widgets)
        for w in widgets:
            if w.step["title"] == focused:
                self.call_after_refresh(w.focus)
        self._tmux_mark(v)

    def _tmux_mark(self, v: dict | None):
        """`@plan` on the agent's window (`3/6`, `!` when it needs you), for a status format that wants it."""
        if not (self.pane and v and v["key"] == self.home):
            return
        try:
            mark = f"{v['done']}/{v['total']}" + ("!" if v["needs_you"] else "")
            subprocess.run(["tmux", "set", "-w", "-t", self.pane, "@plan", mark], capture_output=True, timeout=2)
        except Exception:
            pass

    def pulse(self):
        self.frame += 1
        for w in self.query(Step):
            if w.step["status"] == "now":
                w.frame = self.frame
                w.refresh()

    def toggle_step(self, w: Step):
        k = (self.sel, w.step["title"])
        w.expanded = not w.expanded
        (self.expanded.add if w.expanded else self.expanded.discard)(k)
        w.refresh(layout=True)

    def action_toggle(self):
        if isinstance(self.focused, Step):
            self.toggle_step(self.focused)

    def action_agent(self, delta: int):
        views, _ = self._views()
        keys = [v["key"] for v in views]
        if keys:
            i = keys.index(self.sel) if self.sel in keys else 0
            self.sel = keys[(i + delta) % len(keys)]
            self.reload()

    def action_home(self):
        self.sel = self.home
        self.reload()

    def action_dropped(self):
        self.show_dropped = not self.show_dropped
        self.reload()


def run(cfg, session: str | None = None, pane: str | None = None) -> int:
    if os.environ.get("TMUX"):
        os.environ.setdefault("COLORTERM", "truecolor")   # tmux passes 24-bit colour; Textual would fall back to 256
    PlanPane(cfg, session, pane or os.environ.get("TMUX_PANE")).run()
    return 0
