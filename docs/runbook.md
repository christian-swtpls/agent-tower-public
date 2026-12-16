# The steps panel (runbooks)

For commands an agent should prepare but not start: a deploy, a release, anything hard to undo. The agent sends the list
with `show_runbook`; it opens beside its terminal (over it on a phone). Each step says what it does, how to take it back,
and the exact command. **Run** starts the current step, and only that one, in a tmux pane under the agent.

![Beside the terminal, step 2 running](images/runbook-desktop.png)

![On a phone: a step that changed, and one that waits for the agent's check](images/runbook-phone.png)

Try it with harmless commands, on a tower of its own: `scripts/demo_runbook.sh`.

## What the Tower enforces

- **Order.** Only the first step that is not done or skipped can run. Exit code 0 unlocks the next one. Anything else
  stops the list: run the step again, skip it (two taps), or have the agent send a corrected command.
- **One click, one run.** A second click, another browser or a late terminal starts nothing.
- **What runs is what you saw.** A step whose command, texts, folder or script files changed after you had it on screen
  is locked: the panel says what changed and you confirm it first. Covered are the files the command names, not what those
  files call in turn. The same check runs once more in the terminal, right before the command starts.
- **Risk.** A step with a `risk` (say "production") has a red badge and takes a second tap.
- **Hold.** A step can wait until the agent has checked something, for example that the service is healthy after the
  deploy: exit code 0 doesn't prove that.
- **Unknown stays unknown.** If the pane is closed or the machine restarts mid-step, the step is "cut off" and the list
  stops, since nobody knows how far it got. Restarting the Tower's own services does not touch a running step.

The agent is told each result by a message in its session (`[steps #12] Step 2 (Deploy API) succeeded, exit 0, 34 s. …`).

## Who can press Run: a convention, not a security boundary

Agents are kept from starting steps by accident: there is no tool for it, `agent-tower runbook run` refuses inside an
agent's process tree, and every click is logged with its time, the browser and the exact command.

That does **not** stop an agent that means to. It runs as the same Unix user as the Tower, so it can write to the
Tower's database, send the request the browser sends (the `Origin` check keeps out other web pages, not local programs),
click in a Chrome it controls, change the Tower's code, or run the command itself. Don't give a session credentials you
would not want it to use and count on this panel.

A real boundary would need both of these:

1. **The credentials out of the agents' reach:** a runner under another Unix user, container or machine holds them, and
   agents can only hand it steps.
2. **An approval agents can't forge:** the runner starts a step only with a signature over its fingerprint from
   something only you hold, such as a passkey on your phone or laptop (not in a browser on the Tower's machine).

## What is kept

- The command, its texts, who clicked, when, and the exit code: 30 days, in the Tower's database. So no secret values in
  a command; read them where it runs (`$(…)`).
- **The output is never stored.** The panel reads the last lines from the pane while it exists; the next step or closing
  the pane ends that. `hide_output` keeps a step's output out of the panel altogether.
- Scripts the command names are shown for you to read; files that look private (`.env`, keys, "secret" in the name) and
  everything that isn't a script are listed by name only.

## Not the plan pane

The [plan pane](../README.md#plan-pane) shows what the *agent* does, with the status the agent reports. The steps panel
holds what *you* start, with the status measured from exit codes. A release is one line in the plan ("Release: steps in the
panel"), not a copy of the steps.
