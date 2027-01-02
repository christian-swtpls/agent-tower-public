# opencode in the Tower

[opencode](https://opencode.ai) is a third agent next to Claude Code and Codex: an OpenCode button in the new-tab
form, its sessions on the dashboard with status, waits, tools, plan and notifications, and the agent-tower and shared
Chrome MCP servers inside it. With OpenCode 2 installed a tab runs that instead: see [OpenCode 2](#opencode-2). Everything
up to there was checked on **opencode 1.19.6** (the version the image pins,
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
| `question.replied`, `question.rejected` | `Notification` `question_answered` on the main session | closes the question at once, not at the next prompt. OpenCode 2's forms (`form.created`, `form.replied`, `form.cancelled`, such as "Allow OpenCode to search the web") come in as these. |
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

## Claude Code's own hooks run in opencode too

The command hooks in `~/.claude/settings.json` (plus the session folder's `.claude/settings.json` and
`.claude/settings.local.json`) run for opencode sessions as well, from the same plugin (`makeClaudeHooks` in
`opencode_plugin.js`), so a tower's own hooks (a score keeper, a board reminder, a guard) need no second copy for
opencode. The Tower's own entries (`agent-tower hook …`) are skipped: the plugin feeds the Tower already.

| opencode | Claude hook event | What the answer does |
|---|---|---|
| `session.created`, first event of a resumed session | `SessionStart` (`startup` / `resume`) | `additionalContext` or plain stdout → system prompt |
| `chat.message` (user) | `UserPromptSubmit` | context → system prompt for the turn; a refusal (exit 2, `decision: block`) can't take the prompt back, so the model is told not to act on it |
| `tool.execute.before` | `PreToolUse` | exit 2 (stderr) or `permissionDecision: deny` refuses the call; the reason is the call's error |
| `tool.execute.after` | `PostToolUse` | context → system prompt |
| failed tool part | `PostToolUseFailure` | — |
| `permission.asked` | `PermissionRequest` | runs; opencode can't take a decision from it |
| notifications the Tower gets | `Notification` | — |
| `session.created` (child), child idle | `SubagentStart`, `SubagentStop` | a `SubagentStop` block goes back to the subagent, once |
| `session.idle` | `Stop` | exit 2 or `decision: block` → the reason goes back to the session as its next prompt ("Stop hook feedback: …"), once per stop: the stop after it has `stop_hook_active: true`, and that feedback is no `UserPromptSubmit` |
| `session.deleted`; the server stopped (SIGTERM, the tab closed) | `SessionEnd` | — (not when OpenCode 2 unloads an idle instance while its tab runs on) |

- **Names and payloads are Claude's**, so matchers keep working: `bash`/`shell` → `Bash`, `task`/`subagent` → `Agent`
  (`subagent_type`), `skill` → `Skill` (`skill`), `filePath`/`path` → `file_path`, `<server>_<tool>` →
  `mcp__<server>__<tool>` for every MCP server in opencode's config, and the Tower's `claude_artifacts` tool as the
  call it makes (`mcp__claude-artifacts__publish_files` with its `arguments` as `tool_input`). Code Mode's nested calls
  reach the hooks as their own tools (`automation_create`, `automation_delete`, …). Matchers: none, `""` or `*` match
  all, `A|B` matches those names, anything else is a regex. `timeout` (60 s by default), `async`, `disableAllHooks`
  and `CLAUDE_PROJECT_DIR` work as in Claude; every payload has `session_id`, `cwd`, `permission_mode` and
  `transcript_path`.
- **The transcript.** opencode has no Claude transcript, so the plugin writes one per session:
  `~/.local/state/agent-tower/opencode-transcripts/<session>.jsonl`, Claude's line format (`type` user / assistant /
  system, `message.content` with `text`, `tool_use` and `tool_result` under the names above, plus `cwd`, `timestamp`,
  `sessionId`, `entrypoint: "cli"`). A subagent's own calls stay out, as in Claude; its hand-back adds a
  `task-notification` line for the call that started it. Hooks that read the transcript work unchanged. Files untouched
  for 30 days go. Why not let each hook read opencode's own store: its database is internal and changes with versions,
  each tab has its own server, and Code Mode's nested calls (an automation made inside `execute`) are only seen by
  the plugin's tool hooks.
- **One run per call.** opencode can run two instances of the plugin for one folder, and OpenCode 2 hands every
  instance every tool call: a hook runs once per call id.
- **Off:** `AGENT_TOWER_OPENCODE_CLAUDE_HOOKS=0` in opencode's environment; a hook's own switch (an env var it reads)
  works as in Claude, since hooks get opencode's environment.
- Not expressible in opencode: `PreCompact`/`PostCompact`, `TaskCreated`/`TaskCompleted`, a `PermissionRequest`
  decision, `updatedInput`, `continue: false`, and `systemMessage` (Claude shows it to the user; here it goes into the
  transcript only).

**Another tab's session on this server.** A session can run on a server that isn't its tab's: an agent prompts another
tab's session (`tools.opencode.session.prompt`), or an automation of that session fires on this server (all OpenCode 2
servers share one database). The plugin knows each tab's session from its pane (`@opencode_session`) and marks such
events `opencode_elsewhere`; the Tower then records them without taking that server's pid and pane for the session (it
gave the child the parent's pane, so a delegated tab was listed under its supervisor's name and messages to the
supervisor landed in the child), this tab's current session stays, and closing this server ends only its own sessions.

