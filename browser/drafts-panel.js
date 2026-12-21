// The message drafts panel: messages an agent drafted for the user (the draft_message tool, agent_tower/drafts.py)
// beside its terminal, newest first, each with its text to edit and Copy, Stage and Done. Stage has the Tower type
// "[stage draft #12] …" into the session once it is idle, and the agent stages it with its Slack tool and reports back;
// the panel shows how it went. It opens by itself on the tab whose agent drafts, without taking the keyboard, and stays
// closed once the user closed it until a new draft comes (a chip brings it back). Edits are kept per browser
// (localStorage) until the draft is put away or the agent rewrites it.
(() => {
  if (!document.getElementById('terminal-container')) return
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children.filter(child => child !== null && child !== undefined && child !== false))
    return node
  }
  const withIcon = (name, text) => { const s = h('span', { textContent: text }); return [TowerIcons.icon(name), s] }

  const panel = h('section', { className: 'questions-panel drafts-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'drafts-title')
  const chip = h('button', { type: 'button', className: 'questions-chip drafts-chip', hidden: true })
  const note = h('p', { className: 'questions-note', hidden: true })
  note.setAttribute('role', 'status')
  document.body.append(panel, chip, note)

  const EDIT = 'drafts-edit-'
  const CLOSED = 'drafts-closed'
  const closed = new Set()    // draft ids on screen when the user closed the panel: a new one opens it again
  try { for (const id of JSON.parse(sessionStorage.getItem(CLOSED) || '[]')) closed.add(id) } catch {}
  const finished = new Set()  // put away here; a poll that started before may still list them
  let tab = null              // the active tab, from the last poll
  let shownKey = ''           // the tab's drafts.key the list on screen was loaded for
  let list = []               // the drafts on screen, newest first
  let wanted = false          // opened from the menu or the chip: also when closed before
  let pending = null          // a tab whose drafts were asked for from its menu: open them once it is selected
  let loading = null
  const fields = new Map()    // draft id -> its textarea, kept over redraws so the cursor stays
  const busy = new Set()

  const offered = () => {
    const d = tab?.drafts
    if (!d) return null
    const ids = d.ids.filter(id => !finished.has(id))
    return ids.length ? { ...d, ids, count: ids.length } : null
  }
  const plural = n => `${n} draft${n === 1 ? '' : 's'}`

  // ---------------------------------------------------------------- edits, per browser

  function edited(d) {
    try {
      const saved = JSON.parse(localStorage.getItem(EDIT + d.id) || 'null')
      if (saved && saved.base === d.text) return saved.text
      if (saved) localStorage.removeItem(EDIT + d.id)   // the agent rewrote it: its new text wins
    } catch {}
    return null
  }
  function keepEdit(d, text) {
    try {
      if (text === d.text) localStorage.removeItem(EDIT + d.id)
      else localStorage.setItem(EDIT + d.id, JSON.stringify({ base: d.text, text, at: Date.now() }))
    } catch {}
  }
  const dropEdit = id => { try { localStorage.removeItem(EDIT + id) } catch {} }
  try {   // edits of drafts put away elsewhere
    for (const key of Object.keys(localStorage).filter(key => key.startsWith(EDIT))) {
      if (!(Date.now() - JSON.parse(localStorage.getItem(key))?.at < 30 * 86400e3)) localStorage.removeItem(key)
    }
  } catch {}

  // ---------------------------------------------------------------- drawing

  const STATE = { draft: 'Draft', staging: 'Staging…', staged: 'Staged', failed: 'Not staged' }

  function render() {
    const scroll = panel.querySelector('.questions-list')?.scrollTop ?? 0
    const close = h('button', { type: 'button', className: 'questions-close', title: 'Close, keep the drafts' })
    close.append(TowerIcons.icon('x'))
    close.setAttribute('aria-label', close.title)
    close.addEventListener('click', () => api.close())
    const head = h('header', {}, h('div', {},
      h('h2', { id: 'drafts-title', textContent: list.length === 1 ? 'Message draft' : `${plural(list.length)}` }),
      h('p', { textContent: tab?.name ?? '' })), close)
    const body = h('div', { className: 'questions-list' }, ...list.map(drawDraft))
    for (const id of [...fields.keys()]) if (!list.some(d => d.id === id)) fields.delete(id)
    panel.replaceChildren(head, body)
    body.scrollTop = scroll
  }

  function field(d) {
    let text = fields.get(d.id)
    const value = edited(d) ?? d.text
    if (!text) {
      text = h('textarea', { rows: 3, spellcheck: true, maxLength: 12000 })
      text.setAttribute('aria-label', `Text of ${d.title}`)
      text.addEventListener('input', () => {
        const now = list.find(x => x.id === d.id)
        if (now) keepEdit(now, text.value)
        const revert = text.closest('.drafts-item')?.querySelector('.drafts-revert')
        if (revert) revert.hidden = text.value === now?.text
      })
      fields.set(d.id, text)
      text.value = value
    } else if (text.dataset.base !== d.text && document.activeElement !== text) {
      text.value = value   // the agent rewrote it
    }
    text.dataset.base = d.text
    return text
  }

  function drawDraft(d) {
    const text = field(d)
    const state = h('span', { className: 'drafts-state', textContent: STATE[d.state] ?? d.state })
    state.dataset.state = d.state
    const status = h('p', { className: 'drafts-status' })
    status.setAttribute('role', 'status')
    if (d.state === 'staging') status.textContent = 'Typed into the session when the agent is idle; it stages it and reports back here.'
    else if (d.state === 'staged') {
      status.append('Staged in Slack. ')
      if (d.link) status.append(h('a', { href: d.link, target: '_blank', rel: 'noopener' }, ...withIcon('external', 'Open in Slack')))
    } else if (d.state === 'failed') {
      status.classList.add('questions-problem')
      status.textContent = d.error || 'Staging failed.'
    }
    const copy = h('button', { type: 'button', className: 'drafts-copy' }, ...withIcon('copy', 'Copy'))
    copy.addEventListener('click', () => copyText(text, copy))
    const stage = h('button', { type: 'button', className: 'questions-go drafts-stage', disabled: busy.has(d.id) || d.state === 'staging' },
      ...withIcon('send', d.state === 'draft' ? 'Stage' : 'Stage again'))
    stage.title = 'Have the agent stage it as a Slack draft'
    stage.addEventListener('click', () => act('stage', d, text.value))
    const done = h('button', { type: 'button', className: 'questions-quiet', textContent: 'Done', disabled: busy.has(d.id) })
    done.title = 'Put it away; the agent is not told'
    done.addEventListener('click', () => act('done', d))
    const revert = h('button', { type: 'button', className: 'questions-choice drafts-revert', textContent: 'Undo my edits', hidden: text.value === d.text })
    revert.addEventListener('click', () => { text.value = d.text; dropEdit(d.id); revert.hidden = true })
    const item = h('article', { className: 'drafts-item' },
      h('div', { className: 'drafts-top' }, h('h3', { textContent: d.title }), state),
      h('p', { className: 'drafts-to' }, h('span', { textContent: 'To ' }), h('b', { textContent: d.target })),
      d.note ? h('p', { className: 'questions-why', textContent: d.note }) : null,
      text, revert, status.childNodes.length || status.textContent ? status : null,
      h('div', { className: 'drafts-actions' }, copy, done, stage))
    item.dataset.id = String(d.id)
    return item
  }

  // Copy: the clipboard API where the page may use it (https, localhost); else the old way, from a selected field,
  // which also works over plain http on a phone.
  async function copyText(text, button) {
    const value = text.value
    let ok = false
    try {
      if (!window.isSecureContext || !navigator.clipboard) throw new Error('no clipboard')
      await navigator.clipboard.writeText(value)
      ok = true
    } catch {
      const keep = [text.selectionStart, text.selectionEnd]
      const readOnly = text.readOnly
      text.readOnly = true   // no keyboard on a phone
      text.focus({ preventScroll: true })
      text.setSelectionRange(0, value.length)
      try { ok = document.execCommand('copy') } catch { ok = false }
      text.setSelectionRange(...keep)
      text.readOnly = readOnly
      text.blur()
    }
    const label = button.querySelector('span')
    label.textContent = ok ? 'Copied' : 'Copy failed'
    button.classList.toggle('drafts-copied', ok)
    window.setTimeout(() => { label.textContent = 'Copy'; button.classList.remove('drafts-copied') }, 1600)
    if (!ok) say('The browser refused the copy: select the text and copy it by hand.')
  }

  // ---------------------------------------------------------------- showing and placing

  const isOpen = () => list.length > 0 && (wanted || list.some(d => !closed.has(d.id)))
  const side = window.sidePanel.add({
    name: 'drafts', panel, chip,
    chipKey: () => offered()?.key ?? '',
    ready: isOpen,
    chipText() {
      const d = offered()
      if (!d) return ''
      return list.some(x => x.state === 'failed') ? 'Draft not staged' : plural(d.count)
    },
    covers() { if (list.length) render() },
  })
  const place = window.sidePanel.place

  let noteTimer = 0
  function say(text) {
    note.textContent = text
    note.hidden = !text
    window.clearTimeout(noteTimer)
    noteTimer = window.setTimeout(() => { note.hidden = true }, 5000)
  }

  async function load(d, focus) {
    if (loading === d.key) return
    loading = d.key
    try {
      const response = await fetch(`/drafts?ids=${d.ids.join(',')}`, { cache: 'no-store' })
      const data = await response.json()
      if (offered()?.key !== d.key) return   // another tab, or changed, by now: the next poll loads it
      if (!response.ok) {
        if (focus) say(data.text || 'Could not load the drafts.')
        return
      }
      const typing = panel.contains(document.activeElement) && document.activeElement.matches('textarea')
      list = data.drafts.filter(x => !finished.has(x.id))
      shownKey = d.key
      if (typing && list.some(x => fields.get(x.id) === document.activeElement)) {
        // Redraw around the field being typed in: it is moved, not replaced, so the cursor stays.
        const at = document.activeElement
        const [from, to] = [at.selectionStart, at.selectionEnd]
        render()
        at.focus({ preventScroll: true })
        at.setSelectionRange(from, to)
      } else render()
      if (focus) side.raise()
      place()
      if (focus) panel.focus({ preventScroll: true })
    } catch {
      if (focus) say('Could not load the drafts.')
    } finally {
      loading = null
    }
  }

  function hide() {
    const focused = panel.contains(document.activeElement)
    list = []
    shownKey = ''
    panel.replaceChildren()
    place()
    if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
  }

  function sync() {
    const d = offered()
    if (!d) {
      if (list.length) hide()
      wanted = false
      place()
      return
    }
    if (d.key !== shownKey) {
      const covers = window.sidePanel.narrow()
      const typing = document.activeElement?.matches?.('#terminal-container textarea')
      const fresh = d.ids.some(id => !closed.has(id))
      // Never cover the terminal under someone's fingers with a draft they did not ask for.
      if (list.length || wanted || !(covers && typing && fresh)) load(d, wanted)
    }
    place()
  }
  let lastTab = null
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    if (tab?.id !== lastTab) {   // another tab: its own drafts
      lastTab = tab?.id ?? null
      if (list.length) hide()
      wanted = false
    }
    if (pending && pending === tab?.id) {
      pending = null
      wanted = true
      for (const id of tab.drafts?.ids ?? []) closed.delete(id)
    }
    sync()
  })
  chip.addEventListener('click', () => { if (tab) api.open(tab) })

  // ---------------------------------------------------------------- acting

  async function post(body) {
    try {
      const response = await fetch('/drafts', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body) })
      return { text: 'Agent Tower did not answer. The draft is still here.', ...await response.json(), ok: response.ok }
    } catch {
      return { ok: false, text: 'No connection. The draft is still here.' }
    }
  }

  async function act(action, d, text) {
    if (busy.has(d.id)) return
    if (action === 'stage' && !text.trim()) { say('The text is empty.'); return }
    busy.add(d.id)
    render()
    const result = await post({ action, id: d.id, ...(action === 'stage' ? { text } : {}) })
    busy.delete(d.id)
    if (action === 'done' && (result.ok || result.gone)) {
      finished.add(d.id)
      dropEdit(d.id)
      list = list.filter(x => x.id !== d.id)
      if (!list.length) hide()
      else render()
    } else if (result.ok) {
      const now = list.find(x => x.id === d.id)
      if (now) Object.assign(now, { state: 'staging', error: null, link: null })
      render()
    } else render()
    say(result.text)
  }

  panel.addEventListener('keydown', event => {
    if (event.isComposing || event.key !== 'Escape') return
    api.close()
    event.preventDefault()
  })

  const api = {
    label: tab => tab.drafts ? `Message drafts (${tab.drafts.count})` : '',
    shown: () => !panel.hidden,
    open(target) {
      if (tab?.id !== target.id) { pending = target.id; return }
      wanted = true
      for (const id of target.drafts?.ids ?? []) closed.delete(id)
      if (list.length) { side.raise(); place(); panel.focus({ preventScroll: true }) }
      else sync()
    },
    close() {
      if (!list.length) return
      for (const d of list) closed.add(d.id)
      try { sessionStorage.setItem(CLOSED, JSON.stringify([...closed].slice(-500))) } catch {}
      wanted = false
      const focused = panel.contains(document.activeElement)
      place()
      if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
    },
  }
  window.draftsPanel = api
})()
