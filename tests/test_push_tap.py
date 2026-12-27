"""A tapped push in the browser: browser/sw.js passes the push's panel on to the terminal page (or in the URL it
opens), and window-bar.html switches to the tab and opens its questions panel, also one the user had closed.
Runs the browser code in node with the browser's objects stubbed; skipped where node is not installed."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

BROWSER = Path(__file__).resolve().parents[1] / "browser"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

SW_DRIVER = r"""
const vm = require('vm'), fs = require('fs')
const [file, payload, pageUrl] = process.argv.slice(1)
const handlers = {}, posted = [], opened = [], focused = []
const page = pageUrl && { url: pageUrl, focus: async () => { focused.push(pageUrl) },
  postMessage: (message, ports) => { posted.push(message); ports[0].postMessage(true) } }
const self = {
  addEventListener: (type, fn) => { handlers[type] = fn },
  registration: { showNotification: async (title, options) => { self.shown = { title, ...options } } },
  clients: { matchAll: async () => page ? [page] : [], openWindow: async url => { opened.push(url) } },
}
class MessageChannel {
  constructor() {
    this.port1 = {}
    this.port2 = { postMessage: data => setTimeout(() => this.port1.onmessage({ data })) }
  }
}
const waits = []
const event = extra => ({ waitUntil: p => waits.push(p), ...extra })
vm.runInNewContext(fs.readFileSync(file, 'utf8'), { self, fetch: async () => ({}), Notification: {}, MessageChannel,
  setTimeout, URL, Promise, Boolean, Array, console })
;(async () => {
  handlers.push(event({ data: { json: () => JSON.parse(payload) } }))
  await Promise.all(waits)
  const data = self.shown.data
  handlers.notificationclick(event({ action: '', notification: { data, close() {}, tag: self.shown.tag } }))
  await Promise.all(waits)
  console.log(JSON.stringify({ posted, opened, focused }))
})()
"""

MESSAGE = {"title": "deploy tab", "body": "2 questions for you · Deploy: When?", "tag": "s1:question",
           "url": "/?arg=main#window=@12&panel=questions", "window": "@12", "session": "main", "id": 3,
           "actions": [], "panel": "questions"}


def run_sw(message, page_url=None):
    args = [NODE, "-e", SW_DRIVER, str(BROWSER / "sw.js"), json.dumps(message)] + ([page_url] if page_url else [])
    return json.loads(subprocess.run(args, capture_output=True, text=True, check=True, timeout=20).stdout)


def test_the_service_worker_tells_the_page_to_open_the_questions_panel():
    out = run_sw(MESSAGE, "https://tower.example/?arg=main")
    assert out["posted"] == [{"type": "tower-open-window", "window": "@12", "session": "main", "panel": "questions"}]
    assert out["focused"] and not out["opened"]


def test_without_a_page_the_new_one_gets_the_panel_in_its_address():
    assert run_sw(MESSAGE)["opened"] == ["/?arg=main#window=@12&panel=questions"]


def test_a_push_without_a_panel_asks_for_none():
    plain = {k: v for k, v in MESSAGE.items() if k != "panel"}
    assert run_sw(plain, "https://tower.example/")["posted"][0]["panel"] is None


BAR_DRIVER = r"""
const vm = require('vm'), fs = require('fs')
const [file, hash, haveQuestions] = process.argv.slice(1)
const html = fs.readFileSync(file, 'utf8')
const start = html.indexOf('  const tapped = '), end = html.indexOf('  window.setInterval(openPendingWindow, 300)')
if (start < 0 || end < 0) throw new Error('the tap handling moved: update tests/test_push_tap.py')
const calls = [], opened = []
const windows = [{ id: '@3', active: true }, { id: '@12', active: false }]
const ctx = {
  location: { hash, pathname: '/', search: '?arg=main' }, history: { replaceState: () => {} },
  windows, switching: false, perform: (id, action) => { calls.push([id, action]); windows.forEach(w => { w.active = w.id === id }) },
  window: { questionsPanel: { open: target => opened.push(target.id) } }, URLSearchParams, Date, tabTrace: () => {},
}
const known = haveQuestions === '1'
if (known) windows[1].questions = { id: 7, count: 2 }
vm.createContext(ctx)
vm.runInContext(html.slice(start, end) + `
openPendingWindow()   // switches to the tab
openPendingWindow()   // opens the panel, once the tab's questions are known
`, ctx)
if (!known) {         // they come with a later poll
  windows[1].questions = { id: 7, count: 2 }
  vm.runInContext('openPendingWindow()', ctx)
}
console.log(JSON.stringify({ calls, opened }))
"""


def bar(hash, questions_known="1"):
    args = [NODE, "-e", BAR_DRIVER, str(BROWSER / "window-bar.html"), hash, questions_known]
    return json.loads(subprocess.run(args, capture_output=True, text=True, check=True, timeout=20).stdout)


@pytest.mark.parametrize("known", ["1", "0"])
def test_the_bar_switches_to_the_tab_and_opens_its_questions(known):
    assert bar("#window=@12&panel=questions", known) == {"calls": [["@12", "select"]], "opened": ["@12"]}


def test_the_bar_only_switches_for_a_plain_tap():
    assert bar("#window=@12") == {"calls": [["@12", "select"]], "opened": []}
