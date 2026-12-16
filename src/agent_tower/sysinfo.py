"""System overview for the dashboard's System tab and `agent-tower system`.

Read-only: the tower's code version and whether a newer release is out, the seed repos, skills, Claude memory,
plugin marketplaces and CLI sign-ins. Each part is cheap except the release check (one `git ls-remote` an hour,
cached in a file the browser window bar also reads) and the sign-in checks (cached for 10 minutes).
A part that fails becomes a row saying so; collecting never raises.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

HOME = Path.home()
BASE = HOME / ".local" / "share" / "agent-tower"
REPO = os.environ.get("TOWER_REPO", "christian-swtpls/agent-tower-public")
RELEASE_CACHE = BASE / "release-check.json"
RELEASE_CHECK_S = 3600
ACCESS_CHECK_S = 600
SEED_PULL_WARN_S = 6 * 3600
# Files that make tower-update refuse a version until there is a new image (same list as docker/tower_update.py).
BLOCKING = ("pyproject.toml", "uv.lock", "docker/svc.sh", "docker/tool-shim.sh", "docker/image-level")
VERSION = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


@dataclass
class Row:
    section: str
    item: str
    detail: str = ""
    updated_at: float | None = None   # when the thing last changed (shown as an age)
    level: str = "ok"                 # ok | info | warn


@dataclass
class Paths:
    """Where things live; tests point these at a temporary folder."""
    home: Path = HOME
    base: Path = BASE
    image_root: Path = Path(os.environ.get("TOWER_IMAGE_ROOT", "/opt/agent-tower"))

    @property
    def claude(self) -> Path:
        return self.home / ".claude"

    @property
    def seeds(self) -> Path:
        return self.home / ".local" / "share" / "tower-seed"

    @property
    def seed_state(self) -> Path:
        return self.home / ".config" / "agent-tower" / "seed"   # the seed tower-seed --update pulls

    @property
    def follow_file(self) -> Path:
        return self.home / ".config" / "agent-tower" / "tower-follow"

    @property
    def release_cache(self) -> Path:
        return self.base / "release-check.json"

    @property
    def access_cache(self) -> Path:
        return self.base / "access-check.json"


def _run(*args: str, cwd: Path | None = None, timeout: float = 10) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def _out(*args: str, cwd: Path | None = None, timeout: float = 10) -> str | None:
    r = _run(*args, cwd=cwd, timeout=timeout)
    return r.stdout.strip() if r and r.returncode == 0 else None


def version_key(ref: str | None) -> tuple[int, int, int] | None:
    m = VERSION.match(ref or "")
    return tuple(int(x) for x in m.groups()) if m else None


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except OSError:
        pass


# ------------------------------------------------------------------ tower code ----

def live_version(p: Paths, ref: str | None) -> str | None:
    """What the live copy runs: the version tower-update recorded, else the tag of its commit, else that commit.
    `ref` (live-ref) is what was asked for, e.g. "latest", so it is only the last resort."""
    live = p.base / "live"
    try:
        version = (live / "version").read_text().strip()
        if version:
            return version
    except OSError:
        pass
    try:
        commit = (live / "commit").read_text().strip()
    except OSError:
        commit = ""
    if commit:   # live copies built before tower-update wrote version
        tags = _out("git", "-C", str(p.base / "code"), "tag", "--points-at", commit) or ""
        versions = sorted((t for t in tags.split() if version_key(t)), key=version_key)
        return versions[-1] if versions else commit[:7]
    return ref


def followed(p: Paths) -> str | None:
    """What tower-update --auto follows: TOWER_REF if set, else the follow file ('latest' by default); None if off."""
    if os.environ.get("TOWER_REF"):
        return os.environ["TOWER_REF"]
    try:
        ref = p.follow_file.read_text().strip()
    except OSError:
        ref = "latest"
    return None if ref in ("", "off") else ref


def running_code(p: Paths) -> dict:
    """{'image': 'v0.6.0', 'image_commit': sha|None, 'live': requested ref|None (e.g. 'latest'),
    'version': what the live copy runs|None, 'ref': the version that runs now}."""
    image_id = ""
    try:
        image_id = (p.image_root / "COMMIT").read_text().strip()
    except OSError:
        pass
    m = re.match(r"^(.*?)-([0-9a-f]{7,40})$", image_id)
    image_ref, image_commit = (m.group(1), m.group(2)) if m else (image_id or None, None)
    live = version = None
    live_dir = p.base / "live"
    if live_dir.is_dir():
        try:
            stamp = (live_dir / "image-id").read_text().strip()
            if stamp == image_id or not image_id:
                live = (p.base / "live-ref").read_text().strip() or None
                version = live_version(p, live)
        except OSError:
            pass
    return {"image": image_ref, "image_commit": image_commit, "live": live, "version": version,
            "ref": version or image_ref}


def latest_release(p: Paths, now: float, force: bool = False, current: str | None = None,
                   image: str | None = None) -> dict:
    """The newest vX.Y.Z tag of REPO, whether reaching it needs a new image, and whether the container's image
    (`image`) is older than it and needs replacing to run it; cached RELEASE_CHECK_S."""
    cache = _read_json(p.release_cache)
    if not force and cache.get("repo") == REPO and cache.get("current") == current and cache.get("image") == image \
            and now - cache.get("checked_at", 0) < RELEASE_CHECK_S:
        return cache
    out = _out("git", "ls-remote", "--tags", "--refs", f"https://github.com/{REPO}.git", timeout=20)
    result: dict = {"repo": REPO, "checked_at": now, "current": current, "image": image}
    if out is None:
        result["error"] = "could not reach GitHub"
        result["latest"] = cache.get("latest")
    else:
        tags = [line.rsplit("refs/tags/", 1)[-1] for line in out.splitlines()]
        versions = sorted((t for t in tags if version_key(t)), key=version_key)
        result["latest"] = versions[-1] if versions else None
    cur, new = version_key(current), version_key(result.get("latest"))
    result["update"] = bool(cur and new and new > cur)
    if result["update"]:
        result["needs_image"] = needs_image(p, current, result["latest"])
    img = version_key(image)
    result["image_behind"] = bool(img and new and new > img)
    if result["image_behind"]:
        # the running code may be newer than the image (tower-update); what matters is the image itself
        result["image_needs"] = needs_image(p, image, result["latest"])
    _write_json(p.release_cache, result)
    return result


def needs_image(p: Paths, current: str | None, target: str) -> bool | None:
    """True if blocking files differ between the two refs (tower-update would refuse); None if unknown."""
    code = p.base / "code"
    if not current or not (code / ".git").is_dir():
        return None
    if _run("git", "-C", str(code), "fetch", "-q", "--tags", "--force", "origin", timeout=30) is None:
        return None
    r = _run("git", "-C", str(code), "diff", "--quiet", current, target, "--", *BLOCKING)
    if r is None or r.returncode not in (0, 1):
        return None
    return r.returncode == 1


def update_notice(p: Paths | None = None) -> str | None:
    """Short label for the window bar ('↑ v0.7.0'), from the cache only (no network)."""
    p = p or Paths()
    cache = _read_json(p.release_cache)
    if not cache.get("update"):
        return None
    if cache.get("current") != running_code(p)["ref"]:
        return None   # updated since the last check
    return f"↑ {cache['latest']}"


def image_row(image: str | None, rel: dict) -> Row:
    """The container's image, and whether a newer one is out (informational) or required (warn)."""
    detail = image or "unknown"
    if not rel.get("image_behind") or rel.get("image") != image:
        return Row("tower", "image", detail)
    latest = rel["latest"]
    if rel.get("image_needs"):
        return Row("tower", "image", f"{detail} · {latest} needs a new image: set it (TOWER_IMAGE in .env, or compose.yaml), then "
                   "docker compose pull && docker compose up -d (ends running sessions)", rel.get("checked_at"), "warn")
    return Row("tower", "image", f"{detail} · {latest} released; recreate the container when convenient "
               "(tower-update covers the code)", rel.get("checked_at"), "info")


