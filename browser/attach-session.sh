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
# destroy-unattached is set once attached: set on a detached session it would destroy it at once.
# A new view opens on the tab the session is showing, not on its first tab.
current=$(/usr/bin/tmux display-message -p -t "=$session:" '#{window_id}')
exec /usr/bin/tmux new-session -t "=$session" -s "$view" \; set-option destroy-unattached on \; select-window -t "$current"