## Parity with Claude and Codex

| | How it works for opencode |
|---|---|
| Tab card: model, context %, tokens | `browser/resume.py` `opencode_states`: the newest assistant reply that counted tokens in `opencode.db` (`tokens.total`, what opencode's own status line shows), the window and the model's name from opencode's copy of the models.dev catalog (`~/.cache/opencode/models.json`): "Big Pickle \| 17% \| 34K". |
| Resume picker, Tower control's sessions | `opencode -s <id>`, from `opencode.db`. |
| Reopen after a restart | Snapshotted like Claude and Codex (`ses_…` ids), reopened with `opencode -s <id>`; a running `opencode -s <id>` is not opened twice. |
| Token stats and cost | `tokens.py` sums `opencode.db`; a model only opencode knows is priced from its catalog (`prices.py`), so free models show $0.00, not "?". |
| Rename (agent_set_tab, the tab's Rename) | The Tower can't type `/rename` into opencode, so it sets the pane option `@opencode_title`; the plugin checks it every 2 s, titles the current session through opencode's API and clears it. Works mid-turn and idle. |
| Questions panel (`ask_user`, `Q`) | The answers are not typed: the Tower puts them on the pane as `@opencode_message` (`{id, session, text}`), and the plugin sends them to the session that asked through opencode's API (`session.promptAsync`, with the agent and model of the user's last message) once it is idle. A half-typed prompt stays. The plugin marks the message `taken`, then `sent` or `failed`, so it is never sent twice. `@opencode_takes_messages` on the pane says the running plugin can do this; an opencode started before it has to be restarted once. |
| Messages between sessions (`message_session`) | Handed over like the answers above, in both the terminal and the page. A message goes to the tab's latest session only. Claude's own `ListAgents` may show the Claude process an OpenCode session runs on: write to the tab with `message_session` instead. |
| What a session knows | The hook answers `SessionStart` with `opencode_context.py`'s text, which the plugin puts in the system prompt: where it runs (tmux pane, `user-run` is the "interactive shell", `side-plan` the "side pane"), the guides above the repo (opencode stops at the repo's root) and Claude's memory indexes (the repo's and the workspace's). Skills come from `~/.claude/skills`; claude.ai skills whose tools opencode lacks are hidden (`CLAUDE_ONLY_SKILLS`; a `permission.skill` entry of the user's wins). |
| Claude's artifacts (claude.ai pages) | `claude_artifacts(tool, arguments)` on the Tower's MCP server, added only when the server's parent is not `claude` (opencode, Codex). It runs one headless `claude -p` with `CLAUDE_CODE_ARTIFACT=1` (undocumented, checked on Claude Code 2.1.353), which connects Claude's own `claude-artifacts` server on the user's claude.ai login, and returns that tool's raw result. Lean: Haiku, no connectors, CLAUDE.md, skills or user settings, so about $0.01 and 2–5 s a call, and no Tower hooks or tab. A PreToolUse hook in the helper blocks any call whose arguments differ from the ones given. Page content goes as file paths (`publish_files`); the folders are passed with `--add-dir`. The helper runs in `dontAsk` mode, so what Claude Code asks the user about first (checked: `delete_artifact`; per its docs also changing a publicly shared page, declaring capabilities) is refused, and the refusal comes back as the error. If a Claude Code update drops the flag, the tool says the server did not connect. `artifacts.py`. |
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

## OpenCode 2

Everything above is 1.x. **When OpenCode 2 is installed, `agent-tower opencode` runs that instead** (`opencode2.py`): the
new-tab form, Resume and reopen all go through it. Checked on `@opencode/cli` 2.6.7 (`VERSION`, the image's
`OPENCODE2_VERSION`; a test keeps them equal).

