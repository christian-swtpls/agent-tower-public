"""docker/tower_update.py: live tree layout, which services restart, image-only changes, stale live code."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tu(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("tower_update", ROOT / "docker" / "tower_update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = tmp_path / "home/.local/share/agent-tower"
    image = tmp_path / "opt/agent-tower"
    image_browser = tmp_path / "opt/browser-tmux"
    home = tmp_path / "home"
    for name, value in (("HOME", home), ("BASE", base), ("CODE", base / "code"), ("LIVE", base / "live"),
                        ("REF_FILE", base / "live-ref"), ("FOLLOW_FILE", home / ".config/agent-tower/tower-follow"),
                        ("AUTO_STAMP", base / "auto-checked"), ("PLAN_FILE", base / "update-plan.json"),
                        ("HELD_SINCE", base / "auto-held-since"),
                        ("IMAGE", image), ("IMAGE_BROWSER", image_browser), ("STATE", tmp_path / "state")):
        monkeypatch.setattr(module, name, value)
    # Every path the module writes must point into tmp_path: a missed one (FOLLOW_FILE was) pins the real tower
    # to whatever tag a test switched to, and its hourly update then follows that pin.
    real = [name for name, value in vars(module).items() if isinstance(value, Path) and not value.is_relative_to(tmp_path)]
    assert not real, f"tower_update paths outside tmp_path in tests: {real}"
    # The image: the repo as it was built, laid out like /opt.
    (image / "src/src/agent_tower").mkdir(parents=True)
    (image / "src/src/agent_tower/app.py").write_text("v1")
    (image / "src/pyproject.toml").write_text("deps")
    (image / "src/uv.lock").write_text("lock")
    (image / "docker").mkdir()
    for name, text in (("entrypoint.sh", "e"), ("run-forever.sh", "r"), ("svc.sh", "s"), ("tool-shim.sh", "t"),
                       ("agent-wrapper.sh", "w"), ("Caddyfile", "c1"), ("tower_seed.py", "seed1"),
                       ("tower_update.py", "up1"), ("tower-link", "l"), ("first-run.md", "f")):
        (image / "docker" / name).write_text(text)
    (image / "COMMIT").write_text("v0.4-abc")
    image_browser.mkdir(parents=True)
    for name, text in (("window_bar.py", "wb1"), ("window-bar.html", "h1"), ("attach-session.sh", "a1"),
                       ("terminal.html", "ttyd")):
        (image_browser / name).write_text(text)
    # The checkout: same as the image to start with.
    code = base / "code"
    (code / "src/agent_tower").mkdir(parents=True)
    (code / "src/agent_tower/app.py").write_text("v1")
    (code / "browser/tests").mkdir(parents=True)
    for name, text in (("window_bar.py", "wb1"), ("window-bar.html", "h1"), ("attach-session.sh", "a1")):
        (code / "browser" / name).write_text(text)
    (code / "docker").mkdir()
    for name in ("entrypoint.sh", "run-forever.sh", "svc.sh", "tool-shim.sh", "agent-wrapper.sh", "Caddyfile",
                 "tower_seed.py", "tower_update.py", "tower-link", "first-run.md"):
        (code / "docker" / name).write_text((image / "docker" / name).read_text())
    (code / "docker/tmux.conf").write_text(Path("/etc/tmux.conf").read_text() if Path("/etc/tmux.conf").exists() else "")
    (code / "pyproject.toml").write_text("deps")
    (code / "uv.lock").write_text("lock")
    restarted = []
    monkeypatch.setattr(module, "restart", restarted.append)
    monkeypatch.setattr(module, "checkout", lambda ref: "abc1234")
    module.restarted = restarted
    module.tmux_conf_exists = Path("/etc/tmux.conf").exists()
    return module


def test_no_change_restarts_nothing(tu):
    if not tu.tmux_conf_exists:
        pytest.skip("needs /etc/tmux.conf to compare against")
    assert tu.main(["v0.4"]) == 0
    assert tu.restarted == []
    live = tu.LIVE
    assert (live / "browser/terminal.html").read_text() == "ttyd"      # ttyd's page comes from the image
    assert not (live / "browser/tests").exists()
    assert (live / "image-id").read_text() == "v0.4-abc"
    assert tu.REF_FILE.read_text().strip() == "v0.4"


def test_only_changed_services_restart(tu, monkeypatch):
    monkeypatch.setattr(tu, "image_mismatches", lambda: [])
    code = tu.CODE
    (code / "browser/window-bar.html").write_text("h2")
    (code / "src/agent_tower/app.py").write_text("v2")
    assert tu.main(["v0.5"]) == 0
    assert tu.restarted == ["window-bar", "tower"]
    tu.restarted.clear()
    (code / "docker/Caddyfile").write_text("c2")
    (code / "browser/attach-session.sh").write_text("a2")
    assert tu.main(["v0.6"]) == 0
    assert tu.restarted == ["terminal", "caddy"]
    tu.restarted.clear()
    assert tu.main(["--rollback"]) == 0
    assert not tu.LIVE.exists()
    assert sorted(tu.restarted) == ["caddy", "terminal", "tower", "window-bar"]


def test_image_only_change_switches_nothing(tu):
    (tu.CODE / "uv.lock").write_text("new deps")
    assert tu.main(["v0.9"]) == 1
    assert not tu.LIVE.exists() and tu.restarted == []
    assert "uv.lock" in tu.image_mismatches()


def test_startup_changes_do_not_hold_the_code_back(tu, capsys):
    (tu.CODE / "docker/entrypoint.sh").write_text("e2")
    (tu.CODE / "docker/agent-wrapper.sh").write_text("w2")
    (tu.CODE / "browser/window-bar.html").write_text("h2")
    assert tu.main(["v0.9"]) == 0
    assert tu.restarted == ["window-bar"]
    assert (tu.LIVE / "docker/agent-wrapper.sh").read_text() == "w2"
    last = capsys.readouterr().err.splitlines()[-1]                    # the line Tower control shows
    assert "now on v0.9" in last and "next image: docker/entrypoint.sh, docker/agent-wrapper.sh" in last


def test_wrapper_is_not_deferred_once_the_image_runs_the_live_one(tu):
    (tu.CODE / "docker/agent-wrapper.sh").write_text("w2")
    assert "docker/agent-wrapper.sh" in tu.deferred_changes()
    (tu.IMAGE / "docker/agent-wrapper.sh").write_text((ROOT / "docker/agent-wrapper.sh").read_text())
    assert "docker/agent-wrapper.sh" not in tu.deferred_changes()


def test_image_level(tu):
    level = tu.CODE / "docker/image-level"
    level.write_text("1\n")                                            # images without the file are level 1
    assert tu.image_mismatches() == []
    level.write_text("2\n")
    assert tu.main(["v0.9"]) == 1 and not tu.LIVE.exists()
    (tu.IMAGE / "docker/image-level").write_text("3\n")                # a newer image runs older code
    assert tu.image_mismatches() == []


@pytest.mark.parametrize("env,expected", [
    (None, "ghcr.io/christian-swtpls/agent-tower-public:v0.9.0"),
    ("ghcr.io/acme/tower:v0.4.0", "ghcr.io/acme/tower:v0.9.0"),
    ("localhost:5000/tower", "localhost:5000/tower:v0.9.0"),
    ("ghcr.io/acme/tower:v0.4.0@sha256:ab", "ghcr.io/acme/tower:v0.9.0"),
])
def test_refusal_names_the_image_to_set(tu, monkeypatch, capsys, env, expected):
    monkeypatch.setattr(tu, "REPO", "christian-swtpls/agent-tower-public")
    monkeypatch.delenv("TOWER_IMAGE", raising=False)
    if env:
        monkeypatch.setenv("TOWER_IMAGE", env)
    monkeypatch.setattr(tu, "git", lambda *a, **k: "v0.9.0" if a[0] == "describe" else "")
    (tu.CODE / "uv.lock").write_text("new deps")
    assert tu.main(["master"]) == 1
    err = capsys.readouterr().err
    assert f"set the image to {expected} (" in err and "Nothing switched" in err


def test_sysinfo_has_the_same_blocking_files(tu):
    from agent_tower import sysinfo
    assert sysinfo.BLOCKING == tu.BLOCKING


def test_drop_stale_live_code(tu, monkeypatch):
    monkeypatch.setattr(tu, "image_mismatches", lambda: [])
    assert tu.main(["v0.5"]) == 0
    assert tu.main(["--drop-stale"]) == 0 and tu.LIVE.exists()        # same image: kept
    (tu.IMAGE / "COMMIT").write_text("v0.6-def")                        # container started on a newer image
    assert tu.main(["--drop-stale"]) == 0 and not tu.LIVE.exists()


def test_shell_scripts_parse():
    for name in ("svc.sh", "tool-shim.sh", "agent-wrapper.sh", "entrypoint.sh"):
        subprocess.run(["bash", "-n", str(ROOT / "docker" / name)], check=True)


@pytest.fixture
def auto(tu, tmp_path, monkeypatch):
    """tower-update --auto with the network and the switch stubbed out."""
    monkeypatch.delenv("TOWER_REF", raising=False)
    monkeypatch.setattr(tu, "FOLLOW_FILE", tmp_path / "tower-follow")
    monkeypatch.setattr(tu, "AUTO_STAMP", tmp_path / "auto-checked")
    tu.switched = []
    monkeypatch.setattr(tu, "switch", lambda ref: tu.switched.append(ref) or 0)
    monkeypatch.setattr(tu, "resolve", lambda ref: ("refs/tags/v0.5.0", "def456"))
    monkeypatch.setattr(tu, "HELD_SINCE", tmp_path / "auto-held-since")
    monkeypatch.setattr(tu, "web_work", lambda **k: [])
    monkeypatch.setattr(tu, "changed_files", lambda *a: [])
    return tu


def test_auto_follows_latest_by_default_and_hourly(auto):
    assert auto.auto(now=1000) == 0 and auto.switched == ["latest"]
    auto.auto(now=1000 + 60)                         # within the hour: no new check
    assert auto.switched == ["latest"]


def test_auto_skips_when_already_running_it(auto):
    auto.LIVE.mkdir(parents=True)
    (auto.LIVE / "commit").write_text("def456\n")
    auto.auto()
    assert auto.switched == []


def test_auto_image_commit_counts_as_running(auto, monkeypatch):
    monkeypatch.setattr(auto, "resolve", lambda ref: ("refs/tags/v0.4", "abc"))   # image COMMIT is v0.4-abc
    auto.auto()
    assert auto.switched == []


def test_follow_off_and_tower_ref_win(auto, monkeypatch):
    auto.follow("off")
    auto.auto()
    assert auto.switched == []
    auto.follow("v0.9.1")
    auto.auto()
    assert auto.switched == ["v0.9.1"]
    monkeypatch.setenv("TOWER_REF", "v0.4")         # the entrypoint's own hourly loop follows TOWER_REF
    auto.AUTO_STAMP.unlink()
    auto.auto()
    assert auto.switched == ["v0.9.1"]


def test_latest_release_picks_highest_version(tu, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(("git", "-C", str(repo), *a), check=True, capture_output=True)
    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x")
    for tag in ("v0.7.9", "v0.7.10", "v0.10.0-rc1", "v0.8", "latest-ish"):
        run("tag", tag)
    monkeypatch.setattr(tu, "CODE", repo)
    assert tu.latest_release() == "v0.7.10"


def test_manual_switch_and_rollback_are_not_undone(auto, monkeypatch):
    monkeypatch.setattr(auto, "rollback", lambda: 0)
    auto.main(["v0.4.2"])                            # a tag chosen by hand pins the tower
    assert auto.FOLLOW_FILE.read_text().strip() == "v0.4.2"
    auto.main(["--rollback"])
    assert auto.followed() is None                   # rollback: automatic updates off
    auto.switched.clear()
    auto.auto()
    assert auto.switched == []
    auto.main(["latest"])                            # and back to following releases
    assert auto.followed() == "latest"


def test_live_copy_records_the_version_latest_resolved_to(tu, monkeypatch):
    monkeypatch.setattr(tu, "image_mismatches", lambda: [])
    run = lambda *a: subprocess.run(("git", "-C", str(tu.CODE), *a), check=True, capture_output=True)
    run("init", "-q")
    run("add", "-A")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x")
    run("tag", "v0.7.11")
    assert tu.main(["latest"]) == 0
    assert (tu.LIVE / "version").read_text().strip() == "v0.7.11"   # not "latest", which is only what it follows
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "y")
    assert tu.main(["master"]) == 0                                   # a branch: no tag, so the commit
    assert (tu.LIVE / "version").read_text().strip() == run("rev-parse", "--short", "HEAD").stdout.decode().strip()


def _git(code, *args):
    return subprocess.run(("git", "-C", str(code), *args), check=True, capture_output=True, text=True).stdout.strip()


def _commit(code, message, files):
    for rel, text in files.items():
        (code / rel).write_text(text)
    _git(code, "add", "-A")
    _git(code, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", message)
    return _git(code, "rev-parse", "HEAD")


@pytest.fixture
def repo(tu, monkeypatch):
    """The checkout as a git repo: v0.4.0 is the image, later commits are releases the tower hasn't got."""
    code = tu.CODE
    _git(code, "init", "-q", "-b", "master")
    base = _commit(code, "the image", {})
    _git(code, "tag", "v0.4.0")
    (tu.IMAGE / "COMMIT").write_text(f"v0.4.0-{base}")
    monkeypatch.setattr(tu, "fetch", lambda: None)
    return code


