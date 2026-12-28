#!/bin/bash
# Start everything the systemd units start on a host install: Xvfb + Chromium, tmux with the Tower and a shell,
# the window bar, ttyd and Caddy. Each service restarts when it exits; the container stops with tini.
#
# Environment (see docker/tower.env.example):
#   TOWER_AUTH       password (default) | tailscale | none
#   TOWER_PASSWORD   required when TOWER_AUTH=password; user name is "tower"
#   TOWER_LOGINS     TOWER_AUTH=tailscale: the Tailscale logins let in without the password (empty: any login)
#   TOWER_PORT       port inside the container (default 8080)
#   TOWER_SESSION    tmux session the page opens (default main)
#   TOWER_DAGU       on (default: Dagu starts once there is a workflow, see dagu.sh) | off
#   TOWER_SCREEN     Chrome's screen size (default 1600x1000)
#   TOWER_BROWSE     on (default: browse's relay listens for the user's own Chrome) | off
#   TOWER_BROWSE_PORT  the relay's port (default 19988), published on the host as the same port
set -euo pipefail

# `docker run --rm <image> installer` prints the host installer (scripts/tower-install; docs/install.md).
if [ "${1:-}" = installer ]; then exec cat /opt/agent-tower/tower-install; fi

app=/opt/agent-tower/docker
browser=/opt/browser-tmux
export TOWER_STATE="$HOME/.local/share/browser-tmux"
session=${TOWER_SESSION:-main}
screen=${TOWER_SCREEN:-1600x1000}
log() { echo "[tower] $*" >&2; }