- **Where it comes from.** The image has it as `opencode2`. On an older image, `agent-tower opencode --tower-install` puts it
  into the Tower's folder in the home volume (270 MB). With neither, opencode stays 1.x and works as above.
- **Back to 1.x:** `AGENT_TOWER_OPENCODE=1` in the environment.
- **The Tower's default agent.** With OpenCode 2 installed, OpenCode with its web page first is what the Tower starts when
  nothing says otherwise: the new-tab form opens on OpenCode + Web, a new patrol without `agent` is an OpenCode patrol,
  and `/delegate` opens an OpenCode tab. Claude and Codex are the fallback, a click or `agent = "claude"` away.
  `default_agent = "claude"` in `~/.config/agent-tower/config.toml` (or `AGENT_TOWER_DEFAULT_AGENT`) picks another;
  `agent-tower default-agent` says which. Patrols already in `jobs.toml` without `agent` stay Claude's.
- **Its folder** is `~/.local/share/agent-tower/opencode2/`: `config/` (`OPENCODE_CONFIG_DIR`), `opencode.db` (`OPENCODE_DB`),
  `models.json` (names and context windows, for the tab's header), `run/`. Only these two move. Moving `XDG_CONFIG_HOME`
  would also hide the logins of `gh` and `gcloud` from the commands an agent runs.
- **1.x's sessions** are copied over at the first start and open with their messages (checked with 12). 1.x's own database is
  never touched, so going back loses only what OpenCode 2 wrote. A session that only 1.x has opens in 1.x.
- **Config.** Written once, then yours; the Tower only adds its MCP servers when they are missing. A file with comments is left
  alone. It asks before a command leaves the tab's folder, except in `~/work`, `/tmp`, `~/.claude` and the Tower's folder: the
  prompt blocks the command until someone answers, also in a tab nobody looks at. The last matching rule wins.
- **Rules and skills:** `~/.claude/CLAUDE.md` and `~/.claude/skills`, as in 1.x, and the text of `opencode_context.py`.
- **Logins.** Its Claude Agent provider runs the installed Claude Code. When that is signed in, the first start connects it
  (`POST /api/integration/claude-agent/connect/external`, `{"methodID": "claude-login"}`). ChatGPT needs one sign-in of its own,
  in the page. Don't copy Codex's tokens: two programs renewing the same login can sign each other out.

- **claude.ai connectors** (Slack, Linear, Notion…) do not come along: OpenCode starts Claude Code with OpenCode's tools only.
  Add a service to `mcp.servers` in `config/opencode.jsonc` (`{"type": "remote", "url": "https://mcp.linear.app/mcp"}`) and
  sign in once with `/mcps` in the tab. That works where the service lets a program register itself: Linear, Notion,
  Amplitude, Metabase. Slack, GitHub and Google do not; they need an OAuth app of your own.

### One tab

OpenCode 2 is a server and its clients. Each tab has a server of its own, because the plugin in it reports for one pane:

| Process (all in the pane's terminal) | |
|---|---|
| `opencode --server … -s <id>` | The terminal client, in front. When it ends, so does the rest. |
| `python3 … agent-tower opencode` | Started the others, sends the first prompt, watches the client (a pidfd), stops the others with SIGTERM so that the plugin still reports the session's end. |
| `opencode serve` | About 350 MB. In the terminal but not in front: the hook ignores an opencode without one. |
| `node opencode2_page.js` | The page under `/apps/<port>/`. Without node the tab is its terminal only. |

### The page (`opencode2_page.js`)

- The app is WebAssembly on a canvas. It loads by relative paths, so it runs under a prefix as it is; `?session=<id>` opens a
  session. The proxy adds the token and cookie check and the server's password.
- **Its bars** can't be hidden by CSS, and there is no setting. The page sits in a frame taller than its window and pushed up:
  44 px when wide (tab row), 133 px below 768 px (tab row, Session | Changes, project).
- **Always dark.** OpenCode's page gets a script before its own (`DARK`): it tells the page that the system is dark, so its
  "system" appearance is dark whatever the device says, and its boot screen gets `theme=dark`.
- **Photo and mic** (`opencode2_tools.js`) sit in that frame and paste into OpenCode's message box.
- **The big files** (29 MB, 9 MB compressed) would be downloaded again by every tab, since each has its own port. They are
  served from one fixed port, 38711, by whichever tab has it; the others redirect there. The answer to a nonce shows that the
  port is held by a page of this Tower with the same version of the app; else the tab serves the file itself.
- **Session cards** show the end of the chat (`opencode2_preview.js`).
- **Opening it is one screen** (`browser/web-tabs.js`). From the new-tab form (page view) the form closes at once and
  a black "Opening OpenCode…" cover stays until OpenCode has drawn its app (its `#shell-skeleton` is gone), then fades.
  Neither the wait for the server, the new tab's terminal, a white frame nor OpenCode's boot screen shows. Without a
  ready OpenCode the page comes once its server is up (~3 s); the cover waits up to 25 s, then shows the terminal.

### The spare

Starting all that and loading the page takes a phone several seconds. So one OpenCode is kept ready in a hidden tmux session,
`_opencode`, with no session or folder. A new tab takes it (`--tower-take`): the session is made in the tab's folder, the pane
moves, and `@web` is set at once. That took 0.1 s in a tower, against 1 to 2 s for a start.

- `--tower-keep` starts the next one 8 s after a new OpenCode tab. It ends by itself within a minute of the last tab with an
  OpenCode page closing. It costs about 360 MB; `AGENT_TOWER_OPENCODE_SPARE=0` turns it off.
- One from before a Tower update or another OpenCode version is closed, not used.

### The plugin (`opencode2_plugin.js`)

1.x plugins don't run in OpenCode 2. This one turns its hooks and events into the calls `opencode_plugin.js` takes from 1.x,
so both report the same. `config/plugins/agent-tower.js` only re-exports it. MCP servers need `"codemode": false`, or their
tools hide behind `execute`, and the Chrome guard with them.

- OpenCode names a session to its plugins at the first prompt. The launcher puts it on the pane (`@opencode_session`), so the
  tab has its name, status and model before that.
- A subagent's first prompt can come before the event that says whose it is: the plugin asks for its parent.
- A session goes idle while its subagent still runs and is woken by the result: the Stop names what still runs.
- OpenCode reloads a plugin when its file changes: the new one picks the session up again.
- An answered permission ends the wait at once, not when the command it allowed is done.
- **Token stats.** Claude Code writes its own transcript for OpenCode's Claude sessions (`"entrypoint": "opencode"`). They are
  counted there, as Claude's, and left out of OpenCode's count and of Claude's resume list.
- The score file is written by a Claude Code hook of the scored project. OpenCode does not run that hook, so a session there
  gets a score pill only once the project writes the file for it.
- A push's **Allow** and **Deny** read 1.x's dialog on the terminal. They are not checked on OpenCode 2: answer in the tab.

### Which tab a session belongs to

All OpenCode 2 tabs share one database, so any tab's server can run any session's turn: a session prompted from another
tab (`session.prompt`), an automation, a post to the local API. The hook is started by the server that runs the turn,
which says nothing about whose tab the session is. The pane that shows a session (`@opencode_session`, set when the tab
opens it) does:

- **The hook** (`hook.opencode_claims`) reads the panes live from tmux on every top-level event and hands them to
  `store.opencode_owner`: the firing server's own pane shows the session → its pid and pane, as before; exactly one other
  pane shows it → that pane and the `opencode serve` under it; several other panes → nothing changes; nobody's pane →
  the firing server's, but without taking the pane from the session shown there. Only a server whose pane shows the
  session moves other sessions off its pid ("a terminal reused for a new thread").
- **SessionEnd** ends (or, for `unloaded`, idles) a session only from its own tab's server. `deleted` counts from
  anywhere: the session is gone from the shared database.
- **Every stored event** has `_fired_by` (`pid`, `agent_pid`, `pane` of the process that fired it), so attribution can be
  checked afterwards in `events.payload`.
- **The plugin's own flag** (`opencode_elsewhere`) keeps `current` and the SessionEnd at unload right; a session is this
  tab's when this pane is one of those that show it. The hook decides by the live panes and uses the flag only when tmux
  can't be asked.
- **MCP calls:** OpenCode passes MCP servers no call or session id. The Tower's MCP server (a child of the tab's server)
  takes as caller the session whose PreToolUse for that same tool came from its server and has no PostToolUse yet
  (`store.find_running_call`); the plugin waits for that hook before an agent-tower tool runs. Limit: two sessions on
  one server calling the same Tower tool at the same moment can't be told apart (the newer one wins).
- **Resume picker and reopen** count a session as open when any live pane shows it, whatever the Tower's record says,
  and go to that tab instead of opening a second one.

**After an update:** hooks and the MCP server pick up new code at once, but each `opencode serve` loads the plugin once,
at its start (the reload on a file change watches `config/plugins/agent-tower.js`, which an update does not change, and
is not relied on for the modules it imports). A change to `opencode_plugin.js`
or `opencode2_plugin.js` therefore applies to a tab only after its OpenCode restarts: close the tab and Resume it.
`tower-update` lists the servers still running the old plugin when one changed.

### The Tower's panels in OpenCode's dock (`opencode2_gui/`, `dock.py`)

On the page, the Tower's own panels sit in OpenCode's dock, drawn by OpenCode itself (in its theme, so dark on our
tabs), as dock tabs beside the chat and, on a phone, as rows of the More… menu (`mobile.kind: "menu"`):

| Panel | What | Offered | Pill above the message box |
|---|---|---|---|
| Questions | `ask_user`: pick, You decide, Skip, type; Send; a failed delivery's Send again; Dismiss. The tab closes itself once the open set is answered or dismissed, wherever (`Layout.ClosePanel`; not after a failed delivery) | while a set is open or its answers were not delivered | "3 questions for you" (red: not delivered) |
| Message drafts | `draft_message`: edit, Stage, Shorter, Done | while there are drafts (staged and failed ones stay until Done) | "1 message draft" |
| Plan | the side-plan steps; Start / Stop planning (off by default, `planning` in config.toml; off: no steps kept or shown, agents told not to send any; on: the agent is messaged to send its list) | always: its Start planning switch must be in reach before there are steps | "Plan 1/5" (red: a step blocked) while planning is on, or the "Needs you" pill opens it |
| Sign-in | `agent-tower qr`'s @signin: the page, its QR code for a phone (text in half blocks, light on the dark panel: OpenCode's dock shows no images; `dock.qr_lines`, left out where the panel is too narrow to scan), its code, paste a code, cancel (Ctrl-C) | while there is one | "Sign-in waiting" |
| Dagu | the session's runs step by step (state, time, last time, what is still to come), a step's last 40 output lines on a click, a plain question or approval answered with Yes / No (stops the run, second tap), Stop run, a link to Dagu's page, Put away an ended run; a question with fields to fill in stays in Dagu (`dagu.detail`, kept on disk once the run ended) | while there are runs | "Dagu waits for you", "Dagu run failed", "Dagu: 1 running" |
| Score | the session score (browser/score_state.py) and its cards | while the project writes one | "Score 33" |
| (pane's title, e.g. Experiment) | a tmux pane of the tab marked `tmux set -p @dock_title TITLE` (the experiment-pane skill does), mirrored with its colours, fitted to the width | while one is marked | its title |

**Read aloud stays in the browser.** OpenCode's `Audio.SpeakAsync` uses the operating system's speech engine (macOS
`say`, Windows, Linux `espeak`): in the web build it returns false and never reaches the browser's `speechSynthesis`
(checked on 2.6.7). The browser's own player (speech-panel.js) keeps playing spoken replies on these tabs.

"Needs you: …" says what the session waits for (a pane of its tab with @needs_you, else its blocker, else
`waiting_for`) when no question set or sign-in already says it. On a narrow window the pills keep only a word or two,
and with more than three of them only the number (the icon says which): they share the row's width, so longer
labels were cut to "Sc…".

**On a phone** (checked by phone-size usability tests, Chrome's emulation at 375–412 wide with touch):
- A panel replaces the chat (`mobile.kind: "menu"`, as OpenCode's own Media panel). `"drawer"` was worse: opened from
  More it stacked a second copy of the panel as a sheet over the first, and no API closes it (`Layout.ClosePanel`
  closes desktop tabs only), so panels have no Close button.
- The way back is OpenCode's Session | Changes | More bar, which our page crops on phones (133 px). `tools.js` puts
  class `bars` on the frame (no crop) whenever the Session tab isn't selected.
- Each panel is a full-height column with one scrolling part (`grow: 1, minH: 0, scrollY: true`); a fixed `h` on a
  `ui.box` with `scrollY` never scrolled. The Questions' Send answers, Dismiss and "2 of 5 answered" are pinned under
  it, always in reach.
- The keyboard: the page's viewport has `interactive-widget=resizes-content`, so Android Chrome shrinks the page
  rather than laying the keyboard over it, and the pinned row stays above it; while a field has focus the list gets
  320 pt more room at its end so a low field can scroll up.
- A side pane too wide for the panel at 10 pt loses the columns blank on every line beyond two in a row (a table padded
  to an 80-column terminal keeps its alignment and its last column).
- Questions, answered or dismissed (anywhere), go back to the chat: `Layout.ClosePanel` closes nothing here, so
  `tools.js` taps OpenCode's Session tab once the panel it saw with "N questions for you" says "No questions for you
  in this session." One opened empty stays.
- The photo/mic buttons show only while OpenCode's message row (its Send or Stop, found as below) does.
- Voice from the Tower's own buttons (`tools.js` `towerVoice`, called by the web app, `web_app/shell.html`): on a
  phone, hold the logo (450 ms) and speak, let go to paste the words into the message box and send, let go more than
  48 px off it to paste them unsent; a short tap still opens Tower control. On a desktop the sidebar's mic button (where
  the terminal-tower link was; Tower control → Start page links to `/?terminal` now) starts on a click and pastes unsent
  on the next, or works the same as the logo when held. Safari starts speech only from a tap: there it starts at the
  release, and the next tap sends. Nothing of OpenCode's is pressed except its Send, after the words are in.
- `tools.js` finds OpenCode's Send by what it does, not by its name (OpenCode follows the user's language: "Senden"):
  the rightmost button in the rows under the message box's cursor that is disabled while the box is empty. Its name is
  remembered; whatever stands on its spot during a turn (Stop) is the row's action button. The photo/mic buttons and
  the hold-Space send use it.
- Known: a tab in the background drops taps (the canvas repaints late); test in a foreground tab. Answers and draft
  edits typed but not sent are lost when the page reloads.

The Tower keeps the logic: the panels only draw `agent-tower dock state SESSION` and pass on what the user did
(`agent-tower dock act SESSION`, the action as JSON on stdin), the same functions the browser's HTML panels call, and
only for the session that asks (a sign-in only in its tab's panes).

```
init.js (OpenCode's plugin VM)  --Server.RpcAsync("agent-tower", "state"|"act")-->  opencode2_plugin.js (DOCK_RPC)
    --spawn-->  agent-tower dock state|act SESSION  -->  dock.py (questions.py, drafts.py, plan.py, dagu.py, tmux:
                                                          sign-ins, @needs_you, @dock_title panes)
```

- **No doubles.** Each `state` call touches `<tower home>/dock-seen/<session>`; the browser (`window_bar.dock_shown`)
  leaves out its HTML questions, drafts, score, Dagu and sign-in for a tab whose session's dock asked within 15 s. The
  tab's state dot and line stay. A browser that hasn't enabled the plugin never asks, so it keeps the HTML ones.
  A page that loads (new tab, reload, laptop waking) asks only once OpenCode's app runs: 2.6 s on the tower, longer
  over a slow line. So `side-panel.js` doesn't wait for the tower: on a tab whose page is on screen and whose plugin is
  trusted there (the `rune.plugin_trust:…/agent-tower-dock` key below), it hides those pills and panels and opens none
  for new items, for 30 s after the page came on screen (or back into view, or the tower last said dock). A dock that
  never comes in that time gets the HTML ones back.
  (`browser/` changes are live after `browser/install.sh`.)
- **A GUI plugin** (`plugin.toml`, contract 1.22, `capabilities = ["server-rpc"]`). `prepare()` adds its folder to the
  config's `plugins` (an entry of another checkout is replaced). The 2.6.7 web build loads it although the docs say
  desktop only. It runs in OpenCode's plugin VM: CommonJS, no `fetch`, no DOM; it polls every 3 s for the sessions on
  screen and redraws only when the state's `version` changes.
- **Enabled without asking.** OpenCode asks "Enable plugin?" and keeps the yes in the browser's localStorage, per page
  address (every tab has its own `/apps/<port>`, so every new tab asked) and per version of the files:
  `rune.plugin_trust:srv:<origin>/apps/<port>/agent-tower-dock` = SHA-256 over each file as `path\0content\0`, in the
  order `GET /api/plugin/gui?id=opencode2_gui&include=files` lists them (checked on 2.6.7). The page's `dark.js`
  (opencode2_page.js), which runs before OpenCode's scripts, sets that key from the files the tab's server serves. If
  OpenCode changes the hash, the dialog simply comes back ("Not now" leaves the HTML panels as before).
- **What OpenCode refuses, silently or loudly:** `pattern` in RPC schemas (the handler checks the session id; handlers
  must be async; over HTTP it is `POST /api/rpc/agent-tower/<method>` with `{"input": {...}}`); `size` on `ui.field`
  (an error in the panel); a pill `tone` other than success, warning, danger, accent (the pill just doesn't show);
  `scrollX` on a column (its children go side by side: scroll an outer `ui.box` instead).
- **Icons** are the plugin's own (`icons/*.svg`); an unknown name falls back to a folder.
- **Links** in panels are Markdown, except to a bare path: OpenCode sends that to its file opener ("File not found").
  Dagu's (`/apps/<port>/…`, the page's own origin behind the front door) is a button that opens
  `Server.Endpoint().url`'s origin + the path with `System.OpenExternal`.
- Delivering answers and staging drafts is unchanged: typed into the session's pane once it is idle.

### The interactive shell on the page (`skills/interactive-cmd/scripts/oc-term.mjs`)

On the page, a tmux pane beside the agent stays hidden behind it, so the IDE pane and `user-run` use OpenCode's own
terminal beside the chat. The agent shows it with the page's `rune` MCP server (`open_terminal`; that server exists only
while the page is open, which is also how the agent knows the page is on screen). `oc-term.mjs` does the rest through the
session's server, found as the `opencode serve` above the agent's process (its `--port` and `OPENCODE_PASSWORD`):

| Step | Route (experimental, checked on 1.19.6) |
|---|---|
| Which terminal | `GET /api/experimental/session/<id>/terminal`, the running one that `…/terminal/read` names, else the newest. The page replaces its terminal now and then: looked up on every call. |
| Type, Enter, keys | `POST …/persistent-pty/<pty>/connect-token` (needs `x-opencode-ticket: 1`, else 403), then the WebSocket `…/connect?ticket=…&takeover=true&cursor=<output tail>`: send after `attached`. The page holds control, so without `takeover` the socket closes with 4404. |
| Read, wait for a marker | `GET …/session/<id>/terminal/read?lines=N` (`screen.text`, physical rows: a row as wide as the terminal is joined with the next) |
| At a prompt? | `foregroundProcess` of the terminal (`bash`, `zsh`, …) |

`POST …/session/<id>/terminal` also makes a terminal, but the page doesn't show one made that way (and needs `args` and
`env`, even empty), so the agent opens it through `open_terminal`. `stage`, `run` and `key` start a watcher per session
(`oc-term.mjs watch`, its pid in `$XDG_RUNTIME_DIR/oc-term-<uid>/`) that does what `ide-watch.sh` does: `@needs_you` on
the tab's pane, a push after 6 s and reminders. It ends with the session's last terminal or after an hour with nothing
to watch.

