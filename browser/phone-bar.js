// The compact phone bar (screens up to 599 px wide), modelled on mobile Chrome: no tab strip. One bar holds Home, the
// open session (name, state, model, what it does), a machine meter and a session count. Swipe the bar sideways for
// the previous or next session, down (or tap the count) for the session grid: every session as a card with its last
// lines, the ones that need you on top. The meter opens the machine sheet: CPU, RAM and disk over the last hour and
// who uses them. A session that starts needing you shows a banner under the bar. Notifications stay on: no bell here.
// The tab strip stays in the page, hidden; switching, menus and the Chrome and cron tabs go through its buttons.
(() => {
  const narrow = window.matchMedia('(max-width: 599px)')
  const toolbar = document.querySelector('.phone-terminal-toolbar')
  const strip = document.querySelector('.phone-tabs')
  if (!toolbar || !strip) return
  const session = new URLSearchParams(location.search).getAll('arg')[0] || ''
  const sessionQuery = session ? `session=${encodeURIComponent(session)}` : ''
  const HISTORY_S = 3600
  let windows = []
  let peeks = {}
  let history = []   // {t, cpu, mem, disk}, newest last: the server's last hour (window_bar.py remember_load)
  let lastLoad = null
  let byTab = null

  function h(tag, props = {}, ...children) {
    const element = document.createElement(tag)
    for (const [key, value] of Object.entries(props)) {
      if (key === 'class') element.className = value
      else if (key.startsWith('on')) element.addEventListener(key.slice(2), value)
      else if (value !== undefined && value !== null && value !== false) element.setAttribute(key, value === true ? '' : value)
    }
    // Text with marks (✕ ⏰ 🌐 …) is drawn with the Tower's icons.
    element.append(...children.flat().filter(child => child !== null && child !== undefined && child !== false)
      .map(child => child instanceof Node ? child : TowerIcons.text(String(child))))
    return element
  }
  const tabName = window => `${window.index} ${TowerIcons.name(window.name)}`
  const svg = (tag, attrs) => {
    const element = document.createElementNS('http://www.w3.org/2000/svg', tag)
    for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value)
    return element
  }
  const sessions = () => windows.filter(window => !window.home)
  const tabButton = id => strip.querySelector(`button[data-window="${CSS.escape(id)}"]`)
  const model = window => (window.models ?? []).filter(name => !name.startsWith('🌐')).map(name => name.replace(/^Claude /, '').replace(/ \| (\d+K)$/, '')).join(' · ')
  const state = window => window.long_wait ? 'long-wait' : window.needs_input ? 'needs' : window.state === 'working' ? 'working'
    : window.unread ? 'unread' : 'idle'
  // A tab's colour (its own, or its group's), as on the strip: 0 violet, 1 pink, 2 cyan, 3 orange, 4 green.
  const colorOf = window => window.group_color ?? window.color
  const colorClass = window => Number.isInteger(colorOf(window)) ? ` pb-color pb-color-${colorOf(window)}` : ''
  const STATE_WORDS = { 'long-wait': 'Waiting on you a long time', needs: 'Needs you', working: 'Working', unread: 'Finished a turn', idle: 'Idle' }
  function go(id) {
    tabButton(id)?.click()
  }

  // ---------------------------------------------------------------- the bar

  const waitingBadge = h('span', { class: 'pb-count-badge pb-home-badge', hidden: true })
  const home = h('button', { type: 'button', class: 'pb-home', 'aria-label': 'Tower control', onclick: () => strip.querySelector('.phone-tab-home')?.click() },
    h('img', { src: '/icon.svg', alt: '' }), waitingBadge)
  // The rows of "Waiting on you" in Tower control, as a badge on the logo (tower-control.js sends it with each poll).
  document.addEventListener('tower-control:waiting', event => {
    const n = event.detail || 0
    waitingBadge.hidden = !n
    waitingBadge.textContent = n > 9 ? '9+' : String(n || '')
    home.setAttribute('aria-label', n ? `Tower control, ${n} waiting on you` : 'Tower control')
  })
  const currentName = h('span', { class: 'pb-current-name' })
  const currentDot = h('span', { class: 'pb-dot', 'aria-hidden': 'true' })
  const currentSub = h('span', { class: 'pb-current-sub' })
  const currentDoing = h('span', { class: 'pb-current-sub pb-current-doing' })
  const current = h('button', { type: 'button', class: 'pb-current', 'aria-haspopup': 'dialog' },
    h('span', { class: 'pb-current-top' }, currentName, currentDot), currentSub, currentDoing)
  const meterBars = Object.fromEntries(['cpu', 'mem', 'disk'].map(key => [key, h('span', { class: 'pb-meter-bar' })]))
  const meter = h('button', { type: 'button', class: 'pb-meter', 'aria-haspopup': 'dialog' },
    ...Object.values(meterBars).map(bar => h('span', { class: 'pb-meter-slot' }, bar)))
  const countNumber = h('span', { class: 'pb-count-box' })
  const countBadge = h('span', { class: 'pb-count-badge', hidden: true })
  const count = h('button', { type: 'button', class: 'pb-count', 'aria-haspopup': 'dialog' }, countNumber, countBadge)
  const compactBar = h('div', { class: 'pb-bar' }, home, current, meter, count)
  toolbar.append(compactBar)

  function renderBar() {
    const chrome = document.body.classList.contains('chrome-mode')
    const active = windows.find(window => window.active)
    if (chrome) {
      TowerIcons.set(currentName, '🌐 Chrome')
      TowerIcons.set(currentSub, 'Tap for sessions')
      TowerIcons.set(currentDoing, '\u00a0')
      currentDot.dataset.state = ''
      current.className = 'pb-current'
    } else if (active && !active.home) {
      TowerIcons.set(currentName, (active.cron ? '⏰ ' : '') + tabName(active))
      // As a tab on the desktop strip: the name, then what it wants (else the model), then what runs now.
      TowerIcons.set(currentSub, (active.needs_input && active.line) || model(active) || STATE_WORDS[state(active)])
      TowerIcons.set(currentDoing, active.doing || STATE_WORDS[state(active)])
      currentDot.dataset.state = state(active)
      current.className = 'pb-current' + colorClass(active)
    } else {
      TowerIcons.set(currentName, 'Tower control')
      TowerIcons.set(currentSub, 'Tap for sessions')
      TowerIcons.set(currentDoing, '\u00a0')
      currentDot.dataset.state = ''
      current.className = 'pb-current'
    }
    current.setAttribute('aria-label', `${currentName.textContent}. ${currentSub.textContent}. ${currentDoing.textContent.trim()}. Show all sessions`)
    const all = sessions()
    const waiting = all.filter(window => window.needs_input && !window.active)
    countNumber.textContent = all.length > 99 ? '∞' : String(all.length)
    countBadge.hidden = !waiting.length
    countBadge.textContent = String(waiting.length)
    countBadge.classList.toggle('pb-long', waiting.some(window => window.long_wait))
    count.setAttribute('aria-label', `${all.length} sessions${waiting.length ? `, ${waiting.length} need you` : ''}. Show all`)
  }

  // Swipe the bar: sideways for the previous or next session, down for the grid. A swipe is not a tap.
  let swipe = null
  let swiped = false
  compactBar.addEventListener('pointerdown', event => {
    if (event.isPrimary) swipe = { x: event.clientX, y: event.clientY, id: event.pointerId }
  })
  compactBar.addEventListener('pointerup', event => {
    if (!swipe || swipe.id !== event.pointerId) return
    const dx = event.clientX - swipe.x
    const dy = event.clientY - swipe.y
    swipe = null
    if (Math.abs(dx) > 50 && Math.abs(dx) > 2 * Math.abs(dy)) {
      const list = sessions()
      const at = list.findIndex(window => window.active)
      const next = list[(at + (dx < 0 ? 1 : -1) + list.length) % list.length]
      if (next) go(next.id)
      swiped = true
    } else if (dy > 40 && dy > 2 * Math.abs(dx)) {
      openGrid()
      swiped = true
    }
  })
  compactBar.addEventListener('click', event => {
    if (swiped) {
      swiped = false
      event.stopPropagation()
      event.preventDefault()
    }
  }, true)
  compactBar.addEventListener('pointercancel', () => { swipe = null })
  // Hold the open session's chip for its tab menu, as on a tab of the strip; a tap still shows the grid.
  let chipHold = 0
  let chipHeld = false
  let chipStart = null
  const cancelChipHold = () => { window.clearTimeout(chipHold); chipStart = null }
  current.addEventListener('pointerdown', event => {
    chipHeld = false
    cancelChipHold()
    if (!event.isPrimary || event.button !== 0) return
    const active = sessions().find(window => window.active)
    if (!active) return
    chipStart = { x: event.clientX, y: event.clientY, id: event.pointerId }
    chipHold = window.setTimeout(() => {
      chipStart = null
      chipHeld = true
      navigator.vibrate?.(10)
      tabButton(active.id)?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }))
    }, 500)
  })
  current.addEventListener('pointermove', event => {
    if (chipStart?.id === event.pointerId && Math.hypot(event.clientX - chipStart.x, event.clientY - chipStart.y) > 10) cancelChipHold()
  })
  for (const type of ['pointerup', 'pointercancel', 'pointerleave']) current.addEventListener(type, cancelChipHold)
  current.addEventListener('contextmenu', event => event.preventDefault())
  current.addEventListener('click', () => {
    if (chipHeld) { chipHeld = false; return }
    openGrid()
  })
  count.addEventListener('click', () => openGrid())

  // ---------------------------------------------------------------- the grid

  const grid = h('dialog', { class: 'pb-sheet pb-grid', 'aria-label': 'Sessions' })
  document.body.append(grid)
  let peekTimer = 0
  // The grid redraws on every session update and preview refresh (every 1-2.5 s). Redrawing under a finger swaps the
  // card it pressed for a new one, so the tap never becomes a click and a hold can lose its card: wait until the
  // finger is up and its click has landed, then redraw once.
  let pressing = false
  let redrawLater = false
  let releaseTimer = 0
  grid.addEventListener('pointerdown', () => { pressing = true; window.clearTimeout(releaseTimer) }, true)
  for (const type of ['pointerup', 'pointercancel']) {
    window.addEventListener(type, () => {
      if (!pressing) return
      window.clearTimeout(releaseTimer)
      releaseTimer = window.setTimeout(() => {
        pressing = false
        if (redrawLater) refreshGrid()
      }, 400)
    }, true)
  }
  grid.addEventListener('close', () => { pressing = false; redrawLater = false; window.clearTimeout(releaseTimer) })
  function refreshGrid() {
    redrawLater = false
    if (!grid.open || drag) return
    if (pressing) { redrawLater = true; return }
    renderGrid()
  }
  async function loadPeeks() {
    try {
      const response = await fetch(`/tmux-windows?${sessionQuery}${sessionQuery ? '&' : ''}peek=1`, { cache: 'no-store' })
      if (response.ok) peeks = await response.json()
    } catch {}
    refreshGrid()
  }
  function openGrid() {
    renderGrid()
    if (!grid.open) grid.showModal()
    loadPeeks()
    window.clearInterval(peekTimer)
    peekTimer = window.setInterval(() => { if (grid.open && !document.hidden) loadPeeks() }, 2500)
  }
  grid.addEventListener('close', () => window.clearInterval(peekTimer))
  grid.addEventListener('click', event => { if (event.target === grid) grid.close() })
  const pick = id => { grid.close(); go(id) }
  // The tab menu opened from a card brings the grid back when it closes (a tab closed, renamed, recoloured, or
  // nothing done), unless what was picked leads somewhere else: a new tab, the page view, questions, a workflow.
  const tabMenu = document.querySelector('dialog.phone-tab-menu')
  const LEAVES_GRID = new Set(['web-view', 'questions', 'drafts', 'dagu', 'close-learnings'])
  let menuFromGrid = false
  let leftGrid = false
  tabMenu?.addEventListener('click', event => {
    const action = event.target.closest('[data-action]')?.dataset.action
    if (menuFromGrid && LEAVES_GRID.has(action)) leftGrid = true
  })
  tabMenu?.querySelector('.phone-tab-new')?.addEventListener('submit', () => { if (menuFromGrid) leftGrid = true })
  tabMenu?.addEventListener('close', () => {
    if (!menuFromGrid) return
    const back = !leftGrid && narrow.matches
    menuFromGrid = false
    leftGrid = false
    if (back) window.setTimeout(openGrid, 0)   // after the menu's own close handler has moved focus
  })
  function openTabMenu(id, closing = false) {
    grid.close()
    menuFromGrid = true
    tabButton(id)?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }))
    if (closing) tabMenu?.querySelector('.phone-tab-options [data-action="close"]')?.click()
  }
  // Hold a card to lift it, then drag it to move the tab (as on the strip); hold without moving for its menu.
  let drag = null
  function holdCard(card, id) {
    let lift = 0
    let menuTimer = 0
    let start = null
    const reset = () => {
      window.clearTimeout(lift)
      window.clearTimeout(menuTimer)
      start = null
    }
    card.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.target.closest('.pb-card-x')) return
      start = { x: event.clientX, y: event.clientY, id: event.pointerId }
      lift = window.setTimeout(() => {
        drag = { id, card, pointer: start.id, x: start.x, y: start.y, moved: false, target: null, after: false }
        card.classList.add('pb-lifted')
        try { card.setPointerCapture(start.id) } catch {}
        navigator.vibrate?.(10)
      }, 280)
      menuTimer = window.setTimeout(() => {
        if (drag?.moved) return
        endDrag(false)
        card.dataset.held = '1'
        openTabMenu(id)
      }, 650)
    })
    card.addEventListener('pointermove', event => {
      if (!drag && start && Math.hypot(event.clientX - start.x, event.clientY - start.y) > 10) reset()   // a scroll
      if (!drag || drag.card !== card || event.pointerId !== drag.pointer) return
      const dx = event.clientX - drag.x
      const dy = event.clientY - drag.y
      if (!drag.moved && Math.hypot(dx, dy) < 8) return
      drag.moved = true
      window.clearTimeout(menuTimer)
      card.style.transform = `translate(${dx}px, ${dy}px) scale(1.04)`
      card.style.pointerEvents = 'none'
      const under = document.elementFromPoint(event.clientX, event.clientY)?.closest('.pb-card')
      card.style.pointerEvents = ''
      for (const other of grid.querySelectorAll('.pb-drop-before, .pb-drop-after')) other.classList.remove('pb-drop-before', 'pb-drop-after')
      drag.target = under && under !== card ? under : null
      if (drag.target) {
        const box = drag.target.getBoundingClientRect()
        drag.after = event.clientX > box.left + box.width / 2
        drag.target.classList.add(drag.after ? 'pb-drop-after' : 'pb-drop-before')
      }
    })
    const finish = event => {
      reset()
      if (drag?.card === card && event.pointerId === drag.pointer) endDrag(event.type === 'pointerup')
    }
    card.addEventListener('pointerup', finish)
    card.addEventListener('pointercancel', finish)
    card.addEventListener('click', event => {
      if (card.dataset.held || card.dataset.dragged) {
        delete card.dataset.held
        delete card.dataset.dragged
        event.preventDefault()
        return
      }
      if (event.target.closest('.pb-card-x')) { openTabMenu(id, true); return }
      pick(id)
    })
  }
  // While a card is lifted the page must not scroll under the finger.
  grid.addEventListener('touchmove', event => { if (drag) event.preventDefault() }, { passive: false })
  async function endDrag(drop) {
    const current = drag
    drag = null
    if (!current) return
    current.card.classList.remove('pb-lifted')
    current.card.style.transform = ''
    for (const other of grid.querySelectorAll('.pb-drop-before, .pb-drop-after')) other.classList.remove('pb-drop-before', 'pb-drop-after')
    if (current.moved) current.card.dataset.dragged = '1'
    if (!drop || !current.moved || !current.target) return
    // Where it lands, as the server wants it: the tab it goes before (null: the end).
    const ids = windows.map(window => window.id)
    const targetId = current.target.dataset.window
    const order = ids.filter(id => id !== current.id)
    const at = order.indexOf(targetId) + (current.after ? 1 : 0)
    const before = order[at] ?? null
    if (before === ids[ids.indexOf(current.id) + 1]) return   // dropped where it was
    order.splice(at, 0, current.id)
    windows = order.map(id => windows.find(window => window.id === id))   // show it at once; the next refresh confirms
    renderGrid()
    try {
      const response = await fetch('/tmux-windows', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ window: current.id, action: 'reorder', before, ...(session ? { session } : {}) }),
      })
      if (!response.ok) throw new Error((await response.json()).error || 'Could not move the tab')
    } catch (error) {
      window.towerStatus?.set(error.message, 'error')
    }
  }
  function renderGrid() {
    const all = sessions()
    const waiting = all.filter(window => window.needs_input)
    const chromeTab = strip.querySelector('.phone-chrome-tab')
    const cronTab = strip.querySelector('.phone-cron-tab')
    const head = h('div', { class: 'pb-sheet-head' },
      h('div', { class: 'pb-switch', role: 'group', 'aria-label': 'Show' },
        h('button', { type: 'button', 'aria-pressed': 'true' }, `Sessions ${all.length}`),
        chromeTab ? h('button', { type: 'button', onclick: () => { grid.close(); chromeTab.click() } }, 'Chrome') : null,
        cronTab ? h('button', { type: 'button', onclick: () => { grid.close(); cronTab.click() } }, 'Patrols') : null),
      h('button', { type: 'button', class: 'pb-done', onclick: () => grid.close() }, 'Done'))
    const needs = waiting.length ? [
      h('p', { class: 'pb-label pb-label-needs' }, `Needs you · ${waiting.length}`),
      ...waiting.map(window => h('div', { class: `pb-needs pb-state-${state(window)}` },
        h('div', { class: 'pb-needs-top' }, h('strong', {}, tabName(window)),
          h('span', {}, window.long_wait ? 'a long time' : '')),
        h('p', {}, window.line || 'Needs your input'),
        h('pre', {}, (peeks[window.id] ?? []).slice(-4).join('\n')),
        h('button', { type: 'button', class: 'pb-go', onclick: () => pick(window.id) }, 'Open')))] : []
    const cards = all.map(window => {
      const card = h('button', { type: 'button', class: `pb-card pb-state-${state(window)}${colorClass(window)}`, 'aria-current': window.active ? 'page' : null,
        'aria-label': `${tabName(window)}, ${STATE_WORDS[state(window)]}` },
        h('span', { class: 'pb-card-head' }, h('span', { class: 'pb-dot', 'data-state': state(window), 'aria-hidden': 'true' }),
          h('span', { class: 'pb-card-name' }, window.cron ? '⏰ ' : null, tabName(window)),
          h('span', { class: 'pb-card-x', role: 'button', tabindex: '-1', 'aria-label': `Close ${tabName(window)}`, title: 'Close…' }, '✕')),
        h('span', { class: 'pb-card-peek', 'aria-hidden': 'true' }, (peeks[window.id] ?? []).join('\n')),
        h('span', { class: 'pb-card-foot' }, model(window) || (window.shell ? 'shell' : '')))
      card.dataset.window = window.id
      holdCard(card, window.id)
      return card
    })
    const plus = strip.querySelector('.phone-tab-plus')
    const scroll = grid.querySelector('.pb-grid-body')?.scrollTop ?? 0
    grid.replaceChildren(head, h('div', { class: 'pb-grid-body' }, ...needs,
      h('p', { class: 'pb-label' }, 'All sessions'), h('div', { class: 'pb-cards' }, ...cards)),
      plus ? h('button', { type: 'button', class: 'pb-new', onclick: () => { grid.close(); plus.click() } }, '+ New session') : null)
    grid.querySelector('.pb-grid-body').scrollTop = scroll
  }

  // ---------------------------------------------------------------- the meter and the machine sheet

  const machine = h('dialog', { class: 'pb-sheet pb-machine', 'aria-label': 'Machine' })
  document.body.append(machine)
  machine.addEventListener('click', event => { if (event.target === machine) machine.close() })
  const level = value => value >= 90 ? 'high' : value >= 75 ? 'raised' : ''
  async function loadSystem() {
    try {
      const response = await fetch('/system-load', { cache: 'no-store' })
      if (!response.ok) return
      const data = await response.json()
      lastLoad = data
      for (const key of ['cpu', 'mem', 'disk']) {
        meterBars[key].style.height = `${Math.max(8, Math.min(100, data[key]))}%`
        meterBars[key].dataset.level = level(data[key])
      }
      meter.setAttribute('aria-label', `CPU ${data.cpu}%, RAM ${data.mem}%, disk ${data.disk}%. Show the machine`)
      if (machine.open) renderMachine()
    } catch {}
  }
  async function loadHistory() {
    try {
      const response = await fetch('/system-load?history=1', { cache: 'no-store' })
      if (!response.ok) return
      const data = await response.json()
      const offset = Date.now() / 1000 - data.now   // the server's clock against ours
      history = data.samples.map(point => ({ ...point, t: point.t + offset }))
    } catch {}
    if (machine.open) renderMachine()
  }
  async function loadByTab() {
    try {
      const response = await fetch(`/system-load?by=tab${sessionQuery ? '&' + sessionQuery : ''}`, { cache: 'no-store' })
      if (response.ok) byTab = await response.json()
    } catch {}
    if (machine.open) renderMachine()
  }
  let byTabTimer = 0
  meter.addEventListener('click', () => {
    renderMachine()
    machine.showModal()
    loadByTab()
    loadHistory()
    window.clearInterval(byTabTimer)
    byTabTimer = window.setInterval(() => { if (machine.open && !document.hidden) { loadByTab(); loadHistory() } }, 5000)
  })
  machine.addEventListener('close', () => window.clearInterval(byTabTimer))
  function spark(key) {
    const box = svg('svg', { viewBox: '0 0 100 30', preserveAspectRatio: 'none', 'aria-hidden': 'true', class: 'pb-spark' })
    box.append(svg('line', { x1: 0, x2: 100, y1: 30 - 0.3 * 75, y2: 30 - 0.3 * 75, class: 'pb-spark-limit' }))
    const now = Date.now() / 1000
    const points = history.map(point => `${(100 * (1 - (now - point.t) / HISTORY_S)).toFixed(2)},${(30 - 0.3 * point[key]).toFixed(2)}`)
    if (points.length > 1) box.append(svg('polyline', { points: points.join(' '), class: 'pb-spark-line' }))
    return box
  }
  const gb = value => `${value < 10 ? value.toFixed(1) : Math.round(value)} GB`
  function renderMachine() {
    const last = lastLoad
    const minutes = history.length > 1 ? Math.max(1, Math.round((Date.now() / 1000 - history[0].t) / 60)) : 0
    const gauge = (key, name, detail) => h('div', { class: 'pb-gauge', 'data-level': last ? level(last[key]) : '' },
      h('span', { class: 'pb-label' }, name), h('strong', {}, last ? `${last[key]}%` : '…'), h('span', {}, detail), spark(key))
    const rows = []
    if (byTab) {
      const total = byTab.mem_gb[1]
      const list = [...byTab.tabs.filter(tab => tab.here).map(tab => ({ ...tab, go: tab.id })),
        { ...byTab.chrome, name: '🌐 Chrome' }, ...(byTab.elsewhere ? [{ ...byTab.elsewhere, name: 'Other workspaces' }] : []),
        { ...byTab.rest, name: 'Everything else' }].sort((a, b) => b.mem_gb - a.mem_gb)
      for (const row of list.slice(0, 8)) {
        const name = windows.find(window => window.id === row.id)
        const label = name ? tabName(name) : row.name
        rows.push(h(row.go ? 'button' : 'div', { type: row.go ? 'button' : null, class: 'pb-use-row',
          onclick: row.go ? () => { machine.close(); go(row.go) } : null },
          h('span', { class: 'pb-use-name' }, label), h('span', { class: 'pb-use-cpu' }, `${row.cpu.toFixed(1)}%`),
          h('span', { class: 'pb-use-bar' }, h('span', { style: `width:${Math.min(100, 100 * row.mem_gb / total).toFixed(1)}%` })),
          h('span', { class: 'pb-use-mem' }, gb(row.mem_gb))))
      }
    }
    const disk = []
    if (byTab && !byTab.measuring && byTab.folders.length) {
      const used = byTab.disk_gb[0]
      for (const folder of byTab.folders.slice(0, 4)) {
        disk.push(h('div', { class: 'pb-use-row' }, h('span', { class: 'pb-use-name' }, folder.path),
          h('span', { class: 'pb-use-bar' }, h('span', { style: `width:${(100 * folder.gb / used).toFixed(1)}%` })),
          h('span', { class: 'pb-use-mem' }, gb(folder.gb))))
      }
    }
    const oldLoad = document.querySelector('.phone-terminal-load')
    machine.replaceChildren(
      h('div', { class: 'pb-sheet-head' }, h('strong', { class: 'pb-title' }, 'Machine'),
        h('button', { type: 'button', class: 'pb-done', onclick: () => machine.close() }, 'Done')),
      h('div', { class: 'pb-gauges' },
        gauge('cpu', 'CPU', last ? `${last.cpus} cores · load ${last.load[0]}` : ''),
        gauge('mem', 'RAM', last ? `${last.mem_gb[0]} of ${last.mem_gb[1]} GB` : ''),
        gauge('disk', 'Disk', last ? `${last.disk_gb[0]} of ${last.disk_gb[1]} GB` : '')),
      h('p', { class: 'pb-note' }, minutes >= 55 ? 'Last hour. Dashed line: 75 %.'
        : minutes ? `Last ${minutes} min (measured while a tower page is open). Dashed line: 75 %.`
          : 'The lines fill in while a tower page is open. Dashed line: 75 %.'),
      h('div', { class: 'pb-use-head' }, h('span', { class: 'pb-label' }, 'By session'), h('span', { class: 'pb-label' }, 'CPU · RAM')),
      h('div', { class: 'pb-use' }, ...(rows.length ? rows : [h('p', { class: 'pb-note' }, 'Measuring…')])),
      h('span', { class: 'pb-label' }, last ? `Disk · ${last.disk_gb[0]} of ${last.disk_gb[1]} GB` : 'Disk'),
      h('div', { class: 'pb-use' }, ...(disk.length ? disk : [h('p', { class: 'pb-note' }, byTab?.measuring ? 'Still measuring folders…' : 'Measuring…')])),
      oldLoad ? h('button', { type: 'button', class: 'pb-wide', onclick: () => { machine.close(); oldLoad.click() } }, 'All rows and folders…') : null)
  }
  loadSystem()
  window.setInterval(() => { if (!document.hidden) loadSystem() }, 3000)

  // ---------------------------------------------------------------- the banner

  const banner = h('div', { class: 'pb-banner', role: 'status', hidden: true })
  document.body.append(banner)
  let bannerTimer = 0
  let bannerFor = null     // the session the banner shows
  let seenWaiting = null   // ids that needed input at the last refresh; null until the first one (no banner on load)
  function showBanner(tab) {
    bannerFor = tab
    banner.replaceChildren(
      h('div', { class: 'pb-banner-top' }, h('span', { class: 'pb-dot', 'data-state': state(tab), 'aria-hidden': 'true' }),
        h('strong', {}, tabName(tab)),
        h('button', { type: 'button', class: 'pb-banner-x', 'aria-label': 'Dismiss', onclick: hideBanner }, '✕')),
      h('p', {}, tab.line || 'Needs your input'),
      h('button', { type: 'button', class: 'pb-go', onclick: () => { hideBanner(); go(tab.id) } }, 'Open'))
    banner.hidden = false
    window.clearTimeout(bannerTimer)
    bannerTimer = window.setTimeout(hideBanner, 12000)
  }
  function hideBanner() {
    banner.hidden = true
    bannerFor = null
  }
  // Swipe the banner up to put it away; it waits in the grid.
  let bannerStart = null
  banner.addEventListener('pointerdown', event => { bannerStart = event.clientY })
  banner.addEventListener('pointerup', event => {
    if (bannerStart !== null && bannerStart - event.clientY > 30) hideBanner()
    bannerStart = null
  })
  function checkBanner() {
    const waiting = sessions().filter(window => window.needs_input)
    const ids = new Set(waiting.map(window => window.id))
    if (narrow.matches && seenWaiting) {
      const fresh = waiting.find(window => !seenWaiting.has(window.id) && !window.active)
      if (fresh) showBanner(fresh)
    }
    if (bannerFor && (!ids.has(bannerFor.id) || windows.find(tab => tab.id === bannerFor.id)?.active)) hideBanner()
    seenWaiting = ids
  }

  // ---------------------------------------------------------------- wiring

  function applyMode() {
    document.body.classList.toggle('phone-compact', narrow.matches)
    if (!narrow.matches) {
      for (const dialog of [grid, machine]) if (dialog.open) dialog.close()
      hideBanner()
    }
    window.dispatchEvent(new Event('resize'))   // the terminal refits to the new bar height
  }
  narrow.addEventListener('change', applyMode)
  applyMode()
  document.addEventListener('phone-tabs:windows', event => {
    windows = event.detail ?? []
    renderBar()
    checkBanner()
    refreshGrid()
  })
  new MutationObserver(renderBar).observe(document.body, { attributeFilter: ['class'] })
})()
