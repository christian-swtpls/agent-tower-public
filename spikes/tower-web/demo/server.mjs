// tower-web demo: our own tab bar over ONE OpenCode 2 server, no tmux.
//
//   node server.mjs            -> http://127.0.0.1:47900/apps/47900/  (the tower's front door serves /apps/47900/)
//
// One process does it all:
//   - starts `opencode2 serve` (own config + DB under ~/.local/share/tower-web-demo, nothing shared with the tower)
//   - reads its event stream and keeps a live list of sessions: busy / idle / waits for a permission or a question
//   - serves the shell page (shell.html): our tab bar, one OpenCode frame per open tab, Allow/Deny in the bar
//   - proxies OpenCode's own app under /apps/47900/oc/ (adds the server password, dark theme, sounds off)
import { spawn } from "node:child_process"
import { createServer, request } from "node:http"
import { connect } from "node:net"
import { createHash, randomBytes } from "node:crypto"
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, realpathSync, statSync, watchFile, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const PORT = Number(process.env.DEMO_PORT ?? 47900)
const OC_PORT = Number(process.env.DEMO_OC_PORT ?? 47811)
const PREFIX = `/apps/${PORT}`
const HOME = join(homedir(), ".local/share/tower-web-demo")
const WORK = join(homedir(), "work")
const HERE = new URL(".", import.meta.url)
const WINDOW_BAR = join(homedir(), ".local/share/browser-tmux/window-bar.sock")
const PASSWORD = randomBytes(16).toString("hex")
const AUTH = "Basic " + Buffer.from(`opencode:${PASSWORD}`).toString("base64")
const OC = `http://127.0.0.1:${OC_PORT}`
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a)

// ------------------------------------------------------------------ OpenCode server ----

