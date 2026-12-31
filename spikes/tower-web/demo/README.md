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
| One OpenCode server | `opencode2 serve` on 127.0.0.1:47811, own config and DB in `~/.local/share/tower-web-demo/` (the tower's permissions and model, Chrome MCP; not its plugins). Claude Code's login is connected once. |
| Live session state | `GET /api/event` (one stream for all sessions): busy, idle, waiting (permission or question), error. |
| Tab bar | `shell.html`: status dot (green busy, amber waiting, blue finished while you looked elsewhere, red error), folder, colour, drag to reorder, double-click rename, right-click menu (colour, stop the turn, new tab in this folder, close), Alt+1..9, Alt+N. |
| Needs-you strip | Every pending permission across all tabs, with Allow / Always / Deny right in the bar; questions open their tab. |
| Frames | One OpenCode frame per open tab (made on first view, kept), OpenCode's own tab row cropped (44 px wide, 133 px on phones), dark theme and sounds off. |
| New / Open | "+" starts a session in any `~/work` folder with an optional first prompt; "Open…" adds an existing session as a tab. Closing a tab keeps the session. |
| Tab details | `~/.local/share/tower-web-demo/tabs.json` (open tabs in order, colours). |

## Not in the demo

Push notifications, patrols, the tower's dock panels (drafts, questions, plan), Chrome view, Claude/Codex tabs,
the tower plugin (hooks, reporting rules in the system prompt), login/sign-in.
