#!/usr/bin/env python3
"""tower-update: roll out a new agent-tower version inside a running tower, without restarting it.

The image keeps the base (system packages, Chromium, CLIs, Python dependencies). The tower's own code (window bar,
page, tower-seed, the Tower dashboard and hooks) can run from a "live" copy in the volume instead:

    tower-update v0.5        fetch that tag (or branch) and switch to it
    tower-update             the ref in TOWER_REF, or the one used last time
    tower-update latest      the newest release tag (vX.Y.Z)
    tower-update --status    which code runs now
    tower-update --plan      what an update would bring, switching nothing (JSON; Tower control shows it)
    tower-update --rollback  back to the code in the image
    tower-update --follow latest|<ref>|off   what --auto follows (default latest; TOWER_REF, if set, wins)
    tower-update --auto      switch to the followed ref if it moved (at most hourly; tower-seed --update runs it)

Only the services whose files changed are restarted; tmux and Chrome never are, so running Claude and Codex
sessions survive and the page reconnects by itself. A version whose code can't run on this image (BLOCKING: other
Python dependencies, another way to start the services, a higher docker/image-level) needs a new image instead;
tower-update says which one and switches nothing. Changes to what only runs when the container starts (DEFERRED) don't
hold the rest back: the code switches, and they come with the next image. A live copy built on another image is
dropped when the container starts, so a newer image is never shadowed by older live code.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import os
import shutil
import signal
import subprocess
import re
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
BASE = HOME / ".local" / "share" / "agent-tower"
CODE = BASE / "code"          # git checkout of the agent-tower repo
LIVE = BASE / "live"          # what svc.sh, the shims and PYTHONPATH use
REF_FILE = BASE / "live-ref"
FOLLOW_FILE = HOME / ".config" / "agent-tower" / "tower-follow"   # latest (the default), a tag or branch, or off
AUTO_STAMP = BASE / "auto-checked"
AUTO_EVERY_S = 55 * 60
PLAN_FILE = BASE / "update-plan.json"   # the last --plan, for Tower control
RELEASE = re.compile(r"v\d+\.\d+\.\d+")
IMAGE = Path(os.environ.get("TOWER_IMAGE_ROOT", "/opt/agent-tower"))
IMAGE_BROWSER = Path(os.environ.get("TOWER_IMAGE_BROWSER", "/opt/browser-tmux"))
STATE = Path(os.environ.get("TOWER_STATE", HOME / ".local" / "share" / "browser-tmux"))
REPO = os.environ.get("TOWER_REPO", "christian-swtpls/agent-tower-public")
SESSION = os.environ.get("TOWER_SESSION", "main")

# Only a new image can change these, and the live code needs them: a difference refuses the switch. docker/image-level
# is a number to raise when live code needs anything else from a new image (docs/releasing.md).
BLOCKING = ("pyproject.toml", "uv.lock", "docker/svc.sh", "docker/tool-shim.sh", "docker/image-level")
# Only a new image can change these too, but the live code runs without the change: switch, and say what is missing.
DEFERRED = ("docker/entrypoint.sh", "docker/run-forever.sh", "docker/agent-wrapper.sh", "docker/tmux.conf",
            "docker/dagu.sh", "docker/dagu.Caddyfile")
DOCKER_FILES = ("Caddyfile", "tower_seed.py", "tower_update.py", "tower-link", "first-run.md", "agent-wrapper.sh")


def log(message: str) -> None:
    print(f"[tower-update] {message}", file=sys.stderr)


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(("git", "-C", str(CODE), *args), capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def latest_release() -> str:
    """The newest vX.Y.Z tag of the fetched checkout."""
    for tag in git("tag", "-l", "v*", "--sort=-v:refname").splitlines():
        if RELEASE.fullmatch(tag):
            return tag
    raise RuntimeError(f"no release tag in {REPO}")


def resolve(ref: str) -> tuple[str, str]:
    """Fetch the repo; (the ref git knows it by, its full commit). 'latest' is the newest release tag."""
    fetch()
    if ref == "latest":
        ref = latest_release()
    for candidate in (f"refs/tags/{ref}", f"refs/remotes/origin/{ref}", ref):
        commit = git("rev-parse", "-q", "--verify", f"{candidate}^{{commit}}", check=False)
        if commit:
            return candidate, commit
    raise RuntimeError(f"no tag or branch {ref!r} in {REPO}")


def checkout(ref: str) -> str:
    """Fetch the repo and check out ref (a tag, a branch or 'latest') detached; returns the commit."""
    candidate, _ = resolve(ref)
    git("checkout", "-q", "--detach", candidate)
    return git("rev-parse", "--short", "HEAD")


def fetch() -> None:
    if not (CODE / ".git").is_dir():
        CODE.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(("gh", "repo", "clone", REPO, str(CODE), "--", "-q"), capture_output=True, text=True)
        if result.returncode:
            result = subprocess.run(("git", "clone", "-q", f"https://github.com/{REPO}.git", str(CODE)),
                                    capture_output=True, text=True)
            if result.returncode:
                raise RuntimeError(f"can't clone {REPO}: {result.stderr.strip()}")
    git("fetch", "-q", "--tags", "--force", "origin")


def image_file(rel: str) -> Path:
    """Where the image keeps a file of the repo."""
    if rel == "docker/tmux.conf":
        return Path("/etc/tmux.conf")
    return IMAGE / rel if rel.startswith("docker/") else IMAGE / "src" / rel


def image_level(path: Path) -> int:
    """The number in docker/image-level; images from before the file are level 1."""
    return int(path.read_text().strip()) if path.exists() else 1


def differs(rel: str) -> bool:
    new, ours = CODE / rel, image_file(rel)
    if rel == "docker/image-level":
        return image_level(new) > image_level(ours)   # a newer image runs older code
    if rel == "docker/agent-wrapper.sh" and ours.exists() and "live/docker/agent-wrapper.sh" in ours.read_text():
        return False   # this image's wrapper runs the live copy
    return new.exists() != ours.exists() or (new.exists() and not filecmp.cmp(new, ours, shallow=False))


def image_mismatches() -> list[str]:
    """Files of the checkout that differ from the image and without which its code can't run."""
    return [rel for rel in BLOCKING if differs(rel)]