def test_plan_splits_code_changes_from_image_changes(tu, repo):
    _commit(repo, "Voice in the running session (#56)", {"browser/window_bar.py": "wb2"})
    _commit(repo, "Dagu in the tower image (#31)", {"docker/entrypoint.sh": "e2"})
    _commit(repo, "docs only", {"README.md": "x"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, "work", {"src/agent_tower/app.py": "v2"})
    _git(repo, "checkout", "-q", "master")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "feature",
         "-m", "Merge pull request #57 from x/feature", "-m", "Cron items on the home pane")
    _git(repo, "tag", "v0.5.0")
    plan = tu.plan(check_image=False)
    assert plan["running"]["image"] == "v0.4.0" and plan["running"]["follows_releases"]
    code = plan["code"]
    assert code["newest"] == "v0.5.0" and code["behind"] and code["blocked_by"] == []
    # Only what tower-update brings, newest first; a merged PR is listed by its title.
    assert [c["subject"] for c in code["changes"]] == ["Cron items on the home pane (#57)",
                                                       "Voice in the running session (#56)"]
    image = plan["image"]
    assert image["behind"] and not image["required"]
    assert [(f["path"], [c["subject"] for c in f["changes"]]) for f in image["files"]] == \
        [("docker/entrypoint.sh", ["Dagu in the tower image (#31)"])]
    assert json.loads(json.dumps(plan)) == plan


