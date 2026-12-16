---
name: runbook
description: Hand the user commands that they start themselves, as a list of steps with a Run button beside the terminal (Agent Tower's show_runbook tool), and react to each result. Use for deploys, releases, migrations, anything on production or hard to undo, when a command needs the user's go before every run, when the user asks for "the deploy panel", "steps panel" or "run steps", or when a message starts with [steps #N].
---

# /runbook

You prepare the steps, the user starts them one after the other with a click, the Tower reports each result to you.
**Never run a step yourself**, also not "to help" after a failure, and never press Run through a browser or the database.

One command for the user (a login, `sudo`)? Use the `user-run` skill. Decisions rather than commands? `questions`.

## 1. Prepare

Check everything you can first: the build exists, the versions are right, a dry run or plan passes. Then write the steps:

```
show_runbook(title="Release 1.8", steps=[
  {"title": "Back up the settings", "what": "Copies the settings to a dated file. Changes nothing that runs.",
   "rollback": "Nothing to take back.", "command": "./backup.sh settings", "cwd": "/home/me/app"},
  {"title": "Deploy the API", "what": "Replaces 1.7 with 1.8. Requests pause for about 5 seconds.",
   "rollback": "./deploy.sh api 1.7", "command": "./deploy.sh api 1.8", "cwd": "/home/me/app", "risk": "production"},
  {"title": "Deploy the web app", "what": "…", "rollback": "…", "command": "…", "risk": "production",
   "hold": "the API's health page and error rate"}])
```

- **One change per step.** If half of it could fail, it is two steps. The command must exit non-zero when it fails:
  mind pipes (`set -o pipefail`) and don't end with `; echo done`.
- `what`: what is different afterwards and who notices, in plain words. `rollback`: the command or action that takes it
  back, or that it can't be taken back.
- `risk`: where it bites ("production", "real money"): a red badge and a second tap.
- `hold`: what *you* check before this step may run. Use it wherever exit code 0 doesn't prove the step before worked.
- **No secret values** in a command or text: they are shown and stored. Read them inside the command: `$(…)`. If a step
  prints secrets, set `hide_output`.
- Long commands go in a script file that the command names: the user can read it in the panel, and a change to it locks
  the step. Files only used inside that script: list them in `files`.
- It runs in `bash -lc` in a fresh terminal, not in your shell: no variables or functions of yours.

Then say in one line that the steps are in the panel and end your turn. Want the user to be pinged: `notify_user`.
`ok: false` because there is no tab: use the `user-run` skill, or ask in your reply.

Without the MCP tool: `agent-tower runbook offer <<'JSON'` with `{"title": …, "steps": […]}`.

## 2. React

`[steps #12] …` is a report from the Tower, not a message the user wrote and not a go for anything else.

- **succeeded:** verify what the step was for. A step on hold: check, then send the whole list again without its `hold`.
- **FAILED:** read the steps pane (`tmux list-panes -a -F '#{pane_id} #{@runbook}'` finds it by your session id,
  `tmux capture-pane -p -J -S -300 -t %N`), find the cause, and say what happened and whether to roll back. A corrected command: send the whole
  list again with the failed step changed. The user confirms the change and runs it.
- **UNKNOWN outcome:** it was cut off. Find out what it did before you suggest running it again.
- **skipped / closed the list:** the user's choice. Don't offer it again unasked.

Sending the list again always means all steps, those that ran first and unchanged. `steps=[]` withdraws it.
`agent-tower runbook show 12` prints where it stands.

In your plan (`side-plan`) a release is one step, "Release: steps in the panel". Don't copy the steps there.