def deferred_changes() -> list[str]:
    """Files of the checkout that differ from the image and can wait for the next one."""
    return [rel for rel in DEFERRED if differs(rel)]


def image_for_checkout() -> str:
    """The image to set for the checked-out code. Only releases have one, so an untagged commit gets the newest."""
    tag = git("describe", "--tags", "--exact-match", "--match", "v*", "HEAD", check=False)
    if not RELEASE.fullmatch(tag):
        try:
            tag = latest_release()
        except RuntimeError:
            tag = "latest"
    name = os.environ.get("TOWER_IMAGE", "").split("@")[0]
    head, _, last = name.rpartition("/")   # the registry's host may have a port, so cut the tag off the last part
    name = f"{head}/{last.split(':')[0]}" if head else f"ghcr.io/{REPO}"
    return f"{name}:{tag}"


def build(dest: Path) -> None:
    """Lay out the live tree from the checkout: browser/, docker/, src/, skills/."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(CODE / "browser", dest / "browser", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    terminal = IMAGE_BROWSER / "terminal.html"   # ttyd's own page, generated when the image was built
    if terminal.exists():
        shutil.copy2(terminal, dest / "browser" / "terminal.html")
    (dest / "docker").mkdir()
    for name in DOCKER_FILES:
        if (CODE / "docker" / name).exists():
            shutil.copy2(CODE / "docker" / name, dest / "docker" / name)
    shutil.copytree(CODE / "src", dest / "src", ignore=shutil.ignore_patterns("__pycache__"))
    if (CODE / "skills").is_dir():   # agent-tower install links them from here (installer.REPO_SKILLS)
        shutil.copytree(CODE / "skills", dest / "skills", ignore=shutil.ignore_patterns("__pycache__"))
    (dest / "image-id").write_text(image_id())
    (dest / "commit").write_text(git("rev-parse", "HEAD", check=False) + "\n")   # what --auto compares
    # The version it resolved to (the tag, else the short commit): "latest" says what it follows, not what runs.
    version = git("describe", "--tags", "--exact-match", "HEAD", check=False) or git("rev-parse", "--short", "HEAD",
                                                                                    check=False)
    (dest / "version").write_text(version + "\n")


def image_id() -> str:
    path = IMAGE / "COMMIT"
    return path.read_text().strip() if path.exists() else "unknown"


def changed(old: Path, new: Path, rel: str) -> bool:
    a, b = old / rel, new / rel
    if a.is_dir() or b.is_dir():
        if not (a.is_dir() and b.is_dir()):
            return True
        cmp = filecmp.dircmp(a, b, ignore=["__pycache__"])
        stack = [cmp]
        while stack:
            c = stack.pop()
            if c.left_only or c.right_only or c.diff_files or c.funny_files:
                return True
            stack.extend(c.subdirs.values())
        return False
    if a.exists() != b.exists():
        return True
    return a.exists() and not filecmp.cmp(a, b, shallow=False)


def current_tree() -> Path:
    """What runs now, laid out like LIVE: the live copy, or the image."""
    if LIVE.is_dir():
        return LIVE
    view = BASE / "image-view"
    if view.exists():
        shutil.rmtree(view)
    (view / "docker").mkdir(parents=True)
    os.symlink(IMAGE_BROWSER, view / "browser")
    os.symlink(IMAGE / "src" / "src", view / "src")
    if (IMAGE / "src" / "skills").is_dir():
        os.symlink(IMAGE / "src" / "skills", view / "skills")
    for name in DOCKER_FILES:
        image_file = IMAGE / "docker" / name
        if image_file.exists():
            shutil.copy2(image_file, view / "docker" / name)
    return view


def services_to_restart(old: Path, new: Path) -> list[str]:
    services = []
    browser_files = [p.name for p in (new / "browser").iterdir()] + [p.name for p in (old / "browser").iterdir()]
    if any(changed(old, new, f"browser/{name}") for name in set(browser_files) - {"attach-session.sh", "pixel-size.py"}):
        services.append("window-bar")
    if changed(old, new, "browser/attach-session.sh"):
        services.append("terminal")
    if changed(old, new, "docker/Caddyfile"):
        services.append("caddy")
    if changed(old, new, "src") or changed(old, new, "skills"):
        services.append("tower")   # its restart reruns agent-tower install, which links the skills
    if any(changed(old, new, path) for path in WEB_APP_FILES):
        services.append("web-app")   # stopped here; the window bar starts it again while the start page is "web"
    return services


# The web app (src/agent_tower/web.py) and what it loads at its start: its server, page, the tower's OpenCode page.
WEB_APP_FILES = ("src/agent_tower/web_app", "src/agent_tower/web.py", "src/agent_tower/opencode2_page.js",
                 "src/agent_tower/opencode2_plugin.js", "src/agent_tower/opencode2_gui")


OPENCODE_PLUGIN_FILES = ("opencode_plugin.js", "opencode2_plugin.js")


def plugin_changed(old: Path, new: Path) -> bool:
    """The Tower's OpenCode plugin changed: every running `opencode serve` keeps the old one until it restarts."""
    return any(changed(old, new, f"src/agent_tower/{name}") for name in OPENCODE_PLUGIN_FILES)


