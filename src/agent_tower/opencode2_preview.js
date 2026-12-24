// The end of an OpenCode 2 session as a few short lines, for the Tower's session cards (browser/chat-peek.js):
// GET <page>/__tower/preview -> { messages: [{ from: "user" | "agent" | "tools" | "note", text }] }, oldest first.
// `newestFirst` is what OpenCode answers to /api/session/<id>/message?order=desc.

const KEEP = 5, USER = 240, AGENT = 700

// An answer's end is what a card has room for: cut at a line, or else at a word.
function tail(text, n) {
  if (text.length <= n) return text
  const cut = text.slice(-n)
  const at = cut.search(/\n/) >= 0 && cut.search(/\n/) < n / 2 ? cut.search(/\n/) : cut.search(/\s/)
  return "…" + cut.slice(at + 1)
}

export function previewOf(newestFirst) {
  const out = []
  for (const m of [...(newestFirst ?? [])].reverse()) {
    if (m.type === "user" && m.text?.trim()) {
      const text = m.text.trim()
      out.push({ from: "user", text: text.length > USER ? text.slice(0, USER) + "…" : text })
    } else if (m.type === "assistant") {
      for (const part of m.content ?? []) {
        const last = out[out.length - 1]
        if (part.type === "text" && part.text?.trim()) out.push({ from: "agent", text: tail(part.text.trim(), AGENT) })
        else if (part.type === "tool" && last?.from === "tools") last.count++
        else if (part.type === "tool") out.push({ from: "tools", count: 1 })
      }
      if (m.error && m.error.type !== "aborted") out.push({ from: "note", text: String(m.error.message ?? "Failed").slice(0, 160) })
    } else if (m.type === "idle" && m.outcome === "interrupted") out.push({ from: "note", text: "Interrupted" })
  }
  return out.slice(-KEEP).map(({ count, ...m }) => count ? { ...m, text: `Used ${count} tool${count > 1 ? "s" : ""}` } : m)
}
