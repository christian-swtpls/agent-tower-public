// The web app (docs/web.md): the tower as one page, a sidebar of OpenCode tabs over ONE OpenCode 2 server, no tmux.
//
// `agent-tower web serve` starts it (the window bar keeps it running while the start page is "web"); it passes the
// tower's OpenCode config and database, the tower's program and folders in the environment. Behind the tower's front
// door it answers under /web/ (Caddyfile).
//
// One process does it all:
//   - starts `opencode serve` on the tower's config and database (the sessions of every OpenCode tab, in both views)
//   - reads its event stream and keeps a live list of sessions: busy / idle / waits for a permission or a question
//   - serves the page (shell.html): the sidebar, one OpenCode frame per open tab, the tower's dialogs
//   - serves the session pages through the tower's own OpenCode page (opencode2_page.js)
import { spawn } from "node:child_process"
import { createServer, request } from "node:http"
import { connect } from "node:net"
import { createHash, randomBytes } from "node:crypto"
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, watchFile, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import { clearStaleTurns } from "./stale-turns.mjs"
import { byTab, daguRuns, live, running, servers } from "./elsewhere.mjs"
import { Settle, environ, leavesBySession, onlyWaits, processes, runningShell } from "./waiting.mjs"
import { newest } from "./stale-turns.mjs"

const need = (name) => { const v = process.env[name]; if (!v) { console.error(`${name} is not set: start this with \`agent-tower web serve\``); process.exit(2) } return v }
const PORT = Number(process.env.AGENT_TOWER_WEB_PORT ?? 47900)
const OC_PORT = Number(process.env.AGENT_TOWER_WEB_OPENCODE_PORT ?? 47811)
const PREFIX = process.env.AGENT_TOWER_WEB_PREFIX ?? "/web"
const HOME = need("AGENT_TOWER_WEB_HOME")          // this app's own state: open tabs, colours, Chrome pages
const WORK = process.env.AGENT_TOWER_WORK ?? join(homedir(), "work")
const HERE = new URL(".", import.meta.url)
const STATE = process.env.TOWER_STATE ?? join(homedir(), ".local/share/browser-tmux")
const WINDOW_BAR = join(STATE, "window-bar.sock")
const PASSWORD = randomBytes(16).toString("hex")
const AUTH = "Basic " + Buffer.from(`opencode:${PASSWORD}`).toString("base64")
const OC = `http://127.0.0.1:${OC_PORT}`
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a)

// ------------------------------------------------------------------ OpenCode server ----

// The tower's OpenCode config (opencode2.prepare(): its plugin, its dock panels, its MCP servers, the user's model and
// permissions) and database, so a session is the same in a terminal tab and here. The tower's program reports for it.
const CONFIG_DIR = need("OPENCODE_CONFIG_DIR")
const DB = need("OPENCODE_DB")
const PROGRAM = need("AGENT_TOWER_OPENCODE_BIN")
const BIN = need("AGENT_TOWER_BIN")
const WEB_TABS = need("AGENT_TOWER_WEB_TABS")
const TOWER_SRC = new URL("../..", import.meta.url).pathname   // src/, beside agent_tower/
const BROWSER = process.env.AGENT_TOWER_BROWSER ?? new URL("../../../browser/", import.meta.url).pathname

const api = async (path, body, method) => {
  const r = await fetch(OC + path, {
    method: method ?? (body === undefined ? "GET" : "POST"),
    headers: { authorization: AUTH, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(15000),
  })
  if (!r.ok) throw new Error(`${path}: ${r.status} ${(await r.text()).slice(0, 200)}`)
  const text = await r.text()
  return text ? JSON.parse(text) : null
}
const until = async (fn, seconds, every = 500) => {
  const end = Date.now() + seconds * 1000
  for (;;) {
    try { const v = await fn(); if (v) return v } catch { /* retry */ }
    if (Date.now() > end) return null
    await new Promise((r) => setTimeout(r, every))
  }
}

async function startOpenCode() {
  const env = { ...process.env, OPENCODE_PASSWORD: PASSWORD, OPENCODE_CONFIG_DIR: CONFIG_DIR,
    OPENCODE_DB: DB, OPENCODE_DISABLE_AUTOUPDATE: "1", AGENT_TOWER_WEB_TABS: WEB_TABS }
  delete env.OPENCODE_SERVER_PASSWORD
  delete env.TMUX_PANE; delete env.TMUX   // no pane: the web app's sessions have none (web_tabs.py gives them one)
  // Nor a session that started this (its tower markers, OpenCode's own ids).
  for (const k of Object.keys(env)) if (/^(AGENT_TOWER_OPENCODE|OPENCODE_SESSION|OPENCODE_RUN|CLAUDECODE|CLAUDE_CODE_)/.test(k)) delete env[k]
  // The real binary (opencode2.binary()): the tower knows an OpenCode server by its process name `opencode`.
  const child = spawn(PROGRAM, ["serve", "--hostname", "127.0.0.1", "--port", String(OC_PORT)],
    { cwd: WORK, env, stdio: ["ignore", "inherit", "inherit"] })
  ocPid = child.pid
  child.on("exit", (code) => { log("opencode exited", code); process.exit(1) })
  process.on("exit", () => child.kill("SIGTERM"))   // also when this process crashes: no orphan server
  for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, () => process.exit(0))
  if (!await until(() => api("/api/session?limit=1"), 30)) throw new Error("OpenCode did not start")
  // Claude Code's login, once (calling it twice makes two credentials). It 404s for a few seconds after start.
  await until(async () => {
    const info = await api("/api/integration/claude-agent")
    if ((info.data ?? info).connections?.length) return true
    await api("/api/integration/claude-agent/connect/external", { methodID: "claude-login" })
    return true
  }, 20, 1000)
  log("opencode up on", OC_PORT)
}

// ------------------------------------------------------------------ live state ----

