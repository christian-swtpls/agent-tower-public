"""The Tower's plugin for OpenCode 2 (opencode2_plugin.js): its hooks and events, in the order OpenCode 2.6.7 sent them
in a real session, become the Tower's hook payloads. Run in node with a stand-in for OpenCode's plugin context."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")
SRC = Path(__file__).parent.parent / "src" / "agent_tower"

HARNESS = """
import { AgentTower } from %(v1)s
import { internals } from %(v2)s
const sent = [], ended = [], hooks = {}, asked = []
const run = async (p) => { sent.push(p); return JSON.stringify({ hookSpecificOutput: { additionalContext: "ctx " + p.hook_event_name } }) }
const tower = AgentTower.internals.createTower({ run, runSync: (p) => ended.push(p), directory: "/w", env: {} })
const waiting = [], queue = []
const push = (e) => { queue.push(e); waiting.shift()?.() }
const sessions = { ses_c: { id: "ses_c", parentID: "ses_r", agent: "general", title: "Run echo", location: { directory: "/w" } }, ses_r: { id: "ses_r" } }
const ctx = {
  location: { directory: "/w" },
  session: { hook: async (n, f) => { hooks[n] = f }, get: async ({ sessionID }) => { asked.push(sessionID); return sessions[sessionID] },
    update: async (x) => asked.push(x), prompt: async (x) => asked.push(x) },
  tool: { hook: async (n, f) => { hooks[n] = f } },
  event: { async *subscribe({ signal }) { while (!signal.aborted) { if (!queue.length) await new Promise((r) => { waiting.push(r); signal.addEventListener("abort", r) }); while (queue.length) yield queue.shift() } } },
}
const settle = () => new Promise((r) => setTimeout(r, 20))
const event = async (type, data, directory = "/w") => { push({ type, data, location: { directory } }); await settle() }
const close = await internals.connect(ctx, tower)
%(steps)s
await tower.flush()
console.log(JSON.stringify({ sent, ended, asked, out: globalThis.out ?? null }))
"""


def run(steps):
    js = HARNESS % {"v1": json.dumps((SRC / "opencode_plugin.js").as_uri()),
                    "v2": json.dumps((SRC / "opencode2_plugin.js").as_uri()), "steps": steps}
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


START = """
await event("session.created", { sessionID: "ses_r", title: "New", model: { providerID: "claude-agent", id: "opus" }, location: { directory: "/w" } })
await hooks.prompt({ sessionID: "ses_r", prompt: { text: "do it" } })
"""


def names(out):
    return [(p["hook_event_name"], p.get("agent_id")) for p in out["sent"]]


def test_a_turn_with_tools_a_permission_and_a_question():
    out = run(START + """
const context = { sessionID: "ses_r", system: [] }
await hooks.context(context); globalThis.out = context.system
await event("session.renamed", { sessionID: "ses_r", title: "Echo one" })
await hooks["execute.before"]({ tool: "shell", sessionID: "ses_r", id: "t1", input: { command: "echo one" } })
await hooks["execute.after"]({ tool: "shell", sessionID: "ses_r", id: "t1", input: { command: "echo one" }, status: "completed", result: { content: [{ type: "text", text: "one" }] } })
await event("permission.asked", { id: "per_1", sessionID: "ses_r", action: "external_directory", resources: ["/etc/*"] })
await hooks["execute.before"]({ tool: "read", sessionID: "ses_r", id: "t2", input: { path: "/etc/x" } })
await hooks["execute.after"]({ tool: "read", sessionID: "ses_r", id: "t2", input: { path: "/etc/x" }, status: "error", error: { message: "File not found" } })
await event("form.created", { form: { id: "frm_1", sessionID: "ses_r", title: "Questions", fields: [{ title: "Drink", description: "Tea or coffee?" }] } })
await event("form.created", { form: { id: "frm_2", sessionID: "global", title: "Sign in", fields: [{}] } })
await event("session.text.ended", { sessionID: "ses_r", text: "All done." })
await event("session.execution.succeeded", { sessionID: "ses_r" })
""")
    sent = out["sent"]
    assert [n for n, _ in names(out)] == ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                          "PermissionRequest", "PreToolUse", "PostToolUseFailure", "Notification", "Stop"]
    assert sent[0]["model"] == "claude-agent/opus" and sent[1]["prompt"] == "do it"
    assert (sent[2]["tool_name"], sent[2]["tool_input"], sent[2]["session_title"]) == ("Bash", {"command": "echo one"}, "Echo one")
    assert sent[3]["tool_response"] == "one"
    assert sent[4]["tool_input"]["description"] == "/etc/*"
    assert sent[5]["tool_input"]["file_path"] == "/etc/x" and sent[6]["error"] == "File not found"
    assert sent[7]["message"] == "Tea or coffee?"
    assert sent[8]["last_assistant_message"] == "All done." and "background_tasks" not in sent[8]
    assert out["out"] == [{"type": "text", "text": "ctx SessionStart"}, {"type": "text", "text": "ctx UserPromptSubmit"}]


def test_an_answered_permission_ends_the_wait_once_no_other_is_open():
    out = run(START + """
