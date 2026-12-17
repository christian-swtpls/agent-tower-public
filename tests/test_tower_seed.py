"""docker/tower_seed.py: seed parsing, skill links, memory import and a full seed with git/gh stubbed out."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ts(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TOWER_WORK", str(tmp_path / "home" / "work"))
    spec = importlib.util.spec_from_file_location("tower_seed", ROOT / "docker" / "tower_seed.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "HOME", tmp_path / "home")
    monkeypatch.setattr(module, "STATE", tmp_path / "home" / ".config/agent-tower/seed")
    monkeypatch.setattr(module, "SEEDS", tmp_path / "home" / ".local/share/tower-seed")
    monkeypatch.setattr(module, "SKILL_DIRS", (tmp_path / "home/.claude/skills", tmp_path / "home/.codex/skills"))
    monkeypatch.setattr(module, "WORKFLOWS", tmp_path / "home/.config/agent-tower/workflows")
    return module


def test_parse_spec(ts):
    assert ts.parse_spec("org/repo") == ("org/repo", "", "")
    assert ts.parse_spec("org/repo:seeds/x/") == ("org/repo", "seeds/x", "")
    assert ts.parse_spec("org/repo:seed@v1.2") == ("org/repo", "seed", "v1.2")
    assert ts.parse_spec("org/repo@develop") == ("org/repo", "", "develop")
    for bad in ("repo", "org/", "a/b/c"):
        with pytest.raises(ValueError):
            ts.parse_spec(bad)


def test_project_dir(ts):
    assert ts.project_dir(Path("/home/user/work")).name == "-home-user-work"


def test_link_skills_and_memory(ts, tmp_path):
    repo = tmp_path / "skills-repo"
    (repo / "skills/alpha").mkdir(parents=True)
    (repo / "skills/alpha/SKILL.md").write_text("x")
    (repo / "skills/not-a-skill").mkdir()
    assert ts.link_skills(repo) == ["alpha"]
    assert ts.link_skills(repo) == ["alpha"]   # idempotent
    for target in ts.SKILL_DIRS:
        assert (target / "alpha").resolve() == (repo / "skills/alpha").resolve()

    memory = tmp_path / "mem"
    memory.mkdir()
    for name in ("MEMORY.md", "a.md", "README.md"):
        (memory / name).write_text(name)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "a.md").write_text("learned since")
    assert ts.import_memory(memory, dest) == 1          # MEMORY.md only: a.md kept, README skipped
    assert (dest / "a.md").read_text() == "learned since"
    assert not (dest / "README.md").exists()


def test_full_seed(ts, tmp_path, monkeypatch):
    calls = []

    def fake_run(*args, cwd=None):
        calls.append(args)
        if args[:3] == ("gh", "repo", "clone"):
            repo, dest = args[3], Path(args[4])
            assert "--branch" not in args
            (dest / ".git").mkdir(parents=True)
            if repo == "o/seeds":
                seed = dest / "s"
                (seed / "memory").mkdir(parents=True)
                (seed / "memory/MEMORY.md").write_text("- index")
                (seed / "CLAUDE.md").write_text("# workspace")
                (seed / "tower-seed.toml").write_text(
                    'claude_md = "CLAUDE.md"\nmemory = "memory"\n[git]\nemail = "me@x"\n'
                    '[[repos]]\nrepo = "o/code"\n[[repos]]\nrepo = "o/app"\ndir = "web"\n'
                    '[[skills]]\nrepo = "o/skills"\n')
            if repo == "o/skills":
                (dest / "skills/beta").mkdir(parents=True)
                (dest / "skills/beta/SKILL.md").write_text("x")
        return True
    monkeypatch.setattr(ts, "run", fake_run)

    assert ts.main(["o/seeds:s"]) == 0
    work = ts.WORK
    assert (work / "code/.git").is_dir() and (work / "web/.git").is_dir()
    assert (work / "CLAUDE.md").read_text() == "# workspace"
    assert (ts.project_dir(work) / "memory/MEMORY.md").exists()
    assert (ts.SKILL_DIRS[0] / "beta").exists()
    assert ("git", "config", "--global", "user.email", "me@x") in calls
    assert ts.STATE.read_text().strip() == "o/seeds:s"

    calls.clear()
    assert ts.main(["--update"]) == 0
    assert not any(c[:3] == ("git", "config", "--global") for c in calls)   # identity only on the first seed
    assert any(c[:2] == ("git", "-C") for c in calls)                         # updates instead of clones
    assert ("tower-update", "--auto") in calls                                # the tower's code follows releases


def test_local_seed(ts, tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    (seed / "memory").mkdir(parents=True)
    (seed / "memory/MEMORY.md").write_text("- index")
    (seed / "CLAUDE.md").write_text("# local workspace")
    (seed / "tower-seed.toml").write_text('claude_md = "CLAUDE.md"\nmemory = "memory"\n')
    calls = []
    monkeypatch.setattr(ts, "run", lambda *args, cwd=None: calls.append(args) or True)
    assert ts.is_local(str(seed)) and ts.is_local("./seed") and not ts.is_local("org/repo")
    assert ts.main([str(seed)]) == 0
    assert (ts.WORK / "CLAUDE.md").read_text() == "# local workspace"
    assert not any(c[:3] == ("gh", "repo", "clone") for c in calls)   # nothing to clone for the seed itself


def test_skill_globs_and_never_overwrite_links(ts, tmp_path):
    repo = tmp_path / "market"
    for plugin, skill in (("a", "one"), ("b", "two"), ("b", "three")):
        (repo / "plugins" / plugin / "skills" / skill).mkdir(parents=True)
        (repo / "plugins" / plugin / "skills" / skill / "SKILL.md").write_text("x")
    (repo / ".claude/skills/own").mkdir(parents=True)
    (repo / ".claude/skills/own/SKILL.md").write_text("x")
    assert ts.link_skills(repo, "plugins/*/skills") == ["one", "three", "two"]
    assert ts.link_skills(repo, ".claude/skills") == ["own"]
    assert ts.link_skills(repo, "nowhere/*") == []

    claude_skills = ts.SKILL_DIRS[0]
    other = tmp_path / "other/one"
    other.mkdir(parents=True)
    (claude_skills / "one").unlink()
    (claude_skills / "one").symlink_to(other)          # same name from another source: kept
    (claude_skills / "two").unlink()
    (claude_skills / "two").symlink_to(tmp_path / "gone")   # dangling: replaced
    (claude_skills / "three").unlink()
    (claude_skills / "three").mkdir()                  # a real folder: kept
    ts.link_skills(repo, "plugins/*/skills")
    assert (claude_skills / "one").resolve() == other.resolve()
    assert (claude_skills / "two").resolve() == (repo / "plugins/b/skills/two").resolve()
    assert not (claude_skills / "three").is_symlink()


def test_workflows_follow_the_repo_and_never_replace_a_file(ts, tmp_path):
    folder = tmp_path / "repo/workflows"
    folder.mkdir(parents=True)
    for name in ("deploy.yaml", "check.yaml", "README.md"):
        (folder / name).write_text("steps: []")
    ts.WORKFLOWS.mkdir(parents=True)
    (ts.WORKFLOWS / "check.yaml").write_text("the user's own")
    assert ts.link_workflows(tmp_path / "repo", "workflows/") == ["deploy"]
    assert (ts.WORKFLOWS / "check.yaml").read_text() == "the user's own"
    (folder / "deploy.yaml").rename(folder / "release.yaml")
    elsewhere = ts.WORKFLOWS / "other.yaml"
    elsewhere.symlink_to(tmp_path / "not-mounted/other.yaml")
    assert ts.link_workflows(tmp_path / "repo", "workflows") == ["release"]
    assert not (ts.WORKFLOWS / "deploy.yaml").is_symlink() and elsewhere.is_symlink()
    assert ts.link_workflows(tmp_path / "repo", "nowhere") == []


def test_merge_settings_never_overwrites(ts, tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "x", "extraKnownMarketplaces": {"m": {"autoUpdate": False}}}))
    ts.merge_settings(path, {"model": "y", "env": {"A": "1"},
                             "extraKnownMarketplaces": {"m": {"autoUpdate": True, "source": {"repo": "o/m"}}}})
    assert json.loads(path.read_text()) == {
        "model": "x", "env": {"A": "1"},
        "extraKnownMarketplaces": {"m": {"autoUpdate": False, "source": {"repo": "o/m"}}}}
    path.write_text("not json")
    ts.merge_settings(path, {"a": 1})
    assert path.read_text() == "not json"


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


def test_update_real_git(ts, tmp_path):
    """update() against a real local origin: fast-forward, tags, local changes and user branches are respected."""
    origin, up, clone = tmp_path / "origin.git", tmp_path / "up", tmp_path / "clone"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(up), cwd=tmp_path)
    (up / "f").write_text("1")
    git("add", "f", cwd=up); git("commit", "-qm", "1", cwd=up); git("tag", "v1", cwd=up)
    git("push", "-q", "--tags", "origin", "HEAD:main", cwd=up)
    git("clone", "-q", str(origin), str(clone), cwd=tmp_path)

    def push(text):
        (up / "f").write_text(text)
        git("commit", "-qam", text, cwd=up)
        git("push", "-q", "origin", "HEAD:main", cwd=up)

    push("2")
    assert ts.update(clone, switch=True) and (clone / "f").read_text() == "2"       # fast-forward
    assert ts.update(clone, "v1", switch=True) and (clone / "f").read_text() == "1"  # pinned to a tag
    assert ts.update(clone, "main", switch=True) and (clone / "f").read_text() == "2"  # back to the branch
    (clone / "f").write_text("mine")
    push("3")
    assert not ts.update(clone, switch=True) and (clone / "f").read_text() == "mine"  # local change kept
    git("checkout", "-q", "f", cwd=clone)
    git("checkout", "-q", "-b", "feature", cwd=clone)
    assert ts.update(clone, "main", switch=False)                                      # user's branch: left alone
    assert (clone / "f").read_text() == "2"
    assert subprocess.run(["git", "-C", str(clone), "branch", "--show-current"], capture_output=True,
                          text=True).stdout.strip() == "feature"


class FakeClaude:
    """Stands in for git/gh/claude: clones write files from `repos`, the claude CLI keeps plugin state."""

    def __init__(self, ts, tmp_path, repos):
        self.ts, self.repos, self.calls = ts, repos, []
        self.markets, self.installed, self.branches = {}, set(), {}
        self.market_dir = tmp_path / "markets"

    def write(self, repo, dest):
        for rel, text in self.repos.get(repo, {}).items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(text)

    def run(self, *args, cwd=None):
        self.calls.append(args)
        if args[:3] == ("gh", "repo", "clone"):
            dest = Path(args[4])
            (dest / ".git").mkdir(parents=True)
            self.branches[args[4]] = args[-1] if "--branch" in args else "main"
            self.write(args[3], dest)
        elif args[:2] == ("git", "-C") and "merge" in args:     # an update brings in whatever the repo has now
            dest = Path(args[2])
            repo = next(r for r in self.repos if dest.name == r.split("/")[1] or dest.name == r.replace("/", "__"))
            self.write(repo, dest)
        elif args[:4] == ("claude", "plugin", "marketplace", "add"):
            name = args[4].split("/")[1]
            self.markets[args[4]] = name
        elif args[:4] == ("claude", "plugin", "marketplace", "update"):
            pass
        elif args[:3] == ("claude", "plugin", "install"):
            self.installed.add(args[3])
        return True

    def output(self, *args):
        self.calls.append(args)
        if args[:2] == ("git", "-C"):
            if "status" in args:
                return ""
            if "--abbrev-ref" in args:
                return self.branches.get(args[2], "main")
            return None   # no tags
        if args[:4] == ("claude", "plugin", "marketplace", "list"):
            out = []
            for repo, name in self.markets.items():
                location = self.market_dir / name
                (location / ".claude-plugin").mkdir(parents=True, exist_ok=True)
                (location / ".claude-plugin/marketplace.json").write_text(json.dumps(
                    {"plugins": [{"name": n} for n in self.repos[repo]["plugins"]]}))
                out.append({"name": name, "repo": repo, "installLocation": str(location)})
            return json.dumps(out)
        if args[:3] == ("claude", "plugin", "list"):
            return json.dumps([{"id": i} for i in sorted(self.installed)])
        return None


def test_seed_v2_two_repo_project(ts, tmp_path, monkeypatch):
    """Repo skills from .claude/skills, skills reused from a [[repos]] clone, plugins from a private marketplace,
    refs; the hourly update picks up a new repo skill and a new plugin, and never overwrites."""
    toml = (
        '[[repos]]\nrepo = "o/backend"\nskills = ".claude/skills"\nworkflows = "workflows"\nref = "develop"\n'
        '[[repos]]\nrepo = "o/tools"\n'
        '[[skills]]\nrepo = "o/tools"\npath = "plugins/*/skills"\n'
        '[[plugins]]\nmarketplace = "o/claude-plugins"\ninstall = ["*"]\nauto_update = true\n')
    fake = FakeClaude(ts, tmp_path, {
        "o/seed": {"tower-seed.toml": toml},
        "o/backend": {".claude/skills/deploy/SKILL.md": "x", "workflows/deploy.yaml": "steps: []"},
        "o/tools": {"plugins/p/skills/lint/SKILL.md": "x"},
        "o/claude-plugins": {"plugins": ["alpha"]},
    })
    monkeypatch.setattr(ts, "run", fake.run)
    monkeypatch.setattr(ts, "output", fake.output)
    settings = ts.HOME / ".claude/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "keep"}))

    assert ts.main(["o/seed@v2"]) == 0
    clones = [c for c in fake.calls if c[:3] == ("gh", "repo", "clone")]
    assert [c[3] for c in clones] == ["o/seed", "o/backend", "o/tools"]          # o/tools cloned once
    assert clones[0][-2:] == ("--branch", "v2") and clones[1][-2:] == ("--branch", "develop")
    skills = ts.SKILL_DIRS[0]
    assert (skills / "deploy").resolve() == (ts.WORK / "backend/.claude/skills/deploy").resolve()
    assert (ts.WORKFLOWS / "deploy.yaml").resolve() == (ts.WORK / "backend/workflows/deploy.yaml").resolve()
    assert (skills / "lint").resolve() == (ts.WORK / "tools/plugins/p/skills/lint").resolve()
    assert fake.installed == {"alpha@claude-plugins"}
    assert json.loads(settings.read_text()) == {"model": "keep", "extraKnownMarketplaces": {"claude-plugins": {
        "source": {"source": "github", "repo": "o/claude-plugins"}, "autoUpdate": True}}}

    # Upstream grows: a new repo skill and a new plugin.
    fake.repos["o/backend"][".claude/skills/migrate/SKILL.md"] = "x"
    fake.repos["o/claude-plugins"]["plugins"].append("beta")
    fake.calls.clear()
    assert ts.main(["--update"]) == 0
    assert (skills / "migrate").exists()
    assert fake.installed == {"alpha@claude-plugins", "beta@claude-plugins"}
    assert ("claude", "plugin", "marketplace", "add", "o/claude-plugins") not in fake.calls
    assert not any(c[:3] == ("gh", "repo", "clone") for c in fake.calls)
    # o/tools is a plain [[repos]] entry with no skills key: never updated, even though [[skills]] reuses it
    assert not any(c[:3] == ("git", "-C", str(ts.WORK / "tools")) and "merge" in c for c in fake.calls)
