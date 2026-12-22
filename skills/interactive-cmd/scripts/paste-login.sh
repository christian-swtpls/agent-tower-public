#!/usr/bin/env bash
# A sign-in that prints a link and reads back a pasted code, drawn as a tower sign-in: the QR code and links in the
# browser terminal's HTML panel (or as a sixel in the pane) and a paste field whose text goes to the command.
#   paste-login.sh <caption> <link regex> <hint> -- <command…>
# aws-login.sh and gcloud-login.sh call it; run those through login-pane.sh --panel.
#
# The command stays in the foreground: it reads the code from this terminal (the panel's paste field types into this
# pane; `agent-tower qr` reads no input), and the panel's Cancel (Ctrl-C) reaches it. Exit code: the command's.
set -uo pipefail
[ "$#" -ge 5 ] && [ "$4" = -- ] || { echo "usage: paste-login.sh <caption> <link regex> <hint> -- <command…>" >&2; exit 2; }
caption=$1 pattern=$2 hint=$3
shift 4

dir=$(mktemp -d) || exit 1
watcher=""
trap '[ -n "$watcher" ] && kill "$watcher" 2>/dev/null; rm -rf "$dir"' EXIT

# In the background: wait for the link, then hold the panel (qr replaces this subshell, so killing it takes it back).
(
  for _ in $(seq 1 120); do
    url=$(grep -oE "$pattern" "$dir/out" 2>/dev/null | head -n 1)
    [ -n "$url" ] && exec agent-tower qr --hold --paste --caption "$caption" --hint "$hint" "$url" >/dev/null 2>&1
    sleep 0.5
  done
) &
watcher=$!

"$@" 2>&1 | tee "$dir/out"
