// The Tower's side panels in OpenCode 2's own dock: Questions (ask_user), Message drafts (draft_message), Plan
// (side-plan), and while there is one, a Sign-in (agent-tower qr), the session's Dagu runs and its Score, drawn by
// OpenCode itself, beside the session on a wide page and in its More menu on a phone. Pills above the message box say
// what waits for the user, and open its panel.
//
// The data comes from the Tower through the Tower's server plugin (opencode2_plugin.js, DOCK_RPC), which runs
// `agent-tower dock state|act SESSION` (dock.py): this file only draws and passes on what the user did. It runs in
// OpenCode's plugin VM (Psychoscript, CommonJS, contract 1.22): no fetch, no DOM; ui.* nodes only.
const plugin = require("@opencode/plugin")
const ui = require("@opencode/ui")

const POLL_S = 3            // how often a session on screen is asked again
const WATCH_S = 120         // a session no panel or pill drew for this long is no longer asked
const MAX_QUESTIONS = 20    // questions.py MAX_QUESTIONS: one text field each
const MAX_DRAFTS = 10

const H = Object.freeze({ size: 14, weight: "semibold", wrap: true, shrink: true })
const WEAK = Object.freeze({ size: 12, color: "text-weak", wrap: true, shrink: true })
const BODY = Object.freeze({ size: 13, wrap: true, shrink: true })
const COL = Object.freeze({ w: "full", pad: 16, gap: 12 })
const CARD = Object.freeze({ w: "full", gap: 8, pad: 12, fill: "surface-1" })
const ROW = Object.freeze({ gap: 6 })
const MARK = { done: "✓", now: "▶", todo: "·", blocked: "!", stale: "…", dropped: "–" }
const MARK_COLOR = { done: "text-weak", now: "text-base", todo: "text-weak", blocked: "status-danger", stale: "status-danger",
  dropped: "text-weak" }

