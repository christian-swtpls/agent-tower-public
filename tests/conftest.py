import functools

import pytest

from agent_tower import db, prices, sysinfo
from agent_tower.config import Config


@pytest.fixture(autouse=True)
def tower_paths(tmp_path, monkeypatch):
    """sysinfo.Paths() defaults to the real tower (~/.local/share/agent-tower, /opt/agent-tower): the TUI's release
    check read the real live copy and wrote the real release-check.json. Tests get a tmp tower instead."""
    monkeypatch.setattr(sysinfo, "Paths", functools.partial(
        sysinfo.Paths, home=tmp_path / "tower-home", base=tmp_path / "tower-home/.local/share/agent-tower",
        image_root=tmp_path / "tower-image"))
    # OpenCode 2's folder (opencode2.py): never the real config, which every live OpenCode 2 tab reloads on a write
    monkeypatch.setenv("AGENT_TOWER_OPENCODE2_HOME", str(tmp_path / "two"))
    # browse (dock.py's My Chrome): never the real relay; test_dock.py gives a stand-in where it needs one
    monkeypatch.setenv("TOWER_BROWSE", "off")
    # cron jobs (cron.py): never the real ~/.config/agent-tower/jobs.toml
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    # the Tower's default agent (opencode2.default_agent): OpenCode where OpenCode 2 is installed, as on this machine
    # perhaps; Claude here so tests don't depend on it (tests of the default unset it)
    monkeypatch.setenv("AGENT_TOWER_DEFAULT_AGENT", "claude")
    monkeypatch.setenv("AGENT_TOWER_PLANNING", "1")   # the plan tests; planning's own tests switch it off
    # opencode's model catalog (prices.py): never the real ~/.cache/opencode/models.json
    monkeypatch.setattr(prices, "OPENCODE_MODELS", tmp_path / "opencode-models.json")
    monkeypatch.setattr(prices, "_catalog", [None, {}])


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_HOME", str(tmp_path))
    return Config(home=tmp_path, log_watch=[])  # never read real training logs in tests


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.db)
    yield c
    c.close()


def hook(ev, sid="s1", **kw):
    return {"hook_event_name": ev, "session_id": sid, "cwd": "/home/u/proj", "transcript_path": "/t.jsonl", **kw}
