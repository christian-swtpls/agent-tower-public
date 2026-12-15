import json

from agent_tower import installer


def test_install_preserves_user_hooks_and_uninstall_removes_only_ours(tmp_path):
    p = tmp_path / "settings.json"
    user = {"model": "opus", "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "touch /x"}]}]}}
    p.write_text(json.dumps(user))
    installer.install(p, mcp=False, claude_md=tmp_path / 'CLAUDE.md', skills_dir=tmp_path / 'skills')
    installer.install(p, mcp=False, claude_md=tmp_path / 'CLAUDE.md', skills_dir=tmp_path / 'skills')  # idempotent
    s = json.loads(p.read_text())
    assert s["model"] == "opus"
    groups = {g.get("matcher"): g["hooks"] for g in s["hooks"]["PreToolUse"]}
    assert groups[installer.OTHER_TOOLS][0]["async"] is True
    assert "async" not in groups[installer.OWN_TOOLS][0]  # sync: MCP server resolves caller from it
    assert groups["*"] == [{"type": "command", "command": "touch /x"}]
    assert "async" not in s["hooks"]["SessionStart"][0]["hooks"][0]
    assert set(installer.EVENTS) <= set(s["hooks"])
    post = {g.get("matcher"): g["hooks"] for g in s["hooks"]["PostToolUse"]}
    assert post[installer.NOT_EXIT_PLAN][0]["async"] is True
    assert "async" not in post[installer.EXIT_PLAN_TOOLS][0]   # sync: its output reaches the agent
    installer.uninstall(p, mcp=False, claude_md=tmp_path / 'CLAUDE.md', skills_dir=tmp_path / 'skills')
    assert json.loads(p.read_text()) == user


def test_exit_plan_matchers_split_the_tools():
    import re
    assert re.search(installer.EXIT_PLAN_TOOLS, "ExitPlanMode")
    assert not re.search(installer.NOT_EXIT_PLAN, "ExitPlanMode")
    for other in ("Bash", "TodoWrite", "ExitPlanModeX", "mcp__x__ExitPlanMode"):
        assert re.search(installer.NOT_EXIT_PLAN, other) and not re.search(installer.EXIT_PLAN_TOOLS, other)


def test_install_into_empty_settings(tmp_path):
    p = tmp_path / "settings.json"
    installer.install(p, mcp=False, claude_md=tmp_path / 'CLAUDE.md', skills_dir=tmp_path / 'skills')
    assert set(installer.EVENTS) == set(json.loads(p.read_text())["hooks"])
    installer.uninstall(p, mcp=False, claude_md=tmp_path / 'CLAUDE.md', skills_dir=tmp_path / 'skills')
    assert json.loads(p.read_text()) == {}


def test_codex_install_roundtrip_preserves_other_hooks(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(installer, "binary", lambda: "/path with spaces/bin/agent-tower")
    path = tmp_path / "hooks.json"
    user = {"description": "My hooks", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "echo agent-tower hook --codex"},
    ]}]}}
    path.write_text(json.dumps(user))
    installer.configure_codex("install", mcp=False, dry_run=True)
    assert json.loads(path.read_text()) == user
    installer.configure_codex("install", mcp=False)
    installed = path.read_text()
    installer.configure_codex("install", mcp=False)
    assert path.read_text() == installed
    hooks = json.loads(installed)["hooks"]
    assert set(hooks) == set(installer.CODEX_EVENTS)
    assert all(installer.is_codex_hook(groups[-1]["hooks"][0]) for groups in hooks.values())
    assert hooks["Stop"][:1] == user["hooks"]["Stop"]
    installer.configure_codex("uninstall", mcp=False)
    assert json.loads(path.read_text()) == user


def test_claude_md_block_follows_the_reporting_setting(tmp_path, monkeypatch):
    from agent_tower import config
    monkeypatch.setattr(config, "load_config", lambda: config.Config())
    md = tmp_path / "CLAUDE.md"
    assert installer.install_claude_md(md) == "updated"
    assert "agent_set_tab" in md.read_text() and "agent_register" not in md.read_text()
    monkeypatch.setattr(config, "load_config", lambda: config.Config(reporting=True))
    assert installer.install_claude_md(md) == "updated" and "agent_register" in md.read_text()


def test_claude_md_block_roundtrip(tmp_path, monkeypatch):
    from agent_tower import config
    monkeypatch.setattr(config, "load_config", lambda: config.Config(reporting=True))
    md = tmp_path / "CLAUDE.md"
    md.write_text("# Mine\n\nkeep me\n")
    assert installer.install_claude_md(md) == "updated"
    assert installer.install_claude_md(md) == "unchanged"
    t = md.read_text()
    assert t.startswith("# Mine") and t.count(installer.BEGIN) == 1 and "agent_register" in t
    installer.uninstall_claude_md(md)
    assert md.read_text() == "# Mine\n\nkeep me\n"


def test_claude_md_created_and_removed_when_only_ours(tmp_path):
    md = tmp_path / "CLAUDE.md"
    installer.install_claude_md(md)
    installer.uninstall_claude_md(md)
    assert not md.exists()


def test_skills_symlinked_and_removed(tmp_path):
    names = installer.install_skills(tmp_path)
    assert "tower-supervisor" in names and (tmp_path / "tower-supervisor").is_symlink()
    assert (tmp_path / "tower-supervisor" / "SKILL.md").read_text().startswith("---")
    (tmp_path / "mine").mkdir()            # a user's own skill is never touched
    installer.uninstall_skills(tmp_path)
    assert not (tmp_path / "tower-supervisor").exists() and (tmp_path / "mine").exists()


def test_statusline_installed_only_when_none_is_set_and_removed_only_if_ours(tmp_path):
    kw = dict(mcp=False, claude_md=tmp_path / 'CLAUDE.md', skills_dir=tmp_path / 'skills')
    p = tmp_path / "settings.json"
    installer.install(p, **kw)
    assert json.loads(p.read_text())["statusLine"]["command"].endswith("agent-tower statusline")
    installer.uninstall(p, **kw)
    assert "statusLine" not in json.loads(p.read_text())
    mine = {"statusLine": {"type": "command", "command": "~/my-line.sh"}}
    p.write_text(json.dumps(mine))
    installer.install(p, **kw)
    assert json.loads(p.read_text())["statusLine"] == mine["statusLine"]
    installer.uninstall(p, **kw)
    assert json.loads(p.read_text()) == mine
