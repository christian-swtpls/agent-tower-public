// The Tower's icons (some shapes after Lucide, ISC licence): one line family (24 px grid, 1.75 stroke, round ends, no fills) in the text colour, instead of
// emoji and assorted Unicode marks. Loaded before every other script of the page.
//
//   TowerIcons.icon(name, label?)  an <svg class="ti ti-NAME">; with a label it is an image, else hidden from readers
//   TowerIcons.text(string)        a fragment: the string with every known mark (⏰ 🌐 ✕ ↗ …) drawn as its icon
//   TowerIcons.set(element, text)  the element's content becomes text(string), only when the string changed
//   TowerIcons.name(name)          a tab name without the markers agents and cron put in front ("⏰ 🎯 Roneet" -> "Roneet")
//
// The server and the agents keep writing plain marks (tab names, the tab's second line, run lines); the page draws them.
window.TowerIcons = (() => {
  const C = 'M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0'
  const PATHS = {
    clock: [C, 'M12 7v5l3 2'],
    focus: [C, 'M17 12a5 5 0 1 1-10 0a5 5 0 1 1 10 0', 'M12 12h.01'],
    globe: [C, 'M3 12h18', 'M12 3a14 14 0 0 1 0 18', 'M12 3a14 14 0 0 0 0 18'],
    box: ['M21 8l-9-5-9 5 9 5z', 'M3 8v8l9 5 9-5V8', 'M12 13v8'],
    subagent: ['M8 5a2 2 0 1 1-4 0a2 2 0 1 1 4 0', 'M8 19a2 2 0 1 1-4 0a2 2 0 1 1 4 0', 'M20 19a2 2 0 1 1-4 0a2 2 0 1 1 4 0',
      'M6 7v10', 'M6 11h8a4 4 0 0 1 4 4v2'],
    tool: ['M4 17l6-5-6-5', 'M12 19h8'],
    notebook: ['M6 3h12a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H6z', 'M9 3v18', 'M4 7h3', 'M4 12h3', 'M4 17h3'],
    question: ['M4 5h16v11H9l-5 4z', 'M10 9a2 2 0 1 1 3 1.7c-.6.4-1 .8-1 1.3', 'M12 14h.01'],
    workflow: ['M5 4h4v4H5z', 'M15 16h4v4h-4z', 'M9 6h4a2 2 0 0 1 2 2v8'],
    sessions: ['M8 8h12v12H8z', 'M5 16V5a1 1 0 0 1 1-1h10'],
    bars: ['M6 20v-6', 'M12 20V8', 'M18 20V4'],
    bell: ['M6 9a6 6 0 0 1 12 0c0 6 2.5 8 2.5 8h-17S6 15 6 9z', 'M10 20.5a2 2 0 0 0 4 0'],
    'bell-off': ['M10.3 21a2 2 0 0 0 3.4 0', 'M17 17H4a1 1 0 0 1-.7-1.7C5.6 14 6 12.5 6 8a6 6 0 0 1 .3-1.7', 'M2 2l20 20',
      'M8.7 3A6 6 0 0 1 18 8c0 2.7.8 4.7 1.7 6.1'],
    mic: ['M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0z', 'M5 11a7 7 0 0 0 14 0', 'M12 18v3'],
    speaker: ['M11 5 6 9H3v6h3l5 4z', 'M15.5 8.5a5 5 0 0 1 0 7', 'M18.5 5.5a9 9 0 0 1 0 13'],
    'to-bottom': ['M6 6l6 6 6-6', 'M6 12l6 6 6-6'],
    keyboard: ['M4 6h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1z', 'M7 10h.01', 'M11 10h.01',
      'M15 10h.01', 'M8 14h8'],
    'layout-left': ['M4 4h16v16H4z', 'M9 4v16'],
    'layout-top': ['M4 4h16v16H4z', 'M4 9h16'],
    split: ['M4 4h16v16H4z', 'M12 4v16'],
    grip: ['M9 6h.01', 'M15 6h.01', 'M9 12h.01', 'M15 12h.01', 'M9 18h.01', 'M15 18h.01'],
    sparkle: ['M12 4l1.6 4.4L18 10l-4.4 1.6L12 16l-1.6-4.4L6 10l4.4-1.6z', 'M18 16v4', 'M16 18h4'],
    x: ['M6 6l12 12', 'M18 6L6 18'],
    check: ['M4 12l5 5L20 6'],
    plus: ['M12 5v14', 'M5 12h14'],
    external: ['M7 17L17 7', 'M9 7h8v8'],
    pencil: ['M4 20h4L19 9l-4-4L4 16z', 'M13.5 6.5l4 4'],
    copy: ['M9 9h11v11H9z', 'M5 15H4V4h11v1'],
    send: ['M21 3L10 14', 'M21 3l-7 18-4-7-7-4z'],
    shorter: ['M4 6h16', 'M4 12h11', 'M4 18h6', 'M17 15l3 3-3 3'],
    trash: ['M4 7h16', 'M9 7V4h6v3', 'M6 7l1 13h10l1-13', 'M10 11v6', 'M14 11v6'],
    stop: ['M7 7h10v10H7z'],
    redo: ['M20 12a8 8 0 1 1-2.3-5.7', 'M20 4v5h-5'],
    warn: ['M12 3L2 20h20z', 'M12 10v4', 'M12 17h.01'],
    'chev-down': ['M6 9l6 6 6-6'],
    'chev-up': ['M6 15l6-6 6 6'],
    'chev-right': ['M9 6l6 6-6 6'],
    'chev-left': ['M15 6l-6 6 6 6'],
    hourglass: ['M7 3h10', 'M7 21h10', 'M8 3v3l4 6-4 6v3', 'M16 3v3l-4 6 4 6v3'],
    phone: ['M8 2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z', 'M11 18h2'],
    circle: [C],
    square: ['M5 5h14v14H5z'],
    pointer: ['M4 4.7a.5.5 0 0 1 .7-.7l16 6.5a.5.5 0 0 1-.1 1l-6.1 1.6a2 2 0 0 0-1.4 1.4l-1.6 6.1a.5.5 0 0 1-1 .1z'],
    touch: ['M22 14a8 8 0 0 1-8 8', 'M18 11v-1a2 2 0 0 0-4 0', 'M14 10V9a2 2 0 0 0-4 0v1', 'M10 9.5V4a2 2 0 0 0-4 0v10',
      'M18 11a2 2 0 1 1 4 0v3a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.9-6-2.3l-3.6-3.6a2 2 0 0 1 2.8-2.8L7 15'],
    blocked: [C, 'M5.6 5.6l12.8 12.8'],
    image: ['M4 5h16v14H4z', 'M4 16l5-5 4 4 3-3 4 4', 'M15.5 9.5h.01'],
  }
  // The marks the server, agents and older code write, and the icon each one is drawn as.
  const MARKS = {
    '⏰': 'clock', '◷': 'clock', '🎯': 'focus', '🌐': 'globe', '📦': 'box', '🤖': 'subagent', '⚙': 'tool',
    '📓': 'notebook', '📝': 'notebook', '🔔': 'bell', '🔕': 'bell-off', '🎤': 'mic', '⌨': 'keyboard', '✨': 'sparkle',
    '✕': 'x', '✗': 'x', '✖': 'x', '✓': 'check', '✔': 'check', '✚': 'plus', '↗': 'external', '✏': 'pencil', '🗑': 'trash',
    '⏹': 'stop', '↺': 'redo', '↻': 'redo', '⟳': 'redo', '⚠': 'warn', '▾': 'chev-down', '▴': 'chev-up', '▸': 'chev-right',
    '⏳': 'hourglass', '■': 'blocked', '📱': 'phone', '🖱': 'pointer', '👆': 'touch', '⧉': 'sessions',
  }
  const NS = 'http://www.w3.org/2000/svg'
  const MARK = new RegExp(`(${Object.keys(MARKS).map(mark => mark.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})\\ufe0f?`, 'gu')
  function icon(name, label) {
    const svg = document.createElementNS(NS, 'svg')
    svg.setAttribute('viewBox', '0 0 24 24')
    svg.setAttribute('class', `ti ti-${name}`)
    if (label) {
      svg.setAttribute('role', 'img')
      svg.setAttribute('aria-label', label)
    } else svg.setAttribute('aria-hidden', 'true')
    for (const d of PATHS[name] ?? PATHS.circle) {
      const path = document.createElementNS(NS, 'path')
      path.setAttribute('d', d)
      svg.append(path)
    }
    return svg
  }
  function text(string) {
    const fragment = document.createDocumentFragment()
    let at = 0
    for (const match of String(string ?? '').matchAll(MARK)) {
      if (match.index > at) fragment.append(string.slice(at, match.index))
      fragment.append(icon(MARKS[match[1]]))
      at = match.index + match[0].length
    }
    if (at < String(string ?? '').length) fragment.append(String(string).slice(at))
    return fragment
  }
  function set(element, string) {
    const value = String(string ?? '')
    if (element.dataset.iconText === value && element.childNodes.length) return element
    element.dataset.iconText = value
    element.replaceChildren(text(value))
    return element
  }
  // Emoji and markers in front of a tab name, and any emoji in it: the page shows what kind of tab it is by itself.
  const EMOJI = /[\p{Extended_Pictographic}⌀-⏿■-◿☀-➿]️?/gu
  function name(string) {
    const plain = String(string ?? '').replace(EMOJI, ' ').replace(/\s+/g, ' ').trim()
    return plain || String(string ?? '')
  }
  return { icon, text, set, name, MARKS }
})()
