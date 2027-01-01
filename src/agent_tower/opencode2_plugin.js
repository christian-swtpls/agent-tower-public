// agent-tower plugin for OpenCode 2 (docs/opencode.md). OpenCode 2 has another plugin interface than 1.x: one default
// export with setup(ctx), hooks per domain and one event stream. This turns those into the calls opencode_plugin.js
// already takes from 1.x, so what the Tower is told, and how it renames and hands over messages, lives in one place.
//
// It runs from the Tower's own folder: OpenCode's plugins/ directory gets a file that only re-exports it
// (installer.py). Checked on 2.6.7. Mapping (OpenCode 2 -> 1.x shape):
//   session hook "prompt"            -> chat.message (waited for, so the Tower's context is in the first model call)
//   session hook "context"           -> experimental.chat.system.transform
//   tool hooks execute.before/after  -> tool.execute.before/after; an after with status "error" -> a failed tool part
//   session.created / renamed        -> session.created / session.updated
//   permission.asked / replied       -> the same (action, resources -> permission, patterns)
//   form.created                     -> question.asked
//   form.replied / form.cancelled    -> question.replied / question.rejected
//   session.text.ended               -> the assistant's latest text
//   session.execution.succeeded      -> session.idle; .failed too, with the error as its last words
//   session.execution.interrupted    -> session.error (aborted), when the user did it
//
// The server that runs plugins need not be in its terminal client's pane: start it with the client's TMUX_PANE. The
// commands its shell tool runs then find their session too (`agent-tower dagu open`, tower-link).

import { AgentTower } from "./opencode_plugin.js"

const { createTower, makeRunner, runTmux, makeClaudeHooks, pruneTranscripts } = AgentTower.internals
const TOOLS = { shell: "bash", subagent: "task" }
const FILE_TOOLS = new Set(["read", "write", "edit"])
const POLL_MS = 2000
const SESSION_OPTION = "@opencode_session"   // set by opencode2.py: the session this tab was opened with
const PANE_OPTIONS = { message: "@opencode_message", takes: "@opencode_takes_messages" }

const textOf = (result) => (result?.content ?? []).filter((c) => c?.type === "text").map((c) => c.text).join("\n")

