"""The session cards' chat preview: what the page's server hands out (opencode2_preview.js) and how the card draws it
(browser/chat-peek.js), run in node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")
ROOT = Path(__file__).parent.parent


def node(js, module=True):
    r = subprocess.run([NODE, *(["--input-type=module"] if module else []), "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def preview(newest_first):
    return node(f"import {{ previewOf }} from {json.dumps((ROOT / 'src/agent_tower/opencode2_preview.js').as_uri())}\n"
                f"console.log(JSON.stringify(previewOf({json.dumps(newest_first)})))")


def test_the_end_of_the_chat_oldest_first_with_tools_counted():
    said = lambda *content: {"type": "assistant", "content": list(content)}
    tool = {"type": "tool", "name": "shell"}
    assert preview([
        {"type": "idle", "outcome": "interrupted"},
        said({"type": "text", "text": "Done."}),
        said({"type": "reasoning", "text": "hm"}, tool, tool), said(tool),
        {"type": "user", "text": "do it"}, {"type": "system", "text": "New MCP server"},
    ]) == [{"from": "user", "text": "do it"}, {"from": "tools", "text": "Used 3 tools"}, {"from": "agent", "text": "Done."},
           {"from": "note", "text": "Interrupted"}]
    assert preview([]) == []


def test_a_long_answer_keeps_its_end():
    text = preview([{"type": "assistant", "content": [{"type": "text", "text": "first line\n" + "word " * 400 + "the end"}]}])[0]["text"]
    assert text.startswith("…") and text.endswith("the end") and len(text) <= 701


DRAW = """
class El { constructor(tag) { this.tag = tag; this.kids = [] } append(...k) { this.kids.push(...k) }
  toJSON() { return [this.tag + (this.className ? '.' + this.className : ''), ...this.kids] } }
global.window = global; global.location = new URL('http://tower/')
global.document = { createElement: tag => new El(tag) }
const asked = []
const answers = { '/apps/4001/__tower/preview': [200, 'application/json', { messages: [{ from: 'user', text: '<b>hi</b>' }, { from: 'agent', text: '# Plan\\n- **one** `x` *so* 2 * 3 * 4\\n2. two' }] }],
  '/apps/4002/__tower/preview': [404, 'text/html', null], '/apps/4003/__tower/preview': [200, 'application/json', { messages: [] }] }
global.fetch = async url => { asked.push(url); const [status, type, body] = answers[url.split('?')[0]]
  return { ok: status < 300, status, headers: { get: () => type }, json: async () => body } }
eval(require('fs').readFileSync(%s, 'utf8'))
const tabs = [{ web: '/apps/4001/?token=t&session=s' }, { web: '/apps/4002/' }, { web: '/apps/4003/' }, { web: 'https://elsewhere/apps/4001/' }, {}]
let redraws = 0
;(async () => {
  const before = chatPeek.draw(tabs[0])
  await chatPeek.load(tabs, () => redraws++); await chatPeek.load(tabs, () => redraws++)
  console.log(JSON.stringify({ before, asked, redraws, drawn: tabs.map(t => chatPeek.draw(t)) }))
})()
"""


def test_a_card_draws_the_chat_as_text_and_leaves_other_pages_alone():
    out = node(DRAW % json.dumps(str(ROOT / "browser/chat-peek.js")), module=False)
    assert out["before"] is None
    assert out["asked"] == ["/apps/4001/__tower/preview?token=t&session=s", "/apps/4002/__tower/preview", "/apps/4003/__tower/preview"]
    assert out["redraws"] == 2
    chat, none, new, elsewhere, terminal = out["drawn"]
    assert chat == ["span.chat-peek", ["span.chat-peek-user", ["span.chat-peek-line", "<b>hi</b>"]],
                    ["span.chat-peek-agent", ["span.chat-peek-line", ["b", "Plan"]],
                     ["span.chat-peek-item", ["i", "•"], ["span", ["b", "one"], " ", ["code", "x"], " ", ["em", "so"], " 2 * 3 * 4"]],
                     ["span.chat-peek-item", ["i", "2."], ["span", "two"]]]]
    assert none is None and elsewhere is None and terminal is None
    assert new == ["span.chat-peek", ["span.chat-peek-note", "New chat"]]
