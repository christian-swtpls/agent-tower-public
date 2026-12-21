// One "Chrome" tab that shows the shared Chrome's real window: a live picture of the desktop session
// (/desktop/frame) with mouse, touch and keys sent back (/desktop/input). Chrome's own tabs, address bar
// and dialogs (passkeys, autofill, permissions) all work. Agents drive the same Chrome over DevTools.
(() => {
  const bar = document.querySelector('.phone-tabs')
  const toolbar = document.querySelector('.phone-terminal-toolbar')
  const tabsEnd = document.querySelector('.phone-tabs-end')
  if (!bar || !toolbar) return

  const tab = document.createElement('button')
  tab.type = 'button'
  tab.className = 'phone-chrome-tab'
  tab.innerHTML = 'Chrome<span class="phone-chrome-windows" role="button" hidden></span>'
  tab.prepend(TowerIcons.icon('globe'), ' ')
  tab.title = 'Shared Chrome window'
  const windowsBadge = tab.querySelector('.phone-chrome-windows')
  bar.insertBefore(tab, tabsEnd)
  // Chrome beside the terminal: tmux tabs keep working on the left, Chrome stays on the right.
  // Off for now (it doesn't work well yet): no button, no shortcut, and a remembered split is not restored.
  const SPLIT_ENABLED = false
  const splitToggle = document.createElement('button')
  splitToggle.type = 'button'
  splitToggle.className = 'phone-chrome-split-toggle'
  splitToggle.replaceChildren(TowerIcons.icon('split'))
  splitToggle.title = 'Show Chrome beside the terminal (Ctrl+Alt+B)'
  splitToggle.setAttribute('aria-label', 'Chrome beside the terminal')
  splitToggle.setAttribute('aria-pressed', 'false')
  if (SPLIT_ENABLED) bar.insertBefore(splitToggle, tabsEnd)

  const view = document.createElement('section')
  view.className = 'chrome-view'
  view.hidden = true
  view.innerHTML = `
    <img class="chrome-screen" alt="Chrome window" draggable="false">
    <textarea class="chrome-keys" aria-label="Type into Chrome" autocomplete="off" autocapitalize="off"
              spellcheck="false"></textarea>
    <p class="chrome-message" hidden></p>`
  toolbar.after(view)
  const divider = document.createElement('div')
  divider.className = 'chrome-split-divider'
  divider.setAttribute('role', 'separator')
  divider.setAttribute('aria-orientation', 'vertical')
  divider.title = 'Drag to resize; double-click for half and half'
  divider.hidden = true
  view.after(divider)
  const screen = view.querySelector('.chrome-screen')
  const keys = view.querySelector('.chrome-keys')
  const message = view.querySelector('.chrome-message')
  let showing = false   // the picture is on screen: the full Chrome tab, or beside the terminal
  let full = false      // the 🌐 Chrome tab is selected (terminal hidden)
  let split = false     // Chrome beside the terminal
  let resetView

  function showMessage(text) {
    message.textContent = text
    message.hidden = !text
  }

  // Pull the newest frame, show it, then ask for the next: each viewer is paced by its own connection, so
  // a slow link drops frames instead of falling behind (/desktop/frame).
  let frameLoop = 0
  let frameUrl
  async function pullFrames(loop) {
    let seq = 0
    while (showing && loop === frameLoop && !document.hidden) {
      try {
        const response = await fetch('/desktop/frame?after=' + seq, { cache: 'no-store' })
        if (!response.ok) throw new Error('unavailable')
        seq = Number(response.headers.get('X-Frame')) || 0
        const url = URL.createObjectURL(await response.blob())
        if (loop !== frameLoop) { URL.revokeObjectURL(url); return }
        screen.src = url
        await screen.decode().catch(() => {})
        if (frameUrl) URL.revokeObjectURL(frameUrl)
        frameUrl = url
        showMessage('')
      } catch {
        if (loop !== frameLoop) return
        showMessage('Desktop unavailable. Retrying…')
        await new Promise(resolve => window.setTimeout(resolve, 2000))
      }
    }
  }
  function startStream() {
    if (!screen.naturalWidth) showMessage('Connecting…')
    frameLoop += 1
    pullFrames(frameLoop)
  }
  function stopStream() {
    frameLoop += 1
  }
  screen.addEventListener('load', () => showMessage(''))

  // ---- fit the window to a phone ---------------------------------------------------------------
  // The desktop is landscape and Chrome is maximized, so on a portrait phone the picture would be tiny. While a
  // phone shows Chrome, the real window is resized to the phone's shape (pages switch to their narrow layout);
  // leaving, or a computer showing it, maximizes it again. Done over DevTools: the window manager ignores
  // resizes of a maximized window from xdotool.
  const touchScreen = window.matchMedia('(hover: none) and (pointer: coarse)')
  const MIN_WIDTH = 500   // about Chrome's own minimum window width

  async function cdp(method, params = {}) {
    const version = await (await fetch('/cdp/json/version', { cache: 'no-store' })).json()
    const path = new URL(version.webSocketDebuggerUrl).pathname
    const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/cdp${path}`)
    let id = 0
    const call = (name, args) => new Promise((resolve, reject) => {
      const mine = ++id
      const onMessage = event => {
        const reply = JSON.parse(event.data)
        if (reply.id !== mine) return
        socket.removeEventListener('message', onMessage)
        if (reply.error) reject(new Error(reply.error.message))
        else resolve(reply.result)
      }
      socket.addEventListener('message', onMessage)
      socket.send(JSON.stringify({ id: mine, method: name, params: args }))
    })
    await new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, { once: true })
      socket.addEventListener('error', reject, { once: true })
    })
    try {
      return await method(call)
    } finally {
      socket.close()
    }
  }

  // Every Chrome window (agents can open more than one). The picture shows the largest, so all are shaped alike:
  // resizing only one would leave another as the largest.
  async function chromeWindows(call) {
    const { targetInfos } = await call('Target.getTargets')
    const windows = new Map()
    for (const target of targetInfos.filter(target => target.type === 'page')) {
      try {
        const found = await call('Browser.getWindowForTarget', { targetId: target.targetId })
        windows.set(found.windowId, found)
      } catch {}
    }
    if (!windows.size) throw new Error('No Chrome window')
    return [...windows.values()]
  }

  async function fitToPhone() {
    const aspect = view.clientWidth / Math.max(1, view.clientHeight)
    try {
      await cdp(async call => {
        for (const { windowId, bounds } of await chromeWindows(call)) {
          if (bounds.windowState !== 'normal') {
            await call('Browser.setWindowBounds', { windowId, bounds: { windowState: 'normal' } })
          }
          // Full work-area height, at the view's width-to-height ratio.
          const height = window.chromeScreen?.height ?? bounds.height
          const width = Math.max(MIN_WIDTH, Math.round(height * aspect))
          await call('Browser.setWindowBounds', {
            windowId, bounds: { left: 0, top: window.chromeScreen?.y ?? bounds.top, width, height },
          })
        }
      })
    } catch {}
  }

  async function maximize() {
    try {
      await cdp(async call => {
        const area = window.chromeScreen
        for (const { windowId, bounds } of await chromeWindows(call)) {
          if (bounds.windowState !== 'normal') continue
          // Without a window manager (the Docker tower) "maximized" changes nothing, so fill the work area too.
          if (area) {
            await call('Browser.setWindowBounds', {
              windowId, bounds: { left: area.x, top: area.y, width: area.width, height: area.height },
            })
          }
          await call('Browser.setWindowBounds', { windowId, bounds: { windowState: 'maximized' } })
        }
      })
    } catch {}
  }

  async function arrange() {
    // The desktop's work area (below its top panel), to size the phone window to its full height.
    try {
      const response = await fetch('/desktop/workarea', { cache: 'no-store' })
      if (response.ok) window.chromeScreen = await response.json()
    } catch {}
    if (touchScreen.matches || (split && !full)) await fitToPhone()
    else await maximize()
  }

  // The picture shows while either mode wants it; the stream and window shape follow.
  function show() {
    if (showing) { arrange(); return }
    showing = true
    view.hidden = false
    startStream()
    arrange()
    watchWindows(true)
  }
  function hide() {
    if (!showing) return
    showing = false
    view.hidden = true
    stopStream()
    watchWindows(false)
    maximize()
    resetView?.()
  }
  // ttyd fits the terminal on resize; it changes size whenever Chrome appears, goes or moves.
  function refitTerminal() {
    window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))
  }

  function enter() {
    if (full) return
    full = true
    document.body.classList.add('chrome-mode')
    tab.classList.add('phone-chrome-active')
    show()
  }
  function leave() {
    if (!full) return
    full = false
    document.body.classList.remove('chrome-mode')
    tab.classList.remove('phone-chrome-active')
    if (split) show()
    else hide()
    refitTerminal()
  }

  // ---- Chrome beside the terminal ----------------------------------------------------------
  // Remembered per browser. The real Chrome window takes the pane's shape (as on a phone), so pages lay out for
  // the space they have instead of shrinking a landscape picture; turning it off maximizes the window again.
  const SPLIT_KEY = 'chromeSplit'
  const WIDTH_KEY = 'chromeSplitWidth'
  const MIN_PANE = 280
  const roomForSplit = window.matchMedia('(min-width: 700px)')
  function setSplitWidth(pixels) {
    // Without the tab list, when it stands at the left (window-bar.css, body.tabs-side).
    const room = document.body.clientWidth - parseFloat(getComputedStyle(document.body).paddingLeft)
    if (!pixels || room < 2 * MIN_PANE) { document.body.style.removeProperty('--chrome-split-width'); return }
    const width = Math.round(Math.max(MIN_PANE, Math.min(room - MIN_PANE, pixels)))
    document.body.style.setProperty('--chrome-split-width', width + 'px')
  }
  function setSplit(on, { remember = true } = {}) {
    on = SPLIT_ENABLED && Boolean(on) && roomForSplit.matches
    if (remember) { try { localStorage.setItem(SPLIT_KEY, on ? '1' : '0') } catch {} }
    if (on === split) return
    split = on
    document.body.classList.toggle('chrome-split', split)
    divider.hidden = !split
    splitToggle.setAttribute('aria-pressed', String(split))
    splitToggle.title = split ? 'Chrome back to its own tab (Ctrl+Alt+B)' : 'Show Chrome beside the terminal (Ctrl+Alt+B)'
    tab.classList.toggle('phone-chrome-split', split)
    if (split) {
      try { setSplitWidth(Number(localStorage.getItem(WIDTH_KEY)) || 0) } catch { setSplitWidth(0) }
      // Opening the split from the Chrome tab goes back to the terminal, now with Chrome beside it.
      if (full) document.querySelector('.phone-tabs button[aria-current]:not(.phone-chrome-tab)')?.click()
      show()
    } else if (!full) {
      hide()
    } else {
      arrange()
    }
    refitTerminal()
  }
  splitToggle.addEventListener('click', () => setSplit(!split))
  roomForSplit.addEventListener('change', () => {
    if (!roomForSplit.matches) setSplit(false, { remember: false })
    else { try { if (localStorage.getItem(SPLIT_KEY) === '1') setSplit(true, { remember: false }) } catch {} }
  })

  // Dragging the divider resizes both panes; Chrome's window is reshaped once the drag ends.
  let refitTimer
  function refitChromeSoon() {
    window.clearTimeout(refitTimer)
    refitTimer = window.setTimeout(() => { if (showing) arrange() }, 300)
  }
  divider.addEventListener('pointerdown', event => {
    event.preventDefault()
    try { divider.setPointerCapture(event.pointerId) } catch {}
    document.body.classList.add('chrome-split-dragging')
  })
  divider.addEventListener('pointermove', event => {
    if (!document.body.classList.contains('chrome-split-dragging')) return
    setSplitWidth(document.body.clientWidth - event.clientX)
    window.dispatchEvent(new Event('resize'))
  })
  function endDrag(event) {
    if (!document.body.classList.contains('chrome-split-dragging')) return
    document.body.classList.remove('chrome-split-dragging')
    try { divider.releasePointerCapture(event.pointerId) } catch {}
    try { localStorage.setItem(WIDTH_KEY, String(view.getBoundingClientRect().width | 0)) } catch {}
    refitChromeSoon()
  }
  divider.addEventListener('pointerup', endDrag)
  divider.addEventListener('pointercancel', endDrag)
  divider.addEventListener('dblclick', () => {
    setSplitWidth(0)
    try { localStorage.removeItem(WIDTH_KEY) } catch {}
    refitTerminal()
    refitChromeSoon()
  })
  window.addEventListener('resize', event => {
    // Our own resize events (fitting the terminal) are not window resizes.
    if (!event.isTrusted || !split) return
    try { setSplitWidth(Number(localStorage.getItem(WIDTH_KEY)) || 0) } catch {}
    refitChromeSoon()
  })

  tab.addEventListener('click', () => {
    enter()
    // On a phone this would open the on-screen keyboard; there the ⌨ button opens it.
    if (!touchScreen.matches) keys.focus({ preventScroll: true })
    else if (document.activeElement === keys) keys.blur()
  })
  document.addEventListener('phone-tabs:terminal', leave)
  document.addEventListener('visibilitychange', () => {
    if (!showing) return
    watchWindows(!document.hidden)
    if (document.hidden) {
      stopStream()
      if (touchScreen.matches || split) maximize()
    } else {
      startStream()
      arrange()
    }
  })

  // Opens a page in the shared Chrome (New tab… → Browser) and shows the window.
  async function open(text) {
    const value = (text || '').trim()
    const url = !value ? 'chrome://newtab/'
      : /^[a-z][a-z0-9+.-]*:/i.test(value) ? value
      : /^(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/i.test(value) ? 'http://' + value
      : !/\s/.test(value) && /^[^/]+\.[a-z]{2,}(:\d+)?(\/|$)/i.test(value) ? 'https://' + value
      : 'https://www.google.com/search?q=' + encodeURIComponent(value)
    try {
      const response = await fetch('/cdp/json/new?' + encodeURIComponent(url), { method: 'PUT', cache: 'no-store' })
      if (!response.ok) throw new Error('unavailable')
    } catch {
      window.towerStatus?.set('Browser unavailable', 'error')
      return
    }
    document.dispatchEvent(new Event('phone-tabs:chrome'))
    if (split && !full) show()   // already beside the terminal
    else enter()
  }
  window.browserTabs = { open, toggleSplit: () => setSplit(!split) }

  // ---- Terminal links that only work on this machine -------------------------------------------------
  // A click on a link in the terminal opens it in the browser showing this page: the laptop or phone. A link to
  // localhost, or a sign-in that redirects to localhost (gcloud auth login → localhost:8085), only reaches the
  // program running here, so those open in the shared Chrome instead and the Chrome tab comes to the front.
  // xterm opens every link, plain URL or OSC 8 hyperlink, with window.open() and then .location.href = url:
  // that call is where they are caught.
  const LOCAL_URL = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/i
  function onlyHere(url) {
    if (LOCAL_URL.test(url)) return true
    try {
      const params = new URL(url).searchParams
      return ['redirect_uri', 'redirect_url'].some(key => LOCAL_URL.test(params.get(key) || ''))
    } catch {
      return false
    }
  }
  const windowOpen = window.open.bind(window)
  window.open = function (...args) {
    if (args.length) return windowOpen(...args)
    let page = null
    return {
      set opener(value) { if (page) page.opener = value },
      location: {
        set href(url) {
          if (onlyHere(url)) { open(url); return }
          page = windowOpen()
          if (!page) return
          try { page.opener = null } catch {}
          page.location.href = url
        },
      },
    }
  }
  // OSC 8 hyperlinks (short text, full URL hidden; attach-session.sh turns them on in tmux) open without xterm's
  // "Do you want to navigate" prompt: only http(s), the same as a plain URL. ttyd makes a new terminal on reconnect.
  const hyperlinks = {
    allowNonHttpProtocols: false,
    activate(event, url) {
      if (/^https?:\/\//i.test(url)) window.open().location.href = url
    },
  }
  function useHyperlinks() {
    if (window.term?.options && window.term.options.linkHandler !== hyperlinks) window.term.options.linkHandler = hyperlinks
  }
  useHyperlinks()
  window.setInterval(useHyperlinks, 2000)

  // ---- Chrome's windows and tabs, and which agent opened each tab ------------------------------------
  // The chip in the 🌐 tab ("⧉2" with two or more windows, else "▾") opens one list: each Chrome window (● the one
  // in front), and under it the tabs Chrome has in it, each labelled with who opened it (an agent's tmux tab, or
  // "you"; the server works that out). A tab brings that page to the front; its label goes to the agent's tmux
  // tab; ✕ closes the tab, or the window with all its tabs. A window without tabs (Chrome's profile picker) is
  // named as such. A new window flashes the chip.
  const pickerMenu = document.createElement('ul')
  pickerMenu.className = 'chrome-windows-menu'
  pickerMenu.setAttribute('role', 'menu')
  pickerMenu.hidden = true
  document.body.append(pickerMenu)
  let chromeWindowList = []
  let chromeTabList = []
  let windowPoll

  function closePicker() {
    pickerMenu.hidden = true
    windowsBadge.setAttribute('aria-expanded', 'false')
  }
  function openPicker() {
    const rect = tab.getBoundingClientRect()
    // Under the tab, or beside it when the tabs are listed at the left.
    const side = document.body.classList.contains('tabs-side')
    const top = side ? Math.max(8, Math.min(rect.top, window.innerHeight - 420)) : rect.bottom + 4
    pickerMenu.style.left = side ? rect.right + 10 + 'px' : Math.max(8, Math.min(rect.left, window.innerWidth - 470)) + 'px'
    pickerMenu.style.top = top + 'px'
    pickerMenu.style.maxHeight = Math.max(160, window.innerHeight - top - 12) + 'px'
    pickerMenu.hidden = false
    windowsBadge.setAttribute('aria-expanded', 'true')
  }
  function menuButton(text, title, onClick, className = '') {
    const button = document.createElement('button')
    button.type = 'button'
    button.setAttribute('role', 'menuitem')
    button.className = className
    TowerIcons.set(button, text)
    button.title = title
    button.addEventListener('click', event => { event.stopPropagation(); onClick() })
    return button
  }
  function heading(text, ...actions) {
    const item = document.createElement('li')
    item.className = 'chrome-menu-heading'
    const label = document.createElement('span')
    label.textContent = text
    item.append(label, ...actions)
    return item
  }
  function row(className, ...parts) {
    const item = document.createElement('li')
    item.className = className
    item.append(...parts)
    return item
  }
  function closeButton(title, onClick) {
    return menuButton('✕', title, onClick, 'chrome-menu-action chrome-menu-close')
  }
  function agentTab(owner) {
    return owner.kind === 'agent' && document.querySelector(`.phone-tabs button[data-window="${owner.window}"]`)
  }
  // Who opened a tab, as a short label; an agent's label goes to its tmux tab.
  function ownerLabel(page) {
    const owner = page.owner
    const text = owner.kind === 'agent' ? owner.name
      : owner.kind === 'you' ? 'you'
      : owner.kind === 'unsure' ? '? ' + (owner.names.join(' / ') || 'two agents')
      : owner.kind === 'ended' ? 'ended agent' : 'before tracking'
    const target = agentTab(owner)
    if (target) {
      return menuButton(text, 'Opened by ' + owner.name + '. Go to its tab', () => { closePicker(); target.click() },
        'chrome-menu-owner')
    }
    const label = document.createElement('span')
    label.className = 'chrome-menu-owner'
    label.textContent = text
    label.title = owner.kind === 'you' ? 'Opened by you' : text
    return label
  }
  function tabRow(page, front) {
    return row('chrome-menu-row',
      menuButton((front ? '● ' : '') + (page.title || page.url), page.url + '\nShow this tab',
        () => activateTab(page.id), 'chrome-menu-tab'),
      ownerLabel(page),
      closeButton('Close this tab', () => closeTabs([page.id])))
  }
  function drawPicker() {
    const count = chromeWindowList.length
    windowsBadge.hidden = count < 1 && chromeTabList.length < 1
    TowerIcons.set(windowsBadge, count > 1 ? `⧉${count}` : '▾')
    windowsBadge.title = count > 1 ? `Chrome has ${count} windows. Its windows and tabs`
      : 'Chrome\'s tabs, and who opened them'
    const byId = new Map(chromeTabList.map(page => [page.id, page]))
    const items = []
    // Windows with tabs are numbered only when there are several of them.
    const tabbed = chromeWindowList.filter(found => (found.tabs || []).length)
    chromeWindowList.forEach((found, index) => {
      const pages = (found.tabs || []).map(id => byId.get(id)).filter(Boolean)
      const number = tabbed.length > 1 ? ' ' + (tabbed.indexOf(found) + 1) : ''
      const name = found.picker ? 'Profile picker (Who\'s using Chrome?)'
        : pages.length ? `Window${number} · ${pages.length} tab${pages.length === 1 ? '' : 's'}`
        : 'Window without tabs'
      const many = pages.length > 1
      items.push(row('chrome-menu-window',
        menuButton((index === 0 ? '● ' : '○ ') + name, index === 0 ? 'In front' : 'Bring to front',
          () => raiseWindow(found.id), 'chrome-menu-window-name'),
        closeButton(pages.length ? `Close this window and its ${pages.length} tab(s)` : 'Close this window',
          () => closeWindow(found.id, name, pages.length, count, many))))
      // The window is titled after its front tab: mark that tab when its title is unique in the window.
      const fronts = pages.filter(page => page.title && page.title === found.title)
      for (const page of pages) items.push(tabRow(page, count > 0 && fronts.length === 1 && fronts[0] === page))
    })
    const placed = new Set(chromeWindowList.flatMap(found => found.tabs || []))
    const loose = chromeTabList.filter(page => !placed.has(page.id))
    if (loose.length) {
      items.push(heading(chromeWindowList.length ? 'Other tabs' : 'Tabs'))
      for (const page of loose) items.push(tabRow(page, false))
    }
    pickerMenu.replaceChildren(...items)
  }
  async function post(path, body) {
    try {
      const response = await fetch(path, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      return response.ok
    } catch {
      return false
    }
  }
  async function activateTab(id) {
    closePicker()
    await post('/desktop/tabs', { action: 'activate', ids: [id] })
    refreshWindows()
    if (!showing) enter()
    if (!touchScreen.matches) keys.focus({ preventScroll: true })
  }
  async function closeTabs(ids) {
    await post('/desktop/tabs', { action: 'close', ids })
    refreshWindows()
  }
  // A window with more than one tab asks first; so does the last window, since Chrome then closes completely.
  async function closeWindow(id, name, tabs, windows, many) {
    const last = windows <= 1
    if ((many || last) && !window.confirm(last
      ? `This is Chrome's last window. Closing it${tabs ? ` and its ${tabs} tab(s)` : ''} closes Chrome. Go on?`
      : `Close ${name} and its ${tabs} tabs?`)) return
    if (!await post('/desktop/close-window', { id })) showMessage('Could not close that window')
    refreshWindows()
  }
  // The tmux tab menu (window-bar.html) lists the Chrome tabs one tmux tab's agents opened: a tab shows that page,
  // ✕ closes it, "Close all" closes them all, without asking. `counted(n)` gets the number; `shown()` closes the menu.
  async function forTab(windowId, container, counted, shown) {
    let pages = []
    try {
      const response = await fetch('/desktop/tabs', { cache: 'no-store' })
      if (response.ok) pages = ((await response.json()).tabs || [])
        .filter(page => page.owner.kind === 'agent' && page.owner.window === windowId)
    } catch {}
    counted(pages.length)
    container.hidden = !pages.length
    if (!pages.length) { container.replaceChildren(); return }
    const redraw = () => forTab(windowId, container, counted, shown)
    // Close, then redraw from the server's list (it drops closed pages at once); say so if the close failed.
    const close = async (ids, what) => {
      const ok = await post('/desktop/tabs', { action: 'close', ids })
      refreshWindows()
      await redraw()
      if (ok) return
      const note = document.createElement('p')
      note.className = 'phone-tab-chrome-error'
      note.setAttribute('role', 'alert')
      note.textContent = `Could not close ${what}. Try again.`
      container.hidden = false
      container.append(note)
    }
    const head = document.createElement('div')
    head.className = 'phone-tab-chrome-head'
    const label = document.createElement('span')
    label.textContent = `Chrome tabs · ${pages.length}`
    const all = menuButton('Close all', `Close the ${pages.length} Chrome tab(s) this tab's agents opened`,
      () => close(pages.map(page => page.id), 'those Chrome tabs'), 'phone-tab-chrome-all')
    head.append(label, all)
    const rows = pages.map(page => {
      const line = document.createElement('div')
      line.className = 'phone-tab-chrome-row'
      line.append(
        menuButton(page.title || page.url, page.url + '\nShow this tab', () => { shown(); activateTab(page.id) },
          'phone-tab-chrome-page'),
        menuButton('✕', 'Close this Chrome tab', () => close([page.id], 'that Chrome tab'),
          'phone-tab-chrome-close'))
      return line
    })
    container.replaceChildren(head, ...rows)
  }
  window.chromeTabs = { forTab }

  async function refreshWindows() {
    try {
      const response = await fetch('/desktop/tabs', { cache: 'no-store' })
      if (!response.ok) return
      const { windows: found, tabs } = await response.json()
      chromeTabList = tabs || []
      const known = new Set(chromeWindowList.map(item => item.id))
      const added = chromeWindowList.length > 0 && found.some(item => !known.has(item.id))
      chromeWindowList = found
      drawPicker()
      if (added) {
        if (showing) arrange()   // the new window takes the same shape as the rest
        windowsBadge.classList.remove('chrome-windows-new')
        void windowsBadge.offsetWidth
        windowsBadge.classList.add('chrome-windows-new')
      }
    } catch {}
  }
  async function raiseWindow(id) {
    closePicker()
    try {
      await fetch('/desktop/raise', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }),
      })
    } catch {}
    refreshWindows()
    // Show the window just picked, unless Chrome is already on screen beside the terminal.
    if (!showing) enter()
    if (!touchScreen.matches) keys.focus({ preventScroll: true })
  }
  // Capture phase, so the badge opens the list instead of switching to the Chrome tab.
  tab.addEventListener('click', event => {
    if (!windowsBadge.contains(event.target)) return
    event.stopImmediatePropagation()
    event.preventDefault()
    if (pickerMenu.hidden) { openPicker(); refreshWindows() } else closePicker()
  }, true)
  document.addEventListener('click', event => {
    if (!pickerMenu.contains(event.target) && !windowsBadge.contains(event.target)) closePicker()
  })
  document.addEventListener('keydown', event => { if (event.key === 'Escape') closePicker() })
  function watchWindows(on) {
    window.clearInterval(windowPoll)
    if (on) { refreshWindows(); windowPoll = window.setInterval(refreshWindows, 3000) }
  }
  // Polled while the picture shows; otherwise once a while, so the tab label still counts windows.
  window.setInterval(() => { if (!showing && !document.hidden) refreshWindows() }, 30000)
  refreshWindows()
  try { if (localStorage.getItem(SPLIT_KEY) === '1') setSplit(true, { remember: false }) } catch {}

  // ---- input --------------------------------------------------------------------------------
  // Events go one at a time, so a button press never overtakes the move before it.
  let queue = Promise.resolve()
  function send(event) {
    const request = queue.then(() => fetch('/desktop/input', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(event),
    }).then(response => response.ok ? response.json() : {}).catch(() => ({})))
    queue = request
    return request
  }

  // Position on the desktop, accounting for the picture being scaled to fit.
  function point(event) {
    const rect = screen.getBoundingClientRect()
    const width = screen.naturalWidth || rect.width
    const height = screen.naturalHeight || rect.height
    const scale = Math.min(rect.width / width, rect.height / height)
    const left = rect.left + (rect.width - width * scale) / 2
    const top = rect.top   // the picture is pinned to the top (object-position: top center)
    return { x: Math.round((event.clientX - left) / scale), y: Math.round((event.clientY - top) / scale) }
  }

  const xButton = { 0: 1, 1: 2, 2: 3 }
  let pendingMove
  let moveTimer

  // Moves are coalesced: at most one is on its way and only the newest position waits behind it, so on a
  // slow link the real cursor skips ahead instead of replaying every step late.
  let moveInFlight = false
  function flushMove() {
    moveTimer = undefined
    if (!pendingMove || moveInFlight) return
    const position = pendingMove
    pendingMove = undefined
    moveInFlight = true
    send({ type: 'move', ...position }).finally(() => {
      moveInFlight = false
      if (pendingMove) flushMove()
    })
  }
  function queueMove(position) {
    pendingMove = position
    if (!moveTimer && !moveInFlight) moveTimer = window.setTimeout(flushMove, 16)
  }

  // ---- touch: Touch mode (tap clicks where you tap, drag scrolls) or Trackpad mode (drag moves a cursor,
  // tap clicks at the cursor). Both: pinch zooms the picture, two fingers scroll, two-finger tap right-clicks.
  const controls = document.createElement('div')
  controls.className = 'chrome-controls'
  controls.innerHTML = `
    <button type="button" class="chrome-mode-toggle" aria-pressed="false"></button>
    <button type="button" class="chrome-keyboard" aria-label="Keyboard" title="Keyboard"></button>`
  controls.querySelector('.chrome-keyboard').append(TowerIcons.icon('keyboard'))
  view.append(controls)
  const modeToggle = controls.querySelector('.chrome-mode-toggle')
  const cursorMark = document.createElement('div')
  cursorMark.className = 'chrome-cursor'
  cursorMark.hidden = true
  view.append(cursorMark)

  let trackpad = (localStorage.getItem('chromeTouchMode') ?? (touchScreen.matches ? 'trackpad' : 'touch')) === 'trackpad'
  let cursor   // desktop position (window-relative) of the trackpad cursor
  let zoom = 1

  function showMode() {
    TowerIcons.set(modeToggle, trackpad ? '🖱 Trackpad' : '👆 Touch')
    modeToggle.setAttribute('aria-pressed', String(trackpad))
    modeToggle.title = trackpad ? 'Drag moves the cursor, tap clicks it. Tap for direct touch.'
      : 'Tap clicks where you tap, drag scrolls. Tap for trackpad.'
    drawCursor()
  }
  modeToggle.addEventListener('click', () => {
    trackpad = !trackpad
    localStorage.setItem('chromeTouchMode', trackpad ? 'trackpad' : 'touch')
    if (trackpad && !cursor) centreCursor()
    showMode()
  })
  controls.querySelector('.chrome-keyboard').addEventListener('click', () => {
    if (document.activeElement === keys) keys.blur()
    else keys.focus({ preventScroll: true })
  })

  // Picture geometry: on-screen pixels per desktop pixel, and the picture's top-left on screen.
  function layout() {
    const rect = screen.getBoundingClientRect()
    const width = screen.naturalWidth || rect.width
    const height = screen.naturalHeight || rect.height
    const scale = Math.min(rect.width / width, rect.height / height)
    // The picture is pinned to the top of the view (object-position: top center).
    return { scale, left: rect.left + (rect.width - width * scale) / 2, top: rect.top }
  }
  function drawCursor() {
    const show = Boolean(trackpad && cursor && showing && screen.naturalWidth)
    cursorMark.hidden = !show
    if (!show) return
    const { scale, left, top } = layout()
    const box = view.getBoundingClientRect()
    cursorMark.style.transform = `translate(${left + cursor.x * scale - box.left}px, ${top + cursor.y * scale - box.top}px)`
  }
  function centreCursor() {
    if (!screen.naturalWidth) return
    cursor = { x: Math.round(screen.naturalWidth / 2), y: Math.round(screen.naturalHeight / 3) }
    if (trackpad) queueMove(cursor)
    drawCursor()
  }
  screen.addEventListener('load', () => { if (!cursor) centreCursor(); drawCursor() })

  // Zoom is about the cursor in trackpad mode, else about the pinch centre.
  function setZoom(value, originClient) {
    zoom = Math.max(1, Math.min(4, value))
    if (zoom === 1) {
      screen.style.transform = ''
    } else {
      const own = screen.getBoundingClientRect()
      const current = own.width / screen.offsetWidth   // the scale applied right now
      let ox, oy
      if (trackpad && cursor) {
        const { scale, left, top } = layout()
        ox = (left + cursor.x * scale - own.left) / current
        oy = (top + cursor.y * scale - own.top) / current
      } else if (originClient) {
        ox = (originClient.x - own.left) / current
        oy = (originClient.y - own.top) / current
      }
      if (ox !== undefined) screen.style.transformOrigin = `${ox}px ${oy}px`
      screen.style.transform = `scale(${zoom})`
    }
    drawCursor()
  }

  const fingers = new Map()   // pointerId -> {x, y, startX, startY, t}
  let gesture     // tap | pending-drag | move | drag | scroll | two | pinch | done
  let gestureStart = 0
  let lastTapAt = 0
  let pinch
  let scrollY = 0

  function centre() {
    const points = [...fingers.values()]
    return { x: points.reduce((sum, p) => sum + p.x, 0) / points.length,
             y: points.reduce((sum, p) => sum + p.y, 0) / points.length }
  }
  function spread() {
    const [a, b] = [...fingers.values()]
    return Math.hypot(a.x - b.x, a.y - b.y)
  }
  function target(clientPoint) {
    return trackpad && cursor ? cursor : point({ clientX: clientPoint.x, clientY: clientPoint.y })
  }

  function touchDown(event) {
    fingers.set(event.pointerId, { x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY })
    if (fingers.size === 1) {
      gestureStart = event.timeStamp
      if (trackpad && !cursor) centreCursor()
      // Tap, then touch again and drag: press and drag (select text, slide a captcha).
      gesture = trackpad && event.timeStamp - lastTapAt < 300 ? 'pending-drag' : 'tap'
    } else if (fingers.size === 2) {
      if (gesture === 'drag') send({ type: 'up', button: 1, ...cursor })
      gesture = 'two'
      pinch = { spread: spread(), zoom, centre: centre() }
      scrollY = centre().y
    }
  }

  function touchMove(event) {
    const finger = fingers.get(event.pointerId)
    if (!finger) return
    const dx = event.clientX - finger.x
    const dy = event.clientY - finger.y
    const dt = Math.max(1, event.timeStamp - (finger.t ?? event.timeStamp - 16))
    finger.x = event.clientX
    finger.y = event.clientY
    finger.t = event.timeStamp

    if (fingers.size >= 2) {
      if (gesture === 'two' && Math.abs(spread() - pinch.spread) > 24) gesture = 'pinch'
      else if (gesture === 'two' && Math.abs(centre().y - pinch.centre.y) > 12) gesture = 'scroll'
      if (gesture === 'pinch') setZoom(pinch.zoom * spread() / pinch.spread, centre())
      if (gesture === 'scroll') {
        const steps = Math.trunc((scrollY - centre().y) / 30)
        if (steps) {
          send({ type: 'wheel', steps, ...target(centre()) })
          scrollY -= steps * 30
        }
      }
      return
    }

    if (gesture === 'tap' || gesture === 'pending-drag') {
      if (Math.hypot(finger.x - finger.startX, finger.y - finger.startY) < 8) return
      if (gesture === 'pending-drag') {
        gesture = 'drag'
        flushMove()
        send({ type: 'down', button: 1, ...cursor })
      } else {
        gesture = trackpad ? 'move' : 'scroll'
        scrollY = finger.y
      }
    }
    if (gesture === 'move' || gesture === 'drag') {
      // Relative cursor: quick swipes go further; zoomed in, the same swipe moves it less.
      const { scale } = layout()
      const speed = Math.hypot(dx, dy) / dt
      const gain = (speed > 1.2 ? 2.2 : speed > 0.5 ? 1.5 : 1) / scale
      cursor = {
        x: Math.round(Math.max(0, Math.min(screen.naturalWidth - 1, cursor.x + dx * gain))),
        y: Math.round(Math.max(0, Math.min(screen.naturalHeight - 1, cursor.y + dy * gain))),
      }
      queueMove(cursor)
      if (zoom > 1) setZoom(zoom)
      else drawCursor()
    } else if (gesture === 'scroll') {
      const steps = Math.trunc((scrollY - finger.y) / 30)
      if (steps) {
        send({ type: 'wheel', steps, ...point(event) })
        scrollY -= steps * 30
      }
    }
  }

  function touchUp(event) {
    if (!fingers.has(event.pointerId)) return
    if (fingers.size === 2 && gesture === 'two' && event.timeStamp - gestureStart < 400) {
      // Two-finger tap: right-click.
      flushMove()
      send({ type: 'click', button: 3, ...target(centre()) })
      gesture = 'done'
    }
    fingers.delete(event.pointerId)
    if (fingers.size > 0) return
    if (gesture === 'drag') {
      flushMove()
      send({ type: 'up', button: 1, ...cursor })
    } else if (gesture === 'tap' || gesture === 'pending-drag') {
      if (trackpad) {
        flushMove()
        send({ type: 'click', button: 1, ...cursor })
      } else {
        // Direct touch: click where tapped; focusing inside the tap lets the phone keyboard open.
        keys.focus({ preventScroll: true })
        send({ type: 'click', button: 1, ...point(event) })
      }
      lastTapAt = event.timeStamp
    }
    gesture = undefined
  }

  screen.addEventListener('contextmenu', event => event.preventDefault())
  screen.addEventListener('pointerdown', event => {
    event.preventDefault()
    try { screen.setPointerCapture(event.pointerId) } catch {}
    if (event.pointerType === 'mouse') {
      keys.focus({ preventScroll: true })
      flushMove()
      send({ type: 'down', button: xButton[event.button] ?? 1, ...point(event) })
    } else {
      touchDown(event)
    }
  })
  screen.addEventListener('pointermove', event => {
    if (event.pointerType === 'mouse') queueMove(point(event))
    else touchMove(event)
  })
  screen.addEventListener('pointerup', event => {
    if (event.pointerType === 'mouse') {
      flushMove()
      send({ type: 'up', button: xButton[event.button] ?? 1, ...point(event) })
    } else {
      touchUp(event)
    }
  })
  screen.addEventListener('pointercancel', event => {
    fingers.delete(event.pointerId)
    if (!fingers.size) gesture = undefined
  })
  window.addEventListener('resize', drawCursor)
  resetView = () => { setZoom(1); cursor = undefined; cursorMark.hidden = true }
  showMode()
  let wheelRest = 0
  screen.addEventListener('wheel', event => {
    event.preventDefault()
    const pixels = event.deltaMode === 1 ? event.deltaY * 40 : event.deltaMode === 2 ? event.deltaY * 400 : event.deltaY
    wheelRest += pixels
    const steps = Math.trunc(wheelRest / 50)
    if (steps) {
      wheelRest -= steps * 50
      send({ type: 'wheel', steps: Math.max(-30, Math.min(30, steps)), ...point(event) })
    }
  }, { passive: false })

  // DOM key -> X keysym name for xdotool.
  const keysyms = {
    Enter: 'Return', Backspace: 'BackSpace', Tab: 'Tab', Escape: 'Escape', Delete: 'Delete', Insert: 'Insert',
    Home: 'Home', End: 'End', PageUp: 'Prior', PageDown: 'Next', ArrowLeft: 'Left', ArrowRight: 'Right',
    ArrowUp: 'Up', ArrowDown: 'Down', ' ': 'space', '-': 'minus', '=': 'equal', '+': 'plus', '[': 'bracketleft',
    ']': 'bracketright', '/': 'slash', '\\': 'backslash', '.': 'period', ',': 'comma', ';': 'semicolon',
    "'": 'apostrophe', '`': 'grave',
  }
  for (let n = 1; n <= 12; n++) keysyms['F' + n] = 'F' + n

  function keysym(key) {
    if (key in keysyms) return keysyms[key]
    if (/^[a-z0-9]$/i.test(key)) return key.toLowerCase()
    return undefined
  }

  function modifiers(event) {
    // Cmd on a Mac means Ctrl in the Linux Chrome.
    return [event.ctrlKey || event.metaKey ? 'ctrl' : '', event.altKey ? 'alt' : '', event.shiftKey ? 'shift' : '']
      .filter(Boolean)
  }

  keys.addEventListener('keydown', event => {
    if (event.isComposing) return
    const shortcut = (event.ctrlKey || event.metaKey || event.altKey)
    const lower = event.key.toLowerCase()
    if (shortcut && (event.ctrlKey || event.metaKey) && !event.altKey && (lower === 'v' || lower === 'c')) return
    const named = event.key.length > 1 || event.key === ' '
    if (!shortcut && !named) return   // ordinary characters arrive through beforeinput
    const name = keysym(event.key)
    if (!name) return
    event.preventDefault()
    send({ type: 'key', key: name, modifiers: modifiers(event) })
  })
  keys.addEventListener('beforeinput', event => {
    event.preventDefault()
    if (event.inputType === 'deleteContentBackward') send({ type: 'key', key: 'BackSpace', modifiers: [] })
    else if (event.inputType === 'insertLineBreak' || event.inputType === 'insertParagraph') {
      send({ type: 'key', key: 'Return', modifiers: [] })
    } else if (event.data) send({ type: 'text', text: event.data })
  })
  keys.addEventListener('paste', event => {
    event.preventDefault()
    event.stopPropagation()
    const text = event.clipboardData?.getData('text/plain')
    if (text) send({ type: 'text', text })
  })
  keys.addEventListener('copy', event => {
    event.preventDefault()
    // Copy in Chrome, then bring its clipboard back to this device.
    send({ type: 'copy' }).then(async result => {
      if (!result?.text) return
      try {
        await navigator.clipboard.writeText(result.text)
        window.towerStatus?.flash('Copied')
      } catch {}
    })
  })
})()
