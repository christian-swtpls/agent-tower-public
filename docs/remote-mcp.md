# Remote MCP: the tower from your own chat bot

`src/agent_tower/mcp_remote.py`. The agents in the tabs use `agent-tower mcp` (stdio, one per session, tools about the
calling session). This one is for a client outside the tower, such as Claude Desktop on your laptop. It is not a session,
so its tools are your view of the tower and a few of your actions.

## Contents
- [Definitions](#definitions): the terms used here.
- [Connect](#connect): where the config comes from.
- [Tools](#tools): what a client can read and do.
- [How it runs](#how-it-runs): the server, the route, the sign-in.
- [Safety](#safety): what it never does.

## Definitions
- **Client**: any MCP client that speaks Streamable HTTP, or a local-only one through `mcp-remote`.
- **Token**: `atw_…` in `~/.local/share/agent-tower/mcp-remote.json` (mode 600). It is the only sign-in for `/mcp`.
- **Mode**: `act` (default), `read` (the act tools refuse) or `off` (every request is refused, 503).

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

## Tools
| Read | Act |
|---|---|
| `sessions`, `session` (objective, task, last prompt, last reply, open questions and drafts, optional screen), `waiting_on_me`, `patrols`, `recent_messages`, `wait_for_reply` | `message` (a prompt to a tab once it is idle), `answer_questions`, `stage_draft`, `new_tab`, `notify` |

## How it runs
- The home pane (the tower tab) serves it in a thread on `$TOWER_STATE/mcp.sock`, one per tower (a lock), like the
  cron scheduler. Code updates restart it with the home pane; no new image is needed.
- It uses stateless HTTP with JSON answers, so a restart loses nothing.
- **Container**: `docker/Caddyfile` routes `/mcp` to the socket ahead of the page's sign-in (`order route before
  basic_auth`), because a client sends only one Authorization header.
- **Host install**: `browser/Caddyfile` routes `/mcp` inside the Tailscale owner check, so it needs both the tailnet
  login and the token.
- Each call is logged to `mcp-remote.jsonl` (the newest 300) with its client, tool, arguments, outcome and time taken.
- `AGENT_TOWER_MCP_REMOTE=off` in the home pane's environment keeps it from starting.

## Safety
- What the client writes into a tab starts `[message #N from "<client>", the user's chat bot over the Tower's MCP,
  not the user; …]`. Agents don't take it as your approval, and the Tower doesn't count it as your turn.
- A failed message tells no tab; the client sees it in `recent_messages`.
- There's no tool to kill, close or approve anything (permission prompts, confirmations).
- A new token (Tower control → MCP → New token) locks out every client that has the old one.
