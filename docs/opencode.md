# opencode in the Tower

[opencode](https://opencode.ai) is a third agent next to Claude Code and Codex: an OpenCode button in the new-tab
form, its sessions on the dashboard with status, waits, tools, plan and notifications, and the agent-tower and shared
Chrome MCP servers inside it. Everything below was checked on **opencode 1.19.6** (the version the image pins,
`OPENCODE_VERSION` in `docker/Dockerfile`) by running its TUI in tmux with a probe plugin and a free model.

## How it hooks in

opencode has no command hooks like Claude Code's or Codex's. It runs **plugins** (JS/TS modules) inside its own
process and calls them with its events. `agent-tower install --opencode` writes the Tower's plugin to
`~/.config/opencode/plugins/agent-tower.js` (global plugins there load by themselves; the source is
`src/agent_tower/opencode_plugin.js`, with the `agent-tower` path filled in). The plugin turns opencode's events into
the hook payloads the Tower already reads from Claude Code and pipes each to `agent-tower hook --opencode`, one at a
time and in order.

| Facts (1.19.6) | |
|---|---|
| Where plugins run | In the TUI's own process, the one in the tmux pane: comm `opencode`, `TMUX_PANE` set. The hook's parent is that process, so the Tower records pid and pane as for Claude. |
| MCP servers | Started by the same process, so `agent-tower mcp` finds its caller by parent pid, as for Claude (no `agent_key` needed for main sessions). `agent_register` from opencode was checked end to end. |
| Session ids | `ses_…` (not UUIDs). Subagents (task tool) are **child sessions** with `parentID`; the plugin reports them as subagents of the root session. |
| tmux | `pane_current_command` is `opencode`; the terminal title is `OC \| <session title>`. |
| Launch flags | `--prompt=<text>` starts on a prompt (attached: yargs reads a separate value that starts with `-`, such as a Markdown bullet, as flags); `-s <id>` resumes; `-c` continues the last; no flag for a session name. |
| Name | The new-tab form passes the tab name as `AGENT_TOWER_TITLE`; the plugin sets it as the first session's title through opencode's API (`client.session.update`). |
| Config | Global `~/.config/opencode/opencode.json` (`$XDG_CONFIG_HOME`); `mcp: {name: {type: "local", command: [...], enabled}}`. |
| Rules | Global `~/.config/opencode/AGENTS.md`; **without one opencode reads `~/.claude/CLAUDE.md`**, which already holds the Tower's reporting rules and the browser rules. So the Tower writes into AGENTS.md only when the user has one. |
| Skills | opencode reads `~/.claude/skills` (and `~/.agents/skills`) besides its own, so the seed's skills reach it with no extra links. |
| Updates | It updates itself unless `OPENCODE_DISABLE_AUTOUPDATE=1` (set in the image, which pins the version). |
| Exports | opencode calls **every exported function** of a plugin file as a plugin: the Tower's plugin exports only `AgentTower`. |

## Event mapping

| opencode | Tower hook event | Notes |
|---|---|---|
| `session.created` (no `parentID`) | `SessionStart` (`source=startup`, `model=provider/model`) | |
| `session.created` (child) | `SubagentStart` (`agent_id` = child id, `agent_type` = its agent) | |
| first event of a session never created in this process | `SessionStart` (`source=resume`) | `opencode -s <id>` |
| `chat.message` (user, root session) | `UserPromptSubmit` | waited for, so the Tower's turn reminder is in that turn's system prompt |
| `tool.execute.before` / `tool.execute.after` | `PreToolUse` / `PostToolUse` | tool names mapped to Claude's (`bash`→`Bash`, `todowrite`→`TodoWrite`, `agent-tower_x`→`mcp__agent-tower__x`, …); `filePath`→`file_path` |
| tool part with `state.status = error` | `PostToolUseFailure` | a rejected or failed call never reaches `tool.execute.after` |
| `permission.asked` | `PermissionRequest` | `tool_input` from its metadata (`command`, `filepath`) |
| `permission.asked` in a subagent | also `Notification` `subagent_permission` on the main session | the prompt blocks the whole TUI: the session shows waiting, and a push offers Deny only |
| `permission.replied` in a subagent | `Notification` `permission_answered` on the main session | clears that wait |
| `question.asked` | `Notification` (`elicitation_dialog`) | |
| `session.idle` | `Stop` (root) / `SubagentStop` (child) | `last_assistant_message` from the latest assistant text part |
| `session.error` `MessageAbortedError` | `Interrupt` | |
| `session.deleted`, plugin `dispose` (opencode exits) | `SessionEnd` (`deleted` / `exit`) | `dispose` sends synchronously |
| `todo.updated`, `session.status`, `message.part.delta`, … | — | covered by the tool events, or noise |

Context the hook prints (`additionalContext`: the reporting rules at start, the turn reminder) goes into that
session's system prompt through `experimental.chat.system.transform`.

**Permission prompts.** opencode's dialog reads "△ Permission required" with *Allow once / Allow always / Reject*.
A push's **Allow** presses Enter only while the dialog block (from "Permission required" to its options row) holds the
push's own command, whole (stored with the push), and "Allow once" is its highlighted option (styled unlike the two
others, whatever the theme). A newer permission prompt in the session makes an older push stale. **Deny** presses Esc, which opens "Reject
permission" (room for feedback), and Enter only once that box shows. The `permission.ask` plugin hook exists in the
types but did not fire in 1.19.6; the `permission.asked` event does.

