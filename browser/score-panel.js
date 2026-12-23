// The session score beside the terminal (score_state.py, `GET /score`): the total with its 24 h change, whether the
// session has its beat, a line of the last 24 h, and the cards that make it up, grouped by where they stand. Beside or
// over the terminal like the questions and drafts panels. It opens from its chip, the tab menu or the tab's own chip
// and refreshes every 20 s while open; a tab whose session has no state file has no chip and no panel. Whether it is
// open, per tab, is side-panel.js's; this file only draws the score of the session on screen.
(() => {
  if (!document.getElementById('terminal-container')) return
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children.filter(child => child !== null && child !== undefined && child !== false))
    return node
  }
  const REFRESH_MS = 20000
  const MARK = { Working: '●', 'At its stop': '✓', Waiting: '◷' }

  const panel = h('section', { className: 'questions-panel score-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'score-title')
  const chip = h('button', { type: 'button', className: 'questions-chip score-chip', hidden: true })
  document.body.append(panel, chip)

  let tab = null        // the tab on screen while the panel is open, else null
  let data = null       // the last /score answer, with the session it is for (data.session)
  let timer = 0
  const loading = new Set()  // sessions whose answer is on its way
  const last = new Map()     // session -> its last answer: shown at once when its tab comes back, then refreshed
  const opened = new Set()   // refs of cards whose detail box is open
  const totals = new Map()   // session -> { last total, drops, falling }: a falling score turns its pill red

  const RANGES = [[1, '1 h'], [6, '6 h'], [24, '24 h'], [168, '7 d']]
  let hours = Number(localStorage.getItem('score-hours')) || 24
  const rangeName = () => (RANGES.find(r => r[0] === hours) ?? [24, '24 h'])[1]
  const sign = n => (n > 0 ? '+' : '') + n
  const clock = ts => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const when = ts => hours > 24 ? new Date(ts * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : clock(ts)

  // ---------------------------------------------------------------- drawing

  // The line: a step per change (a score holds until the next one), light fill under it, no library.
  function chart(series, now, marks = []) {
    const W = 320, H = 84, pad = 6
    const from = series[0][0], to = Math.max(now, series[series.length - 1][0])
    const values = series.map(point => point[1])
    const min = Math.min(...values), max = Math.max(...values)
    const x = ts => pad + (W - 2 * pad) * (to > from ? (ts - from) / (to - from) : 1)
    const y = v => H - pad - (H - 2 * pad) * (max > min ? (v - min) / (max - min) : .5)
    const pts = []
    series.forEach(([ts, v], i) => {
      if (i) pts.push([x(ts), y(series[i - 1][1])])
      pts.push([x(ts), y(v)])
    })
    pts.push([x(to), y(values[values.length - 1])])
    const line = pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ')
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`)
    svg.setAttribute('preserveAspectRatio', 'none')
    svg.setAttribute('role', 'img')
    svg.setAttribute('aria-label', `Session score over the last ${rangeName()}: from ${values[0]} to ${values[values.length - 1]}, lowest ${min}, highest ${max}`)
    const add = (name, attrs) => {
      const el = document.createElementNS(svg.namespaceURI, name)
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v)
      svg.append(el)
    }
    add('polygon', { class: 'score-area', points: `${pts[0][0]},${H - pad} ${line} ${pts[pts.length - 1][0]},${H - pad}` })
    add('polyline', { class: 'score-line', points: line, fill: 'none' })
    // Changes as dots; hovering or tapping the chart shows the nearest change: when, the total, which card made it.
    series.forEach(([ts, v], i) => { if (i) add('circle', { class: 'score-dot', cx: x(ts), cy: y(v), r: 2.2 }) })
    const cursor = document.createElementNS(svg.namespaceURI, 'line')
    cursor.setAttribute('class', 'score-cursor')
    cursor.setAttribute('y1', pad); cursor.setAttribute('y2', H - pad)
    svg.append(cursor)
    const readout = h('div', { className: 'score-readout', hidden: true })
    readout.setAttribute('aria-live', 'polite')
    const box = h('div', { className: 'score-chart' }, svg,
      h('span', { className: 'score-max', textContent: String(max), title: `Highest in ${rangeName()}` }),
      h('span', { className: 'score-min', textContent: String(min), title: `Lowest in ${rangeName()}` }), readout)
    const show = clientX => {
      const r = svg.getBoundingClientRect()
      const at = from + (to - from) * Math.min(1, Math.max(0, (clientX - r.left) / r.width - pad / W))
      let i = 0
      series.forEach(([ts], k) => { if (Math.abs(ts - at) < Math.abs(series[i][0] - at)) i = k })
      const [ts, v] = series[i], m = marks[i]
      cursor.setAttribute('x1', x(ts)); cursor.setAttribute('x2', x(ts)); cursor.style.display = 'block'
      readout.textContent = `${when(ts)} · ${v}` + (m ? ` · ${m.name} → ${m.score ?? '–'}` : i === 0 ? ' · start of range' : '')
      readout.hidden = false
    }
    const hide = () => { readout.hidden = true; cursor.style.display = 'none' }
    svg.addEventListener('pointermove', e => show(e.clientX))
    svg.addEventListener('pointerdown', e => show(e.clientX))
    svg.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide() })
    const axis = h('div', { className: 'score-axis' }, h('span', { textContent: when(from) }), h('span', { textContent: 'now' }))
    return h('div', {}, box, axis)
  }

  function ranges() {
    const bar = h('div', { className: 'score-ranges', role: 'group' })
    bar.setAttribute('aria-label', 'Time range')
    for (const [value, label] of RANGES) {
      const b = h('button', { type: 'button', textContent: label })
      b.setAttribute('aria-pressed', String(value === hours))
      b.addEventListener('click', () => {
        if (value === hours) return
        hours = value
        try { localStorage.setItem('score-hours', String(hours)) } catch {}
        load()
      })
      bar.append(b)
    }
    return bar
  }

  function detail(card) {
    const rows = card.history.slice(-8).map(([ts, score]) => h('li', {}, h('span', { textContent: clock(ts) }), h('b', { textContent: String(score ?? '–') })))
    return h('div', { className: 'score-detail' },
      h('p', { textContent: card.hint || (card.waiting ? `Waiting: ${card.waiting}` : 'Nothing left to do on this card.') }),
      rows.length ? h('ol', { className: 'score-history', 'aria-label': 'Score of this card over time' }, ...rows) : null,
      card.url ? h('a', { href: card.url, target: '_blank', rel: 'noopener noreferrer', textContent: 'Open on GitHub' }) : null)
  }

  function row(card, title) {
    const open = opened.has(card.ref)
    const mark = h('span', { className: 'score-mark' + (card.low ? ' score-low' : ''), textContent: card.low ? '!' : MARK[title] })
    mark.setAttribute('aria-label', card.low ? 'Needs attention' : title)
    const sub = [card.col, card.next && `next: ${card.next}`].filter(Boolean).join(' · ')
    const button = h('button', { type: 'button', className: 'score-card' + (card.low ? ' score-card-low' : '') },
      mark, h('span', { className: 'score-name' }, h('b', { textContent: card.name }), h('small', { textContent: sub })),
      h('span', { className: 'score-pts' + (card.score < 0 ? ' score-neg' : ''), textContent: card.score ?? '–' }))
    button.setAttribute('aria-expanded', String(open))
    button.addEventListener('click', () => {
      if (opened.has(card.ref)) opened.delete(card.ref)
      else opened.add(card.ref)
      render()
    })
    return h('li', {}, button, open ? detail(card) : null)
  }

  function render() {
    const scroll = panel.querySelector('.questions-list')?.scrollTop ?? 0
    if (!data) { panel.replaceChildren(); return }
    const close = h('button', { type: 'button', className: 'questions-close' })
    close.append(TowerIcons.icon('x'))
    close.title = 'Close'
    close.setAttribute('aria-label', 'Close')
    close.addEventListener('click', () => window.sidePanel.close('score'))
    const delta = data.delta24h
    const now = Date.now() / 1000
    const body = h('div', { className: 'questions-list' },
      h('div', { className: 'score-top' },
        h('div', { className: 'score-total' }, h('b', { textContent: String(data.total) }),
          h('span', { className: delta < 0 ? 'score-neg' : 'score-pos', textContent: `${sign(delta)} in ${rangeName()}` })),
        h('div', { className: 'score-facts' },
          h('span', { className: data.beat ? 'score-pos' : 'score-neg', textContent: data.beat ? '♥ beat' : 'no beat' }),
          h('span', { textContent: `idle ${data.idle}` }))),
      ranges(),
      chart(data.series, now, data.marks),
      ...data.groups.map(group => h('section', { className: 'score-group' },
        h('h3', { textContent: `${MARK[group.title]} ${group.title}` }),
        h('ul', {}, ...group.cards.map(card => row(card, group.title))))),
      data.last ? h('p', { className: 'score-last', textContent: `last ${clock(data.last.at)} ${data.last.name} → ${data.last.score ?? '–'}` }) : null)
    panel.replaceChildren(
      h('header', {}, h('div', {}, h('h2', { id: 'score-title', textContent: tab?.name ?? 'Score' }), h('p', { textContent: 'Session score' })), close),
      body)
    body.scrollTop = scroll
  }

  // ---------------------------------------------------------------- showing and placing

  const session = () => tab?.score?.session
  const place = window.sidePanel.place

  // Each answer belongs to the session it was asked for: it is drawn only while that session is on screen, and one
  // on its way for another tab never holds up this one's.
  async function load() {
    const asked = session()
    if (!asked || loading.has(asked)) return
    loading.add(asked)
    try {
      const response = await fetch(`/score?session=${encodeURIComponent(asked)}&hours=${hours}`, { cache: 'no-store' })
      if (session() !== asked) return   // another tab, or closed, by now
      if (!response.ok) { data = null; window.sidePanel.close('score'); return }
      data = { ...await response.json(), session: asked }
      last.delete(asked)
      last.set(asked, data)
      if (last.size > 30) last.delete(last.keys().next().value)
      render()
      place()
    } catch {
      // keep what is on screen: the next refresh tries again
    } finally {
      loading.delete(asked)
    }
  }

  window.sidePanel.add({
    name: 'score', panel, chip,
    // Quiet at the right end of the row; red while it falls.
    tone: t => totals.get(t.score?.session)?.falling ? 'falling' : 'score',
    chipText: t => t.score ? `Score ${t.score.total} ${totals.get(t.score.session)?.falling ? '↓' : '↑'}` : '',
    update(t, open) {
      const before = session()
      tab = open ? t : null
      if (!open) {
        if (timer) { window.clearInterval(timer); timer = 0 }
        if (data) { data = null; opened.clear(); panel.replaceChildren() }
        return
      }
      if (!timer) timer = window.setInterval(load, REFRESH_MS)
      if (data?.session !== session()) {   // another tab's score, or none yet: never show the last tab's
        if (before !== session()) opened.clear()
        data = last.get(session()) ?? null
        if (data) render()
        else panel.replaceChildren(h('header', {}, h('div', {}, h('h2', { id: 'score-title', textContent: t.name ?? 'Score' }), h('p', { textContent: 'Loading…' }))))
        load()
      }
    },
    covers() { if (data) render() },
  })

  // A drop in any tab's total turns its pill red.
  document.addEventListener('phone-tabs:windows', event => {
    for (const window of event.detail) {
      const s = window.score
      if (!s) continue
      const seen = totals.get(s.session)
      if (!seen) totals.set(s.session, { total: s.total, drops: 0, falling: false })
      else if (s.total !== seen.total) {
        if (s.total < seen.total) seen.drops++
        seen.falling = s.total < seen.total
        seen.total = s.total
      }
    }
  })
  chip.addEventListener('click', () => window.sidePanel.open('score'))
  panel.addEventListener('keydown', event => {
    if (event.isComposing || event.key !== 'Escape') return
    window.sidePanel.close('score')
    event.preventDefault()
  })

  window.scorePanel = {
    label: target => target.score ? `Session score (${target.score.total})` : '',
    shown: () => window.sidePanel.isOpen('score'),
    open(target) { if (target?.score) window.sidePanel.open('score', target.id) },
    close() { window.sidePanel.close('score') },
  }
})()
