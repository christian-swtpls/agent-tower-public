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
import { randomBytes } from "node:crypto"
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const PORT = Number(process.env.DEMO_PORT ?? 47900)
const OC_PORT = Number(process.env.DEMO_OC_PORT ?? 47811)
const PREFIX = `/apps/${PORT}`
const HOME = join(homedir(), ".local/share/tower-web-demo")
const WORK = join(homedir(), "work")
const HERE = new URL(".", import.meta.url)
const PASSWORD = randomBytes(16).toString("hex")
const AUTH = "Basic " + Buffer.from(`opencode:${PASSWORD}`).toString("base64")
const OC = `http://127.0.0.1:${OC_PORT}`
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a)

// ------------------------------------------------------------------ OpenCode server ----

function writeConfig() {
  const dir = join(HOME, "config")
  mkdirSync(dir, { recursive: true })
  const file = join(dir, "opencode.jsonc")
  if (existsSync(file)) return dir
  // The tower's OpenCode permissions and model, its Chrome MCP; not its plugins (they assume one tmux pane per server).
  let permissions = [], model = "claude-agent/sonnet"
  try {
    const real = readFileSync(join(homedir(), ".local/share/agent-tower/opencode2/config/opencode.jsonc"), "utf8")
    const parsed = JSON.parse(real.replace(/^\s*\/\/.*$/gm, "").replace(/,(\s*[}\]])/g, "$1"))
    permissions = parsed.permissions ?? []
    model = parsed.model ?? model
  } catch { /* defaults */ }
  writeFileSync(file, JSON.stringify({
    $schema: "https://opencode.ai/config.json", model, permissions,
    mcp: { servers: { "chrome-devtools": { type: "local", codemode: false,
      command: ["chrome-devtools-mcp", "--browserUrl=http://127.0.0.1:9222"] } } },
  }, null, 2))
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
    OPENCODE_DB: join(HOME, "opencode.db"), OPENCODE_DISABLE_AUTOUPDATE: "1" }
  delete env.OPENCODE_SERVER_PASSWORD
  const child = spawn("opencode2", ["serve", "--hostname", "127.0.0.1", "--port", String(OC_PORT)],
    { cwd: WORK, env, stdio: ["ignore", "inherit", "inherit"] })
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
let meta = { open: [], colors: {} }
try { meta = { ...meta, ...JSON.parse(readFileSync(metaFile, "utf8")) } } catch { /* first run */ }
const saveMeta = () => writeFileSync(metaFile, JSON.stringify(meta, null, 1))

function upsert(info) {
  if (!info?.id || info.parentID) return   // subagents are not tabs
  const s = sessions.get(info.id) ?? { id: info.id, status: "idle", pending: [] }
  s.title = info.title || s.title || "New session"
  s.folder = info.location?.directory ?? s.folder
  s.updated = info.time?.updated ?? s.updated
  s.cost = info.cost ?? s.cost
  if (info.time?.archived) s.archived = true
  sessions.set(info.id, s)
}
const refresh = async (id) => { try { upsert((await api(`/api/session/${id}`)).data) } catch { /* gone */ } changed() }

async function bootstrap() {
  const list = await api("/api/session?limit=100&order=desc&parentID=null&archived=false")
  for (const info of list.data ?? []) upsert(info)
  for (const id of meta.open) if (!sessions.has(id)) await refresh(id)
  const active = await api("/api/session/active").catch(() => null)
  for (const id of Object.keys(active?.data ?? {})) { const s = sessions.get(id); if (s) s.status = "busy" }   // {id: {type: "running"}}
  for (const s of sessions.values()) {
    if (!meta.open.includes(s.id)) continue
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
    case "session.execution.started": s.status = s.pending.length ? "waiting" : "busy"; break
    case "session.execution.succeeded": s.status = "idle"; s.pending = []; s.done = Date.now(); refresh(id); break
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

// The shell's view: open tabs in order, then the rest (for "Open…").
function view() {
  const all = [...sessions.values()].filter((s) => !s.archived)
  const tab = (s) => ({ ...s, color: meta.colors[s.id] ?? "" })
  return {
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

async function newSession({ folder, prompt, title }) {
  folder = folder || WORK
  if (!existsSync(folder)) throw new Error(`no folder ${folder}`)
  const body = { location: { directory: folder } }
  if (title) body.title = title
  const id = (await api("/api/session", body)).data.id
  upsert({ id, title: title || "New session", location: { directory: folder } })
  meta.open.push(id); saveMeta(); changed()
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
  async open({ id }) { if (!meta.open.includes(id)) meta.open.push(id); saveMeta(); await refresh(id); return {} },
  async close({ id }) { meta.open = meta.open.filter((x) => x !== id); saveMeta(); changed(); return {} },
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

const server = createServer(async (req, res) => {
  const url = new URL(req.url, "http://x")
  if (url.pathname === "/" || url.pathname === PREFIX) return res.writeHead(302, { location: PREFIX + "/" }).end()
  if (!url.pathname.startsWith(PREFIX + "/")) return res.writeHead(404).end()
  const at = url.pathname.slice(PREFIX.length)
  if (at === "/oc/__demo/dark.js") return res.writeHead(200, { "content-type": "text/javascript", "cache-control": "no-store" }).end(DARK)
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
await startOpenCode()
await bootstrap()
follow()
server.listen(PORT, "127.0.0.1", () => log(`tower-web demo on http://127.0.0.1:${PORT}${PREFIX}/`))
