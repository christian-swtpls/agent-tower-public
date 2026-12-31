"""Issue and PR hover cards (hover-refs.js, `GET /issue?ref=…`): title, state and board column of one reference.

A reference needs a prefix; a bare `#1235` is never one (the owner's rule). What counts:

    app#812                       an alias from config.toml ([score].repos, merged with [issues].repos)
    lola-market-app#812           the repo part of a configured full name
    owner/repo#812                any repo
    https://github.com/owner/repo/issues/812, …/pull/812

    [issues]                      # optional; a tower without the score feature names its repos here
    repos = { app = "acme/acme-app" }
    project = "Acme board"        # several boards: the one whose title this is gives the column

The data comes from the `gh` CLI under the tower's signed-in account (one GraphQL query per ref, argv only, no
shell), cached in memory: 60 s for an answer, 30 s for an error. hover-refs.js holds the same matcher (REF_SOURCE);
tests check both against the same cases.
"""
import json
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path
from threading import Lock

CONFIG = Path.home() / ".config/agent-tower/config.toml"
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+")
GH_TIMEOUT_S = 3.5          # well under window_bar's 5 s socket timeout
HIT_TTL_S, ERROR_TTL_S = 60, 30
CACHE_MAX = 500

# One matcher: a URL, owner/repo#N, or name#N (name = alias or repo name, resolved from the config). The character
# before must not be part of a word, path, URL or entity (`&#123;`, `x/y`), N has 1-7 digits and no word character
# follows (`#1e1e1e`). hover-refs.js uses this exact source (Python's (?P<…>) becomes JS's (?<…>)).
REF_SOURCE = (r"(?<![A-Za-z0-9_./#&-])(?:"
              r"https?://(?:www\.)?github\.com/(?P<uo>[A-Za-z0-9][A-Za-z0-9_.-]*)/(?P<ur>[A-Za-z0-9_.-]+)/"
              r"(?P<uk>issues|pull)/(?P<un>[0-9]{1,7})"
              r"|(?P<o>[A-Za-z0-9][A-Za-z0-9_.-]*)/(?P<r>[A-Za-z0-9_.-]+)#(?P<n>[0-9]{1,7})"
              r"|(?P<a>[A-Za-z0-9][A-Za-z0-9_.-]*)#(?P<an>[0-9]{1,7}))"
              r"(?![A-Za-z0-9_])")
REF_RE = re.compile(REF_SOURCE)

_config_cache: list = [None, {}]      # [mtime_ns, {"repos": …, "project": …}]
_cache: dict[str, tuple[float, dict]] = {}
_lock = Lock()


def config():
    """{"repos": {alias: owner/repo}, "project": str|None} from config.toml; mtime-cached, {} parts when broken."""
    try:
        mtime = CONFIG.stat().st_mtime_ns
        if _config_cache[0] == mtime:
            return _config_cache[1]
        data = tomllib.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return {"repos": {}, "project": None}
    repos = {}
    for table in (data.get("score"), data.get("issues")):     # [issues] wins over [score]
        given = table.get("repos") if isinstance(table, dict) else None
        if isinstance(given, dict):
            repos.update({str(k): v for k, v in given.items() if isinstance(v, str) and REPO_RE.fullmatch(v)})
    issues = data.get("issues") if isinstance(data.get("issues"), dict) else {}
    project = issues.get("project") if isinstance(issues.get("project"), str) and issues.get("project") else None
    out = {"repos": repos, "project": project}
    _config_cache[:] = [mtime, out]
    return out


def names(repos=None):
    """Every prefix a ref may use, lowercased -> owner/repo: the aliases, then the repo part of each full name."""
    repos = config()["repos"] if repos is None else repos
    out = {}
    for full in repos.values():
        out.setdefault(full.split("/")[1].lower(), full)
    out.update({alias.lower(): full for alias, full in repos.items()})   # an alias beats a repo name
    return out


def _resolve(m, known):
    if m["un"]:
        return f"{m['uo']}/{m['ur']}", int(m["un"]), "pr" if m["uk"] == "pull" else "issue"
    if m["n"]:
        return f"{m['o']}/{m['r']}", int(m["n"]), None
    full = known.get(m["a"].lower())
    return (full, int(m["an"]), None) if full else None


def find(text, repos=None):
    """Every reference in text: [{start, end, text, repo, number, kind}] (kind: "issue"/"pr" from a URL, else None)."""
    known = names(repos)
    out = []
    for m in REF_RE.finditer(text or ""):
        hit = _resolve(m, known)
        if hit:
            out.append({"start": m.start(), "end": m.end(), "text": m[0], "repo": hit[0], "number": hit[1], "kind": hit[2]})
    return out


