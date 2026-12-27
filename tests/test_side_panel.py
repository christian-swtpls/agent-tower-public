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
  addEventListener(name, fn, capture) { const l = ((this.on ??= {})[name] ??= []); capture ? l.unshift(fn) : l.push(fn) }
  click() { let go = true; for (const fn of this.on?.click ?? []) if (go) fn({ stopImmediatePropagation() { go = false } }) }
  append(...c) { this.children.push(...c) }
  replaceChildren(...c) { this.children = c }
  contains() { return false }
  focus() { focused = this.name }
  getBoundingClientRect() { return this.box ?? { left: 0, top: 0, width: 0, height: 0 } }
}
let focused = null
const terminal = new El('div')
let refits = 0   // how often the terminal's height changed for the pill row
terminal.getBoundingClientRect = () => { const up = parseInt(terminal.style.marginTop) || 0
  return { left: 0, top: 62 + up, width: Number(process.argv[3] || 1200) - (parseInt(terminal.style.width?.split('- ')[1]) || 0), height: 782 - up, bottom: 844 } }
// A web tab's page: in the terminal's place while `web` is true, which then has no size.
let web = false
const view = new El('section'), frame = new El('iframe')
frame.name = 'page'
view.querySelector = () => frame
const box = terminal.getBoundingClientRect
terminal.getBoundingClientRect = () => web ? { left: 0, top: 0, width: 0, height: 0 } : box()
view.getBoundingClientRect = () => { const up = parseInt(view.style.marginTop) || 0
  return { left: 0, top: 62 + up, width: Number(process.argv[3] || 1200) - (parseInt(view.style.width?.split('- ')[1]) || 0), height: 782 - up, bottom: 844 } }
const listeners = {}
const body = []
global.window = { addEventListener() {}, matchMedia: () => ({ matches: false }), requestAnimationFrame() { refits++ }, dispatchEvent() {}, term: { focus() { focused = 'terminal' } } }
global.Event = class {}
global.DOMRect = class { constructor(left, top, width, height) { Object.assign(this, { left, top, width, height, bottom: top + height }) } }
global.ResizeObserver = class { observe() {} }
const store = {}
global.sessionStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v } }
global.document = {
  activeElement: null,
  getElementById: id => id === 'terminal-container' ? terminal : null,
  createElement: tag => new El(tag),
  querySelector: sel => sel === '.web-view' ? view : null,
  body: { append(...c) { body.push(...c) }, classList: { contains: name => name === 'web-mode' && web } },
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
  panels[name].chip.addEventListener('click', () => window.sidePanel.open(name))
}
const row = () => body.find(el => el.className === 'side-row')
const ringed = () => Object.values(panels).filter(p => p.chip.attrs['aria-pressed'] === 'true').map(p => p.name).join(',') || 'none'
const layout = () => `${row().hidden ? 'no row' : `row ${row().style.top}`}, panel ${panels.score.panel.style.top} ${panels.score.panel.style.height}`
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


PHONE = "windows = [{ id: 'A' }]; offer.score = { A: 'Score 4' }; offer.questions = { A: '2 questions' }; select('A');"


def test_on_a_phone_the_pills_stay_above_the_open_panel_and_the_terminal_does_not_refit():
    assert run(PHONE + """
        const before = refits
        panels.score.chip.click(); log.push(layout()); say('open'); log.push(ringed()); log.push(refits - before)
    """, width=390) == ["row 62px, panel 106px 738px", "open: score", "score", 0]


def test_on_a_phone_a_pill_changes_the_panel_and_the_ringed_one_goes_back_to_the_terminal():
    assert run(PHONE + """
        panels.score.chip.click(); panels.questions.chip.click(); say('questions pill'); log.push(ringed())
        panels.questions.chip.click(); say('again'); log.push(ringed())
        panels.score.chip.click(); panels.questions.chip.click(); window.sidePanel.close('questions'); say('closed with x')
        panels.score.acts = () => true; panels.score.chip.click(); panels.score.chip.click(); say('a pill that acts')
    """, width=390) == ["questions pill: questions", "questions", "again: none", "none", "closed with x: none", "a pill that acts: score"]


def test_on_a_phone_the_needs_you_pill_uncovers_the_terminal():
    assert run("""
        windows = [{ id: 'A', needs_input: true, line: 'Allow?' }]; offer.score = { A: 'Score 4' }
        panels.score.tone = () => 'score'; select('A')
        panels.score.chip.click(); say('open')
        const needs = row().children[0]; log.push(needs.textContent); needs.click(); say('tapped'); log.push(focused)
    """, width=390) == ["open: score", "Allow?", "tapped: none", "terminal"]


