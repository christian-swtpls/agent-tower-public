#!/usr/bin/env bash
# `aws login` drawn as a tower sign-in: the QR code and links in the browser terminal's HTML panel (or as a sixel in the
# pane), and a paste field for the code AWS shows after the sign-in.
#   aws-login.sh [aws login args…]          e.g. aws-login.sh --profile christian --region us-east-1
# Run it through login-pane.sh --panel from an agent:
#   ~/.claude/skills/interactive-cmd/scripts/login-pane.sh --panel ~/.claude/skills/interactive-cmd/scripts/aws-login.sh --profile christian
#
# It uses `aws login --remote` (the cross-device flow: sign in on any device, AWS shows a code to paste back), so the
# phone works too; the redirect flow only finishes in the tower's Chrome. aws reads the code from this terminal; the
# panel's paste field types into this pane, and `agent-tower qr` reads no input, so the code reaches aws.
# Exit code: aws login's.
set -uo pipefail

dir=$(mktemp -d) || exit 1
watcher=""
trap '[ -n "$watcher" ] && kill "$watcher" 2>/dev/null; rm -rf "$dir"' EXIT

# In the background: wait for the link aws prints, then hold the sign-in panel (qr replaces this subshell, so killing
# it takes the panel back). aws stays in the foreground: it reads the code from this terminal, and the panel's Cancel
# (Ctrl-C) reaches it.
(
  for _ in $(seq 1 120); do
    url=$(grep -o 'https://[^[:space:]]*signin\.aws\.amazon\.com/[^[:space:]]*' "$dir/out" 2>/dev/null | head -n 1)
    [ -n "$url" ] && exec agent-tower qr --hold --paste --caption "AWS sign-in" \
      --hint "Sign in, then paste the code AWS shows here." "$url" >/dev/null 2>&1
    sleep 0.5
  done
) &
watcher=$!

aws login --remote "$@" 2>&1 | tee "$dir/out"
