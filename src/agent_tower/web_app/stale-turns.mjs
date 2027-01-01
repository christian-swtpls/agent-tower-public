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
//   - it has no open permission or question and no subagent still running.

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
  if (!last || last.type !== "idle") return false
  const ended = Number(last.time?.created)
  if (!Number.isFinite(ended) || now - ended < quietMs) return false
  if (tab) {
    if ((tab.pending ?? []).length) return false
    if ((tab.subagents ?? []).length) return false
    if (tab.lastEvent && now - tab.lastEvent < quietMs) return false
  }
  return true
}

/**
 * Find the stale turns and interrupt them. `api(path, body)` is the web app's OpenCode call (GET without a body).
 * Returns [{id, ended, cleared}] for what it found, for the log and the tests.
 */
export async function clearStaleTurns({ api, tabs, now = Date.now(), quietMs = QUIET_MS, log = () => {} }) {
  let active
  try { active = Object.keys((await api("/api/session/active"))?.data ?? {}) } catch { return [] }
  const found = []
  for (const id of active) {
    let last
    try { last = newest(await api(`/api/session/${id}/message?limit=1`)) } catch { continue }
    const tab = tabs.get(id)
    if (!isStale({ last, tab, now, quietMs })) continue
    const ended = Number(last.time.created)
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
