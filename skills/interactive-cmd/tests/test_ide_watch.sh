#!/usr/bin/env bash
# Tests for ide-watch.sh's tab mark (@needs_you), in a tmux server of its own with a stubbed agent-tower.
#   bash skills/interactive-cmd/tests/test_ide_watch.sh
set -uo pipefail
scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)"
tmp=$(mktemp -d); sock="$tmp/tmux"
unset TMUX TMUX_PANE
trap 'tmux -S "$sock" kill-server 2>/dev/null; rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
printf '#!/bin/sh\necho "$@" >>"%s/pushes"\necho "{\\"ok\\": true}"\n' "$tmp" >"$tmp/bin/agent-tower"
printf '#!/bin/bash\nread -rp "Delete secret-thing? [y/N] " a\n' >"$tmp/ask.sh"
chmod +x "$tmp/bin/agent-tower"
export PATH="$tmp/bin:$PATH" TOWER_IDE_POLL=0.2 TOWER_IDE_SETTLE=1
: >"$tmp/pushes"; echo "log line" >"$tmp/log"

tmux -S "$sock" -f /dev/null new-session -d -x 200 -y 50 -e PS1='$ ' 'bash --norc --noprofile'
owner=$(tmux -S "$sock" list-panes -a -F '#{pane_id}')
export TMUX="$sock,0,0" TMUX_PANE="$owner"
tmux set-option -g default-command "env PS1='$ ' bash --norc --noprofile"

fails=0
text() { tmux show-options -pqv -t "$P" @needs_you; }
is() {   # is <name> <wanted text>: within 5 s
  local i
  for i in $(seq 50); do [ "$(text)" = "$2" ] && { echo "ok   $1"; return; }; sleep 0.1; done
  echo "FAIL $1: '$(text)' instead of '$2'"; fails=$((fails + 1))
}
stays() { sleep 1.5; is "$1" "$2"; }   # several polls later
type_() { tmux send-keys -t "$P" -l "$1"; }
key() { tmux send-keys -t "$P" "$1"; }
open() { P=$("$scripts/ide-pane.sh" "$tmp") && [ -n "$P" ] || { echo "FAIL no pane"; exit 1; }; sleep 0.5; }
watcher() { tmux show-options -pqv -t "$P" @tower_ide_watch; }
ENTER="Press Enter in the side pane: a command is ready there"
ANSWER="Answer in the side pane: the program there is waiting"

open
stays "empty prompt: no mark" ""
type_ "sleep 2"
is "staged command: marked" "$ENTER"
sleep 1.5
key Enter
is "cleared after Enter, while it runs" ""
sleep 2
stays "back at the prompt: no mark" ""
type_ "bash $tmp/ask.sh"; key Enter
is "y/N question: marked" "$ANSWER"
type_ n; key Enter
is "cleared after the answer" ""
type_ "tail -f $tmp/log"; key Enter
stays "tail -f: no mark" ""
key C-c

tmux set-option -p -t "$P" @needs_you "Approve the sign-in"
type_ "echo hi"
stays "a helper's text is not replaced" "Approve the sign-in"
key Enter
stays "a helper's text is not cleared" "Approve the sign-in"
type_ "echo hi"
tmux set-option -pu -t "$P" @needs_you
is "our mark once the helper is done" "$ENTER"

kill "$(watcher)"
is "cleared when the watcher ends" ""
open
is "marked again by a new watcher" "$ENTER"
kill -9 "$(watcher)"; sleep 0.3; key Enter; open
is "a new watcher clears what a killed one left" ""
tmux set-option -p -t "$P" @needs_you "Approve the sign-in"
kill "$(watcher)"
stays "a helper's text survives the watcher's end" "Approve the sign-in"
tmux set-option -pu -t "$P" @needs_you

[ -s "$tmp/pushes" ] && echo "ok   pushes still go out" || { echo "FAIL no push"; fails=$((fails + 1)); }
grep -q "secret-thing\|sleep 2" "$tmp/pushes" && { echo "FAIL a push holds the command"; fails=$((fails + 1)); }
: >"$tmp/pushes"; export TOWER_IDE_PUSH=0
open; type_ "echo hi"
is "TOWER_IDE_PUSH=0: still marked" "$ENTER"
sleep 2
[ -s "$tmp/pushes" ] && { echo "FAIL pushed with TOWER_IDE_PUSH=0"; fails=$((fails + 1)); } || echo "ok   TOWER_IDE_PUSH=0: no push"

w=$(watcher); tmux kill-pane -t "$P"; sleep 1
kill -0 "$w" 2>/dev/null && { echo "FAIL the watcher outlives its pane"; fails=$((fails + 1)); } || echo "ok   the watcher ends with its pane"
[ "$fails" = 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
