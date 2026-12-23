// Read aloud (speech.py, the `speak` tool): an agent's short spoken reply, read by the browser's own speech engine
// (speechSynthesis; on-device voices first). Only the agent decides to speak, and only when the user asked for it.
//
// Playing: a reply new to this browser and under PLAY_S old plays once, on one device: every visible page claims it
// (POST /speech) and the first claim wins. A page touched in the last RECENT_MS claims at once, others after a short
// wait, so it plays where the user is. From a tab other than the one on screen it starts with that tab's name.
// The tab it came from shows a quiet "Read aloud" pill for a while (the tab's `speech`), which opens a small panel with
// the text, Replay and Stop. A browser that refuses to speak without a tap (iPhone Safari) turns the pill yellow:
// "Tap to hear" plays it from the tap.
(() => {
  if (!document.getElementById('terminal-container')) return
  const synth = window.speechSynthesis
  if (!synth || !window.SpeechSynthesisUtterance) return   // no engine: no pill, nothing to play

  const PLAY_S = 90          // a reply older than this when a page first sees it is not played by itself
  const RECENT_MS = 120000   // a page touched this lately claims at once
  const LATE_MS = 2000       // other pages wait this long before claiming
  const HEARD = 'speech-heard'
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children.filter(child => child !== null && child !== undefined && child !== false))
    return node
  }
  const log = (...parts) => fetch('/client-log', { method: 'POST', keepalive: true,
    body: `speech-out ${parts.map(p => typeof p === 'string' ? p : JSON.stringify(p)).join(' ')}` }).catch(() => {})

  let device = localStorage.getItem('speech-device')
  if (!/^[a-z0-9]{10}$/.test(device || '')) {
    device = (Math.random().toString(36) + '0000000000').slice(2, 12)
    try { localStorage.setItem('speech-device', device) } catch {}
  }
  let touched = 0
  for (const name of ['pointerdown', 'keydown']) window.addEventListener(name, () => { touched = Date.now() }, { capture: true, passive: true })
  const heard = () => { try { return JSON.parse(localStorage.getItem(HEARD) || '[]') } catch { return [] } }
  const markHeard = id => { try { localStorage.setItem(HEARD, JSON.stringify([...heard().filter(x => x !== id), id].slice(-100))) } catch {} }

  const panel = h('section', { className: 'questions-panel speech-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'speech-title')
  const chip = h('button', { type: 'button', className: 'questions-chip speech-chip', hidden: true })
  document.body.append(panel, chip)

  let tab = null            // the active tab, from the last poll
  let wanted = false        // the panel is open
  let state = 'idle'        // idle | speaking | blocked
  let blockedItem = null    // {id, at} of the reply a tap should play: its yellow pill shows on any tab
  let shown = null          // {id, text} loaded for the panel
  const texts = new Map()   // id -> text

  const offered = () => (state === 'blocked' && blockedItem) || tab?.speech || null
  const side = window.sidePanel.add({
    name: 'speech', panel, chip,
    tone: () => state === 'blocked' ? 'you' : 'quiet',
    ready: () => wanted && Boolean(offered()),
    chipText() {
      const s = offered()
      if (!s) return ''
      if (state === 'blocked') return 'Tap to hear'
      return state === 'speaking' && playing === s.id ? 'Speaking…' : 'Read aloud'
    },
    draw(node) {
      const text = this.chipText()
      if (node.textContent === text) return
      node.replaceChildren(TowerIcons.icon('speaker'), h('span', { textContent: text }))
    },
    covers() {},
  })
  const place = window.sidePanel.place

  async function text(id) {
    if (texts.has(id)) return texts.get(id)
    const response = await fetch(`/speech?id=${id}`, { cache: 'no-store' })
    const data = await response.json()
    if (!response.ok) throw new Error(data.text || 'gone')
    texts.set(id, data.text)
    return data.text
  }

  // Chrome stops a long utterance after about 15 s with some voices: queue it in sentence-sized pieces instead.
  function pieces(words) {
    const out = []
    for (const line of words.split('\n')) {
      let rest = line.trim()
      while (rest.length > 220) {
        const cut = Math.max(rest.lastIndexOf('. ', 220), rest.lastIndexOf('? ', 220), rest.lastIndexOf('! ', 220),
          rest.lastIndexOf(', ', 220), rest.lastIndexOf(' ', 220))
        const at = cut > 40 ? cut + 1 : 220
        out.push(rest.slice(0, at).trim())
        rest = rest.slice(at).trim()
      }
      if (rest) out.push(rest)
    }
    return out
  }
  function voice() {
    const all = synth.getVoices()
    const en = all.filter(v => /^en(-|_|$)/i.test(v.lang))
    // On-device voices first: Chrome's "Google …" voices send the text to Google to make the sound.
    return en.find(v => v.localService && v.default) ?? en.find(v => v.localService && /en-US/i.test(v.lang))
      ?? en.find(v => v.localService) ?? all.find(v => v.default) ?? null
  }

  let playing = 0
  let run = 0
  // Speed: 1.2× by default (the engines' 1× is slow for listening to a status), kept per browser. A change while it
  // speaks goes on from the piece it is in.
  const RATES = [1, 1.2, 1.4, 1.7, 2]
  let rate = RATES.includes(Number(localStorage.getItem('speech-rate'))) ? Number(localStorage.getItem('speech-rate')) : 1.2
  let current = null   // {id, parts, at}: what speaks now, and the piece it is in
  function setRate(next) {
    rate = next
    try { localStorage.setItem('speech-rate', String(next)) } catch {}
    if (state === 'speaking' && current) speak(current.id, current.parts, current.at)
    else render()
  }

  function speak(id, words, from = 0) {
    synth.cancel()
    const mine = ++run
    playing = id
    state = 'speaking'
    const parts = Array.isArray(words) ? words : pieces(words)
    current = { id, parts, at: from }
    let started = false
    const chosen = voice()
    parts.forEach((part, i) => {
      if (i < from) return
      const u = new SpeechSynthesisUtterance(part)
      u.lang = 'en-US'
      u.rate = rate
      try { if (chosen) { u.voice = chosen; u.lang = chosen.lang } } catch {}   // the default voice then
      u.onstart = () => { started = true; if (mine === run) current.at = i }
      u.onend = () => { if (mine === run && i === parts.length - 1) finish() }
      u.onerror = event => {
        if (mine !== run) return
        log('error', event.error)
        if (event.error === 'not-allowed') blocked(id)
        else if (event.error !== 'interrupted' && event.error !== 'canceled') finish()
      }
      synth.speak(u)
    })
    // Safari refuses without a word when the page had no tap: nothing starts.
    window.setTimeout(() => { if (mine === run && !started && !synth.speaking) blocked(id) }, 2500)
    render()
    place()
  }
  function finish() { state = 'idle'; playing = 0; current = null; render(); place() }
  function blocked(id) {
    run += 1
    synth.cancel()
    state = 'blocked'
    blockedItem = { id, at: Date.now() / 1000 }
    playing = 0
    log('blocked', id)
    render()
    place()
  }
  function stop() { run += 1; synth.cancel(); finish() }

  async function play(id, from) {
    try {
      const words = await text(id)
      speak(id, from ? `From ${from}. ${words}` : words)
    } catch (error) {
      log('load failed', id, String(error))
    }
  }

  // ---------------------------------------------------------------- the panel

  function render() {
    if (!wanted) return
    const s = offered()
    const close = h('button', { type: 'button', className: 'questions-close', onclick: () => api.close() }, TowerIcons.icon('x'))
    close.title = 'Close'
    close.setAttribute('aria-label', 'Close')
    const talking = state === 'speaking' && playing === s?.id
    const replay = h('button', { type: 'button', className: 'questions-go', onclick: () => s && play(s.id) },
      TowerIcons.icon(talking ? 'redo' : 'speaker'), h('span', { textContent: talking ? 'Start again' : 'Play' }))
    const halt = h('button', { type: 'button', disabled: !talking, onclick: stop }, TowerIcons.icon('stop'), h('span', { textContent: 'Stop' }))
    const body = h('p', { className: 'speech-text', textContent: shown?.id === s?.id ? shown.text : 'Loading…' })
    panel.replaceChildren(
      h('header', {}, h('div', {}, h('h2', { id: 'speech-title', textContent: 'Read aloud' }),
        h('p', { textContent: s ? new Date(s.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '' })), close),
      h('div', { className: 'questions-list' }, h('div', { className: 'speech-item' }, body,
        h('div', { className: 'speech-actions' }, replay, halt),
        h('div', { className: 'speech-speed', role: 'group', ariaLabel: 'Speed' }, h('span', { textContent: 'Speed' }),
          ...RATES.map(r => {
            const b = h('button', { type: 'button', textContent: `${r}×`, onclick: () => setRate(r) })
            b.setAttribute('aria-pressed', String(r === rate))
            return b
          })))))
  }
  async function load() {
    const s = offered()
    if (!s || shown?.id === s.id) return
    try {
      shown = { id: s.id, text: await text(s.id) }
    } catch {
      shown = { id: s.id, text: 'This reply is gone.' }
    }
    render()
  }

  // ---------------------------------------------------------------- new replies

  const claiming = new Set()
  async function consider(windows) {
    if (document.hidden) return
    const now = Date.now() / 1000
    const done = heard()
    const fresh = windows.filter(w => w.speech && !done.includes(w.speech.id) && !claiming.has(w.speech.id))
    for (const w of fresh) {
      const { id, at } = w.speech
      markHeard(id)
      if (now - at > PLAY_S) continue
      claiming.add(id)
      const wait = Date.now() - touched < RECENT_MS ? 0 : LATE_MS
      window.setTimeout(async () => {
        try {
          const response = await fetch('/speech', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id, device }) })
          const data = await response.json()
          log('claim', id, data)
          if (response.ok && data.won) play(id, w.active ? null : TowerIcons.name(w.name).trim())
        } catch (error) {
          log('claim failed', id, String(error))
        } finally {
          claiming.delete(id)
        }
      }, wait)
    }
  }

  let lastTab = null
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    if (tab?.id !== lastTab) { lastTab = tab?.id ?? null; wanted = false }
    consider(event.detail)
    if (wanted) load()
    place()
  })
  chip.addEventListener('click', () => {
    const s = offered()
    if (!s) return
    if (state === 'blocked') { state = 'idle'; blockedItem = null; play(s.id) }   // inside the tap: allowed now
    api.open()
  })
  panel.addEventListener('keydown', event => {
    if (event.isComposing || event.key !== 'Escape') return
    api.close()
    event.preventDefault()
  })

  const api = {
    open() {
      wanted = true
      side.raise()
      render()
      load()
      place()
    },
    close() {
      wanted = false
      const focused = panel.contains(document.activeElement)
      place()
      if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
    },
    stop,
  }
  window.speechPanel = api
})()
