# agent-tower

A local dashboard for watching Claude Code, Codex CLI and opencode sessions together. It runs in a tmux pane over SSH and shows each session's status, what it says it is doing, and what its hooks show it actually doing.

Everything stays on the box: SQLite, a hook command and a stdio MCP server. Nothing is hosted and there is no telemetry.

To open Tower from a phone, use the [private browser terminal setup](browser/README.md) with Tailscale Serve.

```
 ▲ AGENT TOWER   5 active   ▶ 2 working  ◆ 1 waiting  ■ 1 blocked  ⚠ 0 stale  ✗ 1 dead  ○ 1 idle  ✓ 2 completed
 status       last   agent                       project            objective                      reported task               …
 ▶ working    7s     ▾ ranker cold-start eval   ml-lab @main       Evaluate ranker on cold-star…  running eval on val split   …
 ▶ working    32s     └ Explore                  ml-lab             Find where cold users are fi…  —                           …
 ◆ waiting    6m       web-app staging deploy    web-app @main      Deploy web-app to staging…    deploying to staging        …
 ■ blocked    20m      churn-analysis rerun      analytics @main    Rerun churn analysis …        pull Nov interactions       …
```

## Run it in Docker

The whole setup (tmux tabs, prompt tabs, Resume, the Tower and a Chrome the agents drive) in one container,
one per account. On any machine with Docker:

```bash
docker run --rm ghcr.io/christian-swtpls/agent-tower-public installer > tower-install && chmod +x tower-install
./tower-install
```

It sets up a tower in `~/towers`, optionally with its own Tailscale address (the page on your tailnet, signed in by
your Tailscale login) and its MCP on the internet for Claude's connectors and the Claude phone app, starts it and
checks it. More towers, moving an existing one in, updates: [docs/install.md](docs/install.md).

Open the page and start `claude` in `~/work` (new tabs open there). Log in to Claude; the first-run guide in
`~/work/CLAUDE.md` then walks you through the GitHub login (every sign-in happens in the 🌐 Chrome tab) and the
workspace seed. The volume keeps logins, memory, sessions and repos.

To build and try the image from the repo instead: `cp docker/tower.env.example docker/work.env` (set
`TOWER_PASSWORD`, `chmod 600`), `docker compose up -d`, open http://localhost:8081 (user `tower`).

- **One tower per project or account:** each gets its own port and volume, so they share nothing:
  `./tower-install add research`.
- **Many OpenCode tabs need file watchers:** each holds about three inotify instances (its server two, its terminal
  one), and the host's limit, `fs.inotify.max_user_instances`, is per user for all containers together (128 on most
  distributions; a container cannot raise it). Past it a new tab says "Too many OpenCode tabs are open". Raise it once
  on the host:
  `echo fs.inotify.max_user_instances=1024 | sudo tee /etc/sysctl.d/60-inotify.conf && sudo sysctl --system`.
- **Seeds** set up a project's workspace (repos, skills, workspace guide, starting memory) and are how you share a
  project with other people: [docs/seeds.md](docs/seeds.md).
- **Images** are published to GHCR on version tags. While the package is private, `docker login ghcr.io` with a token
  that has `read:packages`. Most updates don't need a new image: `docker exec <tower> tower-update vX` swaps the tower
  code in place and running sessions survive. Releasing: [docs/releasing.md](docs/releasing.md).
