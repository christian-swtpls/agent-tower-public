---
name: interactive-cmd
description: DEFAULT for any command the user should see, type into or run themselves. Opens (or reuses) an "IDE" shell pane next to Claude in the current tmux window (on an OpenCode 2 page: OpenCode's own terminal beside the chat), stages the command there, and reads the result back. Use without being asked, and suggest it, whenever a command is interactive (prompts, passwords, MFA, y/N, `ssh`, `psql`, REPLs, `npm init`, `git rebase`), long-running or worth watching (dev servers, `tail -f`, deploys, builds, test watchers), needs the user's own creds (production, payment or secret-bearing commands), or when the user says "run it next to me", "open a shell", "give me a terminal", "let me run it", "IDE pane", "interactive". For panes the user opened themselves elsewhere, read them with `tmux capture-pane`.
---

Claude already runs inside tmux. Instead of asking the user to copy a command, open a shell pane beside
Claude (the "IDE pane"), put the command there, and let the user press Enter, or run it yourself when
that is safe. You read the output back from the pane. One IDE pane per Claude, reused for every command.

## When to use it, without being asked

Use the IDE pane instead of your own Bash tool when the command:

- **waits for input**: password, passphrase, MFA, a y/N confirm, a browser code, an editor, a REPL;
- **must run under the user's creds**: production or payment writes, anything reading a production secret.
  Stage it and never press Enter yourself;
- **runs a long time or should stay visible**: dev server, `tail -f`, log follow, deploy, build, watcher;
- is something the user said they want to run or watch themselves.

Keep using your own Bash tool for quick, non-interactive, read-only commands. When the IDE pane would
help but the user didn't ask, say so in one line ("I'll stage this in a pane next to you") and do it.

## OpenCode 2 page: OpenCode's own terminal instead of a pane

When you run in OpenCode 2 and have the `rune` server's tools (`open_terminal`), the user looks at OpenCode's web
page, and a tmux pane beside you stays hidden behind it. Use OpenCode's terminal beside the chat instead. The rest of
this skill applies as written (when to stage, markers, never type secrets); only the commands change:

| tmux pane | OpenCode 2 page |
|---|---|
| `ide-pane.sh` (open or reuse) | the `rune` server's `open_terminal` tool (reuses the open terminal; `newTab: true` for another) |
| `tmux send-keys -l "$CMD"` | `oc-term.mjs stage "$CMD"` |
| `send-keys "$CMD"` + `Enter` | `oc-term.mjs run "$CMD"` |
| `send-keys -l y` + `Enter`, `send-keys C-c` | `oc-term.mjs key y` then `oc-term.mjs key Enter`; `oc-term.mjs key C-c` |
| `capture-pane … \| tail -40` | `oc-term.mjs read [lines]` (wrapped rows joined) |
| the `until … grep -qx MARKER` watcher | `oc-term.mjs wait TOWER_IDE_STEP_1_DONE [seconds]`, in the background; it prints `WOKE`, or exits 3 when the terminal is gone |
| `#{pane_current_command}` check | built in: `stage` and `run` refuse (exit 5) unless a shell is in front |

`oc-term.mjs` is `~/.claude/skills/interactive-cmd/scripts/oc-term.mjs`. It finds the session's own server by itself.
Exit 3 means the session has no terminal yet: call `open_terminal` first. Exit 2 means you are not in OpenCode 2: use
the tmux pane. `oc-term.mjs status` shows which terminal it uses and what runs in it.

- Typing takes control of the terminal from the page for a moment; the user's next keystroke there is theirs again.
  Tell them the command is ready in the terminal beside the chat (Ctrl+\` shows or hides it).
- `stage` and `run` start a watcher that marks the tab "needs input" and pushes to the phone while a staged command
  or a question waits, like `ide-watch.sh` (no push: `OC_TERM_PUSH=0`).
- Multi-line text is refused, as in the tmux pane: join with `;` or `&&`, or stage `bash /path/to/script.sh`.
- The page shows the terminal only while it is on screen. When the user switched the tab to its terminal
  (`Show terminal`), the `rune` tools go away: use the tmux pane then.

## Open or reuse the pane

```bash
P=$(~/.claude/skills/interactive-cmd/scripts/ide-pane.sh [dir]) && [ -n "$P" ] || exit 1   # e.g. %171
```

Keep the `&& [ -n "$P" ] || exit 1` guard in every snippet. With an empty `$P`, `tmux send-keys -t ""` targets
the current pane, which is Claude's own.

- If this Claude has no IDE pane yet, the script splits the current window side by side (45% wide), starts
  the shell in `dir` (default: the current directory) and keeps focus on Claude. Otherwise it returns the
  pane it opened before.
- The script tags the pane with `@tower_ide=<Claude's pane id>`, so each Claude finds only its own pane. Call
  the script again before each use instead of remembering the id; it is cheap and handles a pane the user
  closed.
- Exit 2 means you are not in tmux, tmux is older than 3.1, or the arguments are wrong (the message says
  which). Tell the user, and ask them to run the command themselves.
- `ide-pane.sh --find` prints the pane id without opening one. `ide-pane.sh --close` kills the pane; use it
  only when the user asks.

## Stage a command (default): the user presses Enter

Write the exact command line to a scratch file with the Write tool, as **one line**, then send it literally:

```bash
P=$(~/.claude/skills/interactive-cmd/scripts/ide-pane.sh) && [ -n "$P" ] || exit 1
CMD=$(cat /path/to/scratch/cmd.txt)
case "$CMD" in *$'\n'*|*$'\r'*) echo "multi-line command: join it with ; or && first"; exit 1;; esac
tmux send-keys -t "$P" -l "$CMD"   # -l = literal, no Enter
```

The newline check is load-bearing. A newline inside the text reaches the shell as Enter, so every line
except the last would run at once without the user. Join the steps with `;` or `&&`. For a heredoc or a
long script, write a script file and stage `bash /path/to/script.sh`.

`-l` keeps quotes, `$VARS` and `'\''` verbatim, so they expand only when the user presses Enter. Without
`-l`, tmux would read words like `Enter` or `Space` as keys. Tell the user it is staged in the pane on the
right.

Stage production, payment and secret commands every time. Never press Enter on them yourself.

**The user gets a push by itself, and the tab shows "needs input" until the wait is over.** `ide-pane.sh` starts
`ide-watch.sh` for the pane, which marks the tab at once (`@needs_you`) and pushes to their phone when
a command sits there without Enter for a few seconds, or a running program asks something (y/N, password, a sign-in),
with reminders after 5 and 15 min. Don't send your own `notify_user` for the same thing. Always get the pane through
`ide-pane.sh` right before staging, so the watcher runs. No push: `TOWER_IDE_PUSH=0` (the tab is still marked).

**Check that the pane is at a prompt before you stage**: `tmux display -p -t "$P" '#{pane_current_command}'` must say
`bash`, `zsh` or `fish`. If it says `tail` or anything else, your text goes into that program and the user's Enter does
nothing. End it first if you started it, else ask the user.

## Run it yourself (safe commands, or when the user asked)

```bash
P=$(~/.claude/skills/interactive-cmd/scripts/ide-pane.sh) && [ -n "$P" ] || exit 1
tmux send-keys -t "$P" -l "$CMD"; tmux send-keys -t "$P" Enter
```

## Sign-ins: shown where the user is, closed after success

```bash
~/.claude/skills/interactive-cmd/scripts/login-pane.sh [--panel] <sign-in command>   # with run_in_background: true
```

- `--panel`, for a command that draws its sign-in with `agent-tower qr --hold` (add `--paste` there when it reads a
  code the user pastes back): in the browser terminal the sign-in becomes an HTML panel beside this Claude's tab (QR
  code, code with Copy, links, paste field, Cancel), and the command runs out of sight in the tmux session `_signins`.
  A failure's last lines come back on stderr. Off: `TOWER_LOGIN_HTML=0`.
- Google Cloud: `~/.claude/skills/interactive-cmd/scripts/gcloud-login.sh`, run directly (it opens its own panel
  when it has no terminal). It signs in the gcloud CLI and ADC together, only if needed: in the 🌐 Chrome tab (account
  preselected, the user clicks Allow) and, at the same time, through a QR code in the panel for any device, with the
  code pasted back into its field. `--check` only checks (exit 0 fine, 1 sign-in needed, 2 expires within the hour),
  `--force` signs in anyway, `--reauth-hours N` when the organisation's Workspace makes Google ask again every N h
  ("Google Cloud session control"), `--account EMAIL` to preselect an account gcloud doesn't know yet. A team wrapper
  sets its window and name: `TOWER_GCLOUD_LOGIN_NAME=<wrapper> exec gcloud-login.sh --reauth-hours 16 "$@"`.
- AWS: `login-pane.sh --panel ~/.claude/skills/interactive-cmd/scripts/aws-login.sh --profile <name> --region
  us-east-1`. It signs in on any device and takes the code back through the panel's paste field (paste-login.sh does
  that for any command that prints a link and reads a code).
