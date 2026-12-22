#!/usr/bin/env bash
# Run a sign-in where the user sees it, wait for it, and close it again when it worked.
#   login-pane.sh [--panel] <command> [args…]
#
# --panel: the command draws its sign-in with `agent-tower qr --hold` (QR code, code, links; --paste for a code the
# user pastes back). In the browser terminal the tower then shows it as an HTML panel beside this Claude's tab, and the
# command runs out of sight in the tmux session _signins: no pane at all. The panel goes when the sign-in ends; a
# failure's last lines come back on stderr. Needs an agent-tower with `qr --panel-window` and its window bar running,
# else (and with TOWER_LOGIN_HTML=0) it falls back to the pane below.
#
# Without --panel, or as the fallback: on a big screen a pane beside Claude, on a small one (phone) a new tab of its
# own, so a QR gets the full width. "Small" = narrower than TOWER_LOGIN_MIN_COLS (default 120) columns, on the screen
# the user used last. The new tab only comes to the front when they are looking at this Claude's tab; otherwise the
# tower's "needs input" mark points there.
#
# It blocks until the sign-in ends: run it in the background from an agent. Exit code = the sign-in's own (130 when
# the user closed the pane, 2 for a usage or tmux problem). Worked: the pane closes after TOWER_LOGIN_CLOSE_AFTER
# seconds (default 3). Failed: it stays open with the error and a shell (out of sight: it is closed, see above).
# It is always a pane of its own: the IDE pane (ide-pane.sh) may hold the user's work and is never closed here.
# Inside it TOWER_LOGIN_PANE=1 is set, so a helper that opens this by itself does not open another one.
set -uo pipefail

if [ "${1:-}" = --inner ]; then   # runs inside the new pane
  status="$2"; shift 2
  export TOWER_LOGIN_PANE=1
  trap : INT                      # Ctrl-C ends the sign-in, not this script: the status is still written
  "$@"; rc=$?
  (umask 077; printf '%s\n' "$rc" >"$status.tmp") 2>/dev/null && mv "$status.tmp" "$status" 2>/dev/null
  if [ "$rc" = 0 ]; then
    after="${TOWER_LOGIN_CLOSE_AFTER:-3}"
    printf '\n✓ Done. This closes in %s s.\n' "$after"
    sleep "$after"; exit 0
  fi
  if [ -n "${AGENT_TOWER_SIGNIN_WINDOW:-}" ]; then   # out of sight: login-pane.sh reads the error, then closes this
    printf '\n✗ The sign-in did not finish (exit %s).\n' "$rc"
    sleep 10; exit "$rc"
  fi
  printf '\n✗ The sign-in did not finish (exit %s). Type exit to close this.\n' "$rc"
  trap - INT
  unset TOWER_LOGIN_PANE
  exec "${SHELL:-bash}"
fi

die() { echo "login-pane: $*" >&2; exit 2; }
panel=""
[ "${1:-}" = --panel ] && { panel=1; shift; }
[ "$#" -gt 0 ] || die "usage: login-pane.sh [--panel] <command> [args…]"
[ -n "${TMUX:-}" ] && [ -n "${TMUX_PANE:-}" ] || die "not inside tmux: run the sign-in in a terminal"
owner="$TMUX_PANE"
window=$(tmux display-message -p -t "$owner" '#{window_id}') || die "no window for $owner"

# The screen used last: "<columns> <session> <window it shows>". Nobody attached: the size of Claude's own window.
read -r _ cols session shows < <(tmux list-clients -F '#{client_activity} #{client_width} #{session_name} #{window_id}' | sort -rn | head -n 1)
[ -n "${cols:-}" ] || cols=$(tmux display-message -p -t "$owner" '#{window_width}')
[ -n "${session:-}" ] || session=$(tmux display-message -p -t "$owner" '#{session_name}')

dir=$(mktemp -d) || die "no temp folder"
trap 'rm -rf "$dir"' EXIT
self=$(readlink -f "$0")
cmd=$(printf '%q ' "$self" --inner "$dir/status" "$@")
# A new pane gets the tmux server's environment, not the caller's: pass on the caller's (accounts, config dirs, PATH),
# except what belongs to this shell or this pane.
pass=()
while IFS= read -r name; do
  case "$name" in
    TMUX|TMUX_PANE|PWD|OLDPWD|SHLVL|_|COLUMNS|LINES|BASH_FUNC_*) continue ;;
  esac
  [[ "$name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] && pass+=(-e "$name=${!name}")
done < <(compgen -e)

if [ -n "$panel" ] && [ "${TOWER_LOGIN_HTML:-1}" != 0 ] && agent-tower qr --help 2>/dev/null | grep -q -- --panel-window \
   && pgrep -f 'window_bar\.py' >/dev/null 2>&1; then
  place="panel beside this tab"
  out=_signins   # the window bar never lists it
  pass+=(-e "AGENT_TOWER_SIGNIN_WINDOW=$window")
  if tmux has-session -t "=$out" 2>/dev/null; then
    pane=$(tmux new-window -d -t "=$out:" -n sign-in "${pass[@]}" -c "$PWD" -P -F '#{pane_id}' "$cmd")
  else
    pane=$(tmux new-session -d -s "$out" -n sign-in -x 160 -y 50 "${pass[@]}" -c "$PWD" -P -F '#{pane_id}' "$cmd")
  fi || die "could not start the sign-in"
else
  panel=""
  if [ "$cols" -ge "${TOWER_LOGIN_MIN_COLS:-120}" ]; then
    place="side pane"
    # An IDE pane is open already: take the upper part of it, a third column would be too narrow for the QR.
    ide=$(tmux list-panes -t "$window" -F '#{pane_id} #{@tower_ide}#{@lola_ide}' | awk -v o="$owner" '$2 == o { print $1; exit }')
    if [ -n "$ide" ]; then split=(-v -b -l 70% -t "$ide"); else split=(-h -l 45% -t "$owner"); fi
    pane=$(tmux split-window -d "${split[@]}" "${pass[@]}" -c "$PWD" -P -F '#{pane_id}' "$cmd") || die "could not open a pane"
  else
    place="new tab"
    front=-d; [ "${shows:-}" = "$window" ] && front=""
    pane=$(tmux new-window ${front:+"$front"} -t "=$session:" -n sign-in "${pass[@]}" -c "$PWD" -P -F '#{pane_id}' "$cmd") || die "could not open a tab"
  fi
fi
echo "login-pane: sign-in open in a $place ($pane), waiting for the user" >&2

while [ ! -s "$dir/status" ]; do
  if ! tmux list-panes -a -F '#{pane_id}' | grep -qx -- "$pane"; then
    [ -s "$dir/status" ] && break
    echo "login-pane: closed before the sign-in finished" >&2
    exit 130
  fi
  sleep 1
done
rc=$(cat "$dir/status")
if [ -n "$panel" ]; then
  if [ "$rc" != 0 ]; then
    echo "login-pane: sign-in failed (exit $rc). Its last lines:" >&2
    tmux capture-pane -p -J -t "$pane" 2>/dev/null | grep -v '^[[:space:]]*$' | tail -n 15 | sed 's/^/  /' >&2
  else
    echo "login-pane: done" >&2
  fi
  tmux kill-pane -t "$pane" 2>/dev/null
  exit "$rc"
fi
[ "$rc" = 0 ] && echo "login-pane: done" >&2 || echo "login-pane: sign-in failed (exit $rc), pane $pane left open" >&2
exit "$rc"