const sessions = new Map()   // id -> { id, title, folder, status, pending: [{kind,id,text}], updated, cost }
const metaFile = join(HOME, "tabs.json")
let meta = { open: [], colors: {}, chrome: {} }
try { meta = { ...meta, ...JSON.parse(readFileSync(metaFile, "utf8")) } } catch { /* first run */ }
// web-tabs.json tells the tower which sessions have a tab here and how to reach their server (web_tabs.py): its
// questions, drafts and messages then reach them through OpenCode's API. Rewritten while this runs (stale after 2 min).
const writeWebTabs = () => writeFileSync(WEB_TABS, JSON.stringify({ server: { url: OC, password: PASSWORD },
  sessions: meta.open, page: PREFIX + "/", updated: Date.now() / 1000 }), { mode: 0o600 })
setInterval(writeWebTabs, 30000)
// ... and the tower counts them live again after a restart of this server (`agent-tower web-tabs sync`).
const syncTower = () => { try { spawn(BIN, ["web-tabs", "sync"], { stdio: "ignore" }).on("error", () => {}) } catch { /* no tower */ } }
const saveMeta = () => { writeFileSync(metaFile, JSON.stringify(meta, null, 1)); writeWebTabs(); syncTower() }

// ---- what a card shows besides the title: model, context use, the last thing the session did ----
const modelNames = new Map()   // "provider/id" -> "Claude Opus 5.5"
const modelLimits = new Map()  // "provider/id" -> context window
async function loadModels() {
  try {
    const list = (await api(`/api/model?location%5Bdirectory%5D=${encodeURIComponent(WORK)}`)).data ?? []
    for (const m of list) { modelNames.set(`${m.providerID}/${m.id}`, m.name); if (m.limit?.context) modelLimits.set(`${m.providerID}/${m.id}`, m.limit.context) }
  } catch { /* names come later */ }
}
const TOOL = { shell: "Bash", read: "Read", edit: "Edit", write: "Write", grep: "Grep", glob: "Glob", task: "Agent",
  subagent: "Agent", webfetch: "Fetch", websearch: "Search", todowrite: "Todo", execute: "Code" }
const toolName = (n) => TOOL[n] ?? String(n ?? "tool").replace(/^mcp__/, "").replace(/^[^_]+_/, "")
const summary = (input) => {
  if (!input || typeof input !== "object") return ""
  const v = input.command ?? input.filePath ?? input.file_path ?? input.path ?? input.pattern ?? input.url ?? input.query ??
    input.description ?? input.prompt ?? JSON.stringify(input)
  return String(v).replace(/\s+/g, " ").slice(0, 120)
}
const toolNames = new Map()   // tool call id -> name (input.started has the name, tool.called the input)

async function usage(id) {
  const s = sessions.get(id)
  if (!s) return
  try {
    const u = (await api(`/api/experimental/session/${id}/context/usage`)).data
    const w = u?.window
    const key = w?.model ? `${w.model.providerID}/${w.model.id}` : ""
    const limit = w?.limit || modelLimits.get(key)   // 0 until the folder's models are loaded
    if (limit) s.ctx = Math.round(100 * (w.measured ?? u.estimatedTotal ?? 0) / limit)
    if (w?.model) s.model = modelNames.get(`${w.model.providerID}/${w.model.id}`) ?? w.model.id
  } catch (e) { log("usage", id, e.message) }
  changed()
}

// The last action from the history, for sessions that did something before this process started.
async function lastFromHistory(id) {
  const s = sessions.get(id)
  if (!s || s.last) return
  try {
    const msgs = (await api(`/api/session/${id}/message?limit=6&order=desc`)).data ?? []
    for (const m of msgs) {
      if (m.type !== "assistant") continue
      const parts = (m.content ?? []).slice().reverse()
      const tool = parts.find((p) => p.type === "tool")
      const text = parts.find((p) => p.type === "text" && p.text?.trim())
      const at = m.time?.completed ?? m.time?.created
      if (tool) { s.last = { kind: "tool", tool: toolName(tool.name), text: summary(tool.input), at }; break }
      if (text) { s.last = { kind: "text", text: text.text.replace(/\s+/g, " ").slice(0, 120), at }; break }
    }
  } catch { /* none */ }
}

// Why a turn failed, for the card ("✕ failed · invalid x-api-key"): the error OpenCode puts on the failed event, else on
// the newest assistant message that has one ("aborted" is a Stop, not the failure).
const errorText = (e) => typeof e === "string" ? e : e?.message || e?.data?.message || ""
async function failureReason(id) {
  const s = sessions.get(id)
  if (!s || s.error) return
  try {
    const msgs = (await api(`/api/session/${id}/message?limit=6&order=desc`)).data ?? []
    const m = msgs.find((x) => x.type === "assistant" && x.error && x.error.type !== "aborted")
    const text = errorText(m?.error)
    if (text && s.status === "error") { s.error = text.replace(/\s+/g, " ").slice(0, 160); changed() }
  } catch { /* none */ }
}

function upsert(info) {
  if (!info?.id || info.parentID) return   // subagents are not tabs
  const s = sessions.get(info.id) ?? { id: info.id, status: "idle", pending: [] }
  s.title = info.title || s.title || "New session"
  s.folder = info.location?.directory ?? s.folder
  s.updated = info.time?.updated ?? s.updated
  s.cost = info.cost ?? s.cost
  if (info.model) s.model = modelNames.get(`${info.model.providerID}/${info.model.id}`) ?? s.model ?? info.model.id
  if (info.time?.archived) s.archived = true
  sessions.set(info.id, s)
}
const refresh = async (id) => { try { upsert((await api(`/api/session/${id}`)).data) } catch { /* gone */ } changed() }