// connect(ctx, tower) -> cleanup. `tower` is createTower()'s result; replaceable in tests.
async function connect(ctx, tower) {
  const here = ctx.location?.directory
  const failure = new Map()   // session id -> why its latest run failed
  const event = (type, properties) => tower.event({ event: { type, properties } })
  const say = async (sessionID, text) => {
    await event("message.updated", { info: { id: `tower-${sessionID}`, role: "assistant" } })
    await event("message.part.updated", { part: { type: "text", sessionID, messageID: `tower-${sessionID}`, text } })
  }

  const subagents = new Set()   // told once: the event and the first prompt both know
  function created({ sessionID, parentID, title, agent, model, location }) {
    if (parentID && subagents.has(sessionID)) return
    if (parentID) subagents.add(sessionID)
    return event("session.created", { info: { id: sessionID, parentID, title, agent, model, directory: location?.directory } })
  }

  async function onEvent({ type, data = {}, location }) {
    // Every folder the server has open gets its own instance of this plugin, and each may see all events.
    if (location?.directory && here && location.directory !== here) return
    const sessionID = data.sessionID
    switch (type) {
      case "session.created":
        return created(data)
      case "session.renamed":
        return event("session.updated", { info: { id: sessionID, title: data.title } })
      case "session.deleted":
        return event(type, { sessionID })
      case "session.text.ended":
        return data.text ? say(sessionID, data.text) : undefined
      case "permission.asked":
        return event(type, { id: data.id, sessionID, permission: TOOLS[data.action] ?? data.action, patterns: data.resources,
          metadata: data.metadata })
      case "permission.replied":
        return event(type, { sessionID, requestID: data.requestID, reply: data.reply })
      case "form.created": {
        const form = data.form ?? {}
        if (!String(form.sessionID).startsWith("ses")) return   // the server's own (a sign-in), no session waits
        const field = form.fields?.[0] ?? {}
        return event("question.asked", { sessionID: form.sessionID,
          questions: [{ question: field.description || field.title || field.label || form.title }] })
      }
      case "form.replied":
      case "form.cancelled":
        if (!String(sessionID).startsWith("ses")) return
        return event(type === "form.replied" ? "question.replied" : "question.rejected", { sessionID, requestID: data.id })
      case "session.execution.failed":
        await say(sessionID, `Failed: ${data.error?.message ?? "unknown error"}`)
        return event("session.idle", { sessionID })
      case "session.execution.succeeded":
        return event("session.idle", { sessionID })
      case "session.execution.interrupted":
        if (data.reason === "superseded") return   // the next run is already on
        return event("session.error", { sessionID, error: { name: "MessageAbortedError" } })
    }
  }

  // A subagent's first prompt can come before the event that says whose it is: ask, or it would look like a new session.
  const known = new Set()
  async function meet(sessionID) {
    if (known.has(sessionID)) return
    known.add(sessionID)
    try {
      const answer = await ctx.session.get({ sessionID })
      const s = answer?.data ?? answer
      if (s?.parentID) await created({ ...s, sessionID })
    } catch {}
  }

  await ctx.session.hook("prompt", async (e) => {
    await meet(e.sessionID)
    await tower["chat.message"]({ sessionID: e.sessionID },
      { message: { role: "user" }, parts: [{ type: "text", text: e.prompt?.text ?? "" }] })
  })
  // What still runs when the session goes idle: the tab says so instead of "finished".
  // OpenCode lists the work of the session and of its subagents. A running subagent stands for its own work; one whose
  // turn ended while its shell runs on (it waits to be woken) has no entry of its own: its shell is listed instead, so
  // the Tower keeps that subagent, and the session, as background rather than finished.
  await ctx.session.hook("experimental.idle", (e) => {
    const all = e.background ?? []
    const running = new Set(all.filter((w) => w.kind === "subagent").map((w) => w.childSessionID))
    tower.background.set(e.sessionID, all.filter((w) => w.sessionID === e.sessionID
      || (!running.has(w.sessionID) && tower.within(w.sessionID, e.sessionID))).map((w) => ({
      id: w.childSessionID ?? w.shellID ?? w.jobID ?? w.path, type: w.kind === "shell" ? "shell" : w.kind,
      status: "running", description: w.description ?? w.command ?? w.kind, ...(w.command ? { command: w.command } : {}) })))
  })
  await ctx.session.hook("context", async (e) => {
    const system = []
    await tower["experimental.chat.system.transform"]({ sessionID: e.sessionID }, { system })
    for (const text of system) e.system.push({ type: "text", text })
  })
  const input = (e) => FILE_TOOLS.has(e.tool) && e.input?.path ? { ...e.input, filePath: e.input.path } : e.input
  const call = (e) => ({ tool: TOOLS[e.tool] ?? e.tool, sessionID: e.sessionID, callID: e.id })
  await ctx.tool.hook("execute.before", (e) => tower["tool.execute.before"](call(e), { args: input(e) }))
  await ctx.tool.hook("execute.after", (e) => {
    const c = call(e)
    if (e.status !== "error") return tower["tool.execute.after"]({ ...c, args: input(e) }, { output: textOf(e.result) })
    return event("message.part.updated", { part: { ...c, type: "tool",
      state: { status: "error", input: input(e), error: e.error?.message ?? "failed" } } })
  })

  const stop = new AbortController()
  const reading = (async () => {
    try {
      for await (const e of ctx.event.subscribe({ signal: stop.signal })) {
        try { await onEvent(e) } catch {}
      }
    } catch {}   // aborted, or the server is going
  })()
  return async () => {
    stop.abort()
    await Promise.race([reading, new Promise((r) => setTimeout(r, 500))])
    await tower.dispose()
  }
}

// createTower() speaks to 1.x's client: the three calls it makes, on OpenCode 2's.
function clientFor(ctx) {
  return { session: {
    update: ({ path, body }) => ctx.session.update({ sessionID: path.id, title: body.title }),
    promptAsync: ({ path, body }) => ctx.session.prompt({ sessionID: path.id, text: body.parts[0].text }),
  } }
}

const shown = { sid: "", directory: "" }

// The server is being stopped (its tab closed: `agent-tower opencode` sends SIGTERM), not unloading an idle instance:
// only then do Claude's SessionEnd hooks run. opencode handles SIGTERM itself; this listener only takes note.
let closing = false
let watching = false
function watchClosing() {
  if (watching) return
  watching = true
  try { process.on("SIGTERM", () => { closing = true }) } catch {}
}

