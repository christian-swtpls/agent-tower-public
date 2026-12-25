"""Questions for the user (questions.py): asking, answering once, what is typed into the session, and the browser bar."""
import json
import sys
from http import HTTPStatus
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import cli, inbox, questions, store, tabs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402

from test_browser import post  # noqa: E402

DEPLOY = {"title": "Deploy", "question": "When should it go out?", "why": "It restarts the sync.",
          "options": [{"label": "Today", "detail": "after a dry run", "recommended": True}, "Next week"]}
CHECKS = {"title": "Checks", "question": "Which checks?", "multi": True,
          "options": [{"label": "Parity", "recommended": True}, {"label": "Latency", "recommended": True}, "Manual"]}
ALERT = {"title": "Alert", "question": "Who gets the alert?"}


def open_notes(conn, key="s1"):
    return [n["body"] for n in inbox.by_session(conn).get(key, {"open": []})["open"]]


@pytest.fixture
def spawned():
    calls = []
    return calls, lambda *args: calls.append(args)


@pytest.fixture
def pane(conn, monkeypatch):
    """Session s1 runs Claude in pane %5."""
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    state = {"command": "claude", "options": {}}

    def tmux(*args):
        if args[0] == "display":
            return state["command"] + "\n"
        if args[0] == "show-options":
            return state["options"].get(args[-1], "")
        if args[0] == "set-option":
            if "-u" in args:
                state["options"].pop(args[-1], None)
            else:
                state["options"][args[-2]] = args[-1]
        return ""
    monkeypatch.setattr(tabs, "tmux", tmux)
    return state


def test_asking_opens_a_dot_that_outlives_turns_and_prompts(conn):
    r = questions.ask(conn, "s1", [DEPLOY, ALERT], now=10)
    assert r["open_questions"] == 2 and open_notes(conn) == ["2 questions for you"]
    store.ingest_hook(conn, hook("Stop", last_assistant_message="Asked."), ts=11)
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="one more thing"), ts=12)
    assert open_notes(conn) == ["2 questions for you"]
    assert questions.by_session(conn) == {"s1": {"id": r["id"], "count": 2, "state": "open"}}


def test_asking_again_adds_and_keeps_the_order_the_user_already_answers_in(conn):
    first = questions.ask(conn, "s1", [DEPLOY], now=10)
    second = questions.ask(conn, "s1", [DEPLOY, ALERT], now=20)
    assert second["id"] == first["id"] and second["added"] == 1
    assert [q["title"] for q in questions.load(conn, first["id"])["questions"]] == ["Deploy", "Alert"]
    assert open_notes(conn) == ["2 questions for you"]


def test_replace_starts_over_and_an_empty_list_withdraws(conn, spawned):
    old = questions.ask(conn, "s1", [DEPLOY])["id"]
    new = questions.ask(conn, "s1", [ALERT], replace=True)["id"]
    assert new != old and open_notes(conn) == ["1 question for you"]
    assert questions.send(conn, old, [{"picked": [0]}], spawn=spawned[1])["gone"]
    assert questions.ask(conn, "s1", [], replace=True) == {"ok": True, "withdrawn": True}
    assert open_notes(conn) == [] and questions.by_session(conn) == {} and spawned[0] == []


@pytest.mark.parametrize("bad", [
    "text", [], [{}], [{"question": " "}], [{"question": "a?", "options": [{}]}], [{"question": "a?", "options": "yes"}],
    [{"question": "a?", "options": [str(i) for i in range(9)]}], [{"question": f"{i}?"} for i in range(21)],
    [{"question": "a?", "options": [{"label": "x", "recommended": True}, {"label": "y", "recommended": True}]}]])
def test_bad_questions_are_refused_and_leave_nothing_behind(conn, bad):
    with pytest.raises(ValueError):
        questions.ask(conn, "s1", bad)
    assert questions.by_session(conn) == {} and open_notes(conn) == []
    assert not conn.in_transaction


