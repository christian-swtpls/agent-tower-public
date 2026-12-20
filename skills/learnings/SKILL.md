---
name: learnings
description: Wrap up a session that is about to be closed - review it, propose what is worth keeping (memory or the repo's guide), let the user pick in one question set, save the chosen ones, and stop. Use when the user says /learnings, "what did you learn", "close with learnings", or the tab menu's "Close with learnings" types it. Agent Tower closes the tab once the turn ends and no question is open.
---

# /learnings

The session is about to be closed. Keep only what a future session would otherwise get wrong. The tower closes the tab
when your turn is over and no question is open, so everything below ends in a turn end, never in waiting.

## 1. Review

Go through the whole session: corrections the user gave, preferences, facts learned the hard way (a trap, a wrong
assumption, a command that works), decisions and their reason, threads left open.

Drop what the repo or git history already records, what is in the code, and what is only about this one task. Never
keep secrets, tokens or personal data.

## 2. Propose, max 6

One line each, with where it goes:

- **memory**: the memory dir named in your system prompt, one fact per file plus one index line in `MEMORY.md`, in the
  format the memory rules there give. For preferences, corrections, standing decisions.
- **repo guide**: the CLAUDE.md or HANDOVER.md of the repo you worked in. For facts about that repo, and open threads
  the next session must pick up.
- **nowhere**: say it only if it is a close call.

Nothing worth keeping? Say so in one line and end the turn. No question.

## 3. Ask, once

Send all candidates as ONE question set with `ask_user` (see the `questions` skill; `AskUserQuestion` if there is no
tower tab): a single `multi: true` question titled "Learnings", one option per candidate (label = the learning,
detail = where it goes), the ones you would defend marked `recommended`. Add one option "Commit and push the guide
changes" only if a repo guide is among the candidates. Then **end your turn**: `ask_user` returns at once and the
answers arrive as the next message. The tab stays open while the question is open.

## 4. Save

On `[answers #N]`, write only the chosen ones (`agent-tower questions show N` if the answers were too long to type).
Skipped or not answered means not saved. Never commit or push unless "Commit and push" was chosen; otherwise leave the
guide edits uncommitted in the working tree.

Then one line: what was saved where. End the turn. Do not start other work: the tab closes right after.
