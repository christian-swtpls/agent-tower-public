"""Issue and PR hover cards: the ref matcher (browser/issue_info.py and hover-refs.js, the same cases), the gh lookup
with its cache (a faked gh, never the real one), GET /issue, and where the files are served."""
import io
import json
import shutil
import subprocess
import sys
from http import HTTPStatus
from http.client import HTTPMessage
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "browser"))
import issue_info  # noqa: E402
import window_bar  # noqa: E402

REPOS = {"app": "acme/acme-app", "backend": "acme/acme-api", "web": "acme/acme-web"}
CONFIG = ('[score]\nrepos = { app = "acme/acme-app", backend = "acme/acme-api", bad = "no slash" }\n'
          '[issues]\nrepos = { web = "acme/acme-web" }\nproject = "Acme board"\n')

# text -> [(matched text, repo, number, kind)]
CASES = [
    ("see app#812 now", [("app#812", "acme/acme-app", 812, None)]),
    ("(backend#3437).", [("backend#3437", "acme/acme-api", 3437, None)]),
    ("acme-app#5 and ACME-API#6", [("acme-app#5", "acme/acme-app", 5, None), ("ACME-API#6", "acme/acme-api", 6, None)]),
    ("web#7", [("web#7", "acme/acme-web", 7, None)]),
    ("other/thing#42", [("other/thing#42", "other/thing", 42, None)]),
    ("https://github.com/o/r/issues/12 and https://github.com/o/r.js/pull/13/files",
     [("https://github.com/o/r/issues/12", "o/r", 12, "issue"), ("https://github.com/o/r.js/pull/13", "o/r.js", 13, "pr")]),
    ("fix #1235 now", []),
    ("#1235", []),
    ("color: #fff; background: #1e1e1e; x#1e1e1e", []),
    ("&#123; and app&#123; and &#x1F600;", []),
    ("unknown#5 my-app#1 xapp#2", []),
    ("app#12345678 app#812abc app#", []),
    ("https://example.com/a/b#12 path/to/app#12", []),
    ("app#1234567", [("app#1234567", "acme/acme-app", 1234567, None)]),
]


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    monkeypatch.setattr(issue_info, "CONFIG", path)
    monkeypatch.setattr(issue_info, "_config_cache", [None, {}])
    monkeypatch.setattr(issue_info, "_cache", {})
    return path


def flat(found):
    return [(f["text"], f["repo"], f["number"], f["kind"]) for f in found]


@pytest.mark.parametrize("text,want", CASES)
def test_the_python_matcher_needs_a_prefix(text, want):
    assert flat(issue_info.find(text)) == want


def test_config_merges_issues_over_score_and_drops_bad_names(config):
    assert issue_info.config() == {"repos": REPOS, "project": "Acme board", "owner": None, "movable": [], "sign": "🤖"}
    assert issue_info.names()["acme-api"] == "acme/acme-api" and "bad" not in issue_info.names()
    config.write_text("not toml [")
    issue_info._config_cache[:] = [None, {}]
    assert issue_info.config() == issue_info.EMPTY and issue_info.find("app#1") == []


def test_parse_takes_exactly_one_whole_ref():
    assert issue_info.parse("app#812") == ("acme/acme-app", 812)
    assert issue_info.parse(" https://github.com/o/r/pull/3 ") == ("o/r", 3)
    for bad in ("#812", "app#812 web#1", "x app#812", "app#812;rm", "", None, "a/b#1" + "x" * 400, 5):
        assert issue_info.parse(bad) is None


# ---------------------------------------------------------------- the same cases in hover-refs.js (node)