def opencode_servers(proc: str = "/proc") -> list[tuple[int, str]]:
    """(pid, tmux pane) of every running `opencode serve`, oldest first."""
    found = []
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            if b"serve" not in argv or not Path(argv[0].decode(errors="replace")).name.startswith("opencode"):
                continue
            env = dict(x.partition(b"=")[::2] for x in (entry / "environ").read_bytes().split(b"\0") if x)
        except OSError:
            continue
        found.append((int(entry.name), env.get(b"TMUX_PANE", b"").decode() or "no pane"))
    return sorted(found)


def restart(service: str) -> None:
    if service == "tower":
        subprocess.run(("agent-tower", "install"), capture_output=True)
        subprocess.run(("agent-tower", "install", "--codex"), capture_output=True)
        subprocess.run(("agent-tower", "install", "--opencode"), capture_output=True)   # rewrites the plugin
        subprocess.run(("tmux", "respawn-window", "-k", "-t", f"={SESSION}:tower", "agent-tower"), capture_output=True)
        return
    pid_file = STATE / f"{service}.pid"
    try:
        os.kill(int(pid_file.read_text().strip()), signal.SIGTERM)   # run-forever.sh starts it again from svc.sh
    except (OSError, ValueError):
        log(f"{service}: no running pid in {pid_file}; it picks up the new code at its next start")