def test_answers_are_taken_once_and_typed_as_one_line(conn, spawned):
    calls, spawn = spawned
    set_id = questions.ask(conn, "s1", [DEPLOY, CHECKS, ALERT, {"question": "Anything else?"}, {"question": "Why?"},
                                        {"question": "How?"}])["id"]
    answers = [{"picked": [0], "text": "before 18:00"}, {"picked": [1, 0]}, {"choice": "you"}, {"choice": "skip"},
               {"choice": "more", "text": "which tables?", "picked": [0]}, {"choice": "more"}]
    assert questions.send(conn, set_id, answers, spawn=spawn)["ok"]
    assert questions.send(conn, set_id, answers, spawn=spawn)["gone"]
    assert calls == [("deliver", str(set_id))] and open_notes(conn) == []
    assert questions.message(questions.load(conn, set_id)) == (
        f"[answers #{set_id}] 1. Deploy: Today + before 18:00 · 2. Checks: Parity + Latency · 3. Alert: you decide"
        " · 4. Anything else?: skipped · 5. Why?: more context please: which tables? · 6. How?: more context please")


@pytest.mark.parametrize("answers", [
    None, [{"picked": [5]}], [{"picked": [0, 1]}], [{"picked": ["0"]}], [{"picked": [True]}], [{}, {}]])
def test_answers_that_do_not_fit_are_refused_and_the_questions_stay_open(conn, spawned, answers):
    set_id = questions.ask(conn, "s1", [DEPLOY])["id"]
    assert not questions.send(conn, set_id, answers, spawn=spawned[1])["ok"]
    assert questions.load(conn, set_id)["state"] == "open" and spawned[0] == []


def test_questions_added_while_the_user_answers_are_not_sent_unseen(conn, spawned):
    set_id = questions.ask(conn, "s1", [DEPLOY])["id"]
    questions.ask(conn, "s1", [ALERT])
    assert questions.send(conn, set_id, [{"picked": [0]}], spawn=spawned[1])["grown"]
    assert questions.load(conn, set_id)["state"] == "open"


def test_long_or_multiline_answers_are_read_with_the_cli_instead(conn, spawned, cfg, capsys, monkeypatch):
    for text in ("x" * 600, "first\nsecond"):
        set_id = questions.ask(conn, "s1", [ALERT])["id"]
        questions.send(conn, set_id, [{"text": text}], spawn=spawned[1])
        typed = questions.message(questions.load(conn, set_id))
        assert "\n" not in typed and len(typed) < 200 and f"agent-tower questions show {set_id}" in typed
    monkeypatch.setattr(cli, "load_config", lambda *a, **k: cfg, raising=False)
    args = type("A", (), {"action": "show", "args": [str(set_id)], "json": False})
    assert questions.cli(cfg, args) == 0
    assert "Who gets the alert?\n   Answer: first\n   second" in capsys.readouterr().out


def test_typed_text_has_no_control_characters_and_no_trailing_semicolon(conn, spawned):
    set_id = questions.ask(conn, "s1", [ALERT])["id"]
    questions.send(conn, set_id, [{"text": "me\x1b[31m\r\x03;"}], spawn=spawned[1])
    typed = questions.message(questions.load(conn, set_id))
    assert typed.isprintable() and typed.endswith("; ")


def test_delivery_types_into_the_session_and_keeps_answers_it_could_not_type(conn, pane, spawned):
    set_id = questions.ask(conn, "s1", [ALERT])["id"]
    assert not questions.deliver(conn, set_id, type_text=lambda *a, **k: pytest.fail("not answered yet"))
    questions.send(conn, set_id, [{"text": "me"}], spawn=spawned[1])
    typed = []

    def type_text(ok):
        return lambda pane, text, timeout, session: typed.append((pane, text)) or ok
    assert not questions.deliver(conn, set_id, type_text=type_text(False), timeout=0)
    assert questions.by_session(conn)["s1"]["state"] == "failed"
    assert open_notes(conn) == ["Your answers were not delivered"]
    assert questions.resend(conn, set_id, spawn=spawned[1])["ok"] and not questions.resend(conn, set_id, spawn=spawned[1])["ok"]
    assert questions.deliver(conn, set_id, type_text=type_text(True))
    assert open_notes(conn) == []
    assert typed[-1] == ("%5", f"[answers #{set_id}] 1. Alert: me") and questions.by_session(conn) == {}
    assert not questions.deliver(conn, set_id, type_text=lambda *a, **k: pytest.fail("typed twice"))