await event("permission.asked", { id: "per_1", sessionID: "ses_r", action: "shell", resources: ["a"] })
await event("permission.asked", { id: "per_2", sessionID: "ses_r", action: "shell", resources: ["b"] })
await event("permission.replied", { sessionID: "ses_r", requestID: "per_1", reply: "once" })
await event("permission.asked", { id: "per_3", sessionID: "ses_r", action: "shell", resources: ["c"] })
await event("permission.replied", { sessionID: "ses_r", requestID: "per_3", reply: "once" })
await event("permission.replied", { sessionID: "ses_r", requestID: "per_2", reply: "always" })
""")
    assert [n for n, _ in names(out)][2:] == ["PermissionRequest"] * 3 + ["Notification"]
    assert (out["sent"][-1]["notification_type"], out["sent"][-1]["message"]) == ("permission_answered", "always")


def test_an_answered_or_cancelled_form_ends_the_question():
    # OpenCode 2 asks through forms ("Allow OpenCode to search the web…"); the pill stayed until the next prompt.
    out = run(START + """
await event("form.created", { form: { id: "frm_1", sessionID: "ses_r", title: "Web search",
  fields: [{ description: "Allow OpenCode to search the web for up-to-date information?" }] } })
await event("form.replied", { id: "frm_1", sessionID: "ses_r", answer: { allow: true } })
await event("form.created", { form: { id: "frm_2", sessionID: "ses_r", title: "Pick", fields: [{ title: "Which?" }] } })
await event("form.cancelled", { id: "frm_2", sessionID: "ses_r" })
await event("form.replied", { id: "frm_x", sessionID: "srv_signin", answer: {} })
""")
    notes = [(p["notification_type"], p["message"]) for p in out["sent"] if p["hook_event_name"] == "Notification"]
    assert notes == [("elicitation_dialog", "Allow OpenCode to search the web for up-to-date information?"),
                     ("question_answered", "replied"), ("elicitation_dialog", "Which?"),
                     ("question_answered", "rejected")]


def test_a_subagent_whose_prompt_comes_before_its_event_is_not_a_session_of_its_own():
    out = run(START + """
await hooks.prompt({ sessionID: "ses_c", prompt: { text: "echo" } })
await event("session.created", { sessionID: "ses_c", parentID: "ses_r", agent: "general", title: "Run echo", location: { directory: "/w" } })
await hooks["experimental.idle"]({ sessionID: "ses_r", background: [{ kind: "subagent", sessionID: "ses_r", childSessionID: "ses_c", description: "Run echo" }, { kind: "shell", sessionID: "ses_c", shellID: "sh_1", command: "x" }] })
await event("session.execution.succeeded", { sessionID: "ses_r" })
await event("session.execution.succeeded", { sessionID: "ses_c" })
""")
    assert names(out) == [("SessionStart", None), ("UserPromptSubmit", None), ("SubagentStart", "ses_c"), ("Stop", None),
                          ("SubagentStop", "ses_c")]
    assert {p["session_id"] for p in out["sent"]} == {"ses_r"}
    assert [t["description"] for t in out["sent"][3]["background_tasks"]] == ["Run echo"]


def test_a_subagent_that_ends_its_turn_while_its_shell_runs_stays_in_the_background():
    # The subagent waits on its test run to wake it: OpenCode lists only the shell, owned by the subagent. The tab said
    # "finished" while OpenCode still showed the subagent running.
    out = run(START + """
