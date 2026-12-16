#!/bin/bash
# Installed as `claude`, `codex` and `opencode` ahead of the real CLIs on PATH. Before an interactive start it refreshes
# the seed's skill repos and links (tower-seed --update), waiting at most 5 s and at most once every 5 minutes, so a
# skill pushed to the skill repo is there when the next Claude, Codex or opencode starts. The update is never killed:
# if it takes longer, it finishes in the background. Then the real CLI runs with the same arguments.
# The live copy (tower-update) wins over the image's. It is sourced, so $0 still says which agent to start; one that
# doesn't parse is skipped, so a bad update can't keep agents from starting.
live=$HOME/.local/share/agent-tower/live/docker/agent-wrapper.sh
if [ "${BASH_SOURCE[0]}" = "$0" ] && [ -f "$live" ] && bash -n "$live" 2>/dev/null; then
  . "$live"
fi
name=$(basename "$0")
self_dir=$(cd "$(dirname "$0")" && pwd)
real=""
IFS=: read -ra dirs <<< "$PATH"
for dir in "${dirs[@]}"; do
  [ "$dir" = "$self_dir" ] && continue
  [ -x "$dir/$name" ] && { real="$dir/$name"; break; }
done
[ -n "$real" ] || { echo "$name: not installed" >&2; exit 127; }

# Commands that start no interactive session skip the refresh. opencode's own: `opencode --help` lists them.
case "$name:${1:-}" in
  *:mcp|*:plugin|*:plugins|*:config|*:update|*:doctor|*:install|*:login|*:logout|*:auth|*:-v|*:--version|*:-h|*:--help) ;;
  claude:-p|claude:--print|codex:exec|codex:e) ;;
  opencode:run|opencode:serve|opencode:web|opencode:acp|opencode:attach|opencode:models|opencode:providers) ;;
  opencode:agent|opencode:upgrade|opencode:uninstall|opencode:stats|opencode:export|opencode:import) ;;
  opencode:github|opencode:session|opencode:plug|opencode:db|opencode:debug|opencode:completion) ;;
  *)
    stamp=$HOME/.local/share/agent-tower/skills-refreshed
    if [ -s "$HOME/.config/agent-tower/seed" ] && [ -z "$(find "$stamp" -mmin -5 2>/dev/null)" ]; then
      touch "$stamp" 2>/dev/null
      tower-seed --update >/dev/null 2>&1 &
      pid=$!
      for _ in $(seq 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    fi
    ;;
esac
exec "$real" "$@"
