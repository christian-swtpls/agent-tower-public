// The Dagu runs beside the session that opened them (agent_tower/dagu.py): one button per run, and Dagu's own page for the
// one picked, in a frame served under
// /apps/<port>/ like a web tab. What a run asks the user stands at the step that asks it, with the answer one click away;
// everything else is done in Dagu's page.
(() => {
  if (!document.getElementById('terminal-container')) return
  const make = (tag, props) => Object.assign(document.createElement(tag), props)
  const panel = make('section', { className: 'questions-panel dagu-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'dagu-title')
  const title = make('h2', { id: 'dagu-title' })
  const status = make('p', {})
  const inputs = make('p', { className: 'dagu-inputs', hidden: true })   // what this run was started with: which one it is
  const words = make('div', {})
  words.append(title, inputs, status)
  const full = make('a', { textContent: 'Full page ', target: '_blank', rel: 'noopener' })
  full.append(TowerIcons.icon('external'))
  const shut = make('button', { type: 'button', className: 'questions-close', title: 'Close, keep the workflow' })
  shut.append(TowerIcons.icon('x'))
  shut.setAttribute('aria-label', shut.title)
  const bar = make('header', {})
  bar.append(words, full, shut)
  const ask = make('div', { className: 'dagu-ask', hidden: true })
  const strip = make('div', { className: 'dagu-runs', hidden: true })   // one button per run, when there are several
  const tabs = make('div', { className: 'dagu-tabs' })   // one row that scrolls sideways; the ✕ stays beside it
  tabs.setAttribute('role', 'group')
  tabs.setAttribute('aria-label', 'Runs')
  tabs.addEventListener('wheel', e => {   // a mouse wheel turns it too
    if (e.ctrlKey || e.shiftKey || Math.abs(e.deltaY) <= Math.abs(e.deltaX) || tabs.scrollWidth <= tabs.clientWidth) return
    tabs.scrollLeft += e.deltaMode ? e.deltaY * 16 : e.deltaY
    e.preventDefault()
  }, { passive: false })
  strip.append(tabs)
  panel.append(strip, bar, ask)
  const chip = make('button', { type: 'button', className: 'questions-chip dagu-chip', hidden: true })
  document.body.append(panel, chip)

  // Whether the panel is open, per tab, is side-panel.js's: a new run opens it, ✕ puts it away until the next one.
  const met = new Set()      // runs this page has seen: which one comes on screen
  let tab = null
  let showing = false        // the panel is the one open for the tab on screen
  let shown = null   // the panel id whose frame is on the page: kept while other tabs are looked at
  let frame = null
  let run = null     // the run the frame was last pointed at

  const plain = name => String(name ?? '').replaceAll('_', ' ')
  const ENDED = ['succeeded', 'partially_succeeded', 'failed', 'aborted', 'cancelled', 'canceled', 'rejected', 'error']
  const RED = ['failed', 'rejected', 'error']
  const gone = new Set()     // ended runs the user put away: until the tower says so too
  const picked = new Map()   // tmux window -> the run on screen there
  const runs = target => (target?.dagu ?? []).filter(f => !gone.has(f.id))
  // What matters most first: it waits for the user, it failed, it works, the rest; of equals the newest.
  const weight = f => f.state === 'waiting' ? 0 : RED.includes(f.state) ? 1 : ENDED.includes(f.state) ? 3 : 2
  const first = list => [...list].sort((a, b) => weight(a) - weight(b) || b.id - a.id)[0] ?? null
  // To look at: what waits, else what works, else the newest.
  const opening = list => [...list].sort((a, b) => (b.state === 'waiting') - (a.state === 'waiting') || ENDED.includes(a.state) - ENDED.includes(b.state) || b.id - a.id)[0] ?? null
  // The run on screen stays until the user picks another one.
  const flow = target => {
    const list = runs(target)
    return list.find(f => f.id === picked.get(target?.id)) ?? opening(list)
  }
  const say = f => {
    const of = f.total ? ` · ${f.done} of ${f.total}` : ''
    if (!f.state) return 'no new run yet'
    if (f.state === 'waiting') return `waits for you: ${plain(f.step)}${of}`
    return `${f.state.replaceAll('_', ' ')}${f.step && f.state !== 'succeeded' ? `: ${plain(f.step)}` : ''}${of}`
  }
  // A run that waits for the user is a yellow request ("profile needs you"); else one quiet pill beside the score with a
  // dot per recent run.
  const waiting = target => runs(target).find(f => f.state === 'waiting')
  const tone = target => waiting(target) ? 'you' : 'quiet'
  const RECENT = 5
  const dot = f => f.state === 'succeeded' ? '' : RED.includes(f.state) ? 'r' : ENDED.includes(f.state) ? 'x' : 'b'
  function drawPill(chip, t) {
    const list = runs(t), wait = waiting(t), short = names(list)
    const recent = [...list].sort((a, b) => a.id - b.id).slice(-RECENT)
    const key = [...list].map(f => `${f.id}${f.state}${f.done ?? ''}`).join()
    if (chip.dataset.key === key) return
    chip.dataset.key = key
    chip.title = [...list].sort((a, b) => a.id - b.id).map(f => `${short.get(f.id)}: ${say(f)}`).join('\n')
    if (wait) { chip.textContent = `${short.get(wait.id)} needs you`; chip.removeAttribute('aria-label'); return }
    const dots = make('span', { className: 'dagu-dots' })
    dots.append(...recent.map(f => make('i', { className: dot(f) })))
    chip.replaceChildren('Dagu', dots)
    chip.setAttribute('aria-label', `Dagu: ${recent.map(f => `${short.get(f.id)} ${say(f)}`).join('; ')}`)
  }
  const label = target => {
    const list = runs(target), f = first(list)
    return f ? `${list.length > 1 ? `${list.length} workflows · ` : ''}${names(list).get(f.id)} ${say(f)}` : ''
  }
  window.sidePanel.add({
    name: 'dagu', panel, chip, draw: drawPill, covers() {},
    chipText: t => runs(t).length ? 'Dagu' : '',
    tone,
    items: t => runs(t).map(f => String(f.id)),
    update(t, open) { tab = t; showing = open; refresh() },
  })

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
    ${part('ww-run-picker')} { display: none !important; }   /* our run pills and status line say the same */
    /* Words on Dagu's buttons and tabs: in a narrow frame it hides them and leaves bare icons. */
    ${part('ww-bar')} button:has(> .sr-only) { width: auto !important; padding: 0 12px !important; gap: 6px !important; }
    ${part('ww-bar')} button > .sr-only { position: static !important; width: auto !important; height: auto !important; margin: 0 !important; overflow: visible !important; clip: auto !important; clip-path: none !important; white-space: nowrap !important; }
    ${part('ww-bar')} button[aria-label="Start"] > .sr-only { display: none !important; }
    ${part('ww-bar')} button[aria-label="Start"]::after { content: "Run again"; }
    ${part('ww-dock')} [role="tab"] > span { display: inline !important; }
    ${part('ww-dock')} [role="tablist"] { height: 48px; padding: 0 12px; gap: 4px; scrollbar-width: none; }
    ${part('ww-dock')} [role="tab"] { height: 36px; padding: 0 10px; font-size: 14px; font-weight: 500; }
    ${part('ww-dock')} [role="tab"][aria-selected="true"] { background: var(--secondary); font-weight: 600; }
    ${part('ww-dock')} [role="tab"] .rounded-full { background: var(--status-warning); color: #20291a; }
    ${part('timeline-row')} { height: 38px; }
    ${part('timeline-row')}::after { position: absolute; left: .5rem; bottom: 3px; font-size: 11px; line-height: 13px; color: var(--muted-foreground); white-space: nowrap; font-variant-numeric: tabular-nums; }
    ${part('timeline-row')}:not([data-row-id^="step:"])::after { left: 1.5rem; }
    :has(> * > ${part('timeline-row')}) { overflow: clip; }   /* the times, above and below (times()), stay in view in a long list */
    :has(> * > ${part('timeline-row')}) > :is(:first-child, .tower-times) { position: sticky; z-index: 12; top: -13px; }   /* over the 12 px around the list */
    :has(> * > ${part('timeline-row')}) > .tower-times { top: auto; bottom: -13px; border: 0 solid var(--border); border-top-width: 1px; }
    ${part('ww-dock')} [style*="left: 130px"] { left: min(176px, 44%) !important; }
    ${part('timeline-row')} > [title] { max-width: calc(min(176px, 44%) - 14px) !important; }
    ${part('ww-dock')} .font-mono.text-xs { font-family: system-ui, sans-serif; font-size: 12px; font-variant-numeric: tabular-nums; }
    .tower-next { border-top: 1px dashed var(--border-strong); padding: 6px 0 4px; color: var(--muted-foreground); font: 13px/1.35 system-ui, sans-serif; }
    .tower-next p { margin: 0; padding: 2px .5rem 4px; font-size: 12px; font-weight: 600; }
    .tower-next div { display: flex; gap: 10px; padding: 3px .5rem; }
    .tower-next .tower-item { padding-left: 1.5rem; }
    .tower-next span:first-child { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .tower-next span:last-child { flex: none; font-size: 11px; line-height: 18px; font-variant-numeric: tabular-nums; }
    .tower-next .tower-asks { color: var(--status-warning); font-weight: 600; }
    ${part('timeline-row')} [data-testid^="timeline-bar"] { top: 8px; border-radius: 5px; }
    ${part('ww-dock')} button[class~="size-7"], ${part('ww-dock')} button[class~="size-9"] { width: 32px; height: 32px; }
    .dark .monaco-editor, .dark .monaco-editor :is(.margin, .monaco-editor-background) { --vscode-editor-background: #181b20 !important; --vscode-editorGutter-background: #181b20 !important; background-color: #181b20 !important; }
    ${part('ww-phone-nav')} button { font-size: 12.5px; font-weight: 600; }
  `
  // The question stands in Dagu's page or in ours: the same look in both.
  const ASK = `
    .dagu-ask { box-sizing: border-box; display: grid; gap: 10px; padding: 12px 14px 14px; background: #2b2a1c; border: 0 solid #a08a2c; border-bottom-width: 1px;
      font: 14px/1.4 system-ui, sans-serif; text-align: left; cursor: default; user-select: text; }
    .dagu-ask[hidden] { display: none; }
    .dagu-ask[data-place="row"] { position: relative; z-index: 11; border-top-width: 1px; }   /* over the grid lines */
    .dagu-ask[data-place="node"] { position: absolute; z-index: 20; width: min(340px, calc(100% - 16px)); border-width: 1px; border-radius: 8px; box-shadow: 0 8px 24px #0009; }
    .dagu-ask p { margin: 0; overflow-wrap: anywhere; }
    .dagu-ask .dagu-question { color: #eaedf2; font-size: 15px; font-weight: 600; }
    .dagu-ask .dagu-problem { color: #f4afab; font-size: 13.5px; }
    .dagu-ask .dagu-problem[hidden] { display: none; }
    .dagu-ask .dagu-answers { display: flex; gap: 8px; }
    .dagu-ask .dagu-answers p { color: #c8ced8; font-size: 13.5px; }
    .dagu-ask button { min-height: 40px; margin: 0; padding: 0 12px; border: 0; border-radius: 7px; font: 600 14px system-ui, sans-serif; cursor: pointer; }
    .dagu-ask .dagu-yes { flex: 1; color: #20291a; background: #cfed94; }
    .dagu-ask .dagu-no { color: #c8ced8; background: transparent; }
    .dagu-ask .dagu-no:hover { background: #ffffff14; }
    .dagu-ask button:disabled { opacity: .55; cursor: default; }
    .dagu-ask button:focus-visible { outline: 2px solid #cfed94; outline-offset: 2px; }
  `
  document.head.append(make('style', { textContent: ASK }))

  function paint() {
    try {
      const page = frame.contentDocument
      if (!page.getElementById('tower-colors')) page.head.append(Object.assign(page.createElement('style'), { id: 'tower-colors', textContent: THEME + SHAPE + ASK }))
    } catch {}   // a page of another origin: not ours to colour
    try { new MutationObserver(hover).observe(frame.contentDocument.body, { childList: true }) } catch {}
    look()
    frame.classList.remove('dagu-loading')
  }
  const load = src => { seen = null; question(null); frame.classList.add('dagu-loading'); frame.src = src }   // hidden until painted: no flash of other colours

  // ---------------------------------------------------------------- the run on screen

  // Asked of Dagu directly, for the run its page shows: whoever started it, and whatever the Tower's watcher knows (the
  // watcher is for the tab, the agent and the phone).
  const LOOK_MS = 2000
  let seen = null      // {id, run, params, state, step, done, total, node} of the run on screen
  let looking = false

  const api = async (f, path, body) => {
    const response = await fetch(`${f.path.split('/dags/')[0]}/api/v1/dag-runs/${encodeURIComponent(f.dag)}/${encodeURIComponent(f.run)}${path}`,
      body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' })
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).message || `Dagu answered ${response.status}`)
    return response.json().catch(() => ({}))
  }
  const page = () => {   // what the frame shows: {dag, run}, or null while it loads or shows something else
    try {
      const url = new URL(frame.contentWindow.location.href)
      const dag = /\/dags\/([^/]+)/.exec(url.pathname)?.[1]
      return dag ? { dag: decodeURIComponent(dag), run: url.searchParams.get('run') } : null
    } catch { return null }
  }
  const onScreen = () => page()?.run ?? null
  const shows = f => { const p = page(); return p?.dag === f.dag && (p.run ?? f.run) === f.run }
  const DONE = ['succeeded', 'skipped', 'partially_succeeded']

  async function look() {
    const f = flow(tab)
    if (looking || !f || !frame || shown !== f.id || !showing || document.hidden) return
    const at = { ...f, run: onScreen() ?? f.run }
    if (!at.run || !shows(at)) return
    looking = true
    try {
      const details = (await api(at, '')).dagRunDetails
      if (shown !== f.id || !shows(at)) return
      const nodes = details.nodes ?? []
      const state = details.statusLabel
      // Dagu takes an answer only once nothing runs any more: until then the running step is the news.
      const order = state === 'running' ? ['running', 'waiting', 'failed'] : ['waiting', 'failed', 'rejected', 'running']
      const node = order.map(want => nodes.find(n => n.statusLabel === want)).find(Boolean) ?? null
      if (seen?.run !== at.run) { counted = { key: '', text: '', subs: [] }; spent = 0 }
      seen = { id: f.id, dag: f.dag, path: f.path, run: at.run, params: details.params, state, step: node ? node.step.name || node.step.id : null, node,
               done: nodes.filter(n => DONE.includes(n.statusLabel)).length, total: nodes.length }
      show()   // the question first: the rest takes more requests
      await items(seen, nodes.flatMap(n => n.subRuns ?? []).length)
      if (past.run !== at.run) await recall(at, nodes)
      durations(nodes)
      coming(nodes)
    } catch {   // Dagu restarts or is busy: what was known stays
    } finally { looking = false }
    show()
  }
  window.setInterval(look, LOOK_MS)

  // A step that runs one workflow per item (one per test file, say): Dagu's timeline calls them #01, #02. Name them by
  // their first value and count them on our line. Labels are a stylesheet: the page's own nodes are never touched.
  let counted = { key: '', text: '', subs: [] }
  const itemName = params => {
    const value = /^\s*\w+=(?:"([^"]*)"|(\S*))/.exec(params ?? '')
    return plain((value?.[1] ?? value?.[2] ?? '').split('/').pop().replace(/\.\w+$/, '').replace(/^test_/, '')).slice(0, 60)
  }
  async function items(f, all) {
    const key = `${f.run} ${f.state}`
    if (!all) { counted = { key, text: '', subs: [] }; return }
    const page = frame.contentDocument
    if (counted.key === key && f.state !== 'running' && page.getElementById('tower-items')) return
    const subs = (await api(f, '/sub-dag-runs')).subRuns ?? []   // the started ones only
    const bad = subs.filter(s => s.statusLabel === 'failed').length
    counted = { key, subs, text: ` (${subs.filter(s => s.finishedAt).length} of ${Math.max(all, subs.length)}${bad ? `, ${bad} failed` : ''})` }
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
  }

  // How long each step and item took, and how long it took last time. Compared with earlier runs of the same workflow,
  // first those with the same first input (the same extension, say); a step that never got through before has no last time.
  const ENOUGH = 3        // earlier runs whose items are asked for
  let past = { run: null, steps: new Map(), items: new Map(), total: 0 }
  let spent = 0           // what this run has worked so far
  let rows = new Map()    // timeline row id (an item's: its run id) -> {now, last, of}
  const ms = n => n.startedAt ? (n.finishedAt ? Date.parse(n.finishedAt) : Date.now()) - Date.parse(n.startedAt) : null
  const took = t => {
    const all = Math.round(t / 1000), h = Math.floor(all / 3600), m = Math.floor(all / 60) % 60
    return h ? `${h}h ${m}m` : m ? `${m}m ${all % 60}s` : `${all}s`
  }
  const nameOf = n => n.step.name || n.step.id
  const human = n => Boolean(n.step.humanTask || n.step.approval)   // how long someone thought about it says nothing
  function worked(nodes) {   // time with at least one step at work: without waiting for an answer or for a retry
    let sum = 0, until = 0
    for (const n of nodes.filter(n => n.startedAt && !human(n)).sort((a, b) => Date.parse(a.startedAt) - Date.parse(b.startedAt))) {
      const from = Math.max(until, Date.parse(n.startedAt)), to = Date.parse(n.startedAt) + ms(n)
      if (to > from) { sum += to - from; until = to }
    }
    return sum
  }
  async function recall(f, nodes) {
    const root = f.path.split('/dags/')[0]
    const response = await fetch(`${root}/api/v1/dags/${encodeURIComponent(f.dag)}/dag-runs`, { cache: 'no-store' })
    if (!response.ok) return
    const first = params => given(params)[0]?.join(' ') ?? ''
    const began = Math.min(...nodes.filter(n => n.startedAt).map(n => Date.parse(n.startedAt)))
    const mine = first(seen.params)
    const runs = ((await response.json()).dagRuns ?? [])
      .filter(r => r.dagRunId !== f.run && r.finishedAt && Date.parse(r.finishedAt) <= began && r.nodes)
      .sort((a, b) => (first(b.params) === mine) - (first(a.params) === mine) || Date.parse(b.finishedAt) - Date.parse(a.finishedAt))
    const found = { run: f.run, steps: new Map(), items: new Map(), total: 0, of: '' }
    const other = r => first(r.params) === mine ? '' : first(r.params)
    for (const r of runs) {
      for (const n of r.nodes) {
        const through = n.statusLabel === 'succeeded' || n.statusLabel === 'partially_succeeded' || (n.statusLabel === 'failed' && n.subRuns?.length)
        if (through && n.startedAt && n.finishedAt && !human(n) && !found.steps.has(nameOf(n))) found.steps.set(nameOf(n), { last: ms(n), of: other(r) })
      }
      const whole = !r.nodes.some(n => ['aborted', 'not_started', 'running', 'waiting', 'rejected'].includes(n.statusLabel))
      if (whole && !found.total) Object.assign(found, { total: worked(r.nodes), of: other(r) })
    }
    for (const r of runs.filter(r => r.nodes.some(n => n.subRuns?.length)).slice(0, ENOUGH)) {
      for (const s of (await api({ ...f, run: r.dagRunId }, '/sub-dag-runs')).subRuns ?? []) {
        if (['succeeded', 'failed'].includes(s.statusLabel) && s.finishedAt && !found.items.has(itemName(s.params))) found.items.set(itemName(s.params), { last: ms(s), of: other(r) })
      }
    }
    past = found
  }
  function durations(nodes) {
    const known = past.run === seen.run ? past : { steps: new Map(), items: new Map() }
    spent = worked(nodes)
    rows = new Map([
      ...nodes.filter(n => n.startedAt).map(n => [`step:${nameOf(n)}`, { now: ms(n), ...known.steps.get(nameOf(n)) }]),
      ...counted.subs.filter(s => s.startedAt).map(s => [s.dagRunId, { now: ms(s), ...known.items.get(itemName(s.params)) }])])
    const page = frame.contentDocument
    let sheet = page.getElementById('tower-durations')
    if (!sheet) page.head.append(sheet = Object.assign(page.createElement('style'), { id: 'tower-durations' }))
    const css = [...rows].map(([id, t]) => {
      const row = `[data-testid="timeline-row"][data-row-id$="${CSS.escape(id)}"]`
      return `${row}::after { content: ${JSON.stringify(took(t.now) + (t.last == null ? '' : ` · last ${took(t.last)}`))}; } ${row} > [title] { transform: translateY(-7px); }`
    }).join('\n')
    if (sheet.textContent !== css) sheet.textContent = css
  }
  // Dagu's timeline has only what started. Below it: what is still to come, in order, with its last time.
  let next = []           // {id, name, under, last, asks}; id as in its timeline row
  const unmet = (n, params) => (n.step.preconditions ?? []).some(c => {   // "only on prod", and this run is not: it will be skipped
    const name = /^\$\{?(\w+)\}?$/.exec(c.condition ?? '')?.[1]
    return name && params.has(name) && c.expected && !/^re:/.test(c.expected) && params.get(name) !== c.expected
  })
  function coming(nodes) {
    const params = new Map(given(seen.params)), known = past.run === seen.run ? past : { steps: new Map(), items: new Map() }
    const over = new Set(counted.subs.filter(s => s.finishedAt).map(s => s.dagRunId))   // what runs leaves the list with its bar: list()
    next = ENDED.includes(seen.state) ? [] : nodes.flatMap(n => {
      const name = nameOf(n)
      const rest = ['succeeded', 'failed', 'skipped', 'aborted', 'partially_succeeded'].includes(n.statusLabel) ? []
        : (n.subRuns ?? []).filter(s => !over.has(s.dagRunId) && itemName(s.params))
          .map(s => ({ id: s.dagRunId, name: itemName(s.params), under: name, last: known.items.get(itemName(s.params))?.last }))
      return ['not_started', 'running'].includes(n.statusLabel) && !unmet(n, params)
        ? [{ id: `step:${name}`, name, last: known.steps.get(name)?.last, asks: human(n) }, ...rest] : rest
    })
    list()
  }
  // Redrawn only when it changed, and put back when Dagu drew its timeline anew.
  function list() {
    const page = frame.contentDocument
    const body = page.querySelector('[data-testid="timeline-row"]')?.parentElement
    if (!body) return
    const there = [...body.children].map(row => row.dataset.rowId ?? '')   // a bar comes a little before or after we hear of the start
    const left = next.filter(n => !there.some(id => id.endsWith(n.id)))
    // How long the rest takes: last time's whole run less what this one has worked, in whole minutes so it is redrawn
    // once a minute and not every tick. Not the sum of the rows' last times: the items run side by side.
    const ahead = past.run === seen.run && past.total ? past.total - spent : null
    const eta = ahead == null ? '' : ahead <= 0 ? ' · longer than last time'
      : ahead < 60000 ? ' · less than a minute left' : ` · about ${Math.round(ahead / 60000)} min left`
    const key = JSON.stringify([left, eta])
    let block = body.parentElement.querySelector(':scope > .tower-next')
    if (block?.dataset.key === key) return
    block?.remove()
    if (!left.length) return
    const el = (tag, className, textContent) => Object.assign(page.createElement(tag), { className, textContent })
    block = el('div', 'tower-next', '')
    block.dataset.key = key
    block.append(el('p', '', `Still to come: ${left.length}${eta}`), ...left.map(n => {
      const row = el('div', n.under ? 'tower-item' : '', '')
      row.append(el('span', '', n.name), el('span', n.asks ? 'tower-asks' : '', n.asks ? 'asks you' : n.last == null ? '' : `last ${took(n.last)}`))
      row.firstChild.title = n.name
      return row
    }))
    body.after(block)
  }
  // Dagu's own box on a bar says how long it took: one more line for the last time.
  function hover() {
    const page = frame.contentDocument
    const box = page.querySelector('[data-slot="tooltip-content"]')
    const id = page.querySelector('[data-testid="timeline-row"]:hover')?.dataset.rowId
    if (!box || !id || box.querySelector('.tower-last')) return
    const t = rows.get(id) ?? [...rows].find(([key]) => !key.startsWith('step:') && id.endsWith(key))?.[1]
    if (t?.last == null) return
    const line = Object.assign(page.createElement('div'), { className: 'tower-last', textContent: `Last run${t.of ? ` (${t.of})` : ''}: ${took(t.last)}` })
    ;(box.firstElementChild?.tagName === 'DIV' ? box.firstElementChild : box).append(line)
  }

  // `EXT=geo PR=7 NOTE="two words"`, as Dagu keeps them: "EXT geo · PR 7 · NOTE two words". Empty ones say nothing.
  const given = params => [...String(params ?? '').matchAll(/(\w+)=(?:"((?:[^"\\]|\\.)*)"|(\S*))/g)]
    .map(([, name, quoted, bare]) => [name, quoted ?? bare]).filter(([, value]) => value)

  // A run's short name: its first input when that is a word ("map"), else its workflow. Two alike get the first input that
  // differs, else the number of the row.
  function names(list) {
    const short = new Map(list.map(f => {
      const [input, first = ''] = given(f.params)[0] ?? []
      const value = /^(TARGET|ENV|REF|BRANCH|PR)$/i.test(input) ? '' : first   // where to, not what
      return [f.id, plain(/[a-z]/i.test(value) ? value.split('/').pop() : f.dag).slice(0, 28)]
    }))
    for (const name of new Set(short.values())) {
      const same = list.filter(f => short.get(f.id) === name)
      if (same.length < 2) continue
      const values = same.map(f => new Map(given(f.params)))
      const differs = [...values[0].keys()].find(key => new Set(values.map(v => v.get(key))).size === same.length)
      same.forEach((f, i) => short.set(f.id, `${name} ${differs ? values[i].get(differs).split('/').pop().slice(0, 20) : `#${f.id}`}`))
    }
    return short
  }

  // What a run works on: its first input when that is a word ("profile"), else nothing. Its label: the workflow and that.
  const subjectOf = r => {
    const [input, first = ''] = given(r.params)[0] ?? []
    const value = /^(TARGET|ENV|REF|BRANCH|PR)$/i.test(input) ? '' : first
    return /[a-z]/i.test(value) ? plain(value.split('/').pop()) : ''
  }
  const runLabel = r => subjectOf(r) ? `${plain(r.dag)} · ${subjectOf(r)}` : plain(r.dag)
  const pillLabel = r => runLabel(r).replace(/^(\w+)-extension\b/, '$1')   // "deploy · profile": the panel title has the whole name

  let drawn = ''
  let sighted = null   // the run whose tab was last brought into sight
  function buttons(f) {
    // One pill per workflow and what it works on: its newest run (older ones are in Dagu's History), and the one on
    // screen if that is an older one.
    const all = runs(tab), latest = new Map()
    for (const r of [...all].sort((a, b) => b.id - a.id)) if (!latest.has(`${r.dag}|${subjectOf(r)}`)) latest.set(`${r.dag}|${subjectOf(r)}`, r)
    const list = [...latest.values()]
    if (!list.some(r => r.id === f.id)) list.push(f)
    strip.hidden = list.length < 2
    if (strip.hidden) { drawn = ''; sighted = null; if (shut.parentNode !== bar) bar.append(shut) }   // the panel's ✕: in the run row while there is one
    const front = [...list].sort((a, b) => (b.state === 'waiting') - (a.state === 'waiting') || b.id - a.id)
    const key = JSON.stringify([f.id, front.map(r => [r.id, r.state, r.done, r.total, r.params]), all.length])
    if (strip.hidden || key === drawn) return
    drawn = key
    const twice = new Set(list.map(runLabel).filter((name, i, names) => names.indexOf(name) !== i))
    const short = new Map(list.map(r => [r.id, twice.has(runLabel(r)) ? `${pillLabel(r)} #${r.id}` : pillLabel(r)]))
    const had = document.activeElement?.closest?.('.dagu-run')?.dataset.id
    const scrolled = tabs.scrollLeft
    tabs.replaceChildren(...front.map(r => {
      const ended = ENDED.includes(r.state)
      const item = make('span', { className: `dagu-run dagu-run-${r.state === 'waiting' ? 'waits' : RED.includes(r.state) ? 'failed' : r.state === 'succeeded' ? 'done' : ended ? 'stopped' : 'works'}` })
      item.dataset.id = r.id
      const show = make('button', { type: 'button', title: `${r.dag}: ${say(r)}${r.params ? `\n${r.params}` : ''}` })
      show.setAttribute('aria-pressed', String(r.id === f.id))
      show.append(make('b', { textContent: short.get(r.id) }), ' ', TowerIcons.text(`${r.state === 'waiting' ? 'needs you' : ended ? (r.state === 'succeeded' ? '' : RED.includes(r.state) ? 'failed' : 'stopped') : r.total ? `${r.done}/${r.total}` : '…'}`))
      show.addEventListener('click', () => { picked.set(tab.id, r.id); window.sidePanel.sync() })
      item.append(show)
      return item
    }))
    // Finished runs go together, with one button, not a ✕ on each.
    const over = all.filter(r => ENDED.includes(r.state))
    if (over.length) {
      const clear = make('button', { type: 'button', className: 'dagu-clear', textContent: "Clear finished" })
      clear.addEventListener('click', () => { for (const r of over) dismiss(r) })
      tabs.append(clear)
    }
    if (shut.parentNode !== strip) strip.append(shut)
    tabs.scrollLeft = scrolled
    if (had) tabs.querySelector(`[data-id="${had}"] button`)?.focus({ preventScroll: true })
  }
  // The run on screen has its tab in sight when it comes on screen; after that the row stays where the user scrolled it.
  function sight(id) {
    if (strip.hidden || panel.hidden || sighted === id) return
    const item = tabs.querySelector(`[data-id="${id}"]`)
    if (!item) return
    sighted = id
    const row = tabs.getBoundingClientRect(), at = item.getBoundingClientRect()
    if (at.left < row.left + 10) tabs.scrollLeft += at.left - row.left - 10
    else if (at.right > row.right - 10) tabs.scrollLeft += Math.min(at.right - row.right + 10, at.left - row.left - 10)
  }
  async function dismiss(r) {
    gone.add(r.id)
    window.sidePanel.sync()
    try {
      const response = await fetch('/dagu', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'dismiss', id: r.id }) })
      if (!response.ok) throw new Error()
    } catch { gone.delete(r.id); window.sidePanel.sync() }   // it comes back: the tower still has it
  }

  // What the run was started with, on one line: the values, not the names ("PR #3139 · test3 · issue/3115-…"); the
  // first one is in the title already. All of it, names too, on hover.
  function tell(params) {
    const list = given(params), text = list.map(([name, value]) => `${name} ${value}`).join(' · ')
    if (inputs.title === text) return
    inputs.title = text
    inputs.hidden = !text
    const shownSubject = (title.textContent.split(' · ')[1] ?? '')
    const words = list.filter(([name, value], i) => !(i === 0 && plain(value.split('/').pop()) === shownSubject)).map(([name, value]) => /^PR$/i.test(name) ? `PR #${value}` : /^(REF|BRANCH)$/i.test(name) ? value.replace(/^origin\//, '') : value)
    inputs.textContent = words.join(' · ')
    inputs.hidden = !words.length
  }

  // Dagu writes the times above its timeline only: the same line once more below it, kept the same.
  function times() {
    if (!frame || panel.hidden || document.hidden) return
    try {
      const card = frame.contentDocument.querySelector('[data-testid="timeline-row"]')?.parentElement.parentElement
      if (!card) return
      if (seen && onScreen() === seen.run) list()
      const top = card.firstElementChild
      let end = card.querySelector(':scope > .tower-times')
      if (end?.innerHTML === top.innerHTML) return
      if (!end) {
        end = top.cloneNode()
        end.classList.add('tower-times')
        end.setAttribute('aria-hidden', 'true')
        card.append(end)
      }
      end.innerHTML = top.innerHTML
    } catch {}
  }
  window.setInterval(times, 500)

  function show() {
    const f = flow(tab)
    if (!f || shown !== f.id) return
    const now = seen?.id === f.id ? seen : f
    tell(now === seen ? seen.params : '')
    const last = past.run === now.run && past.total ? ` (last time ${took(past.total)}${past.of ? `, ${past.of}` : ''})` : ''
    // Two lines: what happens ("Failed: Live tests (one run)"), then how far and how long.
    const [state, ...rest] = say(now).split(' · ')
    const more = [rest.join(' · ') + (now === seen ? counted.text : ''), now === seen && spent ? `${took(spent)}${last}` : ''].filter(Boolean).join(' · ')
    const head = state.charAt(0).toUpperCase() + state.slice(1)
    if (status.dataset.text !== head + more) {
      status.dataset.text = head + more
      status.replaceChildren(make('b', { textContent: head }), ...(more ? [make('span', { textContent: more })] : []))
    }
    panel.classList.toggle('dagu-waiting', now.state === 'waiting')
    panel.classList.toggle('dagu-failed', ['failed', 'rejected', 'error'].includes(now.state))
    question(now === seen ? seen : null)
  }

  // ---------------------------------------------------------------- the question, at the step that asks it

  const SETTLE = 1200   // the answer stays off this long after a question appeared: no click meant for something else
  const MOVED = 400     // and this long after it moved to another place
  const SURE = 5000     // how long "tap again" stands
  let asked = ''        // run + step + attempt of the question on screen
  let about = null      // the run it belongs to
  let quiet = 0         // no answer before this time
  let place = null      // where it stands: 'row', 'node' or 'top'

  // Under the waiting step's row in the timeline, beside its box in the graph, else above the page. Dagu's own elements
  // stay as they are: ours is one more child, put back when its page draws itself anew.
  const visible = e => Boolean(e) && e.getBoundingClientRect().height > 0
  function spot() {
    try {
      const page = frame.contentDocument
      const row = page.querySelector(`[data-testid="timeline-row"][data-row-id="step:${CSS.escape(seen.step)}"]`)
      if (visible(row)) return { name: 'row', row }
      const flowRoot = page.querySelector('[data-testid="flow"]')
      if (!visible(flowRoot)) return { name: 'top' }
      const at = flowRoot.getBoundingClientRect()
      if (!flowRoot.contains(page.elementFromPoint(at.left + 6, at.top + at.height / 2))) return { name: 'top' }   // under the YAML
      const box = [...flowRoot.querySelectorAll('[data-flow-node]')].find(n => [...n.querySelectorAll('span')].some(e => e.textContent.trim() === seen.step))
      if (box) return { name: 'node', root: flowRoot, box }
    } catch {}
    return { name: 'top' }
  }
  function seat() {
    if (!asked || ask.hidden) return
    const to = spot()
    if (to.name === 'row' ? to.row.nextSibling !== ask : to.name === 'node' ? ask.parentNode !== to.root : ask.parentNode !== panel) {
      if (to.name === 'row') to.row.after(ask)
      else if (to.name === 'node') to.root.append(ask)
      else bar.after(ask)
      if (place) quiet = Math.max(quiet, Date.now() + MOVED)
      place = to.name
      ask.dataset.place = place
      ask.style.left = ask.style.top = ''
      if (place === 'row') ask.scrollIntoView({ block: 'nearest' })
    }
    if (to.name !== 'node') return
    // Below its box, above it when there is no room, and never out of the graph's view.
    const root = to.root.getBoundingClientRect(), box = to.box.getBoundingClientRect()
    const fit = (want, size, room) => Math.round(Math.max(8, Math.min(want, room - size - 8)))
    const below = box.bottom - root.top + 10
    const top = below + ask.offsetHeight + 8 <= root.height ? below : box.top - root.top - ask.offsetHeight - 10
    const left = `${fit(box.left - root.left + box.width / 2 - ask.offsetWidth / 2, ask.offsetWidth, root.width)}px`
    const topPx = `${fit(top, ask.offsetHeight, root.height)}px`
    if (ask.style.left !== left) ask.style.left = left
    if (ask.style.top !== topPx) ask.style.top = topPx
  }
  // The graph can be dragged and zoomed: once per frame while it is looked at. The page moved to another run: the
  // question goes at once, so that an answer never reaches a run that is not on screen.
  function follow() {
    if (!asked) return
    if (panel.hidden || document.hidden) { window.setTimeout(follow, 500); return }
    if (!shows(about)) { question(null); return }
    seat()
    window.requestAnimationFrame(follow)
  }
  // In the graph a press starts a drag: what happens on the question stays there.
  for (const name of ['pointerdown', 'mousedown', 'touchstart', 'click', 'dblclick', 'wheel', 'keydown']) ask.addEventListener(name, e => e.stopPropagation(), { passive: true })

  function question(f) {
    if (f?.state !== 'waiting' || f.node?.statusLabel !== 'waiting') {
      asked = ''; about = null; place = null; ask.hidden = true
      if (ask.parentNode !== panel) bar.after(ask)
      return
    }
    const node = f.node
    const front = `${f.id} ${f.run} ${f.step} ${f.done} ${node.startedAt}`
    if (asked === front) return
    const idle = !asked
    asked = front
    about = f
    place = null
    quiet = Date.now() + SETTLE
    const task = node.step.humanTask
    const problem = make('p', { className: 'dagu-problem', hidden: true })
    problem.setAttribute('role', 'alert')
    const row = make('div', { className: 'dagu-answers' })
    const said = make('p', { className: 'dagu-question', textContent: task?.prompt || node.step.approval?.prompt || `${plain(f.step)} waits for you.` })
    if (task && !task.form) {
      const yes = make('button', { type: 'button', className: 'dagu-yes', textContent: 'OK, go on', disabled: true })
      const no = make('button', { type: 'button', className: 'dagu-no', textContent: 'No, stop the run', disabled: true })
      const buttons = [no, yes]
      const send = async (path, done) => {
        for (const b of buttons) b.disabled = true
        problem.hidden = true
        try {
          await api(f, path, {})
          if (asked === front) row.replaceChildren(make('p', { textContent: done }))
          window.setTimeout(look, 600)
        } catch (error) {
          problem.textContent = `Not sent: ${error.message}`
          problem.hidden = false
          for (const b of buttons) b.disabled = false
        }
      }
      yes.addEventListener('click', () => { if (Date.now() >= quiet && shows(f)) send(`/human-tasks/${encodeURIComponent(node.step.id)}/complete`, 'Sent. It goes on…') })
      let sure = 0
      no.addEventListener('click', () => {
        if (Date.now() < quiet || !shows(f)) return
        if (Date.now() < sure) { send('/stop', 'Stopping…'); return }
        sure = Date.now() + SURE
        no.textContent = 'Tap again to stop'
        window.setTimeout(() => { no.textContent = 'No, stop the run' }, SURE)
      })
      window.setTimeout(() => { for (const b of buttons) b.disabled = false }, SETTLE)
      row.append(...buttons)
    } else {
      row.append(make('p', { textContent: 'Answer it in the tab with the yellow number.' }))   // it has fields to fill in
    }
    ask.replaceChildren(said, problem, row)
    ask.hidden = false
    if (idle) follow()
  }

  function drop() {   // Dagu's page keeps asking for news: away with it when nobody can look at it any more
    question(null)
    frame?.remove()
    frame = shown = run = seen = null
  }

  function refresh() {
    if (!tab) return
    const fresh = runs(tab).filter(f => !met.has(f.id))
    if (fresh.length) {
      const before = runs(tab).find(f => f.id === picked.get(tab.id))
      const started = fresh.find(f => f.run && f.run === onScreen())   // in Dagu's page: it is on screen already
      for (const f of fresh) met.add(f.id)
      // A new run comes on screen by itself only when nobody can be reading: the one there has ended.
      if (started) { picked.set(tab.id, started.id); shown = started.id; run = started.run; seen = null }
      else if (!before || ENDED.includes(before.state)) picked.set(tab.id, opening(before ? fresh : runs(tab)).id)
    }
    const f = flow(tab)
    if (f && showing) {
      picked.set(tab.id, f.id)
      if (shown !== f.id) {
        drop()
        darken()
        frame = make('iframe', { title: `Dagu: ${f.dag}` })
        frame.addEventListener('load', paint)
        run = f.run
        load(`${f.path}?${run ? `run=${encodeURIComponent(run)}&` : ''}dock=timeline`)
        panel.append(frame)
        shown = f.id
      }
      if (f.run && f.run !== run) {   // opened before its run started
        run = f.run
        if (onScreen() !== run) load(`${f.path}?run=${encodeURIComponent(run)}&dock=timeline`)
      }
      title.textContent = runLabel(f)
      full.href = f.run ? `${f.path}?run=${encodeURIComponent(f.run)}` : f.path
      buttons(f)
      show()
    }
    window.sidePanel.place()
    if (f && showing) sight(f.id)
  }
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    if (shown && !event.detail.some(window => runs(window).some(f => f.id === shown))) drop()
  })
  const menu = {
    label,
    open(target) {
      for (const f of runs(target)) met.add(f.id)
      picked.set(target.id, first(runs(target))?.id)   // what the label named
      window.sidePanel.open('dagu', target.id)
    },
  }
  shut.addEventListener('click', () => { drop(); window.sidePanel.close('dagu') })
  chip.addEventListener('click', () => { if (tab) menu.open(tab) })
  window.daguPanel = menu
})()
