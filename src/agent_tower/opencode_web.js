// opencode's own web page for a tab that runs its TUI, under /apps/<port>/ (docs/opencode.md, "The page").
//
// The TUI's process also serves opencode's web UI (`opencode --port N`, which `agent-tower opencode` starts), on the
// same live sessions. That page only works at the root of a site: absolute /assets, its API at location.origin, its
// router on the whole path. The Tower's front door serves apps under /apps/<port>/, so this small proxy, started by
// the Tower's plugin inside opencode, stands between the two:
//   - in text files it puts the prefix before /assets/ and before the path Vite preloads chunks from;
//   - a script that runs before the page's own prefixes its requests and sockets, and shows the router a path without
//     the prefix;
//   - it holds the server's password. The page signs in with a token in its address, then a cookie.
// Not a plugin: opencode loads every file in its plugins folder, so this one stays in the package.
import { createServer, request } from "node:http"
import { connect } from "node:net"
import { randomBytes, timingSafeEqual } from "node:crypto"

const SHIM = "__tower/shim.js"
const TEXT = /^(text\/(html|css|javascript)|application\/javascript)/

// The Tower's tabs are the tabs: opencode's own bar (home, session tabs, +) goes. What a page puts at its right end (the
// review panel's button) moves into the session's title row. A narrow page's Session | Changes row goes too, unless
// Changes is open: it is the way back.
const STYLE = `[data-slot="titlebar-v2"]{position:absolute!important;top:0;right:0;z-index:30;height:0!important;background:none!important}
[data-slot="titlebar-v2"]>div{overflow:visible!important;padding:0!important}
[data-slot="titlebar-v2"]>div>:not(:has(#opencode-titlebar-right)){display:none!important}
#opencode-titlebar-right{position:absolute;top:18px;right:14px}
[data-component="tabs"]:has(>[data-slot="tabs-list"]>[data-value="changes"]):has(>[data-slot="tabs-list"]>[data-value="session"]>[data-selected]){display:none!important}
@media (min-width:768px){[data-session-title]{padding-right:52px!important}}`

// Issue and PR hover cards (browser/hover-refs.js), from the Tower's window bar at the site's root: after the prefixing
// above, so its address stays /hover-refs.js.
const HOVER = `<script src="/hover-refs.js" data-mode="dom" defer></script>`

const same = (a, b) => {
  const [x, y] = [Buffer.from(String(a ?? "")), Buffer.from(String(b))]
  return x.length === y.length && timingSafeEqual(x, y)
}

