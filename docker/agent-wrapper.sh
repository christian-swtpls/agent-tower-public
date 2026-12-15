#!/bin/bash
# Installed as `claude` and `codex` ahead of the real CLIs on PATH. Before an interactive start it refreshes the seed's
# skill repos and links (tower-seed --update), waiting at most 5 s and at most once every 5 minutes, so a skill pushed
# to the skill repo is there when the next Claude or Codex starts. The update is never killed: if it takes longer, it
# finishes in the background. Then the real CLI runs with the same arguments.
name=$(basename "$0")
self_dir=$(cd "$(dirname "$0")" && pwd)
real=""
IFS=: read -ra dirs <<< "$PATH"
for dir in "${dirs[@]}"; do
  [ "$dir" = "$self_dir" ] && continue
  [ -x "$dir/$name" ] && { real="$dir/$name"; break; }
done
[ -n "$real" ] || { echo "$name: not installed" >&2; exit 127; }

case "${1:-}" in
  mcp|plugin|plugins|config|update|doctor|install|login|logout|auth|-v|--version|-h|--help|-p|--print|exec|e) ;;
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