def test_a_shell_left_after_the_agent_never_gets_the_answers(conn, pane, spawned):
    set_id = questions.ask(conn, "s1", [ALERT])["id"]
    questions.send(conn, set_id, [{"text": "rm -rf /"}], spawn=spawned[1])
    pane["command"] = "bash"
    assert not questions.deliver(conn, set_id, type_text=lambda *a, **k: pytest.fail("typed into a shell"))
    assert questions.load(conn, set_id)["error"] == "the session is gone"


def test_another_session_in_the_same_pane_never_gets_the_answers(conn, pane, spawned):
    set_id = questions.ask(conn, "s1", [ALERT])["id"]
    questions.send(conn, set_id, [{"text": "me"}], spawn=spawned[1])

    def busy_then_cleared(pane, text, timeout, session):
        store.ingest_hook(conn, hook("SessionEnd", reason="clear"), ctx={"tmux_pane": "%5"}, ts=50)
        store.ingest_hook(conn, hook("SessionStart", sid="s2"), ctx={"tmux_pane": "%5"}, ts=51)
        return False
    assert not questions.deliver(conn, set_id, type_text=busy_then_cleared)
    assert questions.load(conn, set_id)["state"] == "failed"


def test_dismiss_closes_without_telling_the_agent(conn, spawned):
    set_id = questions.ask(conn, "s1", [ALERT])["id"]
    assert questions.dismiss(conn, set_id)["ok"] and not questions.dismiss(conn, set_id)["ok"]
    assert open_notes(conn) == [] and questions.by_session(conn) == {}


def test_a_session_without_a_tab_is_told_to_ask_in_its_reply(conn, pane):
    assert questions.ask_for(conn, "s1", [ALERT])["ok"]
    pane["command"] = "node"
    assert "ask in your reply" in questions.ask_for(conn, "s1", [ALERT])["error"]


def test_request_asks_the_agent_once_while_it_is_busy(pane, spawned):
    calls, spawn = spawned
    assert questions.request("%5", now=1000, spawn=spawn)["ok"] and questions.request("%5", now=1001, spawn=spawn)["ok"]
    assert calls == [("request-worker", "%5")]
    assert questions.request_worker("%5", type_text=lambda pane, text, timeout: text == questions.REQUEST)
    questions.request("%5", now=1002, spawn=spawn)
    assert len(calls) == 2
    pane["command"] = "bash"
    assert not questions.request("%5", now=9999, spawn=spawn)["ok"]


@pytest.mark.parametrize("width, sent", [(80, True), (32, True), (10, False)])
def test_typing_is_recognised_in_a_narrow_pane(monkeypatch, width, sent):
    """The prompt shows only the first screen line of a wrapped message; too little of it is not proof enough."""
    text, box, keys = "[answers #12] 1. Deploy window: Today", {"text": ""}, []

    def tmux(*args):
        if args[0] == "display":
            return "%5\n" if args[-1] == "#{pane_id}" else "claude\n"
        if args[0] == "capture-pane":
            return "❯ " + box["text"][:width].rstrip() + "\n"
        keys.append(args[-1])
        box["text"] = args[-1] if "-l" in args else ""
        return ""
    monkeypatch.setattr(tabs, "tmux", tmux)
    monkeypatch.setattr(tabs.time, "sleep", lambda s: None)
    assert tabs.type_when_idle("%5", text, timeout=.05, settle=0, poll=0) is sent
    assert ("Enter" in keys) is sent


