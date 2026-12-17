#!/usr/bin/env python3
"""tower-seed: set up a workspace in a tower from a seed, so Claude knows the project from its first prompt.

A seed is a folder in a git repo with a tower-seed.toml:

    claude_md = "CLAUDE.md"          # copied to ~/work/CLAUDE.md (the workspace guide)
    memory = "memory"                # *.md imported once into the workspace's Claude memory (existing files kept)
    [git]                            # optional global git identity
    name = "..."
    email = "..."
    [[repos]]                        # cloned to ~/work/<dir> if missing, dir defaults to the repo name
    repo = "org/name"
    dir = "name"
    ref = "develop"                  # optional branch or tag to clone
    skills = ".claude/skills"        # optional: link the repo's own skills (glob allowed); the clone is then
                                     # fast-forwarded hourly, but only when clean and on that branch
    workflows = "workflows"          # optional, the same for Dagu workflows (docs/dagu.md): the *.yaml in that folder
    [[skills]]                       # cloned to ~/work/<dir> (or reuses a [[repos]] clone) and kept updated;
    repo = "org/skills"              # every folder with a SKILL.md under path (default skills/ or the root)
    path = "plugins/*/skills"        # is linked into ~/.claude/skills and ~/.codex/skills
    ref = "v1"
    [[plugins]]                      # a Claude plugin marketplace: added, plugins installed (user scope)
    marketplace = "org/plugins"
    install = ["*"]                  # or a list of plugin names
    auto_update = true               # extraKnownMarketplaces.<name>.autoUpdate in ~/.claude/settings.json

A seed is declarative: it says what to clone, link and install, and never runs commands of its own. Plugins, hooks
and MCP servers are code, so trusting a seed means trusting its repos. Nothing that exists is overwritten: clones
with local changes, links to other folders and settings keys already set are kept.

Usage:
    tower-seed org/repo[:path][@ref] seed from that repo (gh must be logged in); remembered for --update
    tower-seed /opt/seed             seed from a folder in the container (a starter repo's seed/, mounted)
    tower-seed --update              pull the seed, skill repos and the workspace guide again (hourly from the entrypoint)
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

HOME = Path.home()
WORK = Path(os.environ.get("TOWER_WORK", HOME / "work"))
STATE = HOME / ".config" / "agent-tower" / "seed"
SEEDS = HOME / ".local" / "share" / "tower-seed"
WORKFLOWS = HOME / ".config" / "agent-tower" / "workflows"
SKILL_DIRS = (HOME / ".claude" / "skills", HOME / ".codex" / "skills")


def log(message: str) -> None:
    print(f"[tower-seed] {message}", file=sys.stderr)


def run(*args: str, cwd: Path | None = None) -> bool:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        log(f"{' '.join(args)}: {result.stderr.strip() or result.stdout.strip()}")
    return result.returncode == 0


def output(*args: str) -> str | None:
    """stdout of a query command, or None if it failed (failures of queries are not logged)."""
    result = subprocess.run(args, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def parse_spec(spec: str) -> tuple[str, str, str]:
    """"org/repo:path@ref" -> ("org/repo", "path", "ref"); path and ref are optional."""
    rest, _, ref = spec.partition("@")
    repo, _, path = rest.partition(":")
    if repo.count("/") != 1 or not all(repo.split("/")):
        raise ValueError(f"not an org/repo: {spec!r}")
    return repo, path.strip("/"), ref


def project_dir(folder: Path) -> Path:
    """Claude Code keeps a folder's memory under ~/.claude/projects/<path with / and . as ->/memory."""
    return HOME / ".claude" / "projects" / str(folder).replace("/", "-").replace(".", "-")


def clone(repo: str, dest: Path, ref: str = "") -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    return run("gh", "repo", "clone", repo, str(dest), "--", "-q", *(["--branch", ref] if ref else []))


def update(dest: Path, ref: str = "", *, switch: bool) -> bool:
    """Bring an existing clone to the latest ref without losing anything: a clone with local changes is skipped,
    and only fast-forwards happen. switch=False leaves a clone the user moved to another branch alone."""
    git = ("git", "-C", str(dest))
    if output(*git, "status", "--porcelain"):
        log(f"{dest}: local changes, not updated")
        return False
    if not run(*git, "fetch", "-q", "--tags", "origin"):
        return False
    if ref and output(*git, "rev-parse", "-q", "--verify", f"refs/tags/{ref}^{{commit}}"):
        if not switch and output(*git, "rev-parse", "--abbrev-ref", "HEAD") != "HEAD":
            return True   # the user checked out a branch: theirs now
        return run(*git, "checkout", "-q", "--detach", f"refs/tags/{ref}")
    current = output(*git, "rev-parse", "--abbrev-ref", "HEAD")
    branch = ref or current
    if not branch or branch == "HEAD":
        return True       # detached, no branch to follow
    if branch != current:
        if not switch:
            return True
        if not run(*git, "checkout", "-q", branch):
            return False
    return run(*git, "merge", "--ff-only", "-q", f"origin/{branch}")


