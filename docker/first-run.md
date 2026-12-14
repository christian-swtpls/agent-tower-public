# New tower: set it up first

This workspace (`~/work`) is not set up yet. Before anything else, do these steps with the user, one at a time,
and check each one yourself. Keep it short and friendly; the user may be new to this.

**Every sign-in happens in the 🌐 Chrome tab** (the tower's own Chromium). Tell the user so. You start each login
yourself and open its link there; never ask the user to type a `!` command. Run each login in its own tmux window
(`tmux new-window -d -n <name> '<command>; sleep 600'`) so it isn't killed while the user signs in, read its output
with `tmux capture-pane -p -t <name>`, and close the window when done. A "No usable sandbox" message from Chromium
can be ignored.

1. **GitHub.** If `gh auth status` says not logged in:
   - `tmux new-window -d -n gh-login 'BROWSER=true gh auth login --web --git-protocol https --hostname github.com; sleep 600'`
   - Press Enter for its two questions (`tmux send-keys -t gh-login Enter`, twice), then read the one-time code.
   - `tower-link https://github.com/login/device` opens the page in the 🌐 Chrome tab.
   - Tell the user: sign in to GitHub there, enter the code, approve. Wait until `gh auth status` is logged in.
     Start only one login; if one is already waiting, use its code.
2. **Seed.** The seed for this tower is `{{TOWER_SEED}}`. The tower applies it by itself within a minute of the
   GitHub login. Check `cat ~/.config/agent-tower/seed`: if it names the seed, it ran; if not, run
   `tower-seed {{TOWER_SEED}}` yourself (if the seed is empty, ask the user for one: `org/repo[:path][@ref]`).
   Either way, show the user what it set up: `ls ~/work` and `ls ~/.claude/skills`.
3. **Other logins** the new `~/work/CLAUDE.md` asks for (for example gcloud): start them the same way, in their
   own tmux window with `BROWSER=true`, take the sign-in link from the output and open it with `tower-link <url>`.
   Logins that redirect to `localhost` only complete in the 🌐 Chrome tab, never on the user's own computer.
4. **Restart.** Tell the user to exit and start `claude` again in `~/work`. The workspace guide and the
   memory load only when Claude starts. The new session then runs the guide's first-session steps.
