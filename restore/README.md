# Restore after a reboot

tmux-resurrect and tmux-continuum (`~/.tmux.conf`) save the tmux layout every 5 minutes and restore it on the
first tmux start after boot. These hooks make each agent pane reopen its own conversation:

- `tmux-claude-track` (Claude Code hook on SessionStart / UserPromptSubmit / SessionEnd) records which Claude
  conversation runs in which pane, in `~/.local/state/tmux-claude/<pane>`.
- `tmux-claude-save` (resurrect post-save) turns that into `last.tsv`, by pane position. For Codex it asks the
  Tower (`agent-tower status --json`) which thread runs in each `codex` pane and writes `last-codex.tsv`.
- `tmux-claude-restore` (resurrect post-restore) types `claude --resume <id>` / `codex resume <id>`, with the
  model and permission flags the pane was started with, into each restored pane that is an idle shell.

A Codex pane is only saved once the Tower has seen its thread, i.e. after its first prompt (before that there
is nothing to resume). The restore also starts `agent-tower` again in the `tower` tab.

**Boot without a login:** `tmux-boot.service` (user unit) starts the tmux server at boot with a placeholder
session `boot-restore`, which lets continuum run the restore; `tmux-claude-restore` then removes the
placeholder. On shutdown it saves the layout first. User units start at boot only with lingering on
(`loginctl enable-linger`), which `install.sh` turns on.

Install or update with `./install.sh`.
