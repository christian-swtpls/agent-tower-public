// Web tabs: a tmux tab whose window has an @web option (window_bar.py WEB_PATH, a page under /apps/<port>/) shows
// that page in a frame instead of the terminal, at full speed, unlike the streamed Chrome tab. The front door proxies
// /apps/<port>/ to 127.0.0.1:<port> for the owner only, so the frame is same-origin with this page.
// Each tab's frame is kept while the tab exists, so switching tabs keeps the page's state (a notebook's scroll,
// unsaved cells). The tab menu's "Show terminal" swaps to the terminal that runs the server, and back.
(() => {
  const toolbar = document.querySelector('.phone-terminal-toolbar')
  if (!toolbar) return

  const view = document.createElement('section')
  view.className = 'web-view'
  view.hidden = true
  view.innerHTML = '<p class="web-message" hidden></p>'
  toolbar.after(view)
  const message = view.querySelector('.web-message')

  const frames = new Map()   // window id -> { url, frame, ready, timer, since }
  const KEY = 'webTabsTerminal'
  let terminalShown
  try { terminalShown = new Set(JSON.parse(sessionStorage.getItem(KEY) || '[]')) } catch { terminalShown = new Set() }
  let windows = []
  let shown = null   // window id whose page is on screen

  const prefix = url => url.match(/^\/apps\/[0-9]+\//)?.[0]
  const port = url => prefix(url)?.split('/')[2]

  function say(text) {
    message.textContent = text
    message.hidden = !text
  }

  // The server answers once the proxy stops returning 502 (nothing listening) or 503/504.
  async function answers(url) {
    try {
      const response = await fetch(prefix(url), { cache: 'no-store' })
      return response.status < 500
    } catch {
      return false
    }
  }

  // Ctrl+Alt shortcuts (tab switching, Chrome) work while the frame has focus: hand them to this page.
  function forwardShortcuts(frame) {
    try {
      frame.contentWindow.addEventListener('keydown', event => {
        if (!event.ctrlKey || !event.altKey || event.metaKey || event.shiftKey) return
        const copy = new KeyboardEvent('keydown', {
          key: event.key, code: event.code, ctrlKey: true, altKey: true, bubbles: true, cancelable: true })
        window.dispatchEvent(copy)
        if (copy.defaultPrevented) event.preventDefault()
      }, true)
    } catch {}
  }

  function entryFor(id, url) {
    let entry = frames.get(id)
    if (entry && entry.url === url) return entry
    if (entry) drop(id)
    entry = { url, frame: null, ready: false, timer: 0, since: Date.now() }
    frames.set(id, entry)
    return entry
  }

  function drop(id) {
    const entry = frames.get(id)
    if (!entry) return
    window.clearTimeout(entry.timer)
    entry.frame?.remove()
    frames.delete(id)
    if (shown === id) shown = null
  }

  // Wait for the server, then load the page (its first load signs in with the token in the address).
  async function load(id, entry) {
    if (entry.ready || entry.timer) return
    if (await answers(entry.url)) {
      if (frames.get(id) !== entry) return
      entry.ready = true
      const frame = document.createElement('iframe')
      frame.title = 'Web tab'
      frame.hidden = shown !== id
      frame.addEventListener('load', async () => {
        forwardShortcuts(frame)
        refitSoon(id)
        // A page that stopped answering (the server exited) says so instead of a blank 502.
        if (shown === id) say(await answers(entry.url) ? '' : stoppedText(entry.url))
      })
      frame.src = entry.url
      entry.frame = frame
      view.append(frame)
      if (shown === id) { say(''); frame.focus() }
      return
    }
    if (shown === id) {
      const waited = (Date.now() - entry.since) / 1000
      say(waited < 60 ? `Starting… (port ${port(entry.url)})` : stoppedText(entry.url))
    }
    entry.timer = window.setTimeout(() => { entry.timer = 0; if (frames.get(id) === entry) load(id, entry) },
      (Date.now() - entry.since) < 60000 ? 1000 : 5000)
  }

  const stoppedText = url => `Nothing answers on port ${port(url)}. Tab menu → Show terminal to see why.`

  // Apps that lay out in script (JupyterLab) measure once at start and then only on the window's resize event. The
  // frame can start before it has its final size (or while hidden), so tell the page whenever the view changes size,
  // and again shortly after it loads or comes back on screen.
  function refitPage(id = shown) {
    const frame = frames.get(id)?.frame
    try { frame?.contentWindow?.dispatchEvent(new Event('resize')) } catch {}
  }
  function refitSoon(id = shown) {
    for (const delay of [0, 300, 1500]) window.setTimeout(() => refitPage(id), delay)
  }
  new ResizeObserver(() => refitPage()).observe(view)

  function refitTerminal() {
    window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))
  }

  function apply() {
    const active = windows.find(window => window.active)
    const want = active?.web && !terminalShown.has(active.id) ? active.id : null
    for (const [id, entry] of frames) {
      if (entry.frame) entry.frame.hidden = id !== want
    }
    const before = shown
    shown = want
    document.body.classList.toggle('web-mode', Boolean(want))
    view.hidden = !want
    if (!want) {
      say('')
      if (before) refitTerminal()
      return
    }
    const entry = entryFor(want, active.web)
    if (entry.ready) {
      say('')
      // After the window bar's own focus call (it focuses the terminal on every tab switch).
      if (before !== want) {
        window.setTimeout(() => entry.frame?.focus(), 0)
        refitSoon(want)
      }
    } else {
      say(`Starting… (port ${port(entry.url)})`)
      load(want, entry)
    }
  }

  document.addEventListener('phone-tabs:windows', event => {
    windows = event.detail ?? []
    const live = new Map(windows.filter(window => window.web).map(window => [window.id, window.web]))
    for (const [id, entry] of frames) {
      if (live.get(id) !== entry.url) drop(id)
    }
    for (const id of terminalShown) {
      if (!live.has(id)) terminalShown.delete(id)
    }
    apply()
  })

  function remember() {
    try { sessionStorage.setItem(KEY, JSON.stringify([...terminalShown])) } catch {}
  }

  window.webTabs = {
    showsTerminal: id => terminalShown.has(id),
    toggle(id) {
      if (terminalShown.has(id)) terminalShown.delete(id)
      else terminalShown.add(id)
      remember()
      apply()
      if (terminalShown.has(id)) document.querySelector('#terminal-container textarea')?.focus({ preventScroll: true })
    },
  }
})()
