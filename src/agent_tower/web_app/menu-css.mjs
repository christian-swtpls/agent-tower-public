// The tower's dialog styles (tab menu, New tab) out of browser/window-bar.css: only the rules for .phone-tab-menu and its
// parts, so the rest of that file (the tab strip, the terminal) does not restyle this page.
import { readFileSync } from "node:fs"
// Top-level rules (and @media blocks' rules) whose selector mentions .phone-tab-menu.
export function menuCss(css) {
  css = css.replace(/\/\*[\s\S]*?\*\//g, "")
  const out = []
  let i = 0
  function block(text, wrap) {
    let j = 0, acc = []
    while (j < text.length) {
      const open = text.indexOf("{", j); if (open < 0) break
      const head = text.slice(j, open).trim()
      let depth = 1, k = open + 1
      while (k < text.length && depth) { if (text[k] === "{") depth++; else if (text[k] === "}") depth--; k++ }
      const body = text.slice(open + 1, k - 1)
      if (head.startsWith("@media") || head.startsWith("@supports")) { const inner = block(body, true); if (inner.length) acc.push(`${head} {\n${inner.join("\n")}\n}`) }
      else if (head.startsWith("@keyframes")) acc.push(`${head} {${body}}`)
      else if (/\.phone-tab-(menu|voice|mic|group-\d|colors|resume|agents|models|new|esc|cancel|chrome|closing|danger|options|model)|\.phone-load/.test(head)) acc.push(`${head} {${body}}`)
      j = k
    }
    return acc
  }
  return block(css).join("\n")
}
if (process.argv[2]) console.log(menuCss(readFileSync(process.argv[2], "utf8")))
