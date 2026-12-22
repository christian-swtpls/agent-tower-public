#!/usr/bin/env bash
# `aws login` as a tower sign-in panel (paste-login.sh). `--remote` is the cross-device flow: sign in on any device,
# AWS shows a code to paste back, so a phone works too (the redirect flow only finishes in the tower's Chrome).
#   login-pane.sh --panel ~/.claude/skills/interactive-cmd/scripts/aws-login.sh --profile christian --region us-east-1
exec "$(dirname "$(readlink -f "$0")")/paste-login.sh" "AWS sign-in" \
  'https://[^[:space:]]*signin\.aws\.amazon\.com/[^[:space:]]*' "Sign in, then paste the code AWS shows here." \
  -- aws login --remote "$@"