def test_status_json_and_the_tab_carry_the_questions(conn, pane, monkeypatch):
    set_id = questions.ask(conn, "s1", [ALERT])["id"]
    assert questions.by_session(conn)["s1"]["id"] == set_id
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ("%5",), "@2": ("%6",)})
    monkeypatch.setattr(window_bar, "_pane_info", {"%5": {
        "key": "s1", "state": "needs_you", "open": ["1 question for you"], "unread": 0, "unread_body": None,
        "questions": {"id": set_id, "count": 1, "state": "open"}}})
    tab = window_bar.tab_state("s", "@1")
    assert tab["questions"]["id"] == set_id and tab["agent"] and tab["line"] == "1 question for you"
    other = window_bar.tab_state("s", "@2")
    assert other["questions"] is None and not other["agent"]


def test_endpoint_checks_the_origin_and_passes_only_known_actions(monkeypatch):
    ran = []

    def run(args, **kw):
        ran.append((args[1:], json.loads(kw["input"])))
        return type("R", (), {"stdout": json.dumps({"ok": True, "text": "sent"}), "returncode": 0})
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    body = {"action": "send", "id": 3, "answers": [{"picked": [0]}]}
    assert post("/questions", body, origin="https://evil.example")[0] == HTTPStatus.FORBIDDEN
    for bad in ({"action": "deliver", "id": 3}, {"action": "show", "id": 3}, {"action": "send", "id": "3"},
                {"action": "send", "id": True}, {"action": "send"}):
        assert post("/questions", bad)[0] == HTTPStatus.BAD_REQUEST
    assert ran == []
    assert post("/questions", body) == (HTTPStatus.OK, {"ok": True, "text": "sent"})
    assert ran == [(["questions", "send", "3"], {"answers": [{"picked": [0]}]})]


def test_request_goes_to_the_selected_agent_pane(monkeypatch):
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "0\t%1\n1\t%2\n0\t%3\n")
    monkeypatch.setattr(window_bar, "_pane_info", {"%1": {"state": "idle"}, "%3": {"state": "idle"}})
    assert window_bar.agent_pane("s", "@1") == "%1"
    window_bar._pane_info["%2"] = {"state": "working"}
    assert window_bar.agent_pane("s", "@1") == "%2"
    assert window_bar.agent_pane("s", "@1; kill-server") is None


# ---------------------------------------------------------------- opencode: handed over, not typed


@pytest.fixture
def opencode(pane, monkeypatch):
    """Pane %5 runs opencode; `plugin` is what its plugin does with the message each time the Tower waits."""
    pane["command"] = "opencode"
    pane["options"][tabs.OPENCODE_TAKES] = "1"
    seen = []

    def tmux(*args):
        if args[0] == "display":
            return pane["command"] + "\n"
        if args[0] == "show-options":
            return pane["options"].get(args[-1], "")
        assert args[0] == "set-option", f"nothing is typed into opencode: {args}"
        if "-pu" in args or "-u" in args:
            pane["options"].pop(args[-1], None)
        else:
            pane["options"][args[-2]] = args[-1]
        return ""

    def sleep(_):
        left = json.loads(pane["options"].get(tabs.OPENCODE_MESSAGE) or "{}")
        if "text" in left and pane.get("plugin"):
            seen.append(left)
            pane["options"][tabs.OPENCODE_MESSAGE] = json.dumps({"id": left["id"], "state": pane["plugin"]})
    monkeypatch.setattr(tabs, "tmux", tmux)
    monkeypatch.setattr(tabs.time, "sleep", sleep)
    return pane, seen


