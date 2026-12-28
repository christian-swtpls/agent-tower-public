#!/usr/bin/env bash
# gcloud-login.sh: sign gcloud in (CLI and Application Default Credentials, one sign-in) in the tower's own Chrome
# (the 🌐 Chrome tab). The user only clicks Allow / types the password there; nothing is typed into the terminal and
# no token is printed. On a terminal it also shows a QR code of a second sign-in (the one that ends on Google's code
# page instead of localhost): the tower's sign-in panel, with a field for the code Google shows. Scan it with a
# phone (or open its link in any browser), sign in, paste the code. Whichever sign-in finishes first wins.
#
#   gcloud-login.sh                     sign in if needed (no sign-in, a token check fails, or the window below ends
#                                       within the hour), else say it's fine
#   gcloud-login.sh --force             sign in even if the current sign-in still works
#   gcloud-login.sh --check             only check, quietly. Exit 0 fine, 1 sign-in needed, 2 expires within the hour
#   --reauth-hours N                    the organisation makes Google ask again N h after a sign-in (Workspace
#                                       "Google Cloud session control"); 0 (default) = no such window, tokens only.
#                                       Env: TOWER_GCLOUD_REAUTH_HOURS
#   --account EMAIL                     preselect this account when gcloud has none yet (else gcloud's own)
#   TOWER_GCLOUD_NO_QR=1                no QR, only the 🌐 Chrome tab
#
# From an agent's shell (no terminal) it opens itself with login-pane.sh --panel: the HTML sign-in panel beside the
# agent's tab, else a side pane or a new tab. Run it with run_in_background; its exit wakes the agent.
# A team wrapper sets its window and name, e.g. TOWER_GCLOUD_LOGIN_NAME=lola-gcloud-login gcloud-login.sh
# --reauth-hours 16 "$@" (the name is what the messages tell agents to run).
#
# Why a helper: `gcloud auth login` redirects to http://localhost:8085 after the sign-in, and that only reaches gcloud
# from a browser on this machine (a laptop browser gets ERR_CONNECTION_REFUSED). `--no-launch-browser` redirects to
# sdk.cloud.google.com/authcode.html instead, which works from any device, but its ~700-character URL gets cut when
# copied from a terminal (that cut URL is where "redirect_uri_mismatch" comes from), so it is shown as a QR. Opening
# it over the DevTools port needs the URL percent-encoded: Chrome's /json/new decodes the query and keeps only the
# part before the first "&" (no scope, no state).
#
# Why a window: with Google Cloud session control on, every gcloud call fails N h after the sign-in with
# "Reauthentication failed. cannot prompt during non-interactive execution", while gcloud still hands out a cached
# access token for up to an hour past it, so a token check alone can pass. The sign-in time comes from gcloud's logs.
set -uo pipefail

# Called by gcloud as $BROWSER <url>: hand the exact URL over through the file, open nothing.
if [ -n "${_TOWER_GCLOUD_URL_FILE:-}" ]; then
  printf '%s\n' "${1:-}" >"$_TOWER_GCLOUD_URL_FILE"
  exit 0
fi

NAME="${TOWER_GCLOUD_LOGIN_NAME:-gcloud-login.sh}"
HOURS="${TOWER_GCLOUD_REAUTH_HOURS:-0}"
HINT_ACCOUNT=""
MODE=login
usage() { echo "usage: $NAME [--check|--force] [--reauth-hours N] [--account EMAIL]" >&2; exit 2; }
while [ "$#" -gt 0 ]; do
  case "$1" in
    --check) MODE=check ;;
    --force) MODE=force ;;
    # The older paste-only helper took `application-default` for the ADC sign-in: both are signed in now.
    application-default) MODE=force ;;
    --reauth-hours) [ "$#" -ge 2 ] || usage; HOURS=$2; shift ;;
    --reauth-hours=*) HOURS=${1#*=} ;;
    --account) [ "$#" -ge 2 ] || usage; HINT_ACCOUNT=$2; shift ;;
    --account=*) HINT_ACCOUNT=${1#*=} ;;
    -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) usage ;;
  esac
  shift
