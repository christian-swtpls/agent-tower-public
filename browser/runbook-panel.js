// The steps panel: commands an agent prepared for the user to start (the show_runbook tool, agent_tower/runbook.py),
// beside its terminal. A click on Run starts the current step, once, in a tmux pane under the agent's; the next one
// unlocks when it succeeded. The Tower decides whether a click counts: this page sends the fingerprint of the step it
// showed. Nothing here is kept in the browser but which lists the user closed.
(() => {
  if (!document.getElementById('terminal-container')) return
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children.filter(child => child !== null && child !== undefined))
    return node
  }
  const button = (text, className, onclick) => h('button', { type: 'button', className, textContent: text, onclick })

  const panel = h('section', { className: 'questions-panel runbook-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'runbook-title')
  const chip = h('button', { type: 'button', className: 'questions-chip', hidden: true })
  document.body.append(panel, chip)

  const CLOSED = 'runbook-closed'
  const POLL = 2000
  const SETTLE = 1200         // Run stays off this long after what it would start changed: no click meant for something else
  const SURE = 5000           // how long "tap again" stands
  const ACTIVE = ['starting', 'running']
  let closed
  try { closed = JSON.parse(sessionStorage.getItem(CLOSED) || '[]') } catch { closed = [] }
  let tab = null
  let book = null             // the list on screen, as the Tower sent it
  let drawn = ''              // what it looked like, to leave the page alone while nothing changes
  let skew = 0                // this browser's clock minus the Tower's, in seconds
  let loading = false
  let wanted = null
  let busy = false
  let problem = ''
  let armed = null            // { action, until }: the first of two taps
  let settled = 0             // when Run may be pressed again
  let target = ''             // what Run would start now: step id + fingerprint
  const unfolded = new Map()  // <details> the user opened or closed
  const gone = new Set()

  const offered = () => tab?.runbook && !gone.has(tab.runbook.id) ? tab.runbook : null
  const currentStep = () => book?.steps.find(step => step.current) ?? null
  const span = seconds => {
    const s = Math.max(0, Math.round(seconds))
    return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`
  }
  const label = runbook => {
    const of = `${runbook.step} of ${runbook.total}`
    return { ready: `Step ${of} is ready`, held: `Step ${of} waits for the agent`, starting: `Step ${of} is starting`,
      running: `Step ${of} is running`, failed: `Step ${of} failed`, unknown: `Step ${of} was cut off`,
      finished: `All ${runbook.total} steps are through` }[runbook.state] ?? 'Steps to run'
  }

  const side = window.sidePanel.add({
    panel, chip,
    ready: () => Boolean(book),
    chipText: () => offered() ? label(offered()) : '',
    covers() {},
  })
  const place = window.sidePanel.place

  // ---------------------------------------------------------------- drawing

  function fold(key, open, summary, ...content) {
    const details = h('details', { open: unfolded.get(key) ?? open }, h('summary', {}, ...[summary].flat()), ...content)
    details.addEventListener('toggle', () => unfolded.set(key, details.open))
    return details
  }

  const text = (name, value) => h('p', { className: 'runbook-text' }, h('b', { textContent: name }), value)

  function drawChange(step) {
    const { changed } = step
    const said = []
    if (changed.new) said.push(h('p', { textContent: 'The agent added this step after you opened the list.' }))
    if (changed.command) said.push(h('p', { textContent: 'The command was:' }), h('pre', { textContent: changed.command }))
    const names = { what: 'what it does', rollback: 'how to take it back', risk: 'the risk', cwd: 'the folder' }
    if (changed.texts?.length) said.push(h('p', { textContent: `Changed too: ${changed.texts.map(t => names[t]).join(', ')}.` }))
    if (changed.files?.length) said.push(h('p', { textContent: `Other content in: ${changed.files.join(', ')}` }))
    if (!said.length) said.push(h('p', { textContent: 'Its title changed.' }))
    return h('div', { className: 'runbook-change' }, h('b', { textContent: 'Changed since you looked' }), ...said)
  }

  function drawFile(step, file) {
    const key = `${step.id} ${file.path}`
    if (file.text === null) return h('p', { className: 'runbook-file', textContent: file.path })
    return fold(key, false, file.path, h('pre', { className: 'runbook-script', textContent: file.text + (file.cut ? '\n… (longer: open the file)' : '') }))
  }

  function drawStep(step) {
    const took = step.started_at && step.ended_at ? span(step.ended_at - step.started_at) : ''
    const state = {
      todo: step.current ? (step.hold ? 'Waits for the agent' : '') : 'Locked',
      starting: 'Starting…', running: 'Running', done: `Done · ${took}`, skipped: 'Skipped',
      failed: `Failed · exit ${step.exit_code ?? '?'} · ${took}`, unknown: 'Cut off',
    }[step.state]
    const status = h('span', { className: 'runbook-state', textContent: state })
    if (step.state === 'running') status.dataset.since = step.started_at
    const summary = [h('span', { className: 'runbook-mark', ariaHidden: 'true',
      textContent: { done: '✓', failed: '✕', unknown: '?', skipped: '–', running: '▶', starting: '▶' }[step.state] ?? step.pos }),
      h('span', { className: 'runbook-name' }, h('b', { textContent: step.title }), step.risk ? h('em', { textContent: step.risk }) : null), status]
    const body = h('div', { className: 'runbook-body' },
      step.changed ? drawChange(step) : null,
      step.error ? h('p', { className: 'runbook-error', textContent: step.state === 'unknown'
        ? `Nobody knows how far it got: ${step.error}. Check before you run it again.` : `Last try: ${step.error}.` }) : null,
      text('What it does', step.what), text('To take it back', step.rollback),
      h('pre', { className: 'runbook-command', textContent: step.command }),
      h('p', { className: 'runbook-file', textContent: `in ${step.cwd}` }),
      ...(step.files ?? []).map(file => drawFile(step, file)),
      'output' in step ? h('div', {}, h('p', { className: 'runbook-file', textContent: step.hide_output ? 'Its output is only in the terminal.'
        : step.output === null ? 'Its terminal is gone, and the output with it.' : 'Last lines' }),
      step.output ? h('pre', { className: 'runbook-output', textContent: step.output }) : null) : null,
      step.clicked_by && step.started_at ? h('p', { className: 'runbook-file', textContent:
        `Started ${new Date(step.clicked_at * 1000).toLocaleString()} from ${step.clicked_by}` }) : null)
    // The step in front opens by itself; a fold the user made counts for this phase of it only.
    const details = fold(`${step.id} ${step.current}`, step.current, summary, body)
    details.className = `runbook-step runbook-${step.state}${step.current ? ' runbook-current' : ''}`
    return details
  }

  // One piece per step. How far a running command is, nobody knows: its piece only pulses, in time across redraws.
  function drawBar() {
    const bar = h('div', { className: 'runbook-bar', ariaHidden: 'true' }, ...book.steps.map(step =>
      h('i', { className: `runbook-piece-${step.state}${step.current ? ' runbook-piece-current' : ''}` })))
    bar.style.setProperty('--pulse-at', `-${Date.now() % 1600}ms`)
    return bar
  }

  function render() {
    const list = panel.querySelector('.questions-list')
    const scroll = list?.scrollTop ?? 0
    const focused = panel.contains(document.activeElement)
    const close = button('✕', 'questions-close', () => api.close())
    close.title = 'Close, keep the steps'
    close.setAttribute('aria-label', close.title)
    const through = book.steps.filter(step => ['done', 'skipped'].includes(step.state)).length
    const status = h('p', { className: 'questions-status' })
    status.setAttribute('role', 'status')
    panel.replaceChildren(
      h('header', {}, h('div', {}, h('h2', { id: 'runbook-title', textContent: book.title }),
        h('p', { textContent: `${through} of ${book.steps.length} through` })), close),
      drawBar(),
      h('div', { className: 'questions-list' }, ...book.steps.map(drawStep)),
      h('footer', {}, status, h('div', { className: 'runbook-buttons' })))
    panel.querySelector('.questions-list').scrollTop = scroll
    for (const pre of panel.querySelectorAll('.runbook-output')) pre.scrollTop = pre.scrollHeight
    if (focused) panel.focus({ preventScroll: true })
    refresh()
  }

  const isArmed = action => armed?.action === action && Date.now() < armed.until
  // Two taps for what a slip of the thumb must not do.
  const twice = (action, label, sure, className, body) => {
    const b = button(isArmed(action) ? sure : label, className, () => {
      if (isArmed(action)) { armed = null; act(action, body); return }
      armed = { action, until: Date.now() + SURE }
      refresh()
      window.setTimeout(refresh, SURE + 50)
    })
    b.classList.toggle('runbook-sure', isArmed(action))
    return b
  }

  // The footer: what can be done now. Drawn again on its own, so the steps stay as the user left them.
  let footer = ''
  function refresh() {
    const row = panel.querySelector('.runbook-buttons')
    if (!book || !row) return
    const step = currentStep()
    const wait = settled - Date.now()
    const look = JSON.stringify([step?.id, step?.state, step?.fingerprint, step?.changed, step?.hold, busy, problem, armed?.action,
      armed && Date.now() < armed.until, wait > 0, book.state])
    if (look === footer && row.childElementCount) return
    footer = look
    const buttons = []
    let say = ''
    if (!step) {
      say = 'All steps are through.'
      buttons.push(button('Close list', 'questions-go', () => act('dismiss')))
    } else if (ACTIVE.includes(step.state)) {
      say = step.state === 'running' ? 'Runs in the terminal pane under the agent.' : ''
      buttons.push(twice('stop', 'Stop', 'Really stop it?', 'questions-quiet'), button('Go to terminal', 'runbook-wide', terminalPane))
    } else {
      buttons.push(twice('dismiss', 'Dismiss', 'Close the list?', 'questions-quiet'))
      if (step.state !== 'todo') buttons.push(twice('skip', 'Skip', 'Really skip it?', '', { step: step.id }))
      const click = { step: step.id, fingerprint: step.fingerprint }
      const name = step.state === 'todo' ? `Run step ${step.pos}` : `Run step ${step.pos} again`
      let go
      if (step.changed) {
        say = `Step ${step.pos} is not what you saw before. Look at it first.`
        go = button('I have read it', 'questions-go', () => act('ack', click))
      } else if (step.state === 'todo' && step.hold) {
        say = `The agent checks first: ${step.hold}`
        go = button(name, 'questions-go')
      } else {
        go = step.risk ? twice('run', name, `Tap again: ${step.risk}`, 'questions-go', click) : button(name, 'questions-go', () => act('run', click))
      }
      if (step.risk) go.classList.add('runbook-risky')
      if (step.state === 'todo' && step.hold && !step.changed) go.dataset.off = '1'
      if (wait > 0) {
        go.dataset.off = '1'
        window.setTimeout(refresh, wait + 20)
      }
      buttons.push(go)
    }
    const at = row.contains(document.activeElement) ? [...row.children].indexOf(document.activeElement) : -1
    row.replaceChildren(...buttons)
    for (const b of buttons) b.disabled = busy || Boolean(b.dataset.off)
    if (at >= 0) (row.children[at]?.disabled === false ? row.children[at] : panel).focus({ preventScroll: true })
    const status = panel.querySelector('.questions-status')
    status.textContent = problem || say
    status.classList.toggle('questions-problem', Boolean(problem))
  }

  window.setInterval(() => {
    const status = panel.querySelector('[data-since]')
    if (status && !panel.hidden) status.textContent = `Running · ${span(Date.now() / 1000 - skew - Number(status.dataset.since))}`
  }, 1000)

  // ---------------------------------------------------------------- loading

  function take(data) {
    if (offered()?.id !== data.id) return   // another tab by now
    if (book?.id !== data.id) { unfolded.clear(); problem = ''; armed = null }
    skew = Date.now() / 1000 - data.now
    const { now, ...rest } = data
    const looks = JSON.stringify(rest)
    book = rest
    const step = currentStep()
    const aim = JSON.stringify([step?.id, step?.fingerprint, step?.state, step?.changed, step?.hold])
    if (aim !== target) {
      target = aim
      settled = Date.now() + SETTLE
      armed = null
      problem = ''
    }
    if (looks !== drawn || !panel.childElementCount) { drawn = looks; render() }
    else refresh()
  }

  async function ask(body) {
    const response = body.action === 'show' ? await fetch(`/runbook?id=${body.id}`, { cache: 'no-store' })
      : await fetch('/runbook', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    return { text: 'Agent Tower did not answer.', ...await response.json(), ok: response.ok }
  }

  async function load(id, focus = false) {
    if (loading) return
    loading = true
    try {
      let data = await ask({ action: 'show', id })
      if (data.ok) take(data)
      else if (data.gone) { gone.add(id); hide() }
      if (data.ok && focus) side.raise()
      place()
      // Only what is really on screen counts as seen.
      if (data.ok && data.unseen && book?.id === id && !panel.hidden && document.visibilityState === 'visible') {
        data = await ask({ action: 'seen', id })
        if (data.ok) take(data)
      }
      if (focus && book?.id === id) panel.focus({ preventScroll: true })
    } catch {
      if (book?.id === id) { problem = 'No connection: this may be out of date.'; refresh() }
    } finally {
      loading = false
    }
  }

  function hide() {
    const focused = panel.contains(document.activeElement)
    book = null
    drawn = footer = target = ''
    panel.replaceChildren()
    place()
    if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
  }

  function sync() {
    const set = offered()
    if (book && book.id !== set?.id) hide()
    if (!set) { place(); return }
    if (wanted === set.id) {
      wanted = null
      closed = closed.filter(id => id !== set.id)
      remember()
      load(set.id, true)
      return
    }
    if (book) {
      if (!busy && (book.version !== set.version || book.unseen)) load(set.id)
    } else if (!closed.includes(set.id)) {
      const typing = document.activeElement?.matches?.('#terminal-container textarea')
      if (!(window.sidePanel.narrow() && typing)) load(set.id)   // never cover the terminal under someone's fingers
    }
    place()
  }
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    sync()
  })
  // Output and a changed script don't raise the list's version.
  window.setInterval(() => { if (book && !panel.hidden && !busy && document.visibilityState === 'visible') load(book.id) }, POLL)
  chip.addEventListener('click', () => { if (tab) api.open(tab) })

  // ---------------------------------------------------------------- the user's clicks

  async function act(action, body = {}) {
    if (busy || !book) return
    const { id } = book
    busy = true
    problem = ''
    refresh()
    let result
    try {
      result = await ask({ action, id, ...body })
    } catch {
      result = { ok: false, text: 'No connection. Look at the steps again before you click.' }
    }
    busy = false
    if (action === 'dismiss' && (result.ok || result.gone)) { gone.add(id); hide(); return }
    loading = false
    await load(id)
    if (book?.id === id) {
      problem = result.ok ? '' : result.text
      refresh()
    }
  }

  async function terminalPane() {
    await act('terminal')
    if (window.sidePanel.narrow()) api.close()
    window.term?.focus()
  }

  panel.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.isComposing) return
    event.preventDefault()
    api.close()
  })

  function remember() {
    try { sessionStorage.setItem(CLOSED, JSON.stringify(closed.slice(-50))) } catch {}
  }

  const api = {
    label: target => target.runbook ? label(target.runbook) : '',
    open(target) {
      wanted = target.runbook?.id ?? null
      if (tab?.id === target.id) sync()
    },
    close() {
      if (!book) return
      closed.push(book.id)
      remember()
      hide()
    },
  }
  window.runbookPanel = api
})()