def code_rows(p: Paths, now: float, check_release: bool) -> list[Row]:
    rc = running_code(p)
    rel = (latest_release(p, now, current=rc["ref"], image=rc["image"]) if check_release
           else _read_json(p.release_cache))
    rows = [image_row(rc["image"], rel)]
    if rc["live"]:
        follows = f", follows {rc['live']}" if rc["live"] != rc["version"] else ""
        rows.append(Row("tower", "running", f"{rc['version']} (tower-update{follows})"))
    else:
        rows.append(Row("tower", "running", "image code"))
    if rel:
        checked = rel.get("checked_at")
        if rel.get("update"):
            ni = rel.get("needs_image")
            how = (f"new image: set {rel['latest']} (TOWER_IMAGE in .env, or compose.yaml), then docker compose pull && "
                   "docker compose up -d (ends running sessions)" if ni
                   else "comes by itself within the hour; now: tower-update latest (sessions survive)"
                   if followed(p) == "latest"
                   else f"run: tower-update {rel['latest']} (sessions survive)" if ni is False
                   else f"try: tower-update {rel['latest']} (it says if a new image is needed)")
            rows.append(Row("tower", f"update {rel['latest']}", how, checked, "warn"))
        elif rel.get("error"):
            rows.append(Row("tower", "release check", rel["error"], checked, "warn"))
        elif rel.get("latest"):
            rows.append(Row("tower", "latest release", f"{rel['latest']} · up to date", checked))
    claude = _out("claude", "--version", timeout=5)
    if claude:
        rows.append(Row("tower", "claude CLI", claude.split()[0]))
    return rows


