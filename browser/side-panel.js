// The place beside the terminal for panels that belong to the session on screen (questions, drafts, Dagu, sign-in,
// read aloud, score). The terminal gives up width at its right and the panel fills it, wherever the terminal is (tabs on
// top or at the left, Chrome split beside it); a terminal too narrow to share is covered instead. One panel at a time.
// Above the terminal a row of pills, one per panel with something to say, opens them; the terminal gives up that row's
// height, so no pill ever covers its text. The row stays above a panel that covers the terminal (a phone): a pill there
// changes to its panel, the open one's pill goes back to the terminal. A web tab's page (web-tabs.js, opencode's own web
// UI) shares its room the same way. Neither on screen, no panel and no row.
//
// Which panel is open is kept here, for every panel, in one place:
// - Each tab has a stack of the panels opened in it, the latest on top. The top one that has something to show for the
//   tab is on screen; closing it takes it off, and the one under it comes back. Switching tabs and reloading keep it
//   (sessionStorage, per browser tab).
// - A panel opens when the user asks (its pill, the tab menu, even for another tab) or when one of its items (a question
//   set, a draft, a Dagu run, a sign-in) is new to this browser, except over a narrow terminal someone types in: then
//   only its pill says it is there.
// - A panel only draws: update(tab, open) after every poll and every change, open = it is the one on screen.
(() => {
  const terminal = document.getElementById('terminal-container')
  // What the panels sit beside: the web tab's page while one shows, else the terminal.
  const page = () => document.body.classList?.contains('web-mode') ? document.querySelector('.web-view') : null
  let stage = terminal
  const watched = new Set([terminal])
  const NARROW = 760   // a terminal narrower than this is covered by the panel instead of sharing its width
  const ROW = 44       // the pill row above the terminal: the terminal gives up this much height while it shows
  // { name, panel, chip, chipText(tab), tone(tab)?, draw(chip, tab)?, items(tab)?, update(tab, open)?, covers(bool),
  //   acts()? = a tap on the pill does something of its own now, also while its panel is open }
  const clients = []
  const LITTLE = 360   // a covering panel lower than this (over a phone's keyboard) takes the room above it too
  // A pill's colour says one thing: you = it waits for you (yellow), failed (red). Quiet ones are outlines at the right
  // end: quiet (the Dagu runs as dots), then score (red while falling). Ones that want something come first.
  const ORDER = { failed: 0, you: 1, quiet: 2, score: 3, falling: 3 }
  const row = Object.assign(document.createElement('div'), { className: 'side-row', hidden: true })
  row.setAttribute('role', 'toolbar')
  row.setAttribute('aria-label', 'This session')
  document.body.append(row)

  const STATE = 'side-panels'
  let saved = {}
  try { saved = JSON.parse(sessionStorage.getItem(STATE) || '{}') } catch {}
  const stacks = new Map(Object.entries(saved.open ?? {}))   // tab id -> names of the panels opened there, latest last
  const known = new Set(saved.known ?? [])                  // 'panel:item' this browser tab has seen
  const save = () => {
    try { sessionStorage.setItem(STATE, JSON.stringify({ open: Object.fromEntries([...stacks].slice(-200)), known: [...known].slice(-1000) })) } catch {}
  }
  const stack = id => stacks.get(id) ?? []
  const push = (id, name) => {
    const names = [...stack(id).filter(n => n !== name), name]
    stacks.delete(id)   // to the end: the oldest tabs go first when the list is cut
    stacks.set(id, names)
    save()
  }
  const pull = (id, name) => { const rest = stack(id).filter(n => n !== name); if (rest.length) stacks.set(id, rest); else stacks.delete(id); save() }

  const waits = Object.assign(document.createElement('section'), { hidden: true })   // the stand-in panel of "Needs you", below
  let tab = null       // the tab on screen, from the last poll
  let front = null     // the panel on screen
  let focusFor = null  // a tab whose panel the user just opened: it takes the keyboard once it shows
  let syncing = false
  let taken = 0        // the width it takes from the terminal
  let lifted = false   // the terminal gave up ROW px for the pill row
  let ringed = ''      // the tab and panel whose pill was last brought into sight in the row
  const typing = () => Boolean(document.activeElement?.matches?.('#terminal-container textarea, .web-view iframe'))
  // The keyboard goes back to what the panel lay beside.
  const giveBack = () => { const frame = page()?.querySelector('iframe:not([hidden])'); if (frame) frame.focus(); else window.term?.focus() }
  const narrow = () => ((page() ?? terminal)?.getBoundingClientRect().width ?? 0) + taken < NARROW

  // OpenCode's page draws these panels in its own dock (agent_tower/dock.py). The tower says so (the tab's `dock`, its
  // fields then empty) only once the page has asked it, and a page that loads (a new tab, a reload, a laptop waking up)
  // takes seconds to get there: 2.6 s on the tower itself, longer over a slow line. Meanwhile the tab would show its
  // pills here, open a panel for each run new to this browser, and then drop them again. So a tab whose page is on
  // screen with the Tower's plugin trusted (the key opencode2_page.js sets, same origin) leaves them to the page: as
  // long as the tower says dock, and for DOCK_GRACE after the page came on screen or the tower last said so. A page
  // whose dock never comes (OpenCode asks to trust the plugin again) gets the panels back after that.
  const DOCKED = new Set(['questions', 'drafts', 'score', 'dagu', 'signin', 'needs-you'])
  const DOCK_GRACE = 30000
  const docked = new Map()   // tab id -> when its page came on screen or the tower last said dock
  let pageTab = null         // the tab whose page is on screen, as of the last check
  const trusted = t => {
    const url = String(t?.web ?? '')
    const port = url.match(/^\/apps\/([0-9]+)\//)?.[1]
    if (!port || !/[?&]session=ses_/.test(url)) return false
    try { return localStorage.getItem(`rune.plugin_trust:srv:${location.origin}/apps/${port}/agent-tower-dock`) !== null } catch { return false }
  }
  function inDock(t) {
    const on = Boolean(t && page())
    if (on && pageTab !== t.id) docked.set(t.id, Date.now())   // its page just came on screen (or back)
    pageTab = on ? t.id : null
    if (!on) return false
    if (t.dock) { docked.set(t.id, Date.now()); return true }
    return trusted(t) && Date.now() - (docked.get(t.id) ?? 0) < DOCK_GRACE
  }
  document.addEventListener('visibilitychange', () => {   // a page back from the background asks again from scratch
    if (document.visibilityState === 'visible' && pageTab) docked.set(pageTab, Date.now())
  })
  const offers = client => Boolean(tab && client.chipText(tab) && !(DOCKED.has(client.name) && inDock(tab)))

  // Work out which panel is open for the tab on screen, let every panel draw (or let go), then lay it all out.
  function sync() {
    if (syncing) return
    syncing = true
    try {
      if (tab) for (const client of clients) {
        const fresh = (client.items?.(tab) ?? []).map(key => `${client.name}:${key}`).filter(key => !known.has(key))
        if (!fresh.length) continue
        for (const key of fresh) known.add(key)
        // Never cover the terminal under someone's fingers; never open what OpenCode's dock shows (seen there: known).
        if (!(narrow() && typing()) && !(DOCKED.has(client.name) && inDock(tab))) push(tab.id, client.name)
        save()
      }
      const names = tab ? stack(tab.id) : []
      front = names.map(name => clients.find(client => client.name === name)).filter(Boolean).reverse().find(offers) ?? null
      for (const client of clients) client.update?.(tab, client === front)
      place()
      if (front && focusFor === tab?.id && !front.panel.hidden) {
        focusFor = null
        front.panel.focus({ preventScroll: true })
      }
    } finally {
      syncing = false
    }
  }

  function place() {
    if (!terminal) return
    const now = page() ?? terminal
    if (now !== stage) {   // from a terminal to a page or back: the one that left gets its room again
      Object.assign(stage.style, { width: '', marginLeft: '', marginTop: '' })
      stage = now
      taken = 0
      lifted = false
      if (!watched.has(stage)) { watched.add(stage); resized?.observe(stage) }
    }
    // Measured without the panel's share: in a window made narrow with the panel open that share can be all of it,
    // and a terminal of 0 px must not be taken for one that is off screen.
    const { width: given, marginLeft } = stage.style
    if (taken) Object.assign(stage.style, { width: '', marginLeft: '' })
    const measured = stage.getBoundingClientRect()
    if (taken) Object.assign(stage.style, { width: given, marginLeft })
    // Without the pill row's share either: the row sits in the room the terminal gave up at its top.
    const box = lifted && measured.width > 0 && measured.height > 0 ? new DOMRect(measured.left, measured.top - ROW, measured.width, measured.height + ROW) : measured
    const here = box.width > 0 && box.height > 0
    const full = box.width
    const width = here && front && full >= NARROW ? Math.round(Math.min(480, full * .46)) : 0
    const covering = Boolean(here && front && !width)
    const shown = here && tab ? clients.filter(offers) : []
    const offered = shown.length > 0
    let rowOn = offered      // the row is on screen
    let rowTop = box.top
    for (const client of clients) if (client !== front || !here) client.panel.hidden = true
    if (here && front) {
      const { panel } = front
      panel.hidden = false
      let { top, bottom } = box
      const seen = window.visualViewport
      if (covering && seen && seen.scale < 1.05) {   // iOS lays its keyboard over the page: stay above it
        bottom = Math.min(bottom, seen.offsetTop + seen.height)
        top = rowTop = Math.max(top, seen.offsetTop)
        if (bottom - top - ROW < LITTLE) rowOn = false        // little room: over the pills
        if (bottom - top < LITTLE) top = seen.offsetTop       // less still: over the tabs too
      }
      if (covering && rowOn) top += ROW
      if (front.covered !== covering) {
        front.covered = covering
        panel.classList.toggle('questions-cover', front.covered)
        front.covers(front.covered)
      }
      const height = `${bottom - top}px`
      const typing = panel.style.height !== height && panel.contains(document.activeElement) && document.activeElement.matches('textarea')
      Object.assign(panel.style, { top: `${top}px`, height,
        left: `${box.left + full - (width || full)}px`, width: `${width || full}px` })
      if (typing) document.activeElement.scrollIntoView({ block: 'nearest' })
    }
    // The pill row: one pill per panel that has something to say, over the part of the terminal the panel leaves (all
    // of it when the panel covers the terminal), never over its text. The open panel's pill is ringed: it is that
    // panel's tab.
    const tone = client => client.tone?.(tab) ?? 'you'
    shown.sort((a, b) => ORDER[tone(a)] - ORDER[tone(b)] || clients.indexOf(a) - clients.indexOf(b))
    for (const client of clients) {
      const text = shown.includes(client) ? client.chipText(tab) : ''
      client.chip.hidden = !text
      if (!text) continue
      if (client.draw) client.draw(client.chip, tab)   // more than words (the Dagu dots)
      else if (client.chip.textContent !== text) client.chip.textContent = text
      client.chip.dataset.tone = tone(client)
      client.chip.setAttribute('aria-pressed', String(client === front && !client.panel.hidden))
    }
    if (shown.map(client => client.chip).some((chip, i) => row.children[i] !== chip)) row.replaceChildren(...shown.map(client => client.chip))
    row.hidden = !rowOn
    if (rowOn) {
      Object.assign(row.style, { top: `${rowTop}px`, left: `${box.left}px`, width: `${full - width}px`, height: `${ROW}px` })
      const top = front ? `${tab.id}:${front.name}` : ''
      if (top !== ringed) {   // a row that scrolls: the pill of the panel that just opened is in sight
        ringed = top
        if (front) {
          const { offsetLeft: left, offsetWidth: wide } = front.chip
          if (left < row.scrollLeft) row.scrollLeft = left - 10
          else if (left + wide > row.scrollLeft + row.clientWidth) row.scrollLeft = left + wide + 10 - row.clientWidth
        }
      }
    }
    // The terminal keeps the row's room free also while a panel lies over the row: it needn't refit for a keyboard.
    if (here && offered !== lifted) {
      lifted = offered
      stage.style.marginTop = lifted ? `${ROW}px` : ''
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // the terminal refits
    }
    if (here && width !== taken) {
      taken = width
      stage.style.width = width ? `calc(100% - ${width}px)` : ''
      stage.style.marginLeft = width ? '0' : ''   // ttyd centres it: the gap belongs at the right
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // the terminal refits
    }
  }

  // A pill tapped while a panel covers the terminal: that panel goes, with those under it, so that ✕ on the next one
  // leads back to the terminal. The open panel's own pill does only that. Runs before the pill's own click listener.
  function tapped(client, event) {
    if (!tab || !front?.covered || front.panel.hidden) return
    const own = client === front
    if (own && client.acts?.()) return
    stacks.delete(tab.id)
    save()
    if (own || client.panel === waits) sync()   // else the pill's listener opens its panel
    if (!own) return
    event.stopImmediatePropagation()
    if (!window.matchMedia('(pointer: coarse)').matches) giveBack()
  }

  // Refit xterm whenever the terminal's box really changed, not only on the one resize event above: that event can come
  // before the layout, before ttyd listens or while the page is hidden, and xterm then keeps its old width. tmux draws
  // the old width into the narrower box, and the panes at the right (a sign-in QR) end up under the panel.
  const resized = terminal ? new ResizeObserver(() => { place(); window.term?.fit?.() }) : null
  resized?.observe(terminal)
  window.addEventListener('resize', place)
  for (const event of ['resize', 'scroll']) window.visualViewport?.addEventListener(event, place)

  window.sidePanel = {
    place,   // lay out again (a panel's content changed size); which panel is open stays
    sync,    // a panel's offer changed (loaded, answered, gone): work out again which one is open
    narrow,
    get tab() { return tab },
    add(client) {
      client.covered = false
      client.chip.classList.add('side-pill')
      client.chip.hidden = true
      client.chip.addEventListener('click', event => tapped(client, event), true)
      clients.push(client)
    },
    // Open a panel in a tab, by default the one on screen; for another tab it shows once that tab is selected.
    open(name, tabId = tab?.id, { focus = true } = {}) {
      if (!tabId) return
      push(tabId, name)
      if (focus) focusFor = tabId
      if (tabId === tab?.id) sync()
    },
    close(name) {
      if (!tab) return
      const client = clients.find(c => c.name === name)
      const focused = client?.panel.contains(document.activeElement)
      pull(tab.id, name)
      sync()
      if (focused && !window.matchMedia('(pointer: coarse)').matches) giveBack()
    },
    isOpen: name => front?.name === name && !front.panel.hidden,
  }

  // The tab waits for you but no panel says why (a permission prompt, a question in the terminal): its dot is yellow, so
  // a yellow pill says it here too, with the tab's line. It has no panel; a click brings the terminal's prompt to you.
  // Silent while another pill already says the tab needs you (questions, a sign-in, a Dagu step), and on a tab whose
  // OpenCode page shows the Tower's panels in its dock.
  if (!terminal) return
  const chip = Object.assign(document.createElement('button'), { type: 'button', hidden: true })
  document.body.append(waits, chip)
  const self = {
    name: 'needs-you', panel: waits, chip,
    tone: () => 'you',
    chipText: t => {
      if (!t?.needs_input || t.dock) return ''   // dock: OpenCode's page says it in its own pills (agent_tower/dock.py)
      if (clients.some(client => client !== self && (client.tone?.(t) ?? 'you') === 'you' && client.chipText(t))) return ''
      return String(t.line ?? '').replace(/^[⏳■]\s*/u, '').trim() || 'Needs you'
    },
    covers() {},
  }
  window.sidePanel.add(self)
  chip.addEventListener('click', () => { if (!page()) window.term?.scrollToBottom?.(); giveBack() })
  // This script loads before the panels, so this runs before their own listeners: they find the new tab here.
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    sync()
  })
})()
