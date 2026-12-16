// The questions panel: a session's open decisions (the ask_user tool, agent_tower/questions.py) as a clickable list
// beside its terminal; on a narrow screen it covers it, one question at a time with a check at the end. It opens by itself on the tab that asks, without taking the
// keyboard, and stays closed once the user closed it (a chip brings it back). Picks and text are kept per browser
// (localStorage) until they are sent. The Tower types the answers into the session once the agent is idle.
(() => {
  const terminal = document.getElementById('terminal-container')
  if (!terminal) return
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children.filter(child => child !== null && child !== undefined))
    return node
  }

  const panel = h('section', { className: 'questions-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'questions-title')
  const chip = h('button', { type: 'button', className: 'questions-chip', hidden: true })
  const note = h('p', { className: 'questions-note', hidden: true })
  note.setAttribute('role', 'status')
  document.body.append(panel, chip, note)

  const NARROW = 760          // a terminal narrower than this is covered by the panel instead of sharing its width
  const DRAFT = 'questions-draft-'
  const CLOSED = 'questions-closed'
  let closed                  // set id -> how many questions it had when the user closed it: more of them reopen it
  try { closed = JSON.parse(sessionStorage.getItem(CLOSED) || '{}') } catch { closed = {} }
  const finished = new Set()  // sent or dismissed here; a poll that started before may still list them
  let tab = null              // the active tab, from the last poll
  let current = null          // the set on screen: { id, state, questions, answered, error }
  let draft = []              // one per question: { picked: [index], text, choice: '' | 'you' | 'skip' }
  let loading = null
  let wanted = null           // a set the user asked for from another tab's menu
  let busy = false
  let taken = 0               // the width the panel takes from the terminal
  let cover = false           // the panel covers the terminal: one question at a time
  let step = 0                // which one; after the last comes the check of all answers
  let checked = false         // the user was at that check: an answer changed from there leads back to it
  let touched = 0             // when the panel was last tapped or clicked

  const plural = n => `${n} question${n === 1 ? '' : 's'}`
  const offered = () => tab?.questions && !finished.has(tab.questions.id) ? tab.questions : null

  // ---------------------------------------------------------------- drafts

  function loadDraft(set) {
    let saved = []
    try { saved = JSON.parse(localStorage.getItem(DRAFT + set.id) || '{}').answers ?? [] } catch {}
    return set.questions.map((question, index) => {
      const a = saved[index] ?? {}
      return { picked: (a.picked ?? []).filter(i => i < question.options.length), text: a.text ?? '', choice: a.choice ?? '' }
    })
  }
  function saveDraft() {
    try { localStorage.setItem(DRAFT + current.id, JSON.stringify({ at: Date.now(), answers: draft })) } catch {}
  }
  function dropDraft(id) {
    try { localStorage.removeItem(DRAFT + id) } catch {}
  }
  try {   // drafts of lists answered elsewhere
    for (const key of Object.keys(localStorage).filter(key => key.startsWith(DRAFT))) {
      if (!(Date.now() - JSON.parse(localStorage.getItem(key))?.at < 30 * 86400e3)) localStorage.removeItem(key)
    }
  } catch {}

  const answered = a => Boolean(a.choice || a.picked.length || a.text.trim())

  // ---------------------------------------------------------------- drawing

  const button = (text, className, onclick) => h('button', { type: 'button', className, textContent: text, onclick })

  const stepped = () => cover && current.state !== 'failed'
  const steps = () => current.questions.length > 1 ? current.questions.length + 1 : 1
  const firstOpen = () => {
    const open = draft.findIndex(a => !answered(a))
    return open < 0 ? steps() - 1 : open
  }

  function go(to) {
    const focused = panel.contains(document.activeElement)
    step = Math.max(0, Math.min(to, steps() - 1))
    if (step && step === steps() - 1) checked = true
    render()
    panel.querySelector('.questions-list').scrollTop = 0
    if (focused) panel.focus({ preventScroll: true })
  }
  const next = () => go(checked ? steps() - 1 : step + 1)

  // A tapped answer leads on by itself, after a moment in which it shows. Not for the arrow keys, which pick as they move.
  function leadOn() {
    if (!stepped() || steps() === 1 || Date.now() - touched > 1000) return
    const { id } = current
    const from = step
    window.setTimeout(() => { if (current?.id === id && step === from && stepped() && answered(draft[from])) next() }, 250)
  }

  function renderStep(close) {
    const total = current.questions.length
    const check = step === total
    const head = h('header', {}, h('div', {},
      h('h2', { id: 'questions-title', textContent: check ? 'Check your answers' : total > 1 ? `Question ${step + 1} of ${total}` : '1 question' })), close)
    const list = h('div', { className: 'questions-list' })
    const foot = h('footer')
    const status = h('p', { className: 'questions-status' })
    status.setAttribute('role', 'status')
    foot.append(status)
    if (check) list.append(...current.questions.map(drawAnswer))
    else list.append(drawQuestion(current.questions[step], step))
    const left = current.questions.filter((question, i) => !answered(draft[i]) && question.options.some(o => o.recommended)).length
    if (total > 1 && left && (check || !step)) {
      list.append(button(`Accept ${left} recommended`, 'questions-accept', () => { acceptRecommended(); go(total) }))
    }
    if (step && !check) foot.append(button('Back', '', () => go(step - 1)))
    if (!step || check) foot.append(button('Dismiss', 'questions-quiet', dismiss))
    foot.append(check || total === 1 ? button('Send answers', 'questions-go', () => act('send'))
      : button(checked ? 'Done' : 'Next', 'questions-next', next))
    panel.replaceChildren(head, list, foot)
  }

  function drawAnswer(question, index) {
    const a = draft[index]
    const said = a.choice === 'you' ? 'You decide' : a.choice === 'skip' ? 'Skipped'
      : [a.picked.map(i => question.options[i].label).join(', '), a.text.trim()].filter(Boolean).join(' + ')
    return h('button', { type: 'button', className: `questions-answer${said ? '' : ' questions-open'}`, onclick: () => go(index) },
      h('span', { textContent: question.question }), h('b', { textContent: said || 'Not answered' }))
  }

  function render() {
    const scroll = panel.querySelector('.questions-list')?.scrollTop ?? 0
    const failed = current.state === 'failed'
    const close = button('✕', 'questions-close', () => api.close())
    close.title = failed ? 'Close' : 'Close, keep my answers'
    close.setAttribute('aria-label', close.title)
    if (stepped()) {
      renderStep(close)
      panel.querySelector('.questions-list').scrollTop = scroll
      refresh()
      return
    }
    const head = h('header', {}, h('div', {},
      h('h2', { id: 'questions-title', textContent: failed ? 'Answers not delivered' : plural(current.questions.length) }),
      h('p', { textContent: tab?.name ?? '' })), close)
    const list = h('div', { className: 'questions-list' })
    const foot = h('footer')
    const status = h('p', { className: 'questions-status' })
    status.setAttribute('role', 'status')
    if (failed) {
      list.append(h('p', { className: 'questions-why', textContent: `Your answers are kept, but ${current.error || 'they could not be typed'}.` }),
        h('dl', {}, ...current.questions.flatMap((question, index) => [
          h('dt', { textContent: question.question }), h('dd', { textContent: current.answered?.[index] ?? '' })])))
      foot.append(status, button('Dismiss', 'questions-quiet', dismiss), button('Send again', 'questions-go', () => act('resend')))
    } else {
      list.append(...current.questions.map(drawQuestion))
      foot.append(status, button('Dismiss', 'questions-quiet', dismiss))
      if (current.questions.some(question => question.options.some(option => option.recommended))) {
        foot.append(button('Accept recommended', '', acceptRecommended))
      }
      foot.append(button('Send answers', 'questions-go', () => act('send')))
    }
    panel.replaceChildren(head, list, foot)
    list.scrollTop = scroll
    refresh()
  }

  function drawQuestion(question, index) {
    const id = `question-${current.id}-${index}`
    const options = question.options.map((option, i) => {
      const input = h('input', { type: question.multi ? 'checkbox' : 'radio', name: id, value: String(i) })
      // A second click on the picked option takes it back, which radio buttons don't do by themselves. One question
      // at a time it confirms it instead and leads on.
      input.addEventListener('click', () => {
        const a = draft[index]
        const had = a.picked.includes(i)
        a.picked = question.multi ? (had ? a.picked.filter(p => p !== i) : [...a.picked, i].sort((x, y) => x - y)) : had && !stepped() ? [] : [i]
        a.choice = ''
        changed()
        if (!question.multi && a.picked.length) leadOn()
      })
      return h('label', { className: 'questions-option' }, input, h('span', {}, h('b', { textContent: option.label }),
        option.recommended ? h('em', { textContent: 'Recommended' }) : null,
        option.detail ? h('small', { textContent: option.detail }) : null))
    })
    const text = h('textarea', { rows: 1, value: draft[index].text, maxLength: 4000,
      placeholder: options.length ? 'Something else, or add a note' : 'Your answer' })
    text.setAttribute('aria-labelledby', id)
    text.addEventListener('input', () => {
      draft[index].text = text.value
      if (text.value.trim()) draft[index].choice = ''
      changed()
    })
    const choice = (value, label) => {
      const b = button(label, 'questions-choice', () => {
        const a = draft[index]
        a.choice = a.choice === value ? '' : value
        if (a.choice) { a.picked = []; a.text = ''; text.value = '' }
        changed()
        if (a.choice) leadOn()
      })
      b.dataset.choice = value
      return b
    }
    // On a phone the note is a button until it is wanted.
    const adds = stepped() && options.length && !draft[index].text
      ? button('Add a note', 'questions-choice', () => { adds.remove(); text.hidden = false; text.focus() }) : null
    text.hidden = Boolean(adds)
    const group = h('div', { className: 'questions-options' }, ...options)
    group.setAttribute('role', 'group')
    group.setAttribute('aria-labelledby', id)
    const section = h('section', { className: 'questions-item' },
      h('h3', { id }, h('span', { textContent: `${index + 1} ` }), question.question),
      question.why ? h('p', { className: 'questions-why', textContent: question.why }) : null,
      options.length ? group : null, text,
      h('div', { className: 'questions-choices' }, adds, choice('you', 'You decide'), choice('skip', 'Skip')))
    section.dataset.index = String(index)
    return section
  }

  // What changes while the user answers; the fields themselves stay, so the cursor does too.
  function refresh(problem = '') {
    for (const section of panel.querySelectorAll('.questions-item')) {
      const a = draft[Number(section.dataset.index)]
      for (const input of section.querySelectorAll('input')) input.checked = a.picked.includes(Number(input.value))
      for (const b of section.querySelectorAll('[data-choice]')) b.setAttribute('aria-pressed', String(a.choice === b.dataset.choice))
    }
    const status = panel.querySelector('.questions-status')
    const send = panel.querySelector('.questions-go')
    if (!status) return
    for (const b of panel.querySelectorAll('footer button')) b.disabled = busy
    status.classList.toggle('questions-problem', Boolean(problem))
    if (current.state === 'failed') {
      status.textContent = problem
      return
    }
    const count = draft.filter(answered).length
    if (!count && send) send.disabled = true
    panel.querySelector('.questions-next')?.classList.toggle('questions-ready', answered(draft[step] ?? draft[0]))
    if (stepped() && (!send || steps() === 1)) {
      status.textContent = problem
      return
    }
    status.textContent = problem || (count === draft.length ? 'All answered. Sent when the agent is idle.'
      : `${count} of ${draft.length} answered.` + (count ? ' The rest go as not answered.' : ''))
  }
  function changed() {
    saveDraft()
    const quiet = panel.querySelector('.questions-quiet')
    if (quiet) quiet.textContent = 'Dismiss'
    refresh()
  }

  function acceptRecommended() {
    current.questions.forEach((question, index) => {
      if (answered(draft[index])) return
      draft[index].picked = question.options.flatMap((option, i) => option.recommended ? [i] : [])
    })
    changed()
  }

  // ---------------------------------------------------------------- showing and placing

  // Beside the terminal: the terminal gives up `taken` pixels at its right and the panel fills them, wherever the
  // terminal is (tabs on top or at the left, Chrome split beside it). No terminal on screen, no panel.
  function place() {
    // Measured without the panel's share: in a window made narrow with the panel open that share can be all of it,
    // and a terminal of 0 px must not be taken for one that is off screen.
    const { width: given, marginLeft } = terminal.style
    if (taken) Object.assign(terminal.style, { width: '', marginLeft: '' })
    const box = terminal.getBoundingClientRect()
    if (taken) Object.assign(terminal.style, { width: given, marginLeft })
    const here = box.width > 0 && box.height > 0
    const full = box.width
    const show = Boolean(current) && here
    const width = show && full >= NARROW ? Math.round(Math.min(480, full * .46)) : 0
    panel.hidden = !show
    if (show) {
      let { top, bottom } = box
      const seen = window.visualViewport
      if (!width && seen && seen.scale < 1.05) {   // iOS lays its keyboard over the page: stay above it
        bottom = Math.min(bottom, seen.offsetTop + seen.height)
        top = bottom - Math.max(top, seen.offsetTop) < 360 ? seen.offsetTop : Math.max(top, seen.offsetTop)   // little room: over the tabs too
      }
      if (cover !== !width) {
        cover = !width
        panel.classList.toggle('questions-cover', cover)
        step = firstOpen()
        render()
      }
      const height = `${bottom - top}px`
      const typing = panel.style.height !== height && document.activeElement?.matches?.('.questions-panel textarea')
      Object.assign(panel.style, { top: `${top}px`, height,
        left: `${box.left + full - (width || full)}px`, width: `${width || full}px` })
      if (typing) document.activeElement.scrollIntoView({ block: 'nearest' })
    }
    const set = offered()
    chip.hidden = !here || show || !set
    if (!chip.hidden) {
      chip.textContent = set.state === 'failed' ? 'Answers not delivered' : plural(set.count)
      Object.assign(chip.style, { top: `${box.top + 10}px`, left: `${full < NARROW ? box.left + full - 8 : box.left + full / 2}px` })
      chip.classList.toggle('questions-corner', full < NARROW)
    }
    if (here && width !== taken) {
      taken = width
      terminal.style.width = width ? `calc(100% - ${width}px)` : ''
      terminal.style.marginLeft = width ? '0' : ''   // ttyd centres it: the gap belongs at the right
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // the terminal refits
    }
  }
  new ResizeObserver(place).observe(terminal)
  window.addEventListener('resize', place)
  for (const event of ['resize', 'scroll']) window.visualViewport?.addEventListener(event, place)

  let noteTimer = 0
  function say(text) {
    note.textContent = text
    note.hidden = !text
    window.clearTimeout(noteTimer)
    noteTimer = window.setTimeout(() => { note.hidden = true }, 5000)
  }

  function hide() {
    const focused = panel.contains(document.activeElement)
    current = null
    panel.replaceChildren()
    place()
    if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
  }

  async function load(set, focus) {
    if (loading === set.id) return
    loading = set.id
    try {
      const response = await fetch(`/questions?id=${set.id}`, { cache: 'no-store' })
      const data = await response.json()
      if (offered()?.id !== set.id) return   // another tab by now
      if (!response.ok || !['open', 'failed'].includes(data.state)) {
        if (data.gone || response.ok) finished.add(set.id)
        else if (focus) say(data.text || 'Could not load the questions.')
        place()
        return
      }
      const had = current?.id === data.id ? current.questions.length : 0
      current = data
      draft = loadDraft(data)
      if (data.questions.length !== had) {
        checked = false
        step = firstOpen()
      }
      render()
      place()
      if (focus) panel.focus({ preventScroll: true })
    } catch {
      if (focus) say('Could not load the questions.')
    } finally {
      loading = null
    }
  }

  function sync() {
    const set = offered()
    if (current && current.id !== set?.id) hide()
    if (!set) { place(); return }
    if (wanted === set.id) {
      wanted = null
      delete closed[set.id]
      load(set, true)
      return
    }
    if (current) {
      if (!busy && (current.questions.length !== set.count || current.state !== set.state)) load(set, false)
      return
    }
    const typing = document.activeElement?.matches?.('#terminal-container textarea')
    const covers = terminal.getBoundingClientRect().width + taken < NARROW
    if (closed[set.id] === undefined || set.count > closed[set.id]) {
      if (!(covers && typing)) load(set, false)   // never cover the terminal under someone's fingers
    }
    place()
  }
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    sync()
  })
  chip.addEventListener('click', () => { if (tab) api.open(tab) })

  // ---------------------------------------------------------------- sending

  async function post(body) {
    try {
      const response = await fetch('/questions', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body) })
      return { text: 'Agent Tower did not answer. Your answers are still here.', ...await response.json(), ok: response.ok }
    } catch {
      return { ok: false, text: 'No connection. Your answers are still here.' }
    }
  }

  async function act(action) {
    if (busy || !current) return
    if (action === 'send' && !draft.some(answered)) return
    const id = current.id
    busy = true
    refresh()
    const result = await post({ action, id, ...(action === 'send' ? { answers: draft } : {}) })
    busy = false
    if (result.ok || result.gone) {
      finished.add(id)
      if (action === 'resend') window.setTimeout(() => finished.delete(id), 10000)   // it can fail again
      dropDraft(id)
      if (current?.id === id) hide()
      say(result.text)
    } else if (current?.id === id) {
      if (result.grown && offered()) await load(offered(), false)
      refresh(result.text)
    }
  }

  // Two taps when there is something to lose.
  function dismiss(event) {
    const asked = event.currentTarget
    if (asked.textContent === 'Dismiss' && (current.state === 'failed' || draft.some(answered))) {
      asked.textContent = 'Discard answers?'
      return
    }
    act('dismiss')
  }

  panel.addEventListener('pointerdown', () => { touched = Date.now() })
  panel.addEventListener('keydown', event => {
    if (event.isComposing) return
    if (event.key === 'Escape') api.close()
    else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) act(current.state === 'failed' ? 'resend' : 'send')
    else return
    event.preventDefault()
  })

  const api = {
    label: tab => !tab.questions ? 'Ask for open questions'
      : tab.questions.state === 'failed' ? 'Answers not delivered…' : `Answer ${plural(tab.questions.count)}`,
    shown: () => !panel.hidden,
    open(target) {
      wanted = target.questions?.id ?? null
      finished.delete(wanted)
      if (tab?.id === target.id) sync()
    },
    close() {
      if (!current) return
      closed[current.id] = current.questions.length
      try { sessionStorage.setItem(CLOSED, JSON.stringify(closed)) } catch {}
      hide()
    },
    async request(target, session) {
      return (await post({ action: 'request', window: target.id, ...(session ? { session } : {}) })).text
    },
  }
  window.questionsPanel = api
})()