install -d -m 700 "$TOWER_STATE" "$HOME/.config/agent-tower" "$HOME/.local/share/agent-tower" "$HOME/work"
rm -f "$TOWER_STATE"/*.sock "$TOWER_STATE"/*.pid
# Live code from `tower-update` that was built on another image is dropped: a new image always wins.
tower-update --drop-stale || true
# ~/work is the workspace: new tabs open there (so its CLAUDE.md and memory load) and Resume lists its sessions.
config="$HOME/.config/agent-tower/config.toml"
grep -qs '^workspaces' "$config" || printf 'workspaces = ["~/work"]\n' >> "$config"

# Sign-in rule for Caddy (auth-caddy.sh: password, tailscale or none).
"$app/auth-caddy.sh" > "$TOWER_STATE/auth.caddy" || exit 1
unset TOWER_PASSWORD

# Agents: Tower hooks, MCP and reporting rules; the browser rules and the chrome-devtools MCP on our Chrome.
# All idempotent, so they run on every start and pick up image updates.
if [ ! -f "$HOME/.claude.json" ]; then echo '{}' > "$HOME/.claude.json"; fi
agent-tower install >/dev/null || log "agent-tower install failed"
agent-tower install --codex >/dev/null 2>&1 || log "agent-tower install --codex failed"
claude mcp remove chrome-devtools -s user >/dev/null 2>&1 || true
claude mcp add chrome-devtools -s user -- chrome-devtools-mcp --browserUrl=http://127.0.0.1:9222 >/dev/null \
  || log "chrome-devtools MCP for Claude failed"
codex mcp remove chrome-devtools >/dev/null 2>&1 || true
codex mcp add chrome-devtools -- chrome-devtools-mcp --browserUrl=http://127.0.0.1:9222 >/dev/null 2>&1 || true
# opencode: the Tower plugin and MCP (agent-tower install --opencode), then the shared Chrome's MCP, merged into the
# global opencode.json like the agent-tower entry. The browser rules reach opencode through ~/.claude/CLAUDE.md
# (opencode reads it when there is no global AGENTS.md); with one, they go there too.
opencode_home="${XDG_CONFIG_HOME:-$HOME/.config}/opencode"
agent-tower install --opencode >/dev/null 2>&1 || log "agent-tower install --opencode failed"
python3 - "$opencode_home" <<'PY' || log "chrome-devtools MCP for opencode failed"
# Same rules as `agent-tower install --opencode` (installer.update_opencode_mcp): an opencode.jsonc on its own is
# left alone, other settings are kept, a changed file gets a backup and is replaced atomically.
import json, shutil, sys, time
from pathlib import Path
home = Path(sys.argv[1])
path = home / "opencode.json"
if (home / "opencode.jsonc").exists() and not path.exists():
    sys.exit(0)
data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
if not isinstance(data, dict) or not isinstance(data.get("mcp", {}), dict):
    sys.exit(f"{path}: expected a JSON object whose \"mcp\" is an object")
entries = {"chrome-devtools": {"type": "local", "command": ["chrome-devtools-mcp", "--browserUrl=http://127.0.0.1:9222"],
                               "enabled": True}}
if shutil.which("browse"):   # the user's own Chrome, through the browse extension (docs/opencode.md, "Your own Chrome")
    entries["browse"] = {"type": "local", "command": ["browse", "mcp"], "enabled": True}
if any(data.get("mcp", {}).get(name) != entry for name, entry in entries.items()):
    data.setdefault("mcp", {}).update(entries)
    home.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(f"{path.name}.bak-agent-tower-{time.strftime('%Y%m%d-%H%M%S')}"))
    tmp = path.with_suffix(".tmp-agent-tower")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)
PY
opencode_rules=()
if [ -f "$opencode_home/AGENTS.md" ]; then opencode_rules=("$opencode_home/AGENTS.md"); fi
python3 - "$browser/agent-rules.md" "$HOME/.claude/CLAUDE.md" "$HOME/.codex/AGENTS.md" "${opencode_rules[@]}" <<'PY'
import re, sys
from pathlib import Path
rules = Path(sys.argv[1]).read_text().strip()
begin, end = "<!-- browser-tmux:begin (managed by browser/install.sh) -->", "<!-- browser-tmux:end -->"
block = f"{begin}\n{rules}\n{end}"
pattern = re.compile(re.escape(begin.split(" (")[0]) + r".*?" + re.escape(end), re.S)
for name in sys.argv[2:]:
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text() if path.exists() else ""
    text = pattern.sub(lambda _: block, text) if pattern.search(text) else text.rstrip() + ("\n\n" if text.strip() else "") + block + "\n"
    path.write_text(text)
PY

# Chrome (Google Chrome on amd64, Chromium on arm64) on a virtual screen. The DevTools port listens inside the container only; the page reaches it through
# Caddy (signed in), so any page origin may use it. No Chrome sandbox: Docker's default seccomp profile blocks
# it, and the container is the boundary.
rm -f /tmp/.X99-lock
"$app/run-forever.sh" xvfb Xvfb :99 -screen 0 "${screen}x24" -nolisten tcp &
for _ in $(seq 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
chrome_profile="$HOME/.local/share/browser-tmux/chrome"
rm -f "$chrome_profile"/Singleton*
"$app/run-forever.sh" chrome tower-browser --no-sandbox --disable-dev-shm-usage --test-type \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --remote-allow-origins='*' \
  --user-data-dir="$chrome_profile" --password-store=basic --no-first-run --no-default-browser-check \
  --window-position=0,0 --window-size="${screen/x/,}" --start-maximized >/dev/null 2>&1 &

# browse's relay (docs/opencode.md, "Your own Chrome"): the browse extension in the user's own Chrome connects to it on
# port 19988, which the host publishes and puts on the tailnet. It listens on every address of the container, as
# Docker's port mapping needs; a browser gets in only with a pairing code from `browse pair`. TOWER_BROWSE=off: not
# started (OpenCode's browse tools then start a relay for this container only).
# The port is the same outside and in: the extension's pairing proof names the port it connects to, so a relay on
# 19988 behind a host's 19981 refuses every code as wrong. Exported, so OpenCode's browse tools find the relay.
export OPENCODE_BROWSER_PORT="${TOWER_BROWSE_PORT:-19988}"
if command -v browse >/dev/null && [ "${TOWER_BROWSE:-on}" != off ]; then
  python3 - "${XDG_CONFIG_HOME:-$HOME/.config}/browse/config.json" <<'PY' || log "browse settings failed"
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
if data.get("hostname") != "0.0.0.0":
    data["hostname"] = "0.0.0.0"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
PY
  "$app/run-forever.sh" browse browse serve >"$HOME/.local/share/agent-tower/browse.log" 2>&1 &
fi

# tmux: the Tower dashboard and a shell. Sessions don't survive a container restart; Resume brings them back.
if ! tmux has-session -t "=$session" 2>/dev/null; then
  tmux new-session -d -s "$session" -n tower -c "$HOME/work" agent-tower
  tmux new-window -d -t "$session:" -n shell -c "$HOME/work"
fi

# Window bar, terminal and Caddy start through svc.sh, which picks the live code (tower-update) or the image's at
# every start and records the pid, so `tower-update` can restart one service without touching tmux or Chrome.
"$app/run-forever.sh" window-bar "$app/svc.sh" window-bar &
"$app/run-forever.sh" terminal "$app/svc.sh" terminal &

# Workflows beside a session (docs/dagu.md): Dagu and the gate before it, both idle until there is a workflow.
"$app/run-forever.sh" dagu "$app/dagu.sh" server >"$HOME/.local/share/agent-tower/dagu.log" 2>&1 &
"$app/run-forever.sh" dagu-gate "$app/dagu.sh" gate >"$HOME/.local/share/agent-tower/dagu-gate.log" 2>&1 &

# Until a seed has set up the workspace, ~/work/CLAUDE.md is the first-run recipe: the first Claude opened there
# walks the user through the GitHub login and the seed. tower-seed replaces it with the seed's own guide.
if [ ! -e "$HOME/work/CLAUDE.md" ]; then
  sed "s|{{TOWER_SEED}}|${TOWER_SEED:-}|" "$app/first-run.md" > "$HOME/work/CLAUDE.md"
fi

# Workspace seed (repos, skills, workspace guide, memory): once TOWER_SEED is set and gh is logged in; then the
# seed and its skill repos are pulled hourly (and on each claude/codex start, by agent-wrapper.sh). With TOWER_REF
# set, the tower's own code follows that tag or branch hourly too (tower-update). Run `tower-seed <org/repo[:path][@ref]>` by hand to seed later.
(
  while :; do
    if [ -s "$HOME/.config/agent-tower/seed" ]; then
      tower-seed --update >/dev/null 2>&1 || true
      if [ -n "${TOWER_REF:-}" ]; then tower-update "$TOWER_REF" >/dev/null 2>&1 || true; fi
      sleep 3600
    else
      # Not seeded yet: try every minute, so it applies soon after `gh auth login`.
      if [ -n "${TOWER_SEED:-}" ] && gh auth status >/dev/null 2>&1; then tower-seed "$TOWER_SEED" || true; fi
      sleep 60
    fi
  done
) &

# Your own start-up commands, e.g. a Tailscale node run inside the container for the public MCP (docs/remote-mcp.md):
# every executable file in ~/.config/agent-tower/start.d runs once per container start, in the background, in name
# order, its output appended to ~/.local/share/agent-tower/start.d.log. A failing one stops nothing else.
for hook in "$HOME/.config/agent-tower/start.d"/*; do
  [ -f "$hook" ] && [ -x "$hook" ] || continue
  log "start.d: $(basename "$hook")"
  ( "$hook" >>"$HOME/.local/share/agent-tower/start.d.log" 2>&1 || log "start.d: $(basename "$hook") failed ($?)" ) &
done

log "agent-tower is up on port ${TOWER_PORT:-8080} (session $session)"
exec "$app/run-forever.sh" caddy "$app/svc.sh" caddy
