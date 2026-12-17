// A Dagu workflow beside the session that opened it (agent_tower/dagu.py): Dagu's own page in a frame, served under
// /apps/<port>/ like a web tab. What a run asks the user stands above it, with the answer one click away; everything else
// is done in Dagu's page.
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
  const ask = make('div', { className: 'dagu-ask', hidden: true })
  panel.append(bar, ask)
  const chip = make('button', { type: 'button', className: 'questions-chip', hidden: true })
  document.body.append(panel, chip)

  const closed = new Set()
  let tab = null
  let shown = null   // the panel id whose frame is on the page: kept while other tabs are looked at
  let frame = null
  let run = null     // the run the frame was last pointed at

  const plain = name => String(name ?? '').replaceAll('_', ' ')
  const flow = target => target?.dagu ?? null
  const say = f => {
    const of = f.total ? ` · ${f.done} of ${f.total}` : ''
    if (!f.state) return 'no new run yet'
    if (f.state === 'waiting') return `waits for you: ${plain(f.step)}${of}`
    return `${f.state.replaceAll('_', ' ')}${f.step && f.state !== 'succeeded' ? `: ${plain(f.step)}` : ''}${of}`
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

  // Dagu's colours are named variables (2.30): give its dark theme the Tower's, with one meaning per colour on the whole
  // page: blue works, yellow waits for the user, green is done, red failed. A name Dagu drops is simply ignored, and its
  // light theme stays its own.
  const COLORS = {
    '#181b20': 'background sidebar sidebar-primary-foreground',
    '#20242b': 'card surface',
    '#272c34': 'popover surface-variant secondary muted sidebar-accent sidebar-hover',
    '#303640': 'accent sidebar-active',
    '#353a43': 'border sidebar-border',
    '#3c424c': 'border-strong input',
    '#eaedf2': 'foreground card-foreground popover-foreground secondary-foreground accent-foreground sidebar-accent-foreground',
    '#aeb6c2': 'muted-foreground sidebar-foreground status-neutral graph-neutral',
    '#cfed94': 'primary primary-fill ring sidebar-primary sidebar-ring',
    '#ddf5ad': 'primary-hover primary-fill-hover',
    '#20291a': 'primary-foreground success-foreground',
    '#7fb3ff': 'status-running graph-running',
    '#f5d547': 'status-warning graph-warning',
    '#81c995': 'status-success graph-success success',
    '#ff5c57': 'status-error graph-error destructive',
    '#ff8bcb': 'status-aborted graph-aborted',
  }
  const THEME = `:root.dark { ${Object.entries(COLORS).map(([color, names]) => names.split(' ').map(name => `--${name}: ${color};`).join(' ')).join(' ')} }`
  function paint() {
    try {
      const page = frame.contentDocument
      if (!page.getElementById('tower-colors')) page.head.append(Object.assign(page.createElement('style'), { id: 'tower-colors', textContent: THEME }))
    } catch {}   // a page of another origin: not ours to colour
    frame.classList.remove('dagu-loading')
  }
  const load = src => { frame.classList.add('dagu-loading'); frame.src = src }   // hidden until painted: no flash of other colours

  // ---------------------------------------------------------------- the question

  const SETTLE = 1200   // the answer stays off this long after a question appeared: no click meant for something else
  const SURE = 5000     // how long "tap again" stands
  let asked = ''        // run + step + attempt of the question on screen

  const api = async (f, path, body) => {
    const response = await fetch(`${f.path.split('/dags/')[0]}/api/v1/dag-runs/${encodeURIComponent(f.dag)}/${encodeURIComponent(f.run)}${path}`,
      body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' })
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).message || `Dagu answered ${response.status}`)
    return response.json().catch(() => ({}))
  }

  async function question(f) {
    if (f?.state !== 'waiting') { asked = ''; ask.hidden = true; return }
    const front = `${f.id} ${f.run} ${f.step} ${f.done}`
    if (asked === front) return
    asked = front
    ask.hidden = true
    let node
    try {
      node = (await api(f, '')).dagRunDetails.nodes.find(n => n.statusLabel === 'waiting')
    } catch { if (asked === front) asked = ''; return }   // asked again with the next look at the tabs
    if (asked !== front || !node) return
    const task = node.step.humanTask
    const problem = make('p', { className: 'dagu-problem', hidden: true })
    problem.setAttribute('role', 'alert')
    const row = make('div', { className: 'dagu-answers' })
    const said = make('p', { className: 'dagu-question', textContent: task?.prompt || node.step.approval?.prompt || `${plain(f.step)} waits for you.` })
    if (task && !task.form) {
      const yes = make('button', { type: 'button', className: 'questions-go', textContent: 'OK, go on', disabled: true })
      const no = make('button', { type: 'button', className: 'questions-quiet', textContent: 'No, stop the run', disabled: true })
      const buttons = [no, yes]
      const send = async (path, done) => {
        for (const b of buttons) b.disabled = true
        problem.hidden = true
        try {
          await api(f, path, {})
          if (asked === front) row.replaceChildren(make('p', { textContent: done }))
        } catch (error) {
          problem.textContent = `Not sent: ${error.message}`
          problem.hidden = false
          for (const b of buttons) b.disabled = false
        }
      }
      yes.addEventListener('click', () => send(`/human-tasks/${encodeURIComponent(node.step.id)}/complete`, 'Sent. It goes on…'))
      let sure = 0
      no.addEventListener('click', () => {
        if (Date.now() < sure) { send('/stop', 'Stopping…'); return }
        sure = Date.now() + SURE
        no.textContent = 'Tap again to stop'
        window.setTimeout(() => { no.textContent = 'No, stop the run' }, SURE)
      })
      window.setTimeout(() => { for (const b of buttons) b.disabled = false }, SETTLE)
      row.append(...buttons)
    } else {
      row.append(make('p', { textContent: 'Answer it below: the clipboard button beside the workflow\'s name.' }))   // it has fields to fill in
    }
    ask.replaceChildren(said, problem, row)
    ask.hidden = false
  }

  function sync() {
    const f = flow(tab)
    if (f && open()) {
      if (shown !== f.id) {
        frame?.remove()
        darken()
        frame = make('iframe', { title: `Dagu: ${f.dag}` })
        frame.addEventListener('load', paint)
        load(f.path)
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
        if (at !== run) load(`${f.path}?run=${encodeURIComponent(run)}`)
      }
      title.textContent = f.dag
      status.textContent = say(f)
      full.href = f.path
      question(f)
      panel.classList.toggle('dagu-waiting', f.state === 'waiting')
      panel.classList.toggle('dagu-failed', ['failed', 'rejected', 'error'].includes(f.state))
    }
    window.sidePanel.place()
  }
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    sync()
  })
  const tabs = {
    label: target => flow(target) ? label(flow(target)) : '',
    open(target) {
      closed.delete(flow(target)?.id)
      side.raise()
      if (tab?.id === target.id) sync()
    },
  }
  shut.addEventListener('click', () => { closed.add(flow(tab)?.id); window.sidePanel.place(); window.term?.focus() })
  chip.addEventListener('click', () => { if (tab) tabs.open(tab) })
  window.daguPanel = tabs
})()
