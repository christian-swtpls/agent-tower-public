import json
import subprocess

from agent_tower import sysinfo
from agent_tower.tui import SystemScreen, Tower


def paths(tmp_path):
    p = sysinfo.Paths(home=tmp_path / "home", base=tmp_path / "home/.local/share/agent-tower",
                      image_root=tmp_path / "image")
    (p.image_root).mkdir(parents=True)
    (p.image_root / "COMMIT").write_text("v0.6.0-0179f7f67257fa8b8b1a4026fd6ea53e2ddbe094\n")
    p.base.mkdir(parents=True)
    return p


def fake_ls_remote(monkeypatch, tags, calls=None):
    real = sysinfo._out

    def out(*args, **kw):
        if args[:2] == ("git", "ls-remote"):
            if calls is not None:
                calls.append(args)
            return "\n".join(f"abc\trefs/tags/{t}" for t in tags)
        if args[:1] == ("claude",):
            return None
        return real(*args, **kw)
    monkeypatch.setattr(sysinfo, "_out", out)


def test_running_code_prefers_live_copy_built_on_this_image(tmp_path):
    p = paths(tmp_path)
    assert sysinfo.running_code(p) == {"image": "v0.6.0", "image_commit": "0179f7f67257fa8b8b1a4026fd6ea53e2ddbe094",
                                       "live": None, "version": None, "ref": "v0.6.0"}
    (p.base / "live").mkdir()
    (p.base / "live/image-id").write_text("v0.6.0-0179f7f67257fa8b8b1a4026fd6ea53e2ddbe094")
    (p.base / "live-ref").write_text("v0.6.1\n")
    assert sysinfo.running_code(p)["ref"] == "v0.6.1"
    (p.base / "live/image-id").write_text("v0.5.0-deadbeef")   # built on another image: dropped at start
    assert sysinfo.running_code(p)["ref"] == "v0.6.0"


def test_release_check_finds_update_and_is_cached(tmp_path, monkeypatch):
    p = paths(tmp_path)
    calls = []
    fake_ls_remote(monkeypatch, ["v0.5.9", "v0.10.0", "v0.6.1", "nightly"], calls)
    r = sysinfo.latest_release(p, 1000.0, current="v0.6.0")
    assert r["latest"] == "v0.10.0" and r["update"] is True and r["needs_image"] is None   # no code checkout
    sysinfo.latest_release(p, 1000.0 + 60, current="v0.6.0")
    assert len(calls) == 1                                       # cached within the hour
    assert sysinfo.update_notice(p) == "↑ v0.10.0"
    sysinfo.latest_release(p, 1000.0 + 120, current="v0.10.0")  # ran tower-update: check again
    assert len(calls) == 2
    assert sysinfo.update_notice(p) is None


def test_update_notice_hidden_when_running_code_moved_on(tmp_path):
    p = paths(tmp_path)
    p.release_cache.write_text(json.dumps({"update": True, "latest": "v0.7.0", "current": "v0.5.0"}))
    assert sysinfo.update_notice(p) is None      # cache was written for another running version


def test_needs_image_compares_image_only_files(tmp_path):
    p = paths(tmp_path)
    code = p.base / "code"
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    g = lambda *a, cwd=upstream: subprocess.run(("git", *a), cwd=cwd, check=True, capture_output=True)
    g("init", "-q")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
    (upstream / "src.py").write_text("x")
    g("add", ".")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "b")
    g("tag", "v0.6.0", "HEAD~1")
    g("tag", "v0.6.1")
    (upstream / "uv.lock").write_text("deps")
    g("add", ".")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c")
    g("tag", "v0.7.0")
    subprocess.run(("git", "clone", "-q", str(upstream), str(code)), check=True)
    assert sysinfo.needs_image(p, "v0.6.0", "v0.6.1") is False
    assert sysinfo.needs_image(p, "v0.6.0", "v0.7.0") is True


def test_collect_lists_skills_memory_and_seed(tmp_path, monkeypatch):
    p = paths(tmp_path)
    fake_ls_remote(monkeypatch, ["v0.6.0"])
    monkeypatch.setattr(sysinfo, "ACCESS_CHECKS", {})
    skill_repo = tmp_path / "skills-repo/skills/deploy"
    skill_repo.mkdir(parents=True)
    (skill_repo / "SKILL.md").write_text("---\nname: deploy\n---\n")
    (p.claude / "skills").mkdir(parents=True)
    (p.claude / "skills/deploy").symlink_to(skill_repo)
    (p.claude / "skills/mine").mkdir()
    (p.claude / "skills/mine/SKILL.md").write_text("x")
    (p.claude / "skills/not-a-skill").mkdir()
    mem = p.claude / "projects" / (str(p.home).replace("/", "-") + "-work") / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- [a](a.md)")
    (mem / "a.md").write_text("a")
    (p.seeds / "me__seed").mkdir(parents=True)
    rows = sysinfo.collect(p, now=1000.0)
    by = {(r.section, r.item): r for r in rows}
    assert by[("tower", "running")].detail == "image code"
    assert by[("tower", "latest release")].detail == "v0.6.0 · up to date"
    assert by[("skills", "deploy")].detail.endswith("skills-repo/skills")
    assert by[("skills", "mine")].detail == "local"
    assert ("skills", "not-a-skill") not in by
    assert by[("memory", "work")].detail == "1 memories"
    assert by[("seed", "me/seed")].level == "warn"       # not a git checkout
    assert "TOWER" in sysinfo.render_text(rows)


