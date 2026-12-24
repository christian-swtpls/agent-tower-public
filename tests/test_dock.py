"""The Tower's panels in OpenCode 2's dock: what `agent-tower dock` gives the page (dock.py), the RPC that runs it
(opencode2_plugin.js), and the GUI plugin that draws it (opencode2_gui/init.js) against a stand-in for OpenCode's host."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import dock, drafts, opencode2, plan, questions, store

NODE = shutil.which("node")
SRC = Path(__file__).parent.parent / "src" / "agent_tower"
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
ASK = [{"title": "Deploy window", "question": "When?", "options": [{"label": "Tonight", "recommended": True}, "Later"]},
       {"title": "Notes", "question": "Anything else?"}]
DRAFT = {"title": "Reply to Jason", "to": "DM Jason", "text": "ship it"}


@pytest.fixture
def spawned():
    calls = []
    return calls, lambda *args: calls.append(args)


def test_state_has_the_sessions_questions_drafts_and_plan(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    empty = dock.state(conn, "s1")
    assert empty["questions"] is None and empty["drafts"] == [] and empty["plan"] is None
    set_id = questions.ask(conn, "s1", ASK)["id"]
    drafts.add(conn, "s1", [DRAFT])
    plan.set_plan(conn, "s1", [{"step": "Build it", "status": "now"}, {"step": "Ship it", "status": "todo"}], "test")
    s = dock.state(conn, "s1")
    assert s["questions"]["id"] == set_id and s["questions"]["state"] == "open" and len(s["questions"]["questions"]) == 2
    assert [d["title"] for d in s["drafts"]] == ["Reply to Jason"]
    assert [x["title"] for x in s["plan"]["steps"]] == ["Build it", "Ship it"] and s["plan"]["total"] == 2
    assert s["version"] != empty["version"] and dock.state(conn, "s1")["version"] == s["version"]
    assert dock.state(conn, "s2")["questions"] is None   # another session sees none of it


def test_actions_reach_the_tower_for_this_sessions_items_only(conn, spawned):
    calls, spawn = spawned
    set_id = questions.ask(conn, "s1", ASK)["id"]
    draft = drafts.add(conn, "s1", [DRAFT])["ids"][0]
    assert dock.act(conn, "s2", {"panel": "questions", "action": "dismiss", "id": set_id})["gone"]
    assert dock.act(conn, "s2", {"panel": "drafts", "action": "done", "id": draft})["gone"]
    assert not dock.act(conn, "s1", {"panel": "questions", "action": "dismiss", "id": "1"})["ok"]
    assert not dock.act(conn, "s1", {"panel": "elsewhere", "action": "dismiss", "id": set_id})["ok"]
    assert not dock.act(conn, "s1", None)["ok"]
    answers = [{"picked": [0]}, {"text": "all good"}]
    assert dock.act(conn, "s1", {"panel": "questions", "action": "send", "id": set_id, "answers": answers},
                    spawn=spawn)["ok"]
    assert questions.load(conn, set_id)["state"] == "answered" and calls
    assert dock.act(conn, "s1", {"panel": "drafts", "action": "done", "id": draft})["ok"]
    assert dock.state(conn, "s1")["drafts"] == []


def test_the_config_names_the_dock_plugin_once_at_this_installs_path(tmp_path):
    opencode2.prepare()
    path = tmp_path / "two/config/opencode.jsonc"
    assert json.loads(path.read_text())["plugins"] == [str(opencode2.GUI)]
    config = json.loads(path.read_text())
    config["plugins"] = ["/old/checkout/agent_tower/opencode2_gui", "/mine/plugin"]
    path.write_text(json.dumps(config))
    opencode2.prepare()
    assert json.loads(path.read_text())["plugins"] == ["/mine/plugin", str(opencode2.GUI)]
    assert (opencode2.GUI / "plugin.toml").exists() and 'capabilities = ["server-rpc"]' in (
        opencode2.GUI / "plugin.toml").read_text()


RPC = """
import { DOCK_RPC, dockHandlers } from %(plugin)s
const ran = []
const h = dockHandlers(async (args, payload) => { ran.push([args, payload]); return args[1] === "state" ? '{"ok":true}' : "not json" })
const out = {
  methods: Object.keys(DOCK_RPC.methods),
  patterns: JSON.stringify(DOCK_RPC).includes("pattern"),
  state: await h.state({ session: "ses_abc" }),
  act: await h.act({ session: "ses_abc", action: { panel: "drafts" } }),
  bad: await h.state({ session: "ses_1; rm -rf /" }),
  ran,
}
console.log(JSON.stringify(out))
"""


@needs_node
def test_the_rpc_runs_the_tower_for_a_session_id_only():
    js = RPC % {"plugin": json.dumps((SRC / "opencode2_plugin.js").as_uri())}
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["methods"] == ["state", "act"] and not out["patterns"]   # OpenCode refuses `pattern` in RPC schemas
    assert out["state"] == {"ok": True} and out["act"]["ok"] is False and out["bad"]["ok"] is False
    assert out["ran"] == [[["dock", "state", "ses_abc"], {}], [["dock", "act", "ses_abc"], {"panel": "drafts"}]]


# The GUI plugin against a stand-in host: ui.* nodes are plain objects, the RPC answers from `answers`.
GUI = r"""
const Module = require("module")
const nodes = (kind) => (...args) => ({ kind, args })
const ui = new Proxy({}, { get: (_, k) => nodes(k) })
const panels = {}, pills = {}, rpc = [], opened = []
const answers = { state: %(state)s, act: { ok: true, text: "Done." } }
const signal = () => { let v = 0; const cbs = []; return { Fire: () => { v++; cbs.forEach((f) => f()) }, Version: () => v, Connect: (f) => cbs.push(f) } }
const editor = (t) => { const s = signal(); return { Text: () => t, SetText: (x) => { t = x; s.Fire() }, Version: s.Version, Changed: s } }
const ctx = {
  GetService: (n) => n === "Server"
    ? { RpcAsync: async (id, method, input) => { rpc.push([id, method, input]); return { ok: true, json: { output: answers[method] } } } }
    : { OpenPanel: (id) => opened.push(id) },
  CreateSignal: signal, CreateEditor: editor,
  AddPanel: (spec) => { panels[spec.id] = spec }, AddComposerPill: (spec) => { pills[spec.id] = spec },
}
const tasks = []
globalThis.task = { spawn: (f, ...a) => { const p = f(...a); if (a.length) tasks.push(p) }, wait: () => new Promise(() => {}) }
const real = Module._load
Module._load = (name, ...rest) => name === "@opencode/ui" ? ui
  : name === "@opencode/plugin" ? { defineWindow: (f) => f } : real(name, ...rest)