NODE = shutil.which("node")
JS = """
const fs = require('fs')
global.window = {}
eval(fs.readFileSync(process.argv[1], 'utf8'))
const H = window.HoverRefs, names = H.namesOf(JSON.parse(process.argv[3]))
console.log(JSON.stringify({source: H.REF_SOURCE, found: JSON.parse(process.argv[2]).map(t => H.find(t, names)
  .map(f => [f.text, f.repo, f.number, f.kind, f.ref, f.url]))}))
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_js_matcher_is_the_same():
    r = subprocess.run([NODE, "-e", JS, str(ROOT / "browser/hover-refs.js"), json.dumps([t for t, _ in CASES]), json.dumps(REPOS)],
                       capture_output=True, text=True, check=True)
    out = json.loads(r.stdout)
    assert out["source"] == issue_info.REF_SOURCE.replace("(?P<", "(?<")
    assert [[tuple(f[:4]) for f in found] for found in out["found"]] == [want for _, want in CASES]
    urls = out["found"][5]
    assert [f[4:] for f in urls] == [["o/r#12", "https://github.com/o/r/issues/12"], ["o/r.js#13", "https://github.com/o/r.js/pull/13"]]


# ---------------------------------------------------------------- gh, faked

def item(title, status):
    return {"project": {"title": title}, "fieldValueByName": {"name": status} if status else None}


def gh_answer(node, errors=None):
    out = {"data": {"repository": {"issueOrPullRequest": node}}}
    if errors:
        out["errors"] = errors
    return json.dumps(out)


@pytest.fixture
def gh(monkeypatch):
    """Replies in order: (stdout, stderr, returncode) or an exception; calls are recorded."""
    state = {"replies": [], "calls": []}

    def run(args, **kw):
        state["calls"].append((args, kw))
        reply = state["replies"].pop(0)
        if isinstance(reply, BaseException):
            raise reply
        out, err, code = reply
        return subprocess.CompletedProcess(args, code, out, err)
    monkeypatch.setattr(issue_info.shutil, "which", lambda name: "/fake/gh")
    monkeypatch.setattr(issue_info.subprocess, "run", run)
    return state


def test_an_issue_with_its_column_on_the_configured_project(gh):
    gh["replies"].append((gh_answer({"__typename": "Issue", "title": "Fix login", "state": "OPEN",
                                     "url": "https://github.com/acme/acme-app/issues/812",
                                     "projectItems": {"nodes": [item("Other", "Done"), item("Acme board", "Building")]}}), "", 0))
    assert issue_info.info("app#812") == {"ref": "acme/acme-app#812", "repo": "acme/acme-app", "number": 812, "kind": "issue",
                                          "title": "Fix login", "state": "open", "draft": False, "column": "Building",
                                          "url": "https://github.com/acme/acme-app/issues/812"}
    args, kw = gh["calls"][0]
    assert args[:3] == ["/fake/gh", "api", "graphql"] and "owner=acme" in args and "name=acme-app" in args
    assert "number=812" in args and kw["timeout"] == issue_info.GH_TIMEOUT_S < 5 and "shell" not in kw


def test_without_the_configured_project_the_first_status_wins(gh, config):
    config.write_text('[issues]\nrepos = { app = "acme/acme-app" }\n')
    gh["replies"].append((gh_answer({"__typename": "PullRequest", "title": "Draft it", "state": "OPEN", "isDraft": True,
                                     "url": "u", "projectItems": {"nodes": [item("A", None), item("B", "Review on test")]}}), "", 0))
    got = issue_info.info("acme/acme-app#9")
    assert (got["kind"], got["draft"], got["column"]) == ("pr", True, "Review on test")


def test_a_merged_pr_without_the_project_scope_still_has_a_card(gh):
    gh["replies"].append((gh_answer({"__typename": "PullRequest", "title": "Ship", "state": "MERGED", "isDraft": False,
                                     "url": "u", "projectItems": None},
                                    errors=[{"type": "INSUFFICIENT_SCOPES", "message": "read:project"}]), "gh: error", 1))
    got = issue_info.info("https://github.com/o/r/pull/4")
    assert (got["state"], got["column"], got["title"]) == ("merged", None, "Ship")


def test_errors_are_quiet_and_cached_briefly(gh):
    gh["replies"] += [
        (gh_answer(None, errors=[{"type": "NOT_FOUND", "message": "Could not resolve to an issue or pull request"}]), "", 1),
        (json.dumps({"data": {"repository": None}}), "", 1),
        ("", "To get started with GitHub CLI, please run:  gh auth login", 4),
        subprocess.TimeoutExpired("gh", 3.5),
        ("garbage", "", 1)]
    assert issue_info.info("app#1") == {"error": "not found"}
    assert issue_info.info("nope/nope#1") == {"error": "not found"}
    assert issue_info.info("app#2") == {"error": "gh not signed in"}
    assert issue_info.info("app#3", now=1000) == {"error": "timeout"}
    assert issue_info.info("app#3", now=1000 + issue_info.ERROR_TTL_S - 1) == {"error": "timeout"}   # cached
    assert issue_info.info("app#3", now=1000 + issue_info.ERROR_TTL_S + 1) == {"error": "unavailable"}
    assert len(gh["calls"]) == 5


def test_hits_are_cached_per_ref_and_bad_refs_never_reach_gh(gh):
    gh["replies"].append((gh_answer({"__typename": "Issue", "title": "T", "state": "CLOSED", "url": "u",
                                     "projectItems": {"nodes": []}}), "", 0))
    first = issue_info.info("app#5", now=100)
    assert issue_info.info("acme/ACME-APP#5", now=100 + issue_info.HIT_TTL_S - 1) == first   # same item, cached
    assert first["state"] == "closed" and first["column"] is None
    for bad in ("#5", "app#5; rm -rf /", "-F x=1#2", "unknown#5"):
        assert issue_info.info(bad) == {"error": "bad ref"}
    assert len(gh["calls"]) == 1


def test_without_gh(monkeypatch):
    monkeypatch.setattr(issue_info.shutil, "which", lambda name: None)
    assert issue_info.info("app#1") == {"error": "gh not installed"}


def test_the_cache_stays_small(gh, monkeypatch):
    monkeypatch.setattr(issue_info, "CACHE_MAX", 8)
    gh["replies"] += [("", "boom", 1)] * 20
    for n in range(20):
        issue_info.info(f"app#{n + 1}", now=0)
    assert len(issue_info._cache) <= 8


# ---------------------------------------------------------------- GET /issue through the real handler

def get(path):
    request = object.__new__(window_bar.handler("main", "https://box.example"))
    request.headers = HTTPMessage()
    request.path, request.rfile = path, io.BytesIO(b"")
    sent = []
    request.send = lambda status, data, kind="application/json": sent.append((status, data, kind))
    request.do_GET()
    return sent[0]


def test_the_issue_route(gh):
    gh["replies"].append((gh_answer({"__typename": "Issue", "title": "Hi", "state": "OPEN", "url": "u",
                                     "projectItems": {"nodes": [item("Acme board", "Backlog")]}}), "", 0))
    status, data, _ = get("/issue?ref=app%23812")
    assert status == HTTPStatus.OK and data["title"] == "Hi" and data["column"] == "Backlog"
    assert get("/issue?ref=%231235")[:2] == (HTTPStatus.BAD_REQUEST, {"error": "bad ref"})
    assert get("/issue?ref=")[:2] == (HTTPStatus.BAD_REQUEST, {"error": "bad ref"})
    assert get("/issue") == (HTTPStatus.OK, {"repos": issue_info.names()}, "application/json")
    assert get("/issue")[1]["repos"]["app"] == "acme/acme-app"
    assert len(gh["calls"]) == 1


def test_the_files_are_served_inlined_and_installed():
    status, body, kind = get("/hover-refs.js")
    assert status == HTTPStatus.OK and kind == "text/javascript" and b"HoverRefs" in body
    assert get("/hover-refs.css")[2] == "text/css"
    assert {"hover-refs.js", "hover-refs.css"} <= set(window_bar.PAGE_FILES)
    install = (ROOT / "browser/install.sh").read_text()
    assert all(name in install for name in ("issue_info.py", "hover-refs.js", "hover-refs.css"))
    for caddyfile in ("browser/Caddyfile", "docker/Caddyfile"):   # test_browser checks every route; these by name
        assert " /issue /hover-refs.js /hover-refs.css" in (ROOT / caddyfile).read_text()


def test_the_opencode_pages_load_it_from_the_window_bar():
    tools = (ROOT / "src/agent_tower/opencode2_tools.js").read_text()   # read per request: old pages get it too
    assert 's.src = "/hover-refs.js"; s.dataset.mode = "opencode"' in tools
    assert '<script src="/hover-refs.js" data-mode="dom" defer></script>' in (ROOT / "src/agent_tower/opencode_web.js").read_text()


# ---------------------------------------------------------------- the second card (?more=1)

ISSUE_MORE = {"__typename": "Issue", "title": "Fix login", "state": "OPEN", "url": "u",
              "projectItems": {"nodes": [item("Acme board", "Building")]},
              "author": {"login": "ana"}, "createdAt": "2026-12-28T10:00:00Z", "updatedAt": "2026-12-31T08:00:00Z",
              "body": "## Steps\n\nSee [the log](https://x.example/log) and ![shot](https://x.example/a.png)\n\n```sh\nsecret --flag\n```\n"
                      "- **Safari** only <!-- hidden --> <b>always</b> `code`",
              "commentCount": {"totalCount": 4}, "labels": {"nodes": [{"name": f"l{i}"} for i in range(8)]},
              "assignees": {"nodes": [{"login": "bo"}, {"login": "cy"}]},
              "lastComment": {"nodes": [{"author": {"login": "bo"}, "createdAt": "2026-12-31T07:00:00Z", "body": "Fixed in *#3433*. " + "x " * 200}]},
              "closedByPullRequestsReferences": {"nodes": [
                  {"number": 3433, "title": "Rotate", "state": "MERGED", "isDraft": False, "repository": {"nameWithOwner": "acme/acme-api"}}]}}


def test_more_for_an_issue_maps_every_field_and_strips_the_text(gh):
    gh["replies"].append((gh_answer(ISSUE_MORE), "", 0))
    got = issue_info.info("app#812", more=True)
    assert (got["title"], got["column"], got["author"], got["comments"]) == ("Fix login", "Building", "ana", 4)
    assert got["labels"] == [f"l{i}" for i in range(6)] and got["assignees"] == ["bo", "cy"]
    assert got["excerpt"] == "Steps See the log and Safari only always code"
    assert got["last_comment"]["author"] == "bo" and got["last_comment"]["text"].startswith("Fixed in #3433. x x")
    assert got["last_comment"]["text"].endswith("…") and len(got["last_comment"]["text"]) <= issue_info.COMMENT_CHARS
    assert got["linked_prs"] == [{"number": 3433, "repo": "acme/acme-api", "title": "Rotate", "state": "merged", "draft": False}]
    assert "review" not in got
    query = next(a for a in gh["calls"][0][0] if a.startswith("query="))
    assert "closedByPullRequestsReferences" in query and "lastComment: comments(last: 1)" in query


def test_more_for_a_pr_and_missing_fields_are_null(gh):
    pr = {"__typename": "PullRequest", "title": "Ship", "state": "OPEN", "isDraft": False, "url": "u", "projectItems": None,
          "author": None, "createdAt": "2026-12-30T00:00:00Z", "updatedAt": None, "body": "", "commentCount": None,
          "labels": None, "assignees": {"nodes": []}, "lastComment": {"nodes": []}, "reviewDecision": "CHANGES_REQUESTED",
          "additions": 120, "deletions": 30, "baseRefName": "develop", "headRefName": "feat/x",
          "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]},
          "closingIssuesReferences": {"nodes": [{"number": 7, "title": "Bug", "state": "OPEN", "repository": {"nameWithOwner": "o/r"}}]}}
    gh["replies"].append((gh_answer(pr, errors=[{"type": "INSUFFICIENT_SCOPES", "message": "read:project"}]), "", 1))
    got = issue_info.info("o/r#5", more=True)
    assert {k: got[k] for k in ("author", "updated_at", "comments", "labels", "assignees", "excerpt", "last_comment")} == \
        {"author": None, "updated_at": None, "comments": None, "labels": None, "assignees": [], "excerpt": None, "last_comment": None}
    assert (got["review"], got["checks"], got["additions"], got["deletions"], got["base"], got["head"]) == \
        ("changes_requested", "failure", 120, 30, "develop", "feat/x")
    assert got["closing_issues"] == [{"number": 7, "repo": "o/r", "title": "Bug", "state": "open"}] and "linked_prs" not in got
    gh["replies"].append((gh_answer({**pr, "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]},
                                     "reviewDecision": None, "closingIssuesReferences": None}), "", 0))
    got = issue_info.info("o/r#6", more=True)
    assert (got["checks"], got["review"], got["closing_issues"]) == (None, None, None)


def test_more_has_its_own_cache_key_and_route(gh):
    gh["replies"] += [(gh_answer({"__typename": "Issue", "title": "T", "state": "OPEN", "url": "u", "projectItems": None}), "", 0),
                      (gh_answer(ISSUE_MORE), "", 0)]
    status, fast, _ = get("/issue?ref=app%23812")
    assert status == HTTPStatus.OK and "author" not in fast
    status, more, _ = get("/issue?ref=app%23812&more=1")
    assert status == HTTPStatus.OK and more["author"] == "ana" and more["title"] == "Fix login"
    assert get("/issue?ref=app%23812&more=1")[1] is more and get("/issue?ref=app%23812")[1] is fast   # both cached
    assert len(gh["calls"]) == 2 and not any(a.startswith("query=") and "lastComment" in a for a in gh["calls"][0][0])
    assert get("/issue?ref=%23812&more=1")[:2] == (HTTPStatus.BAD_REQUEST, {"error": "bad ref"})


def test_plain_text_of_markdown():
    assert issue_info.plain(None, 50) is None and issue_info.plain("  \n ", 50) is None
    assert issue_info.plain("a [b](http://c) <https://d.example> &amp; snake_case *em* __strong__ ~~gone~~", 200) == \
        "a b https://d.example & snake_case em strong gone"
    assert issue_info.plain("> quote\n1. one\n- [x] done\n---\n| a | b |", 200) == "quote one done a b"
    cut = issue_info.plain("word " * 100, 40)
    assert cut.endswith("…") and len(cut) <= 40 and "wor…" not in cut


MORE_JS = """
const fs = require('fs')
global.window = {}
eval(fs.readFileSync(process.argv[1], 'utf8'))
const H = window.HoverRefs, now = Date.parse('2026-12-31T10:00:00Z'), names = H.namesOf({app: 'acme/acme-app', backend: 'acme/acme-api'})
const issue = {kind: 'issue', repo: 'acme/acme-app', author: 'ana', created_at: '2026-12-28T10:00:00Z', updated_at: '2026-12-31T08:00:00Z',
  comments: 4, labels: ['bug', 'web'], assignees: ['bo'], excerpt: 'Steps…', last_comment: {author: 'bo', at: '2026-12-31T09:58:00Z', text: 'Fixed.'},
  linked_prs: [{number: 2833, repo: 'acme/acme-app', state: 'open', draft: true, title: 'Keep it'},
               {number: 3433, repo: 'acme/acme-api', state: 'merged', draft: false, title: 'Rotate'}]}