# ------------------------------------------------------------------ seed, skills, memory ----

def _git_repo_rows(section: str, folder: Path, name: str) -> Row:
    g = ("git", "-C", str(folder))
    sha = _out(*g, "rev-parse", "--short", "HEAD")
    if not sha:
        return Row(section, name, "not a git checkout", None, "warn")
    committed = _out(*g, "log", "-1", "--format=%ct")
    fetch_head = folder / ".git" / "FETCH_HEAD"
    pulled = fetch_head.stat().st_mtime if fetch_head.exists() else None
    behind = _out(*g, "rev-list", "--count", "HEAD..@{u}")
    dirty = bool(_out(*g, "status", "--porcelain"))
    detail = [sha]
    level = "ok"
    if pulled:
        detail.append(f"pulled {_age(time.time() - pulled)} ago")
        if section == "seed" and time.time() - pulled > SEED_PULL_WARN_S:
            level = "warn"   # tower-seed pulls hourly: this one is not being updated
    if behind and behind != "0":
        detail.append(f"{behind} behind")
        level = "warn"
    if dirty:
        detail.append("local changes")
        level = "warn"
    return Row(section, name, " · ".join(detail), float(committed) if committed else None, level)


def current_seed(p: Paths) -> Path | None:
    """The checkout of the seed tower-seed --update pulls; None if unknown (not seeded, or a local folder)."""
    try:
        spec = p.seed_state.read_text().strip()
    except OSError:
        return None
    repo = spec.partition("@")[0].partition(":")[0]
    return p.seeds / repo.replace("/", "__") if repo.count("/") == 1 and not spec.startswith(("/", ".", "~")) \
        else None


def seed_dirs(p: Paths) -> list[Path]:
    """Seed checkouts in use: the current seed's, or all of them when the current seed is unknown. A seed that was
    replaced leaves its checkout behind; nothing pulls it any more, so it is not the workspace's seed."""
    if not p.seeds.is_dir():
        return []
    dirs = sorted(d for d in p.seeds.iterdir() if d.is_dir())
    current = current_seed(p)
    return [d for d in dirs if d == current] if current in dirs else dirs


def seed_rows(p: Paths) -> list[Row]:
    if not p.seeds.is_dir():
        return [Row("seed", "(none)", f"no {p.seeds}", None, "info")]
    used = seed_dirs(p)
    rows = [_git_repo_rows("seed", d, d.name.replace("__", "/")) for d in used]
    rows += [Row("seed", d.name.replace("__", "/"), f"old seed, no longer pulled; safe to delete {d}", None, "info")
             for d in sorted(p.seeds.iterdir()) if d.is_dir() and d not in used]
    return rows or [Row("seed", "(none)", "no seed repos", None, "info")]


def _newest_mtime(folder: Path, limit: int = 500) -> float | None:
    newest = None
    for i, f in enumerate(folder.rglob("*")):
        if i >= limit:
            break
        try:
            if f.is_file():
                m = f.stat().st_mtime
                newest = m if newest is None or m > newest else newest
        except OSError:
            pass
    return newest


def _last_change(folder: Path) -> float | None:
    """Last commit touching the folder if it is in a git repo, else the newest file's mtime."""
    ts = _out("git", "-C", str(folder), "log", "-1", "--format=%ct", "--", ".")
    if ts:
        return float(ts)
    return _newest_mtime(folder)


def _short(path: Path, home: Path) -> str:
    try:
        return "~/" + str(path.relative_to(home))
    except ValueError:
        return str(path)


def skill_rows(p: Paths) -> list[Row]:
    folder = p.claude / "skills"
    if not folder.is_dir():
        return [Row("skills", "(none)", f"no {_short(folder, p.home)}", None, "info")]
    rows = []
    for entry in sorted(folder.iterdir()):
        target = entry.resolve()
        if not (target / "SKILL.md").exists():
            continue
        source = "local" if not entry.is_symlink() else _short(target.parent, p.home)
        rows.append(Row("skills", entry.name, source, _last_change(target)))
    return rows or [Row("skills", "(none)", "no skills", None, "info")]