def clone_or_update(repo: str, dest: Path, ref: str = "", *, switch: bool = True) -> bool:
    if (dest / ".git").is_dir():
        return update(dest, ref, switch=switch)
    return clone(repo, dest, ref)


def skill_folders(root: Path, pattern: str = "") -> list[Path]:
    """Folders with a SKILL.md: directly under each folder matching pattern (a glob relative to root), or by
    default under skills/ (or the root)."""
    if pattern:
        bases = sorted(p for p in root.glob(pattern.strip("/")) if p.is_dir())
    else:
        bases = [root / "skills" if (root / "skills").is_dir() else root]
    return [p for base in bases for p in sorted(base.iterdir()) if (p / "SKILL.md").is_file()]


def link_workflows(root: Path, folder: str) -> list[str]:
    """Link each workflow (*.yaml in that folder) to where the tower's Dagu looks. A file or link of the same name from
    somewhere else is kept; a link whose workflow is gone from the repo is removed."""
    source = root / folder.strip("/")
    WORKFLOWS.mkdir(parents=True, exist_ok=True)
    for link in WORKFLOWS.iterdir():
        if link.is_symlink() and not link.exists() and link.readlink().parent == source:
            link.unlink()
    names = []
    for file in sorted(source.glob("*.yaml")):
        link = WORKFLOWS / file.name
        if not link.exists() and not link.is_symlink():
            link.symlink_to(file)
        elif link.resolve() != file.resolve():
            log(f"workflow {file.stem}: {link} is already there, kept")
            continue
        names.append(file.stem)
    return names


def link_skills(root: Path, pattern: str = "") -> list[str]:
    """Link each skill folder into the skill dirs. A link that already points elsewhere (another repo's skill of
    the same name, or a real folder) is kept; only links to folders that no longer exist are replaced."""
    names = []
    for folder in skill_folders(root, pattern):
        for target in SKILL_DIRS:
            target.mkdir(parents=True, exist_ok=True)
            link = target / folder.name
            if link.is_symlink() and not link.exists():
                link.unlink()   # dangling
            if not link.exists() and not link.is_symlink():
                link.symlink_to(folder)
            elif link.resolve() != folder.resolve():
                log(f"skill {folder.name}: {link} already points to {link.resolve()}, kept")
                continue
        names.append(folder.name)
    return names


def merge_settings(path: Path, keys: dict) -> None:
    """Add keys to a JSON settings file, recursing into objects; keys already set are never changed."""
    def merge(into: dict, new: dict) -> bool:
        changed = False
        for key, value in new.items():
            if key not in into:
                into[key] = value
                changed = True
            elif isinstance(into[key], dict) and isinstance(value, dict):
                changed |= merge(into[key], value)
        return changed
    try:
        settings = json.loads(path.read_text()) if path.is_file() else {}
    except json.JSONDecodeError:
        log(f"{path} is not valid JSON, not changed")
        return
    if merge(settings, keys):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, indent=2) + "\n")


def claude_json(*args: str) -> list | dict | None:
    text = output("claude", *args, "--json")
    try:
        return json.loads(text) if text else None
    except json.JSONDecodeError:
        return None


def apply_plugins(item: dict) -> None:
    """Add a plugin marketplace (user scope), install the plugins it names that aren't installed yet, and turn on
    auto-update. Run again, it refreshes the marketplace and installs plugins added to it since."""
    source = item["marketplace"]
    known = {m.get("repo"): m for m in claude_json("plugin", "marketplace", "list") or []}
    if source not in known:
        if not run("claude", "plugin", "marketplace", "add", source):
            return
        known = {m.get("repo"): m for m in claude_json("plugin", "marketplace", "list") or []}
        if source not in known:
            log(f"marketplace {source}: added, but not listed")
            return
    else:
        run("claude", "plugin", "marketplace", "update", known[source]["name"])
    market = known[source]
    name = market["name"]
    if item.get("auto_update"):
        merge_settings(HOME / ".claude" / "settings.json", {"extraKnownMarketplaces": {name: {
            "source": {"source": "github", "repo": source}, "autoUpdate": True}}})
    wanted = item.get("install", [])
    if wanted == "*" or "*" in wanted:
        try:
            manifest = json.loads((Path(market["installLocation"]) / ".claude-plugin" / "marketplace.json").read_text())
            wanted = [p["name"] for p in manifest.get("plugins", [])]
        except (OSError, KeyError, json.JSONDecodeError) as error:
            log(f"marketplace {source}: can't read its plugin list: {error}")
            return
    installed = {p.get("id") for p in claude_json("plugin", "list") or []}
    added = [p for p in wanted if f"{p}@{name}" not in installed and run("claude", "plugin", "install", f"{p}@{name}")]
    log(f"plugins from {source}: {', '.join(added) + ' installed' if added else 'up to date'}")