const pr = {kind: 'pr', repo: 'o/r', author: null, created_at: null, comments: 0, labels: null, review: 'review_required', checks: 'pending',
  additions: 120, deletions: 30, base: 'develop', head: 'feat/x', closing_issues: [{number: 7, repo: 'o/r', state: 'open', title: 'Bug'}]}
console.log(JSON.stringify({
  ago: ['2026-12-31T09:59:30Z', '2026-12-31T09:15:00Z', '2026-12-31T07:00:00Z', '2026-12-28T10:00:00Z', '2026-12-10T00:00:00Z', '2025-11-01T00:00:00Z', 'nope']
    .map(t => H.ago(t, now)),
  issue: H.moreLines(issue, 'app#812', now, names), pr: H.moreLines(pr, 'o/r#5', now, names), bare: H.moreLines({kind: 'issue'}, 'x/y#1', now, names)}))
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_js_second_card_lines():
    r = subprocess.run([NODE, "-e", MORE_JS, str(ROOT / "browser/hover-refs.js")], capture_output=True, text=True, check=True)
    out = json.loads(r.stdout)
    assert out["ago"] == ["just now", "45 min ago", "3 h ago", "3 d ago", "3 w ago", "1 y ago", None]
    assert out["issue"] == [
        ["info", "app#812 · issue · by ana · opened 3 d ago · updated 2 h ago · 💬 4"],
        ["chips", [["label", "bug"], ["label", "web"], ["assignee", "→ bo"]]],
        ["excerpt", "Steps…"],
        ["comment", "bo, 2 min ago: Fixed."],
        ["ref", "PR app#2833 · draft · Keep it"],
        ["ref", "PR backend#3433 · merged · Rotate"]]
    assert out["pr"] == [["info", "o/r#5 · PR"], ["pr", "review: required · checks: … · +120 −30 · develop ← feat/x"],
                         ["ref", "Issue r#7 · open · Bug"]]
    assert out["bare"] == [["info", "x/y#1 · issue"]]