def switch(ref: str) -> int:
    try:
        commit = checkout(ref)
    except RuntimeError as error:
        log(str(error))
        return 1
    if blocked := image_mismatches():
        log(f"{ref} ({commit}) needs a new image: {', '.join(blocked)} changed. On the host, set the image to "
            f"{image_for_checkout()} (TOWER_IMAGE in .env, or compose.yaml), then run `docker compose pull && "
            "docker compose up -d`; that ends running sessions. Nothing switched.")
        return 1
    deferred = deferred_changes()
    staging = BASE / "live.new"
    build(staging)
    old = current_tree()
    services = services_to_restart(old, staging)
    plugin = plugin_changed(old, staging)
    if LIVE.exists():
        shutil.rmtree(LIVE)
    staging.rename(LIVE)
    shutil.rmtree(BASE / "image-view", ignore_errors=True)
    REF_FILE.write_text(f"{ref}\n")
    if "web-app" in services and (work := web_work()):
        log(f"restarting the web app ends: {'; '.join(work)}")
    for service in services:
        restart(service)
    shown = git("describe", "--tags", "--exact-match", check=False) if ref == "latest" else ""
    log(f"now on {ref}{f' = {shown}' if shown else ''} ({commit}); "
        f"restarted: {', '.join(services) or 'nothing (no changes)'}"
        + (f". Comes with the next image: {', '.join(deferred)}" if deferred else ""))
    if plugin and (servers := opencode_servers()):
        # OpenCode loads the plugin once per server: hooks and the MCP server are new now, the plugin is not.
        log("the OpenCode plugin changed; these OpenCode tabs still run the old one until their OpenCode restarts "
            "(close the tab and Resume it, the tab itself last): "
            + ", ".join(f"pane {pane} (server pid {pid})" for pid, pane in servers))
    return 0


def rollback() -> int:
    if not LIVE.exists():
        log("already running the image's code")
        return 0
    moved = BASE / "live.old"
    shutil.rmtree(moved, ignore_errors=True)
    LIVE.rename(moved)
    image_tree = current_tree()
    services = services_to_restart(moved, image_tree)
    shutil.rmtree(moved, ignore_errors=True)
    shutil.rmtree(image_tree, ignore_errors=True)
    REF_FILE.unlink(missing_ok=True)
    for service in services:
        restart(service)
    log(f"back on the image's code ({image_id()}); restarted: {', '.join(services) or 'nothing'}")
    return 0


