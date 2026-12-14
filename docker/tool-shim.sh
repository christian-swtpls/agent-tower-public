#!/bin/sh
# Shim for tower-seed, tower-link and tower-update: run the live copy (tower-update) if there is one, else the image's.
name=$(basename "$0")
live=$HOME/.local/share/agent-tower/live/docker
case "$name" in
  tower-seed)   file=tower_seed.py ;;
  tower-update) file=tower_update.py ;;
  tower-link)   file=tower-link ;;
  *) echo "tool-shim: unknown tool $name" >&2; exit 2 ;;
esac
[ -f "$live/$file" ] && dir=$live || dir=/opt/agent-tower/docker
case "$file" in *.py) exec python3 "$dir/$file" "$@" ;; *) exec sh "$dir/$file" "$@" ;; esac
