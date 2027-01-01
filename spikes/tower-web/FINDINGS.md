# Spike: a web-only tower on one OpenCode 2 server (2026-12-31)

> The demo became the web app: `src/agent_tower/web_app/`, docs in [docs/web.md](../../docs/web.md). This file keeps the findings that led there.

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

## Parity checked in the demo (2026-12-31)

| Feature | Result |
|---|---|
| Tower plugin and agent-tower MCP on a shared server | Works: hooks and tools find the session by `OPENCODE_SESSION_ID` (hook.py `calling_session`); dock panels per session. |
| Questions | Answered in the dock, delivered as `[answers #50] …` in 0.2 s. |
| Drafts | Panel and Stage: the session got `[stage draft #75]` and answered with `draft_result` (failed only for want of a Slack sign-in). |
| message_session | Between two web sessions both ways (#31, #32), delivered in under 0.5 s. |
| Dagu, score | Dagu panel opens (`agent-tower dagu open`); the score panel shows a session's score (state file keyed by session id). |
| Pushes | `tab_of` gives the web tab link; tap opens `#tab=`; Allow/Deny answer OpenCode's permission. |
| New tab with a prompt | Opened after the current tab, on the picked model (Haiku), named by the AI, answered. |
| Read aloud | Reply reaches the card and is claimed once; not audible in the tower's Chrome (no voices). |

Still open: many active sessions at once on one server; experimental endpoints may change between OpenCode versions
(pin the version, as the image does).

## Gotchas

- `/api/integration/claude-agent/connect/external` 404s for a few seconds after start; retry. Calling it twice made
  two credentials.
- Location as a query parameter is `location[directory]=...`, not `location=...` (400).
- `pkill -f "<pattern>"` in a shell whose command line holds the same pattern kills that shell.
- A server restart makes the tower plugin end every session ('unloaded'); `agent-tower web-tabs sync` reopens the shown ones.
- Old localStorage entries for another OpenCode server make OpenCode's page ask "Enable plugin?" again.
