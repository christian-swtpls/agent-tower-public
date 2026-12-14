# MVP acceptance: how each criterion was checked

Checked on 2026-11-28 with Claude Code 2.1.332 on a Linux dev machine.

| # | Criterion | Evidence |
|---|---|---|
| 1-2 | Three independent sessions appear automatically | Three Haiku sessions started in tmux all appeared without any setup. After the global install, real work sessions (including a deploy session with subagents) showed up on their own. |
| 3 | Each shows its original objective | Every session registered through `agent_register`, and the dashboard's objective column showed each one. One fresh session did it from the `CLAUDE.md` protocol alone, with nothing about reporting in its prompt. |
| 4 | Current task and next action | `agent_status_update` filled the reported task and next columns. |
| 5 | Tool activity updates independently of reports | The `observed` column and the OBSERVED panel come from hooks only. Unit test `test_reported_state_kept_separate_from_observed`. |
| 6 | Blocked is distinguishable from working | A session that called `agent_add_blocker` showed as `■ blocked` with its blocker text. A real permission prompt showed as `◆ waiting`, then went back to `○ idle` after approval. |
| 7 | Parent and subagent relationships visible | A subagent's hooks carry the parent `session_id` plus its own `agent_id`. It appeared nested under the parent, with its own objective. Identity comes from `claudecode/toolUseId` matched to the hook's `tool_use_id`. |
| 8 | History survives dashboard restarts | All state is in SQLite and the dashboard only reads it. Restarting it rebuilds the same view. |
| 9 | Objective survives compaction | `SessionStart(source=compact)` re-adds the objective block, and `UserPromptSubmit` adds a one-line reminder each turn. Live test: a session registered "Find out which Python version the repo targets", then ran `/compact`. The events were `PreCompact`, then `SessionStart source=compact`, then `PostCompact`. Asked afterwards, without tools, it gave back the exact original objective and its supervisor key. Also unit test `test_context_block_survives_compaction`. |
| 10 | No internet or cloud | Local SQLite, a local hook command and a stdio MCP server. Nothing makes network calls. |

To reproduce, see the "Try it without touching global config" section of the README, and `scripts/demo_seed.py` for a demo database.
