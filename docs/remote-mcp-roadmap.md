# Remote MCP roadmap: a chat bot that keeps work moving

What the remote MCP ([remote-mcp.md](remote-mcp.md)) lacks so that the user's own assistant (for example a voice
assistant in the Claude app) can keep the tower's sessions moving without the user. Each step has its own issue with
the details.

## Where it stands
The remote MCP has 11 tools today. Read: `sessions`, `session`, `waiting_on_me`, `patrols`, `recent_messages` and
`wait_for_reply` (at most 120 s). Act: `message`, `answer_questions`, `stage_draft`, `new_tab` and `notify`. It runs
stateless HTTP with JSON answers.

| Wish | Today | Verdict |
|---|---|---|
| Push when a session ends its turn, is stuck or asks | nothing. Real server-to-client push is not possible: no stream, and Claude's connectors don't show server notifications | a cheap `changes` feed plus a phone push instead: easy |
| Standing rules for the agents | nothing | medium, risky: changes what agents take as the user's word |
| Patrols: create, edit, pause, resume | list only; `cron.py` and the agents' `cron_jobs` can already do it | easy wrappers; medium to mark them as the chat bot's |
| Board: read and move cards | only the hover cards read title, state and column (`browser/issue_info.py`) | medium: `gh project` plumbing, allowed columns from config |
| Panels: read by number, answer, prod/money confirmed by the user | `answer_questions` by id exists; no reading by id, no patrol choices, no confirmation | medium: passkey through `confirm.py` |
| History: why did a session stall | the `events` table has the data, no tool | easy to medium |
| `wait_for_reply` longer, or a callback | 120 s cap, one session; no callback possible | easy: measure the connector's limit, raise the cap, `wait_for_any` |
| Interrupt a session's current step | deliberately absent ("never kills, closes or approves") | easy to build, risky: last, with guards |

## Order
1. [#238](https://github.com/christian-swtpls/agent-tower-public/issues/238) `changes(since)`: what changed since a cursor.
2. [#239](https://github.com/christian-swtpls/agent-tower-public/issues/239) Phone push when a session the chat bot wrote to replies, asks or is blocked.
3. [#240](https://github.com/christian-swtpls/agent-tower-public/issues/240) Longer `wait_for_reply` and `wait_for_any`.
4. [#241](https://github.com/christian-swtpls/agent-tower-public/issues/241) `session_history`: turns, waits and idle gaps.
5. [#242](https://github.com/christian-swtpls/agent-tower-public/issues/242) Patrols from the MCP, marked as the chat bot's.
6. [#243](https://github.com/christian-swtpls/agent-tower-public/issues/243) Panels by number, patrol choices, passkey confirmation for prod/money answers.
7. [#244](https://github.com/christian-swtpls/agent-tower-public/issues/244) Standing rules, confirmed by the user, never granting prod, money or permissions.
8. [#245](https://github.com/christian-swtpls/agent-tower-public/issues/245) Board read and move to allowed columns.
9. [#246](https://github.com/christian-swtpls/agent-tower-public/issues/246) Interrupt, with a reason and guards.

Steps 1 to 3 stop finished work from sitting idle, with no new risk. Step 5 lets a patrol watch a session from inside
the tower, so the chat bot doesn't have to keep checking. Steps 6, 7 and 9 cross the approval boundary on purpose, and
each needs a careful review.
