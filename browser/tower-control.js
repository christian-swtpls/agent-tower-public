// Tower control: the logo (home) tab shows this page instead of a terminal, in sub-tabs.
//   Overview  what needs you, filled up with recent sessions and their token use, tokens (live sessions, per day, closed
//             sessions), the tower (code, seed, sign-ins), the next cron runs, sessions without a tab
//   Cron      the cron jobs (src/agent_tower/cron.py, through /cron): Waiting on you (the items that wait on the
//             user, warn/fail reports, cron tabs waiting for input), one line per job with its latest status and
//             headline (click it: "Now", its focusons with their actions, drafts and evidence, beside its own actions and
//             "Follow up…", then its runs grouped, cron.group_runs,
//             and the prompt, notes, model and schedule folded), a ⋯ menu (Run now, Pause, Edit, a read-only Peek at its session:
//             `agent-tower cron peek`), the add/edit form with the next runs as you type, problems in jobs.toml, and
//             the run log folded into one line. Under a job's line, its latest report's summary (folded) and
//             own actions as buttons, with "Something else…" (cron.choose through /cron action "choose"; the
//             ⏰ tab and the Cron sub-tab count the rows of Waiting on you), "Follow up…" on every job (a question or command with
//             the job as context, typed or dictated: cron.follow_up through /cron action "followup"), and a visible
//             delete with a two-step confirm.
//             A push of a run's actions opens the job here (#cron=<job>, or the service worker's tower-open-cron).
//   Changes   skills and other changes of the last days    Repos  the workspace checkouts
//   MCP       the Tower's MCP for the user's own chat bot (src/agent_tower/mcp_remote.py): on, read-only or off, the
//             address and token, a config to copy per client, its tools and its recent calls
//   System    the rows of `agent-tower system`
// Overview, Changes and Repos come from `agent-tower home --json`, System from `system --json`, the Tokens card from
// `tokens --json` (/tower?part=…).
// The tower tab's own terminal (the home pane, which also runs the scheduler) is never shown: this page takes its place
// whenever that tab is the active one. The drinking bird of the old dashboard stays as a
// relic beside the title, acting out the tab bar. The logo gets a red dot when a run failed in the last day, a job's latest
// report (cron_jobs action="report") is warn or fail, jobs.toml has a bad entry or no scheduler runs.
(() => {
  const bar = document.querySelector('.phone-tabs')
  const toolbar = document.querySelector('.phone-terminal-toolbar')
  if (!bar || !toolbar) return

  const view = document.createElement('section')
  view.className = 'tower-control'
  view.hidden = true
  toolbar.after(view)

  let showing = false
  let ownEvent = false
  let data = null
  let loadError = ''
  let editing = null        // the job being edited ({} for a new one), or null
  let draft = null          // the form's values while it is open
  let formError = ''
  let preview = null
  let confirmDelete = false
  let poll
  let peeking = null        // Peek: { name, result, error, stick } of the job whose session is shown, or null
  let peekTimer
  let deleting = null       // the job whose row asks "Delete it?"
  const summariesOpen = new Set()   // jobs whose report summary is unfolded (kept across redraws)
  let choosing = {}         // job name -> { other: bool, text, stale: {action, text}, busy, note } of its actions
  let drafting = {}         // "job\taction id" -> { editing, text (the user's edit), other (own nudge open), ask, busy, note }
  let asking = {}           // job name -> { open: bool, text, busy, note, listening } of its "Follow up…"
  let recognition = null    // the running dictation (one at a time)
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition   // missing: no 🎤, the keyboard's own dictation still works

  // ---- small helpers -----------------------------------------------------------------------------
  function h(tag, props = {}, ...children) {
    const el = document.createElement(tag)
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue
      if (key === 'class') el.className = value
      else if (key.startsWith('on')) el.addEventListener(key.slice(2), value)
      else if (key in el && key !== 'list') el[key] = value
      else el.setAttribute(key, value === true ? '' : value)
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue
      el.append(child instanceof Node ? child : TowerIcons.text(String(child)))   // marks (✓ ↗ 🔕 …) as icons
    }
    return el
  }
  function when(iso) {
    if (!iso) return 'never'
    const at = new Date(iso)
    const now = new Date()
    const time = at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    if (at.toDateString() === now.toDateString()) return 'today ' + time
    const tomorrow = new Date(now)
    tomorrow.setDate(now.getDate() + 1)
    if (at.toDateString() === tomorrow.toDateString()) return 'tomorrow ' + time
    const days = (at - now) / 86400000
    if (days > -6 && days < 6) return at.toLocaleDateString([], { weekday: 'short' }) + ' ' + time
    return at.toLocaleDateString([], { day: 'numeric', month: 'short' }) + ' ' + time
  }
  function ago(seconds) {
    const s = Math.max(0, Math.round(Date.now() / 1000 - seconds))
    return s < 60 ? 'just now' : s < 3600 ? Math.floor(s / 60) + ' min ago'
      : s < 86400 ? Math.floor(s / 3600) + ' h ago' : Math.floor(s / 86400) + ' d ago'
  }
  // A run's own one-line outcome (cron_jobs action="report"): coloured dot and word, the message, its age.
  const REPORT_WORDS = { ok: 'ok', warn: 'warn', fail: 'fail' }
  // `lastRun`: a report older than the last run belongs to the run before (the new one has not reported yet).
  function reportLine(rep, cls = 'tc-sub', lastRun = 0) {
    if (!rep || !REPORT_WORDS[rep.status]) return null
    const at = typeof rep.at === 'number' && rep.at > 0 ? rep.at : 0
    const previous = at && lastRun && at < lastRun
    return h('span', { class: cls + ' tc-report tc-report-' + rep.status + (previous ? ' tc-report-old' : ''),
      title: (previous ? 'Report of the run before: ' : '') + (rep.message || '') },
      h('span', { class: 'tc-report-dot', 'aria-hidden': 'true' }),
      h('b', {}, REPORT_WORDS[rep.status]), rep.message ? ' ' + rep.message : '',
      at ? h('span', { class: 'tc-muted' }, ' · ' + ago(at) + (previous ? ' (run before)' : '')) : null)
  }
  const reportAlert = job => ['warn', 'fail'].includes(job.report?.status)
  const button = (text, onclick, cls = '', title) => h('button', { type: 'button', class: 'tc-btn ' + cls, onclick, title }, text)

  // ---- data ----------------------------------------------------------------------------------------
  async function call(body) {
    const response = await fetch('/cron', body ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : { cache: 'no-store' })
    const result = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(result.error || 'The Tower did not answer')
    return result
  }
  async function refresh() {
    try {
      data = await call()
      loadError = ''
    } catch (failure) {
      loadError = String(failure.message || failure)
    }
    markLogo()
    if (showing) draw()
  }
  async function act(action, name, extra = {}) {
    try {
      data = await call({ action, name, ...extra })
      loadError = ''
      return true
    } catch (failure) {
      loadError = `${action} ${name || ''}: ${failure.message || failure}`
      return false
    } finally {
      markLogo()
      draw()
      if (action === 'run') window.setTimeout(refresh, 17000)   // the scheduler picks it up within 15 s
    }
  }
  // ---- Peek: a job's session, read-only, refreshed while it is open ------------------------------------
  async function loadPeek() {
    if (!peeking) return
    const name = peeking.name
    try {
      const result = await call({ action: 'peek', name })
      if (peeking?.name !== name) return
      peeking.result = result
      peeking.error = result.ok === false ? result.error : ''
    } catch (failure) {
      if (peeking?.name === name) peeking.error = String(failure.message || failure)
    }
    if (showing && tab === 'cron') draw()
  }
  function togglePeek(name) {
    window.clearInterval(peekTimer)
    if (peeking?.name === name) {
      peeking = null
      draw()
      return
    }
    peeking = { name, result: null, error: '', stick: true }
    draw()
    loadPeek()
    peekTimer = window.setInterval(() => {
      if (!document.hidden && showing && tab === 'cron') loadPeek()
    }, 3000)
  }
  function peekPanel() {
    const result = peeking.result
    const close = button('Close', () => togglePeek(peeking.name), 'tc-small')
    let what = 'loading…'
    let body = h('pre', { class: 'tc-peek-screen' }, '…')
    if (peeking.error) {
      what = peeking.error
    } else if (result?.source === 'screen') {
      what = `its tab's screen, live (pane ${result.pane}), read-only`
      body = h('pre', { class: 'tc-peek-screen', 'data-peek': 'screen' }, result.text || '(empty)')
    } else if (result?.source === 'transcript') {
      what = `its tab is closed: the last turns of session ${String(result.session || '').slice(0, 8)}`
      body = h('div', { class: 'tc-peek-screen tc-peek-turns', 'data-peek': 'turns' }, (result.turns || []).map(turn =>
        h('div', { class: 'tc-peek-turn tc-peek-' + turn.role },
          h('span', { class: 'tc-peek-who' }, (turn.role === 'user' ? 'prompt' : 'answer')
            + (turn.at ? ' · ' + new Date(turn.at).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '')),
          h('div', {}, turn.text))))
    } else if (result) {
      what = result.text || 'nothing to show'
      body = null
    }
    return h('div', { class: 'tc-peek' },
      h('div', { class: 'tc-head' }, h('strong', {}, 'Peek: ' + peeking.name), h('span', { class: 'tc-muted' }, what),
        h('span', { class: 'tc-grow' }), close),
      body)
  }
  // The peek pane keeps following the end, like a terminal, unless it was scrolled up.
  function keepPeekScroll(before) {
    const pane = view.querySelector('.tc-peek-screen')
    if (!pane || !peeking) return
    if (before && !peeking.stick) pane.scrollTop = before.top
    else pane.scrollTop = pane.scrollHeight
    pane.addEventListener('scroll', () => {
      if (peeking) peeking.stick = pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 4
    })
  }

  // ---- the ⏰ tab: one fixed tab for all cron tabs (named "⏰ …"), which the bar leaves out ----------------------
  // It shows how many jobs there are and how many cron tabs work right now, turns yellow when one needs you, and opens the Cron section.
  let cronTabs = []
  const cronTab = h('button', { type: 'button', class: 'phone-cron-tab' },
    h('span', {}, '⏰', h('span', { class: 'phone-cron-label' }), h('span', { class: 'phone-cron-short' })),
    h('span', { class: 'phone-cron-badge', hidden: true }),
    h('span', { class: 'phone-tab-dot', 'aria-hidden': 'true' }))
  bar.insertBefore(cronTab, bar.querySelector('.phone-tabs-end'))
  function drawCronTab() {
    const active = cronTabs.filter(t => t.state === 'working').length
    const waiting = cronTabs.filter(t => t.needs_input).length
    const jobs = data?.jobs ?? []
    const paused = jobs.filter(job => job.paused).length
    const total = `${jobs.length} patrol${jobs.length === 1 ? '' : 's'}`
    // With the tabs at the left there is room for words; on top it is running/total. Until the jobs are loaded: only running.
    cronTab.querySelector('.phone-cron-label').textContent = ` Patrols · ${data ? total.replace(/ patrols?$/, '') + ' · ' : ''}${active} running`
    cronTab.querySelector('.phone-cron-short').textContent = ` ${active}${data ? '/' + jobs.length : ''}`
    cronTab.classList.toggle('phone-tab-needs-input', waiting > 0)
    cronTab.classList.toggle('phone-long-wait', cronTabs.some(t => t.long_wait))
    const choices = data ? waitingCount() : 0   // the same number as "Waiting on you" and the Cron tab's badge
    const badge = cronTab.querySelector('.phone-cron-badge')
    badge.hidden = !choices
    badge.textContent = choices || ''
    cronTab.title = ['Patrols', data ? total + (paused ? ` (${paused} paused)` : '') : '', `${active} running now`, waiting ? `${waiting} need${waiting === 1 ? 's' : ''} your input` : '',
      choices ? `${choices} waiting on you` : '',
      `${cronTabs.length} open tab${cronTabs.length === 1 ? '' : 's'}`].filter(Boolean).join('\n')
    cronTab.setAttribute('aria-label', cronTab.title.replaceAll('\n', ', '))
  }
  drawCronTab()
  document.addEventListener('phone-tabs:windows', event => {
    cronTabs = event.detail.filter(t => t.cron && !t.home)
    drawCronTab()
    // The tower tab is active (a fresh page, or the last tab was closed): this page instead of its terminal.
    const onHome = event.detail.some(t => t.active && t.home)
    document.body.classList.toggle('tower-tab-active', onHome)   // hides the terminal (tower-control.css)
    if (onHome && !showing && !document.body.matches('.chrome-mode, .device-mode, .web-mode')) openHome()
  })
  function markLogo() {
    drawCronTab()
    cronTab.classList.toggle('tower-control-active', showing && tab === 'cron')
    // The phone bar's logo: how many rows "Waiting on you" has.
    document.dispatchEvent(new CustomEvent('tower-control:waiting', { detail: data ? waitingCount() : 0 }))
    const home = bar.querySelector('button.phone-tab-home')
    if (!home) return
    const level = alertLevel()
    home.classList.toggle('tower-control-alert', Boolean(level))
    home.dataset.alert = level
    home.classList.toggle('tower-control-active', showing && tab !== 'cron')
  }
  // How bad the worst patrol is: 'fail' (a run failed in the last day, a fail report, a bad jobs.toml, no scheduler),
  // 'warn' (a warn report), else ''. Muted patrols don't count, as in the server's `failed`.
  function alertLevel() {
    if (!data) return ''
    const jobs = data.jobs ?? []
    if (data.problems?.length || (jobs.length && !data.scheduler)) return 'fail'
    if (!data.failed) return ''
    const dots = jobs.filter(job => !job.muted).map(job => latest(job).status)
    return dots.some(dot => dot === 'fail' || dot === 'failed') ? 'fail' : 'warn'
  }

  // ---- the page: sub-tabs ------------------------------------------------------------------------------
  const TABS = [
    { id: 'overview', label: 'Overview' },
    { id: 'cron', label: 'Patrols' },
    { id: 'changes', label: 'Changes' },
    { id: 'repos', label: 'Repos' },
    { id: 'system', label: 'System' },
    { id: 'mcp', label: 'MCP' },
  ]
  let tab = 'overview'
  try { tab = localStorage.getItem('towerControlTab') || tab } catch {}
  if (!TABS.some(t => t.id === tab)) tab = 'overview'
  const info = { home: null, system: null, tokens: null, mcp: null }   // the other sections' data, with when it was loaded
  const loaded = { home: 0, system: 0, tokens: 0, mcp: 0 }
  const infoError = { home: '', system: '', tokens: '', mcp: '' }
  const FRESH_MS = { mcp: 8000 }   // the MCP tab's call log follows the calls closely

  async function loadInfo(part, force) {
    if (!force && Date.now() - loaded[part] < (FRESH_MS[part] ?? 30000)) return
    loaded[part] = Date.now()
    try {
      const response = await fetch('/tower?part=' + part, { cache: 'no-store' })
      const body = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(body.error || 'The Tower did not answer')
      info[part] = body
      infoError[part] = ''
    } catch (failure) {
      infoError[part] = String(failure.message || failure)
      loaded[part] = 0
    }
    if (showing) draw()
  }
  // ---- Updates: the plan from `tower-update --plan` (window bar, /tower?part=update) and the Update button ------
  // Two kinds: tower code (tower-update, sessions keep running) and the image (recreate the container, ends sessions).
  let update = null          // { available, running, log, at, plan, checking }
  let updateTimer
  async function loadUpdate(refresh) {
    try {
      const response = await fetch('/tower?part=update' + (refresh ? '&refresh=1' : ''), { cache: 'no-store' })
      if (response.ok) update = await response.json()
    } catch {}
    window.clearTimeout(updateTimer)
    if ((update?.running || update?.checking) && showing)
      updateTimer = window.setTimeout(async () => { await loadUpdate(); draw() }, 2000)
  }
  async function runUpdate(ref) {
    try {
      const response = await fetch('/tower', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'update', ref }) })
      const body = await response.json().catch(() => ({}))
      update = body.available === undefined ? { ...update, log: [body.error || 'The Tower did not answer'] } : body
      if (!response.ok && body.error) update.log = [...(update.log || []), body.error]
    } catch (failure) {
      update = { ...update, log: [String(failure.message || failure)] }
    }
    draw()
    // The update restarts the window bar and the home pane; the page reloads itself when its files change.
    await loadUpdate()
    draw()
  }
  // Start page: what the tower's address opens, the terminal tower or the web app (/web/, web.py). The other stays
  // reachable: this row links to /web/ and to /?terminal (the web app's sidebar has the mic button there now).
  let startBusy = ''
  async function setStart(value) {
    startBusy = value
    draw()
    try {
      const response = await fetch('/tower', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'start-page', value }) })
      const body = await response.json().catch(() => ({}))
      if (response.ok) update = body
    } catch {}
    startBusy = ''
    draw()
  }
  function startRows() {
    if (!update || update.start === undefined) return null
    const web = update.start === 'web'
    return [h('dt', {}, 'Start page'), h('dd', {},
      h('div', { class: 'tc-seg' }, [['terminal', 'Terminal'], ['web', 'Web app']].map(([id, label]) => h('button', {
        type: 'button', 'aria-pressed': String(update.start === id), disabled: Boolean(startBusy),
        title: id === 'web' ? 'The address opens the web app: OpenCode tabs in one page, no tmux' : 'The address opens the terminal tower',
        onclick: () => update.start !== id && setStart(id) }, startBusy === id ? '…' : label))),
      ' ', web
        ? h('span', { class: update.web_running ? 'tc-good' : 'tc-muted' }, update.web_running ? '● running · ' : 'starting… · ',
          h('a', { href: '/web/' }, 'open'), ' · ', h('a', { href: '/?terminal' }, 'terminal tower'))
        : h('span', { class: 'tc-muted' }, 'the web app runs while this is Web app'))]
  }
  function changeList(changes, limit = 6) {
    if (!changes?.length) return null
    return h('ul', { class: 'tc-changes' },
      changes.slice(0, limit).map(c => h('li', {}, h('span', {}, c.subject), h('span', { class: 'tc-age' }, ago(c.at)))),
      changes.length > limit ? h('li', { class: 'tc-muted' }, `+ ${changes.length - limit} more`) : null)
  }
  function lastLog() {
    const last = update?.log?.length ? update.log[update.log.length - 1] : ''
    if (!last || last.startsWith('$ ')) return update?.running ? h('div', { class: 'tc-muted tc-update-log' }, 'Updating…') : null
    const failed = /error|fail|refus|cannot|could not|nothing switched/i.test(last)
    return h('div', { class: failed ? 'tc-bad-text tc-update-log' : 'tc-muted tc-update-log' },
      'Last update: ', last.replace(/^\[tower-update\] /, ''), update.at && !update.running ? ` · ${ago(update.at)}` : '')
  }
  // Code: what runs and what it follows. A tower pinned to a tag or branch gets no release by itself.
  function codeRows(tower) {
    const plan = update?.plan
    const run = plan?.running
    const version = run?.version || tower?.ref || 'unknown'
    const follows = run ? run.follows : tower?.follows
    const pinned = run ? !run.follows_releases : follows && follows !== 'latest'
    return [h('dt', {}, 'Code'), h('dd', {}, version,
      run?.commit && run.commit !== version ? h('span', { class: 'tc-muted' }, ` · ${run.commit}`) : null,
      h('div', { class: pinned ? 'tc-warn tc-sub-line' : 'tc-muted tc-sub-line' },
        !follows ? 'follows nothing: updates only by hand'
          : pinned ? `pinned to ${follows}: releases don't arrive by themselves`
          : 'follows releases: a new one arrives within the hour'))]
  }
  // Code update: the newest release's changes to tower code. No restart of tmux or Chrome; sessions keep running.
  function codeUpdateRows() {
    const plan = update?.plan
    if (!update?.available) return null
    if (!plan) return [h('dt', {}, 'Code update'), h('dd', { class: 'tc-muted' }, update.checking ? 'Checking…' : 'not checked yet')]
    const code = plan.code
    if (!code) return [h('dt', {}, 'Code update'), h('dd', { class: 'tc-bad-text' }, plan.error || 'no release found')]
    const run = plan.running || {}
    const head = !code.behind
      ? h('span', { class: 'tc-good' }, run.version === code.newest ? `up to date (${code.newest})` : `has everything in ${code.newest}`)
      : code.blocked_by?.length
        ? h('span', { class: 'tc-bad-text' }, `${code.newest} needs the new image first (${code.blocked_by.join(', ')})`)
        : h('span', { class: 'tc-warn' }, `${code.newest}: ${code.changes.length || 'no'} change${code.changes.length === 1 ? '' : 's'} to tower code · no restart, sessions keep running`)
    const canRun = code.behind && !code.blocked_by?.length
    const label = update.running ? 'Updating…' : run.follows_releases ? `Update to ${code.newest} now` : `Update to ${code.newest} and follow releases`
    return [h('dt', {}, 'Code update'), h('dd', {}, head,
      code.behind ? changeList(code.changes) : null,
      code.not_in_release ? h('div', { class: 'tc-warn tc-sub-line' },
        `${code.not_in_release} commit${code.not_in_release === 1 ? '' : 's'} running here ${code.not_in_release === 1 ? 'is' : 'are'} not in ${code.newest}: updating takes ${code.not_in_release === 1 ? 'it' : 'them'} away until ${code.not_in_release === 1 ? 'it is' : 'they are'} released`) : null,
      canRun || (!code.behind && !run.follows_releases)
        ? button(canRun ? label : 'Follow releases', update.running ? null : () => runUpdate('latest'), 'tc-small',
          'Runs tower-update latest: switches to the newest release, restarts only the changed services, '
          + 'and follows releases from then on')
        : null,
      lastLog())]
  }
  // Image: what only a new image brings. Required when tower-update refuses newer releases without it.
  function imageRows() {
    const img = update?.plan?.image
    if (!img) return null
    if (!img.behind) return [h('dt', {}, 'Image'), h('dd', {}, img.current, h('span', { class: 'tc-muted' }, ' · nothing waiting for a new image'))]
    const byCommit = new Map()
    for (const f of img.files) for (const c of f.changes) {
      const row = byCommit.get(c.sha) || { ...c, files: [] }
      row.files.push(f.path.replace(/^docker\//, ''))
      byCommit.set(c.sha, row)
    }
    const changes = [...byCommit.values()].sort((a, b) => b.at - a.at)
    const command = `docker pull ${img.image}`
    return [h('dt', {}, 'Image'), h('dd', {}, img.current, ' → ', img.newest, ' ',
      h('span', { class: 'tc-pill ' + (img.required ? 'tc-pill-bad' : 'tc-pill-muted') }, img.required ? 'required' : 'optional'),
      h('span', { class: 'tc-muted' }, img.published === true ? ' · published' : img.published === false ? ' · CI is still building it' : ''),
      h('div', { class: 'tc-muted tc-sub-line' }, img.required
        ? 'tower-update refuses newer releases until the container runs the new image'
        : 'tower code updates keep working; these start-up changes wait for the next image'),
      h('ul', { class: 'tc-changes' }, changes.slice(0, 6).map(c => h('li', {},
        h('span', {}, c.subject, h('span', { class: 'tc-muted' }, ` · ${c.files.join(', ')}`)), h('span', { class: 'tc-age' }, ago(c.at)))),
        changes.length > 6 ? h('li', { class: 'tc-muted' }, `+ ${changes.length - 6} more`) : null),
      h('details', { class: 'tc-image-how' }, h('summary', {}, 'How to move to it (ends running sessions)'),
        h('p', { class: 'tc-muted' }, 'On the host: pull the image, then recreate the container with it ',
          '(TOWER_IMAGE in .env or compose.yaml, then docker compose up -d). Files and logins stay in the volume.'),
        h('code', { class: 'tc-command' }, command),
        button('Copy', () => navigator.clipboard?.writeText(command), 'tc-small')))]
  }
  function checkedLine() {
    const plan = update?.plan
    if (!update?.available) return null
    return h('p', { class: 'tc-muted tc-checked' },
      update.checking ? 'Checking for updates…' : plan ? `Checked ${ago(plan.checked_at)} · ` : '',
      update.checking ? null : h('a', { href: '#', class: 'tc-link', onclick: e => { e.preventDefault(); loadUpdate(true).then(draw) } }, 'Check now'))
  }

  function needs() {
    return { overview: ['home', 'tokens'], changes: ['home'], repos: ['home'], system: ['system'], mcp: ['mcp'], cron: [] }[tab]
  }
  function switchTab(id) {
    tab = id
    try { localStorage.setItem('towerControlTab', id) } catch {}
    for (const part of needs()) loadInfo(part)
    markLogo()
    view.scrollTop = 0
    draw()
  }
  function count(id) {
    return ''
  }

  function draw() {
    const top = h('div', { class: 'tc-top' },
      birdCanvas,
      h('h1', {}, 'Tower control'))
    const nav = h('nav', { class: 'tc-nav', role: 'tablist' }, TABS.map(t => h('button', {
      type: 'button', role: 'tab', 'aria-current': t.id === tab ? 'page' : null, onclick: () => switchTab(t.id),
    }, t.label, count(t.id) ? h('span', { class: 'tc-count' }, count(t.id)) : null,
      t.id === 'cron' && data && waitingCount() ? h('span', { class: 'tc-badge', title: 'Waiting on you' }, waitingCount()) : null,
      t.id === 'mcp' && info.mcp?.pending?.length ? h('span', { class: 'tc-badge', title: 'A connection waits for your approval' }, info.mcp.pending.length) : null)))
    const body = { overview: overviewSection, cron: cronSection, changes: changesSection, repos: reposSection,
      system: systemSection, mcp: mcpSection }[tab]()
    const keep = view.scrollTop
    const oldPeek = view.querySelector('.tc-peek-screen')
    const peekScroll = oldPeek ? { top: oldPeek.scrollTop } : null
    const focused = document.activeElement?.dataset?.field
    const caret = document.activeElement?.selectionStart
    view.replaceChildren(h('div', { class: 'tc-wrap' }, top, nav, body))
    view.scrollTop = keep
    keepPeekScroll(peekScroll)
    if (focused) {
      const field = view.querySelector(`[data-field="${focused}"]`)
      field?.focus({ preventScroll: true })
      if (field && caret !== undefined && field.setSelectionRange) try { field.setSelectionRange(caret, caret) } catch {}
    }
  }
  function pending(part) {
    if (infoError[part]) return h('p', { class: 'tc-form-error' }, infoError[part])
    return info[part] ? null : h('p', { class: 'tc-muted' }, 'Loading…')
  }
  function card(title, extra, ...content) {
    return h('section', { class: 'tc-card' }, h('div', { class: 'tc-head' }, h('h2', {}, title),
      extra ? h('span', { class: 'tc-muted' }, extra) : null), ...content)
  }
  function goToTab(name, windowId) {
    const buttons = [...bar.querySelectorAll('button[data-window]')]
    const target = (windowId && buttons.find(b => b.dataset.window === windowId))
      || buttons.find(b => (b.firstElementChild?.firstChild?.textContent || '').replace(/^\d+ /, '') === name)
    if (!target) return null
    return h('button', { type: 'button', class: 'tc-link', onclick: () => { leave(); target.click() } }, name)
  }

  // ---- the drinking bird: the old dashboard's mascot, kept as a relic ------------------------------------------
  // It acts out the tab bar: looks up (needs) when a tab needs you, dips while tabs work (faster with more), dozes
  // otherwise. Frames come from the Tower's sprite sheets (`agent-tower bird --json`, src/agent_tower/assets).
  const birdCanvas = h('canvas', { class: 'tc-bird', width: 20, height: 16,
    title: 'The drinking bird: dips while sessions work, looks up when one needs you, dozes when all is quiet' })
  const pen = birdCanvas.getContext('2d')
  let birdFrames = null
  let birdTimer
  let birdPhase = 0
  let birdClock = 0
  const still = window.matchMedia('(prefers-reduced-motion: reduce)')
  async function loadBird() {
    if (birdFrames) return
    try {
      const response = await fetch('/tower?part=bird', { cache: 'no-store' })
      if (response.ok) birdFrames = await response.json()
    } catch {}
  }
  function birdMood() {
    if (bar.querySelector('.phone-tab-needs-input')) return { mood: 'needs', working: 0 }
    const working = bar.querySelectorAll('.phone-tab-working').length
    if (working) return { mood: 'working', working }
    return { mood: bar.querySelector('.phone-tab-background') ? 'background' : 'idle', working: 0 }
  }
  function paint(frame) {
    pen.clearRect(0, 0, 20, 16)
    frame.forEach((row, y) => row.forEach((color, x) => {
      if (color) { pen.fillStyle = color; pen.fillRect(x, y, 1, 1) }
    }))
  }
  function birdTick(dt) {
    if (!birdFrames?.dip?.length) return
    const { mood, working } = birdMood()
    birdClock += dt
    const dip = birdFrames.dip
    if (still.matches) return paint(dip[0])
    if (mood === 'needs' && birdFrames.needs?.length) {
      return paint(birdFrames.needs[Math.floor(birdClock * 3) % birdFrames.needs.length])
    }
    if (mood === 'idle') {
      birdPhase = 0
      const idle = birdFrames.idle?.length ? birdFrames.idle : [dip[0]]
      return paint(idle[Math.floor(birdClock * 1.5) % idle.length])
    }
    // One dip every 4 s, faster with more working tabs; frame 0 (upright) is held 2.5 times as long.
    const speed = mood === 'working' ? Math.min(2.5, 1 + 0.3 * (working - 1)) : 0.4
    birdPhase = (birdPhase + dt * speed / 4) % 1
    const weights = dip.map((_, i) => (i === 0 && dip.length > 1 ? 2.5 : 1))
    let t = birdPhase * weights.reduce((a, b) => a + b, 0)
    let index = 0
    while (index < dip.length - 1 && t >= weights[index]) t -= weights[index++]
    paint(dip[index])
  }
  async function startBird() {
    await loadBird()
    window.clearInterval(birdTimer)
    birdTick(0)
    birdTimer = window.setInterval(() => { if (!document.hidden) birdTick(0.1) }, 100)
  }

  // ---- Overview: what needs you, sessions without a tab, the tower, sign-ins, cron ----------------------
  const OVERVIEW_ROWS = 10   // what needs you, filled up with recent sessions
  function tokenCount(n) {
    return n >= 1e9 ? (n / 1e9).toFixed(1) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1000 ? Math.round(n / 1000) + 'K' : String(n)
  }
  // Token parts, in the order of a bar. Prices per model: prices.py; `unpriced` = tokens of models without a known price.
  const TOKEN_PARTS = [['input', 'Uncached input'], ['cache_write', 'Cache writes'], ['cache_read', 'Cache reads'], ['output', 'Output']]
  const usd = used => TOKEN_PARTS.reduce((sum, [part]) => sum + used.cost[part], 0)
  const money = n => n > 0 && n < 0.01 ? '<$0.01'
    : '$' + n.toLocaleString('en-US', n >= 1000 ? { maximumFractionDigits: 0 } : { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  const costText = used => !used.unpriced ? money(usd(used)) : usd(used) ? money(usd(used)) + ' + ?' : '?'
  function tokenText(used) {
    if (!used) return null
    const line = ([part, name]) => `${name}: ${used[part].toLocaleString()}` + (used.cost[part] ? ` (${money(used.cost[part])})` : '')
    return h('span', { class: 'tc-tokens', title: ['Estimated at API list prices, subagents included',
      ...TOKEN_PARTS.map(line), `Replies: ${used.replies.toLocaleString()}`,
      ...(used.unpriced ? [`${used.unpriced.toLocaleString()} tokens have no known price`] : [])].join('\n') },
    used.unpriced && !usd(used) ? 'price unknown' : '≈ ' + costText(used))
  }
  function recentRow(s) {
    const tab = s.window && goToTab(s.tab, s.window)
    return h('li', {},
      h('span', { class: 'tc-kind' }, s.tool),
      h('span', { class: 'tc-li-main' }, tab || h('b', {}, s.name), ' ',
        h('span', { class: 'tc-muted' }, (s.body || '').slice(0, 160))),
      h('span', { class: 'tc-age' }, ago(s.at), tokenText(s.tokens)),
      tab ? null : button('Resume', () => resumeSession(s), 'tc-small', 'Resume it in a new tab'))
  }
  function overviewSection() {
    const home = info.home
    if (!home) return h('div', {}, pending('home'))
    const recent = (home.recent ?? []).slice(0, OVERVIEW_ROWS)
    const tower = home.tower
    const jobs = data?.jobs ?? []
    const upcoming = jobs.filter(j => !j.paused && j.next_run).sort((a, b) => a.next_run.localeCompare(b.next_run))
    const failedJobs = jobs.filter(j => String(j.result || '').startsWith('failed'))
    const reportedJobs = jobs.filter(reportAlert)
    return h('div', { class: 'tc-overview' },
      h('div', { class: 'tc-stack' },
      recent.length ? card('Recent sessions', null, h('ul', { class: 'tc-list tc-recent' }, recent.map(recentRow))) : null,
      tokensCard()),
      h('div', { class: 'tc-stack' },
      card('Tower', null, h('dl', { class: 'tc-dl' },
        codeRows(tower),
        // Without tower-update (not a tower image) the home pane's release check is all there is.
        !update?.available && tower?.update ? [h('dt', {}, 'Release'), h('dd', { class: 'tc-warn' }, `${tower.update.item}: ${tower.update.detail}`)] : null,
        codeUpdateRows(),
        imageRows(),
        startRows(),
        h('dt', {}, 'Seed'), h('dd', {}, (tower?.seeds ?? []).map(s => `${s.name} @ ${s.ref}`).join(' · ') || 'no seed'),
        h('dt', {}, 'Sign-ins'), h('dd', {}, (home.access ?? []).length ? (home.access).map(a => h('span', {
          class: 'tc-signin ' + (a.level === 'ok' ? 'tc-good' : 'tc-bad-text'), title: a.detail }, (a.level === 'ok' ? '✓ ' : '✗ ') + a.name))
          : h('span', { class: 'tc-muted' }, 'not checked yet (the tower tab checks them in the background)'))),
        checkedLine()),
      subscriptionsCard(home.subscriptions),
      card('Patrols', jobs.length ? `${jobs.length} patrol${jobs.length === 1 ? '' : 's'}` : 'no patrols',
        upcoming.length ? h('ul', { class: 'tc-list' }, upcoming.slice(0, 4).map(j => h('li', {},
          h('span', { class: 'tc-li-main' }, h('b', {}, j.name), ' ', h('span', { class: 'tc-muted' }, j.when_text)),
          h('span', { class: 'tc-age' }, 'next ' + when(j.next_run))))) : null,
        failedJobs.map(j => h('p', { class: 'tc-result-failed' }, `${j.name}: ${j.result}`)),
        reportedJobs.map(j => h('p', {}, h('b', {}, j.name), ' ', reportLine(j.report, ''))),
        button('Open Patrols', () => switchTab('cron'), 'tc-small')),
      card('Sessions without a tab', (home.no_tab ?? []).length ? 'Resume opens a dead one in a new tab' : 'none',
        (home.no_tab ?? []).length ? h('ul', { class: 'tc-list' }, home.no_tab.slice(0, 10).map(s => h('li', {},
          h('span', { class: 'tc-kind ' + (s.status === 'dead' ? 'tc-kind-failed' : '') }, s.status),
          h('span', { class: 'tc-li-main' }, s.name), h('span', { class: 'tc-age' }, ago(home.now - s.age)),
          // Only dead ones: a live session outside tmux still runs, and a second copy would write the same transcript.
          s.status === 'dead' && s.id ? button('Resume', () => resumeSession(s), 'tc-small', 'Resume it in a new tab') : null))) : null)))
  }

  // ---- Tokens (tokens.py): a bar per live session, columns per day, a bar per closed session --------------------
  // Bars show the estimated cost: weighted by price, cache reads (by far the most tokens, and the cheapest) compare with
  // the rest, and one session with another, whatever its model.
  const RANGES = [7, 30, 90]
  let tokenDays = 30
  let tokenTable = false
  try { tokenDays = RANGES.find(n => String(n) === localStorage.getItem('towerTokenDays')) || 30 } catch {}
  const used = r => r.replies > 0
  const dayText = (iso, options) => new Date(iso + 'T12:00').toLocaleDateString([], options)
  // The tooltip sits outside the page's content, so the redraw every 10 s does not take it away.
  const tip = h('div', { class: 'tc-tip', hidden: true })
  document.body.append(tip)
  function showTip(event) {
    const mark = event.target.closest?.('[data-tip]')
    tip.hidden = !mark
    if (!mark) return
    const [title, ...rows] = JSON.parse(mark.dataset.tip)
    tip.replaceChildren(h('b', {}, title), ...rows.map(([name, value, key, cost]) => h('div', {},
      h('i', { class: key ? 'tc-key tc-key-' + key : 'tc-key' }), h('span', {}, name), h('strong', {}, value),
      h('strong', { class: 'tc-tip-cost' }, cost || ''))))
    const box = mark.getBoundingClientRect()
    tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8,
      (event.clientX || box.left + box.width / 2) - tip.offsetWidth / 2)) + 'px'
    const above = box.top - tip.offsetHeight - 8
    tip.style.top = (above > 8 ? above : box.bottom + 8) + 'px'
  }
  for (const type of ['pointerover', 'pointermove']) view.addEventListener(type, showTip)
  // Not on 'scroll': the redraw puts the scroll position back, which fires it too.
  for (const type of ['pointerleave', 'wheel', 'touchmove']) {
    view.addEventListener(type, () => { tip.hidden = true }, { passive: true })
  }
  const tipData = (title, r, extra = []) => JSON.stringify([title,
    ...TOKEN_PARTS.map(([part, name]) => [name, r[part].toLocaleString(), part, r.cost[part] ? money(r.cost[part]) : r.unpriced && r[part] ? '?' : '']),
    ['Estimated cost', '', '', costText(r)],
    ...(r.unpriced ? [['No known price', r.unpriced.toLocaleString()]] : []),
    ['Replies', r.replies.toLocaleString()], ...extra])
  // The parts of a bar or column; `side` is the CSS property that carries the value.
  const parts = (r, max, side) => TOKEN_PARTS.filter(([part]) => r.cost[part] / max > 0.002)
    .map(([part]) => h('i', { class: 'tc-fill-' + part, style: `${side}:${r.cost[part] / max * 100}%` }))

  function tokenBars(rows, label) {
    const max = Math.max(0.01, ...rows.map(usd))
    return h('ul', { class: 'tc-bars' }, rows.map(r => h('li', {
      'data-tip': tipData(r.name, r, [['Agent', r.tool], ...(r.at ? [['Last used', ago(r.at)]] : [])]) },
      h('span', { class: 'tc-bar-name' }, label(r)),
      h('span', { class: 'tc-bar' }, parts(r, max, 'width')),
      h('span', { class: 'tc-bar-value' }, used(r) ? costText(r) : '–'))))
  }
  function niceMax(n) {   // a round number whose half, the middle grid line, is round too
    const unit = 10 ** Math.floor(Math.log10(Math.max(n, 0.1)))
    return [1, 2, 3, 4, 5, 6, 8, 10].find(step => step * unit >= n) * unit
  }
  function tokenColumns(days) {
    const max = niceMax(Math.max(...days.map(usd)))
    const every = Math.ceil(days.length / 7)
    return h('div', { class: 'tc-days' + (days.length > 30 ? ' tc-days-dense' : ''), role: 'img',
      'aria-label': `Estimated cost per day, last ${days.length} days; the Table button lists them` },
      [1, 0.5, 0].map(at => h('span', { class: 'tc-grid-line', style: `--at:${at}` }, '$' + +(max * at).toFixed(2))),
      h('div', { class: 'tc-cols' }, days.map((d, i) => h('span', { class: 'tc-col',
        'data-tip': tipData(dayText(d.day, { weekday: 'short', day: 'numeric', month: 'short' }), d, [['Sessions', String(d.sessions)]]) },
        h('span', { class: 'tc-col-stack' }, parts(d, max, 'height')),
        (days.length - 1 - i) % every ? null : h('span', { class: 'tc-col-day' },
          days.length === 7 ? dayText(d.day, { weekday: 'short' }) : dayText(d.day, { day: 'numeric', month: 'short' }))))))
  }
  function tokenRows(head, rows, label) {
    return h('div', { class: 'tc-token-table' }, h('table', {},
      h('thead', {}, h('tr', {}, [head, 'Est. cost', ...TOKEN_PARTS.map(([, name]) => name), 'Replies'].map(t => h('th', {}, t)))),
      h('tbody', {}, rows.map(r => h('tr', {}, h('td', {}, label(r)), h('td', {}, used(r) ? costText(r) : '–'),
        TOKEN_PARTS.map(([part]) => h('td', { title: r[part].toLocaleString() + (r.cost[part] ? ` · ${money(r.cost[part])}` : '') }, tokenCount(r[part]))),
        h('td', {}, tokenCount(r.replies)))))))
  }
  function tokensCard() {
    const t = info.tokens
    if (!t) return card('Tokens', null, pending('tokens'))
    // A new tower has no early days: start at the first one counted, but show a week at least.
    const first = t.days.findIndex(used)
    const days = t.days.slice(Math.max(t.days.length - tokenDays, Math.min(t.days.length - 7, first < 0 ? t.days.length : first)))
    const closed = t.closed[tokenDays] ?? []
    const total = days.reduce((sum, d) => sum + usd(d), 0)
    const liveName = s => goToTab(s.tab, s.window) || s.name
    const list = tokenTable ? tokenRows : (head, rows, label) => tokenBars(rows, label)
    const toggle = (pressed, text, onclick) => h('button', { type: 'button', 'aria-pressed': String(pressed), onclick }, text)
    return h('section', { class: 'tc-card tc-tokens-card' },
      h('div', { class: 'tc-head' }, h('h2', {}, 'Tokens'),
        h('span', { class: 'tc-legend' }, TOKEN_PARTS.map(([part, name]) => h('span', {}, h('i', { class: 'tc-key tc-key-' + part }), name))),
        h('span', { class: 'tc-grow' }),
        button('Table', () => { tokenTable = !tokenTable; draw() }, 'tc-small' + (tokenTable ? ' tc-on' : ''), 'Numbers instead of bars')),
      h('h3', { class: 'tc-subhead' }, 'Live sessions, since each one started'),
      t.live.length ? list('Session', t.live, liveName) : h('p', { class: 'tc-muted' }, 'No session is open in a tab.'),
      h('div', { class: 'tc-head tc-history' }, h('h3', { class: 'tc-subhead' }, 'History'),
        h('span', { class: 'tc-muted' }, `≈ ${money(total)} in ${tokenDays} days`), h('span', { class: 'tc-grow' }),
        h('div', { class: 'tc-seg', role: 'group', 'aria-label': 'Range' }, RANGES.map(n => toggle(n === tokenDays, `${n} days`, () => {
          tokenDays = n
          try { localStorage.setItem('towerTokenDays', String(n)) } catch {}
          draw()
        })))),
      tokenTable ? tokenRows('Day', days.filter(used).reverse(), d => dayText(d.day, { weekday: 'short', day: 'numeric', month: 'short' }))
        : tokenColumns(days),
      h('h3', { class: 'tc-subhead' }, `Biggest closed sessions, last ${tokenDays} days`),
      closed.length ? list('Session', closed, s => s.name) : h('p', { class: 'tc-muted' }, 'None yet.'),
      h('p', { class: 'tc-foot' }, 'Estimated at API list prices so sessions compare; on a subscription this is not what you pay. '
        + 'Subagents included. Point at or tap a bar for the token counts. '
        + (t.unpriced.length ? `No known price, not in the bars: ${t.unpriced.join(', ')}. ` : '')
        + `Counted every ${Math.round(t.every_s / 60)} minutes.`))
  }

  // Claude and Codex plan usage (subscriptions.py): one meter per limit window, amber from 80 %. A bar that is not
  // live (`stale`: its window reset since the reading, or the reading is older than its window) is grey, never warns,
  // and says how old it is: the numbers come only from this tower's own sessions.
  function subscriptionsCard(subs) {
    if (!subs) return null
    const meter = (lim, sub) => {
      const pct = Math.min(100, lim.used_pct)
      const cls = lim.stale ? ' tc-meter-stale' : pct >= 95 ? ' tc-meter-bad' : pct >= 80 ? ' tc-meter-warn' : ''
      const read = sub.updated_at ? 'last read ' + ago(sub.updated_at) : 'not read yet'
      const note = lim.stale === 'reset' ? `reset since · ${read}` : lim.stale ? `not live · ${read}`
        : lim.resets_at ? 'resets ' + when(new Date(lim.resets_at * 1000).toISOString()) : ''
      return h('div', { class: 'tc-meter-row' + (lim.stale ? ' tc-meter-row-stale' : ''),
        title: `${lim.window} window` + (lim.stale ? `\nNot live: read from this tower's last ${sub.name === 'codex' ? 'Codex' : 'Claude'} session. A session there refreshes it.` : '') },
        h('span', { class: 'tc-meter-name' }, lim.name),
        h('span', { class: 'tc-meter' + cls, role: 'meter', 'aria-valuemin': '0', 'aria-valuemax': '100',
          'aria-valuenow': String(Math.round(pct)), 'aria-label': `${lim.name} used` + (lim.stale ? ', not live' : '') },
          h('span', { style: `width:${pct}%` })),
        h('span', { class: 'tc-meter-pct' }, Math.round(lim.used_pct) + '%'),
        h('span', { class: 'tc-muted tc-meter-reset' }, note))
    }
    return card('Subscriptions', null, subs.map(s => {
      const allStale = s.limits.length && s.limits.every(l => l.stale)
      return h('div', { class: 'tc-sub' + (allStale ? ' tc-sub-stale' : '') },
        h('div', { class: 'tc-sub-head' },
          h('b', {}, s.name === 'claude' ? 'Claude' : s.name === 'codex' ? 'Codex' : s.name),
          s.plan ? h('span', { class: 'tc-muted' }, ' ' + s.plan) : null,
          s.updated_at ? h('span', { class: 'tc-age' }, ago(s.updated_at)) : null),
        s.limits.map(l => meter(l, s)),
        s.detail ? h('p', { class: 'tc-muted tc-sub-note' }, s.detail) : null)
    }))
  }

  // ---- Changes: skills and other changes of the last days ------------------------------------------------
  function changesSection() {
    const home = info.home
    if (!home) return h('div', {}, pending('home'))
    const marks = { '+': 'added', '~': 'changed', '×': 'removed', '✚': 'added', '✱': 'changed', '✖': 'removed' }
    const source = text => h('span', { class: 'tc-source tc-source-' + (text === 'seed' ? 'seed' : text === 'tower' ? 'tower' : 'local') }, text)
    return h('div', {},
      card('Skills', `changed in the last ${home.days} days`, (home.skills ?? []).length ? h('table', { class: 'tc-log' },
        h('tbody', {}, home.skills.map(s => h('tr', {},
          h('td', {}, ago(s.ts)), h('td', {}, h('span', { class: 'tc-kind' + (marks[s.mark] === 'added' ? ' tc-kind-started' : marks[s.mark] === 'removed' ? ' tc-kind-failed' : '') }, marks[s.mark] || s.mark)),
          h('td', {}, h('b', {}, s.skill)), h('td', {}, source(s.source)), h('td', { class: 'tc-muted' }, s.subject)))))
        : h('p', { class: 'tc-muted' }, 'none')),
      card('Other changes', 'seed commits, tower updates, memory notes', (home.changes ?? []).length ? h('table', { class: 'tc-log' },
        h('tbody', {}, home.changes.slice(0, 60).map(c => h('tr', {},
          h('td', {}, ago(c.ts)), h('td', {}, h('span', { class: 'tc-kind' }, c.kind)), h('td', {}, source(c.source)),
          h('td', {}, c.text, c.note ? h('span', { class: 'tc-muted' }, ' ' + c.note) : null)))))
        : h('p', { class: 'tc-muted' }, 'none')),
      h('p', { class: 'tc-foot' }, 'seed = the team seed repo (every tower) · tower = agent-tower itself · local = only this machine'))
  }

  // ---- Repos ----------------------------------------------------------------------------------------------
  function reposSection() {
    const home = info.home
    if (!home) return h('div', {}, pending('home'))
    const rows = home.repos ?? []
    return card('Repos', 'main checkouts in the workspace folders', rows.length ? h('table', { class: 'tc-table' },
      h('thead', {}, h('tr', {}, ['Repo', 'Branch', 'State'].map(t => h('th', {}, t)))),
      h('tbody', {}, rows.map(r => h('tr', {},
        h('td', {}, h('b', {}, r.name)), h('td', { 'data-l': 'Branch' }, h('code', {}, r.branch)),
        h('td', { 'data-l': 'State' }, repoState(r))))))
      : h('p', { class: 'tc-muted' }, 'No git checkouts found in the workspace folders.'))
  }

  function repoState(r) {
    const parts = [r.dirty ? h('span', { class: 'tc-warn' }, `${r.dirty} uncommitted`) : null,
      r.ahead ? `↑${r.ahead} to push` : null, r.behind ? `↓${r.behind} to pull` : null].filter(Boolean)
    if (!parts.length) return h('span', { class: 'tc-good' }, 'clean')
    return parts.flatMap((part, i) => i ? [' · ', part] : [part])
  }

  // ---- System: the rows of `agent-tower system`, by section -------------------------------------------------
  function systemSection() {
    const rows = info.system?.rows
    if (!rows) return h('div', {}, pending('system'))
    const sections = []
    for (const row of rows) {
      let last = sections[sections.length - 1]
      if (!last || last.name !== row.section) sections.push(last = { name: row.section, rows: [] })
      last.rows.push(row)
    }
    // newest first in each section; rows without a time keep their order, after the dated ones
    for (const sec of sections) sec.rows.sort((a, b) => (b.updated_at ?? -Infinity) - (a.updated_at ?? -Infinity))
    const now = Date.now() / 1000
    return h('div', {}, sections.map(sec => card(sec.name[0].toUpperCase() + sec.name.slice(1), null,
      h('table', { class: 'tc-rows' }, h('tbody', {}, sec.rows.map(r => h('tr', {},
        h('td', {}, h('span', { class: r.level === 'warn' ? 'tc-bad-text' : r.level === 'ok' ? 'tc-good' : 'tc-muted' },
          r.level === 'warn' ? '!' : r.level === 'ok' ? '✓' : '·')),
        h('td', {}, h('b', {}, r.item)),
        h('td', { class: 'tc-muted' }, r.detail, r.updated_at ? ` · ${ago(r.updated_at)}` : ''))))))))
  }

  // ---- MCP: the Tower's MCP for the user's own chat bot (src/agent_tower/mcp_remote.py) --------------------------
  let mcpShowToken = false
  let mcpClient = 'claude-desktop'
  let mcpBusy = ''
  let mcpCopied = ''
  let mcpPublicDraft = null   // the public address being typed (null: not editing)
  let mcpNodeName = 'tower-mcp'   // the Tailscale node's name for "Make reachable"
  let mcpNodePoll = 0             // a timer while the node's setup runs
  async function mcpAction(body) {
    mcpBusy = body.action === 'mcp-mode' ? body.mode : body.action + (body.value || '')
    draw()
    try {
      const response = await fetch('/tower', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body) })
      const out = await response.json().catch(() => ({}))
      if (!response.ok) infoError.mcp = out.error || 'The Tower did not answer'
    } catch (failure) {
      infoError.mcp = String(failure.message || failure)
    }
    mcpBusy = ''
    await loadInfo('mcp', true)
  }
  function copyText(text, what) {
    navigator.clipboard?.writeText(text).then(() => {
      mcpCopied = what
      draw()
      window.setTimeout(() => { if (mcpCopied === what) { mcpCopied = ''; draw() } }, 1500)
    })
  }
  const MCP_MODES = [
    { id: 'act', label: 'Read + act', title: 'Your chat bot sees the sessions and can write to tabs, answer their questions, stage drafts, open tabs and notify you' },
    { id: 'read', label: 'Read only', title: 'It sees the sessions, what waits on you and the patrols; every action is refused' },
    { id: 'off', label: 'Off', title: 'Every request is refused' },
  ]
  // One way in per client, with this page's address and the token: `add` a link that installs it (an app's own install
  // link, or the Claude Desktop bundle to download and open), `code` what to copy (by hand, or the only way).
  // `shown` is the token as displayed (masked or not); links always carry the real one.
  const b64 = text => btoa(String.fromCharCode(...new TextEncoder().encode(text)))
  function mcpClients(url, shown, token) {
    const at = name => `${url}?client=${encodeURIComponent(name)}`
    const json = value => JSON.stringify(value, null, 2)
    const entry = (name, t) => ({ url: at(name), headers: { Authorization: `Bearer ${t}` } })
    return [
      { id: 'claude-desktop', label: 'Claude Desktop', where: 'Download, then open agent-tower.mcpb: Claude Desktop asks to install it. Nothing else to install (it runs on Claude\'s own Node).',
        add: { label: 'Download for Claude Desktop', href: `/tower?part=mcp-bundle&url=${encodeURIComponent(url)}`, download: 'agent-tower.mcpb' },
        hand: 'Or by hand (Settings → Developer → Edit Config; needs Node.js for npx):',
        code: json({ mcpServers: { tower: { command: 'npx', args: ['-y', 'mcp-remote', at('Claude Desktop'), '--header', 'Authorization:${TOWER_AUTH}'],
          env: { TOWER_AUTH: `Bearer ${shown}` } } } }),
        real: t => json({ mcpServers: { tower: { command: 'npx', args: ['-y', 'mcp-remote', at('Claude Desktop'), '--header', 'Authorization:${TOWER_AUTH}'],
          env: { TOWER_AUTH: `Bearer ${t}` } } } }) },
      { id: 'claude-code', label: 'Claude Code', where: 'Paste in a terminal on that computer:',
        code: `claude mcp add --transport http --scope user tower "${at('Claude Code')}" --header "Authorization: Bearer ${shown}"`,
        real: t => `claude mcp add --transport http --scope user tower "${at('Claude Code')}" --header "Authorization: Bearer ${t}"` },
      { id: 'cursor', label: 'Cursor', where: 'Opens Cursor\'s MCP settings with the tower filled in.',
        add: { label: 'Add to Cursor', href: `cursor://anysphere.cursor-deeplink/mcp/install?name=tower&config=${encodeURIComponent(b64(JSON.stringify(entry('Cursor', token))))}` },
        hand: 'Or by hand, in ~/.cursor/mcp.json:', code: json({ mcpServers: { tower: entry('Cursor', shown) } }),
        real: t => json({ mcpServers: { tower: entry('Cursor', t) } }) },
      { id: 'vscode', label: 'VS Code', where: 'Opens VS Code with the tower to review and install.',
        add: { label: 'Add to VS Code', href: `vscode:mcp/install?${encodeURIComponent(JSON.stringify({ name: 'tower', type: 'http', ...entry('VS Code', token) }))}` },
        hand: 'Or by hand, in .vscode/mcp.json:', code: json({ servers: { tower: { type: 'http', ...entry('VS Code', shown) } } }),
        real: t => json({ servers: { tower: { type: 'http', ...entry('VS Code', t) } } }) },
      { id: 'lmstudio', label: 'LM Studio', where: 'Opens LM Studio (0.3.17 or newer) to add the tower.',
        add: { label: 'Add to LM Studio', href: `lmstudio://add_mcp?name=tower&config=${encodeURIComponent(b64(JSON.stringify(entry('LM Studio', token))))}` },
        hand: 'Or by hand, in mcp.json (Program → Install → Edit mcp.json):', code: json({ mcpServers: { tower: entry('LM Studio', shown) } }),
        real: t => json({ mcpServers: { tower: entry('LM Studio', t) } }) },
      { id: 'goose', label: 'Goose', where: 'Opens Goose\'s extension settings with the tower filled in, to review and save.',
        add: { label: 'Add to Goose', href: `goose://extension?url=${encodeURIComponent(at('Goose'))}&type=streamable_http&id=tower&name=Agent%20Tower&description=${encodeURIComponent('Your Agent Tower')}&timeout=300&header=${encodeURIComponent(`Authorization=Bearer ${token}`)}` } },
      { id: 'codex', label: 'Codex', where: 'Add to ~/.codex/config.toml (the ChatGPT desktop app reads it too):',
        code: `[mcp_servers.tower]\nurl = "${at('Codex')}"\nhttp_headers = { "Authorization" = "Bearer ${shown}" }`,
        real: t => `[mcp_servers.tower]\nurl = "${at('Codex')}"\nhttp_headers = { "Authorization" = "Bearer ${t}" }` },
      { id: 'gemini', label: 'Gemini CLI', where: 'Paste in a terminal on that computer:',
        code: `gemini mcp add --scope user -t http -H "Authorization: Bearer ${shown}" tower "${at('Gemini CLI')}"`,
        real: t => `gemini mcp add --scope user -t http -H "Authorization: Bearer ${t}" tower "${at('Gemini CLI')}"` },
      { id: 'other', label: 'Any other', where: 'Any MCP client that speaks Streamable HTTP. Name it with ?client= so the log below shows it; one that starts only local commands goes through mcp-remote, as by hand for Claude Desktop.',
        code: `URL     ${at('my bot')}\nHeader  Authorization: Bearer ${shown}`, real: t => `URL     ${at('my bot')}\nHeader  Authorization: Bearer ${t}` },
    ]
  }
  function mcpSection() {
    const st = info.mcp
    if (!st) return h('div', {}, pending('mcp'))
    // One address: the public one once there is one (it reaches every client), else this page's own.
    const url = st.connector_url || (location.origin + (st.path || '/mcp'))
    const masked = st.token.slice(0, 8) + '•'.repeat(12)
    const shown = mcpShowToken ? st.token : masked
    const clients = mcpClients(url, shown, st.token)
    const client = clients.find(c => c.id === mcpClient) || clients[0]
    const copied = what => mcpCopied === what ? ' ✓' : ''
    const status = st.mode === 'off' ? h('span', { class: 'tc-muted' }, 'off: every request is refused')
      : st.running ? h('span', { class: 'tc-good' }, '● listening', h('span', { class: 'tc-muted' }, st.mode === 'read' ? ' · read only' : ' · read + act'))
      : h('span', { class: 'tc-bad-text' }, '● not running', h('span', { class: 'tc-muted' },
        ' · the tower tab (home pane) serves it: restart that tab, or update the tower'))
    const endpoint = card('Your chat bot', null,
      h('p', { class: 'tc-muted tc-mcp-lead' }, 'Use the tower from Claude Desktop or any other MCP client: it sees your sessions, ',
        'what waits on you and the patrols, and can write to a tab for you. What it writes arrives marked as from your chat bot, ',
        'not from you, so no agent takes it as your yes. It never closes or approves anything.'),
      h('dl', { class: 'tc-dl' },
        h('dt', {}, 'Status'), h('dd', {}, status),
        h('dt', {}, 'Allow'), h('dd', {}, h('div', { class: 'tc-seg' }, MCP_MODES.map(m => h('button', {
          type: 'button', 'aria-pressed': String(st.mode === m.id), title: m.title, disabled: Boolean(mcpBusy),
          onclick: () => st.mode !== m.id && mcpAction({ action: 'mcp-mode', mode: m.id }) }, mcpBusy === m.id ? '…' : m.label)))),
        h('dt', {}, 'Address'), h('dd', {}, h('code', { class: 'tc-mcp-value' }, url), ' ',
          button('Copy' + copied('url'), () => copyText(url, 'url'), 'tc-small')),
        h('dt', {}, 'Token'), h('dd', {}, h('code', { class: 'tc-mcp-value' }, shown), ' ',
          button(mcpShowToken ? 'Hide' : 'Show', () => { mcpShowToken = !mcpShowToken; draw() }, 'tc-small'), ' ',
          button('Copy' + copied('token'), () => copyText(st.token, 'token'), 'tc-small'), ' ',
          button(mcpBusy === 'mcp-rotate' ? 'Making…' : 'New token', mcpBusy ? null : () => {
            if (window.confirm('Make a new token? Every chat bot with the old one is refused until you give it the new one.'))
              mcpAction({ action: 'mcp-rotate' })
          }, 'tc-small', 'Every client with the old token is refused from now on'),
          st.token_at ? h('div', { class: 'tc-muted tc-sub-line' }, `made ${ago(st.token_at)} · it is the sign-in for this address: keep it like a password`) : null)),
      infoError.mcp ? h('p', { class: 'tc-form-error' }, infoError.mcp) : null)
    const connect = card('Connect a client', null,
      h('div', { class: 'tc-seg tc-mcp-clients' }, clients.map(c => h('button', {
        type: 'button', 'aria-pressed': String(c.id === client.id), onclick: () => { mcpClient = c.id; draw() } }, c.label))),
      h('p', { class: 'tc-muted tc-mcp-where' }, client.where),
      client.add ? h('a', { class: 'tc-btn tc-mcp-add', href: client.add.href, download: client.add.download,
        onclick: () => window.setTimeout(() => loadInfo('mcp', true), 4000) }, client.add.label) : null,
      client.code && client.hand ? h('p', { class: 'tc-muted tc-mcp-where' }, client.hand) : null,
      client.code ? h('pre', { class: 'tc-mcp-code' }, client.code) : null,
      client.code ? h('div', {}, button('Copy' + copied('config'), () => copyText(client.real(st.token), 'config'), 'tc-small'),
        mcpShowToken ? null : h('span', { class: 'tc-muted' }, ' · copies it with the token')) : null,
      h('p', { class: 'tc-muted tc-sub-line' }, st.connector_url
        ? 'This is the tower\'s public address: it works from any computer, with the token.'
        : 'The computer needs to reach this page\'s address (the same network or tailnet you open it from).'))
    const kinds = [['read', 'Read'], ['act', 'Act']]
    const tools = card('Tools', st.mode === 'read' ? 'read only: the act tools refuse' : null,
      kinds.map(([kind, label]) => h('div', { class: 'tc-mcp-tools' + (kind === 'act' && st.mode !== 'act' ? ' tc-mcp-refused' : '') },
        h('span', { class: 'tc-muted' }, label + ': '),
        (st.tools || []).filter(t => t.kind === kind).map(t => h('code', { class: 'tc-mcp-tool' }, t.name)))))
    const rows = st.calls || []
    const log = card('Recent calls', rows.length ? `${rows.length} newest` : null,
      rows.length ? h('table', { class: 'tc-rows tc-mcp-calls' }, h('tbody', {}, rows.map(c => h('tr', {},
        h('td', { class: 'tc-age', title: new Date(c.at * 1000).toLocaleString() }, ago(c.at)),
        h('td', {}, c.client),
        h('td', {}, h('code', { class: 'tc-mcp-tool' + (c.kind === 'act' ? ' tc-mcp-act' : '') }, c.tool)),
        h('td', { class: 'tc-muted tc-mcp-args', title: c.args }, c.args === '{}' ? '' : c.args),
        h('td', { class: 'tc-mcp-args', title: c.error || '' }, c.ok ? h('span', { class: 'tc-good' }, '✓') : h('span', { class: 'tc-bad-text' }, '✗ ', c.error || 'failed')),
        h('td', { class: 'tc-age' }, `${c.ms} ms`)))))
        : h('p', { class: 'tc-muted' }, 'No calls yet. Connect a client, then ask it what your sessions are doing.'))
    return h('div', {}, h('div', { class: 'tc-grid' }, h('div', { class: 'tc-stack' }, endpoint, tools),
      h('div', { class: 'tc-stack' }, connect, mcpPhone(st))), log)
  }

  // Claude's connectors (claude.ai, and the Claude app on the phone): a sign-in waits for the user's yes here.
  function mcpApprovals(st) {
    if (!st.pending?.length) return null
    return h('div', { class: 'tc-mcp-approve' }, h('h3', { class: 'tc-subhead' }, 'Approve a connection'),
      h('p', { class: 'tc-muted' }, 'Approve only if this is you connecting now and the code matches the one on your screen.'),
      st.pending.map(r => h('div', { class: 'tc-mcp-ask' },
        h('div', {}, h('b', {}, r.client), h('span', { class: 'tc-muted' }, ` wants to use your tower · ${ago(r.created)}`)),
        h('code', { class: 'tc-mcp-code-big' }, r.code),
        h('div', { class: 'tc-mcp-ask-buttons' },
          button(mcpBusy === 'mcp-approve' + r.id ? 'Approving…' : 'Approve', mcpBusy ? null : () => mcpAction({ action: 'mcp-approve', value: r.id }), 'tc-mcp-yes'),
          button('Deny', mcpBusy ? null : () => mcpAction({ action: 'mcp-deny', value: r.id }))))))
  }
  function mcpPhone(st) {
    const editing = mcpPublicDraft !== null || !st.public_url
    const address = editing
      ? h('div', { class: 'tc-mcp-public' },
        h('input', { type: 'url', class: 'tc-mcp-input', 'data-field': 'mcp-public', placeholder: 'https://tower-mcp.<tailnet>.ts.net',
          value: mcpPublicDraft ?? st.public_url ?? '', oninput: e => { mcpPublicDraft = e.target.value } }),
        button(mcpBusy.startsWith('mcp-public') ? 'Saving…' : 'Save', mcpBusy ? null : async () => {
          const value = (mcpPublicDraft ?? '').trim()
          await mcpAction({ action: 'mcp-public', value })
          if (!infoError.mcp) mcpPublicDraft = null
          draw()
        }, 'tc-small'),
        st.public_url ? button('Cancel', () => { mcpPublicDraft = null; draw() }, 'tc-small') : null)
      : h('div', {}, h('code', { class: 'tc-mcp-value' }, st.connector_url), ' ',
        button('Copy' + (mcpCopied === 'connector' ? ' ✓' : ''), () => copyText(st.connector_url, 'connector'), 'tc-small'), ' ',
        button('Change', () => { mcpPublicDraft = st.public_url; draw() }, 'tc-small'))
    const grants = st.grants || []
    const node = st.node
    // The node's setup (agent-tower mcp-remote node setup) runs in the background: follow it every few seconds.
    if (node?.running && !mcpNodePoll) mcpNodePoll = window.setTimeout(() => { mcpNodePoll = 0; loadInfo('mcp', true) }, 3000)
    const qr = (svg, alt) => svg ? h('img', { class: 'tc-mcp-qr', alt, src: 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg) }) : null
    const nodeBox = node?.running
      ? h('div', { class: 'tc-mcp-node' },
        h('p', {}, node.login_url ? 'Sign in to Tailscale: scan this with your phone (or open the link) and approve the node. The setup goes on by itself.'
          : 'Making the tower reachable…'),
        node.login_url ? h('div', { class: 'tc-mcp-addclaude' }, qr(node.login_qr, 'QR code: Tailscale sign-in'),
          h('a', { class: 'tc-btn tc-mcp-add', href: node.login_url, target: '_blank', rel: 'noopener' }, 'Sign in to Tailscale')) : null,
        h('pre', { class: 'tc-mcp-code' }, (node.lines || []).join('\n')))
      : !st.public_url ? h('div', { class: 'tc-mcp-node' },
        h('p', { class: 'tc-muted' }, 'One button makes this tower reachable for Claude: its own Tailscale node, which publishes only the MCP ',
          'and its sign-in (never the tower\'s page). You approve the node once in Tailscale.'),
        h('div', { class: 'tc-mcp-public' },
          h('input', { type: 'text', class: 'tc-mcp-input', 'data-field': 'mcp-node', value: mcpNodeName, title: 'The node\'s name: https://NAME.<tailnet>.ts.net',
            oninput: e => { mcpNodeName = e.target.value } }),
          button(mcpBusy.startsWith('mcp-node') ? 'Starting…' : 'Make reachable', mcpBusy ? null
            : () => mcpAction({ action: 'mcp-node', value: (mcpNodeName || 'tower-mcp').trim().toLowerCase() }), 'tc-small')),
        node && !node.done && node.lines?.length ? h('pre', { class: 'tc-mcp-code' }, node.lines.join('\n')) : null,
        h('p', { class: 'tc-muted tc-sub-line' }, 'Or, if the tower already has a public address, enter it below.'))
      : null
    return card('Claude app and claude.ai', null,
      h('p', { class: 'tc-muted tc-mcp-lead' }, 'Claude\'s connectors, and so the Claude app on your phone, reach the tower from Anthropic\'s cloud: ',
        'they need a public https address on port 443, and sign in with OAuth. Your Tailscale login is the sign-in: ',
        'nobody else gets past it.'),
      nodeBox,
      h('dl', { class: 'tc-dl' }, h('dt', {}, st.public_url ? 'Connector URL' : 'Public address'), h('dd', {}, address,
        st.public_url ? null : h('div', { class: 'tc-muted tc-sub-line' }, 'The address that reaches this tower\'s /mcp from the internet (Tailscale Funnel). Only /mcp and its sign-in answer there.'))),
      st.add_link ? h('div', { class: 'tc-mcp-addclaude' },
        st.add_qr ? h('img', { class: 'tc-mcp-qr', alt: 'QR code: add this tower to Claude',
          src: 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(st.add_qr) }) : null,
        h('div', {},
          h('a', { class: 'tc-btn tc-mcp-add', href: st.add_link, target: '_blank', rel: 'noopener' }, 'Add to Claude'),
          h('ol', { class: 'tc-mcp-steps' },
            h('li', {}, 'Scan the code with your phone\'s camera, or press Add to Claude here. Claude opens with the tower filled in (rename it if you like): Add.'),
            h('li', {}, 'Press Connect. With Tailscale on, the tower asks "Allow?" right there: tap Allow.',
              ' Without Tailscale it shows a code instead: it appears here with an Approve button.'),
            h('li', {}, 'Done: the tower is in Claude on the web, on the desktop and in the phone app.')))) : null,
      mcpApprovals(st),
      h('h3', { class: 'tc-subhead' }, 'Connected'),
      grants.length ? h('table', { class: 'tc-rows' }, h('tbody', {}, grants.map(g => h('tr', {},
        h('td', {}, h('b', {}, g.client)),
        h('td', { class: 'tc-muted tc-mcp-grant' }, `approved ${ago(g.approved)}`, g.by ? ` by ${g.by}` : '',
          g.seen ? ` · last used ${ago(g.seen)}` : ' · waiting for Claude (it can take a minute)'),
        h('td', {}, button(mcpBusy === 'mcp-revoke' + g.id ? 'Revoking…' : 'Revoke', mcpBusy ? null : () => {
          if (window.confirm(`Revoke ${g.client}? It has to sign in and be approved again.`)) mcpAction({ action: 'mcp-revoke', value: g.id })
        }, 'tc-small'))))))
        : h('p', { class: 'tc-muted' }, 'Nothing connected through OAuth yet.'))
  }

  // ---- Cron: what needs you, one line per job (latest status first), the run log in one line --------------------
  let expanded = new Set()   // jobs whose row is open: prompt, notes, model, runs grouped
  let shownGroups = new Set() // run groups shown run by run ("job|first")
  let menuOpen = null        // the job whose ⋯ menu is open
  let logOpen = false
  let logAll = false
  const STATUS_WORDS = { ok: 'ok', warn: 'warn', fail: 'fail', failed: 'failed', none: 'no report' }
  // A time as short as it can be: "21:50" today, "tomorrow 07:00", "Mon 21:50", "3 Dec 21:50".
  const short = at => when(at).replace(/^today /, '')
  const clock = at => new Date(at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const stop = fn => event => { event.stopPropagation(); fn(event) }
  // Goes to the session's tab while it is open, else brings it back in a new tab.
  // With a job, a reopened session opens as one of the job's tabs: "⏰ <job>", in the cron group.
  // An OpenCode session (ses_…) reopens in OpenCode, on its web page; any other id is Claude's.
  const sessionTool = id => String(id).startsWith('ses_') ? 'opencode' : 'claude'
  const sessionLink = (id, text, job) => h('button', { type: 'button', class: 'tc-link',
    title: 'Goes to its tab, or opens the session again in a new tab', onclick: stop(() => resumeSession({ tool: sessionTool(id), id, cron: job?.name })) }, text)
  // A run's tab: in your bar once you opened it, else still in the hidden patrol session, brought over on click.
  const openTabOf = job => job.window && (bar.querySelector(`button[data-window="${job.window}"]`)
    || { click: () => document.dispatchEvent(new CustomEvent('phone-tabs:bring', { detail: { window: job.window } })) })
  const goLink = (target, text) => h('button', { type: 'button', class: 'tc-link', onclick: stop(() => { leave(); target.click() }) }, text)
  // The job's latest outcome: running, paused, else its newest run (group), else its last report.
  function latest(job) {
    const group = job.run_groups?.[0]
    const base = group ? { status: group.status, at: group.last, message: group.message }
      : job.report ? { status: job.report.status, at: job.report.at, message: job.report.message }
      : { status: '', at: 0, message: job.last_run ? job.result || '' : 'not run yet' }
    if (job.working) return { ...base, dot: 'running', word: 'running since ' + short(job.last_run * 1000), message: job.working }
    if (job.queued) return { ...base, dot: 'running', word: 'queued' }
    if (job.paused) return { ...base, dot: 'paused', word: 'paused' }
    return { ...base, dot: base.status || 'none', word: base.status ? `${STATUS_WORDS[base.status] || base.status} · ${short(base.at * 1000)}` : '' }
  }

  // Waiting on you: runs that reported warn or fail, actions to choose, cron tabs that wait for input, and the digest
  // focusons that are the user's move (job.focusons: open, working, done for an hour). Each row has 🔕: a muted one (or patrol) folds into a line
  // at the bottom until its time is up, or until it changes; the server keeps the mutes (cron mute).
  let muteMenu = null    // the row whose 🔕 menu is open: "job\tkey" (key "" = the whole job)
  let showMuted = false
  const MUTE_CHOICES = [['10 min', { minutes: 10 }], ['1 h', { minutes: 60 }], ['1 day', { minutes: 1440 }],
    ['Until it changes', { change: true }]]
  const muteWords = m => m.until ? 'until ' + short(m.until * 1000) : 'until it changes'
  function muteControl(job, key) {
    const id = job.name + '\t' + (key || '')
    const open = muteMenu === id
    const what = key ? 'this row' : 'the whole job (its rows, alerts and pushes)'
    return h('span', { class: 'tc-menu tc-mute' },
      h('button', { type: 'button', class: 'tc-menu-btn tc-mute-btn', 'aria-haspopup': 'menu', 'aria-expanded': String(open),
        title: 'Mute ' + what, 'aria-label': 'Mute ' + what, onclick: stop(() => { muteMenu = open ? null : id; menuOpen = null; draw() }) }, '🔕'),
      open ? h('span', { class: 'tc-menu-list', role: 'menu' }, h('span', { class: 'tc-menu-title' }, key ? 'Mute this row' : 'Mute ' + job.name),
        MUTE_CHOICES.map(([label, how]) => h('button', { type: 'button', role: 'menuitem',
          onclick: stop(() => { muteMenu = null; setMute(job.name, key, how) }) }, label))) : null)
  }
  const setMute = (name, key, how) => act('mute', name, { job: { key: key || null, ...how } })
  // A choice's state: a spinner while its run carries it out, then ✓ with the run's answer and its link (report url).
  const RUNNING = ['pending', 'typing', 'sent', 'queued', 'handed']
  // Running until a result, a later report of the job (a choice from before results), or an hour.
  const choiceRunning = d => d && !d.result && RUNNING.includes(d.status) && Date.now() / 1000 - d.at < 3600
    && !((data?.jobs ?? []).find(j => (j.decisions ?? []).includes(d))?.report?.at > d.at)
  const choiceMark = (job, d) => choiceRunning(d) ? h('span', { class: 'tc-spin', 'aria-label': 'running' })
    : h('span', { class: 'tc-act-check', 'aria-hidden': 'true' }, '✓')
  function choiceOutcome(job, d) {
    if (!d) return null
    if (choiceRunning(d)) {
      const target = openTabOf(job)
      return h('span', { class: 'tc-muted' }, ' · ' + (DECISION_WORDS[d.status] || 'running…'),
        target ? [' · ', goLink(target, 'watch in its tab')] : null)
    }
    const r = d.result
    if (!r) return h('span', { class: 'tc-muted' }, ' · ' + (DECISION_WORDS[d.status] || d.status))
    return h('span', { class: 'tc-choice-result' }, ' · done ' + clock(r.at * 1000) + (r.message ? ': ' : ''),
      r.message ? h('span', { title: r.message }, r.message) : null,
      r.url ? [' · ', extLink(r.url, openWord(d))]
        : d.yields ? h('span', { class: 'tc-muted' }, ` · no link to the ${d.yields} reported`) : null,
      !r.url && d.url && d.kind !== 'link' ? [' · ', extLink(d.url, sourceWord(d))] : null)
  }
  const openWord = d => 'Open ' + (d?.yields ? d.yields + ' ' : '') + '↗'
  const sourceWord = a => 'Open ' + (a?.source ? a.source + ' ' : '') + '↗'
  const extLink = (url, text) => h('a', { href: url, target: '_blank', rel: 'noopener', class: 'tc-link tc-ext',
    onclick: event => event.stopPropagation() }, text)
  // The buttons of the actions that answer a waiting item (item.actions, matched by the Tower): up to two on the row,
  // the rest in a ⋯ menu; a chosen one shows as ✓. The label drops the item's name, which the row already shows.
  // A choice on an action: the newest decision on that item with its label (a chosen action the run offers again
  // keeps its decision, under a new id).
  const focusonOf = d => d.focuson ?? d.item ?? ''
  const decisionOf = (job, item, a) => (job.decisions ?? []).find(d => focusonOf(d) === (item?.id ?? '') && d.label === a.label
    && d.kind !== 'nudge')
  const escapeRe = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const nameOf = item => item?.what ? item.what.split(':')[0].replace(/^(Reply to|Send your reply to|Answer)\s+/i, '').trim() : ''
  function shortLabel(label, key) {
    if (!key) return label
    const name = escapeRe(key)
    const out = label.replace(new RegExp(`\\s*\\(${name}\\)`, 'i'), '').replace(new RegExp(`\\s+(to|with|for|on)\\s+${name}(?!\\w)`, 'i'), '')
      .replace(new RegExp(`(^|\\s)${name}(?!\\w)`, 'i'), '$1').replace(/\s{2,}/g, ' ').trim()
    return out || label
  }
  function rowActions(job, item, { links = true } = {}) {
    const all = item.actions ?? []
    // Every open focuson can be closed by the user: "✓ Done" (they handled it themselves), whatever the patrol offers.
    const resolve = item.state === 'open' && item.id ? h('button', { type: 'button', class: 'tc-btn tc-small tc-row-act tc-act-resolve',
      title: 'Done: you handled it yourself. It comes back only if something new happens.',
      onclick: stop(() => choose(job, item, { id: 'resolve', label: 'Done', kind: 'resolve' }, { confirm: true })) }, '✓ Done') : null
    if (!all.length && !item.url) return resolve
    const c = choosing[job.name] ?? {}
    const open = all.filter(a => a.state === 'open' && !a.draft)   // a draft is staged from its block (draftBlocks)
    const done = all.filter(a => a.state === 'chosen')
    const id = job.name + '\t' + item.id
    const btn = a => h('button', { type: 'button', class: 'tc-btn tc-small tc-row-act' + (a.primary ? ' tc-primary' : '') + (a.kind === 'drop' ? ' tc-act-dismiss' : ''),
      disabled: Boolean(c.busy), title: a.label + (a.instruction ? '\nAn agent does: ' + a.instruction : a.url ? '\n' + a.url : '\nMarks it handled'),
      onclick: stop(async () => { await choose(job, item, a); if ((choosing[job.name] ?? {}).stale) showJob(job.name) }) },
      shortLabel(a.label, nameOf(item)) + (a.kind === 'link' ? ' ↗' : ''))
    const more = open.slice(2)
    // Where the item lives: its url (the Slack thread, the PR), else an action's that is not itself a link button.
    const source = item.url ? item : all.find(a => a.url && a.kind !== 'link')
    // What the first button will do, so "Draft a reply" says which reply: the instruction's gist, one line.
    const gist = open[0]?.instruction ? open[0].instruction.replace(/^.*?\bGist:\s*/i, '').split(/(?<=\.)\s/)[0] : ''
    if (!open.length && !done.length && (!source || !links)) return resolve
    return h('span', { class: 'tc-row-acts' },
      links && source ? extLink(source.url, sourceWord(source)) : null,
      done.map(a => {
        const d = decisionOf(job, item, a)
        const r = d?.result
        return h('span', { class: 'tc-row-done', title: 'You chose ' + a.label + (r?.message ? '\n' + r.message : choiceRunning(d) ? '\nRunning in its tab' : '') },
          choiceMark(job, d), ' ' + shortLabel(a.label, nameOf(item)) + (choiceRunning(d) ? ' …' : ''),
          r?.url ? [' · ', extLink(r.url, openWord(d))] : null)
      }),
      open.slice(0, 2).map(btn), resolve,
      more.length ? h('span', { class: 'tc-menu' },
        h('button', { type: 'button', class: 'tc-menu-btn', 'aria-haspopup': 'menu', 'aria-expanded': String(menuOpen === id),
          'aria-label': 'More actions', onclick: stop(() => { menuOpen = menuOpen === id ? null : id; muteMenu = null; draw() }) }, '⋯'),
        menuOpen === id ? h('span', { class: 'tc-menu-list', role: 'menu' }, more.map(a => h('button', { type: 'button', role: 'menuitem',
          onclick: stop(() => { menuOpen = null; choose(job, item, a) }) }, shortLabel(a.label, nameOf(item))))) : null) : null,
      gist ? h('span', { class: 'tc-row-gist', title: open[0].instruction }, '→ ' + gist) : null)
  }
  // A draft written by the run (an action's `draft`): the text itself, to read, edit or have rewritten before it is
  // staged. "Stage" chooses the action with the text as shown; a nudge ("Shorter", "Say no", own words) asks the run
  // for a new version (cron nudge), which replaces the text when it comes (cron redraft). Nothing is sent to anyone.
  const NUDGE_CHIPS = [['shorter', 'Shorter'], ['warmer', 'Warmer'], ['direct', 'More direct'], ['no', 'Say no'],
    ['angle', 'Other angle']]
  const nudgeOf = (job, item, a) => (job.decisions ?? []).find(d => d.kind === 'nudge' && focusonOf(d) === item.id && d.action === a.id)
  function draftBlocks(job, item, place) {
    return (item.actions ?? []).filter(a => a.draft && a.state === 'open').map(a => draftBlock(job, item, a, place))
  }
  function draftBlock(job, item, a, place) {
    const key = job.name + '\t' + item.id + '\t' + a.id
    const d = drafting[key] ?? {}
    const field = `dr-${place}-${key}`
    const text = d.text ?? a.draft
    const edited = d.text !== undefined && d.text !== a.draft
    const nudged = nudgeOf(job, item, a)
    const rewriting = nudged && choiceRunning(nudged) && !nudged.result
    const busy = Boolean(d.busy || (choosing[job.name] ?? {}).busy) || rewriting
    const set = fields => { Object.assign(drafting[key] ??= {}, fields); draw() }
    const body = d.editing
      ? h('textarea', { class: 'tc-draft-edit', 'data-field': field, value: text, rows: Math.min(12, text.split('\n').length + 1),
        'aria-label': 'Edit the draft', oninput: event => { (drafting[key] ??= {}).text = event.target.value } })
      : h('div', { class: 'tc-draft-text' + (rewriting ? ' tc-draft-old' : '') }, text)
    const chips = h('span', { class: 'tc-draft-chips' }, h('span', { class: 'tc-muted tc-chips-label' }, 'Rewrite:'), NUDGE_CHIPS.map(([k, label]) => h('button', { type: 'button',
      class: 'tc-chip', disabled: busy, title: 'Ask the run for a new version: ' + label.toLowerCase(),
      onclick: stop(() => sendNudge(job, item, a, k)) }, label)),
      h('button', { type: 'button', class: 'tc-chip', disabled: busy, 'aria-expanded': String(Boolean(d.other)),
        onclick: stop(() => { set({ other: !d.other }); view.querySelector(`[data-field="${CSS.escape(field + '-ask')}"]`)?.focus() }) }, 'Other…'))
    const ask = d.other ? h('form', { class: 'tc-draft-ask', onsubmit: event => { event.preventDefault()
      const words = (drafting[key]?.ask || '').trim(); if (words) sendNudge(job, item, a, words) } },
      h('input', { 'data-field': field + '-ask', value: d.ask || '', placeholder: 'How should it change? e.g. "mention Friday"',
        autocomplete: 'off', oninput: event => { (drafting[key] ??= {}).ask = event.target.value } }),
      h('button', { type: 'submit', class: 'tc-btn tc-small', disabled: busy }, 'Rewrite')) : null
    return h('div', { class: 'tc-draft', onclick: event => event.stopPropagation() },
      h('div', { class: 'tc-draft-head' }, h('span', { class: 'tc-draft-title' }, '✏️ Proposed reply' + (nameOf(item) ? ' to ' + nameOf(item) : '')),
        h('span', { class: 'tc-muted' }, ' · written by the patrol, nothing is sent'),
        edited ? h('span', { class: 'tc-muted' }, ' · edited') : null,
        a.drafts?.length ? h('span', { class: 'tc-muted', title: 'Earlier versions:\n\n' + a.drafts.join('\n\n—\n\n') }, ` · v${a.drafts.length + 1}`) : null,
        rewriting ? h('span', { class: 'tc-muted' }, ' · ', h('span', { class: 'tc-spin', 'aria-label': 'rewriting' }), ' rewriting: ' + nudged.text + '…') : null,
        nudged?.result && !rewriting && !edited && a.drafted_at >= nudged.result.at - 1 ? h('span', { class: 'tc-muted' }, ' · rewritten: ' + nudged.text) : null),
      body,
      h('div', { class: 'tc-draft-bar' },
        h('button', { type: 'button', class: 'tc-btn tc-small tc-primary', disabled: busy || !text.trim(),
          title: 'Stage this text as a Slack draft (never sent): ' + (a.instruction || ''),
          onclick: stop(async () => { await choose(job, item, a, { draft: text }); if ((choosing[job.name] ?? {}).stale) showJob(job.name) }) },
          'Put in Slack as draft'),
        d.editing ? button('Done', stop(() => set({ editing: false })), 'tc-small')
          : button('Edit text', stop(() => { set({ editing: true }); view.querySelector(`[data-field="${CSS.escape(field)}"]`)?.focus() }), 'tc-small'),
        edited ? button('Undo edit', stop(() => set({ text: undefined, editing: false })), 'tc-small') : null,
        chips),
      ask, d.note ? h('p', { class: 'tc-muted tc-act-note' }, d.note) : null)
  }
  async function sendNudge(job, item, a, how) {
    const key = job.name + '\t' + item.id + '\t' + a.id
    const d = drafting[key] ??= {}
    if (d.busy) return
    Object.assign(d, { busy: true, note: '' })
    draw()
    try {
      const result = await call({ action: 'nudge', name: job.name, job: { focuson: item.id, action: a.id, text: how } })
      data = result
      loadError = ''
      const choice = result.choice || {}
      if (choice.ok) Object.assign(d, { other: false, ask: '', text: undefined, editing: false })
      else d.note = choice.text || 'Not sent.'
    } catch (failure) {
      d.note = String(failure.message || failure)
    }
    d.busy = false
    markLogo()
    draw()
  }
  function waitingCount() { return needsYouSection(true) }   // one number for every badge: the rows of "Waiting on you"
  function needsYouSection(countOnly = false) {
    const jobs = data?.jobs ?? []
    const rows = []
    const muted = []
    const cards = []
    let doneToday = 0
    let counted = 0   // the badges count the open focusons, not muted
    const row = (job, key, mutedBy, dot, word, msg, link, below, counts = true) => {
      const li = h('li', { class: 'tc-need' + (mutedBy ? ' tc-need-muted' : '') + (below?.length ? ' tc-need-drafts' : '') }, h('span', { class: 'tc-dot tc-dot-' + dot, 'aria-hidden': 'true' }),
        h('b', {}, job?.name ?? word.name), h('span', { class: 'tc-need-word tc-report-' + (dot === 'failed' ? 'fail' : dot) }, word.text ?? word),
        h('span', { class: 'tc-need-msg', title: msg }, msg), link,
        !job ? null : mutedBy ? h('span', { class: 'tc-need-until' }, '🔕 ' + muteWords(mutedBy),
          button('Unmute', stop(() => setMute(job.name, mutedBy.job ? null : key, { minutes: 0 })), 'tc-small'))
          : key && word !== 'open' && word !== 'new' ? null : muteControl(job, key),
        below?.filter(Boolean).length ? h('div', { class: 'tc-need-below' }, below) : null)
      ;(mutedBy ? muted : rows).push(li)
      if (!mutedBy && counts) counted++
    }
    for (const job of jobs) {
      const now = latest(job)
      const jobMute = job.muted ? { ...job.muted, job: true } : null
      // Focusons only: what a patrol raised for the user. Its health (warn, fail), its own actions and its tab are on
      // its line in Patrols.
      const shown = (job.focusons ?? []).filter(f => f.state === 'open' || f.state === 'muted')
      // Muted ones fold into a compact list; the rest are cards (open, working, done for a moment after it lands).
      for (const f of shown.filter(f => jobMute || f.state === 'muted')) {
        row(job, f.id, jobMute || { ...f.muted }, 'warn', f.new ? 'new' : 'open', f.what,
          [rowActions(job, f), h('button', { type: 'button', class: 'tc-link', onclick: () => showJob(job.name) }, 'show')])
      }
      if (jobMute) continue
      for (const f of shown.filter(f => f.state === 'open')) { cards.push([job, f]); counted++ }
      for (const f of job.focusons ?? []) {
        // Working for a click: a card with its spinner. In a work session: off the board, under its patrol.
        if (f.state === 'working' && f.working_by !== 'session') cards.push([job, f])
      }
    }
    if (countOnly) return counted
    // Always on top, so it is clear at a glance whether anything waits; empty, it is one quiet line.
    cards.sort(([, a], [, b]) => cardRank(a) - cardRank(b))
    const foot = muted.length ? h('div', { class: 'tc-muted-foot' },
      muted.length ? h('button', { type: 'button', class: 'tc-link', 'aria-expanded': String(showMuted),
        onclick: () => { showMuted = !showMuted; draw() } }, `🔕 ${muted.length} muted · ${showMuted ? 'hide' : 'show'}`) : null,
      showMuted ? h('ul', { class: 'tc-need-list' }, muted) : null) : null
    return h('section', { class: 'tc-needs' + (cards.length ? '' : ' tc-needs-none') },
      h('div', { class: 'tc-head' }, h('h2', {}, 'Waiting on you'),
        counted ? h('span', { class: 'tc-badge' }, String(counted)) : null,
        h('span', { class: 'tc-muted' }, cards.length ? 'what your patrols raised for you'
          : muted.length ? 'nothing else waits on you' : 'nothing waits on you')),
      cards.length ? h('div', { class: 'tc-cards' }, cards.map(([job, f]) => focusonCard(job, f))) : null, foot)
  }

  // ---- focuson cards --------------------------------------------------------------------------------------------
  // One card per focuson: header (patrol · subject · age · NEW · deadline), what (big), why (one muted line), body
  // (the draft, when there is one), action bar (the patrol's actions, ✓ Done, 🔕, ⋯), footer (its links).
  // Working: the bar says what runs; done: green with its evidence, for DONE_CARD_S, then it folds under its patrol.
  const DONE_CARD_S = 10
  const landed = new Set()
  function landing(f) {   // redraw once its moment is over, so it folds away
    if (landed.has(f.id + f.done_at)) return
    landed.add(f.id + f.done_at)
    window.setTimeout(draw, (DONE_CARD_S - (Date.now() / 1000 - f.done_at)) * 1000 + 200)
  }
  // Deadline first, then new, then oldest; working and done after what is the user's move.
  const cardRank = f => (f.state === 'open' ? 0 : 3e12) + (f.by ? f.by : 1e12 + (f.new ? 0 : 1e11) + (f.raised_at ?? 0))
  // "Work on it": a session of its own (cron worksession). While it runs the focuson is working, and its tab is a click
  // away; closing the tab without a report puts it back on the board.
  const sessionOf = (job, f) => [...(job.decisions ?? [])].reverse().find(d => d.kind === 'session' && focusonOf(d) === f.id)
  const sessionTab = d => d?.window && bar.querySelector(`button[data-window="${d.window}"]`)
  function workButton(job, f) {
    return h('button', { type: 'button', class: 'tc-btn tc-small tc-act-work', title: 'Open a Claude session for this, with what the patrol knows. It leaves your board while you work on it.',
      onclick: stop(async () => {
        await choose(job, f, { id: 'session', label: 'Work on it', kind: 'session' }, { confirm: true })
        for (let i = 0; i < 20; i++) {   // the tab opens in a moment: go there
          await new Promise(r => setTimeout(r, 500))
          const t = sessionTab(sessionOf(job, f))
          if (t) { leave(); t.click(); return }
          await refresh?.()
        }
      }) }, '🎯 Work on it')
  }
  const cardsOpen = new Set()   // cards the user opened (job \t focuson id); closed is the compact view
  function focusonCard(job, f) {
    const key = job.name + '\t' + f.id
    const opened = cardsOpen.has(key) || f.state === 'done'
    const toggle = event => {
      if (event.target.closest('button, a, input, textarea, details, .tc-draft')) return   // a click on a control is its own
      opened ? cardsOpen.delete(key) : cardsOpen.add(key)
      draw()
    }
    const subject = nameOf(f)
    const age = f.raised_at ? ago(f.raised_at) : ''
    const late = f.by && f.by * 1000 - Date.now() < 24 * 3600 * 1000
    const own = (job.job_actions ?? []).filter(a => a.kind === 'link' && a.url && a.state !== 'expired')
    const where = f.url || (f.actions ?? []).find(a => a.url)?.url   // where it lives: its url, else an action's
    const links = [where ? extLink(where, linkWord(where)) : null, ...own.map(a => extLink(a.url, a.label.replace(/\s*↗$/, '') + ' ↗'))]
      .filter(Boolean)
    const chosen = (f.actions ?? []).find(a => a.state === 'chosen')
    const d = chosen ? decisionOf(job, f, chosen) : null
    const session = d?.session || f.result?.session
    let bar
    if (f.state === 'working' && f.working_by === 'session') {
      const t = sessionTab(sessionOf(job, f))
      bar = h('div', { class: 'tc-card-bar' }, h('span', {}, '🎯 you are on it in a session'), t ? goLink(t, 'go to tab') : h('span', { class: 'tc-muted' }, '(opening…)'))
    } else if (f.state === 'working') {
      bar = h('div', { class: 'tc-card-bar' }, h('span', { class: 'tc-spin', 'aria-hidden': 'true' }),
        h('span', {}, ' ' + (chosen ? shortLabel(chosen.label, subject) : 'Working') + '…'),
        openTabOf(job) ? goLink(openTabOf(job), 'see the run') : null)
    } else if (f.state === 'done') {
      bar = h('div', { class: 'tc-card-bar' }, evidence(job, f))
    } else if (!opened) {   // compact: the first action, Done, and a hint of what opens
      const first = (f.actions ?? []).find(a => a.state === 'open')
      const draft = (f.actions ?? []).some(a => a.state === 'open' && a.draft)
      bar = h('div', { class: 'tc-card-bar tc-card-bar-compact' },
        first && !first.draft ? h('button', { type: 'button', class: 'tc-btn tc-small tc-row-act' + (first.kind === 'do' ? ' tc-primary' : ''),
          title: first.label + (first.instruction ? '\nAn agent does: ' + first.instruction : ''),
          onclick: stop(async () => { await choose(job, f, first); if ((choosing[job.name] ?? {}).stale) showJob(job.name) }) },
          shortLabel(first.label, subject) + (first.kind === 'link' ? ' ↗' : '')) : null,
        draft ? h('button', { type: 'button', class: 'tc-btn tc-small tc-primary', onclick: stop(() => { cardsOpen.add(key); draw() }) },
          '✏️ Read reply') : null,
        workButton(job, f),
        h('button', { type: 'button', class: 'tc-btn tc-small tc-row-act tc-act-resolve',
          title: 'Done: you handled it yourself. It comes back only if something new happens.',
          onclick: stop(() => choose(job, f, { id: 'resolve', label: 'Done', kind: 'resolve' }, { confirm: true })) }, '✓ Done'),
        h('span', { class: 'tc-grow' }),
        h('span', { class: 'tc-card-more tc-muted' }, 'more ▾'))
    } else {
      bar = h('div', { class: 'tc-card-bar' }, rowActions(job, f, { links: false }), workButton(job, f), h('span', { class: 'tc-grow' }),
        muteControl(job, f.id),
        h('button', { type: 'button', class: 'tc-menu-btn', title: 'The patrol: Something else…, Follow up…, its runs',
          'aria-label': 'Open the patrol', onclick: () => showJob(job.name) }, '⋯'))
    }
    return h('article', { class: 'tc-card tc-card-' + f.state + (f.error ? ' tc-card-failed' : '') + (f.new ? ' tc-card-new' : '')
        + (opened ? ' tc-card-expanded' : ''), onclick: toggle },
      h('header', { class: 'tc-card-head' },
        h('button', { type: 'button', class: 'tc-link tc-card-patrol', onclick: () => showJob(job.name) }, job.name),
        subject ? h('span', { class: 'tc-card-subject' }, ' · ' + subject) : null,
        h('span', { class: 'tc-grow' }),
        f.by ? h('span', { class: 'tc-card-by' + (late ? ' tc-card-late' : '') }, 'by ' + short(f.by * 1000)) : null,
        f.new ? h('span', { class: 'tc-now-badge' }, 'NEW') : null,
        age ? h('span', { class: 'tc-muted' }, age) : null),
      h('p', { class: 'tc-card-what' }, f.what),
      opened && f.why ? h('p', { class: 'tc-card-why' }, f.why) : null,
      f.state === 'open' && f.error ? h('p', { class: 'tc-focuson-error' }, '⚠ failed: ' + f.error + ' · try again') : null,
      f.state === 'open' && f.note ? h('p', { class: 'tc-card-why' }, '↺ ' + f.note,
        f.worked_in ? [' · ', sessionLink(f.worked_in, 'see session', job)] : null) : null,
      opened && f.state === 'open' ? draftBlocks(job, f, 'need') : null,
      bar,
      opened && links.length && f.state !== 'done' ? h('footer', { class: 'tc-card-links' }, links,
        h('span', { class: 'tc-grow' }), f.state === 'open' ? h('span', { class: 'tc-card-more tc-muted' }, 'less ▴') : null) : null)
  }
  const linkWord = url => /slack\.com/.test(url) ? 'thread ↗' : /github\.com\/.*\/pull\//.test(url) ? 'PR ↗'
    : /console\.aws/.test(url) ? 'console ↗' : 'open ↗'

  function cronSection() {
    const jobs = data?.jobs ?? []
    const scheduler = !data ? h('span', { class: 'tc-pill' }, 'loading…')
      : data.scheduler ? h('span', { class: 'tc-pill tc-ok' }, 'scheduler running')
      : h('span', { class: 'tc-pill' + (jobs.length ? ' tc-bad' : '') },
        jobs.length ? 'no scheduler: it runs in the Tower home pane' : 'scheduler idle (no jobs)')
    const head = h('div', { class: 'tc-head' },
      h('h2', {}, 'Patrols'), scheduler,
      data?.zone ? h('span', { class: 'tc-muted' }, 'times in ' + data.zone) : null,
      h('span', { class: 'tc-grow' }),
      editing ? null : button('+ New patrol', () => openForm({}), 'tc-primary'))
    const parts = [needsYouSection(), head]
    if (loadError) parts.push(h('p', { class: 'tc-form-error' }, loadError))
    if (editing && !editing.name) parts.push(form())
    // Most open focusons first, then the ones with any in play (muted, working, done), then the file's order.
    const inPlay = j => (j.focusons ?? []).filter(f => f.shown).length
    const ordered = jobs.map((j, i) => [j, i]).sort(([a, i], [b, k]) =>
      (b.waiting ?? 0) - (a.waiting ?? 0) || inPlay(b) - inPlay(a) || i - k).map(([j]) => j)
    parts.push(jobs.length ? h('ul', { class: 'tc-jobs' }, ordered.map(jobRow)) : h('div', { class: 'tc-empty' },
      'No patrols yet. Add one here, ask a session ("every weekday at 8, …": the cron_jobs tool), or run ',
      h('code', {}, 'agent-tower cron add'), '.'))
    if (data?.problems?.length) {
      parts.push(h('section', { class: 'tc-section' },
        h('div', { class: 'tc-head' }, h('h2', {}, 'Problems in jobs.toml'),
          h('span', { class: 'tc-muted' }, 'these entries do not run; the others do')),
        h('ul', { class: 'tc-problems' }, data.problems.map(problem => h('li', {}, problem)))))
    }
    parts.push(logSection())
    if (data?.file) {
      parts.push(h('p', { class: 'tc-foot' }, `Jobs: ${data.file}. Every run is a normal agent session and costs `
        + 'tokens like one. A run is skipped while the previous one still works; runs missed while the tower was down are not made up. '
        + 'A fresh-session run closes its tab once it reports ok; reopen it from its runs.'))
    }
    return h('div', {}, parts)
  }

  // One line: state dot, name, latest status and time, its message, the schedule and next run, ⋯. Click: the details.
  function jobRow(job) {
    const now = latest(job)
    const open = expanded.has(job.name)
    const target = openTabOf(job)
    const toggle = () => { open ? expanded.delete(job.name) : expanded.add(job.name); draw() }
    const line = h('div', { class: 'tc-job-line', role: 'button', tabIndex: 0, 'aria-expanded': String(open),
      onclick: toggle, onkeydown: event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle() } } },
      h('span', { class: 'tc-dot tc-dot-' + now.dot, 'aria-hidden': 'true' }),
      h('span', { class: 'tc-job-name' }, job.name, job.muted ? h('span', { class: 'tc-job-muted', title: 'Muted ' + muteWords(job.muted) }, ' 🔕') : null),
      h('span', { class: 'tc-job-status tc-report-' + (now.dot === 'failed' ? 'fail' : now.dot) }, now.word),
      h('span', { class: 'tc-job-msg', title: rowText(job, now) },
        // What waits on the user, as Waiting on you counts it: open focusons; a muted patrol says so instead.
        job.muted ? h('span', { class: 'tc-muted' }, `muted ${muteWords(job.muted)} · `)
          : job.waiting ? h('span', { class: 'tc-job-acts' }, `${job.waiting} waiting on you · `) : null,
        rowText(job, now),
        target ? h('span', { class: 'tc-job-tab' }, ' · ', goLink(target, 'open the run')) : null),
      h('span', { class: 'tc-job-when', title: job.when }, job.when_text,
        job.paused || !job.next_run ? '' : ' · next ' + short(job.next_run)),
      deleteButton(job),
      jobMenu(job))
    // An open job is one framed card: its line on top, then Now, Runs and Details as panels with a rule between them.
    return h('li', { id: 'tc-job-' + encodeURIComponent(job.name),
      class: 'tc-job tc-state-' + now.dot + (job.paused ? ' tc-paused' : '') + (open ? ' tc-job-open' : '') }, line,
      deleting === job.name ? deleteConfirm(job) : null,
      open ? h('div', { class: 'tc-job-body' },
        h('div', { class: 'tc-now-grid tc-panel' }, nowBlock(job), h('div', { class: 'tc-now-side' }, reportCard(job))),
        jobDetails(job))
        : focusonList(job),
      peeking?.name === job.name ? peekPanel() : null,
      editing && editing.name === job.name ? form() : null)
  }
  // The job line's text: the headline of where things stand, unless the latest run failed or works.
  function rowText(job, now) {
    const head = job.report?.headline || job.report?.message
    if (!head || job.working || now.dot === 'failed') return now.message || ''
    return head
  }
  // "Now": the patrol's headline and its focusons (what it needs the user for): open ones with their actions and
  // drafts, working ones with a spinner, done ones with their evidence; dropped ones fold into one line.
  function nowBlock(job) {
    const list = (job.focusons ?? []).filter(f => f.state !== 'closed')
    const dropped = (job.focusons ?? []).filter(f => f.state === 'closed')
    const head = h('div', { class: 'tc-now-head' }, h('h3', {}, 'Now'),
      job.report ? h('span', { class: 'tc-muted' }, 'as of ' + ago(job.report.at)) : null)
    const title = h('p', { class: 'tc-now-title' }, job.report?.headline || job.report?.message || (job.last_run ? job.result || '' : 'Not run yet.'))
    return h('div', { class: 'tc-now' }, head, title,
      list.length ? h('ul', { class: 'tc-now-list' }, list.map(f => focusonRow(job, f)))
        : h('p', { class: 'tc-muted' }, 'Nothing needs you here.'),
      dropped.length ? h('p', { class: 'tc-muted tc-now-dropped', title: dropped.map(f => f.what).join('\n') },
        `${dropped.length} dropped (they come back only if something changes)`) : null)
  }
  // Under a closed patrol's line: its focusons that are still in play (open, muted, working, done this hour), with
  // their actions, so a muted one can be acted on where the patrol is.
  function focusonList(job) {
    const list = (job.focusons ?? []).filter(f => f.shown)
    return list.length ? h('ul', { class: 'tc-fline-list' }, list.map(f => focusonLine(job, f))) : null
  }
  // One line per focuson under its patrol: state, what, one link. Open ones are acted on in their card up top.
  const LINE_ICON = { open: '●', muted: '🔕', working: '⟳', done: '✓' }
  function focusonLine(job, f) {
    const r = f.result ?? {}
    const go = f.state === 'open' ? h('button', { type: 'button', class: 'tc-link', onclick: stop(() => {
        cardsOpen.add(job.name + '\t' + f.id); draw()
        view.querySelector('.tc-needs')?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }) }, 'act ↑')
      : f.state === 'done' && r.link ? extLink(r.link, 'open ↗')
      : f.state === 'muted' ? h('button', { type: 'button', class: 'tc-link', onclick: stop(() => setMute(job.name, f.id, { minutes: 0 })) }, 'unmute')
      : f.state === 'working' && f.working_by === 'session' && sessionTab(sessionOf(job, f)) ? goLink(sessionTab(sessionOf(job, f)), 'in session · go to tab')
      : null
    return h('li', { class: 'tc-fline tc-fline-' + f.state, title: [f.what, f.why, r.summary].filter(Boolean).join('\n') },
      h('span', { class: 'tc-fline-icon', 'aria-label': f.state }, LINE_ICON[f.state] ?? '·'),
      h('span', { class: 'tc-fline-what' }, f.what),
      f.state === 'done' && r.summary ? h('span', { class: 'tc-fline-result' }, r.summary) : null,
      go)
  }
  function focusonRow(job, f) {
    const muted = f.state === 'muted'
    return h('li', { class: 'tc-now-item tc-focuson-' + f.state + (f.new ? ' tc-now-new' : '') + (muted ? ' tc-now-item-muted' : '') },
      f.new ? h('span', { class: 'tc-now-badge' }, 'NEW') : null,
      f.state === 'working' ? h('span', { class: 'tc-spin', 'aria-label': 'working' }) : null,
      f.state === 'done' ? h('span', { class: 'tc-act-check', 'aria-hidden': 'true' }, '✓ ') : null, f.what,
      f.why ? h('span', { class: 'tc-now-detail' }, ' — ' + f.why) : null,
      f.by ? h('span', { class: 'tc-now-detail' }, ' · by ' + short(f.by * 1000)) : null,
      f.state === 'done' ? evidence(job, f) : rowActions(job, f),
      f.state === 'open' && f.error ? h('p', { class: 'tc-focuson-error' }, '⚠ failed: ' + f.error + ' · try again') : null,
      f.state === 'open' ? draftBlocks(job, f, 'now') : null,
      muted ? h('span', { class: 'tc-now-muted' }, '🔕 muted ' + muteWords(f.muted) + ' · ',
        h('button', { type: 'button', class: 'tc-link', onclick: stop(() => setMute(job.name, f.id, { minutes: 0 })) }, 'Unmute')) : null)
  }
  // What a done focuson's action returned: its one line, a link to see it (else the session that did it), the text.
  function evidence(job, f) {
    const r = f.result ?? {}
    return h('span', { class: 'tc-row-acts tc-evidence' },
      h('span', { class: 'tc-choice-result', title: r.summary || '' }, r.summary || 'done'),
      r.link ? extLink(r.link, 'Open ' + (f.actions?.find(a => a.state === 'chosen')?.yields || 'it') + ' ↗')
        : r.session ? sessionLink(r.session, 'see what it did', job) : null,
      r.preview ? h('details', { class: 'tc-evidence-preview' }, h('summary', {}, 'text'), h('pre', {}, r.preview)) : null)
  }

  // ---- a visible delete on each job: 🗑, then "Delete it? Yes" (as in the edit form) --------------------------
  function deleteButton(job) {
    return h('button', { type: 'button', class: 'tc-del-btn', title: 'Delete this patrol', 'aria-label': 'Delete ' + job.name,
      'aria-expanded': String(deleting === job.name),
      onclick: stop(() => { deleting = deleting === job.name ? null : job.name; draw() }) }, '🗑')
  }
  function deleteConfirm(job) {
    return h('div', { class: 'tc-del-confirm', role: 'alert' },
      h('span', {}, `Delete “${job.name}”? Its runs and notes are archived; the schedule stops.`),
      button('Delete it? Yes', stop(async () => { deleting = null; await act('remove', job.name) }), 'tc-danger tc-small'),
      button('No', stop(() => { deleting = null; draw() }), 'tc-small'))
  }

  // ---- the latest report as a card: summary (folded), suggested actions, "Something else…" --------------------
  const DECISION_WORDS = { pending: 'sending…', typing: 'running… (typed into its tab once idle)',
    sent: 'running… (typed into its tab)', queued: 'running… (a fresh run starts with it)',
    handed: 'running… (handed to a fresh run)', done: 'done' }
  function showJob(name) {
    expanded.add(name)
    switchTab('cron')
    window.requestAnimationFrame(() => document.getElementById('tc-job-' + encodeURIComponent(name))
      ?.scrollIntoView({ block: 'center', behavior: 'smooth' }))
  }
  async function choose(job, item, action, extra = {}) {
    const c = choosing[job.name] ??= {}
    if (action.kind === 'link' && action.url) window.open(action.url, '_blank', 'noopener')
    c.busy = action.id
    c.note = ''
    draw()
    try {
      const result = await call({ action: 'choose', name: job.name,
        job: { focuson: item?.id ?? '', action: action.id, text: extra.text || '', confirm: Boolean(extra.confirm),
          ...(extra.draft !== undefined ? { draft: extra.draft } : {}) } })
      data = result
      loadError = ''
      const choice = result.choice || {}
      if (choice.stale) c.stale = { item, action, text: choice.text, extra }
      else {
        c.stale = null
        c.note = choice.ok ? '' : choice.text || ''   // a choice made shows as "You chose …"; a refusal says why
        if (choice.ok) { c.other = false; c.text = ''; delete drafting[job.name + '\t' + (item?.id ?? '') + '\t' + action.id] }
      }
    } catch (failure) {
      c.note = String(failure.message || failure)
    }
    c.busy = null
    markLogo()
    draw()
  }
  function reportCard(job) {
    const rep = job.report
    // The patrol's own actions (about no one focuson: a dashboard); a focuson's are on its row in Now and Waiting on you.
    const own = { id: '', title: '', actions: job.job_actions ?? [] }
    const actions = own.actions
    if (!rep || !(rep.summary || actions.length)) return followUp(job)
    const c = choosing[job.name] ?? {}
    const open = actions.filter(a => a.state === 'open')
    const anyOpen = open.length > 0 || (job.focusons ?? []).some(f => (f.actions ?? []).some(a => a.state === 'open'))   // "Something else…"
    const chosen = actions.filter(a => a.state === 'chosen')
    const wrote = (job.decisions ?? []).filter(d => d.run_at === rep.at && d.action === 'other')
    const lastRun = job.last_run || 0
    const firstLine = (rep.summary || '').split('\n')[0]
    const summary = rep.summary ? h('details', { class: 'tc-act-summary', open: summariesOpen.has(job.name),
      ontoggle: event => { event.target.open ? summariesOpen.add(job.name) : summariesOpen.delete(job.name) } },
      h('summary', {}, h('b', {}, 'Summary'), h('span', { class: 'tc-muted' }, ' ' + firstLine)),
      h('pre', {}, rep.summary)) : null
    const label = a => a.kind === 'link' ? a.label + ' ↗' : a.label
    const drafts = draftBlocks(job, own, 'card')
    const buttons = anyOpen ? h('div', { class: 'tc-act-buttons' },
      actions.filter(a => (a.state === 'open' && !a.draft) || a.state === 'expired').map(a => h('button', {
        type: 'button', class: 'tc-btn tc-act-btn' + (a.primary ? ' tc-primary' : '') + (a.kind === 'drop' ? ' tc-act-dismiss' : ''),
        disabled: a.state === 'expired' || Boolean(c.busy),
        title: a.state === 'expired' ? 'Too late: expired ' + when(a.until * 1000)
          : a.instruction ? 'An agent does: ' + a.instruction : a.url || 'Marks it handled',
        onclick: stop(() => choose(job, own, a)) }, label(a),
        a.until && a.state === 'open' ? h('span', { class: 'tc-act-until' }, ' · until ' + short(a.until * 1000)) : null,
        a.state === 'expired' ? h('span', { class: 'tc-act-until' }, ' · expired') : null)),
      h('button', { type: 'button', class: 'tc-btn tc-act-other', 'aria-expanded': String(Boolean(c.other)),
        onclick: stop(() => { (choosing[job.name] ??= {}).other = !c.other; draw();
          view.querySelector(`[data-field="other-${CSS.escape(job.name)}"]`)?.focus() }) }, 'Something else…')) : null
    const other = c.other && anyOpen ? h('form', { class: 'tc-act-other-form',
      onsubmit: event => { event.preventDefault(); const text = (c.text || '').trim(); if (text) choose(job, own, { id: 'other', kind: 'do', label: 'Something else' }, { text }) } },
      h('input', { 'data-field': 'other-' + job.name, value: c.text || '', placeholder: 'What should the agent do instead?',
        autocomplete: 'off', oninput: event => { (choosing[job.name] ??= {}).text = event.target.value } }),
      h('button', { type: 'submit', class: 'tc-btn tc-primary tc-small', disabled: Boolean(c.busy) }, 'Send')) : null
    const stale = c.stale ? h('div', { class: 'tc-act-stale', role: 'alert' }, h('span', {}, c.stale.text),
      button('Yes, do it', stop(() => choose(job, c.stale.item, c.stale.action, { ...c.stale.extra, confirm: true })), 'tc-primary tc-small'),
      button('Cancel', stop(() => { c.stale = null; draw() }), 'tc-small')) : null
    const doneLine = (label, decision, isText) => h('div', { class: 'tc-act-done' }, choiceMark(job, decision),
      isText ? ['You wrote: ', h('i', {}, decision.text)] : ['You chose ', h('b', {}, label)],
      decision ? h('span', { class: 'tc-muted' }, ` · ${ago(decision.at)}` + (decision.by === 'push' ? ' from the notification' : '')) : null,
      choiceOutcome(job, decision))
    const done = [...chosen.map(a => doneLine(a.label, decisionOf(job, own, a))), ...wrote.map(d => doneLine('', d, true))]
    const gone = !open.length && !chosen.length && actions.length && !wrote.length
      ? h('p', { class: 'tc-muted tc-act-note' }, actions.every(a => a.state === 'expired') ? 'Its actions expired.' : 'Its actions were put away by a newer report.') : null
    return [h('div', { class: 'tc-act' + (rep.at < lastRun ? ' tc-report-old' : '') },
      summary, drafts, buttons, other, stale, done, gone,
      c.note ? h('p', { class: 'tc-muted tc-act-note' }, c.note) : null), followUp(job)]
  }

  // ---- "Follow up…" on every job: a question or command with the job as context, typed or dictated (#45) -------
  function followUp(job) {
    const f = asking[job.name] ?? {}
    const field = 'fu-' + job.name
    const asked = (job.decisions ?? []).find(d => d.action === 'followup')   // newest first
    const waiting = asked && !(job.report && job.report.at > asked.at)         // its answer is the next report
    const status = waiting ? h('div', { class: 'tc-act-done tc-fu-asked' },
      h('span', { class: 'tc-act-check', 'aria-hidden': 'true' }, '✓'), 'Asked: ', h('i', {}, asked.text),
      h('span', { class: 'tc-muted' }, ` · ${ago(asked.at)} · ` + (DECISION_WORDS[asked.status] || asked.status))) : null
    const form = f.open ? h('form', { class: 'tc-fu-form', onsubmit: event => { event.preventDefault(); sendFollowUp(job) } },
      h('input', { 'data-field': field, value: f.text || '', autocomplete: 'off', enterKeyHint: 'send',
        placeholder: 'Ask or tell the agent, with this job as context', 'aria-label': 'Follow-up for ' + job.name,
        oninput: event => { (asking[job.name] ??= {}).text = event.target.value } }),
      SpeechRec ? h('button', { type: 'button', class: 'tc-btn tc-small tc-fu-mic' + (f.listening ? ' tc-listening' : ''),
        'aria-pressed': String(Boolean(f.listening)), title: f.listening ? 'Stop dictation' : 'Dictate',
        'aria-label': f.listening ? 'Stop dictation' : 'Dictate', onclick: stop(() => listen(job)) }, f.listening ? '⏹' : '🎤') : null,
      h('button', { type: 'submit', class: 'tc-btn tc-primary tc-small', disabled: Boolean(f.busy) }, f.busy ? 'Sending…' : 'Send'),
      h('button', { type: 'button', class: 'tc-btn tc-small', title: 'Close', 'aria-label': 'Close the follow-up',
        onclick: stop(() => { stopListening(); (asking[job.name] ??= {}).open = false; draw() }) }, '✕'))
      : h('button', { type: 'button', class: 'tc-btn tc-small tc-fu-btn', 'aria-expanded': 'false',
        title: 'Ask a question or give a command, with this job as context: its open tab gets it, else a fresh session',
        onclick: stop(() => { Object.assign(asking[job.name] ??= {}, { open: true, note: '' }); draw()
          view.querySelector(`[data-field="${CSS.escape(field)}"]`)?.focus() }) }, 'Follow up…')
    return h('div', { class: 'tc-fu' }, status, form, f.note ? h('p', { class: 'tc-muted tc-act-note' }, f.note) : null)
  }
  async function sendFollowUp(job) {
    const f = asking[job.name] ??= {}
    const text = (f.text || '').trim()
    if (!text || f.busy) return
    stopListening()
    f.busy = true
    f.note = ''
    draw()
    try {
      const result = await call({ action: 'followup', name: job.name, job: { text } })
      data = result
      loadError = ''
      const out = result.choice || {}
      if (out.ok) Object.assign(f, { open: false, text: '' })
      else f.note = out.text || 'Not sent.'
    } catch (failure) {
      f.note = String(failure.message || failure)
    }
    f.busy = false
    draw()
  }
  function stopListening() {
    if (recognition) try { recognition.stop() } catch {}
  }
  function listen(job) {
    if (recognition) return stopListening()
    const f = asking[job.name] ??= {}
    const r = new SpeechRec()
    r.lang = 'en-US'   // always English, like the new-tab box
    r.interimResults = true
    r.continuous = true
    const before = (f.text || '').trim()
    r.onresult = event => {
      const said = [...event.results].map(result => result[0].transcript).join('').trim()
      f.text = before && said ? before + ' ' + said : before || said
      const input = view.querySelector(`[data-field="${CSS.escape('fu-' + job.name)}"]`)
      if (input) input.value = f.text   // no redraw: the field keeps its focus and caret
    }
    r.onerror = event => {
      f.note = event.error === 'not-allowed' || event.error === 'service-not-allowed'
        ? 'The microphone is blocked for this page. Type, or use the keyboard\'s dictation.'
        : event.error === 'no-speech' ? 'Heard nothing.' : 'Dictation stopped: ' + event.error
    }
    r.onend = () => { recognition = null; f.listening = false; draw() }
    try {
      r.start()
    } catch (failure) {
      f.note = 'Dictation did not start: ' + (failure.message || failure)
      draw()
      return
    }
    recognition = r
    f.listening = true
    f.note = ''
    draw()
  }

  function jobMenu(job) {
    const open = menuOpen === job.name
    const item = (text, fn, title) => h('button', { type: 'button', role: 'menuitem', title,
      onclick: stop(() => { menuOpen = null; fn() }) }, text)
    return h('span', { class: 'tc-menu' },
      h('button', { type: 'button', class: 'tc-menu-btn', 'aria-haspopup': 'menu', 'aria-expanded': String(open),
        'aria-label': 'Actions for ' + job.name, onclick: stop(() => { menuOpen = open ? null : job.name; draw() }) }, '⋯'),
      open ? h('span', { class: 'tc-menu-list', role: 'menu' },
        item('Run now', () => act('run', job.name), 'Queue a run now (skipped while the last one still works)'),
        item(job.paused ? 'Resume' : 'Pause', () => act(job.paused ? 'unpause' : 'pause', job.name)),
        item('Edit', () => openForm(job)),
        item(peeking?.name === job.name ? 'Hide peek' : 'Peek', () => togglePeek(job.name),
          "Its session without switching tabs: its tab's screen, or its last turns once the tab is closed"),
        job.muted ? item('Unmute', () => setMute(job.name, null, { minutes: 0 }), 'Muted ' + muteWords(job.muted))
          : MUTE_CHOICES.map(([label, how]) => item('Mute ' + label.toLowerCase(), () => setMute(job.name, null, how),
            'Hide its rows in Waiting on you, its alerts and its pushes'))) : null)
  }
  document.addEventListener('click', () => { if (menuOpen || muteMenu) { menuOpen = null; muteMenu = null; if (showing) draw() } })

  function jobDetails(job) {
    const groups = job.run_groups ?? []
    return [h('div', { class: 'tc-job-details tc-panel' },
      h('h3', { class: 'tc-sub-head' }, 'Runs'),
      groups.length ? h('ul', { class: 'tc-groups' }, groups.map(g => groupRow(job, g)))
        : h('p', { class: 'tc-muted' }, 'No runs yet.')),
      h('div', { class: 'tc-job-details tc-panel' },
      h('h3', { class: 'tc-sub-head' }, 'Job'),
      h('details', { class: 'tc-job-fold' }, h('summary', {}, 'Task (prompt)'),
        h('div', { class: 'tc-job-prompt' }, h('pre', {}, job.prompt), button('Edit', () => openForm(job), 'tc-small'))),
      h('dl', { class: 'tc-job-facts' },
        h('dt', {}, 'Runs'), h('dd', {}, job.mode === 'open'
          ? h('span', {}, 'a fresh session in ', h('code', {}, job.folder))
          : h('span', {}, 'resumes ', h('code', {}, job.session_title || job.session?.slice(0, 8)), ' ',
            job.session ? sessionLink(job.session, 'open session', job) : null)),
        h('dt', {}, 'Model'), h('dd', {}, job.model ? h('code', {}, job.model) : 'default'),
        job.created_by || job.edited_by ? [h('dt', {}, 'Written by'), h('dd', { title: 'over the Tower\'s MCP: every run is told its task is not the user\'s' },
          [job.created_by && `${job.created_by} (chat bot)`, job.edited_by && `changed by ${job.edited_by}`].filter(Boolean).join(' · '))] : null,
        job.action_types?.length ? [h('dt', {}, 'Actions'), h('dd', {}, h('span', { class: 'tc-types' },
          job.action_types.map(t => h('span', { class: 'tc-type', title: [t.instruction, t.hint].filter(Boolean).join('\n') },
            t.label, h('span', { class: 'tc-muted' }, ` ${t.kind}${t.yields ? ' → ' + t.yields : ''}`)))),
          job.free_actions ? null : h('span', { class: 'tc-muted' }, ' · only these'))] : null,
        h('dt', {}, 'Schedule'), h('dd', {}, job.when_text, h('span', { class: 'tc-muted' }, ' · cron '), h('code', {}, job.when)),
        job.mode === 'open' ? [h('dt', {}, 'Notes'), h('dd', {}, job.notes
          ? h('details', {}, h('summary', {}, `handover notes ${job.notes.by === 'hand' ? 'by hand' : 'from a run'}, ${ago(job.notes.at)}`),
            h('pre', { class: 'tc-notes' }, job.notes.text))
          : h('span', { class: 'tc-muted' }, 'no handover notes yet'))] : null,
        job.skipped_at && job.skipped_at > (job.last_run || 0) ? [h('dt', {}, 'Skipped'), h('dd', { title: job.skipped }, ago(job.skipped_at))] : null))]
  }
  // Consecutive runs with the same status: one line with the newest message; [show each] lists them.
  function groupRow(job, g) {
    const key = job.name + '|' + g.first
    const each = shownGroups.has(key)
    const sameDay = new Date(g.first * 1000).toDateString() === new Date(g.last * 1000).toDateString()
    const span = g.count < 2 ? short(g.last * 1000)
      : `${short(g.first * 1000)}–${sameDay ? clock(g.last * 1000) : short(g.last * 1000)}`
    const session = g.runs[0]?.session
    return h('li', {},
      h('div', { class: 'tc-group' },
        h('span', { class: 'tc-dot tc-dot-' + g.status, 'aria-hidden': 'true' }),
        h('b', { class: 'tc-report-' + (g.status === 'failed' ? 'fail' : g.status) },
          (STATUS_WORDS[g.status] || g.status) + (g.count > 1 ? ' ×' + g.count : '')),
        h('span', { class: 'tc-muted tc-group-time' }, span),
        h('span', { class: 'tc-group-msg', title: g.message }, g.message),
        g.count > 1 ? h('button', { type: 'button', class: 'tc-link', 'aria-expanded': String(each),
          onclick: stop(() => { each ? shownGroups.delete(key) : shownGroups.add(key); draw() }) }, each ? 'hide' : 'show each')
          : session && session !== job.session ? sessionLink(session, 'open session', job) : null),
      each ? h('ul', { class: 'tc-group-runs' }, g.runs.map(run => h('li', {},
        h('span', { class: 'tc-muted tc-group-time' }, short(run.at * 1000)),
        h('span', { class: 'tc-group-msg' }, run.report?.message || run.result || ''),
        run.session && run.session !== job.session ? sessionLink(run.session, 'open session', job) : null))) : null)
  }

  // The run log in one line; open, it shows what went wrong (warn, fail, failed, skipped), or everything.
  const logBad = e => e.kind === 'failed' || e.kind === 'skipped' || (e.kind === 'reported' && /^(warn|fail)\b/.test(e.detail))
  function logSection() {
    const entries = data?.log ?? []
    const today = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10)
    const ofToday = entries.filter(e => e.at.startsWith(today))
    const runs = ofToday.filter(e => ['started', 'resumed', 'typed'].includes(e.kind)).length
    const bad = ofToday.filter(logBad).length
    const shown = logAll ? entries : entries.filter(logBad)
    return h('section', { class: 'tc-section tc-runlog' },
      h('div', { class: 'tc-head' },
        h('button', { type: 'button', class: 'tc-link tc-runlog-toggle', 'aria-expanded': String(logOpen),
          onclick: () => { logOpen = !logOpen; draw() } },
          h('b', {}, 'Run log'), `: ${runs} run${runs === 1 ? '' : 's'} today`,
          bad ? h('span', { class: 'tc-bad-text' }, `, ${bad} warn or failed`) : ', none failed'),
        logOpen ? h('label', { class: 'tc-check tc-runlog-all' },
          h('input', { type: 'checkbox', checked: logAll, onchange: event => { logAll = event.target.checked; draw() } }), 'show all') : null),
      !logOpen ? null : shown.length ? h('table', { class: 'tc-log' }, h('tbody', {}, shown.map(entry => h('tr', {},
        h('td', {}, entry.at.slice(5, 16)),
        h('td', {}, h('span', { class: 'tc-kind tc-kind-' + entry.kind }, entry.kind)),
        h('td', {}, entry.job),
        h('td', { class: 'tc-muted' }, entry.detail)))))
        : h('p', { class: 'tc-muted' }, logAll ? 'Nothing has run yet.' : 'Nothing went wrong in the last runs. Tick "show all" for every line.'))
  }

  // ---- add / edit ------------------------------------------------------------------------------------
  function openForm(job) {
    editing = job
    draft = { old_name: job.name || null, name: job.name || '', when: job.when || '0 8 * * 1-5',
      mode: job.mode || 'open', folder: job.folder || '~/work', session: job.session || '', prompt: job.prompt || '',
      model: job.model || '', notes: job.notes?.text || '', paused: Boolean(job.paused) }
    formError = ''
    confirmDelete = false
    preview = null
    checkWhen()
    draw()
    view.querySelector('[data-field="name"]')?.focus()
  }
  function closeForm() {
    editing = null
    draft = null
    draw()
  }
  let previewTimer
  function checkWhen() {
    window.clearTimeout(previewTimer)
    previewTimer = window.setTimeout(async () => {
      const expr = draft?.when
      if (!expr) return
      try {
        preview = await call({ action: 'next', name: expr })
      } catch (failure) {
        preview = { ok: false, error: String(failure.message || failure) }
      }
      if (draft?.when === expr) draw()
    }, 250)
  }
  // Model of every run (claude --model): '' = the user's default; any other model id goes in the text box.
  const MODELS = [['', 'Default'], ['opus', 'Opus'], ['sonnet', 'Sonnet'], ['haiku', 'Haiku'], ['fable', 'Fable']]
  function field(name, label, input, hint) {
    return h('label', { class: ['prompt', 'notes'].includes(name) ? 'tc-wide' : '' }, label, input, hint)
  }
  function form() {
    const set = key => event => { draft[key] = event.target.type === 'checkbox' ? event.target.checked : event.target.value }
    const hint = !preview ? h('span', { class: 'tc-hint' }, ' ')
      : preview.ok ? h('span', { class: 'tc-hint' }, `${preview.text} · next: ${preview.next.map(when).join(', ') || 'never'}`)
      : h('span', { class: 'tc-hint tc-error' }, preview.error)
    const mode = h('div', { class: 'tc-seg', role: 'group' },
      h('button', { type: 'button', 'aria-pressed': String(draft.mode === 'open'), onclick: () => { draft.mode = 'open'; draw() } }, 'Fresh session every run'),
      h('button', { type: 'button', 'aria-pressed': String(draft.mode === 'resume'), onclick: () => { draft.mode = 'resume'; draw() } }, 'Keep one session'))
    const known = MODELS.some(([id]) => id === draft.model)
    const model = h('div', { class: 'tc-seg', role: 'group' }, MODELS.map(([id, text]) =>
      h('button', { type: 'button', 'aria-pressed': String(draft.model === id), onclick: () => { draft.model = id; draw() } }, text)),
    h('input', { class: 'tc-seg-input', value: known ? '' : draft.model, placeholder: 'or a model id', autocomplete: 'off', spellcheck: false,
      'aria-label': 'Model id', oninput: event => { draft.model = event.target.value.trim() } }))
    const where = draft.mode === 'open'
      ? field('folder', 'Folder', h('input', { 'data-field': 'folder', value: draft.folder, oninput: set('folder'), autocomplete: 'off', spellcheck: false }),
        h('span', { class: 'tc-hint' }, 'Every run is a new tab with a fresh claude session here, started with the handover notes below.'))
      : field('session', 'Session id', h('input', { 'data-field': 'session', value: draft.session, oninput: set('session'),
          placeholder: 'e.g. e97b9fa8-df86-4180-9eb2-23706fd7528d', autocomplete: 'off', spellcheck: false }),
        h('span', { class: 'tc-hint' }, 'Typed into its tab once idle; resumed in a new tab if closed. A session can add itself with the cron_jobs tool (session "this").'))
    return h('form', { class: 'tc-form', onsubmit: event => { event.preventDefault(); save() } },
      h('h3', {}, editing.name ? `Edit “${editing.name}”` : 'New patrol'),
      field('name', 'Name', h('input', { 'data-field': 'name', value: draft.name, oninput: set('name'), required: true, maxLength: 40, autocomplete: 'off' })),
      field('when', 'Schedule (minute hour day month weekday)',
        h('input', { 'data-field': 'when', value: draft.when, autocomplete: 'off', spellcheck: false,
          oninput: event => { draft.when = event.target.value; checkWhen() } }), hint),
      h('label', {}, 'What it does', mode),
      where,
      h('label', {}, 'Model', model),
      field('prompt', 'Prompt', h('textarea', { 'data-field': 'prompt', value: draft.prompt, oninput: set('prompt'), required: true,
        placeholder: 'What the agent should do, e.g. /board-upkeep audit' })),
      draft.mode === 'open' ? field('notes', 'Handover notes', h('textarea', { 'data-field': 'notes', value: draft.notes, oninput: set('notes'),
        placeholder: 'What the next run should know. Each run rewrites these at its end; edit them to seed or correct the job.' }),
      h('span', { class: 'tc-hint' }, 'Given to the next run at its start, together with the prompt.')) : null,
      h('label', { class: 'tc-check' }, h('input', { type: 'checkbox', checked: draft.paused, onchange: set('paused') }), 'Paused'),
      formError ? h('p', { class: 'tc-form-error' }, formError) : null,
      h('div', { class: 'tc-form-actions' },
        h('button', { type: 'submit', class: 'tc-btn tc-primary' }, 'Save'),
        button('Cancel', closeForm),
        h('span', { class: 'tc-grow' }),
        editing.name ? button(confirmDelete ? 'Delete it? Yes' : 'Delete', remove, 'tc-danger') : null))
  }
  async function save() {
    try {
      data = await call({ action: 'save', job: draft })
      editing = null
      draft = null
      formError = ''
    } catch (failure) {
      formError = String(failure.message || failure)
    }
    markLogo()
    draw()
  }
  async function remove() {
    if (!confirmDelete) { confirmDelete = true; draw(); return }
    if (await act('remove', editing.name)) { editing = null; draft = null; draw() }
  }

  // ---- showing the page ------------------------------------------------------------------------------
  function enter() {
    if (showing) return
    ownEvent = true
    document.dispatchEvent(new Event('phone-tabs:terminal'))   // Chrome and device views step aside
    ownEvent = false
    showing = true
    document.body.classList.add('control-mode')
    view.hidden = false
    markLogo()
    draw()
    refresh()
    for (const part of needs()) loadInfo(part)
    loadUpdate().then(draw)
    startBird()
    window.clearInterval(poll)
    poll = window.setInterval(() => {
      if (document.hidden || editing) return
      refresh()
      for (const part of needs()) loadInfo(part)
    }, 10000)
  }
  function resumeSession(s) {
    // The tab bar does the work (POST /tmux-windows action resume) and switches to the terminal, which leaves this view.
    document.dispatchEvent(new CustomEvent('phone-tabs:resume', { detail: { tool: s.tool, id: s.id, cron: s.cron } }))
  }

  function leave() {
    if (!showing) return
    showing = false
    tip.hidden = true
    window.clearInterval(poll)
    window.clearInterval(peekTimer)
    peeking = null
    window.clearInterval(birdTimer)
    document.body.classList.remove('control-mode')
    view.hidden = true
    markLogo()
    window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // ttyd refits the terminal
  }
  function openHome() {
    if (tab === 'cron') switchTab('overview')   // Cron has its own tab
    enter()
  }
  document.addEventListener('phone-tabs:terminal', () => { if (!ownEvent) leave() })
  bar.addEventListener('click', event => {
    if (event.target.closest('.phone-chrome-tab, .phone-device-tab')) { leave(); return }
    if (event.target.closest('.phone-cron-tab')) {
      event.stopImmediatePropagation()
      switchTab('cron')
      enter()
      return
    }
    const home = event.target.closest('button.phone-tab-home')
    if (!home) return
    event.stopImmediatePropagation()   // the logo opens Tower control, never its terminal
    event.preventDefault()
    openHome()
  }, true)

  // A push about a run's actions opens the job's card: from the service worker, or a page opened at #cron=<job>.
  function openCron(name) {
    showJob(name)
    enter()
  }
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', event => {
      if (event.data?.type !== 'tower-open-cron') return
      event.ports[0]?.postMessage(true)
      openCron(String(event.data.job || ''))
    })
  }
  const asked = /^#cron=(.+)$/.exec(window.location.hash)
  if (asked) {
    history.replaceState(null, '', window.location.pathname + window.location.search)
    window.setTimeout(() => openCron(decodeURIComponent(asked[1])), 300)
  }

  refresh()
  window.setInterval(() => { if (!document.hidden && !showing) refresh() }, 60000)   // the logo's red dot
})()