// ---- which Chrome pages a session opened ----
// A page that appears while one of the session's chrome-devtools calls runs belongs to it (as the tower's
// tab_owners.py, but keyed by OpenCode session instead of tmux pane). Kept in tabs.json so it survives restarts.
const CDP = "http://127.0.0.1:9222"
let pages = []   // live Chrome pages [{id, title, url}]
async function chromePages() {
  try {
    const list = await (await fetch(CDP + "/json/list", { signal: AbortSignal.timeout(3000) })).json()
    return list.filter((p) => p.type === "page").map((p) => ({ id: p.id, title: p.title || p.url, url: p.url }))
  } catch { return pages }
}
const chromeCalls = new Map()   // tool call id -> {session, before: Set}
async function chromeCallStarted(session, callId) {
  chromeCalls.set(callId, { session, before: new Set((await chromePages()).map((p) => p.id)) })
}
async function chromeCallEnded(callId) {
  const call = chromeCalls.get(callId)
  if (!call) return
  chromeCalls.delete(callId)
  pages = await chromePages()
  const owned = new Set(meta.chrome[call.session] ?? [])
  for (const p of pages) if (!call.before.has(p.id)) owned.add(p.id)
  meta.chrome[call.session] = [...owned]
  saveMeta(); changed()
}
const chromeOf = (id) => (meta.chrome[id] ?? []).map((pid) => pages.find((p) => p.id === pid)).filter(Boolean)
async function closePages(ids) {
  for (const pid of ids) await fetch(`${CDP}/json/close/${pid}`).catch(() => {})
  pages = await chromePages(); changed()
}
setInterval(async () => {
  const before = JSON.stringify(pages.map((p) => [p.id, p.title]))
  pages = await chromePages()
  if (JSON.stringify(pages.map((p) => [p.id, p.title])) !== before) changed()
}, 4000)

// ---- the box: CPU, RAM, disk (header of the sidebar) ----
import { statfsSync } from "node:fs"
let cpuPrev = null
function system() {
  const out = {}
  try {
    const f = readFileSync("/proc/stat", "utf8").split("\n")[0].trim().split(/\s+/).slice(1).map(Number)
    const idle = f[3] + (f[4] || 0), total = f.reduce((a, b) => a + b, 0)
    if (cpuPrev) out.cpu = Math.round(100 * (1 - (idle - cpuPrev.idle) / Math.max(1, total - cpuPrev.total)))
    cpuPrev = { idle, total }
  } catch { /* no /proc */ }
  try {
    const m = Object.fromEntries(readFileSync("/proc/meminfo", "utf8").split("\n").map((l) => l.split(/:\s+/)).filter((x) => x[1]).map(([k, v]) => [k, parseInt(v)]))
    out.ram = Math.round(100 * (1 - m.MemAvailable / m.MemTotal))
  } catch { /* no /proc */ }
  try { const d = statfsSync(homedir()); out.disk = Math.round(100 * (1 - d.bavail / d.blocks)) } catch { /* no statfs */ }
  return out
}
// The OpenCode server and everything it started (its tools, MCP servers): all web tabs together, as the load sheet's
// row (one process serves every tab, so there is no split by tab). CPU in % of one core, like ps.
let ocPid = 0, treePrev = null
function treeUsage() {
  if (!ocPid) return null
  const kids = new Map(), stat = new Map()
  for (const name of readdirSync("/proc")) {
    if (!/^\d+$/.test(name)) continue
    try {
      const text = readFileSync(`/proc/${name}/stat`, "utf8")
      const f = text.slice(text.lastIndexOf(")") + 2).split(" ")   // f[1] = ppid, f[11..12] = utime, stime, f[21] = rss pages
      const pid = Number(name), ppid = Number(f[1])
      stat.set(pid, { ticks: Number(f[11]) + Number(f[12]), rss: Number(f[21]) })
      if (!kids.has(ppid)) kids.set(ppid, [])
      kids.get(ppid).push(pid)
    } catch { /* gone */ }
  }
  let ticks = 0, rss = 0, n = 0
  const walk = (pid) => { const st = stat.get(pid); if (st) { ticks += st.ticks; rss += st.rss; n++ } for (const k of kids.get(pid) ?? []) walk(k) }
  walk(ocPid)
  const now = Date.now(), prev = treePrev
  treePrev = { ticks, now }
  // 100 ticks a second (USER_HZ); a child that exited between two reads takes its ticks along: never below 0.
  const cpu = prev ? Math.max(0, (ticks - prev.ticks) / ((now - prev.now) / 1000)) : 0
  return { cpu: Math.round(cpu * 10) / 10, mem_gb: Math.round(rss * 4096 / 2 ** 30 * 100) / 100, processes: n }
}
let sys = system()
setInterval(() => { sys = { ...system(), opencode: treeUsage() }; changed() }, 5000)

async function bootstrap() {
  const list = await api("/api/session?limit=100&order=desc&parentID=null&archived=false")
  for (const info of list.data ?? []) upsert(info)
  for (const id of meta.open) if (!sessions.has(id)) await refresh(id)
  const active = await api("/api/session/active").catch(() => null)
  for (const id of Object.keys(active?.data ?? {})) { const s = sessions.get(id); if (s) s.status = "busy" }   // {id: {type: "running"}}
  // Subagents already running (their tab's turn may have ended): they keep their tab moving.
  for (const id of Object.keys(active?.data ?? {})) if (!sessions.has(id)) onSubagent({ type: "session.execution.started" }, { sessionID: id })
  for (const s of sessions.values()) {
    if (!meta.open.includes(s.id)) continue
    await Promise.all([usage(s.id), lastFromHistory(s.id)])
    const perms = (await api(`/api/session/${s.id}/permission`).catch(() => null))?.data ?? []
    for (const p of perms) addPending(s, { kind: "permission", id: p.id, text: describe(p) })
    const forms = (await api(`/api/session/${s.id}/form`).catch(() => null))?.data ?? []
    for (const f of forms) addPending(s, { kind: "question", id: f.id, text: formText(f) })
  }
}

const describe = (p) => `${p.action}: ${(p.resources ?? []).join("  ·  ")}`.slice(0, 300)
const formText = (f) => (f.fields ?? []).map((x) => x.description || x.title).join(" · ").slice(0, 300) || f.title
function addPending(s, item) {
  if (!s.pending.some((p) => p.id === item.id)) s.pending.push(item)
  s.status = "waiting"
}
function dropPending(s, id) {
  s.pending = s.pending.filter((p) => p.id !== id)
  if (s.status === "waiting" && !s.pending.length) s.status = "busy"
}