def memory_rows(p: Paths) -> list[Row]:
    projects = p.claude / "projects"
    rows = []
    if projects.is_dir():
        for mem in sorted(projects.glob("*/memory")):
            files = [f for f in mem.glob("*.md") if f.name != "MEMORY.md"]
            if not files:
                continue
            name = mem.parent.name
            home_prefix = str(p.home).replace("/", "-") + "-"
            name = name[len(home_prefix):] if name.startswith(home_prefix) else name.lstrip("-")
            newest = max(f.stat().st_mtime for f in [*files, mem / "MEMORY.md"] if f.exists())
            rows.append(Row("memory", name, f"{len(files)} memories", newest))
    return rows or [Row("memory", "(none)", "no project memory yet", None, "info")]


def plugin_rows(p: Paths) -> list[Row]:
    known = _read_json(p.claude / "plugins" / "known_marketplaces.json")
    rows = []
    for name, m in sorted(known.items()):
        ts = None
        try:
            from datetime import datetime
            ts = datetime.fromisoformat(str(m.get("lastUpdated")).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            pass
        src = (m.get("source") or {}).get("repo") or (m.get("source") or {}).get("source") or ""
        rows.append(Row("plugins", name, f"marketplace {src}".strip(), ts))
    return rows


# ------------------------------------------------------------------ access ----

ACCESS_CHECKS = {
    "gh": (("gh", "auth", "status"), None),
    "aws": (("aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"), "account {}"),
    "gcloud": (("gcloud", "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"), None),
}


def access_rows(p: Paths, now: float, check: bool) -> list[Row]:
    cache = _read_json(p.access_cache)
    if check and now - cache.get("checked_at", 0) >= ACCESS_CHECK_S:
        results = {}
        for name, (cmd, fmt) in ACCESS_CHECKS.items():
            r = _run(*cmd, timeout=15)
            if r is None:
                results[name] = {"ok": None, "detail": "not installed"}
            else:
                ok = r.returncode == 0 and (name != "gcloud" or bool(r.stdout.strip()))
                detail = (fmt.format(r.stdout.strip()) if ok and fmt else "signed in") if ok else "not signed in"
                results[name] = {"ok": ok, "detail": detail}
        cache = {"checked_at": now, "results": results}
        _write_json(p.access_cache, cache)
    return [Row("access", name, res["detail"], cache.get("checked_at"),
                "ok" if res["ok"] else "info" if res["ok"] is None else "warn")
            for name, res in (cache.get("results") or {}).items()]


# ------------------------------------------------------------------ subscriptions ----

def subscription_rows(p: Paths, now: float) -> list[Row]:
    from . import subscriptions
    return [Row("subscriptions", s["name"], subscriptions.summary(s, now), s["updated_at"], s["level"])
            for s in subscriptions.collect(p.home, p.base, now)]


# ------------------------------------------------------------------ all ----

def collect(p: Paths | None = None, now: float | None = None, network: bool = True) -> list[Row]:
    """Every row of the System tab. network=False skips the release and sign-in checks (cache only)."""
    p = p or Paths()
    now = now or time.time()
    rows: list[Row] = []
    for part in (lambda: code_rows(p, now, network), lambda: seed_rows(p), lambda: skill_rows(p),
                 lambda: memory_rows(p), lambda: plugin_rows(p), lambda: access_rows(p, now, network),
                 lambda: subscription_rows(p, now)):
        try:
            rows.extend(part())
        except Exception as e:   # one broken part must not hide the others
            rows.append(Row("error", type(e).__name__, str(e)[:200], None, "warn"))
    return rows


def as_json(rows: list[Row]) -> list[dict]:
    return [asdict(r) for r in rows]


def _age(s: float) -> str:
    from .view import human_age
    return human_age(s)


def render_text(rows: list[Row], now: float | None = None) -> str:
    now = now or time.time()
    out, section = [], None
    for r in rows:
        if r.section != section:
            section = r.section
            out.append(f"\n{section.upper()}")
        age = f"{_age(now - r.updated_at)} ago" if r.updated_at else ""
        mark = {"warn": "!", "info": "·"}.get(r.level, " ")
        out.append(f" {mark} {r.item:<24} {age:>9}  {r.detail}")
    return "\n".join(out).lstrip("\n")
