// "Close all" in a tmux tab's menu: one click (plus OK in the confirm box) closes every Chrome tab that tab's agents
// opened, and the menu shows them gone right away, not only after the next poll (it used to need a second click).
//
// Drives the shared Chrome over DevTools (127.0.0.1:9222) with real mouse input. Uses its own tmux session and its
// own Chrome pages, so the user's tabs are untouched:
//   1. a scratch tmux session; three about:blank pages recorded as opened by its pane (link-owners.jsonl, the
//      record tower-link writes), so the browser terminal lists them under that tab;
//   2. the browser terminal for that session in a new page; right-click the tab, click "Close all", accept;
//   3. check that the menu has no Chrome tabs left at once, and that Chrome closed all three pages.
//
//   node browser/tests/close-all.mjs        (Node 20: node --experimental-websocket …)
//
// TOWER_URL: the browser terminal (default http://127.0.0.1:8080, the tower container's port).
import { execFileSync } from 'node:child_process'
import { appendFileSync } from 'node:fs'
import { homedir } from 'node:os'

const base = process.env.TOWER_URL || 'http://127.0.0.1:8080'
const linkLog = `${homedir()}/.local/share/browser-tmux/link-owners.jsonl`
const session = `close-all-test-${process.pid}`
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
const cdp = 'http://127.0.0.1:9222'
const tmux = (...args) => execFileSync('tmux', args, { encoding: 'utf8' }).trim()

tmux('new-session', '-d', '-s', session, 'exec sleep 600')
const [pane, windowId] = tmux('list-panes', '-t', session, '-F', '#{pane_id} #{window_id}').split(' ')
const opened = []
let target
let ws
let failed = false
try {
  for (let i = 1; i <= 3; i++) {
    const page = await (await fetch(`${cdp}/json/new?about:blank%23close-all-test-${i}`, { method: 'PUT' })).json()
    opened.push(page.id)
    appendFileSync(linkLog, JSON.stringify({ id: page.id, pane, session }) + '\n')
  }

  target = await (await fetch(`${cdp}/json/new?about:blank`, { method: 'PUT' })).json()
  ws = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject })
  let nextId = 0
  const pending = new Map()
  const dialogs = []
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++nextId
    pending.set(id, { resolve, reject })
    ws.send(JSON.stringify({ id, method, params }))
  })
  ws.onmessage = message => {
    const data = JSON.parse(message.data)
    if (data.id && pending.has(data.id)) {
      const { resolve, reject } = pending.get(data.id)
      pending.delete(data.id)
      data.error ? reject(new Error(JSON.stringify(data.error))) : resolve(data.result)
    } else if (data.method === 'Page.javascriptDialogOpening') {
      dialogs.push({ message: data.params.message, at: Date.now() })
      send('Page.handleJavaScriptDialog', { accept: true })   // the user presses OK
    }
  }
  const evaluate = async expression => {
    const result = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails))
    return result.result.value
  }
  const click = async (selector, button = 'left') => {
    const box = await evaluate(`(() => { const r = document.querySelector(${JSON.stringify(selector)})?.getBoundingClientRect()
      return r && r.width ? { x: r.x + r.width / 2, y: r.y + r.height / 2 } : null })()`)
    if (!box) throw new Error(`nothing to click at ${selector}`)
    for (const type of ['mousePressed', 'mouseReleased'])
      await send('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button, clickCount: 1 })
  }
  const waitFor = async (expression, what, ms = 15000) => {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(200))
      if (await evaluate(expression).catch(() => false)) return
    throw new Error(`timed out waiting for ${what}`)
  }
  const menuPages = `document.querySelectorAll('.phone-tab-menu[open] .phone-tab-chrome-row').length`

  await send('Page.enable')
  await send('Runtime.enable')
  await send('Page.navigate', { url: `${base}/?arg=${encodeURIComponent(session)}` })
  const tabButton = `button[data-window="${windowId}"]`
  await waitFor(`Boolean(document.querySelector('${tabButton}') && window.chromeTabs)`, 'the tab bar')
  // The server picks the owners up from link-owners.jsonl at its next poll: reopen the menu until it lists all three.
  for (const end = Date.now() + 15000; ; ) {
    await click(tabButton, 'right')
    await sleep(600)
    if (await evaluate(menuPages) === 3) break
    if (Date.now() > end) throw new Error(`the menu never listed the 3 pages (it shows ${await evaluate(menuPages)})`)
    await evaluate(`document.querySelector('.phone-tab-menu').close()`)
    await sleep(500)
  }

  await click('.phone-tab-menu[open] .phone-tab-chrome-all')
  for (const end = Date.now() + 5000; !dialogs.length; await sleep(20))
    if (Date.now() > end) throw new Error('no confirm box after clicking Close all')
  const clicked = dialogs[0].at
  // One click: the menu must show the pages gone well before the server's next poll (POLL_S = 1 s) could hide them.
  let shown = 3
  for (const end = clicked + 700; Date.now() < end && shown; await sleep(50)) shown = await evaluate(menuPages)
  const section = await evaluate(`(() => { const s = document.querySelector('.phone-tab-menu .phone-tab-chrome')
    return { hidden: s.hidden, text: s.textContent } })()`)
  await sleep(500)
  const open = new Set((await (await fetch(`${cdp}/json/list`)).json()).map(page => page.id))
  const left = opened.filter(id => open.has(id))

  console.log(JSON.stringify({ dialogs: dialogs.map(d => d.message), menuRowsAfterClick: shown, section, leftOpen: left.length }))
  if (dialogs.length !== 1) { failed = true; console.log(`FAIL: expected one confirm box, got ${dialogs.length}`) }
  if (left.length) { failed = true; console.log(`FAIL: ${left.length} of the 3 pages are still open in Chrome`) }
  if (shown) { failed = true; console.log(`FAIL: the menu still lists ${shown} closed page(s) after one click`) }
  if (!failed) console.log('PASS: one click closed all 3 pages and the menu showed them gone')
} catch (error) {
  failed = true
  console.log('FAIL:', error.message)
} finally {
  ws?.close()
  for (const id of [...opened, target?.id].filter(Boolean)) await fetch(`${cdp}/json/close/${id}`).catch(() => {})
  try { tmux('kill-session', '-t', session) } catch {}
}
process.exit(failed ? 1 : 0)
