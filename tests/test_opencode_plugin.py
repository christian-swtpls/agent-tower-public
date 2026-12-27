"""src/agent_tower/opencode_plugin.js: opencode plugin events -> Tower hook payloads.

The events replayed here are the ones opencode 1.19.6 emitted in a real TUI session (a todo list, a shell command,
a task subagent whose shell command was rejected, a second command that was allowed, then exit). Runs the plugin in
node, with the hook runner replaced by a recorder; skipped where node is not installed.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "src" / "agent_tower" / "opencode_plugin.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

ROOT, CHILD = "ses_root", "ses_child"
DRIVER = """
import { AgentTower } from %(plugin)s
const { createTower, toolName, toolInput } = AgentTower.internals
const sent = [], ended = [], titled = []
const client = { session: { update: async (req) => { titled.push(req) } } }
const run = async (p) => {
  sent.push(p)
  if (p.hook_event_name === "SessionStart" || p.hook_event_name === "UserPromptSubmit")
    return JSON.stringify({ hookSpecificOutput: { additionalContext: `ctx ${p.hook_event_name} ${p.session_id}` } })
  return ""
}
const tower = createTower({ run, runSync: (p) => ended.push(p), client, env: %(env)s })
for (const step of %(steps)s) {
  if (step.event) await tower.event({ event: step.event })
  else await tower[step.hook](step.input, step.output)
}
await tower.flush()
const system = { system: [] }
await tower["experimental.chat.system.transform"]({ sessionID: %(root)s }, system)
await tower.dispose()
console.log(JSON.stringify({ sent, ended, titled, system: system.system,
  names: ["bash", "todowrite", "agent-tower_agent_status_update", "chrome-devtools_navigate_page", "other_tool"]
    .map(toolName),
  input: toolInput({ filePath: "/a", oldString: "x", diff: "big" }) }))
