#!/bin/bash
# The page's sign-in rule for Caddy (imported in the Caddyfile's route), from TOWER_AUTH; entrypoint.sh writes it to
# $TOWER_STATE/auth.caddy on every start.
#   password   (default) user "tower" and TOWER_PASSWORD
#   tailscale  the tower's own Tailscale node (tower-install's sidecar) shares its network and serves the page from
#              127.0.0.1, with the visitor's login in Tailscale-User-Login (Tailscale drops any a client sends). From
#              there, a login in TOWER_LOGINS (any login when empty) gets in without the password. Everything else (the
#              host's port, another container, a request without a login) is asked for TOWER_PASSWORD, or refused
#              when there is none.
#   none       nothing: only for a port published on 127.0.0.1
set -euo pipefail
set -f   # a login list of * stays *
log() { echo "[tower] $*" >&2; }
hash() { caddy hash-password --plaintext "$TOWER_PASSWORD"; }

case "${TOWER_AUTH:-password}" in
  password)
    if [ -z "${TOWER_PASSWORD:-}" ]; then
      log "Set TOWER_PASSWORD (or TOWER_AUTH=none for a port published on 127.0.0.1 only)."
      exit 1
    fi
    printf 'basic_auth {\n\ttower %s\n}\n' "$(hash)"
    ;;
  tailscale)
    logins=$(printf '%s' "${TOWER_LOGINS:-}" | tr ',' ' ' | tr -cd 'A-Za-z0-9@._+ -' | xargs)
    # One header line per login: lines for the same header are alternatives.
    printf '@login_needed not {\n\tremote_ip 127.0.0.1 ::1\n'
    for login in ${logins:-*}; do printf '\theader Tailscale-User-Login %s\n' "$login"; done
    printf '}\n'
    if [ -n "${TOWER_PASSWORD:-}" ]; then
      printf 'basic_auth @login_needed {\n\ttower %s\n}\n' "$(hash)"
    else
      printf 'respond @login_needed "Open this page through Tailscale" 403\n'
    fi
    ;;
  none) : ;;
  *) log "TOWER_AUTH must be password, tailscale or none"; exit 1 ;;
esac