// Shells still running after a turn (a watcher, a dev server) keep the tab busy: ◐ instead of ✓. OpenCode says when
// one starts and ends (every shell call, foreground too: during a turn the tab is busy anyway); a subagent's shell
// counts for its tab. shells: [{id, command, folder}] of the tab. Shells already running when this server starts are
// not known: OpenCode's shell list has no session to put them on.
const parentOf = new Map()   // subagent session -> its parent
const rootOf = (id) => { for (let i = 0; i < 20 && parentOf.has(id); i++) id = parentOf.get(id); return id }
// A subagent created before this server started: its parent is asked for once per session, and the shell events
// of that session wait on the same answer, so started and ended stay in order. null: no parent (not a tab's).
const lookups = new Map()   // session -> Promise<parentID | null>
const parentLookup = (sid) => {
  if (!lookups.has(sid)) lookups.set(sid, api(`/api/session/${sid}`).then((r) => r?.data?.parentID ?? null, () => { lookups.delete(sid); return null }))   // failed: ask again next time
  return lookups.get(sid)
}
let shellQueue = Promise.resolve()   // shell and subagent events one at a time, in the order they came
function onShell(ev, d) { shellQueue = shellQueue.then(() => applyShell(ev, d)).catch(() => {}) }
function onSubagent(ev, d) { shellQueue = shellQueue.then(() => applySubagent(ev, d)).catch(() => {}) }
async function tabOf(sessionID) {   // the tab a session (a subagent, nested or not) belongs to
  for (let i = 0; i < 4 && !sessions.has(rootOf(sessionID)); i++) {
    const at = rootOf(sessionID), parent = await parentLookup(at)
    if (!parent) return null
    parentOf.set(at, parent)
  }
  return sessions.get(rootOf(sessionID)) ?? null
}
// A subagent still running once its tab's turn ended keeps the tab moving (it wakes the agent when it hands back).
async function applySubagent(ev, d) {
  const s = await tabOf(d.sessionID)
  if (!s || s.id === d.sessionID) return
  s.subagents = (s.subagents ?? []).filter((x) => x !== d.sessionID)
  if (ev.type === "session.execution.started") s.subagents.push(d.sessionID)
  changed()
}
// A subagent's permission or question waits on you in its tab (OpenCode's own client puts it on the parent too);
// the pending item keeps the subagent's session, which the reply goes to.
function onChildPending(ev, d) { shellQueue = shellQueue.then(() => applyChildPending(ev, d)).catch(() => {}) }
async function applyChildPending(ev, d) {
  const s = await tabOf(d.sessionID)
  if (!s || s.id === d.sessionID) return
  if (ev.type === "permission.asked") addPending(s, { kind: "permission", id: d.id, text: describe(d), session: d.sessionID })
  else if (ev.type === "form.created") addPending(s, { kind: "question", id: d.id ?? d.formID, text: formText(d), session: d.sessionID })
  else dropPending(s, d.id ?? d.requestID ?? d.formID)
  changed()
}
async function applyShell(ev, d) {
  const sh = d.shell ?? {}
  if (!sh.id) return
  const s = await tabOf(d.sessionID)
  if (!s) return
  s.shells = (s.shells ?? []).filter((x) => x.id !== sh.id)
  if (ev.type === "session.shell.started" && sh.status !== "exited") {
    s.shells.push({ id: sh.id, command: String(sh.command ?? "").replace(/\s+/g, " ").slice(0, 120), folder: s.folder })
  }
  changed()
}
// A missed "ended" (a dropped event stream) must not leave a tab busy for good: every 30 s, drop the shells OpenCode
// no longer lists as running (GET /api/shell lists the running ones of a folder). Only shells known before the check
// started: one whose "started" arrives meanwhile is not in the list yet. A folder that fails keeps its shells.
setInterval(async () => {   // subagents: keep only those OpenCode still runs (a missed "succeeded" would pulse for good)
  const known = [...sessions.values()].flatMap((s) => s.subagents ?? [])
  if (!known.length) return
  let active
  try { active = new Set(Object.keys((await api("/api/session/active"))?.data ?? {})) } catch { return }
  let dropped = false
  for (const s of sessions.values()) {
    const keep = (s.subagents ?? []).filter((x) => !known.includes(x) || active.has(x))
    if (keep.length !== (s.subagents ?? []).length) { s.subagents = keep; dropped = true }
  }
  if (dropped) changed()
}, 30000)
setInterval(async () => {
  const known = new Set(), folders = new Set()
  for (const s of sessions.values()) for (const x of s.shells ?? []) { known.add(x.id); folders.add(x.folder ?? s.folder) }
  if (!folders.size) return
  const running = new Set(), failed = new Set()
  for (const folder of folders) {
    try {
      const list = await api(`/api/shell?location%5Bdirectory%5D=${encodeURIComponent(folder ?? WORK)}`)
      for (const x of list?.data ?? list ?? []) if (x?.id) running.add(x.id)
    } catch { failed.add(folder) }
  }
  let dropped = false
  for (const s of sessions.values()) {
    const keep = (s.shells ?? []).filter((x) => !known.has(x.id) || running.has(x.id) || failed.has(x.folder ?? s.folder))
    if (keep.length !== (s.shells ?? []).length) { s.shells = keep; dropped = true }
  }
  if (dropped) changed()
}, 30000)
// Work this server does not see (elsewhere.mjs): the turns and subagents of tabs that run on their own terminal
// tab's OpenCode server, and the Dagu runs beside each session. Every 5 s: s.elsewhere = {busy, subagents}, s.dagu.
const DAGU_DB = process.env.AGENT_TOWER_DAGU_DB
  ?? join(process.env.XDG_DATA_HOME || join(homedir(), ".local/share"), "agent-tower/dagu.db")
const sqlite = await import("node:sqlite").catch(() => null)   // node 22.5+; without it no Dagu on the cards
const getElsewhere = async (server, path) => {
  const r = await fetch(server.url + path, { headers: { authorization: "Basic " + Buffer.from(`opencode:${server.password}`).toString("base64") },
    signal: AbortSignal.timeout(3000) })
  if (!r.ok) throw new Error(`${path}: ${r.status}`)
  return r.json()
}
function readDagu() {
  if (!sqlite || !existsSync(DAGU_DB)) return new Map()
  let db
  try {
    db = new sqlite.DatabaseSync(DAGU_DB, { readOnly: true })
    return daguRuns(db.prepare("SELECT session_key, dag, state FROM dagu_panels WHERE closed_at IS NULL").all())
  } catch { return new Map() } finally { try { db?.close() } catch { /* not opened */ } }
}
// What the tower's panels hold for a session that doesn't stop it (tower.db, questions.py and drafts.py): questions
// sent with ask_user (open, or answers that failed to arrive) and message drafts waiting for Stage or Copy (or failed).
// The card shows them as a "?N" badge; open questions on a tab whose turn is over make its dot yellow.
const TOWER_DB = process.env.AGENT_TOWER_DB
  ?? join(process.env.XDG_DATA_HOME || join(homedir(), ".local/share"), "agent-tower/tower.db")