def parse(ref, repos=None):
    """(owner/repo, number) when ref is exactly one reference (surrounding spaces aside), else None."""
    if not isinstance(ref, str) or len(ref) > 300:
        return None
    ref = ref.strip()
    found = find(ref, repos)
    if len(found) != 1 or found[0]["start"] != 0 or found[0]["end"] != len(ref):
        return None
    return found[0]["repo"], found[0]["number"]


ITEMS = ('projectItems(first: 5) { nodes { project { title } '
         'fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } } } }')
QUERY = ("query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) { "
         "issueOrPullRequest(number: $number) { __typename "
         f"... on Issue {{ title state url {ITEMS} }} "
         f"... on PullRequest {{ title state isDraft url {ITEMS} }} }} }} }}")


def column(items, project=None):
    """The Status of the item on the configured project (title match), else the first item that has one."""
    nodes = [n for n in (items or {}).get("nodes") or [] if isinstance(n, dict)]
    status = lambda n: ((n.get("fieldValueByName") or {}).get("name") or None)   # noqa: E731
    if project:
        for n in nodes:
            if ((n.get("project") or {}).get("title") or "").strip().lower() == project.strip().lower() and status(n):
                return status(n)
    return next((status(n) for n in nodes if status(n)), None)


def _error_of(text):
    low = (text or "").lower()
    if "gh auth login" in low or "not logged" in low or "authentication" in low or "bad credentials" in low:
        return "gh not signed in"
    if "could not resolve" in low or "not_found" in low or "not found" in low:
        return "not found"
    return "unavailable"


def fetch(repo, number, project=None):
    """The card for owner/repo#number from gh: {ref, repo, number, kind, title, state, draft, column, url} or {error}."""
    gh = shutil.which("gh")
    if not gh:
        return {"error": "gh not installed"}
    owner, name = repo.split("/", 1)
    args = [gh, "api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
            "-F", f"number={number}"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=GH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"error": "timeout"}
    except OSError:
        return {"error": "unavailable"}
    try:
        answer = json.loads(r.stdout or "null")
    except ValueError:
        answer = None
    # gh exits 1 when any part of the answer has an error (no read:project scope: projectItems fails), yet prints what
    # it got: an item with a title is still a card, without its column.
    answer = answer if isinstance(answer, dict) else {}
    data = answer.get("data") if isinstance(answer.get("data"), dict) else None
    repository = data.get("repository") if data else None
    node = repository.get("issueOrPullRequest") if isinstance(repository, dict) else None
    if not isinstance(node, dict) or not node.get("title"):
        errors = answer.get("errors") if isinstance(answer.get("errors"), list) else []
        said = " ".join(f"{e.get('type', '')} {e.get('message', '')}" for e in errors if isinstance(e, dict))
        error = _error_of(f"{said} {r.stderr}")
        # An answer whose repository or item is null, without a reason we know: there is no such item
        return {"error": "not found" if error == "unavailable" and data is not None else error}
    pr = node.get("__typename") == "PullRequest"
    return {"ref": f"{repo}#{number}", "repo": repo, "number": number, "kind": "pr" if pr else "issue",
            "title": node["title"], "state": str(node.get("state") or "").lower(), "draft": bool(pr and node.get("isDraft")),
            "column": column(node.get("projectItems"), project), "url": node.get("url") or
            f"https://github.com/{repo}/{'pull' if pr else 'issues'}/{number}"}


def info(ref, now=None):
    """The card for a ref string (cached), or {error: "bad ref"} when it is no reference."""
    parsed = parse(ref)
    if not parsed:
        return {"error": "bad ref"}
    repo, number = parsed
    key = f"{repo.lower()}#{number}"
    now = time.time() if now is None else now
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    data = fetch(repo, number, config()["project"])
    with _lock:
        if len(_cache) >= CACHE_MAX:
            for k in [k for k, (until, _) in _cache.items() if until <= now] or sorted(_cache, key=lambda k: _cache[k][0])[:CACHE_MAX // 4]:
                _cache.pop(k, None)
        _cache[key] = (now + (ERROR_TTL_S if "error" in data else HIT_TTL_S), data)
    return data


def answer(ref):
    """GET /issue: (status, data). No ref: the prefixes the frontends may match (hover-refs.js loads them once)."""
    from http import HTTPStatus
    if ref is None:
        return HTTPStatus.OK, {"repos": names()}
    data = info(ref)
    return (HTTPStatus.BAD_REQUEST if data.get("error") == "bad ref" else HTTPStatus.OK), data