export function rewrite(text, type, prefix) {
  if (type.startsWith("text/html")) {
    return text.replace(/((?:src|href)=")\/(?!\/)/g, `$1${prefix}/`)
      .replace(/<link rel="manifest"[^>]*>/, "")   // fetched without the cookie; the Tower is the app to install
      .replace("<head>", `<head><script src="${prefix}/${SHIM}"></script><style>${STYLE}</style>${HOVER}`)
  }
  const out = text.replace(/(["'`(])\/assets\//g, `$1${prefix}/assets/`)
  if (type.startsWith("text/css")) return out
  return out.replace(/return"\/"\+([\w$]+)\}/g, `return"${prefix}/"+$1}`)
    .replace(/(?:window\.)?location\.reload\(\)/g, "window.__towerReload()")
}

// Runs in the page, before anything of opencode's. Written as a function so that editors and node check it.
function shim(prefix, start) {
  const asked = new URLSearchParams(location.search).get("start")
  const fix = (url) => {
    const u = new URL(url, location.href)
    if (u.host === location.host && !u.pathname.startsWith(prefix + "/")) u.pathname = prefix + u.pathname
    return u.href
  }
  window.__towerReload = () => {
    location.replace(`${prefix}/?start=${encodeURIComponent(location.pathname + location.search + location.hash)}`)
  }
  const path = asked ?? start
  history.replaceState(null, "", path.startsWith("/") && !path.startsWith("//") ? path : "/")
  if (!localStorage.getItem("opencode-color-scheme")) localStorage.setItem("opencode-color-scheme", "dark")
  // Which sessions its own tab bar shows: opencode keeps that per address, and in the Tower every opencode tab has the
  // same one. Each would show the others' sessions and work on them beside the process that runs them.
  const own = (key) => String(key).startsWith("opencode.window.")
  for (const name of ["getItem", "setItem", "removeItem"]) {
    const real = Storage.prototype[name]
    Storage.prototype[name] = function (key, ...rest) {
      return this === localStorage && own(key) ? real.call(sessionStorage, `${prefix} ${key}`, ...rest)
        : real.call(this, key, ...rest)
    }
  }
  const realFetch = window.fetch.bind(window)
  window.fetch = async (input, init) => {
    if (!(input instanceof Request)) return realFetch(fix(input), init)
    const r = new Request(input, init)
    // Its body is read first: a streamed upload needs HTTP/2.
    const body = r.method === "GET" || r.method === "HEAD" ? undefined : await r.arrayBuffer()
    return realFetch(fix(r.url), { method: r.method, headers: r.headers, body, signal: r.signal, cache: r.cache,
      credentials: r.credentials, redirect: r.redirect, keepalive: r.keepalive })
  }
  for (const name of ["WebSocket", "EventSource"]) {
    window[name] = new Proxy(window[name], { construct: (Real, [url, ...rest]) => new Real(fix(url), ...rest) })
  }
}

// startWeb({ target, username, password, start }) -> { port, path, close }. start() is the page's first path.
export async function startWeb({ target, username = "opencode", password, start = () => "/" }) {
  const token = randomBytes(16).toString("hex")
  const auth = "Basic " + Buffer.from(`${username}:${password}`).toString("base64")
  const upstream = new URL(target)
  const sockets = new Set()
  let prefix = "", cookie = ""

  const signedIn = (req, url) => same(url.searchParams.get("token"), token) ||
    (req.headers.cookie ?? "").split(/;\s*/).some((c) => c.startsWith(cookie + "=") && same(c.slice(cookie.length + 1), token))

  // What opencode gets: its own path, host and password, none of the Tower's.
  function forward(req, url) {
    url.searchParams.delete("token")
    const headers = { ...req.headers, host: upstream.host, authorization: auth }
    for (const name of ["cookie", "origin", "referer", "accept-encoding"]) delete headers[name]
    return { path: (url.pathname.slice(prefix.length) || "/") + url.search, headers }
  }

  const parse = (req) => {
    try {
      const url = new URL(req.url, "http://tower")
      return url.pathname.startsWith(prefix + "/") ? url : null
    } catch { return null }
  }

  const server = createServer((req, res) => {
    const url = parse(req)
    if (!url) return res.writeHead(404).end()
    if (!signedIn(req, url)) return res.writeHead(401, { "content-type": "text/plain" }).end("Open this page from its tab.")
    if (url.pathname === `${prefix}/${SHIM}`) {
      res.writeHead(200, { "content-type": "text/javascript", "cache-control": "no-store" })
      return res.end(`(${shim})(${JSON.stringify(prefix)}, ${JSON.stringify(start())})`)
    }
    const { path, headers } = forward(req, url)
    const up = request({ hostname: upstream.hostname, port: upstream.port, method: req.method, path, headers }, (answer) => {
      const out = { ...answer.headers }
      const type = String(out["content-type"] ?? "")
      const page = type.startsWith("text/html")
      for (const name of ["connection", "keep-alive", "transfer-encoding"]) delete out[name]
      if (page) {
        out["set-cookie"] = `${cookie}=${token}; Path=${prefix}/; HttpOnly; SameSite=Strict`
        out["cache-control"] = "no-store"
      }
      if (req.method === "HEAD" || !TEXT.test(type) || !(page || path.startsWith("/assets/"))) {
        res.writeHead(answer.statusCode, out)
        res.flushHeaders?.()
        answer.on("error", () => res.destroy())
        return answer.pipe(res)
      }
      const chunks = []
      answer.on("data", (chunk) => chunks.push(chunk))
      answer.on("error", () => res.destroy())
      answer.on("end", () => {
        const body = Buffer.from(rewrite(Buffer.concat(chunks).toString(), type, prefix))
        delete out.etag
        res.writeHead(answer.statusCode, { ...out, "content-length": body.length })
        res.end(body)
      })
    })
    up.on("error", () => { if (res.headersSent) res.destroy(); else res.writeHead(502).end() })
    res.on("close", () => up.destroy())   // an event stream ends with the page that reads it
    req.pipe(up)
  })

  // Sockets (opencode's terminal panel): the same request, then bytes both ways.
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

  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolve) })
  const { port } = server.address()
  prefix = `/apps/${port}`
  cookie = `tower_opencode_${port}`
  server.unref?.()
  return { port, path: `${prefix}/?token=${token}`,
    close: () => { server.close(); for (const socket of sockets) socket.destroy() } }
}
