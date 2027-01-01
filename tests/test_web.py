"""The web app (web.py): the start page setting, what its server is given, the window bar's keeper and redirect,
tower-update restarting it."""
import argparse
import json
import sys
from http import HTTPStatus
from pathlib import Path

import pytest

from agent_tower import opencode2, web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "browser"))
import window_bar  # noqa: E402


def test_start_page_defaults_to_terminal_and_keeps_a_choice(cfg):
    assert web.start_page() == "terminal"
    web.set_start_page("web")
    assert web.start_page() == "web"
    assert json.loads((cfg.home / "web-app.json").read_text()) == {"start": "web"}
    web.set_start_page("terminal")
    assert web.start_page() == "terminal"
    with pytest.raises(ValueError):
        web.set_start_page("tmux")


def test_a_broken_setting_is_the_terminal(cfg):
    (cfg.home / "web-app.json").write_text("not json")
    assert web.start_page() == "terminal"
    (cfg.home / "web-app.json").write_text('{"start": "nonsense"}')
    assert web.start_page() == "terminal"


def test_cli_on_off_status(cfg, capsys):
    assert web.cli(cfg, argparse.Namespace(action="on")) == 0
    assert web.start_page() == "web"
    assert web.cli(cfg, argparse.Namespace(action="status")) == 0
    assert '"start": "web"' in capsys.readouterr().out
    assert web.cli(cfg, argparse.Namespace(action="off")) == 0
    assert web.start_page() == "terminal"


def test_server_gets_the_towers_opencode_config_and_database(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(opencode2, "binary", lambda: "/x/opencode")
    monkeypatch.setattr(opencode2, "prepare", lambda: (opencode2.home() / "run").mkdir(parents=True, exist_ok=True))
    env = web.environment("/x/browser")
    assert env["OPENCODE_CONFIG_DIR"] == str(tmp_path / "two" / "config")   # conftest: AGENT_TOWER_OPENCODE2_HOME
    assert env["OPENCODE_DB"] == str(opencode2.database())
    assert env["AGENT_TOWER_OPENCODE_BIN"] == "/x/opencode"
    assert env["AGENT_TOWER_WEB_HOME"].endswith("/web")
    from agent_tower import web_tabs
    assert env["AGENT_TOWER_WEB_TABS"] == str(web_tabs._file())   # the file the rest of the Tower reads
    assert env["AGENT_TOWER_WEB_PREFIX"] == "/web" and env["AGENT_TOWER_BROWSER"] == "/x/browser"
    assert env["AGENT_TOWER_PAGE_SECRET"] == opencode2.page_secret()   # shares the terminal tabs' assets port


def test_no_opencode_no_server(cfg, monkeypatch, capsys):
    monkeypatch.setattr(opencode2, "binary", lambda: None)
    monkeypatch.setattr(web.shutil, "which", lambda name: "/usr/bin/node")
    assert web.serve() == 1
    assert "not installed" in capsys.readouterr().err


# ---- the window bar ----

@pytest.fixture
def bar(tmp_path, monkeypatch):
    monkeypatch.setattr(window_bar, "WEB_SETTING", tmp_path / "web-app.json")
    monkeypatch.setattr(window_bar, "WEB_LOG", tmp_path / "web-app.log")
    spawned, killed = [], []
    monkeypatch.setattr(window_bar, "_spawn", lambda args, log: spawned.append(args))
    monkeypatch.setattr(window_bar.os, "kill", lambda pid, sig: killed.append(pid))
    keeper = window_bar.WebAppKeeper()
    return keeper, spawned, killed


def test_keeper_starts_the_app_only_for_the_web_start_page(bar, monkeypatch):
    keeper, spawned, killed = bar
    monkeypatch.setattr(keeper, "running", lambda: False)
    keeper.check()
    assert spawned == []
    window_bar.WEB_SETTING.write_text('{"start": "web"}')
    keeper.check()
    assert spawned and spawned[0][:3] == ["agent-tower", "web", "serve"]
    keeper.check()   # a start that did not come up is retried later, not every pass
    assert len(spawned) == 1


def test_keeper_stops_the_app_for_the_terminal_start_page(bar, monkeypatch):
    keeper, spawned, killed = bar
    monkeypatch.setattr(keeper, "running", lambda: True)
    window_bar.WEB_LOG.with_suffix(".pid").write_text("4242")
    keeper.check()
    assert killed == [4242] and spawned == []


def test_start_page_setting_from_tower_control(bar, monkeypatch):
    monkeypatch.setattr(window_bar, "update_state", lambda: {"start": "web" if window_bar.web_start() else "terminal"})
    monkeypatch.setattr(window_bar.WebAppKeeper, "check", lambda self: None)
    status, body = window_bar.set_web_start("web")
    assert status == HTTPStatus.OK and body["start"] == "web" and window_bar.web_start()
    status, _ = window_bar.set_web_start("tmux")
    assert status == HTTPStatus.BAD_REQUEST and window_bar.web_start()


def test_web_app_files_restart_the_app_on_update():
    import importlib.util
    spec = importlib.util.spec_from_file_location("tower_update_web", ROOT / "docker" / "tower_update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "src/agent_tower/web_app" in module.WEB_APP_FILES
    assert "src/agent_tower/opencode2_page.js" in module.WEB_APP_FILES


def test_terminal_address_is_kept_without_a_value():
    from urllib.parse import parse_qs
    assert "terminal" in parse_qs("terminal", keep_blank_values=True)   # /?terminal (the sidebar's link)
    assert "terminal" not in parse_qs("terminal")                       # why keep_blank_values is needed
