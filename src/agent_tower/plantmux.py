"""Opening and closing the plan pane in tmux. Kept free of Textual so hooks can import it cheaply."""
from __future__ import annotations

import os
import subprocess

PANE_OPT = "@tower_plan_for"
WIDTH = 46


def _tmux(*args: str) -> str:
    r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
    return r.stdout.strip() if r.returncode == 0 else ""


def pane_for(target: str) -> str | None:
    """The plan pane already open beside `target`, or None."""
    for line in _tmux("list-panes", "-a", "-F", f"#{{pane_id}} #{{{PANE_OPT}}}").splitlines():
        pid, _, owner = line.partition(" ")
        if owner == target:
            return pid
    return None


def open_beside(target: str, width: int = WIDTH) -> str | None:
    """Split the plan pane beside `target` unless one is open there already. Returns the new pane id, or None."""
    if not target or _tmux("show", "-pqv", "-t", target, PANE_OPT) or pane_for(target):
        return None
    new = _tmux("split-window", "-h", "-d", "-l", str(width), "-t", target, "-P", "-F", "#{pane_id}",
                f"agent-tower plan --pane {target}")
    if new:
        _tmux("set", "-p", "-t", new, PANE_OPT, target)
    return new or None


def toggle(pane: str | None, width: int = WIDTH) -> int:
    """Open the plan pane beside `pane` (default: this pane), or close it when it is already open."""
    target = pane or os.environ.get("TMUX_PANE")
    if not target:
        print("agent-tower plan --toggle: not inside tmux, and no --pane given")
        return 2
    if _tmux("show", "-pqv", "-t", target, PANE_OPT):      # toggled from inside the plan pane itself
        _tmux("kill-pane", "-t", target)
        return 0
    existing = pane_for(target)
    if existing:
        _tmux("kill-pane", "-t", existing)
        return 0
    if not open_beside(target, width):
        print(f"agent-tower plan --toggle: could not split pane {target}")
        return 1
    return 0
