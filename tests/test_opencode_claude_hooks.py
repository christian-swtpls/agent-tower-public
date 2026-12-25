"""opencode_plugin.js: Claude Code's own command hooks (~/.claude/settings.json) run for opencode sessions too.

A tmp home holds a settings.json whose hooks are small Python scripts that log their payload and answer like the real
ones (a context line, a refusal with exit 2, a Stop block once). The plugin runs in node on recorded-shape events, with
the Tower's runner replaced by a recorder; skipped where node is not installed.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "src" / "agent_tower" / "opencode_plugin.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

ROOT, CHILD = "ses_root", "ses_kid"

HOOK = r'''
import json, os, sys
name = sys.argv[1]
p = json.load(sys.stdin)
with open(os.path.join(os.environ["HOOK_LOG_DIR"], "log.jsonl"), "a") as f:
    f.write(json.dumps({"name": name, "payload": p, "project_dir": os.environ.get("CLAUDE_PROJECT_DIR")}) + "\n")
if name == "ctx":
    print(json.dumps({"hookSpecificOutput": {"hookEventName": p["hook_event_name"], "additionalContext": "score 42"}}))
elif name == "guard" and str((p.get("tool_input") or {}).get("title", "")).startswith("Proof"):
    print("hand-made proof page", file=sys.stderr)
    sys.exit(2)
elif name == "stop" and not p.get("stop_hook_active"):
    print(json.dumps({"decision": "block", "reason": "board check: move the card"}))
elif name == "plain":
    print("plain words")
'''

DRIVER = """
import { AgentTower } from %(plugin)s
const { createTower, makeClaudeHooks } = AgentTower.internals
const sent = [], prompts = [], refused = []
const client = { session: { update: async () => {}, promptAsync: async (req) => { prompts.push(req) } } }
const run = async (p) => { sent.push(p.hook_event_name); return "" }
const claude = makeClaudeHooks({ env: %(env)s, home: %(home)s })
const tower = createTower({ run, runSync: () => {}, client, env: {}, claude, directory: %(home)s })
const systems = {}
for (const step of %(steps)s) {
  if (step.sleep) { await new Promise((r) => setTimeout(r, step.sleep)); continue }
  if (step.system) {
    const out = { system: [] }
    await tower["experimental.chat.system.transform"]({ sessionID: step.system }, out)
    systems[step.label] = out.system
    continue
  }
  try {
    if (step.event) await tower.event({ event: step.event })
    else await tower[step.hook](step.input, step.output)
  } catch (e) { refused.push(String(e.message)) }
}
await tower.flush()
await new Promise((r) => setTimeout(r, 500))
await tower.dispose()
console.log(JSON.stringify({ sent, prompts, refused, systems, transcripts: claude ? claude.transcripts : null }))
"""


def ev(type_, **props):
    return {"event": {"type": type_, "properties": props}}


def prompt(sid, text):
    return {"hook": "chat.message", "input": {"sessionID": sid},
            "output": {"message": {"role": "user"}, "parts": [{"type": "text", "text": text}]}}


def before(sid, tool, cid, args):
    return {"hook": "tool.execute.before", "input": {"tool": tool, "sessionID": sid, "callID": cid}, "output": {"args": args}}


def after(sid, tool, cid, args, output):
    return {"hook": "tool.execute.after", "input": {"tool": tool, "sessionID": sid, "callID": cid, "args": args},
            "output": {"output": output}}


def setup_home(tmp_path, settings):
    script = tmp_path / "hook.py"
    script.write_text(HOOK)
    cmd = lambda name: {"type": "command", "command": f"{sys.executable} {script} {name}", "timeout": 10}
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"hooks": settings(cmd)}))
    return tmp_path


def replay(home, steps, env=None):
    env = {"HOOK_LOG_DIR": str(home), "XDG_STATE_HOME": str(home / "state"), "PATH": "/usr/bin:/bin", **(env or {})}
    js = DRIVER % {"plugin": json.dumps(PLUGIN.as_uri()), "steps": json.dumps(steps), "home": json.dumps(str(home)),
                   "env": json.dumps(env)}
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    log = home / "log.jsonl"
    out["log"] = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return out


def lola_like(cmd):
    """The shape of this tower's settings: the LOLA hooks next to the Tower's own (which must not run twice)."""
    tower = {"type": "command", "command": "/usr/local/bin/agent-tower hook", "timeout": 5}
    return {
        "SessionStart": [{"hooks": [cmd("plain"), tower]}],
        "UserPromptSubmit": [{"hooks": [cmd("ctx")]}, {"hooks": [tower]}],
        "PreToolUse": [
            {"matcher": "mcp__claude-artifacts__(publish_files|publish_version|edit_version)", "hooks": [cmd("guard")]},
            {"matcher": "^mcp__agent-tower__", "hooks": [cmd("tower-tools")]},
            {"matcher": "Bash|Edit", "hooks": [cmd("bash-or-edit")]},
        ],
        "PostToolUse": [{"matcher": "*", "hooks": [cmd("ctx")]}],
        "Stop": [{"hooks": [cmd("stop")]}, {"hooks": [tower]}],
        "SessionEnd": [{"hooks": [cmd("end")]}],
    }


STEPS = [
    ev("session.created", sessionID=ROOT, info={"id": ROOT, "directory": "/nonexistent/repo", "title": "t"}),
    prompt(ROOT, "You are the `impl-9` tab. Take the next card."),
    before(ROOT, "bash", "b1", {"command": "board-move app#5 building"}),
    after(ROOT, "bash", "b1", {"command": "board-move app#5 building"}, "moved"),
    before(ROOT, "agent-tower_claude_artifacts", "a1",
           {"tool": "publish_files", "arguments": {"title": "Proof: app #5", "files": [{"as": "index.html", "path": "/x"}]}}),
    before(ROOT, "agent-tower_claude_artifacts", "a2", {"tool": "list_artifacts"}),
    after(ROOT, "agent-tower_claude_artifacts", "a2", {"tool": "list_artifacts"}, "{}"),
    before(ROOT, "agent-tower_notify_user", "n1", {"message": "hi"}),
    after(ROOT, "agent-tower_notify_user", "n1", {"message": "hi"}, "{\"ok\":true}"),
    before(ROOT, "skill", "s1", {"id": "scorecard"}),
    after(ROOT, "skill", "s1", {"id": "scorecard"}, "<skill_content/>"),
    before(ROOT, "task", "k1", {"agent": "general", "description": "d", "prompt": "fix it"}),
    after(ROOT, "task", "k1", {"agent": "general", "description": "d", "prompt": "fix it"},
          f"The subagent is working in the background (sessionID: {CHILD}). You will receive ..."),
    ev("session.created", sessionID=CHILD, info={"id": CHILD, "parentID": ROOT, "title": "kid", "agent": "general"}),
    before(CHILD, "bash", "kb1", {"command": "ls"}),
    after(CHILD, "bash", "kb1", {"command": "ls"}, "a\nb"),
    ev("session.idle", sessionID=CHILD),
    before(ROOT, "bash", "b1", {"command": "board-move app#5 building"}),   # the same call again (a second instance)
    {"system": ROOT, "label": "during"},
    ev("message.updated", sessionID=ROOT, info={"id": "m1", "role": "assistant", "sessionID": ROOT}),
    ev("message.part.updated", sessionID=ROOT, part={"type": "text", "id": "p1", "messageID": "m1", "sessionID": ROOT,
                                                     "text": "Done for now."}),
    ev("session.idle", sessionID=ROOT),
    {"sleep": 800},
    prompt(ROOT, "Stop hook feedback:\nboard check: move the card"),
    ev("session.idle", sessionID=ROOT),
    {"sleep": 800},
]


def test_claude_hooks_run_for_an_opencode_session(tmp_path):
    home = setup_home(tmp_path, lola_like)
    out = replay(home, STEPS)
    log = out["log"]
    names = [(e["name"], e["payload"]["hook_event_name"], e["payload"].get("tool_name")) for e in log]

    # the Tower's own commands never run from here (the plugin already feeds `agent-tower hook --opencode`)
    assert all("agent-tower hook" not in json.dumps(e) for e in log)
    assert ("plain", "SessionStart", None) in names
    # matchers on Claude's tool names
    assert ("bash-or-edit", "PreToolUse", "Bash") in names
    assert ("guard", "PreToolUse", "mcp__claude-artifacts__publish_files") in names
    assert ("guard", "PreToolUse", "mcp__claude-artifacts__list_artifacts") not in names
    assert ("tower-tools", "PreToolUse", "mcp__agent-tower__notify_user") in names
    assert ("ctx", "PostToolUse", "Skill") in names and ("ctx", "PostToolUse", "Agent") in names
    # a subagent's tool calls carry agent_id, as in Claude
    kid = [e["payload"] for e in log if e["payload"].get("tool_use_id") == "kb1"]
    assert kid and all(p["agent_id"] == CHILD and p["session_id"] == ROOT for p in kid)
    # one call, one run: the repeated b1 did not run its hooks again
    assert sum(1 for e in log if e["payload"].get("tool_use_id") == "b1" and e["payload"]["hook_event_name"] == "PreToolUse") == 1

    # exit 2 refused the proof page; its reason is the call's error
    assert out["refused"] == ["hand-made proof page"]
    # additionalContext (prompt and tool) reaches the system prompt; plain SessionStart stdout too
    assert "score 42" in out["systems"]["during"] and "plain words" in out["systems"]["during"]

    # Stop: blocked once, the reason went back as the next prompt; the continuation is no UserPromptSubmit and its stop
    # carries stop_hook_active
    assert [p["body"]["parts"][0]["text"] for p in out["prompts"]] == ["Stop hook feedback:\nboard check: move the card"]
    stops = [e["payload"] for e in log if e["name"] == "stop"]
    assert [s["stop_hook_active"] for s in stops] == [False, True]
    assert sum(1 for e in log if e["payload"]["hook_event_name"] == "UserPromptSubmit") == 1
    assert ("end", "SessionEnd", None) in names

    # payload basics: Claude's fields, the cwd's fallback for CLAUDE_PROJECT_DIR
    p = stops[0]
    assert p["session_id"] == ROOT and p["permission_mode"] == "default" and p["cwd"] == "/nonexistent/repo"
    transcript = Path(p["transcript_path"])
    assert transcript.parent == home / "state" / "agent-tower" / "opencode-transcripts"

    lines = [json.loads(line) for line in transcript.read_text().splitlines()]
    assert lines[0]["type"] == "user" and lines[0]["entrypoint"] == "cli" and "impl-9" in lines[0]["message"]["content"]
    uses = [c for line in lines if line["type"] == "assistant" for c in line["message"]["content"] if c["type"] == "tool_use"]
    assert [(u["id"], u["name"]) for u in uses] == [
        ("b1", "Bash"), ("a1", "mcp__claude-artifacts__publish_files"), ("a2", "mcp__claude-artifacts__list_artifacts"),
        ("n1", "mcp__agent-tower__notify_user"), ("s1", "Skill"), ("k1", "Agent")]
    assert uses[4]["input"]["skill"] == "scorecard" and uses[5]["input"]["subagent_type"] == "general"
    results = {c["tool_use_id"]: c for line in lines if line["type"] == "user" and isinstance(line["message"]["content"], list)
               for c in line["message"]["content"]}
    assert results["a1"].get("is_error") and results["b1"]["content"] == "moved"
    assert "kb1" not in results                                   # a subagent's own calls stay out
    assert any(line["type"] == "system" and "<task-id>k1</task-id>" in line["content"] for line in lines)
    texts = [c["text"] for line in lines if line["type"] == "assistant" for c in line["message"]["content"] if c["type"] == "text"]
    assert texts == ["Done for now."]
    assert lines[-1].get("isMeta") or any(line.get("isMeta") for line in lines)


def test_off_switch_and_disable_all_hooks(tmp_path):
    home = setup_home(tmp_path, lola_like)
    out = replay(home, STEPS, env={"AGENT_TOWER_OPENCODE_CLAUDE_HOOKS": "0"})
    assert out["log"] == [] and out["refused"] == [] and out["prompts"] == [] and out["transcripts"] is None
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    (home / ".claude" / "settings.json").write_text(json.dumps({**settings, "disableAllHooks": True}))
    assert replay(home, STEPS)["log"] == []


def test_project_settings_add_hooks(tmp_path):
    home = setup_home(tmp_path, lambda cmd: {})
    project = tmp_path / "repo"
    (project / ".claude").mkdir(parents=True)
    script = tmp_path / "hook.py"
    (project / ".claude" / "settings.local.json").write_text(json.dumps({"hooks": {"PostToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": f"{sys.executable} {script} local"}]}]}}))
    steps = [ev("session.created", sessionID=ROOT, info={"id": ROOT, "directory": str(project), "title": "t"}),
             before(ROOT, "bash", "b1", {"command": "ls"}), after(ROOT, "bash", "b1", {"command": "ls"}, "x")]
    log = replay(home, steps)["log"]
    assert [(e["name"], e["project_dir"]) for e in log] == [("local", str(project))]


def test_matchers_names_and_jsonc():
    js = """
