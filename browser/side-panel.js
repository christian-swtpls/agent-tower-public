// The place beside the terminal for panels that belong to the session on screen (questions-panel.js, runbook-panel.js).
// The terminal gives up width at its right and the panel fills it, wherever the terminal is (tabs on top or at the left,
// Chrome split beside it); a terminal too narrow to share is covered instead. One panel at a time. Above the terminal a
// row of pills, one per panel with something to say, opens them; the terminal gives up that row's height, so no pill
// ever covers its text. No terminal on screen, no panel and no row.
(() => {
  const terminal = document.getElementById('terminal-container')
  const NARROW = 760   // a terminal narrower than this is covered by the panel instead of sharing its width
  const ROW = 44       // the pill row above the terminal: the terminal gives up this much height while it shows
  const clients = []   // { name, panel, chip, ready(), chipText(), tone()?, draw(chip)?, covers(bool) }
  // A pill's colour says one thing: you = it waits for you (yellow), failed (red). Quiet ones are outlines at the right
  // end: quiet (the Dagu runs as dots), then score (red while falling). Ones that want something come first.
  const ORDER = { failed: 0, you: 1, quiet: 2, score: 3, falling: 3 }
  const row = Object.assign(document.createElement('div'), { className: 'side-row', hidden: true })
  row.setAttribute('role', 'toolbar')
  row.setAttribute('aria-label', 'This session')
  document.body.append(row)
  let front = null     // the one on screen, while it is ready
  // Each tab remembers the panel last opened in it (a pill click, or a panel that raised itself there). Coming back to
  // a tab opens that panel straight away. Its content may load a moment after the switch (the questions are fetched
  // per tab): meanwhile its place stays open and empty, and no other panel is shown in between. If it has nothing to
  // show after WAIT_MS (answered elsewhere), the next ready panel takes the place.
  const WAIT_MS = 2000
  const chosen = new Map()   // tab id -> client name
  let tabId = null
  let switchedAt = 0
  let taken = 0        // the width it takes from the terminal
  let lifted = false   // the terminal gave up ROW px for the pill row

  function place() {
    if (!terminal) return
    // Measured without the panel's share: in a window made narrow with the panel open that share can be all of it,
    // and a terminal of 0 px must not be taken for one that is off screen.
    const { width: given, marginLeft } = terminal.style
    if (taken) Object.assign(terminal.style, { width: '', marginLeft: '' })
    const measured = terminal.getBoundingClientRect()
    if (taken) Object.assign(terminal.style, { width: given, marginLeft })
    // Without the pill row's share either: the row sits in the room the terminal gave up at its top.
    const box = lifted && measured.width > 0 && measured.height > 0 ? new DOMRect(measured.left, measured.top - ROW, measured.width, measured.height + ROW) : measured
    const here = box.width > 0 && box.height > 0
    const full = box.width
    const wanted = clients.find(client => client.name === chosen.get(tabId))
    const loading = wanted && !wanted.ready() && wanted.chipText() && Date.now() - switchedAt < WAIT_MS
    if (wanted?.ready() || loading) front = wanted
    else if (!front?.ready()) front = clients.find(client => client.ready()) ?? null
    const width = here && front && full >= NARROW ? Math.round(Math.min(480, full * .46)) : 0
    for (const client of clients) if (client !== front || !here) client.panel.hidden = true
    if (here && front) {
      const { panel } = front
      panel.hidden = false
      let { top, bottom } = box
      const seen = window.visualViewport
      if (!width && seen && seen.scale < 1.05) {   // iOS lays its keyboard over the page: stay above it
        bottom = Math.min(bottom, seen.offsetTop + seen.height)
        top = bottom - Math.max(top, seen.offsetTop) < 360 ? seen.offsetTop : Math.max(top, seen.offsetTop)   // little room: over the tabs too
      }
      if (front.covered !== !width) {
        front.covered = !width
        panel.classList.toggle('questions-cover', front.covered)
        front.covers(front.covered)
      }
      const height = `${bottom - top}px`
      const typing = panel.style.height !== height && panel.contains(document.activeElement) && document.activeElement.matches('textarea')
      Object.assign(panel.style, { top: `${top}px`, height,
        left: `${box.left + full - (width || full)}px`, width: `${width || full}px` })
      if (typing) document.activeElement.scrollIntoView({ block: 'nearest' })
    }
    // The pill row: one pill per panel that has something to say, over the part of the terminal the panel leaves,
    // never over its text. The open panel's pill is ringed: it is that panel's tab.
    const shown = here ? clients.filter(client => client.chipText()) : []
    shown.sort((a, b) => ORDER[a.tone?.() ?? 'you'] - ORDER[b.tone?.() ?? 'you'] || clients.indexOf(a) - clients.indexOf(b))
    for (const client of clients) {
      const text = shown.includes(client) ? client.chipText() : ''
      client.chip.hidden = !text
      if (!text) continue
      if (client.draw) client.draw(client.chip)   // more than words (the Dagu dots)
      else if (client.chip.textContent !== text) client.chip.textContent = text
      client.chip.dataset.tone = client.tone?.() ?? 'you'
      client.chip.setAttribute('aria-pressed', String(client === front && !client.panel.hidden && Boolean(width)))
    }
    if (shown.map(client => client.chip).some((chip, i) => row.children[i] !== chip)) row.replaceChildren(...shown.map(client => client.chip))
    const rowOn = here && shown.length > 0 && !(front && !width)   // a covering panel (a phone) takes the whole height
    row.hidden = !rowOn
    if (rowOn) Object.assign(row.style, { top: `${box.top}px`, left: `${box.left}px`, width: `${full - width}px`, height: `${ROW}px` })
    if (here && rowOn !== lifted) {
      lifted = rowOn
      terminal.style.marginTop = lifted ? `${ROW}px` : ''
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // the terminal refits
    }
    if (here && width !== taken) {
      taken = width
      terminal.style.width = width ? `calc(100% - ${width}px)` : ''
      terminal.style.marginLeft = width ? '0' : ''   // ttyd centres it: the gap belongs at the right
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // the terminal refits
    }
  }

  // Refit xterm whenever the terminal's box really changed, not only on the one resize event above: that event can come
  // before the layout, before ttyd listens or while the page is hidden, and xterm then keeps its old width. tmux draws
  // the old width into the narrower box, and the panes at the right (a sign-in QR) end up under the panel.
  if (terminal) new ResizeObserver(() => { place(); window.term?.fit?.() }).observe(terminal)
  window.addEventListener('resize', place)
  for (const event of ['resize', 'scroll']) window.visualViewport?.addEventListener(event, place)

  window.sidePanel = {
    place,
    narrow: () => (terminal?.getBoundingClientRect().width ?? 0) + taken < NARROW,
    add(client) {
      client.covered = false
      client.name ??= String(clients.length)
      client.chip.classList.add('side-pill')
      client.chip.hidden = true
      clients.push(client)
      return { raise() { front = client; if (tabId) chosen.set(tabId, client.name) } }
    },
  }

  // The tab waits for you but no panel says why (a permission prompt, a question in the terminal): its dot is yellow, so
  // a yellow pill says it here too, with the tab's line. It has no panel; a click brings the terminal's prompt to you.
  // Silent while another pill already says the tab needs you (questions, a sign-in, a Dagu step).
  if (!terminal) return
  let tab = null
  const waits = Object.assign(document.createElement('section'), { hidden: true })
  const chip = Object.assign(document.createElement('button'), { type: 'button', hidden: true })
  document.body.append(waits, chip)
  const self = {
    name: 'needs-you', panel: waits, chip,
    ready: () => false,
    tone: () => 'you',
    chipText: () => {
      if (!tab?.needs_input) return ''
      if (clients.some(client => client !== self && (client.tone?.() ?? 'you') === 'you' && client.chipText())) return ''
      return String(tab.line ?? '').replace(/^[⏳■]\s*/u, '').trim() || 'Needs you'
    },
    covers() {},
  }
  window.sidePanel.add(self)
  chip.addEventListener('click', () => { window.term?.scrollToBottom?.(); window.term?.focus() })
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    const id = tab?.id ?? null   // before the panels' own listeners (this script loads first), so their place() knows the tab
    if (id !== tabId) { tabId = id; switchedAt = Date.now(); window.setTimeout(place, WAIT_MS + 50) }
    place()
  })
})()
