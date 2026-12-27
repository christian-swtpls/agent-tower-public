// A session card's preview for a tab that shows a web page: the end of the chat, as a chat, instead of the hidden
// terminal behind it. The page's server offers it at <page>/__tower/preview (src/agent_tower/opencode2_preview.js);
// a page that has none (a notebook) keeps the terminal's lines. The text is an agent's: it only ever becomes text nodes.
(() => {
  const EVERY_MS = 2500
  const known = new Map()   // page address -> { messages | null (it has none), at, loading }

  const address = web => {
    const url = new URL(web, location.origin)
    return url.origin === location.origin && /^\/apps\/[0-9]+\//.test(url.pathname)
      ? `${url.pathname.match(/^\/apps\/[0-9]+\//)[0]}__tower/preview${url.search}` : null
  }

  // Ask again what is due; done() after an answer that changed something.
  async function load(windows, done) {
    const live = new Set(windows.map(window => window.web).filter(Boolean))
    for (const web of known.keys()) if (!live.has(web)) known.delete(web)
    await Promise.all([...live].map(async web => {
      const entry = known.get(web) ?? { at: 0 }
      known.set(web, entry)
      const from = address(web)
      if (!from || entry.loading || entry.none || Date.now() - entry.at < EVERY_MS - 200) return
      entry.loading = true
      try {
        const response = await fetch(from, { cache: 'no-store' })
        const json = response.ok && response.headers.get('content-type')?.startsWith('application/json')
        if (!json && response.status < 500) entry.none = true   // it answers, but has no preview
        else if (json) {
          const { messages } = await response.json()
          const changed = JSON.stringify(messages) !== JSON.stringify(entry.messages)
          entry.messages = messages
          if (changed) done?.()
        }
      } catch {} finally {
        entry.loading = false
        entry.at = Date.now()
      }
    }))
  }

  const el = (tag, className, ...children) => {
    const node = document.createElement(tag)
    if (className) node.className = className
    node.append(...children)
    return node
  }
  // Markdown as far as a card needs it: bold, italics, code, bullets, headings.
  function inline(text) {
    return text.split(/(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s](?:[^*]*[^*\s])?\*)/).filter(Boolean).map(part =>
      /^\*\*[^*]+\*\*$/.test(part) ? el('b', '', part.slice(2, -2)) : /^`[^`]+`$/.test(part) ? el('code', '', part.slice(1, -1))
        : /^\*[^*]+\*$/.test(part) ? el('em', '', part.slice(1, -1)) : part.replace(/\[([^\]]+)\]\([^)\s]+\)/g, '$1'))
  }
  function lines(text) {
    return text.split('\n').filter(line => line.trim() && !/^\s*(```|\|?[\s:|-]+\|?$)/.test(line)).map(line => {
      const bullet = line.match(/^\s*(?:[-*]|(\d+)[.)])\s+(.*)$/)
      if (bullet) return el('span', 'chat-peek-item', el('i', '', bullet[1] ? `${bullet[1]}.` : '•'), el('span', '', ...inline(bullet[2])))
      const heading = line.match(/^#{1,6}\s+(.*)$/)
      return heading ? el('span', 'chat-peek-line', el('b', '', ...inline(heading[1]))) : el('span', 'chat-peek-line', ...inline(line.trim()))
    })
  }

  // The preview of a tab, or null: no page, no preview there, or none yet.
  function draw(window) {
    const messages = window.web ? known.get(window.web)?.messages : null
    if (!messages) return null
    if (!messages.length) return el('span', 'chat-peek', el('span', 'chat-peek-note', 'New chat'))
    return el('span', 'chat-peek', ...messages.map(({ from, text }) =>
      from === 'user' || from === 'agent' ? el('span', `chat-peek-${from}`, ...lines(String(text)))
        : el('span', 'chat-peek-note', String(text))))
  }

  window.chatPeek = { load, draw }
})()
