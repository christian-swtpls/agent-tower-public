# tower-web demo

Our own tab bar over **one** OpenCode 2 server. No tmux, no terminal, no per-tab servers.

```bash
cd spikes/tower-web/demo
node server.mjs        # then open <tower address>/apps/47900/  (or http://127.0.0.1:47900/apps/47900/ in the tower's Chrome)
```

Stop it with Ctrl+C (or kill the node process); it stops its OpenCode server with it.

## What it does

| Piece | How |
|---|---|
| One OpenCode server | `opencode2 serve` on 127.0.0.1:47811, own DB and config in `~/.local/share/tower-web-demo/`. The config is the tower's `opencode.jsonc` (model, permissions, every MCP server, `commands/`), with the tower's plugin (`opencode2_plugin.js`, BIN = a wrapper on this worktree's `src`), the dock plugin (`opencode2_gui`) and the agent-tower MCP. Slack/Linear/Notion tokens are not copied: sign in once with `/mcps` in a tab. |
| Web tabs in the tower | The demo writes `web-tabs.json` (server, open sessions, page, updated; stale after 120 s). `web_tabs.py` makes those sessions count as being in a tab (pane `web:<ses>`): messages, questions, drafts, `[stage draft]`, pushes and their Allow/Deny/`say:` buttons go through OpenCode's API. `agent-tower web-tabs sync` reopens sessions a server restart marked ended. |
| Frames | One frame per open tab, each the tower's own session page proxy (`opencode2_page.js`): crop, photo and mic buttons, dark and quiet scripts, previews, hover refs. |
| Side list (the tower's cards) | Name, Chrome badge, model · ctx, last action, busy bar, unseen dot, Allow / Always / Deny on a waiting card, 🔊 for a spoken reply. Then the Patrols tile (`tower-control.js`), Chrome, New tab; subscription limits and the bell at the bottom. Logo = Tower control. |
| Tab menu, New tab, load sheet | The tower's dialogs and their styles (`window-bar.css` rules for `.phone-tab-menu` / `.phone-load`, extracted by `menu-css.mjs`). New tab: name or prompt (a prompt starts the agent and names the tab), Resume, the tower's model buttons (`/boxes`), after the open tab. Load: web tabs (the OpenCode server's process tree), the tower's terminal tabs, Chrome, disk by folder. |
| Phone (≤ 599 px) | The tower's phone bar (logo · open tab · meter · count), the session grid (count, swipe down), swipe sideways between tabs, the tab menu as the tower's bottom sheet with the notifications switch. |
| Notifications | The bell is this device's switch (the tower's `/push/*`); a push from a web session opens its tab (`#tab=`, `sw.js`). |
| Read aloud | The speak tool's reply (`speech.json`) plays once on one device (`POST /speech` claim) with an on-device voice; the 🔊 badge replays or stops it. |
| Chrome | The tile shows the shared Chrome live (the tower's `/desktop/*`); its arrow lists every Chrome tab with its owner. Pages a session opened belong to it and close with it. |
| Tower routes | The tower's window-bar routes are proxied at the root (cron, questions, drafts, limits, speech, system-load, push, sw.js, boxes, …). |

Tests: `PYTHONPATH=src uv run --with pytest python -m pytest -q tests` (without `PYTHONPATH=src` pytest imports the
installed tower, not this worktree). `tests/test_web_tabs.py` covers web tabs.

## Not in the demo

Claude/Codex tabs (terminal agents), tab groups, split panes, phone touch modes for Chrome, the score chart in the dock
(it stays on "Loading"; the same dock code as the tower's OpenCode tabs). Speech can't be heard in the tower's own Chrome
(it has no voices); it works in a browser that has them.
