"""SQLite connection + schema migrations (PRAGMA user_version)."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE agents (
        key TEXT PRIMARY KEY,              -- session_id, or session_id/agent_id for subagents
        session_id TEXT NOT NULL,
        agent_id TEXT,
        agent_type TEXT,
        parent_key TEXT,
        kind TEXT NOT NULL DEFAULT 'session',   -- session | subagent
        project_path TEXT,
        git_branch TEXT,
        title TEXT,
        model TEXT,
        permission_mode TEXT,
        transcript_path TEXT,
        pid INTEGER,
        tmux_pane TEXT,
        started_at REAL NOT NULL,
        last_activity_at REAL NOT NULL,
        last_hook_at REAL,
        last_report_at REAL,
        ended_at REAL,
        end_reason TEXT,
        status TEXT NOT NULL DEFAULT 'starting', -- observed status
        reported_status TEXT,                    -- agent self-report (never trusted as proof)
        current_task TEXT,
        next_action TEXT,
        waiting_for TEXT,
        progress_summary TEXT,
        last_update TEXT,
        last_prompt TEXT,
        last_tool TEXT,
        last_tool_detail TEXT,
        last_tool_at REAL,
        last_tool_ok_at REAL,
        last_tool_error TEXT,
        tool_calls INTEGER NOT NULL DEFAULT 0,
        tool_failures INTEGER NOT NULL DEFAULT 0,
        last_message TEXT
    );
    CREATE INDEX agents_parent ON agents(parent_key);
    CREATE INDEX agents_pid ON agents(pid);

    CREATE TABLE objectives (
        agent_key TEXT PRIMARY KEY,
        original TEXT NOT NULL,          -- immutable once registered
        current TEXT NOT NULL,
        success_criteria TEXT,
        parent_agent_key TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );

    CREATE TABLE objective_revisions (
        id INTEGER PRIMARY KEY,
        agent_key TEXT NOT NULL,
        objective TEXT NOT NULL,
        reason TEXT,
        at REAL NOT NULL
    );
    CREATE INDEX objrev_agent ON objective_revisions(agent_key);

    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY,
        agent_key TEXT NOT NULL,
        ext_id TEXT,                     -- Claude task_id when from hooks
        title TEXT NOT NULL,
        status TEXT NOT NULL,            -- open | completed | failed
        outcome TEXT,
        source TEXT NOT NULL,
        created_at REAL NOT NULL,
        completed_at REAL
    );
    CREATE INDEX tasks_agent ON tasks(agent_key);

    CREATE TABLE blockers (
        id INTEGER PRIMARY KEY,
        agent_key TEXT NOT NULL,
        description TEXT NOT NULL,
        created_at REAL NOT NULL,
        resolved_at REAL,
        resolution TEXT
    );
    CREATE INDEX blockers_agent ON blockers(agent_key);

    CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        ts REAL NOT NULL,
        agent_key TEXT,
        session_id TEXT,
        event_type TEXT NOT NULL,
        source TEXT NOT NULL,            -- hook | mcp | inferred
        summary TEXT,
        payload TEXT,                    -- raw JSON
        dedupe_key TEXT UNIQUE
    );
    CREATE INDEX events_agent_ts ON events(agent_key, ts);
    CREATE INDEX events_ts ON events(ts);
    """,
    # 2: tool_use_id lets the MCP server identify its exact caller (session or subagent)
    """
    ALTER TABLE events ADD COLUMN tool_use_id TEXT;
    CREATE INDEX events_tool_use ON events(tool_use_id);
    """,
    # 3: first real user prompt, used to name untitled sessions
    """
    ALTER TABLE agents ADD COLUMN first_prompt TEXT;
    """,
    # 4: files changed through Edit/Write/NotebookEdit (Bash side effects are not visible)
    """
    CREATE TABLE files_changed (
        agent_key TEXT NOT NULL,
        path TEXT NOT NULL,
        tool TEXT,
        edits INTEGER NOT NULL DEFAULT 0,
        first_at REAL NOT NULL,
        last_at REAL NOT NULL,
        PRIMARY KEY (agent_key, path)
    );
    """,
    # 5: training runs (epochs + metrics) reported by agents or scripts
    """
    CREATE TABLE runs (
        run_id TEXT PRIMARY KEY,
        session_key TEXT,               -- top-level session that owns the run
        reporter_key TEXT,              -- who reported (session, subagent watcher, or NULL for scripts)
        name TEXT,
        status TEXT NOT NULL,           -- running | finished | failed | stopped
        epoch INTEGER,
        total_epochs INTEGER,
        step INTEGER,
        metrics TEXT,                   -- latest value per metric (JSON)
        best TEXT,                      -- best value per metric with epoch (JSON)
        primary_metric TEXT,
        higher_is_better INTEGER,
        target REAL,                    -- score to beat
        link TEXT,
        note TEXT,
        started_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        epoch_changed_at REAL,
        ended_at REAL
    );
    CREATE INDEX runs_session ON runs(session_key);
    CREATE TABLE run_points (
        id INTEGER PRIMARY KEY,
        run_id TEXT NOT NULL,
        ts REAL NOT NULL,
        epoch INTEGER,
        step INTEGER,
        metrics TEXT
    );
    CREATE INDEX run_points_run ON run_points(run_id, id);
    """,
    # 6: hook-observed wait kept apart from the agent-reported waiting_for
    """
    ALTER TABLE agents ADD COLUMN observed_wait TEXT;
    """,
    # 7: background work still running when a turn ended (Stop/SubagentStop background_tasks)
    """
    ALTER TABLE agents ADD COLUMN background TEXT;
    """,
    # 8: close subagents left "working" after handing back via SubagentHandback with no SubagentStop
    """
    UPDATE agents SET status='completed', ended_at=last_activity_at, end_reason='handed_back'
    WHERE kind='subagent' AND ended_at IS NULL AND status='working' AND last_tool='SubagentHandback';
    """,
    # 9: Web Push devices, ping rules (when a session wants a push) and what was sent (rate limits)
    """
    CREATE TABLE IF NOT EXISTS push_subscriptions (
        endpoint TEXT PRIMARY KEY,
        p256dh TEXT NOT NULL,
        auth TEXT NOT NULL,
        label TEXT,
        created_at REAL NOT NULL,
        last_ok_at REAL,
        last_error TEXT
    );
    CREATE TABLE IF NOT EXISTS ping_rules (
        id INTEGER PRIMARY KEY,
        session_key TEXT NOT NULL,          -- a session key, or '*' for every session
        kind TEXT NOT NULL,                 -- input | done | blocked | run
        delay_s REAL NOT NULL DEFAULT 0,
        once INTEGER NOT NULL DEFAULT 0,
        note TEXT,
        created_at REAL NOT NULL,
        expires_at REAL,
        UNIQUE(session_key, kind)
    );
    CREATE TABLE IF NOT EXISTS push_log (
        id INTEGER PRIMARY KEY,
        ts REAL NOT NULL,
        session_key TEXT,
        kind TEXT,
        title TEXT,
        body TEXT,
        sent INTEGER NOT NULL DEFAULT 0,
        failed INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS push_log_session ON push_log(session_key, kind, ts);
    """,
    # 10: notifications, written by hooks only: what each session asked of the user and whether they saw it
    """
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY,
        created_at REAL NOT NULL,
        session_key TEXT NOT NULL,
        kind TEXT NOT NULL,                 -- permission | question | turn_done | ping
        tool TEXT,                          -- the tool a permission prompt is for (resolved once it runs)
        body TEXT,
        read_at REAL,                       -- the user had the session's tab open
        resolved_at REAL,                   -- the prompt was answered or the session moved on
        push TEXT                           -- what the push channel did: "sent 2", "skipped: …", NULL if no push
    );
    CREATE INDEX IF NOT EXISTS notifications_session ON notifications(session_key, resolved_at, read_at);
    CREATE INDEX IF NOT EXISTS notifications_created ON notifications(created_at);
    """,
    # 11: notification buttons: what each push offered (JSON [[action, title], ...]), and tabs muted from a button
    """
    CREATE TABLE IF NOT EXISTS push_buttons (
        push_id INTEGER PRIMARY KEY,        -- push_log.id
        buttons TEXT NOT NULL               -- JSON [[action, title], ...], answer buttons removed once used
    );
    CREATE TABLE IF NOT EXISTS push_mutes (
        session_key TEXT PRIMARY KEY,
        until REAL NOT NULL
    );
    """,
    # 12: each agent's plan (the plan pane): its latest step list, merged so timings and dropped steps survive
    """
    CREATE TABLE IF NOT EXISTS plans (
        agent_key TEXT PRIMARY KEY,
        steps TEXT NOT NULL,                -- JSON [{title, status, started_at, done_at}], status done|now|todo|blocked|dropped
        source TEXT NOT NULL,               -- agent_status_update | TodoWrite | update_plan
        updated_at REAL NOT NULL,
        revision TEXT                       -- JSON {at, added, dropped}: the last change that added or dropped steps
    );
    """,
    # 13: migration 8 again, for towers that kept running older code after it: subagents that handed back
    # (SubagentHandback, no SubagentStop) but stayed open, so the tab counted them as running for good.
    # Rows still owning background work (reopened by a later SubagentStop) stay open.
    """
    UPDATE agents SET status='completed', ended_at=COALESCE(last_activity_at, ended_at), end_reason='handed_back'
    WHERE kind='subagent' AND ended_at IS NULL AND last_tool='SubagentHandback'
      AND status NOT IN ('completed', 'dead', 'failed')
      AND (background IS NULL OR background IN ('', '[]'));
    """,
    # 14: the session that started this one in its own tab (/delegate sets AGENT_TOWER_PARENT; hooks record it)
    """
    ALTER TABLE agents ADD COLUMN delegated_by TEXT;
    CREATE INDEX IF NOT EXISTS agents_delegated_by ON agents(delegated_by);
    """,
    # 15: the plan pane and plan mode: 'opened' once the tower opened it when the session entered plan mode,
    # 'off' after the user said `/side-plan off`. Either way it is not opened automatically again.
    """
    ALTER TABLE agents ADD COLUMN side_plan TEXT;
    """,
    # 16: what a push's Allow is for: the whole command (or file) of the permission prompt it was sent about, so a
    # button press answers only that prompt, never a newer one (opencode compares it with the dialog on screen)
    """
    ALTER TABLE push_buttons ADD COLUMN asked TEXT;
    """,
    # 17: token use per session or subagent, hour and model (tokens.py), and how far each source has been counted
    """
    CREATE TABLE IF NOT EXISTS token_usage (
        tool TEXT NOT NULL,
        session_id TEXT NOT NULL,
        agent_id TEXT NOT NULL DEFAULT '',
        hour INTEGER NOT NULL,
        model TEXT NOT NULL,
        replies INTEGER NOT NULL DEFAULT 0,
        input INTEGER NOT NULL DEFAULT 0,
        cache_write INTEGER NOT NULL DEFAULT 0,
        cache_write_1h INTEGER NOT NULL DEFAULT 0,
        cache_read INTEGER NOT NULL DEFAULT 0,
        output INTEGER NOT NULL DEFAULT 0,
        thinking INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (session_id, agent_id, hour, model)
    );
    CREATE INDEX IF NOT EXISTS token_usage_hour ON token_usage(hour);
    CREATE TABLE IF NOT EXISTS token_scans (
        source TEXT PRIMARY KEY,
        offset INTEGER NOT NULL,
        state TEXT NOT NULL
    );
    """,
    # 18: lists of questions agents sent the user (questions.py), with the answers
    """
    CREATE TABLE IF NOT EXISTS question_sets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused: the user's drafts and "[answers #12]" name it
        session_key TEXT NOT NULL,
        created_at REAL NOT NULL,
        questions TEXT NOT NULL,            -- JSON [{question, title, why, options: [{label, detail, recommended}], multi}]
        answers TEXT,                       -- JSON, one per question: {choice: you|skip}, {choice: more, text} or {picked: [index], text}
        state TEXT NOT NULL,                -- open | answered | delivered | failed | closed
        answered_at REAL,
        delivered_at REAL,
        closed_at REAL,
        error TEXT
    );
    CREATE INDEX IF NOT EXISTS question_sets_session ON question_sets(session_key, state);
    """,
    # 19: message drafts agents put beside the session for the user to copy or stage (drafts.py)
    """
    CREATE TABLE IF NOT EXISTS message_drafts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused: "[stage draft #12]" names it
        session_key TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        title TEXT NOT NULL,
        target TEXT NOT NULL,               -- who it is for, in words: "DM Jason Bryant", "#prod-ai thread"
        channel_id TEXT,                    -- for the agent's Slack tool, if it knows them
        thread_ts TEXT,
        note TEXT,
        text TEXT NOT NULL,                 -- as the agent wrote it
        staged_text TEXT,                   -- as the user sent it to be staged (edited in the panel)
        state TEXT NOT NULL,                -- draft | staging | staged | failed | done
        link TEXT,                          -- staged: where it is in Slack
        error TEXT,                         -- failed: why, in words the user can act on
        closed_at REAL
    );
    CREATE INDEX IF NOT EXISTS message_drafts_session ON message_drafts(session_key, state);
    """,
    # 20: when an agent last asked for a session's drafts panel to open again (drafts.py, `agent-tower drafts open`)
    """
    CREATE TABLE IF NOT EXISTS draft_panel_opens (
        session_key TEXT PRIMARY KEY,
        at REAL NOT NULL
    );
    """,
    # 21: messages between sessions (messages.py); from_key NULL is the Tower's own notice
    """
    CREATE TABLE IF NOT EXISTS session_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused: "[message #12 …]" names it
        created_at REAL NOT NULL,
        from_key TEXT,
        from_name TEXT NOT NULL,            -- the tab names when it was sent
        from_agent TEXT,                    -- claude | codex | opencode
        to_key TEXT NOT NULL,
        to_name TEXT NOT NULL,
        text TEXT NOT NULL,
        state TEXT NOT NULL,                -- queued | delivered | failed
        delivered_at REAL,
        error TEXT
    );
    CREATE INDEX IF NOT EXISTS session_messages_to ON session_messages(to_key, state);
    """,
    # planning per session: 'on' or 'off' from the Plan panel's button; NULL follows config.planning (off by default).
    # While off the session shows no steps, and steps it sends are not kept.
    """
    ALTER TABLE agents ADD COLUMN planning TEXT;
    """,
    # watches the remote MCP's chat bot set (message notify_on=, watch): one push to the owner, titled with the
    # client's name, when that session ends a turn, asks or is blocked. Apart from ping_rules (one per session and
    # kind), so a watch never replaces or uses up the session's own rules.
    """
    CREATE TABLE IF NOT EXISTS push_watches (
        id INTEGER PRIMARY KEY,
        session_key TEXT NOT NULL,
        kind TEXT NOT NULL,                 -- done | input | blocked (push.KINDS)
        client TEXT NOT NULL,               -- who asked: the push's title
        message_id INTEGER,                 -- session_messages.id: done fires only for a turn after it arrived
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        UNIQUE(session_key, kind, client)
    );
    """,
    # 24: standing rules from the user for the agents (rules.py), and which list each session was last shown
    """
    CREATE TABLE IF NOT EXISTS standing_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused: "#3" names it
        scope TEXT NOT NULL DEFAULT 'all',      -- all, or a tab or session name
        text TEXT NOT NULL,
        set_by TEXT NOT NULL,                   -- "chat bot <client>", "cli"
        set_at REAL NOT NULL,
        confirmed_by TEXT,                      -- NULL: unconfirmed, else "passkey"
        confirmed_at REAL,
        expires_at REAL,                        -- NULL: until ended
        active INTEGER NOT NULL DEFAULT 1,      -- 0: ended
        ended_by TEXT,
        ended_at REAL
    );
    CREATE TABLE IF NOT EXISTS standing_rules_seen (
        session_key TEXT PRIMARY KEY,
        digest TEXT NOT NULL,                   -- of the list the session was last shown
        at REAL NOT NULL
    );
    """,
    # 25: who sent a question set's answers: NULL the user (the panel), "chat bot <client>" over the remote MCP,
    # "passkey …" when the user confirmed the chat bot's answers on their phone (questions.message says which)
    """
    ALTER TABLE question_sets ADD COLUMN answered_by TEXT;
    """,
    # 26: the keys of the sessions a standing rule's scope named when it was set (a JSON list; NULL for all): it
    # reaches those by key only, so renaming a tab to a rule's scope later gets no rule (rules.is_for)
    """
    ALTER TABLE standing_rules ADD COLUMN scope_keys TEXT;
    """,
]


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if readonly and path.exists():
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    else:
        conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= len(MIGRATIONS):
        return version
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]  # re-check under lock
        for i in range(version, len(MIGRATIONS)):
            for stmt in _split(MIGRATIONS[i]):
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError as e:   # a column added before user_version was rolled back
                    if "duplicate column name" not in str(e):
                        raise
            conn.execute(f"PRAGMA user_version={i + 1}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(MIGRATIONS)


def _split(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]


def backup(conn: sqlite3.Connection, dest_dir: Path, keep: int = 7) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"tower-{time.strftime('%Y%m%d-%H%M%S')}.db"
    out = sqlite3.connect(dest)
    with out:
        conn.backup(out)
    out.close()
    olds = sorted(dest_dir.glob("tower-*.db"))
    for p in olds[:-keep]:
        p.unlink(missing_ok=True)
    return dest
