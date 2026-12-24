#!/usr/bin/env bash
# Start a new Claude tab (tmux window) that works on a brief, and check that it started.
# Usage: delegate.sh <tab-name> <brief-file> [workdir]
#   tab-name   2-5 words joined by dashes, e.g. selfie-gap-analysis (also the name others write to with message_session)
#   brief-file the full brief (goal, limits, deliverable, report-back); read by the new session as its first prompt
#   workdir    where the new session starts (default: the current directory)
# Env: DELEGATE_SESSION (tmux session, default: the current one), DELEGATE_CMD (default: claude),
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
if tmux list-windows -t "$sess" -F '#{window_name}' | grep -qx "$name"; then
  echo "a window named $name already exists in $sess: pick another name or message that session" >&2; exit 3
fi
brief=$(readlink -f "$brief")
parent=${DELEGATE_PARENT:-$(agent-tower whoami 2>/dev/null || true)}
env_args=()
[ -n "$parent" ] && env_args=(-e "AGENT_TOWER_PARENT=$parent")
# -d keeps focus where it is; the window outlives the session (exec bash) so its output stays readable.
tmux new-window -d "${env_args[@]}" -t "$sess" -n "$name" -c "$dir" \
  "bash -lc '$cmd -n $name \"\$(cat $(printf %q "$brief"))\"; exec bash'"
# One line per tab in a log, so the user can see who opened which tab and when.
log="${XDG_STATE_HOME:-$HOME/.local/state}/agent-tower/delegations.tsv"
mkdir -p "$(dirname "$log")" && printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "${parent:--}" "$sess" "$name" "$brief" >>"$log" || true
# Check it really started working: the prompt footer shows "esc to interrupt" while a turn runs.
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
