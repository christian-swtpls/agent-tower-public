#!/usr/bin/env bash
# Install or update the browser terminal: the tmux tab bar page, the shared Chrome and its Chrome tab,
# and the agents' browser setup. Safe to rerun; it only restarts what changed.
#
#   ./install.sh                     install / update from ~/.local/share/browser-tmux/browser-tmux.env
#   ./install.sh --apt               also apt-get install ffmpeg, xdotool and xclip
#   ./install.sh --adopt-chrome-profile
#                                    move the desktop's own Chrome profile (~/.config/google-chrome) to the
#                                    shared Chrome and link it back; quit desktop Chrome first
#   ./install.sh --no-agents         skip the Claude Code / Codex MCP and instructions setup
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
dir="$HOME/.local/share/browser-tmux"
units="$HOME/.config/systemd/user"
env_file="$dir/browser-tmux.env"
apt=false adopt=false agents=true
for arg in "$@"; do
  case "$arg" in
    --apt) apt=true ;;
    --adopt-chrome-profile) adopt=true ;;
    --no-agents) agents=false ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

install -d -m 700 "$dir"
if [ ! -f "$env_file" ]; then
  install -m 600 "$here/browser-tmux.env.example" "$env_file"
  echo "Created $env_file. Fill in your values, then rerun ./install.sh." >&2
  exit 1
fi
set -a
# shellcheck disable=SC1090
. "$env_file"
set +a
vars=(BROWSER_TMUX_SESSION BROWSER_TMUX_HOST BROWSER_TMUX_OWNER BROWSER_TMUX_DISPLAY BROWSER_TMUX_XAUTHORITY
      BROWSER_TMUX_DESKTOP BROWSER_TMUX_DESKTOP_SESSION)
for var in "${vars[@]}"; do
  value=${!var:-}
  if [ -z "$value" ] || [[ "$value" == *your-* || "$value" == *example.com* ]]; then
    echo "Set $var in $env_file." >&2
    exit 1
  fi
done

if $apt; then sudo apt-get install -y ffmpeg xdotool xclip; fi
missing=()
for cmd in tmux python3 ffmpeg xdotool xclip google-chrome; do command -v "$cmd" >/dev/null || missing+=("$cmd"); done
for bin in ttyd caddy; do [ -x "$dir/$bin" ] || missing+=("$dir/$bin"); done
if [ ${#missing[@]} -gt 0 ]; then
  echo "Missing: ${missing[*]}" >&2
  echo "apt: ffmpeg xdotool xclip (--apt installs them); put the ttyd and caddy binaries in $dir." >&2
  exit 1
fi

changed=()
# Copy or render $1 to $2 if it differs; remember which units changed.
put() {
  local src=$1 dst=$2 mode=$3 render=${4:-false} tmp
  tmp=$(mktemp)
  if $render; then
    python3 - "$src" "${vars[@]}" HOME > "$tmp" <<'PY'
import os, re, sys
text = open(sys.argv[1]).read()
names = set(sys.argv[2:])
print(re.sub(r"\$\{(\w+)\}", lambda m: os.environ[m.group(1)] if m.group(1) in names else m.group(0), text), end="")
PY
  else
    cat "$src" > "$tmp"
  fi
  if ! cmp -s "$tmp" "$dst" 2>/dev/null; then
    install -m "$mode" "$tmp" "$dst"
    changed+=("$(basename "$dst")")
  fi
  rm -f "$tmp"
}

for file in window_bar.py desktop.py devices.py resume.py tab_owners.py tab_load.py score_state.py issue_info.py cdp.py window-bar.html window-bar.css chrome-window.js chrome-window.css device-tabs.js device-tabs.css tower-control.js tower-control.css web-tabs.js web-tabs.css side-panel.js questions-panel.js questions-panel.css drafts-panel.js drafts-panel.css speech-panel.js speech-panel.css score-panel.js score-panel.css dagu-panel.js dagu-panel.css signin-panel.js signin-panel.css chat-peek.js phone-bar.js phone-bar.css icons.js icons.css hover-refs.js hover-refs.css confirm.html icon.svg icon-192.png icon-badge.png sw.js; do
  put "$here/$file" "$dir/$file" 644
done
put "$here/attach-session.sh" "$dir/attach-session.sh" 755
put "$here/pixel-size.py" "$dir/pixel-size.py" 755
put "$here/Caddyfile" "$dir/Caddyfile" 600 true
install -d "$units"
for unit in terminal window-bar chrome access; do
  put "$here/browser-tmux-$unit.service" "$units/browser-tmux-$unit.service" 644 true
done

# The shared Chrome needs its own profile folder: Chrome refuses remote debugging on the default one.
profile="$dir/chrome-google"
if $adopt && [ -d "$HOME/.config/google-chrome" ] && [ ! -L "$HOME/.config/google-chrome" ]; then
  lock=$(readlink "$HOME/.config/google-chrome/SingletonLock" 2>/dev/null || true)
  if [ -n "$lock" ] && kill -0 "${lock##*-}" 2>/dev/null; then
    echo "Quit the desktop Chrome first (it is using ~/.config/google-chrome)." >&2
    exit 1
  fi
  if [ -e "$profile" ]; then
    echo "$profile already exists; not adopting the desktop profile over it." >&2
    exit 1
  fi
  mv "$HOME/.config/google-chrome" "$profile"
  rm -f "$profile/SingletonLock" "$profile/SingletonSocket" "$profile/SingletonCookie"
  ln -s "$profile" "$HOME/.config/google-chrome"
  echo "Moved the desktop Chrome profile to $profile and linked it back."
  changed+=(browser-tmux-chrome.service)
fi
install -d -m 700 "$profile"

systemctl --user daemon-reload
systemctl --user enable --now browser-tmux-terminal.service browser-tmux-window-bar.service \
  browser-tmux-chrome.service browser-tmux-access.service >/dev/null
restart=()
chrome_changed=false
for name in "${changed[@]}"; do
  case "$name" in
    browser-tmux-terminal.service|attach-session.sh) restart+=(browser-tmux-terminal) ;;
    browser-tmux-chrome.service) chrome_changed=true ;;   # restarting closes the user's windows
    browser-tmux-access.service|Caddyfile) restart+=(browser-tmux-access) ;;
    *) restart+=(browser-tmux-window-bar) ;;   # window_bar.py, desktop.py and its unit; page files are read per request
  esac