// The tower's own pieces, loaded into this one server so its logic is reused, not rewritten:
//   plugins/agent-tower.js  the tower's OpenCode plugin: hooks -> the tower's DB (status, questions, drafts, plan),
//                           its reporting rules in each session's system prompt, Claude Code's hooks
//   opencode2_gui           the tower's panels in OpenCode's own dock
//   agent-tower MCP         ask_user, draft_message, notify_user, message_session, ... (caller found by its open tool call)
// The tower's code comes from this checkout (TOWER_SRC, default: the repo this demo lives in), run through a wrapper
// `agent-tower` with PYTHONPATH set, so the demo can use tower changes (web_tabs.py) before they are released.
const TOWER_SRC = process.env.TOWER_SRC ?? new URL("../../../src", import.meta.url).pathname
const TOWER_PY = process.env.TOWER_PYTHON ?? "/opt/agent-tower/venv/bin/python"
const BIN = join(HOME, "bin")
const WEB_TABS = join(HOME, "web-tabs.json")
const TOWER = join(HOME, "tower")   // copies of the tower's OpenCode plugin files, with BIN filled in
function installTower() {
  mkdirSync(BIN, { recursive: true })
  writeFileSync(join(BIN, "agent-tower"), `#!/bin/sh\nexport PYTHONPATH=${JSON.stringify(TOWER_SRC)}\nexport AGENT_TOWER_WEB_TABS=${JSON.stringify(WEB_TABS)}\n` +
    `exec ${TOWER_PY} -c "import sys; from agent_tower.cli import main; sys.exit(main())" "$@"\n`, { mode: 0o755 })
  const src = join(TOWER_SRC, "agent_tower")
  mkdirSync(TOWER, { recursive: true })
  for (const f of ["opencode2_plugin.js", "opencode_plugin.js"]) {
    writeFileSync(join(TOWER, f), readFileSync(join(src, f), "utf8").replaceAll("__AGENT_TOWER_BIN__", join(BIN, "agent-tower")))
  }
  cpSync(join(src, "opencode2_gui"), join(TOWER, "opencode2_gui"), { recursive: true })
}
function writeConfig() {
  installTower()
  const dir = join(HOME, "config")
  mkdirSync(join(dir, "plugins"), { recursive: true })
  const file = join(dir, "opencode.jsonc")
  writeFileSync(join(dir, "plugins", "agent-tower.js"), `export { default } from ${JSON.stringify(join(TOWER, "opencode2_plugin.js"))}\n`)
  // The tower's OpenCode config as it is (model, permissions, every MCP server: linear, notion, slack, browse, ...) and
  // its slash commands; only the agent-tower MCP runs from this checkout, and the plugins are ours. Sign-ins (Slack's
  // OAuth) are not copied: two servers sharing one refresh token can log each other out. Sign in once with /mcps.
  const TOWER_CONFIG = join(homedir(), ".local/share/agent-tower/opencode2/config")
  let parsed = {}
  try {
    parsed = JSON.parse(readFileSync(join(TOWER_CONFIG, "opencode.jsonc"), "utf8").replace(/^\s*\/\/.*$/gm, "").replace(/,(\s*[}\]])/g, "$1"))
  } catch { /* defaults */ }
  const servers = { ...(parsed.mcp?.servers ?? {}) }
  servers["agent-tower"] = { ...(servers["agent-tower"] ?? { type: "local", codemode: false }), command: [join(BIN, "agent-tower"), "mcp"] }
  servers["chrome-devtools"] ??= { type: "local", codemode: false, command: ["chrome-devtools-mcp", "--browserUrl=http://127.0.0.1:9222"] }
  try { cpSync(join(TOWER_CONFIG, "commands"), join(dir, "commands"), { recursive: true }) } catch { /* none */ }
  writeFileSync(file, JSON.stringify({
    ...parsed, $schema: "https://opencode.ai/config.json", model: parsed.model ?? "claude-agent/sonnet",
    plugins: existsSync(join(TOWER, "opencode2_gui")) ? [join(TOWER, "opencode2_gui")] : [],
    mcp: { ...(parsed.mcp ?? {}), servers },
  }, null, 2), { mode: 0o600 })
  return dir
}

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
  const env = { ...process.env, OPENCODE_PASSWORD: PASSWORD, OPENCODE_CONFIG_DIR: writeConfig(),
    OPENCODE_DB: join(HOME, "opencode.db"), OPENCODE_DISABLE_AUTOUPDATE: "1",
    PATH: `${BIN}:${process.env.PATH}`, AGENT_TOWER_WEB_TABS: WEB_TABS }
  delete env.OPENCODE_SERVER_PASSWORD
  delete env.TMUX_PANE; delete env.TMUX   // not this tab's pane: the web tower's sessions have none
  // Nor the session that started this demo (its tower markers, OpenCode's own ids).
  for (const k of Object.keys(env)) if (/^(AGENT_TOWER_OPENCODE|OPENCODE_SESSION|OPENCODE_RUN|CLAUDECODE|CLAUDE_CODE_)/.test(k)) delete env[k]
  // The real binary, not the `opencode2` link: the tower knows an OpenCode server by its process name `opencode`.
  let program = "opencode2"
  try { program = realpathSync("/usr/local/bin/opencode2") } catch { /* PATH's */ }
  const child = spawn(program, ["serve", "--hostname", "127.0.0.1", "--port", String(OC_PORT)],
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
const syncTower = () => { try { spawn(join(BIN, "agent-tower"), ["web-tabs", "sync"], { stdio: "ignore" }).on("error", () => {}) } catch { /* no tower */ } }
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

function onEvent(ev) {
  const d = ev.data ?? {}
  const id = d.sessionID
  if (ev.type === "session.created") { upsert({ id, title: d.title, location: d.location, parentID: d.parentID }); return changed() }
  if (!id) return
  const s = sessions.get(id)
  if (!s) { if (/^session\.(renamed|update|execution)/.test(ev.type)) refresh(id); return }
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
    case "session.execution.started": s.status = s.pending.length ? "waiting" : "busy"; s.since = Date.now(); break
    case "session.execution.succeeded":
      s.status = "idle"; s.pending = []; s.done = Date.now(); refresh(id); usage(id)
      if (s.closeAfter) { s.closeAfter = false; actions.close({ id }) }   // "Close with learnings": the wrap-up turn ended
      break
    case "session.execution.failed": s.status = "error"; s.pending = []; break
    case "session.execution.interrupted": s.status = "idle"; s.pending = []; break
    case "permission.asked": addPending(s, { kind: "permission", id: d.id, text: describe(d) }); break
    case "permission.replied": dropPending(s, d.id ?? d.requestID); break
    case "form.created": addPending(s, { kind: "question", id: d.id ?? d.formID, text: formText(d) }); break
    case "form.replied": case "form.cancelled": dropPending(s, d.id ?? d.formID); break
    case "session.renamed": case "session.metadata.updated": refresh(id); return
    case "session.archived": case "session.deleted": s.archived = true; break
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
  async move({ id, to }) {
    meta.open = meta.open.filter((x) => x !== id); meta.open.splice(Math.max(0, Math.min(to, meta.open.length)), 0, id)
    saveMeta(); changed(); return {}
  },
  async color({ id, color }) { if (color) meta.colors[id] = color; else delete meta.colors[id]; saveMeta(); changed(); return {} },
  async rename({ id, title }) { await api(`/api/session/${id}`, { title }, "PATCH"); await refresh(id); return {} },
  async permission({ id, request: req, decision }) {
    await api(`/api/session/${id}/permission/${req}/reply`, { decision })
    const s = sessions.get(id); if (s) { dropPending(s, req); changed() }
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
          .replace(/<meta charset="utf-8">/i, (m) => `${m}<script src="__demo/dark.js"></script>`))   // CSP: no inline scripts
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
const ASSETS = new URL("../../../browser/", import.meta.url)   // the tower's own page scripts and styles
const TYPES = { js: "text/javascript", css: "text/css", svg: "image/svg+xml", png: "image/png" }

// The session pages: the tower's own OpenCode page (src/agent_tower/opencode2_page.js), one for the shared server, so
// a tab looks and works as in the tower: its crop, photo and mic buttons, dark and quiet scripts, previews, hover cards.
// Behind the tower's front door /apps/<port>/ reaches it directly; opened here (local tests) this passes it on.
let page = null
async function startTowerPage() {
  const { startPage } = await import(join(TOWER_SRC, "agent_tower", "opencode2_page.js"))
  page = await startPage({ target: OC, password: PASSWORD, secret: randomBytes(16).toString("hex") })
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
  if (at === "/oc/__demo/dark.js") {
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
server.listen(PORT, "127.0.0.1", () => log(`tower-web demo on http://127.0.0.1:${PORT}${PREFIX}/`))