### Patrols (`agent = "opencode"` in jobs.toml)

A patrol with `agent = "opencode"` (`cron_jobs(action="add", agent="opencode")`, `agent-tower cron add --agent opencode`)
runs each time in an OpenCode 2 tab of the hidden `_patrols` session: `agent-tower opencode -m <model> --prompt …`.

- **Model:** a bare name (`sonnet`) is Claude Code's through OpenCode, `claude-agent/sonnet`; `provider/model` as it is.
- **Its session** is OpenCode's to choose (`ses_…`): cron reads it from the pane option `@opencode_session` the plugin
  sets, within `OPENCODE_SESSION_WAIT_S`, and records it on the run. Tidy, decisions and follow-ups find the run by it.
- **Idle** comes from the Tower's record of the pane (the plugin's events), not the screen. A run stopped on a permission
  prompt or a question counts as working, and the skip says so: nobody answers a prompt in a hidden tab, so a patrol's
  folders must be allowed in `config/opencode.jsonc` (`~/.local/state/*` holds the patrols' own state).
- **Slack** is not a claude.ai connector here: the `slack` MCP server goes through an internal Slack app of the
  workspace (Slack has no dynamic client registration). See "Remote MCP servers with an OAuth app of your own" below.
- Resume jobs take an OpenCode session id; with the tab closed they start `agent-tower opencode -s <id> --prompt …`.

### Remote MCP servers with an OAuth app of your own (Slack, GitHub, Google)

These servers support neither dynamic client registration nor CIMD, so OpenCode needs a pre-registered client. Checked on
2.6.7 with Slack:

```jsonc
"slack": {
  "type": "remote",
  "url": "https://mcp.slack.com/mcp",
  "oauth": {
    "client_id": "<app client id>",
    "client_secret": "<app client secret>",
    "redirect_uri": "http://127.0.0.1:19876/mcp/oauth/callback",
    "callback_port": 19876,
    "scope": "<space-separated user scopes>"
  }
}
```

- **snake_case only.** 1.x's `clientId`/`clientSecret` are ignored without a warning; the sign-in then fails with
  "does not support dynamic client registration".
- **Pin the redirect** to one of the app's registered redirect URLs. Without `redirect_uri` OpenCode picks a random port
  and the provider answers "redirect_uri did not match". `http://127.0.0.1:19876/mcp/oauth/callback` is 1.x's default,
  so apps made for 1.x already have it.
- **Sign in from a Tower tab** (`/mcps` → the server). A bare `opencode2 mcp auth` in a shell talks to the default
  background service and its own database, so the Tower never sees the token. From a shell, target a Tower server:
  `OPENCODE_PASSWORD=<its password> opencode2 mcp auth --server http://127.0.0.1:<port> slack`.
- **Tabs that were already open** run their own servers and keep "needs authentication" until they reconnect once:
  `/mcps` → connect, or `POST /api/experimental/mcp/<server>/connect` on each tab's server. New tabs connect by themselves.

### Your own Chrome (OpenCode Browse)

Claude drives the Chrome on the user's own computer through Claude in Chrome, whose tools are Claude Code's and go
through the user's Claude account, so OpenCode can't use them (the `chrome-browser` skill is in `CLAUDE_ONLY_SKILLS`).
OpenCode gets the same through OpenCode Browse: a `browse` binary in the tower and its extension in the user's Chrome.
Setup steps: README, "Your own Chrome for OpenCode".

- **Who connects to whom:** the extension opens `ws://<host>:<port>/extension` to browse's relay and keeps it open;
  the relay sends it the agents' commands (CDP through `chrome.debugger`). The address it takes is `host:port` only:
  no `wss://`, no path, so it can't go through the tower's page address and Caddy. Hence its own port, 19988 in the
  container, published by the host on 127.0.0.1 and put on the tailnet with `tailscale serve --tcp` (checked on 0.5.2).
- **The same port outside and in** (`TOWER_BROWSE_PORT`, exported as `OPENCODE_BROWSER_PORT`): the code proof is keyed
  on `127.0.0.1:<the port the extension connected to>` (`opencode-browser-pairing-v3|session|…`), which the relay
  computes with its own port. Behind a different outside port every code is refused as "wrong pairing code"
  (relay.log: `extension.rejected reason="wrong pairing code"`), found on a host forwarding 19981 to 19988.
- **Pairing:** the relay listens on every address of the container (`hostname: 0.0.0.0` in `~/.config/browse/
  config.json`, which entrypoint.sh sets; Docker's port mapping arrives from the bridge, not 127.0.0.1). A browser gets
  in only with a one-time code from `browse pair`; it keeps a credential after that. Too many wrong codes lock pairing.
- **The relay** runs as a service from entrypoint.sh (`browse serve`, log in `~/.local/share/agent-tower/browse.log`),
  so the extension finds it before any agent has started; OpenCode's `browse mcp` uses that relay. State lives in the
  volume (`~/.config/browse`, `~/.local/share/browse`, `~/.local/state/browse`), so pairings survive a new image.
- **Which agents:** OpenCode only, 2 (`opencode2.servers`) and 1.x (entrypoint.sh's opencode.json merge). Claude
  keeps Claude in Chrome. browse's own `browse install` isn't run: it would edit every agent's config and install a
  self-updating copy; the image pins `BROWSE_VERSION` and sets `OPENCODE_BROWSER_AUTO_UPDATE=off`.
- **What can go wrong, said where the user looks** (`dock.browse_problems`): the relay down; the address's port not
  the relay's; no address; extension and relay protocols that stopped matching (browse's `nextStep` names the side to
  update); a pairing the relay refused within the hour (relay.log, until a later pairing or connection). The panel
  shows them above every state; `agent-tower doctor --browse [--open]` prints them, exits 1, and with `--open`
  opens and closes `about:blank` in that Chrome.
- **Which browser** (`opencode_context.BROWSE_NOTE`, when browse is there): "my browser / my Chrome / on my Mac" is
  `browse`; the tower's Chrome (🌐) is `chrome-devtools`.
- **Not the shared Chrome:** browse never touches the tower's Chrome, so the Tower's tab owners, tab cap and Chrome
  guard don't apply to it; its own rules do (one tab group, idle tabs closed after 10 minutes).

## Gaps (not done here)

- **Subscription usage** in Tower control: Claude and Codex only.
- **Images pasted into the new-tab prompt** go in as their saved path. OpenCode 2 also gets each image path in
  the first prompt attached as a file (`opencode2.image_files`), so the model sees the image. The 1.x fallback only
  gets the path as text.
- **Turn reports aren't enforced.** Claude's `Stop` hook can ask once more for a missing status report; a plugin
  can't, so opencode only gets the rules and the per-turn reminder.
- **Allow on a narrow terminal.** On a phone-width tab opencode lays the dialog's options out on separate rows; the
  Tower then finds no options row and refuses Allow (fails closed). Deny still works.
- **Headless opencode.** `opencode run` from another agent's shell tool inherits that agent's `TMUX_PANE`. The hook
  records a pid and pane for opencode only when its process has a terminal, so such a run never claims the other
  agent's tab; it still appears as a session, without pane controls.
- A TUI started without a prompt, or resumed with `opencode -s`, shows up in the Tower at its first prompt: opencode
  creates (or reports) the session only then, so the card has no model line until that first prompt.