await hooks.prompt({ sessionID: "ses_r", prompt: { text: "go" } })
await event("session.created", { sessionID: "ses_c", parentID: "ses_r", agent: "general", title: "Run tests", location: { directory: "/w" } })
await hooks["experimental.idle"]({ sessionID: "ses_c", background: [{ kind: "shell", sessionID: "ses_c", shellID: "sh_1", command: "pytest" }] })
await event("session.execution.succeeded", { sessionID: "ses_c" })
await hooks["experimental.idle"]({ sessionID: "ses_r", background: [{ kind: "shell", sessionID: "ses_c", shellID: "sh_1", command: "pytest" }, { kind: "shell", sessionID: "ses_x", shellID: "sh_2", command: "other" }] })
await event("session.execution.succeeded", { sessionID: "ses_r" })
""")
    stop_c = next(p for p in out["sent"] if p["hook_event_name"] == "SubagentStop")
    stop_r = next(p for p in out["sent"] if p["hook_event_name"] == "Stop")
    assert [(t["id"], t["command"]) for t in stop_c["background_tasks"]] == [("sh_1", "pytest")]
    assert [t["id"] for t in stop_r["background_tasks"]] == ["sh_1"]   # not another session's shell


def test_a_failure_is_said_an_interrupt_is_one_and_another_folder_is_not_ours():
    out = run(START + """
await event("session.created", { sessionID: "ses_other", location: { directory: "/else" } }, "/else")
await event("session.execution.failed", { sessionID: "ses_r", error: { message: "Model unavailable" } })
await event("session.execution.interrupted", { sessionID: "ses_r", reason: "superseded" })
await event("session.execution.interrupted", { sessionID: "ses_r", reason: "user" })
await close()
""")
    assert [n for n, _ in names(out)] == ["SessionStart", "UserPromptSubmit", "Stop", "Interrupt"]
    assert out["sent"][2]["last_assistant_message"] == "Failed: Model unavailable"
    assert [(p["hook_event_name"], p["session_id"]) for p in out["ended"]] == [("SessionEnd", "ses_r")]


def test_renames_and_handed_over_messages_use_opencode_2s_calls():
    out = run("""
const client = internals.clientFor(ctx)
await client.session.update({ path: { id: "ses_r" }, body: { title: "New name" } })
await client.session.promptAsync({ path: { id: "ses_r" }, body: { agent: "build", parts: [{ type: "text", text: "Tea" }] } })
tower.resume({ id: "ses_r", title: "Old talk", directory: "/w" })
""")
    assert out["asked"] == [{"sessionID": "ses_r", "title": "New name"}, {"sessionID": "ses_r", "text": "Tea"}]
    assert [(p["hook_event_name"], p["source"], p["session_title"]) for p in out["sent"]] == [("SessionStart", "resume", "Old talk")]


def test_a_tab_knows_its_session_before_the_first_prompt():
    out = run("""
sessions.ses_r = { id: "ses_r", title: "Pay flow", model: { providerID: "claude-agent", id: "opus" }, location: { directory: "/w" } }
let option = ""
const env = { TMUX_PANE: "%1" }, tmux = async () => option + "\\n"
const mine = () => internals.adopt({ ctx, tower, env, tmux })
await mine()                       // no session yet
option = "ses_elsewhere"; sessions.ses_elsewhere = { id: "ses_elsewhere", location: { directory: "/other" } }
await mine()                       // another folder's plugin instance takes that one
option = "ses_r"
await mine(); await mine()         // once
""")
    assert [(p["hook_event_name"], p["session_id"], p["session_title"], p["model"]) for p in out["sent"]] == [
        ("SessionStart", "ses_r", "Pay flow", "claude-agent/opus")]