## Parity with Claude and Codex

| | How it works for opencode |
|---|---|
| Tab card: model, context %, tokens | `browser/resume.py` `opencode_states`: the newest assistant reply that counted tokens in `opencode.db` (`tokens.total`, what opencode's own status line shows), the window and the model's name from opencode's copy of the models.dev catalog (`~/.cache/opencode/models.json`): "Big Pickle \| 17% \| 34K". |
| Resume picker, Tower control's sessions | `opencode -s <id>`, from `opencode.db`. |
| Reopen after a restart | Snapshotted like Claude and Codex (`ses_…` ids), reopened with `opencode -s <id>`; a running `opencode -s <id>` is not opened twice. |
| Token stats and cost | `tokens.py` sums `opencode.db`; a model only opencode knows is priced from its catalog (`prices.py`), so free models show $0.00, not "?". |
| Rename (agent_set_tab, the tab's Rename) | The Tower can't type `/rename` into opencode, so it sets the pane option `@opencode_title`; the plugin checks it every 2 s, titles the current session through opencode's API and clears it. Works mid-turn and idle. |
| Questions panel (`ask_user`, `Q`) | The answers are not typed: the Tower puts them on the pane as `@opencode_message` (`{id, session, text}`), and the plugin sends them to the session that asked through opencode's API (`session.promptAsync`, with the agent and model of the user's last message) once it is idle. A half-typed prompt stays. The plugin marks the message `taken`, then `sent` or `failed`, so it is never sent twice. `@opencode_takes_messages` on the pane says the running plugin can do this; an opencode started before it has to be restarted once. |
| What a session knows | The hook answers `SessionStart` with `opencode_context.py`'s text, which the plugin puts in the system prompt: where it runs (tmux pane, `user-run` is the "interactive shell", `side-plan` the "side pane"), the guides above the repo (opencode stops at the repo's root) and Claude's memory indexes (the repo's and the workspace's). Skills come from `~/.claude/skills`; claude.ai skills whose tools opencode lacks are hidden (`CLAUDE_ONLY_SKILLS`; a `permission.skill` entry of the user's wins). |
| Chrome guard | `tool.execute.before` asks `agent-tower hook --chrome-guard` and refuses navigating or closing a tab someone else opened. |

## The page: opencode's own web UI beside the terminal

An opencode tab has a second view. The new-tab form's **Web | Terminal** picks which shows first (Web unless you pick
Terminal; it remembers). A resumed or reopened tab starts on the terminal. The tab menu's **Show page** (`V`) opens opencode's web UI
on the same session, live both ways, and **Show terminal** goes back. The choice is kept per tab, per browser tab.

- **Start.** The new-tab form, Resume and reopen run `agent-tower opencode …` (`opencode_launch.py`), which becomes
  `opencode --port <free port> …` with a random `OPENCODE_SERVER_PASSWORD`. The TUI's own process then serves the web
  UI and its API; there is no second server. A plain `opencode`, or one with a `--port` of your own, has no page.
- **Under the Tower's address.** The web UI only works at the root of a site. `opencode_web.js`, started by the plugin
  in opencode's process, serves it under `/apps/<port>/`: it puts the prefix into asset paths and Vite's preload path,
  and a script that runs first prefixes the page's requests and sockets and hides the prefix from its router.
- **Who gets in.** The plugin puts `/apps/<port>/?token=…` on the window as `@web`, with `@web_beside` (`1`: terminal first, `page`: page first). The token becomes
  a cookie for that path only; without either the proxy answers 401. opencode's password never reaches the browser.
- **No tab bar.** The Tower's tabs are the tabs, so the page's own bar (home, session tabs, +) is hidden by a style; its
  review button moves into the title row. A narrow page's Session | Changes row is hidden too, so changes are shown
  only on a page at least 768 px wide. opencode still keeps its open tabs in localStorage, by address, which all
  pages in the Tower share, so the script keeps them per opencode: no page picks up a session another process runs.
- **A new opencode version** can change its built files: open a page and look before raising `OPENCODE_VERSION`. The
  tests use a stand-in server and can't see such a change. If the page breaks, the terminal still works.
