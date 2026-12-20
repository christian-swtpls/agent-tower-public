// One tab per Android device the tower's adb can reach (browser/devices.py): its live screen, with touches, keys
// and text sent back. Positions go to the server as fractions of the screen, so the page needs no device sizes.
(() => {
  const bar = document.querySelector('.phone-tabs')
  const toolbar = document.querySelector('.phone-terminal-toolbar')
  const tabsEnd = document.querySelector('.phone-tabs-end')
  const say = (text, kind) => window.towerStatus?.set(text, kind)
  if (!bar || !toolbar) return

  const view = document.createElement('section')
  view.className = 'device-view'
  view.hidden = true
  view.innerHTML = `
    <div class="device-stage">
      <img class="device-screen" alt="Device screen" draggable="false">
      <p class="device-message" hidden></p>
    </div>
    <div class="device-controls">
      <button type="button" data-key="back" title="Back" aria-label="Back"></button>
      <button type="button" data-key="home" title="Home" aria-label="Home"></button>
      <button type="button" data-key="recents" title="Recent apps" aria-label="Recent apps"></button>
      <input class="device-text" type="text" placeholder="Type here; Enter sends" aria-label="Type on the device"
             autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="send">
      <span class="device-info"></span>
    </div>`
  toolbar.after(view)
  const screen = view.querySelector('.device-screen')
  const message = view.querySelector('.device-message')
  const text = view.querySelector('.device-text')
  const info = view.querySelector('.device-info')
  for (const [key, icon] of [['back', 'chev-left'], ['home', 'circle'], ['recents', 'square']])
    view.querySelector(`[data-key="${key}"]`).append(TowerIcons.icon(icon))

  const tabs = new Map()   // device id -> its tab button
  let known = []           // the devices from the last /devices
  let current = null       // id of the device on screen
  let frameLoop = 0
  let frameUrl
  let ownEvent = false     // we dispatched phone-tabs:terminal ourselves (to make Chrome step aside)

  function showMessage(value) {
    message.textContent = value
    message.hidden = !value
  }
  const sleep = ms => new Promise(resolve => window.setTimeout(resolve, ms))

  // ---- tabs ---------------------------------------------------------------------------------
  async function refresh() {
    let list
    try {
      const response = await fetch('/devices', { cache: 'no-store' })
      if (!response.ok) return
      list = (await response.json()).devices ?? []
    } catch { return }
    known = list
    const ids = new Set(list.map(device => device.id))
    for (const [id, button] of tabs) {
      if (ids.has(id)) continue
      button.remove()
      tabs.delete(id)
      if (current === id) { leave(); showGone() }
    }
    for (const device of list) {
      let button = tabs.get(device.id)
      if (!button) {
        button = document.createElement('button')
        button.type = 'button'
        button.className = 'phone-device-tab'
        button.addEventListener('click', () => enter(device.id))
        tabs.set(device.id, button)
        bar.insertBefore(button, tabsEnd)
      }
      const label = '📱 ' + device.name
      TowerIcons.set(button, label)
      button.title = [device.desc || device.model, device.server ? `via ${device.server}` : device.serial,
        device.holder ? `In use by ${device.holder}` : ''].filter(Boolean).join('\n')
      button.classList.toggle('phone-device-held', Boolean(device.holder))
    }
    if (current) describe()
  }
  function describe() {
    const device = known.find(item => item.id === current)
    info.textContent = device ? (device.holder ? `in use by ${device.holder}` : (device.model || device.serial)) : ''
  }
  function showGone() {
    window.towerStatus?.set('The device went offline', 'info', 4000)
  }

  // ---- showing a device ------------------------------------------------------------------------
  function enter(id) {
    if (current === id) return
    // Leave Chrome (and any other view) the way a terminal tab would, without leaving ourselves.
    ownEvent = true
    document.dispatchEvent(new Event('phone-tabs:terminal'))
    ownEvent = false
    if (current) tabs.get(current)?.classList.remove('phone-device-active')
    current = id
    document.body.classList.add('device-mode')
    tabs.get(id)?.classList.add('phone-device-active')
    view.hidden = false
    screen.removeAttribute('src')
    describe()
    startStream()
  }
  function leave() {
    if (!current) return
    tabs.get(current)?.classList.remove('phone-device-active')
    current = null
    frameLoop += 1
    document.body.classList.remove('device-mode')
    view.hidden = true
    // ttyd fits the terminal on resize; it was hidden.
    window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))
  }
  document.addEventListener('phone-tabs:terminal', () => { if (!ownEvent) leave() })
  bar.addEventListener('click', event => { if (event.target.closest('.phone-chrome-tab')) leave() }, true)

  // Pull the newest frame, show it, ask for the next: a slow link drops frames instead of falling behind.
  async function pullFrames(id, loop) {
    let seq = 0
    while (current === id && loop === frameLoop && !document.hidden) {
      try {
        const response = await fetch(`/device/frame?id=${encodeURIComponent(id)}&after=${seq}`, { cache: 'no-store' })
        if (response.status === 204) continue   // the screen didn't change
        if (response.status === 404) { if (loop === frameLoop) { leave(); showGone() } return }
        if (!response.ok) throw new Error('unavailable')
        seq = Number(response.headers.get('X-Frame')) || 0
        const url = URL.createObjectURL(await response.blob())
        if (loop !== frameLoop) { URL.revokeObjectURL(url); return }
        screen.src = url
        await screen.decode().catch(() => {})
        if (frameUrl) URL.revokeObjectURL(frameUrl)
        frameUrl = url
        showMessage('')
      } catch {
        if (loop !== frameLoop) return
        showMessage('Device screen unavailable. Retrying…')
        await sleep(2000)
      }
    }
  }
  function startStream() {
    if (!current) return
    showMessage('Connecting…')
    frameLoop += 1
    pullFrames(current, frameLoop)
  }
  document.addEventListener('visibilitychange', () => {
    if (current && !document.hidden) startStream()
    else frameLoop += 1
  })

  // ---- input -------------------------------------------------------------------------------
  let queue = Promise.resolve()
  function send(event) {
    const id = current
    if (!id) return
    queue = queue.then(async () => {
      try {
        const response = await fetch('/device/input?id=' + encodeURIComponent(id), {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(event),
        })
        if (!response.ok) {
          const data = await response.json().catch(() => ({}))
          say(data.error || 'The device did not take that', 'error')
        }
      } catch {}
    })
  }

  // Where on the device's screen a pointer is, as fractions; null outside the picture (object-fit: contain).
  function fraction(clientX, clientY) {
    const rect = screen.getBoundingClientRect()
    const width = screen.naturalWidth
    const height = screen.naturalHeight
    if (!width || !height) return null
    const scale = Math.min(rect.width / width, rect.height / height)
    const shownWidth = width * scale
    const left = rect.left + (rect.width - shownWidth) / 2   // centred horizontally
    const top = rect.top                                     // object-position: top
    const x = (clientX - left) / shownWidth
    const y = (clientY - top) / (height * scale)
    if (x < 0 || x > 1 || y < 0 || y > 1) return null
    return { x, y }
  }
  const clamp = value => Math.max(0, Math.min(1, value))

  let press = null
  screen.addEventListener('pointerdown', event => {
    const at = fraction(event.clientX, event.clientY)
    if (!at || event.button !== 0) return
    event.preventDefault()
    try { screen.setPointerCapture(event.pointerId) } catch {}
    press = { id: event.pointerId, start: at, end: at, time: performance.now(), clientX: event.clientX, clientY: event.clientY }
  })
  screen.addEventListener('pointermove', event => {
    if (!press || event.pointerId !== press.id) return
    const at = fraction(event.clientX, event.clientY)
    if (at) press.end = at
  })
  function release(event, cancelled) {
    if (!press || event.pointerId !== press.id) return
    const { start, end, time, clientX, clientY } = press
    press = null
    if (cancelled) return
    const ms = Math.round(performance.now() - time)
    const moved = Math.hypot(event.clientX - clientX, event.clientY - clientY) > 8
    if (!moved && ms < 450) send({ type: 'tap', x: start.x, y: start.y })
    else if (!moved) send({ type: 'swipe', x1: start.x, y1: start.y, x2: start.x, y2: start.y, ms: Math.min(ms, 3000) })  // long press
    else send({ type: 'swipe', x1: start.x, y1: start.y, x2: end.x, y2: end.y, ms: Math.max(80, Math.min(ms, 2000)) })
  }
  screen.addEventListener('pointerup', event => release(event, false))
  screen.addEventListener('pointercancel', event => release(event, true))
  screen.addEventListener('contextmenu', event => event.preventDefault())

  // The mouse wheel scrolls: gathered for a moment, then one swipe from where the pointer is.
  let wheel = null
  screen.addEventListener('wheel', event => {
    const at = fraction(event.clientX, event.clientY)
    if (!at) return
    event.preventDefault()
    if (!wheel) wheel = { at, dy: 0 }
    wheel.dy += event.deltaMode === 1 ? event.deltaY * 40 : event.deltaY
    window.clearTimeout(wheel.timer)
    wheel.timer = window.setTimeout(() => {
      const { at: from, dy } = wheel
      wheel = null
      const distance = Math.max(-0.6, Math.min(0.6, dy / (screen.getBoundingClientRect().height || 600)))
      send({ type: 'swipe', x1: from.x, y1: from.y, x2: from.x, y2: clamp(from.y - distance), ms: 250 })
    }, 120)
  }, { passive: false })

  view.querySelectorAll('.device-controls button[data-key]').forEach(button => {
    button.addEventListener('click', () => send({ type: 'key', key: button.dataset.key }))
  })
  text.addEventListener('keydown', event => {
    if (!(event.ctrlKey && event.altKey)) event.stopPropagation()   // typing is ours; Ctrl+Alt shortcuts still work
    if (event.key === 'Enter') {
      event.preventDefault()
      if (text.value) { send({ type: 'text', text: text.value }); text.value = '' }
      else send({ type: 'key', key: 'enter' })
    } else if (event.key === 'Backspace' && !text.value) {
      send({ type: 'key', key: 'backspace' })
    }
  })

  refresh()
  window.setInterval(() => { if (!document.hidden) refresh() }, 5000)
  window.deviceTabs = { refresh, leave }
})()
