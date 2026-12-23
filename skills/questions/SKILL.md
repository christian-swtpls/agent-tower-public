---
name: questions
description: Send the user every open decision of this session as one clickable list beside the terminal (Agent Tower's ask_user tool; AskUserQuestion when there is no tower tab), and act on the answers that come back. Use when the user says /questions or /questionnaire, "what do you need from me", "ask me your questions", "ask me everything", "give me the open decisions", "any open questions?", when a message starts with [questions button] or [answers #N], or when a turn would end with two or more decisions for them.
---

# /questions

The user wants to decide fast: one list, every open question in it, each one answerable without scrolling back. They
answer by clicking in a panel beside this session, and the answers are typed into the session as their next message.
`ask_user` returns at once: it does not wait for them.

## 1. Collect

Go through the whole session, not just the last message. Take every decision that is the user's to make and still open:

- questions you asked in a message that they never answered, choices you parked as "your call"
- things you settled by assumption that they might see differently: say in `why` what you assumed
- choices coming up that will block you, and approvals you need before something hard to undo (prod, money, deletes)
- your own work that waits on them: issues or PRs you left waiting for their go, review or look
- a scope in the args (`/questions board`, an issue number, a repo): also the waiting items there, asking only what
  their comments leave open

## 2. Check that each one is still open

Before asking, look at the live state: the issue's latest comments, the PR, the branch, the board. Other sessions and
the user decide things meanwhile. Drop what is already settled and say so in one line afterwards ("#1941 already
decided: OK, 13:20"). Never ask a stale question.

Also drop what you can look up or verify yourself and what has an obvious default: do it and say so. If a question
needs more than a few sentences of context, it is research, not a decision: do the research first. Nothing left? Say so
in one line and don't open an empty list.

## 3. Ask

```
ask_user(questions=[
  {"title": "Deploy window", "question": "When should the new image go out?",
   "why": "A deploy restarts the sync once. The nightly run is at 02:00 UTC.",
   "options": [{"label": "Today, after a dry run", "detail": "Someone is around if it fails", "recommended": true},
               {"label": "After the nightly run", "detail": "One more night on the old image"}]},
  {"title": "Alert", "question": "Who should the new alert go to?"}])
```

- Most blocking question first. Usually 2 to 6; 20 is the limit.
- Each question stands on its own: the user may read it without your last message. Name the thing (issue or PR number
  plus plain words), give the one or two facts that matter in `why`, in plain words, no names you made up. Say **prod**
  or **money** explicitly when it is one.
- `title`: 1 to 3 words. It labels the answer that comes back.
- `options`: short, different from each other, each with its consequence in `detail` (what you'll do next, what
  changes). `multi: true` if several can apply. Without options it is a text question.
- Recommend an option only if you would defend it. "Accept recommended" takes all of them with one click, so never
  recommend something destructive, costly or on prod without saying so in its label.
- No "Other", "Skip", "More context" or "You decide" options: the panel has them. "Not now" only when parking is a real choice.

More questions later: call it again, they are added to the open list. The user answered in the chat instead: call it
with `replace=true` and only what is still open (`[]` closes the panel).

Without the MCP tool: the same list as JSON, `agent-tower questions ask <<'JSON' … JSON` (`--session <key>` from Codex).
If it answers `ok: false` because there is no tab (or there is no tower at all), use **AskUserQuestion** instead: at
most 4 questions a call, the most blocking first, more in later rounds; `header` ≤12 chars, 2–4 options with your
recommendation first, marked "(Recommended)".

Then go on with work that doesn't depend on the answers, or end your turn. Don't repeat the questions in your reply.

## 4. Act on the answers

`[answers #12] 1. Deploy window: Today, after a dry run · 2. Alert: you decide` is the user speaking.

- **A choice, with `+ text` after it:** the text is their note on it and wins where the two differ.
- **you decide:** choose, and say in one line what you chose.
- **more context please** (maybe `: what is unclear`): not an answer yet. Ask that question again with `ask_user`,
  with a fuller `why` (what it is about, what each option leads to, what you would do and why) and option `detail`s
  that answer what was unclear. Don't act on it meanwhile.
- **skipped** or **not answered:** not a yes. Don't do what needed it; go on without it, and don't ask again unless it blocks you.
- The message says to read them with `agent-tower questions show 12`: run that first, the answers were too long to type.
- A go for something hard to undo (prod, money, deleting) counts only if the chosen option named it. Everything else
  still follows the project's usual rules.
- Write each decision where the work lives (an issue or PR comment), quoting only what the user actually chose; never
  turn free text into more than it says.
- Answers that raise new questions go into the next list, not into prose. End with a short list: decided → what you
  did; still open → why.
