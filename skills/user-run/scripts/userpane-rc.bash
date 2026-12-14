# userpane-rc.bash: the rc file of the shell `userpane open` starts. It keeps the pane's @needs_you text (the tab's
# yellow "needs input" marker in the browser terminal) in step with the staged command:
#   staged   "press Enter: <cmd>"              set by `userpane open`
#   running  "running: finish it, then tell Claude"   when the user presses Enter
#   done     "done (exit N): tell Claude"      when the command returns to the prompt
# `userpane close` kills the pane, and the flag goes with it.
[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"

__userpane_state=staged
__userpane_ready=

__userpane_flag() { tmux set-option -p -t "$TMUX_PANE" @needs_you "$1" 2>/dev/null || true; }

# The first command the user starts (Enter on the typed line). Ignored until the first prompt was drawn, and for the
# prompt hooks themselves, so shell startup never counts as "running".
__userpane_debug() {
  [ -n "$__userpane_ready" ] && [ "$__userpane_state" = staged ] || return 0
  case "$BASH_COMMAND" in __userpane_*) return 0 ;; esac
  __userpane_state=running
  __userpane_flag "running: finish it, then tell Claude"
}

# Runs last in PROMPT_COMMAND; __userpane_rc is taken first, before other prompt hooks change $?.
__userpane_prompt() {
  if [ "$__userpane_state" = running ]; then
    __userpane_state=done
    __userpane_flag "done (exit ${__userpane_rc:-?}): tell Claude"
  fi
  __userpane_ready=1
}

PROMPT_COMMAND="__userpane_rc=\$?${PROMPT_COMMAND:+; $PROMPT_COMMAND}; __userpane_prompt"
trap '__userpane_debug' DEBUG
