"""Read aloud (speech.py): the speak tool's store, the status field, the tab, and the browser bar's endpoints."""
import json
import sys
from http import HTTPStatus
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import cli, speech, store, view

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402

from test_browser import post  # noqa: E402


def test_spoken_takes_out_what_should_not_be_read_aloud():
    text = ("## Sync\n**Done**: the *nightly* run took `182 s`.\n- see [the dashboard](https://x.example/d)\n"
            "- or https://x.example/raw\n```bash\nrm -rf /\n```\n| a | b |\n|---|---|\n| 1 | 2 |\n> quoted")
    assert speech.spoken(text) == ("Sync\nDone: the nightly run took 182 s.\nsee the dashboard\nor a link\n"
                                   "(code left out)\na, b\n1, 2\nquoted")
    assert speech.spoken("2*3*4 and snake_case_name stay") == "2*3*4 and snake_case_name stay"


def test_say_keeps_the_newest_and_each_session_offers_its_own(tmp_path):
    assert speech.say(tmp_path, "s1", "first", now=100)["id"] == 1
    assert speech.say(tmp_path, "s2", "other", now=101)["id"] == 2
    assert speech.say(tmp_path, "s1", "second", now=102)["id"] == 3
    assert speech.by_session(tmp_path, now=110) == {"s1": {"id": 3, "at": 102}, "s2": {"id": 2, "at": 101}}
    assert speech.by_session(tmp_path, now=102 + speech.FRESH_S) == {}
    assert speech.get(tmp_path, 1)["text"] == "first"
    for n in range(speech.KEEP):
        speech.say(tmp_path, "s1", f"n{n}", now=200 + n)
    assert speech.get(tmp_path, 1) is None   # only the newest KEEP are kept
    assert speech.say(tmp_path, "s1", "later", now=200 + speech.KEEP_S + 100)["id"] == 1   # all older than a day: gone


@pytest.mark.parametrize("text", ["", "   ", "```\ncode only\n```"[:0], "x" * (speech.MAX_CHARS + 1)])
def test_say_refuses_empty_or_too_long(tmp_path, text):
    out = speech.say(tmp_path, "s1", text)
    assert not out["ok"] and out["error"]
    assert not speech._path(tmp_path).exists()


def test_status_json_and_the_tab_carry_the_newest_reply(conn, cfg, monkeypatch):
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    import time
    speech.say(cfg.home, "s1", "hello", now=time.time())
    snap = cli.snapshot(conn, cfg, view.load(conn, cfg))
    assert snap["sessions"][0]["speech"]["id"] == 1
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ("%5", "%6"), "@2": ("%7",)})
    monkeypatch.setattr(window_bar, "_pane_info", {
        "%5": {"key": "s1", "state": "idle", "open": [], "unread": 0, "speech": {"id": 4, "at": 10}},
        "%6": {"key": "s2", "state": "idle", "open": [], "unread": 0, "speech": {"id": 7, "at": 5}}})
    assert window_bar.tab_state("s", "@1")["speech"] == {"id": 7, "at": 5}
    assert window_bar.tab_state("s", "@2")["speech"] is None


def test_cli_say_and_show(cfg, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", type("I", (), {"read": staticmethod(lambda: "**hi** there")})())
    assert cli.main(["speech", "say", "--session", "s9"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["ok"] and said["id"] == 1
    assert cli.main(["speech", "show", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) | {"at": 0} == {"ok": True, "id": 1, "key": "s9", "text": "hi there", "at": 0}
    assert cli.main(["speech", "show", "2", "--json"]) == 1


def test_first_claim_wins_and_the_same_page_may_claim_again(monkeypatch):
    monkeypatch.setattr(window_bar, "_speech_claims", {})
    assert window_bar.claim_speech(5, "laptop0001", now=1) == (HTTPStatus.OK, {"won": True})
    assert window_bar.claim_speech(5, "phone00001", now=2) == (HTTPStatus.OK, {"won": False})
    assert window_bar.claim_speech(5, "laptop0001", now=3) == (HTTPStatus.OK, {"won": True})
    assert window_bar.claim_speech(5, "phone00001", now=3 + window_bar.SPEECH_CLAIM_S + 1) == (HTTPStatus.OK, {"won": True})
    for bad in ((0, "laptop0001"), ("5", "laptop0001"), (5, "LAPTOP"), (5, None), (True, "laptop0001")):
        assert window_bar.claim_speech(*bad)[0] == HTTPStatus.BAD_REQUEST


def test_endpoints_check_the_origin(monkeypatch):
    monkeypatch.setattr(window_bar, "_speech_claims", {})
    body = {"id": 3, "device": "laptop0001"}
    assert post("/speech", body, origin="https://evil.example")[0] == HTTPStatus.FORBIDDEN
    assert post("/speech", body) == (HTTPStatus.OK, {"won": True})
    ran = []

    def run(args, **kw):
        ran.append(args[1:])
        return type("R", (), {"stdout": json.dumps({"ok": True, "id": 3, "text": "hi"}), "returncode": 0})
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    assert window_bar.tower_speech(3) == (HTTPStatus.OK, {"ok": True, "id": 3, "text": "hi"})
    assert ran == [["speech", "show", "3", "--json"]]
