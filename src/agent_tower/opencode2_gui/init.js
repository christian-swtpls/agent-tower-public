// The Tower's side panels in OpenCode 2's own dock: Plan (side-plan), and while they have something, Questions
// (ask_user), Message drafts (draft_message), a Sign-in (agent-tower qr), the session's Dagu runs and its Score, drawn by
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
        if (data && answered(e.data, data) && sid === shown) closeQuestions()
        e.data = data
        e.error = error
        changed.Fire()
      }
    } finally {
      e.busy = false
      e.at = Date.now()
    }
  }
  // A question set that was open is answered (here, in the browser's panel or on the phone) or dismissed: its tab has
  // nothing left to do, so it closes. Not one whose answers could not be delivered: that one offers Send again. Only for
  // the session on screen: the layout is the window's.
  let shown = ""
  const answered = (before, now) => before?.questions?.state === "open" && !["open", "failed"].includes(now.questions?.state)
  function closeQuestions() {
    qNote = ""
    try { Layout.ClosePanel("questions") } catch {}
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
    ])
  }
  // Pinned under the questions, so Send is in reach however long the list.
  function questionsFoot(sid, e) {
    const set = e?.data?.questions
    if (e?.error || !set || set.state === "failed") return null
    const p = picksFor(set)
    const done = set.questions.filter((_, n) => p[n].choice || p[n].picked.length || fields[n].Text().trim()).length
    return ui.col({ w: "full", gap: 6 }, [
      ui.row(ROW, { w: "full", align: "center" }, [
        ui.button({ key: "send", text: "Send answers", variant: "primary", loading: qSending, onPress: () => send(sid, set) }),
        ui.button({ key: "dismiss", text: "Dismiss", variant: "ghost", onPress: () => simple(sid, "questions", "dismiss", set.id) }),
        ui.row({ grow: 1 }, []),
        ui.text(`${done} of ${set.questions.length} answered`, WEAK),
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
  // A Stage or Shorter the Tower took shows as the draft's state ("Staging…", then "Staged in Slack" or why not), so
  // only a refusal keeps a note: a kept "Staging: the agent gets it…" outlived the stage (the agent rewrote the draft
  // instead, and the panel still said it was on its way).
  async function press(sid, d, action, field) {
    const res = await act(sid, { panel: "drafts", action, id: d.id, text: field.Text() })
    if (res.ok) dNote.delete(d.id)
    else dNote.set(d.id, res.text || res.error || "The Tower did not take it.")
    changed.Fire()
  }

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
            onPress: () => press(sid, d, "stage", field) }),
          ui.button({ key: `short${d.id}`, text: "Shorter", variant: "outline", size: "small", disabled: Boolean(BUSY[d.state]),
            onPress: () => press(sid, d, "shorten", field) }),
          ui.button({ key: `done${d.id}`, text: "Done", variant: "ghost", size: "small",
            onPress: () => simple(sid, "drafts", "done", d.id) }),
        ]),
        status ? ui.text(status, WEAK) : null,
        // Open in Slack: the draft's conversation (its thread once staged), as the browser's panel offers it.
        d.open_link ? ui.markdown({ source: `[${d.state === "staged" ? "Open draft in Slack" : "Open in Slack"}](${d.open_link})`, size: "small" }) : null,
        dNote.get(d.id) ? ui.text(dNote.get(d.id), WEAK) : null,
      ].filter(Boolean))
    }))
  }

  // ---------------------------------------------------------------- Plan

  // Planning is off unless turned on here (config.planning): off, no steps are kept or shown and agents send none.
  let pNote = ""
  async function planning(sid, on) {
    const answer = await act(sid, { panel: "plan", action: on ? "start" : "stop" })
    pNote = answer.text || ""
    changed.Fire()
  }
  const nNote = new Map()   // session -> why Done didn't take
  async function needDone(sid, need) {
    const answer = await act(sid, { panel: "plan", action: "done", need })
    if (answer.ok) nNote.delete(sid); else nNote.set(sid, answer.text || "")
    changed.Fire()
  }
  function planView(sid, e) {
    const p = e?.data?.plan
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    const on = e?.data?.planning
    const toggle = ui.row(ROW, { wrap: true }, [
      ui.button({ key: "planning", text: on ? "Stop planning" : "Start planning", variant: on ? "ghost" : "primary",
        size: "small", help: on ? "No more step lists from this session" : "The agent sends its step list and keeps it current",
        onPress: () => planning(sid, !on) }),
    ])
    const note = pNote ? ui.text(pNote, WEAK) : null
    // The "Needs you" pill opens this panel: say here what the session waits for, planning on or off. A pane of the tab
    // that asks is answered in that pane; what the agent itself waits for has Done (clears that and tells the agent),
    // shown as well while a pane asks. Done sends the text it showed: if the agent changed it meanwhile, nothing clears.
    const d = e?.data ?? {}
    const mine = d.agent_needs, pane = d.needs_pane ? d.needs : null
    const needs = d.needs ? ui.col(CARD, { key: "needs" }, [
      ui.text("Needs you", { size: 12, weight: "semibold", color: "status-warning" }),
      pane ? ui.text(pane, BODY) : null,
      pane ? ui.text("A pane of this tab asks: answer it there.", WEAK) : null,
      mine && mine !== pane ? ui.text(mine, BODY) : null,
      mine && mine !== pane ? ui.row(ROW, { wrap: true }, [ui.button({ key: "needsdone", text: "Done", size: "small",
        variant: "primary", help: "What the session waits for is done: clears it and tells the agent",
        onPress: () => needDone(sid, mine) })]) : null,
      nNote.get(sid) ? ui.text(nNote.get(sid), WEAK) : null,
    ].filter(Boolean)) : null
    if (!on) return ui.col(COL, [needs, ui.text("Planning is off for this session.", WEAK), toggle, note].filter(Boolean))
    if (!p) return ui.col(COL, [needs, ui.text("No plan for this session yet.", WEAK), toggle, note].filter(Boolean))
    return ui.col(COL, [
      needs,
      p.objective ? ui.text(p.objective, H) : null,
      // "agent_status_update · 07:24" is how the plan was sent: a tool name means nothing to a reader.
      ui.text(`${p.done} of ${p.total} done · ${String(p.source || "").replace(/^[a-z]+(_[a-z]+)+ · /, "updated ")}`, WEAK),
      p.revision ? ui.text(p.revision, WEAK) : null,
      ...p.steps.map((s, n) => ui.row({ gap: 8, w: "full" }, { key: `s${n}` }, [
        ui.text(MARK[s.status] ?? "·", { size: 13, weight: "semibold", color: MARK_COLOR[s.status] ?? "text-weak", w: 14 }),
        ui.col({ gap: 2, grow: 1, shrink: true }, [
          ui.text(s.title, BODY, { color: s.status === "done" || s.status === "dropped" ? "text-weak" : "text-base" }),
          s.note ? ui.text(s.note, WEAK, { color: "status-danger" }) : null,
          s.activity ? ui.text(s.activity, WEAK, { truncate: true }) : null,
        ].filter(Boolean)),
        s.time ? ui.text(s.time, WEAK, { shrink: false }) : null,   // shrunk, "8m" was cut to "8r"
      ].filter(Boolean))),
      toggle, note,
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

  // The sign-in page's QR code, for a phone: text in half blocks (dock.qr_lines), light on the dark panel. As large as
  // the panel allows; none when it would be too small to scan (a phone shows the link anyway).
  const MONO_W = 0.6   // a monospace character's width, in font sizes
  function qrView(s, width) {
    const cols = s.qr?.[0]?.length ?? 0
    if (!cols) return null
    const size = Math.min(10, Math.floor(((width || 360) - 64) / (cols * MONO_W)))
    if (size < 4) return null
    return ui.col({ gap: 0 }, { key: `qr${s.pane}` }, s.qr.map((line, n) =>
      ui.text(line, { size, mono: true, wrap: false, color: "text-strong", key: `q${n}` })))
  }

  function signinView(sid, e, props) {
    const list = e?.data?.signins ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!list.length) return ui.col(COL, [ui.text("No sign-in waiting in this session.", WEAK)])
    return ui.col(COL, list.map((s) => ui.col(CARD, { key: `si${s.pane}` }, [
      ui.text(s.caption || "Sign in", H),
      ui.markdown({ source: `[Open the sign-in page](${s.url})`, size: "small" }),
      qrView(s, props?.width),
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

  const System = ctx.GetService("System")
  // OpenCode opens only full http(s) addresses and tells a plugin no page address: a Tower path goes out under a
  // placeholder host, and the Tower's script in the page (opencode2_tools.js ownLinks) puts the page's origin in.
  const TOWER = "http://tower.invalid"
  const openWeb = (path) => System.OpenExternal(/^https?:/.test(path) ? path : TOWER + path)
  const DAGU_FAILED = ["failed", "rejected", "error"]   // as the terminal's dagu-panel.js RED
  const DAGU_TONE = { waiting: "status-warning", failed: "status-danger", aborted: "status-danger", rejected: "status-danger",
    error: "status-danger", succeeded: "status-success", running: "text-interactive" }
  const STEP_TONE = { succeeded: "text-weak", skipped: "text-weak", partially_succeeded: "status-warning", running: "text-base",
    waiting: "status-warning", failed: "status-danger", aborted: "status-danger", rejected: "status-danger", error: "status-danger",
    not_started: "text-weak" }
  // rounded first, then split: 299.6 s is "5m 0s", not "4m 60s"
  const secs = (t) => {
    if (t == null) return ""
    const s = Math.round(t), m = Math.round(t / 60)
    return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`
  }
  // per run: the note under it, the step whose log is open and that log, a stop that waits for the second tap
  const gNote = new Map(), gLog = new Map(), gSure = new Map()
  async function daguAct(sid, r, action, step) {
    const answer = await act(sid, { panel: "dagu", action, id: r.id, step })
    if (action === "log") gLog.set(r.id, { step, text: answer.ok ? (answer.log || answer.text || "(no output)") : answer.text })
    else gNote.set(r.id, answer.text || "")
    changed.Fire()
  }
  function toggleLog(sid, r, step) {
    if (gLog.get(r.id)?.step === step) { gLog.delete(r.id); changed.Fire(); return }
    gLog.set(r.id, { step, text: "Loading…" })
    changed.Fire()
    daguAct(sid, r, "log", step)
  }
  function stopRun(sid, r) {
    if ((gSure.get(r.id) ?? 0) > Date.now()) { gSure.delete(r.id); daguAct(sid, r, "stop"); return }
    gSure.set(r.id, Date.now() + 4000)
    changed.Fire()
  }
  // Dagu's timeline, as the browser's side panel showed it: one row per step, its bar placed by when it started and as
  // long as it took, in the Tower's colours for Dagu (dagu-panel.js COLORS). What still runs or is still to come gets a
  // faint bar as long as it took last time, one after the other, so the rows also say how far the run has got.
  const BAR = { succeeded: "#81c995", partially_succeeded: "#81c995", running: "#7fb3ff", waiting: "#f5d547",
    failed: "#ff5c57", error: "#ff5c57", rejected: "#ff5c57", aborted: "#ff8bcb", skipped: "#aeb6c2", not_started: "#aeb6c2" }
  const ghost = (color) => ui.hex(`${color}40`)
  const NAME_W = "38%"
  function timeline(r, steps) {
    const started = steps.filter((x) => x.at != null)
    const now = Math.max(0, ...started.map((x) => x.at + (x.took ?? 0)))
    // where each bar sits: [start, length, expected length beyond it]
    const place = new Map()
    let next = now
    for (const x of started) {
      const more = !r.ended && ["running", "waiting"].includes(x.state) && x.last != null ? Math.max(0, x.last - (x.took ?? 0)) : 0
      place.set(x.id, [x.at, x.took ?? 0, more])
      next = Math.max(next, x.at + (x.took ?? 0) + more)
    }
    if (!r.ended) for (const x of steps.filter((x) => x.state === "not_started")) {
      place.set(x.id, [next, 0, x.last ?? 0])
      next += x.last ?? 0
    }
    return { place, span: Math.max(next, now, 1) }
  }
  const scale = (n) => Math.round(n * 1000)   // a share of the track as a whole number for grow
  function track(span, at, color) {
    if (!at) return ui.box({ grow: 1, h: 22 })
    const [start, took, more] = at
    return ui.row({ grow: 1, h: 22, align: "center" }, [
      start > 0 ? ui.box({ grow: scale(start / span) }) : null,
      took > 0 || !more ? ui.box({ grow: scale(took / span), minW: 5, h: 14, radius: 4, fill: ui.hex(color),
        corners: more > 0 ? [4, 0, 0, 4] : undefined }) : null,
      more > 0 ? ui.box({ grow: scale(more / span), minW: 5, h: 14, radius: 4, fill: ghost(color),
        corners: took > 0 ? [0, 4, 4, 0] : undefined }) : null,
      span - start - took - more > 0 ? ui.box({ grow: scale((span - start - took - more) / span) }) : null,
    ].filter(Boolean))
  }
  function stepRow(sid, r, x, i, at, span) {
    const open = gLog.get(r.id)?.step === x.name
    const ahead = x.state === "not_started"
    const when = ahead
      ? (x.last != null ? `last ${secs(x.last)}` : "") + (x.asks ? (x.last != null ? " · asks you" : "asks you") : "")
      : x.state === "waiting" ? "waits for you"
        : [secs(x.took), x.last != null ? `last ${secs(x.last)}` : ""].filter(Boolean).join(" · ")
    return ui.col({ gap: 0, w: "full" }, { key: `st${r.id}-${x.id}` }, [
      ui.row({ gap: 8, w: "full", px: 8, py: 4, align: "center", fill: i % 2 ? "surface-2" : undefined },
        ahead ? {} : { hover: "surface-hover", onPress: () => toggleLog(sid, r, x.name),
          help: open ? "Hide its output" : "Show its last output lines" }, [
          ui.col({ w: NAME_W, gap: 1, shrink: true }, [
            ui.text((ahead ? "" : open ? "▾ " : "▸ ") + x.name, { size: 13, wrap: true, shrink: true,
              weight: x.state === "running" || x.state === "waiting" ? "semibold" : "medium",
              color: ahead ? "text-weak" : STEP_TONE[x.state] === "text-weak" ? "text-base" : STEP_TONE[x.state] }),
            when ? ui.text(when, { size: 11, color: x.asks && ahead || x.state === "waiting" ? "status-warning" : "text-weaker" })
              : null,
          ].filter(Boolean)),
          track(span, at, BAR[x.state] ?? BAR.not_started),
        ]),
      open ? ui.box({ w: "full", pad: 8, fill: "surface-2", scrollX: true, dragAxis: "x" }, [
        ui.text(gLog.get(r.id).text, { size: 11, mono: true, wrap: false, selectable: true }),
      ]) : null,
    ].filter(Boolean))
  }
  function timelineView(sid, r, steps) {
    const { place, span } = timeline(r, steps)
    const ticks = [0, 1, 2, 3].map((n) => secs(span * n / 3))
    return ui.col({ gap: 0, w: "full", fill: "bg-base", radius: 6, clip: 6, py: 4 }, [
      ui.row({ gap: 8, w: "full", px: 8, py: 4 }, [
        ui.box({ w: NAME_W }),
        ui.row({ grow: 1, justify: "between" }, ticks.map((t, n) => ui.text(n ? t : "0s", { size: 11, mono: true,
          color: "text-weaker" }, { key: `tk${n}` }))),
      ]),
      ...steps.map((x, i) => stepRow(sid, r, x, i, place.get(x.id), span)),
    ])
  }
  function daguView(sid, e) {
    const runs = e?.data?.dagu ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!runs.length) return ui.col(COL, [ui.text("No Dagu runs beside this session.", WEAK)])
    return ui.col(COL, runs.map((r) => {
      const steps = r.steps ?? [], q = r.question, ahead = steps.filter((x) => x.state === "not_started")
      const sure = (gSure.get(r.id) ?? 0) > Date.now()
      return ui.col(CARD, { key: `dg${r.id}` }, [
        ui.row({ gap: 8, w: "full" }, [
          ui.text(r.name, H, { grow: 1, shrink: true }),
          // No state yet: opened without --start, the row follows the next run anybody (or the schedule) starts.
          ui.text(r.state || "no run yet", { size: 12, weight: "semibold", color: DAGU_TONE[r.state] ?? "text-weak" }),
          r.ended ? ui.button({ key: `dx${r.id}`, text: "Put away", variant: "ghost", size: "small",
            onPress: () => daguAct(sid, r, "dismiss") }) : null,
        ].filter(Boolean)),
        r.total ? ui.text(`${r.done ?? 0} of ${r.total} steps done`
          + (ahead.length && !r.ended ? ` · ${ahead.length} still to come` : ""), WEAK) : null,
        q ? ui.col({ gap: 6, w: "full", pad: 10, fill: "surface-2" }, [
          ui.text(`${q.name} waits for you`, { ...H, color: "status-warning" }),
          ui.text(q.prompt, BODY),
          q.plain ? ui.row(ROW, { wrap: true }, [
            ui.button({ key: `qy${r.id}`, text: "Yes, go on", variant: "primary", size: "small",
              onPress: () => daguAct(sid, r, "answer", q.step) }),
            ui.button({ key: `qn${r.id}`, text: sure ? "Tap again to stop" : "No, stop the run", variant: "outline", size: "small",
              onPress: () => stopRun(sid, r) }),
          ]) : ui.text("It has fields to fill in: answer it in Dagu's page.", WEAK),
          q.plain && !q.ready ? ui.text("Another step still runs: Dagu takes the answer once it is done.", WEAK) : null,
        ].filter(Boolean)) : null,
        steps.length ? timelineView(sid, r, steps)
          : (r.step && !r.ended ? ui.text(`Now: ${r.step}`, BODY) : null),
        gNote.get(r.id) ? ui.text(gNote.get(r.id), WEAK) : null,
        ui.row(ROW, { wrap: true }, [
          // /apps/<port>/… on the page's own origin. A markdown link to a bare path goes to OpenCode's file opener ("File
          // not found"): open the full URL in a browser tab instead.
          ui.button({ key: `do${r.id}`, text: "Open in Dagu ↗", variant: "ghost", size: "small", onPress: () => openWeb(r.path) }),
          r.state && !r.ended && !q ? ui.button({ key: `ds${r.id}`, text: sure ? "Tap again to stop" : "Stop run", variant: "ghost",
            size: "small", onPress: () => stopRun(sid, r) }) : null,
        ].filter(Boolean)),
      ].filter(Boolean))
    }))
  }

  // ---------------------------------------------------------------- Score

  const signed = (n) => (n > 0 ? `+${n}` : `${n}`)
  const hhmm = (ts) => { const d = new Date(ts * 1000); return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}` }
  // The session's score over the last 24 h, as the browser's score panel drew it (score-panel.js chart): the line the
  // Tower read at even ticks (dock._score_line), its highest and lowest, and the time under the pointer.
  let scoreHover = null, scoreRange = "24"
  const SCORE_RANGES = [["1", "1 h"], ["6", "6 h"], ["24", "24 h"], ["168", "7 d"]]
  const rangeName = (id) => (SCORE_RANGES.find((r) => r[0] === id) ?? SCORE_RANGES[2])[1]
  function scoreChart(line) {
    const v = line.values, lo = Math.min(...v), hi = Math.max(...v), pad = Math.max(1, Math.round((hi - lo) * 0.1))
    const at = (i) => line.from + (line.to - line.from) * i / (v.length - 1)
    const over = scoreHover != null && scoreHover < v.length ? scoreHover : null
    return ui.col({ gap: 4, w: "full" }, [
      ui.segmented({ key: "score-range", value: scoreRange, showLabels: true,
        items: SCORE_RANGES.map(([id, label]) => ({ id, label })),
        onChange: (ev) => { scoreRange = ev?.value ?? "24"; scoreHover = null; changed.Fire() } }),
      ui.row({ w: "full", gap: 8 }, [
        ui.text(over == null ? `${hi} highest · ${lo} lowest` : `${hhmm(at(over))} · ${v[over]}`,
          { size: 11, color: over == null ? "text-weaker" : "text-base", mono: over != null }, { grow: 1 }),
      ]),
      ui.chart({ kind: "line", w: "full", height: 90, range: [lo - pad, hi + pad],
        series: [{ name: "Score", values: v, color: ui.hex("#cfed94") }],
        onHover: (ev) => { scoreHover = ev?.index ?? null; changed.Fire() } }),
      ui.row({ w: "full", justify: "between" }, [
        ui.text(hhmm(line.from), { size: 11, color: "text-weaker" }),
        ui.text("now", { size: 11, color: "text-weaker" }),
      ]),
    ])
  }
  function scoreView(sid, e) {
    const sc = e?.data?.score
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!sc) return ui.col(COL, [ui.text("This session is not scored.", WEAK)])
    // the picked range's line; the change shown beside the total is over the same range
    const line = sc.lines?.[scoreRange] ?? null
    const delta = line?.values?.length ? sc.total - line.values[0] : sc.delta24h
    return ui.col(COL, [
      ui.row({ gap: 10 }, [
        ui.text(`${sc.total}`, { size: 28, weight: "semibold" }),
        ui.text(`${signed(delta)} in ${rangeName(scoreRange)}`, { size: 13, color: delta < 0 ? "status-danger" : "text-weak" }),
      ]),
      !sc.beat ? ui.text("No current beat: −10 until there is one.", WEAK, { color: "status-danger" }) : null,
      sc.idle ? ui.text(`${sc.idle} idle steps`, WEAK) : null,
      line?.values?.length > 1 ? scoreChart(line) : null,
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
  const widest = (lines) => Math.max(40, ...lines.map((segs) => segs.reduce((n, x) => n + x.text.replace(/\s+$/, "").length, 0)))
  const fit = (lines, width) => Math.max(8, Math.min(12, Math.floor(((width || 600) - 56) / widest(lines) / 0.6 * 2) / 2))
  // Too wide for the panel at 10 pt (a phone): drop the columns that are blank on every line beyond two in a row, so a
  // table padded out to a wide terminal keeps its alignment and its last column ("vs ref") in sight.
  const squeeze = (lines) => {
    const rows = lines.map((segs) => segs.map((x) => x.text).join(""))
    const blank = (c) => rows.every((r) => c >= r.length || r[c] === " ")
    const keep = [], width = Math.max(0, ...rows.map((r) => r.length))
    for (let c = 0; c < width; c++) keep[c] = !(blank(c) && c >= 2 && blank(c - 1) && blank(c - 2))
    return lines.map((segs) => {
      let c = 0
      return segs.map((x) => ({ ...x, text: [...x.text].filter(() => keep[c++] !== false).join("") })).filter((x) => x.text)
    })
  }
  function panesView(sid, e, props) {
    const list = e?.data?.panes ?? []
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!list.length) return ui.col(COL, [ui.text("No side panes in this session's tab.", WEAK)])
    return ui.col(COL, list.map((raw) => {
      const p = fit(raw.lines, props?.width) < 10 ? { ...raw, lines: squeeze(raw.lines) } : raw
      const size = fit(p.lines, props?.width)
      return ui.col({ gap: 6, w: "full" }, { key: `p${p.pane}` }, [
        list.length > 1 ? ui.text(p.title, H) : null,
        ui.box({ w: "full", pad: 10, fill: "surface-1", scrollX: true, dragAxis: "x" }, [
          ui.col({ gap: 0 }, p.lines.map((segs, n) => segs.length
            ? ui.rich(segs.map((x) => ({ ...x, mono: true })), { size, wrap: false, mono: true, key: `l${n}` })
            : ui.text(" ", { size, mono: true, key: `l${n}` }))),
        ]),
      ].filter(Boolean))
    }))
  }

  // ---------------------------------------------------------------- My Chrome (OpenCode Browse)

  // The Chrome on the user's own computer: the browse extension there connects to browse's relay in the tower
  // (docs/opencode.md, "Your own Chrome"). Not set up: the steps and Pair. Pairing: the code and the address to enter.
  // Connected: the browsers, the agents' tabs (one waiting for the user first) and the tabs the user lent.
  let bNote = "", bBusy = ""
  async function browseAct(sid, action, id) {
    bBusy = `${action}:${id ?? ""}`
    changed.Fire()
    const answer = await act(sid, { panel: "browse", action, id })
    bBusy = ""
    bNote = answer.text || ""
    changed.Fire()
  }
  const STATE = (b) => !b.relay ? ["relay not running", "status-danger"] : b.connected ? ["connected", "status-success"]
    : b.pairing ? ["waiting for your Chrome", "status-warning"] : ["not connected", "status-danger"]
  const btn = (sid, key, text, action, id, variant = "outline") => ui.button({ key, text, size: "small", variant,
    loading: bBusy === `${action}:${id ?? ""}`, onPress: () => browseAct(sid, action, id) })
  // A copy button beside a value: OpenCode's own copy icon, "Copied" for a moment after the press.
  let copied = ""
  const copyBtn = (key, text) => ui.button({ key: `cp${key}`, icon: "copy", size: "small", variant: "ghost", label: "Copy",
    help: copied === key ? "Copied" : "Copy", helpOpen: copied === key || undefined, onPress: () => {
      System.CopyText(text)
      copied = key
      changed.Fire()
      task.spawn(async () => { await task.wait(1.5); if (copied === key) { copied = ""; changed.Fire() } })
    } })
  const valueRow = (key, text, look) => ui.row({ gap: 6, w: "full", align: "center" }, [
    ui.text(text, { ...look, selectable: true, grow: 1, shrink: true }), copyBtn(key, text)])
  const ADDRESS_HINT = (port) => `<host's tailnet name>:${port || 19988}`

  function browseView(sid, e) {
    const b = e?.data?.browse
    if (e?.error) return ui.col(COL, [ui.text(e.error, WEAK)])
    if (!b) return ui.col(COL, [ui.text("browse isn't installed in this tower.", WEAK)])
    const [word, tone] = STATE(b)
    const head = ui.row({ gap: 8, w: "full" }, [
      ui.text("Your Chrome", H, { grow: 1 }),
      ui.text(word, { size: 12, weight: "semibold", color: tone }),
    ])
    const note = bNote ? ui.text(bNote, WEAK) : null
    // What stands in the way, each with its fix (dock.browse_problems): a port that differs outside, versions that
    // don't match, a refused pairing, the relay down.
    const issues = (b.problems ?? []).map((text, n) => ui.text(text, { ...BODY, color: "status-warning", key: `bp${n}` }))
    if (b.pairing) {
      return ui.col(COL, [head, ...issues,
        ui.col(CARD, [
          ui.text("Enter these in the extension", H),
          ui.text("Extensions menu → browse → Options → Pair with a code", WEAK),
          valueRow("code", b.pairing.code, { size: 24, weight: "semibold", mono: true }),
          ui.text(`One use, valid for ${b.pairing.minutes ?? 10} more min`, WEAK),
          ui.text("Relay address", { size: 12, weight: "semibold", color: "text-weak" }),
          b.address ? valueRow("address", b.address, { size: 13, mono: true, wrap: true })
            : ui.text(ADDRESS_HINT(b.port), { size: 13, mono: true, selectable: true, wrap: true, shrink: true }),
          b.address ? null : ui.text("Set it in ~/.config/agent-tower/browse-address (or TOWER_BROWSE_ADDRESS) to show it here.", WEAK),
        ].filter(Boolean)),
        ui.row(ROW, [btn(sid, "bnew", "New code", "pair"), btn(sid, "bcancel", "Cancel", "cancel", undefined, "ghost")]),
        note,
      ].filter(Boolean))
    }
    if (!b.connected) {
      const step = (n, done, title, rest) => ui.row({ gap: 8, w: "full" }, { key: `bs${n}` }, [
        ui.text(done ? "✓" : `${n}`, { size: 13, weight: "semibold", color: done ? "status-success" : "text-weak", w: 14 }),
        ui.col({ gap: 3, grow: 1, shrink: true }, [ui.text(title, BODY), ...rest]),
      ])
      return ui.col(COL, [head, ...issues,
        ui.text("Lets this session open and drive tabs in the Chrome on your own computer. Logins stay yours: the agent hands them back to you.", WEAK),
        ui.col(CARD, [
          ui.text("Setup, once per tower", { size: 12, weight: "semibold", color: "text-weak" }),
          step(1, b.relay, "Relay running in the tower", [ui.text(b.relay ? `port ${b.port || 19988}, published on the host as the same port` : "start it: the tower's TOWER_BROWSE is off, or browse failed", WEAK)]),
          step(2, false, "Reachable on your tailnet", [ui.text("on the host:", WEAK), valueRow("serve", `tailscale serve --bg --tcp ${b.port || 19988} tcp://127.0.0.1:${b.port || 19988}`, { size: 12, mono: true, wrap: true, color: "text-weak" })]),
          step(3, false, "browse extension in your Chrome", [ui.row(ROW, [ui.button({ key: "bstore", text: "Open Chrome Web Store ↗", size: "small", variant: "outline", onPress: () => openWeb(b.store) })])]),
          step(4, false, "Pair it", [ui.row(ROW, [btn(sid, "bpair", "Pair my Chrome", "pair", undefined, "primary")])]),
        ]),
        note,
      ].filter(Boolean))
    }
    const agentTabs = b.tabs.filter((t) => !t.lent), lent = b.tabs.filter((t) => t.lent)
    const tabRow = (t, extra) => ui.col({ gap: 3, w: "full" }, { key: `bt${t.id}` }, [
      ui.row({ gap: 8, w: "full" }, [
        ui.text(t.title, BODY, { grow: 1, truncate: true }),
        t.handoff ? ui.text("waiting for you", { size: 12, weight: "semibold", color: "status-warning" })
          : t.busy ? ui.text("agent working", { size: 12, color: "text-interactive" }) : null,
        extra,
      ].filter(Boolean)),
      t.handoff ? ui.row({ gap: 8, w: "full" }, [ui.text(t.handoff, WEAK, { grow: 1 }), t.id ? btn(sid, `bshow${t.id}`, "Show", "show", t.id) : null].filter(Boolean)) : null,
    ].filter(Boolean))
    return ui.col(COL, [head, ...issues,
      ui.col(CARD, b.browsers.length ? b.browsers.map((br) => ui.row({ gap: 8, w: "full" }, { key: `bb${br.id || br.name}` }, [
        ui.text(br.name, BODY, { grow: 1 }),
        br.id ? btn(sid, `bun${br.id}`, "Unpair", "unpair", br.id, "ghost") : null,
      ].filter(Boolean))) : [ui.text("Connected", BODY)]),
      ui.text("Agent tabs in your Chrome", { size: 12, weight: "semibold", color: "text-weak" }),
      ui.col(CARD, agentTabs.length ? [
        ...[...agentTabs].sort((x, y) => Boolean(y.handoff) - Boolean(x.handoff)).map((t) => tabRow(t, null)),
        ui.row({ gap: 8, w: "full" }, [ui.text("Idle tabs close after 10 min", WEAK, { grow: 1 }), btn(sid, "ball", "Close all", "close", "all")]),
      ] : [ui.text("None open. Ask: \"open … in my browser\".", WEAK)]),
      lent.length ? ui.text("Tabs you lent (toolbar button on)", { size: 12, weight: "semibold", color: "text-weak" }) : null,
      lent.length ? ui.col(CARD, lent.map((t) => tabRow(t, t.id ? btn(sid, `bback${t.id}`, "Take back", "takeback", t.id) : null))) : null,
      ui.row(ROW, [btn(sid, "bpair2", "Pair another browser", "pair", undefined, "ghost")]),
      note,
    ].filter(Boolean))
  }

  // ---------------------------------------------------------------- Panels and pills

  const editorsOf = (id) => id === "questions" ? fields : id === "drafts" ? draftFields : id === "signin" ? [...codeFields.values()] : []
  // Room below the last field on a phone while one is typed into: it can scroll up above the on-screen keyboard.
  const KEYBOARD = 320
  const typing = (id) => editorsOf(id).some((f) => { try { return Boolean(f.Focused?.()) } catch { return false } })
  // has(data): offered only while it has something (all but Plan); without it, always.
  // foot(sid, e): a row pinned under the scrolling part, always in reach (the Questions' Send answers).
  // On a phone a panel replaces the chat ("menu", as OpenCode's own Media panel); the page shows OpenCode's
  // Session | Changes | More bar meanwhile (opencode2_tools.js): Session is the way back. ("drawer" stacked a second copy
  // of the panel as a sheet over the first when it was opened from More.)
  // What each panel is, in OpenCode's panel list (without one it shows the plugin's description for every panel).
  const DESCRIPTIONS = {
    questions: "Answer the session's open decisions",
    drafts: "Messages the session drafted for you",
    plan: "The session's steps and where it is",
    signin: "A sign-in that waits on you",
    dagu: "Dagu runs the session started",
    score: "The session's score and its cards",
    panes: "Live tables the session keeps beside it",
    browse: "Your own Chrome, through browse",
  }
  const panel = (id, title, icon, order, draw, has, tabTitle, foot) => ctx.AddPanel({
    id, title, icon, order, tabTitle, description: DESCRIPTIONS[id],
    mobile: { title, order: 50 + order, kind: "menu", icon },
    enabled: has ? (sid) => { changed.Version(); const d = stateOf(sid)?.data; return Boolean(d && has(d)) } : undefined,
    render: (view, props) => {
      shown = props.sessionId || shown
      const e = stateOf(props.sessionId)
      const fieldsVersion = editorsOf(id).map((f) => f.Version()).join(".")
      const phone = props.placement === "mobile"
      const keyboard = phone && typing(id)
      // As wide as the dock and no wider: a column sized to its longest line never wraps it. As high as the pane, with
      // one part that scrolls (grow + minH 0 inside a full-height column, as OpenCode's Media panel): a panel taller
      // than the screen (five questions) must reach its end.
      return view.Memo(id, `${props.sessionId}:${changed.Version()}:${fieldsVersion}:${props.width}:${props.height}:${keyboard}`, () => {
        const pinned = foot?.(props.sessionId, e)
        return ui.col({ key: `${id}-panel`, w: props.width || "full", maxW: props.width || undefined, h: "full" }, [
          ui.col({ key: `${id}-scroll`, w: "full", grow: 1, minH: 0, scrollY: true, dragAxis: "y" }, [
            ui.col({ w: "full", pb: keyboard ? KEYBOARD : 0 }, [draw(props.sessionId, e, props)]),
          ]),
          pinned ? ui.col({ key: `${id}-foot`, w: "full", px: 16, pt: 10, pb: phone ? 12 : 16, gap: 6, fill: "surface-1" }, [pinned]) : null,
        ].filter(Boolean))
      })
    },
  })
  // Every panel is offered only while it has something, except Plan: its Start planning switch must be in reach while
  // planning is off and there are no steps yet. The pills say when one comes (a question set, a draft) and open it.
  panel("questions", "Questions", "question", 1, questionsView, (d) => d.questions, undefined, questionsFoot)
  panel("drafts", "Message drafts", "draft", 2, draftsView, (d) => d.drafts?.length)
  panel("plan", "Plan", "plan", 3, planView)
  panel("signin", "Sign-in", "key", 4, signinView, (d) => d.signins?.length)
  panel("dagu", "Dagu", "flow", 5, daguView, (d) => d.dagu?.length)
  panel("score", "Score", "score", 6, scoreView, (d) => d.score)
  panel("panes", "Side panes", "table", 7, panesView, (d) => d.panes?.length, (sid) => {
    const list = stateOf(sid)?.data?.panes ?? []
    return list.length === 1 ? list[0].title : "Side panes"
  })
  panel("browse", "My Chrome", "globe", 8, browseView, (d) => d.browse)

  const open = (id) => Layout.OpenPanel(id)
  const narrow = () => { try { return Boolean(Layout.Narrow?.()) } catch { return false } }   // a phone
  // Each pill: what it says on a wide window (full), on a phone (phone), and on a phone with more than three pills in
  // the row (short: the icon says what it is; the pills share the row's width, so longer labels end up as "Sc…").
  const PILLS = [
    { id: "needs", order: 1, panel: "plan", make: (d) => {
      if (!d.needs || d.questions?.state === "open" || d.signins?.length) return null   // they say it already
      const text = d.needs.length > 40 ? `${d.needs.slice(0, 39)}…` : d.needs
      return { full: `Needs you: ${text}`, phone: "Needs you", short: "!", title: `Needs you: ${d.needs}`, tone: "warning", icon: "bell" }
    } },
    { id: "signin", order: 2, panel: "signin", make: (d) => {
      const n = d.signins?.length ?? 0
      const words = n === 1 ? "Sign-in waiting" : `${n} sign-ins waiting`
      return n ? { full: words, phone: "Sign-in", short: `${n}`, title: words, tone: "warning", icon: "key" } : null
    } },
    { id: "questions", order: 3, panel: "questions", make: (d) => {
      const set = d.questions
      if (!set) return null
      const n = set.questions.length
      if (set.state === "failed") return { full: "Answers not delivered", phone: "Not delivered", short: "!",
        title: "Answers not delivered", tone: "danger", icon: "question" }
      const words = `${n} question${n === 1 ? "" : "s"}`
      return { full: `${words} for you`, phone: words, short: `${n}`, title: `${words} for you`, tone: "warning", icon: "question" }
    } },
    { id: "drafts", order: 4, panel: "drafts", make: (d) => {
      const n = d.drafts?.length ?? 0
      const s = n === 1 ? "" : "s"
      return n ? { full: `${n} message draft${s}`, phone: `${n} draft${s}`, short: `${n}`, title: `${n} message draft${s}`,
        tone: "accent", icon: "draft" } : null
    } },
    { id: "dagu", order: 5, panel: "dagu", make: (d) => {
      const runs = d.dagu ?? []
      const waits = runs.find((r) => r.state === "waiting")
      // Red only for a run that failed and still says how things stand: not one a later run of the same workflow and
      // values replaced (superseded), and not one somebody stopped (aborted; the terminal's panel calls it stopped).
      const failed = runs.find((r) => DAGU_FAILED.includes(r.state) && !r.superseded)
      const going = runs.filter((r) => r.state && !r.ended).length
      if (waits) return { full: "Dagu waits for you", phone: "Dagu", short: "!", title: `${waits.name} waits for you`,
        tone: "warning", icon: "flow" }
      if (failed) return { full: `Dagu run ${failed.state}${going ? ` · ${going} running` : ""}`, phone: "Dagu", short: "!",
        title: `${failed.name} ${failed.state}${going ? `; ${going} running` : ""}`, tone: "danger", icon: "flow" }
      if (going) return { full: `Dagu: ${going} running`, phone: `Dagu ${going}`, short: `${going}`, title: `Dagu: ${going} running`,
        tone: "accent", icon: "flow" }
      // Opened without a run (no --start): the panel waits for the next one, the chip still leads to it.
      const idle = runs.filter((r) => !r.ended)
      return idle.length ? { full: "Dagu", phone: "Dagu", short: "D", title: `${idle.map((r) => r.name).join(", ")}: no run yet`,
        tone: undefined, icon: "flow" } : null
    } },
    { id: "score", order: 6, panel: "score", make: (d) => {
      const sc = d.score
      return sc ? { full: `Score ${sc.total}`, phone: `Score ${sc.total}`, short: `${sc.total}`,
        title: `Score ${sc.total}, ${signed(sc.delta24h)} in 24 h`, tone: sc.delta24h < 0 ? "danger" : "success", icon: "score" } : null
    } },
    // The plan and the side panes: on a phone the chat hides OpenCode's More menu, so without a pill they can't be found.
    { id: "plan", order: 7, panel: "plan", make: (d) => {
      const p = d.plan
      if (!p?.total || PILLS[0].make(d)) return null   // "Needs you" opens it
      return { full: `Plan ${p.done}/${p.total}`, phone: `Plan ${p.done}/${p.total}`, short: `${p.done}/${p.total}`,
        title: `Plan: ${p.done} of ${p.total} steps done`, tone: p.worst === "blocked" ? "danger" : undefined, icon: "plan" }
    } },
    // A tab in the user's own Chrome waits for them (a login, a passkey): browse's handoff.
    { id: "browse", order: 2, panel: "browse", make: (d) => {
      const n = (d.browse?.tabs ?? []).filter((t) => t.handoff).length
      return n ? { full: "Your Chrome waits for you", phone: "Chrome", short: "!", title: "A tab in your Chrome waits for you",
        tone: "warning", icon: "globe" } : null
    } },
    { id: "panes", order: 8, panel: "panes", make: (d) => {
      const list = d.panes ?? []
      const name = list.length === 1 ? list[0].title : `${list.length} side panes`
      return list.length ? { full: name, phone: name, short: `${list.length}`, title: name, icon: "table" } : null
    } },
  ]
  const pillsOf = (d) => PILLS.filter((p) => p.make(d)).length
  for (const pill of PILLS) ctx.AddComposerPill({
    id: pill.id, order: pill.order,
    show: (props) => {
      const d = stateOf(props.sessionId)?.data
      const it = d && pill.make(d)
      if (!it) return null
      const label = !narrow() ? it.full : pillsOf(d) > 3 ? it.short : it.phone
      return { label, title: it.title, tone: it.tone, icon: it.icon }
    },
    run: () => open(pill.panel),
  })
})
