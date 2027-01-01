// A turn OpenCode still lists as running after it ended (docs/web.md, "Stale turns").
//
// OpenCode keeps the sessions it runs in memory (GET /api/session/active). When a turn's end gets lost there, the
// session stays "running" for good although its history says the turn ended: the chat page holds every new message on
// "Waiting to send..." (it sends only to an idle session), a reload asks the same server and gets the same answer, and
// the tower's own messages (web_tabs.send_when_idle) wait up to 4 h. Seen 2027-01-01 on a phone; only a restart of the
// web app's OpenCode server cleared it.
//
// A session counts as stale only when all of this holds, so a turn that really runs is never touched:
//   - OpenCode lists it in /api/session/active;
//   - the newest entry of its history is OpenCode's own "idle" marker (the turn ended; a newer prompt is not stale);
//   - that marker is older than `quietMs`, and no event for the session came in for `quietMs`;
//   - it has no open permission or question and no subagent still running;
//   - it is one of the web app's tabs (a subagent or an untracked session has no record of its events, so it is
//     never touched: the bug only hurts tabs, whose messages it holds).
// Each stale turn (session + the `idle` marker it ended on) is interrupted once: when the interrupt does not clear it,
// the log says so once instead of every 30 s. Whether an interrupt clears it is not yet proven on a real occurrence.

export const QUIET_MS = 60_000

/** The newest history entry: OpenCode answers newest first. */
export const newest = (history) => (Array.isArray(history?.data) ? history.data[0] : null) ?? null

/**
 * Is this active session's turn stale?
 * @param {object} p
 * @param {object|null} p.last      newest history entry ({type, time: {created}})
 * @param {object|undefined} p.tab  the web app's record of the session ({pending, subagents, lastEvent})
 * @param {number} p.now
 * @param {number} [p.quietMs]
 */
export function isStale({ last, tab, now, quietMs = QUIET_MS }) {
  if (!tab || busyTab({ tab, now, quietMs })) return false
  if (!last || last.type !== "idle") return false
  const ended = Number(last.time?.created)
  return Number.isFinite(ended) && now - ended >= quietMs
}

/** A tab that waits on something or still gets events: never stale, whatever its history says. */
const busyTab = ({ tab, now, quietMs }) =>
  (tab.pending ?? []).length > 0 || (tab.subagents ?? []).length > 0 || (tab.lastEvent && now - tab.lastEvent < quietMs)

/**
 * Find the stale turns and interrupt them. `api(path, body)` is the web app's OpenCode call (GET without a body).
 * `tried` (id -> the `idle` marker's time) keeps across calls which turns were interrupted already; pass the same Map
 * each time. Returns [{id, ended, cleared}] for what it interrupted, for the log and the tests.
 */
export async function clearStaleTurns({ api, tabs, tried = new Map(), now = Date.now(), quietMs = QUIET_MS, log = () => {} }) {
  let active
  try { active = Object.keys((await api("/api/session/active"))?.data ?? {}) } catch { return [] }
  for (const id of tried.keys()) if (!active.includes(id)) tried.delete(id)
  const found = []
  for (const id of active) {
    const tab = tabs.get(id)
    if (!tab || busyTab({ tab, now, quietMs })) continue   // no history call for a turn that visibly runs
    let last
    try { last = newest(await api(`/api/session/${id}/message?limit=1`)) } catch { continue }
    if (!isStale({ last, tab, now, quietMs })) continue
    const ended = Number(last.time.created)
    if (tried.get(id) === ended) continue   // interrupted once already; logged then
    tried.set(id, ended)
    log(`stale active ${id}: history idle since ${new Date(ended).toISOString()}, tower status ${tab?.status ?? "unknown"}; interrupting`)
    let cleared = false
    try {
      await api(`/api/session/${id}/interrupt`, {})
      cleared = !Object.hasOwn((await api("/api/session/active"))?.data ?? {}, id)
    } catch (e) { log(`stale active ${id}: interrupt failed: ${e.message}`) }
    log(`stale active ${id}: ${cleared ? "cleared" : "still listed as running"}`)
    found.push({ id, ended, cleared })
  }
  return found
}