async def test_system_tab_toggles_and_blocks_agent_keys(conn, cfg, monkeypatch):
    monkeypatch.setattr(sysinfo, "collect", lambda *a, **k: [sysinfo.Row("tower", "update v9.9.9", "run: x", None, "warn")])
    monkeypatch.setattr(sysinfo, "latest_release", lambda *a, **k: {})
    app = Tower(cfg)
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.press("y")
        await pilot.pause()
        assert isinstance(app.screen, SystemScreen)
        assert app.check_action("kill", ()) is False
        await pilot.pause(0.2)
        svg = app.export_screenshot()
        assert "v9.9.9" in svg and "System" in svg
        await pilot.press("y")
        await pilot.pause()
        assert not isinstance(app.screen, SystemScreen)
        assert app.check_action("kill", ()) is True


def test_image_row_says_when_image_is_behind(tmp_path, monkeypatch):
    p = paths(tmp_path)
    (p.base / "live").mkdir()
    (p.base / "live/image-id").write_text("v0.6.0-0179f7f67257fa8b8b1a4026fd6ea53e2ddbe094")
    (p.base / "live-ref").write_text("v0.7.0")
    fake_ls_remote(monkeypatch, ["v0.6.0", "v0.7.0"])
    monkeypatch.setattr(sysinfo, "needs_image", lambda p, a, b: False)
    rows = {r.item: r for r in sysinfo.code_rows(p, 1000.0, True)}
    assert rows["image"].level == "info" and "v0.7.0 released" in rows["image"].detail
    assert rows["latest release"].detail == "v0.7.0 · up to date"      # the code itself is current
    monkeypatch.setattr(sysinfo, "needs_image", lambda p, a, b: True)
    rows = {r.item: r for r in sysinfo.code_rows(p, 1000.0 + RELEASE_LATER, True)}
    assert rows["image"].level == "warn" and "needs a new image" in rows["image"].detail


def test_image_row_plain_when_image_is_newest(tmp_path, monkeypatch):
    p = paths(tmp_path)
    fake_ls_remote(monkeypatch, ["v0.6.0"])
    rows = {r.item: r for r in sysinfo.code_rows(p, 1000.0, True)}
    assert rows["image"].detail == "v0.6.0" and rows["image"].level == "ok"


RELEASE_LATER = sysinfo.RELEASE_CHECK_S + 1


def test_running_code_shows_the_version_not_latest(tmp_path, monkeypatch):
    """live-ref says what was asked for ("latest"); the release check must compare the tag that runs."""
    p = paths(tmp_path)
    (p.base / "live").mkdir()
    (p.base / "live/image-id").write_text("v0.6.0-0179f7f67257fa8b8b1a4026fd6ea53e2ddbe094")
    (p.base / "live-ref").write_text("latest\n")
    (p.base / "live/version").write_text("v0.7.11\n")
    rc = sysinfo.running_code(p)
    assert (rc["live"], rc["version"], rc["ref"]) == ("latest", "v0.7.11", "v0.7.11")
    fake_ls_remote(monkeypatch, ["v0.7.11", "v0.7.14"])
    monkeypatch.setattr(sysinfo, "needs_image", lambda p, a, b: False)
    monkeypatch.delenv("TOWER_REF", raising=False)
    rows = {r.item: r for r in sysinfo.code_rows(p, 1000.0, True)}
    assert rows["running"].detail == "v0.7.11 (tower-update, follows latest)"
    assert "comes by itself within the hour" in rows["update v0.7.14"].detail


def test_live_copy_without_version_file_finds_its_tag(tmp_path):
    p = paths(tmp_path)
    code = p.base / "code"
    code.mkdir()
    g = lambda *a: subprocess.run(("git", "-C", str(code), *a), check=True, capture_output=True, text=True)
    g("init", "-q")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
    g("tag", "v0.7.11")
    commit = g("rev-parse", "HEAD").stdout.strip()
    (p.base / "live").mkdir()
    (p.base / "live/commit").write_text(commit + "\n")
    assert sysinfo.live_version(p, "latest") == "v0.7.11"
    g("tag", "-d", "v0.7.11")
    assert sysinfo.live_version(p, "latest") == commit[:7]


def test_old_seed_checkout_is_not_the_seed(tmp_path):
    p = paths(tmp_path)
    for name in ("me__old-seed", "me__seed"):
        (p.seeds / name).mkdir(parents=True)
    p.seed_state.parent.mkdir(parents=True)
    p.seed_state.write_text("me/seed:seed\n")
    assert sysinfo.seed_dirs(p) == [p.seeds / "me__seed"]
    rows = {r.item: r for r in sysinfo.seed_rows(p)}
    assert rows["me/old-seed"].level == "info" and "no longer pulled" in rows["me/old-seed"].detail
    p.seed_state.write_text("me/gone\n")                 # current seed not cloned: show them all
    assert len(sysinfo.seed_dirs(p)) == 2
