# Scored objectives (design, not built yet)

A long-running agent drifts: it waits when it could work, stops one step short, or declares done without the proof. A
**scored objective** gives it a number that goes up only when the work really moves, and keeps that number in front of
it, and of the user, for as long as the job runs. The Tower already knows when a session works, waits or idles, can wake
it on a schedule, and has panels beside it. This note adds the missing part: a score per session, computed by a
command the job brings along.

It started as a prototype on one team's tower: a Stop/UserPromptSubmit/PostToolUse hook that scored a standing
implementer agent on its board cards (claimed → PR → tests green → proof → handed to review). Over two days it found
that the parts that make it work are generic, and only the scorer is not.

## Words

- **Objective:** what a session is held to, with a scorer. `implementer`, `staging-queue`, `migrate-tables`.
- **Unit:** one piece of the objective the scorer can score on its own: an issue, a release, a batch, a table. A
  session holds several units at once (an implementer working three issues in parallel).
- **Scorer:** a command the objective names. Given a unit, it prints one JSON object (below). It reads the world
  (GitHub, a queue, a database); it never reads the Tower's state and never changes anything.
- **Session score:** the sum of the scores of the session's units, minus idle and beat penalties. Shown with its
  trajectory.

## Who does what

| The Tower (generic) | The scorer (the job's own) |
|---|---|
| keeps each session's objective, units, scores and trajectory (DB) | decides what a unit is worth now, and what is next |
| runs the scorer: after relevant tool calls, on the beat, at the end of a turn; others in turn | its rules and their tests |
| feeds one score line into the agent's context | the wording of `hint` (the next step, for the agent) |
| books idle time; a missing beat costs | |
| the beat: a recurring wake-up in the Cron tab | |
| the Score panel and a status-line segment | |
| carries units over when a tab is restarted under the same name | |

## The scorer contract

`<scorer> <unit> --json` → exit 0 and one object on stdout:

```json
{
  "unit": "backend#3013",
  "name": "backend #3013",
  "url": "https://github.com/acme/backend/issues/3013",
  "score": 40,
  "max": 100,
  "state": "Building",
  "next": "proof",
  "hint": "deploy to a test box and post the proof page",
  "waiting": null,
  "done": false,
  "dropped": false,
  "penalties": [{"key": "skipped-review", "points": -25, "why": "visible change skipped Review on test"}]
}
```

- `score` is the unit's whole score now, not a delta. The Tower computes deltas and trajectories.
- `next: null` with `done: true` = the unit is at its stop; `waiting` (a string) = it waits on someone, which stretches
  the idle grace; `dropped` = abandoned on purpose, kept at its last `score` (the scorer decides, 0 is usual).
- Optional input the Tower passes: `--pushes N --deploys N`, counts it saw in the transcript for this unit (only if the
  objective asks for them, below). Anything else the scorer finds itself.
- A scorer that fails, times out (default 60 s) or prints no JSON leaves the last score in place and is shown as stale.

## Declaring an objective

Either a session registers it:

```
agent_register(objective="…", scorer="~/.claude/skills/scorecard/scorecard issue", beat="5m")
agent_objective_unit(unit="backend#3013")       # claim a unit; also: agent-tower objective claim backend#3013
```

or a skill ships `scored.json` beside its `SKILL.md`, and loading the skill registers it:

```json
{
  "objective": "implementer",
  "scorer": "./scorecard issue",
  "beat": {"working": "5m", "waiting": "30m"},
  "idle": {"grace": "10m", "grace_waiting": "35m", "step": "10m", "points": -1},
  "no_beat": -10,
  "claim": [
    {"bash": "board-move\\s+(?<unit>(?:app|backend)#\\d+|\\d+)\\s+building\\b"},
    {"bash": "-b\\s+issue/(?<unit>\\d+)-", "prefix": "backend#"},
    {"agent_prompt": "-b\\s+issue/(?<unit>\\d+)-", "prefix": "backend#"}
  ],
  "count": {"pushes": ["tool:mcp__agent-tower__ask_user", "tool:mcp__agent-tower__notify_user"]},
  "skip_if_skill": ["staging-gatekeeper", "release"]
}
```

`claim` patterns are a convenience for agents that would forget to claim: the explicit call always works. A session
with a `skip_if_skill` skill loaded is a supervisor of the objective, not a worker, and is not scored.

## What the agent sees

One line, on every real prompt, after a scorer result that changed a score, and at least every 10 minutes of a long turn
(PostToolUse, so a turn of an hour still sees it):

```
Score · session 448 (backend #3013 40, backend #2969 0, backend #3008 100, …) · 349 ▃▁▁█▇▇█ 448 · now backend #3013:
40 (0 → 40) · next: deploy to a test box and post the proof page · report with `agent-tower objective --md`
```

Blocking a Stop until the score moves is possible (`decision: block`) but off by default: the prototype ran
report-only and logged would-be blocks first, which caught six scoring bugs that would each have blocked wrongly.

## The beat and idle

- The beat is a Cron-tab job of the session (`*/5` while a unit has a `next`, `*/30` while all wait), prompt
  `agent-tower objective` (prints the line and the next step). The Tower sets it on `agent_register` and swaps the
  interval itself; agents in the prototype got the create/delete order wrong.
- Idle: from a Stop with no background work and no open question until the next real prompt, minus the grace, every
  `step` costs `points`. A session waiting on the user (open `ask_user`) is not idle.

## The Score panel

A sidebar panel in the browser terminal, beside questions and drafts (preview of the layout: one session's total and
delta, a 24 h line chart, units grouped Working / At their stop / Waiting, a unit opens to its `why`, trajectory and
link; ←/→ other scored sessions). The status line gets `▲448 ▃▁█▇`. In a plain terminal: `agent-tower objective --pane`.

## Data

Migration N+1: `objectives(session_key, name, scorer, config_json, registered_at)`,
`objective_units(session_key, unit, score, state, next, hint, waiting, done, dropped, payload_json, scored_at)`,
`objective_points(session_key, at, unit, score)` (trajectory, kept 30 days). Carry-over: a new session whose tab has the
name of an earlier one with the same objective takes over its units (marked `carried_from`) and its idle total.

## Out of scope

- Comparing agents or ranking them. A score is for the agent and its user, per job.
- Scorers that write. Moving a card or closing an issue stays the agent's job, where the user can see it.

## Open questions

1. Units across sessions: two agents claiming the same unit. Proposal: both score it, the panel shows the overlap.
2. Should `max` be required, so the panel can show progress bars instead of raw numbers?
3. Blocking: per objective (`"block": true` in `scored.json`) once the would-block log is clean for a day?
