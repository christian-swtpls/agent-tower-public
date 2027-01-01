"""web_app/elsewhere.mjs: the web app's cards also pulse for work its own OpenCode server does not see, a turn or
subagent running in a terminal tab's own server (same database) and a Dagu run beside the session. Run in node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "agent_tower" / "web_app" / "elsewhere.mjs"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

DB = "/home/u/.local/share/agent-tower/opencode2/opencode.db"
TAB, OTHER, SUB, NESTED = "ses_tab1", "ses_tab2", "ses_sub1", "ses_sub2"


def node(body):
    script = f"import * as m from {json.dumps(MODULE.as_uri())}\n{body}"
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def fake_proc(tmp_path, pid, argv, env):
    d = tmp_path / str(pid)
    d.mkdir()
    (d / "cmdline").write_text("\0".join(argv) + "\0")
    (d / "environ").write_text("".join(f"{k}={v}\0" for k, v in env.items()))


def test_finds_the_other_servers_on_the_same_database(tmp_path):
    serve = ["/x/opencode", "serve", "--hostname", "127.0.0.1", "--port"]
    fake_proc(tmp_path, 10, serve + ["4001"], {"OPENCODE_DB": DB, "OPENCODE_PASSWORD": "pw1"})
    fake_proc(tmp_path, 11, serve + ["4002"], {"OPENCODE_DB": DB, "OPENCODE_PASSWORD": "self"})    # the web app's own
    fake_proc(tmp_path, 12, serve + ["4003"], {"OPENCODE_DB": "/other.db", "OPENCODE_PASSWORD": "x"})   # another database
    fake_proc(tmp_path, 13, ["/bin/bash", "-c", "sleep 9"], {"OPENCODE_DB": DB})                   # not a server
    fake_proc(tmp_path, 14, serve + ["4004"], {"OPENCODE_DB": DB})                                 # no password
    (tmp_path / "self").mkdir()                                                                    # not a process
    found = node(f"console.log(JSON.stringify(m.servers({{ db: {json.dumps(DB)}, self: 11, proc: {json.dumps(str(tmp_path))} }})))")
    assert found == [{"url": "http://127.0.0.1:4001", "password": "pw1"}]


def test_running_work_goes_to_its_tab_and_a_failing_server_counts_as_none():
    out = node(f"""
const answers = {{ a: {{ data: {{ {TAB}: {{ type: "running" }} }} }}, b: {{ data: {{ {NESTED}: {{ type: "running" }}, ses_stray: {{}} }} }} }}
const get = async (s) => {{ if (s.name === "down") throw new Error("refused"); return answers[s.name] }}
const active = await m.running([{{ name: "a" }}, {{ name: "b" }}, {{ name: "down" }}], get)
const tabs = new Map([[{json.dumps(TAB)}, {{ id: {json.dumps(TAB)} }}], [{json.dumps(OTHER)}, {{ id: {json.dumps(OTHER)} }}]])
const parents = {{ {NESTED}: {json.dumps(SUB)}, {SUB}: {json.dumps(OTHER)} }}
const tabOf = async (id) => {{ while (parents[id]) id = parents[id]; return tabs.get(id) ?? null }}
console.log(JSON.stringify({{ active: [...active].sort(), tabs: Object.fromEntries(await m.byTab(active, tabs, tabOf)) }}))
""")
    assert out["active"] == sorted([TAB, NESTED, "ses_stray"])
    assert out["tabs"] == {TAB: {"busy": True, "subagents": []}, OTHER: {"busy": False, "subagents": [NESTED]}}


def test_only_dagu_runs_that_still_work_count():
    rows = [{"session_key": TAB, "dag": "gates", "state": "running"},
            {"session_key": TAB, "dag": "deploy-extension", "state": "queued"},
            {"session_key": OTHER, "dag": "live-tests", "state": "succeeded"},
            {"session_key": OTHER, "dag": "roll-back", "state": None}]
    out = node(f"console.log(JSON.stringify(Object.fromEntries(m.daguRuns({json.dumps(rows)}))))")
    assert out == {TAB: [{"name": "gates", "state": "running"}, {"name": "deploy-extension", "state": "queued"}]}


def test_a_subagents_dagu_run_counts_for_its_session():
    rows = [{"session_key": f"{TAB}/{SUB}", "dag": "deploy-web", "state": "running"}]
    out = node(f"console.log(JSON.stringify(Object.fromEntries(m.daguRuns({json.dumps(rows)}))))")
    assert out == {TAB: [{"name": "deploy-web", "state": "running"}]}


NOW = 1_798_829_000_000


def test_a_turn_whose_history_ended_long_ago_does_not_pulse():
    history = {
        "ses_stuck": {"type": "idle", "time": {"created": NOW - 120_000}},    # ended 2 min ago: stuck in the list
        "ses_fresh": {"type": "idle", "time": {"created": NOW - 10_000}},     # ended just now: its server drops it soon
        "ses_runs": {"type": "user", "time": {"created": NOW - 600_000}},     # a prompt, long turn: runs
        "ses_empty": None,                                                    # no history yet: runs
    }
    out = node(f"""
const history = {json.dumps(history)}
const get = async (id) => {{ if (id === "ses_fails") throw new Error("down"); return {{ data: history[id] ? [history[id]] : [] }} }}
const keep = await m.live(new Set([...Object.keys(history), "ses_fails"]), get, {NOW})
console.log(JSON.stringify([...keep].sort()))
""")
    assert out == sorted(["ses_fresh", "ses_runs", "ses_empty", "ses_fails"])