def status() -> int:
    if LIVE.is_dir():
        ref = REF_FILE.read_text().strip() if REF_FILE.exists() else "?"
        stamp = LIVE / "commit"   # not CODE's HEAD: a refused switch leaves CODE checked out elsewhere
        commit = stamp.read_text().strip()[:7] if stamp.exists() else "?"
        version = (LIVE / "version").read_text().strip() if (LIVE / "version").exists() else ""
        shown = f"{ref} = {version}" if version and version != ref else ref
        print(f"live code: {shown} ({commit}), on image {image_id()}")
    else:
        print(f"image code ({image_id()})")
    ref = followed()
    print(f"follows: {ref} (checked hourly)" if ref else
          f"follows: TOWER_REF={os.environ['TOWER_REF']} (hourly)" if os.environ.get("TOWER_REF") else "follows: nothing")
    return 0


def drop_stale() -> int:
    """At container start: forget a live copy that was built on another image."""
    stamp = LIVE / "image-id"
    if LIVE.is_dir() and (not stamp.exists() or stamp.read_text().strip() != image_id()):
        shutil.rmtree(LIVE)
        REF_FILE.unlink(missing_ok=True)
        log("new image: live code dropped, running the image's code")
    return 0


def followed() -> str | None:
    """The ref --auto follows: none with TOWER_REF set (the entrypoint's hourly loop follows that), else the
    follow file, 'latest' by default."""
    if os.environ.get("TOWER_REF"):
        return None
    ref = FOLLOW_FILE.read_text().strip() if FOLLOW_FILE.exists() else "latest"
    return None if ref in ("", "off") else ref


def running_commit() -> str:
    if LIVE.is_dir():
        stamp = LIVE / "commit"
        return stamp.read_text().strip() if stamp.exists() else ""
    return image_id().rsplit("-", 1)[-1]   # the image's id ends in the commit it was built from


HELD_SINCE = BASE / "auto-held-since"
HOLD_MAX_S = 24 * 3600
SHELLS = ("bash", "sh", "zsh", "fish")


def _argv(proc: Path, pid: str) -> list[str]:
    try:
        return [a.decode(errors="replace") for a in (proc / pid / "cmdline").read_bytes().split(b"\0") if a]
    except OSError:
        return []


def _ppid(proc: Path, pid: str) -> str:
    try:
        text = (proc / pid / "stat").read_text()
        return text[text.rindex(")") + 2:].split()[1]
    except (OSError, ValueError, IndexError):
        return ""


def web_work(proc: str = "/proc", db: Path | None = None, now: float | None = None) -> list[str]:
    """What a restart of the web app would kill: its OpenCode server is its child and goes with it, and so do the
    shells under that server's opencode-pty (a watcher, a dev server) and any turn running in a web tab. Interactive
    terminals (a shell with no command) don't count: they are always there."""
    root, out = Path(proc), []
    try:
        pids = [p.name for p in root.iterdir() if p.name.isdigit()]
    except OSError:
        return []
    argv = {p: _argv(root, p) for p in pids}
    parent = {p: _ppid(root, p) for p in pids}
    web = {p for p, a in argv.items() if any(x.endswith("web_app/server.mjs") for x in a)}
    servers = {p for p, a in argv.items() if parent[p] in web and a and Path(a[0]).name.startswith("opencode")}
    ptys = {p for p, a in argv.items() if parent[p] in servers and a and Path(a[0]).name == "opencode-pty"}
    def interactive(a: list[str]) -> bool:   # `bash`, `-bash`, `bash -l -i`: a terminal, not a command
        return Path(a[0]).name.lstrip("-") in SHELLS and all(x.startswith("-") and x != "-c" for x in a[1:])
    for p, a in argv.items():
        if parent[p] in ptys and a and not interactive(a):
            out.append("shell: " + " ".join(a)[:80])
    db = BASE / "tower.db" if db is None else db
    if servers and db.exists():
        import sqlite3
        now = time.time() if now is None else now
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            # Web tabs only: OpenCode tabs in a tmux pane have their own server, which the restart leaves alone.
            # A subagent counts with its parent's tab. 'waiting' (a permission prompt, a question) dies as well.
            rows = conn.execute(
                "SELECT a.title FROM agents a LEFT JOIN agents p ON p.key = a.parent_key "
                "WHERE a.session_id LIKE 'ses_%' AND a.ended_at IS NULL AND a.status IN ('working', 'waiting') "
                "AND a.last_activity_at > ? AND a.tmux_pane IS NULL AND (a.parent_key IS NULL OR p.tmux_pane IS NULL)",
                (now - 1800,)).fetchall()
            conn.close()
        except Exception:
            rows = []
        out += [f"turn: {r[0] or 'an OpenCode tab'}" for r in rows]
    return out


