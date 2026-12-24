// Trial: drive an OpenCode 2 session terminal (persistent PTY) from outside, like the tmux IDE pane.
//   node --experimental-websocket scripts/oc-term-trial.mjs <ptyID> <text> [enter]
// Env: OC_URL (http://127.0.0.1:<port>), OC_PASSWORD. Sends <text> (and \r when "enter" is given), prints what the
// terminal echoes for a moment, then disconnects without ending the shell.
const [ptyID, text, enter] = process.argv.slice(2)
const base = process.env.OC_URL
const auth = "Basic " + Buffer.from(`opencode:${process.env.OC_PASSWORD}`).toString("base64")

const res = await fetch(`${base}/api/experimental/persistent-pty/${ptyID}/connect-token`, { method: "POST", headers: { authorization: auth, "x-opencode-ticket": "1" } })
const body = await res.json()
console.error("token:", res.status, JSON.stringify(body).slice(0, 300))
const ticket = body.data?.ticket ?? body.ticket ?? body.data?.token ?? body.token
const role = process.env.OC_ROLE ?? "controller"
const url = `${base.replace(/^http/, "ws")}/api/experimental/persistent-pty/${ptyID}/connect?ticket=${encodeURIComponent(ticket)}&role=${role}` +
  (process.env.OC_EXTRA ?? "")
const ws = new WebSocket(url)
ws.binaryType = "arraybuffer"
let out = ""
ws.onmessage = e => {
  const s = typeof e.data === "string" ? e.data : new TextDecoder().decode(e.data)
  out += s
}
ws.onerror = e => console.error("ws error", e.message ?? e)
ws.onclose = e => console.error("closed", e.code, e.reason)
ws.onopen = () => {
  console.error("open")
  setTimeout(() => {
    ws.send(text + (enter === "enter" ? "\r" : ""))
    setTimeout(() => { console.log(JSON.stringify(out.slice(-1500))); ws.close() }, 1500)
  }, 500)
}