def test_plan_marks_a_required_image(tu, repo):
    _commit(repo, "Needs the new image", {"docker/image-level": "2\n"})
    _git(repo, "tag", "v0.5.0")
    plan = tu.plan(check_image=False)
    assert plan["code"]["blocked_by"] == ["docker/image-level"]
    assert plan["image"]["required"] and plan["image"]["files"][0]["path"] == "docker/image-level"


def test_plan_up_to_date(tu, repo):
    plan = tu.plan(check_image=False)
    assert not plan["code"]["behind"] and plan["code"]["changes"] == [] and plan["code"]["not_in_release"] == 0
    assert not plan["image"]["behind"] and plan["image"]["files"] == []


def test_plan_counts_branch_commits_the_release_lacks(tu, repo):
    _commit(repo, "released", {"browser/window_bar.py": "wb2"})
    _git(repo, "tag", "v0.5.0")
    _git(repo, "checkout", "-q", "-b", "feature", "v0.4.0")
    branch = _commit(repo, "unreleased", {"src/agent_tower/app.py": "v2"})
    monkeypatch_live = tu.LIVE
    monkeypatch_live.mkdir(parents=True)
    (monkeypatch_live / "commit").write_text(branch + "\n")
    plan = tu.plan(check_image=False)
    assert plan["code"]["behind"] and plan["code"]["not_in_release"] == 1
    assert [c["subject"] for c in plan["code"]["changes"]] == ["released"]