done
if [ ${#restart[@]} -gt 0 ]; then
  mapfile -t restart < <(printf '%s\n' "${restart[@]}" | sort -u)
  systemctl --user restart "${restart[@]}"
  echo "Restarted: ${restart[*]}"
fi

if $chrome_changed; then
  echo "Chrome's settings changed. Restart it when convenient (this closes its windows):"
  echo "  systemctl --user restart browser-tmux-chrome"
fi

# ttyd's own page, which the window bar wraps. Regenerate it after updating ttyd.
if [ ! -s "$dir/terminal.html" ]; then
  for _ in 1 2 3 4 5; do [ -S "$dir/terminal.sock" ] && break; sleep 1; done
  curl --fail --silent --show-error --unix-socket "$dir/terminal.sock" http://localhost/ --output "$dir/terminal.html"
fi

if $agents; then
  rules="$here/agent-rules.md"
  # Put the rules between markers in an instructions file, replacing an earlier copy.
  write_rules() {
    local file=$1
    install -d "$(dirname "$file")"
    touch "$file"
    python3 - "$file" "$rules" <<'PY'
import re, sys
path, rules = sys.argv[1], open(sys.argv[2]).read().strip()
begin, end = "<!-- browser-tmux:begin (managed by browser/install.sh) -->", "<!-- browser-tmux:end -->"
text = open(path).read()
block = f"{begin}\n{rules}\n{end}"
pattern = re.compile(re.escape(begin.split(" (")[0]) + r".*?" + re.escape(end), re.S)
text = pattern.sub(lambda _: block, text) if pattern.search(text) else text.rstrip() + ("\n\n" if text.strip() else "") + block + "\n"
open(path, "w").write(text)
PY
  }
  npx=$(command -v npx || true)
  if command -v claude >/dev/null; then
    if [ -n "$npx" ]; then
      claude mcp remove chrome-devtools -s user >/dev/null 2>&1 || true
      claude mcp add chrome-devtools -s user -- "$npx" -y chrome-devtools-mcp@latest --browserUrl=http://127.0.0.1:9222 >/dev/null
    fi
    write_rules "$HOME/.claude/CLAUDE.md"
    echo "Claude Code: chrome-devtools MCP on the shared Chrome; rules in ~/.claude/CLAUDE.md"
  fi
  if command -v codex >/dev/null; then
    if [ -n "$npx" ]; then
      codex mcp remove chrome-devtools >/dev/null 2>&1 || true
      # Codex may start MCP servers with a bare environment; npx needs node on PATH.
      codex mcp add chrome-devtools --env "PATH=$(dirname "$npx"):/usr/local/bin:/usr/bin:/bin" -- \
        "$npx" -y chrome-devtools-mcp@latest --browserUrl=http://127.0.0.1:9222 >/dev/null
    fi
    write_rules "${CODEX_HOME:-$HOME/.codex}/AGENTS.md"
    echo "Codex: chrome-devtools MCP on the shared Chrome; rules in ${CODEX_HOME:-$HOME/.codex}/AGENTS.md"
  fi
  [ -n "$npx" ] || echo "npx not found: install Node.js to give agents the chrome-devtools MCP." >&2
fi

echo "Done. Serve it on your tailnet with: tailscale serve --bg unix:$dir/access.sock"