function readAsks() {
  const out = new Map()
  if (!sqlite || !existsSync(TOWER_DB)) return out
  let db
  const add = (key, kind, n) => { const a = out.get(key) ?? { questions: 0, drafts: 0 }; a[kind] += n; out.set(key, a) }
  try {
    db = new sqlite.DatabaseSync(TOWER_DB, { readOnly: true })
    for (const r of db.prepare("SELECT session_key, questions FROM question_sets WHERE state IN ('open','failed')").all()) {
      let n = 1
      try { n = JSON.parse(r.questions).length || 1 } catch { /* one set */ }
      add(r.session_key, "questions", n)
    }
    for (const r of db.prepare("SELECT session_key, count(*) AS n FROM message_drafts WHERE state IN ('draft','failed') GROUP BY session_key").all())
      add(r.session_key, "drafts", r.n)
  } catch { /* a database older than these tables */ } finally { try { db?.close() } catch { /* not opened */ } }
  return out
}
// Busy tabs whose turn only waits on a shell command that sleeps or waits for a lock (waiting.mjs): tab id -> the
// command, settled over two checks. The card shows them still, not pulsing.
const settleWaits = new Settle()
async function readWaits(found) {
  const busy = [...sessions.values()].filter((s) => !s.archived && (s.status === "busy" || found.get(s.id)?.busy))
  settleWaits.forget(new Set(busy.map((s) => s.id)))
  const out = new Map()
  if (!busy.length) return out
  const leaves = leavesBySession(processes(), (pid) => environ(pid))
  await Promise.all(busy.map(async (s) => {
    let cmd = null
    if (onlyWaits(leaves.get(s.id))) {
      try { cmd = runningShell(newest(await api(`/api/session/${s.id}/message?limit=1`))) } catch { /* no proof it waits */ }
    }
    const shown = settleWaits.see(s.id, cmd)
    if (shown) out.set(s.id, shown)
  }))
  return out
}
let looking = false
setInterval(async () => {
  if (looking || !ocPid) return   // before its own server runs, it would count itself as one of the others
  looking = true
  try {
    const active = await live(await running(servers({ db: DB, self: ocPid }), getElsewhere),
      (id) => api(`/api/session/${id}/message?limit=1`))   // the same database: this server reads their history too
    const found = await byTab(active, sessions, tabOf)
    const dagu = readDagu(), asks = readAsks(), waits = await readWaits(found)
    let moved = false
    for (const s of sessions.values()) {
      const next = { elsewhere: found.get(s.id) ?? null, dagu: dagu.get(s.id) ?? null, asks: asks.get(s.id) ?? null,
        waiting: waits.get(s.id) ?? null }
      if (JSON.stringify(next.elsewhere) !== JSON.stringify(s.elsewhere ?? null) || JSON.stringify(next.dagu) !== JSON.stringify(s.dagu ?? null)
        || JSON.stringify(next.asks) !== JSON.stringify(s.asks ?? null) || next.waiting !== (s.waiting ?? null)) {
        if (s.elsewhere?.busy && !next.elsewhere?.busy) {   // its turn ended there: unread, with what it last said
          s.done = s.updated = Date.now(); s.last = null
          lastFromHistory(s.id); usage(s.id)
        }
        Object.assign(s, next)
        moved = true
      }
    }
    if (moved) changed()
  } catch (e) { log("work elsewhere:", e.message) } finally { looking = false }
}, 5000)
// A turn OpenCode still lists as running after its history says it ended holds the tab's messages on "Waiting to
// send..." for good (stale-turns.mjs): every 30 s, interrupt such a turn. A turn that really runs is left alone.
let clearing = false
const staleTried = new Map()
setInterval(async () => {
  if (clearing) return
  clearing = true
  try {
    for (const { id, cleared } of await clearStaleTurns({ api, tabs: sessions, tried: staleTried, log })) {
      const s = sessions.get(id)
      if (s && cleared && s.status !== "idle") { s.status = "idle"; s.pending = []; changed() }
    }
  } finally { clearing = false }
}, 30000)

function onEvent(ev) {
  const d = ev.data ?? {}
  const id = d.sessionID
  if (ev.type === "session.created") {
    if (d.parentID) parentOf.set(id, d.parentID)
    upsert({ id, title: d.title, location: d.location, parentID: d.parentID }); return changed()
  }
  if (!id) return
  if (ev.type === "session.shell.started" || ev.type === "session.shell.ended") { onShell(ev, d); return }
  if (ev.type === "session.deleted") parentOf.delete(id)
  const s = sessions.get(id)
  if (s) s.lastEvent = Date.now()   // a session with events is not stale (stale-turns.mjs)
  if (!s) {
    if (/^session\.execution\.(started|succeeded|failed|interrupted)$/.test(ev.type)) onSubagent(ev, d)
    if (/^(permission\.(asked|replied)|form\.(created|replied|cancelled))$/.test(ev.type)) onChildPending(ev, d)
    if (/^session\.(renamed|update|execution)/.test(ev.type)) refresh(id)
    return
  }
  switch (ev.type) {
    case "session.tool.input.started":
      toolNames.set(d.id, d.name)
      if (/chrome|new_page|navigate/i.test(d.name ?? "")) chromeCallStarted(id, d.id)
      return
    case "session.tool.called":
      s.last = { kind: "tool", tool: toolName(toolNames.get(d.id)), text: summary(d.input), at: Date.now() }
      toolNames.delete(d.id)
      break
    case "session.tool.success": case "session.tool.failed": chromeCallEnded(d.id); return
    case "session.text.ended": if (d.text?.trim()) s.last = { kind: "text", text: d.text.replace(/\s+/g, " ").slice(0, 120), at: Date.now() }; break
    case "session.step.ended": usage(id); return
    case "session.execution.started": s.status = s.pending.length ? "waiting" : "busy"; s.since = Date.now(); s.error = null; break
    case "session.execution.succeeded":
      s.status = "idle"; s.pending = []; s.done = Date.now(); refresh(id); usage(id)
      if (s.closeAfter) { s.closeAfter = false; actions.close({ id }) }   // "Close with learnings": the wrap-up turn ended
      break
    case "session.execution.failed":
      s.status = "error"; s.pending = []
      s.error = errorText(d.error).replace(/\s+/g, " ").slice(0, 160) || null
      if (!s.error) failureReason(id)
      break
    case "session.execution.interrupted": s.status = "idle"; s.pending = []; break
    case "permission.asked": addPending(s, { kind: "permission", id: d.id, text: describe(d) }); break
    case "permission.replied": dropPending(s, d.id ?? d.requestID); break
    case "form.created": addPending(s, { kind: "question", id: d.id ?? d.formID, text: formText(d) }); break
    case "form.replied": case "form.cancelled": dropPending(s, d.id ?? d.formID); break
    case "session.renamed": case "session.metadata.updated": refresh(id); return
    case "session.archived": case "session.deleted": s.archived = true; s.shells = []; s.subagents = []; break
    default: return
  }
  s.updated = Date.now()
  changed()
}

