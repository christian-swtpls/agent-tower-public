"""web_app/waiting.mjs: a busy turn that only waits on a shell command that sleeps or waits for a lock shows still
("waiting"), not pulsing; real work keeps its pulse. Run in node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "agent_tower" / "web_app" / "waiting.mjs"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

SID, OTHER = "ses_impl5", "ses_other"


def node(body):
    script = f"import * as m from {json.dumps(MODULE.as_uri())}\n{body}"
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def fake(tmp_path, pid, ppid, comm, env=None):
    d = tmp_path / str(pid)
    d.mkdir()
    (d / "stat").write_text(f"{pid} ({comm}) S {ppid} {pid} {pid} 0 -1 4194560 0 0\n")
    (d / "environ").write_text("".join(f"{k}={v}\0" for k, v in (env or {}).items()))


def tree(tmp_path):
    """The case seen on 2027-01-02, plus a second session running jest and the things that are not a tool."""
    fake(tmp_path, 1, 0, "systemd")
    fake(tmp_path, 100, 1, "opencode")
    fake(tmp_path, 101, 100, "opencode-pty")
    fake(tmp_path, 102, 100, "chrome-devtools")                                  # an MCP server: not a tool
    fake(tmp_path, 200, 101, "flock", {"OPENCODE_SESSION_ID": SID})             # the load loop, under its lock
    fake(tmp_path, 201, 200, "bash")
    fake(tmp_path, 202, 201, "sleep")
    fake(tmp_path, 300, 101, "bash", {"OPENCODE_SESSION_ID": OTHER})            # real work
    fake(tmp_path, 301, 300, "node")
    fake(tmp_path, 302, 300, "grep")
    fake(tmp_path, 400, 1, "python3", {"OPENCODE_SESSION_ID": SID})             # a detached watcher: not a tool
    fake(tmp_path, 500, 101, "bash")                                             # no session: skipped
    (tmp_path / "self").mkdir()
    (tmp_path / "600").mkdir()                                                   # gone meanwhile: no stat


def test_leaves_per_session_only_from_tool_processes(tmp_path):
    tree(tmp_path)
    proc = json.dumps(str(tmp_path))
    out = node(f"""
const t = m.processes({proc})
const leaves = m.leavesBySession(t, (pid) => m.environ(pid, {proc}))
console.log(JSON.stringify(Object.fromEntries([...leaves].map(([k, v]) => [k, v.sort()]))))
""")
    assert out == {SID: ["sleep"], OTHER: ["grep", "node"]}


def test_comm_with_spaces_and_parens_is_read_whole(tmp_path):
    fake(tmp_path, 7, 1, "Web Content (x)")
    out = node(f"console.log(JSON.stringify([...m.processes({json.dumps(str(tmp_path))})]))")
    assert out == [[7, {"ppid": 1, "comm": "Web Content (x)"}]]


def test_only_waits_needs_every_leaf_to_wait():
    out = node("""console.log(JSON.stringify([
  m.onlyWaits(["sleep"]), m.onlyWaits(["flock"]), m.onlyWaits(["sleep", "tail"]),
  m.onlyWaits(["sleep", "node"]), m.onlyWaits(["ssh"]), m.onlyWaits([]), m.onlyWaits(undefined)]))""")
    assert out == [True, True, True, False, False, False, False]


def entry(parts, completed=None):
    return {"type": "assistant", "time": {"created": 1, **({"completed": completed} if completed else {})}, "content": parts}


SHELL = {"type": "tool", "name": "shell", "state": {"status": "running", "input": {"command": "flock /tmp/l bash -c 'while :; do sleep 20; done'"}}}


@pytest.mark.parametrize("last,want", [
    (entry([{"type": "reasoning", "text": "x"}, SHELL]), "flock /tmp/l bash -c 'while :; do sleep 20; done'"),
    (entry([SHELL, {"type": "text", "text": "writing"}]), None),                     # the model writes: work
    (entry([SHELL], completed=2), None),                                              # the answer ended
    (entry([{**SHELL, "state": {**SHELL["state"], "status": "completed"}}]), None),  # the tool ended
    (entry([{**SHELL, "name": "read"}]), None),                                       # not a shell
    ({"type": "user", "content": []}, None),
    (None, None),
])
def test_running_shell(last, want):
    assert node(f"console.log(JSON.stringify(m.runningShell({json.dumps(last)})))") == want


def test_settle_needs_two_checks_each_way():
    out = node("""
const s = new m.Settle()
const seen = ["cmd", "cmd", null, "cmd", null, null, "cmd"].map((x) => s.see("a", x))
s.forget(new Set())
console.log(JSON.stringify({ seen, after: s.see("a", "cmd") }))""")
    # waits from the 2nd check on, a single working check does not flip it back, two do
    assert out == {"seen": [None, "cmd", "cmd", "cmd", "cmd", None, None], "after": None}