"""


def ev(type_, **props):
    return {"event": {"type": type_, "properties": props}}


def info(sid, title, parent=None, agent="build"):
    i = {"id": sid, "directory": "/work/repo", "title": title, "agent": agent,
         "model": {"id": "big-pickle", "providerID": "opencode"}}
    if parent:
        i["parentID"] = parent
    return i


STEPS = [
    ev("session.created", sessionID=ROOT, info=info(ROOT, "New session - 2026-12-14T18:03:17.489Z")),
    {"hook": "chat.message", "input": {"sessionID": ROOT, "agent": "build"},
     "output": {"message": {"role": "user"}, "parts": [{"type": "text", "text": "list files, then echo"},
                                                       {"type": "text", "text": "ignored", "synthetic": True}]}},
    ev("session.status", sessionID=ROOT, status={"type": "busy"}),
    ev("session.updated", sessionID=ROOT, info=info(ROOT, "List files and echo")),
    {"hook": "tool.execute.before", "input": {"tool": "todowrite", "sessionID": ROOT, "callID": "t1"},
     "output": {"args": {"todos": [{"content": "List", "status": "in_progress", "priority": "high"}]}}},
    {"hook": "tool.execute.after", "input": {"tool": "todowrite", "sessionID": ROOT, "callID": "t1",
                                             "args": {"todos": [{"content": "List", "status": "in_progress"}]}},
     "output": {"title": "1 todos", "output": "[...]", "metadata": {}}},
    {"hook": "tool.execute.before", "input": {"tool": "task", "sessionID": ROOT, "callID": "k1"},
     "output": {"args": {"description": "List files", "subagent_type": "general", "prompt": "List the files"}}},
    ev("session.created", sessionID=CHILD, info=info(CHILD, "List files (@general subagent)", ROOT, "general")),
    {"hook": "chat.message", "input": {"sessionID": CHILD, "agent": "general"},
     "output": {"message": {"role": "user"}, "parts": [{"type": "text", "text": "List the files"}]}},
    {"hook": "tool.execute.before", "input": {"tool": "bash", "sessionID": CHILD, "callID": "b1"},
     "output": {"args": {"command": "ls -1 /work/repo"}}},
    ev("permission.asked", id="per_1", sessionID=CHILD, permission="bash", patterns=["ls -1 /work/repo"],
       metadata={"command": "ls -1 /work/repo"}, always=["ls *"], tool={"messageID": "m", "callID": "b1"}),
    ev("permission.replied", sessionID=CHILD, requestID="per_1", reply="reject"),
    ev("message.part.updated", sessionID=CHILD, part={
        "type": "tool", "tool": "bash", "callID": "b1", "sessionID": CHILD,
        "state": {"status": "error", "input": {"command": "ls -1 /work/repo"}, "error": "The user rejected"}}),
    ev("message.part.updated", sessionID=CHILD, part={   # the same failure again: reported once
        "type": "tool", "tool": "bash", "callID": "b1", "sessionID": CHILD,
        "state": {"status": "error", "input": {"command": "ls -1 /work/repo"}, "error": "The user rejected"}}),
    ev("message.updated", sessionID=CHILD, info={"id": "m_child", "role": "assistant", "sessionID": CHILD}),
    ev("message.part.updated", sessionID=CHILD,
       part={"type": "text", "messageID": "m_child", "sessionID": CHILD, "text": "Permission was rejected."}),
    ev("session.idle", sessionID=CHILD),
    {"hook": "tool.execute.before", "input": {"tool": "bash", "sessionID": ROOT, "callID": "b2"},
     "output": {"args": {"command": "echo perm-test"}}},
    ev("permission.asked", id="per_2", sessionID=ROOT, permission="bash", patterns=["echo perm-test"],
       metadata={"command": "echo perm-test"}, always=["echo *"]),
    ev("permission.replied", sessionID=ROOT, requestID="per_2", reply="once"),
    {"hook": "tool.execute.after", "input": {"tool": "bash", "sessionID": ROOT, "callID": "b2",
                                             "args": {"command": "echo perm-test"}},
     "output": {"title": "echo perm-test", "output": "perm-test\n", "metadata": {}}},
    ev("message.updated", sessionID=ROOT, info={"id": "m_user", "role": "user", "sessionID": ROOT}),
    ev("message.part.updated", sessionID=ROOT,
       part={"type": "text", "messageID": "m_user", "sessionID": ROOT, "text": "not the answer"}),
    ev("message.updated", sessionID=ROOT, info={"id": "m_root", "role": "assistant", "sessionID": ROOT}),
    ev("message.part.updated", sessionID=ROOT,
       part={"type": "text", "messageID": "m_root", "sessionID": ROOT, "text": "Subagent failed; echoed."}),
    ev("session.status", sessionID=ROOT, status={"type": "idle"}),
    ev("session.idle", sessionID=ROOT),
    ev("question.asked", id="q1", sessionID=ROOT, questions=[{"question": "Which branch?", "header": "Branch"}]),
    ev("session.error", sessionID=ROOT, error={"name": "MessageAbortedError", "data": {}}),
    ev("plugin.added", id="x"),
]


def replay(steps, env=None):
    js = DRIVER % {"plugin": json.dumps(PLUGIN.as_uri()), "steps": json.dumps(steps), "root": json.dumps(ROOT),
                   "env": json.dumps(env or {})}
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_recorded_session_becomes_tower_hook_events():
    out = replay(STEPS)
    sent = out["sent"]
    assert [(p["hook_event_name"], p.get("agent_id")) for p in sent] == [
        ("SessionStart", None),
        ("UserPromptSubmit", None),
        ("PreToolUse", None), ("PostToolUse", None),          # todowrite
        ("PreToolUse", None),                                 # task
        ("SubagentStart", CHILD),
        ("PreToolUse", CHILD),
        ("PermissionRequest", CHILD),
        ("Notification", None),                               # ... which blocks the TUI: the session waits too
        ("Notification", None),                               # answered (rejected) in the TUI
        ("PostToolUseFailure", CHILD),                        # rejected: reported once
        ("SubagentStop", CHILD),
        ("PreToolUse", None), ("PermissionRequest", None),
        ("Notification", None),                               # allowed: working again before the command is done
        ("PostToolUse", None),
        ("Stop", None),
        ("Notification", None),
        ("Interrupt", None),
    ]
    assert all(p["session_id"] == ROOT for p in sent)
    start, prompt = sent[0], sent[1]
    assert start == {"hook_event_name": "SessionStart", "session_id": ROOT, "source": "startup",
                     "model": "opencode/big-pickle", "cwd": "/work/repo"}   # no placeholder title
    assert prompt["prompt"] == "list files, then echo"
    todo = sent[2]
    assert todo["tool_name"] == "TodoWrite" and todo["tool_input"]["todos"][0]["content"] == "List"
    assert todo["session_title"] == "List files and echo" and todo["tool_use_id"] == "t1"
    assert sent[5]["agent_type"] == "general"
    perm = sent[7]
    assert perm["tool_name"] == "Bash" and perm["tool_input"] == {"command": "ls -1 /work/repo"}
    assert (sent[8]["notification_type"], sent[8]["message"]) == ("subagent_permission", "Bash: ls -1 /work/repo")
    assert (sent[9]["notification_type"], sent[9]["message"]) == ("permission_answered", "reject")
    assert sent[10]["error"] == "The user rejected" and sent[10]["tool_input"] == {"command": "ls -1 /work/repo"}
    assert sent[11]["last_assistant_message"] == "Permission was rejected."
    assert (sent[14]["notification_type"], sent[14]["message"]) == ("permission_answered", "once")
    assert sent[15]["tool_response"] == "perm-test\n"
    assert sent[16]["last_assistant_message"] == "Subagent failed; echoed."
    assert sent[17]["notification_type"] == "elicitation_dialog"
    assert sent[17]["message"] == "Which branch?"
    # unloaded (exit, or the server dropping an idle instance): said synchronously
    assert [(p["hook_event_name"], p["session_id"], p["reason"]) for p in out["ended"]] \
        == [("SessionEnd", ROOT, "unloaded")]
    # the Tower's context goes into the session's system prompt
    assert out["system"] == [f"ctx SessionStart {ROOT}", f"ctx UserPromptSubmit {ROOT}"]
    assert out["names"] == ["Bash", "TodoWrite", "mcp__agent-tower__agent_status_update",
                            "mcp__chrome-devtools__navigate_page", "other_tool"]
    assert out["input"] == {"file_path": "/a", "old_string": "x"}
    assert out["titled"] == []


def test_the_tab_name_titles_the_first_session_and_a_resumed_session_starts_on_its_first_prompt():
    out = replay(STEPS[:2], env={"AGENT_TOWER_TITLE": "fix-the-feed"})
    assert out["titled"] == [{"path": {"id": ROOT}, "body": {"title": "fix-the-feed"}}]
    assert out["sent"][0]["session_title"] == "fix-the-feed"
    resumed = replay([STEPS[1]])   # opencode -s <id>: no session.created
    assert [(p["hook_event_name"], p.get("source")) for p in resumed["sent"]] \
        == [("SessionStart", "resume"), ("UserPromptSubmit", None)]


def test_a_deleted_session_ends_once():
    out = replay([STEPS[0], ev("session.deleted", sessionID=ROOT, info=info(ROOT, "x"))])
    assert [p["hook_event_name"] for p in out["sent"]] == ["SessionStart", "SessionEnd"]
    assert out["ended"] == []   # not again at exit


def test_the_runner_pipes_the_payload_to_the_hook(tmp_path):
    log = tmp_path / "stdin.json"
    fake = tmp_path / "agent-tower"
    fake.write_text(f'#!/bin/bash\necho "$*" > {tmp_path}/args\ncat > {log}\necho \'{{"ok":1}}\'\n')
    fake.chmod(0o755)
    js = (f"import {{ AgentTower }} from {json.dumps(PLUGIN.as_uri())}\n"
          f"const run = AgentTower.internals.makeRunner({json.dumps(str(fake))})\n"
          "console.log(await run({ hook_event_name: 'Stop', session_id: 's' }))\n"
          "console.log(await AgentTower.internals.makeRunner('/nonexistent/agent-tower')({}) === '')\n")
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ['{"ok":1}', "true"]
    assert json.loads(log.read_text()) == {"hook_event_name": "Stop", "session_id": "s"}
    assert (tmp_path / "args").read_text().strip() == "hook --opencode"


def test_a_name_left_on_the_pane_titles_the_current_session_once():
    js = (f"import {{ AgentTower }} from {json.dumps(PLUGIN.as_uri())}\n"
          """
