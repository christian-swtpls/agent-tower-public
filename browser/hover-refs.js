// Issue and PR hover cards. Hovering a reference (app#812, lola-market-app#812, owner/repo#812, a GitHub issue or PR
// address) for 300 ms shows a small card: title, state, board column (GET /issue, issue_info.py). A click opens the
// GitHub page the way terminal links open. A bare #1235 is never a reference (the owner's rule).
//
// One file, three places (data-mode on its script tag):
//   tower     the tower page (inlined by window_bar.py): any DOM text under the pointer (caretRangeFromPoint, no
//             per-panel hooks), and the terminal through an xterm link provider;
//   opencode  OpenCode 2's wrapper page (opencode2_page.js): the app draws on a canvas but mirrors its text into an
//             invisible accessibility layer inside the iframe; that layer is hit-tested in the frame's coordinates;
//   dom       OpenCode 1.x's page (opencode_web.js): DOM text, as on the tower page.
// The matcher is issue_info.py's REF_SOURCE; tests check both against the same cases.
(() => {
  const root = typeof window !== 'undefined' ? window : globalThis
  const REF_SOURCE = String.raw`(?<![A-Za-z0-9_./#&-])(?:https?://(?:www\.)?github\.com/(?<uo>[A-Za-z0-9][A-Za-z0-9_.-]*)/(?<ur>[A-Za-z0-9_.-]+)/(?<uk>issues|pull)/(?<un>[0-9]{1,7})|(?<o>[A-Za-z0-9][A-Za-z0-9_.-]*)/(?<r>[A-Za-z0-9_.-]+)#(?<n>[0-9]{1,7})|(?<a>[A-Za-z0-9][A-Za-z0-9_.-]*)#(?<an>[0-9]{1,7}))(?![A-Za-z0-9_])`
  const MAYBE = /#[0-9]|github\.com\//   // cheap test before the real matcher

  // Prefix (lowercased) -> owner/repo: the aliases, and the repo part of every full name (an alias wins).
  function namesOf(repos) {
    const out = {}
    for (const full of Object.values(repos || {})) {
      const name = String(full).split('/')[1]?.toLowerCase()
      if (name && !(name in out)) out[name] = full
    }
    for (const [alias, full] of Object.entries(repos || {})) out[alias.toLowerCase()] = full
    return out
  }
  let known = {}

  // Every reference in text: {start, end, text, repo, number, kind ('issue'|'pr'|null), ref, url}
  function find(text, names = known) {
    const out = []
    if (!text || !MAYBE.test(text)) return out
    for (const m of String(text).matchAll(new RegExp(REF_SOURCE, 'g'))) {
      const g = m.groups
      let repo, number, kind = null
      if (g.un) { repo = `${g.uo}/${g.ur}`; number = +g.un; kind = g.uk === 'pull' ? 'pr' : 'issue' }
      else if (g.n) { repo = `${g.o}/${g.r}`; number = +g.n }
      else { repo = Object.prototype.hasOwnProperty.call(names, g.a.toLowerCase()) ? names[g.a.toLowerCase()] : null; number = +g.an }
      if (!repo) continue
      out.push({ start: m.index, end: m.index + m[0].length, text: m[0], repo, number, kind, ref: `${repo}#${number}`, alias: !!g.a,
        url: `https://github.com/${repo}/${kind === 'pr' ? 'pull' : 'issues'}/${number}` })
    }
    return out
  }

  // ---- The second card's lines (GET /issue?more=1), as data: [class, text] or ['chips', [[class, text], …]]
  function ago(iso, now = Date.now()) {
    const t = Date.parse(iso)
    if (!Number.isFinite(t)) return null
    const s = Math.max(0, (now - t) / 1000)
    for (const [n, unit] of [[31536000, 'y'], [2592000, 'mo'], [604800, 'w'], [86400, 'd'], [3600, 'h'], [60, 'min']]) {
      if (s >= n) return `${Math.floor(s / n)} ${unit} ago`
    }
    return 'just now'
  }
  const REVIEW = { approved: 'approved', changes_requested: 'changes requested', review_required: 'required' }
  const CHECKS = { success: '✓', failure: '✗', error: '✗', pending: '…', expected: '…' }
  const refState = (r) => r.state === 'merged' ? 'merged' : r.draft && r.state === 'open' ? 'draft' : r.state || ''
  // The ref as a person writes it: the shortest configured name for its repo (app#2833), else the repo's name.
  function shortRef(repo, number, names = known) {
    const keys = Object.keys(names).filter((k) => names[k] === repo).sort((a, b) => a.length - b.length)
    return `${keys[0] || String(repo).split('/')[1] || repo}#${number}`
  }
  function moreLines(d, label, now = Date.now(), names = known) {
    const lines = [], join = (parts) => parts.filter(Boolean).join(' · ')
    const opened = d.created_at && ago(d.created_at, now), updated = d.updated_at && ago(d.updated_at, now)
    lines.push(['info', join([label, d.kind === 'pr' ? 'PR' : 'issue', d.author && `by ${d.author}`, opened && `opened ${opened}`,
      updated && `updated ${updated}`, Number.isInteger(d.comments) && d.comments > 0 && `💬 ${d.comments}`])])
    const chips = [...(d.labels || []).map((l) => ['label', l]), ...(d.assignees || []).map((a) => ['assignee', `→ ${a}`])]
    if (chips.length) lines.push(['chips', chips])
    if (d.excerpt) lines.push(['excerpt', d.excerpt])
    const c = d.last_comment
    if (c && c.text) lines.push(['comment', `${join([c.author, c.at && ago(c.at, now)]).replace(' · ', ', ')}: ${c.text}`])
    const row = (kind, r) => {
      const name = shortRef(r.repo || d.repo, r.number, names)   // never a bare #N
      return ['ref', join([`${kind} ${name}`, refState(r), r.title])]
    }
    if (d.kind === 'pr') {
      const diff = Number.isInteger(d.additions) && Number.isInteger(d.deletions) ? `+${d.additions} −${d.deletions}` : null
      const pr = join([d.review && REVIEW[d.review] && `review: ${REVIEW[d.review]}`, d.checks && `checks: ${CHECKS[d.checks] || d.checks}`,
        diff, d.base && d.head && `${d.base} ← ${d.head}`])
      if (pr) lines.push(['pr', pr])
      for (const r of (d.closing_issues || []).slice(0, 3)) lines.push(row('Issue', r))
    } else {
      for (const r of (d.linked_prs || []).slice(0, 3)) lines.push(row('PR', r))
    }
    return lines
  }

  const api = { REF_SOURCE, find, namesOf, ago, moreLines }
  root.HoverRefs = api
  if (typeof document === 'undefined' || root.__hoverRefs) return
  root.__hoverRefs = true

  // ---- Data: GET /issue (window_bar.py). XMLHttpRequest, not fetch: OpenCode 1.x's page rewrites fetch to its prefix.
  function getJSON(url) {
    return new Promise((resolve) => {
      const x = new XMLHttpRequest()
      x.open('GET', url)
      x.responseType = 'json'
      x.timeout = 8000
      x.onload = () => resolve(x.response && typeof x.response === 'object' ? x.response : { error: 'unavailable' })
      x.onerror = x.ontimeout = () => resolve({ error: 'unavailable' })
      x.send()
    })
  }
  const ask = (url) => (root.HoverRefsFetch || getJSON)(url).catch(() => ({ error: 'unavailable' }))
  const cards = new Map()   // ref (+ " more") -> {until, promise}
  function load(ref, more = false) {
    const key = more ? `${ref} more` : ref
    const hit = cards.get(key)
    if (hit && hit.until > Date.now()) return hit.promise
    const promise = ask('/issue?ref=' + encodeURIComponent(ref) + (more ? '&more=1' : ''))
    cards.set(key, { until: Date.now() + 30e3, promise })
    promise.then((d) => cards.set(key, { until: Date.now() + (d && !d.error ? 60e3 : 30e3), promise }))
    if (cards.size > 300) cards.delete(cards.keys().next().value)
    return promise
  }
  function loadNames() { ask('/issue').then((d) => { if (d && d.repos && typeof d.repos === 'object') known = d.repos }) }
  loadNames()
  setInterval(loadNames, 5 * 60e3)

  function openUrl(url) {
    if (!/^https:\/\/github\.com\//.test(url)) return
    const page = window.open()   // the tower page's window.open (chrome-window.js) takes it from here, as for terminal links
    if (!page) return
    try { page.opener = null } catch {}
    page.location.href = url
  }

  // ---- The card, in this (outer) document
  const card = document.createElement('div')
  card.className = 'hover-ref-card'
  card.setAttribute('role', 'tooltip')
  card.hidden = true
  const marks = []
  const ERRORS = { 'not found': 'Not found', 'gh not signed in': 'gh not signed in', 'gh not installed': 'gh not installed',
    timeout: 'GitHub took too long' }
  function state(d) {
    if (d.kind === 'pr' && d.state === 'merged') return ['Merged', 'merged']
    if (d.kind === 'pr' && d.draft && d.state === 'open') return ['Draft', 'draft']
    if (d.state === 'open') return ['Open', 'open']
    return ['Closed', d.kind === 'pr' ? 'closed-pr' : 'closed']
  }
  const el = (tag, className, textContent) => Object.assign(document.createElement(tag), { className, textContent })
  // base: the first answer (null while it loads); more: undefined while the second loads, null when it failed
  function render(base, more, label) {
    const row = el('div', 'hover-ref-meta')
    const parts = [row]
    if (!base) row.append(el('span', 'hover-ref-quiet', 'Loading…'))
    else if (base.error) row.append(el('span', 'hover-ref-quiet', ERRORS[base.error] || 'Unavailable'))
    else {
      parts.unshift(el('div', 'hover-ref-title', base.title))
      const [text, kind] = state(base)
      row.append(el('span', `hover-ref-state is-${kind}`, text),
        base.column ? el('span', 'hover-ref-col', base.column) : el('span', 'hover-ref-quiet', 'Not on the board'))
      if (more === undefined) parts.push(el('div', 'hover-ref-more hover-ref-quiet', '…'))
      else if (more && !more.error) {
        for (const [kind, value] of moreLines(more, label)) {
          if (kind !== 'chips') { parts.push(el('div', `hover-ref-more hover-ref-${kind}`, value)); continue }
          const chips = el('div', 'hover-ref-more hover-ref-chips')
          chips.append(...value.map(([cls, text]) => el('span', `hover-ref-${cls}`, text)))
          parts.push(chips)
        }
      }
    }
    card.replaceChildren(...parts)   // one swap: no flicker
  }
  // Near the pointer, inside the window. The side chosen first is kept when the card grows (the second answer), so it
  // never jumps across the pointer; it only slides to stay inside.
  function place(x, y, sides) {
    if (!card.isConnected) document.body.append(card)
    card.style.left = card.style.top = '0px'
    const w = card.offsetWidth, h = card.offsetHeight, W = innerWidth, H = innerHeight
    if (!sides.chosen) Object.assign(sides, { chosen: true, left: x + 12 + w > W - 6, up: y + 18 + h > H - 6 })
    const left = sides.left ? x - 12 - w : x + 12, top = sides.up ? y - 10 - h : y + 18
    card.style.left = `${Math.round(Math.max(6, Math.min(left, W - w - 6)))}px`
    card.style.top = `${Math.round(Math.max(6, Math.min(top, H - h - 6)))}px`
  }
  function mark(rects) {
    for (const m of marks.splice(0)) m.remove()
    for (const r of (rects || []).slice(0, 6)) {
      const m = Object.assign(document.createElement('div'), { className: 'hover-ref-mark' })
      Object.assign(m.style, { left: `${r.left}px`, top: `${r.bottom - 1}px`, width: `${r.width}px` })
      document.body.append(m)
      marks.push(m)
    }
  }

  // ---- Hovering: start(ref under the pointer) / end(), shared by the three sources
  let active = null, timer = 0
  const hover = {
    start(match, x, y, rects, key) {
      if (active && active.key === key) { active.x = x; active.y = y; return }
      hover.end()
      active = { key, match, x, y, rects }
      mark(rects)
      timer = setTimeout(() => {
        const mine = active
        if (!mine) return
        const label = mine.match.alias ? mine.match.text : mine.match.ref
        const sides = {}, show = () => { if (active === mine) { render(mine.base, mine.more, label); place(mine.x, mine.y, sides) } }
        mine.base = null
        render(null); card.hidden = false; place(mine.x, mine.y, sides)
        // The first answer shows at once; the second (more) is asked at the same time and added below when it comes.
        // An answer for a card that was closed or moved to another ref is dropped.
        load(mine.match.ref).then((d) => { mine.base = d || { error: 'unavailable' }; show() })
        load(mine.match.ref, true).then((d) => { mine.more = d && !d.error ? d : null; if (mine.base) show() })
      }, 300)
    },
    end() {
      clearTimeout(timer)
      if (active?.titled) { const [node, title] = active.titled; if (!node.hasAttribute('title')) node.setAttribute('title', title) }
      active = null
      card.hidden = true
      mark(null)
    },
    get active() { return active },
  }
  api.hover = hover
  addEventListener('keydown', (e) => { if (e.key === 'Escape') hover.end() }, true)
  addEventListener('scroll', () => hover.end(), true)
  addEventListener('wheel', () => hover.end(), { capture: true, passive: true })
  addEventListener('blur', () => hover.end())

  const ids = new WeakMap()
  let nextId = 0
  const idOf = (node) => { if (!ids.has(node)) ids.set(node, ++nextId); return ids.get(node) }
  const inside = (r, x, y) => x >= r.left - 1 && x <= r.right + 1 && y >= r.top - 1 && y <= r.bottom + 1
  const SKIP = 'input,textarea,select,[contenteditable=""],[contenteditable="true"],.xterm,.hover-ref-card'
  const CONTROL = 'a,button,label,input,select,textarea,summary,[role="button"],[role="link"],[role="tab"],[role="menuitem"]'
  // A plain click on a ref (not a drag, not on a link or control, which keep their own click) opens it.
  function clickOpens(doc, toOuter = (r) => r) {
    let down = null
    doc.addEventListener('mousedown', (e) => { down = [e.clientX, e.clientY] }, true)
    doc.addEventListener('click', (e) => {
      const a = active, d = down
      if (!a || !a.rects || e.button !== 0 || !d || Math.hypot(e.clientX - d[0], e.clientY - d[1]) > 4) return
      if (e.target?.closest?.(CONTROL) || String(doc.getSelection?.() || '').length) return
      const [x, y] = toOuter([e.clientX, e.clientY])
      if (a.rects.some((r) => inside(r, x, y))) openUrl(a.match.url)
    }, true)
  }

  // ---- 1. DOM text (tower page, OpenCode 1.x)
  function caretAt(doc, x, y) {
    if (doc.caretRangeFromPoint) { const r = doc.caretRangeFromPoint(x, y); return r && { node: r.startContainer, offset: r.startOffset } }
    const p = doc.caretPositionFromPoint?.(x, y)
    return p && { node: p.offsetNode, offset: p.offset }
  }
  function attachDom(doc) {
    let last = null, frame = 0
    const end = () => { if (hover.active?.key.startsWith('dom:')) hover.end() }   // a terminal link has its own leave
    const probe = () => {
      frame = 0
      const e = last
      if (!e || e.buttons) return end()
      if (!e.target?.closest || e.target.closest(SKIP)) return end()
      const pos = caretAt(doc, e.clientX, e.clientY)
      const node = pos?.node
      if (!node || node.nodeType !== 3 || node.parentElement?.closest(SKIP)) return end()
      const m = find(node.data).find((m) => pos.offset >= m.start && pos.offset <= m.end)
      if (!m) return end()
      const range = doc.createRange()
      range.setStart(node, m.start); range.setEnd(node, m.end)
      const rects = [...range.getClientRects()]
      if (!rects.some((r) => inside(r, e.clientX, e.clientY))) return end()
      hover.start(m, e.clientX, e.clientY, rects, `dom:${idOf(node)}:${m.start}`)
      // The browser's own tooltip of a tower element (a title) would sit on the card: it is lifted while the card is
      // up. Only on the tower page; OpenCode's tooltips are its own.
      const a = hover.active
      if (mode === 'tower' && a && !a.titled) {
        const titled = node.parentElement?.closest('[title]')
        if (titled) { a.titled = [titled, titled.getAttribute('title')]; titled.removeAttribute('title') }
      }
    }
    doc.addEventListener('mousemove', (e) => { last = e; if (!frame) frame = requestAnimationFrame(probe) }, { passive: true })
    doc.documentElement.addEventListener('mouseleave', end)
    clickOpens(doc)
  }

  // ---- 2. The terminal: an xterm link provider. ttyd makes a new terminal on reconnect, so it is registered again on
  // the new one (as chrome-window.js does with its linkHandler). xterm asks providers in order and the first link wins,
  // so it goes before ttyd's WebLinksAddon (its GitHub addresses then get a card; the click opens them the same way).
  function attachTerminal() {
    let term = null
    const provider = {
      provideLinks(y, done) {
        const line = term?.buffer?.active?.getLine(y - 1)
        if (!line) return done(undefined)
        let text = ''
        const from = [], to = []   // per code unit: first and last cell column (wide characters take two)
        for (let x = 0, cell; x < line.length; x++) {
          cell = line.getCell(x, cell)
          if (!cell || !cell.getWidth()) continue
          const chars = cell.getChars() || ' '
          for (let i = 0; i < chars.length; i++) { from.push(x); to.push(x + cell.getWidth() - 1) }
          text += chars
        }
        const found = find(text)
        if (!found.length) return done(undefined)
        done(found.map((m) => ({
          range: { start: { x: from[m.start] + 1, y }, end: { x: to[m.end - 1] + 1, y } },
          text: m.text,
          decorations: { pointerCursor: true, underline: true },
          activate: () => openUrl(m.url),
          hover: (e) => hover.start(m, e.clientX, e.clientY, null, `term:${y}:${m.start}:${m.text}`),
          leave: () => hover.end(),
        })))
      },
    }
    function check() {
      const t = window.term
      if (!t || t === term || typeof t.registerLinkProvider !== 'function') return
      term = t
      t.registerLinkProvider(provider)
      try {   // xterm 5's own list; without it the provider still works, after WebLinksAddon
        const list = t._core?._linkProviderService?.linkProviders || t._core?.linkifier2?._linkProviders
        const at = Array.isArray(list) ? list.indexOf(provider) : -1
        if (at > 0) { list.splice(at, 1); list.unshift(provider) }
      } catch {}
    }
    check()
    setInterval(check, 2000)
  }

  // ---- 3. OpenCode 2: the accessibility layer inside its iframe, in the frame's own coordinates
  function attachLayer(frame) {
    let doc = null, spots = [], dirty = true, scanned = 0, last = null, raf = 0
    function scan() {
      spots = []
      const walk = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT, {
        acceptNode: (n) => MAYBE.test(n.data) && !n.parentElement?.closest('script,style,textarea,input')
          ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT })
      for (let n = walk.nextNode(); n && spots.length < 2000; n = walk.nextNode()) for (const m of find(n.data)) spots.push({ node: n, m })
      dirty = false
      scanned = Date.now()
    }
    const toOuter = ([x, y]) => { const f = frame.getBoundingClientRect(); return [f.left + x, f.top + y] }
    function probe() {
      raf = 0
      const e = last
      if (!doc || !e || e.buttons) return hover.end()
      if (dirty && Date.now() - scanned > 300) scan()
      const x = e.clientX, y = e.clientY
      for (const s of spots) {
        if (!s.node.isConnected) continue
        const range = doc.createRange()
        range.setStart(s.node, s.m.start); range.setEnd(s.node, s.m.end)
        const rects = [...range.getClientRects()]
        if (!rects.some((r) => inside(r, x, y))) continue
        const f = frame.getBoundingClientRect()
        const outer = rects.map((r) => ({ left: r.left + f.left, right: r.right + f.left, top: r.top + f.top, bottom: r.bottom + f.top,
          width: r.width }))
        hover.start(s.m, f.left + x, f.top + y, outer, `oc:${idOf(s.node)}:${s.m.start}`)
        return
      }
      hover.end()
    }
    function hook() {
      const d = frame.contentDocument
      if (!d || d === doc || !d.body) return
      doc = d
      dirty = true
      new MutationObserver(() => { dirty = true }).observe(d.body, { subtree: true, childList: true, characterData: true })
      d.addEventListener('mousemove', (e) => { last = e; if (!raf) raf = requestAnimationFrame(probe) }, { passive: true })
      d.addEventListener('wheel', () => hover.end(), { capture: true, passive: true })
      d.addEventListener('scroll', () => hover.end(), true)
      d.addEventListener('keydown', (e) => { if (e.key === 'Escape') hover.end() }, true)
      d.documentElement.addEventListener('mouseleave', () => hover.end())
      clickOpens(d, toOuter)
    }
    frame.addEventListener('load', hook)
    hook()
    setInterval(() => { hook(); if (dirty && doc && Date.now() - scanned > 500 && !last) scan() }, 500)
  }

  function styles() {
    if (document.querySelector('link[href="/hover-refs.css"]')) return
    document.head.append(Object.assign(document.createElement('link'), { rel: 'stylesheet', href: '/hover-refs.css' }))
  }
  const mode = document.currentScript?.dataset?.mode || 'tower'
  const ready = (f) => document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', f) : f()
  ready(() => {
    if (mode === 'opencode') {
      styles()
      const frame = document.querySelector('iframe')
      if (frame) attachLayer(frame)
    } else if (mode === 'dom') {
      styles()
      attachDom(document)
    } else {
      attachDom(document)
      attachTerminal()
    }
  })
})()