async function follow() {
  for (;;) {
    try {
      const r = await fetch(OC + "/api/event", { headers: { authorization: AUTH, accept: "text/event-stream" } })
      let buf = ""
      for await (const chunk of r.body) {
        buf += Buffer.from(chunk).toString()
        let i
        while ((i = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, i).trim()
          buf = buf.slice(i + 1)
          if (!line.startsWith("data:")) continue
          try { onEvent(JSON.parse(line.slice(5))) } catch (e) { log("event", e.message) }
        }
      }
    } catch (e) { log("event stream", e.message) }
    await new Promise((r) => setTimeout(r, 1000))
  }
}

// Spoken replies (the speak tool, the tower's speech.py): each session's newest of the last 10 min, {id, at}, as the
// tower's bar gives its tabs. The page reads it aloud (GET/POST /speech, the tower's claim: one device plays it).
const SPEECH = join(homedir(), ".local/share/agent-tower/speech.json")
let speech = {}
function readSpeech() {
  const out = {}, now = Date.now() / 1000
  try {
    for (const i of JSON.parse(readFileSync(SPEECH, "utf8"))) {
      if (Number.isInteger(i?.id) && typeof i.key === "string" && now - (i.at ?? 0) < 600 && i.id > (out[i.key]?.id ?? 0)) out[i.key] = { id: i.id, at: i.at }
    }
  } catch { /* none yet */ }
  speech = out
}
readSpeech()
watchFile(SPEECH, { interval: 1000 }, () => { readSpeech(); changed() })

// The shell's view: open tabs in order, then the rest (for "Open…").
function view() {
  const all = [...sessions.values()].filter((s) => !s.archived)
  const tab = (s) => ({ ...s, color: meta.colors[s.id] ?? "", chrome: chromeOf(s.id), speech: speech[s.id] ?? null })
  return {
    sys, now: Date.now(), page: page?.path,
    tabs: meta.open.map((id) => sessions.get(id)).filter(Boolean).map(tab),
    others: all.filter((s) => !meta.open.includes(s.id)).sort((a, b) => (b.updated ?? 0) - (a.updated ?? 0)).slice(0, 40).map(tab),
  }
}
const listeners = new Set()
let timer = null
function changed() {
  clearTimeout(timer)
  timer = setTimeout(() => { const data = `data: ${JSON.stringify(view())}\n\n`; for (const res of listeners) res.write(data) }, 120)
}

// ------------------------------------------------------------------ actions ----

// model: "provider/model" (the tower's model buttons, /boxes), else the config's default. after: the tab it goes after.
async function newSession({ folder, prompt, title, model, after }) {
  folder = folder || WORK
  if (!existsSync(folder)) throw new Error(`no folder ${folder}`)
  const body = { location: { directory: folder } }
  if (title) body.title = title
  if (model && model.includes("/")) { const [providerID, ...rest] = model.split("/"); body.model = { providerID, id: rest.join("/") } }
  const id = (await api("/api/session", body)).data.id
  upsert({ id, title: title || "New session", location: { directory: folder } })
  const at = after ? meta.open.indexOf(after) : -1
  if (at >= 0) meta.open.splice(at + 1, 0, id); else meta.open.push(id)
  saveMeta(); changed()
  if (prompt) {   // models of a new folder load a few seconds after the session ("Model unavailable" until then)
    until(async () => { await api(`/api/session/${id}/prompt`, { text: prompt }); return true }, 25, 1000)
      .then((ok) => ok || log("prompt failed for", id))
  }
  return { id }
}

function folders() {
  try {
    return readdirSync(WORK).filter((n) => !n.startsWith(".")).map((n) => join(WORK, n))
      .filter((p) => { try { return statSync(p).isDirectory() } catch { return false } })
      .sort((a, b) => statSync(b).mtimeMs - statSync(a).mtimeMs)
  } catch { return [] }
}