# ---------------------------------------------------------------- touch: tap detection and the card's place (node)

TOUCH_JS = """
const fs = require('fs')
global.window = {}
eval(fs.readFileSync(process.argv[1], 'utf8'))
const H = window.HoverRefs, d = {x: 100, y: 100, t: 1000}
const anchor = (left, top) => ({left, top, right: left + 60, bottom: top + 20})
console.log(JSON.stringify({
  taps: [H.isTap(d, {x: 106, y: 106, t: 1400}), H.isTap(d, {x: 112, y: 100, t: 1100}), H.isTap(d, {x: 100, y: 100, t: 1600}),
         H.isTap(null, {x: 100, y: 100, t: 1100})],
  below: H.placeNear(anchor(40, 100), 300, 200, 390, 844),          // room below
  above: H.placeNear(anchor(40, 700), 300, 200, 390, 844),          // no room below: above
  clamped: H.placeNear(anchor(350, 100), 374, 200, 390, 844),       // pushed left to stay 8 px inside
  kept: H.placeNear(anchor(40, 500), 300, 400, 390, 844, true),     // grew: keeps below, slides up to fit
  neither: H.placeNear(anchor(40, 300), 300, 800, 390, 844),        // too tall for both: below, clamped
}))
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_touch_taps_and_the_card_under_the_ref():
    r = subprocess.run([NODE, "-e", TOUCH_JS, str(ROOT / "browser/hover-refs.js")], capture_output=True, text=True, check=True)
    out = json.loads(r.stdout)
    assert out["taps"] == [True, False, False, False]
    assert out["below"] == {"left": 40, "top": 128, "below": True}
    assert out["above"] == {"left": 40, "top": 492, "below": False}
    assert out["clamped"] == {"left": 8, "top": 128, "below": True}
    assert out["kept"] == {"left": 40, "top": 436, "below": True}
    assert out["neither"] == {"left": 40, "top": 36, "below": True}   # 844 - 800 - 8
