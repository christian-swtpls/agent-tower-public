#!/usr/bin/env bash
# Mark the tab and push to the user when their IDE pane waits for them. Started by ide-pane.sh, one per
# pane; ends with the pane.
#   ide-watch.sh <pane id>
# It looks at the pane every few seconds and acts when
#   - a command is typed at the shell prompt but nobody pressed Enter, or
#   - a running program sits at a question (y/N, password, "press Enter", a sign-in waiting for approval).
# The mark: agent-tower's pane option @needs_you, so the tab shows "needs input" for as long as the wait lasts, also
# while the user is in the pane. A text somebody else set there (the sign-in helpers) is never replaced or cleared.
# The push (agent-tower notify): one per wait, then reminders after TOWER_IDE_REMIND seconds (default
# "300 900"). Held back while the user is active in the pane. Neither text ever contains the command or the question: either could hold something private.
# TOWER_IDE_PUSH=0 turns off the push, not the mark. Tests: TOWER_IDE_POLL, TOWER_IDE_SETTLE (seconds).
set -uo pipefail

pane="${1:?usage: ide-watch.sh <pane id>}"
poll="${TOWER_IDE_POLL:-3}" settle="${TOWER_IDE_SETTLE:-6}"
read -r -a remind <<< "${TOWER_IDE_REMIND:-300 900}"

ASK_RE='(\[[yY]/[nN]\]|\([yY]/[nN]\)|\(yes/no.*\)|[yY]es/[nN]o)[?: ]*$|([Pp]assword|[Pp]assphrase|[Vv]erification code|OTP|PIN)[^:]*: *$|[Pp]ress (Enter|RETURN|any key)|[Ww]aiting for approval|\(END\) *$'

alive() { tmux list-panes -a -F '#{pane_id}' 2>/dev/null | grep -qx -- "$pane"; }
get() { tmux display-message -p -t "$pane" "$1" 2>/dev/null; }
# The last line with text on it; -J joins a command the narrow pane wrapped.
last_line() { tmux capture-pane -p -J -t "$pane" 2>/dev/null | sed 's/[[:space:]]*$//' | grep -v '^$' | tail -1; }

# Prints "enter" or "answer" when the pane waits for the user, else nothing.
waiting() {
  local line shell_pid
  line="$(last_line)"
  shell_pid="$(get '#{pane_pid}')"
  [ -n "$line" ] && [ -n "$shell_pid" ] || return 0
  if pgrep -P "$shell_pid" >/dev/null 2>&1; then
    printf '%s' "$line" | grep -qE "$ASK_RE" && echo answer
  elif printf '%s' "$line" | grep -qE '(^|[^[:space:]])[$#%❯] +[^[:space:]]'; then
    echo enter
  fi
}

MARK_ENTER="Press Enter in the side pane: a command is ready there"
MARK_ANSWER="Answer in the side pane: the program there is waiting"

# mark <enter|answer|""> sets, switches or clears our text. It compares the text itself, so a new watcher also clears
# what a killed one left behind.
mark() {
  local now want=""
  case "$1" in enter) want="$MARK_ENTER" ;; answer) want="$MARK_ANSWER" ;; esac
  now="$(get '#{@needs_you}')"
  case "$now" in ""|"$MARK_ENTER"|"$MARK_ANSWER") ;; *) return 0 ;; esac
  [ "$now" = "$want" ] && return 0
  if [ -n "$want" ]; then tmux set-option -p -t "$pane" @needs_you "$want" 2>/dev/null
  else tmux set-option -pu -t "$pane" @needs_you 2>/dev/null; fi
  return 0
}

# The user is in this pane right now: it is selected and a client was used in the last 20 s. Selected alone is not
# enough: the pane stays selected after they press Enter and walk away.
user_here() {
  local last
  [ "$(get '#{pane_active}')" = 1 ] || return 1
  last=$(tmux list-clients -F '#{client_activity}' 2>/dev/null | sort -n | tail -1)
  [ -n "$last" ] && [ $(($(date +%s) - last)) -lt "${TOWER_IDE_HERE:-20}" ]
}

push() {   # push <enter|answer>; fails when the tower skipped it, so the loop tries again
  local tab msg
  tab="$(get '#{window_name}')"
  case "$1" in
    enter) msg="A command is ready in the pane beside \"$tab\". Click into it, read it and press Enter." ;;
    *)     msg="The program in the pane beside \"$tab\" is waiting for your answer." ;;
  esac
  agent-tower notify --title "$tab: waiting for you" "$msg" 2>/dev/null | grep -q '"ok": true'
}

can_push=1
{ [ "${TOWER_IDE_PUSH:-1}" != 0 ] && command -v agent-tower >/dev/null; } || can_push=0
trap 'alive && mark ""' EXIT
trap 'exit 0' TERM INT HUP

state="" since=0 sent=0
while alive; do
  now=$(date +%s)
  kind="$(waiting)"
  mark "$kind"
  key="${kind:+$kind $(last_line | cksum)}"
  if [ "$key" != "$state" ]; then state="$key" since=$now sent=0; fi
  if [ "$can_push" = 1 ] && [ -n "$state" ]; then
    if [ "$sent" -eq 0 ]; then due=$settle; else due="${remind[$((sent - 1))]:-}"; fi
    if [ -n "$due" ] && [ $((now - since)) -ge "$due" ] && ! user_here; then
      push "$kind" && sent=$((sent + 1))
    fi
  fi
  sleep "$poll"
done
