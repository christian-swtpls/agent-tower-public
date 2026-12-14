---
name: pingme
description: Push a notification to the user's phone or browser when something they care about happens in this session - needs input, turn finished, blocked or failed, a training run ended, or any condition they describe ("when val nDCG passes 0.21", "when the PR is merged", "when the job is done"). Use when the user says /pingme, "ping me", "notify me", "let me know when", "tell me on my phone", or asks to stop being pinged.
---

# /pingme [criteria]

Agent Tower sends Web Push notifications to every device where the user turned them on (browser terminal → long-press a tab → **🔔 Turn on notifications on this device**). There are two ways to trigger them: **rules** that the Tower checks on its own from hooks, and **`notify_user`**, which you call yourself.

Use the `agent-tower` MCP tools (`ping_rules`, `notify_user`). If they are missing, use the CLI instead: `agent-tower ping on|off|list [kinds] [--delay S] [--once] [--hours H] [--note TEXT]` and `agent-tower notify "<message>"`.

## 1. Turn the criteria into rules and watches

| The user says | Do |
|---|---|
| `/pingme` with nothing after it | `ping_rules(on=["input", "done"])` |
| needs input, asks me something, permission | `input` (pushes if a prompt is still open after `delay_s`, default 30) |
| when you're done, when you finish, when you're idle | `done` (pushes if the turn ended and nobody replied within `delay_s`, default 60) |
| when you're stuck, blocked, failed | `blocked` (pushes when you report a blocker or status blocked/failed) |
| when the training run or job ends | `run` (pushes when you report `run_progress` with status finished, failed or stopped) |
| "only once", "next time" | add `once=true` |
| "for every session", "always" | add `everyone=true`, and `hours=None` only if they say "always" or "permanently" |
| "in 5 minutes if I haven't answered" | set `delay_s` (seconds) |
| `/pingme off`, "stop pinging me" | `ping_rules(off=["all"])`, or only the kinds they name. This also mutes rules set for every session, in this session only |
| `/pingme list` | `ping_rules()` |

Rules expire after 24 hours unless the user asks for longer. A note (`note=`) is added to every push of a rule. Use it for the user's own words if they are short.

**Anything the Tower can't see** (a metric threshold, a PR merged, a deploy finished, a file appearing, "when X and Y") is a **watch** that you keep yourself:
- Restate the condition as a precise check you can run, such as a command, a log line, a `gh pr view` field, or a metric from `run_progress`.
- While you work, check it whenever you would look anyway. For long waits, use the background tools you have (a Monitor or a background shell with an until-loop). Never use a tight polling loop.
- When it is met, call `notify_user(message=...)` once, with one short line that has the facts, e.g. `"M21s val_ndcg10 0.214 at epoch 7 (target 0.21)"`. Then drop the watch unless the user asked for every time.
- If you stop working on it (turn ends with nothing left running), say so. Don't pretend that a watch continues without you.

## Buttons

Chrome on Android and macOS shows up to two buttons on a notification; iPhone and Safari show none. The Tower adds
its own buttons by itself: **Allow / Deny** on a permission prompt (Allow only when the push shows the whole
command, and only while that prompt is still open), and **Mute 1h** (no pushes from this session for an hour) on
the others. You don't set these.

Your own `notify_user` can offer buttons for a **quick go/no-go the user would otherwise answer by typing**:
`notify_user(message="Arm A done: val nDCG 0.214 (target 0.21). Launch arm B?", buttons=["Launch arm B", "Stop"])`
(CLI: `agent-tower notify "..." --button "Launch arm B" --button Stop`).
- A tap comes back to you as the user's next message, once this session is idle:
  `[notification button] Launch arm B (on: "Arm A done: ...")`. Treat it exactly like the user typing those words.
- At most two labels of a few words. The message must make sense with no buttons (most devices show none), so ask
  the question in the text.
- Never offer a button for something irreversible, costly or production-facing (deleting, merging, deploying,
  spending money, writing to prod). Those need the user in the tab.

## 2. Confirm in one or two lines

Say what will ping and when, for example: "Pinging you when I need input (after 30 s) or finish a turn (after 60 s), for 24 h." If the result has `warning` (no device subscribed yet), tell the user how to turn notifications on:
- Long-press any tab in the browser terminal → **🔔 Turn on notifications on this device**. **Send a test notification** in the same menu checks it.
- On iPhone, first add the page to the Home Screen (Share → Add to Home Screen) and open it from there. The page must be https (Tailscale Serve) or localhost.

## Rules of thumb

- Push only what the user asked for. Notifications are rate-limited per session (one per kind per minute, no repeats of the same text within 10 minutes, 30 an hour overall). A skipped push comes back with a `reason`.
- Messages leave the machine encrypted end to end (Web Push), but keep them short and free of secrets anyway: tab name and one line.
- `notify_user` is not a chat channel. Don't use it for progress chatter.