- On an EC2 host, block the instance role for towers that shouldn't have it ([docs/install.md](docs/install.md#on-ec2)).
- **Your own Chrome for OpenCode** (optional; [below](#your-own-chrome-for-opencode)).
- Plan and later phases (sandboxed tabs, a Chrome per sandbox): [docs/docker-plan.md](docs/docker-plan.md).

### Your own Chrome for OpenCode

Agents in the tower drive the tower's own Chrome (the 🌐 tab). OpenCode sessions can also drive a tab in the Chrome
on your own computer, the one the tower page is open in, as Claude does with Claude in Chrome. It goes through
[OpenCode Browse](https://chromewebstore.google.com/detail/opencode-browse/mfnicocicmmlkpjnaffgihfjhdgjkdjg): the
extension in your Chrome connects to `browse`'s relay in the tower, and OpenCode gets its tools (`browse_navigate`,
`browse_snapshot`, `browse_click`, `browse_handoff`, …). The extension connects out to the tower, so your computer
opens no port; the tower publishes one, and your tailnet carries it.

```
your Chrome ── browse extension ── ws:// over your tailnet ── host :19988 ── container :19988 ── browse relay ── OpenCode
```

Once per tower:

1. **Publish the relay's port** on the host's 127.0.0.1, **the same port outside and in** (the compose files do:
   `127.0.0.1:19988:19988` for `work`; a second tower sets `TOWER_BROWSE_PORT=19989` and publishes `19989:19989`), and
   recreate the container: `docker compose up -d`. The extension's pairing proof names the port it connects to: a relay
   on 19988 behind a host's 19981 refuses every code as "wrong pairing code".
2. **Put it on your tailnet**, on the host: `tailscale serve --bg --tcp 19988 tcp://127.0.0.1:19988`. Only your
   tailnet reaches it; WireGuard encrypts it, as browse's own connection is plain `ws://`.
3. **Add the extension** to your Chrome from the Chrome Web Store link above.
4. **Pair it:** in the tower's shell tab run `browse pair` (or ask an OpenCode session to). It prints a one-time code
   (10 minutes). In the extension: Extensions menu → browse → Options → *Pair with a code*, enter the code and the
   address `<host's tailnet name>:19988`, then Connect. The panel shows that address once it's in
   `~/.config/agent-tower/browse-address` (or `TOWER_BROWSE_ADDRESS` in the env file). `browse pair --list` shows paired browsers, `browse pair
   --revoke <browser>` unpairs one.

Then ask an OpenCode tab to "open … in my browser". Its tabs go into one group in your Chrome and close after 10 idle
minutes; click the extension's toolbar button on a tab of yours to lend it to the agent (click again to take it back);
logins and 2FA are handed back to you. Something in the way (a port that differs outside, versions that stopped
matching, a refused pairing, the relay down) shows in the panel with its fix; `agent-tower doctor --browse` checks the
same, and `--open` opens and closes a real tab in your Chrome.
`TOWER_BROWSE=off` in the tower's env file keeps the relay from starting. More: `docs/opencode.md`, "Your own Chrome".

## Install

```bash
git clone <this repo> agent-tower && cd agent-tower
uv tool install -e .          # puts `agent-tower` on PATH (~/.local/bin)
agent-tower install           # hooks -> ~/.claude/settings.json, MCP server -> user scope
agent-tower doctor            # verify
```

`install` makes three changes, each backed up first and safe to repeat:

- **Hooks** in `settings.json`: handlers whose command is `agent-tower hook`. Hooks you already have are left alone.
- **MCP server** `agent-tower`, registered at user scope.
- **Reporting rules** in `~/.claude/CLAUDE.md`: a block between `<!-- agent-tower:begin -->` and `<!-- agent-tower:end -->`, taken from [`protocol.md`](src/agent_tower/protocol.md) (name your tab with `agent_set_tab`, ping on request), or with `reporting = true` from [`protocol-reporting.md`](src/agent_tower/protocol-reporting.md), which tells agents to register their objective, report the current task and next action, report blockers and resumptions, and send a final status each turn. Skip it with `--no-claude-md`.

Hooks are read when a session starts, so new sessions pick this up straight away. Running sessions need a restart (or `/hooks`).

Try it without touching global config:

```bash
agent-tower install --settings /tmp/test-settings.json --no-mcp
claude --settings /tmp/test-settings.json
```

To uninstall:

```bash
agent-tower uninstall         # removes only agent-tower hooks, MCP entry and CLAUDE.md block; the DB is kept
```

### Codex CLI

```bash
agent-tower install --codex
agent-tower doctor --codex
```

Open a new or resumed Codex session and review and trust the Agent Tower hooks in `/hooks`. The installer adds hooks to `$CODEX_HOME/hooks.json` (default `~/.codex/hooks.json`) and registers the `agent-tower` MCP server. The hooks supply the thread key for reporting objectives and progress. Run `agent-tower uninstall --codex` to remove the Codex integration.

Codex threads on a shared server appear in the dashboard with hook activity and reports. Double-click or press `g` to open the live tmux pane when Codex's terminal title identifies the thread. Add `"session-id"` to `tui.terminal_title` in the Codex config for consistent navigation, including unnamed threads. To send prompts or terminate a Codex process from the dashboard, start or resume it with `--no-daemon`. Codex status reporting is advisory.

Agent Tower displays Codex thread names when available and picks up changes from `/rename` on refresh.

### opencode

```bash
agent-tower install --opencode
agent-tower doctor --opencode
```

opencode has no command hooks, so the installer writes a plugin to `~/.config/opencode/plugins/agent-tower.js` that
reports opencode's events to `agent-tower hook --opencode`, and registers the `agent-tower` MCP server in
`~/.config/opencode/opencode.json` (merged; a backup is kept). opencode reads the reporting rules from
`~/.claude/CLAUDE.md` when there is no global `~/.config/opencode/AGENTS.md`; with one, the block goes there. Sessions
show up with status, tools, permission waits, plan and subagents, and their pane. `agent-tower uninstall --opencode`
removes it. Event mapping, what was checked and the gaps: `docs/opencode.md`.

With OpenCode 2 installed (the image has it), OpenCode with its web page is the Tower's default agent: new tabs, new
patrols and `/delegate` start it unless you pick Claude or Codex. `default_agent = "claude"` in
`~/.config/agent-tower/config.toml` turns that back (`docs/opencode.md`, "OpenCode 2").

## Your own chat bot (remote MCP)

Claude Desktop, Claude Code on your laptop, Codex, Cursor, LM Studio, VS Code or any other MCP client can use the tower
at `<tower address>/mcp`: see the sessions and what waits on you, write to a tab, answer its questions, stage its
drafts, open a tab, notify you. Tower control → **MCP** has the token, a config to copy per client, read-only and off
switches, and the recent calls: [docs/remote-mcp.md](docs/remote-mcp.md). From claude.ai and the Claude phone app:
`./tower-install public work on` ([docs/install.md](docs/install.md#public-mcp-for-claude)).

## The web app

The tower as one page of OpenCode tabs, no tmux: a card sidebar, the shared Chrome, Patrols, Tower control, the tab
menu and New tab, pushes, and the phone layout. Tower control → Start page: **Web app** (or `agent-tower web on`) makes
the address open it at `/web/`; the terminal tower stays at `/?terminal`: [docs/web.md](docs/web.md).

## Dagu workflows

With a workflow file for [Dagu](https://github.com/dagucloud/dagu) (in the image, idle until there is one), an agent starts a prepared workflow and the user
follows it, and answers its questions, in the side panel: [docs/dagu.md](docs/dagu.md).

## Scored objectives (planned)

A long-running job brings a scorer; the Tower keeps the session's score, feeds it to the agent, sets its beat, books
idle time and shows it in a Score panel. Design, not built yet: [docs/objectives.md](docs/objectives.md).

## Home pane and dashboard

```bash
agent-tower                   # home pane: what needs you, recent seed and skill changes, system (the tower tab)
agent-tower ui                # the session dashboard
```

The home pane is what the tower tab shows. The browser tabs carry each session's state (from hooks), so the tower
tab shows the workspace instead: seed and tower version, sign-ins, open prompts and unread finished turns across
tabs, skills changed in the last 14 days (✚ new, ✱ changed, ✖ removed), recent seed commits, tower updates and local
memory edits, the workspace's repos (branch, uncommitted files, ahead/behind) and sessions without a tab. Lines
that arrived since you last had the tab open are marked ●. It refreshes every 30 s; `d` opens the dashboard and
`agent-tower system` shows the full System view.

**Token use** of every Claude, Codex and opencode session is kept in the Tower's database (`token_usage`: one row per
session or subagent, hour and model), because Claude Code deletes its transcripts after 30 days. The home pane counts
every 5 minutes. `agent-tower tokens` prints it by session, `--by day` or `--by model` (`--days 0` = everything), and
`--csv` writes every row for analysis. Tower control's **Tokens** card draws it: a bar per live session, columns per day and the biggest
closed sessions of the last 7, 30 or 90 days (`--json`). Uncached input, cache writes, cache reads and output are counted apart, and weighted by
**estimated cost**: what the tokens would cost at the providers' API list prices (`src/agent_tower/prices.py`, per model). On a
subscription that is not money spent, but it makes sessions and models comparable. A model without a known price shows "?", never $0; add it there.

The dashboard below reads what agents report. Reporting is off unless `reporting = true` in
`~/.config/agent-tower/config.toml`; with it off, agents get only a short rules block (name your tab with
`agent_set_tab`), no reminders and no forced reports.

Keys:

| key | action |
|---|---|
| ↑ ↓ | select a session |
| `space` | fold or unfold its subagents |
| `z` | fold all |
| `n` | show only sessions that need you (press again for all). They also get a yellow `◆ NEEDS YOU` badge, sit at the top, and are counted in the header: a prompt or question is open, the session is blocked, or its turn ended with a `waiting_for` |
| `f` / `1`-`9` | filter: all, needs-you, active, attention, working (includes background), background, waiting, blocked, stale, idle. Any filter other than `all` shows a yellow FILTER badge with the hidden count. Press `1` for all |
| `s` | sort: activity, started, project |
| `e` / `o` | events tab / overview tab |
| `y` | System tab: tower version and updates, seed repos, skills, memory, plugins, sign-ins (also `agent-tower system`) |
| `d` | show or hide the detail panel |
| buttons under the header | go to pane, continue, status report, needs you, kill (click twice), refresh. Same actions as the keys |
| `a` | toggle the drinking bird in the detail pane (dips while sessions work, faster with more; stops head-up with a flashing hat when something needs you; dozes when all idle) |
| `b` | cycle the bird through its moods (working, background, idle, needs you, back to live) to preview drawings |
| `g` or double-click | jump to the session's tmux pane (subagents and runs go to their session) |
| `c` | type `continue` + Enter into the session's pane |
| `p` | ask the session for a status report (types a prompt telling it to call `agent_status_update`) |
| `k` `k` | send SIGTERM to the session's dedicated agent process (press twice within 3s) |
| `h` | show finished items. Ended sessions and finished subagents are hidden immediately. Finished training runs stay visible for 10 minutes by default. |
| `q` | quit |

You can quit or restart the dashboard at any time while agent sessions carry on.

### tmux

There is an example config in [`examples/tmux.conf`](examples/tmux.conf). The short version:

```bash
tmux new-window -d -n tower agent-tower          # own window
tmux split-window -h -l 45% agent-tower          # or a side pane
```

Add `bind T run-shell "tmux select-window -t tower || tmux new-window -n tower agent-tower"` to `~/.tmux.conf` so `prefix T` always takes you to the tower.

Over SSH: `ssh -t devbox tmux new -A -s tower agent-tower`.

### Plan pane

`agent-tower plan` shows where one agent is on its plan, live: finished steps ✓, the running step ● with its
latest tool call underneath, steps still to do ○, a stale step ◷ (no events for 10 minutes), a step that needs you !
(the agent is waiting or has an open blocker), and dropped steps ◌ crossed out when the plan changed. Click a step
or press Enter for its tool calls; subagents show under the step that started them. ←/→ switches between agents
active in the last 6 hours, `d` hides dropped steps, `q` closes.

It is off until you open it, or until the session enters plan mode. `agent-tower plan --toggle` splits it beside the agent's pane (46 columns,
`--width`) and closes it again; it uses the terminal's own background. Bind it once:

```bash
bind P run-shell "agent-tower plan --toggle --pane '#{pane_id}'"
```

**Plan mode.** When a Claude Code session in tmux enters plan mode (`/plan`, Shift+Tab), the tower opens its plan
pane, once per session: no hook fires on the mode change itself, so it opens with the first prompt or tool call that
carries `permission_mode: "plan"`. It never closes the pane or opens a second one. Off for every session with
`plan_mode_pane = false` in `~/.config/agent-tower/config.toml`, for one with `AGENT_TOWER_PLAN_MODE_PANE=0` in its
environment, and for the rest of a session after `/side-plan off`.

While open it sets `@plan` on the agent's window (`3/6`, `!` when it needs you), so a status format can show
`#{@plan}` next to the window name.

The steps come from, newest wins: the `plan` field of `agent_status_update` (the protocol asks for it on work with
3 or more steps; `agent-tower update --plan` from the CLI), Claude Code's `TodoWrite` and Codex's `update_plan`,
and the plan you approve when Claude Code leaves plan mode (`ExitPlanMode`: its top-level numbered items, or its `##`
headings, as steps to do). Right after the approval a synchronous PostToolUse hook (matcher `^ExitPlanMode$`; every
other tool's PostToolUse stays async) tells the agent to track those steps with TodoWrite under exactly those
titles, so they tick off in the pane. `plan_mode_pane = false` switches that off together with the pane.
An agent without a list gets done / now / next from its finished tasks, `current_task` and `next_action`.

## How it works

```
Claude session ──hooks (async)──► agent-tower hook ──┐
       │                                             ├──► SQLite (WAL) ◄── agent-tower (Textual, read-only)
       └─────stdio──► agent-tower mcp (MCP tools) ───┘
```

**Hooks** are the observed side. Each hook runs a short process (about 60 ms) that writes the raw payload to `events` and updates the projection in `agents` in one transaction. It always exits 0, so it can never break a session. Every hook is `async`, except `SessionStart` and `SubagentStart`. Those two run synchronously so they can inject an `[agent-tower]` context block: the session's key, its original objective and its last reported task. After compaction `SessionStart` fires again with `source=compact`, which is how the objective survives compaction.

**MCP** is the reported side. It offers `agent_register`, `agent_status_update`, `agent_task_complete`, `agent_get_context`, `agent_get_children`, `agent_add_blocker` and `agent_resume`.

The server works out which session is calling it from its parent `claude` process: the hooks record the same pid. Subagents share that process, so they pass the `agent_key` from their injected context.

**Sessions without the MCP tools** (for example, ones started before the install) can report through the CLI: `agent-tower register "<objective>"` and `agent-tower update --status --task --next --waiting-for`. Both find the calling session from the process tree.

The **original objective is immutable**. Changes are stored as revisions.

What the agent reports is kept separate from what hooks observe. The detail panel shows the two side by side, and a self-reported `working` never counts as proof of activity.

### Status

| status | meaning |
|---|---|
| ▶ working | prompt or tool activity |
| ○ idle | turn finished (`Stop`), waiting for the user |
| ◐ background | turn finished, but work it started is still running: background shells, monitors or background subagents, as listed in the `Stop` event's `background_tasks`. Shell and monitor tasks are checked against the live shells under the session's `claude` process, so a stale list doesn't count. The session wakes up by itself when they finish. Artifact live-update listeners are ignored. |
| ◆ waiting | a permission prompt or input dialog is open (`Notification`) |
| ■ blocked | agent reported an open blocker |
| ⚠ stale | working, but no events for `stale_after_s` (15 min). The `…` marker means quiet for `quiet_after_s` (3 min) |
| (in a tool) | one tool call still running (`PreToolUse` with no `PostToolUse` yet, in the current turn) keeps a session ▶ working rather than ⚠ stale, for up to `in_tool_max_s` (60 min); the row shows `⏳ 25m Bash …`. An open `AskUserQuestion` / `ExitPlanMode` counts as ◆ waiting |
| ✗ dead | the session's `claude` process is gone and no `SessionEnd` arrived |
| ✓ completed | `SessionEnd` / `SubagentStop`. Silence never marks a session completed |

Sessions that started before the install appear on their first hook event.

**Out-of-date summaries.** If the agent's last report is older than `report_stale_after_s` (10 min) *and* tool calls finished after it, the reported task is dimmed with its age (`↻38m eval on val split`), the overview marks `updated` as out of date, and `status --json` sets `reported.out_of_date`. A report made just before one long tool call is not flagged. `status --json` also gives `in_tool` (tool, detail, running_s).

**Delegated tabs.** A session started by `/delegate` carries its supervisor's session key in `AGENT_TOWER_PARENT`
(`delegate.sh` reads it with `agent-tower whoami`), and the hooks record it once as `delegated_by`. `status --json`
gives each session `delegated_by` and `delegated` (the tabs it started: key, name, kind `delegated`, status, state,
nav_pane), kept apart from `children` (its subagents). The browser terminal groups those tabs after their
supervisor's tab. Tabs not started by `/delegate` are not linked (a message between sessions makes no such link).

**Messages between sessions.** Any agent can write to the one in another tab, whether that runs Claude Code, Codex or
OpenCode (its web page too): `list_sessions` shows who is there, `message_session(to, text)` sends (`agent-tower messages
sessions | send TO | show ID` in a shell). It arrives once the receiver is idle, as a prompt starting `[message #12 from
"collections" (opencode), another agent, not the user]`; the Tower does not count it as a turn of yours. If it can't be
delivered (tab closed, or not idle for 4 h) the sender is told. Two sessions can exchange 30 messages an hour. Not covered:
reaching an agent in the middle of its turn. Claude Code's own SendMessage keeps working between Claude sessions.

**Claude's artifacts in OpenCode and Codex.** Claude Code makes artifacts (live pages at claude.ai/artifact/…) with its
own `claude-artifacts` tools; other agents don't have them. Their Tower MCP server adds `claude_artifacts(tool,
arguments)`, which makes that one call through a headless `claude -p` on the user's claude.ai login and returns the raw
result: `publish_files` to create or update a page from files, `get_artifact`, `list_files`, `read_file`, `guide`, …
(`artifacts.py`; details in `docs/opencode.md`).

### Signals (⚑)

These are hints that a session needs a look. They are heuristics, not judgements. They appear in the `attention` column and the detail panel, and the `attention` filter shows only flagged sessions.

| signal | when |
|---|---|
| `loop` | the same tool + input appears 4 or more times in the last 12 calls |
| `failing` | 3 or more tool failures in a row |
| `no-progress` | still running tools, but no completed task, registration or report for 30 min |
| `conflict` | the agent says *working* but has been idle for 5+ min, or reported completed/blocked/waiting and kept running tools |
| `unregistered` | no objective 3 min into a session that has had a prompt |
| `orphan` | a subagent is still active after its parent ended |
| `waiting-child` / `children` | the parent is waiting on subagents, or has subagents running |
| `needs-input` | a permission prompt or dialog is open |

There is deliberately no "% complete". Nothing gives a defensible basis for one.

### Training runs (MLflow-style)

Runs show as `◷` rows under the session that launched them:

```
 ◷ training   4m      └ ◷ M12 ranker-col    8/20 ███░░░░░   val_ndcg10 0.2569 (best 0.2569) vs 0.2405  ▁▂▄▅▆▇▇█  ETA 1h01 · 5m/ep
 ⚠ stalled    46m     └ ◷ E70-ranker-multi  3/12 ██░░░░░░   val_ndcg10 0.2220 (best 0.2220)            ▁▄█       ⚑ no new epoch for 46m
```

Select a run to see its progress, ETA, score to beat, link, and every metric's latest value, best value with its epoch, and trend line. The events tab (`e`) lists every reported point.

**Training logs are picked up automatically.** The dashboard tails `~/training-logs/log_train_*.txt` (set `log_glob` in `~/.config/agent-tower/config.toml`) every 15 s (or run `agent-tower scan-logs`). It needs no changes to the training code and costs no tokens:

- **Run id:** the log tag.
- **Name and link:** the `View run E65c … at: <url>` line.
- **Epochs and metrics:** each `epoch N:` line gives `val_ndcg10` (prod50 pools, falling back to the older single NDCG), plus harness/warm/cold, `loss` and `val_loss`.
- **Timing:** taken from the `[Ns]` stamps.
- **Finished:** when the `best val NDCG@10` line appears.
- **Failed:** a traceback, once the log has gone quiet for 10 min.
- **Owning session and total epochs:** from the tool call that mentioned the tag and its `--epochs N`.

Other log formats can be added as `[[log_watch]]` entries in config.toml. See `logwatch.py` for the fields, and set `log_watch = []` to turn tailing off.

You can also report directly. There are two ways. Both attach the run to the Claude session they run under. A run reported by a watcher subagent is shown under that watcher's parent session.

- **From an agent** (for example the run watcher): the MCP tool
  `run_progress(run_id, epoch, total_epochs, metrics={...}, primary_metric, target, link, status, note)`.
- **From any script, no LLM:** the CLI. It always exits 0, so training never dies because of the tower.
  ```bash
  agent-tower run M12 --epoch 3/20 -m val_ndcg10=0.212 -m loss=1.83 --primary val_ndcg10 --target 0.2405 --link "$URL"
  agent-tower run M12 --status finished            # or failed --note "OOM at epoch 7"
  agent-tower runs                                 # list runs
  ```
  Python helper that adds no dependency (for example in `mlflow_logs.py`):
  ```python
  import shutil, subprocess
  def tower(run_id, epoch=None, total=None, **metrics):
      exe = shutil.which("agent-tower")
      if not exe:
          return
      cmd = [exe, "run", run_id] + (["--epoch", f"{epoch}/{total or ''}".rstrip("/")] if epoch is not None else [])
      cmd += [a for k, v in metrics.items() for a in ("-m", f"{k}={v}")]
      subprocess.run(cmd, capture_output=True, timeout=10)
  ```

**How the numbers are worked out:**

- **Best:** higher is better, except for metrics whose name contains loss, error, rmse, mae or perplexity. Override with `--lower-is-better` or `higher_is_better`.
- **Primary metric:** the first `val_*` metric unless you set one.
- **Seconds per epoch:** the median time between epoch changes. ETA is that times the epochs left.
- **Stalled:** no new epoch for max(10 min, 2× the usual epoch time), with no updates either.
- **Lost:** no updates at all for 3 hours. It counts as ended.

Epoch out of total is the one percentage the tower shows, because it has a real basis.

### Forced status reports

Agents often skip the end-of-turn report: before enforcement, only 25–35% of user turns ended with one. So the `Stop` hook is synchronous. When a turn that you started ends without any report (MCP or CLI), it blocks the stop **once**, and Claude makes one `agent_status_update` call before stopping.

- **Never asked:** subagents, automatic wake-up turns (task notifications, hand-backs), and the follow-up stop (Claude Code's `stop_hook_active` loop guard).
- **Cost:** one small extra model call, about 5 seconds, only on turns that forgot.
- **Setting:** `enforce_updates` in config.toml.
  - `"work"` (default): only turns that used at least `enforce_min_tools` (1) tool, or ran longer than `enforce_min_s` (120 s). Pure Q&A turns don't change the task, and the detail panel shows the agent's "last said" line for free.
  - `"always"`: every user turn.
  - `"off"`: never.
- **Tracking:** each nudge is logged as an `enforce_update` event.

### How the objective survives

- **Every turn:** the `UserPromptSubmit` hook adds a one-line `[agent-tower] Original objective: …` note.
- **After compaction or resume:** `SessionStart` re-adds the full block: objective, revisions, last task and open blockers.
- **Storage:** the objective lives in SQLite, not in the conversation. It can only be changed through `objective_change`, which records a revision.

## Notifications

Every hook-observed request for the user is stored in the `notifications` table: an open permission prompt or
question (`permission`, `question`, closed when it is answered), a finished turn (`turn_done`, with the agent's last
question or first line, unread until the user has the tab open or answers), and pushes an agent sends itself
(`ping`). The browser bar's dots, bold tabs and tab lines come from it, so they work without any agent reporting.
`agent-tower inbox [--unread]` lists them; a push records what it did in the row it was about (`push`).

Agents can ping your phone and desktop with Web Push, through the browser terminal.

- **Turn it on per device:** long-press a tab → **🔔 Turn on notifications on this device**, then **Send a test
  notification**. The page must be https (Tailscale Serve) or localhost. On iPhone, add it to the Home Screen first
  and open it from there.
- **Tell an agent when:** `/pingme` (the [pingme skill](skills/pingme/SKILL.md)) with nothing after it pings when the
  session needs input or finishes a turn. `/pingme when the run ends`, `/pingme when val nDCG passes 0.21`,
  `/pingme off` and `/pingme list` also work.
- **Hand work to a new tab:** `/delegate <what>` (the [delegate skill](skills/delegate/SKILL.md)) writes a brief, starts a
  new Claude session in its own tmux window with it, and keeps the current session as supervisor: it relays your
  decisions to the tab, checks the tab's proof and reports back. Agents open a tab only when you ask for one or say yes
  to their offer; otherwise they use a standard subagent.
- **Hand the user a command:** the [user-run skill](skills/user-run/SKILL.md) opens a split beside the agent with
  the command typed but not run (logins, sudo, MFA). Until the agent closes it, the tab shows needs input with the
  step: `press Enter: <cmd>`, `running: …`, `done (exit N): tell Claude`.
- **A shell pane beside the agent, and sign-ins:** the [interactive-cmd skill](skills/interactive-cmd/SKILL.md) gives
  each agent one reusable "IDE" pane for commands the user should see, type into or start (staged, never run for
  them when they hold their creds), marks the tab and pushes when the pane waits, and wakes the agent when a command
  ends. Its `login-pane.sh --panel <cmd>` runs a sign-in that draws with `agent-tower qr --hold` out of sight and shows
  it as the HTML sign-in panel beside the agent's tab (QR code, code, links, a paste field, Cancel).
- **Answer an agent's questions by clicking:** `/questions` (the [questions skill](skills/questions/SKILL.md)), Ctrl+Alt+Q
  or the tab menu → **Ask for open questions** has the agent collect its open decisions, also ones it settled by
  assumption. Agents with several decisions for you send them on their own (`ask_user` MCP tool). They show as a list
  beside the terminal: pick, type, skip or leave it to the agent. The answers are typed into the session as your next
  message (`[answers #12] 1. Deploy window: tonight · …`) once it is idle. The agent is not blocked meanwhile. For
  Claude, Codex and opencode sessions in a tab. Codex needs the Tower's hooks approved once (it asks at its start).
  Each `ask_user` with new questions also sends one push (kind `question`, no rule needed: the tab's name, how many
  are open and the first new one); tapping it opens that tab with its questions panel open, also if you had closed it.
  Withdrawing them or asking the same ones again pushes nothing.
- **Copy or stage the messages an agent drafts for you:** agents put Slack replies and DMs in a drafts panel beside
  the session (`draft_message` MCP tool, the [drafts skill](skills/drafts/SKILL.md)), newest first: title, who it is
  for, the text to edit, and **Copy**, **Stage** and **Done**. Stage types `[stage draft #12] to DM Jason: …` into the
  session once it is idle (a long text as a command to read it with); the agent stages it with its Slack tool and
  reports back (`draft_result`), and the draft shows staged (with its link) or not staged (with the reason, e.g. an
  older draft in that DM). Edits are kept per browser until the draft is put away. The tab menu's **Message drafts**
  brings a closed panel back.
- **See an agent's plan:** `/side-plan` (the [side-plan skill](skills/side-plan/SKILL.md)) opens the [plan pane](#plan-pane) beside
  the agent. The skill also has agents send and update their step list on work with 3 or more steps.
- **Rules the Tower checks from hooks** (`ping_rules` MCP tool, `agent-tower ping on|off|list`): `input` (a prompt is
  still open after 30 s), `done` (turn finished, no reply within 60 s), `blocked` (blocker, or status blocked or
  failed), `run` (a reported training run ended). Rules belong to a session, or to every session (`--everyone`), and
  expire after 24 h unless told otherwise. Hooks never send anything themselves: they start a detached
  `agent-tower push check` so a slow push service can't hold up a session.
- **Anything else** (a metric threshold, a merged PR) the agent watches itself and sends with `notify_user` /
  `agent-tower notify "<message>"`.
- Tapping a notification opens that agent's tab (a `question` push also its questions panel). Pushes are rate-limited per session (one per kind per minute, no
  repeated text within 10 minutes, 30 an hour overall). `agent-tower push devices`, `push test` and `push log` help
  with debugging. The VAPID key is `<home>/vapid.pem` and devices are kept in the database. Payloads are encrypted end
  to end (RFC 8291), so the push service only sees ciphertext.

## Images in a pane

`agent-tower image FILE.png` draws a PNG in the tmux pane it runs in: a sign-in QR code, a chart, a screenshot.

```sh
agent-tower image --check && agent-tower image qr.png        # print it; scrolls with the text like any output
agent-tower image --hold --caption "Scan to sign in" qr.png &  # in a script: on screen until killed, redrawn on resize
pid=$!; …; kill $pid
```

- It fills the pane's width (`--cols N` for less) and fits under the caption without scrolling. Pixels stay square
  and sharp (nearest-neighbour), so a ~95-module QR code fits an 86-column side pane and a phone reads it.
- `--check` exits 0 when a client looking at this pane can draw images, 3 when none can; printing also exits 3 then.
  Use it to offer another way (a page in Chrome, a link). Clients that can't draw see a `SIXEL IMAGE (WxH)`
  placeholder.
- tmux drops a pane's images when the pane changes size (zoom, a resized browser window, a phone looking at the
  same tab). A program that waits while it shows one runs it with `--hold`, which clears the pane and draws it again
  after every resize. Tab switches, redraws and scrolling keep it.

How it works: the browser terminal's page turns on ttyd's `enableSixel` (xterm.js's ImageAddon), tmux (3.4+,
built with sixel) keeps the image in the pane and draws it for every client whose terminal answered its device query
with sixel, and `browser/pixel-size.py` gives ttyd's tty the pixel size tmux needs (ttyd sets only columns and rows,
and without a pixel size tmux draws the placeholder). Standard library only; PNGs up to 8 bits per sample (16 is
cut to 8), not interlaced.

### Sign-in panel: `agent-tower qr`

`agent-tower qr URL` draws a sign-in panel in the pane: a caption, the QR code of URL as an image (a phone scans it;
a QR made of text characters does not work for long URLs, they wrap), then two short links ("Open in the tower
browser", "Open in another browser"; a long URL behind each, so nothing gets cut when copied). Pure Python, no
dependencies (`qrcode.py` is the encoder). The image is sized so the text under it fits the pane.

```sh
agent-tower qr https://github.com/login/device --code ABCD-1234 --caption "GitHub sign-in"
agent-tower qr "$url" --local-url "$url_for_localhost" --hold &   # a script waiting for a sign-in
qr=$!; …; kill $qr
agent-tower qr --copy "$url"                                       # the clipboard of the user's device
```

- `--code CODE` shows a one-time code in bold; the QR code still opens URL. `--local-url` is the link for the
  tower's own 🌐 Chrome, for a URL that redirects to localhost (such a link only works there); the other link is
  always URL.
- `--hold` keeps the panel on screen until killed: redrawn after every resize and when someone switches to the tab.
  It reads no input, so a script that reads the terminal itself (a pasted code) keeps stdin and copies with
  `agent-tower qr --copy TEXT` (OSC 52 through tmux, which the browser terminal turns into a clipboard write).
  `--hint TEXT` and `--footer TEXT` add lines under the links.
- `--keys` (a script that does not read the terminal): the panel reads `/dev/tty` itself, `c` + Enter copies the
  code (or the link without a code), `l` + Enter the link.
- Exit 3 when no client of the tmux session can draw images (checked over every client of the session, not only the
  ones looking now): show your own link or page instead.

## Cron jobs

Scheduled jobs that start an agent at a set time, on this tower with its sign-ins and Chrome (Claude Code's own
`/loop` dies with its tab; `/schedule` runs in the cloud).

**Every run is a normal agent session and costs tokens like one.** Add only jobs you want, and keep their prompts
short and specific.

- **Jobs** live in `~/.config/agent-tower/jobs.toml` (`AGENT_TOWER_JOBS` overrides it). The file is read again when
  it changes, and a bad entry is reported without stopping the others:

  ```toml
  [[job]]
  name = "morning board"
  when = "0 8 * * 1-5"            # minute hour day-of-month month day-of-week, the tower's local time
  folder = "~/work"
  prompt = "/board-upkeep audit"   # mode "open" (the default): every run a fresh session in a new tab in folder
  model = "sonnet"                 # optional: claude --model (opus, sonnet, haiku, fable or a model id)

  [[job]]
  name = "prod errors"
  when = "0 */4 * * *"
  session = "<claude session id>"  # mode "resume" (one long session, prefer open): typed into its tab once idle,
  prompt = "Any new prod errors?"  # or `claude --resume <id> "<prompt>"` in a new tab when its tab is closed
  paused = false
  ```

  `when` takes `*`, lists, ranges, steps, names (`mon-fri`, `jan`), day of week 0-7 (7 is Sunday) and `@hourly`,
  `@daily`, `@weekly`, `@monthly`, `@yearly`. If both day of month and day of week are restricted, the job runs
  when either matches, as in Vixie cron.
- **Fresh sessions with handover notes:** an open job starts a fresh session every run, so no run drags the
  context of the ones before. What a run needs to know comes from the job's **handover notes**: the run's prompt
  starts with them, and at its end the agent rewrites them in its report (`notes="…"`, up to 4000 characters, they
  replace the old ones). A run that reported without notes keeps the old ones; a run that left no notes also hands
  on its session's last answer. Seed or correct the notes by hand in the job's form, with
  `cron_jobs(action="notes", name=…, notes=…)` or `agent-tower cron notes NAME < file` (without stdin it prints
  them). They live in `cron-state.json` (`notes`), follow a rename and go with a removed job. The Cron tab shows
  their age and who wrote them in the job's folded details.
- **Digest, for you:** the notes are for the next agent; the **digest** is for you: the job's current state in plain
  words, the whole picture rather than one run. Each run rewrites it in its report (`digest="…"`, up to 2000
  characters): the first line is a headline, a line ending in `:` heads a group, `- ` starts an item and `- NEW `
  marks one that is new since the last run. A fresh run gets the current digest to carry open items over; a report
  without one keeps the old one, a follow-up passes one only if the state changed. Kept in `cron-state.json`
  (`digest`), it goes with a removed job like the notes.
- **Tabs:** a job's tab is named "⏰ <job name>" (cut to 48 characters, the ⏰ kept), so scheduled tabs stand out.
- **Finished tabs close by themselves** (`cron_tidy.py`, checked once a minute): a run that reported ok and ends
  without a question closes 10 minutes after it finished. A run that reported warn or fail, sent no report or ends with
  a question stays until an hour after you looked at it, at most 24 hours, and at most three per job. A tab you are
  looking at, typed a prompt into, or that works or waits for you is never closed. Jobs need no "close your tab"
  step in their prompt. The report and the session stay: read or resume it from the job's previous runs.
- **Rules:** a run is skipped while the job's previous run still works (its tab's agent is mid-turn, or a resume prompt
  still waits for the session to go idle). Runs missed while the tower was down are not made up. Each run (started,
  typed, skipped, failed) goes into `<home>/cron.log`.
- **Where it runs:** the scheduler runs inside the Tower home pane, so it comes back with the dashboard after a restart.
  Job tabs open at the end of that tmux session, in the background. One scheduler per tower: a lock in the Tower's
  home decides which, and another home pane takes over if that one stops. On a tower without a home pane,
  `agent-tower cron` runs the scheduler on its own, with a status view.
- **Tower control:** in the browser terminal, the logo tab opens **Tower control**, a page (not a terminal) in
  sub-tabs: **Overview** (what needs you, filled up to ten rows with recent sessions and their estimated cost, tokens and estimated cost per live session, day and closed session, the tower's code, seed and sign-ins, Claude and Codex subscription usage, the next cron
  runs, sessions without a tab), **Cron**, **Changes** (skills and other changes of the last 14 days, by source), **Repos** (the workspace
  checkouts) and **System** (`agent-tower system`). It reads `agent-tower home --json`, `tokens --json` and `system --json --offline`;
  the release and sign-in checks themselves stay with the home pane in the tower tab, which refreshes them. The browser never shows that pane: Tower control opens whenever the tower tab is the active one. In a Tower from the image, the Tower card has **Pull newest master**: it runs `tower-update master` (the
  tower then runs master and follows it), shows its last line, and the page reloads itself when the update restarts
  the window bar.

  The **Cron** sub-tab starts with what needs you (warn and fail reports, open actions, tabs waiting for input), then
  one line per job: its latest status and time, the digest's headline (the run's message when the latest run failed
  or still works) with the count of open actions first, the schedule and next run, 🗑 and a ⋯ menu (**Run now**,
  queued, starts within 15 s; **Pause**/**Resume**; **Edit**; **Peek** at its session). Under the line, the latest
  report's actions and **Follow up…**. Click the line to open the job: **Now** (the digest, with its age) beside the
  actions and Follow up (stacked on a phone), then its runs grouped by status, and folded: the task (prompt), how it
  runs, the model, the schedule and the handover notes. **+ New job** opens the form. The form shows the next three runs as you type the schedule. Below the table are the
  problems in `jobs.toml` and the run log. The logo gets a red dot
  when a run failed in the last day, a job's latest report is warn or fail, `jobs.toml` has a bad entry, or no
  scheduler runs. The home pane's SCHEDULED section shows the next runs and recent failures.

  **Run reports:** at the end of a scheduled run the agent posts
  `cron_jobs(action="report", name="<job>", status="ok"|"warn"|"fail", message="…", summary="…", digest="…", notes="…")`:
  `message` is one line (cut at 200 characters), `summary` a few lines on what this run did and found, `digest` and
  `notes` are described above. When you are needed it adds `actions`, at most 4 suggested buttons: `do` (an agent
  carries out its `instruction`; the click is your go for exactly that), `link` (opens `url`) and `dismiss`, with an
  optional `until`. A report with actions is pushed with them as notification buttons; a click is typed into the run's
  tab while it is open, else a fresh run gets it, and every later run is told your decisions. **Follow up…** on a job
  sends a question or command (typed or dictated) with the job as context, the same way. Every run's prompt names its
  job and asks for this report. Under the job's
  "Last run" the Cron tab shows the latest report: a green, amber or red dot and word,
  the message and its age (dimmed, "run before", once a newer run started). A warn or fail report counts like a failed run (the Cron tab's alert, the logo's red dot,
  the Overview's Cron card) until an ok report for that job clears it. Reports are kept in `cron-state.json` (the
  job's `report`; a rename keeps it, a removed job's report is dropped) and logged in `cron.log`. An unknown job name or another status is refused.

  **Subscriptions** (Overview, and rows in the System tab): your Claude plan and how much of its 5-hour and
  weekly limits is used, and the same for Codex. Nothing is fetched and no token is sent: Claude Code hands the limits
  to its status line, and `agent-tower install` sets `agent-tower statusline` as the status line if you have none
  (yours is kept; then Claude shows the plan only). Codex's numbers come from its own session logs. They are as fresh
  as the last turn of each.
- **Change them:** sessions use the `cron_jobs` MCP tool (`list`, `add`, `remove`, `pause`, `unpause`, `report`, `notes`;
  `session="this"` resumes the calling session, e.g. "every morning at 8, check the board here"). From a shell:
  `agent-tower cron list|add|save|rm|pause|unpause|run|queue|next|notes` (`add --model`; `run` runs at once inside tmux; `queue` hands the run
  to the scheduler).
  These tools rewrite `jobs.toml` and keep only its header comment.

## Configuration

`~/.config/agent-tower/config.toml` (all optional):

```toml
stale_after_s = 900
quiet_after_s = 180
hide_ended_after_s = 600
tower_hide_windows = ["supervisor"]   # sessions in these tmux windows are left out of the dashboard
workspaces = ["~/research_projects"]   # folders kept apart: a dashboard started inside one shows only it; `agent-tower ui --all` shows all
refresh_s = 1.0
# signal thresholds
loop_window = 12
loop_repeats = 4
fail_streak = 3
no_progress_s = 1800
conflict_idle_s = 300
unregistered_s = 180
report_stale_after_s = 600
in_tool_max_s = 3600
# reopen lost tabs when the dashboard starts after a tmux restart (default: Docker image only; host installs use restore/)
reopen_after_restart = true
reopen_max_age_s = 259200   # skip the reopen if the last list of open tabs is older than this

[models]   # models the browser terminal's new-tab form offers, instead of each agent's built-in list
claude = ["opus", "sonnet"]
opencode = ["anthropic/claude-opus-5-5"]

[score]   # the browser terminal's score panel (browser/score_state.py)
dir = "~/.local/state/acme-objective"   # where your hook writes <session_id>.json (default $XDG_STATE_HOME/tower-score)
repos = { web = "acme-org/acme-web", api = "acme-org/acme-api" }   # card "web#12" links acme-web #12, "web-pr#12" its PR #12

[issues]   # issue/PR hover cards in the browser terminal (browser/issue_info.py); [score].repos counts too
repos = { docs = "acme-org/acme-docs" }   # "docs#3" (and "acme-docs#3") gets a card; a bare "#3" never does
project = "Acme board"   # the board whose Status column the card shows, when an item is on several projects
```

A commented template with every key: [`examples/config.toml`](examples/config.toml).

Env overrides: `AGENT_TOWER_HOME` (data dir, default `~/.local/share/agent-tower`) and `AGENT_TOWER_DB`.

## Supervisor

A separate Claude session in its own tmux window can watch all the others. Its brief is [`SUPERVISOR.md`](SUPERVISOR.md), and it reads the tower through `agent-tower status --json`. In any Claude session, `/tower-supervisor` loads it. That skill lives in `skills/tower-supervisor/`, and `agent-tower install` symlinks it into `~/.claude/skills`. To start one in its own window:

```bash
tmux new-window -n supervisor -c /path/to/agent-tower \
  'claude "/tower-supervisor"'
```

## Diagnostics

```bash
agent-tower doctor            # paths, schema, hook count, MCP registration, hook latency
agent-tower status            # plain-text snapshot
agent-tower events -n 50      # recent events (add --session <id>)
agent-tower backup            # online SQLite backup into $AGENT_TOWER_HOME/backups (keeps 7; the dashboard also does this daily)
tail -f ~/.local/share/agent-tower/tower.log
```

Raw hook payloads are stored in `events.payload`, so you can debug schema surprises with `sqlite3 ~/.local/share/agent-tower/tower.db`.

### Troubleshooting

- **A session is missing.** It started before the install, or it hasn't fired a hook yet. Send it any prompt. Check `agent-tower doctor`.
- **MCP tools say "has not seen this session".** No hook has fired for that session yet. Pass `agent_key=<session_id>`.
- **Everything shows as dead.** The dashboard can't see the `claude` processes. Run it as the same user, on the same box.

## Development

```bash
uv sync
uv run pytest -q
AGENT_TOWER_HOME=/tmp/tower-demo uv run python scripts/demo_seed.py && AGENT_TOWER_HOME=/tmp/tower-demo uv run agent-tower
```

Code layout:

- `src/agent_tower/store.py`: event ingestion, projections and the MCP operations.
- `view.py`: status rules.
- `signals.py`: the ⚑ heuristics.
- `tui.py`: the dashboard.
- `hook.py`: the hook entry point.
- `mcp_server.py`, `installer.py`, `cli.py`.

Schema migrations live in `db.py` (`PRAGMA user_version`).

## Roadmap

- **Done:** Milestone 1 (infrastructure and dashboard) and Milestone 2 (objective protocol, signals, parent/child supervision).
- **Done since:** file-change tracking (Edit/Write/NotebookEdit, shown as FILES CHANGED in the detail panel) and configurable signal thresholds. See [ACCEPTANCE.md](ACCEPTANCE.md) for the MVP checks.


## The bird

The bird appears in terminals at least 100 columns wide, and beside the title of Tower control in the browser
terminal (the logo tab), where it acts out the tab bar: it looks up when a tab needs you, dips while tabs work (faster
with more of them) and dozes otherwise. The browser gets the same frames from `agent-tower bird --json`.

The mascot in the detail pane is drawn from PNG sprite sheets in `src/agent_tower/assets/`. Frames are 20x16 px, exported at scale 1, and any grid layout works. The tower reloads a sheet within a second of it being saved. Transparent pixels show a dark grey a shade lighter than the tower background. By default each pixel is drawn as a solid square (40x16 cells), which renders cleanly in any terminal; `bird_scale = 1` in config.toml uses half-block characters (20x8 cells), which look rough in terminals that leave gaps between lines.

| File | What it shows |
|---|---|
| `bird_dip.png` | the dip cycle played while sessions work. Frame 0 is the upright rest and is held longer. Any number of frames. |
| `bird_needs.png` | 1–2 frames, alternated when something needs you |
| `bird_idle.png` | 1+ frames, looped slowly when everything is idle (z's are added) |

To edit them in Piskel, import a sheet as a sprite sheet with frame size 20x16, repaint it, then export a PNG sprite sheet at scale 1 to the same file name. `python -m agent_tower.bird export [DIR]` regenerates the starter sheets. If no `bird_dip.png` exists, the bird falls back to the rotated sprite in code.
