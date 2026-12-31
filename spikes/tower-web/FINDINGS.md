# Spike: a web-only tower on one OpenCode 2 server (2026-12-31)

Question: can the Tower drop tmux for OpenCode and run every session on one OpenCode 2 server, with the sidecar
reading state from the server instead of the plugin and the pane?

Setup: `opencode2 serve` v2.6.7 on 127.0.0.1:47811 with its own `OPENCODE_CONFIG_DIR` and `OPENCODE_DB`
(nothing shared with the real tower), password via `OPENCODE_PASSWORD`, model `claude-agent/haiku`,
shell permission set to `ask`. Scripts: `spike.py` (two folders, permissions), `spike_form.py` (question form).

## Results

| Check | Result |
|---|---|
| One server, sessions in two folders | Pass. `POST /api/session {"location": {"directory": ...}}`; each session's `pwd` was its own folder. |
| One event stream for all sessions | Pass. `GET /api/event` (SSE). Every event has `type`, `data.sessionID`, and most have `location`. |
| Busy / idle without guessing | Pass. `session.execution.started` / `session.execution.succeeded`, plus `GET /api/session/active`. |
| Permission asked, answered by API | Pass. Event `permission.asked` carries the exact commands (`resources`) and save patterns; `POST /api/session/{id}/permission/{req}/reply {"decision": "once"\|"always"\|"reject"}`. |
| Question (form) answered by API | Pass. `GET /api/session/{id}/form` gives fields and options; `POST .../form/{formID}/reply {"answer": {"q0": "Blue"}}` (204); the model replied "Blue". |
| OpenCode's own web app on the shared server | Pass. `/?session=<id>` opens any session, from any folder; the app has its own tab row. |
| Tower panels in OpenCode's dock | Already exists: `dock.py` + `opencode2_gui/` (questions, drafts, plan, sign-in, Dagu, score). |
| Memory | Shared server with 3 finished sessions: 387 MB. The real tower at the time: 10 tab servers 2.5 GB + 19 clients/page proxies 1.5 GB. |

## Also seen in the API (useful later)

`/api/experimental/automation` (scheduled runs: patrols?), `/api/experimental/push` (OpenCode's own push to devices),
`/api/session/{id}/inbox`, `/api/experimental/persistent-pty` and `/api/pty` (terminal without tmux),
`/api/session/{id}/interrupt`, `/api/worktree`.

## Not tested yet

- The Tower plugin (`opencode_plugin.js`) and Claude hooks in a shared server: events carry `sessionID`, but the plugin
  assumes one pane per server. Needs a rework, not a blocker.
- The agent-tower MCP in a shared server: it identifies the caller by the open tool call (`_opencode_caller`), which
  should still work; check under concurrent calls.
- Load: many active sessions at once on one server; restart of that server (all sessions drop) and reconnect.
- Experimental endpoints may change between OpenCode versions; pin the version (as the image does).

## Gotchas

- `/api/integration/claude-agent/connect/external` 404s for a few seconds after start; retry. Calling it twice made
  two credentials.
- Location as a query parameter is `location[directory]=...`, not `location=...` (400).
- `pkill -f "<pattern>"` in a shell whose command line holds the same pattern kills that shell.