done
case "$HOURS" in ''|*[!0-9]*) echo "$NAME: --reauth-hours takes whole hours" >&2; exit 2 ;; esac
HOURS=$((10#$HOURS))   # "08" would be octal (an expansion error) in the arithmetic below

CDP="${TOWER_CDP:-http://127.0.0.1:9222}"
TIMEOUT="${TOWER_GCLOUD_LOGIN_TIMEOUT:-600}"
LOGS="${CLOUDSDK_CONFIG:-$HOME/.config/gcloud}/logs"
say() { printf '%s: %s\n' "$NAME" "$*" >&2; }   # --check: one line, read by agents
msg() { printf '%s\n' "$@" >&2; }                 # sign-in: short lines for the narrow IDE pane

command -v gcloud >/dev/null 2>&1 || { say "gcloud is not installed"; exit 1; }

# Both tokens work? stdin from /dev/null: on a terminal gcloud would otherwise ask for the password itself.
tokens_ok() {
  timeout 60 gcloud auth print-access-token </dev/null >/dev/null 2>&1 &&
    timeout 60 gcloud auth application-default print-access-token </dev/null >/dev/null 2>&1
}

# Seconds since the last successful `gcloud auth login`, from gcloud's own logs (local time in the file names).
login_age() {
  local f ts d
  # Only the newest two date folders: gcloud keeps 30 days of logs, thousands of files a day, too many for one grep.
  f=$(for d in $(ls -d "$LOGS"/*/ 2>/dev/null | sort | tail -n 2); do
        grep -l "You are now logged in" "$d"*.log 2>/dev/null
      done | sort | tail -n 1)
  [ -n "$f" ] || return 1
  ts=$(basename "$(dirname "$f")").$(basename "$f")             # 2026.12.11.07.52.54.611474.log
  ts=$(printf '%s' "$ts" | sed -E 's/^([0-9]{4})\.([0-9]{2})\.([0-9]{2})\.([0-9]{2})\.([0-9]{2})\.([0-9]{2}).*/\1-\2-\3 \4:\5:\6/')
  echo $(($(date +%s) - $(date -d "$ts" +%s)))
}

# 0 fine, 1 sign-in needed, 2 expires within the hour. One line on stderr.
check() {
  local account age left
  account=$(timeout 30 gcloud config get account </dev/null 2>/dev/null)
  if [ -z "$account" ]; then say "gcloud is not signed in: run $NAME"; return 1; fi
  if ! tokens_ok; then
    local why=""
    [ "$HOURS" -gt 0 ] && why=" (Google asks again every ${HOURS} h)"
    say "the Google sign-in of $account expired or is missing$why: run $NAME"
    return 1
  fi
  if [ "$HOURS" -eq 0 ]; then say "$account signed in"; return 0; fi
  if age=$(login_age); then
    left=$((HOURS * 3600 - age))
    if [ "$left" -le 0 ]; then
      say "$account signed in $((age / 3600)) h ago, past Google's ${HOURS} h window: run $NAME"
      return 1
    fi
    if [ "$left" -le 3600 ]; then
      say "$account signed in $((age / 3600)) h ago; Google asks again within the hour: run $NAME before a long run"
      return 2
    fi
    say "$account signed in, ${HOURS} h window: about $(((left + 1800) / 3600)) h left"
  else
    say "$account signed in (login time unknown; Google asks again ${HOURS} h after a sign-in)"
  fi
  return 0
}

# The tab's card in the tower's top bar shows "needs input" with this text while the user is needed (@needs_you).
ask()   { [ -n "${TMUX_PANE:-}" ] && tmux set-option -p -t "$TMUX_PANE" @needs_you "$1" 2>/dev/null; return 0; }
unask() { [ -n "${TMUX_PANE:-}" ] && tmux set-option -pu -t "$TMUX_PANE" @needs_you 2>/dev/null; return 0; }

urlencode() { python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"; }

# A check must never go on into a sign-in. An expansion error inside check() makes bash drop the whole command it
# is part of and go on with the next one, hence the second line.
if [ "$MODE" = check ]; then check; exit $?; fi
[ "$MODE" = check ] && exit 1
if [ "$MODE" = login ]; then
  check; rc=$?
  [ "$rc" = 0 ] && exit 0
fi

# Started without a terminal (an agent's shell): show it to the user with login-pane.sh (next to this script), which
# runs it again with a terminal, as the HTML sign-in panel beside the agent's tab, else a side pane or a new tab, waits,
# and closes it after a successful sign-in. Inside, TOWER_LOGIN_PANE=1 is set. Off: TOWER_LOGIN_PANE=0.
self=$(readlink -f "$0")
login_pane="$(dirname "$self")/login-pane.sh"
if [ -z "${TOWER_LOGIN_PANE:-}${LOLA_LOGIN_PANE:-}" ] && [ ! -t 0 ] && [ ! -t 2 ] && [ -n "${TMUX:-}" ] && [ -n "${TMUX_PANE:-}" ] && [ -x "$login_pane" ]; then
  exec env TOWER_GCLOUD_LOGIN_NAME="$NAME" "$login_pane" --panel "$self" --force --reauth-hours "$HOURS" \
    ${HINT_ACCOUNT:+--account "$HINT_ACCOUNT"}
fi

account=$(timeout 30 gcloud config get account </dev/null 2>/dev/null)
[ -n "$account" ] || account=$HINT_ACCOUNT
tmp=$(mktemp -d)
tab=""
pid=""
pid2=""
qrtab=""
qrpid=""
cleanup() {
  [ -n "$qrpid" ] && kill "$qrpid" 2>/dev/null
  [ -n "$qrtab" ] && curl -fsS -m 5 "$CDP/json/close/$qrtab" >/dev/null 2>&1
  unask
  [ -n "$pid" ] && kill "$pid" 2>/dev/null
  [ -n "$pid2" ] && kill "$pid2" 2>/dev/null
  exec 3>&-
  [ -n "$tab" ] && curl -fsS -m 5 "$CDP/json/close/$tab" >/dev/null 2>&1
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP PIPE

# gcloud only takes the browser flow (localhost:8085 redirect) with a display; the tower's Chrome runs on :99.
_TOWER_GCLOUD_URL_FILE="$tmp/url" BROWSER="$self" DISPLAY="${DISPLAY:-:99}" \
  gcloud auth login --update-adc </dev/null >"$tmp/out" 2>&1 &
pid=$!

for _ in $(seq 60); do
  [ -s "$tmp/url" ] && break
  kill -0 "$pid" 2>/dev/null || break
  sleep 0.5
done
if [ ! -s "$tmp/url" ]; then
  msg "✗ gcloud gave no sign-in URL. Its output:"; tail -n 20 "$tmp/out" >&2
  exit 1
fi
url=$(cat "$tmp/url")
# Preselect the account (one click less in the chooser).
[ -n "$account" ] && url="$url&login_hint=$(urlencode "$account")"

reply=$(curl -fsS -m 5 -X PUT "$CDP/json/new?$(urlencode "$url")" 2>/dev/null)
tab=$(printf '%s' "$reply" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("id", ""))' 2>/dev/null)
if [ -n "$tab" ]; then
  msg "Google sign-in${account:+ for $account} is open in the 🌐 Chrome tab (top bar)." \
      "  → click Allow there (password only if Google asks). Nothing to type here."
  # A short OSC 8 link to the same sign-in, for when the tab got closed or buried: the tower opens links that
  # redirect to localhost in the shared Chrome and switches to it.
  [ -t 2 ] && printf '  \033]8;;%s\033\\↗ open the sign-in in 🌐 Chrome\033]8;;\033\\\n' "$url" >&2
  # Same note tower-link writes, so the 🌐 menu lists the tab under the agent that opened it.
  log=$HOME/.local/share/browser-tmux/link-owners.jsonl
  pane=$(printf '%s' "${TMUX_PANE:-}" | tr -cd '%0-9')
  session=$(printf '%s' "${CLAUDE_CODE_SESSION_ID:-}" | tr -cd 'A-Za-z0-9-')
  [ -n "$pane" ] && [ -d "$(dirname "$log")" ] &&
    printf '{"id": "%s", "pane": "%s", "session": "%s", "ts": %s}\n' "$tab" "$pane" "$session" "$(date +%s)" >>"$log"
else
  msg "No tower Chrome on $CDP. Open this URL in a browser ON THIS MACHINE" \
      "(a laptop browser can't reach the localhost:8085 redirect), e.g. chrome-devtools new_page:"
  printf '%s\n' "$url"
fi

# The QR sign-in, beside the Chrome one: only on a terminal (someone is there to paste the code). gcloud reads the
# code from a FIFO that this script writes once the user pastes it. Its URL ends on Google's code page, not on
# localhost, so a phone or any other browser can finish it.
# Where the QR shows, best first: `agent-tower qr --hold` (the HTML sign-in panel, and the image in this pane where a
# client draws sixel; redrawn on resize and when someone switches to the tab); else a page in the 🌐 Chrome tab with
# `agent-tower qr --svg`. A QR made of text characters doesn't work: this ~700-character URL needs ~97 modules.
qr=""
url2=""
start_panel() {   # agent-tower qr in the background; fails (exit 3 within a moment) when nothing can show it
  agent-tower qr "$url2" ${tab:+--local-url "$url"} --hold --paste --caption "Google sign-in${account:+ for $account}: scan with your phone" \
    --hint "⧉ Copy that link: type c and press Enter" \
    --footer "$(printf '%s\n' "${tab:+(or click Allow in the 🌐 Chrome tab)}" \
      "Phone or other browser: sign in, then paste the code Google shows here and press Enter." \
      "Waiting up to $((TIMEOUT / 60)) min…")" >&2 &
  qrpid=$!
  sleep 0.8
  kill -0 "$qrpid" 2>/dev/null || { wait "$qrpid" 2>/dev/null; qrpid=""; return 1; }
}
if [ -t 0 ] && [ -t 2 ] && [ "${TOWER_GCLOUD_NO_QR:-${LOLA_GCLOUD_NO_QR:-0}}" != 1 ] && mkfifo "$tmp/code" 2>/dev/null; then
  gcloud auth login --no-launch-browser --update-adc <"$tmp/code" >"$tmp/out2" 2>&1 &
  pid2=$!
  exec 3>"$tmp/code"
  for _ in $(seq 60); do
    grep -q 'https://accounts.google.com' "$tmp/out2" 2>/dev/null && break
    kill -0 "$pid2" 2>/dev/null || break
    sleep 0.5
  done
  url2=$(grep -o 'https://accounts.google.com[^ ]*' "$tmp/out2" 2>/dev/null | head -n 1)
  [ -n "$url2" ] && [ -n "$account" ] && url2="$url2&login_hint=$(urlencode "$account")"
  if [ -n "$url2" ] && [ -n "${TMUX_PANE:-}" ] && command -v agent-tower >/dev/null 2>&1 && start_panel; then
    qr=tower
  elif [ -n "$url2" ] && curl -fsS -m 3 "$CDP/json/version" >/dev/null 2>&1 &&
       svg=$(agent-tower qr --svg "$url2" 2>/dev/null) && [ -n "$svg" ]; then
    cat >"$tmp/qr.html" <<HTML
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Google sign-in: scan with your phone</title>
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;gap:48px;
background:#f4f4f2;font:18px/1.5 system-ui,sans-serif;color:#222}svg{width:min(80vh,560px);height:auto;
background:#fff;border-radius:12px;box-shadow:0 2px 12px rgba(0,0,0,.12)}ol{padding-left:1.2em}h1{font-size:22px}</style>
</head><body>$svg<div><h1>Google sign-in${account:+ for $account}</h1><ol>
<li>Scan this with your phone's camera</li><li>Sign in${account:+ as $account}</li>
<li>Copy the code Google shows</li><li>Paste it into the side pane next to the agent, press Enter</li></ol>
${tab:+<p>Or click <b>Allow</b> in the other Google tab here.</p>}</div></body></html>
HTML
    reply=$(curl -fsS -m 5 -X PUT "$CDP/json/new?$(urlencode "file://$tmp/qr.html")" 2>/dev/null)
    qrtab=$(printf '%s' "$reply" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("id", ""))' 2>/dev/null)
    [ -n "$qrtab" ] && curl -fsS -m 5 "$CDP/json/activate/$qrtab" >/dev/null 2>&1
    if [ -n "$qrtab" ]; then
      qr=page
      msg "" "Or on your phone: scan the QR in the 🌐 Chrome tab, sign in," \
          "  then paste the code Google shows here and press Enter (c + Enter copies the link)."
    fi
  fi
  if [ -z "$qr" ]; then kill "$pid2" 2>/dev/null; pid2=""; exec 3>&-; fi
fi

if [ "$qr" = tower ]; then ask "Google sign-in: scan the QR beside this tab${tab:+ or click Allow in the 🌐 Chrome tab}"
elif [ -n "$tab" ] && [ -n "$qr" ]; then ask "Google sign-in: click Allow in the 🌐 Chrome tab, or scan its QR and paste the code here"
elif [ -n "$tab" ]; then ask "Google sign-in: click Allow in the 🌐 Chrome tab"
elif [ -n "$qr" ]; then ask "Google sign-in: scan the QR in the 🌐 Chrome tab, paste the code here"
else ask "Google sign-in: open the printed URL in a browser on this machine"; fi
[ "$qr" = tower ] || msg "Waiting up to $((TIMEOUT / 60)) min…"
waited=0
sent=""
winner=""
while :; do
  if [ -n "$pid2" ] && ! kill -0 "$pid2" 2>/dev/null; then
    wait "$pid2"; rc=$?; pid2=""
    if [ "$rc" = 0 ] && grep -q "You are now logged in" "$tmp/out2"; then winner=out2; break; fi
    msg "✗ The code was not accepted:"; grep -v 'https://' "$tmp/out2" | grep -v '^ *$' | tail -n 4 >&2
    [ -n "$tab" ] && msg "  Still waiting for Allow in the 🌐 Chrome tab." || { winner=failed; break; }
  fi
  if ! kill -0 "$pid" 2>/dev/null; then winner=out; break; fi
  if [ "$waited" -ge "$TIMEOUT" ]; then
    msg "✗ No sign-in after $((TIMEOUT / 60)) min: stopped." "  Run $NAME again when the user is there."
    exit 1
  fi
  if [ -n "$pid2" ] && [ -z "$sent" ]; then
    # Reading the pane doubles as the one-second tick. An empty Enter (an agent nudging the pane) is ignored.
    if IFS= read -r -t 1 code; then
      code=$(printf '%s' "$code" | tr -d '[:space:]')
      if [ "$code" = c ] || [ "$code" = C ]; then
        # tmux sends it to the browser as OSC 52; the tower puts it on this device's clipboard.
        if agent-tower qr --copy "$url2" 2>/dev/null || tmux set-buffer -w -- "$url2" 2>/dev/null; then msg "  Copied the sign-in link."
        else msg "  Couldn't copy. The link:" "$url2"; fi
      elif [ -n "$code" ] && ! printf '%s' "$code" | grep -qE '^[0-9]/[A-Za-z0-9_-]{20,}$'; then
        msg "  That isn't a Google code (they look like 4/0Ab…): paste the whole code."
      elif [ -n "$code" ]; then
        printf '%s\n' "$code" >&3; exec 3>&-; sent=1
        msg "Code sent, checking…"
      fi
    fi
  else
    sleep 1
  fi
  waited=$((waited + 1))
done
[ "$winner" = failed ] && exit 1
if [ "$winner" = out2 ]; then
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; pid=""
  cp "$tmp/out2" "$tmp/out"; rc=0
else
  [ -n "$pid2" ] && { kill "$pid2" 2>/dev/null; wait "$pid2" 2>/dev/null; pid2=""; }
  wait "$pid"; rc=$?
fi
pid=""
if [ "$rc" != 0 ] || ! grep -q "You are now logged in" "$tmp/out"; then
  msg "✗ gcloud auth login failed (exit $rc):"; grep -v '^ *https://' "$tmp/out" | tail -n 15 >&2
  exit 1
fi
new=$(timeout 30 gcloud config get account </dev/null 2>/dev/null)
if tokens_ok; then
  if [ "$HOURS" -gt 0 ]; then msg "✓ done: gcloud + ADC signed in as $new, good for ${HOURS} h."
  else msg "✓ done: gcloud + ADC signed in as $new."; fi
else
  msg "✗ signed in as $new, but a token check still fails:" "  run $NAME --check"
  exit 1
fi
