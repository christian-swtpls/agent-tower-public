#!/bin/bash
# Install the tmux restore hooks into ~/.local/bin (tmux-resurrect calls tmux-claude-save / -restore,
# Claude Code's hooks call tmux-claude-track). Idempotent.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
for f in tmux-claude-track tmux-claude-save tmux-claude-restore; do
  install -m 755 "$here/$f" "$HOME/.local/bin/$f"
done
echo "Installed restore hooks into ~/.local/bin"

# Start tmux at boot (and with it the restore). Only enabled: starting it next to a running server would add
# a stray session, so it takes effect at the next boot.
mkdir -p "$HOME/.config/systemd/user"
install -m 644 "$here/tmux-boot.service" "$HOME/.config/systemd/user/tmux-boot.service"
systemctl --user daemon-reload
systemctl --user enable tmux-boot.service >/dev/null
# User services (this one, the browser terminal) start at boot only with lingering on.
if [ "$(loginctl show-user "$USER" -p Linger --value)" != yes ]; then
  sudo loginctl enable-linger "$USER"
fi
echo "tmux-boot.service enabled; lingering on for $USER"
