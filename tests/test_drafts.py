"""Message drafts (drafts.py): putting drafts beside the session, Stage typed into it once, the agent's report, the bar."""
import json
import sys
from http import HTTPStatus
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import cli, drafts, store, tabs, view

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402

from test_browser import post  # noqa: E402

JASON = {"title": "Reply to Jason", "to": "DM Jason Bryant", "text": "sounds good - ship it tomorrow",
         "slack_channel_id": "D0123ABCD"}
THREAD = {"title": "Rollout note", "to": "#prod-ai thread", "text": "rolled out…\n- seqrec at 100%\n- no alarms",
          "note": "Check the numbers first", "slack_channel_id": "C0123ABCD", "thread_ts": "1734567890.123456"}


@pytest.fixture
def spawned():
    calls = []
    return calls, lambda *args: calls.append(args)


@pytest.fixture
def pane(conn, monkeypatch):
    """Session s1 runs Claude in pane %5."""
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    state = {"command": "claude"}
    monkeypatch.setattr(tabs, "tmux", lambda *args: state["command"] + "\n" if args[0] == "display" else "")
    return state


def test_drafts_show_newest_first_and_the_tab_offers_them(conn):
    first = drafts.add(conn, "s1", [JASON], now=10)["ids"][0]
    r = drafts.add(conn, "s1", [THREAD, {"to": "DM Ana", "text": "hi"}], now=20)
    assert r["open_drafts"] == 3
    shown = drafts.open_drafts(conn, "s1")
    assert [d["title"] for d in shown] == ["Rollout note", "hi", "Reply to Jason"]   # the first one given on top
    assert shown[-1]["id"] == first and shown[0]["thread_ts"] == "1734567890.123456"
    offer = drafts.by_session(conn)["s1"]
    assert offer["count"] == 3 and offer["ids"] == [d["id"] for d in shown]


def test_an_id_rewrites_that_draft_and_replace_puts_the_others_away(conn):
    old, kept = drafts.add(conn, "s1", [JASON, THREAD], now=10)["ids"]
    drafts.result(conn, kept, False, reason="older draft exists", now=11)
    r = drafts.add(conn, "s1", [{**THREAD, "id": kept, "text": "shorter"}], replace=True, now=12)
    assert r["ids"] == [kept] and drafts.load(conn, old)["state"] == "done"
    d = drafts.load(conn, kept)
    assert (d["text"], d["state"], d["error"]) == ("shorter", "draft", None)
    with pytest.raises(ValueError, match="not open"):
        drafts.add(conn, "s1", [{**JASON, "id": old}])
    with pytest.raises(ValueError, match="not open"):
        drafts.add(conn, "s2", [{**JASON, "id": kept}])   # another session's
    assert drafts.add(conn, "s1", [], replace=True) == {"ok": True, "withdrawn": True}
    assert drafts.by_session(conn) == {}


@pytest.mark.parametrize("bad", [
    "text", [{}], [{"to": "DM x"}], [{"text": "hi"}], [{"to": "DM x", "text": " \n "}],
    [{**JASON, "slack_channel_id": "#general"}], [{**JASON, "thread_ts": "yesterday"}], [{**JASON, "id": "3"}],
    [JASON] * 21])
def test_bad_drafts_are_refused_and_leave_nothing_behind(conn, bad):
    with pytest.raises(ValueError):
        drafts.add(conn, "s1", bad)
    assert drafts.by_session(conn) == {} and not conn.in_transaction


def test_text_keeps_its_lines_but_no_control_characters(conn):
    d = drafts.load(conn, drafts.add(conn, "s1", [{**JASON, "text": "a\x1b[31m  \r\nb\x03\tc  "}])["ids"][0])
    assert d["text"] == "a[31m\nb\tc"


def test_stage_is_taken_once_and_typed_as_one_line(conn, spawned):
    calls, spawn = spawned
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert drafts.stage(conn, draft_id, "sounds good - ship it monday", now=100, spawn=spawn)["ok"]
    assert not drafts.stage(conn, draft_id, "again", now=101, spawn=spawn)["ok"]   # on its way already
    assert calls == [("deliver", str(draft_id))]
    assert drafts.message(drafts.load(conn, draft_id)) == (
        f"[stage draft #{draft_id}] to DM Jason Bryant: sounds good - ship it monday")
    assert drafts.stage(conn, draft_id, "stuck? again", now=100 + drafts.STUCK_S, spawn=spawn)["ok"]