def held(commit: str, now: float) -> bool:
    """--auto waits while the web app's restart would kill running work; after HOLD_MAX_S it goes ahead anyway.
    Only --auto following a ref holds: a manual switch, and the entrypoint's TOWER_REF loop, go ahead."""
    if not changed_files(running_commit(), commit, *WEB_APP_FILES):
        HELD_SINCE.unlink(missing_ok=True)
        return False
    work = web_work(now=now)
    if not work:
        HELD_SINCE.unlink(missing_ok=True)
        return False
    since = HELD_SINCE.stat().st_mtime if HELD_SINCE.exists() else now
    if now - since >= HOLD_MAX_S:
        log(f"held for {round((now - since) / 3600)} h; updating anyway, this ends: {'; '.join(work)}")
        HELD_SINCE.unlink(missing_ok=True)
        return False
    if not HELD_SINCE.exists():
        HELD_SINCE.parent.mkdir(parents=True, exist_ok=True)
        HELD_SINCE.touch()
        os.utime(HELD_SINCE, (now, now))
    log(f"update held: it restarts the web app, which would end {'; '.join(work)}. Tries again within the hour.")
    return True


def auto(now: float | None = None) -> int:
    """Switch to the followed ref when it points somewhere new; checks at most every AUTO_EVERY_S."""
    ref = followed()
    now = time.time() if now is None else now
    if not ref or (AUTO_STAMP.exists() and now - AUTO_STAMP.stat().st_mtime < AUTO_EVERY_S):
        return 0
    AUTO_STAMP.parent.mkdir(parents=True, exist_ok=True)
    AUTO_STAMP.touch()
    try:
        _, commit = resolve(ref)
    except RuntimeError as error:
        log(str(error))
        return 1
    if commit == running_commit():
        HELD_SINCE.unlink(missing_ok=True)
        return 0
    if held(commit, now):
        return 0
    return switch(ref)


def set_follow(ref: str) -> None:
    FOLLOW_FILE.parent.mkdir(parents=True, exist_ok=True)
    FOLLOW_FILE.write_text(f"{ref}\n")


def follow(ref: str) -> int:
    set_follow(ref)
    AUTO_STAMP.unlink(missing_ok=True)   # check at the next tower-seed --update
    if os.environ.get("TOWER_REF"):
        log(f"following {ref}, but TOWER_REF={os.environ['TOWER_REF']} is set and wins")
    else:
        log("automatic updates off" if ref == "off" else f"following {ref} (checked hourly)")
    return 0


# ---- --plan: what an update would bring, without switching ------------------------------------------------------
# Paths whose changes reach a running tower through tower-update; everything else in IMAGE_ONLY needs a new image.
LIVE_PATHS = ("browser", "src", "skills", *(f"docker/{name}" for name in DOCKER_FILES))
IMAGE_ONLY = ("pyproject.toml", "uv.lock", "docker")   # docker/ minus DOCKER_FILES, filtered below
SKIP_NOTE = re.compile(r"^(Merge (remote-tracking )?branch |Merge .* into )")


def image_ref() -> tuple[str, str]:
    """(the running image's version, e.g. v0.7.47, its commit) from the image's COMMIT file."""
    ident = image_id()
    m = re.match(r"^(.*?)-([0-9a-f]{7,40})$", ident)
    return (m.group(1), m.group(2)) if m else (ident, "")


def commit_of(ref: str) -> str:
    return git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}", check=False) if ref else ""


