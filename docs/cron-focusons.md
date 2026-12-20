# Cron jobs and focusons

## Contents
- [Definitions](#definitions): the words used below
- [The model](#the-model): job, runs, notes, focusons, actions, decisions
- [Config: what a job may do](#config-what-a-job-may-do): `jobs.toml`, field by field, with types
- [State: what is happening](#state-what-is-happening): `cron-state.json`
- [Focuson states](#focuson-states): open, muted, working, done, closed
- [Evidence](#evidence): what a do action must return
- [Built-in actions](#built-in-actions): ✓ Done and 🎯 Work on it, on every open focuson, and the handover
- [Rules](#rules): the principles the code follows

## Definitions
- **job**: a scheduled agent task (`jobs.toml`). It works in the background and surfaces only what needs the user.
- **run**: one execution of a job, in its own session. It ends with a report.
- **focuson**: the unit of the user's attention: one thing a job needs them for ("Reply to Jason about the cube").
  The only thing a job puts in front of the user (Tower control, Waiting on you).
- **action**: a way to answer a focuson: `do` (an agent carries it out), `link` (opens a page), `drop` (not for me).
- **action type**: an action as the job's config defines it; a run instantiates it on a focuson.
- **decision**: the user's answer: a click on an action, a staged (maybe edited) draft, a nudge for a new draft.
- **evidence**: what a do action returns: a summary, a link to see the result, optionally a preview.
- Value kinds: **enum** (a fixed set, the Tower acts on it), **value** (structured, checked by code: cron, URL, id,
  number, bool), **label** (short text shown on screen, display only), **prose** (free text read only by an agent).

## The model

```
Job (config)  ──┬── Runs        status (ok · warn · fail) + headline + summary   → "is it healthy?"
                ├── Notes       the job's own memory for its next run          → never shown as units
                ├── Job actions actions about no single focuson (a dashboard)
                └── Focusons    the only thing surfaced to the user            → Waiting on you
                     └── Actions ── Decisions ── evidence
```

Jobs emit focusons; the user answers them. Everything else is the job's business.

## Config: what a job may do

`~/.config/agent-tower/jobs.toml`, one `[[job]]` table each. Written by the user (by hand, the form, or
`cron_jobs add`).

| Field | Kind | Read by | Meaning |
|---|---|---|---|
| `name` | value | Tower, UI | `[A-Za-z0-9 _.-]`, at most 40 |
| `when` | value | Tower | cron, local time |
| `paused` | value | Tower | bool |
| `mode` | enum | Tower | `open` (a fresh session per run) · `resume` (one long session) |
| `folder` / `session` | value | Tower | where an `open` run starts / the session a `resume` job types into |
| `model` | value | Tower | alias or model id |
| `prompt` | prose | run | the task: what to look at and how to judge it. Nothing about buttons or reporting |
| `notify` | enum | Tower | `new` (push when a focuson opens; default) · `alerts` (only warn and fail) · `never` |
| `free_actions` | value | Tower | bool: may runs offer actions that are not one of the types |
| `focusons.noun` | label | UI | what one is about: "thread", "problem", "PR" |
| `focusons.id` | prose | run | how to key one so it is the same across runs: "the thread's permalink" |
| `focusons.raise` | prose | run | when to raise one |
| `focusons.skip` | prose | run | what never to raise |
| `actions[]` | | | the action types, at most 12: |
| `.type` | value | Tower, run | `[a-z0-9_-]`, at most 24, unique |
| `.label` | label | UI | button text, at most 60 |
| `.kind` | enum | Tower | `do` · `link` · `drop` |
| `.scope` | enum | Tower, run | `focuson` (default: on each focuson) · `job` (once, on the job) |
| `.when` | prose | run | when to offer it |
| `.instruction` | prose | the run that carries it out | the fixed part (`do`), put before the run's specifics |
| `.yields` | label | UI, run | what a `do` produces ("draft", "finding", "PR"): its evidence must link to it |
| `.draft` | value | Tower, run | bool: the run writes the text now; the user reads, edits and stages it |
| `.url` | value | Tower, UI | the fixed page of a `link` |

## State: what is happening

`~/.local/share/agent-tower/cron-state.json`, per job. Written by runs, the user's clicks and the Tower.

| Part | Written by | Holds |
|---|---|---|
| runs | each run | at, session, status, headline (one line), summary |
| notes | each run, or the user | the handover for the next run |
| focusons | runs raise them; the Tower merges and owns their state | see below |
| job actions | runs | actions of scope `job` |
| decisions | the user's clicks | which focuson and action, the draft as staged, status, result (evidence) |
| job mute | the user | until a time, or until the job's picture changes |

A focuson as a run reports it:

| Field | Kind | Meaning |
|---|---|---|
| `id` | value | stable across runs (a permalink, a problem line), at most 120 |
| `what` | label | one line: what the user needs to do, "Reply to Jason: the cube metrics as marts?" |
| `why` | label | optional: why it is on them |
| `by` | value | optional deadline, ISO time |
| `url` | value | where the user sees it (the thread) |
| `actions[]` | | at most 4: `{type, instruction (the specifics), draft (the text), until, primary}` |

## Focuson states

The Tower owns the state; a run only raises a focuson or leaves it out.

| State | Whose move | Shown | Next |
|---|---|---|---|
| **open** | the user's | Waiting on you, counted, pushed | act → working · mute → muted · drop → closed |
| **muted** | nobody's, for a while | in the "🔕 N muted" fold | time up, it changes, unmute → open · drop → closed |
| **working** | the agent's | Waiting on you, with a spinner | the evidence comes back → done (failed → open, with the error) |
| **done** | the user's, to check | its evidence, for an hour, then in the job's history | raised again with a new `what` → open |
| **closed** | nobody's | hidden, remembered 14 days | raised again: after a drop only if its `what` changed; otherwise → open |

Fields beside the state: `muted_until` (a time, or until it changes) and `closed_by` (`user` · `deadline` · `run`).
A focuson the run leaves out closes (`run`), unless it is working or done. One past its `by` closes (`deadline`).

## Evidence

Every `do` action returns evidence, as the report of the run that carried it out:

| Field | Kind | Meaning |
|---|---|---|
| `summary` | label | one line: what was done ("Draft staged in #growth-ai under Jason's question") |
| `link` | value | where to see it: the thread, the PR, the doc |
| `preview` | prose | optional: the text itself (a Slack draft has no link of its own) |
| `status` | enum | `ok` · `fail` |

No link: the focuson links to the session that did the work. Failed: the focuson opens again with the error, and
the action is a Retry.

## Built-in actions

Every open focuson has two actions of its own, whatever the patrol's config says.

| Action | Click | Then |
|---|---|---|
| ✓ Done | the user handled it themselves | done ("You marked it done"); it comes back only if its `what` changes |
| 🎯 Work on it | a new tab ("⏰ 🎯 subject", in the patrols group, never tidied away) with a fresh Claude in the patrol's folder; its first prompt is a brief: the focuson, its offered actions and draft, the patrol's summary and notes | working (`working_by: session`): off Waiting on you, under its patrol as "in session · go to tab"; patrol runs leave it alone |

A work session ends in one of three ways:

- It reports `cron_jobs(action="report", name, decision=N, status, message, url, preview, summary)`: evidence, and
  the focuson is done (`fail`: open again with the reason). Its `summary` is the **handover**: what was done, what is
  open or awaited, what to watch. It is stored on the evidence, not as the patrol's summary, and the patrol's next run
  reads it with the decision ("took it on in a session — result: … — its handover: …").
- Its tab closes without a report: the focuson opens again, with "worked on in a session, not finished" and a link to
  that session (checked each minute by the scheduler).
- The user clicks ✓ Done.

A report that is only evidence leaves the patrol's headline, summary and run log alone.

## Rules
1. A job surfaces only focusons. Health is one line per job (the run's status and headline); the rest is notes.
2. Code never parses prose. The Tower acts only on enums and values; prose is only for agents.
3. Config is what a job may do; state is what is happening. Each button is defined once: as an action type.
4. A click is the user's go for exactly that action. A draft is staged word for word as approved.
5. Every `do` returns evidence; there is always something to click to see what happened.
6. Cron runs do not show in Overview's "Needs you": their output reaches the user as focusons.
