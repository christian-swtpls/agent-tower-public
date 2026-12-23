#!/bin/sh
# ttyd -a appends the page's ?arg= values after the default session name: $2 = session, $3 = view id.
# Attach to that session if it exists, otherwise to the default.
session=$1
if [ -n "$2" ] && /usr/bin/tmux has-session -t "=$2" 2>/dev/null; then
  session=$2
fi
# OSC 8 hyperlinks (a short text that links to a long URL, e.g. a sign-in) reach the page only with tmux's
# "hyperlinks" feature; terminal-features is read when a client attaches. Once per server, so it doesn't pile up.
/usr/bin/tmux show-options -s terminal-features 2>/dev/null | grep -q hyperlinks \
  || /usr/bin/tmux set-option -as terminal-features 'xterm*:hyperlinks' 2>/dev/null
# Inline images (agent-tower image): tmux draws sixel only for a client whose tty has a pixel size, and ttyd sets
# none. pixel-size.py fills it in on every resize and leaves with this client.
python3 "$(dirname "$0")/pixel-size.py" </dev/null >/dev/null 2>&1 &
# Each browser tab gets its own view: a session grouped with the real one, so it shares every tab and program
# but keeps its own active tab (switching on the phone no longer moves the desktop). The view is destroyed when
# its last client leaves. Without a valid id (an old page), attach to the session itself as before.
case "$3" in
  *[!a-z0-9]*|'') exec /usr/bin/tmux attach-session -t "=$session" ;;
esac
view="${session}__$3"
if /usr/bin/tmux has-session -t "=$view" 2>/dev/null; then
  exec /usr/bin/tmux attach-session -t "=$view"
fi
# The view goes when its client drops (a phone asleep, a lost connection), and the page reconnects with the same id:
# a hook notes the view's tab on every switch, in a server option that outlives it. A new view, or one whose tab has
# been closed since, opens on the tab the session is showing.
seen="@view_tab_$3"
current=$(/usr/bin/tmux show-options -gqv "$seen")
if [ -z "$current" ] || ! /usr/bin/tmux list-windows -t "=$session:" -F '#{window_id}' | grep -qxF "$current"; then
  current=$(/usr/bin/tmux display-message -p -t "=$session:" '#{window_id}')
fi
# The view is made detached and put on its tab first, then attached: attaching first showed the session's tab
# for a moment before switching. destroy-unattached is set once attached: on a detached session it would destroy
# it at once.
/usr/bin/tmux new-session -d -t "=$session" -s "$view" \; select-window -t "=$view:$current" \; \
  set-hook -t "$view" session-window-changed "set-option -gF $seen '#{window_id}'"
# The tab-switch trace (window_bar.py, tab-trace.log): this hook hides the global one, so the view gets its own copy.
trace=$(/usr/bin/tmux show-options -gqv @tab_trace_hook)
[ -n "$trace" ] && /usr/bin/tmux set-hook -t "$view" 'session-window-changed[9]' "$trace"
exec /usr/bin/tmux attach-session -t "=$view" \; set-option -t "$view" destroy-unattached on
