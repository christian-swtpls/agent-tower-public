"""opencode_context.py: what an opencode session is told at its start."""
import json
import os
import subprocess
import sys

from agent_tower import opencode_context as oc


def workspace(tmp_path):
    work, claude = tmp_path / "work", tmp_path / "claude"
    repo = work / "my.repo"
    (repo / ".git").mkdir(parents=True)
    (work / "CLAUDE.md").write_text("workspace guide")
    (repo / "CLAUDE.md").write_text("repo guide")
    for folder, line in ((work, "seed note"), (repo, "repo note")):
        memory = oc.memory_dir(folder, claude)
        memory.mkdir(parents=True)
        (memory / "MEMORY.md").write_text(f"- [x](x.md) — {line}\n")
    return work, repo, claude


def test_a_session_in_a_repo_gets_the_workspace_guide_and_both_memories(tmp_path):
    work, repo, claude = workspace(tmp_path)
    (repo / "src").mkdir()
    text = oc.build(str(repo / "src"), "%7", claude)
    assert "workspace guide" in text and "repo guide" not in text      # opencode reads the repo's own
    assert text.index("seed note") < text.index("repo note")
    assert "tmux pane %7" in text and "`user-run`" in text and "`side-plan`" in text
    assert (claude / "projects").joinpath(str(repo).replace("/", "-").replace(".", "-").replace("_", "-")).is_dir()


def test_a_worktree_shares_its_repos_memory(tmp_path):
    work, repo, claude = workspace(tmp_path)
    tree = work / "wt-x"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {repo}/.git/worktrees/wt-x\n")
    assert "repo note" in oc.build(str(tree), "%7", claude)


def test_outside_a_repo_the_guides_are_opencodes_own_job(tmp_path):
    work, _, claude = workspace(tmp_path)
    text = oc.build(str(work), None, claude)
    assert "workspace guide" not in text and "seed note" in text and "repo note" not in text
    assert "not in a tmux pane" in text and "`user-run`" not in text


def test_a_long_memory_index_is_cut(tmp_path):
    work, _, claude = workspace(tmp_path)
    (oc.memory_dir(work, claude) / "MEMORY.md").write_text("\n".join(f"line{i}" for i in range(500)))
    text = oc.build(str(work), None, claude)
    assert "line199" in text and "line200" not in text


def test_the_hook_hands_it_to_opencode_only(cfg, tmp_path):
    _, repo, claude = workspace(tmp_path)
    payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "ses_1", "cwd": str(repo)})
    env = {**os.environ, "AGENT_TOWER_HOME": str(cfg.home), "CLAUDE_CONFIG_DIR": str(claude),
           "AGENT_TOWER_CONFIG": str(tmp_path / "none.toml")}
    def run(*args):
        return subprocess.run([sys.executable, "-m", "agent_tower.cli", "hook", *args], input=payload, env=env,
                              capture_output=True, text=True, timeout=30).stdout
    assert "workspace guide" in json.loads(run("--opencode"))["hookSpecificOutput"]["additionalContext"]
    assert "workspace guide" not in run()


def test_with_browse_a_session_learns_which_browser_is_the_users(monkeypatch):
    from agent_tower import opencode_context
    monkeypatch.setattr(opencode_context.shutil, "which", lambda name: "/usr/local/bin/browse" if name == "browse" else None)
    monkeypatch.setenv("TOWER_BROWSE", "on")
    text = opencode_context.build(None, "%1")
    assert "Two browsers" in text and "browse_navigate" in text and "chrome-devtools" in text
    monkeypatch.setenv("TOWER_BROWSE", "off")
    assert "Two browsers" not in opencode_context.build(None, "%1")
    monkeypatch.setenv("TOWER_BROWSE", "on")
    monkeypatch.setattr(opencode_context.shutil, "which", lambda name: None)
    assert "Two browsers" not in opencode_context.build(None, "%1")


def test_doctor_browse_reports_and_fails_on_a_problem(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace
    from agent_tower import cli, dock
    b = {"relay": True, "port": 19988, "connected": True, "address": "box:19981", "browsers": [
        {"id": "b1", "name": "Chrome", "connected": True}], "tabs": [], "versions": {"relay": "0.5.2", "extension": "0.5.2"},
        "problems": ["The address uses port 19981 but the relay listens on 19988"]}
    monkeypatch.setattr(dock, "_browse", lambda home: b)
    monkeypatch.setattr(cli, "_browse_latest", lambda: "0.6.0")
    assert cli.doctor_browse(SimpleNamespace(home=tmp_path)) == 1
    out = capsys.readouterr().out
    assert "connected: Chrome" in out and "problem   The address uses port 19981" in out and "browse 0.6.0 is out" in out
    b["problems"] = []
    monkeypatch.setattr(cli, "_browse_latest", lambda: None)
    assert cli.doctor_browse(SimpleNamespace(home=tmp_path)) == 0
