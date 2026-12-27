#!/usr/bin/env node
// The IDE pane for an OpenCode 2 tab whose page is on screen: OpenCode's own terminal beside the chat, driven through
// the session's server (its experimental persistent-PTY routes, checked on OpenCode 1.19.6). The page shows the
// terminal (the agent opens it with the `open_terminal` tool of the `rune` MCP server); this script types into it,
// reads it back and waits for a marker, like ide-pane.sh with tmux.
//   oc-term.mjs status            the server, the session and its terminal, as JSON (exit 3: no terminal yet)
//   oc-term.mjs stage <command>   type one line without Enter (refused unless a shell is in front)
//   oc-term.mjs run <command>     type it and press Enter
//   oc-term.mjs key <key|text>    Enter, C-c, C-d, Escape, Tab, Up, Down, or literal text such as y (never secrets)
//   oc-term.mjs read [lines]      the last rows, wrapped rows joined (default 300)
//   oc-term.mjs wait <marker> [seconds]   until a line is exactly <marker> (exit 0), the terminal ends (3) or time
//                                 runs out (4)
//   oc-term.mjs watch [ptyID]     (started by stage/run) marks the tab "needs input" and pushes while it waits for the user
// Which server: OC_TERM_URL and OC_TERM_PASSWORD, else the `opencode serve` this process runs under (its --port and
// OPENCODE_PASSWORD). Which session: OC_TERM_SESSION, else OPENCODE_SESSION_ID.
// Typing takes control of the terminal from the page for a moment (takeover); the user's next keystroke there is theirs.
import { spawn } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"

