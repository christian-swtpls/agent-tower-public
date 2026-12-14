#!/bin/sh
# svc.sh <service>: start one tower service from the live code (tower-update) if there is one, else from the image.
# Paths resolve at every (re)start, so `tower-update` swaps code by restarting only the service. The service's pid
# goes to $TOWER_STATE/<service>.pid: restart it with `kill $(cat ...)`, never with pkill (that also hits
# run-forever.sh, whose arguments contain the same words).
set -eu
live=$HOME/.local/share/agent-tower/live
browser=/opt/browser-tmux; app=/opt/agent-tower/docker
[ -f "$live/browser/window_bar.py" ] && browser=$live/browser
[ -f "$live/docker/Caddyfile" ] && app=$live/docker
session=${TOWER_SESSION:-main}
echo $$ > "$TOWER_STATE/$1.pid"
case "$1" in
  window-bar) rm -f "$TOWER_STATE/window-bar.sock"
              exec python3 "$browser/window_bar.py" "$TOWER_STATE/window-bar.sock" "$session" same-host ;;
  terminal)   rm -f "$TOWER_STATE/terminal.sock"
              exec ttyd -i "$TOWER_STATE/terminal.sock" -W -a -O "$browser/attach-session.sh" "$session" ;;
  caddy)      exec caddy run --config "$app/Caddyfile" --adapter caddyfile ;;
  *) echo "svc.sh: unknown service $1" >&2; exit 2 ;;
esac
