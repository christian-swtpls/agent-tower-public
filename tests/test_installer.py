import pytest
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


def test_opencode_install_roundtrip_keeps_the_users_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(installer, "binary", lambda: "/path with spaces/bin/agent-tower")
    from agent_tower import config
    monkeypatch.setattr(config, "load_config", lambda: config.Config())
    home = tmp_path / "opencode"
    home.mkdir()
    user = {"$schema": "https://opencode.ai/config.json", "model": "opencode/big-pickle",
            "mcp": {"mine": {"type": "local", "command": ["my-mcp"]}}}
    (home / "opencode.json").write_text(json.dumps(user))
    assert installer.opencode_home() == home.resolve()
    installer.configure_opencode("install", dry_run=True)
    assert not (home / "plugins").exists() and json.loads((home / "opencode.json").read_text()) == user

    assert installer.configure_opencode("install") == 0
    plugin = home / "plugins" / installer.OPENCODE_PLUGIN
    text = plugin.read_text()
    assert installer.OPENCODE_PLUGIN_MARKER in text
    assert 'const BIN = "/path with spaces/bin/agent-tower"' in text and "__AGENT_TOWER_BIN__" not in text
    data = json.loads((home / "opencode.json").read_text())
    assert data["mcp"]["mine"] == user["mcp"]["mine"] and data["model"] == user["model"]
    assert data["mcp"]["agent-tower"] == {"type": "local", "command": ["/path with spaces/bin/agent-tower", "mcp"],
                                          "enabled": True}
    assert list(home.glob("opencode.json.bak-agent-tower-*"))
    assert not (home / "AGENTS.md").exists()   # opencode falls back to ~/.claude/CLAUDE.md
    installed = (home / "opencode.json").read_text()
    installer.configure_opencode("install")
    assert (home / "opencode.json").read_text() == installed and plugin.read_text() == text

    installer.configure_opencode("uninstall")
    assert not plugin.exists()
    assert json.loads((home / "opencode.json").read_text()) == user


def test_opencode_rules_go_into_an_existing_global_agents_md_only(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from agent_tower import config
    monkeypatch.setattr(config, "load_config", lambda: config.Config())
    home = tmp_path / "opencode"
    home.mkdir()
    (home / "AGENTS.md").write_text("# mine\n")
    installer.configure_opencode("install", mcp=False)
    text = (home / "AGENTS.md").read_text()
    assert text.startswith("# mine") and installer.BEGIN in text
    installer.configure_opencode("uninstall", mcp=False)
    assert (home / "AGENTS.md").read_text().strip() == "# mine"


def test_opencode_leaves_a_jsonc_config_and_someone_elses_plugin_alone(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from agent_tower import config
    monkeypatch.setattr(config, "load_config", lambda: config.Config())
    home = tmp_path / "opencode"
    (home / "plugins").mkdir(parents=True)
    (home / "opencode.jsonc").write_text('{ // mine\n "model": "x" }\n')
    (home / "AGENTS.md").write_text("# mine\n")
    # not an error (the entrypoint would log one at every start), and the rest still happens
    assert installer.configure_opencode("install") == 0
    assert not (home / "opencode.json").exists()
    assert "add the agent-tower MCP server there by hand" in capsys.readouterr().out
    assert installer.BEGIN in (home / "AGENTS.md").read_text()
    other = home / "plugins" / installer.OPENCODE_PLUGIN
    other.write_text("export const Mine = async () => ({})\n")
    installer.configure_opencode("uninstall")
    assert other.exists()


@pytest.mark.parametrize("text", ['{"mcp": null}', '{"mcp": ["x"]}', "[1, 2]", "null", "not json"])
def test_opencode_refuses_a_config_it_cannot_merge_without_a_traceback(tmp_path, monkeypatch, capsys, text):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from agent_tower import config
    monkeypatch.setattr(config, "load_config", lambda: config.Config())
    home = tmp_path / "opencode"
    home.mkdir()
    (home / "opencode.json").write_text(text)
    (home / "AGENTS.md").write_text("# mine\n")
    assert installer.configure_opencode("install") == 1
    assert (home / "opencode.json").read_text() == text                 # untouched
    assert "MCP left unchanged" in capsys.readouterr().err
    assert (home / "plugins" / installer.OPENCODE_PLUGIN).exists()     # the rest still installed
    assert installer.BEGIN in (home / "AGENTS.md").read_text()


ENTRYPOINT = installer.Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh"


def _chrome_snippet() -> str:
    text = ENTRYPOINT.read_text()
    start = text.index('python3 - "$opencode_home" <<\'PY\'')
    body = text[text.index("\n", start) + 1:]
    return body[:body.index("\nPY\n")]


def _run_snippet(home, path="/usr/bin:/bin"):
    import subprocess
    import sys
    # PATH without browse unless a test puts one there: the machine's own must not decide the result
    return subprocess.run([sys.executable, "-", str(home)], input=_chrome_snippet(), capture_output=True, text=True,
                          env={"PATH": path})


def test_entrypoint_adds_the_chrome_mcp_to_opencode_json_with_a_backup(tmp_path):
    home = tmp_path / "opencode"
    assert _run_snippet(home).returncode == 0                           # none yet: created
    first = json.loads((home / "opencode.json").read_text())
    assert first["mcp"]["chrome-devtools"]["command"][0] == "chrome-devtools-mcp"
    (home / "opencode.json").write_text(json.dumps({"model": "m", "mcp": {"mine": {"type": "local", "command": ["x"]}}}))
    assert _run_snippet(home).returncode == 0
    data = json.loads((home / "opencode.json").read_text())
    assert data["model"] == "m" and set(data["mcp"]) == {"mine", "chrome-devtools"}
    assert len(list(home.glob("opencode.json.bak-agent-tower-*"))) == 1
    assert _run_snippet(home).returncode == 0 and len(list(home.glob("opencode.json.bak-*"))) == 1   # no change
    assert not list(home.glob("*.tmp-agent-tower"))


def test_entrypoint_adds_the_browse_mcp_when_browse_is_installed(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "browse").write_text("#!/bin/sh\n")
    (bin_dir / "browse").chmod(0o755)
    home = tmp_path / "opencode"
    assert _run_snippet(home, f"{bin_dir}:/usr/bin:/bin").returncode == 0
    data = json.loads((home / "opencode.json").read_text())
    assert data["mcp"]["browse"]["command"] == ["browse", "mcp"] and "chrome-devtools" in data["mcp"]


def test_entrypoint_leaves_an_opencode_jsonc_alone(tmp_path):
    home = tmp_path / "opencode"
    home.mkdir()
    (home / "opencode.jsonc").write_text("{ // mine\n}\n")
    assert _run_snippet(home).returncode == 0
    assert not (home / "opencode.json").exists()
    (home / "opencode.json").write_text('{"mcp": null}')
    r = _run_snippet(home)
    assert r.returncode != 0 and "expected a JSON object" in r.stderr
    assert (home / "opencode.json").read_text() == '{"mcp": null}'


def test_opencode_plugin_exports_only_the_plugin():
    # opencode calls every exported function of a plugin file as a plugin.
    import re
    exports = re.findall(r"^export\s+(?:const|function|async function|default)\s*(\w*)", installer.OPENCODE_PLUGIN_SRC
                         .read_text(), re.M)
    assert exports == ["AgentTower"]