const calls = [], titled = []
let option = "fix the feed"
const tmux = async (args) => {
  calls.push(args)
  if (args[0] === "show-options") return option + "\\n"
  if (args[0] === "set-option") option = ""
  return ""
}
const client = { session: { update: async (req) => { titled.push(req) } } }
const tower = AgentTower.internals.createTower({ run: async () => "", client, tmux, env: { TMUX_PANE: "%9" } })
await tower.takeTitle()                       // no session yet: nothing asked
await tower.event({ event: { type: "session.created", properties: { info: { id: "ses_r", directory: "/w", title: "x" } } } })
await tower.takeTitle()
await tower.takeTitle()                       // the option is gone: no second update
console.log(JSON.stringify({ calls, titled }))
""")
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["titled"] == [{"path": {"id": "ses_r"}, "body": {"title": "fix the feed"}}]
    assert out["calls"][0] == ["show-options", "-pqv", "-t", "%9", "@opencode_title"]
    assert ["set-option", "-pu", "-t", "%9", "@opencode_title"] in out["calls"]


def node(js):
    r = subprocess.run([NODE, "--input-type=module", "-e",
                        f"import {{ AgentTower }} from {json.dumps(PLUGIN.as_uri())}\n"
                        "const { createTower, applyConfig } = AgentTower.internals\n" + js],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_someone_elses_chrome_tab_is_refused_and_a_broken_guard_is_not_in_the_way():
    out = node("""
