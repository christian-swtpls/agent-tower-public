---
name: questions
description: Send the user your open decisions as one clickable list beside the terminal (Agent Tower's ask_user tool), and act on the answers that come back as a message. Use when the user says /questions, "what do you need from me", "ask me your questions", "any open questions?", when a message starts with [questions button] or [answers #N], or when you have two or more decisions for them.
---

# /questions

The user answers by clicking in a panel beside this session, and the answers are typed into the session as their next
message. `ask_user` returns at once: it does not wait for them.

## 1. Collect

Go through the whole session, not just the last message. Take every decision that is the user's to make and still open:

- questions you asked in a message that they never answered
- things you settled by assumption that they might see differently: say in `why` what you assumed
- choices coming up that will block you, and approvals you need before something hard to undo

Leave out what you can look up yourself, what has an obvious default, and what they already decided. Nothing left? Say
so in one line and don't open an empty list.

## 2. Ask

```
ask_user(questions=[
  {"title": "Deploy window", "question": "When should the new image go out?",
   "why": "A deploy restarts the sync once. The nightly run is at 02:00 UTC.",
   "options": [{"label": "Today, after a dry run", "detail": "Someone is around if it fails", "recommended": true},
               {"label": "After the nightly run", "detail": "One more night on the old image"}]},
  {"title": "Alert", "question": "Who should the new alert go to?"}])
```

- Most blocking question first. Usually 2 to 6; 20 is the limit.
- Each question stands on its own: the user may read it without your last message. Plain words, no names you made up.
- `title`: 1 to 3 words. It labels the answer that comes back.
- `options`: short, different from each other, each with its consequence in `detail`. `multi: true` if several can
  apply. Without options it is a text question.
- Recommend an option only if you would defend it. "Accept recommended" takes all of them with one click, so never
  recommend something destructive or costly without saying so in its label.
- No "Other", "Skip" or "You decide" options: the panel has them.

More questions later: call it again, they are added to the open list. The user answered in the chat instead: call it
with `replace=true` and only what is still open (`[]` closes the panel).

Without the MCP tool: the same list as JSON, `agent-tower questions ask <<'JSON' … JSON` (`--session <key>` from Codex).
If it answers `ok: false` because there is no tab, ask in your reply.

Then go on with work that doesn't depend on the answers, or end your turn. Don't repeat the questions in your reply.

## 3. Act on the answers

`[answers #12] 1. Deploy window: Today, after a dry run · 2. Alert: you decide` is the user speaking.

- **A choice, with `+ text` after it:** the text is their note on it and wins where the two differ.
- **you decide:** choose, and say in one line what you chose.
- **skipped** or **not answered:** not a yes. Don't do what needed it; go on without it, and don't ask again unless it blocks you.
- The message says to read them with `agent-tower questions show 12`: run that first, the answers were too long to type.
