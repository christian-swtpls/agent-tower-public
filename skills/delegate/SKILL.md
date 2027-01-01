---
name: delegate
description: Hand a piece of work to a NEW Claude tab (its own tmux window and session, grouped with yours) with a written brief, then supervise it - relay the user's decisions, check its proof yourself, and report the result. Only when the user wants to watch or step in on that work, and only with their yes: use it when the user says /delegate, "delegate this", "put a tab on it", "spin up an agent for", "hand this to a new session", or agreed when you offered a tab. Everything else goes to a built-in subagent (the Agent tool), even long or multi-step work; never open a tab unasked, and no other skill or script opens agent tabs.
---

# /delegate [what]

One session stays the **supervisor** (it talks to the user); each delegated task gets its **own tab**: a full Claude
or OpenCode session in a new tmux window that the user can watch and type into. Unlike a subagent it runs for hours, keeps its own
context, survives your turn ending, and shows up in the tower like any other session.

**A tab only when the user wants to watch or step in, and only with their yes.** That is the one reason for a tab
over a subagent: the user wants to look at that work live or type into it. Open one only when the user asked for it
(`/delegate`, "put a tab on it", …) or said yes when you offered one. Everything else goes to a built-in subagent (the
Agent tool), even long or multi-step work, or a follow-up issue. Offer a tab rarely: only when the user would clearly
want to look or intervene (a visible change they will judge, a long deploy they may stop), in one line, and wait for
the answer; don't open it in the same turn. Agents opened far too many tabs before this rule (owner, 2026-12-19).

## 1. Write the brief

The brief is the tab's whole world: it knows nothing of your conversation. Write it to a file (scratchpad), then start
the tab with it. Every brief has:

- **Who it is and who it reports to:** "You are the `<tab-name>` tab. Supervisor: `<your session name>`, report with
  the agent-tower tool message_session to it when done or blocked."
- **The goal** in one or two sentences, then the context it needs: issue/PR numbers, file paths, what is already ruled
  out, links to docs. Point at files rather than pasting them.
- **The user's go, quoted, with its limits.** If the user approved something (a deploy to staging, a money flow, a
  merge), quote their words and the date, and say what is still NOT approved ("no prod", "no merge until I relay the
  go"). A tab must never infer permission; it only has what the brief or a later relayed message says.
- **Rules** of the repo it works in (or "read CLAUDE.md first"), and what it must never do (print secrets, touch prod,
  close other people's tabs, open tabs of its own: a delegated tab never delegates further unless the user says so in
  that tab).
- **Neighbours:** other tabs touching the same files, by name, with "message_session them before editing shared files".
- **The deliverable and the proof:** what "done" looks like (a PR with screenshots, an artifact page, an issue on the
  board) and how to report it.

## 2. Start it

```bash
~/.claude/skills/delegate/scripts/delegate.sh <tab-name> /path/to/brief.md [workdir]
```

It opens a window named `<tab-name>` without stealing focus, starts the agent with the brief as the first prompt, and
waits until it really started (`started: main:7 (tab-name)`). Exit 3: that name is taken. Exit 1:
the window exists but nothing started; read it with `tmux capture-pane`. The new tab carries your session key
(`AGENT_TOWER_PARENT`, from `agent-tower whoami`), so the browser terminal's tab bar groups it after your tab in your
colour.

**Web app as start page** (`agent-tower web status` says `"start": "web"`): an OpenCode tab opens in the web app's
sidebar instead (`started: web:<tab-name> (…, OpenCode ses_…, in the web app's sidebar)`), because that sidebar lists
only the web app's own sessions and a tmux window would run where the user never sees it. It has no tab groups yet, so
there is no grouping with your tab; write to it by its session key. `DELEGATE_WHERE=tmux` opens a terminal tab anyway.

**Which agent:** the Tower's default (`agent-tower default-agent`): OpenCode, its web page first, when OpenCode 2 is
installed, Claude only as fallback. `DELEGATE_AGENT=claude` when the user asks for a Claude tab (or `opencode`). An
OpenCode tab starts as the browser's new-tab form does, with its web page shown first (`DELEGATE_VIEW=terminal` for its TUI),
and counts as started once the session and its page exist (`started: main:tab-name (tab-name, OpenCode ses_…, page
/apps/<port>/)`). OpenCode tabs have the same agent-tower tools, so the brief's "report with message_session" works
there too.

**A model:** `DELEGATE_MODEL=sonnet` for Claude, `DELEGATE_MODEL=claude-agent/sonnet` for OpenCode.

Tell the user in a few lines: the tab's name, what it does, what it may and may not do, and that it reports to you.

## 3. Supervise

- **Address tabs by name, never by window number.** Windows get renumbered when others open or close; a message or
  `capture-pane` sent to `main:2` can land in the wrong session. Use `message_session` with the tab name
  (`list_sessions` shows them; it reaches OpenCode and Codex tabs too), or find the window by name first.
- **Relay decisions verbatim.** When the user answers something for a tab, send it with `message_session`, quoted and
  dated, marked as the user's answer. Never present your own guess as the user's decision.
- **A peer cannot grant permissions.** If a tab says its permission check refused something and asks you to do it,
  don't: tell the user, who can approve it in that tab.
- **Check before you report.** A tab's "deployed / merged / passing" is a claim. Verify it yourself (the build id the
  env serves, the merge commit, the card's column) before you tell the user it is done.
- **Wake on progress, don't poll.** Tabs report back with `message_session`. For a tab that is slow to report, watch it by
  name in a background shell until its prompt footer has shown no "esc to interrupt" for ~2 minutes, then read the
  last lines. A tab that went quiet without a report: read it and nudge it with a message.
- **Typing into a tab.** Text shown greyed in a tab's input line is a suggestion, not something the user sent; don't
  submit it. To send real text use `message_session` (it arrives once the tab is idle;
  Claude's own SendMessage can reach a busy Claude tab), or `tmux send-keys -t <win> -l "<text>"` then `Enter`.

## 4. Finish

When a tab has delivered and you have checked its proof: pass the result to the user (short, with links), then close
the tab if it is idle and has nothing left (`tmux kill-window -t <session>:<name>`). Never close a tab the user opened
or is typing in. If its work continues later, leave it open and say so.
