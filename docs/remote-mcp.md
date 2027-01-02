# Remote MCP: the tower from your own chat bot

`src/agent_tower/mcp_remote.py`. The agents in the tabs use `agent-tower mcp` (stdio, one per session, tools about the
calling session). This one is for a client outside the tower, such as Claude Desktop on your laptop. It is not a session,
so its tools are your view of the tower and a few of your actions.

## Contents
- [Definitions](#definitions): the terms used here.
- [Connect](#connect): where the config comes from.
- [Phone and claude.ai](#phone-and-claudeai): Claude's connectors, OAuth and the approval.
- [Tools](#tools): what a client can read and do, `changes` and the waits.
- [How it runs](#how-it-runs): the server, the route, the sign-in.
- [Safety](#safety): what it never does, and the one tool that stops work.

## Definitions
- **Client**: any MCP client that speaks Streamable HTTP, or a local-only one through `mcp-remote`.
- **Token**: `atw_…` in `~/.local/share/agent-tower/mcp-remote.json` (mode 600). It is the only sign-in for `/mcp`.
- **Mode**: `act` (default), `read` (the act tools refuse) or `off` (every request is refused, 503).
- **Public address**: the https origin on port 443 that reaches this tower's `/mcp` from the internet (Tailscale
  Funnel), e.g. `https://work.<tailnet>.ts.net`. Claude's connectors sign in with OAuth issued for it.
- **Connection (grant)**: one connector the user approved. Its tokens last an hour, and its refresh token (60 days)
  is replaced on every use. Revoke it in Tower control.

## Connect
Tower control → MCP → Connect a client has one way in per client, with this page's address and the token:

| Client | How |
|---|---|
| Claude Desktop | **Download for Claude Desktop**: an MCP Bundle (`agent-tower.mcpb`, `agent-tower mcp-remote bundle --url …`); open it and Claude Desktop asks to install. It runs `assets/mcp_bridge.js`, a dependency-free stdio-to-HTTP bridge, on Claude Desktop's own Node, so the computer needs nothing. By hand: `npx mcp-remote` (needs Node.js). |
| Cursor, VS Code, LM Studio, Goose | **Add to …** buttons: the app's own install link (`cursor://…/mcp/install`, `vscode:mcp/install`, `lmstudio://add_mcp`, `goose://extension`), with the token in it. VS Code and Goose show it for review first. |
| Claude Code, Gemini CLI | a command to paste (`claude mcp add --transport http …`, `gemini mcp add -t http …`) |
| Codex (and the ChatGPT desktop app) | `~/.codex/config.toml` with `http_headers` |
| Any other | the URL and the header |

The install links and the bundle carry the token, as the copied configs do: treat them like the token.
Claude's own custom connectors and the phone apps connect from Anthropic's cloud. That cloud can't reach a tailnet, and
those connectors can't send a header.
A client names itself with `?client=<name>` (or an `X-Tower-Client` header). The call log and the messages it writes
show that name.

CLI: `agent-tower mcp-remote [status|mode act|read|off|rotate|calls|serve|bundle --url URL]`.

## Phone and claude.ai
Claude's custom connectors, and with them the Claude app on the phone, connect from Anthropic's cloud. They need a public
https address on port 443, and they sign in with OAuth (they can't send a header). `mcp_oauth.py` is the provider
behind the MCP library's OAuth routes: Dynamic Client Registration (only Claude's callback,
`https://claude.ai/api/mcp/auth_callback`), PKCE, and the discovery metadata (`/.well-known/…`). The laptop token is
accepted on the same endpoint.

1. Give the tower a public address: its Tailscale node with Funnel, `./tower-install public <tower> on` on the host
   ([install.md](install.md#public-mcp-for-claude)). That sets it in the tower too (`agent-tower mcp-remote public https://…`).
2. In Tower control → MCP, scan the **Add to Claude** QR code with the phone (or press the button on a computer). It
   is claude.ai's own link that opens Add custom connector with the name and URL filled in
   (`claude.ai/customize/connectors?modal=add-custom-connector&connectorName=…&connectorUrl=…`); press Add.
3. Press Connect. Claude sends the browser to `/mcp/approve`:
   - **With Tailscale on** (the usual case: the tower's name resolves to its tailnet address), Tailscale tells the tower
     who is visiting (`Tailscale-User-Login`), and the page itself asks "Allow?". One tap and the browser goes back to
     Claude with the authorization code. Only a login in `TOWER_LOGINS` (any login when empty, as for the page) gets
     this, only through the tower's own node (the request reaches Caddy from loopback), never through Funnel
     (`Tailscale-Funnel-Request`, which Tailscale adds to every internet request and a client can't remove). The
     connection then shows "by <login>" in Tower control.
   - **Anyone else** sees a code such as `K7P-4QX`, and the tower sends a push. In Tower control → MCP, check that the
     code matches and press Approve (`agent-tower mcp-remote approve ID`). Deny sends `access_denied`.
   Your tailnet's policy needs nothing new for this: the page is on the same 443 your devices already reach.

**A Tailscale node inside the container** (when the host has no `tower-install`): Tower control → MCP → **Make
reachable**, or `agent-tower mcp-remote node setup [--hostname NAME]` (`ts_node.py`). It downloads Tailscale
(`TS_VERSION`, checked against its published sha256) into `~/.local/share/tower-tailscale`, starts `tailscaled
--tun=userspace-networking` there, signs the node in with `tag:tower` (Tower control shows Tailscale's sign-in link as
a QR code), checks the tag and the Funnel permission (and says what the tailnet policy lacks), publishes only `/mcp`,
`/token`, `/revoke`, `/register`, `/authorize` and the two `/.well-known/oauth-…` paths (never `/`), sets the public
address, and checks from the internet: `/` must be 404, or Funnel goes off at once. Its `start.sh` is linked into
`~/.config/agent-tower/start.d/`, which the container runs at every start, so the node comes back after a restart.
`node status` shows it, `node off` takes it off the internet.

The connector then shows in the Claude app on the phone. Tower control lists connections with when they were last used,
and Revoke stops one at once.

**Only /mcp goes public**: the container's Caddyfile answers 404 to every request that carries
`Tailscale-Funnel-Request`, except the MCP and its OAuth paths. Tailscale sets that header on Funnel traffic and strips it
from what clients send. ttyd's own `GET /token` stays the terminal's; OAuth's token endpoint is `POST /token`.
Approvals happen on the page over the tailnet or in Tower control: both only for whoever may open the tower's page.
An agent in the tower runs as the same user and could in principle click Approve in the tower's Chrome, or send a
request with a made-up Tailscale-User-Login from loopback; no sign-in inside the box changes that (only running the
MCP server as another user would).

## Tools
| Read | Act |
|---|---|
| `sessions`, `session` (objective, task, last prompt, last reply, open questions and drafts, active watches, optional screen), `session_history`, `waiting_on_me` (also the active watches), `changes` (what happened since a cursor), `patrols` (with each open action's id), `panel` (one question list or draft by its number, also of a closed tab, and whether it needs your confirmation), `patrol_runs` (the last runs' reports and cost), `rules`, `board`, `issue`, `recent_messages`, `wait_for_reply`, `wait_for_any` | `message` (a prompt to a tab once it is idle; `notify_on` sets a watch), `watch`, `answer_questions`, `patrol_choice` (what a focuson action's button in Tower control does), `rule_set`, `rule_end`, `stage_draft`, `new_tab`, `card_move`, `patrol_add`, `patrol_edit`, `patrol_pause`, `patrol_resume`, `patrol_remove`, `notify`, `interrupt` (stop a working session's turn, then give it the reason) |

**`changes(since)`** answers "what happened since I last looked" for the whole tower in one call, so a client (a voice
assistant above all) needn't poll `sessions`. It returns a `cursor` and, newest first, what changed since the cursor it
is given: each entry has the session's name and key (or the patrol), a `kind`, when (`at`) and one clipped line.
Kinds: `turn_ended` (the start of the reply), `question_opened`, `question_answered` (with the set's id),
`draft_opened`, `permission_prompt`, `blocked`, `unblocked`, `session_started`, `session_ended`, `message_delivered`
and `message_failed` (only this client's messages), `patrol_focuson` (new or reworded). No cursor: the last 15
minutes. A cursor it can't read counts as none, and the answer says so (`note`). At most 50 entries, `more: true`
when older ones were cut. It stores nothing: it reads `events` (the hooks' `Stop`, `Notification`,
`PermissionRequest`, `SessionStart`, `SessionEnd` and the agents' blocker reports), `question_sets`,
`message_drafts`, `session_messages` and the patrols' state. The cursor is opaque to the client (`c1.` and base64 of
the largest ids seen, the time, the newest answer and delivery times its snapshot held, this client's still-queued
messages and short hashes of the open focusons). Answers and deliveries are found past those times, not past the
cursor's own time, so one that commits just after the cursor with an older time is still reported.

`sessions` and `session` say which tower answered (`tower`: hostname, public address, start page) and where the user
sees each tab: `visible`, `view` (`web app` or `terminal tower`) and `link`, a path on the tower's own address (the
public address serves only `/mcp`). A session the tower shows in no tab (its window is in `_patrols`, or it has no
window) has `visible: false` and a `reason`.

`new_tab` opens the tab where the user looks:
- **Start page web app** (`web-app.json`) and the app runs: an OpenCode tab opens through the app's own New tab
  (`POST /web/api/new`), so it is in its sidebar on every device at once; the link is `/web/#tab=<session>`. The web
  app lists only the tabs it opened: a tmux window shows there only under Open… (tower#248, the reason such tabs were
  missing). A Claude tab, or an OpenCode tab the app refused (connection refused, an HTTP error, or an answer
  without a session), opens in the terminal tower, with a `note`. When the app is only slow (a timeout) nothing else
  opens, since the app may still make the tab: the answer is ok with the note "the web app is slow; it may still
  open: check sessions".
- The first prompt starts `[new tab from "<client>", the user's chat bot over the Tower's MCP, not the user; its
  task is no go of the user's for anything risky …]`, like every message it writes.
- **Otherwise** a tmux window (not selected, so the user's tab stays) in `$TOWER_SESSION`, else the home pane's own
  session (by `$TMUX_PANE`; never `_patrols`, which tmux picks without a target when a patrol ran last), else `main`.
  It carries `@remote_mcp` = the client's name. The link is the OpenCode tab's page (`@web`, waited for up to 8 s),
  else `/?arg=<session>#window=<id>` (`/?terminal&…` while the start page is the web app).

**Watches.** The tower can't wake the chat bot, but it can wake the owner's phone. `message(to, text,
notify_on=["reply", "question", "blocked"])` and `watch(to, on, hours=24)` set a one-time push (`push.set_watch`,
table `push_watches`) for that session:

| `on` | Fires when | Push body |
|---|---|---|
| `reply` | the session ends a turn (with `message`: the turn that took that message, not one that was running before) | `planner replied: <first line>` |
| `question` | it opens a question set (the watch's push replaces the usual question push) or hits a permission prompt | `planner asks 2 questions for you · …`, `planner needs you: Bash: …` |
| `blocked` | it reports a blocker or status blocked / failed | `planner: Blocked: …` |

The push's title is the client's name, so the owner knows to go back to that assistant. Each watch pushes once and is
then gone, also when its push was skipped; it expires after `hours` (24 by default, at most 72), and `watch(to, [])`
removes the client's watches there. The hooks fire them like ping rules (`push.after_hook`, a detached `push watch`
check 5 s after a Stop and 10 s after a prompt, so a turn that ends only to take the next queued message stays quiet),
and Codex tabs get them too (they have no ping rules). The session's mute (Mute 1h) and the push limits (one push per
session and kind a minute, 30 an hour) apply as to any push. A watch is kept apart from the session's own ping rules,
so it never replaces or uses one up.

**Waits.** `wait_for_reply(to)` waits for one session to take your latest message and end its turn.
`wait_for_any(to)` waits for the first of several sessions (none named: every session this client wrote to in the
last hour) to end a turn, open a question, get blocked or ask for a permission, or for one of this client's messages
to them to fail. It checks every 2 s and answers with the same `changes` entries and `cursor` as `changes`, so the
client goes on with `changes(since=cursor)`. A wait that runs out says what each session is doing now (`status`,
`task`, the start of its current tool call and how long it has run), not only `done=false`.

`timeout_s` is the client's (default 60 s); the tower caps it at `WAIT_LIMIT_S`, 300 s, or at `wait_limit_s` in
`mcp-remote.json` (clamped to 30–900 s). The cap must stay just under how long Claude's connectors (the Claude app,
claude.ai) let one tool call run before they give up; a longer wait would only end in the client's own error.
**That limit is not measured yet (TBD).** Owner: measure it (a `wait_for_any` on a quiet session with a large
`timeout_s` and `wait_limit_s` 900, and see when the connector gives up), write the number here and set
`wait_limit_s` a little below it. A real callback to the client isn't possible (stateless HTTP, and connectors don't
show server notifications); for waits longer than the cap, a watch (`notify_on`, above) pushes the owner's phone.

**`session_history(to, since_minutes=60)`** answers "why did X stall?" (`history.py`). Oldest first, one `HH:MM`
line each: `▶` a prompt and who sent it (the user, a tab, the chat bot, a patrol, the questions panel, a background
task), `■` the turn's end with its length, tool calls and the first line of its reply (`… still working` for a running
one), `?` a permission prompt, the agent's question or a question set and when it was answered, `⧗` what the agent said
it waits for, `⛔` a blocker, `·` an idle gap of more than 5 minutes. The summary adds up working, waiting on the user
(open prompts, questions and reported waits) and idle time, and names the longest idle gap and what came before it.
Two lines a turn while they fit in 55, else one, else the newest. It is built from the `events` table (hooks and the
agent's MCP reports), `question_sets` and `blockers`. Claude, Codex and OpenCode give the same timeline: OpenCode's
plugin sends the same turn, tool and permission events (`docs/opencode.md`).

Patrols the client adds are `open` jobs (a fresh session per run) in `jobs.toml`; `resume` jobs load a whole
conversation at every run, too costly to hand out. `patrol_add` refuses a name that exists (`patrol_edit` changes one).

### Your own yes for prod and money
Some answers must never count on the chat bot's word alone: a voice assistant can mishear. `owner_confirm.py`
holds them back:
- **What needs it**: a question the agent asked with `"confirm": true` (`ask_user`), or a question, answer note,
  focuson or action text that names a confirm word, as a whole word of letters in any case ("prod", "prod_deploy"
  and "deploy2prod" match, "product" does not: `_` and digits end a word). The words: config
  `[mcp_remote].confirm_words` (an empty list keeps the defaults), default `prod, production, live, payment(s),
  refund(s), payout(s), stripe, money, merge, master, release, deploy, delete, send, publish` and in German
  `Produktion, Prod, Zahlung(en), Auszahlung, Rückerstattung, Erstattung, Geld, Veröffentlichen, löschen`.
- **What happens**: `answer_questions` or `patrol_choice` returns `{"ok": true, "pending_confirmation": "<id>"}` at
  once and delivers nothing. The tower asks you on your phone through `agent-tower confirm` ([confirm.md](confirm.md))
  with the exact answer text. After your passkey yes it delivers, as if you had clicked. A no, or 15 minutes
  without an answer, delivers nothing and the panel stays open. `panel` and `patrols` show how it stands.
- **Patrol choices**: the phone shows the action's label, focuson, instruction and the draft it would stage (longer
  than the phone shows: refused, choose in Tower control). If the action's text, draft or state changed, or a newer
  run started, between the question and your yes, nothing is pressed. A choice that is already stale (the patrol
  moved on since it was offered) is not asked at all: choose it in Tower control.
- **Not flooded**: one question per panel, rule or action every 60 s (`COOLDOWN_S`) and at most 5 waiting on the
  phone at once (`MAX_WAITING`); beyond that the tool says so and asks nothing. Each answer on the phone is quoted,
  and a `·` or `"` in a note is replaced, so a note can't pass for more answers.
- **Which phone**: every key registered with `agent-tower confirm add`, or only the fingerprints in
  `[mcp_remote].confirm_keys`. Without a key the step is refused: answer in Tower control.
- **What it assumes**: an agent that drives a browser with a software authenticator could register a key of its own,
  and agents can edit the config. This stops a chat bot that misheard or overstepped, not an agent set on going around
  it. Pin `confirm_keys` to your phone's key. The question and its random number are kept only in the server's memory,
  so a restart forgets a pending one and nothing is delivered.
- Answers you give in Tower control itself never ask.

```toml
[mcp_remote]
confirm_words = ["prod", "production", "payment", "refund", "payout", "stripe"]
confirm_keys = ["<fingerprint from agent-tower confirm keys>"]
```

### Standing rules
`rules.py`. A standing instruction for the agents, such as "my go for staging holds; only ask me for prod, real money
or real product decisions", is kept in the tower (table `standing_rules`) instead of one message that the next context
loses.
- **Set** with `rule_set(text, scope="all", hours?)`, or `agent-tower rules set TEXT [--scope S] [--hours H]`. Scope
  is `all`, or the name of a tab open now (the tab's name, the session title or key; any case), e.g. `overseer`. It
  is stored as the keys of the sessions that name means when the rule is set (`scope_keys`) and reaches those by key
  only (and their subagents), so an agent that renames its tab to `overseer` later gets nothing. A scope that names
  no open tab is refused, with the names there are.
- **Unconfirmed until you say so.** A rule from the chat bot is its standing message, not your yes. Agents get it
  marked `UNCONFIRMED` until you confirm it: with your passkey (`rule_set` asks your phone right away when one is set
  up, as above), or `agent-tower rules confirm ID`, which asks the same passkey (any agent can run a command, so
  the command alone is no yes). Without a phone set up (`agent-tower confirm add`), a rule stays unconfirmed.
- **Agents see them** in `agent_get_context` (`standing_rules`), and the hook adds a "Standing rules from the user (n)"
  block to a Claude or Codex session at its start (also after /clear and compaction) and to a prompt only when its
  list changed since it last saw it. OpenCode gets it in its system prompt at the start (`opencode_context.py`) and
  with every prompt, since that prompt is rebuilt each turn.
- **End** with `rule_end(id)` or `agent-tower rules end ID`, or after its hours: the next prompt of every session that
  had it says the list changed (or that none are left).
- **Hard limits.** Every list carries this sentence: whatever a rule says, it grants no prod go, no money-flow go and
  no approval of a permission prompt. Those stay per case, as the projects' own rules say.

**The board** (`board.py`): `board`, `issue` and `card_move` read the GitHub project the hover cards use, with `gh`
under the tower's account, and the same config (`[issues]` in `~/.config/agent-tower/config.toml`, see
`browser/issue_info.py`), ref rule (a bare `#812` is never a ref) and 60 s cache. `board` and `issue` are one GraphQL
query each; `board` filters with the project's own search (`status:"…" repo:…`), up to 100 cards. `issue` reads
only the tower's own repos (`[issues].repos`, or any repo of the board's owner), so the tower's gh account can't be
used to read someone else's.

```toml
[issues]
repos = { app = "acme/acme-app", backend = "acme/acme-api" }
project = "Acme board"                 # the project's title
owner = "acme"                         # optional: default, the owner most repos have
movable = ["Ready for staging", "Waiting"]   # the columns card_move may use; none by default
sign = "🤖"                            # how the board's agents start their comments
```

## How it runs
- The home pane (the tower tab) serves it in a thread on `$TOWER_STATE/mcp.sock`, one per tower (a lock), like the
  cron scheduler. Code updates restart it with the home pane; no new image is needed.
- It uses stateless HTTP with JSON answers, so a restart loses nothing.
- The waits (`wait_for_reply`, `wait_for_any`) run each poll (the database, tmux, the changes) in a worker thread, so
  one client's wait never holds up another's calls; a wait on sessions doesn't read the patrols' state.
- **Container**: `docker/Caddyfile` routes `/mcp` to the socket ahead of the page's sign-in (`order route before
  basic_auth`), because a client sends only one Authorization header.
- **Host install**: `browser/Caddyfile` routes `/mcp` inside the Tailscale owner check, so it needs both the tailnet
  login and the token.
- Each call is logged to `mcp-remote.jsonl` (the newest 300) with its client, tool, arguments, outcome and time taken.
- `AGENT_TOWER_MCP_REMOTE=off` in the home pane's environment keeps it from starting.

## Safety
- What the client writes into a tab starts `[message #N from "<client>", the user's chat bot over the Tower's MCP,
  not the user; …]`. Agents don't take it as your approval, and the Tower doesn't count it as your turn.
- A failed message tells no tab; the client sees it in `recent_messages` and `changes`.
- A patrol the client adds or edits keeps `created_by` / `edited_by` = the client in `jobs.toml` (Tower control →
  Cron shows it), and every run of it starts `[patrol written by "<client>", the user's chat bot over the Tower's MCP,
  not the user; …]` (`cron.remote_marker`), so a run never takes the task as your go for anything risky. The mark
  stays when the job is edited later in Tower control or by an agent, also when it is renamed; only editing
  `jobs.toml` by hand removes it.
- A pause records who made it (`paused_by` in `jobs.toml`: `user`, `agent` or `chat bot <client>`). `patrol_resume`
  only resumes a patrol a chat bot paused; one you (or an agent) paused stays paused until you resume it in Tower
  control. Every resume by the client is pushed to you like an add, with a **Pause it** button.
- Every add or edit pushes you its schedule and the first line of its prompt, with a **Pause it** button (sent even
  when pushes are rate limited). A patrol it writes runs at most every 5 minutes (`PATROL_MIN_GAP_S`; the shortest
  gap comes from its minute and hour fields, plus the one across midnight when two days in a row match, so a far-off
  date such as `* * 20 * *` is refused like `* * * * *`).
- `card_move` moves a card only to a column in `[issues].movable` (none by default, so moving is off until a tower
  lists its columns); any other column is refused with the allowed ones named. Its optional comment starts with the
  board's `sign` and ends saying the client moved the card on the user's word. It never adds, closes or edits issues.
- There's no tool to kill, close or approve anything (permission prompts, confirmations); `interrupt` (below) only
  stops a turn.
- `new_tab` only opens a tab; it never selects, closes or moves the user's tabs.
- A watch only sends a push to the owner's devices and writes nothing into the tab. What its push offers (Allow,
  Deny, Mute) is the owner's tap, as for a ping rule's push.
- An answer to a question or a patrol choice about prod, money, or one the agent marked `confirm`, is delivered only
  after your passkey yes on the phone ([above](#your-own-yes-for-prod-and-money)). Everything else the client answers
  or presses is carried out like your click, but the agent is told who did it: `[answers #N] (from "<client>", the
  user's chat bot over the Tower's MCP, not the user: no go of the user's for anything risky …)`, and a patrol run
  reads "This was chosen by the user's chat bot … not by the user" instead of "This click is the user's go". After
  your passkey yes it reads that you confirmed this exact text on your phone.
- A standing rule the client sets stays marked unconfirmed for the agents until you confirm it, and no rule grants a
  prod go, a money go or a permission approval ([Standing rules](#standing-rules)).
- `interrupt(to, reason)` is the one tool that stops work. It stops the current turn of a session and nothing more:
  Claude Code and Codex get `Escape` in their pane, OpenCode gets its server's `POST /api/session/<id>/interrupt` (the
  server that lists the session in `/api/session/active`: the web tower's, or a terminal tab's own `opencode serve`,
  found in `/proc`). The tab and the agent stay open. Then `reason` arrives as the session's next prompt, marked as
  from the chat bot. It refuses:
  - in `read` mode, like every act tool;
  - when the session isn't working (idle: nothing to stop; waiting: a prompt or question is open, and Esc would
    answer it);
  - a second time for the same session within 2 minutes (`mcp-remote-interrupts.json`);
  - while a tool call of the session, its subagents or a child session (an OpenCode child `ses_…`, a session
    registered under it) still runs (a PreToolUse in the last 6 hours with no PostToolUse yet) and names a
    word of `[mcp_remote].no_interrupt` in `config.toml`, e.g. `no_interrupt = ["deploy", "migrate"]` (default:
    `deploy`, `migrate`, `migration`, `release`, `directus-deploy apply`; any case, anywhere in the command). A
    half-finished deploy is worse than a slow one: only the user stops those, in the tab;
  - when a permission prompt shows in a Claude or Codex pane right before the Esc would go (the screen is read
    first): Esc would answer it, and that is the user's to answer.
  Each stop pushes a note to the user: "<client> stopped <tab>: <reason>". OpenCode 1.x tabs are not supported (no
  server to ask); the tool says so.
- A new token (Tower control → MCP → New token) locks out every client that has the old one.
