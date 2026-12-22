// A sign-in waiting on the user, beside the tab it is for (window_bar.py: signin_panel; agent_tower/qr_panel.py sets
// the pane option @signin while `agent-tower qr --hold` shows its QR code). The same things as that terminal panel, in
// the page: the QR code (SVG, sharp at any size, never lost on a resize), the one-time code with a Copy button, the
// links (the tower's Chrome, or this device's browser), and for a sign-in that reads a pasted code (gcloud) a field
// whose text the tower types into the sign-in's pane. Cancel sends Ctrl-C there. The panel goes when the sign-in ends.
(() => {
  if (!document.getElementById('terminal-container')) return
  const make = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children)
    return node
  }
  const icon = (name, label) => {
    const span = make('span', { className: 'signin-icon' }, TowerIcons.icon(name))
    return label ? [span, label] : [span]
  }
  const panel = make('section', { className: 'questions-panel signin-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'signin-title')
  const chip = make('button', { type: 'button', className: 'questions-chip signin-chip', hidden: true })
  document.body.append(panel, chip)

  const CLOSED = 'signin-closed'   // panels put away with ✕ (the sign-in goes on; the chip brings it back)
  let closed
  try { closed = new Set(JSON.parse(sessionStorage.getItem(CLOSED) || '[]')) } catch { closed = new Set() }
  const keep = () => { try { sessionStorage.setItem(CLOSED, JSON.stringify([...closed].slice(-50))) } catch {} }
  const met = new Set()
  const keyOf = s => `${s.pane}:${s.since}`
  let tab = null
  let shown = null      // key of the sign-in drawn now
  let state = 'waiting' // waiting | sending | sent | failed | cancelling
  let note = ''
  let copied = ''

  const signins = target => target?.signin ?? []
  const current = () => signins(tab).find(s => !closed.has(keyOf(s))) ?? null
  const title = s => {
    const c = s.caption || ''
    const kind = /google|gcloud/i.test(c) ? 'Google' : /github/i.test(c) ? 'GitHub' : /directus/i.test(c) ? 'Directus' : /\baws\b/i.test(c) ? 'AWS' : ''
    return kind ? `${kind} sign-in` : 'Sign-in'
  }
  const left = s => {
    const minutes = s.since ? Math.max(0, Math.round((Date.now() / 1000 - s.since) / 60)) : 0
    return minutes ? `waiting ${minutes} min` : 'waiting for you'
  }

  const side = window.sidePanel.add({
    name: 'signin', panel, chip,
    ready: () => Boolean(current()),
    chipText: () => {
      const s = signins(tab)[0]
      return s ? `${title(s)} needs you` : ''
    },
    chipKey: () => signins(tab).map(keyOf).join(),
    covers() {},
  })

  async function copy(text, what) {
    try {
      await navigator.clipboard.writeText(text)
      copied = what
    } catch {
      copied = ''
      note = 'Copying is blocked here: press and hold the link or code instead.'
    }
    render()
    window.setTimeout(() => { if (copied === what) { copied = ''; render() } }, 1500)
  }

  async function act(s, action, text) {
    state = action === 'cancel' ? 'cancelling' : 'sending'
    note = ''
    render()
    try {
      const response = await fetch('/signin', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, pane: s.pane, text }) })
      const data = await response.json().catch(() => ({}))
      state = response.ok ? (action === 'cancel' ? 'cancelling' : 'sent') : 'failed'
      note = data.text || (response.ok ? '' : 'That did not work: try again.')
    } catch {
      state = 'failed'
      note = 'The tower did not answer: try again.'
    }
    render()
  }

  function render() {
    const s = current()
    if (!s) { panel.replaceChildren(); return }
    if (shown !== keyOf(s)) { shown = keyOf(s); state = 'waiting'; note = ''; copied = '' }
    const shut = make('button', { type: 'button', className: 'questions-close', title: 'Hide (the sign-in keeps waiting)' }, TowerIcons.icon('x'))
    shut.setAttribute('aria-label', shut.title)
    shut.addEventListener('click', () => { closed.add(keyOf(s)); keep(); render(); window.sidePanel.place(); window.term?.focus() })
    const head = make('header', {}, make('div', {}, make('h2', { id: 'signin-title', textContent: title(s) }),
      make('p', { textContent: s.caption || 'A program here waits for you to sign in.' })), shut)

    const body = make('div', { className: 'signin-body' })
    const step = (n, text) => make('h3', {}, make('span', { textContent: `${n} · ` }), text)

    const qr = make('img', { className: 'signin-qr', alt: 'QR code of the sign-in page: scan it with your phone',
      src: `/signin-qr?pane=${encodeURIComponent(s.pane)}&since=${s.since}` })
    const here = make('button', { type: 'button', className: 'signin-link' }, ...icon('external', 'Open in the tower browser'))
    here.addEventListener('click', () => window.browserTabs?.open(s.local_url || s.url))
    const there = make('a', { className: 'signin-link', href: s.url, target: '_blank', rel: 'noopener noreferrer' },
      ...icon('external', 'Open in this browser'))
    const link = make('button', { type: 'button', className: 'signin-link' }, ...icon(copied === 'link' ? 'check' : 'copy',
      copied === 'link' ? 'Link copied' : 'Copy the link'))
    link.addEventListener('click', () => copy(s.url, 'link'))
    body.append(make('section', {}, step(1, s.code ? 'Open the page' : 'Scan with your phone, or open the page'),
      make('div', { className: 'signin-open' }, qr, make('div', { className: 'signin-links' }, here, there, link))))

    let n = 2
    if (s.code) {
      const button = make('button', { type: 'button', className: 'questions-go' }, copied === 'code' ? 'Copied' : 'Copy')
      button.addEventListener('click', () => copy(s.code, 'code'))
      body.append(make('section', {}, step(n++, 'Enter this code there'),
        make('div', { className: 'signin-code-row' }, make('output', { className: 'signin-code', textContent: s.code }), button)))
    }
    if (s.paste) {
      const field = make('input', { id: 'signin-paste', className: 'signin-input', autocomplete: 'off', spellcheck: false,
        placeholder: 'Paste the code here' })
      field.setAttribute('autocapitalize', 'off')
      // One button: with the field empty it pastes from the clipboard and sends ("Paste code"); with text typed in, it
      // sends that. A paste into the field sends at once, so there is nothing to press after it.
      const canRead = Boolean(navigator.clipboard?.readText)
      const send = make('button', { type: 'submit', className: 'questions-go', disabled: state === 'sending' })
      const label = () => {
        send.textContent = state === 'sending' ? 'Sending…' : field.value.trim() || !canRead ? 'Send code' : 'Paste code'
      }
      label()
      field.addEventListener('input', event => {
        if (event.inputType === 'insertFromPaste' && field.value.trim()) act(s, 'paste', field.value.trim())
        else label()
      })
      const form = make('form', { className: 'signin-paste' }, field, send)
      form.addEventListener('submit', async event => {
        event.preventDefault()
        if (field.value.trim()) return act(s, 'paste', field.value.trim())
        if (!canRead) return field.focus()
        try {
          const text = (await navigator.clipboard.readText()).trim()
          if (text) return act(s, 'paste', text)
          note = 'The clipboard is empty: copy the code on the sign-in page first.'
        } catch {
          note = 'Reading the clipboard is blocked here: press and hold the field, then Paste.'
        }
        state = 'failed'
        render()
        panel.querySelector('#signin-paste')?.focus()
      })
      body.append(make('section', {}, step(n++, 'Paste the code the page shows'),
        // The sign-in's own hint says what to paste (aws: always a code); without one, gcloud's rule.
        ...(s.hint ? [] : [make('p', { className: 'questions-why', textContent: 'Only needed on a phone or another browser: in the tower browser, allowing it is enough.' })]),
        make('label', { htmlFor: 'signin-paste', className: 'signin-label', textContent: 'Code from the sign-in page' }), form))
    }
    if (s.hint) body.append(make('p', { className: 'questions-why', textContent: s.hint }))

    const cancel = make('button', { type: 'button', className: 'questions-quiet', disabled: state === 'cancelling' }, 'Cancel sign-in')
    cancel.addEventListener('click', () => act(s, 'cancel'))
    const status = state === 'sent' ? 'Code sent, checking…' : state === 'cancelling' ? 'Cancelling…' : left(s)
    const dot = make('span', { className: `signin-dot signin-${state}` })
    const line = make('span', { className: `questions-status${state === 'failed' ? ' questions-problem' : ''}`, textContent: note || status })
    const foot = make('footer', {}, dot, line, cancel)

    const focused = panel.contains(document.activeElement) ? document.activeElement.id : ''
    const typed = panel.querySelector('#signin-paste')?.value ?? ''
    panel.replaceChildren(head, body, foot)
    const input = panel.querySelector('#signin-paste')
    if (input && typed && state !== 'sent') input.value = typed
    if (focused) panel.querySelector(`#${focused}`)?.focus()
  }

  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    const fresh = signins(tab).filter(s => !met.has(keyOf(s)))
    for (const s of fresh) met.add(keyOf(s))
    // A new sign-in comes to the front, except over a narrow terminal someone is typing in: the chip says it is there.
    if (fresh.length) {
      if (window.sidePanel.narrow() && document.activeElement?.matches?.('#terminal-container textarea')) {
        for (const s of fresh) closed.add(keyOf(s))
        keep()
      } else side.raise()
    }
    const s = current()
    if (!s || shown !== keyOf(s) || !panel.contains(document.activeElement)) render()
    window.sidePanel.place()
  })
  chip.addEventListener('click', () => {
    for (const s of signins(tab)) closed.delete(keyOf(s))
    keep()
    side.raise()
    render()
    window.sidePanel.place()
  })
  window.signinPanel = {
    label: target => (signins(target)[0] ? `${title(signins(target)[0])} needs you` : ''),
    open(target) {
      for (const s of signins(target)) closed.delete(keyOf(s))
      keep()
      side.raise()
      if (tab?.id === target.id) { render(); window.sidePanel.place() }
    },
  }
})()
