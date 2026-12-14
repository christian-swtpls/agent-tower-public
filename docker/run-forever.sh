#!/bin/sh
# run-forever.sh <name> <command...>: restart a service when it exits, like systemd's Restart=on-failure.
name=$1; shift
while :; do
  "$@"
  echo "[tower] $name exited ($?); restarting in 2 s" >&2
  sleep 2
done
