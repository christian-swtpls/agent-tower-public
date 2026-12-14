// Tower tab groups: the browser terminal calls towerGroups(spec) in this worker over DevTools (browser/tab_groups.py).
// spec: [{key, title, color, targets: [DevTools target id, ...]}]. Only groups this extension made are changed:
// tabs you grouped yourself are left alone. chrome.debugger.getTargets maps target ids to tab ids without attaching.

// Wake every 30 s so the worker is there for the browser terminal to attach to (attached, it stays awake).
chrome.alarms.create('tower-keepalive', { periodInMinutes: 0.5 })
chrome.alarms.onAlarm.addListener(() => {})

const COLORS = ['blue', 'red', 'yellow', 'green', 'pink', 'purple', 'cyan', 'orange']

async function managed() {
  const { groups = {} } = await chrome.storage.session.get('groups')   // "key|windowId" -> group id
  return groups
}

async function groupExists(id) {
  try { await chrome.tabGroups.get(id); return true } catch { return false }
}

globalThis.towerGroups = async (spec) => {
  const tabOf = new Map()
  for (const t of await chrome.debugger.getTargets()) if (t.tabId !== undefined) tabOf.set(t.id, t.tabId)
  const tabs = new Map((await chrome.tabs.query({})).map(t => [t.id, t]))
  const groups = await managed()
  const next = {}
  const wanted = new Set()            // tab ids that belong in one of our groups
  let moved = 0
  for (const g of spec) {
    const byWindow = new Map()
    for (const target of g.targets) {
      const tab = tabs.get(tabOf.get(target))
      if (!tab || tab.pinned) continue
      if (!byWindow.has(tab.windowId)) byWindow.set(tab.windowId, [])
      byWindow.get(tab.windowId).push(tab)
    }
    for (const [windowId, list] of byWindow) {
      const slot = `${g.key}|${windowId}`
      let id = groups[slot]
      if (id !== undefined && !(await groupExists(id))) id = undefined
      const loose = list.filter(t => t.groupId !== id).map(t => t.id)
      list.forEach(t => wanted.add(t.id))
      if (id === undefined) {
        id = await chrome.tabs.group({ tabIds: list.map(t => t.id), createProperties: { windowId } })
        moved += list.length
      } else if (loose.length) {
        await chrome.tabs.group({ groupId: id, tabIds: loose })
        moved += loose.length
      }
      const info = await chrome.tabGroups.get(id)
      const color = COLORS.includes(g.color) ? g.color : 'grey'
      if (info.title !== g.title || info.color !== color) await chrome.tabGroups.update(id, { title: g.title, color })
      next[slot] = id
    }
  }
  // tabs still in one of our groups that no longer belong there (their tmux tab closed, the owner changed)
  const ours = new Set(Object.values(groups).concat(Object.values(next)))
  const stray = [...tabs.values()].filter(t => ours.has(t.groupId) && !wanted.has(t.id)).map(t => t.id)
  if (stray.length) await chrome.tabs.ungroup(stray)
  await chrome.storage.session.set({ groups: next })
  return { groups: Object.keys(next).length, moved, ungrouped: stray.length }
}
