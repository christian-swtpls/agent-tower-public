"""Past Claude Code and Codex sessions on this machine, for the Resume picker in the new-tab form.

Read-only. Claude sessions come from their transcripts (~/.claude/projects/<project>/<id>.jsonl), joined with the
Tower's objective and current task when it knows the session. Codex sessions come from Codex's own thread index
(state_*.sqlite). Transcripts can be tens of MB, so only their head and tail are read, cached by size and mtime.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

HOME = Path.home()
CLAUDE_PROJECTS = HOME / ".claude/projects"


def claude_project_dirs():
    """~/.claude/projects plus other Claude accounts next to it (CLAUDE_CONFIG_DIR=~/.claude-<name>)."""
    return [CLAUDE_PROJECTS, *sorted(CLAUDE_PROJECTS.parent.parent.glob(".claude-*/projects"))]
CODEX_HOME = Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
TOWER_DB = Path(os.environ.get("AGENT_TOWER_DB", HOME / ".local/share/agent-tower/tower.db"))
OPENCODE_DB = HOME / ".local/share/opencode/opencode.db"
# OpenCode 2 has a folder of its own (agent_tower.opencode2), with a copy of 1.x's sessions; `models.json` there has the
# names and context windows of its models, in the same shape as the catalog below.
OPENCODE2 = Path(os.environ.get("AGENT_TOWER_OPENCODE2_HOME") or HOME / ".local/share/agent-tower/opencode2")
# opencode's copy of the models.dev catalog: per provider, each model's name, context window and price
OPENCODE_MODELS = Path(os.environ.get("XDG_CACHE_HOME") or HOME / ".cache") / "opencode/models.json"
# Claude and Codex use UUIDs, opencode ses_<letters and digits>
SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_[0-9A-Za-z]{1,64}")
HEAD_BYTES = 256 * 1024
TAIL_BYTES = 256 * 1024
LIMIT = 400
# Prompts that are not the user's own words (hand-backs, notifications, slash-command wrappers, …).
SYNTHETIC = re.compile(r"^\s*(?:<|\[SYSTEM|Caveat:)")
# A patrol's fresh run starts with this (agent_tower.cron.fresh_prompt). The picker leaves those out: the Patrols page
# opens them. A patrol that resumes one of your sessions only adds a later prompt, so that session stays.
PATROL_RUN = "(Scheduled run of cron job "

_claude_cache: dict[Path, tuple[tuple[int, float], dict | None]] = {}


def _lines(path: Path, start: int, size: int) -> list[str]:
    with path.open("rb") as handle:
        handle.seek(start)
        chunk = handle.read(size).decode("utf-8", "replace")
    lines = chunk.splitlines()
    # Drop the partial lines at the cut edges.
    if start > 0 and lines:
        lines = lines[1:]
    if start + size < path.stat().st_size and lines:
        lines = lines[:-1]
    return lines


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text")
    return ""


def _read_claude(path: Path) -> dict | None:
    """cwd, first real prompt and latest custom title of one transcript; None if it holds no user prompt."""
    size = path.stat().st_size
    cwd = branch = first = title = None
    for line in _lines(path, 0, HEAD_BYTES):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("entrypoint") == "opencode":
            return None   # Claude working for an OpenCode 2 session, which is listed itself
        cwd = cwd or entry.get("cwd")
        branch = branch or entry.get("gitBranch")
        if entry.get("type") == "custom-title":
            title = entry.get("customTitle") or title
        if first is None and entry.get("type") == "user" and not entry.get("isSidechain") and not entry.get("isMeta"):
            text = _text((entry.get("message") or {}).get("content")).strip()
            if text and not SYNTHETIC.match(text):
                first = text
    if size > HEAD_BYTES:
        for line in _lines(path, max(HEAD_BYTES, size - TAIL_BYTES), TAIL_BYTES):
            if '"custom-title"' in line:
                try:
                    title = json.loads(line).get("customTitle") or title
                except ValueError:
                    pass
    if not first and not title:
        return None
    return dict(cwd=cwd, branch=branch, first_prompt=first or "", title=title or "")


def claude_sessions() -> list[dict]:
    found = []
    try:
        paths = [path for folder in claude_project_dirs() for path in folder.glob("*/*.jsonl")]
    except OSError:
        return found
    for path in paths:
        if not SESSION_ID.fullmatch(path.stem):
            continue
        try:
            stat = path.stat()
            key = (stat.st_size, stat.st_mtime)
            cached = _claude_cache.get(path)
            if cached is None or cached[0] != key:
                cached = (key, _read_claude(path))
                _claude_cache[path] = cached
        except OSError:
            continue
        if cached[1]:
            found.append(dict(tool="claude", id=path.stem, updated=stat.st_mtime, **cached[1]))
    return found


def codex_sessions() -> list[dict]:
    """Top-level Codex threads with at least a prompt or a name, from the newest state_N.sqlite."""
    databases = sorted(CODEX_HOME.glob("state_*.sqlite"),
                       key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    if not databases:
        return []
    try:
        with closing(sqlite3.connect(f"file:{databases[-1]}?mode=ro", uri=True, timeout=1)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
            name = "name" if "name" in columns else "NULL"
            role = "agent_role IS NULL AND " if "agent_role" in columns else ""
            first = "first_user_message" if "first_user_message" in columns else "''"
            rows = db.execute(
                f"SELECT id, cwd, title, {name}, {first}, git_branch, updated_at FROM threads "
                f"WHERE archived = 0 AND {role}({first} != '' OR {name} IS NOT NULL) "
                f"ORDER BY updated_at DESC LIMIT {LIMIT}").fetchall()
    except sqlite3.Error:
        return []
    return [dict(tool="codex", id=thread, cwd=cwd, branch=branch, updated=float(updated),
                 title=thread_name or "", first_prompt=first_message or title or "")
            for thread, cwd, title, thread_name, first_message, branch, updated in rows]


def opencode_sessions() -> list[dict]:
    """opencode's top-level sessions (child sessions are its subagents)."""
    rows = {}
    for path, table in ((OPENCODE2 / "opencode.db", "session_v2"), (OPENCODE_DB, "session")):
        if not path.exists():
            continue
        try:
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)) as db:
                for row in db.execute(f"SELECT id, directory, title, time_updated FROM {table} WHERE parent_id IS NULL "
                                      f"AND time_archived IS NULL ORDER BY time_updated DESC LIMIT {LIMIT}"):
                    rows.setdefault(row[0], row)   # OpenCode 2's copy of a session is the newer one
        except sqlite3.Error:
            continue
    return [dict(tool="opencode", id=sid, cwd=cwd, branch=None, updated=updated / 1000, title=title or "",
                 first_prompt="") for sid, cwd, title, updated in rows.values()]


