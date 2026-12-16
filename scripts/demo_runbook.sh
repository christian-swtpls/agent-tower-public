#!/usr/bin/env bash
# The steps panel with harmless commands, on a tower of its own: own tmux server, database and port, nothing shared with
# the tower you work in. Needs tmux, ttyd, caddy and uv.
#   scripts/demo_runbook.sh [DIR] [PORT]        then open http://127.0.0.1:PORT   (default: a temp folder, 18080)
#   scripts/demo_runbook.sh --stop DIR
# The agent is a stand-in that prints what the Tower types into it. Change the list as an agent would:
#   . DIR/env; agent-tower-demo runbook offer --session demo < steps.json
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
if [ "${1:-}" = --stop ]; then
  . "$2/env"
  tmux kill-server || true
  for f in "$2"/*.pid; do kill "$(cat "$f")" || true; done
  exit 0
fi
dir=${1:-$(mktemp -d)} port=${2:-18080}
mkdir -p "$dir/state" "$dir/tower" "$dir/tmux" "$dir/bin" "$dir/work"
(cd "$root" && uv sync -q)
cat > "$dir/env" <<ENV
export AGENT_TOWER_HOME=$dir/tower AGENT_TOWER_DB=$dir/tower/tower.db AGENT_TOWER_CONFIG=$dir/config.toml AGENT_TOWER_JOBS=$dir/jobs.toml
export TMUX_TMPDIR=$dir/tmux PYTHONPATH=$root/src TOWER_STATE=$dir/state TOWER_PORT=$port PATH=$dir/bin:$root/.venv/bin:\$PATH
unset TMUX TMUX_PANE AGENT_TOWER_PARENT
agent-tower-demo() { $root/.venv/bin/agent-tower "\$@"; }
ENV
. "$dir/env"
cp "$(command -v bash)" "$dir/bin/claude"   # the Tower knows an agent by its process name
cat > "$dir/agent.sh" <<'AGENT'
echo "A stand-in agent. What the Tower types into it shows here."
while read -r -e -p "❯ " line; do printf '\n● got: %s\n\n' "$line"; done
AGENT
printf '#!/bin/sh\n# Pretends to deploy.\nfor i in 1 2 3 4 5 6 7 8; do echo "copying part $i of 8"; sleep 1; done\necho "version $2 is live"\n' > "$dir/work/deploy.sh"
chmod +x "$dir/work/deploy.sh"
tmux -f /dev/null new-session -d -x 180 -y 50 -s main -n release -c "$dir/work" "$dir/bin/claude $dir/agent.sh"
tmux set-option -g mouse on
tmux set-option -g status off
pane=$(tmux list-panes -a -F '#{pane_id}')
"$root/.venv/bin/python" - "$pane" "$dir/work" "$(tmux display -p -t "$pane" '#{pane_pid}')" <<'PY'
import sys
from agent_tower import db, store
from agent_tower.config import load_config
pane, cwd, pid = sys.argv[1:]
store.ingest_hook(db.connect(load_config().db), {"hook_event_name": "SessionStart", "session_id": "demo", "cwd": cwd},
                  {"tmux_pane": pane, "pid": int(pid)})
PY
# The page's own copy of the code, with ttyd's page beside it as the installer makes it.
cp -r "$root/browser" "$dir/browser"
start() { name=$1; shift; setsid "$@" </dev/null >"$dir/$name.log" 2>&1 & echo $! > "$dir/$name.pid"; }
start terminal ttyd -i "$dir/state/terminal.sock" -W -a -O "$dir/browser/attach-session.sh" main
for _ in $(seq 50); do [ -S "$dir/state/terminal.sock" ] && break; sleep .1; done
curl -fsS --unix-socket "$dir/state/terminal.sock" http://localhost/ -o "$dir/browser/terminal.html"
start window-bar "$root/.venv/bin/python" "$dir/browser/window_bar.py" "$dir/state/window-bar.sock" main same-host
: > "$dir/state/auth.caddy"
sed 's/^:{$TOWER_PORT} {/&\n\tbind 127.0.0.1/' "$root/docker/Caddyfile" > "$dir/Caddyfile"
start caddy caddy run --config "$dir/Caddyfile" --adapter caddyfile
cat > "$dir/steps.json" <<'JSON'
{"title": "Release 1.8 (demo)", "steps": [
  {"title": "Back up the settings", "what": "Copies the current settings to a dated file. Changes nothing that runs.",
   "rollback": "Nothing to take back.", "command": "sleep 3; echo 'saved settings-2030-01-01.json'"},
  {"title": "Deploy the API", "what": "Replaces the running version with 1.8. Requests pause for about 5 seconds.",
   "rollback": "./deploy.sh api 1.7", "command": "./deploy.sh api 1.8", "risk": "production"},
  {"title": "Run the checks", "what": "Asks the new version for its health page.", "rollback": "Nothing to take back.",
   "command": "echo 'GET /health'; sleep 1; echo '503 Service Unavailable'; false"},
  {"title": "Announce it", "what": "Posts the release note.", "rollback": "Delete the post.", "command": "echo posted",
   "hold": "the error rate after the deploy"}]}
JSON
agent-tower-demo runbook offer --session demo < "$dir/steps.json"
echo "http://127.0.0.1:$port   (stop: $0 --stop $dir)"