const SELF = fileURLToPath(import.meta.url)
export const SHELLS = new Set(["bash", "zsh", "fish", "sh", "dash", "ksh"])
export const KEYS = { Enter: "\r", "C-c": "\x03", "C-d": "\x04", Escape: "\x1b", Tab: "\t", Up: "\x1b[A", Down: "\x1b[B" }
// The same questions ide-watch.sh looks for.
export const ASK_RE = /(\[[yY]\/[nN]\]|\([yY]\/[nN]\)|\(yes\/no.*\)|[yY]es\/[nN]o)[?: ]*$|([Pp]assword|[Pp]assphrase|[Vv]erification code|OTP|PIN)[^:]*: *$|[Pp]ress (Enter|RETURN|any key)|[Ww]aiting for approval|\(END\) *$/
export const PROMPT_TEXT_RE = /(^|[^\s])[$#%❯] +[^\s]/
export const MARK_ENTER = "Press Enter in the terminal beside the chat: a command is ready there"
export const MARK_ANSWER = "Answer in the terminal beside the chat: the program there is waiting"

class Fail extends Error { constructor(message, code = 1) { super(message); this.code = code } }

// --- finding the server -------------------------------------------------------------------------------------------

function proc(pid) {
  try {
    const stat = fs.readFileSync(`/proc/${pid}/stat`, "utf8")
    const ppid = Number(stat.slice(stat.lastIndexOf(")") + 2).split(" ")[1])
    const args = fs.readFileSync(`/proc/${pid}/cmdline`, "utf8").split("\0").filter(Boolean)
    return { ppid, args }
  } catch { return null }
}

// The nearest ancestor that is `opencode serve --port N`: the agent's tools run under the session's own server.
export function findServer(env = process.env, start = process.ppid, read = proc) {
  if (env.OC_TERM_URL) return { url: env.OC_TERM_URL.replace(/\/$/, ""), password: env.OC_TERM_PASSWORD ?? "" }
  for (let pid = start, hops = 0; pid > 1 && hops < 40; hops++) {
    const p = read(pid)
    if (!p) break
    const i = p.args.indexOf("serve")
    if (i >= 0 && /opencode/.test(p.args.slice(0, i).join(" "))) {
      const port = p.args[p.args.indexOf("--port") + 1]
      let password = ""
      try {
        password = fs.readFileSync(`/proc/${pid}/environ`, "utf8").split("\0")
          .find((l) => l.startsWith("OPENCODE_PASSWORD="))?.slice(18) ?? ""
      } catch { }
      if (/^\d+$/.test(port ?? "")) return { url: `http://127.0.0.1:${port}`, password, pid }
    }
    pid = p.ppid
  }
  throw new Fail("not inside an OpenCode 2 session (no `opencode serve` above this process): use ide-pane.sh", 2)
}

export function sessionID(env = process.env) {
  const id = env.OC_TERM_SESSION || env.OPENCODE_SESSION_ID
  if (!id) throw new Fail("no session id (OPENCODE_SESSION_ID)", 2)
  return id
}

function client(server) {
  const auth = "Basic " + Buffer.from(`opencode:${server.password}`).toString("base64")
  return async (method, route, body, headers = {}) => {
    const res = await fetch(server.url + route, {
      method, headers: { authorization: auth, ...(body ? { "content-type": "application/json" } : {}), ...headers },
      body: body ? JSON.stringify(body) : undefined,
    })
    const text = await res.text()
    let json = null
    try { json = text ? JSON.parse(text) : null } catch { }
    return { status: res.status, json }
  }
}

// --- the terminal -------------------------------------------------------------------------------------------------

// The session's terminal: the one OpenCode reads as "most recently controlled" when it still runs, else the newest
// running one. The page replaces its terminal now and then, so this is looked up on every call.
export async function terminal(api, session) {
  const list = await api("GET", `/api/experimental/session/${session}/terminal`)
  if (list.status !== 200) throw new Fail(`the server answered ${list.status} for the session's terminals`)
  const running = (list.json?.data ?? []).filter((t) => t.status === "running")
  if (!running.length) {
    throw new Fail("no terminal for this session yet: call the `open_terminal` tool of the `rune` server first", 3)
  }
  const read = await api("GET", `/api/experimental/session/${session}/terminal/read?lines=1`)
  const recent = read.json?.data?.ptyID
  return running.find((t) => t.id === recent) ?? running[running.length - 1]
}

// The screen as logical lines: a row exactly as wide as the terminal continues on the next one.
export function joinRows(text, cols) {
  const out = []
  let carry = null
  for (const row of String(text ?? "").split("\n")) {
    const line = carry === null ? row : carry + row
    if (cols && [...row].length >= cols) { carry = line; continue }
    carry = null
    out.push(line)
  }
  if (carry !== null) out.push(carry)
  return out.map((l) => l.replace(/\s+$/, ""))
}

export async function screen(api, session, t, lines = 300) {
  const read = await api("GET", `/api/experimental/session/${session}/terminal/read?lines=${lines}`)
  let text, cols
  if (read.status === 200 && read.json?.data?.ptyID === t.id) {
    ({ text, cols } = read.json.data.screen)
  } else {
    const snap = await api("GET", `/api/experimental/persistent-pty/${t.id}/snapshot`)
    if (snap.status !== 200) throw new Fail("the terminal is gone", 3)
    text = snap.json?.data?.text
    cols = snap.json?.data?.info?.size?.cols
  }
  return joinRows(text, cols)
}

// "enter": a command sits at the shell prompt; "answer": a program in front waits at a question; else "".
export function waiting(foreground, lines) {
  const last = [...lines].reverse().find((l) => l.trim()) ?? ""
  if (!last) return ""
  if (SHELLS.has(foreground ?? "")) return PROMPT_TEXT_RE.test(last) ? "enter" : ""
  return ASK_RE.test(last) ? "answer" : ""
}

// Type into the terminal: a one-off connection that takes control, sends, and leaves.
async function send(server, api, t, data) {
  const token = await api("POST", `/api/experimental/persistent-pty/${t.id}/connect-token`, null, { "x-opencode-ticket": "1" })
  const ticket = token.json?.data?.ticket
  if (!ticket) throw new Fail(`no connect ticket (the server answered ${token.status})`)
  const url = `${server.url.replace(/^http/, "ws")}/api/experimental/persistent-pty/${t.id}/connect` +
    `?ticket=${encodeURIComponent(ticket)}&takeover=true&cursor=${t.output?.tail ?? 0}`
  await new Promise((resolve, reject) => {
    const ws = new WebSocket(url)
    let sent = false
    const timer = setTimeout(() => { ws.close(); reject(new Fail("the terminal did not attach within 10 s")) }, 10_000)
    ws.onmessage = (e) => {
      if (sent || typeof e.data !== "string" || !e.data.includes('"attached"')) return
      sent = true
      ws.send(data)
      setTimeout(() => ws.close(), 300)
    }
    ws.onerror = () => { }
    ws.onclose = (e) => {
      clearTimeout(timer)
      sent ? resolve() : reject(new Fail(`the terminal refused the connection (${e.code} ${e.reason || ""})`.trim()))
    }
  })
}

// --- the watcher --------------------------------------------------------------------------------------------------

const watchDir = () => path.join(process.env.XDG_RUNTIME_DIR || os.tmpdir(), `oc-term-${os.userInfo().uid}`)

function watcherAlive(session) {
  try {
    const pid = Number(fs.readFileSync(path.join(watchDir(), `${session}.pid`), "utf8"))
    return fs.readFileSync(`/proc/${pid}/cmdline`, "utf8").includes(`watch\0${session}`)
  } catch { return false }
}

// The watcher outlives this process and is re-parented, so it gets the server from here.
function startWatcher(server, session) {
  if (process.env.OC_TERM_WATCH === "0" || watcherAlive(session)) return
  fs.mkdirSync(watchDir(), { recursive: true, mode: 0o700 })
  const child = spawn(process.execPath, [...process.execArgv, SELF, "watch", session], {
    detached: true, stdio: "ignore",
    env: { ...process.env, OC_TERM_URL: server.url, OC_TERM_PASSWORD: server.password, OC_TERM_SESSION: session },
  })
  fs.writeFileSync(path.join(watchDir(), `${session}.pid`), String(child.pid))
  child.unref()
}

function tmux(...args) {
  return new Promise((resolve) => {
    const p = spawn("tmux", args, { stdio: ["ignore", "pipe", "ignore"] })
    let out = ""
    p.stdout.on("data", (d) => { out += d })
    p.on("error", () => resolve(null))
    p.on("close", (code) => resolve(code === 0 ? out.replace(/\n$/, "") : null))
  })
}

// The tab's mark is @needs_you on the pane the session's terminal client runs in. Like ide-watch.sh it never
// replaces or clears a text somebody else set.
async function mark(pane, kind) {
  if (!pane) return
  const want = kind === "enter" ? MARK_ENTER : kind === "answer" ? MARK_ANSWER : ""
  const now = await tmux("display-message", "-p", "-t", pane, "#{@needs_you}")
  if (now === null || !["", MARK_ENTER, MARK_ANSWER].includes(now) || now === want) return
  if (want) await tmux("set-option", "-p", "-t", pane, "@needs_you", want)
  else await tmux("set-option", "-pu", "-t", pane, "@needs_you")
}

function push(pane, kind, tab) {
  const msg = kind === "enter"
    ? `A command is ready in the terminal beside "${tab}". Click into it, read it and press Enter.`
    : `The program in the terminal beside "${tab}" is waiting for your answer.`
  return new Promise((resolve) => {
    const p = spawn("agent-tower", ["notify", "--title", `${tab}: waiting for you`, msg], { stdio: ["ignore", "pipe", "ignore"] })
    let out = ""
    p.stdout.on("data", (d) => { out += d })
    p.on("error", () => resolve(false))
    p.on("close", () => resolve(/"ok": true/.test(out)))
  })
}

async function watch(server, api, session) {
  const pane = process.env.TMUX_PANE
  const poll = Number(process.env.OC_TERM_POLL ?? 3) * 1000
  const settle = Number(process.env.OC_TERM_SETTLE ?? 6) * 1000
  const remind = (process.env.OC_TERM_REMIND ?? "300 900").split(/\s+/).filter(Boolean).map((s) => Number(s) * 1000)
  const canPush = process.env.OC_TERM_PUSH !== "0" && process.env.TOWER_IDE_PUSH !== "0"
  const idleEnd = Number(process.env.OC_TERM_IDLE ?? 3600) * 1000   // nothing to watch for an hour: leave
  let state = "", since = 0, sent = 0, quiet = Date.now()
  const stop = async () => { await mark(pane, ""); process.exit(0) }
  process.on("SIGTERM", stop); process.on("SIGINT", stop); process.on("SIGHUP", stop)
  for (;;) {
    let kind = "", key = ""
    try {
      const t = await terminal(api, session)
      const lines = await screen(api, session, t, 60)
      kind = waiting(t.foregroundProcess, lines)
      key = kind ? `${kind} ${t.id} ${lines.filter((l) => l.trim()).at(-1)}` : ""
      if (t.foregroundProcess && !SHELLS.has(t.foregroundProcess)) quiet = Date.now()   // a program runs: stay
    } catch (e) {
      if (e.code === 3) break   // no terminal any more
    }
    await mark(pane, kind)
    if (kind) quiet = Date.now()
    if (key !== state) { state = key; since = Date.now(); sent = 0 }
    if (canPush && state) {
      const due = sent === 0 ? settle : remind[sent - 1]
      if (due !== undefined && Date.now() - since >= due) {
        const tab = (pane && await tmux("display-message", "-p", "-t", pane, "#{window_name}")) || "OpenCode"
        if (await push(pane, kind, tab)) sent++
      }
    }
    if (Date.now() - quiet > idleEnd) break
    await new Promise((r) => setTimeout(r, poll))
  }
  await stop()
}

// --- the commands -------------------------------------------------------------------------------------------------

function oneLine(cmd) {
  if (!cmd) throw new Fail("nothing to type", 2)
  if (/[\r\n]/.test(cmd)) throw new Fail("multi-line command: join it with ; or && first, or stage `bash script.sh`", 2)
  return cmd
}

async function atPrompt(t) {
  if (!SHELLS.has(t.foregroundProcess ?? "")) {
    throw new Fail(`\`${t.foregroundProcess || "a program"}\` runs in the terminal, not a shell: end it first ` +
      "(`key C-c` if you started it), else ask the user", 5)
  }
}

export async function main(argv, env = process.env) {
  const [cmd, ...rest] = argv
  const server = findServer(env)
  const api = client(server)
  const session = sessionID(env)
  switch (cmd) {
    case "status": {
      const t = await terminal(api, session)
      return JSON.stringify({ server: server.url, session, terminal: t.id, foreground: t.foregroundProcess, size: t.size })
    }
    case "stage":
    case "run": {
      const line = oneLine(rest.join(" "))
      const t = await terminal(api, session)
      await atPrompt(t)
      await send(server, api, t, cmd === "run" ? line + "\r" : line)
      startWatcher(server, session)
      return cmd === "run" ? `ran in ${t.id}` : `staged in ${t.id}: the user presses Enter in the terminal beside the chat`
    }
    case "key": {
      const what = rest.join(" ")
      if (!what) throw new Fail("which key?", 2)
      const t = await terminal(api, session)
      await send(server, api, t, KEYS[what] ?? oneLine(what))
      startWatcher(server, session)
      return `sent ${KEYS[what] ? what : JSON.stringify(what)}`
    }
    case "read": {
      const t = await terminal(api, session)
      const lines = await screen(api, session, t, Number(rest[0] ?? 300))
      while (lines.length && !lines.at(-1).trim()) lines.pop()
      return lines.join("\n")
    }
    case "wait": {
      const [marker, seconds] = rest
      if (!marker) throw new Fail("which marker?", 2)
      const until = seconds ? Date.now() + Number(seconds) * 1000 : Infinity
      const every = Number(env.OC_TERM_POLL ?? 2) * 1000
      for (;;) {
        const t = await terminal(api, session)
        const lines = await screen(api, session, t, 2000)
        if (lines.some((l) => l.trim() === marker)) return "WOKE"
        if (Date.now() > until) throw new Fail(`no ${marker} after ${seconds} s`, 4)
        await new Promise((r) => setTimeout(r, every))
      }
    }
    case "watch":
      await watch(server, api, rest[0] || session)
      return ""
    default:
      throw new Fail("usage: oc-term.mjs status | stage <cmd> | run <cmd> | key <key> | read [lines] | wait <marker> [s]", 2)
  }
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === SELF) {
  if (typeof WebSocket !== "function" && !process.execArgv.includes("--experimental-websocket")) {
    // node 20 and 21 have WebSocket behind a flag; 22 and later always
    const child = spawn(process.execPath, ["--experimental-websocket", ...process.execArgv, SELF, ...process.argv.slice(2)],
      { stdio: "inherit" })
    child.on("close", (code) => process.exit(code ?? 1))
  } else {
    main(process.argv.slice(2)).then((out) => { if (out) console.log(out) }, (e) => {
      console.error(`oc-term: ${e.message}`)
      process.exit(e.code ?? 1)
    })
  }
}
