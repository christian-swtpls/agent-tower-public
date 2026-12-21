// The place beside the terminal for panels that belong to the session on screen (questions-panel.js, runbook-panel.js).
// The terminal gives up width at its right and the panel fills it, wherever the terminal is (tabs on top or at the left,
// Chrome split beside it); a terminal too narrow to share is covered instead. One panel at a time: the others show
// their chip. No terminal on screen, no panel.
(() => {
  const terminal = document.getElementById('terminal-container')
  const NARROW = 760   // a terminal narrower than this is covered by the panel instead of sharing its width
  const clients = []   // { name, panel, chip, ready(), chipText(), chipKey()?, covers(bool) }
  // A chip put away with its ✕ stays away while it is about the same thing (chipKey: new questions, a new run or a run
  // that now waits for the user bring it back); kept over a reload. The panel itself is still opened from the tab.
  const HIDDEN = 'side-chips-hidden'
  let hidden
  try { hidden = JSON.parse(sessionStorage.getItem(HIDDEN) || '[]') } catch { hidden = [] }
  const keyOf = client => `${client.name}:${client.chipKey?.() ?? client.chipText()}`
  let front = null     // the one on screen, while it is ready
  let taken = 0        // the width it takes from the terminal

  function place() {
    if (!terminal) return
    // Measured without the panel's share: in a window made narrow with the panel open that share can be all of it,
    // and a terminal of 0 px must not be taken for one that is off screen.
    const { width: given, marginLeft } = terminal.style
    if (taken) Object.assign(terminal.style, { width: '', marginLeft: '' })
    const box = terminal.getBoundingClientRect()
    if (taken) Object.assign(terminal.style, { width: given, marginLeft })
    const here = box.width > 0 && box.height > 0
    const full = box.width
    if (!front?.ready()) front = clients.find(client => client.ready()) ?? null
    const width = here && front && full >= NARROW ? Math.round(Math.min(480, full * .46)) : 0
    for (const client of clients) if (client !== front || !here) client.panel.hidden = true
    if (here && front) {
      const { panel } = front
      panel.hidden = false
      let { top, bottom } = box
      const seen = window.visualViewport
      if (!width && seen && seen.scale < 1.05) {   // iOS lays its keyboard over the page: stay above it
        bottom = Math.min(bottom, seen.offsetTop + seen.height)
        top = bottom - Math.max(top, seen.offsetTop) < 360 ? seen.offsetTop : Math.max(top, seen.offsetTop)   // little room: over the tabs too
      }
      if (front.covered !== !width) {
        front.covered = !width
        panel.classList.toggle('questions-cover', front.covered)
        front.covers(front.covered)
      }
      const height = `${bottom - top}px`
      const typing = panel.style.height !== height && panel.contains(document.activeElement) && document.activeElement.matches('textarea')
      Object.assign(panel.style, { top: `${top}px`, height,
        left: `${box.left + full - (width || full)}px`, width: `${width || full}px` })
      if (typing) document.activeElement.scrollIntoView({ block: 'nearest' })
    }
    let down = 10
    for (const client of clients) {
      let text = here && client.panel.hidden ? client.chipText() : ''
      if (text && hidden.includes(keyOf(client))) text = ''
      client.chip.hidden = client.shut.hidden = !text
      if (!text) continue
      client.chip.textContent = text
      const right = box.left + full - width   // of what is left of the terminal
      Object.assign(client.chip.style, { top: `${box.top + down}px`, left: `${full < NARROW ? right - 8 : (box.left + right) / 2}px` })
      client.chip.classList.toggle('questions-corner', full < NARROW)
      // Over a covering panel there is no room for another's chip: it comes back when that one is closed.
      if (front && !width) client.chip.hidden = client.shut.hidden = true
      else {
        down += 42
        const at = client.chip.getBoundingClientRect()   // its ✕ sits inside its right end
        Object.assign(client.shut.style, { top: `${at.top + (at.height - 24) / 2}px`, left: `${at.right - 30}px` })
      }
    }
    if (here && width !== taken) {
      taken = width
      terminal.style.width = width ? `calc(100% - ${width}px)` : ''
      terminal.style.marginLeft = width ? '0' : ''   // ttyd centres it: the gap belongs at the right
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))   // the terminal refits
    }
  }

  // Refit xterm whenever the terminal's box really changed, not only on the one resize event above: that event can come
  // before the layout, before ttyd listens or while the page is hidden, and xterm then keeps its old width. tmux draws
  // the old width into the narrower box, and the panes at the right (a sign-in QR) end up under the panel.
  if (terminal) new ResizeObserver(() => { place(); window.term?.fit?.() }).observe(terminal)
  window.addEventListener('resize', place)
  for (const event of ['resize', 'scroll']) window.visualViewport?.addEventListener(event, place)

  window.sidePanel = {
    place,
    narrow: () => (terminal?.getBoundingClientRect().width ?? 0) + taken < NARROW,
    add(client) {
      client.covered = false
      client.name ??= String(clients.length)
      client.chip.classList.add('side-chip')
      const shut = client.shut = Object.assign(document.createElement('button'),
        { type: 'button', className: 'side-chip-close', title: client.dismiss ? 'Discard' : 'Hide this', hidden: true })
      shut.setAttribute('aria-label', shut.title)
      shut.append(TowerIcons.icon('x'))
      shut.addEventListener('click', event => {
        event.stopPropagation()
        if (client.dismiss?.()) { window.term?.focus(); return }   // e.g. drafts: gone for good
        hidden = [...hidden.filter(key => key !== keyOf(client)), keyOf(client)].slice(-200)
        try { sessionStorage.setItem(HIDDEN, JSON.stringify(hidden)) } catch {}
        place()
        window.term?.focus()
      })
      client.chip.after(shut)
      clients.push(client)
      return { raise() { front = client } }
    },
  }
})()