- Otherwise (or when the tower has no panel): on a big screen a side pane beside Claude (the upper part of the IDE pane
  when one is open), under 120 columns a new tab, so the QR gets the full width. It decides by the screen the user used
  last.
- It waits until the sign-in ends and exits with its exit code, which wakes you; no marker or watcher needed. Worked:
  the pane closes after 3 s. Failed: it stays open with the error. 130: the user closed it.
- Inside, `TOWER_LOGIN_PANE=1` is set: a sign-in helper that calls login-pane.sh by itself when it has no terminal
  checks it, so it doesn't open a second one.
- One command for the user to start themselves, with nothing to wait for: the `user-run` skill.

## Answer a prompt the user wants you to answer

Send only what is not a secret, such as `y` or a menu choice: `tmux send-keys -t "$P" -l "y"; tmux send-keys -t "$P" Enter`.
Never type passwords, tokens or MFA codes. Ask the user to type them in the pane.

## Get woken when it finishes (no "done?" pings)

Do this for every command that runs longer than a few seconds, staged ones too, before you end your turn: the watcher
is also what keeps your tab on "working" while the pane command runs. Without it the tab looks idle.

End the staged command with a unique marker, using `;` so the marker also fires on failure:

```bash
<the real command> ; echo TOWER_IDE_STEP_1_"DONE"
```

