"""OpenCode web as the Tower's default agent (opencode2.default_agent, window_bar.default_agent, cron, delegate.sh)."""
import sys
from pathlib import Path

from agent_tower import cron, opencode2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "browser"))
import window_bar  # noqa: E402


def no_choice(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENT_TOWER_DEFAULT_AGENT")
    monkeypatch.setenv("AGENT_TOWER_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setattr("agent_tower.config.CONFIG_FILE", tmp_path / "none.toml")


def test_opencode_when_installed_else_claude(monkeypatch, tmp_path):
    no_choice(monkeypatch, tmp_path)
    monkeypatch.setattr(opencode2, "binary", lambda: "/x/opencode")
    assert opencode2.default_agent() == "opencode"
    monkeypatch.setattr(opencode2, "binary", lambda: None)
    assert opencode2.default_agent() == "claude"


def test_config_or_env_picks_another_but_never_a_missing_opencode(monkeypatch, tmp_path):
    no_choice(monkeypatch, tmp_path)
    (tmp_path / "none.toml").write_text('default_agent = "codex"\n')
    monkeypatch.setattr(opencode2, "binary", lambda: "/x/opencode")
    assert opencode2.default_agent() == "codex"
    monkeypatch.setenv("AGENT_TOWER_DEFAULT_AGENT", "opencode")
    monkeypatch.setattr(opencode2, "binary", lambda: None)
    assert opencode2.default_agent() == "claude"


def test_new_patrols_get_the_default_older_ones_stay_claude(monkeypatch, tmp_path):
    path = tmp_path / "jobs.toml"
    path.write_text('[[job]]\nname = "old"\nwhen = "@daily"\nprompt = "x"\n')   # from before: no agent = Claude
    monkeypatch.setattr(opencode2, "default_agent", lambda: "opencode")
    assert cron.add_job("new", "@daily", "look", path=path)["ok"]
    assert cron.add_job("old", "@hourly", "replaced", path=path)["ok"]
    assert cron.add_job("claude-resume", "@daily", "go", session="0f8b7a3c-1d2e-4f5a-9b8c-7d6e5f4a3b2c", path=path)["ok"]
    assert cron.add_job("mine", "@daily", "go", agent="claude", path=path)["ok"]
    agents = {j.name: j.agent for j in cron.load_jobs(path)[0]}
    assert agents == {"old": "claude", "new": "opencode", "claude-resume": "claude", "mine": "claude"}


def test_the_new_tab_form_opens_on_it(monkeypatch, tmp_path):
    no_choice(monkeypatch, tmp_path)
    monkeypatch.setattr(window_bar, "TOWER_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(window_bar.resume, "OPENCODE2", tmp_path / "two")
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: None)
    assert window_bar.default_agent() == "claude"
    binary = tmp_path / "two/app/bin/opencode"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    assert window_bar.default_agent() == "opencode"
    (tmp_path / "none.toml").write_text('default_agent = "claude"\n')
    assert window_bar.default_agent() == "claude"


def test_delegate_follows_it():
    script = (ROOT / "skills/delegate/scripts/delegate.sh").read_text()
    assert "agent=${DELEGATE_AGENT:-$(agent-tower default-agent" in script
