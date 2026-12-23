"""Which side panel is open, per tab (browser/side-panel.js), run in node with a small stand-in for the DOM."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
SIDE_PANEL = Path(__file__).parent.parent / "browser" / "side-panel.js"

# Just enough of a page for side-panel.js: elements with style, attributes and a box; a terminal 1200 px wide.
HARNESS = r"""
const fs = require('fs')
class El {
  constructor(tag) { this.tag = tag; this.style = {}; this.dataset = {}; this.attrs = {}; this.children = []; this.hidden = false; this.textContent = ''
    this.classList = { add() {}, toggle() {} } }
  setAttribute(k, v) { this.attrs[k] = v }
  addEventListener() {}
  append(...c) { this.children.push(...c) }
  replaceChildren(...c) { this.children = c }
  contains() { return false }
  focus() { focused = this.name }
  getBoundingClientRect() { return this.box ?? { left: 0, top: 0, width: 0, height: 0 } }
}
let focused = null
const terminal = new El('div')
terminal.box = { left: 0, top: 0, width: Number(process.argv[3] || 1200), height: 800 }
const listeners = {}
global.window = { addEventListener() {}, matchMedia: () => ({ matches: false }), requestAnimationFrame() {}, dispatchEvent() {}, term: { focus() { focused = 'terminal' } } }
global.Event = class {}
global.DOMRect = class { constructor(left, top, width, height) { Object.assign(this, { left, top, width, height }) } }
global.ResizeObserver = class { observe() {} }
const store = {}
global.sessionStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v } }
global.document = {
  activeElement: null,
  getElementById: id => id === 'terminal-container' ? terminal : null,
  createElement: tag => new El(tag),
  body: { append() {} },
  addEventListener: (name, fn) => { (listeners[name] ??= []).push(fn) },
}
const load = () => eval(fs.readFileSync(process.argv[1], 'utf8'))
load()

// Panels as the real ones are, reduced to what side-panel.js asks of them. `offer` and `items` are per tab id.
const offer = {}, items = {}
const panels = {}
for (const name of ['questions', 'drafts', 'score']) {
  const panel = new El('section'); panel.name = name
  panels[name] = { name, panel, chip: new El('button'), updates: [],
    chipText: t => offer[name]?.[t.id] ?? '', items: t => items[name]?.[t.id] ?? [],
    update(t, open) { if (open) this.updates.push(t.id) }, covers() {} }
  window.sidePanel.add(panels[name])
}
let windows = []
const select = id => { windows = windows.map(w => ({ ...w, active: w.id === id })); for (const fn of listeners['phone-tabs:windows']) fn({ detail: windows }) }
const shown = () => Object.values(panels).filter(p => !p.panel.hidden).map(p => p.name).join(',') || 'none'
const log = []
const say = what => log.push(`${what}: ${shown()}`)
eval(process.argv[2])
console.log(JSON.stringify(log))
"""


def run(steps, width=1200):
    r = subprocess.run([NODE, "-e", HARNESS, str(SIDE_PANEL), steps, str(width)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

TWO_TABS = "windows = [{ id: 'A' }, { id: 'B' }]; offer.score = { A: 'Score 4', B: 'Score 9' }; select('A');"


def test_a_panel_opened_in_a_tab_is_open_again_when_coming_back():
    assert run(TWO_TABS + """
        say('nothing asked'); window.sidePanel.open('score'); say('opened on A')
        select('B'); say('on B'); select('A'); say('back on A')
    """) == ["nothing asked: none", "opened on A: score", "on B: none", "back on A: score"]


def test_each_tab_keeps_its_own_and_a_closed_one_stays_closed():
    assert run(TWO_TABS + """
        window.sidePanel.open('score'); select('B'); window.sidePanel.open('score'); window.sidePanel.close('score'); say('closed on B')
        select('A'); say('A'); select('B'); say('B again')
    """) == ["closed on B: none", "A: score", "B again: none"]


def test_every_switch_tells_the_open_panel_which_tab_it_draws():
    assert run(TWO_TABS + """
        window.sidePanel.open('score'); select('B'); window.sidePanel.open('score'); select('A')
        log.push(panels.score.updates.join(''))
    """) == ["ABA"]   # never the last tab's: A, then B's own, then A's again


def test_a_new_item_opens_its_panel_and_closing_it_brings_back_the_one_under_it():
    assert run(TWO_TABS + """
        window.sidePanel.open('score')
        offer.questions = { A: '2 questions' }; items.questions = { A: ['q1:2'] }; select('A'); say('questions came')
        select('B'); select('A'); say('back on A')
        window.sidePanel.close('questions'); say('closed them')
        select('A'); say('next poll, same questions')
        items.questions = { A: ['q1:3'] }; offer.questions = { A: '3 questions' }; select('A'); say('one more question')
        offer.questions = {}; items.questions = {}; select('A'); say('answered elsewhere')
    """) == ["questions came: questions", "back on A: questions", "closed them: score", "next poll, same questions: score",
             "one more question: questions", "answered elsewhere: score"]


def test_a_new_item_never_covers_a_narrow_terminal_someone_types_in():
    assert run("""
        windows = [{ id: 'A' }]; select('A')
        document.activeElement = { matches: () => true }
        offer.drafts = { A: '1 draft' }; items.drafts = { A: ['d1'] }; select('A'); say('typing')
        document.activeElement = null; select('A'); say('stopped typing')
        window.sidePanel.open('drafts'); say('pill clicked')
    """, width=500) == ["typing: none", "stopped typing: none", "pill clicked: drafts"]


def test_a_panel_asked_for_from_another_tabs_menu_opens_there_with_the_keyboard():
    assert run(TWO_TABS + """
        window.sidePanel.open('score', 'B'); say('still on A'); log.push(String(focused))
        select('B'); say('on B'); log.push(String(focused))
    """) == ["still on A: none", "null", "on B: score", "score"]


def test_a_reload_keeps_what_was_open():
    assert run(TWO_TABS + """
        window.sidePanel.open('score'); select('B')
        for (const p of Object.values(panels)) p.panel.hidden = true
        listeners['phone-tabs:windows'] = []
        load()   // the page again, same sessionStorage
        for (const p of Object.values(panels)) window.sidePanel.add(p)
        select('A'); say('after reload')
    """) == ["after reload: score"]
