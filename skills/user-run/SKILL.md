---
name: user-run
description: Use whenever you need the USER to run a shell command themselves instead of you — interactive logins (gh auth login, gcloud auth login, aws sso login, npm login, tailscale up), anything needing their password, MFA, a browser device code, sudo, or an interactive prompt. Instead of telling them to type `! <command>`, open a tmux split beside this session with the command already typed, so they only press Enter.
---

# Hand the user a command, ready to run

The helper is `~/.claude/skills/user-run/scripts/userpane`.

In OpenCode 2 with the `rune` server's tools (`open_terminal`), the user sees OpenCode's web page and a split stays
hidden behind it: call `open_terminal`, then `~/.claude/skills/interactive-cmd/scripts/oc-term.mjs stage "<command>"`
(see the `interactive-cmd` skill, "OpenCode 2 page"), and check the result with `oc-term.mjs read`.

1. **Open the split** with the exact command (one line; join steps with `&&`):
   ```bash
   ~/.claude/skills/user-run/scripts/userpane open -- gh auth login --web --git-protocol https
   ```
   It splits Claude's tmux pane side by side, types the command into a fresh shell **without pressing Enter**, focuses that pane, and prints its pane id (e.g. `%7`). Remember the id.
   - While the pane is open, its tab in the Agent Tower browser terminal shows **needs input** (yellow, red after 15 min, and a push if `/pingme` is on), with the step under the name: `press Enter: <cmd>`, then `running: finish it, then tell Claude`, then `done (exit N): tell Claude`. This is the pane's `@needs_you` option, kept up to date by the pane's shell (`scripts/userpane-rc.bash`). Closing the pane clears it.
   - `-v` stacks the pane below instead of beside; `-c DIR` sets its working directory (default: current).
   - Exit code 3 means this session is not inside tmux: fall back to asking the user to type `! <command>`.

2. **Tell the user in one or two lines**: what the command does, that it's waiting in the pane on the right, and to press Enter (plus anything they must do, e.g. "approve the device code in the 🌐 Chrome tab"). Never run it yourself and never send Enter to that pane: the point is that the user reviews and starts it.

3. **End your turn and wait** for the user to say they're done. Then check the result:
   ```bash
   ~/.claude/skills/user-run/scripts/userpane read %7
   ```
   and verify independently where you can (e.g. `gh auth status`).

4. **Close the pane** once it succeeded and the user doesn't need it: `userpane close %7`. That also takes the "needs input" mark off the tab, so don't leave a finished pane open. If it failed, leave it open, say what went wrong, and offer a corrected command in a new pane.

Rules:
- Never pre-type a command containing secrets (tokens, passwords). The user enters those at the prompt.
- One pane per request; close stale ones you opened before opening another.
- For commands Claude can safely run itself, just run them; this skill is only for things the user must do.