def test_a_changed_opencode_plugin_lists_the_servers_that_still_run_the_old_one(tu, tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    for tree, text in ((old, "v1"), (new, "v2")):
        (tree / "src/agent_tower").mkdir(parents=True)
        (tree / "src/agent_tower/opencode2_plugin.js").write_text("same")
        (tree / "src/agent_tower/opencode_plugin.js").write_text(text)
    assert tu.plugin_changed(old, new) and not tu.plugin_changed(old, old)
    proc = tmp_path / "proc"
    for pid, argv, env in (("40", [b"/x/bin/opencode", b"serve", b"--port", b"1"], b"TMUX_PANE=%4"),
                           ("12", [b"/x/bin/opencode", b"serve"], b"HOME=/h"),
                           ("50", [b"/x/bin/opencode", b"--server", b"u"], b"TMUX_PANE=%5"),
                           ("60", [b"bash", b"serve"], b"TMUX_PANE=%6")):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "cmdline").write_bytes(b"\0".join(argv) + b"\0")
        (proc / pid / "environ").write_bytes(env + b"\0")
    (proc / "self").mkdir()
    assert tu.opencode_servers(str(proc)) == [(12, "no pane"), (40, "%4")]


def test_web_app_change_restarts_the_web_app(tu, monkeypatch):
    monkeypatch.setattr(tu, "image_mismatches", lambda: [])
    (tu.CODE / "src/agent_tower/web_app").mkdir()
    (tu.CODE / "src/agent_tower/web_app/server.mjs").write_text("s1")
    assert tu.main(["v0.5"]) == 0
    assert tu.restarted == ["tower", "web-app"]   # the window bar starts it again while the start page is "web"
    tu.restarted.clear()
    (tu.CODE / "src/agent_tower/app.py").write_text("v2")
    assert tu.main(["v0.6"]) == 0
    assert tu.restarted == ["tower"]