const setup = require(%(init)s)
setup(ctx)
const view = { Memo: (_, __, f) => f() }
const props = { sessionId: "ses_abc", width: 400 }
const text = (n) => JSON.stringify(n)
;(async () => {
  for (const id in pills) pills[id].show(props)   // the first look asks the Tower
  await Promise.all(tasks)
  const out = {
    panels: Object.fromEntries(Object.entries(panels).map(([id, p]) => [id, { mobile: p.mobile, body: text(p.render(view, props)) }])),
    pills: Object.fromEntries(Object.entries(pills).map(([id, p]) => [id, p.show(props)])),
    rpc,
  }
  pills.questions.run()
  out.opened = opened
  console.log(JSON.stringify(out))
})()
"""


@needs_node
def test_the_gui_plugin_draws_the_panels_and_pills_from_the_towers_state(conn):
    questions.ask(conn, "ses_abc", ASK)
    drafts.add(conn, "ses_abc", [DRAFT])
    state = dock.state(conn, "ses_abc")
    js = GUI % {"state": json.dumps(state), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert set(out["panels"]) == {"questions", "drafts", "plan"}
    assert all(p["mobile"]["kind"] == "menu" for p in out["panels"].values())   # offered on a phone too
    assert "Deploy window" in out["panels"]["questions"]["body"] and "Tonight" in out["panels"]["questions"]["body"]
    assert "Reply to Jason" in out["panels"]["drafts"]["body"] and "No plan" in out["panels"]["plan"]["body"]
    assert out["pills"]["questions"]["label"] == "2 questions for you" and out["pills"]["drafts"]["label"] == "1 message draft"
    assert out["rpc"][0] == ["agent-tower", "state", {"session": "ses_abc"}] and out["opened"] == ["questions"]
    for icon in ("question", "draft", "plan"):
        assert (SRC / f"opencode2_gui/icons/{icon}.svg").exists()
