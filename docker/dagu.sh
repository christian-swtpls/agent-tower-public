#!/bin/bash
# dagu.sh server | gate: Dagu, the workflow tool whose runs show beside a session (docs/dagu.md), and the gate before it.
# Both wait until there is a workflow in ~/.config/agent-tower/workflows: a tower without one spends no memory on them.
# TOWER_DAGU=off in the env file: never.
#
# Dagu 2.30.1 answers to any host name, so a page open in the tower's Chrome could reach it under a name of its own (DNS
# rebinding). It therefore wants a password that only the gate has, and the gate (dagu.Caddyfile) checks who asks.
set -euo pipefail
umask 077
app=$(cd "$(dirname "$0")" && pwd)
export DAGU_HOME="${DAGU_HOME:-$HOME/.local/share/dagu}"
workflows="${TOWER_WORKFLOWS:-$HOME/.config/agent-tower/workflows}"
export DAGU_GATE_PORT="${DAGU_GATE_PORT:-18095}" DAGU_SERVER_PORT="${DAGU_SERVER_PORT:-18096}"

if [ "${TOWER_DAGU:-on}" = off ]; then exec sleep infinity; fi
mkdir -p "$DAGU_HOME" "$workflows"
until compgen -G "$workflows/*.yaml" >/dev/null || compgen -G "$workflows/*.yml" >/dev/null; do sleep 5; done

# Made once, by whichever of the two comes first (ln refuses to replace it).
if [ ! -s "$DAGU_HOME/password" ]; then
  mine=$(mktemp "$DAGU_HOME/password.XXXXXX")
  od -An -N24 -tx1 /dev/urandom | tr -d ' \n' > "$mine"
  ln "$mine" "$DAGU_HOME/password" 2>/dev/null || true
  rm -f "$mine"
fi

case "$1" in
  server)
    # Workflows change as files, never from the page: there a click could rewrite what the next run does.
    if [ ! -e "$DAGU_HOME/config.yaml" ]; then
      printf 'permissions:\n  write_dags: false\n  run_dags: true\n' > "$DAGU_HOME/config.yaml"
    fi
    if [ ! -e "$DAGU_HOME/base.yaml" ]; then echo 'hist_retention_days: 30' > "$DAGU_HOME/base.yaml"; fi
    cd "$HOME/work" 2>/dev/null || cd "$HOME"
    # A clean environment: the container's API keys are for the agents; a step that needs one reads it itself.
    exec env -i HOME="$HOME" PATH="$PATH" LANG="${LANG:-C.UTF-8}" ${TZ:+TZ="$TZ"} \
      DAGU_HOME="$DAGU_HOME" DAGU_DAGS_DIR="$workflows" DAGU_BASE_PATH="/apps/$DAGU_GATE_PORT" \
      DAGU_AUTH_MODE=basic DAGU_AUTH_BASIC_USERNAME=gate DAGU_AUTH_BASIC_PASSWORD_FILE="$DAGU_HOME/password" \
      DAGU_DAG_DISCOVERY_SYMLINKS=true DAGU_SKIP_EXAMPLES=true DAGU_CHECK_UPDATES=false DAGU_COORDINATOR_ENABLED=false DAGU_TERMINAL_ENABLED=false \
      "${DAGU_BIN:-dagu}" start-all --host 127.0.0.1 --port "$DAGU_SERVER_PORT" ;;
  gate)
    DAGU_GATE_AUTH="Basic $(printf 'gate:%s' "$(cat "$DAGU_HOME/password")" | base64 -w0)"
    export DAGU_GATE_AUTH
    exec caddy run --config "$app/dagu.Caddyfile" --adapter caddyfile ;;
  *) echo "dagu.sh: server or gate" >&2; exit 2 ;;
esac
