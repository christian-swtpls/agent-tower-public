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

  // Its shape: the Tower's font, sizes and corners, and nothing our own line above already says (the page's bar, the
  // workflow's name, the run's summary). All of it is still there on "Full page". Dagu's data-testids are the handles.
  const part = name => `[data-testid="${name}"]`
  const SHAPE = `
    :root { --text-xs: 13px; --text-sm: 14px; --radius-sm: 5px; --radius-md: 7px; --radius-lg: 7px; }
    body, body :is(button, input, select, textarea, h1, h2, h3) { font-family: system-ui, sans-serif; letter-spacing: normal; }
    header:has(> [aria-label="Open menu"]), [class~="bg-sidebar"][class~="md:block"],
    ${part('ww-identity')}, ${part('ww-bar-compact-run')}, ${part('ww-run-timeline-controls')}, ${part('ww-run-action-required')}, [data-notice-id="actions-waiting"],
    ${part('ww-dock')} button:not([data-testid]):has(> ${part('status-dot')}) { display: none !important; }
    ${part('ww-bar')} { height: 52px; padding: 0 14px; gap: 8px; background: var(--background); }
    ${part('ww-bar')} button { min-width: 36px; height: 36px; font-size: 14px; font-weight: 600; }
    ${part('ww-run-split')} button[aria-label="Start"] { color: var(--foreground); background: var(--secondary); border-color: var(--input); } /* green is the answer's: this one starts another run */
    ${part('ww-dock')} { background: var(--background); }
    ${part('ww-run-picker')} { height: 40px; background: var(--card); font-size: 14px; }
    ${part('ww-run-picker')} .font-mono { font-size: 12px; }
    ${part('ww-dock')} [role="tablist"] { height: 48px; padding: 0 12px; gap: 4px; scrollbar-width: none; }
    ${part('ww-dock')} [role="tab"] { height: 36px; padding: 0 10px; font-size: 14px; font-weight: 500; }
    ${part('ww-dock')} [role="tab"][aria-selected="true"] { background: var(--secondary); font-weight: 600; }
    ${part('ww-dock')} [role="tab"] .rounded-full { background: var(--status-warning); color: #20291a; }
    ${part('timeline-row')} { height: 36px; }
    ${part('ww-dock')} [style*="left: 130px"] { left: min(176px, 44%) !important; }
    ${part('timeline-row')} > [title] { max-width: calc(min(176px, 44%) - 14px) !important; }
    ${part('ww-dock')} .font-mono.text-xs { font-family: system-ui, sans-serif; font-size: 12px; font-variant-numeric: tabular-nums; }
    ${part('timeline-row')} [data-testid^="timeline-bar"] { top: 8px; border-radius: 5px; }
    ${part('ww-dock')} button[class~="size-7"], ${part('ww-dock')} button[class~="size-9"] { width: 32px; height: 32px; }
    .dark .monaco-editor, .dark .monaco-editor :is(.margin, .monaco-editor-background) { --vscode-editor-background: #181b20 !important; --vscode-editorGutter-background: #181b20 !important; background-color: #181b20 !important; }
    ${part('ww-phone-nav')} button { font-size: 12.5px; font-weight: 600; }
  `
  function paint() {
    try {
      const page = frame.contentDocument
      if (!page.getElementById('tower-colors')) page.head.append(Object.assign(page.createElement('style'), { id: 'tower-colors', textContent: THEME + SHAPE }))
    } catch {}   // a page of another origin: not ours to colour
    counted.at = 0   // a new page: its labels again
    counted.state = ''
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

  // A step that runs one workflow per item (one per test file, say): Dagu's timeline calls them #01, #02. Name them by
  // their first value and count them on our line. Labels are a stylesheet: the page's own nodes are never touched.
  const COUNT_MS = 3000
  let counted = { at: 0, run: '', text: '' }
  const itemName = params => {
    const value = /^\s*\w+=(?:"([^"]*)"|(\S*))/.exec(params ?? '')
    return plain((value?.[1] ?? value?.[2] ?? '').split('/').pop().replace(/\.\w+$/, '').replace(/^test_/, '')).slice(0, 60)
  }
  async function items(f) {
    if (!f?.run || (counted.run === f.run && (Date.now() - counted.at < COUNT_MS || counted.state === f.state && f.state !== 'running'))) return
    counted = { ...(counted.run === f.run ? counted : { text: '' }), at: Date.now(), run: f.run, state: f.state }
    let subs, all
    try {
      all = (await api(f, '')).dagRunDetails.nodes.flatMap(n => n.subRuns ?? []).length   // the started ones only, below
      subs = all ? (await api(f, '/sub-dag-runs')).subRuns ?? [] : []
    } catch { return }
    if (counted.run !== f.run) return
    const ended = subs.filter(s => s.finishedAt)
    const bad = subs.filter(s => s.statusLabel === 'failed').length
    counted.text = subs.length ? ` (${ended.length} of ${Math.max(all, subs.length)}${bad ? `, ${bad} failed` : ''})` : ''
    status.textContent = say(f) + counted.text
    try {
      const page = frame.contentDocument
      let sheet = page.getElementById('tower-items')
      if (!sheet) page.head.append(sheet = Object.assign(page.createElement('style'), { id: 'tower-items' }))
      const css = subs.filter(s => itemName(s.params)).map(s => {
        const row = `[data-testid="timeline-row"][data-row-id$="${CSS.escape(s.dagRunId)}"]`
        const label = `${row} > [title]`
        // Dagu stops looking when the run ends and leaves the last bar as "running".
        const color = { succeeded: 'success', failed: 'error', running: 'running' }[s.statusLabel]
        return `${color ? `${row} [data-testid^="timeline-bar"] { background-color: var(--status-${color}) !important; border-color: var(--status-${color}) !important; } ` : ''}${label} { font-size: 0 !important; } ${label}::after { content: ${JSON.stringify(itemName(s.params))}; font-size: 13px; }`
      }).join('\n')
      if (sheet.textContent !== css) sheet.textContent = css
    } catch {}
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
      row.append(make('p', { textContent: 'Answer it below: the tab with the yellow number.' }))   // it has fields to fill in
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
        load(`${f.path}?dock=timeline`)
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
        if (at !== run) load(`${f.path}?run=${encodeURIComponent(run)}&dock=timeline`)
      }
      title.textContent = f.dag
      status.textContent = say(f) + (counted.run === f.run ? counted.text : '')
      full.href = f.path
      question(f)
      items(f)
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
