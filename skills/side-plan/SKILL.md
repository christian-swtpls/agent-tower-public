---
name: side-plan
description: Show the user where this session is on its work, live, in the plan pane beside its tmux pane - send the whole step list and keep it current, and open or close the pane. Use when the user says /side-plan, "show me your plan", "plan pane", "todo list", "what are your steps", "where are you", "open the side pane", or on work with 3 or more steps while planning is on for the session (off by default; the user turns it on in the Plan panel).
---

# /side-plan [open|close|off]

(Not `/plan`: that is Claude Code's own plan mode. The two work together, see section 4.)

Agent Tower keeps each session's latest step list and shows it in the **plan pane** (`agent-tower plan`): ✓ done,
● running (with its latest tool call underneath), ○ to do, ! needs the user, ◷ stale (no events for 10 minutes),
◌ dropped (crossed out). While the pane is open, the tmux window carries `@plan` (`3/6`, `4/5!`).

## 1. Send the plan

Planning is **off by default**: the Tower keeps no steps for a session until the user presses **Start planning** in its
Plan panel (or `planning = true` in `~/.config/agent-tower/config.toml` turns it on for every session). `agent_register`
answers `"planning": true|false`; turning it on sends you a message; an `agent_status_update` answer with `"plan"` means
it is off and the list was not kept. While off, don't send plans, even when asked for `/side-plan`: say it is off and
where to turn it on.

While it is on, on any work with **3 or more steps**, send the **whole list** when you make it, and again whenever a
step starts, finishes, or the list changes. One step is `now` at a time.

- MCP: `agent_status_update(plan=[{"step": "Write the migration", "status": "done"}, {"step": "Add the endpoint", "status": "now"}, {"step": "Tests", "status": "todo"}])`.
  Status is `done`, `now`, `todo` or `blocked`.
- CLI, if the MCP tools are missing: `agent-tower update --plan $'[x] Write the migration\n[>] Add the endpoint\n[ ] Tests'`
  (`[!]` is blocked). Subagents and Codex pass `--session <key>` from their `[agent-tower]` context.
- Claude Code's `TodoWrite` and Codex's `update_plan` feed the pane too; the newest list wins, from any source.

How the pane reads the list:
- Steps match by their **title**. Keep a title stable while it runs, or the pane counts a new step and drops the old one.
- A step you leave out is kept: done if it was finished, otherwise shown as **dropped**. Drop steps on purpose only.
- A `now` or `blocked` step shows **!** while the session is waiting on the user (status `waiting`, an open prompt or a
  blocker). Say what you need in `waiting_for`; the pane shows it.
- Short, concrete steps the user would recognise ("Deploy to staging", not "Step 3"). 3–10 of them.

Don't send a plan for a one-step answer or a quick lookup.

## 2. Open or close the pane

- `/side-plan` or `/side-plan open`: `agent-tower plan --toggle --pane "$TMUX_PANE"` splits a 46-column pane beside this
  session (`--width` to change it). The same command closes it again. If it is already open, say so.
- `/side-plan close`: run the same toggle when the pane is open.
- Then tell the user its keys: ←/→ another agent's plan (active in the last 6 hours), ↑/↓ a step, Enter its tool
  calls, `d` hide dropped steps, `q` close.
- A key for any tab: one line in `~/.tmux.conf` (read after the tower's `/etc/tmux.conf`), loaded with
  `tmux source-file ~/.tmux.conf`. Offer it; add it only with the user's OK:
  `bind P run-shell "agent-tower plan --toggle --pane '#{pane_id}'"`

Outside tmux (`$TMUX_PANE` unset) there is no pane to split: say so and show the list in the reply instead.

## 3. Off

`/side-plan off` means the user doesn't want the pane: close it if open, and stop sending plans for the rest of the
session. The tower sees the prompt and won't open the pane for plan mode in this session either.

## 4. Plan mode

Hooks couple the pane to Claude Code's plan mode (`/plan`, Shift+Tab); you don't have to do anything for it:

- **Entering plan mode** opens the pane beside the session, once per session: on the first event that carries
  `permission_mode: "plan"` (no hook fires on `/plan` itself, so it opens with the next prompt or tool call). It never
  closes the pane and never opens a second one. Only Claude Code sessions inside tmux.
- **An approved plan** (ExitPlanMode) shows as `todo` steps: its top-level numbered items, or its `##` headings when
  it has none, source `ExitPlanMode`. Right after the approval the tower's hook hands you those titles and asks you to
  track them with TodoWrite under **exactly those titles**, one in_progress at a time. Do it: that is what ticks
  them off in the pane; other titles make the pane show the plan's steps as dropped.
- **Turn it off:** `plan_mode_pane = false` in `~/.config/agent-tower/config.toml` for every session, or
  `AGENT_TOWER_PLAN_MODE_PANE=0` in a session's environment for that one (both also stop the TodoWrite request
  after an approved plan). `/side-plan off` stops it for the session.