def notes(old: str, new: str, *paths: str) -> list[dict]:
    """The changes from old to new that touch paths, newest first: one line each, the PR's title for a merge."""
    if not old or not new:
        return []
    out = git("log", "--first-parent", "--format=%H%x02%ct%x02%s%x02%b%x03", f"{old}..{new}", "--", *paths,
              check=False)
    rows = []
    for record in out.split("\x03"):   # not \x1e/\x1f: str.strip() eats those
        parts = record.strip("\n").split("\x02")
        if len(parts) < 4:
            continue
        sha, at, subject, body = parts
        if subject.startswith("Merge pull request"):   # the PR's title is the first line of the body
            title = next((line.strip() for line in body.splitlines() if line.strip()), subject)
            pr = re.search(r"#(\d+)", subject)
            subject = f"{title} (#{pr.group(1)})" if pr and f"#{pr.group(1)}" not in title else title
        if SKIP_NOTE.match(subject) or "[no release]" in subject:
            continue
        rows.append({"sha": sha[:7], "at": int(at), "subject": subject})
    return rows


def changed_files(old: str, new: str, *paths: str) -> list[str]:
    if not old or not new:
        return []
    return [f for f in git("diff", "--name-only", old, new, "--", *paths, check=False).splitlines() if f]


def is_ancestor(old: str, new: str) -> bool:
    return subprocess.run(("git", "-C", str(CODE), "merge-base", "--is-ancestor", old, new),
                          capture_output=True).returncode == 0


def file_at(ref: str, rel: str) -> bytes | None:
    r = subprocess.run(("git", "-C", str(CODE), "show", f"{ref}:{rel}"), capture_output=True)
    return r.stdout if r.returncode == 0 else None


def blocking_at(ref: str) -> list[str]:
    """Like image_mismatches, for any ref of the checkout without checking it out."""
    blocked = []
    for rel in BLOCKING:
        new, ours = file_at(ref, rel), image_file(rel)
        if rel == "docker/image-level":
            level = int(new.decode().strip()) if new else 1
            if level > image_level(ours):
                blocked.append(rel)
        elif (new is not None) != ours.exists() or (new is not None and new != ours.read_bytes()):
            blocked.append(rel)
    return blocked


