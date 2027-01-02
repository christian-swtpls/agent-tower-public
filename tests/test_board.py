"""The remote MCP's board tools (board.py: board, issue, card_move) with a faked gh, never the real one."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "browser"))
import issue_info  # noqa: E402
from test_mcp_remote import call, client, tower  # noqa: E402,F401  (fixtures)

from agent_tower import board, mcp_remote  # noqa: E402

CONFIG = ('[issues]\nrepos = { app = "acme/acme-app", backend = "acme/acme-api" }\nproject = "Acme board"\n'
          'movable = ["Ready for staging", "Waiting"]\n')


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    monkeypatch.setattr(issue_info, "CONFIG", path)
    monkeypatch.setattr(issue_info, "_config_cache", [None, {}])
    monkeypatch.setattr(issue_info, "_cache", {})
    return path


@pytest.fixture
def gh(monkeypatch):
    """Replies in order, each a dict (printed as JSON) or (stdout, stderr, code); every call is recorded."""
    state = {"replies": [], "calls": []}

    def run(args, **kw):
        state["calls"].append(args[1:])
        reply = state["replies"].pop(0)
        out, err, code = (json.dumps(reply), "", 0) if isinstance(reply, dict) else reply
        return subprocess.CompletedProcess(args, code, out, err)
    monkeypatch.setattr(issue_info.shutil, "which", lambda name: "/fake/gh")
    monkeypatch.setattr(issue_info.subprocess, "run", run)
    return state


def content(number, title, repo="acme/acme-app", typename="Issue", **kw):
    return {"__typename": typename, "number": number, "title": title, "state": "OPEN", "url": f"https://x/{number}",
            "updatedAt": "2027-01-01T10:00:00Z", "repository": {"nameWithOwner": repo},
            "labels": {"nodes": [{"name": "BE"}]}, "assignees": {"nodes": [{"login": "jo"}]}, **kw}


def board_answer(*items, title="Acme board", total=None):
    return {"data": {"repositoryOwner": {"projectsV2": {"nodes": [
        {"title": "Acme board (old)", "number": 2, "items": {"totalCount": 0, "nodes": []}},
        {"title": title, "number": 1, "url": "https://github.com/orgs/acme/projects/1",
         "items": {"totalCount": total if total is not None else len(items), "nodes": [
             {"updatedAt": "2027-01-01T11:00:00Z", "fieldValueByName": {"name": col}, "content": c}
             for col, c in items]}}]}}}}


def arg(call, name):
    """The value of a -f/-F name=value argument of a gh call."""
    return next(a.split("=", 1)[1] for a in call if a.startswith(name + "="))


def test_board_lists_a_column_in_one_query_and_caches_it(gh):
    gh["replies"] = [board_answer(("Ready for staging", content(812, "Fix login")),
                                  ("Ready for staging", content(3437, "Fees", repo="acme/acme-api",
                                                                typename="PullRequest", isDraft=True)),
                                  ("Ready for staging", {"__typename": "DraftIssue", "title": "An idea"}),
                                  ("Ready for staging", {}), total=9)]
    out = board.board(column="Ready for staging", limit=3, now=1000)
    assert out["ok"] and out["project"] == "Acme board" and out["total"] == 9 and "6 more" in out["more"]
    assert [(c.get("ref"), c["kind"]) for c in out["cards"]] == [("app#812", "issue"), ("backend#3437", "pr"),
                                                                  (None, "draft")]   # the empty item is left out
    first, pr, draft = out["cards"]
    assert first == {"ref": "app#812", "kind": "issue", "title": "Fix login", "state": "open",
                     "column": "Ready for staging", "assignees": ["jo"], "labels": ["BE"],
                     "updated_at": "2027-01-01T10:00:00Z", "url": "https://x/812"}
    assert pr["ref"] == "backend#3437" and pr["state"] == "draft" and draft == {
        "kind": "draft", "title": "An idea", "column": "Ready for staging", "updated_at": "2027-01-01T11:00:00Z"}
    [q] = gh["calls"]
    assert q[:2] == ["api", "graphql"] and arg(q, "owner") == "acme" and arg(q, "title") == "Acme board"
    assert arg(q, "q") == 'status:"Ready for staging"' and arg(q, "first") == "3" and "-F" in q
    assert board.board(column="Ready for staging", limit=3, now=1030)["cards"] == out["cards"]   # cached
    assert len(gh["calls"]) == 1


def test_board_filters_by_repo_alias_and_needs_a_configured_board(gh, config):
    gh["replies"] = [board_answer()]
    assert board.board(repo="backend")["ok"]
    assert arg(gh["calls"][0], "q") == "repo:acme/acme-api"
    assert "no repo 'nope'" in board.board(repo="nope")["error"]
    gh["replies"] = [board_answer(title="Another board")]
    assert board.board(column="Waiting")["error"] == "no board titled 'Acme board' under acme"
    config.write_text('[issues]\nrepos = { app = "acme/acme-app" }\n')
    issue_info._config_cache[:] = [None, {}]
    assert "set [issues].project" in board.board()["error"]


def test_board_says_when_gh_is_not_signed_in(gh):
    gh["replies"] = [("", "To get started with GitHub CLI, please run:  gh auth login", 4)]
    assert board.board() == {"ok": False, "error": "gh not signed in"}


def issue_answer(**kw):
    node = {"__typename": "Issue", "title": "Fix login", "state": "OPEN", "url": "https://x/812",
            "updatedAt": "2027-01-01T10:00:00Z", "author": {"login": "ann"}, "labels": {"nodes": [{"name": "BE"}]},
            "assignees": {"nodes": []},
            "comments": {"totalCount": 7, "nodes": [{"author": {"login": "bot"}, "createdAt": "2027-01-01T09:00:00Z",
                                                     "body": "🤖 **sorted:** buildable " + "x " * 400}]},
            "projectItems": {"nodes": [{"project": {"title": "Other"}, "fieldValueByName": {"name": "Done"}},
                                       {"project": {"title": "Acme board"}, "fieldValueByName": {"name": "Building"}}]},
            "closedByPullRequestsReferences": {"nodes": [
                {"number": 90, "title": "the fix", "state": "OPEN", "isDraft": False,
                 "repository": {"nameWithOwner": "acme/acme-app"}}]}, **kw}
    return {"data": {"repository": {"issueOrPullRequest": node}}}


def test_issue_reads_one_card_with_its_column_comments_and_links(gh):
    gh["replies"] = [issue_answer()]
    out = board.issue("app#812")
    assert out["ok"] and (out["ref"], out["title"], out["state"], out["column"]) == ("app#812", "Fix login", "open",
                                                                                      "Building")
    assert out["labels"] == ["BE"] and out["comment_count"] == 7 and "assignees" not in out
    [c] = out["last_comments"]
    assert c["author"] == "bot" and c["text"].startswith("🤖 sorted: buildable") and len(c["text"]) <= board.COMMENT_CHARS
    assert out["linked_prs"] == [{"ref": "app#90", "title": "the fix", "state": "open"}]
    q = gh["calls"][0]
    assert (arg(q, "owner"), arg(q, "name"), arg(q, "number")) == ("acme", "acme-app", "812")
    assert "comments(last: 3)" in arg(q, "query")


def test_issue_reads_only_the_towers_own_repos(gh):
    out = board.issue("someone/private#3")
    assert not out["ok"] and "not one of the tower's repos" in out["error"] and gh["calls"] == []
    gh["replies"] = [issue_answer()]
    assert board.issue("acme/other-repo#812")["ok"]   # the board owner's


@pytest.mark.parametrize("limit", ["many", None, float("nan"), float("inf")])
def test_a_board_limit_that_is_no_number_is_refused(gh, limit):
    out = board.board(limit=limit)
    assert out == {"ok": False, "error": "limit is a whole number from 1 to 100"} and gh["calls"] == []


@pytest.mark.parametrize("ref", ["#812", "812", "app#812 web#1", "unknown#5", ""])
def test_a_ref_needs_its_repo(gh, ref):
    out = board.issue(ref)
    assert not out["ok"] and "needs its repo" in out["error"] and gh["calls"] == []


def move_answer(status="Building", options=("Waiting", "Backlog", "Building", "Ready for staging", "On prod")):
    field = {"id": "F1", "options": [{"id": f"O{i}", "name": n} for i, n in enumerate(options)]}
    return {"data": {"repository": {"issueOrPullRequest": {"title": "Fix login", "projectItems": {"nodes": [
        {"id": "I0", "project": {"id": "P0", "title": "Other", "field": field}, "fieldValueByName": None},
        {"id": "I1", "project": {"id": "P1", "title": "Acme board", "field": field},
         "fieldValueByName": {"name": status}}]}}}}}


def test_card_move_moves_to_an_allowed_column_and_signs_the_comment(gh):
    issue_info._cache["acme/acme-app#812"] = (10 ** 12, {"column": "Building"})
    issue_info._cache["board acme x"] = (10 ** 12, {"cards": []})
    gh["replies"] = [move_answer(), ("{}", "", 0), ("{}", "", 0)]
    out = board.move("app#812", "ready for STAGING", "Proof is on the PR.", client="Claude")
    assert out == {"ok": True, "ref": "app#812", "title": "Fix login", "from": "Building", "column": "Ready for staging",
                   "commented": True}
    _, edit, comment = gh["calls"]
    assert edit == ["project", "item-edit", "--id", "I1", "--project-id", "P1", "--field-id", "F1",
                    "--single-select-option-id", "O3"]
    assert comment[:2] == ["api", "repos/acme/acme-app/issues/812/comments"]
    body = arg(comment, "body")
    assert body.startswith("🤖 Proof is on the PR.") and "Claude, the user's chat bot over the Tower's MCP, moved this " \
        "card to **Ready for staging** on the user's word" in body
    assert issue_info._cache == {}   # the hover card and the board pages are read again


@pytest.mark.parametrize("column", ["On prod", "Building", "nowhere"])
def test_card_move_refuses_a_column_that_is_not_movable_and_names_the_allowed(gh, column):
    out = board.move("app#812", column)
    assert out == {"ok": False, "error": f"{column!r} is not a column card_move may move to: Ready for staging, Waiting"}
    assert gh["calls"] == []


def test_card_move_is_off_until_the_tower_lists_columns(gh, config):
    config.write_text('[issues]\nrepos = { app = "acme/acme-app" }\nproject = "Acme board"\n')
    issue_info._config_cache[:] = [None, {}]
    assert "moving cards is off" in board.move("app#812", "Waiting")["error"] and gh["calls"] == []


def test_card_move_needs_the_card_on_the_board_and_the_column_on_it(gh):
    gh["replies"] = [move_answer(options=("Backlog", "Building"))]
    assert board.move("app#812", "Waiting")["error"] == "the board has no column 'Waiting' (it has: Backlog, Building)"
    answer = move_answer()
    answer["data"]["repository"]["issueOrPullRequest"]["projectItems"]["nodes"].pop()
    gh["replies"] = [answer]
    assert board.move("app#812", "Waiting")["error"] == "app#812 is not on the board 'Acme board'"
    gh["replies"] = [move_answer(status="Ready for staging")]
    out = board.move("app#812", "Ready for staging")
    assert out["ok"] and out["note"] == "it was in that column already" and len(gh["calls"]) == 3   # no edit


def test_a_failed_edit_says_so(gh):
    gh["replies"] = [move_answer(), ("", "GraphQL: Resource not accessible by integration", 1)]
    out = board.move("app#812", "Waiting")
    assert not out["ok"] and out["error"].startswith("the card could not move")


# ---------------------------------------------------------------- over the remote MCP


def test_the_chat_bot_reads_the_board_and_moves_a_card(cfg, client, gh):
    gh["replies"] = [board_answer(("Waiting", content(812, "Fix login")))]
    out = call(client, cfg, "board", {"column": "Waiting"})
    assert [c["ref"] for c in out["cards"]] == ["app#812"]
    gh["replies"] = [issue_answer()]
    assert call(client, cfg, "issue", {"ref": "app#812"})["title"] == "Fix login"
    gh["replies"] = [move_answer(), ("{}", "", 0), ("{}", "", 0)]
    out = call(client, cfg, "card_move", {"ref": "app#812", "column": "Waiting", "comment": "Owner wants a look."})
    assert out["ok"] and "Claude Desktop, the user's chat bot" in arg(gh["calls"][-1], "body")
    assert mcp_remote.TOOLS["board"] == "read" and mcp_remote.TOOLS["issue"] == "read"
    assert mcp_remote.TOOLS["card_move"] == "act"


def test_read_mode_refuses_card_move(cfg, client, gh):
    mcp_remote.set_mode(cfg.home, "read")
    assert "read-only" in call(client, cfg, "card_move", {"ref": "app#812", "column": "Waiting"})["error"]
    assert gh["calls"] == []


def test_without_the_browser_folder_on_sys_path_it_loads_issue_info_from_the_checkout(monkeypatch):
    monkeypatch.delitem(sys.modules, "issue_info")
    monkeypatch.setattr(board, "_module", None)
    loaded = board.info()
    assert loaded is not issue_info and loaded.parse("acme/x#5") == ("acme/x", 5)
    assert Path(loaded.__file__) == ROOT / "browser" / "issue_info.py"