@pytest.mark.parametrize("plugin, state", [("sent", "delivered"), ("failed", "failed"), (None, "failed")])
def test_opencode_gets_the_answers_from_its_plugin(conn, opencode, spawned, monkeypatch, plugin, state):
    pane, seen = opencode
    pane["plugin"] = plugin
    monkeypatch.setattr(questions, "CHECK_S", .01)
    assert questions.ask_for(conn, "s1", [ALERT])["ok"]
    questions.send(conn, 1, [{"text": "Zoë; me"}], spawn=spawned[1])
    assert questions.deliver(conn, 1, timeout=0) is (state == "delivered")
    assert questions.load(conn, 1)["state"] == state
    assert tabs.OPENCODE_MESSAGE not in pane["options"]   # nothing left for the plugin to find later
    if plugin:
        assert [(m["session"], m["text"]) for m in seen] == [("s1", "[answers #1] 1. Alert: Zoë; me")]


def test_the_button_asks_the_session_on_screen_in_opencode(opencode, spawned):
    pane, seen = opencode
    pane["plugin"] = "sent"
    assert questions.request("%5", now=1000, spawn=spawned[1])["ok"]
    assert questions.request_worker("%5")
    assert [(m.get("session"), m["text"]) for m in seen] == [(None, questions.REQUEST)]


def test_an_opencode_older_than_the_plugin_is_told_to_restart(conn, opencode, spawned):
    pane, _ = opencode
    del pane["options"][tabs.OPENCODE_TAKES]
    assert "Restart" in questions.request("%5", now=1000, spawn=spawned[1])["text"]
    assert "ask in your reply" in questions.ask_for(conn, "s1", [ALERT])["error"]


@pytest.mark.parametrize("foreground, agent", [({"node", "codex"}, "codex"), ({"node"}, None)])
def test_codex_is_found_behind_its_node_launcher(pane, monkeypatch, foreground, agent):
    pane["command"] = "node"
    monkeypatch.setattr(tabs, "_foreground", lambda tty: foreground)
    assert tabs.agent_in("%5") == agent


@pytest.mark.parametrize("command, foreground, seen, agent", [
    ("bash", {"bash", "claude"}, "claude", "claude"),   # handover.sh: bash -c 'claude …; exec bash'
    ("zsh", {"zsh", "codex"}, "codex", "codex"),
    ("bash", {"bash"}, "bash", None),                    # a plain shell is no agent
    ("bash", {"bash", "sleep"}, "bash", None),
    ("node", {"node", "codex"}, "codex", "codex"),       # unchanged
    ("node", {"node", "claude"}, "node", None),
])
def test_an_agent_is_found_behind_the_shell_that_started_it(pane, monkeypatch, command, foreground, seen, agent):
    pane["command"] = command
    monkeypatch.setattr(tabs, "_foreground", lambda tty: foreground)
    assert tabs.command_in("%5") == seen
    assert tabs.agent_in("%5") == agent


def test_a_claude_behind_bash_is_an_agent_for_the_tab_the_browser_bar_and_cron_jobs(monkeypatch):
    """A real process tree on a real terminal: `bash -c 'claude; exec bash'` keeps claude in bash's process group."""
    import os
    import pty
    import shutil
    import tempfile
    from agent_tower import cron
    with tempfile.TemporaryDirectory() as folder:
        claude = Path(folder) / "claude"
        shutil.copy(shutil.which("sleep"), claude)
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(shutil.which("bash"), ["bash", "-c", f"echo up; {claude} 30; exec bash"])
        try:
            os.read(fd, 10)
            tty = os.readlink(f"/proc/{pid}/fd/0")
            for _ in range(50):
                if "claude" in tabs._foreground(tty):
                    break
                tabs.time.sleep(.05)

            def tmux(*args):
                return {"#{pane_tty}": tty, "#{pane_id}\t#{pane_current_command}": "%5\tbash",
                        "#{pane_current_command}\t#{pane_tty}": f"bash\t{tty}\nbash\t/dev/null",
                        "#{window_id}\t#{@name_locked}\t#{window_name}": "@1\t\twork"}.get(args[-1], "bash") + "\n"
            monkeypatch.setattr(tabs, "tmux", tmux)
            monkeypatch.setattr(window_bar, "run_tmux", tmux)
            assert tabs.command_in("%5") == "claude" and tabs.window_of("%5")["agents"] == 1
            assert cron.pane_command("%5", tmux) == "claude"
            assert window_bar.agent_behind("%5", "bash") == "claude"
            assert window_bar.agent_behind("%5", "node") == "node"
        finally:
            os.killpg(os.getpgid(pid), 9)
            os.waitpid(pid, 0)
            os.close(fd)