def test_empty_or_put_away_drafts_are_not_staged(conn, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert not drafts.stage(conn, draft_id, "  ", spawn=spawned[1])["ok"]
    assert drafts.done(conn, draft_id)["ok"] and not drafts.done(conn, draft_id)["ok"]
    assert drafts.stage(conn, draft_id, "hi", spawn=spawned[1])["gone"] and spawned[0] == []


def test_long_or_multiline_text_is_read_with_the_cli_instead(conn, spawned, cfg, capsys):
    draft_id = drafts.add(conn, "s1", [THREAD])["ids"][0]
    drafts.stage(conn, draft_id, THREAD["text"] + "\n- edited", spawn=spawned[1])
    typed = drafts.message(drafts.load(conn, draft_id))
    assert "\n" not in typed and f"agent-tower drafts show {draft_id}" in typed and "#prod-ai thread" in typed
    args = type("A", (), {"action": "show", "args": [str(draft_id)], "json": False})
    assert drafts.cli(cfg, args) == 0
    out = capsys.readouterr().out
    assert "thread_ts: 1734567890.123456" in out and out.endswith("exactly):\n" + THREAD["text"] + "\n- edited\n")


def test_a_trailing_semicolon_is_not_eaten_by_tmux(conn, spawned):
    draft_id = drafts.add(conn, "s1", [{**JASON, "text": "ok;"}])["ids"][0]
    drafts.stage(conn, draft_id, "ok;", spawn=spawned[1])
    assert drafts.message(drafts.load(conn, draft_id)).endswith("; ")


def test_delivery_types_into_the_session_and_says_when_it_could_not(conn, pane, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert not drafts.deliver(conn, draft_id, type_text=lambda *a, **k: pytest.fail("not staged yet"))
    drafts.stage(conn, draft_id, "hi jason", spawn=spawned[1])
    typed = []

    def type_text(ok):
        return lambda pane, text, timeout, session: typed.append((pane, text)) or ok
    assert not drafts.deliver(conn, draft_id, type_text=type_text(False), timeout=0)
    d = drafts.load(conn, draft_id)
    assert d["state"] == "failed" and "never idle" in d["error"]
    drafts.stage(conn, draft_id, "hi jason", spawn=spawned[1])
    assert drafts.deliver(conn, draft_id, type_text=type_text(True))
    assert typed[-1] == ("%5", f"[stage draft #{draft_id}] to DM Jason Bryant: hi jason")
    assert drafts.load(conn, draft_id)["state"] == "staging"   # until the agent reports


def test_a_shell_left_after_the_agent_never_gets_the_text(conn, pane, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    drafts.stage(conn, draft_id, "rm -rf /", spawn=spawned[1])
    pane["command"] = "bash"
    assert not drafts.deliver(conn, draft_id, type_text=lambda *a, **k: pytest.fail("typed into a shell"))
    assert drafts.load(conn, draft_id)["error"].startswith("the session is gone")


def test_the_agent_reports_staged_with_a_link_or_failed_with_a_reason(conn, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    drafts.stage(conn, draft_id, "hi", spawn=spawned[1])
    assert not drafts.result(conn, draft_id, False)["ok"]   # a reason is needed
    assert drafts.result(conn, draft_id, False, reason="an older draft exists in this DM")["ok"]
    assert drafts.load(conn, draft_id)["error"] == "an older draft exists in this DM"
    assert not drafts.result(conn, draft_id, True, key="s2")["ok"]   # not that session's draft
    assert drafts.result(conn, draft_id, True, link="https://sweatpals.slack.com/archives/D0123ABCD", key="s1")["ok"]
    d = drafts.load(conn, draft_id)
    assert (d["state"], d["link"], d["error"]) == ("staged", "https://sweatpals.slack.com/archives/D0123ABCD", None)
    drafts.result(conn, draft_id, True, link="javascript:alert(1)")
    assert drafts.load(conn, draft_id)["link"] is None


def test_a_session_without_a_tab_is_told_to_put_it_in_its_reply(conn, pane):
    assert drafts.add_for(conn, "s1", [JASON])["ok"]
    pane["command"] = "node"
    assert "in your reply" in drafts.add_for(conn, "s1", [JASON])["error"]


def test_status_json_and_the_tab_carry_the_drafts(conn, pane, cfg, monkeypatch):
    ids = drafts.add(conn, "s1", [JASON, THREAD])["ids"]
    snap = cli.snapshot(conn, cfg, view.load(conn, cfg))
    assert snap["sessions"][0]["drafts"]["ids"] == sorted(ids, reverse=True)
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ("%5", "%6"), "@2": ("%7",)})
    monkeypatch.setattr(window_bar, "_pane_info", {
        "%5": {"key": "s1", "state": "idle", "open": [], "unread": 0, "drafts": {"count": 1, "ids": [4], "key": "4:draft:1"}},
        "%6": {"key": "s2", "state": "idle", "open": [], "unread": 0, "drafts": {"count": 1, "ids": [9], "key": "9:staged:2"}}})
    assert window_bar.tab_state("s", "@1")["drafts"] == {"count": 2, "ids": [9, 4], "key": "4:draft:1,9:staged:2", "open": None}
    assert window_bar.tab_state("s", "@2")["drafts"] is None


def test_endpoint_checks_the_origin_and_passes_only_known_actions(monkeypatch):
    ran = []

    def run(args, **kw):
        ran.append((args[1:], json.loads(kw["input"])))
        return type("R", (), {"stdout": json.dumps({"ok": True, "text": "staging"}), "returncode": 0})
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    body = {"action": "stage", "id": 3, "text": "hi"}
    assert post("/drafts", body, origin="https://evil.example")[0] == HTTPStatus.FORBIDDEN
    for bad in ({"action": "deliver", "id": 3}, {"action": "result", "id": 3}, {"action": "show", "id": 3},
                {"action": "stage", "id": "3", "text": "x"}, {"action": "stage", "id": True, "text": "x"},
                {"action": "stage", "id": 3}, {"action": "done"}):
        assert post("/drafts", bad)[0] == HTTPStatus.BAD_REQUEST
    assert ran == []
    assert post("/drafts", body) == (HTTPStatus.OK, {"ok": True, "text": "staging"})
    assert post("/drafts", {"action": "done", "id": 3})[0] == HTTPStatus.OK
    assert ran == [(["drafts", "stage", "3"], {"text": "hi"}), (["drafts", "done", "3"], {"text": None})]
    assert window_bar.tower_drafts("show", [3, 1])[0] == HTTPStatus.OK
    assert ran[-1][0] == ["drafts", "show", "3", "1", "--json"]


# ---------------------------------------------------------------- Shorter


def test_shorter_is_typed_like_stage_and_the_rewrite_makes_it_a_draft_again(conn, pane, spawned):
    calls, spawn = spawned
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    assert drafts.stage(conn, draft_id, "sounds good - ship it tomorrow :rocket:", now=100, spawn=spawn, shorten=True)["ok"]
    assert not drafts.stage(conn, draft_id, "stage meanwhile", now=101, spawn=spawn)["ok"]   # the agent has it
    d = drafts.load(conn, draft_id)
    assert d["state"] == "shortening" and calls == [("deliver", str(draft_id))]
    typed = []
    assert drafts.deliver(conn, draft_id, type_text=lambda pane, text, timeout, session: typed.append(text) or True)
    assert typed == [f"[shorten draft #{draft_id}] to DM Jason Bryant: sounds good - ship it tomorrow :rocket:"]
    drafts.add(conn, "s1", [{**JASON, "id": draft_id, "text": "ship it :rocket:"}], now=102)
    d = drafts.load(conn, draft_id)
    assert (d["state"], d["text"], d["staged_text"]) == ("draft", "ship it :rocket:", None)


def test_a_long_text_to_shorten_is_read_with_the_cli(conn, spawned):
    draft_id = drafts.add(conn, "s1", [THREAD])["ids"][0]
    drafts.stage(conn, draft_id, THREAD["text"], spawn=spawned[1], shorten=True)
    d = drafts.load(conn, draft_id)
    assert drafts.message(d).endswith(f"Read the text to shorten with: agent-tower drafts show {draft_id}")
    assert "Text the user wants shorter" in drafts.render(d)


def test_shortening_can_fail_with_a_reason(conn, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    drafts.stage(conn, draft_id, "hi", spawn=spawned[1], shorten=True)
    assert drafts.result(conn, draft_id, False, reason="it is one line already")["ok"]
    assert drafts.load(conn, draft_id)["error"] == "it is one line already"


def test_the_endpoint_passes_shorten_with_the_text(monkeypatch):
    ran = []

    def run(args, **kw):
        ran.append((args[1:], json.loads(kw["input"])))
        return type("R", (), {"stdout": json.dumps({"ok": True}), "returncode": 0})
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    assert post("/drafts", {"action": "shorten", "id": 4})[0] == HTTPStatus.BAD_REQUEST
    assert post("/drafts", {"action": "shorten", "id": 4, "text": "hi"})[0] == HTTPStatus.OK
    assert ran == [(["drafts", "shorten", "4"], {"text": "hi"})]


# ---------------------------------------------------------------- the preview (drafts-panel.js, in node)

NODE = __import__("shutil").which("node")
PREVIEW = """
const fs = require('fs')
global.window = {}
global.document = { getElementById: () => null }
eval(fs.readFileSync(process.argv[1], 'utf8'))
const how = process.argv[3] || 'parse'
const out = JSON.parse(process.argv[2]).map(text => window.SlackPreview[how](text))
console.log(JSON.stringify(out))
"""


def preview(*texts, how="parse"):
    import subprocess
    r = subprocess.run([NODE, "-e", PREVIEW, str(Path(window_bar.__file__).parent / "drafts-panel.js"), json.dumps(texts), how],
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def flat(nodes):
    """The tree as a short string: <b>…</b>, [emoji], (link href|text) and so on."""
    out = ""
    for n in nodes:
        if n["t"] == "text":
            out += n["v"]
        elif n["t"] == "emoji":
            out += f"[{n['v']}]"
        elif n["t"] == "mention":
            out += f"{{{n['v']}}}"
        elif n["t"] == "a":
            out += f"({n['href']}|{flat(n['c'])})"
        else:
            out += f"<{n['t']}>{flat(n['c'])}</{n['t']}>"
    return out


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_preview_reads_slack_mrkdwn_and_shortcodes():
    got = [flat(p) for p in preview(
        "hey jason :wave: … :+1::skin-tone-3: thx :robot_face: :not_an_emoji:",
        "*bold* _it_ ~gone~ `*not bold*` snake_case_name 2*3*4",
        "see <https://x.example/a|the doc> or https://x.example/b. cc <@U123|ana> in <#C1|prod-ai>",
        "> quoted *line*\nafter\n```\n*raw* :wave:\n```",
        "<script>alert(1)</script> <javascript:alert(1)|x> & :pray:")]
    assert got == [
        "hey jason [👋] … [👍] thx [🤖] :not_an_emoji:",
        "<b>bold</b> <i>it</i> <s>gone</s> <code>*not bold*</code> snake_case_name 2*3*4",
        "see (https://x.example/a|the doc) or (https://x.example/b|https://x.example/b). cc {@ana} in {#prod-ai}",
        "<quote>quoted <b>line</b></quote>after\n<pre>*raw* :wave:</pre>",
        "<script>alert(1)</script> <javascript:alert(1)|x> & [🙏]"]   # text only: never markup, never a js: link


def test_an_agent_can_open_the_panel_again_without_changing_a_draft(conn, cfg, capsys):
    assert not drafts.reopen(conn, "s1", now=5)["ok"]   # nothing to show
    draft_id = drafts.add(conn, "s1", [JASON], now=10)["ids"][0]
    before = drafts.load(conn, draft_id)
    assert drafts.by_session(conn)["s1"]["open"] is None
    assert drafts.reopen(conn, "s1", now=20)["ok"] and drafts.reopen(conn, "s1", now=30)["ok"]
    assert drafts.by_session(conn)["s1"]["open"] == 30 and drafts.load(conn, draft_id) == before
    args = type("A", (), {"action": "open", "args": [], "session": "s1"})
    assert drafts.cli(cfg, args) == 0 and json.loads(capsys.readouterr().out)["ok"]


def test_show_json_can_be_sent_back_with_its_own_names(conn):
    draft_id = drafts.add(conn, "s1", [THREAD])["ids"][0]
    shown = drafts.public(drafts.load(conn, draft_id))
    assert "to" not in shown and shown["target"] == "#prod-ai thread"
    drafts.add(conn, "s1", [{**shown, "text": "shorter"}])
    d = drafts.load(conn, draft_id)
    assert (d["text"], d["target"], d["channel_id"], d["thread_ts"]) == ("shorter", "#prod-ai thread", "C0123ABCD",
                                                                         "1734567890.123456")


def test_the_tab_opens_again_for_the_newest_request_of_its_panes():
    merged = window_bar._merge_drafts([{"count": 1, "ids": [2], "key": "a", "open": 50.0},
                                       {"count": 1, "ids": [3], "key": "b", "open": None}])
    assert merged["open"] == 50.0 and merged["ids"] == [3, 2]
    assert window_bar._merge_drafts([{"count": 1, "ids": [2], "key": "a"}])["open"] is None


def test_open_in_slack_goes_to_the_conversation_and_its_thread():
    ts = "1734567890.123456"
    link = drafts.open_link
    assert link({"channel_id": None, "thread_ts": None, "link": None}) is None   # nowhere to go
    assert link({"channel_id": "D0123ABCD", "thread_ts": None, "link": None}) == "https://slack.com/app_redirect?channel=D0123ABCD"
    staged = {"channel_id": "C0123ABCD", "thread_ts": ts, "link": "https://sweatpals.slack.com/archives/C0123ABCD"}
    assert link(staged) == f"https://sweatpals.slack.com/archives/C0123ABCD/p1734567890123456?thread_ts={ts}&cid=C0123ABCD"
    assert link({**staged, "thread_ts": None}) == "https://sweatpals.slack.com/archives/C0123ABCD"
    assert link({**staged, "link": "https://app.slack.com/client/T1/C0123ABCD"}) == f"https://app.slack.com/client/T1/C0123ABCD/thread/C0123ABCD-{ts}"
    # Only Slack addresses: an agent's odd link falls back to the channel
    assert link({**staged, "link": "javascript:alert(1)"}) == "https://slack.com/app_redirect?channel=C0123ABCD"
    assert link({**staged, "link": "https://evil.example/archives/C1"}) == "https://slack.com/app_redirect?channel=C0123ABCD"


def test_the_panel_gets_the_open_link(conn):
    draft_id = drafts.add(conn, "s1", [THREAD])["ids"][0]
    assert drafts.public(drafts.load(conn, draft_id))["open_link"] == "https://slack.com/app_redirect?channel=C0123ABCD"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_markdown_bold_reads_as_bold_and_a_code_block_ends_its_own_line():
    got = [flat(p) for p in preview("**bold** ~~gone~~ *one*", "before\n```\ncode\n```\nafter")]
    assert got == ["<b>bold</b> <s>gone</s> <b>one</b>", "before\n<pre>code</pre>after"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_stage_hands_the_slack_draft_tool_markdown_that_shows_like_the_preview():
    assert preview(
        "*ship it* _today_ ~maybe~ `*raw*` 2*3*4 :rocket: cc <@U123|ana>",
        "see <https://x.example/a|the doc> or https://x.example/b",
        "> quoted *line*\nafter",
        "before\n```\n*raw*\n```\nafter",
        "**already** markdown", how="toMarkdown") == [
        "**ship it** _today_ ~~maybe~~ `*raw*` 2*3*4 :rocket: cc <@U123|ana>",
        "see [the doc](https://x.example/a) or https://x.example/b",
        "> quoted **line**\n\nafter",
        "before\n```\n*raw*\n```\nafter",
        "**already** markdown"]


def test_drafts_still_show_on_a_database_without_the_panel_opens_table(conn):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    conn.execute("DROP TABLE draft_panel_opens")
    got = drafts.by_session(conn)["s1"]
    assert got["ids"] == [draft_id] and got["open"] is None


def test_a_failed_shorten_is_not_called_staged(conn, spawned):
    draft_id = drafts.add(conn, "s1", [JASON])["ids"][0]
    drafts.stage(conn, draft_id, "hi", spawn=spawned[1], shorten=True)
    drafts.result(conn, draft_id, False, reason="it is one line already")
    shown = drafts.render(drafts.load(conn, draft_id))
    assert "Text as the user last sent it" in shown and "Text the user staged" not in shown


# ---------------------------------------------------------------- marks only at word edges, and Stage keeps the text

PLAIN = ["(dim_events, stg_*, rb_core_*, rb_dbt_run_results)", "stg_*, rb_core_*", "a*b*c", "snake_case_name",
         "2*3*4", "~/work and ~/.claude", ":pray: :white_check_mark: :+1:", "https://x.example/a_b_c/_d_/e*f*g",
         "<https://x.example/a_b_c> and https://x.example/_x_?q=*y*", "rm -rf build_*/ *_tmp",
         "x * y * z, 5 ~ 6 ~ 7", "**", "_", "~~"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_marks_inside_words_paths_and_links_are_not_formatting():
    for text, tree in zip(PLAIN, preview(*PLAIN)):
        assert not any(n["t"] in ("b", "i", "s") for n in tree), (text, flat(tree))


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_stage_sends_text_without_real_formatting_byte_for_byte():
    assert preview(*PLAIN, how="toMarkdown") == PLAIN


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_real_formatting_at_word_edges_still_reads():
    got = [flat(p) for p in preview("*bold* (_it_) ~gone~, *a b*.", "x_*y*_", "_*both*_", "stg_* but *this*")]
    assert got == ["<b>bold</b> (<i>it</i>) <s>gone</s>, <b>a b</b>.", "x_*y*_", "<i><b>both</b></i>",
                   "stg_* but <b>this</b>"]
    assert preview("stg_* but *this*", "keep `a*b*` and _it_ :pray:", "<https://x.example/a_b|a_b> stg_*",
                   how="toMarkdown") == ["stg_* but **this**", "keep `a*b*` and _it_ :pray:", "[a_b](https://x.example/a_b) stg_*"]