def test_auto_holds_while_a_web_tab_works_then_goes_ahead_after_a_day(auto, monkeypatch):
    """A web-app restart ends its OpenCode server, with every shell and turn of the web tabs (a watcher died so)."""
    monkeypatch.setattr(auto, "changed_files", lambda old, new, *paths: ["src/agent_tower/web_app/shell.html"])
    monkeypatch.setattr(auto, "web_work", lambda **k: ["shell: bash /tmp/watch.sh"])
    assert auto.auto(now=1000) == 0 and auto.switched == [] and auto.HELD_SINCE.exists()
    auto.AUTO_STAMP.unlink()
    auto.auto(now=1000 + 23 * 3600)
    assert auto.switched == []
    auto.AUTO_STAMP.unlink()
    auto.auto(now=1000 + 25 * 3600)                  # a day on hold: update anyway
    assert auto.switched == ["latest"] and not auto.HELD_SINCE.exists()


def test_auto_does_not_hold_when_the_web_app_keeps_running(auto, monkeypatch):
    monkeypatch.setattr(auto, "web_work", lambda **k: ["shell: bash /tmp/watch.sh"])   # changed_files: nothing web
    auto.auto(now=1000)
    assert auto.switched == ["latest"]


def test_web_work_finds_shells_under_the_web_apps_opencode_only(tu, tmp_path):
    def proc(pid, ppid, *argv):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (d / "stat").write_text(f"{pid} (x y) S {ppid} 0 0")
    proc(10, 1, "/usr/bin/node", "/live/src/agent_tower/web_app/server.mjs")
    proc(11, 10, "/x/bin/opencode", "serve", "--port", "47811")
    proc(12, 11, "/cache/opencode-pty", "daemon")
    proc(13, 12, "bash", "/tmp/watch.sh")
    proc(14, 12, "/bin/bash")                                     # an interactive terminal: always there
    proc(15, 12, "-bash")
    proc(16, 12, "bash", "-l", "-i")
    proc(20, 1, "/x/bin/opencode", "serve", "--port", "40000")   # a terminal tab's own server: not restarted
    proc(21, 20, "/cache/opencode-pty", "daemon")
    proc(22, 21, "bash", "-c", "sleep 99")
    assert tu.web_work(str(tmp_path), db=tmp_path / "none.db") == ["shell: bash /tmp/watch.sh"]


def test_web_work_counts_turns_of_web_tabs_not_of_tmux_tabs(tu, tmp_path):
    import sqlite3
    d = tmp_path / "p"
    for pid, ppid, argv in ((10, 1, ["node", "/l/web_app/server.mjs"]), (11, 10, ["/x/opencode", "serve"])):
        (d / str(pid)).mkdir(parents=True)
        (d / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (d / str(pid) / "stat").write_text(f"{pid} (x) S {ppid} 0")
    db = tmp_path / "tower.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE agents (key, session_id, parent_key, title, ended_at, status, last_activity_at, tmux_pane)")
    conn.executemany("INSERT INTO agents VALUES (?,?,?,?,?,?,?,?)", [
        ("ses_web", "ses_web", None, "web tab", None, "working", 2990, None),
        ("ses_web/a", "ses_web", "ses_web", "its subagent", None, "waiting", 2990, None),
        ("ses_tmux", "ses_tmux", None, "tmux tab", None, "working", 2990, "%3"),        # its own server: not ended
        ("ses_tmux/a", "ses_tmux", "ses_tmux", "tmux subagent", None, "working", 2990, None),
        ("ses_old", "ses_old", None, "old", None, "working", 10, None),              # no activity for 30 min
    ])
    conn.commit(); conn.close()
    assert tu.web_work(str(d), db=db, now=3000) == ["turn: web tab", "turn: its subagent"]
