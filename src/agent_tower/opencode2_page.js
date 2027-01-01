// OpenCode 2's web page for a tab, under /apps/<port>/ (docs/opencode.md, "OpenCode 2"). opencode2.py starts it with node
// and writes one line to stdin: {"target": <server>, "password", "secret"}. It prints the page's address, and ends when
// stdin closes.
//
// OpenCode 2's page loads by relative paths, so it runs under a prefix as it is. This adds:
//   - who gets in: a token in the address, then a cookie; the server's password never reaches the browser;
//   - the frame that crops OpenCode's own bars, with the photo and microphone buttons (opencode2_tools.js);
//   - the preview for session cards (opencode2_preview.js);
//   - one address for the app's big files, whatever the tab (below).
import { createServer, request } from "node:http"
import { connect } from "node:net"
import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto"
import { createInterface } from "node:readline"
import { readFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
import { previewOf } from "./opencode2_preview.js"

const HOST = "127.0.0.1"
const FOREVER = "private, max-age=31536000, immutable"
const JSON_HEADERS = { "content-type": "application/json", "cache-control": "no-store" }

const same = (a, b) => {
  const [x, y] = [Buffer.from(String(a ?? "")), Buffer.from(String(b))]
  return x.length === y.length && timingSafeEqual(x, y)
}

// The app is 29 MB, 9 MB compressed, and a browser keeps files by address, where every tab has its own port. So the
// files whose name says their version, and which hold no secrets, come from one fixed port. Whichever tab's page has the
// port serves them; when that tab closes, another takes it within a second. The answer to /ok shows that it is one of
// ours, with the same version of the app, not another program that happens to listen there.
export const ASSETS_PORT = 38711
export const SHARED = /^\/(?:[\w/-]+\.wasm\?v=[\w-]+|[\w-]+\.[0-9a-f]{12}\.wasm|fonts\/[\w.-]+\.woff2)$/
const proof = (secret, version, nonce) => createHmac("sha256", secret).update(`${version} ${nonce}`).digest("hex")

function shareAssets({ pass, secret, version, port }) {
  const server = createServer((req, res) => {
    const path = req.url.replace(/^\/apps\/\d+/, "")
    if (path.startsWith("/ok?")) return res.end(proof(secret, version, path.slice(4)))
    if (req.method !== "GET" || !SHARED.test(path)) return res.writeHead(404).end()
    pass(req, res, path)
  })
  let closed = false, retry
  const take = () => { if (!closed) server.listen(port, HOST) }
  server.on("error", () => { retry = setTimeout(take, 1000); retry.unref() })
  take()
  server.unref()
  return () => { closed = true; clearTimeout(retry); server.close(); server.closeAllConnections() }
}

function sharedIsUp({ secret, version, port }) {
  let seen = 0
  return async () => {
    if (Date.now() - seen < 1000) return true
    const nonce = randomBytes(8).toString("hex")
    try {
      const answer = await fetch(`http://${HOST}:${port}/ok?${nonce}`, { signal: AbortSignal.timeout(300) })
      if (!answer.ok || !same(await answer.text(), proof(secret, version, nonce))) return false
      seen = Date.now()
      return true
    } catch { return false }
  }
}

// tools.js also loads /hover-refs.js from the Tower's window bar (same origin): hover cards for issue and PR refs in the
// chat, read from the app's accessibility layer (browser/hover-refs.js).
// OpenCode draws its bars itself (on a canvas), so they can only be cropped: the page sits in a frame that is taller
// than its window and pushed up. Narrow: tab row, Session | Changes, project (133 px). Wide: the tab row (44 px).
const wrapper = (prefix, query) => `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover,interactive-widget=resizes-content"><title>OpenCode</title>
<style>html,body{margin:0;height:100%;overflow:hidden;background:#080808}iframe{--crop:44px;position:absolute;left:0;top:calc(-1*var(--crop));width:100%;height:calc(100% + var(--crop));border:0}
#tools{position:fixed;right:16px;bottom:20px;display:flex}#tools button{width:44px;height:44px;border:0;padding:11px;background:none;color:#a0a0a0;border-radius:10px;touch-action:manipulation}
#tools svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}#mic[aria-pressed=true]{background:#c93a35;color:#fff}
#words{position:fixed;left:14px;right:14px;bottom:64px;padding:12px 14px;border-radius:12px;background:#272c34;color:#eaedf2;font:15px/1.4 system-ui,sans-serif;max-height:35vh;overflow:auto;box-shadow:0 4px 14px #0008}#words[hidden]{display:none}
@media (max-width:767px){iframe{--crop:133px}iframe.bars{--crop:0px}#tools{right:auto;left:192px;bottom:5px}}</style>
<iframe title="OpenCode" allow="clipboard-read; clipboard-write; microphone" src="${prefix}/?${query.replace(/&/g, "&amp;").replace(/"/g, "&quot;")}"></iframe><script src="${prefix}/__tower/tools.js"></script></html>`

// Always dark: OpenCode's "system" appearance follows prefers-color-scheme, so the page is told the system is dark, and
// its boot screen gets theme=dark. Runs in OpenCode's page before its own scripts (page() below).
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
  document.documentElement.dataset.scheme = "dark"
  document.documentElement.style.colorScheme = "dark"
})()
`

// The Tower's dock plugin (opencode2_gui), enabled without OpenCode's "Enable plugin?" dialog. OpenCode keeps that yes
// in the browser, per page address (each tab has its own port, so every new tab asked again) and per version of the
// plugin's files: `rune.plugin_trust:srv:<origin>/apps/<port>/<manifest id>` = SHA-256 over each file as
// `path \0 content \0`, in the order the server lists them (checked on 2.6.7). The page sets it before OpenCode's
// scripts run, from the files this page's server serves; a different hash (other files) still asks.
const GUI_ID = "opencode2_gui"
const GUI_NAME = (() => {
  try { return readFileSync(new URL("./opencode2_gui/plugin.toml", import.meta.url), "utf8").match(/^id\s*=\s*"([^"]+)"/m)?.[1] }
  catch { return undefined }
})()
const trustScript = (prefix, hash) => `try { localStorage.setItem("rune.plugin_trust:srv:" + location.origin + ${JSON.stringify(`${prefix}/${GUI_NAME}`)}, ${JSON.stringify(hash)}) } catch {}\n`

// OpenCode's web page plays sound effects (agent done, permission, question, error, interface clicks); the owner wants
// them off (2026-12-26). OpenCode keeps its settings per browser in `opencode.global.dat:settings.v3` (checked on
// 2.6.7); a browser that has none yet starts with every sound off. Once settings exist, the user's own choice stands.
const QUIET = `try { const k = "opencode.global.dat:settings.v3"; if (!localStorage.getItem(k)) localStorage.setItem(k, ${JSON.stringify(JSON.stringify({ sounds: { agentEnabled: false, permissionsEnabled: false, questionsEnabled: false, errorsEnabled: false, interfaceEnabled: false } }))}) } catch {}\n`

async function guiHash(ask) {
  if (!GUI_NAME) return null
  try {
    const answer = await ask(`/api/plugin/gui?id=${GUI_ID}&include=files`)
    const files = answer.ok ? (await answer.json())?.data?.files : null
    if (!Array.isArray(files) || !files.length) return null
    const hash = createHash("sha256")
    for (const f of files) hash.update(`${f.path}\0${f.content}\0`)
    return hash.digest("hex")
  } catch { return null }
}

// startPage({ target, password, secret }) -> { port, path, close }
// onListening: called once, when the page first opens OpenCode's event stream. From then on it sees every turn as it
// happens; a turn before that (the tab's first prompt, sent while the page loads) can fall between the history it read
// and the stream, and show only after a reload. The tab's process waits for it before sending the first prompt.
export async function startPage({ target, password, secret, assetsPort = ASSETS_PORT, onListening = () => {} }) {
  let listening = false
  const token = randomBytes(16).toString("hex")
  const auth = "Basic " + Buffer.from(`opencode:${password}`).toString("base64")
  const upstream = new URL(target)
  const sockets = new Set()
  let prefix = "", cookie = ""

  const ask = (path) => fetch(new URL(path, upstream), { headers: { authorization: auth }, signal: AbortSignal.timeout(4000) })
  const version = (await (await ask("/")).text().catch(() => "")).match(/\.wasm\?v=([\w-]+)|[?&]v=([\w-]+)/)?.slice(1).find(Boolean) ?? "0"

  const signedIn = (req, url) => same(url.searchParams.get("token"), token) ||
    (req.headers.cookie ?? "").split(/;\s*/).some((c) => c.startsWith(cookie + "=") && same(c.slice(cookie.length + 1), token))
  const parse = (req) => {
    try {
      const url = new URL(req.url, "http://tower")
      return url.pathname.startsWith(prefix + "/") ? url : null
    } catch { return null }
  }
  // What OpenCode gets: its own path, host and password, none of the Tower's.
  function forward(req, url) {
    url.searchParams.delete("token")
    const headers = { ...req.headers, host: upstream.host, authorization: auth }
    for (const name of ["cookie", "origin", "referer"]) delete headers[name]
    return { path: (url.pathname.slice(prefix.length) || "/") + url.search, headers }
  }
  // One of the app's versioned files, compressed as the browser takes it.
  function asset(req, res, path) {
    const headers = { host: upstream.host, authorization: auth }
    if (req.headers["accept-encoding"]) headers["accept-encoding"] = req.headers["accept-encoding"]
    const up = request({ hostname: upstream.hostname, port: upstream.port, path, headers }, (answer) => {
      const out = { "cache-control": answer.statusCode === 200 ? FOREVER : "no-store", vary: "accept-encoding" }
      for (const name of ["content-type", "content-encoding", "content-length"]) if (answer.headers[name]) out[name] = answer.headers[name]
      res.writeHead(answer.statusCode, out)
      answer.on("error", () => res.destroy())
      answer.pipe(res)
    })
    up.on("error", () => { if (res.headersSent) res.destroy(); else res.writeHead(502).end() })
    res.on("close", () => up.destroy())
    up.end()
  }
  const shared = { secret, version, port: assetsPort }
  const isUp = sharedIsUp(shared)
  // The holder's proof is not enough: it must also serve the file. A holder whose own server can't serve it (404)
  // would leave this tab with no wasm, so this tab serves the file itself instead of redirecting.
  async function holderServes(path) {
    if (!(await isUp())) return false
    try {
      const answer = await fetch(`http://${HOST}:${assetsPort}${path}`, { signal: AbortSignal.timeout(2000) })
      await answer.body?.cancel()
      return answer.ok
    } catch { return false }
  }

  async function preview(url, res) {
    const session = url.searchParams.get("session") ?? ""
    const send = (code, body) => res.writeHead(code, JSON_HEADERS).end(JSON.stringify(body))
    if (!/^ses_[A-Za-z0-9]+$/.test(session)) return send(400, {})
    try {
      const answer = await ask(`/api/session/${session}/message?limit=12&order=desc`)
      return answer.ok ? send(200, { messages: previewOf((await answer.json()).data) }) : send(502, {})
    } catch { return send(502, {}) }
  }

  // OpenCode's own page, with DARK loaded before anything of its own.
  function page(path, headers, res) {
    delete headers["accept-encoding"]
    const up = request({ hostname: upstream.hostname, port: upstream.port, path, headers }, (answer) => {
      const chunks = []
      answer.on("data", (c) => chunks.push(c))
      answer.on("error", () => res.destroy())
      answer.on("end", () => {
        const out = { ...answer.headers, "cache-control": "no-store" }
        for (const name of ["connection", "keep-alive", "transfer-encoding", "content-length", "etag"]) delete out[name]
        const body = Buffer.concat(chunks).toString()
        res.writeHead(answer.statusCode, out).end(String(out["content-type"] ?? "").startsWith("text/html")
          ? body.replace(/<meta charset="utf-8">/i, (m) => `${m}<script src="__tower/dark.js"></script>`) : body)
      })
    })
    up.on("error", () => { if (res.headersSent) res.destroy(); else res.writeHead(502).end() })
    up.end()
  }

  const server = createServer(async (req, res) => {
    const url = parse(req)
    if (!url) return res.writeHead(404).end()
    if (!signedIn(req, url)) return res.writeHead(401, { "content-type": "text/plain" }).end("Open this page from its tab.")
    const at = url.pathname.slice(prefix.length)
    if (at === "/" && !url.searchParams.has("inner")) {
      url.searchParams.delete("token")
      url.searchParams.set("inner", "1")
      return res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store",
        "set-cookie": `${cookie}=${token}; Path=${prefix}/; HttpOnly; SameSite=Strict` }).end(wrapper(prefix, url.searchParams.toString()))
    }
    if (at === "/__tower/preview") return preview(url, res)
    if (at === "/__tower/tools.js") {
      return res.writeHead(200, { "content-type": "text/javascript; charset=utf-8", "cache-control": "no-store" })
        .end(readFileSync(new URL("./opencode2_tools.js", import.meta.url)))
    }
    const { path, headers } = forward(req, url)
    if (req.method === "GET" && SHARED.test(path)) {
      return await holderServes(path) ? res.writeHead(307, { location: `/apps/${assetsPort}${path}`, "cache-control": "no-store" }).end()
        : asset(req, res, path)
    }
    if (req.method === "GET" && /\.(js|css)\?v=[\w-]+$/.test(path)) return asset(req, res, path)
    if (at === "/__tower/dark.js") {
      const hash = await guiHash(ask)
      return res.writeHead(200, { "content-type": "text/javascript; charset=utf-8", "cache-control": "no-store" })
        .end(DARK + QUIET + (hash ? trustScript(prefix, hash) : ""))
    }
    if (req.method === "GET" && at === "/") return page(path, headers, res)
    const up = request({ hostname: upstream.hostname, port: upstream.port, method: req.method, path, headers }, (answer) => {
      const out = { ...answer.headers }
      for (const name of ["connection", "keep-alive", "transfer-encoding"]) delete out[name]
      if (String(out["content-type"] ?? "").startsWith("text/html")) out["cache-control"] = "no-store"
      res.writeHead(answer.statusCode, out)
      res.flushHeaders()
      if (!listening && answer.statusCode === 200 && /^\/api\/event(\?|$)/.test(path)) {
        listening = true
        onListening()
      }
      answer.on("error", () => res.destroy())
      answer.pipe(res)
    })
    up.on("error", () => { if (res.headersSent) res.destroy(); else res.writeHead(502).end() })
    res.on("close", () => up.destroy())   // an event stream ends with the page that reads it
    req.pipe(up)
  })

  // Sockets (OpenCode's terminal panel): the same request, then bytes both ways.
  server.on("upgrade", (req, socket, head) => {
    const url = parse(req)
    if (!url || !signedIn(req, url)) return socket.end("HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\n")
    const { path, headers } = forward(req, url)
    const up = connect(Number(upstream.port), upstream.hostname, () => {
      up.write(`GET ${path} HTTP/1.1\r\n` + Object.entries(headers).map(([k, v]) => `${k}: ${v}\r\n`).join("") + "\r\n")
      if (head?.length) up.write(head)
      up.pipe(socket)
      socket.pipe(up)
    })
    for (const [one, other] of [[up, socket], [socket, up]]) {
      one.on("error", () => other.destroy())
      one.on("close", () => other.destroy())
    }
  })
  server.on("connection", (socket) => { sockets.add(socket); socket.on("close", () => sockets.delete(socket)) })

  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, HOST, resolve) })
  const { port } = server.address()
  prefix = `/apps/${port}`
  cookie = `tower_opencode_${port}`
  const unshare = shareAssets({ ...shared, pass: asset })
  return { port, path: `${prefix}/?token=${token}`,
    close: () => { unshare(); server.close(); for (const socket of sockets) socket.destroy() } }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const lines = createInterface({ input: process.stdin })
  // stdout: the page's address, then "listening" once its page reads OpenCode's events (opencode2.wait_for_page)
  lines.once("line", async (line) => {
    process.stdout.write((await startPage({ ...JSON.parse(line), onListening: () => process.stdout.write("listening\n") })).path + "\n")
  })
  lines.on("close", () => process.exit())
}
