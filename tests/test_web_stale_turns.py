"""web_app/stale-turns.mjs: a turn OpenCode still lists as running after its history ended is interrupted; a turn
that really runs is left alone. Run in node against a stand-in for OpenCode's API."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "agent_tower" / "web_app" / "stale-turns.mjs"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")

SES = "ses_d2f190efaffe53HVKxElC9VQDL"
NOW = 1_798_829_000_000
MIN = 60_000

# A stand-in for OpenCode: `active` ids run, `history` is each session's newest entry; interrupt drops the id.
SCRIPT = """
import { clearStaleTurns } from %(module)s
const state = %(state)s
const calls = []
const api = async (path, body) => {
  calls.push(body === undefined ? path : [path, body])
  if (state.fail && path.startsWith(state.fail)) throw new Error("boom")
  if (path === "/api/session/active") return { data: Object.fromEntries(state.active.map((id) => [id, { type: "running" }])) }
  let m = path.match(/^\\/api\\/session\\/(\\w+)\\/message\\?limit=1$/)
  if (m) return { data: state.history[m[1]] ? [state.history[m[1]]] : [] }
  m = path.match(/^\\/api\\/session\\/(\\w+)\\/interrupt$/)
  if (m) { if (!state.sticky) state.active = state.active.filter((x) => x !== m[1]); return null }
  throw new Error("unexpected " + path)
}
const logs = [], tried = new Map(), tabs = new Map(Object.entries(state.tabs ?? {})), rounds = []
for (let i = 0; i < (state.rounds ?? 1); i++) {   // one call per 30 s check, sharing `tried` like server.mjs
  const n = calls.length
  rounds.push(await clearStaleTurns({ api, tabs, tried, now: %(now)d + i * 30000, log: (l) => logs.push(l) }))
  if (state.next) { state.active = state.next.active; state.history = state.next.history }   // what the next check sees
}
console.log(JSON.stringify({ found: rounds[0], rounds, calls, logs }))
"""


def run(state):
    script = SCRIPT % {"module": json.dumps(MODULE.as_uri()), "state": json.dumps(state), "now": NOW}
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def idle(ago):
    return {"id": "msg_1", "type": "idle", "outcome": "succeeded", "time": {"created": NOW - ago}}


TAB = {SES: {"status": "idle", "pending": []}}


def interrupts(result):
    return [c[0] for c in result["calls"] if isinstance(c, list)]


@needs_node
def test_a_turn_that_ended_but_is_still_listed_is_interrupted():
    r = run({"active": [SES], "history": {SES: idle(5 * MIN)}, "tabs": {SES: {"status": "idle", "pending": []}}})
    assert r["found"] == [{"id": SES, "ended": NOW - 5 * MIN, "cleared": True}]
    assert interrupts(r) == [f"/api/session/{SES}/interrupt"]
    assert any(f"stale active {SES}" in line and "cleared" in line for line in r["logs"])


@needs_node
def test_a_running_turn_is_left_alone():
    assistant = {"id": "msg_2", "type": "assistant", "time": {"created": NOW - 10 * MIN}}
    user = {"id": "msg_3", "type": "user", "time": {"created": NOW - 10 * MIN}}
    for newest in (assistant, user):   # a turn in progress, or a prompt that starts the next one
        r = run({"active": [SES], "history": {SES: newest}, "tabs": TAB})
        assert r["found"] == [] and interrupts(r) == []


@needs_node
def test_a_turn_that_just_ended_is_given_time():
    r = run({"active": [SES], "history": {SES: idle(20_000)}, "tabs": TAB})
    assert r["found"] == [] and interrupts(r) == []


@needs_node
@pytest.mark.parametrize("tab", [
    {"lastEvent": NOW - 10_000},                                    # events still come in
    {"pending": [{"kind": "question", "id": "frm_1", "text": "?"}]},  # a question waits
    {"subagents": ["ses_child"]},                                   # a subagent still runs
])
def test_a_session_that_still_moves_or_waits_is_left_alone(tab):
    r = run({"active": [SES], "history": {SES: idle(5 * MIN)}, "tabs": {SES: tab}})
    assert r["found"] == [] and interrupts(r) == []
    assert r["calls"] == ["/api/session/active"]   # no history call for a tab that visibly runs or waits


@needs_node
def test_a_session_that_is_not_a_tab_is_left_alone():
    # a subagent or untracked session: no record of its events, so its history alone never gets it interrupted
    r = run({"active": [SES], "history": {SES: idle(5 * MIN)}})
    assert r["found"] == [] and r["calls"] == ["/api/session/active"]


@needs_node
def test_idle_sessions_cost_one_call():
    r = run({"active": [], "history": {SES: idle(5 * MIN)}})
    assert r["found"] == [] and r["calls"] == ["/api/session/active"]


@needs_node
def test_an_interrupt_that_does_not_clear_it_is_reported():
    r = run({"active": [SES], "history": {SES: idle(5 * MIN)}, "tabs": TAB, "sticky": True, "rounds": 3})
    assert r["found"] == [{"id": SES, "ended": NOW - 5 * MIN, "cleared": False}]
    assert r["rounds"][1:] == [[], []]               # tried once: not again every 30 s
    assert len(interrupts(r)) == 1
    assert sum("still listed as running" in line for line in r["logs"]) == 1


@needs_node
def test_a_later_stale_turn_of_the_same_session_is_tried_again():
    # still listed on the same `idle` marker: not again; a newer turn that also ended stale: tried again
    same = run({"active": [SES], "history": {SES: idle(5 * MIN)}, "tabs": TAB, "rounds": 2,
                "next": {"active": [SES], "history": {SES: idle(5 * MIN)}}})
    assert [len(x) for x in same["rounds"]] == [1, 0]
    newer = run({"active": [SES], "history": {SES: idle(5 * MIN)}, "tabs": TAB, "rounds": 2,
                 "next": {"active": [SES], "history": {SES: idle(2 * MIN)}}})
    assert [len(x) for x in newer["rounds"]] == [1, 1]


@needs_node
def test_an_unreachable_server_changes_nothing():
    r = run({"active": [SES], "history": {SES: idle(5 * MIN)}, "tabs": TAB, "fail": "/api/session/active"})
    assert r["found"] == [] and interrupts(r) == []


def test_the_web_app_runs_the_check():
    server = (ROOT / "src" / "agent_tower" / "web_app" / "server.mjs").read_text()
    assert 'from "./stale-turns.mjs"' in server
    assert "clearStaleTurns({ api, tabs: sessions, tried: staleTried, log })" in server
    assert "s.lastEvent = Date.now()" in server
