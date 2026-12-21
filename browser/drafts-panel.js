// How Slack would show a draft: its mrkdwn (*bold*, _italic_, ~strike~, `code`, ```blocks```, > quotes, <links|label>,
// <@mentions>) and :shortcodes: as emoji (a built-in map of common ones; unknown ones stay as typed). parse() gives a
// tree of plain objects; toDom() builds nodes from it with textContent only, so no text of a draft is ever read as HTML.
// toMarkdown() writes the same tree as the standard markdown the Slack draft tool reads (**bold**, _italic_,
// ~~strike~~, [label](url)), so what Stage hands the agent looks in Slack the way the preview shows it.
// The Tower's own chrome draws no emoji; message content shows what the recipient will see.
window.SlackPreview = (() => {
  const EMOJI = Object.fromEntries(('smile:😄 smiley:😃 grinning:😀 grin:😁 joy:😂 rolling_on_the_floor_laughing:🤣 laughing:😆 ' +
    'sweat_smile:😅 slightly_smiling_face:🙂 upside_down_face:🙃 wink:😉 blush:😊 innocent:😇 heart_eyes:😍 ' +
    'star-struck:🤩 kissing_heart:😘 yum:😋 stuck_out_tongue:😛 stuck_out_tongue_winking_eye:😜 zany_face:🤪 ' +
    'hugging_face:🤗 thinking_face:🤔 thinking:🤔 face_with_hand_over_mouth:🤭 shushing_face:🤫 neutral_face:😐 ' +
    'expressionless:😑 no_mouth:😶 smirk:😏 unamused:😒 face_with_rolling_eyes:🙄 grimacing:😬 relieved:😌 pensive:😔 ' +
    'sleepy:😪 sleeping:😴 mask:😷 nerd_face:🤓 sunglasses:😎 confused:😕 worried:😟 slightly_frowning_face:🙁 ' +
    'open_mouth:😮 astonished:😲 flushed:😳 pleading_face:🥺 cry:😢 sob:😭 scream:😱 sweat:😓 weary:😩 tired_face:😫 ' +
    'triumph:😤 rage:😡 angry:😠 exploding_head:🤯 melting_face:🫠 saluting_face:🫡 face_palm:🤦 facepalm:🤦 ' +
    'shrug:🤷 skull:💀 clown_face:🤡 ghost:👻 robot_face:🤖 robot:🤖 alien:👽 joy_cat:😹 smile_cat:😸 heart_eyes_cat:😻 ' +
    'see_no_evil:🙈 hear_no_evil:🙉 speak_no_evil:🙊 wave:👋 raised_hand:✋ hand:✋ ok_hand:👌 pinched_fingers:🤌 ' +
    'v:✌️ crossed_fingers:🤞 call_me_hand:🤙 point_left:👈 point_right:👉 point_up:☝️ point_down:👇 ' +
    '+1:👍 thumbsup:👍 -1:👎 thumbsdown:👎 fist:✊ punch:👊 facepunch:👊 clap:👏 raised_hands:🙌 open_hands:👐 ' +
    'handshake:🤝 pray:🙏 muscle:💪 writing_hand:✍️ eyes:👀 eye:👁️ brain:🧠 heart:❤️ orange_heart:🧡 ' +
    'yellow_heart:💛 green_heart:💚 blue_heart:💙 purple_heart:💜 black_heart:🖤 broken_heart:💔 sparkling_heart:💖 ' +
    'two_hearts:💕 100:💯 boom:💥 collision:💥 fire:🔥 sparkles:✨ star:⭐ star2:🌟 zap:⚡ tada:🎉 confetti_ball:🎊 ' +
    'balloon:🎈 gift:🎁 trophy:🏆 medal:🏅 first_place_medal:🥇 dart:🎯 rocket:🚀 airplane:✈️ car:🚗 bike:🚲 ' +
    'runner:🏃 running:🏃 walking:🚶 weight_lifter:🏋️ muscle_flex:💪 soccer:⚽ basketball:🏀 tennis:🎾 ' +
    'coffee:☕ tea:🍵 beer:🍺 beers:🍻 wine_glass:🍷 champagne:🍾 pizza:🍕 hamburger:🍔 cake:🍰 birthday:🎂 ' +
    'doughnut:🍩 cookie:🍪 apple:🍎 avocado:🥑 sun_with_face:🌞 sunny:☀️ cloud:☁️ rain_cloud:🌧️ snowflake:❄️ ' +
    'rainbow:🌈 ocean:🌊 earth_africa:🌍 earth_americas:🌎 globe_with_meridians:🌐 christmas_tree:🎄 ' +
    'seedling:🌱 herb:🌿 four_leaf_clover:🍀 sunflower:🌻 rose:🌹 dog:🐶 cat:🐱 unicorn_face:🦄 panda_face:🐼 ' +
    'bug:🐛 bee:🐝 snail:🐌 turtle:🐢 snake:🐍 sloth:🦥 white_check_mark:✅ heavy_check_mark:✔️ ballot_box_with_check:☑️ ' +
    'x:❌ negative_squared_cross_mark:❎ warning:⚠️ no_entry:⛔ no_entry_sign:🚫 rotating_light:🚨 ' +
    'exclamation:❗ heavy_exclamation_mark:❗ question:❓ grey_question:❔ bangbang:‼️ interrobang:⁉️ ' +
    'red_circle:🔴 large_green_circle:🟢 large_yellow_circle:🟡 large_blue_circle:🔵 white_circle:⚪ black_circle:⚫ ' +
    'arrow_right:➡️ arrow_left:⬅️ arrow_up:⬆️ arrow_down:⬇️ arrow_forward:▶️ arrows_counterclockwise:🔄 ' +
    'repeat:🔁 heavy_plus_sign:➕ heavy_minus_sign:➖ hourglass:⌛ hourglass_flowing_sand:⏳ alarm_clock:⏰ ' +
    'stopwatch:⏱️ calendar:📆 date:📅 spiral_calendar_pad:🗓️ memo:📝 pencil:📝 pencil2:✏️ pushpin:📌 ' +
    'round_pushpin:📍 paperclip:📎 link:🔗 lock:🔒 unlock:🔓 key:🔑 bell:🔔 mega:📣 loudspeaker:📢 ' +
    'speech_balloon:💬 thought_balloon:💭 email:📧 envelope:✉️ inbox_tray:📥 outbox_tray:📤 package:📦 ' +
    'chart_with_upwards_trend:📈 chart_with_downwards_trend:📉 bar_chart:📊 clipboard:📋 books:📚 book:📖 ' +
    'bookmark:🔖 mag:🔍 mag_right:🔎 bulb:💡 gear:⚙️ wrench:🔧 hammer:🔨 hammer_and_wrench:🛠️ toolbox:🧰 ' +
    'test_tube:🧪 microscope:🔬 computer:💻 desktop_computer:🖥️ keyboard:⌨️ iphone:📱 phone:☎️ ' +
    'floppy_disk:💾 cd:💿 battery:🔋 electric_plug:🔌 moneybag:💰 money_with_wings:💸 dollar:💵 euro:💶 ' +
    'credit_card:💳 shopping_trolley:🛒 house:🏠 office:🏢 construction:🚧 checkered_flag:🏁 triangular_flag_on_post:🚩 ' +
    'flag-us:🇺🇸 flag-gb:🇬🇧 flag-de:🇩🇪 flag-it:🇮🇹 flag-at:🇦🇹 ok:🆗 new:🆕 free:🆓 cool:🆒 sos:🆘 ' +
    'zzz:💤 sweat_drops:💦 droplet:💧 dash:💨 poop:💩 hankey:💩 point_up_2:👆 nail_care:💅 selfie:🤳 ' +
    'man-shrugging:🤷‍♂️ woman-shrugging:🤷‍♀️ man-facepalming:🤦‍♂️ woman-facepalming:🤦‍♀️ ' +
    'slightly_smiling:🙂 simple_smile:🙂 heart_hands:🫶 rofl:🤣 partying_face:🥳 cold_sweat:😰 hot_face:🥵 ' +
    'cold_face:🥶 face_with_monocle:🧐 money_mouth_face:🤑 lying_face:🤥 zipper_mouth_face:🤐 ' +
    'arrow_heading_up:⤴️ arrow_heading_down:⤵️ information_source:ℹ️ copyright:©️ registered:®️ tm:™️')
    .split(' ').map(pair => { const at = pair.lastIndexOf(':'); return [pair.slice(0, at), pair.slice(at + 1)] }))

  const SAFE = /^(https?:\/\/|mailto:)[^\s<>"']+$/i
  // A mark opens or closes only at a word edge, as in Slack: never beside a letter, digit or "_" (stg_*, a*b*c, 2*3*4).
  const WORD = /[\p{L}\p{N}_]/u
  const edge = ch => ch === undefined || !WORD.test(ch)

  // Inline text, one line or several (code blocks and quotes are taken apart before).
  function inline(text) {
    const out = []
    // `code`, <links|label> and <@mentions> first: nothing inside them is formatted.
    const re = /`([^`\n]+)`|<((?:https?:\/\/|mailto:)[^|>\s]+)(?:\|([^>]+))?>|<@([A-Z0-9]+)(?:\|([^>]+))?>|<#([A-Z0-9]+)(?:\|([^>]*))?>|<!(here|channel|everyone)(?:\|[^>]*)?>|(https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)])/g
    let at = 0
    for (const m of text.matchAll(re)) {
      if (m.index > at) out.push(...emphasis(text.slice(at, m.index)))
      if (m[1] !== undefined) out.push({ t: 'code', c: [{ t: 'text', v: m[1] }] })
      else if (m[2] !== undefined) out.push({ t: 'a', href: m[2], c: m[3] !== undefined ? leaves(m[3]) : [{ t: 'text', v: m[2] }] })
      else if (m[4] !== undefined) out.push({ t: 'mention', v: `@${m[5] ?? m[4]}`, raw: m[0] })
      else if (m[6] !== undefined) out.push({ t: 'mention', v: `#${m[7] || m[6]}`, raw: m[0] })
      else if (m[8] !== undefined) out.push({ t: 'mention', v: `@${m[8]}`, raw: m[0] })
      else out.push({ t: 'a', href: m[9], c: [{ t: 'text', v: m[9] }] })
      at = m.index + m[0].length
    }
    if (at < text.length) out.push(...emphasis(text.slice(at)))
    return out
  }

  // *bold*, _italic_, ~strike~ as Slack reads them: the marks hug the words and sit at word edges, within one line.
  // **bold** and ~~strike~~ (markdown, as an agent may write them) mean the same.
  function emphasis(text) {
    const KINDS = { '*': 'b', _: 'i', '~': 's' }
    for (let i = 0; i < text.length; i++) {
      const mark = text[i]
      if (!KINDS[mark] || !edge(text[i - 1])) continue
      const marks = mark !== '_' && text[i + 1] === mark ? mark + mark : mark
      const w = marks.length
      if (!text[i + w] || /\s/.test(text[i + w]) || text[i + w] === mark) continue
      for (let j = i + w + 1; j < text.length; j++) {
        if (text[j] === '\n') break
        if (text.slice(j, j + w) !== marks || /\s/.test(text[j - 1])) continue
        if (!edge(text[j + w])) continue
        return [...leaves(text.slice(0, i)), { t: KINDS[mark], c: emphasis(text.slice(i + w, j)) }, ...emphasis(text.slice(j + w))]
      }
    }
    return leaves(text)
  }

  // Plain text with :shortcodes: (skin tones dropped) and bare links.
  function leaves(text) {
    const out = []
    const re = /:([a-z0-9_+\-]+):(?::skin-tone-[2-6]:)?|https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)]/gi
    let at = 0
    for (const m of text.matchAll(re)) {
      let node = null
      if (m[1] !== undefined) node = EMOJI[m[1].toLowerCase()] ? { t: 'emoji', v: EMOJI[m[1].toLowerCase()], name: m[1], raw: m[0] } : null
      else node = { t: 'a', href: m[0], c: [{ t: 'text', v: m[0] }] }
      if (!node) continue
      if (m.index > at) out.push({ t: 'text', v: text.slice(at, m.index) })
      out.push(node)
      at = m.index + m[0].length
    }
    if (at < text.length) out.push({ t: 'text', v: text.slice(at) })
    return out
  }

  // Blocks: ```code``` (taken as is) and runs of "> " lines; the rest keeps its line breaks.
  function parse(text) {
    const out = []
    const parts = String(text ?? '').split(/```/)
    parts.forEach((part, n) => {
      if (n % 2 && n < parts.length - 1) { out.push({ t: 'pre', c: [{ t: 'text', v: part.replace(/^\n|\n$/g, '') }] }); return }
      let piece = n % 2 ? '```' + part : part   // an unclosed ``` stays text
      if (n && out.at(-1)?.t === 'pre') piece = piece.replace(/^\n/, '')   // the block ends its own line
      let quote = null
      let plain = []
      const flush = () => { if (plain.length) out.push(...inline(plain.join('\n'))); plain = [] }
      piece.split('\n').forEach((line, i, lines) => {
        const q = /^(>|&gt;) ?(.*)$/.exec(line)
        if (q) {
          if (!quote) { flush(); quote = { t: 'quote', c: [] }; out.push(quote) } else quote.c.push({ t: 'text', v: '\n' })
          quote.c.push(...inline(q[2]))
          return
        }
        if (quote) { quote = null; if (!line && i < lines.length - 1) return }
        plain.push(line)
      })
      flush()
    })
    return out
  }

  const TAGS = { b: 'strong', i: 'em', s: 'del', code: 'code', pre: 'pre', quote: 'blockquote', mention: 'span', emoji: 'span' }
  function toDom(nodes, doc = document) {
    const fragment = doc.createDocumentFragment()
    for (const node of nodes) {
      if (node.t === 'text') { fragment.append(doc.createTextNode(node.v)); continue }
      if (node.t === 'a') {
        const a = doc.createElement('a')
        if (SAFE.test(node.href)) Object.assign(a, { href: node.href, target: '_blank', rel: 'noopener noreferrer' })
        a.append(toDom(node.c, doc))
        fragment.append(a)
        continue
      }
      const el = doc.createElement(TAGS[node.t] ?? 'span')
      if (node.t === 'mention') { el.className = 'slack-mention'; el.textContent = node.v }
      else if (node.t === 'emoji') { el.className = 'slack-emoji'; el.title = `:${node.name}:`; el.textContent = node.v }
      else el.append(toDom(node.c, doc))
      fragment.append(el)
    }
    return fragment
  }

  // The tree as standard markdown, for the Slack draft tool (it reads *x* as italic, **x** as bold).
  function markdown(nodes) {
    let out = ''
    nodes.forEach((node, n) => {
      const inner = () => markdown(node.c)
      if (node.t === 'text') out += node.v
      else if (node.t === 'b') out += `**${inner()}**`
      else if (node.t === 'i') out += `_${inner()}_`
      else if (node.t === 's') out += `~~${inner()}~~`
      else if (node.t === 'code') out += '`' + inner() + '`'
      else if (node.t === 'pre') out += (out && !out.endsWith('\n') ? '\n' : '') + '```\n' + inner() + '\n```' + (n < nodes.length - 1 ? '\n' : '')
      else if (node.t === 'quote') out += inner().split('\n').map(line => `> ${line}`).join('\n') + (n < nodes.length - 1 ? '\n\n' : '')
      else if (node.t === 'a') { const label = inner(); out += label === node.href ? node.href : `[${label}](${node.href})` }
      else out += node.raw ?? node.v   // mentions and emoji as written
    })
    return out
  }
  // Stage sends this. Text without formatting that the draft tool reads differently goes out byte for byte as typed.
  const CHANGES = node => ['b', 's', 'quote', 'pre'].includes(node.t)
    || (node.t === 'a' && markdown(node.c) !== node.href) || (node.c ?? []).some(CHANGES)
  const toMarkdown = text => {
    const tree = parse(text)
    return tree.some(CHANGES) ? markdown(tree) : String(text ?? '')
  }

  return { parse, toDom, toMarkdown, EMOJI }
})();

