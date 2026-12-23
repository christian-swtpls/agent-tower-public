# Dagu workflows beside a session

[Dagu](https://github.com/dagucloud/dagu) runs workflows written as YAML. With it, an agent starts a prepared procedure
(`agent-tower dagu open NAME --start --param NAME=VALUE`) and its page opens in the side panel: the steps, their logs, and
the question at the step that waits for the user, with the answer one click away. A tower without workflows shows nothing of this.

- **Who does what:** Dagu runs the steps and keeps the history. The panel (`browser/dagu-panel.js`) asks Dagu for the run
  on screen. The watcher (`src/agent_tower/dagu.py`) tells the session's tab, the agent and the phone when a run waits or ends.
- **On screen:** what the run was started with, every step with its time, and how long it took last time. Compared first with
  earlier runs that had the same first parameter, so put the one that matters most first.
- **Still to come:** below the timeline, the steps and items that have not started, in order, with their last time. A step that this
  run's inputs rule out (a `preconditions` entry on one of them) is left out; one that will ask the user says so. When the last whole run is known, the line also says about how many minutes are left (that run's
  worked time less this one's so far), or that this run already takes longer.
- **An agent never answers the question.** That is a convention, not a lock: whoever can reach Dagu's API can answer. For a yes
  that only the user can give, let the step ask on their phone: `docs/confirm.md`.
- **The question belongs to the run on screen:** it goes as soon as the page shows another one.
- **Several runs at once:** one button per run above the page, named by its first input ("map") or its workflow, in one
  row that scrolls sideways, with the panel's ✕ fixed at its right end. What waits for the user comes first. A new run
  comes on screen by itself only when the one there has ended. **Clear finished**, at the end of the row, puts the runs
  that ended away; one that went well leaves by itself after an hour, unless it is the newest. A run started in Dagu's
  page gets a button too.
- **The watcher** (one per session) follows all its runs for up to 7 days and ends when its session has had no tab for 10 minutes. It does not
  survive a reboot: open the workflow again (`agent-tower dagu open NAME`), and its run still going is picked up.
  `agent-tower dagu close [NAME]` takes the session's runs, or those of one workflow, out of the panel; they go on in Dagu.
- **Checked on Dagu 2.30.1.** The panel uses Dagu's `data-testid`s for the colours and the place of the question. If an update
  moves them, the question stands above the page instead.

## In the tower image

Dagu is in the image. It starts once there is a workflow, a `.yaml` file in `~/.config/agent-tower/workflows`; until then it
uses no memory (running, Dagu and its gate take about 280 MB). `TOWER_DAGU=off` in the env file keeps it off.

- **Where things are:** history (kept 30 days: `base.yaml`), logs and settings in `~/.local/share/dagu`; its output in `~/.local/share/agent-tower/dagu.log`
  and `dagu-gate.log`. All in the home volume.
- **What a step gets:** `HOME`, `PATH` and the sign-ins in the home folder, not the container's API keys. It starts in a folder of
  its own: set `working_dir`.
- **From a project's repo:** `workflows = "workflows"` at the repo in the seed links that folder's workflows here and keeps
  them current (`docs/seeds.md`). A link you make yourself works too. With one from a seed, Dagu runs on every tower of the project.
- **Workflows change as files only.** The page can start, stop and answer runs, not edit them.
- **Who gets in:** Dagu listens inside the container and wants a password that only its gate has (`docker/dagu.sh`,
  `docker/dagu.Caddyfile`). The browser comes through the tower's front door, behind its sign-in.
- **Recreating the container stops runs** that are going. Start them again.

## Beside another install

The tower reads Dagu's address from `AGENT_TOWER_DAGU_URL`, or else from the file `dagu-url` in its home, in the form
`http://127.0.0.1:PORT/apps/PORT`; the browser terminal serves it there like any web tab, behind the tower's sign-in.

1. Start Dagu on 127.0.0.1 with `DAGU_BASE_PATH=/apps/PORT`, where PORT is the gate's port, and a password (`DAGU_AUTH_MODE=basic`).
2. Put a small reverse proxy on PORT that adds the password and refuses a foreign `Host` or `Origin`. Dagu 2.30.1 accepts any
   host name, so without it a web page open in the same browser could reach it.
3. In Dagu's `config.yaml`: `permissions: {write_dags: false}`. Workflows then come from files only; answers still work.

## Facts about Dagu worth knowing

- A human task can be answered only once nothing else in the run runs.
- A second run can start while the first waits: scripts need their own check right before they change something.
- The exit handler does not run when a waiting run is stopped.
- Steps have no terminal. Retry repeats only what failed.
- One row per item: `action: dag.run` with `parallel`. The panel names each row by its first parameter.