def import_memory(source: Path, dest: Path) -> int:
    """Copy memory files that aren't there yet; never overwrite what the tower's Claude has learned since."""
    dest.mkdir(parents=True, exist_ok=True)
    added = 0
    for file in sorted(source.glob("*.md")):
        if file.name == "README.md" or (dest / file.name).exists():
            continue
        shutil.copy2(file, dest / file.name)
        added += 1
    return added


def repo_dir(item: dict) -> Path:
    return WORK / item.get("dir", item["repo"].split("/")[1])


def apply(seed_root: Path, config: dict, *, first: bool) -> None:
    clones = {}
    for item in config.get("repos", []):
        dest = clones[item["repo"]] = repo_dir(item)
        ref = item.get("ref", "")
        if not (dest / ".git").is_dir():
            log(f"repo {item['repo']} -> {dest}" + ("" if clone(item["repo"], dest, ref) else " FAILED"))
        elif item.get("skills") or item.get("workflows"):
            update(dest, ref, switch=False)   # they follow the repo, but never at the cost of local work
        if item.get("skills") and (dest / ".git").is_dir():
            log(f"skills from {item['repo']}: {', '.join(link_skills(dest, item['skills'])) or 'none'}")
        if item.get("workflows") and (dest / ".git").is_dir():
            log(f"workflows from {item['repo']}: {', '.join(link_workflows(dest, item['workflows'])) or 'none'}")
    for item in config.get("skills", []):
        if item["repo"] in clones:      # already cloned as a [[repos]] entry: reuse it, don't touch the user's work
            dest = clones[item["repo"]]
            ok = (dest / ".git").is_dir()
        else:
            dest = repo_dir(item)
            ok = clone_or_update(item["repo"], dest, item.get("ref", ""))
        if ok or (dest / ".git").is_dir():
            log(f"skills from {item['repo']}: {', '.join(link_skills(dest, item.get('path', ''))) or 'none'}")
    for item in config.get("plugins", []):
        apply_plugins(item)
    if guide := config.get("claude_md"):
        source = seed_root / guide
        if source.is_file():
            WORK.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, WORK / "CLAUDE.md")
    if first and (memory := config.get("memory")):
        source = seed_root / memory
        if source.is_dir():
            log(f"memory: {import_memory(source, project_dir(WORK) / 'memory')} files imported")
    if first and (git := config.get("git")):
        for key in ("name", "email"):
            if git.get(key):
                run("git", "config", "--global", f"user.{key}", git[key])
        run("gh", "auth", "setup-git")


def is_local(spec: str) -> bool:
    return spec.startswith(("/", "./", "~"))


def seed(spec: str, *, first: bool) -> int:
    if is_local(spec):   # a folder in the container, e.g. a starter repo's seed/ mounted at /opt/seed
        root = Path(spec).expanduser().resolve()
    else:
        repo, path, ref = parse_spec(spec)
        checkout = SEEDS / repo.replace("/", "__")
        if not clone_or_update(repo, checkout, ref) and not (checkout / ".git").is_dir():
            return 1
        root = checkout / path if path else checkout
    try:
        config = tomllib.loads((root / "tower-seed.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError) as error:
        log(f"no usable tower-seed.toml in {spec}: {error}")
        return 1
    apply(root, config, first=first)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(spec + "\n")
    log(f"{'seeded' if first else 'updated'} from {spec}; start claude in {WORK}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tower-seed", description=__doc__.split("\n\n")[0])
    parser.add_argument("spec", nargs="?", help="org/repo[:path][@ref] of the seed, or a local folder")
    parser.add_argument("--update", action="store_true", help="pull the remembered seed and its skill repos")
    args = parser.parse_args(argv)
    # One run at a time (the hourly loop and every claude/codex/opencode start may both call --update).
    STATE.parent.mkdir(parents=True, exist_ok=True)
    lock = open(STATE.parent / "seed.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if args.update else 0))
    except BlockingIOError:
        return 0   # an update is already running
    if args.update:
        if not STATE.is_file():
            return 0
        result = seed(STATE.read_text().strip(), first=False)
        # The tower's own code follows the newest release too (tower-update --follow; at most hourly).
        run("tower-update", "--auto")
        return result
    if not args.spec:
        parser.error("give a seed (org/repo[:path][@ref]) or --update")
    if not run("gh", "auth", "status"):
        log("log in to GitHub first: gh auth login")
        return 1
    return seed(args.spec, first=True)


if __name__ == "__main__":
    sys.exit(main())
