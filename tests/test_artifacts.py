"""Claude's artifacts through headless claude -p (artifacts.py): the command, reading the result, the guard."""
import io
import json
import subprocess

import pytest

from agent_tower import artifacts as a

SLUG = "f570126b-af06-4b9d-ab3c-ffff565a1c13"
NAME = a.PREFIX + "publish_files"


def stream(*events):
    return "\n".join(json.dumps(e) for e in events)


def init(status="connected"):
    return {"type": "system", "subtype": "init", "mcp_servers": [{"name": "claude-artifacts", "status": status}]}


def use(name=NAME, args=None, id="t1"):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": id, "name": name, "input": args or {}}]}}


def result(text, id="t1", error=False):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "is_error": error,
                                                      "content": [{"type": "text", "text": text}]}]}}


def done(text="done"):
    return {"type": "result", "subtype": "success", "result": text}


@pytest.fixture
def fake(monkeypatch):
    """A runner that records the command and answers with a given stream."""
    monkeypatch.setattr(a.shutil, "which", lambda name: "/usr/bin/claude")
    box = {"stdout": "", "calls": []}

    def run(cmd, **kw):
        box["calls"].append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, box["stdout"], "")
    box["run"] = run
    return box


def test_publish_returns_the_raw_tool_result_and_the_note(fake):
    args = {"title": "T", "files": [{"as": "index.html", "path": "/tmp/x/index.html"}]}
    fake["stdout"] = stream(init(), use(args=args), result(json.dumps({"slug": SLUG, "version": "v2"})),
                            result("Say you created or updated the artifact.", id="other"), done("whatever the model says"))
    out = a.call("publish_files", args, run=fake["run"])
    assert out == {"ok": True, "result": {"slug": SLUG, "version": "v2"}}
    cmd, kw = fake["calls"][0]
    assert cmd[cmd.index("--allowedTools") + 1] == NAME
    assert cmd[cmd.index("--setting-sources") + 1] == "local"          # no user hooks: never a tower tab
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert cmd[cmd.index("--add-dir") + 1] == "/tmp/x"                   # may read the page's folder
    assert kw["env"]["CLAUDE_CODE_ARTIFACT"] == "1" and "TMUX_PANE" not in kw["env"]
    hook = json.loads(cmd[cmd.index("--settings") + 1])["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "artifacts.py" in hook and " guard " in hook


def test_a_note_after_the_json_is_split_off(fake):
    fake["stdout"] = stream(init(), use(), result('{"slug": "s"}\nnote for the agent'), done())
    assert a.call("publish_files", {}, run=fake["run"]) == {"ok": True, "result": {"slug": "s"}, "note": "note for the agent"}


def test_prefix_is_accepted_and_bad_names_refused(fake):
    fake["stdout"] = stream(init(), use(name=a.PREFIX + "guide"), result("rules"), done())
    assert a.call(a.PREFIX + "guide", {}, run=fake["run"]) == {"ok": True, "result": "rules"}
    assert not a.call("rm -rf /", {}, run=fake["run"])["ok"]
    assert not a.call("guide", ["x"], run=fake["run"])["ok"]
    assert len(fake["calls"]) == 1


def test_server_missing_is_explained(fake):
    fake["stdout"] = stream(init("failed"), done("I have no such tool"))
    assert "did not connect" in a.call("get_artifact", {"slug": SLUG}, run=fake["run"])["error"]


def test_blocked_call_reports_the_reason(fake):
    fake["stdout"] = stream(init(), use(), result("hook error: the arguments differ", error=True), done())
    assert a.call("publish_files", {}, run=fake["run"]) == {"ok": False, "error": "hook error: the arguments differ"}


def test_no_call_at_all(fake):
    fake["stdout"] = stream(init(), done("I'd rather not"))
    assert "did not call" in a.call("publish_files", {}, run=fake["run"])["error"]


def test_without_claude(monkeypatch):
    monkeypatch.setattr(a.shutil, "which", lambda name: None)
    assert "not installed" in a.call("guide", {})["error"]


def test_local_dirs_finds_nested_paths_once():
    args = {"files": [{"path": "/a/b/1.html"}, {"path": "/a/b/2.js"}, {"path": "rel.html"}], "x": {"localFile": "/c/d"}}
    assert a.local_dirs(args) == ["/a/b", "/c"]


@pytest.mark.parametrize("event, code", [
    ({"tool_name": NAME, "tool_input": {"slug": SLUG}}, 0),
    ({"tool_name": NAME, "tool_input": {"slug": "other"}}, 2),
    ({"tool_name": "Bash", "tool_input": {"slug": SLUG}}, 2),
])
def test_guard_allows_only_the_exact_call(tmp_path, event, code):
    exp = tmp_path / "e.json"
    exp.write_text(json.dumps({"tool": NAME, "input": {"slug": SLUG}}))
    assert a.guard(str(exp), io.StringIO(json.dumps(event))) == code


def test_bridge_only_outside_claude(monkeypatch):
    from agent_tower import mcp_server as m
    added = []
    monkeypatch.setattr(m.mcp, "run", lambda: None)
    monkeypatch.setattr(m.mcp, "add_tool", added.append)
    monkeypatch.setattr(m, "claude_pid", lambda: 123)
    m.main()
    assert added == []
    monkeypatch.setattr(m, "claude_pid", lambda: None)
    m.main()
    assert added == [m.claude_artifacts]


def test_a_new_page_opens_in_the_towers_chrome_and_an_update_does_not():
    ran = []
    popen = lambda cmd, **kw: ran.append(cmd)
    url = "https://claude.ai/artifact/XJr7fAH1ptTPazzuL4aceE"
    made = {"ok": True, "result": {"slug": SLUG, "version": "v1", "url": url}}
    assert a.open_new("publish_files", {"title": "T"}, made, link="/bin/tower-link", popen=popen) == url
    assert ran == [["/bin/tower-link", url]]
    assert a.open_new("publish_files", {"slug": SLUG}, made, link="/bin/tower-link", popen=popen) is None   # update
    assert a.open_new("get_artifact", {}, made, link="/bin/tower-link", popen=popen) is None
    assert a.open_new("publish_files", {}, {"ok": False, "error": "x"}, link="/bin/tower-link", popen=popen) is None
    bad = {"ok": True, "result": {"url": "https://evil.example/x"}}
    assert a.open_new("publish_files", {}, bad, link="/bin/tower-link", popen=popen) is None and len(ran) == 1