def test_on_a_phone_the_keyboard_takes_the_pill_rows_room_without_a_refit():
    assert run(PHONE + """
        panels.score.chip.click()
        const before = refits
        for (const height of [508, 450, 404, 844]) {
          window.visualViewport = { scale: 1, offsetTop: 0, height, addEventListener() {} }
          window.sidePanel.place(); log.push(layout())
        }
        log.push(refits - before)
    """, width=390) == ["row 62px, panel 106px 402px", "no row, panel 62px 388px", "no row, panel 0px 404px",
                        "row 62px, panel 106px 738px", 0]


def test_beside_the_terminal_a_pill_still_only_opens_its_panel():
    assert run(PHONE + """
        panels.score.chip.click(); panels.score.chip.click(); say('twice'); log.push(ringed()); log.push(row().style.width)
    """) == ["twice: score", "score", "720px"]


def test_a_web_tabs_page_has_the_pills_and_panels_too_and_the_terminal_gets_its_room_back():
    out = run(TWO_TABS + """
        const room = el => `${el.style.marginTop || 0} ${el.style.width || 'full'}`
        window.sidePanel.open('score'); log.push(`terminal ${room(terminal)}`)
        web = true; select('B'); log.push(`${layout().split(',')[0]}; page ${room(view)}; terminal ${room(terminal)}`)
        window.sidePanel.open('score'); say('on the page'); log.push(`page ${room(view)}`)
        panels.score.panel.contains = () => true; window.sidePanel.close('score'); log.push(`keyboard: ${focused}`)
        web = false; select('A'); log.push(`terminal ${room(terminal)}; page ${room(view)}`)
    """)
    assert out == ["terminal 44px calc(100% - 480px)", "row 62px; page 44px full; terminal 0 full", "on the page: score",
                   "page 44px calc(100% - 480px)", "keyboard: page", "terminal 44px calc(100% - 480px); page 0 full"]


def test_a_new_item_never_covers_a_phones_page_while_it_has_the_keyboard():
    assert run(TWO_TABS + """
        web = true; document.activeElement = { matches: sel => sel.includes('.web-view iframe') }
        offer.questions = { B: '1 question' }; items.questions = { B: ['q1'] }; select('B'); say('question came')
        log.push(layout().split(',')[0])
    """, width=390) == ["question came: none", "row 62px"]


# An OpenCode tab showing its page, with the Tower's plugin trusted on that page (opencode2_page.js sets the key).
DOCK_PAGE = """
    let now = 1e6; Date.now = () => now
    const trust = {}
    global.location = { origin: 'https://tower' }
    global.localStorage = { getItem: k => trust[k] ?? null }
    trust['rune.plugin_trust:srv:https://tower/apps/4100/agent-tower-dock'] = 'abc'
    windows = [{ id: 'A' }, { id: 'B', web: '/apps/4100/?token=t&session=ses_b' }]
    offer.score = { A: 'Score 4', B: 'Score 9' }
    select('A')
"""


def test_a_loading_opencode_page_leaves_the_panels_to_its_dock_before_the_tower_says_so():
    assert run(DOCK_PAGE + """
        web = true; offer.questions = { B: '1 question' }; items.questions = { B: ['q1'] }; select('B')
        say('page loading'); log.push(row().hidden ? 'no pills' : 'pills')
        now += 10000; offer.score = { A: 'Score 4' }; offer.questions = {}; items.questions = {}
        windows = windows.map(w => w.id === 'B' ? { ...w, dock: true } : w); select('B'); say('dock asked')
        now += 60000; select('B'); say('a minute on, dock still there'); log.push(row().hidden ? 'no pills' : 'pills')
    """) == ["page loading: none", "no pills", "dock asked: none", "a minute on, dock still there: none", "no pills"]


def test_a_dock_that_never_comes_gives_the_pills_back_after_the_grace():
    assert run(DOCK_PAGE + """
        web = true; select('B'); log.push(row().hidden ? 'no pills' : 'pills')
        now += 31000; select('B'); log.push(row().hidden ? 'no pills' : 'pills')
        window.sidePanel.open('score'); say('pill clicked')
    """) == ["no pills", "pills", "pill clicked: score"]


def test_without_the_trusted_plugin_or_on_the_terminal_the_pills_show_at_once():
    assert run(DOCK_PAGE + """
        delete trust['rune.plugin_trust:srv:https://tower/apps/4100/agent-tower-dock']
        web = true; select('B'); log.push(row().hidden ? 'no pills' : 'pills')
        trust['rune.plugin_trust:srv:https://tower/apps/4100/agent-tower-dock'] = 'abc'
        web = false; select('B'); log.push(row().hidden ? 'no pills' : 'pills')
    """) == ["pills", "pills"]


def test_coming_back_to_the_page_gives_its_dock_time_again():
    assert run(DOCK_PAGE + """
        web = true; select('B'); now += 31000; select('B'); log.push(row().hidden ? 'no pills' : 'pills')
        web = false; select('A'); web = true; select('B'); log.push(row().hidden ? 'no pills' : 'pills')
    """) == ["pills", "no pills"]
