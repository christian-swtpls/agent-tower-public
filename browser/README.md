# Browser terminal

Your tmux session in a browser, built for phones as well as desktops. Next to the terminal it shows a live, clickable view of a shared Chrome that your coding agents (Claude Code, Codex) drive, so you can watch them browse and take over at any time.

## What you get

**Tabs for tmux windows**
- One tab per window; tap to switch, drag a tab to reorder it.
- **+** after the last tab opens the new-tab form: the new tab comes after the open one and starts in its folder, like `Ctrl + Alt + N`. It stays in view while the tabs scroll, at the right of the bar or at the bottom of the list (tabs at the left); on a phone it scrolls with them.
- A session dropdown at the left switches the page to another tmux session of the same workspace: folders listed under `workspaces` in Agent Tower's config (e.g. a second identity's `~/research_projects`) are kept apart, so a session started in one sees only that workspace's sessions, waiting dots, Resume list and Tower. Each browser tab keeps its own session in the URL (`?arg=<session>`).
- Long-press a tab (or right-click, or hold the mouse half a second) for its menu: rename, new tab (Claude, Codex, OpenCode, Shell or Jupyter, with a session name; Resume a past session; Tower, which brings back the logo tab, shows only while that tab is closed), unsplit, close, and close with learnings (only when a `learnings` skill is installed in `~/.claude/skills`: the tab's Claude runs `/learnings`, you answer its questions in the side pane, and the tab closes once that turn is over and no question is open; "Keep tab open" stops it). Single-key shortcuts work while the menu is open; splitting stays on the keyboard (`\` side by side, `-` top/bottom).
- On a phone (up to 599 px wide) that menu is a sheet from the bottom: tap the open session's name in the bar, or hold a card in the session grid (the count, or a swipe down on the bar, shows the grid). Tap the name to rename, a colour to try it (the sheet stays open), a pill for the tab's questions, drafts, workflow or score. **Chrome tabs** unfolds; closing asks first, at the bottom. The phone's back gesture goes back one step; the ✕, a tap outside or a pull on the sheet's head puts it away. Its **Notifications on this phone** switch does what the bell does elsewhere, and says why when they can't work.
- A split tab (2+ panes) shows a small ✕ in the top-right corner of every pane (click or tap). A shell pane closes at once; a pane running Claude or Codex asks first. The page places the buttons from `GET /tmux-windows?layout=<window id>` (tmux's pane geometry) and the terminal's cell size; `close-pane` is a tab action that runs `tmux kill-pane`.
- Each agent tab shows its model and how full its context window is ("Opus 5.5 | 16%"), read from the newest turn in the session's transcript (Codex reports its own window size).
- For Claude or Codex, the new-tab field takes a name or a prompt. A few words are the tab's name. Anything longer, or more than one line, is a prompt: the agent starts working on it, and Haiku (`claude -p`, with hooks and MCP off) names the tab within a couple of seconds. Shift+Enter adds a line.
- Under the prompt you pick the agent and then the model, in any order with typing: the text stays. The model row starts on the agent's own default (that tab gets no `--model`) and a pick counts for that tab only. Claude offers the latest Opus, Sonnet, Haiku and Fable; OpenCode its favourites and recent models; Codex its cached model list. `[models]` in `~/.config/agent-tower/config.toml` replaces an agent's list, e.g. `codex = ["<model>", "<model>"]`.
- Sandbox boxes: each entry in `~/.config/agent-tower/boxes.toml` (start from [examples/boxes.toml](../examples/boxes.toml)) shows up under a **📦 Sandboxes** button in the new-tab form (the list opens when you press it). A box runs an agent in its own Docker container. It takes a name or a prompt, like Claude. The file is re-read every time the form opens. A box whose image or env file is missing shows greyed out, and its tooltip says why. The tab shows "📦 <label>" under its name while the container runs (tmux window option `@box`). Closing the tab removes the container (containers carry the label `agent-tower.tab=<window id>`).

  ```toml
  [agent]                      # id: lowercase, used in container names
  label    = "My agent"           # button text (default: the id)
  image    = "my-agent:dev" # required
  env_file = "~/.config/my-agent/agent.env"
  volumes  = ["my-agent-npm:/home/user/.npm",          # docker -v specs; ~ expands on the host side
              "my-agent-claude:/home/user/.claude/projects"]
  workdir  = "~"                                         # inside the box
  command  = "claude --dangerously-skip-permissions"     # the default; codex or any other command works too
  ```

  The box runs `docker run --rm -it --name <id>-<window>-<time> … <image> bash -c 'cd <workdir> && exec <command>'`. With `claude`, the tab name goes in as `-n <name>`. A prompt is mounted read-only at `/tmp/agent-tower-prompt.txt` and passed as the first message. Commands that are neither Claude nor Codex take no prompt.
- On a desktop, Control + Option (Ctrl + Alt) plus a key works from anywhere on the page: `1`–`9` go to the 1st–9th tab, `J` / `K` previous / next, `` ` `` the 🌐 Chrome tab and back, `N` new tab (then, still held, the letter on a button picks what to start: `C` Claude, `X` Codex, `O` OpenCode, `S` Shell, `K` Sandboxes, `J` Jupyter, `R` Resume, `T` Tower, and `1`–`9` the model), `R` rename, `Q` questions, `\` / `-` split, `W` close, `S` session, `/` the list of shortcuts. Option alone is left alone, because Mac layouts type characters with it (UK ⌥3 = #).
- **Chat on the session cards** (`chat-peek.js`): a web tab's card shows the end of its chat when the page answers
  `<page>/__tower/preview` (`src/agent_tower/opencode2_preview.js`); every other tab keeps its terminal's lines.
- **Pill row** (`side-panel.js`): above the terminal, or above a web tab's page, one pill per panel with something to say for the session on
  screen; the terminal gives up the row's height while it shows, so no pill covers its text. The colour says what it is:
  yellow waits for you (questions, a sign-in, drafts, a Dagu run waiting: `profile needs you`), red failed. At the
  right end two quiet outlines: **Dagu** with one dot per recent run, newest last (green passed, red failed, blue
  running; the tooltip names them), then the score (`Score 223 ↑`, red while it falls). Those that want something come
  first. A pill opens its panel and is ringed while that panel is open; it goes when
  what it shows is done, so pills have no ✕. The row stays above a panel that covers the terminal (a phone): another pill changes to its
  panel, the ringed one goes back to the terminal. Only while a phone's keyboard leaves little room is it covered.
- **Questions panel** (`questions-panel.js`): an agent's list of questions opens beside its terminal, or over it on a
  narrow screen: there one question at a time, a tapped answer leads to the next, and a check of all answers comes
  before sending. It never takes the keyboard, and while you type in a narrow terminal it waits behind its yellow pill.
  ✕ closes it and keeps your answers in this browser; its pill, `Ctrl + Alt + Q` or the tab menu (`Q`) brings it back,
  Ctrl/Cmd+Enter sends. With no questions open, the same key asks the agent for its open ones. Answers that could not
  be typed into the session stay in the panel with **Send again**.
- **Read aloud** (`speech-panel.js`): a short spoken reply an agent sends with the `speak` tool (or `agent-tower
  speech say`), only when your prompt asks for one ("read it to me", "tell me out loud"). The browser's own speech
  engine reads it (on-device voices first), once, on one device: every open page claims it (`POST /speech`) and the
  page you touched in the last two minutes wins. From another tab it starts with that tab's name. The session's tab then
  shows a quiet **Read aloud** pill for ten minutes, with the text, **Play**, **Stop** and the speed (1.2× by default, kept per browser). A browser that won't speak
  without a tap (iPhone Safari) turns the pill yellow: **Tap to hear**.
- **Drafts panel** (`drafts-panel.js`): messages an agent drafted for you (`draft_message`), newest first, beside or
  over the terminal like the questions panel: the text to edit, **Copy** (the clipboard API on https and localhost,
  else a copy from the selected field, which also works over plain http on a phone), **Stage** (typed into the
  session as `[stage draft #N] …`; the agent stages it and reports staged or not staged here) and **Done**. ✕ on the panel
  discards every draft in it for good, as Done does (the agent is not told); Escape only hides the panel, and
  its pill or the tab menu's **Message drafts** brings it back. Each draft shows a
  preview as Slack would (emoji for `:shortcodes:` from a built-in map, mrkdwn, links; built with text nodes only, never
  as HTML), with the raw text under **Edit text**; Copy and Stage send the raw text. **Shorter** types
  `[shorten draft #N] …` and the agent replaces the draft. An agent can open the panel again (`agent-tower drafts open`).
- **Score panel** (`score-panel.js`, `score_state.py`): the session score of a scored agent session, beside or over the
  terminal like the drafts panel. A hook in another repo writes one state file per Claude session
  (`<dir>/<session_id>.json`; `dir` and the card links' GitHub repos are set in `~/.config/agent-tower/config.toml` under
  `[score]`, see `score_state.py`; default dir `$XDG_STATE_HOME/tower-score`); the tab's session key is that file's
  name, so a tab whose session has no usable file (or a `skip` one) has no pill and no panel. Its pill (`Score <total> ↑`)
  opens it (on a phone, the tab sheet's Score pill); while the total drops the pill turns red (`↓`). It shows the total with its
  24 h change, the beat and the idle count, a 24 h line, the cards grouped as Working, At its stop and Waiting (a red `!`
  marks a low one), each row opening its hint, its own history and a link to GitHub, and the last change. It refreshes every
  20 s while open. `GET /score?session=<key>` serves the same numbers. The 24 h line starts from card scores only,
  with today's idle and no-beat penalties taken off every point, so its last point is the total.
- **Issue hover cards** (`hover-refs.js`, `hover-refs.css`, `issue_info.py`): hovering an issue or PR reference for
  300 ms shows a small card with its title, state (open, closed, merged, draft) and board column (the GitHub Projects
  "Status"); a click opens it on GitHub the way terminal links open. A reference needs a prefix: an alias from
  config.toml (`[score].repos`, merged with `[issues].repos`: `app#812`), a configured repo's name (`acme-app#812`),
  `owner/repo#812`, or a GitHub issue/PR address. A bare `#812` never gets a card. It works on all DOM text of this
  page (tower control, the side panels; found under the pointer, no per-panel code), in the terminal (an xterm link
  provider, registered again when ttyd makes a new terminal), and in OpenCode tabs: OpenCode 2 draws on a canvas, so
  the card follows its invisible accessibility text inside the frame; OpenCode 1.x's page gets the DOM version. Data:
  `GET /issue?ref=<ref>` runs one `gh api graphql` under the tower's signed-in account (3.5 s timeout, cached 60 s,
  errors 30 s); `GET /issue` lists the prefixes. Once the card is up, a second request (`GET /issue?ref=…&more=1`, its
  own gh call and cache) adds below it what is there: who and when, comments, labels, assignees, the start of the text
  and the last comment as plain text, and the linked PRs (issue) or review, checks, size, branches and closing issues
  (PR); a field gh can't read stays out. On a touch screen a short tap on a ref shows the card (under the ref, with
  **Open on GitHub** and ×), a second tap opens it, a tap elsewhere closes it; long-press still selects text. `[issues].project` picks the board when an item is on several.
  `tests/hover-refs-demo.html` shows it without a tower (mocked data).
- Renaming a tab also renames the Claude or Codex session in it, once that agent is idle with an empty prompt.
- Each tab shows what its agents are doing, from Agent Tower's hooks, on two channels. The **dot** is the state:

  | Dot | State |
  |---|---|
  | yellow (red after 15 min) | needs you: a permission prompt or question is open, a pane set `@needs_you`, or the agent reported a blocker and sits idle |
  | blue | working: generating, in a tool, or background shells / subagents that resume by themselves (the tooltip says which); it pulses while a Bash command or background shell runs |
  | none | nothing runs: idle, no events for 15 min, or the agent process is gone (the tooltip says which) |

  The **top bar** is attention only: yellow / red when you are needed, white (and a **bold** name) when a turn
  finished since you last had the tab open. The line under the name is the `@needs_you` text,
  else the open prompt, else the blocker, else the agent's last question (or the first line of its answer); the
  model and context use move to the tooltip then. Renaming a tab from its menu locks the name, so agents'
  `agent_set_tab` leaves it alone.
- **Tab colour:** pick one of five colours in the tab's menu (keys `1`–`5`, `0` for none). In a group it colours the
  whole group, and `0` goes back to the automatic colour. Kept on the tmux window (`@tab_color`), so every browser
  shows it, but a new tmux server starts without it.
- A badge after the name counts what runs now: ⚙ tool calls still running plus background shells, 🤖 subagents.
- **Tab groups**, like Chrome's: tabs a session started with `/delegate` sit right after their supervisor's tab, in
  its colour, joined by a coloured bar along their bottom edge (nested delegations follow their own supervisor). The
  chip on the supervisor's tab (‹) folds the group into it ("+3"); a folded tab that needs you, works or finished a
  turn puts its dot on the chip, and the tab you are on always stays visible. Folding is kept per browser. Only the
  order shown changes: tmux keeps its window numbers, so a group's numbers can jump (5, 9, 11, 12), and
  Ctrl+Alt+1–9 count the tabs you see. Drag a tab by its grip past either end of its group (it turns dashed) to take it
  out, or use **Take out of group** in its menu; **Back to its group** there puts it back. This is kept on the tmux
  window (`@ungrouped`), so `/clear` doesn't regroup the tab but a new tmux server does. Only the bar changes: the
  Tower still knows which session started it (`delegated_by`).
- **Pinned tabs:** the logo tab and the ⏰ tab stay at the left while the other tabs scroll. ⏰ shows how many jobs there are and how many cron tabs work right now (on top: running/jobs), turns yellow when one needs you, and opens Tower control's Cron section. Tabs named "⏰ …" (the ones the scheduler opened) are not in the bar, except the one you are on; the Cron section lists them all. A job that types into one of your own tabs leaves that tab where it is. In a very narrow bar (300px or less) only the logo stays pinned. All tabs are as high as the tallest one.
- **Tabs at the left:** from 1100px width the tabs are a list at the left, with room for full names. The button at its top right (◧ / ⬒) puts them on top or back; each browser remembers its choice. Narrower screens always have them on top.
- **Tower control:** the logo tab opens a page instead of a terminal (`tower-control.js`), in sub-tabs: Overview (what needs you, token use of live and past sessions, tower, sign-ins, Claude and Codex subscription usage, sessions without a tab), [Cron](../README.md#cron-jobs) (add, edit, run now, pause, each job's previous runs with their sessions, the run log), Changes, Repos and System. It also opens whenever the tower tab is the active one, so the terminal home pane never shows here; it keeps running in tmux, because it runs the scheduler. A red dot on the logo means a cron run failed, `jobs.toml` has a bad entry or no scheduler runs.
- The yellow dot turns red after 15 minutes. Hidden tabs show as a count at the bar's edge, other sessions as a dot in the dropdown, and the page title carries the total. This needs [Agent Tower](../README.md).
- On a phone, swiping in any tab scrolls the pane under your finger. Hold a finger still for half a second, then drag, to select text; letting go copies it. A window named `tower` or `Agent Tower` also keeps the keyboard hidden until you tap ⌨.

**Terminal**
- Switching tabs puts the cursor in the terminal.
- A small meter at the right of the tab bar shows the machine's CPU, RAM and disk use (yellow from 75 %, red from 90 %); hover it for load average and GB.
- **Use by tab:** click the meter to see what is behind it, refreshed every 3 seconds while open. CPU and RAM are listed per tab, largest first (click one to go there), with the shared Chrome in its own row and "Everything else" for what no tab explains, so the rows add up to the meter. A dev server left behind by a closed shell still counts for its tab. Files belong to no tab, so Disk lists folders: the checkouts and worktrees of the repos your tabs work in and the usual caches, with the tabs that have a process there right now (`tab_load.py`; `du` runs in the background at low priority, at most every 10 minutes).
- Copying a selection inside the terminal (tmux or Claude Code) reaches your device's clipboard.
- Pasting an image uploads it and pastes its file path, which Claude Code and Codex attach as an image.
- Pasting an image into the new tab's "Name or prompt" box (Claude or Codex) puts its file path into the prompt, so the agent starts with the image.
- Speech input in that box: press 🎤 and speak (on a computer also: hold Space at the end of the box, or hold the mouse on it for half a second); you can type in between; tap 🎤 or the box to stop, or press Enter to open the tab with what you said. On a phone a long press on the box stays the phone's own (select, paste). Not in Resume, whose box searches as you type. It uses the browser's own speech recognition (Chrome: Google's, Safari: Apple's; free, no key; the audio goes to that company, not through the Tower). Browsers without it (Firefox) show no 🎤; on a phone the keyboard's mic key works too.

**Web tabs**

- A tab can show a local web app, such as JupyterLab, MLflow or a dashboard, as a real page in a frame instead of
  the terminal. It runs at full speed, unlike the streamed 🌐 Chrome tab. New tab → **Jupyter** starts JupyterLab in
  that tab's folder (in a uv project with the project's packages). A loader (spinner, step, seconds) covers the tab
  until the page has started; for Jupyter, until the app is up and a notebook's first cell is on screen.
- Jupyter tabs come with real-time collaboration and `jupyter-mcp-tools`, and opening one points Claude Code's
  user-scope `jupyter` MCP server (jupyter-mcp-server) at it, so agents edit and run cells in the same live notebook
  you see, instead of writing the file under you (autosave would undo that). The newest Jupyter tab wins; a running
  session picks it up with `/mcp`. A `jupyter` MCP server you set up for something else is left alone. Jupyter opens
  in the dark theme and renders every notebook cell up front (`windowingMode: none`; the default draws only the cells
  it measures as visible, and a notebook opened in a hidden frame stayed on "…"), unless you chose otherwise.
- Any server can do it: run it on a local port under the base path `/apps/<port>/` and mark its tab with
  `tmux set-option -w -t "$TMUX_PANE" @web /apps/<port>/`. The front door (`Caddyfile`, `docker/Caddyfile`)
  proxies `/apps/<port>/` to `127.0.0.1:<port>` (port 1000 or above) behind the same sign-in as everything else,
  and only those pages may be framed, and only by this page. Keep the app's own auth (Jupyter: its token, which the
  frame's first load signs in with), since other programs on the machine can reach the port directly.
- The tab menu's **Show terminal** (V) swaps to the terminal running the server, and back. The tab keeps running the
  server, so closing it stops the app. Each tab's page keeps its state while you switch tabs. Ctrl+Alt shortcuts
  still work while the page has focus.

**🌐 Chrome tab**
- A live picture of the shared Chrome's window, with Chrome's own tabs, address bar and dialogs: passkeys, password autofill, permission prompts.
- Clicks, scrolling and typing go to Chrome. On a phone, tap to click and drag to scroll. Cmd+C copies Chrome's selection to your device, and Cmd+V types your clipboard into Chrome.
- Agents use the same Chrome through the `chrome-devtools` MCP server, so their pages appear in this window.
- **Chrome's windows and tabs, and who opened them.** The chip on the 🌐 tab (⧉N with more than one Chrome window, else ▾) lists each Chrome window (● the one in front) with the tabs it holds. Each tab is labelled with who opened it: an agent's tmux tab (click the label to go there) or "you". Click a tab to bring it to the front, or a window to raise it. ✕ closes one tab; on a window it closes the window and all its tabs (asking first with several tabs, and on Chrome's last window). A window without tabs, such as Chrome's profile picker, is named as such and can be closed too. Agent tabs show 🌐N for the pages they opened; a tab's menu (long-press or right-click) lists those pages, to show or close one, or close all. Owners come from three signals, surest first: `tower-link` (every session's `BROWSER`, so it also catches links Claude Code opens itself, such as artifact previews) records the tab it opened with its pane and session in `link-owners.jsonl`; a popup takes the owner of the page that opened it; otherwise a page that appears while one session's `chrome-devtools` call runs belongs to that session (overlapping agents: the URL decides, else "not sure"). Pages open before the window-bar service started stay unknown. Owners are kept in `~/.local/share/browser-tmux/tab-owners.json`. Which window a tab is in comes from DevTools (`browser/cdp.py`), matched to the X window of the same place and size.
- **House rules for agents' tabs** (tabs you opened are never touched):
  - **Closed with their tmux tab,** however it goes away: from the menu, the agent exiting, `exit`, a killed window.
  - **At most 3 per session** (`BROWSER_TMUX_AGENT_TAB_CAP` in `browser-tmux.env`, 0 = off): opening a 4th closes that session's oldest.
  - **Closed when the work ends:** once the session ended (exit, `/clear`) or has not used Chrome for 4 h (`BROWSER_TMUX_AGENT_TAB_IDLE_H`, 0 = never). Pages `tower-link` opened for you, such as sign-ins, are exempt from the cap and this rule.
  - **Own tabs only:** a synchronous hook (`agent-tower hook --chrome-guard`) refuses `navigate_page` and `close_page` on a tab the user or another session opened, with the reason. It maps the tool's `pageId` to a Chrome tab through the session's latest page list, and lets the call through whenever it can't tell.
- **Links that only work here open in the shared Chrome.** A click on a terminal link normally opens it in the browser showing the page (the laptop or phone). A link to `localhost`/`127.0.0.1`, or a sign-in whose `redirect_uri` points there (e.g. `gcloud auth login` → `localhost:8085`), would fail there, so it opens in the shared Chrome and the 🌐 tab comes to the front. Other links open as before. OSC 8 hyperlinks (short text, long URL) work too: `attach-session.sh` turns on tmux's `hyperlinks` feature, and they open without xterm's confirmation prompt (http/https only).
- **A pane can ask for you (`@needs_you`).** For waits the hooks can't see (a sign-in in progress, a command staged for you, a script asking for confirmation), any program can set `tmux set-option -p @needs_you "paste the code in the browser"` on its pane and unset it with `tmux set-option -pu @needs_you`. Meanwhile the tab is marked as needing input, with `⏳ <text>` under its name.

**📱 Device tabs (Android)**
- Every Android device the tower's adb can reach gets its own tab: a live picture of its screen. Tap, long-press, drag to swipe, scroll with the mouse wheel, ◁ ○ ▢ for Back, Home and Recents, and a text field that types on the device (plain ASCII; Enter sends, Enter on an empty field presses Enter).
- Which devices: those on the tower's own adb server (in a container that means `adb connect host:port` ones: a cloud emulator, a phone with wireless debugging) and phones in `~/.config/phones/<name>.conf` behind another machine's adb server (`ADB_SERVER=host:port`, e.g. a Mac running emulators; only its configured `SERIAL` is shown). The `phone` command and the `android-phone` skill (`skills/android-phone`) describe, lease and release them; a tab shows who holds the lease.
- The picture comes from the device (`devices.py`): `screenrecord` streams H.264 over adb, which also works through a remote adb server, and ffmpeg turns it into JPEG frames pulled like the Chrome tab's. After a change or a tap, once the screen has been quiet for 0.6 s, one real screenshot shows its exact resting state (the stream alone stops one frame short). Devices whose screenrecord fails fall back to screenshots. Input goes through one long-lived `adb shell` per device.
- adb: `$TOWER_ADB`, `~/.local/share/phones/` (`phone setup` downloads Google's platform-tools there on x86_64), or the image's `/usr/bin/adb`.

## How it fits together

| Piece | Role |
|---|---|
| `browser-tmux-terminal.service` | ttyd serves the terminal; `attach-session.sh` attaches to the session named in the URL. |
| `browser-tmux-window-bar.service` | `window_bar.py` serves the page (ttyd's page plus `window-bar.*`, `chrome-window.*` and `device-tabs.*`), changes tmux windows, streams the desktop (`desktop.py`: ffmpeg x11grab, xdotool input) and Android devices (`devices.py`: adb screenrecord and input). |
| `browser-tmux-chrome.service` | One visible Chrome on the desktop session with DevTools on `127.0.0.1:9222`. |
| `browser-tmux-access.service` | Caddy on a Unix socket: lets in only the configured Tailscale login, and routes `/cdp/` to Chrome's DevTools. |
| `agent-rules.md` | Tells Claude Code and Codex to use the shared Chrome; `install.sh` writes it into `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`. |

## Install

You need Linux with systemd user services, tmux, Python 3, Google Chrome, a desktop session (for example Amazon DCV or any X11 desktop), and Tailscale. For the agent setup you also need Node.js (`npx`).

1. Put the [ttyd](https://github.com/tsl0922/ttyd) and [Caddy](https://caddyserver.com) binaries in `~/.local/share/browser-tmux/`.
2. Run `./install.sh` once. It creates `~/.local/share/browser-tmux/browser-tmux.env` from `browser-tmux.env.example` and stops.
3. Fill in that file: your tmux session, Tailscale host name and login, and the desktop display Chrome should use. It stays private: it is outside the repo, with mode 600.
4. Run `./install.sh --apt` (the flag installs ffmpeg, xdotool and xclip). Add `--adopt-chrome-profile` to give the shared Chrome your desktop's signed-in profile, with its saved passwords, passkeys and logins; quit the desktop Chrome first.
5. Serve it on your tailnet: `tailscale serve --bg unix:$HOME/.local/share/browser-tmux/access.sock`, then open the HTTPS URL it prints.

Enable tmux mouse mode for the session, so clicks and touches reach the panes. To see agents in the tab bar, install Agent Tower and run `agent-tower ui` in a window named `tower`.

Rerun `./install.sh` after pulling changes. It copies what changed and restarts only the affected services. It never restarts Chrome itself, because that closes your windows; it tells you when Chrome needs a restart. `--no-agents` skips the Claude Code and Codex setup.

## Security

- Only the Tailscale login in `BROWSER_TMUX_OWNER` gets in. Caddy checks the identity Tailscale Serve supplies, so keep `access.sock` local and use Serve only within your tailnet.
- The page gives that login a writable terminal and full control of the shared Chrome.
- Chrome's DevTools port accepts only connections from this machine, and only from the `https://$BROWSER_TMUX_HOST` page (`--remote-allow-origins`). Any local process can still drive the browser, logged-in sessions included.
- Pasted images are kept in `~/.local/share/browser-tmux/pastes/` for 7 days.
- The page also gives that login full control of every device in a 📱 tab. adb itself has no real authentication: keep devices on a private network (Tailscale, a VPC, a tunnel); `phone` refuses public addresses.

## Notes

- Chrome refuses remote debugging on its default profile folder, so `--adopt-chrome-profile` moves `~/.config/google-chrome` to `~/.local/share/browser-tmux/chrome-google` and links it back. Opening Chrome on the desktop then opens a window in the shared Chrome.
- Chrome finds its keyring (and so can decrypt saved passwords and cookies) through the desktop variables in the env file.
- `terminal.html` is ttyd's own page. Delete it and rerun `install.sh` after updating ttyd.
- The Chrome tab captures the largest visible Chrome window at 12 frames a second, about 1 MB/s, only while the tab is open.
