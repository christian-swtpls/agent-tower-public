"""Issue and PR hover cards (hover-refs.js, `GET /issue?ref=…`): title, state and board column of one reference.

A reference needs a prefix; a bare `#1235` is never one (the owner's rule). What counts:

    app#812                       an alias from config.toml ([score].repos, merged with [issues].repos)
    lola-market-app#812           the repo part of a configured full name
    owner/repo#812                any repo
    https://github.com/owner/repo/issues/812, …/pull/812

    [issues]                      # optional; a tower without the score feature names its repos here
    repos = { app = "acme/acme-app" }
    project = "Acme board"        # several boards: the one whose title this is gives the column
    owner = "acme"                # who owns that board (default: the owner most repos above have)
    movable = ["Ready for staging"]   # the columns the remote MCP's card_move may move a card to (default: none)
    sign = "🤖"                   # how the board's agents start their comments (default 🤖)

The data comes from the `gh` CLI under the tower's signed-in account (one GraphQL query per ref, argv only, no
shell), cached in memory: 60 s for an answer, 30 s for an error. hover-refs.js holds the same matcher (REF_SOURCE);
tests check both against the same cases. The remote MCP's board tools (src/agent_tower/board.py) load this file too,
for the same config, matcher, gh call and cache: it needs nothing but the standard library.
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


EMPTY = {"repos": {}, "project": None, "owner": None, "movable": [], "sign": "🤖"}


def config():
    """{"repos": {alias: owner/repo}, "project", "owner", "movable", "sign"} from config.toml; mtime-cached, the
    defaults (EMPTY) when it is broken."""
    try:
        mtime = CONFIG.stat().st_mtime_ns
        if _config_cache[0] == mtime:
            return _config_cache[1]
        data = tomllib.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return dict(EMPTY)
    repos = {}
    for table in (data.get("score"), data.get("issues")):     # [issues] wins over [score]
        given = table.get("repos") if isinstance(table, dict) else None
        if isinstance(given, dict):
            repos.update({str(k): v for k, v in given.items() if isinstance(v, str) and REPO_RE.fullmatch(v)})
    issues = data.get("issues") if isinstance(data.get("issues"), dict) else {}
    text = lambda k: issues.get(k).strip() if isinstance(issues.get(k), str) and issues.get(k).strip() else None  # noqa: E731
    movable = issues.get("movable") if isinstance(issues.get("movable"), list) else []
    out = {"repos": repos, "project": text("project"), "owner": text("owner"),
           "movable": [m.strip() for m in movable if isinstance(m, str) and m.strip()], "sign": text("sign") or "🤖"}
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
HEAD = "query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) { " \
       "issueOrPullRequest(number: $number) { __typename "
QUERY = (HEAD + f"... on Issue {{ title state url {ITEMS} }} "
         f"... on PullRequest {{ title state isDraft url {ITEMS} }} }} }} }}")
# The second, slower card (?more=1): who, when, labels, the start of the text, the last comment, and what it links to.
COMMON = ("author { login } createdAt updatedAt body commentCount: comments { totalCount } "
          "labels(first: 6) { nodes { name } } assignees(first: 3) { nodes { login } } "
          "lastComment: comments(last: 1) { nodes { author { login } createdAt body } }")
REF_NODE = "number title state repository { nameWithOwner }"
QUERY_MORE = (HEAD + f"... on Issue {{ title state url {ITEMS} {COMMON} "
              f"closedByPullRequestsReferences(first: 3, includeClosedPrs: true) {{ nodes {{ {REF_NODE} isDraft }} }} }} "
              f"... on PullRequest {{ title state isDraft url {ITEMS} {COMMON} reviewDecision additions deletions "
              "baseRefName headRefName commits(last: 1) { nodes { commit { statusCheckRollup { state } } } } "
              f"closingIssuesReferences(first: 3) {{ nodes {{ {REF_NODE} }} }} }} }} }} }}")
EXCERPT_CHARS, COMMENT_CHARS = 220, 160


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


_STRIP = [
    (re.compile(r"<!--.*?-->", re.S), " "),
    (re.compile(r"^ {0,3}(```|~~~).*?(^ {0,3}\1[^\n]*$|\Z)", re.S | re.M), " "),   # fenced code
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), " "),                                   # images
    (re.compile(r"<img\b[^>]*>", re.I), " "),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),                                 # [text](url) -> text
    (re.compile(r"\[([^\]]+)\]\[[^\]]*\]"), r"\1"),                                # [text][ref]
    (re.compile(r"^ {0,3}\[[^\]]+\]:\s*\S+.*$", re.M), " "),                      # [ref]: url
    (re.compile(r"<(https?://[^>\s]+)>"), r"\1"),
    (re.compile(r"</?[A-Za-z][^>]*>"), " "),                                       # other HTML tags
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"^ {0,3}(#{1,6}|>+|[-*+]\s+\[[ xX]\]|[-*+]|\d+[.)])\s+", re.M), ""),  # headings, quotes, lists
    (re.compile(r"^ {0,3}([-*_]\s*){3,}$", re.M), " "),                            # rules
    (re.compile(r"(\*\*|__|~~)(?=\S)(.+?)(?<=\S)\1"), r"\2"),
    (re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\w)"), r"\1"),
    (re.compile(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?!\w)"), r"\1"),
    (re.compile(r"&nbsp;"), " "), (re.compile(r"&amp;"), "&"), (re.compile(r"&lt;"), "<"), (re.compile(r"&gt;"), ">"),
    (re.compile(r"\|"), " "),
]


def plain(text, limit):
    """Markdown/HTML as one line of plain text, at most limit characters (cut at a word, then "…"); None when empty."""
    if not isinstance(text, str):
        return None
    for pattern, repl in _STRIP:
        text = pattern.sub(repl, text)
    text = " ".join(text.split())
    if len(text) > limit:
        cut = text[:limit - 1]
        cut = cut[:cut.rfind(" ")] if " " in cut[limit // 2:] else cut
        text = cut.rstrip(" ,.;:-") + "…"
    return text or None


def _nodes(conn):
    return [n for n in ((conn or {}).get("nodes") or []) if isinstance(n, dict)] if isinstance(conn, dict) else []


def _login(actor):
    return actor.get("login") if isinstance(actor, dict) else None


def _refs(conn, draft=False):
    out = []
    for n in _nodes(conn)[:3]:
        if not isinstance(n.get("number"), int):
            continue
        row = {"number": n["number"], "repo": (n.get("repository") or {}).get("nameWithOwner"),
               "title": n.get("title"), "state": str(n.get("state") or "").lower() or None}
        if draft:
            row["draft"] = bool(n.get("isDraft"))
        out.append(row)
    return out


def more_fields(node):
    """The ?more=1 extras of a GraphQL item; a field gh left out (scope, error) is None."""
    pr = node.get("__typename") == "PullRequest"
    has = lambda k: k in node and node[k] is not None   # noqa: E731
    last = (_nodes(node.get("lastComment")) or [None])[-1]
    out = {"author": _login(node.get("author")), "created_at": node.get("createdAt"), "updated_at": node.get("updatedAt"),
           "comments": (node.get("commentCount") or {}).get("totalCount") if has("commentCount") else None,
           "labels": [n["name"] for n in _nodes(node.get("labels")) if n.get("name")][:6] if has("labels") else None,
           "assignees": [n["login"] for n in _nodes(node.get("assignees")) if n.get("login")][:3] if has("assignees") else None,
           "excerpt": plain(node.get("body"), EXCERPT_CHARS),
           "last_comment": {"author": _login(last.get("author")), "at": last.get("createdAt"),
                            "text": plain(last.get("body"), COMMENT_CHARS)} if last else None}
    if pr:
        commit = ((_nodes(node.get("commits")) or [{}])[-1].get("commit") or {})
        rollup = commit.get("statusCheckRollup")
        out.update({"review": str(node["reviewDecision"]).lower() if has("reviewDecision") else None,
                    "checks": str(rollup["state"]).lower() if isinstance(rollup, dict) and rollup.get("state") else None,
                    "additions": node.get("additions"), "deletions": node.get("deletions"),
                    "base": node.get("baseRefName"), "head": node.get("headRefName"),
                    "closing_issues": _refs(node["closingIssuesReferences"]) if has("closingIssuesReferences") else None})
    else:
        out["linked_prs"] = _refs(node["closedByPullRequestsReferences"], draft=True) \
            if has("closedByPullRequestsReferences") else None
    return out


def gh(args, timeout=GH_TIMEOUT_S):
    """Run `gh <args>` (argv, no shell): the CompletedProcess, or {"error"} when gh is missing or does not answer."""
    path = shutil.which("gh")
    if not path:
        return {"error": "gh not installed"}
    try:
        return subprocess.run([path, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": "timeout"}
    except OSError:
        return {"error": "unavailable"}


def graphql(query, variables, timeout=GH_TIMEOUT_S):
    """One GraphQL query through gh: (answer dict, gh's stderr), or ({"error"}, "") when gh did not run. Strings go
    as -f, numbers as -F."""
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-F" if isinstance(v, int) and not isinstance(v, bool) else "-f", f"{k}={v}"]
    r = gh(args, timeout)
    if isinstance(r, dict):
        return r, ""
    try:
        answer = json.loads(r.stdout or "null")
    except ValueError:
        answer = None
    return (answer if isinstance(answer, dict) else {}), r.stderr or ""


def errors_of(answer, stderr=""):
    """What went wrong, as _error_of says it, from an answer's errors and gh's stderr."""
    errors = answer.get("errors") if isinstance(answer.get("errors"), list) else []
    said = " ".join(f"{e.get('type', '')} {e.get('message', '')}" for e in errors if isinstance(e, dict))
    return _error_of(f"{said} {stderr}")


def fetch(repo, number, project=None, more=False):
    """The card for owner/repo#number from gh: {ref, repo, number, kind, title, state, draft, column, url} (more: plus
    more_fields) or {error}."""
    owner, name = repo.split("/", 1)
    answer, stderr = graphql(QUERY_MORE if more else QUERY, {"owner": owner, "name": name, "number": number})
    if "error" in answer and "data" not in answer:
        return {"error": answer["error"]}
    # gh exits 1 when any part of the answer has an error (no read:project scope: projectItems fails), yet prints what
    # it got: an item with a title is still a card, without its column.
    data = answer.get("data") if isinstance(answer.get("data"), dict) else None
    repository = data.get("repository") if data else None
    node = repository.get("issueOrPullRequest") if isinstance(repository, dict) else None
    if not isinstance(node, dict) or not node.get("title"):
        error = errors_of(answer, stderr)
        # An answer whose repository or item is null, without a reason we know: there is no such item
        return {"error": "not found" if error == "unavailable" and data is not None else error}
    pr = node.get("__typename") == "PullRequest"
    card = {"ref": f"{repo}#{number}", "repo": repo, "number": number, "kind": "pr" if pr else "issue",
            "title": node["title"], "state": str(node.get("state") or "").lower(), "draft": bool(pr and node.get("isDraft")),
            "column": column(node.get("projectItems"), project), "url": node.get("url") or
            f"https://github.com/{repo}/{'pull' if pr else 'issues'}/{number}"}
    return {**card, **more_fields(node)} if more else card


def info(ref, now=None, more=False):
    """The card for a ref string (cached; the more card under its own key), or {error: "bad ref"} for no reference."""
    parsed = parse(ref)
    if not parsed:
        return {"error": "bad ref"}
    repo, number = parsed
    key = f"{repo.lower()}#{number}" + (" more" if more else "")
    return cached(key, lambda: fetch(repo, number, config()["project"], more=more), now)


def cached(key, load, now=None):
    """load() under `key` in the cache: HIT_TTL_S for an answer, ERROR_TTL_S for an {error}."""
    now = time.time() if now is None else now
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    data = load()
    with _lock:
        if len(_cache) >= CACHE_MAX:
            for k in [k for k, (until, _) in _cache.items() if until <= now] or sorted(_cache, key=lambda k: _cache[k][0])[:CACHE_MAX // 4]:
                _cache.pop(k, None)
        _cache[key] = (now + (ERROR_TTL_S if "error" in data else HIT_TTL_S), data)
    return data


def answer(ref, more=False):
    """GET /issue: (status, data). No ref: the prefixes the frontends may match (hover-refs.js loads them once)."""
    from http import HTTPStatus
    if ref is None:
        return HTTPStatus.OK, {"repos": names()}
    data = info(ref, more=more)
    return (HTTPStatus.BAD_REQUEST if data.get("error") == "bad ref" else HTTPStatus.OK), data