def tower_notes() -> dict[str, dict]:
    """Session id -> objective and last task the Tower holds for it."""
    try:
        with closing(sqlite3.connect(f"file:{TOWER_DB}?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(
                "SELECT a.session_id, o.current, a.current_task, a.git_branch FROM agents a "
                "LEFT JOIN objectives o ON o.agent_key = a.key WHERE a.kind = 'session'").fetchall()
    except sqlite3.Error:
        return {}
    return {sid: dict(objective=objective or "", task=task or "", branch=branch) for sid, objective, task, branch in rows}


def _own_title(item: dict) -> str:
    """The session's title, unless it is only the tool's name (the default tab name)."""
    title = (item.get("title") or "").strip()
    return "" if title.lower() in ("claude", "codex", "opencode") else title


def all_sessions(open_ids=frozenset()) -> list[dict]:
    """All tools' sessions, newest first, each with a display label and a lower-case search text."""
    notes = tower_notes()
    items = [item for item in claude_sessions() + codex_sessions() + opencode_sessions()
             if not item["first_prompt"].lstrip().startswith(PATROL_RUN)]
    for item in items:
        note = notes.get(item["id"], {})
        item["objective"] = note.get("objective", "")
        item["task"] = note.get("task", "")
        branch = item.get("branch") or note.get("branch") or ""
        item["branch"] = "" if branch == "HEAD" else branch   # detached or not a repo
        item["cwd"] = item.get("cwd") or ""
        label = _own_title(item) or item["objective"] or item["first_prompt"]
        item["label"] = " ".join(label.split())[:160] or item["id"][:8]
        item["open"] = item["id"] in open_ids
        item["search"] = " ".join((item["tool"], item["title"], item["objective"], item["task"], item["first_prompt"][:500],
                                   item["cwd"], item["branch"], item["id"])).lower()
        item["first_prompt"] = " ".join(item["first_prompt"].split())[:240]
    items.sort(key=lambda item: item["updated"], reverse=True)
    return items[:LIMIT]


def find(tool: str, session_id: str) -> dict | None:
    sessions = claude_sessions() if tool == "claude" else codex_sessions() if tool == "codex" else \
        opencode_sessions() if tool == "opencode" else []
    return next((item for item in sessions if item["id"] == session_id), None)


def tab_name(item: dict) -> str:
    """A tmux-safe tab name: the session's title, else its prompt, cut to 48 characters."""
    text = _own_title(item) or item.get("objective") or item.get("first_prompt") or item["tool"]
    text = re.sub(r"[;\x00-\x1f\x7f]+", " ", " ".join(text.split())).strip()
    return (text[:47] + "…") if len(text) > 48 else (text or item["tool"])


def resume_command(item: dict) -> str:
    # OpenCode on its page first, as the new-tab form opens it (AGENT_TOWER_OPENCODE_VIEW, read by the plugin)
    return {"claude": "claude --resume", "codex": "codex resume",
            "opencode": "AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode -s"}[item["tool"]] + f" {item['id']}"


MODEL = re.compile(r'"model"\s*:\s*"([^"<]+)"')   # skips Claude's "<synthetic>"
CUSTOM_TITLE = re.compile(r'"customTitle"\s*:\s*"((?:[^"\\]|\\.)*)"')
USAGE = re.compile(r'"usage"\s*:\s*\{([^{}]*)')   # Claude: the newest turn's token counts
CODEX_USED = re.compile(r'"last_token_usage"\s*:\s*\{[^{}]*"total_tokens"\s*:\s*(\d+)')
CODEX_WINDOW = re.compile(r'"model_context_window"\s*:\s*(\d+)')
_tail_cache: dict[str, tuple[int, tuple[str | None, str | None, int | None, int | None]]] = {}


def context_window(model: str | None) -> int | None:
    """Tokens of context a Claude model has: 1M for the current models, 200K for Haiku 4.5 and older."""
    if not model or not model.startswith("claude-"):
        return None
    if model.endswith("[1m]"):
        return 1_000_000
    old = re.match(r"claude-(?:\d|[a-z]+-(?:[0-3]|4-[0-5])(?:-|$))", model)
    return 200_000 if old else 1_000_000


def claude_context_used(usage: str) -> int | None:
    """Tokens in the context window after a turn: its input (cached or not) plus what it wrote."""
    counts = dict((key, int(value)) for key, value in re.findall(r'"(\w+_tokens)"\s*:\s*(\d+)', usage))
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    return sum(counts.get(key, 0) for key in keys) if "input_tokens" in counts else None


def context_use(tail: str, model: str | None) -> tuple[int | None, int | None]:
    """(percent of the context window used, tokens in it) from the newest turn in a transcript's tail."""
    used, window = None, None
    if (codex_used := CODEX_USED.findall(tail)) and (codex_window := CODEX_WINDOW.findall(tail)):
        used, window = int(codex_used[-1]), int(codex_window[-1])
    elif (usages := USAGE.findall(tail)) and (window := context_window(model)):
        used = claude_context_used(usages[-1])
    if not used:
        return None, None
    return (min(100, round(100 * used / window)) if window else None), used


def context_percent(tail: str, model: str | None) -> int | None:
    """How full the session's context window is, in percent."""
    return context_use(tail, model)[0]


def short_tokens(n: int | None) -> str | None:
    """A token count for a tab: 850, 94K, 1M (whole numbers; 999,600 is 1M, not 1000K)."""
    if not n:
        return None
    if n < 1000:
        return str(n)
    if round(n / 1000) < 1000:
        return f"{round(n / 1000)}K"
    return f"{round(n / 1_000_000)}M"


def transcript_state(transcript: str | None) -> tuple[str | None, str | None, int | None, int | None]:
    """(model of the newest turn, latest /rename title, context % used, context tokens) from a transcript's tail;
    cached by size."""
    if not transcript:
        return None, None, None, None
    try:
        size = os.path.getsize(transcript)
        cached = _tail_cache.get(transcript)
        if cached and cached[0] == size:
            return cached[1]
        with open(transcript, "rb") as handle:
            handle.seek(max(0, size - TAIL_BYTES))
            tail = handle.read().decode("utf-8", "replace")
    except OSError:
        return None, None, None, None
    models, titles = MODEL.findall(tail), CUSTOM_TITLE.findall(tail)
    title = json.loads(f'"{titles[-1]}"') if titles else None
    model = models[-1] if models else None
    state = (model, title, *context_use(tail, model))
    _tail_cache[transcript] = (size, state)
    return state


def latest_model(transcript: str | None) -> str | None:
    return transcript_state(transcript)[0]


def codex_names(ids) -> dict[str, str]:
    """Codex thread id -> its /rename name."""
    ids = list(ids)
    databases = sorted(CODEX_HOME.glob("state_*.sqlite"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    if not ids or not databases:
        return {}
    try:
        with closing(sqlite3.connect(f"file:{databases[-1]}?mode=ro", uri=True, timeout=1)) as db:
            return dict(db.execute(f"SELECT id, name FROM threads WHERE name IS NOT NULL "
                                   f"AND id IN ({','.join('?' * len(ids))})", ids).fetchall())
    except sqlite3.Error:
        return {}


# Claude Code's own context use per session, saved by `agent-tower statusline` (subscriptions.save_claude_context).
# It is the number Claude compacts by; a transcript says the tokens but not the model's window, so the estimate can be
# off by half. Codex logs its window, opencode's catalog has it: those two keep their own numbers.
CLAUDE_CONTEXT_DIR = HOME / ".local/share/agent-tower/context"


def claude_context(session_id: str) -> int | None:
    try:
        return round(json.loads((CLAUDE_CONTEXT_DIR / f"{session_id}.json").read_text())["pct"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def session_states(session_ids) -> dict[str, dict]:
    """Session id -> {"model", "title", "context"} for live sessions the Tower knows.

    title is the /rename name or None; context is how full the context window is, in percent, or None.
    """
    ids = list(session_ids)
    if not ids:
        return {}
    try:
        with closing(sqlite3.connect(f"file:{TOWER_DB}?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(f"SELECT session_id, transcript_path, model FROM agents WHERE kind = 'session' "
                              f"AND session_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    except sqlite3.Error:
        return {}
    names = codex_names(sid for sid, path, _ in rows if path and "/.codex/" in path)
    opencode = opencode_states([sid for sid, _, _ in rows if sid.startswith("ses_")])
    states = {}
    for session_id, transcript, model in rows:
        latest, title, context, tokens = opencode.get(session_id) or transcript_state(transcript)
        if not session_id.startswith("ses_") and not (transcript and "/.codex/" in transcript):
            exact = claude_context(session_id)
            context = exact if exact is not None else context
        states[session_id] = dict(model=latest or model, title=names.get(session_id) or title, context=context,
                                  tokens=tokens)
    return states


def session_models(session_ids) -> dict[str, str]:
    return {sid: state["model"] for sid, state in session_states(session_ids).items() if state["model"]}


_models_cache: list = [None, {}]   # [mtimes, catalog] of OPENCODE_MODELS and OpenCode 2's


def opencode_catalog() -> dict:
    """provider id -> model id -> {name, limit: {context}, cost: {input, output, cache_read, ...}}; {} without one.

    Read again only when opencode refreshes its copy (it does so in the background)."""
    files = [path for path in (OPENCODE_MODELS, OPENCODE2 / "models.json") if path.exists()]
    try:
        mtimes = [path.stat().st_mtime for path in files]
        if _models_cache[0] != mtimes:
            catalog = {}
            for path in files:
                for provider, info in json.loads(path.read_text()).items():
                    if isinstance(info, dict):
                        catalog[provider] = {**catalog.get(provider, {}), **(info.get("models") or {})}
            _models_cache[:] = [mtimes, catalog]
    except (OSError, ValueError, AttributeError):
        return {}
    return _models_cache[1]


def opencode_model(model: str) -> dict:
    """The catalog entry of a "provider/model" name, {} when opencode does not know it."""
    provider, _, name = model.partition("/")
    entry = opencode_catalog().get(provider, {}).get(name)
    return entry if isinstance(entry, dict) else {}


def opencode_used(tokens: dict) -> int:
    """Tokens in an opencode session's context after a reply: what opencode's own status line counts."""
    cache = tokens.get("cache") or {}
    return int(tokens.get("total") or sum(int(tokens.get(key) or 0) for key in ("input", "output", "reasoning"))
               + int(cache.get("read") or 0) + int(cache.get("write") or 0))


def opencode_states(session_ids) -> dict[str, tuple[str | None, None, int | None, int | None]]:
    """Session id -> (provider/model, None, context % used, context tokens) from the newest assistant reply that
    counted tokens, as transcript_state gives them for Claude and Codex. The title stays None: opencode titles
    sessions by itself, and only a name the user gave should rename a tab."""
    ids = list(session_ids)
    states = opencode2_states(ids)
    ids = [sid for sid in ids if sid not in states]
    if not ids or not OPENCODE_DB.exists():
        return states
    try:
        with closing(sqlite3.connect(f"file:{OPENCODE_DB}?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(
                "SELECT session_id, data FROM (SELECT session_id, data, ROW_NUMBER() OVER (PARTITION BY session_id "
                "ORDER BY time_created DESC) AS n FROM message WHERE session_id IN "
                f"({','.join('?' * len(ids))}) AND json_extract(data, '$.role') = 'assistant' "
                "AND COALESCE(json_extract(data, '$.tokens.total'), json_extract(data, '$.tokens.input'), 0) > 0) "
                "WHERE n = 1", ids).fetchall()
    except sqlite3.Error:
        return states
    for session_id, data in rows:
        try:
            message = json.loads(data)
        except ValueError:
            continue
        model = "/".join(filter(None, (message.get("providerID"), message.get("modelID")))) or None
        used = opencode_used(message.get("tokens") or {})
        window = (opencode_model(model).get("limit") or {}).get("context") if model else None
        if not window and model:
            window = context_window(message.get("modelID"))
        percent = min(100, round(100 * used / window)) if used and window else None
        states[session_id] = (model, None, percent, used or None)
    return states


def opencode2_states(session_ids) -> dict[str, tuple[str | None, None, int | None, int | None]]:
    """The same for OpenCode 2's sessions: the model of the newest reply that counted tokens, else the session's own, else
    the one OpenCode 2 starts on."""
    path = OPENCODE2 / "opencode.db"
    if not session_ids or not path.exists():
        return {}
    states = {}
    try:
        default = json.loads((OPENCODE2 / "config/opencode.jsonc").read_text()).get("model")
    except (OSError, ValueError, AttributeError):
        default = None
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)) as db:
            for session_id in session_ids:
                row = db.execute("SELECT model FROM session_v2 WHERE id = ?", (session_id,)).fetchone()
                if row is None:
                    continue
                last = db.execute(
                    "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant' AND "
                    "COALESCE(json_extract(data, '$.tokens.input'), 0) + COALESCE(json_extract(data, '$.tokens.cache.read'), 0) "
                    "+ COALESCE(json_extract(data, '$.tokens.cache.write'), 0) > 0 ORDER BY seq DESC LIMIT 1", (session_id,)).fetchone()
                message = json.loads(last[0]) if last else {}
                used = message.get("model") or json.loads(row[0] or "{}") or {}
                model = "/".join(filter(None, (used.get("providerID"), used.get("id")))) or default
                tokens = opencode_used(message.get("tokens") or {})
                window = (opencode_model(model).get("limit") or {}).get("context") if model else None
                percent = min(100, round(100 * tokens / window)) if tokens and window else None
                states[session_id] = (model, None, percent, tokens or None)
    except (sqlite3.Error, ValueError, AttributeError):
        pass
    return states


def model_label(model: str) -> str:
    """claude-opus-5-5 -> Claude Opus 5.5; an opencode "provider/model" by the name opencode gives it
    (opencode/big-pickle -> Big Pickle); other names as they are."""
    if "/" in model:
        name = model.split("/", 1)[1]
        if re.fullmatch(r"claude-[a-z]+-\d+-\d+(?:-\d{8})?(\[1m\])?", name):
            return model_label(name)
        return opencode_model(model).get("name") or name
    match = re.fullmatch(r"claude-([a-z]+)-(\d+)-(\d+)(?:-\d{8})?(\[1m\])?", model)
    if not match:
        return model
    family, major, minor, long_context = match.groups()
    return f"Claude {family.title()} {major}.{minor}" + (" (1M)" if long_context else "")