// The message drafts panel: messages an agent drafted for the user (the draft_message tool, agent_tower/drafts.py)
// beside its terminal, newest first, each with its text to edit and Copy, Stage and Done. Stage has the Tower type
// "[stage draft #12] …" into the session once it is idle, and the agent stages it with its Slack tool and reports back;
// the panel shows how it went. It opens by itself on the tab whose agent drafts, without taking the keyboard, and stays
// closed once the user closed it until a new draft comes (a chip brings it back). Edits are kept per browser
// (localStorage) until the draft is put away or the agent rewrites it.
(() => {
  if (!document.getElementById('terminal-container')) return
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props)
    node.append(...children.filter(child => child !== null && child !== undefined && child !== false))
    return node
  }
  const withIcon = (name, text) => { const s = h('span', { textContent: text }); return [TowerIcons.icon(name), s] }

  const panel = h('section', { className: 'questions-panel drafts-panel', hidden: true, tabIndex: -1 })
  panel.setAttribute('aria-labelledby', 'drafts-title')
  const chip = h('button', { type: 'button', className: 'questions-chip drafts-chip', hidden: true })
  const note = h('p', { className: 'questions-note', hidden: true })
  note.setAttribute('role', 'status')
  document.body.append(panel, chip, note)

  const EDIT = 'drafts-edit-'
  const CLOSED = 'drafts-closed'
  const OPENED = 'drafts-opened'   // the agents' open requests this browser has acted on
  const handledOpens = () => { try { return JSON.parse(localStorage.getItem(OPENED) || '[]') } catch { return [] } }
  const closed = new Set()    // draft ids on screen when the user closed the panel: a new one opens it again
  try { for (const id of JSON.parse(sessionStorage.getItem(CLOSED) || '[]')) closed.add(id) } catch {}
  const finished = new Set()  // put away here; a poll that started before may still list them
  let tab = null              // the active tab, from the last poll
  let shownKey = ''           // the tab's drafts.key the list on screen was loaded for
  let list = []               // the drafts on screen, newest first
  let wanted = false          // opened from the menu or the chip: also when closed before
  let pending = null          // a tab whose drafts were asked for from its menu: open them once it is selected
  let loading = null
  const fields = new Map()    // draft id -> its textarea, kept over redraws so the cursor stays
  const busy = new Set()
  const editing = new Set()   // drafts whose text field is open under the preview

  const offered = () => {
    const d = tab?.drafts
    if (!d) return null
    const ids = d.ids.filter(id => !finished.has(id))
    return ids.length ? { ...d, ids, count: ids.length } : null
  }
  const plural = n => `${n} draft${n === 1 ? '' : 's'}`

  // ---------------------------------------------------------------- edits, per browser

  function edited(d) {
    try {
      const saved = JSON.parse(localStorage.getItem(EDIT + d.id) || 'null')
      if (saved && saved.base === d.text) return saved.text
      if (saved) localStorage.removeItem(EDIT + d.id)   // the agent rewrote it: its new text wins
    } catch {}
    return null
  }
  function keepEdit(d, text) {
    try {
      if (text === d.text) localStorage.removeItem(EDIT + d.id)
      else localStorage.setItem(EDIT + d.id, JSON.stringify({ base: d.text, text, at: Date.now() }))
    } catch {}
  }
  const dropEdit = id => { try { localStorage.removeItem(EDIT + id) } catch {} }
  try {   // edits of drafts put away elsewhere
    for (const key of Object.keys(localStorage).filter(key => key.startsWith(EDIT))) {
      if (!(Date.now() - JSON.parse(localStorage.getItem(key))?.at < 30 * 86400e3)) localStorage.removeItem(key)
    }
  } catch {}

  // ---------------------------------------------------------------- drawing

  const STATE = { draft: 'Draft', staging: 'Staging…', shortening: 'Shortening…', staged: 'Staged', failed: 'Not done' }

  function render() {
    const scroll = panel.querySelector('.questions-list')?.scrollTop ?? 0
    // ✕ discards: every draft in the panel is put away for good (as Done; the agent is not told). Escape only hides.
    const close = h('button', { type: 'button', className: 'questions-close',
      title: list.length === 1 ? 'Discard this draft' : `Discard these ${list.length} drafts` })
    close.append(TowerIcons.icon('x'))
    close.setAttribute('aria-label', close.title)
    close.addEventListener('click', () => api.discard())
    const head = h('header', {}, h('div', {},
      h('h2', { id: 'drafts-title', textContent: list.length === 1 ? 'Message draft' : `${plural(list.length)}` }),
      h('p', { textContent: tab?.name ?? '' })), close)
    const body = h('div', { className: 'questions-list' }, ...list.map(drawDraft))
    for (const id of [...fields.keys()]) if (!list.some(d => d.id === id)) fields.delete(id)
    panel.replaceChildren(head, body)
    body.scrollTop = scroll
  }

  function field(d) {
    let text = fields.get(d.id)
    const value = edited(d) ?? d.text
    if (!text) {
      text = h('textarea', { rows: 3, spellcheck: true, maxLength: 12000 })
      text.setAttribute('aria-label', `Text of ${d.title}`)
      text.addEventListener('input', () => {
        // Kept against the text this field was opened on: if the agent rewrote it meanwhile, its new text wins.
        keepEdit({ id: d.id, text: text.dataset.base }, text.value)
        const item = text.closest('.drafts-item')
        const revert = item?.querySelector('.drafts-revert')
        if (revert) revert.hidden = text.value === text.dataset.base
        const preview = item?.querySelector('.drafts-preview')
        if (preview) preview.replaceChildren(SlackPreview.toDom(SlackPreview.parse(text.value)))   // follows the typing
      })
      // The agent rewrote it while the user was typing here: its text shows once they leave the field.
      text.addEventListener('blur', () => window.setTimeout(() => {
        const now = list.find(x => x.id === d.id)
        if (!now || document.activeElement === text || text.dataset.base === now.text) return
        render()
        say('The agent rewrote this draft: its new text replaced your edits.')
      }))
      fields.set(d.id, text)
      text.value = value
      text.dataset.base = d.text
    } else if (text.dataset.base !== d.text && document.activeElement !== text) {
      text.value = value   // the agent rewrote it
      text.dataset.base = d.text
    }
    return text
  }

  function drawDraft(d) {
    const text = field(d)
    const state = h('span', { className: 'drafts-state', textContent: STATE[d.state] ?? d.state })
    state.dataset.state = d.state
    const status = h('p', { className: 'drafts-status' })
    status.setAttribute('role', 'status')
    if (d.state === 'staging') status.textContent = 'Typed into the session when the agent is idle; it stages it and reports back here.'
    else if (d.state === 'shortening') status.textContent = 'Asked the agent for a shorter version; it replaces the text here.'
    else if (d.state === 'staged') {
      status.append('Staged in Slack. ')
    } else if (d.state === 'failed') {
      status.classList.add('questions-problem')
      status.textContent = d.error || 'Staging failed.'
    }
    const copy = h('button', { type: 'button', className: 'drafts-copy' }, ...withIcon('copy', 'Copy'))
    copy.addEventListener('click', () => copyText(text, copy))
    const waiting = busy.has(d.id) || d.state === 'staging' || d.state === 'shortening'
    const stage = h('button', { type: 'button', className: 'questions-go drafts-stage', disabled: waiting },
      ...withIcon('send', d.state === 'staged' ? 'Stage again' : 'Stage'))
    stage.title = 'Have the agent stage it as a Slack draft'
    stage.addEventListener('click', () => act('stage', d, text.value))
    const shorter = h('button', { type: 'button', className: 'drafts-shorter', disabled: waiting }, ...withIcon('shorter', 'Shorter'))
    shorter.title = 'Ask the agent to rewrite it shorter'
    shorter.addEventListener('click', () => act('shorten', d, text.value))
    // As Slack shows it: emoji for :shortcodes:, *bold*, _italic_, links. The raw text is what Copy and Stage send.
    const preview = h('div', { className: 'drafts-preview' })
    preview.append(SlackPreview.toDom(SlackPreview.parse(text.value)))
    preview.setAttribute('aria-label', `Preview of ${d.title}`)
    const open = editing.has(d.id)
    text.hidden = !open
    const edit = h('button', { type: 'button', className: 'questions-choice drafts-edit' }, ...withIcon(open ? 'check' : 'pencil', open ? 'Close text' : 'Edit text'))
    edit.setAttribute('aria-expanded', String(open))
    edit.addEventListener('click', () => {
      if (editing.has(d.id)) editing.delete(d.id)
      else editing.add(d.id)
      render()
      if (editing.has(d.id)) fields.get(d.id)?.focus({ preventScroll: true })
    })
    // Open in Slack: the draft's conversation (its thread for a reply), where a staged draft waits in the message box.
    const slack = d.open_link ? h('a', { className: 'drafts-open' + (d.state === 'staged' ? ' drafts-open-staged' : ''), href: d.open_link, target: '_blank', rel: 'noopener noreferrer' },
      ...withIcon('external', d.state === 'staged' ? 'Open draft in Slack' : 'Open in Slack')) : null
    const done = h('button', { type: 'button', className: 'questions-quiet', textContent: 'Done', disabled: busy.has(d.id) })
    done.title = 'Put it away; the agent is not told'
    done.addEventListener('click', () => act('done', d))
    const revert = h('button', { type: 'button', className: 'questions-choice drafts-revert', textContent: 'Undo my edits', hidden: text.value === text.dataset.base })
    revert.addEventListener('click', () => { text.value = text.dataset.base; dropEdit(d.id); render() })
    const item = h('article', { className: 'drafts-item' },
      h('div', { className: 'drafts-top' }, h('h3', { textContent: d.title }), state),
      h('p', { className: 'drafts-to' }, h('span', { textContent: 'To ' }), h('b', { textContent: d.target })),
      d.note ? h('p', { className: 'questions-why', textContent: d.note }) : null,
      preview, text, h('div', { className: 'drafts-tools' }, edit, revert),
      status.childNodes.length || status.textContent ? status : null,
      h('div', { className: 'drafts-actions' }, copy, shorter, slack, done, stage))
    item.dataset.id = String(d.id)
    return item
  }

  // Copy: the clipboard API where the page may use it (https, localhost); else the old way, from a selected field,
  // which also works over plain http on a phone.
  async function copyText(text, button) {
    const value = text.value
    let ok = false
    try {
      if (!window.isSecureContext || !navigator.clipboard) throw new Error('no clipboard')
      await navigator.clipboard.writeText(value)
      ok = true
    } catch {
      const keep = [text.selectionStart, text.selectionEnd]
      const readOnly = text.readOnly, hidden = text.hidden
      text.hidden = false    // a hidden field can't be selected
      text.readOnly = true   // no keyboard on a phone
      text.focus({ preventScroll: true })
      text.setSelectionRange(0, value.length)
      try { ok = document.execCommand('copy') } catch { ok = false }
      text.setSelectionRange(...keep)
      text.readOnly = readOnly
      text.hidden = hidden
      text.blur()
    }
    const label = button.querySelector('span')
    label.textContent = ok ? 'Copied' : 'Copy failed'
    button.classList.toggle('drafts-copied', ok)
    window.setTimeout(() => { label.textContent = 'Copy'; button.classList.remove('drafts-copied') }, 1600)
    if (!ok) say('The browser refused the copy: select the text and copy it by hand.')
  }

  // ---------------------------------------------------------------- showing and placing

  const isOpen = () => list.length > 0 && (wanted || list.some(d => !closed.has(d.id)))
  const side = window.sidePanel.add({
    name: 'drafts', panel, chip,
    dismiss: () => api.discard(),   // the chip's ✕ discards too
    chipKey: () => offered()?.key ?? '',
    ready: isOpen,
    chipText() {
      const d = offered()
      if (!d) return ''
      return list.some(x => x.state === 'failed') ? 'Draft needs a look' : plural(d.count)
    },
    covers() { if (list.length) render() },
  })
  const place = window.sidePanel.place

  let noteTimer = 0
  function say(text) {
    note.textContent = text
    note.hidden = !text
    window.clearTimeout(noteTimer)
    noteTimer = window.setTimeout(() => { note.hidden = true }, 5000)
  }

  async function load(d, focus) {
    if (loading === d.key) return
    loading = d.key
    try {
      const response = await fetch(`/drafts?ids=${d.ids.join(',')}`, { cache: 'no-store' })
      const data = await response.json()
      if (offered()?.key !== d.key) return   // another tab, or changed, by now: the next poll loads it
      if (!response.ok) {
        if (focus) say(data.text || 'Could not load the drafts.')
        return
      }
      const typing = panel.contains(document.activeElement) && document.activeElement.matches('textarea')
      list = data.drafts.filter(x => !finished.has(x.id))
      shownKey = d.key
      if (typing && list.some(x => fields.get(x.id) === document.activeElement)) {
        // Redraw around the field being typed in: it is moved, not replaced, so the cursor stays.
        const at = document.activeElement
        const [from, to] = [at.selectionStart, at.selectionEnd]
        render()
        at.focus({ preventScroll: true })
        at.setSelectionRange(from, to)
      } else render()
      if (focus) side.raise()
      place()
      if (focus) panel.focus({ preventScroll: true })
    } catch {
      if (focus) say('Could not load the drafts.')
    } finally {
      loading = null
    }
  }

  function hide() {
    const focused = panel.contains(document.activeElement)
    list = []
    shownKey = ''
    panel.replaceChildren()
    place()
    if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
  }

  function sync() {
    const d = offered()
    if (!d) {
      if (list.length) hide()
      wanted = false
      place()
      return
    }
    if (d.key !== shownKey) {
      const covers = window.sidePanel.narrow()
      const typing = document.activeElement?.matches?.('#terminal-container textarea')
      const fresh = d.ids.some(id => !closed.has(id))
      // Never cover the terminal under someone's fingers with a draft they did not ask for.
      if (list.length || wanted || !(covers && typing && fresh)) load(d, wanted)
    }
    place()
  }
  let lastTab = null
  document.addEventListener('phone-tabs:windows', event => {
    tab = event.detail.find(window => window.active) ?? null
    if (tab?.id !== lastTab) {   // another tab: its own drafts
      lastTab = tab?.id ?? null
      if (list.length) hide()
      wanted = false
    }
    // An agent asked for the panel to open again (`agent-tower drafts open`): once per request and browser, recent ones only.
    const asked = tab?.drafts?.open
    if (asked && Date.now() / 1000 - asked < 600 && !handledOpens().includes(asked)) {
      try { localStorage.setItem(OPENED, JSON.stringify([...handledOpens(), asked].slice(-50))) } catch {}
      wanted = true
      for (const id of tab.drafts.ids) closed.delete(id)
      try { sessionStorage.setItem(CLOSED, JSON.stringify([...closed])) } catch {}
      if (list.length) { side.raise(); place() }
    }
    if (pending && pending === tab?.id) {
      pending = null
      wanted = true
      for (const id of tab.drafts?.ids ?? []) closed.delete(id)
    }
    sync()
  })
  chip.addEventListener('click', () => { if (tab) api.open(tab) })

  // ---------------------------------------------------------------- acting

  async function post(body) {
    try {
      const response = await fetch('/drafts', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body) })
      return { text: 'Agent Tower did not answer. The draft is still here.', ...await response.json(), ok: response.ok }
    } catch {
      return { ok: false, text: 'No connection. The draft is still here.' }
    }
  }

  async function act(action, d, text) {
    if (busy.has(d.id)) return
    if (action !== 'done' && !text.trim()) { say('The text is empty.'); return }
    busy.add(d.id)
    render()
    // Stage: as markdown for the Slack draft tool. Shorter: as written, the agent rewrites it in the same marks.
    const sent = action === 'stage' ? SlackPreview.toMarkdown(text) : text
    const result = await post({ action, id: d.id, ...(action === 'done' ? {} : { text: sent }) })
    busy.delete(d.id)
    if (action === 'done' && (result.ok || result.gone)) {
      finished.add(d.id)
      dropEdit(d.id)
      list = list.filter(x => x.id !== d.id)
      if (!list.length) hide()
      else render()
    } else if (result.ok) {
      const now = list.find(x => x.id === d.id)
      if (now) Object.assign(now, { state: action === 'shorten' ? 'shortening' : 'staging', error: null, link: null })
      render()
    } else render()
    say(result.text)
  }

  panel.addEventListener('keydown', event => {
    if (event.isComposing || event.key !== 'Escape') return
    api.close()
    event.preventDefault()
  })

  const api = {
    label: tab => tab.drafts ? `Message drafts (${tab.drafts.count})` : '',
    shown: () => !panel.hidden,
    open(target) {
      if (tab?.id !== target.id) { pending = target.id; return }
      wanted = true
      for (const id of target.drafts?.ids ?? []) closed.delete(id)
      if (list.length) { side.raise(); place(); panel.focus({ preventScroll: true }) }
      else sync()
    },
    // Put away the drafts this panel has loaded (those of the tab on screen), never others by id: false when there
    // are none, and the chip's ✕ then only hides.
    discard() {
      const all = list.filter(d => !busy.has(d.id))
      if (!all.length) return false
      api.close()
      for (const d of all) act('done', d)
      return true
    },
    close() {
      if (!list.length) return
      for (const d of list) closed.add(d.id)
      try { sessionStorage.setItem(CLOSED, JSON.stringify([...closed].slice(-500))) } catch {}
      wanted = false
      const focused = panel.contains(document.activeElement)
      place()
      if (focused && !window.matchMedia('(pointer: coarse)').matches) window.term?.focus()
    },
  }
  window.draftsPanel = api
})()
