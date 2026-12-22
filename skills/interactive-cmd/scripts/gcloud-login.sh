#!/usr/bin/env bash
# `gcloud auth login` as a tower sign-in panel (paste-login.sh). `--no-launch-browser` prints the link and reads back
# the code Google shows, so a phone works too. Pass `application-default` first for the ADC login.
#   login-pane.sh --panel ~/.claude/skills/interactive-cmd/scripts/gcloud-login.sh [application-default] [args…]
what=(auth login)
[ "${1:-}" = application-default ] && { what=(auth application-default login); shift; }
exec "$(dirname "$(readlink -f "$0")")/paste-login.sh" "Google Cloud sign-in" \
  'https://accounts\.google\.com/[^[:space:]]*' "Sign in, then paste the code Google shows here." \
  -- gcloud "${what[@]}" --no-launch-browser "$@"