import { AgentTower } from %s
const { hookMatches, claudeCall, parseJsonc, hookOutcome } = AgentTower.internals
console.log(JSON.stringify({
  m: [hookMatches(undefined, "Bash"), hookMatches("*", "x"), hookMatches("Bash|Edit", "Edit"), hookMatches("Bash", "BashX"),
      hookMatches("^(?!mcp__agent-tower__)", "mcp__agent-tower__x"), hookMatches("mcp__.*", "mcp__a__b"), hookMatches("(", "x")],
  n: [claudeCall("bash", {command: "ls"}).name, claudeCall("linear_get_issue", {}, ["linear"]).name,
      claudeCall("my_server_tool", {}, ["my_server", "my"]).name, claudeCall("execute", {code: "x"}).name,
      claudeCall("read", {filePath: "/a"}).input.file_path],
  j: parseJsonc('{"a": "x // not a comment", /* c */ "b": [1, 2,], // end\\n "c": {"d": "e",},}'),
  o: hookOutcome("PreToolUse", [{code: 0, stdout: JSON.stringify({hookSpecificOutput: {permissionDecision: "deny",
      permissionDecisionReason: "no"}})}, {code: 1, stdout: "", stderr: "crash"}]).deny,
}))
""" % json.dumps(PLUGIN.as_uri())
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["m"] == [True, True, True, False, False, True, False]
    assert out["n"] == ["Bash", "mcp__linear__get_issue", "mcp__my_server__tool", "execute", "/a"]
    assert out["j"] == {"a": "x // not a comment", "b": [1, 2], "c": {"d": "e"}}
    assert out["o"] == ["no"]


def test_another_tabs_session_is_marked_and_never_taken_over():
    """The overseer's server runs a turn of a delegated tab's session (tools.opencode.session.prompt): its events say
    opencode_elsewhere, the tab's current session stays, and closing this server sends no SessionEnd for it."""
    js = """
import { AgentTower } from %s
const { createTower } = AgentTower.internals
const sent = [], ended = []
const tmux = async (args) => args[0] === "list-panes" ? "%%1\\tses_boss\\n%%2\\tses_kid\\n%%3\\t\\n" : ""
const shown = {}
const tower = createTower({ run: async (p) => { sent.push(p); return "" }, runSync: (p) => ended.push(p),
  env: { TMUX_PANE: "%%1" }, tmux, shown })
await tower.refreshClaims()
const prompt = (sid, text) => tower["chat.message"]({ sessionID: sid }, { message: { role: "user" }, parts: [{ type: "text", text }] })
await tower.event({ event: { type: "session.created", properties: { info: { id: "ses_boss", title: "overseer" } } } })
await prompt("ses_boss", "hi")
await prompt("ses_kid", "From the overseer: go")
await tower.event({ event: { type: "session.idle", properties: { sessionID: "ses_kid" } } })
await tower.flush()
await tower.dispose()
console.log(JSON.stringify({ sent: sent.map((p) => [p.hook_event_name, p.session_id, !!p.opencode_elsewhere]),
  ended: ended.map((p) => p.session_id), shown }))
""" % json.dumps(PLUGIN.as_uri())
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["sent"] == [["SessionStart", "ses_boss", False], ["UserPromptSubmit", "ses_boss", False],
                           ["SessionStart", "ses_kid", True], ["UserPromptSubmit", "ses_kid", True], ["Stop", "ses_kid", True]]
    assert out["ended"] == ["ses_boss"] and out["shown"]["sid"] == "ses_boss"
