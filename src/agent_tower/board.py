"""The remote MCP's board tools (mcp_remote: board, issue, card_move): the cards of the GitHub project named in
config.toml's [issues] (browser/issue_info.py has the keys), read and moved with `gh` under the tower's account.

The config, the ref matcher (a bare #812 is never a ref), the gh call and the 60 s cache are the hover cards' own:
this loads browser/issue_info.py, which needs only the standard library, from the checkout next to src/ (a host's
editable install, the image's live copy), the image's /opt/browser-tmux, or the host's installed browser terminal.

  board       one GraphQL query: the project's items, filtered by the project's own search (status:"…" repo:…)
  issue       one GraphQL query: the item, its column, labels, last comments and linked PRs or issues
  card_move   one query for the item and the Status options, then `gh project item-edit`, and a comment if asked.
              Only to the columns in [issues].movable (none by default: off until a tower lists them)
"""
from __future__ import annotations

import importlib.util
import os
import sys
from collections import Counter
from pathlib import Path

GH_TIMEOUT_S = 15    # a board's page is bigger than a hover card
LIMIT_MAX = 100      # GitHub's page size
COMMENTS = 3
COMMENT_CHARS = 600
LINKED = 5

_module = None


def info():
    """browser/issue_info.py as a module (the one already imported, as in tests, else loaded from where it lies)."""
    global _module
    if "issue_info" in sys.modules:
        return sys.modules["issue_info"]
    if _module is None:
        for path in (Path(__file__).resolve().parents[2] / "browser" / "issue_info.py",
                     Path(os.environ.get("TOWER_IMAGE_BROWSER") or "/opt/browser-tmux") / "issue_info.py",
                     Path.home() / ".local/share/browser-tmux/issue_info.py"):
            if path.is_file():
                spec = importlib.util.spec_from_file_location("agent_tower_issue_info", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                _module = module
                break
        else:
            raise RuntimeError("browser/issue_info.py is not on this machine")
    return _module


def _owner(cfg: dict) -> str | None:
    """[issues].owner, else the owner most configured repos have."""
    if cfg.get("owner"):
        return cfg["owner"]
    owners = Counter(full.split("/")[0] for full in cfg.get("repos", {}).values())
    return owners.most_common(1)[0][0] if owners else None


def _known_repo(cfg: dict, repo: str) -> bool:
    """A repo `issue` may read with the tower's gh account: one in [issues].repos, or any of the board owner's."""
    repo = repo.lower()
    owner = (_owner(cfg) or "").lower()
    return repo in {full.lower() for full in cfg.get("repos", {}).values()} or bool(owner) and \
        repo.split("/", 1)[0] == owner


def short_ref(repo: str | None, number, repos: dict) -> str | None:
    """app#812 when the repo has an alias in the config, else owner/repo#812."""
    if not repo or not isinstance(number, int):
        return None
    alias = next((a for a, full in repos.items() if full.lower() == repo.lower()), None)
    return f"{alias or repo}#{number}"


def _nodes(conn) -> list[dict]:
    return info()._nodes(conn)


def _status(item: dict) -> str | None:
    return ((item or {}).get("fieldValueByName") or {}).get("name") or None


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", " ").replace('"', " ") + '"'


CONTENT = ("number title state url updatedAt repository { nameWithOwner } labels(first: 8) { nodes { name } } "
           "assignees(first: 5) { nodes { login } }")
STATUS = 'fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }'
BOARD_QUERY = (
    "query($owner: String!, $title: String!, $first: Int!, $q: String!) { repositoryOwner(login: $owner) { "
    "... on ProjectV2Owner { projectsV2(first: 10, query: $title) { nodes { title number url "
    f"items(first: $first, query: $q) {{ totalCount nodes {{ updatedAt {STATUS} content {{ __typename "
    f"... on Issue {{ {CONTENT} }} ... on PullRequest {{ {CONTENT} isDraft }} ... on DraftIssue {{ title updatedAt }} "
    "} } } } } } } }")


def _project(cfg: dict) -> tuple[str | None, str | None, str | None]:
    """(owner, title, the problem)."""
    if not cfg.get("project"):
        return None, None, "no board: set [issues].project (its title) in ~/.config/agent-tower/config.toml"
    owner = _owner(cfg)
    if not owner:
        return None, None, "no owner for the board: set [issues].owner or [issues].repos in config.toml"
    return owner, cfg["project"], None


def _find_project(nodes: list[dict], title: str) -> dict | None:
    return next((n for n in nodes if str(n.get("title") or "").strip().lower() == title.strip().lower()), None)


def board(column: str | None = None, repo: str | None = None, limit: int = 50, now: float | None = None) -> dict:
    """The cards of the configured board, in board order: {ok, project, column, total, cards: [{ref, kind, title,
    state, column, assignees, labels, updated_at, url}]}."""
    ii = info()
    cfg = ii.config()
    owner, title, problem = _project(cfg)
    if problem:
        return {"ok": False, "error": problem}
    full = None
    if repo:
        full = ii.names(cfg["repos"]).get(repo.strip().lower()) or (repo.strip() if ii.REPO_RE.fullmatch(repo.strip())
                                                                     else None)
        if not full:
            return {"ok": False, "error": f"no repo {repo!r}: one of {', '.join(cfg['repos']) or 'owner/repo'}"}
    try:
        first = max(1, min(int(limit), LIMIT_MAX))
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": f"limit is a whole number from 1 to {LIMIT_MAX}"}
    query = " ".join(p for p in (f"status:{_quoted(column)}" if column else "", f"repo:{full}" if full else "") if p)
    key = f"board {owner} {title} {query} {first}".lower()

    def load():
        answer, stderr = ii.graphql(BOARD_QUERY, {"owner": owner, "title": title, "first": first, "q": query},
                                    GH_TIMEOUT_S)
        if "error" in answer and "data" not in answer:
            return {"error": answer["error"]}
        data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        projects = _nodes(((data.get("repositoryOwner") or {}).get("projectsV2")))
        found = _find_project(projects, title)
        if found is None:
            error = ii.errors_of(answer, stderr)
            return {"error": f"no board titled {title!r} under {owner}" if error == "unavailable" and data else error}
        items = found.get("items") or {}
        cards = []
        for item in _nodes(items):
            c = item.get("content") if isinstance(item.get("content"), dict) else {}
            kind = {"Issue": "issue", "PullRequest": "pr", "DraftIssue": "draft"}.get(c.get("__typename"))
            if not kind:
                continue   # an item gh can't show (no access to its repo)
            repo_of = (c.get("repository") or {}).get("nameWithOwner")
            cards.append({k: v for k, v in {
                "ref": short_ref(repo_of, c.get("number"), cfg["repos"]), "kind": kind, "title": c.get("title"),
                "state": "draft" if c.get("isDraft") else str(c.get("state") or "").lower() or None,
                "column": _status(item),
                "assignees": [n["login"] for n in _nodes(c.get("assignees")) if n.get("login")],
                "labels": [n["name"] for n in _nodes(c.get("labels")) if n.get("name")],
                "updated_at": c.get("updatedAt") or item.get("updatedAt"), "url": c.get("url")}.items()
                if v not in (None, [])})
        return {"project": found.get("title"), "url": found.get("url"), "total": items.get("totalCount"),
                "cards": cards}

    data = ii.cached(key, load, now)
    if "error" in data:
        return {"ok": False, "error": data["error"]}
    out = {"ok": True, "project": data["project"], "column": column, "repo": full, **data}
    if data.get("total") is not None and data["total"] > len(data["cards"]):
        out["more"] = f"{data['total'] - len(data['cards'])} more: pass a column or repo, or a bigger limit (at most " \
                      f"{LIMIT_MAX})"
    return out


REF_NODE = "number title state url repository { nameWithOwner }"
ISSUE_COMMON = ("title state url updatedAt author { login } labels(first: 10) { nodes { name } } "
                "assignees(first: 5) { nodes { login } } "
                f"comments(last: {COMMENTS}) {{ totalCount nodes {{ author {{ login }} createdAt body }} }} "
                "projectItems(first: 5) { nodes { project { title } " + STATUS + " } }")


def _issue_query() -> str:
    return (info().HEAD + f"... on Issue {{ {ISSUE_COMMON} "
            f"closedByPullRequestsReferences(first: {LINKED}, includeClosedPrs: true) {{ nodes {{ {REF_NODE} isDraft }} }} }} "
            f"... on PullRequest {{ {ISSUE_COMMON} isDraft baseRefName headRefName "
            f"closingIssuesReferences(first: {LINKED}) {{ nodes {{ {REF_NODE} }} }} }} }} }} }}")


def issue(ref: str, now: float | None = None) -> dict:
    """One issue or PR by its ref (app#812, owner/repo#812 or its URL): title, state, column, labels, assignees, the
    last comments (clipped) and the PRs that close it (an issue) or the issues it closes (a PR)."""
    ii = info()
    cfg = ii.config()
    parsed = ii.parse(ref)
    if not parsed:
        return {"ok": False, "error": f"{ref!r} is no ref: it needs its repo, e.g. "
                                      f"{next(iter(cfg['repos']), 'app')}#812 or owner/repo#812"}
    repo, number = parsed
    owner, name = repo.split("/", 1)
    if not _known_repo(cfg, repo):
        known = sorted(set(cfg.get("repos", {}).values()))
        return {"ok": False, "error": f"{repo} is not one of the tower's repos ([issues].repos: "
                                      f"{', '.join(known) or 'none'}; or the board owner's {_owner(cfg) or '…'}/…)"}

    def load():
        answer, stderr = ii.graphql(_issue_query(), {"owner": owner, "name": name, "number": number}, GH_TIMEOUT_S)
        if "error" in answer and "data" not in answer:
            return {"error": answer["error"]}
        data = answer.get("data") if isinstance(answer.get("data"), dict) else None
        node = ((data or {}).get("repository") or {}).get("issueOrPullRequest")
        if not isinstance(node, dict) or not node.get("title"):
            error = ii.errors_of(answer, stderr)
            return {"error": "not found" if error == "unavailable" and data is not None else error}
        pr = node.get("__typename") == "PullRequest"
        links = node.get("closingIssuesReferences" if pr else "closedByPullRequestsReferences")
        comments = node.get("comments") or {}
        return {k: v for k, v in {
            "ref": short_ref(repo, number, cfg["repos"]), "repo": repo, "number": number, "kind": "pr" if pr else "issue",
            "title": node["title"], "state": "draft" if pr and node.get("isDraft") else str(node.get("state") or "").lower(),
            "column": ii.column(node.get("projectItems"), cfg["project"]), "url": node.get("url"),
            "author": ii._login(node.get("author")), "updated_at": node.get("updatedAt"),
            "labels": [n["name"] for n in _nodes(node.get("labels")) if n.get("name")],
            "assignees": [n["login"] for n in _nodes(node.get("assignees")) if n.get("login")],
            "base": node.get("baseRefName"), "head": node.get("headRefName"),
            "comment_count": comments.get("totalCount"),
            "last_comments": [{"author": ii._login(c.get("author")), "at": c.get("createdAt"),
                               "text": ii.plain(c.get("body"), COMMENT_CHARS)} for c in _nodes(comments)],
            "closes" if pr else "linked_prs": [
                {"ref": short_ref((n.get("repository") or {}).get("nameWithOwner"), n.get("number"), cfg["repos"]),
                 "title": n.get("title"), "state": "draft" if n.get("isDraft") else str(n.get("state") or "").lower()}
                for n in _nodes(links) if isinstance(n.get("number"), int)]}.items() if v not in (None, [])}

    data = ii.cached(f"{repo.lower()}#{number} board", load, now)
    return {"ok": False, "error": data["error"]} if "error" in data else {"ok": True, **data}


def _move_query() -> str:
    items = ("projectItems(first: 10) { nodes { id project { id title field(name: \"Status\") { "
             "... on ProjectV2SingleSelectField { id options { id name } } } } " + STATUS + " } }")
    return info().HEAD + f"... on Issue {{ title {items} }} ... on PullRequest {{ title {items} }} }} }} }}"


def _forget(ii, repo: str, number: int) -> None:
    """A moved card: drop its cached cards and every cached board page."""
    with ii._lock:
        for k in [k for k in ii._cache if k.startswith((f"{repo.lower()}#{number}", "board "))]:
            ii._cache.pop(k, None)


def move(ref: str, column: str, comment: str | None = None, client: str = "chat bot") -> dict:
    """Move the card of `ref` on the configured board to `column` (one of [issues].movable), and comment on the issue
    or PR if a comment is given, signed as the board's agents sign and saying it came from the chat bot."""
    ii = info()
    cfg = ii.config()
    allowed = cfg.get("movable") or []
    if not allowed:
        return {"ok": False, "error": "moving cards is off on this tower: [issues].movable in "
                                      "~/.config/agent-tower/config.toml lists the columns card_move may move to"}
    target = next((m for m in allowed if m.strip().lower() == str(column or "").strip().lower()), None)
    if target is None:
        return {"ok": False, "error": f"{column!r} is not a column card_move may move to: {', '.join(allowed)}"}
    _, title, problem = _project(cfg)
    if problem:
        return {"ok": False, "error": problem}
    parsed = ii.parse(ref)
    if not parsed:
        return {"ok": False, "error": f"{ref!r} is no ref: it needs its repo, e.g. app#812 or owner/repo#812"}
    repo, number = parsed
    owner, name = repo.split("/", 1)
    answer, stderr = ii.graphql(_move_query(), {"owner": owner, "name": name, "number": number}, GH_TIMEOUT_S)
    if "error" in answer and "data" not in answer:
        return {"ok": False, "error": answer["error"]}
    node = (((answer.get("data") or {}).get("repository") or {}).get("issueOrPullRequest")
            if isinstance(answer.get("data"), dict) else None)
    if not isinstance(node, dict) or not node.get("title"):
        return {"ok": False, "error": ii.errors_of(answer, stderr)}
    item = next((n for n in _nodes(node.get("projectItems"))
                 if str((n.get("project") or {}).get("title") or "").strip().lower() == title.strip().lower()), None)
    if item is None:
        return {"ok": False, "error": f"{ref} is not on the board {title!r}"}
    field = (item.get("project") or {}).get("field") or {}
    option = next((o for o in field.get("options") or [] if str(o.get("name") or "").strip().lower()
                   == target.strip().lower()), None)
    if not field.get("id") or option is None:
        names = ", ".join(o.get("name", "") for o in field.get("options") or [])
        return {"ok": False, "error": f"the board has no column {target!r}" + (f" (it has: {names})" if names else "")}
    was = _status(item)
    out = {"ok": True, "ref": short_ref(repo, number, cfg["repos"]), "title": node["title"], "from": was,
           "column": option["name"]}
    if was != option["name"]:
        r = ii.gh(["project", "item-edit", "--id", item["id"], "--project-id", item["project"]["id"],
                   "--field-id", field["id"], "--single-select-option-id", option["id"]], GH_TIMEOUT_S)
        if isinstance(r, dict) or r.returncode != 0:
            return {"ok": False, "error": "the card could not move: " + (r["error"] if isinstance(r, dict)
                                                                         else ii._error_of(r.stderr))}
        _forget(ii, repo, number)
    else:
        out["note"] = "it was in that column already"
    if comment and comment.strip():
        did = "left this card in" if out.get("note") else "moved this card to"
        body = (f"{cfg.get('sign') or '🤖'} {comment.strip()}\n\n_{client}, the user's chat bot over the Tower's MCP, "
                f"{did} **{option['name']}** on the user's word._")
        r = ii.gh(["api", f"repos/{repo}/issues/{number}/comments", "-f", f"body={body}"], GH_TIMEOUT_S)
        if isinstance(r, dict) or r.returncode != 0:
            out["comment_error"] = r["error"] if isinstance(r, dict) else ii._error_of(r.stderr)
        else:
            out["commented"] = True
    return out
