// Web tabs: a tmux tab whose window has an @web option (window_bar.py WEB_PATH, a page under /apps/<port>/) shows
// that page in a frame instead of the terminal, at full speed, unlike the streamed Chrome tab. The front door proxies
// /apps/<port>/ to 127.0.0.1:<port> for the owner only, so the frame is same-origin with this page.
// Each tab's frame is kept while the tab exists, so switching tabs keeps the page's state (a notebook's scroll,
// unsaved cells). The tab menu's "Show terminal" swaps to the terminal that runs the server, and back.
// A page beside its terminal (web_beside: opencode's own web UI, on the session its TUI shows) starts the other way
// round: the terminal is shown until "Show page".
(() => {
  const toolbar = document.querySelector('.phone-terminal-toolbar')
  if (!toolbar) return

  const view = document.createElement('section')
  view.className = 'web-view'
  view.hidden = true
  view.innerHTML = '<p class="web-message" hidden></p>' +
    '<div class="web-loader" hidden role="status"><div class="web-spinner"></div>' +
    '<p class="web-loader-text"></p><p class="web-loader-time"></p></div>'
  toolbar.after(view)
  const message = view.querySelector('.web-message')
  const loader = view.querySelector('.web-loader')
  const loaderText = view.querySelector('.web-loader-text')
  const loaderTime = view.querySelector('.web-loader-time')

  const frames = new Map()   // window id -> { url, frame, ready, timer, since, phase }
  const KEY = 'webTabsTerminal'
  let flipped   // window ids that show the other view than the one they start with
  try { flipped = new Set(JSON.parse(sessionStorage.getItem(KEY) || '[]')) } catch { flipped = new Set() }
  let windows = []
  let shown = null   // window id whose page is on screen

  const showsTerminal = id => flipped.has(id) !== Boolean(windows.find(window => window.id === id)?.web_beside)

  const prefix = url => url.match(/^\/apps\/[0-9]+\//)?.[0]
  const port = url => prefix(url)?.split('/')[2]

  function say(text) {
    message.textContent = text
    message.hidden = !text
  }

  // The loader covers the frame from the first request until the page has finished starting: the server answering
  // (phase "server"), the page's files arriving ("page"), and for Jupyter its app and notebook coming up ("app").
  // Jupyter's own page shows a bare menu and "…" for seconds while it does that, which looks broken.
  const PHASES = { server: 'Starting the server', page: 'Loading the page', app: 'Opening' }
  let ticker = 0
  function showLoader(entry) {
    window.clearInterval(ticker)
    const on = Boolean(entry && entry.phase !== 'done' && message.hidden)
    loader.hidden = !on
    if (!on) return
    const name = entry.app || `port ${port(entry.url)}`
    const draw = () => {
      loaderText.textContent = `${PHASES[entry.phase]}… (${name})`
      loaderTime.textContent = `${Math.round((Date.now() - entry.since) / 1000)} s`
    }
    draw()
    ticker = window.setInterval(draw, 500)
  }
  function setPhase(id, entry, phase) {
    entry.phase = phase
    if (shown === id) showLoader(entry)
  }

  const sleep = ms => new Promise(resolve => window.setTimeout(resolve, ms))

  // A Jupyter page (JupyterLab or Notebook 7) is ready once what it opens is on screen: for a notebook its first cell
  // (the content arrives over the collaboration socket after the app starts), otherwise its main area. Read from the
  // page itself: window.jupyterapp exists only with the exposeAppInBrowser option, which is off by default. Other
  // pages are ready on their load event. The wait is capped, so a page that never gets there is shown anyway.
  async function pageReady(frame, entry) {
    let doc
    try { doc = frame.contentDocument } catch { return }
    if (!doc?.getElementById('jupyter-config-data')) return
    entry.app = 'Jupyter'
    const ready = /\.ipynb(\?|$)/.test(entry.url) ? '.jp-Notebook .jp-Cell' : '.jp-LabShell, .jp-DirListing, #main .lm-Widget'
    for (let waited = 0; waited < 30000; waited += 200) {
      if (doc.querySelector(ready)) return
      await sleep(200)
    }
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
    entry = { url, frame: null, ready: false, timer: 0, since: Date.now(), phase: 'server', app: '' }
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
      setPhase(id, entry, 'page')
      const frame = document.createElement('iframe')
      frame.title = 'Web tab'
      frame.hidden = shown !== id
      frame.addEventListener('load', async () => {
        forwardShortcuts(frame)
        refitSoon(id)
        // A page that stopped answering (the server exited) says so instead of a blank 502.
        if (!(await answers(entry.url))) {
          entry.phase = 'done'
          if (shown === id) { say(stoppedText(entry.url)); showLoader(null) }
          return
        }
        if (entry.phase === 'done') return   // a later navigation inside the page
        setPhase(id, entry, 'app')
        await pageReady(frame, entry)
        if (frames.get(id) !== entry) return
        setPhase(id, entry, 'done')
        refitSoon(id)
      })
      frame.src = entry.url
      entry.frame = frame
      view.append(frame)
      if (shown === id) { say(''); frame.focus() }
      return
    }
    if (shown === id) {
      const waited = (Date.now() - entry.since) / 1000
      say(waited < 60 ? '' : stoppedText(entry.url))
      showLoader(entry)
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
    const want = active?.web && !showsTerminal(active.id) ? active.id : null
    for (const [id, entry] of frames) {
      if (entry.frame) entry.frame.hidden = id !== want
    }
    const before = shown
    shown = want
    document.body.classList.toggle('web-mode', Boolean(want))
    view.hidden = !want
    if (!want) {
      say('')
      showLoader(null)
      if (before) refitTerminal()
      return
    }
    const entry = entryFor(want, active.web)
    if (entry.ready) {
      say('')
      showLoader(entry)
      // After the window bar's own focus call (it focuses the terminal on every tab switch).
      if (before !== want) {
        window.setTimeout(() => entry.frame?.focus(), 0)
        refitSoon(want)
      }
    } else {
      say('')
      showLoader(entry)
      load(want, entry)
    }
  }

  document.addEventListener('phone-tabs:windows', event => {
    windows = event.detail ?? []
    const live = new Map(windows.filter(window => window.web).map(window => [window.id, window.web]))
    for (const [id, entry] of frames) {
      if (live.get(id) !== entry.url) drop(id)
    }
    for (const id of flipped) {
      if (!live.has(id)) flipped.delete(id)
    }
    apply()
  })

  function remember() {
    try { sessionStorage.setItem(KEY, JSON.stringify([...flipped])) } catch {}
  }

  window.webTabs = {
    showsTerminal,
    toggle(id) {
      if (flipped.has(id)) flipped.delete(id)
      else flipped.add(id)
      remember()
      apply()
      if (showsTerminal(id)) document.querySelector('#terminal-container textarea')?.focus({ preventScroll: true })
    },
  }
})()