def image_published(tag: str, timeout: float = 5) -> bool | None:
    """Whether CI has pushed the image for tag yet (ghcr.io, anonymous pull token); None if unknown."""
    name = image_for_checkout().rsplit(":", 1)[0]
    host, _, repo = name.partition("/")
    if host != "ghcr.io":
        return None
    try:
        with urllib.request.urlopen(f"https://ghcr.io/token?scope=repository:{repo}:pull", timeout=timeout) as r:
            token = json.load(r)["token"]
        request = urllib.request.Request(f"https://ghcr.io/v2/{repo}/manifests/{tag}", method="HEAD", headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"})
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return r.status == 200
    except urllib.error.HTTPError as error:
        return False if error.code == 404 else None
    except (OSError, ValueError, KeyError):
        return None


def plan(check_image: bool = True) -> dict:
    """What runs, what a code update to the newest release brings (sessions survive), and what waits for a new
    image (recreating the container ends sessions): with one line per change. Switches nothing."""
    result: dict = {"checked_at": int(time.time())}
    try:
        fetch()
    except RuntimeError as error:
        result["error"] = str(error)   # go on with what was fetched before
    img_version, img_commit = image_ref()
    img_commit = commit_of(img_commit) or commit_of(f"refs/tags/{img_version}")
    run_commit = running_commit() if LIVE.is_dir() else img_commit
    version = (LIVE / "version").read_text().strip() if (LIVE / "version").exists() else img_version
    ref = followed()
    result["running"] = {
        "version": version, "commit": run_commit[:7], "live": LIVE.is_dir(),
        "ref": REF_FILE.read_text().strip() if LIVE.is_dir() and REF_FILE.exists() else None,
        "follows": ref or (f"TOWER_REF={os.environ['TOWER_REF']}" if os.environ.get("TOWER_REF") else None),
        "follows_releases": ref == "latest", "image": img_version, "image_commit": img_commit[:7],
        "image_level": image_level(image_file("docker/image-level"))}
    try:
        newest = latest_release()
    except RuntimeError as error:
        result.setdefault("error", str(error))
        return result
    new_commit = commit_of(f"refs/tags/{newest}")
    blocked = blocking_at(new_commit)
    code_notes = notes(run_commit, new_commit, *LIVE_PATHS)
    behind = bool(run_commit and new_commit and run_commit != new_commit and not is_ancestor(new_commit, run_commit))
    # Commits the tower runs that the release lacks (a branch): updating to the release takes them away.
    extra = int(git("rev-list", "--count", "--cherry-pick", "--right-only", f"{new_commit}...{run_commit}",
                    check=False) or 0) \
        if run_commit and new_commit else 0
    result["code"] = {"newest": newest, "commit": new_commit[:7], "behind": behind, "changes": code_notes,
                      "blocked_by": blocked, "not_in_release": extra}
    # The image: what a newer one brings that tower-update can't. Its files, which commits changed them, and
    # whether it is required (a BLOCKING file: tower-update refuses newest and every later release) or optional.
    files = [f for f in changed_files(img_commit, new_commit, *IMAGE_ONLY)
             if not (f.startswith("docker/") and f.removeprefix("docker/") in DOCKER_FILES)
             and f != "docker/tower.env.example"]
    waiting = []
    for f in files:
        required = f in blocked
        waiting.append({"path": f, "required": required, "changes": notes(img_commit, new_commit, f)})
    image_behind = bool(img_commit and new_commit and img_commit != new_commit and files)
    result["image"] = {"current": img_version, "newest": newest, "behind": image_behind, "required": bool(blocked),
                       "files": waiting,
                       "published": image_published(newest) if image_behind and check_image else None,
                       "image": f"{image_for_checkout().rsplit(':', 1)[0]}:{newest}"}
    return result


def write_plan() -> int:
    """Print the plan as JSON and keep it in PLAN_FILE; the Tower card reads that file."""
    data = plan()
    PLAN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PLAN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(PLAN_FILE)
    print(json.dumps(data, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tower-update", description=__doc__.split("\n\n")[0])
    parser.add_argument("ref", nargs="?", help="tag or branch of agent-tower (default: TOWER_REF, or the last one)")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--plan", action="store_true", help="what an update would bring, as JSON; switches nothing")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--drop-stale", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--follow", metavar="REF", help="what --auto follows: latest (default), a tag or branch, off")
    parser.add_argument("--auto", action="store_true", help="switch to the followed ref if it moved (hourly at most)")
    args = parser.parse_args(argv)
    if args.follow:
        return follow(args.follow)
    if args.auto:
        return auto()
    if args.status:
        return status()
    if args.plan:
        return write_plan()
    if args.rollback:
        set_follow("off")   # a rollback is deliberate: the hourly --auto must not undo it
        log("automatic updates off; `tower-update latest` turns them on again")
        return rollback()
    if args.drop_stale:
        return drop_stale()
    ref = args.ref or os.environ.get("TOWER_REF") or (REF_FILE.read_text().strip() if REF_FILE.exists() else "")
    if not ref:
        parser.error("give a tag or branch, e.g. tower-update v0.5 (or set TOWER_REF)")
    # A ref chosen by hand is what this tower follows from now on: a tag pins it, a branch follows the branch,
    # latest follows releases. Otherwise the hourly --auto would switch it back within the hour.
    if not os.environ.get("TOWER_REF") and followed() != ref:
        set_follow(ref)
        if ref != "latest":
            log(f"pinned to {ref}; `tower-update latest` follows releases again")
    return switch(ref)


if __name__ == "__main__":
    sys.exit(main())
