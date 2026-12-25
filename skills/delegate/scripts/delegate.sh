#!/usr/bin/env bash
# Start a new Claude or OpenCode tab (tmux window) that works on a brief, and check that it started.
# Usage: delegate.sh <tab-name> <brief-file> [workdir]
#   tab-name   2-5 words joined by dashes, e.g. selfie-gap-analysis (also the name others write to with message_session)
#   brief-file the full brief (goal, limits, deliverable, report-back); read by the new session as its first prompt
#   workdir    where the new session starts (default: the current directory)
# Env: DELEGATE_AGENT (opencode: OpenCode 2 with its web page, as the new-tab form opens it, or claude; default: the
#      Tower's default agent, `agent-tower default-agent`: opencode when OpenCode 2 is installed, else claude),
#      DELEGATE_VIEW (opencode only: web, the default, shows the page; terminal shows its TUI first),
#      DELEGATE_MODEL (optional, e.g. sonnet, or claude-agent/sonnet for opencode),
#      DELEGATE_SESSION (tmux session, default: the current one), DELEGATE_CMD (claude only, default: claude),
#      DELEGATE_PARENT (the supervisor's tower session key, default: `agent-tower whoami`; the browser bar groups
#      the new tab with its supervisor's tab by it, through AGENT_TOWER_PARENT in the new tab's environment)
# Only with the user's yes (SKILL.md). Each tab is logged in ~/.local/state/agent-tower/delegations.tsv.
set -euo pipefail
name=${1:?tab name}; brief=${2:?brief file}; dir=${3:-$PWD}
[ -s "$brief" ] || { echo "brief file is empty or missing: $brief" >&2; exit 2; }
case "$name" in *[!a-z0-9-]*|'') echo "tab name: lowercase letters, digits and dashes only" >&2; exit 2;; esac
[ -n "${TMUX:-}" ] || [ -n "${DELEGATE_SESSION:-}" ] || { echo "not in tmux and DELEGATE_SESSION unset" >&2; exit 2; }
sess=${DELEGATE_SESSION:-$(tmux display -p '#S')}
cmd=${DELEGATE_CMD:-claude}
agent=${DELEGATE_AGENT:-$(agent-tower default-agent 2>/dev/null || echo claude)}
[ "$agent" = codex ] && agent=claude   # no Codex tabs here yet
model=${DELEGATE_MODEL:-}
case "$agent" in claude|opencode) ;; *) echo "DELEGATE_AGENT: claude or opencode" >&2; exit 2;; esac
case "${DELEGATE_VIEW:-web}" in web|terminal) ;; *) echo "DELEGATE_VIEW: web or terminal" >&2; exit 2;; esac
if tmux list-windows -t "$sess" -F '#{window_name}' | grep -qx "$name"; then
  echo "a window named $name already exists in $sess: pick another name or message that session" >&2; exit 3
fi
brief=$(readlink -f "$brief")
parent=${DELEGATE_PARENT:-$(agent-tower whoami 2>/dev/null || true)}
env_args=()
[ -n "$parent" ] && env_args=(-e "AGENT_TOWER_PARENT=$parent")
# -d keeps focus where it is; the window outlives the session (exec bash) so its output stays readable.
# The brief goes in as one argument from the file, so newlines and quotes never meet a shell's line editor.
if [ "$agent" = opencode ]; then
  # As the browser's new-tab form starts it (window_bar.opencode_command): the title names the session, the prompt is
  # attached with = (a brief starting with "-" would otherwise be read as flags), web shows the page first.
  web=; [ "${DELEGATE_VIEW:-web}" = web ] && web="AGENT_TOWER_OPENCODE_VIEW=web "
  line="AGENT_TOWER_TITLE=$name ${web}agent-tower opencode${model:+ --model $(printf %q "$model")} --prompt=\"\$(cat $(printf %q "$brief"))\""
else
  line="$cmd${model:+ --model $(printf %q "$model")} -n $name \"\$(cat $(printf %q "$brief"))\""
fi
tmux new-window -d "${env_args[@]}" -t "$sess" -n "$name" -c "$dir" "bash -lc $(printf %q "$line; exec bash")"
# One line per tab in a log, so the user can see who opened which tab and when.
log="${XDG_STATE_HOME:-$HOME/.local/state}/agent-tower/delegations.tsv"
mkdir -p "$(dirname "$log")" && printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "${parent:--}" "$sess" "$name" "$brief" >>"$log" || true
# Check it really started working. OpenCode: its launcher names the session on the pane (@opencode_session) once it
# exists, and the plugin reports the first prompt to the Tower; the page is the window's @web.
if [ "$agent" = opencode ]; then
  for _ in $(seq 1 20); do
    sleep 3
    pane=$(tmux list-panes -s -t "$sess" -F '#{pane_id} #{window_name}' | awk -v n="$name" '$2==n{print $1; exit}')
    [ -n "$pane" ] || continue
    sid=$(tmux show-options -pqv -t "$pane" @opencode_session 2>/dev/null || true)
    # The launcher names the session on the pane just before it sets the page (@web): wait for both.
    page=$(tmux show-options -wqv -t "$pane" @web 2>/dev/null | sed 's/?.*//' || true)
    if [ -n "$sid" ] && { [ -z "$web" ] || [ -n "$page" ]; }; then
      echo "started: $sess:$name ($name, OpenCode $sid${page:+, page $page})"
      exit 0
    fi
    # It failed at once: the window is back at its shell with no session.
    [ -z "$sid" ] && [ "$(tmux display -p -t "$pane" '#{pane_current_command}')" = bash ] && fails=$((${fails:-0} + 1))
    [ "${fails:-0}" -ge 2 ] && { echo "OpenCode exited without a session: read it with tmux capture-pane -p -t $sess:$name" >&2; exit 1; }
  done
  echo "window created but no OpenCode session after 60 s: check it with tmux capture-pane -p -t $sess:$name" >&2
  exit 1
fi
# Claude: the prompt footer shows "esc to interrupt" while a turn runs.
for _ in $(seq 1 20); do
  sleep 3
  w=$(tmux list-windows -t "$sess" -F '#{window_index} #{window_name}' | awk -v n="$name" '$2==n{print $1; exit}')
  if [ -z "$w" ]; then
    # Tab names can change (agent_set_tab, tmux renames): fall back to the session name in the prompt frame.
    w=$(for i in $(tmux list-windows -t "$sess" -F '#{window_index}'); do
          tmux capture-pane -p -t "$sess:$i" | grep -q "─ $name ─" && { echo "$i"; break; }; done)
  fi
  [ -n "$w" ] && tmux capture-pane -p -t "$sess:$w" | grep -q 'esc to interrupt' && { echo "started: $sess:$w ($name)"; exit 0; }
done
echo "window created but no running turn seen after 60 s: check it with tmux capture-pane -p -t $sess:$name" >&2
exit 1