const actions = {
  async new(b) { return newSession(b) },
  async open({ id }) {
    if (!meta.open.includes(id)) meta.open.push(id)
    saveMeta(); await refresh(id); await Promise.all([usage(id), lastFromHistory(id)]); return {}
  },
  async close({ id }) {   // the session stays; the Chrome pages it opened close with its tab (as in the tower)
    meta.open = meta.open.filter((x) => x !== id)
    await closePages(meta.chrome[id] ?? []); delete meta.chrome[id]
    saveMeta(); changed(); return {}
  },
  async chromeClose({ id, page }) {
    const ids = page ? [page] : meta.chrome[id] ?? []
    await closePages(ids)
    meta.chrome[id] = (meta.chrome[id] ?? []).filter((p) => !ids.includes(p))
    saveMeta(); changed(); return {}
  },
  async ask({ id, kind }) {
    const text = kind === "learnings"
      ? "Use the learnings skill: wrap up this session - review it, propose what is worth keeping, let me pick with your question tool, save the chosen ones, and stop."
      : "What open decisions or questions do you have for me? Ask them all at once with your question tool."
    await api(`/api/session/${id}/prompt`, { text })
    if (kind === "learnings") { const s = sessions.get(id); if (s) s.closeAfter = true }
    return {}
  },
  // before: the tab it goes in front of (null: the end). `to` (an index among the shown tabs) only from older pages:
  // meta.open can hold tabs that are not shown, so an index can land a place off.
  async move({ id, to, before }) {
    meta.open = meta.open.filter((x) => x && x !== id)
    const at = before === undefined ? Math.max(0, Math.min(to, meta.open.length)) : before === null ? meta.open.length : meta.open.indexOf(before)
    meta.open.splice(at < 0 ? meta.open.length : at, 0, id)
    saveMeta(); changed(); return {}
  },
  async color({ id, color }) { if (color) meta.colors[id] = color; else delete meta.colors[id]; saveMeta(); changed(); return {} },
  async rename({ id, title }) { await api(`/api/session/${id}`, { title }, "PATCH"); await refresh(id); return {} },
  async permission({ id, request: req, decision }) {
    const s = sessions.get(id)
    const asker = s?.pending.find((p) => p.id === req)?.session ?? id   // a subagent's permission: reply to it
    await api(`/api/session/${asker}/permission/${req}/reply`, { decision })
    if (s) { dropPending(s, req); changed() }
    return {}
  },
  async interrupt({ id }) { await api(`/api/session/${id}/interrupt`, {}); return {} },
}

// ------------------------------------------------------------------ HTTP ----

// OpenCode's page: dark, sounds off (as the tower's opencode2_page.js), injected before its own scripts.
const DARK = `(() => {
  const real = window.matchMedia.bind(window)
  window.matchMedia = (q) => {
    const m = /prefers-color-scheme:\\s*(dark|light)/.exec(String(q))
    if (!m) return real(q)
    const mql = real(m[1] === "dark" ? "all" : "not all")
    return new Proxy(mql, { get: (t, k) => k === "media" ? String(q) : typeof t[k] === "function" ? t[k].bind(t) : t[k] })
  }
  const u = new URL(location.href)
  if (!u.searchParams.has("theme")) { u.searchParams.set("theme", "dark"); history.replaceState(history.state, "", u) }
  document.documentElement.style.colorScheme = "dark"
  try { const k = "opencode.global.dat:settings.v3"; if (!localStorage.getItem(k)) localStorage.setItem(k, JSON.stringify({ sounds: { agentEnabled: false, permissionsEnabled: false, questionsEnabled: false, errorsEnabled: false, interfaceEnabled: false } })) } catch {}
})()`

function proxy(req, res, path) {
  const headers = { ...req.headers, host: `127.0.0.1:${OC_PORT}`, authorization: AUTH }
  for (const h of ["cookie", "origin", "referer"]) delete headers[h]
  const html = req.method === "GET" && (path === "/" || path.startsWith("/?"))
  if (html) delete headers["accept-encoding"]
  const up = request({ hostname: "127.0.0.1", port: OC_PORT, method: req.method, path, headers }, (answer) => {
    const out = { ...answer.headers }
    for (const h of ["connection", "keep-alive", "transfer-encoding"]) delete out[h]
    if (html && String(out["content-type"] ?? "").startsWith("text/html")) {
      const chunks = []
      answer.on("data", (c) => chunks.push(c))
      answer.on("end", () => {
        delete out["content-length"]; delete out.etag; out["cache-control"] = "no-store"
        res.writeHead(answer.statusCode, out).end(Buffer.concat(chunks).toString()
          .replace(/<meta charset="utf-8">/i, (m) => `${m}<script src="__web/dark.js"></script>`))   // CSP: no inline scripts
      })
      return
    }
    res.writeHead(answer.statusCode, out)
    res.flushHeaders()
    answer.on("error", () => res.destroy())
    answer.pipe(res)
  })
  up.on("error", () => { if (res.headersSent) res.destroy(); else res.writeHead(502).end() })
  res.on("close", () => up.destroy())
  req.pipe(up)
}

const json = (res, code, body) => res.writeHead(code, { "content-type": "application/json", "cache-control": "no-store" }).end(JSON.stringify(body))
const readBody = (req) => new Promise((ok) => { let b = ""; req.on("data", (c) => (b += c)); req.on("end", () => { try { ok(JSON.parse(b || "{}")) } catch { ok({}) } }) })

// The tower's window bar (its unix socket) answers /cron, /tower, /desktop/*, ... Pages reused from the tower call
// them at the site root; behind the tower's front door that is the window bar already, here they are passed on.
const BAR_PATHS = /^\/(cron|tower|questions|drafts|limits|speech|system-load|issue|hover-refs\.(js|css)|desktop\/.*|push\/.*|sw\.js|devices|boxes|icon\.svg|icon-192\.png|icon-badge\.png)$/
function toBar(req, res, path) {
  const up = request({ socketPath: WINDOW_BAR, method: req.method, path,
    headers: { "content-type": req.headers["content-type"] ?? "application/json", host: "localhost" } }, (answer) => {
    res.writeHead(answer.statusCode, { ...answer.headers, "cache-control": "no-store" })
    answer.pipe(res)
  })
  up.on("error", () => { if (!res.headersSent) res.writeHead(502).end() })
  req.pipe(up)
}
const ASSETS = new URL("file://" + BROWSER.replace(/\/?$/, "/"))   // the tower's own page scripts and styles
const TYPES = { js: "text/javascript", css: "text/css", svg: "image/svg+xml", png: "image/png" }

