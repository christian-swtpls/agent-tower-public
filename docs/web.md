# The web app

The tower as one page: a sidebar of OpenCode tabs over one OpenCode 2 server, no tmux. It answers at `/web/` on the
tower's address. The terminal tower (tmux tabs, Claude, Codex, shells) stays at `/?terminal`.

## Contents

- [Switching it on](#switching-it-on): the start page setting
- [How it runs](#how-it-runs): processes, files, updates
- [What it does](#what-it-does): the pieces and where they come from
- [Not in it yet](#not-in-it-yet)

## Definitions

- **Start page**: what the tower's address opens, `terminal` (the default) or `web`.
- **Web tab**: an OpenCode session open in the web app's sidebar. The rest of the Tower treats it like a session in a
  tmux tab (pane `web:<session>`, `web_tabs.py`).

## Switching it on

Tower control → Tower card → **Start page: Web app**, or `agent-tower web on` (`off` goes back). The address then opens
`/web/`; the sidebar's terminal button (bottom) opens the terminal tower, and Tower control switches back.
`agent-tower web status` shows the setting (`web-app.json` in the Tower's home).

## How it runs

| Piece | Where |
|---|---|
| The app | `src/agent_tower/web_app/server.mjs` (Node), page `shell.html`, the tower's dialog CSS via `menu-css.mjs` |
| Its start | `agent-tower web serve` (`web.py`): prepares the tower's OpenCode config, passes config, database, programs and folders, then runs the app on 127.0.0.1:47900 |
| Keeping it up | the window bar (`WebAppKeeper` in `window_bar.py`) starts it while the start page is `web` (log and pid in `$TOWER_STATE/web-app.*`) and stops it otherwise |
| Front door | `docker/Caddyfile`: `/web/*` → 127.0.0.1:47900; the session pages are web tabs (`/apps/<port>/`) |
| Its state | `web/tabs.json` in the Tower's home (open tabs, colours, the Chrome pages a tab opened); `web-tabs.json` for the rest of the Tower |
| Updates | tower code only (no new image). `tower-update` stops the app when its files changed (`web-app` in `tower_update.py`); the window bar starts the new one |

To try a checkout without touching the tower's OpenCode config (`prepare()` points it at the checkout's plugin), give it
a copy: `AGENT_TOWER_OPENCODE2_HOME=/tmp/oc2 PYTHONPATH=src python -m agent_tower.cli web serve`, then open
`http://127.0.0.1:47900/web/` in the tower's Chrome.

## What it does

| Piece | How |
|---|---|
| One OpenCode server | `opencode serve` on 127.0.0.1:47811 with the tower's OpenCode config and database (`opencode2.prepare()`, the same as a terminal tab's server): its plugin, dock panels, MCP servers, model and permissions. Every session of the OpenCode tabs is in the web app's Open… list, and the other way round. |
| Web tabs in the tower | The app writes `web-tabs.json` (server, open sessions, page, updated; stale after 120 s). `web_tabs.py` makes those sessions count as being in a tab (pane `web:<ses>`): messages, questions, drafts, `[stage draft]`, pushes and their Allow/Deny/`say:` buttons go through OpenCode's API. `agent-tower web-tabs sync` reopens sessions a server restart marked ended. |
| Frames | One frame per open tab, each the tower's own session page proxy (`opencode2_page.js`): crop, photo and mic buttons, dark and quiet scripts, previews, hover refs. |
| Side list (the tower's cards) | Name, Chrome badge, model · ctx, last action, one state dot (pulsing while it moves on without you; still: yellow needs you, red failed, white unread), Allow / Always / Deny on a waiting card, 🔊 for a spoken reply. Then the Patrols tile (`tower-control.js`), Chrome, New tab; subscription limits and the bell at the bottom. Logo = Tower control. |
| Tab menu, New tab, load sheet | The tower's dialogs and their styles (`window-bar.css` rules for `.phone-tab-menu` / `.phone-load`, extracted by `menu-css.mjs`). New tab: name or prompt (a prompt starts the agent and names the tab), Resume, the tower's model buttons (`/boxes`), after the open tab. Load: web tabs (the OpenCode server's process tree), the tower's terminal tabs, Chrome, disk by folder. |
| Phone (≤ 599 px) | The tower's phone bar (logo · open tab · meter · count), the session grid (count, swipe down), swipe sideways between tabs, the tab menu as the tower's bottom sheet with the notifications switch. |
| Notifications | The bell is this device's switch (the tower's `/push/*`); a push from a web session opens its tab (`#tab=`, `sw.js`). |
| Read aloud | The speak tool's reply (`speech.json`) plays once on one device (`POST /speech` claim) with an on-device voice; the 🔊 badge replays or stops it. |
| Chrome | The tile shows the shared Chrome live (the tower's `/desktop/*`); its arrow lists every Chrome tab with its owner. Pages a session opened belong to it and close with it. |
| Tower routes | The tower's window-bar routes are proxied at the root (cron, questions, drafts, limits, speech, system-load, push, sw.js, boxes, …). |
| Stale turns | OpenCode keeps the sessions it runs in memory (`GET /api/session/active`). When a turn's end gets lost there, the session stays "running" although its history ended with OpenCode's `idle` marker: the chat page holds every new message on "Waiting to send..." (a reload doesn't help), and `web_tabs.send_when_idle` holds the tower's messages. Every 30 s the app interrupts such a turn (`stale-turns.mjs`) when the `idle` marker and the session's last event are over 60 s old and nothing waits (permission, question, subagent). Only tabs, and each stale turn once; the log says `stale active <ses>` and whether the interrupt cleared it (not yet proven on a real occurrence). |
| Work elsewhere | A terminal OpenCode tab runs its own `opencode serve` on the same database, so the web app lists it, but its turn and subagents run in that server: this server's events and `/api/session/active` never mention them. Every 5 s the app (`elsewhere.mjs`) asks each `opencode serve` of this user on the same `OPENCODE_DB` (found in `/proc`, password from its environment) which sessions run, and reads the open Dagu runs of each session from the tower's `dagu.db` (`queued`/`running`, as the window bar counts them). A running turn or subagent there, or such a Dagu run, keeps the card's dot pulsing (`◐ Dagu: gates running`; a subagent's run counts for its session). A turn there that ends leaves the unread dot; one its server still lists although its history ended over 60 s ago (as in Stale turns) does not pulse, and is not interrupted: that server is not the web app's. |
| Waiting turns | OpenCode calls a turn busy while any tool runs, so a shell command that loops on `sleep` until the load drops or waits on `flock` pulsed the card for minutes while nothing happened. Every 5 s (`waiting.mjs`) the app looks at each busy tab's tool processes in `/proc` (children of `opencode-pty` with `OPENCODE_SESSION_ID`, and everything under them). When every leaf only waits (`sleep`, `flock`, `inotifywait`, `tail`), the newest history entry is a running `shell` tool (the model isn't writing), and this held at two checks in a row, the dot turns into a still blue ring and the card says `⏸ waiting · <command>`. One working leaf (node, ssh, gcloud, curl…) keeps the pulse. |

## Not in it yet

Claude and Codex tabs (terminal agents: use the terminal tower), tab groups, split panes, phone touch modes for Chrome,
the score chart in the dock (it stays on "Loading", the same dock code as the terminal tower's OpenCode tabs). Read
aloud needs a browser with voices (the tower's own Chrome has none). Slack, Linear and Notion: sign in once with `/mcps`
in a web tab.
