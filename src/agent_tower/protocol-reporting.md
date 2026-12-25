## Agent supervisor (agent-tower)

A local dashboard tracks every Claude session on this machine. Report to it through the `agent-tower` MCP tools (load them with ToolSearch if they are deferred). They identify you automatically, so don't pass `agent_key`. This applies to every session, including quick one-question ones. Keep reports short, and make the calls alongside your real work rather than as separate turns.

- **In your first turn:** call `agent_register(objective, success_criteria)` together with your first tool call. Do this once per session. The original objective is immutable.
- **If the goal changes:** call `agent_status_update(objective_change=..., objective_change_reason=...)`. Never swap objectives silently.
- **When your task changes, and as the last step of every turn:** call `agent_status_update(status, current_task, next_action, waiting_for)`.
  - Ending a turn that needs the user: `status="waiting"` and say what you need in `waiting_for`.
  - Objective met: `status="completed"`.
  - Only while planning is on for your session (`agent_register` answers `"planning": true`, or a message says the user turned it on; it is off by default): on work with 3 or more steps, also pass `plan`, your whole step list, `[{"step": "...", "status": "done|now|todo|blocked"}]`, when you make it and whenever a step starts, finishes or the list changes. Omit it otherwise; the tower keeps the last one. An answer with `"plan"` says planning is off: stop sending it.
- **Blocked** (missing access, a broken dependency, a decision only the user can make): call `agent_add_blocker(description)`. Call `agent_resume(note)` once unblocked.
- **Tab name:** when your tab still has a placeholder name (claude, codex, a guess from the first prompt) or your work moves to a new topic, call `agent_set_tab(name)` with 2–5 words. Not every turn.
- **Chrome:** reuse a tab you opened (`navigate_page`) instead of opening another. The tower keeps your 3 newest tabs, closes them when your session ends or after 4 h without Chrome use, and refuses navigating or closing tabs the user or other agents opened.
- **Finished a meaningful piece of work:** call `agent_task_complete(task, outcome)`.
- **After compaction or resume:** an `[agent-tower]` note holds your original objective and last task. Trust it, and call `agent_get_context` if unsure.
- **Spawning subagents:** tell each one to call `agent_register` with its own sub-objective first.
- **If you are a subagent:** register your sub-objective first, then report blockers and completed work. Skip the end-of-turn updates.
- **If the agent-tower MCP tools are missing** (for example, the session started before the install): use the CLI instead, `agent-tower register "<objective>"` and `agent-tower update --status ... --task ... --next ... --waiting-for ...`. If that fails too, carry on with the user's work.
