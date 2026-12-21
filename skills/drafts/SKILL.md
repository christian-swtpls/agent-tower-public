---
name: drafts
description: Put every message you draft for the user (Slack replies, DMs, channel posts, nudges) in the drafts panel beside this session (Agent Tower's draft_message tool), where they copy it or press Stage or Shorter; stage it with your Slack draft tool when a message starting [stage draft #N] arrives, and rewrite it shorter when [shorten draft #N] arrives. Use whenever you draft, rewrite or stage a message for the user to send, when they say "draft", "stage it", "shorter", "give me the text", or when a message starts with [stage draft #N] or [shorten draft #N].
---

# Message drafts

The user sends the messages you draft for them, and copying them out of the terminal is slow (worse on a phone). So a
draft goes into a panel beside this session: title, who it is for, a preview as Slack shows it (emoji for
`:shortcodes:`, *bold*, _italic_, links), the text to edit, and **Copy**, **Shorter**, **Done** and **Stage**. `draft_message` returns at once; the user acts when they get to it.

Slack's draft tool keeps only one unsent draft per conversation, so staging often fails while an older draft sits in
"Drafts & Sent". The panel shows that failure, and the text stays there to copy.

## 1. Put the draft in the panel

Always, for every message you draft for the user. Write it first in the style the message needs (Christian's Slack
messages: the `slack-style` skill).

```
draft_message(drafts=[
  {"title": "Reply to Jason", "to": "DM Jason Bryant", "text": "sounds good - ship it tomorrow",
   "slack_channel_id": "D0123ABCD"},
  {"title": "Rollout note", "to": "#prod-ai thread", "text": "rolled out… seqrec at 100% - no alarms so far",
   "note": "The numbers are from the 14:00 dashboard", "slack_channel_id": "C0123ABCD", "thread_ts": "1734567890.123456"}])
```

- `text` is the message in Slack's own marks, as the user would type it: `*bold*`, `_italic_`, `~strike~`,
  `<https://…|label>`, `<@U…>` mentions. The panel previews and copies it that way. A burst of several messages is
  several drafts, newest-first order in the list (the first one given shows on top).
- `to` names the target in words; add `slack_channel_id` and `thread_ts` when you know them, so Stage needs no lookup.
- `note`: one line the user should know before sending (what you assumed, what to check). Not the message.
- Rewriting one ("shorter", "less formal"): call it again with that draft's `id` (from the first result) and the new text.
  `replace=true` puts the other open drafts away; `drafts=[]` with `replace=true` withdraws them all.
- The user closed the panel and wants it back ("open again"): `draft_message(drafts=[], open=true)`, or
  `agent-tower drafts open`. It opens in their tab without changing a draft.
- `agent-tower drafts show N --json` gives `target` and `channel_id`; `draft_message` takes those names as well as
  `to` and `slack_channel_id`, so a draft read back can be sent again as it is.
- In your reply, say in one line that the draft is in the panel. You may still show a short text in the chat.
- `ok: false` with "no tab": there is no browser terminal for this session; put the draft in your reply instead.

Without the MCP tool: the same list as JSON, `agent-tower drafts add <<'JSON' … JSON` (`--session <key>` from Codex).

## 2. Stage when asked

`[stage draft #12] to DM Jason Bryant: <text>` is the user pressing Stage, with the text as they edited it. A long or
multi-line text comes as a pointer instead: run `agent-tower drafts show 12` and take everything under its last header
line, exactly.

1. Call your Slack draft tool (`slack_send_message_draft`) with exactly that text and the draft's channel (and
   `thread_ts`). Don't rewrite it: the user's edits win, and Stage already turned it into the standard markdown that
   tool reads (`**bold**`, `_italic_`, `~~strike~~`, `[label](url)`). **Never send.**
2. Report the outcome with `draft_result`, every time:
   - `draft_result(id=12, staged=true, link="https://…slack.com/…")` (the link if the tool gave one)
   - `draft_result(id=12, staged=false, reason="an older draft exists in this DM: delete it in Slack's Drafts & Sent, then Stage again")`
     Say what the user can do about it, in their words, not the API error.
3. If you staged a draft on your own (the user said "stage it" in the chat), report it with `draft_result` too, so the
   panel shows it.
   Then convert it yourself first: `*bold*` → `**bold**`, `~strike~` → `~~strike~~`, `<url|label>` → `[label](url)`
   (the tool reads `*x*` as italic).

Without the MCP tool: `agent-tower drafts result 12 --staged --link URL` or `--failed --reason TEXT`.

## 3. Shorter

`[shorten draft #12] to DM Jason Bryant: <text>` is the user pressing Shorter (a long text comes as the same
`agent-tower drafts show 12` pointer). Rewrite that text shorter in the user's style (`slack-style` for Christian's
Slack messages): keep the facts, the target, and an AI disclosure line if the text has one. Then call
`draft_message(drafts=[{"id": 12, "title": …, "to": …, "text": "<shorter text>", …}])` with the same id and target.
The panel shows the new text and the draft is a draft again. **Don't stage it.** If you can't shorten it, report
`draft_result(id=12, staged=false, reason="…")`.