- The page stays where you left it: switching sessions in the TUI doesn't move an open page, or the other way round.
- A tab started before this needs one restart to get its page.

## OpenCode 2 (trial of 24 Dec 2026, CLI 2.6.7; not in the Tower yet)

- **Claude plan.** Its Claude Agent provider runs the installed Claude Code with its own login: `opencode auth login
  claude-agent`, then models `claude-agent/opus`, `/sonnet`, `/haiku`, `/fable`. Right after connecting, the model list
  took about 8 s to load, and a prompt before that failed with "Model unavailable".
  It needs no login step: `POST /api/integration/claude-agent/connect/external` with `{"methodID":"claude-login"}` connects
  it on an empty profile when Claude Code is signed in (checked). ChatGPT needs one sign-in of its own; don't copy
  Codex's tokens: two programs renewing the same login can sign each other out.
- **Chrome.** The `chrome-devtools` MCP server with `codemode: false`; the Tower's guard refuses other people's tabs
  (checked). The guard lets untitled pages and addresses with spaces (`data:` URLs) through, for Claude Code too.
- **Page size.** The web app is 29 MB, 9 MB compressed: a proxy must pass `accept-encoding` on and keep its port, or a phone
  downloads it again.
- **Start.** `OPENCODE_PASSWORD=… opencode serve --hostname 127.0.0.1 --port N`, and the TUI as `opencode --server
  http://127.0.0.1:N -s <id>` with the same variable. Without a password of its own it prints a generated one.
- **Page.** The web UI is WebAssembly on a canvas. It loads by relative paths and runs under `/apps/<port>/` as it is;
  `?session=<id>` opens a session. The proxy only has to strip the prefix, add the password and check the token.
- **Its bars** can't be hidden by CSS, and there is no setting. In the trial the page sat in a frame taller than its
  window and pushed up: 44 px when wide (tab row), 133 px below 768 px (tab row, Session | Changes, project).
- **To port.** V1 plugins don't run in V2, so `opencode_plugin.js` needs rewriting. V2 no longer asks before leaving the
  project folder; `{"action": "external_directory", "resource": "*", "effect": "ask"}` in `permissions` restores it.

### The Tower's plugin for OpenCode 2 (`opencode2_plugin.js`)

Turns OpenCode 2's hooks and events into the calls `opencode_plugin.js` takes from 1.x, so both report the same. Not
installed by `agent-tower install --opencode` yet; to try it:

- A file in OpenCode 2's `plugins/` folder with `export { default } from "<this repo>/src/agent_tower/opencode2_plugin.js"`,
  and the `agent-tower` MCP server under `mcp.servers` with `"codemode": false` (else its tools hide behind `execute`).
- Start `opencode serve` with the `TMUX_PANE` of the pane its terminal client runs in, from a terminal, and with
  `AGENT_TOWER_OPENCODE_SESSION=<id>` when it resumes one. Commands the agent runs then find their session too.
- If `XDG_DATA_HOME` is moved for OpenCode, the hook writes a Tower database of its own there and the tab stays "Idle".
  Give the server an `agent-tower` that unsets it.

Checked live on 2.6.7 with Claude as the model: status, name, tools and failures, a subagent, a permission, a question,
interrupt, renaming, a message handed over, and the data of the question, draft, Dagu and score pills. Learned there:

- A subagent's first prompt can come before the event that says whose it is: the plugin asks for its parent.
- A session goes idle while its subagent still runs and is woken by the result: the Stop names what still runs.
- OpenCode reloads a plugin when its file changes: the new one picks the session up again.
- The score file is written by a Claude Code hook of the scored project. OpenCode does not run that hook, so a session
  there gets a score pill only once the project writes the file for it.

## Gaps (not done here)

- **Subscription usage** in Tower control: Claude and Codex only.
- **Images pasted into the new-tab prompt** stay Claude/Codex only (opencode's handling of an image path in a
  `--prompt` is unchecked).
- **Turn reports aren't enforced.** Claude's `Stop` hook can ask once more for a missing status report; a plugin
  can't, so opencode only gets the rules and the per-turn reminder.
- **Allow on a narrow terminal.** On a phone-width tab opencode lays the dialog's options out on separate rows; the
  Tower then finds no options row and refuses Allow (fails closed). Deny still works.
- **Headless opencode.** `opencode run` from another agent's shell tool inherits that agent's `TMUX_PANE`. The hook
  records a pid and pane for opencode only when its process has a terminal, so such a run never claims the other
  agent's tab; it still appears as a session, without pane controls.
- A TUI started without a prompt, or resumed with `opencode -s`, shows up in the Tower at its first prompt: opencode
  creates (or reports) the session only then, so the card has no model line until that first prompt.