The quotes matter. The echoed command shows `TOWER_IDE_STEP_1_"DONE"` and only the output shows
`TOWER_IDE_STEP_1_DONE`, so the watcher can't match the command line, even when the narrow pane wraps it
right before the marker.

Then start a watcher with `run_in_background: true`. It exits when the marker appears, and that exit
re-invokes you:

```bash
until tmux capture-pane -t "$P" -p -J -S -300 | grep -qx "TOWER_IDE_STEP_1_DONE"; do
  tmux list-panes -a -F '#{pane_id}' | grep -qx "$P" || { echo PANE_GONE; break; }
  sleep 3
done; echo WOKE
```

- `-J` joins wrapped lines, so a line is one logical line, not one screen row.
- `grep -qx` matches whole lines, so the marker must be alone on its own output line.
- If the user closes the pane, the loop prints `PANE_GONE` and exits instead of polling forever. Check
  which line it printed before reading the pane.
- Check that the pane exists with `list-panes -a`, not `tmux display -t "$P"`. For a pane that is gone,
  `display` quietly falls back to the current pane and exits 0.
- Use a new marker for every step so a stale one in scrollback can't wake you.

## Read the output

```bash
tmux capture-pane -t "$P" -p -J -S -300 | grep -vE '^\s*$' | tail -40
```

The output includes the echoed command and the prompt; read what comes after them. If no new prompt line
has appeared, the command is still running. Re-read later or use the watcher.

## Long test runs

Run a long test run (pytest, jest, a live suite) where the user can watch it: in the IDE pane, never in a new tab
and never as a hidden background job writing to a file. Set `PYTHONUNBUFFERED=1` for Python:
when its output goes into a pipe (`| tee`), it is buffered, and nothing shows until the end.

## Gotchas

- **No new tabs for commands** (`tmux new-window`): the pane beside Claude is the place. The one exception is a
  phone, where the window is too narrow to split. A tab for a new Claude session is only `/delegate`, with the user's yes.
- Keep one IDE pane. Don't split again for a second command; reuse the pane, or send `C-c` first if
  something is still running there (`tmux send-keys -t "$P" C-c`) and only with the user's OK when it is
  their process.
- A full-screen program (`less`, `vim`, `htop`) breaks `capture-pane` reading. Add `| cat`, `--no-pager`
  or `PAGER=cat` when you plan to read the output.
- The pane is a fresh shell. It doesn't inherit env vars you exported in your own Bash tool calls,
  and your Bash tool doesn't see variables set in the pane.
- Don't close the pane at the end of a task. The user may still be reading it.