module.exports = plugin.defineWindow((ctx) => {
  const Server = ctx.GetService("Server")
  const Layout = ctx.GetService("Layout")
  const changed = ctx.CreateSignal()

  // session id -> { data, at, busy, seen }; data is dock.state()'s answer.
  const sessions = new Map()
  const entry = (sid) => {
    let e = sessions.get(sid)
    if (!e) { e = { data: null, at: 0, busy: false, seen: 0, error: "" }; sessions.set(sid, e) }
    e.seen = Date.now()
    return e
  }
  async function refresh(sid) {
    const e = entry(sid)
    if (e.busy) return
    e.busy = true
    try {
      const res = await Server.RpcAsync("agent-tower", "state", { session: sid })
      const data = res.ok ? (res.json?.output ?? res.json) : null
      const error = res.ok ? "" : (res.error || "The Tower is not reachable from this OpenCode.")
      if ((data?.version ?? "") !== (e.data?.version ?? "") || error !== e.error) {
        e.data = data
        e.error = error
        changed.Fire()
      }
    } finally {
      e.busy = false
      e.at = Date.now()
    }
  }
  // What a render may read: the cached state, asked for again when it is old.
  const stateOf = (sid) => {
    if (!sid) return null
    const e = entry(sid)
    if (!e.busy && Date.now() - e.at > POLL_S * 1000) task.spawn(refresh, sid)
    return e
  }
  task.spawn(async () => {
    for (;;) {
      await task.wait(POLL_S)
      const now = Date.now()
      for (const [sid, e] of sessions) {
        if (now - e.seen > WATCH_S * 1000) sessions.delete(sid)
        else await refresh(sid)
      }
    }
  })

  async function act(sid, action) {
    const res = await Server.RpcAsync("agent-tower", "act", { session: sid, action })
    const answer = res.ok ? (res.json?.output ?? res.json) : { ok: false, text: res.error || "The Tower is not reachable." }
    await refresh(sid)
    return answer
  }

  // ---------------------------------------------------------------- Questions

  const fields = Array.from({ length: MAX_QUESTIONS }, () => ctx.CreateEditor(""))
  // answers of the set on screen: set id -> [{ picked: [indexes], choice: "you"|"skip"|null }]
  const picks = new Map()
  let qSet = 0, qNote = "", qNoteFrom = "", qSending = false
  for (const f of fields) f.Changed.Connect(() => changed.Fire())

  function picksFor(set) {
    if (qSet !== set.id) {   // another set: start from empty fields
      qSet = set.id
      qNote = ""
      fields.forEach((f) => f.SetText(""))
    }
    let p = picks.get(set.id)
    if (!p) { p = []; picks.set(set.id, p) }
    while (p.length < set.questions.length) p.push({ picked: [], choice: null })
    return p
  }

  function pick(set, n, i) {
    const p = picksFor(set)[n], q = set.questions[n]
    p.choice = null
    if (q.multi) p.picked = p.picked.includes(i) ? p.picked.filter((x) => x !== i) : [...p.picked, i]
    else p.picked = p.picked[0] === i ? [] : [i]
    changed.Fire()
  }
  function choose(set, n, choice) {
    const p = picksFor(set)[n]
    p.choice = p.choice === choice ? null : choice
    if (p.choice) p.picked = []
    changed.Fire()
  }
  async function send(sid, set) {
    const p = picksFor(set)
    const answers = set.questions.map((_, n) => p[n].choice ? { choice: p[n].choice }
      : { picked: p[n].picked, text: fields[n].Text() })
    qSending = true
    changed.Fire()
    const answer = await act(sid, { panel: "questions", action: "send", id: set.id, answers })
    qSending = false
    qNote = answer.text || (answer.ok ? "Sent." : "Not sent.")
    qNoteFrom = "send"
    if (answer.ok) picks.delete(set.id)
    changed.Fire()
  }
  async function simple(sid, panel, action, id) {
    const answer = await act(sid, { panel, action, id })
    if (panel === "questions") { qNote = answer.text || ""; qNoteFrom = action }
    else dNote.set(id, answer.text || "")
    changed.Fire()
  }

  function question(set, n) {
    const q = set.questions[n], p = picksFor(set)[n]
    const options = q.options.map((o, i) => ui.button({
      key: `o${n}-${i}`, text: o.label + (o.recommended ? "  ★" : ""), size: "small",
      variant: p.picked.includes(i) ? "primary" : "outline", help: o.detail || undefined,
      onPress: () => pick(set, n, i),
    }))
    return ui.col(CARD, { key: `q${n}` }, [
      ui.text(`${n + 1}. ${q.title}`, H),
      ui.text(q.question, BODY),
      q.why ? ui.text(q.why, WEAK) : null,
      options.length ? ui.row(ROW, { wrap: true }, options) : null,
      ui.field({ key: `f${n}`, w: "full", editor: fields[n], placeholder: options.length ? "Or say it in your words…" : "Your answer…",
        multiline: true, disabled: Boolean(p.choice) }),
      ui.row(ROW, [
        ui.button({ key: `you${n}`, text: "You decide", size: "small", variant: p.choice === "you" ? "primary" : "ghost-muted",
          onPress: () => choose(set, n, "you") }),
        ui.button({ key: `skip${n}`, text: "Skip", size: "small", variant: p.choice === "skip" ? "primary" : "ghost-muted",
          onPress: () => choose(set, n, "skip") }),
      ]),
    ].filter(Boolean))
  }

  function questionsView(sid, e) {
    const set = e?.data?.questions
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!set) return ui.col(COL, [ui.text("No questions for you in this session.", WEAK),
      qNote ? ui.text(qNote, BODY) : null].filter(Boolean))
    if (set.state === "failed") {
      return ui.col(COL, [
        ui.text("Your answers were not delivered", H),
        ui.text(set.error || "", WEAK),
        ...set.questions.map((q, n) => ui.text(`${n + 1}. ${q.title}: ${set.answered?.[n] ?? ""}`, BODY)),
        ui.row(ROW, [
          ui.button({ key: "resend", text: "Send again", variant: "primary", onPress: () => simple(sid, "questions", "resend", set.id) }),
          ui.button({ key: "drop", text: "Dismiss", variant: "ghost", onPress: () => simple(sid, "questions", "dismiss", set.id) }),
        ]),
        qNote && qNoteFrom !== "send" ? ui.text(qNote, WEAK) : null,   // "they go to the agent…" no longer holds
      ].filter(Boolean))
    }
    return ui.col(COL, [
      ui.text(`${set.questions.length} question${set.questions.length === 1 ? "" : "s"} for you`, WEAK),
      ...set.questions.map((_, n) => question(set, n)),
      ui.row(ROW, [
        ui.button({ key: "send", text: "Send answers", variant: "primary", loading: qSending, onPress: () => send(sid, set) }),
        ui.button({ key: "dismiss", text: "Dismiss", variant: "ghost", onPress: () => simple(sid, "questions", "dismiss", set.id) }),
      ]),
      qNote ? ui.text(qNote, WEAK) : null,
    ].filter(Boolean))
  }

  // ---------------------------------------------------------------- Message drafts

  const draftFields = Array.from({ length: MAX_DRAFTS }, () => ctx.CreateEditor(""))
  const draftSlot = new Map()   // draft id -> { field, text it was filled with }
  const dNote = new Map()
  function fieldFor(d) {
    let slot = draftSlot.get(d.id)
    if (!slot) {
      const used = new Set([...draftSlot.values()].map((s) => s.field))
      const field = draftFields.find((f) => !used.has(f)) ?? draftFields[0]
      slot = { field, text: null }
      draftSlot.set(d.id, slot)
    }
    if (slot.text !== d.text) {   // a new draft, or the agent rewrote it (Shorter)
      slot.text = d.text
      slot.field.SetText(d.text)
    }
    return slot.field
  }
  for (const f of draftFields) f.Changed.Connect(() => changed.Fire())
  const BUSY = { staging: "Staging…", shortening: "Shortening…" }

  function draftsView(sid, e) {
    const list = e?.data?.drafts ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!list.length) return ui.col(COL, [ui.text("No message drafts in this session.", WEAK)])
    const live = new Set(list.map((d) => d.id))
    for (const id of draftSlot.keys()) if (!live.has(id)) draftSlot.delete(id)
    return ui.col(COL, list.slice(0, MAX_DRAFTS).map((d) => {
      const field = fieldFor(d)
      const status = BUSY[d.state] || (d.state === "staged" ? "Staged in Slack" : d.state === "failed" ? `Not staged: ${d.error}` : "")
      return ui.col(CARD, { key: `d${d.id}` }, [
        ui.text(d.title, H),
        ui.text(`To ${d.target}`, WEAK),
        d.note ? ui.text(d.note, WEAK) : null,
        ui.field({ key: `df${d.id}`, w: "full", editor: field, multiline: true, readOnly: Boolean(BUSY[d.state]) }),
        ui.row(ROW, { wrap: true }, [
          ui.button({ key: `stage${d.id}`, text: "Stage", variant: "primary", size: "small", disabled: Boolean(BUSY[d.state]),
            onPress: async () => { dNote.set(d.id, (await act(sid, { panel: "drafts", action: "stage", id: d.id, text: field.Text() })).text || ""); changed.Fire() } }),
          ui.button({ key: `short${d.id}`, text: "Shorter", variant: "outline", size: "small", disabled: Boolean(BUSY[d.state]),
            onPress: async () => { dNote.set(d.id, (await act(sid, { panel: "drafts", action: "shorten", id: d.id, text: field.Text() })).text || ""); changed.Fire() } }),
          ui.button({ key: `done${d.id}`, text: "Done", variant: "ghost", size: "small",
            onPress: () => simple(sid, "drafts", "done", d.id) }),
        ]),
        status ? ui.text(status, WEAK) : null,
        d.link ? ui.markdown({ source: `[Open in Slack](${d.link})`, size: "small" }) : null,
        dNote.get(d.id) ? ui.text(dNote.get(d.id), WEAK) : null,
      ].filter(Boolean))
    }))
  }

  // ---------------------------------------------------------------- Plan

  function planView(sid, e) {
    const p = e?.data?.plan
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!p) return ui.col(COL, [ui.text("No plan for this session yet.", WEAK)])
    return ui.col(COL, [
      p.objective ? ui.text(p.objective, H) : null,
      ui.text(`${p.done} of ${p.total} done · ${p.source}`, WEAK),
      p.revision ? ui.text(p.revision, WEAK) : null,
      ...p.steps.map((s, n) => ui.row({ gap: 8, w: "full" }, { key: `s${n}` }, [
        ui.text(MARK[s.status] ?? "·", { size: 13, weight: "semibold", color: MARK_COLOR[s.status] ?? "text-weak", w: 14 }),
        ui.col({ gap: 2, grow: 1, shrink: true }, [
          ui.text(s.title, BODY, { color: s.status === "done" || s.status === "dropped" ? "text-weak" : "text-base" }),
          s.note ? ui.text(s.note, WEAK, { color: "status-danger" }) : null,
          s.activity ? ui.text(s.activity, WEAK, { truncate: true }) : null,
        ].filter(Boolean)),
        s.time ? ui.text(s.time, WEAK) : null,
      ].filter(Boolean))),
    ].filter(Boolean))
  }

  // ---------------------------------------------------------------- Sign-in

  const codeFields = new Map()   // pane -> editor for a pasted code
  const sNote = new Map()
  const codeField = (pane) => {
    if (!codeFields.has(pane)) {
      const f = ctx.CreateEditor("")
      f.Changed.Connect(() => changed.Fire())
      codeFields.set(pane, f)
    }
    return codeFields.get(pane)
  }
  async function signinAct(sid, pane, action, text) {
    sNote.set(pane, "…")
    changed.Fire()
    const answer = await act(sid, { panel: "signin", action, pane, text })
    sNote.set(pane, answer.text || "")
    if (answer.ok && action === "paste") codeField(pane).SetText("")
    changed.Fire()
  }

  function signinView(sid, e) {
    const list = e?.data?.signins ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!list.length) return ui.col(COL, [ui.text("No sign-in waiting in this session.", WEAK)])
    return ui.col(COL, list.map((s) => ui.col(CARD, { key: `si${s.pane}` }, [
      ui.text(s.caption || "Sign in", H),
      ui.markdown({ source: `[Open the sign-in page](${s.url})`, size: "small" }),
      s.code ? ui.text(`Code: ${s.code}`, { size: 16, weight: "semibold", selectable: true }) : null,
      s.hint ? ui.text(s.hint, WEAK) : null,
      s.paste ? ui.field({ key: `code${s.pane}`, w: "full", editor: codeField(s.pane), placeholder: "Paste the code from the page…" })
        : null,
      ui.row(ROW, [
        s.paste ? ui.button({ key: `send${s.pane}`, text: "Send code", variant: "primary", size: "small",
          onPress: () => signinAct(sid, s.pane, "paste", codeField(s.pane).Text()) }) : null,
        ui.button({ key: `cancel${s.pane}`, text: "Cancel sign-in", variant: "ghost", size: "small",
          onPress: () => signinAct(sid, s.pane, "cancel") }),
      ].filter(Boolean)),
      sNote.get(s.pane) ? ui.text(sNote.get(s.pane), WEAK) : null,
    ].filter(Boolean))))
  }

  // ---------------------------------------------------------------- Dagu

  const DAGU_TONE = { waiting: "status-warning", failed: "status-danger", aborted: "status-danger", rejected: "status-danger",
    error: "status-danger", succeeded: "status-success" }
  function daguView(sid, e) {
    const runs = e?.data?.dagu ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!runs.length) return ui.col(COL, [ui.text("No Dagu runs beside this session.", WEAK)])
    return ui.col(COL, runs.map((r) => ui.col(CARD, { key: `dg${r.id}` }, [
      ui.row({ gap: 8, w: "full" }, [
        ui.text(r.name, H, { grow: 1, shrink: true }),
        ui.text(r.state || "starting", { size: 12, weight: "semibold", color: DAGU_TONE[r.state] ?? "text-weak" }),
        r.ended ? ui.button({ key: `dx${r.id}`, text: "Put away", variant: "ghost", size: "small",
          onPress: () => simple(sid, "dagu", "dismiss", r.id) }) : null,
      ].filter(Boolean)),
      r.total ? ui.text(`${r.done ?? 0} of ${r.total} steps done${r.step ? ` · ${r.step}` : ""}`, WEAK) : null,
      r.state === "waiting" ? ui.text("Waits for you: approve or answer it in Dagu's page.", BODY) : null,
      ui.markdown({ source: `[Open in Dagu](${r.path})`, size: "small" }),   // /apps/<port>/…: the page's own origin
    ].filter(Boolean))))
  }

  // ---------------------------------------------------------------- Score

  const signed = (n) => (n > 0 ? `+${n}` : `${n}`)
  function scoreView(sid, e) {
    const sc = e?.data?.score
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!sc) return ui.col(COL, [ui.text("This session is not scored.", WEAK)])
    return ui.col(COL, [
      ui.row({ gap: 10 }, [
        ui.text(`${sc.total}`, { size: 28, weight: "semibold" }),
        ui.text(`${signed(sc.delta24h)} in 24 h`, { size: 13, color: sc.delta24h < 0 ? "status-danger" : "text-weak" }),
      ]),
      !sc.beat ? ui.text("No current beat: −10 until there is one.", WEAK, { color: "status-danger" }) : null,
      sc.idle ? ui.text(`${sc.idle} idle steps`, WEAK) : null,
      ...sc.groups.map((g, gi) => ui.col({ gap: 6, w: "full" }, { key: `g${gi}` }, [
        ui.text(g.title, { size: 12, weight: "semibold", color: "text-weak" }),
        ...g.cards.map((c, ci) => ui.col(CARD, { key: `c${gi}-${ci}` }, [
          ui.row({ gap: 8, w: "full" }, [
            c.url ? ui.markdown({ source: `[${c.name}](${c.url})`, size: "small", grow: 1 }) : ui.text(c.name, BODY, { grow: 1 }),
            ui.text(c.score == null ? "–" : `${c.score}`, { size: 13, weight: "semibold", color: c.low ? "status-danger" : "text-base" }),
          ]),
          c.next ? ui.text(`Next: ${c.next}`, WEAK) : null,
          c.waiting ? ui.text(`Waiting: ${c.waiting}`, WEAK) : null,
          c.hint ? ui.text(c.hint, WEAK) : null,
        ].filter(Boolean))),
      ])),
    ].filter(Boolean))
  }

  // ---------------------------------------------------------------- Side panes

  // A tmux pane beside the agent that asks to be shown here (`tmux set -p @dock_title TITLE`, e.g. the experiment
  // pane): on OpenCode's page it would sit hidden behind it. Its screen as the Tower read it, colours kept.
  // Its widest line fits the panel: the code font is about 0.6 of its size wide; under 8 pt it scrolls sideways.
  const fit = (p, width) => {
    const cols = Math.max(40, ...p.lines.map((segs) => segs.reduce((n, x) => n + x.text.length, 0)))
    return Math.max(8, Math.min(12, Math.floor(((width || 600) - 56) / cols / 0.6 * 2) / 2))
  }
  function panesView(sid, e, props) {
    const list = e?.data?.panes ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!list.length) return ui.col(COL, [ui.text("No side panes in this session's tab.", WEAK)])
    return ui.col(COL, list.map((p) => {
      const size = fit(p, props?.width)
      return ui.col({ gap: 6, w: "full" }, { key: `p${p.pane}` }, [
        list.length > 1 ? ui.text(p.title, H) : null,
        ui.box({ w: "full", pad: 10, fill: "surface-1", scrollX: true }, [
          ui.col({ gap: 0 }, p.lines.map((segs, n) => segs.length
            ? ui.rich(segs.map((x) => ({ ...x, mono: true })), { size, wrap: false, mono: true, key: `l${n}` })
            : ui.text(" ", { size, mono: true, key: `l${n}` }))),
        ]),
      ].filter(Boolean))
    }))
  }

  // ---------------------------------------------------------------- Panels and pills

  const editorsOf = (id) => id === "questions" ? fields : id === "drafts" ? draftFields : id === "signin" ? [...codeFields.values()] : []
  // has(data): offered only while it has something (sign-in, Dagu, score); without it, always.
  const panel = (id, title, icon, order, draw, has, tabTitle) => ctx.AddPanel({
    id, title, icon, order, tabTitle,
    mobile: { title, order: 50 + order, kind: "menu", icon },
    enabled: has ? (sid) => { changed.Version(); const d = stateOf(sid)?.data; return Boolean(d && has(d)) } : undefined,
    render: (view, props) => {
      const e = stateOf(props.sessionId)
      const fieldsVersion = editorsOf(id).map((f) => f.Version()).join(".")
      // As wide as the dock and no wider: a column sized to its longest line never wraps it.
      return view.Memo(id, `${props.sessionId}:${changed.Version()}:${fieldsVersion}:${props.width}`, () =>
        ui.box({ w: props.width || "full", maxW: props.width || undefined }, [draw(props.sessionId, e, props)]))
    },
  })
  panel("questions", "Questions", "question", 1, questionsView)
  panel("drafts", "Message drafts", "draft", 2, draftsView)
  panel("plan", "Plan", "plan", 3, planView)
  panel("signin", "Sign-in", "key", 4, signinView, (d) => d.signins?.length)
  panel("dagu", "Dagu", "flow", 5, daguView, (d) => d.dagu?.length)
  panel("score", "Score", "score", 6, scoreView, (d) => d.score)
  panel("panes", "Side panes", "table", 7, panesView, (d) => d.panes?.length, (sid) => {
    const list = stateOf(sid)?.data?.panes ?? []
    return list.length === 1 ? list[0].title : "Side panes"
  })

  const open = (id) => Layout.OpenPanel(id)
  const narrow = () => { try { return Boolean(Layout.Narrow?.()) } catch { return false } }   // a phone: short pill labels
  ctx.AddComposerPill({
    id: "questions", order: 3,
    show: (props) => {
      const set = stateOf(props.sessionId)?.data?.questions
      if (!set) return null
      const n = set.questions.length
      return set.state === "failed" ? { label: "Answers not delivered", tone: "danger", icon: "question" }
        : { label: `${n} question${n === 1 ? "" : "s"} for you`, tone: "warning", icon: "question" }
    },
    run: () => open("questions"),
  })
  ctx.AddComposerPill({
    id: "drafts", order: 4,
    show: (props) => {
      const n = stateOf(props.sessionId)?.data?.drafts?.length ?? 0
      return n ? { label: `${n} message draft${n === 1 ? "" : "s"}`, tone: "accent", icon: "draft" } : null
    },
    run: () => open("drafts"),
  })
  ctx.AddComposerPill({
    id: "signin", order: 2,
    show: (props) => {
      const n = stateOf(props.sessionId)?.data?.signins?.length ?? 0
      return n ? { label: n === 1 ? "Sign-in waiting" : `${n} sign-ins waiting`, tone: "warning", icon: "key" } : null
    },
    run: () => open("signin"),
  })
  ctx.AddComposerPill({
    id: "dagu", order: 5,
    show: (props) => {
      const runs = stateOf(props.sessionId)?.data?.dagu ?? []
      const waits = runs.find((r) => r.state === "waiting")
      const failed = runs.find((r) => DAGU_TONE[r.state] === "status-danger")
      if (waits) return { label: narrow() ? "Dagu" : "Dagu waits for you", title: `${waits.name} waits for you`, tone: "warning", icon: "flow" }
      if (failed) return { label: `Dagu run ${failed.state}`, title: `${failed.name} ${failed.state}`, tone: "danger", icon: "flow" }
      const going = runs.filter((r) => !r.ended).length
      return going ? { label: `Dagu: ${going} running`, tone: "accent", icon: "flow" } : null
    },
    run: () => open("dagu"),
  })
  ctx.AddComposerPill({
    id: "score", order: 6,
    show: (props) => {
      const sc = stateOf(props.sessionId)?.data?.score
      return sc ? { label: narrow() ? `${sc.total}` : `Score ${sc.total}`, title: `Score ${sc.total}, ${signed(sc.delta24h)} in 24 h`, tone: sc.delta24h < 0 ? "danger" : "success", icon: "score" }
        : null
    },
    run: () => open("score"),
  })
  // What the agent waits for, when no question set or sign-in already says it.
  ctx.AddComposerPill({
    id: "needs", order: 1,
    show: (props) => {
      const d = stateOf(props.sessionId)?.data
      if (!d?.needs || d.questions?.state === "open" || d.signins?.length) return null
      const text = d.needs.length > 40 ? `${d.needs.slice(0, 39)}…` : d.needs
      return { label: narrow() ? "Needs you" : `Needs you: ${text}`, title: `Needs you: ${d.needs}`, tone: "warning", icon: "bell" }
    },
    run: () => open("plan"),
  })
})