// The session pages: the tower's own OpenCode page (src/agent_tower/opencode2_page.js), one for the shared server, so
// a tab looks and works as in the tower: its crop, photo and mic buttons, dark and quiet scripts, previews, hover cards.
// Behind the tower's front door /apps/<port>/ reaches it directly; opened here (local tests) this passes it on.
let page = null
async function startTowerPage() {
  const { startPage } = await import(join(TOWER_SRC, "agent_tower", "opencode2_page.js"))
  // The tower's page secret (web.py): with it this page and the terminal tabs' pages share the fixed assets port.
  page = await startPage({ target: OC, password: PASSWORD, secret: process.env.AGENT_TOWER_PAGE_SECRET || randomBytes(16).toString("hex") })
  log(`session pages on ${page.path.replace(/token=.*/, "token=…")}`)
}
function toPage(req, res, head) {
  if (head !== undefined) {   // a socket
    const up = connect(page.port, "127.0.0.1", () => {
      up.write(`${req.method} ${req.url} HTTP/1.1\r\n` + Object.entries(req.headers).map(([k, v]) => `${k}: ${v}\r\n`).join("") + "\r\n")
      if (head?.length) up.write(head)
      up.pipe(res); res.pipe(up)
    })
    for (const [a, b] of [[up, res], [res, up]]) { a.on("error", () => b.destroy()); a.on("close", () => b.destroy()) }
    return
  }
  const up = request({ host: "127.0.0.1", port: page.port, method: req.method, path: req.url, headers: req.headers }, (answer) => {
    res.writeHead(answer.statusCode, answer.headers); answer.pipe(res)
  })
  up.on("error", () => { if (!res.headersSent) res.writeHead(502).end() })
  res.on("close", () => up.destroy())
  req.pipe(up)
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, "http://x")
  if (page && url.pathname.startsWith(`/apps/${page.port}/`)) return toPage(req, res)
  if (BAR_PATHS.test(url.pathname)) return toBar(req, res, url.pathname + url.search)
  if (url.pathname === "/" || url.pathname === PREFIX) return res.writeHead(302, { location: PREFIX + "/" }).end()
  if (!url.pathname.startsWith(PREFIX + "/")) return res.writeHead(404).end()
  const at = url.pathname.slice(PREFIX.length)
  if (at.startsWith("/desktop/")) return toBar(req, res, at + url.search)   // the shared Chrome's picture, input, tabs
  if (at === "/tower-assets/menu.css") {
    const { menuCss } = await import("./menu-css.mjs")
    return res.writeHead(200, { "content-type": "text/css", "cache-control": "no-store" }).end(menuCss(readFileSync(new URL("window-bar.css", ASSETS), "utf8")))
  }
  const asset = at.match(/^\/tower-assets\/([\w.-]+\.(js|css|svg|png))$/)
  if (asset) {
    try {
      return res.writeHead(200, { "content-type": TYPES[asset[2]], "cache-control": "no-store" }).end(readFileSync(new URL(asset[1], ASSETS)))
    } catch { return res.writeHead(404).end() }
  }
  if (at === "/oc/__web/dark.js") {
    // Also trust the tower's dock plugin in this browser, as opencode2_page.js does: OpenCode keeps the "yes" per page
    // address and plugin files (rune.plugin_trust:srv:<origin><prefix>/<id> = sha256 over "path\0content\0").
    let trust = ""
    try {
      const files = (await api("/api/plugin/gui?id=opencode2_gui&include=files")).data?.files ?? []
      if (files.length) {
        const hash = createHash("sha256")
        for (const f of files) hash.update(`${f.path}\0${f.content}\0`)
        trust = `try { localStorage.setItem("rune.plugin_trust:srv:" + location.origin + ${JSON.stringify(`${PREFIX}/oc/agent-tower-dock`)}, ${JSON.stringify(hash.digest("hex"))}) } catch {}\n`
      }
    } catch { /* no dock plugin */ }
    return res.writeHead(200, { "content-type": "text/javascript", "cache-control": "no-store" }).end(DARK + "\n" + trust)
  }
  if (at.startsWith("/oc/") || at === "/oc") return proxy(req, res, (at.slice(3) || "/") + url.search)
  if (at === "/") {
    return res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" })
      .end(readFileSync(new URL("shell.html", HERE)))
  }
  if (at === "/api/state") {
    res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store", connection: "keep-alive" })
    res.write(`data: ${JSON.stringify(view())}\n\n`)
    listeners.add(res)
    const ping = setInterval(() => res.write(": ping\n\n"), 20000)
    req.on("close", () => { listeners.delete(res); clearInterval(ping) })
    return
  }
  if (at === "/api/folders") return json(res, 200, { home: WORK, folders: folders() })
  const m = at.match(/^\/api\/(\w+)$/)
  if (m && actions[m[1]] && req.method === "POST") {
    try { return json(res, 200, await actions[m[1]](await readBody(req))) }
    catch (e) { log(m[1], e.message); return json(res, 500, { error: e.message }) }
  }
  res.writeHead(404).end()
})

// OpenCode's terminal panel and other sockets: same request with the password, then bytes both ways.
server.on("upgrade", (req, socket, head) => {
  const url = new URL(req.url, "http://x")
  if (page && url.pathname.startsWith(`/apps/${page.port}/`)) return toPage(req, socket, head)
  const at = url.pathname.slice(PREFIX.length)
  if (!url.pathname.startsWith(PREFIX + "/oc/")) return socket.end("HTTP/1.1 404 Not Found\r\n\r\n")
  const headers = { ...req.headers, host: `127.0.0.1:${OC_PORT}`, authorization: AUTH }
  for (const h of ["cookie", "origin", "referer"]) delete headers[h]
  const up = connect(OC_PORT, "127.0.0.1", () => {
    up.write(`GET ${at.slice(3)}${url.search} HTTP/1.1\r\n` + Object.entries(headers).map(([k, v]) => `${k}: ${v}\r\n`).join("") + "\r\n")
    if (head?.length) up.write(head)
    up.pipe(socket); socket.pipe(up)
  })
  for (const [a, b] of [[up, socket], [socket, up]]) { a.on("error", () => b.destroy()); a.on("close", () => b.destroy()) }
})

mkdirSync(HOME, { recursive: true })
writeWebTabs()
await startOpenCode()
setTimeout(syncTower, 3000)   // after the plugin's SessionStart/End of this start settled
await startTowerPage()
await loadModels()
await bootstrap()
follow()
server.listen(PORT, "127.0.0.1", () => log(`web app on http://127.0.0.1:${PORT}${PREFIX}/`))
