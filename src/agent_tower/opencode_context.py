"""What an opencode session in the Tower is told at its start, so it knows as much as a Claude Code session there.

opencode reads ~/.claude/CLAUDE.md, the guide of the repo it runs in and ~/.claude/skills by itself. Missing next to
Claude Code, and added here to the session's system prompt (through the Tower's plugin):
  * where it runs: a tmux pane the user watches, and which skill is the "side pane" and which the "interactive shell"
  * the guides of the folders above the repo (opencode stops at the repo's root; ~/work/CLAUDE.md is above it)
  * Claude's memory for this folder: the index, with the folder its notes are in
  * the user's standing rules for this session (rules.py); every prompt brings the current list again
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

GUIDE_MAX = 60_000                              # characters of one guide
MEMORY_LINES, MEMORY_MAX = 200, 25_000          # what Claude Code loads of a MEMORY.md

TMUX_NOTE = """\
- You run in tmux pane {pane}, a tab of the user's browser terminal; `$TMUX_PANE` and `tmux` work in your shell. The \
user sees this tab live, and can see panes you open beside it. To see a pane yourself, use `tmux list-panes` and \
`tmux capture-pane -p -t <pane>`, not a browser screenshot.
- "Interactive shell", "shell pane", a login, a password, MFA, sudo, or any command the user must run: load the \
`user-run` skill. It opens a shell beside you with the command typed, and the user presses Enter. Your own shell tool \
has no terminal for the user to type in. Don't open a sign-in web page in place of a command's login.
- When you have the `rune` server's tools (`open_terminal`), the user is looking at OpenCode's web page, not at this \
pane, and a pane beside it stays hidden. For a command the user should see, type into or run, use OpenCode's own \
terminal beside the chat instead: the `interactive-cmd` skill's "OpenCode 2 page" section.
- "Side pane", "plan pane", "todo list": load the `side-plan` skill. Send your steps at the start of work with 3 or \
more steps."""
NO_TMUX_NOTE = "- This session is not in a tmux pane: skills that open a pane beside you do not work here."
BROWSE_NOTE = """\
- Two browsers. The user's own Chrome, on their computer (their logins and windows): the `browse` server's tools \
(`browse_navigate`, `browse_snapshot`, …; load the `browse:browse` skill first). Use it when they say "my browser", \
"my Chrome", "on my Mac/laptop", or for a page only their own logins reach. The tower's Chrome, which the user watches \
in the 🌐 Chrome tab: `chrome-devtools`, for everything else (sign-ins of the tower's tools, local apps, tests). Close \
the tabs you opened in their Chrome when you're done. Not connected: say so and point to the My Chrome panel \
(OpenCode's dock, + → My Chrome); `agent-tower doctor --browse` names what's wrong."""
NOTE = """\
# Where you run: opencode in the Agent Tower

{tmux}
- The skills and guides here were written for Claude Code and apply to you: where they say Claude, read yourself. \
Tools they call `mcp__<server>__<tool>` are named `<server>_<tool>` here (`chrome-devtools_new_page`, \
`agent-tower_agent_set_tab`). Ignore steps that need a tool you don't have, and say so when it matters.
- Claude's artifacts (claude.ai/artifact pages; "the artifact tools", `mcp__claude-artifacts__<tool>`): call \
`agent-tower_claude_artifacts` with `tool` and `arguments`; it makes that call through Claude Code for you.
- Dagu (workflows): the Tower runs its own server; never start another. "Open a dagu" means show a workflow's panel: \
`agent-tower dagu open <name>` (`--start` also runs it, only when asked). `ls ~/.config/agent-tower/workflows` lists them.
- Your shell call blocks the chat until it ends: start what may take longer than 20 s in the background. Search with \
`rg` in the repo you mean, never `grep -r` over a folder full of checkouts.
- When the user says there is a skill for something, look through your skill list for it before asking."""


def repo_root(folder: Path) -> Path | None:
    return next((d for d in (folder, *folder.parents) if (d / ".git").exists()), None)


def main_checkout(root: Path) -> Path:
    """The repo a linked git worktree belongs to (Claude Code keeps one memory for all of them), else `root`."""
    try:
        found = re.fullmatch(r"gitdir:\s*(.+)/\.git/worktrees/[^/]+\s*", (root / ".git").read_text())
    except OSError:   # a normal checkout: .git is a folder
        return root
    return Path(found.group(1)) if found else root


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def guides_above(folder: Path) -> list[tuple[Path, str]]:
    """CLAUDE.md (else AGENTS.md) of each folder above the repo, outermost first. Outside a repo opencode walks all
    the way up itself."""
    root = repo_root(folder)
    found = []
    for parent in reversed(root.parents if root else ()):
        for name in ("CLAUDE.md", "AGENTS.md"):
            if text := read(parent / name):
                found.append((parent / name, text[:GUIDE_MAX]))
                break
    return found


def memory_dir(folder: Path, claude: Path) -> Path:
    return claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder)) / "memory"


def memories(folder: Path, claude: Path) -> list[tuple[Path, str]]:
    """(memory folder, its index) of the folders above, outermost first, then the repo's own. Claude Code loads only
    the last; a seeded workspace keeps its shared notes one level up, and those hold the safety rules."""
    root = repo_root(folder)
    start = main_checkout(root) if root else folder
    found = []
    for place in (*reversed(start.parents), start):
        path = memory_dir(place, claude)
        if text := read(path / "MEMORY.md"):
            found.append((path, "\n".join(text.splitlines()[:MEMORY_LINES])[:MEMORY_MAX]))
    return found


def build(cwd: str | None, pane: str | None, claude: Path | None = None, rules: str | None = None) -> str:
    """`rules`: the user's standing rules (rules.block), last, so the list each prompt brings follows it."""
    return "\n\n".join(p for p in (_build(cwd, pane, claude), rules) if p)


def _build(cwd: str | None, pane: str | None, claude: Path | None = None) -> str:
    claude = claude or Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    tmux = TMUX_NOTE.format(pane=pane) if pane else NO_TMUX_NOTE
    if shutil.which("browse") and os.environ.get("TOWER_BROWSE", "on") != "off":
        tmux += "\n" + BROWSE_NOTE
    parts = [NOTE.format(tmux=tmux)]
    if cwd:
        folder = Path(cwd)
        parts += [f"Instructions from: {path}\n{text}" for path, text in guides_above(folder)]
        if found := memories(folder, claude):
            parts.append(
                "# Memory\n\nNotes kept across sessions, shared with Claude Code here: the user's preferences, "
                "standing decisions and safety rules. Follow them. Each index line names a file in that memory "
                "folder; read the file before acting on its topic. Notes can be out of date: check what they name. "
                "To remember something, write one file per fact in the last folder below, in the format of the files "
                "there, and add its line to that folder's MEMORY.md.")
            parts += [f"Memory index: {path}/MEMORY.md\n{text}" for path, text in found]
    return "\n\n".join(parts)
