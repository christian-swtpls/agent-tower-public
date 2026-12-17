// A Dagu workflow beside the session that opened it (agent_tower/dagu.py): Dagu's own page in a frame, served under
// /apps/<port>/ like a web tab. Approving, stopping and starting are clicks in that page; this file only places it.
(() => {
  if (!document.getElementById('terminal-container')) return
  const make = (tag, props) => Object.assign(document.createElement(tag), props)
  const panel = make('section', { className: 'questions-panel dagu-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'dagu-title')
  const title = make('h2', { id: 'dagu-title' })
  const status = make('p', {})
  const words = make('div', {})
  words.append(title, status)
  const full = make('a', { textContent: 'Full page ↗', target: '_blank', rel: 'noopener' })
  const shut = make('button', { type: 'button', className: 'questions-close', textContent: '✕', title: 'Close, keep the workflow' })
  shut.setAttribute('aria-label', shut.title)
  const bar = make('header', {})
  bar.append(words, full, shut)
  panel.append(bar)
  const chip = make('button', { type: 'button', className: 'questions-chip', hidden: true })
  document.body.append(panel, chip)

  const closed = new Set()
  let tab = null
  let shown = null   // the panel id whose frame is on the page: kept while other tabs are looked at
  let frame = null
  let run = null     // the run the frame was last pointed at

  const flow = target => target?.dagu ?? null
  const say = f => {
    const of = f.total ? ` · ${f.done} of ${f.total}` : ''
    if (!f.state) return 'no new run yet'
    if (f.state === 'waiting') return `waits for you: ${f.step}${of}`
    return `${f.state.replaceAll('_', ' ')}${f.step && f.state !== 'succeeded' ? `: ${f.step}` : ''}${of}`
  }
  const label = f => `${f.dag} ${say(f)}`
  const open = () => Boolean(flow(tab)) && !closed.has(flow(tab).id)
  const side = window.sidePanel.add({ panel, chip, ready: open, chipText: () => flow(tab) ? label(flow(tab)) : '', covers() {} })

  // Dagu starts in the system's theme; the Tower is dark. Set once: a theme the user picks in Dagu stays.
  function darken() {
    try {
      if (localStorage.getItem('dagu-dark')) return
      const saved = JSON.parse(localStorage.getItem('user_preferences') || '{}')
      localStorage.setItem('user_preferences', JSON.stringify({ ...saved, theme: 'dark' }))
      localStorage.setItem('dagu-dark', '1')
    } catch {}
  }

  function sync() {
    const f = flow(tab)
    if (f && open()) {
      if (shown !== f.id) {
        frame?.remove()
        darken()
        frame = make('iframe', { src: f.path, title: `Dagu: ${f.dag}` })
        panel.append(frame)
        shown = f.id
        run = null
        side.raise()   // just opened by the agent
      }
      // Dagu stays on the run it shows when another one is started elsewhere: follow the newest, once per run.
      if (f.run && f.run !== run) {
        run = f.run
        let at = null
        try { at = new URL(frame.contentWindow.location.href).searchParams.get('run') } catch {}
        if (at !== run) frame.src = `${f.path}?run=${encodeURIComponent(run)}`
      }
      title.textContent = f.dag
      status.textContent = say(f)
      full.href = f.path
      panel.classList.toggle('dagu-waiting', f.state === 'waiting')
      panel.classList.toggle('dagu-failed', ['failed', 'rejected', 'error'].includes(f.state))
    }
    window.sidePanel.place()
  }
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    sync()
  })
  const api = {
    label: target => flow(target) ? label(flow(target)) : '',
    open(target) {
      closed.delete(flow(target)?.id)
      side.raise()
      if (tab?.id === target.id) sync()
    },
  }
  shut.addEventListener('click', () => { closed.add(flow(tab)?.id); window.sidePanel.place(); window.term?.focus() })
  chip.addEventListener('click', () => { if (tab) api.open(tab) })
  window.daguPanel = api
})()
