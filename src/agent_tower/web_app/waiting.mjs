// A turn that only waits (docs/web.md, "Waiting turns").
//
// OpenCode calls a turn busy for as long as a tool of it runs. A shell command that loops on `sleep` until the machine
// is less loaded, or waits for a lock with `flock`, keeps the turn busy for minutes while nothing happens, and the
// card's dot pulsed as if the agent worked (seen 2027-01-02: impl-5 waited on `while load >= 10; do sleep 20; done`).
// Such a turn gets its own state, "waiting": a still dot and "⏸ waiting · <command>", no pulse.
//
// A turn counts as waiting only when all of this holds, so real work never loses its pulse:
//   - its newest history entry is an unfinished answer whose last part is a `shell` tool that runs (the model is not
//     writing: that is work, whatever the processes do);
//   - the session's tool processes in /proc (children of an `opencode-pty` with OPENCODE_SESSION_ID=<session>, and
//     everything under them) end only in waiting programs (WAITERS): every leaf of those trees is a sleep, a flock
//     waiting for its lock, and so on. One leaf that does something (node, jest, ssh, gcloud, curl) keeps the pulse;
//   - that held at two checks in a row (Settle): a loop that works and sleeps by turns does not flicker.

import { readFileSync, readdirSync } from "node:fs"

/** Programs that only wait while they are a leaf of a tool's process tree (a flock with a child holds the lock). */
export const WAITERS = new Set(["sleep", "flock", "inotifywait", "tail"])

/** pid -> {ppid, comm} of every process, from /proc/<pid>/stat ("pid (comm) state ppid ..."; comm may hold spaces). */
export function processes(proc = "/proc") {
  const out = new Map()
  let names = []
  try { names = readdirSync(proc) } catch { return out }
  for (const name of names) {
    if (!/^\d+$/.test(name)) continue
    try {
      const stat = readFileSync(`${proc}/${name}/stat`, "utf8")
      const open = stat.indexOf("("), close = stat.lastIndexOf(")")
      if (open < 0 || close < open) continue
      const ppid = Number(stat.slice(close + 2).split(" ")[1])
      out.set(Number(name), { ppid, comm: stat.slice(open + 1, close) })
    } catch { /* gone meanwhile */ }
  }
  return out
}

/** The environment of a process as an object ({} when it is gone or another user's). */
export function environ(pid, proc = "/proc") {
  try {
    return Object.fromEntries(readFileSync(`${proc}/${pid}/environ`, "utf8").split("\0")
      .map((kv) => [kv.slice(0, kv.indexOf("=")), kv.slice(kv.indexOf("=") + 1)]).filter(([k]) => k))
  } catch { return {} }
}

/**
 * Session id -> the programs at the leaves of its tool processes, e.g. {ses_x: ["sleep"]}. `table`: processes();
 * env(pid) -> its environment. Only tool processes count: the direct children of an `opencode-pty` that carry
 * OPENCODE_SESSION_ID, and what runs under them (MCP servers and watchers started elsewhere are not a tool).
 */
export function leavesBySession(table, env) {
  const children = new Map()
  for (const [pid, p] of table) {
    if (!children.has(p.ppid)) children.set(p.ppid, [])
    children.get(p.ppid).push(pid)
  }
  const out = new Map()
  for (const [pid, p] of table) {
    if (table.get(p.ppid)?.comm !== "opencode-pty") continue
    const sid = env(pid).OPENCODE_SESSION_ID
    if (!sid) continue
    const leaves = out.get(sid) ?? []
    const stack = [pid], seen = new Set()
    while (stack.length) {
      const at = stack.pop()
      if (seen.has(at)) continue
      seen.add(at)
      const kids = children.get(at) ?? []
      if (!kids.length) leaves.push(table.get(at).comm)
      else stack.push(...kids)
    }
    out.set(sid, leaves)
  }
  return out
}

/** The command of the shell tool a turn waits on, or null: the newest history entry is an unfinished answer whose
 *  last part is a running `shell` tool. `last`: newest history entry (stale-turns.mjs newest). */
export function runningShell(last) {
  if (last?.type !== "assistant" || last.time?.completed) return null
  const parts = Array.isArray(last.content) ? last.content : []
  const tail = parts[parts.length - 1]
  if (tail?.type !== "tool" || tail.name !== "shell" || tail.state?.status !== "running") return null
  return String(tail.state?.input?.command ?? "").replace(/\s+/g, " ").trim().slice(0, 120) || "a command"
}

/** Leaves that only wait: at least one, and every one a WAITERS program. */
export const onlyWaits = (leaves) => Array.isArray(leaves) && leaves.length > 0 && leaves.every((c) => WAITERS.has(c))

/**
 * Two checks in a row before the state changes either way. see(id, sample) -> the settled answer for `id`, where
 * sample is what this check found (a command string when waiting, else null).
 */
export class Settle {
  constructor(needed = 2) { this.needed = needed; this.state = new Map() }
  see(id, sample) {
    const s = this.state.get(id) ?? { shown: null, streak: 0, lastKind: null }
    const kind = sample ? "wait" : "work"
    s.streak = kind === s.lastKind ? s.streak + 1 : 1
    s.lastKind = kind
    if (kind === "work" && s.streak >= this.needed) s.shown = null
    else if (kind === "wait" && (s.shown || s.streak >= this.needed)) s.shown = sample
    this.state.set(id, s)
    return s.shown
  }
  forget(keep) { for (const id of this.state.keys()) if (!keep.has(id)) this.state.delete(id) }
}
