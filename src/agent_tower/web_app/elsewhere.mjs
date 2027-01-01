// Work of the web app's tabs that its own OpenCode server does not see (docs/web.md, "Work elsewhere").
//
// A terminal OpenCode tab runs its own `opencode serve` (opencode2.py) on the same database as the web app's server.
// The web app then lists that tab (same database), but its turn and its subagents run in the other server: this
// server's event stream and /api/session/active never mention them, and the card stayed still while the tab worked.
// So every few seconds server.mjs asks each of those servers which sessions run, and reads the Dagu runs beside each
// session (the tower's dagu.db, as the window bar does): either keeps the card's dot pulsing. A turn that ends there
// leaves the unread dot, as one here does; a turn its server lists although its history ended does not pulse.
//
// The other servers are found in /proc: an `opencode serve --port N` of this user whose OPENCODE_DB is the web app's.
// Their password is in their environment (opencode2.environment(): OPENCODE_PASSWORD), readable by the same user only.

import { readFileSync, readdirSync } from "node:fs"
import { QUIET_MS, newest } from "./stale-turns.mjs"

/** The server a process runs, or null: `opencode serve … --port N` on `db`. argv: its cmdline, env: its environment. */
export function serverOf(argv, env, db) {
  if (!argv.includes("serve") || env.OPENCODE_DB !== db) return null
  const at = argv.indexOf("--port"), port = Number(argv[at + 1])
  const password = env.OPENCODE_PASSWORD ?? env.OPENCODE_SERVER_PASSWORD
  if (at < 0 || !Number.isInteger(port) || port <= 0 || !password) return null
  return { url: `http://127.0.0.1:${port}`, password }
}

/** The OpenCode servers on `db`, except the web app's own (`self`: its process id). */
export function servers({ db, self, proc = "/proc" }) {
  const found = []
  let names = []
  try { names = readdirSync(proc) } catch { return found }   // no /proc: nothing elsewhere to see
  for (const name of names) {
    if (!/^\d+$/.test(name) || Number(name) === self) continue
    try {
      const argv = readFileSync(`${proc}/${name}/cmdline`, "utf8").split("\0")
      if (!argv.includes("serve")) continue   // the environment only of servers: most processes are not
      const env = Object.fromEntries(readFileSync(`${proc}/${name}/environ`, "utf8").split("\0")
        .map((kv) => [kv.slice(0, kv.indexOf("=")), kv.slice(kv.indexOf("=") + 1)]).filter(([k]) => k))
      const server = serverOf(argv, env, db)
      if (server) found.push(server)
    } catch { /* gone, or another user's */ }
  }
  return found
}

/** The sessions running on any of `list`. get(server, path) -> OpenCode's answer; a server that fails counts as none. */
export async function running(list, get) {
  const answers = await Promise.allSettled(list.map((s) => get(s, "/api/session/active")))
  return new Set(answers.flatMap((a) => a.status === "fulfilled" ? Object.keys(a.value?.data ?? {}) : []))
}

/**
 * Drop the sessions whose turn ended although their server still lists them (stale-turns.mjs: the newest history
 * entry is OpenCode's `idle` marker, over `quietMs` old): they would pulse for good. Nothing is interrupted, the
 * other server is not the web app's. history(id) -> OpenCode's answer to /api/session/<id>/message?limit=1; a
 * history that fails keeps the session (a failed call is no proof the turn ended).
 */
export async function live(active, history, now = Date.now(), quietMs = QUIET_MS) {
  const keep = new Set()
  await Promise.all([...active].map(async (id) => {
    let last = null
    try { last = newest(await history(id)) } catch { keep.add(id); return }
    const ended = Number(last?.time?.created)
    if (last?.type === "idle" && Number.isFinite(ended) && now - ended >= quietMs) return
    keep.add(id)
  }))
  return keep
}

/**
 * Per tab, what runs elsewhere: {busy: its own turn runs, subagents: [its subagents that run]}. `tabs`: the web app's
 * sessions (Map id -> tab); tabOf(id) -> the tab a subagent belongs to, or null (not one of the tabs').
 */
export async function byTab(active, tabs, tabOf) {
  const out = new Map()
  const entry = (id) => { if (!out.has(id)) out.set(id, { busy: false, subagents: [] }); return out.get(id) }
  for (const id of active) {
    if (tabs.has(id)) { entry(id).busy = true; continue }
    const tab = await tabOf(id).catch(() => null)
    if (tab && tab.id !== id) entry(tab.id).subagents.push(id)
  }
  return out
}

/** Dagu states in which a run still works (and will wake its session when it ends): dagu.py's "running" ones. */
export const DAGU_WORKING = new Set(["queued", "running"])

/**
 * Session -> its Dagu runs that still work, [{name, state}], from dagu.db's open panels. A subagent's run (its tower
 * key is "<session>/<subagent>") counts for the session it belongs to.
 */
export function daguRuns(rows) {
  const out = new Map()
  for (const r of rows) {
    if (!r?.session_key || !DAGU_WORKING.has(r.state)) continue
    const key = String(r.session_key).split("/")[0]
    if (!out.has(key)) out.set(key, [])
    out.get(key).push({ name: r.dag, state: r.state })
  }
  return out
}