// The tab's session, before its first prompt: the Tower then has the tab's name, model and folder at once. Once per
// session and process: the user may go on to another one in the same tab.
async function adopt({ ctx, tower, env, tmux }) {
  try {
    const sid = (await tmux(["show-options", "-pqv", "-t", env.TMUX_PANE, SESSION_OPTION])).trim()
    if (!/^ses_/.test(sid) || env.AGENT_TOWER_OPENCODE_ADOPTED === sid) return
    const info = await ctx.session.get({ sessionID: sid })
    const s = info?.data ?? info
    if (!s?.id || s.location?.directory !== ctx.location?.directory) return   // another folder's instance takes it
    env.AGENT_TOWER_OPENCODE_ADOPTED = sid
    tower.resume({ id: s.id, title: s.title, directory: s.location.directory, model: s.model })
  } catch {}   // not there yet: asked again
}

// The Tower's panels in OpenCode's own dock (opencode2_gui/, dock.py). The GUI plugin there can't reach the Tower
// itself: it calls this RPC (Server.RpcAsync("agent-tower", "state" | "act", ...)), which runs `agent-tower dock`.
const ANY = { type: "object" }
const SESSION = { type: "string" }   // OpenCode refuses `pattern` in RPC schemas: checked in dockHandlers
const SESSION_ID = /^ses_[A-Za-z0-9]{1,64}$/
export const DOCK_RPC = {
  id: "agent-tower",
  methods: {
    state: { input: { type: "object", properties: { session: SESSION }, required: ["session"] }, output: ANY },
    act: { input: { type: "object", properties: { session: SESSION, action: ANY }, required: ["session", "action"] },
      output: ANY },
  },
  events: {},
}

// run(args, payload) -> the command's stdout; makeRunner's shape, replaceable in tests.
export function dockHandlers(run) {
  const ask = async (args, payload = {}) => {
    try { return JSON.parse(await run(args, payload)) } catch { return { ok: false, text: "Agent Tower did not answer." } }
  }
  const bad = { ok: false, text: "Unknown session." }
  return {
    state: async ({ session }) => SESSION_ID.test(session) ? ask(["dock", "state", session]) : bad,
    act: async ({ session, action }) => SESSION_ID.test(session) ? ask(["dock", "act", session], action) : bad,
  }
}

async function registerDock(ctx, bin, env) {
  try {
    return await ctx.rpc?.register?.(DOCK_RPC, dockHandlers((args, payload) => makeRunner(bin, env, args)(payload)))
  } catch { return null }   // an OpenCode without plugin RPC: the dock panels say the Tower is not reachable
}

export default {
  id: "agent-tower",
  setup: async (ctx) => {
    const pane = process.env.TMUX_PANE
    const bin = "agent-tower"
    const env = { ...process.env }
    delete process.env.OPENCODE_DB   // open already; an OpenCode 1.x started from the agent's shell must not write to it
    watchClosing()
    const claude = makeClaudeHooks({ env })
    if (claude) pruneTranscripts(claude.transcripts)
    const tower = createTower({ client: clientFor(ctx), directory: ctx.location?.directory, env, shown, bin,
      run: makeRunner(bin, env), guard: makeRunner(bin, env, ["hook", "--chrome-guard"]), claude,
      closing: () => closing })
    const disconnect = await connect(ctx, tower)
    const dock = await registerDock(ctx, bin, env)
    // OpenCode reloads a plugin when its file changes (a Tower update): the next one picks the session up again.
    const close = () => {
      try { dock?.dispose?.() } catch {}
      if (shown.sid && shown.directory === ctx.location?.directory) process.env.AGENT_TOWER_OPENCODE_SESSION = shown.sid
      return disconnect()
    }
    // The session an earlier instance of this plugin had (above).
    const resumed = process.env.AGENT_TOWER_OPENCODE_SESSION
    if (resumed) {
      try {
        const info = await ctx.session.get({ sessionID: resumed })
        const s = info?.data ?? info
        if (s?.location?.directory === ctx.location?.directory) {
          delete process.env.AGENT_TOWER_OPENCODE_SESSION
          tower.resume({ id: s.id, title: s.title, directory: s.location.directory, model: s.model })
        }
      } catch {}
    }
    if (!pane) return close
    runTmux(["set-option", "-pqu", "-t", pane, PANE_OPTIONS.message, ";", "set-option", "-p", "-t", pane, PANE_OPTIONS.takes, "1"])
    const mine = () => adopt({ ctx, tower, env: process.env, tmux: runTmux })
    mine()
    tower.refreshClaims()
    const timer = setInterval(() => { mine(); tower.refreshClaims(); tower.takeTitle(); tower.takeMessage() }, POLL_MS)
    timer.unref?.()
    return () => { clearInterval(timer); return close() }
  },
}
export const internals = { connect, clientFor, adopt }
