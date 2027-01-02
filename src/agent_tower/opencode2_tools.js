// Beside OpenCode 2's page, in the frame around it (opencode2_page.js): photo and voice. Both end in OpenCode's message
// box through the paste event that its page listens to itself. Shortcuts of the Tower pressed in the page reach the Tower.
(() => {
  const f = document.querySelector("iframe")
  const bar = document.createElement("div"); bar.id = "tools"
  bar.innerHTML = '<button type="button" id="photo" aria-label="Add a photo or screenshot"><svg viewBox="0 0 24 24"><rect x="4" y="5" width="16" height="14" rx="1"/><path d="M4 16l5-5 4 4 2-2 5 5"/><circle cx="15" cy="9.5" r="1"/></svg></button>' +
    '<button type="button" id="mic" aria-label="Speak" aria-pressed="false"><svg viewBox="0 0 24 24"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M6 11a6 6 0 0 0 12 0M12 17v4"/></svg></button>'
  const words = Object.assign(document.createElement("div"), { id: "words", hidden: true })
  const pick = Object.assign(document.createElement("input"), { type: "file", accept: "image/*", multiple: true, hidden: true })
  document.body.append(bar, words, pick)
  const photo = bar.querySelector("#photo"), mic = bar.querySelector("#mic")
  let fade = 0, on = null
  const say = (text, ms) => { clearTimeout(fade); words.textContent = text; words.hidden = !text; if (ms) fade = setTimeout(() => say(""), ms) }
  // Keeps the page's message box focused: a paste goes where the cursor is.
  for (const b of [photo, mic]) b.addEventListener("pointerdown", (e) => e.preventDefault())

  const isBox = (e) => e?.tagName === "TEXTAREA" && e.getAttribute("aria-label") === "Prompt"
  const box = () => [...f.contentDocument.querySelectorAll('textarea,[role="textbox"]')].find((e) => e.getAttribute("aria-label") === "Prompt")
  async function paste(fill) {
    const w = f.contentWindow, data = new w.DataTransfer()
    fill(data, w)
    if (!isBox(w.document.activeElement)) {
      w.focus(); box()?.focus(); box()?.click()
      for (let i = 0; i < 20 && !isBox(w.document.activeElement); i++) await new Promise((r) => setTimeout(r, 50))
    }
    const target = w.document.activeElement
    if (!isBox(target)) return say("Tap the message box first, then try again", 4000)
    target.dispatchEvent(new w.ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true, composed: true }))
  }
  const pasteText = (text) => paste((d) => d.setData("text/plain", text))
  const pasteImage = async (file) => { const bytes = await file.arrayBuffer()
    await paste((d, w) => d.items.add(new w.File([bytes], file.name || "photo.jpg", { type: file.type }))) }
  // On a narrow page the buttons sit in opencode's own row, between "!" and Send: shown only while that row is (its
  // button is named exactly Send or Stop; a panel's "Send answers" is not it).
  // The frame crops OpenCode's bars (opencode2_page.js). On a narrow page the cropped bar holds Session | Changes |
  // More, the only way back from a view that replaces the chat (a panel of the More menu, Changes): away from the
  // chat the bars show ("bars" on the frame).
  const narrow = matchMedia("(max-width:767px)")
  const name = (e) => (e.getAttribute("aria-label") || e.textContent || "").trim()
  // The Questions panel, once its open set is answered or dismissed (here, in the browser's panel, on another device),
  // goes back to the chat: the dock closes it with Layout.ClosePanel, which on a phone closes nothing (the panel replaces
  // the chat under More). Only after this view showed the open set: one opened empty on purpose stays. The words are
  // init.js's questionsView.
  let asked = false
  function questionsDone(doc, chat, away) {
    if (!away) return void (asked = false)
    const text = doc.body?.innerText ?? ""
    if (/\d+ questions? for you\n/.test(text)) asked = true
    else if (asked && text.includes("No questions for you in this session.")) { asked = false; chat.click() }
  }
  setInterval(() => {
    const doc = f.contentDocument
    const buttons = [...(doc?.querySelectorAll('button,[role="button"]') ?? [])]
    const row = buttons.some((b) => /^(Send|Stop)$/.test(name(b)) && b.getBoundingClientRect().width > 0)
    const chat = [...(doc?.querySelectorAll('[role="tab"]') ?? [])].find((t) => name(t) === "Session")
    const away = narrow.matches && chat?.getAttribute("aria-selected") === "false"
    if (f.classList.contains("bars") !== away) f.classList.toggle("bars", away)
    if (doc && chat) questionsDone(doc, chat, away)
    // A sheet or dialog over the chat (the narrow page's More menu, "Enable plugin?") covers Send while it keeps its size
    const covered = [...(doc?.querySelectorAll('[role="dialog"],[aria-modal="true"],dialog[open]') ?? [])]
      .some((d) => d.getBoundingClientRect().width > 0)
    // Only beside OpenCode's message box: without one on screen (a dock panel over the chat) they have nothing to paste
    // into, and in the page's corner they would sit on the panel's footer. While listening, always (to stop it).
    bar.style.visibility = (row && !away && !covered) || on ? "visible" : "hidden"
    besideSend(buttons)   // narrow too: the fixed corner spot sat under the message box once the model name was long
    ownLinks()
    terminalPaste()
    holdSpace()
    holdShown = row && !away && !covered
    placeHold()
  }, 300)

  // Paste into OpenCode's terminal: its Ctrl+V / Cmd+V reads the clipboard through navigator.clipboard.read(), which
  // waits on a permission prompt (and in a frame, often never shows one), so nothing arrives. Instead the key is kept
  // from OpenCode, the browser pastes natively (no permission needed), and the text goes in as typed input, the way
  // the terminal's hidden textarea takes keystrokes.
  const isTerminal = (el) => el?.tagName === "TEXTAREA" && /^Terminal/.test(el.getAttribute("aria-label") ?? "")
  function terminalPaste() {
    const w = f.contentWindow
    if (!w || w.__towerPaste) return
    w.addEventListener("keydown", (e) => {
      if (e.key?.toLowerCase() === "v" && (e.ctrlKey || e.metaKey) && !e.altKey && isTerminal(e.target)) e.stopImmediatePropagation()
    }, true)
    w.addEventListener("paste", (e) => {
      if (!isTerminal(e.target)) return
      const text = e.clipboardData?.getData("text/plain")
      e.stopImmediatePropagation(); e.preventDefault()
      if (text) e.target.dispatchEvent(new w.InputEvent("beforeinput",
        { inputType: "insertText", data: text.replace(/\r?\n/g, "\r"), bubbles: true, cancelable: true }))
    }, true)
    w.__towerPaste = true
  }

  // A Tower page from a dock panel (Open in Dagu): OpenCode opens only full http(s) addresses and tells its plugins no
  // page address, so the panel opens http://tower.invalid/<path> (init.js TOWER) and this page puts its own origin in.
  const TOWER = "http://tower.invalid"
  function ownLinks() {
    const w = f.contentWindow
    if (!w || w.__towerLinks) return
    const open = w.open
    w.open = function (url, ...rest) {
      const href = String(url ?? "")
      return open.call(w, href.startsWith(TOWER + "/") ? location.origin + href.slice(TOWER.length) : url, ...rest)
    }
    w.__towerLinks = true
  }

  // On a wide page the buttons go into OpenCode's message row, left of Send, so they never sit on a dock panel beside
  // the chat (the Questions' Send answers row): OpenCode's buttons are canvas-drawn, but their accessible elements have
  // its real positions. Without room there (a long model name), just above the message box's right corner. Without a
  // message box, the page's corner (the CSS).
  const GAP = 6
  function besideSend(buttons) {
    const send = buttons.find((b) => /^(Send|Stop)$/.test(name(b)))?.getBoundingClientRect()
    if (!send?.width) { bar.style.left = bar.style.top = bar.style.right = bar.style.bottom = ""; return }
    const frame = f.getBoundingClientRect(), width = bar.offsetWidth || 88, height = bar.offsetHeight || 44
    const model = buttons.find((b) => /^Choose model/.test(name(b)))?.getBoundingClientRect()
    let left = send.left - GAP - width, top = send.top + send.height / 2 - height / 2
    if (model?.width && model.right + GAP > left) {
      const box = f.contentDocument.querySelector('form[aria-label="Prompt"]')?.getBoundingClientRect()
      left = send.right - width
      top = (box?.height ? box.top : send.top - 40) - GAP - height
    }
    Object.assign(bar.style, { left: `${Math.round(frame.left + left)}px`, top: `${Math.round(frame.top + top)}px`,
      right: "auto", bottom: "auto" })
  }

  // An iPhone's HEIC, or a very large photo, is drawn again as a JPEG.
  async function usable(file) {
    if (["image/png", "image/jpeg", "image/gif", "image/webp"].includes(file.type) && file.size < 4e6) return file
    const bitmap = await createImageBitmap(file), k = Math.min(1, 2048 / Math.max(bitmap.width, bitmap.height))
    const c = Object.assign(document.createElement("canvas"), { width: Math.round(bitmap.width * k), height: Math.round(bitmap.height * k) })
    c.getContext("2d").drawImage(bitmap, 0, 0, c.width, c.height)
    const blob = await new Promise((r) => c.toBlob(r, "image/jpeg", 0.88))
    return new File([blob], "photo.jpg", { type: "image/jpeg" })
  }
  photo.addEventListener("click", () => pick.click())
  pick.addEventListener("change", async () => {
    for (const file of [...pick.files]) { try { await pasteImage(await usable(file)) } catch { say("Could not read that image", 4000) } }
    pick.value = ""
  })

  let host = window; try { if (parent.document) host = parent } catch {}
  const Recognition = () => host.SpeechRecognition ?? host.webkitSpeechRecognition
  const errors = { "not-allowed": "The browser blocks the microphone", "service-not-allowed": "Speech is turned off on this device",
    network: "Speech needs a connection", "audio-capture": "No microphone found" }
  function stop() { const s = on; if (!s) return; s.wanted = false; s.r.stop() }
  function start() {
    const R = Recognition()
    if (!R) return say("Speech needs Chrome or Safari", 4000)
    const s = on = { r: new R(), wanted: true, text: "", last: "", error: "" }
    Object.assign(s.r, { lang: "en-US", continuous: true, interimResults: true })
    s.r.onresult = (e) => {
      let live = ""
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript.trim()
        if (!e.results[i].isFinal) { live += " " + t; continue }
        const fresh = s.last && t.toLowerCase().startsWith(s.last.toLowerCase()) ? t.slice(s.last.length).trim() : t   // Android repeats
        s.last = t
        if (fresh) s.text += (s.text ? " " : "") + fresh
      }
      say((s.text + live).trim() || "Listening… tap the mic to finish")
    }
    s.r.onerror = (e) => { if (errors[e.error]) { s.error = errors[e.error]; s.wanted = false } }
    s.r.onend = () => {
      if (s.wanted) { try { s.last = ""; return s.r.start() } catch {} }
      on = null; mic.setAttribute("aria-pressed", "false")
      if (s.text) pasteText(s.text + " ").then(() => { if (s.send) send() })
      say(s.error, s.error ? 4000 : 0)
    }
    try { s.r.start() } catch { on = null; return say("Speech could not start", 4000) }
    mic.setAttribute("aria-pressed", "true"); say(hint)
    return s
  }
  mic.addEventListener("click", () => on ? stop() : start())

  // Hold Space in the message box to talk, let go to send. A Space held less than HOLD is a plain space (typed then,
  // on release); a longer one starts listening (before the key repeats, ~500 ms). Leaving the page while holding
  // stops without sending.
  const HOLD = 350
  let hint = "Listening… tap the mic to finish"
  function send() {
    setTimeout(() => {
      const b = [...f.contentDocument.querySelectorAll('button,[role="button"]')].find((e) => name(e) === "Send")
      if (b && !b.disabled && b.getAttribute("aria-disabled") !== "true") b.click()
    }, 80)
  }
  function holdSpace() {
    const w = f.contentWindow
    if (!w || w.__towerSpace) return
    let timer = 0, held = null, down = false
    const plain = (e) => e.code === "Space" && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && !e.isComposing
    w.addEventListener("keydown", (e) => {
      if (!plain(e)) return
      if (down || held) return void e.preventDefault()   // the key repeating while held
      if (on || !isBox(e.target) || !Recognition()) return
      e.preventDefault(); down = true
      timer = setTimeout(() => { hint = "Listening… let go of Space to send"; held = start(); hint = "Listening… tap the mic to finish" }, HOLD)
    }, true)
    const release = (sending) => {
      clearTimeout(timer)
      const s = held; held = null
      if (!down) return
      down = false
      if (!s) return sending && w.document.execCommand("insertText", false, " ")   // a short tap: the space it meant
      if (on === s) { s.send = sending; stop() }
    }
    w.addEventListener("keyup", (e) => { if (e.code === "Space" && (down || held)) { e.preventDefault(); release(true) } }, true)
    w.addEventListener("blur", () => release(false))
    w.__towerSpace = true
  }

  // Hold Send to talk (a phone has no Space to hold, and the mic button is small): a press on Send longer than PRESS
  // starts listening, letting go sends; let go away from Send (more than SLIDE px) and the words are pasted unsent. A
  // short tap sends as before. OpenCode draws its buttons itself and may keep or cancel touches on them, so the press
  // lands on a button of our own laid over Send (`#hold`, touch-action none: no scroll, menu or cancel takes it over);
  // a short tap clicks OpenCode's Send through its accessible element, as the hold-Space send does.
  // Safari starts speech only from a tap: there it starts at the release, and the next tap on Send sends.
  const PRESS = 450, SLIDE = 48
  const hold = Object.assign(document.createElement("div"), { id: "hold", hidden: true })
  hold.setAttribute("aria-hidden", "true")
  hold.style.cssText = "position:fixed;z-index:5;touch-action:none;user-select:none;-webkit-user-select:none;" +
    "-webkit-touch-callout:none;-webkit-tap-highlight-color:transparent;background:transparent"
  document.body.append(hold)
  const sendButton = () => [...(f.contentDocument?.querySelectorAll('button,[role="button"]') ?? [])]
    .find((e) => name(e) === "Send" && e.getBoundingClientRect().width > 0)
  function clickSend() {
    const b = sendButton()
    if (b && !b.disabled && b.getAttribute("aria-disabled") !== "true") b.click()
  }
  // Lies over Send while Send shows (not Stop: that one stays OpenCode's) and nothing covers it; follows it every frame
  // (and from the 300 ms loop, as a background tab gets no frames)
  let holdShown = false
  function placeHold() {
    const b = holdShown || latched || press ? sendButton() : null
    const r = b?.getBoundingClientRect(), frame = f.getBoundingClientRect()
    if (!r) { if (!press) hold.hidden = true }
    else {
      Object.assign(hold.style, { left: `${frame.left + r.left}px`, top: `${frame.top + r.top}px`, width: `${r.width}px`, height: `${r.height}px` })
      hold.hidden = false
    }
  }
  const followSend = () => { placeHold(); requestAnimationFrame(followSend) }
  let timer = 0, press = null, latched = null
  const listen = (text) => { hint = text; const s = start(); hint = "Listening… tap the mic to finish"; return s }
  const finish = (s, sending) => { if (s && on === s) { s.send = sending; stop() } }
  const latch = (s) => { latched = s; if (s) say("Listening… tap Send to send, the mic to keep it unsent") }
  hold.addEventListener("pointerdown", (e) => {
    e.preventDefault()   // keeps the message box focused (and the keyboard up)
    if (!e.isPrimary || e.button > 0) return
    try { hold.setPointerCapture(e.pointerId) } catch {}
    clearTimeout(timer)
    if (press?.s && on === press.s) latched = press.s   // a press whose release never came
    press = null
    if (latched) { const s = latched; latched = null; return finish(s, true) }   // the tap that ends a latched recording
    const r = hold.getBoundingClientRect()
    press = { id: e.pointerId, r, live: false, s: null }
    if (on || !Recognition()) return
    timer = setTimeout(() => {
      if (!press) return
      press.live = true
      navigator.vibrate?.(30)
      press.s = listen("Listening… let go to send, slide away to keep it unsent")
    }, PRESS)
  })
  const inside = (r, x, y, pad) => x >= r.left - pad && x <= r.right + pad && y >= r.top - pad && y <= r.bottom + pad
  hold.addEventListener("pointerup", (e) => {
    const p = press
    if (!p || e.pointerId !== p.id) return
    clearTimeout(timer); press = null
    if (!p.live) return inside(p.r, e.clientX, e.clientY, SLIDE) && clickSend()   // a short tap: OpenCode's Send
    if (!p.s) return latch(listen("Listening…"))   // speech would not start without a tap: this release is one
    finish(p.s, inside(p.r, e.clientX, e.clientY, SLIDE))
  })
  hold.addEventListener("pointercancel", (e) => {
    const p = press
    if (!p || e.pointerId !== p.id) return
    clearTimeout(timer); press = null
    if (p.s && on === p.s) latch(p.s)
  })
  hold.addEventListener("contextmenu", (e) => e.preventDefault())
  // A stop from elsewhere (the mic button, an error) ends the latch too
  setInterval(() => { if (latched && on !== latched) latched = null }, 500)
  requestAnimationFrame(followSend)

  // The keyboard belongs to OpenCode's page. The Tower listens for its Ctrl+Alt shortcuts on this window (web-tabs.js).
  addEventListener("focus", () => f.contentWindow.focus())
  f.addEventListener("load", () => {
    f.contentWindow.focus()
    f.contentWindow.addEventListener("keydown", (e) => {
      if (!e.ctrlKey || !e.altKey) return
      const copy = new KeyboardEvent("keydown", { key: e.key, code: e.code, ctrlKey: true, altKey: true, bubbles: true, cancelable: true })
      if (!window.dispatchEvent(copy)) e.preventDefault()
    }, true)
  })
})()
// Hover cards for issue and PR refs in the chat (browser/hover-refs.js, from the window bar: Caddy's @toolbar). Added
// here, not in the wrapper's HTML: this file is read at every request, so pages started before an update get it too.
{ const s = document.createElement("script"); s.src = "/hover-refs.js"; s.dataset.mode = "opencode"; document.head.append(s) }
