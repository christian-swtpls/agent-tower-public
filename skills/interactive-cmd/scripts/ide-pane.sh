#!/usr/bin/env bash
# Print the pane id of this Claude's IDE pane, opening it beside Claude if it isn't there yet.
#   ide-pane.sh [dir]      open-or-reuse; new pane starts in [dir] (default: $PWD)
#   ide-pane.sh --find     print the existing IDE pane id, exit 1 if there is none
#   ide-pane.sh --close    kill the IDE pane (only when the user asks)
# The pane is tagged with the pane option @tower_ide=<claude pane id> (panes from before the move to agent-tower carry
# @lola_ide, still found), so every Claude finds its own pane again and never grabs another session's. Titles aren't used: shells and Claude rewrite them.
# Every open-or-reuse also makes sure ide-watch.sh runs for the pane: it marks the tab "needs input" and pushes to the
# user's phone when the pane waits for them (a typed command nobody started, a question). No push: TOWER_IDE_PUSH=0.
# Needs tmux >= 3.1 (split-window -l <percent>, set-option -p).
set -euo pipefail

die() { echo "ide-pane: $*" >&2; exit 2; }

[ -n "${TMUX:-}" ] && [ -n "${TMUX_PANE:-}" ] || die "not inside tmux: use the tmux skill instead"
read -r major minor < <(tmux -V | sed -E 's/^tmux (next-)?([0-9]+)\.([0-9]+).*/\2 \3/')
{ [ "${major:-0}" -gt 3 ] || { [ "${major:-0}" -eq 3 ] && [ "${minor:-0}" -ge 1 ]; }; } \
  || die "needs tmux >= 3.1, found '$(tmux -V)'"
owner="$TMUX_PANE"

find_pane() {
  tmux list-panes -a -F '#{pane_id} #{@tower_ide}#{@lola_ide}' | awk -v o="$owner" '$2 == o { print $1; exit }'
}

watch_pane() {   # one watcher per pane, its pid in @tower_ide_watch
  local pane="$1" pid script
  script="$(dirname "$(readlink -f "$0")")/ide-watch.sh"
  [ -x "$script" ] || return 0
  pid=$(tmux show-options -pqv -t "$pane" @tower_ide_watch); [ -n "$pid" ] || pid=$(tmux show-options -pqv -t "$pane" @lola_ide_watch)
  if [ -n "$pid" ] && ps -o args= -p "$pid" 2>/dev/null | grep -q "ide-watch.sh $pane\$"; then return 0; fi
  setsid "$script" "$pane" </dev/null >/dev/null 2>&1 &
  tmux set-option -p -t "$pane" @tower_ide_watch "$!"
}

case "${1:-}" in
  --find)
    p=$(find_pane); [ -n "$p" ] || exit 1; echo "$p" ;;
  --close)
    p=$(find_pane); [ -n "$p" ] && tmux kill-pane -t "$p"; true ;;
  --*)
    die "unknown option '$1' (use [dir], --find or --close)" ;;
  *)
    p=$(find_pane)
    if [ -z "$p" ]; then
      dir="${1:-$PWD}"
      [ -d "$dir" ] || die "no such directory: $dir"
      # -h side by side, -d keep focus on Claude, -l width of the new pane, -P -F print its id
      p=$(tmux split-window -h -d -l 45% -t "$owner" -c "$dir" -P -F '#{pane_id}')
      # an untagged pane would never be found again and the next call would split once more
      tmux set-option -p -t "$p" @tower_ide "$owner" || { tmux kill-pane -t "$p"; die "could not tag pane $p"; }
      tmux select-pane -t "$p" -T ide
    fi
    [ -n "$p" ] || die "no pane id"
    watch_pane "$p" || true
    echo "$p" ;;
esac
