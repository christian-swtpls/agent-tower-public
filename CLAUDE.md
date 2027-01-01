# agent-tower: notes for Claude working on this repo

Read `README.md` for how it works. If you are the **supervisor** (running in the `supervisor` tmux window to watch other sessions), read `SUPERVISOR.md` instead. This file is for changing the code.

## Live install, so be careful

- `agent-tower` is installed with `uv tool install -e .`, so **code edits are live immediately** for every session's hooks. A crash in `hook.py` or `store.ingest_hook` affects every Claude session on the box, though a hook always exits 0 and cannot block a session. Run `uv run pytest -q` before leaving an edit in place.
- **Hooks, the MCP server and the `CLAUDE.md` block** are installed in `~/.claude/settings.json`, at user MCP scope, and in `~/.claude/CLAUDE.md`. After changing `protocol.md`, `protocol-reporting.md` or the hook layout in `installer.py`, run `agent-tower install` (it's idempotent, and `--no-mcp` skips re-registering).
- **The dashboard** runs as the `tower` window of a tmux session. After code changes, restart it with `tmux respawn-window -k -t <session>:tower agent-tower`. That's safe: it only reads the DB.
- **The DB** is `~/.local/share/agent-tower/tower.db`. Migrations are append-only in `db.py` (`PRAGMA user_version`). Never edit an old migration.
- **The browser terminal** (`browser/`) is installed into `~/.local/share/browser-tmux/` and `~/.config/systemd/user/`. Edits are not live until you rerun `browser/install.sh`, which copies what changed and restarts only the affected services. It never restarts the shared Chrome, since that closes the user's windows. Settings live in `~/.local/share/browser-tmux/browser-tmux.env`, outside the repo; never commit real values.

- **Reboot restore** (`restore/`): tmux-resurrect hooks reopen Claude and Codex panes and the tower tab; `tmux-boot.service` + lingering start it all at boot. Installed into `~/.local/bin` and `~/.config/systemd/user` by `restore/install.sh`; edits are not live until you rerun it. See `restore/README.md`.

- **Reopen after a container restart** (`src/agent_tower/reopen.py`): the dashboard's first start under a new tmux server reopens the tabs that were open: the dashboard snapshots live agent tabs on every refresh (`open-tabs.json`, the old server's kept as `open-tabs.previous.json`). Never select from the DB alone: kill-window and crashes send no SessionEnd, and pids are reused after a restart. Sessions already running (`/proc` cmdlines) or already reopened (`reopened.json`) are skipped. On by default only in the image, so it never doubles `restore/` on a host install.

- **The Docker image** (`docker/`): releases, what needs a new image versus `tower-update`, and CI pitfalls are in
  `docs/releasing.md`. Read it before tagging or touching `docker/Dockerfile` or the workflow. Never build the image on
  a shared machine: CI builds, machines pull. Seeds: `docs/seeds.md`.

## Facts learned the hard way

- **Tests in a worktree:** run `PYTHONPATH=src uv run pytest -q`. Without it, `agent_tower` resolves to the live
  tower's copy (`~/.local/share/agent-tower/live/src`), so the suite tests the installed code rather than your branch
  and passes or fails for the wrong reason.

- **Hook payloads:** the schema was checked on Claude Code 2.1.332. Subagent events carry the parent's `session_id` plus `agent_id`. `UserPromptSubmit` also fires for subagent hand-backs, task notifications and messages from other sessions (prompts starting `<agent-message`, `<task-notification`, …). These must not count as user turns (`SYNTHETIC_PROMPT_PREFIXES`).
- **MCP caller identity:** Claude Code sends `claudecode/toolUseId` in the MCP request `_meta`. The `PreToolUse` hook for our own tools runs synchronously, so `events.tool_use_id` already holds the caller (session or subagent) when the tool runs. Agents get `agent_key` wrong when asked to pass it, so don't rely on it.
- **`SubagentStop` fires on hand-back,** even if the subagent keeps waiting on background shells.
- **`Stop.background_tasks`** lists still-running shells, monitors and agents. `◐ background` comes from it, capped by the live shells under the claude pid.
- **Agent-reported `waiting_for` vs hook-observed `observed_wait`** are separate columns. Hooks must never overwrite what the agent said, and only real user prompts clear `waiting_for`.
- **Process lookup:** the session's `claude` pid is the nearest ancestor with comm `claude`. Hooks record it, and so do `TMUX_PANE` and the git branch.
- **Training logs:** read from `log_glob` in config.toml (default `~/training-logs/log_train_*.txt`; `logwatch.py`). The run owner is the session that mentioned the tag before the job started; sessions that only read the log later never count.
- **opencode** (`docs/opencode.md`): no command hooks; the Tower's plugin (`opencode_plugin.js`, installed into
  `~/.config/opencode/plugins/`) maps its events to Claude-shaped hook payloads. opencode calls every exported function
  of a plugin file as a plugin, so the file exports only `AgentTower`. Checked on 1.19.6; the image pins it.
- **Tests in a tower container:** the image sets `PYTHONPATH` to the live copy (`~/.local/share/agent-tower/live/src`),
  so `uv run pytest` there tests the running tower's code, not the checkout. Run `PYTHONPATH= uv run pytest -q`.
- **Tests:** must never touch real files. `conftest.cfg` sets `log_watch=[]` and a tmp home.

## Open items

- Supervisor phase 1 (deterministic alerts to Slack, with no model) isn't built. The user chose a separate supervisor Claude in its own window over a model built into the app.
