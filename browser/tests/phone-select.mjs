// Long-press-then-drag selection test for the browser terminal, as a phone would do it.
//
// Drives the shared Chrome over DevTools (127.0.0.1:9222): opens the page for a tmux session in a new tab,
// emulates a touch phone (viewport, hover: none / pointer: coarse, touch events) and sends real touch
// input with Input.dispatchTouchEvent. Then checks what reached navigator.clipboard.writeText.
//
//   node browser/tests/phone-select.mjs [session] [text-to-find]
//
// Uses its own tmux session so the user's tabs are untouched, e.g.:
//   tmux new-session -d -s select-test 'printf "\n  alpha bravo charlie delta\n"; exec bash --norc'
// Covers Chrome's touch handling (Android-like). iOS Safari has its own long-press gestures; check it by hand.
const session = process.argv[2] || 'select-test'
const needle = process.argv[3] || 'alpha'
const host = process.env.BROWSER_TMUX_HOST || 'localhost:8081'
const url = `https://${host}/?arg=${encodeURIComponent(session)}${process.env.DEBUG ? '&debug=1' : ''}`
const strict = process.env.SAFARI_RULE !== '0'   // SAFARI_RULE=0 to allow late writes, as Chrome does
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

const target = await (await fetch('http://127.0.0.1:9222/json/new?about:blank', { method: 'PUT' })).json()
const ws = new WebSocket(target.webSocketDebuggerUrl)
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject })
let nextId = 0
const pending = new Map()
const consoleLines = []
ws.onmessage = message => {
  const data = JSON.parse(message.data)
  if (data.id && pending.has(data.id)) {
    const { resolve, reject } = pending.get(data.id)
    pending.delete(data.id)
    data.error ? reject(new Error(JSON.stringify(data.error))) : resolve(data.result)
  } else if (data.method === 'Runtime.consoleAPICalled') {
    consoleLines.push(data.params.args.map(arg => arg.value ?? arg.description).join(' '))
  }
}
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId
  pending.set(id, { resolve, reject })
  ws.send(JSON.stringify({ id, method, params }))
})
const evaluate = async expression => {
  const result = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
  if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails))
  return result.result.value
}
const touch = (type, points) => send('Input.dispatchTouchEvent', {
  type, touchPoints: points.map(([x, y]) => ({ x, y, radiusX: 5, radiusY: 5, force: 1, id: 1 })),
})

let failed = false
try {
  await send('Runtime.enable')
  await send('Page.enable')
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 3, mobile: true })
  await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 })
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'hover', value: 'none' }, { name: 'pointer', value: 'coarse' }] })
  // Record clipboard writes, and refuse them outside a touch, click or key handler, as iPhone Safari does.
  // (Chrome allows them for seconds after a touch, which would hide that bug.)
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `
    window.__copies = []
    let inGesture = false
    for (const type of ['touchend', 'pointerup', 'click', 'keydown']) {
      window.addEventListener(type, () => { inGesture = true; setTimeout(() => { inGesture = false }) }, true)
    }
    if (navigator.clipboard) navigator.clipboard.writeText = text => {
      const copy = { text, inGesture }
      window.__copies.push(copy)
      if (!inGesture && ${strict}) {
        copy.error = 'NotAllowedError: outside a user gesture (Safari rule)'
        return Promise.reject(new DOMException('outside a user gesture', 'NotAllowedError'))
      }
      return Promise.resolve()
    }` })
  await send('Page.navigate', { url })
  for (let i = 0; i < 40; i++) {
    await sleep(250)
    const ready = await evaluate(`(() => { const b = window.term?.buffer.active; if (!b) return false
      for (let y = 0; y < window.term.rows; y++) if (b.getLine(b.viewportY + y)?.translateToString().includes(${JSON.stringify(needle)})) return true
      return false })()`).catch(() => false)
    if (ready) break
  }
  // Where is the word on screen?
  const box = await evaluate(`(() => {
    const term = window.term, b = term.buffer.active
    const screen = document.querySelector('.xterm-screen').getBoundingClientRect()
    const cellW = screen.width / term.cols, cellH = screen.height / term.rows
    for (let y = 0; y < term.rows; y++) {
      const col = b.getLine(b.viewportY + y)?.translateToString().indexOf(${JSON.stringify(needle)}) ?? -1
      if (col >= 0) return { x: screen.left + (col + 0.5) * cellW, y: screen.top + (y + 0.5) * cellH, cell: cellW, cellH,
        mouse: term.modes?.mouseTrackingMode }
    }
    return null
  })()`)
  if (!box) throw new Error(`"${needle}" is not on screen`)
  console.log('word at', box)

  const start = [box.x, box.y]
  // DRAG="cols,rows" sets where the finger ends, in cells from the word (default 20 cells right).
  const [dragCols, dragRows] = (process.env.DRAG || '20,0').split(',').map(Number)
  const end = [box.x + box.cell * dragCols, box.y + box.cellH * dragRows]
  await touch('touchStart', [start])
  await sleep(700)                       // hold still: longer than the 450 ms long press
  for (let step = 1; step <= 10; step++) {
    await touch('touchMove', [[start[0] + (end[0] - start[0]) * step / 10, start[1] + (end[1] - start[1]) * step / 10]])
    await sleep(30)
  }
  await touch('touchEnd', [])
  await sleep(1500)

  const result = await evaluate(`({ copies: window.__copies, status: document.querySelector('.phone-tabs-status')?.textContent,
    focused: document.activeElement?.className, inputmode: document.querySelector('.xterm-helper-textarea')?.getAttribute('inputmode') })`)
  console.log(JSON.stringify(result, null, 2))
  result.copies ??= []
  const copied = result.copies.find(copy => !copy.error)?.text ?? result.copies.map(copy => copy.text).join('\n')
  if (!copied.includes(needle)) {
    failed = true
    console.log(`FAIL: "${needle}" was not copied`)
  } else if (!result.copies.some(copy => copy.text.includes(needle) && !copy.error)) {
    failed = true
    console.log('FAIL: every clipboard write was refused:', result.copies.map(copy => copy.error).join('; '))
  } else {
    console.log('PASS: copied', JSON.stringify(copied))
    if (process.env.EXPECT && copied !== process.env.EXPECT) { failed = true; console.log('FAIL: expected', JSON.stringify(process.env.EXPECT)) }
  }
} finally {
  if (consoleLines.length) console.log('console:', consoleLines.slice(-10))
  ws.close()
  await fetch(`http://127.0.0.1:9222/json/close/${target.id}`)
}
process.exit(failed ? 1 : 0)