def test_a_codex_behind_node_is_an_agent_for_the_tab_the_browser_bar_and_cron_jobs(monkeypatch):
    """A real process tree on a real terminal: a `node` in front with a child called `codex`, as npm starts it."""
    import os
    import pty
    import shutil
    import tempfile
    from agent_tower import cron
    with tempfile.TemporaryDirectory() as folder:
        node, codex = Path(folder) / "node", Path(folder) / "codex"
        shutil.copy(shutil.which("bash"), node)
        shutil.copy(shutil.which("sleep"), codex)
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(node, ["node", "-c", f"echo up; {codex} 30; true"])
        try:
            os.read(fd, 10)
            tty = os.readlink(f"/proc/{pid}/fd/0")
            for _ in range(50):
                if "codex" in tabs._foreground(tty):
                    break
                tabs.time.sleep(.05)

            def tmux(*args):
                return {"#{pane_tty}": tty, "#{pane_id}\t#{pane_current_command}": "%5\tnode",
                        "#{pane_current_command}\t#{pane_tty}": f"node\t{tty}\nclaude\t/dev/null",
                        "#{window_id}\t#{@name_locked}\t#{window_name}": "@1\t\twork"}.get(args[-1], "node") + "\n"
            monkeypatch.setattr(tabs, "tmux", tmux)
            monkeypatch.setattr(window_bar, "run_tmux", tmux)
            assert tabs.command_in("%5") == "codex" and tabs.window_of("%5")["agents"] == 2
            assert cron.pane_command("%5", tmux) == "codex"
            assert window_bar.behind_node("%5") == "codex"
            renamed = []
            monkeypatch.setattr(window_bar, "rename_session_when_idle", lambda pane, *a: renamed.append(pane))
            window_bar.rename_sessions_in_window("s", "@1", "new name")
            tabs.time.sleep(.1)
            assert renamed == ["%5"]
        finally:
            os.killpg(os.getpgid(pid), 9)
            os.waitpid(pid, 0)
            os.close(fd)


class Pushes:
    """Stands in for agent_tower.push: records the question pushes ask_for starts."""
    def __init__(self):
        self.sent = []

    def after_questions(self, key, body):
        self.sent.append((key, body))


def test_ask_user_pushes_only_questions_it_did_not_show_before(conn, pane):
    pushes = Pushes()
    assert questions.ask_for(conn, "s1", [DEPLOY, ALERT], push=pushes)["ok"]
    assert pushes.sent == [("s1", "2 questions for you · Deploy: When should it go out?")]
    questions.ask_for(conn, "s1", [DEPLOY, ALERT], replace=True, push=pushes)   # the same set again
    questions.ask_for(conn, "s1", [ALERT], push=pushes)                         # already open
    assert len(pushes.sent) == 1
    questions.ask_for(conn, "s1", [CHECKS], push=pushes)                        # one more: the push names it
    assert pushes.sent[-1] == ("s1", "3 questions for you · Checks: Which checks?")
    questions.ask_for(conn, "s1", [], replace=True, push=pushes)                # withdrawn
    assert len(pushes.sent) == 2


def test_the_push_text_is_short_and_skips_a_title_made_from_the_question(conn, pane):
    pushes = Pushes()
    questions.ask_for(conn, "s1", ["Ship it? " + "very " * 100 + "long"], push=pushes)
    body = pushes.sent[0][1]
    assert body.startswith("1 question for you · Ship it? very") and len(body) <= 140 and body.endswith("…")
