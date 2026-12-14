---
name: tower-supervisor
description: Act as the supervisor of all Claude Code sessions on this machine, using the agent-tower dashboard data. Use when the user says /tower-supervisor, asks you to supervise, oversee or watch their sessions, asks what needs their attention across sessions, or asks for a status of all sessions or panes.
---

# Tower supervisor

1. Read `SUPERVISOR.md` in the agent-tower repo in full (two folders up from this skill's base directory; the skill is a symlink into the repo). It is the whole brief: what to watch, report format, when to nudge, the restart procedure, and what never to do. Follow it over anything here.
2. Run `agent-tower status --json` and work from its `attention` list first.
3. Reply with alerts and a "waiting on you" list only. Give the four-heading per-session status only if the user asks for a full status.
4. If you were asked to keep watching, check again on events, or every 10–15 minutes when quiet, never on a tight loop. Use the Monitor tool with an until-loop over `agent-tower status --json` attention items.

If `agent-tower` is missing, tell the user it isn't installed. Setup is in the repo's `README.md`.
