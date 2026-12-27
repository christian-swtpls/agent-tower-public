// Web tabs: a tmux tab whose window has an @web option (window_bar.py WEB_PATH, a page under /apps/<port>/) shows
// that page in a frame instead of the terminal, at full speed, unlike the streamed Chrome tab. The front door proxies
// /apps/<port>/ to 127.0.0.1:<port> for the owner only, so the frame is same-origin with this page.
// Each tab's frame is kept while the tab exists, so switching tabs keeps the page's state (a notebook's scroll,
// unsaved cells). The tab menu's "Show terminal" swaps to the terminal that runs the server, and back.
// A page beside its terminal (web_beside: opencode's own web UI, on the session its TUI shows) starts the other way
// round: the terminal is shown until "Show page".
// An OpenCode tab opened as a page gets one cover from the click in the new-tab form until OpenCode has drawn its app
// (phone-tabs:page-coming from window-bar.html): no terminal, white frame or OpenCode boot screen shows in between.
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
  let coming = null  // { since, from, coming, phase, timer }: an OpenCode page asked for in the new-tab form, not here yet
  const COMING_FOR = 25000   // the slow way (no OpenCode kept ready) sets the page once its server is up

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
  // OpenCode's pages (opencode2_page.js, address with ?session=) get one quiet line on OpenCode's own black instead, and
  // the seconds only once it takes a while.
  const PHASES = { server: 'Starting the server', page: 'Loading the page', app: 'Opening' }
  const isOpenCode = url => /[?&]session=ses_/.test(url ?? '')
  let ticker = 0
  let fading = 0
  function showLoader(entry) {
    window.clearInterval(ticker)
    const on = Boolean(entry && entry.phase !== 'done' && message.hidden)
    if (!on) {
      // Fade out over the page that has just drawn; at once when nothing is behind it.
      if (!loader.hidden && entry?.phase === 'done' && !loader.classList.contains('web-loader-out')) {
        loader.classList.add('web-loader-out')
        fading = window.setTimeout(() => { loader.hidden = true; loader.classList.remove('web-loader-out') }, 180)
      } else if (!loader.classList.contains('web-loader-out')) loader.hidden = true
      return
    }
    window.clearTimeout(fading)
    loader.classList.remove('web-loader-out')
    loader.hidden = false
    const quiet = entry.coming || isOpenCode(entry.url)
    loader.classList.toggle('web-loader-opencode', quiet)
    const name = entry.app || `port ${port(entry.url)}`
    const draw = () => {
      const seconds = Math.round((Date.now() - entry.since) / 1000)
      loaderText.textContent = quiet ? 'Opening OpenCode…' : `${PHASES[entry.phase]}… (${name})`
      loaderTime.textContent = quiet && seconds < 3 ? '' : `${seconds} s`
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
    if (doc?.querySelector('iframe[title="OpenCode"]')) return openCodeReady(doc, entry)
    if (!doc?.getElementById('jupyter-config-data')) return
    entry.app = 'Jupyter'
    const ready = /\.ipynb(\?|$)/.test(entry.url) ? '.jp-Notebook .jp-Cell' : '.jp-LabShell, .jp-DirListing, #main .lm-Widget'
    for (let waited = 0; waited < 30000; waited += 200) {
      if (doc.querySelector(ready)) return
      await sleep(200)
    }
  }

  // OpenCode's page (opencode2_page.js) holds OpenCode's own in a frame. Its load event comes before the app has
  // fetched and started its WebAssembly, while OpenCode shows a boot screen (#shell-skeleton) that it removes once
  // the app has drawn (checked on 2.6.7). Ready then, or with its canvas and no boot screen; capped like Jupyter.
  async function openCodeReady(doc, entry) {
    entry.app = 'OpenCode'
    for (let waited = 0; waited < 30000; waited += 100) {
      let inner
      try { inner = doc.querySelector('iframe[title="OpenCode"]')?.contentDocument } catch { return }
      if (inner && /[?&]inner=1/.test(inner.location?.search ?? '') && inner.readyState !== 'loading' &&
          !inner.getElementById('shell-skeleton') && inner.querySelector('canvas')) return
      await sleep(100)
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

  // A dialog of this page (the tab menu, the new-tab form) open over the frame.
  const modal = () => document.querySelector('dialog:modal')

  // Focus into the dialog: its focused element, else its first usable control.
  function intoDialog(dialog) {
    if (dialog.contains(document.activeElement)) return document.activeElement
    const first = [...dialog.querySelectorAll('button, input, textarea, select, [tabindex]')]
      .find(el => !el.disabled && el.offsetParent !== null)
    ;(first ?? dialog).focus({ preventScroll: true })
    return dialog.contains(document.activeElement) ? document.activeElement : dialog
  }

  // Guard one window of a framed page, and the same-origin frames inside it (OpenCode's page holds the app in one):
  //  - Ctrl+Alt shortcuts (tab switching, Chrome) work while the frame has focus: hand them to this page;
  //  - while a dialog of this page is open, the page doesn't get the keys: OpenCode puts focus back into its prompt
  //    when it loses it, so the tab menu's N typed "n" into the prompt instead. Its blur never reaches it, and a key
  //    that still lands in the frame goes to the dialog.
  function guard(win) {
    let doc
    try { doc = win.document } catch { return }   // another origin: nothing to reach
    if (!win.__towerGuard) {
      win.__towerGuard = true
      for (const name of ['blur', 'focusout']) {
        win.addEventListener(name, event => { if (modal()) event.stopImmediatePropagation() }, true)
      }
      win.addEventListener('keydown', event => {
        const dialog = modal()
        if (dialog) {
          event.preventDefault()
          event.stopImmediatePropagation()
          const target = intoDialog(dialog)
          const copy = new KeyboardEvent('keydown', {
            key: event.key, code: event.code, shiftKey: event.shiftKey, ctrlKey: event.ctrlKey, altKey: event.altKey,
            metaKey: event.metaKey, repeat: event.repeat, bubbles: true, cancelable: true })
          target.dispatchEvent(copy)
          if (copy.defaultPrevented) return
          // An untrusted key does nothing by itself: Escape closes, Enter or Space presses a button.
          if (event.key === 'Escape') dialog.requestClose ? dialog.requestClose() : dialog.close()
          else if ((event.key === 'Enter' || event.key === ' ') && target.matches('button')) target.click()
          return
        }
        if (!event.ctrlKey || !event.altKey || event.metaKey || event.shiftKey) return
        const copy = new KeyboardEvent('keydown', {
          key: event.key, code: event.code, ctrlKey: true, altKey: true, bubbles: true, cancelable: true })
        window.dispatchEvent(copy)
        if (copy.defaultPrevented) event.preventDefault()
      }, true)
    }
    for (const inner of doc.querySelectorAll('iframe')) {
      if (inner.__towerGuard) continue
      inner.__towerGuard = true
      inner.addEventListener('load', () => { try { guard(inner.contentWindow) } catch {} })
      try { guard(inner.contentWindow) } catch {}
    }
  }

  function forwardShortcuts(frame) {
    try { guard(frame.contentWindow) } catch {}
  }

  function entryFor(id, url, since) {
    let entry = frames.get(id)
    if (entry && entry.url === url) return entry
    if (entry) drop(id)
    entry = { url, frame: null, ready: false, timer: 0, since: since ?? Date.now(), phase: 'server', app: '' }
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

  function endComing() {
    if (!coming) return
    window.clearTimeout(coming.timer)
    coming = null
  }

  function apply() {
    const active = windows.find(window => window.active)
    // While a new tab's page is coming, the tab it was asked from stays covered too (it is still the active one
    // until the server answers, and may be a page itself).
    const arrived = coming && active && active.id !== coming.from
    const want = active?.web && !showsTerminal(active.id) && (!coming || arrived) ? active.id : null
    const since = coming?.since
    if (want) endComing()
    for (const [id, entry] of frames) {
      if (entry.frame) entry.frame.hidden = id !== want
    }
    const before = shown
    shown = want
    document.body.classList.toggle('web-mode', Boolean(want || coming))
    view.hidden = !want && !coming
    if (!want && coming) {   // the page is on its way: keep the cover over the terminal
      say('')
      showLoader(coming)
      return
    }
    if (!want) {
      say('')
      showLoader(null)
      if (before) refitTerminal()
      return
    }
    const entry = entryFor(want, active.web, since)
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

  document.addEventListener('phone-tabs:page-coming', () => {
    endComing()
    coming = { since: Date.now(), from: windows.find(window => window.active)?.id, coming: true, phase: 'server', url: '' }
    coming.timer = window.setTimeout(() => { coming = null; apply() }, COMING_FOR)
    apply()
  })
  // The tab didn't open, or another tab, Chrome or Tower control was chosen meanwhile.
  for (const name of ['phone-tabs:page-cancel', 'phone-tabs:terminal']) {
    document.addEventListener(name, () => { if (coming) { endComing(); apply() } })
  }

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