const asked = [], results = []
let answer = JSON.stringify({ hookSpecificOutput: { permissionDecision: "deny", permissionDecisionReason: "not yours" } })
const tower = createTower({ run: async () => "", guard: async (p) => { asked.push(p.tool_name); return answer },
  directory: "/w", env: {} })
const call = async (tool) => {
  try { await tower["tool.execute.before"]({ tool, sessionID: "ses_r", callID: "c" }, { args: { pageId: 1 } }); results.push("ok") }
  catch (e) { results.push(e.message) }
}
await call("chrome-devtools_close_page")
await call("chrome-devtools_new_page")
answer = "garbage"
await call("chrome-devtools_navigate_page")
console.log(JSON.stringify({ asked, results }))
""")
    assert out["results"] == ["not yours", "ok", "ok"]
    assert out["asked"] == ["mcp__chrome-devtools__close_page", "mcp__chrome-devtools__navigate_page"]


def test_a_resumed_session_reports_its_folder():
    out = node("""
const sent = []
const tower = createTower({ run: async (p) => { sent.push(p); return "" }, directory: "/work/repo", env: {} })
await tower["chat.message"]({ sessionID: "ses_r" }, { message: { role: "user" }, parts: [] })
console.log(JSON.stringify(sent))
""")
    assert [(p["hook_event_name"], p["cwd"]) for p in out] == [("SessionStart", "/work/repo"), ("UserPromptSubmit", "/work/repo")]


def test_claude_only_skills_are_hidden_unless_the_user_set_them():
    out = node("""
const a = {}, b = { permission: { skill: { docs: "allow" }, external_directory: "ask", bash: "ask" } }, c = { permission: "ask" }
for (const x of [a, b, c]) applyConfig(x, "/h")
console.log(JSON.stringify([a, b, c]))
""")
    memory = "/h/.claude/projects/*/memory/*"
    assert out[0]["permission"]["skill"]["chrome-browser"] == "deny" and "user-run" not in out[0]["permission"]["skill"]
    assert out[1]["permission"]["skill"]["docs"] == "allow" and out[1]["permission"]["bash"] == "ask"
    assert out[1]["permission"]["external_directory"] == {"*": "ask", memory: "allow"}
    assert out[2]["permission"]["*"] == "ask"


def test_a_message_left_on_the_pane_is_sent_once_when_its_session_is_idle():
    out = node("""
const prompts = [], marks = []
let option = "", answer = {}
const tmux = async (args) => {
  if (args[0] === "show-options") return args.at(-1) === "@opencode_message" ? option + "\\n" : ""
  if (args.at(-2) === "@opencode_message") { option = args.at(-1); marks.push(JSON.parse(option)) }
  return ""
}
const client = { session: { promptAsync: async (req) => { prompts.push(req); return answer } } }
const tower = createTower({ run: async () => "", client, tmux, env: { TMUX_PANE: "%9" } })
const leave = (message) => { option = JSON.stringify(message) }
const created = (id) => tower.event({ event: { type: "session.created", properties: { info: { id, directory: "/w", title: "x" } } } })
const idle = (id) => tower.event({ event: { type: "session.idle", properties: { sessionID: id } } })
const user = (id) => tower["chat.message"]({ sessionID: id },
  { message: { role: "user", agent: "plan", model: { providerID: "p", modelID: "m" } }, parts: [] })
leave({ id: "1", session: "ses_a", text: "answers" })
await tower.takeMessage()                     // not a session of this opencode
await created("ses_a"); await user("ses_a")
await tower.takeMessage()                     // mid-turn
const early = prompts.length
await idle("ses_a"); await created("ses_b")   // another session is on screen: the answers go to the one that asked
await tower.takeMessage(); await tower.takeMessage()
leave({ id: "2", text: "button" })            // no session named: the one on screen
answer = { error: { name: "x" } }
await tower.takeMessage()
console.log(JSON.stringify({ early, prompts, marks }))
""")
    assert out["early"] == 0
    text = lambda t: [{"type": "text", "text": t}]   # noqa: E731
    assert out["prompts"] == [
        {"path": {"id": "ses_a"}, "body": {"agent": "plan", "model": {"providerID": "p", "modelID": "m"}, "parts": text("answers")}},
        {"path": {"id": "ses_b"}, "body": {"parts": text("button")}}]
    assert out["marks"] == [{"id": "1", "state": "taken"}, {"id": "1", "state": "sent"},
                            {"id": "2", "state": "taken"}, {"id": "2", "state": "failed"}]
