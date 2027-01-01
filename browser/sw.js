// Service worker of the browser terminal: shows Agent Tower's push notifications and opens the agent's tab on tap.
// The payload is JSON from agent_tower/push.py: {title, body, url, tag, window, session, actions, cron, panel}.
// panel: a panel the tab opens on tap as well ('questions', from ask_user); the url carries it too (#…&panel=).
// cron: a cron job whose run suggested actions; a tap on the body opens its card in Tower control.
// actions: [{action, title}] buttons (Chrome on Android and macOS show them; Safari ignores them).
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()))

// One line to the browser terminal's client log (window_bar.py), so a push that never shows can be traced.
function report(text) {
  return fetch('/client-log', { method: 'POST', body: `sw: ${text}` }).catch(() => {})
}

self.addEventListener('push', event => {
  let data = {}
  try { data = event.data ? event.data.json() : {} } catch { data = { body: event.data && event.data.text() } }
  event.waitUntil(self.registration.showNotification(data.title || 'Agent Tower', {
    body: data.body || '',
    tag: data.tag || undefined,
    renotify: Boolean(data.tag),
    icon: '/icon-192.png',      // PNG: Android draws SVG notification icons as a blank square
    badge: '/icon-badge.png',   // white on transparent: Android's status bar uses only the alpha
    actions: Array.isArray(data.actions) ? data.actions.slice(0, 2) : [],
    data: { url: data.url || '/', window: data.window || null, session: data.session || null, id: data.id || null,
            cron: data.cron || null, panel: data.panel || null },
  }).then(() => report(`push ${data.tag || ''} shown with ${(data.actions || []).length} buttons, device allows `
                         + `${Notification.maxActions ?? '?'} (permission ${Notification.permission})`),
          error => report(`push ${data.tag || ''} NOT shown: ${error}`)))
})

function ask(page, message) {
  return new Promise(resolve => {
    const channel = new MessageChannel()
    channel.port1.onmessage = event => resolve(Boolean(event.data))
    page.postMessage(message, [channel.port2])
    setTimeout(() => resolve(false), 1000)   // a page without the listener (older code, or not loaded) never answers
  })
}

self.addEventListener('notificationclick', event => {
  event.notification.close()
  const { url, window: windowId, session, id, cron, panel } = event.notification.data || {}
  // A button acts in the background (the tower does the rest): it never opens or focuses a page. If the tower
  // says no (the prompt was answered meanwhile, say), a short notification says why.
  if (event.action) {
    event.waitUntil((async () => {
      report(`button ${event.action} on ${event.notification.tag || ''}`)
      let answer = {}
      try {
        const r = await fetch('/push/button', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({ id, action: event.action }) })
        answer = await r.json()
      } catch (error) {
        answer = { ok: false, text: `The tower didn't answer: ${error}` }
      }
      report(`button ${event.action}: ${answer.ok ? 'ok' : 'refused'} ${answer.text || ''}`)
      if (!answer.ok) {
        await self.registration.showNotification(event.notification.title, {
          body: answer.text || 'That button did nothing.', tag: `${event.notification.tag || 'tower'}:button`,
          icon: '/icon-192.png', badge: '/icon-badge.png', data: { url: url || '/', window: windowId, session } })
      }
    })())
    return
  }
  if (cron) {   // Tower control's card of the job: an open terminal page shows it, else a new page opens there
    event.waitUntil((async () => {
      const pages = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true }))
        .filter(page => new URL(page.url).pathname === '/')
      const answers = await Promise.all(pages.map(page => ask(page, { type: 'tower-open-cron', job: cron })))
      const page = pages.find((p, i) => answers[i])
      return page ? page.focus() : self.clients.openWindow(url || '/')
    })())
    return
  }
  if (/^\/apps\/\d+\/#tab=/.test(url || '')) {   // a session in a web tower's tab (web_tabs.py): that page shows it
    event.waitUntil((async () => {
      const at = new URL(url, self.location.origin)
      const pages = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true }))
        .filter(page => new URL(page.url).pathname === at.pathname)
      const tab = new URLSearchParams(at.hash.slice(1))
      const answers = await Promise.all(pages.map(page => ask(page, { type: 'tower-web-open', tab: tab.get('tab'), panel: tab.get('panel') })))
      const page = pages.find((p, i) => answers[i])
      return page ? page.focus() : self.clients.openWindow(url)
    })())
    return
  }
  if ((url || '').startsWith('/push/')) {   // a page of its own (confirm.html), not a tab of the terminal
    event.waitUntil(self.clients.openWindow(url))
    return
  }
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    // Ask each terminal page (its own session's page first) whether it shows the agent's tab; the one that does
    // switches to it. A page for another session says no and is left alone.
    const terminals = pages.filter(page => new URL(page.url).pathname === '/')
      .sort((a, b) => (new URL(b.url).searchParams.get('arg') === session) - (new URL(a.url).searchParams.get('arg') === session))
    // All at once: openWindow is only allowed for a short while after the tap.
    const answers = await Promise.all(terminals.map(page => ask(page, { type: 'tower-open-window', window: windowId, session, panel })))
    const showing = terminals.find((page, i) => answers[i])
    // No page shows that tab (or the notification has none): reuse an open page of the same tmux session (a page
    // without ?arg= shows the default one) rather than opening a new one. Pages of other sessions are left alone.
    const sameSession = terminals.find(page => {
      const arg = new URL(page.url).searchParams.get('arg')
      return !session || !arg || arg === session
    })
    const page = showing || sameSession
    return page ? page.focus() : self.clients.openWindow(url || '/')
  })())
})
