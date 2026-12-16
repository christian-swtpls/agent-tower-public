"""Read local Codex thread names and resolve their tmux panes."""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from collections.abc import Iterable
from contextlib import closing
from uuid import UUID

from .installer import codex_home

_TITLE_ACTIVITY = re.compile(r"^(?:● |[\u2800-\u28ff] |\[ [!.] \] Action Required(?: \| | |$))+")


def find_pane(session_id: str) -> str | None:
    """Find a unique live Codex pane by terminal title. Use only for navigation."""
    try:
        if str(UUID(session_id)) != session_id:
            return None
        result = subprocess.run(
            ["tmux", "list-panes", "-a", "-F", "#{pane_id}\t#{pane_current_command}\t#{pane_title}"],
            capture_output=True, text=True, timeout=1, check=True,
        )
    except (ValueError, OSError, subprocess.SubprocessError):
        return None

    titles = {}
    for line in result.stdout.splitlines():
        fields = line.split("\t", 2)
        if len(fields) == 3 and fields[1] in ("codex", "node"):   # node: the npm launcher
            titles[fields[0]] = _TITLE_ACTIVITY.sub("", fields[2]).strip()

    # Codex truncates the session-id title item to 32 characters, including the ellipsis.
    id_labels = {session_id, session_id[:29] + "..."}
    ids = {pane for pane, title in titles.items() if id_labels.intersection(title.split(" | "))}
    if ids:
        return next(iter(ids)) if len(ids) == 1 else None

    name = _unique_thread_name(session_id)
    if not name:
        return None
    matches = {pane for pane, title in titles.items() if title == name or title.rsplit(" | ", 1)[0] == name}
    return next(iter(matches)) if len(matches) == 1 else None


def _query_thread_state(sql: str, params: tuple) -> list[tuple]:
    home = codex_home()
    paths = [path for path in home.glob("state_*.sqlite") if path.stem.removeprefix("state_").isdigit()]
    paths.sort(key=lambda path: int(path.stem.removeprefix("state_")), reverse=True)
    for path in paths:
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.2)) as conn:
                return conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            continue
    return []


def thread_names(session_ids: Iterable[str]) -> dict[str, str]:
    """Read current names in one query so edits made with /rename take effect on refresh."""
    keys = list(session_ids)
    if not keys:
        return {}
    return dict(_query_thread_state(
        "SELECT id, name FROM threads WHERE id IN (SELECT value FROM json_each(?)) AND name <> ''",
        (json.dumps(keys),),
    ))


def _unique_thread_name(session_id: str) -> str | None:
    """Older terminals show the thread name without its ID."""
    rows = _query_thread_state(
        "SELECT thread.name FROM threads AS thread WHERE thread.id=? AND thread.archived=0 AND thread.name<>''"
        " AND NOT EXISTS (SELECT 1 FROM threads AS other"
        " WHERE other.name=thread.name AND other.id<>thread.id AND other.archived=0)",
        (session_id,),
    )
    return rows[0][0] if rows else None
