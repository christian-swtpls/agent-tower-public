"""Browser terminal (browser/): input validation and tab actions, with tmux and X stubbed out."""
import json
import os
import subprocess
import sys
import time
from http import HTTPStatus
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import desktop  # noqa: E402
import window_bar  # noqa: E402

WINDOWS = [dict(id="@1", index="0", active=True, panes=1, name="bash"),
           dict(id="@2", index="1", active=False, panes=2, name="claude")]


REAL_TAKE = window_bar.take_opencode


@pytest.fixture(autouse=True)
def no_opencode_catalog(tmp_path, monkeypatch):
    """Model names (resume.model_label) never come from the real ~/.cache/opencode/models.json."""
    monkeypatch.setattr(resume, "OPENCODE_MODELS", tmp_path / "no-models.json")
    monkeypatch.setattr(resume, "_models_cache", [None, {}])
    monkeypatch.setattr(resume, "OPENCODE2", tmp_path / "opencode2")
    monkeypatch.setattr(window_bar, "take_opencode", lambda *a, **k: None)   # never this machine's own spare
    monkeypatch.setattr(window_bar, "keep_opencode", lambda *a: None)


@pytest.fixture
def tmux(monkeypatch):
    """Record tmux commands instead of running them."""
    calls = []

    def fake(*args):
        calls.append(args)
        if args[0] == "display-message":
            return "/tmp\n"
        if args[0] == "new-window":
            return "@9\n"
        return ""
    monkeypatch.setattr(window_bar, "run_tmux", fake)
    monkeypatch.setattr(window_bar, "windows", lambda session: WINDOWS)
    monkeypatch.setattr(window_bar, "rename_sessions_in_window", lambda *args: None)
    return calls


def act(payload):
    return window_bar.apply_window_action("s", WINDOWS, payload)


def test_unknown_window_and_action(tmux):
    assert act({"action": "select", "window": "@7"})[0] == HTTPStatus.NOT_FOUND
    assert act({"action": "explode", "window": "@1"})[0] == HTTPStatus.BAD_REQUEST
    assert tmux == []


def test_rename_rejects_semicolons_and_control_characters(tmux):
    for name in ("a;b", "", "x" * 49, "tab\x1b"):
        assert act({"action": "rename", "window": "@1", "name": name})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "rename", "window": "@1", "name": " build "})[0] == HTTPStatus.OK
    assert ("rename-window", "-t", "=s:@1", "--", "build") in tmux


def test_new_tab_validates_agent_and_uses_the_pressed_tabs_folder(tmux):
    assert act({"action": "new", "window": "@1", "agent": "vim"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "new", "window": "@1", "agent": "claude", "name": "it's mine"})[0] == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-c") + 1] == "/tmp"
    typed = [call for call in tmux if call[:1] == ("send-keys",) and "-l" in call]
    assert typed[0][-1] == "claude -n 'it'\"'\"'s mine'"


def test_new_opencode_tab_passes_its_name_to_the_tower_plugin(tmux):
    assert act({"action": "new", "window": "@1", "agent": "opencode", "name": "it's mine"})[0] == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-n") + 1] == "it's mine"
    typed = [call for call in tmux if call[:1] == ("send-keys",) and "-l" in call]
    assert typed[0][-1] == "AGENT_TOWER_TITLE='it'\"'\"'s mine' agent-tower opencode"
    tmux.clear()
    assert act({"action": "new", "window": "@1", "agent": "opencode"})[0] == HTTPStatus.OK
    assert [call for call in tmux if "-l" in call][0][-1] == "agent-tower opencode"


def test_new_opencode_tab_opens_as_web_or_terminal(tmux):
    for view, typed in (("web", "AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode"), ("terminal", "agent-tower opencode")):
        tmux.clear()
        assert act({"action": "new", "window": "@1", "agent": "opencode", "show": view, "view": "z4ody7pc"})[0] == HTTPStatus.OK
        assert [call for call in tmux if "-l" in call][0][-1] == typed
    assert window_bar.opencode_command("x", '"p"', view="web") == \
        'AGENT_TOWER_TITLE=x AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode --prompt="p"'
    for bad in ({"agent": "claude", "show": "web"}, {"agent": "opencode", "show": "web; rm"}):
        assert act({"action": "new", "window": "@1", **bad})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "new", "window": "@1", "agent": "claude", "view": "z4ody7pc"})[0] == HTTPStatus.OK   # the page's id


def test_opencode_takes_a_prompt_through_a_file(tmux, monkeypatch, tmp_path):
    monkeypatch.setattr(window_bar, "PROMPTS_DIR", tmp_path)
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "fix-the-feed")
    monkeypatch.setattr(window_bar, "Thread", lambda target, args=(), **kw: type(
        "T", (), {"start": lambda self: target(*args)})())
    assert act({"action": "new", "window": "@1", "agent": "opencode", "prompt": "Fix the feed cache\nand test it"})[0] \
        == HTTPStatus.OK
    typed = [call for call in tmux if call[:1] == ("send-keys",) and "-l" in call][0][-1]
    assert typed.startswith("AGENT_TOWER_TITLE=fix-the-feed agent-tower opencode --prompt=\"$(cat ")
    prompt_file = next(tmp_path.iterdir())
    assert prompt_file.read_text() == "Fix the feed cache\nand test it" and str(prompt_file) in typed


def test_command_builder_for_opencode():
    assert window_bar.opencode_command() == "agent-tower opencode"
    assert window_bar.opencode_command("a b", '"$(cat f)"') == "AGENT_TOWER_TITLE='a b' agent-tower opencode --prompt=\"$(cat f)\""


@pytest.fixture
def model_files(monkeypatch, tmp_path):
    for name, file in (("TOWER_CONFIG", "config.toml"), ("CLAUDE_SETTINGS", "settings.json"),
                       ("OPENCODE_CONFIG", "opencode.json"), ("OPENCODE_STATE", "model.json")):
        monkeypatch.setattr(window_bar, name, tmp_path / file)
    monkeypatch.setattr(window_bar, "CODEX_DIR", tmp_path / "codex")
    (tmp_path / "codex").mkdir()
    return tmp_path


def ids(agent):
    return [(m["id"], m["label"]) for m in window_bar.agent_models()[agent]]


def test_models_start_with_the_agents_own_default(model_files):
    assert ids("codex") == ids("opencode") == [("", "Default")]
    assert ids("claude")[:2] == [("", "Default"), ("opus", "Opus")]
    (model_files / "settings.json").write_text('{"model": "opus"}')
    assert ids("claude") == [("", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku"), ("fable", "Fable")]
    (model_files / "model.json").write_text('{"favorite": [{"providerID": "p", "modelID": "fav"}], '
                                            '"recent": [{"providerID": "a/b", "modelID": "last"}]}')
    assert ids("opencode") == [("", "last"), ("p/fav", "fav")]
    (model_files / "codex/config.toml").write_text('model = "x-1"')
    (model_files / "codex/models_cache.json").write_text('{"models": [{"slug": "x-1", "visibility": "list"}, '
                                                         '{"slug": "x-2", "visibility": "list"}, {"slug": "old"}]}')
    assert ids("codex") == [("", "x-1"), ("x-2", "x-2")]


def test_models_from_the_config_replace_the_list_and_broken_files_are_ignored(model_files):
    (model_files / "config.toml").write_text('[models]\nclaude = ["sonnet", "--bad", "a;b", 3]\ncodex = "x"\n')
    (model_files / "settings.json").write_text("[1")
    (model_files / "model.json").write_text('{"recent": null}')
    assert ids("claude") == [("", "Default"), ("sonnet", "Sonnet")]
    assert ids("codex") == ids("opencode") == [("", "Default")]


@pytest.mark.parametrize("agent,typed", [("claude", "claude --model sonnet -n x"), ("codex", "codex --model sonnet"),
                                         ("opencode", "AGENT_TOWER_TITLE=x agent-tower opencode --model sonnet")])
def test_a_new_tab_starts_on_the_picked_model(tmux, monkeypatch, tmp_path, agent, typed):
    monkeypatch.setattr(window_bar, "Thread", lambda target, args=(), **kw: type(
        "T", (), {"start": lambda self: target(*args)})())
    monkeypatch.setattr(window_bar, "rename_session_when_idle", lambda *a, **kw: None)
    monkeypatch.setattr(window_bar, "PROMPTS_DIR", tmp_path)
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "x")
    for extra in ({"name": "x"}, {"prompt": "do the thing"}):
        tmux.clear()
        assert act({"action": "new", "window": "@1", "agent": agent, "model": "sonnet", **extra})[0] == HTTPStatus.OK
        assert [call for call in tmux if "-l" in call][0][-1].startswith(typed)


def test_a_model_must_look_like_one_and_needs_an_agent(tmux):
    for agent, model in (("claude", "--resume"), ("claude", "a b"), ("claude", "x;y"), ("claude", 3), ("shell", "opus")):
        assert act({"action": "new", "window": "@1", "agent": agent, "model": model})[0] == HTTPStatus.BAD_REQUEST
    assert not tmux


def test_an_opencode_prompt_starting_with_a_dash_stays_one_attached_value(tmux, monkeypatch, tmp_path):
    # yargs reads a separate value starting with "-" as flags: "- continue the work" would become an empty prompt
    # plus --continue. Attached (--prompt=...), the whole Markdown bullet list is the prompt.
    import shlex
    import subprocess
    monkeypatch.setattr(window_bar, "PROMPTS_DIR", tmp_path)
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "continue-work")
    monkeypatch.setattr(window_bar, "Thread", lambda target, args=(), **kw: type(
        "T", (), {"start": lambda self: target(*args)})())
    prompt = "- continue the work\n- then run the tests"
    assert act({"action": "new", "window": "@1", "agent": "opencode", "prompt": prompt})[0] == HTTPStatus.OK
    typed = [call for call in tmux if call[:1] == ("send-keys",) and "-l" in call][0][-1]
    args = typed.split(" ", 3)[3]   # after "AGENT_TOWER_TITLE=... agent-tower opencode"
    assert args.startswith("--prompt=") and " --prompt " not in typed
    # what the shell hands opencode: one argument, the whole prompt, attached to --prompt=
    argv = subprocess.run(["bash", "-c", f'printf "%s\\0" {args}'], capture_output=True, text=True).stdout.split("\0")[:-1]
    assert argv == [f"--prompt={prompt}"]


def test_opencode_panes_are_agents_but_get_no_typed_rename(monkeypatch):
    assert "opencode" in window_bar.AGENTS and "opencode" not in window_bar.RENAMEABLE
    monkeypatch.setattr(window_bar, "run_tmux", lambda *a: "opencode\n")
    assert window_bar.agent_is_idle("%1") is False   # never types /rename into opencode


def test_close_needs_confirmation_and_another_tab(tmux, monkeypatch):
    assert act({"action": "close", "window": "@1"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "close", "window": "@1", "confirmed": True})[0] == HTTPStatus.OK
    only = [WINDOWS[0]]
    assert window_bar.apply_window_action("s", only, {"action": "close", "window": "@1", "confirmed": True})[0] \
        == HTTPStatus.CONFLICT


def test_close_group_closes_only_the_listed_tabs_still_in_the_group(tmux, monkeypatch):
    monkeypatch.setattr(window_bar, "Thread", lambda target, args=(), **kw: type("T", (), {"start": lambda self: None})())
    shown = [{"id": "@0", "home": True}, {"id": "@1", "group": "@1"},
             {"id": "@2", "group": "@1"}, {"id": "@3", "group": "@1"},
             {"id": "@4"}]
    group = {"action": "close_group", "window": "@2", "windows": ["@1", "@2", "@4", "@0"]}
    assert window_bar.apply_window_action("s", shown, group)[0] == HTTPStatus.BAD_REQUEST   # not confirmed
    assert window_bar.apply_window_action("s", shown, {**group, "confirmed": True})[0] == HTTPStatus.OK
    closed = [c[-1] for c in tmux if c[0] == "unlink-window"]
    assert closed == ["=s:@1", "=s:@2"]   # @3 joined after the confirm; @4 and the home tab are not in the group
    assert window_bar.apply_window_action("s", shown, {**group, "window": "@4", "confirmed": True})[0] \
        == HTTPStatus.CONFLICT


class Inline:
    """Runs a Thread's target at once."""
    def __init__(self, target, args=(), **kwargs):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.mark.parametrize("still_listed, expected", [("@1\n", [["%3", "%4"]]), ("@1\n@2\n", [])])
def test_close_hands_the_tabs_panes_to_chrome_cleanup_unless_linked_elsewhere(tmux, monkeypatch, still_listed,
                                                                               expected):
    real = window_bar.run_tmux
    answers = {"list-panes": "%3\n%4\n", "list-windows": still_listed}
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: real(*args) or answers.get(args[0], ""))
    monkeypatch.setattr(window_bar, "Thread", Inline)
    monkeypatch.setattr(window_bar, "remove_tab_boxes", lambda window: None)
    handed = []
    monkeypatch.setattr(window_bar.owners, "close_for_panes", handed.append)
    assert act({"action": "close", "window": "@2", "confirmed": True})[0] == HTTPStatus.OK
    assert ("list-panes", "-t", "=s:@2", "-F", "#{pane_id}") in tmux
    assert handed == expected


def test_close_keeps_chrome_pages_when_tmux_cannot_say_whether_the_tab_is_gone(tmux, monkeypatch):
    def broken(*args):
        raise window_bar.subprocess.TimeoutExpired("tmux", 3)
    monkeypatch.setattr(window_bar, "run_tmux", broken)
    handed = []
    monkeypatch.setattr(window_bar.owners, "close_for_panes", handed.append)
    window_bar.close_window_pages("@2", ["%3"])
    assert handed == []


def test_unsplit_needs_two_panes(tmux):
    assert act({"action": "unsplit", "window": "@1"})[0] == HTTPStatus.CONFLICT
    assert act({"action": "unsplit", "window": "@2"})[0] == HTTPStatus.OK


def _panes(monkeypatch, tmux_calls):
    """list-panes/display answers for a split tab: %1 runs claude, %2 is a shell."""
    rows = ("%1\t0\t0\t40\t20\t1\t0\tclaude\n" "%2\t41\t0\t39\t20\t0\t0\tbash\n")

    def fake(*args):
        tmux_calls.append(args)
        if args[0] == "list-panes":
            return rows
        if args[0] == "display":
            return "on|bottom\n"
        return ""
    monkeypatch.setattr(window_bar, "run_tmux", fake)
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    monkeypatch.setattr(window_bar, "pane_info", lambda: {})


def test_pane_layout_marks_agent_panes_and_needs_two_panes(monkeypatch):
    calls = []
    _panes(monkeypatch, calls)
    layout = window_bar.pane_layout("s", "@2")
    assert [(p["id"], p["agent"], p["left"], p["width"]) for p in layout["panes"]] \
        == [("%1", True, 0, 40), ("%2", False, 41, 39)]
    assert layout["top_rows"] == 0
    assert window_bar.pane_layout("s", "bad") == {"panes": []}
    monkeypatch.setattr(window_bar, "run_tmux", lambda *a: "%1\t0\t0\t80\t20\t1\t0\tbash\n" if a[0] == "list-panes" else "")
    assert window_bar.pane_layout("s", "@2") == {"panes": []}


def test_pane_layout_counts_opencode_as_an_agent(monkeypatch):
    calls = []
    _panes(monkeypatch, calls)
    rows = "%1\t0\t0\t40\t20\t1\t0\topencode\n%2\t41\t0\t39\t20\t0\t0\tbash\n"
    monkeypatch.setattr(window_bar, "run_tmux", lambda *a: rows if a[0] == "list-panes" else "on|bottom\n")
    assert [p["agent"] for p in window_bar.pane_layout("s", "@2")["panes"]] == [True, False]


def test_close_pane_asks_only_for_agent_panes(monkeypatch):
    calls = []
    _panes(monkeypatch, calls)
    monkeypatch.setattr(window_bar, "windows", lambda session: WINDOWS)
    assert act({"action": "close-pane", "window": "@2", "pane": "%1"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "close-pane", "window": "@2", "pane": "%9", "confirmed": True})[0] == HTTPStatus.NOT_FOUND
    assert act({"action": "close-pane", "window": "@2", "pane": "x"})[0] == HTTPStatus.BAD_REQUEST
    assert not [c for c in calls if c[0] == "kill-pane"]
    assert act({"action": "close-pane", "window": "@2", "pane": "%2"})[0] == HTTPStatus.OK
    assert act({"action": "close-pane", "window": "@2", "pane": "%1", "confirmed": True})[0] == HTTPStatus.OK
    assert [c for c in calls if c[0] == "kill-pane"] == [("kill-pane", "-t", "%2"), ("kill-pane", "-t", "%1")]


def test_unknown_session_falls_back_to_default(monkeypatch):
    monkeypatch.setattr(window_bar, "sessions", lambda: ["main", "work"])
    assert window_bar.resolve_session("work", "main") == "work"
    assert window_bar.resolve_session("nope", "main") == "main"
    assert window_bar.resolve_session(None, "main") == "main"


def test_key_combos_are_validated():
    assert desktop._combo({"key": "t", "modifiers": ["ctrl", "shift", "ctrl"]}) == "ctrl+shift+t"
    for bad in ({"key": "a b"}, {"key": "t;rm"}, {"key": "t", "modifiers": ["hyper"]}, {"key": 3}):
        with pytest.raises(ValueError):
            desktop._combo(bad)


def test_points_are_offset_into_the_window_and_clamped():
    area = (10, 27, 100, 50)
    assert desktop._point({"x": 5, "y": 6}, area) == ("15", "33")
    assert desktop._point({"x": -40, "y": 999}, area) == ("10", "76")
    with pytest.raises(ValueError):
        desktop._point({"x": "1", "y": 2}, area)


def test_input_events_are_checked_before_xdotool_runs(monkeypatch):
    ran = []
    monkeypatch.setattr(desktop, "region", lambda: (0, 0, 100, 100))
    monkeypatch.setattr(desktop, "_xdotool", lambda *args: ran.append(args))
    for bad in ({"type": "launch"}, {"type": "wheel", "x": 1, "y": 1, "steps": 0},
                {"type": "down", "x": 1, "y": 1, "button": 9}, {"type": "text", "text": ""}):
        with pytest.raises(ValueError):
            desktop.apply_input(bad)
    assert ran == []
    desktop.apply_input({"type": "wheel", "x": 1, "y": 2, "steps": -2})
    assert ran == [("mousemove", "1", "2", "click", "--repeat", "2", "--delay", "0", "4")]


TREE = """
xwininfo: Window id: 0x3c1 (the root window) (has no name)

  Root window id: 0x3c1 (the root window) (has no name)
  Parent window id: 0x0 (none)
     4 children:
     0x400007 "Sign in - Google Accounts - Google Chrome": ("google-chrome" "Google-chrome")  500x600+40+40  +40+40
     0x20003a "Paper (draft) - Google Chrome": ("google-chrome" "Google-chrome")  1599x999+0+0  +0+0
        1 child:
        0x20003b (has no name): ()  1x1+-1+-1  +-1+-1
     0x200010 "Chrome": ("google-chrome" "Google-chrome")  120x40+0+0  +0+0
     0x200002 "Claude.ai - Google Chrome": ("google-chrome" "Google-chrome")  1599x999+0+0  +0+0
     0x500001 "xterm": ("xterm" "XTerm")  800x600+0+0  +0+0
"""


@pytest.fixture
def xwindows(monkeypatch):
    """Stub xdotool search and xwininfo; record other xdotool calls."""
    ran = []

    def fake_run(command, **kwargs):
        out = TREE if "xwininfo" in command[0] else " ".join(str(int(w, 16)) for w in
                                                            ("0x400007", "0x20003a", "0x200010", "0x200002"))
        return type("Done", (), {"stdout": out})()
    monkeypatch.setattr(desktop.subprocess, "run", fake_run)
    monkeypatch.setattr(desktop, "_xdotool", lambda *args: ran.append(args))
    return ran


def test_chrome_windows_are_listed_topmost_first_without_small_helpers(xwindows):
    assert desktop.windows() == [{"id": "0x400007", "title": "Sign in - Google Accounts", "box": [40, 40, 500, 600]},
                                 {"id": "0x20003a", "title": "Paper (draft)", "box": [0, 0, 1599, 999]},
                                 {"id": "0x200002", "title": "Claude.ai", "box": [0, 0, 1599, 999]}]


def placed(window, left, top, width, height):
    return {"windowId": window, "bounds": {"left": left, "top": top, "width": width, "height": height}}


def test_tabs_are_placed_in_the_x_window_of_the_same_place_and_size_and_title_breaks_ties(xwindows):
    xs = desktop.windows()
    where = desktop.place_tabs(
        {"P1": placed(1, 0, 0, 1599, 999), "P2": placed(1, 0, 0, 1599, 999),
         "C1": placed(2, 0, 0, 1599, 999),
         "S1": placed(3, 44, 70, 500, 600),          # a window manager's frame: a little off
         "F1": placed(4, 900, 900, 300, 300)},       # nowhere near any X window
        {"P1": "Notes", "P2": "Paper (draft)", "C1": "Claude.ai", "S1": "Sign in - Google Accounts", "F1": "Far"}, xs)
    assert where == {"P1": "0x20003a", "P2": "0x20003a", "C1": "0x200002", "S1": "0x400007"}


def test_close_window_closes_its_tabs_or_a_picker_and_never_types_into_another_window(xwindows, monkeypatch):
    closed = []
    for bad in (None, "0x500001", "0x200010"):
        with pytest.raises(ValueError):
            desktop.close_window(bad, [], closed.append)
    desktop.close_window("0x20003a", ["P1", "P2"], closed.append)
    assert closed == ["P1", "P2"] and xwindows == []
    desktop.close_window("0x400007", [], closed.append, close_picker=lambda: True)
    assert xwindows == []                            # the profile picker closed over DevTools: no keys
    real_run = desktop.subprocess.run

    def focus(window):
        def run(command, **kwargs):
            if command[1:] == ["getwindowfocus"]:
                return type("Done", (), {"stdout": str(int(window, 16)) + "\n"})()
            return real_run(command, **kwargs)
        monkeypatch.setattr(desktop.subprocess, "run", run)
    focus("0x200002")                                # the keyboard stayed with another window
    with pytest.raises(ValueError):
        desktop.close_window("0x400007", [], closed.append, close_picker=lambda: False)
    assert ("key", "--clearmodifiers", "ctrl+shift+w") not in xwindows
    focus("0x400007")
    desktop.close_window("0x400007", [], closed.append)
    assert xwindows[-1] == ("key", "--clearmodifiers", "ctrl+shift+w")


def test_layout_lists_each_windows_tabs_and_names_a_lone_profile_picker(monkeypatch):
    tabs = [{"id": "A" * 32, "title": "Paper", "owner": {"kind": "you"}},
            {"id": "B" * 32, "title": "Sign in", "owner": {"kind": "you"}},
            {"id": "C" * 32, "title": "Lost", "owner": {"kind": "you"}}]
    monkeypatch.setattr(window_bar, "chrome_tabs", lambda: [dict(tab) for tab in tabs])
    monkeypatch.setattr(desktop, "windows", lambda: [{"id": "0x1", "title": "Sign in", "box": [0, 0, 1599, 999]},
                                                     {"id": "0x2", "title": "Google Chrome", "box": [9, 9, 1024, 758]}])
    monkeypatch.setattr(window_bar.cdp, "tab_windows", lambda ids: {
        "A" * 32: placed(7, 0, 0, 1599, 999), "B" * 32: placed(7, 0, 0, 1599, 999)})
    monkeypatch.setattr(window_bar, "profile_pickers", lambda: ["D" * 32])
    layout = window_bar.chrome_layout()
    assert layout["windows"] == [{"id": "0x1", "title": "Sign in", "tabs": ["A" * 32, "B" * 32]},
                                 {"id": "0x2", "title": "Google Chrome", "tabs": [], "picker": True}]
    assert [tab["window"] for tab in layout["tabs"]] == ["0x1", "0x1", None]
    monkeypatch.setattr(window_bar.cdp, "tab_windows", lambda ids: (_ for _ in ()).throw(window_bar.cdp.CDPError("x")))
    layout = window_bar.chrome_layout()               # Chrome unreachable: windows still listed, tabs loose
    assert [window["tabs"] for window in layout["windows"]] == [[], []]
    assert "picker" not in layout["windows"][1]


def test_only_a_listed_chrome_window_can_be_raised(xwindows):
    for bad in (None, "0x500001", "0x200010", "1; rm -rf /", "0X20003A"):
        with pytest.raises(ValueError):
            desktop.raise_window(bad)
    assert xwindows == []
    desktop.raise_window("0x200002")
    assert xwindows == [("windowactivate", "0x200002")]


def test_raise_falls_back_to_raise_and_focus_without_a_window_manager(xwindows, monkeypatch):
    def no_manager(*args):
        if args[0] == "windowactivate":
            raise desktop.subprocess.CalledProcessError(1, "xdotool")
        xwindows.append(args)
    monkeypatch.setattr(desktop, "_xdotool", no_manager)
    desktop.raise_window("0x20003a")
    assert xwindows == [("windowraise", "0x20003a"), ("windowfocus", "0x20003a")]


# --- Resume picker -------------------------------------------------------------------------------------------------

import json  # noqa: E402
import sqlite3  # noqa: E402

import resume  # noqa: E402

CLAUDE_ID = "11111111-2222-3333-4444-555555555555"
CODEX_ID = "01a22db8-e7e2-7510-a8ac-456030af6451"


@pytest.fixture
def history(tmp_path, monkeypatch):
    """A fake ~/.claude/projects, Codex state DB and Tower DB."""
    monkeypatch.setattr(resume, "OPENCODE_DB", tmp_path / "no-opencode.db")
    project = tmp_path / "claude/-home-me-repo"
    project.mkdir(parents=True)
    lines = [
        {"type": "user", "cwd": str(tmp_path), "gitBranch": "main",
         "message": {"role": "user", "content": "<task-notification>ignore me</task-notification>"}},
        {"type": "user", "cwd": str(tmp_path), "message": {"role": "user", "content": [{"type": "text", "text": "Fix the search cache"}]}},
        {"type": "custom-title", "customTitle": "cache fix"},
    ]
    (project / f"{CLAUDE_ID}.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    (project / "not-a-session.jsonl").write_text("{}\n")
    empty = "99999999-2222-3333-4444-555555555555"
    (project / f"{empty}.jsonl").write_text(json.dumps({"type": "summary"}) + "\n")

    codex = tmp_path / "codex"
    codex.mkdir()
    with sqlite3.connect(codex / "state_5.sqlite") as db:
        db.execute("CREATE TABLE threads (id TEXT, cwd TEXT, title TEXT, name TEXT, first_user_message TEXT, "
                   "git_branch TEXT, updated_at INTEGER, archived INTEGER, agent_role TEXT)")
        db.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)", [
            (CODEX_ID, "/nowhere", "t", "shadow", "pick up the work from window moe", "dev", 2_000_000_000, 0, None),
            ("01a22db8-0000-7510-a8ac-456030af6451", "/x", "", None, "", None, 1, 0, None),          # empty
            ("01a22db8-1111-7510-a8ac-456030af6451", "/x", "sub", None, "hi", None, 1, 0, "worker"),  # subagent
            ("01a22db8-2222-7510-a8ac-456030af6451", "/x", "old", None, "hi", None, 1, 1, None),      # archived
        ])
    tower = tmp_path / "tower.db"
    with sqlite3.connect(tower) as db:
        db.execute("CREATE TABLE agents (key TEXT, session_id TEXT, kind TEXT, current_task TEXT, git_branch TEXT)")
        db.execute("CREATE TABLE objectives (agent_key TEXT, current TEXT)")
        db.execute("INSERT INTO agents VALUES (?, ?, 'session', 'writing tests', 'feat/cache')", (CLAUDE_ID, CLAUDE_ID))
        db.execute("INSERT INTO objectives VALUES (?, 'Speed up the feed cache')", (CLAUDE_ID,))
    monkeypatch.setattr(resume, "CLAUDE_PROJECTS", tmp_path / "claude")
    monkeypatch.setattr(resume, "CODEX_HOME", codex)
    monkeypatch.setattr(resume, "TOWER_DB", tower)
    resume._claude_cache.clear()
    return tmp_path


def test_resume_lists_both_tools_newest_first_and_skips_noise(history):
    items = resume.all_sessions(frozenset({CODEX_ID}))
    assert [(item["tool"], item["id"]) for item in items] == [("codex", CODEX_ID), ("claude", CLAUDE_ID)]
    codex, claude = items
    assert codex["open"] and not claude["open"]
    assert claude["label"] == "cache fix" and claude["first_prompt"] == "Fix the search cache"
    assert claude["branch"] == "main" and "speed up the feed cache" in claude["search"]
    assert codex["label"] == "shadow" and "window moe" in codex["search"]


def test_resume_leaves_out_patrol_runs(history):
    run = "22222222-2222-3333-4444-555555555555"
    prompt = "(Scheduled run of cron job 'slack-actions'. This is a fresh session: ...)"
    (history / f"claude/-home-me-repo/{run}.jsonl").write_text(json.dumps(
        {"type": "user", "cwd": str(history), "message": {"role": "user", "content": prompt}}) + "\n")
    resume._claude_cache.clear()
    assert run not in [item["id"] for item in resume.all_sessions()]
    assert resume.find("claude", run)   # the Patrols page still opens it


def test_tab_name_skips_default_titles_and_is_tmux_safe():
    assert resume.tab_name({"tool": "claude", "title": "claude", "objective": "a;b\nc", "first_prompt": ""}) == "a b c"
    assert len(resume.tab_name({"tool": "codex", "title": "x" * 80})) == 48


def test_resume_action_starts_the_tool_in_the_sessions_folder(history, tmux, monkeypatch):
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    assert act({"action": "resume", "window": "@1", "tool": "vim", "id": CLAUDE_ID})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "resume", "window": "@1", "tool": "claude", "id": "x; rm -rf ~"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "resume", "window": "@1", "tool": "codex", "id": CLAUDE_ID})[0] == HTTPStatus.NOT_FOUND
    assert tmux == []
    assert act({"action": "resume", "window": "@1", "tool": "claude", "id": CLAUDE_ID})[0] == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-c") + 1] == str(history)
    assert new_window[new_window.index("-n") + 1] == "cache fix"
    typed = [call for call in tmux if call[:1] == ("send-keys",) and "-l" in call]
    assert typed[-1][-1] == f"claude --resume {CLAUDE_ID}"
    tmux.clear()
    assert act({"action": "resume", "window": "@1", "tool": "codex", "id": CODEX_ID})[0] == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-c") + 1] == str(Path.home())   # /nowhere is gone
    assert [call for call in tmux if "-l" in call][-1][-1] == f"codex resume {CODEX_ID}"


def test_resume_goes_to_the_tab_when_already_open(history, tmux, monkeypatch):
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {CLAUDE_ID: "%5"}))
    monkeypatch.setattr(window_bar, "pane_exists", lambda pane: True)
    replies = iter(["s\t@2\tclaude\n", "other\t@4\twork\n"])
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: tmux.append(args) or
                        (next(replies) if args[0] == "display-message" else ""))
    assert act({"action": "resume", "window": "@1", "tool": "claude", "id": CLAUDE_ID})[0] == HTTPStatus.OK
    assert ("select-window", "-t", "=s:@2") in tmux and not any(call[0] == "new-window" for call in tmux)
    status, body = act({"action": "resume", "window": "@1", "tool": "claude", "id": CLAUDE_ID})
    assert status == HTTPStatus.CONFLICT and "other" in body["error"]


def test_latest_model_reads_the_newest_turn(tmp_path):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text('{"message":{"model":"claude-sonnet-5-5"}}\n{"message":{"model":"claude-opus-5-5"}}\n'
                          '{"message":{"model":"<synthetic>"}}\n')
    assert resume.latest_model(str(transcript)) == "claude-opus-5-5"
    assert resume.latest_model(str(tmp_path / "missing")) is None


def test_model_label():
    assert resume.model_label("claude-opus-5-5") == "Claude Opus 5.5"
    assert resume.model_label("claude-sonnet-5-5[1m]") == "Claude Sonnet 5.5 (1M)"
    assert resume.model_label("gpt-6.2-sol") == "gpt-6.2-sol"


def test_context_percent_from_the_newest_turn(tmp_path):
    claude = tmp_path / "c.jsonl"
    claude.write_text(
        '{"message":{"model":"claude-opus-5-5","usage":{"input_tokens":1,"cache_creation_input_tokens":0,'
        '"cache_read_input_tokens":9,"output_tokens":0}}}\n'
        '{"message":{"model":"claude-opus-5-5","usage":{"input_tokens":2,"cache_creation_input_tokens":1780,'
        '"cache_read_input_tokens":133938,"output_tokens":421,"output_tokens_details":{"thinking_tokens":0}}}}\n')
    assert resume.transcript_state(str(claude))[2:] == (14, 136_141)        # 136,141 of 1M
    codex = tmp_path / "x.jsonl"
    codex.write_text('{"info":{"last_token_usage":{"input_tokens":323681,"total_tokens":324004},'
                     '"model_context_window":475000}}\n')
    assert resume.transcript_state(str(codex))[2:] == (68, 324_004)
    assert resume.context_window("claude-haiku-4-5") == 200_000
    assert resume.context_window("claude-sonnet-4-6") == 1_000_000
    assert resume.context_window("claude-3-7-sonnet") == 200_000
    assert resume.context_window("gpt-6.2-sol") is None
    assert resume.context_percent('"usage":{"output_tokens":3}', "claude-opus-5-5") is None


def test_tab_shows_the_models_context_use(monkeypatch):
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {CLAUDE_ID: "%5"}))
    monkeypatch.setattr(resume, "session_states",
                        lambda ids: {CLAUDE_ID: {"model": "claude-opus-5-5", "title": None, "context": 14,
                                                 "tokens": 136_141}})
    monkeypatch.setattr(window_bar, "tower_usage",
                        lambda ids=(): {"sessions": {CLAUDE_ID: {"usd": 14.8, "text": "$14.80"}}, "limits": []})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "%5\t@2\tt\n" if args[0] == "list-panes" else "")
    assert window_bar.window_models("s") == {"@2": ["Claude Opus 5.5 · ctx 14% · $14.80"]}
    assert window_bar._window_usage["@2"] == {"cost": ["$14.80"], "tokens": ["136K"]}   # the tokens: tooltip only


def test_tab_without_a_known_cost_shows_model_and_context(monkeypatch):
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {CLAUDE_ID: "%5"}))
    monkeypatch.setattr(resume, "session_states",
                        lambda ids: {CLAUDE_ID: {"model": "gpt-6.2-sol", "title": None, "context": 68, "tokens": 324_004}})
    monkeypatch.setattr(window_bar, "tower_usage", lambda ids=(): {"sessions": {}, "limits": []})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "%5\t@2\tt\n" if args[0] == "list-panes" else "")
    assert window_bar.window_models("s") == {"@2": ["gpt-6.2-sol · ctx 68%"]}


def test_short_tokens_are_whole_numbers():
    assert [resume.short_tokens(n) for n in (None, 0, 850, 1_499, 94_300, 999_499, 999_600, 1_400_000, 2_600_000)] \
        == [None, None, "850", "1K", "94K", "999K", "1M", "1M", "3M"]


def test_tab_follows_a_session_rename_but_not_on_first_sight(monkeypatch):
    calls = []
    sid = CLAUDE_ID
    titles = iter([None, "first name", "first name", "tab name"])
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {sid: "%5"}))
    monkeypatch.setattr(window_bar, "_seen_titles", {})
    monkeypatch.setattr(resume, "session_states", lambda ids: {sid: {"model": "claude-opus-5-5", "title": next(titles)}})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: calls.append(args) or
                        ("%5\t@2\ttab name\n" if args[0] == "list-panes" else ""))
    assert window_bar.window_models("s") == {"@2": ["Claude Opus 5.5"]}
    assert not any(call[0] == "rename-window" for call in calls)          # first sighting, no name yet
    window_bar.window_models("s")
    assert ("rename-window", "-t", "=s:@2", "--", "first name") in calls  # first /rename
    calls.clear()
    window_bar.window_models("s")                                         # unchanged
    window_bar.window_models("s")                                         # renamed to the tab's own name
    assert not any(call[0] == "rename-window" for call in calls)


def test_views_count_toward_their_real_session(monkeypatch):
    monkeypatch.setattr(window_bar, "panes_needing_input", lambda: {"%5": 1000})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "%5\t@2\twork__ab12cd34\n%5\t@2\twork\n")
    windows, sessions = window_bar.attention()
    assert windows == {"@2": 1000} and sessions == {"work": 1000}
    assert window_bar.base_session("work__ab12cd34") == "work"


def test_a_pane_can_ask_for_the_user_with_needs_you(monkeypatch):
    """@needs_you on any pane marks its tab as needing input, with the text under the tab's name."""
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({"%1": 30}, {}))
    monkeypatch.setattr(window_bar, "_pane_info", {})
    monkeypatch.setattr(window_bar, "_asking_since", {})
    rows = {"list-panes -a": "%1\t@1\t\t\n%7\t@2\t paste the code   in the browser \t\n%8\t@3\t  \t\n"}
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: rows.get(" ".join(args[:2]), "%7\t@2\n%1\t@1\n"))
    monkeypatch.setattr(window_bar, "_window_panes_cache", (0.0, None, {}))
    waiting = window_bar.panes_needing_input()
    assert set(waiting) == {"%1", "%7"} and waiting["%1"] == 30           # agents' waits stay, %8 is blank
    assert window_bar.tab_state("s", "@2")["line"] == "⏳ paste the code in the browser"
    rows["list-panes -a"] = "%7\t@2\t\t\n"                                 # unset: no longer waiting
    assert "%7" not in window_bar.panes_needing_input() and not window_bar._asking_since


def _signin(**extra):
    return json.dumps({"url": "https://accounts.google.com/o/oauth2/auth?x=1", "caption": "Google sign-in", "since": 100,
                       "pid": 1, **extra})


def test_a_signin_shows_its_panel_in_the_tab_it_names(monkeypatch):
    """@signin (agent-tower qr --hold) puts the sign-in panel beside the window it names, and marks that tab."""
    monkeypatch.setattr(window_bar, "_signins", {})
    monkeypatch.setattr(window_bar, "_asking", {})
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    monkeypatch.setattr(window_bar, "_pane_info", {})
    monkeypatch.setattr(window_bar, "_asking_since", {})
    monkeypatch.setattr(window_bar, "_window_panes_cache", (0.0, None, {}))
    rows = {"list-panes -a": "%1\t@1\t\t\n"
                             f"%7\t@9\t\t{_signin(window='@2', paste=True, code='AB-12', hint='  x  y ')}\n"
                             f"%8\t@3\t\t{_signin(pid=999999999)}\n"          # its process is gone
                             "%9\t@4\t\t{not json\n"
                             f"%6\t@5\t\t{_signin(url='javascript:alert(1)')}\n"}
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: rows.get(" ".join(args[:2]), "%1\t@2\n"))
    window_bar.panes_needing_input()
    assert set(window_bar._signins) == {"@2"}
    tab = window_bar.tab_state("s", "@2")
    assert tab["state"] == "needs_you" and tab["line"] == "⏳ Google sign-in"
    assert tab["signin"] == [{"pane": "%7", "window": "@2", "url": "https://accounts.google.com/o/oauth2/auth?x=1",
                              "paste": True, "since": 100, "caption": "Google sign-in", "code": "AB-12", "hint": "x y",
                              "also": []}]
    assert window_bar.tab_state("s", "@1")["signin"] is None


def test_the_same_signin_started_twice_shows_one_panel_and_cancel_ends_both():
    a = {"pane": "%7", "url": "https://x.example/device", "since": 100}
    b = {"pane": "%8", "url": "https://x.example/device", "since": 200}
    c = {"pane": "%9", "url": "https://y.example/", "since": 150}
    panels = window_bar.one_per_url([a, c, b, b])   # b twice: a window listed once per grouped session
    assert [(p["pane"], p["also"]) for p in panels] == [("%8", ["%7"]), ("%9", [])]


def test_cancel_ends_every_pane_of_a_doubled_signin(monkeypatch):
    calls = []
    monkeypatch.setattr(window_bar, "signin_of", lambda pane: {"pane": "%8", "paste": False, "also": ["%7"]})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: calls.append(args) or "")
    assert window_bar.signin_act("cancel", "%8")[0] == HTTPStatus.OK
    assert calls == [("send-keys", "-t", "%8", "C-c"), ("send-keys", "-t", "%7", "C-c")]


def test_signin_attention_goes_to_the_agents_tab_not_the_hidden_session(monkeypatch):
    monkeypatch.setattr(window_bar, "panes_needing_input", lambda: {})
    monkeypatch.setattr(window_bar, "_signins", {"@2": [{"pane": "%7", "since": time.time() - 50}]})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "%1\t@2\twork\n%7\t@9\t_signins\n")
    windows, sessions = window_bar.attention()
    assert set(windows) == {"@2"} and set(sessions) == {"work"} and windows["@2"] >= 49


def test_signin_actions_type_only_into_a_live_signin(monkeypatch):
    calls = []
    panel = {"pane": "%7", "paste": True}
    monkeypatch.setattr(window_bar, "signin_of", lambda pane: panel if pane == "%7" else None)
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: calls.append(args) or "")
    assert window_bar.signin_act("paste", "%7", " 4/0Abc ")[0] == HTTPStatus.OK
    assert calls == [("send-keys", "-t", "%7", "-l", "4/0Abc"), ("send-keys", "-t", "%7", "Enter")]
    calls.clear()
    # An AWS cross-device code: thousands of characters, wrapped over lines when copied. One line goes in, never two.
    aws = "Y29kZT1" + "x" * 3000
    assert window_bar.signin_act("paste", "%7", aws[:1500] + "\n\t" + aws[1500:])[0] == HTTPStatus.OK
    assert calls == [("send-keys", "-t", "%7", "-l", aws), ("send-keys", "-t", "%7", "Enter")]
    calls.clear()
    assert window_bar.signin_act("paste", "%7", "a\x03b")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.signin_act("paste", "%7", "x" * 9000)[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.signin_act("paste", "%7", "")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.signin_act("paste", "%8", "abc")[0] == HTTPStatus.GONE
    assert window_bar.signin_act("paste", "%7; ls", "abc")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.signin_act("type", "%7", "abc")[0] == HTTPStatus.BAD_REQUEST
    panel["paste"] = False
    assert window_bar.signin_act("paste", "%7", "abc")[0] == HTTPStatus.CONFLICT
    assert calls == []
    assert window_bar.signin_act("cancel", "%7")[0] == HTTPStatus.OK and calls == [("send-keys", "-t", "%7", "C-c")]


def test_tab_shows_five_states_background_as_working(monkeypatch):
    """Tabs show needs_you / working / idle / stale / dead: background work is working, flagged for the tooltip."""
    base = {"open": [], "unread": 0, "unread_body": None, "tool": "", "tools": 0, "subagents": 0, "running": []}
    monkeypatch.setattr(window_bar, "_pane_info", {"%1": {**base, "key": "a", "state": "background"},
                                                   "%2": {**base, "key": "b", "state": "idle"},
                                                   "%3": {**base, "key": "c", "state": "working"}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ["%1"], "@2": ["%2"], "@3": ["%1", "%3"]})
    monkeypatch.setattr(window_bar, "_asking", {})
    assert {k: window_bar.tab_state("s", "@1")[k] for k in ("state", "background")} == {"state": "working",
                                                                                         "background": True}
    assert window_bar.tab_state("s", "@2")["state"] == "idle"
    assert window_bar.tab_state("s", "@3")["background"] is False     # a live turn outranks background work


def test_a_tab_whose_opencode_page_shows_the_dock_leaves_out_the_html_panels(monkeypatch):
    """agent_tower/dock.py touches dock-seen/<key> on every poll of OpenCode's page: that tab's questions, drafts, score,
    Dagu and sign-in show there, not twice; its state and line stay."""
    base = {"open": [], "unread": 0, "unread_body": None, "tool": "", "tools": 0, "subagents": 0, "running": [],
            "state": "idle", "questions": {"id": 3, "count": 2}, "drafts": {"count": 1, "ids": [7], "key": "k"}}
    monkeypatch.setattr(window_bar, "_pane_info", {"%1": {**base, "key": "ses_a"}, "%2": {**base, "key": "ses_b"}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ["%1"], "@2": ["%2"]})
    monkeypatch.setattr(window_bar, "_asking", {})
    monkeypatch.setattr(window_bar, "_signins", {"@1": [{"pane": "%1", "caption": "gcloud", "since": 1}]})
    monkeypatch.setattr(window_bar, "_dock_cache", (time.monotonic() + 60, frozenset({"ses_a"})))
    shown, plain = window_bar.tab_state("s", "@1"), window_bar.tab_state("s", "@2")
    assert shown["questions"] is shown["drafts"] is shown["signin"] is None
    assert shown["state"] == "needs_you" and shown["line"] == "⏳ gcloud"
    assert shown["dock"] is True and "dock" not in plain
    assert plain["questions"] == {"id": 3, "count": 2} and plain["drafts"]["count"] == 1


def test_dock_shown_reads_the_recent_dock_seen_files(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(window_bar, "_dock_cache", (0.0, frozenset()))
    folder = tmp_path / "agent-tower/dock-seen"
    folder.mkdir(parents=True)
    (folder / "ses_new").touch()
    (folder / "ses_old").touch()
    os.utime(folder / "ses_old", (time.time() - 60, time.time() - 60))
    assert window_bar.dock_shown() == {"ses_new"}


def test_tab_with_running_dagu_run_shows_as_background_work(monkeypatch):
    """An idle turn whose Dagu run still goes gets the working dot: the run wakes it when it ends."""
    base = {"open": [], "unread": 0, "unread_body": None, "tool": "", "tools": 0, "subagents": 0, "running": []}
    monkeypatch.setattr(window_bar, "_pane_info", {
        "%1": {**base, "key": "a", "state": "idle", "dagu": [{"id": 1, "state": "running"}]},
        "%2": {**base, "key": "b", "state": "idle", "dagu": [{"id": 2, "state": "succeeded"}]},
        "%3": {**base, "key": "c", "state": "idle", "dagu": [{"id": 3, "state": "queued"}]}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ["%1"], "@2": ["%2"], "@3": ["%3"]})
    monkeypatch.setattr(window_bar, "_asking", {})
    assert {k: window_bar.tab_state("s", "@1")[k] for k in ("state", "background")} == {"state": "working",
                                                                                         "background": True}
    assert window_bar.tab_state("s", "@2")["state"] == "idle"          # an ended run is not work
    assert window_bar.tab_state("s", "@3")["state"] == "working"


def test_a_reported_blocker_needs_the_user_only_while_idle(monkeypatch):
    """An agent's open blocker makes its tab need you, with the blocker as the line, but not while it works on."""
    def status(state):
        return json.dumps({"sessions": [{"key": "a", "nav_pane": "%1", "state": state, "idle_for_s": 40,
                                         "notifications": {"open": []}, "blockers": ["need the staging token"]}]})
    for state, waits in (("idle", True), ("working", False)):
        monkeypatch.setattr(window_bar, "_tower_cache", (0.0, ({}, {})))
        monkeypatch.setattr(window_bar.subprocess, "run",
                            lambda *a, _s=state, **k: subprocess.CompletedProcess(a, 0, stdout=status(_s)))
        waiting, _ = window_bar.tower_panes()
        assert ("%1" in waiting) is waits
        assert window_bar.pane_info()["%1"]["blockers"] == (["need the staging token"] if waits else [])
    monkeypatch.setattr(window_bar, "_tower_cache", (0.0, ({}, {})))
    monkeypatch.setattr(window_bar.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=status("idle")))
    window_bar.tower_panes()
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ["%1"]})
    monkeypatch.setattr(window_bar, "_asking", {})
    assert window_bar.tab_state("s", "@1")["line"] == "■ need the staging token"


def test_a_failed_status_call_keeps_the_last_good_answer_for_a_while(monkeypatch):
    """A timed-out `agent-tower status` (a busy box) must not blank every tab's lines and groups."""
    good = json.dumps({"sessions": [{"key": "a", "nav_pane": "%1", "state": "working",
                                     "notifications": {"open": []}}]})
    monkeypatch.setattr(window_bar, "_tower_good", 0.0)
    monkeypatch.setattr(window_bar, "_tower_cache", (0.0, ({}, {})))
    monkeypatch.setattr(window_bar.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=good))
    assert window_bar._refresh_tower() == ({}, {"a": "%1"})

    def slow(*a, **k):
        raise subprocess.TimeoutExpired(a, 3)
    monkeypatch.setattr(window_bar.subprocess, "run", slow)
    assert window_bar._refresh_tower() == ({}, {"a": "%1"})
    assert window_bar.pane_info()["%1"]["key"] == "a"
    monkeypatch.setattr(window_bar, "_tower_good", window_bar._tower_good - window_bar.TOWER_KEEP_S - 1)
    assert window_bar._refresh_tower() == ({}, {})      # failing for longer: the tower is gone, show that
    assert window_bar.pane_info() == {}


def test_page_gives_each_browser_tab_a_view_before_ttyd_runs(monkeypatch, tmp_path):
    (tmp_path / "terminal.html").write_text("<html><head><title>t</title></head><body><script>ttyd()</script></body></html>")
    for name in ("window-bar.css", "chrome-window.css", "device-tabs.css", "window-bar.html", "chrome-window.js",
                 "device-tabs.js", "tower-control.js",
                 "tower-control.css", "web-tabs.js", "web-tabs.css", "questions-panel.js", "questions-panel.css", "drafts-panel.js", "drafts-panel.css", "speech-panel.js", "speech-panel.css", "score-panel.js", "score-panel.css", "hover-refs.js", "hover-refs.css",
                 "side-panel.js", "dagu-panel.js", "dagu-panel.css", "signin-panel.js", "signin-panel.css", "chat-peek.js", "phone-bar.js", "phone-bar.css", "icons.js", "icons.css"):
        (tmp_path / name).write_text("")
    monkeypatch.setattr(window_bar, "ROOT", tmp_path)
    html = window_bar.page().decode()
    assert html.index("tmuxView") < html.index("ttyd()")


def test_prompt_tab_opens_with_a_provisional_name_and_names_it_in_the_background(tmux, monkeypatch):
    started = []
    monkeypatch.setattr(window_bar, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.append((target, args))})())
    assert act({"action": "new", "window": "@1", "agent": "shell", "prompt": "hi"})[0] == HTTPStatus.BAD_REQUEST
    for prompt in ("   ", "x" * (window_bar.PROMPT_MAX + 1), 5):
        assert act({"action": "new", "window": "@1", "agent": "claude", "prompt": prompt})[0] == HTTPStatus.BAD_REQUEST
    status, _ = act({"action": "new", "window": "@1", "agent": "claude", "prompt": " Fix the flaky\nresume test! "})
    assert status == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-n") + 1] == "fix-the-flaky-resume"
    assert started == [(window_bar.start_with_prompt,
                        ("s", "@9", "=s:@9", "claude", "Fix the flaky\nresume test!", "fix-the-flaky-resume", None, None))]


@pytest.fixture
def prompt_run(monkeypatch, tmp_path):
    """tmux stub whose window still has the provisional name; prompt files go to tmp."""
    calls = []
    monkeypatch.setattr(window_bar, "run_tmux",
                        lambda *args: calls.append(args) or ("fix-it\n" if args[0] == "display" else ""))
    monkeypatch.setattr(window_bar, "PROMPTS_DIR", tmp_path)
    return calls


def test_start_with_prompt_renames_the_tab_and_starts_claude_from_a_file(prompt_run, monkeypatch, tmp_path):
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "flaky-resume-test")
    window_bar.start_with_prompt("s", "@9", "=s:@9", "claude", "line one\nit's 'quoted'", "fix-it")
    assert ("rename-window", "-t", "=s:@9", "--", "flaky-resume-test") in prompt_run
    typed = next(call[-1] for call in prompt_run if call[0] == "send-keys" and "-l" in call)
    assert typed.startswith("claude -n flaky-resume-test \"$(cat ")
    [path] = tmp_path.iterdir()
    assert path.read_text() == "line one\nit's 'quoted'"


def test_start_with_prompt_keeps_a_hand_given_name_and_falls_back_without_a_model(prompt_run, monkeypatch):
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: None)
    window_bar.start_with_prompt("s", "@9", "=s:@9", "claude", "do it", "fix-it")
    assert not any(call[0] == "rename-window" for call in prompt_run)
    typed = next(call[-1] for call in prompt_run if call[0] == "send-keys" and "-l" in call)
    assert typed.startswith("claude -n fix-it ")
    prompt_run.clear()
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "other")
    window_bar.start_with_prompt("s", "@9", "=s:@9", "claude", "do it", "renamed-by-hand")
    assert not any(call[0] == "rename-window" for call in prompt_run)


def test_start_with_prompt_renames_codex_once_idle(prompt_run, monkeypatch):
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "codex-task")
    renames = []
    monkeypatch.setattr(window_bar, "rename_session_when_idle", lambda pane, name, *a, **k: renames.append(name))
    window_bar.start_with_prompt("s", "@9", "=s:@9", "codex", "go", "fix-it")
    typed = next(call[-1] for call in prompt_run if call[0] == "send-keys" and "-l" in call)
    assert typed.startswith("codex \"$(cat ") and renames == ["codex-task"]


def test_suggest_name_cleans_the_reply_and_survives_failures(monkeypatch):
    replies = iter([("  Flaky Resume Test!\n", 0), ("", 0), ("x", 0), ("name", 1)])

    def run(args, **kwargs):
        out, code = next(replies)
        assert "--strict-mcp-config" in args and kwargs["stdin"] is window_bar.subprocess.DEVNULL
        return window_bar.subprocess.CompletedProcess(args, code, out, "")
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    assert window_bar.suggest_name("p") == "flaky-resume-test"
    assert [window_bar.suggest_name("p") for _ in range(3)] == [None, None, None]


BOXES_TOML = '''
[agent]
label = "Agent"
image = "my-agent:dev"
env_file = "~/agent.env"
volumes = ["agent-npm:/home/user/.npm", "~/code:/work"]

[plain]
image = "debian:12"
command = "bash"
workdir = "/srv/my app"

[Bad]
image = "x"

[novolumes]
image = "x"
volumes = "not-a-list"
'''


@pytest.fixture
def boxes(tmp_path, monkeypatch):
    path = tmp_path / "boxes.toml"
    path.write_text(BOXES_TOML)
    monkeypatch.setattr(window_bar, "BOXES_FILE", path)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_boxes_load_with_defaults_and_skip_bad_entries(boxes):
    loaded = window_bar.load_boxes()
    assert set(loaded) == {"agent", "plain"}
    agent = loaded["agent"]
    assert agent["label"] == "Agent" and agent["agent"] == "claude" and agent["workdir"] == "~"
    assert agent["env_file"] == str(boxes / "agent.env")
    assert agent["volumes"] == ["agent-npm:/home/user/.npm", f"{boxes}/code:/work"]
    assert loaded["plain"]["label"] == "plain" and loaded["plain"]["agent"] is None
    assert window_bar.load_boxes(boxes / "missing.toml") == {}
    (boxes / "broken.toml").write_text("[x\n")
    assert window_bar.load_boxes(boxes / "broken.toml") == {}


def test_box_problem_names_the_missing_piece(boxes, monkeypatch):
    agent = window_bar.load_boxes()["agent"]
    assert window_bar.box_problem(agent).startswith("env file missing")
    (boxes / "agent.env").write_text("A=1\n")
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(window_bar.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1})())
    assert window_bar.box_problem(agent) == "image not found: my-agent:dev"
    monkeypatch.setattr(window_bar.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    assert window_bar.box_problem(agent) is None


def test_box_command_is_one_quoted_docker_run(boxes, tmp_path):
    import shlex
    loaded = window_bar.load_boxes()
    line = window_bar.box_command("agent", loaded["agent"], "@9", "fix-it", tmp_path / "p.txt")
    command, _, cleanup = line.partition("; rm -f ")
    args = shlex.split(command)
    assert args[:4] == ["docker", "run", "--rm", "-it"] and args[args.index("--name") + 1].startswith("agent-9-")
    assert "agent-tower.tab=@9" in args and args[args.index("--env-file") + 1] == str(boxes / "agent.env")
    assert f"{tmp_path}/p.txt:{window_bar.BOX_PROMPT}:ro" in args
    assert args[-4:-1] == ["my-agent:dev", "bash", "-c"]
    assert args[-1] == (f"cd ~ && exec claude --dangerously-skip-permissions -n fix-it "
                        f'"$(cat {window_bar.BOX_PROMPT})"')
    assert cleanup == str(tmp_path / "p.txt")
    plain = shlex.split(window_bar.box_command("plain", loaded["plain"], "@3", "ignored"))
    assert plain[-1] == "cd '/srv/my app' && exec bash" and "--env-file" not in plain


def test_box_tab_validates_then_starts_in_the_background(tmux, boxes, monkeypatch):
    started = []
    monkeypatch.setattr(window_bar, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.append((target, args))})())
    assert act({"action": "new", "window": "@1", "agent": "box"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "new", "window": "@1", "agent": "box", "box": "nope"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "new", "window": "@1", "agent": "box", "box": "plain",
                "prompt": "do a thing please"})[0] == HTTPStatus.BAD_REQUEST
    status, _ = act({"action": "new", "window": "@1", "agent": "box", "box": "agent", "prompt": "Fix the build now"})
    assert status == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-n") + 1] == "fix-the-build-now"
    target, args = started[0]
    assert target is window_bar.start_box and args[:3] == ("s", "@9", "agent") and args[4:] == (
        None, "Fix the build now", "fix-the-build-now")


def test_start_box_names_the_tab_and_mounts_the_prompt(prompt_run, boxes, monkeypatch, tmp_path):
    monkeypatch.setattr(window_bar, "suggest_name", lambda prompt: "build-fix")
    agent = window_bar.load_boxes()["agent"]
    window_bar.start_box("s", "@9", "agent", agent, None, "fix it", "fix-it")
    assert ("rename-window", "-t", "=s:@9", "--", "build-fix") in prompt_run
    typed = next(call[-1] for call in prompt_run if call[0] == "send-keys" and "-l" in call)
    assert typed.startswith("docker run ") and "-n build-fix" in typed
    [path] = [p for p in tmp_path.iterdir() if p.name.startswith("box-")]
    assert path.read_text() == "fix it" and f"{path}:{window_bar.BOX_PROMPT}:ro" in typed


def test_sandbox_tab_shows_its_box_while_the_container_runs(monkeypatch):
    monkeypatch.setattr(window_bar, "attention", lambda: ({}, None))
    monkeypatch.setattr(window_bar, "window_models", lambda session: {})
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args:
                        "@1\t0\t1\t1\tAgent\tdocker\t\t\t\t\tagent\n@2\t1\t0\t1\tAgent\tbash\t\t\t\t\tdone box\n"
                        "@3\t2\t0\t1\t\tdocker\t\t\t\t\tother\n")
    assert [window["models"] for window in window_bar.windows("s")] == [["📦 Agent"], [], []]


@pytest.mark.parametrize("expected, sent, host, ok", [
    ("https://box.example", "https://box.example", "anything", True),
    ("https://box.example", "https://evil.example", "box.example", False),
    ("same-host", "http://localhost:8081", "localhost:8081", True),
    ("same-host", "https://tower.example", "tower.example", True),
    ("same-host", "http://evil.example", "localhost:8081", False),
    ("same-host", None, "localhost:8081", False),
    ("same-host", "http://localhost:8081", None, False),
])
def test_origin_check(expected, sent, host, ok):
    """The Docker image runs with "same-host": the published port isn't known inside the container."""
    request = object.__new__(window_bar.handler("main", expected))
    request.headers = {key: value for key, value in (("Origin", sent), ("Host", host)) if value is not None}
    assert request.origin_ok() is ok


def test_tower_tab_shows_update_label(tmp_path, monkeypatch):
    check, live = tmp_path / "release-check.json", tmp_path / "version"
    monkeypatch.setattr(window_bar, "RELEASE_CHECK", check)
    monkeypatch.setattr(window_bar, "LIVE_VERSION", live)
    assert window_bar.tower_update_label() is None
    check.write_text('{"update": true, "latest": "v0.7.0", "current": "v0.6.1"}')
    assert window_bar.tower_update_label() == "↑ v0.7.0"
    live.write_text("v0.7.0\n")
    assert window_bar.tower_update_label() is None


def test_saved_image_is_kept_private_and_old_pastes_are_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(window_bar, "PASTE_DIR", tmp_path / "pastes")
    (tmp_path / "pastes").mkdir()
    old = tmp_path / "pastes" / "paste-old.png"
    old.write_bytes(b"old")
    import os
    os.utime(old, (0, 0))
    path = window_bar.save_image(b"\x89PNG", "image/png")
    assert path.read_bytes() == b"\x89PNG" and path.suffix == ".png"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not old.exists()


def test_page_includes_the_device_tabs(monkeypatch, tmp_path):
    browser = Path(window_bar.__file__).parent
    (tmp_path / "terminal.html").write_text("<html><head><title>t</title></head><body></body></html>")
    for name in ("window-bar.css", "chrome-window.css", "device-tabs.css", "window-bar.html", "chrome-window.js",
                 "device-tabs.js", "tower-control.js",
                 "tower-control.css", "web-tabs.js", "web-tabs.css", "questions-panel.js", "questions-panel.css", "drafts-panel.js", "drafts-panel.css", "speech-panel.js", "speech-panel.css", "score-panel.js", "score-panel.css", "hover-refs.js", "hover-refs.css",
                 "side-panel.js", "dagu-panel.js", "dagu-panel.css", "signin-panel.js", "signin-panel.css", "chat-peek.js", "phone-bar.js", "phone-bar.css", "icons.js", "icons.css"):
        (tmp_path / name).write_text((browser / name).read_text())
    monkeypatch.setattr(window_bar, "ROOT", tmp_path)
    html = window_bar.page().decode()
    assert "phone-device-tab" in html and ".device-view" in html


def post(path, body, origin="https://box.example"):
    """POST through the real handler (no socket): (status, data) it sent."""
    import io
    import json
    from http.client import HTTPMessage
    request = object.__new__(window_bar.handler("main", "https://box.example"))
    raw = json.dumps(body).encode()
    request.headers = HTTPMessage()
    for key, value in (("Origin", origin), ("Content-Type", "application/json"), ("Content-Length", str(len(raw)))):
        request.headers[key] = value
    request.path, request.rfile = path, io.BytesIO(raw)
    sent = []
    request.send = lambda status, data, kind="application/json": sent.append((status, data))
    request.do_POST()
    return sent[0]


def test_device_input_needs_our_origin_and_an_online_device(monkeypatch):
    import devices
    monkeypatch.setattr(devices, "devices", lambda max_age=3.0: [{"id": "/emu:5555", "server": "", "serial": "emu:5555"}])
    monkeypatch.setattr(devices, "apply_input", lambda device, event: {"sent": event["type"]})
    assert post("/device/input?id=%2Femu%3A5555", {"type": "tap", "x": 0.5, "y": 0.5}, origin="https://evil.example")[0] \
        == HTTPStatus.FORBIDDEN
    assert post("/device/input?id=%2Fother%3A5555", {"type": "tap", "x": 0.5, "y": 0.5})[0] == HTTPStatus.NOT_FOUND
    assert post("/device/input?id=%2Femu%3A5555", {"type": "tap", "x": 0.5, "y": 0.5}) == (HTTPStatus.OK, {"sent": "tap"})


@pytest.mark.parametrize("caddyfile", ["docker/Caddyfile", "browser/Caddyfile"])
def test_caddy_routes_every_window_bar_path(caddyfile):
    """Caddy forwards only the @toolbar paths to window_bar.py; a new endpoint missing there silently goes to ttyd."""
    import re
    root = Path(__file__).resolve().parents[1]
    source = (root / "browser" / "window_bar.py").read_text()
    served = set(re.findall(r'url\.path == "(/[^"]*)"', source))
    for group in re.findall(r"url\.path in \(([^)]*)\)", source):
        served |= set(re.findall(r'"(/[^"]*)"', group))
    served |= {p + "x" for p in re.findall(r'url\.path\.startswith\("(/[^"]*)"\)', source)}
    matcher = re.search(r"@toolbar path (.+)", (root / caddyfile).read_text()).group(1).split()

    def routed(path):
        return any(path == m or (m.endswith("/*") and path.startswith(m[:-1])) for m in matcher)
    assert {"/devices", "/device/frame", "/device/input"} <= served
    assert sorted(p for p in served if not routed(p)) == []


def tab(i, index=None, **kw):
    return {"id": f"@{i}", "index": str(i if index is None else index), "active": False, "name": f"t{i}", **kw}


def test_delegated_tabs_follow_their_supervisor_in_one_colour():
    tabs = [tab(0, home=True), tab(1), tab(2), tab(3), tab(4), tab(5)]
    panes = {t["id"]: [f"%{t['id'][1:]}"] for t in tabs}
    info = {f"%{i}": {"key": f"k{i}", "delegated_by": None} for i in range(6)}
    info["%4"]["delegated_by"] = "k1"   # 4 and 5 were started from 1, 3 from 5 (nested)
    info["%5"]["delegated_by"] = "k1"
    info["%3"]["delegated_by"] = "k5"
    out = window_bar.group_tabs(tabs, panes, info)
    assert [t["id"] for t in out] == ["@0", "@1", "@4", "@5", "@3", "@2"]
    by = {t["id"]: t for t in out}
    assert by["@1"]["group"] == "@1" and by["@1"]["group_size"] == 3 and by["@1"]["group_parent"] is None
    assert {by[i]["group"] for i in ("@4", "@5", "@3")} == {"@1"} and by["@3"]["group_parent"] == "@5"
    assert [t["id"] for t in out if t["group_last"]] == ["@3"]
    assert len({by[i]["group_color"] for i in ("@1", "@4", "@5", "@3")}) == 1 and by["@1"]["group_color"] is not None
    assert by["@0"]["group"] is None and by["@2"]["group"] is None and by["@2"]["group_color"] is None


def test_groups_ignore_unknown_supervisors_and_the_home_tab_and_cut_loops():
    tabs = [tab(0, home=True), tab(1), tab(2), tab(3), tab(4)]
    panes = {t["id"]: [f"%{t['id'][1:]}"] for t in tabs}
    info = {f"%{i}": {"key": f"k{i}", "delegated_by": None} for i in range(5)}
    info["%1"]["delegated_by"] = "gone"      # supervisor closed: an ordinary tab
    info["%2"]["delegated_by"] = "k3"        # 2 <-> 3: the loop is cut, one of them leads
    info["%3"]["delegated_by"] = "k2"
    info["%4"]["delegated_by"] = "k0"        # the home tab is never a supervisor
    out = window_bar.group_tabs(tabs, panes, info)
    assert [t["id"] for t in out] == ["@0", "@1", "@2", "@3", "@4"]
    assert [t["group"] for t in out] == [None, None, "@2", "@2", None]


def test_two_groups_get_different_colours():
    tabs = [tab(i) for i in range(1, 5)]
    panes = {t["id"]: [f"%{t['id'][1:]}"] for t in tabs}
    info = {f"%{i}": {"key": f"k{i}", "delegated_by": None} for i in range(1, 5)}
    info["%3"]["delegated_by"] = "k1"
    info["%4"]["delegated_by"] = "k2"
    by = {t["id"]: t for t in window_bar.group_tabs(tabs, panes, info)}
    assert by["@1"]["group_color"] != by["@2"]["group_color"]


def test_reorder_moves_in_tmux_order_when_groups_change_the_shown_order(tmux):
    # Shown: 1, 3 (delegated from 1), 2. Dropping 2 before 1 swaps it down tmux's order: 2 past 1.
    shown = [tab(1, active=True), tab(3), tab(2)]
    window_bar.apply_window_action("s", shown, {"action": "reorder", "window": "@2", "before": "@1"})
    swaps = [c for c in tmux if c[0] == "swap-window"]
    assert swaps == [("swap-window", "-d", "-s", "=s:@2", "-t", "=s:@1", ";", "select-window", "-t", "=s:@1")]


def grouped_tabs(**options):
    """1 started 2 and 3, 3 started 4; 5 is on its own, 6 started 7."""
    tabs = [tab(i, active=i == 1, **({"ungrouped": True} if options.get(f"t{i}") else {})) for i in range(1, 8)]
    panes = {t["id"]: [f"%{t['id'][1:]}"] for t in tabs}
    info = {f"%{i}": {"key": f"k{i}", "delegated_by": up} for i, up in
            {1: None, 2: "k1", 3: "k1", 4: "k3", 5: None, 6: None, 7: "k6"}.items()}
    return window_bar.group_tabs(tabs, panes, info)


def test_a_tab_taken_out_of_its_group_stands_alone_with_the_tabs_it_started():
    by = {t["id"]: t for t in grouped_tabs(t3=True)}
    assert by["@3"]["group_parent"] is None and by["@3"]["left_group"] and by["@3"]["group"] == "@3"
    assert by["@4"]["group"] == "@3" and not by["@4"]["left_group"]
    assert by["@1"]["group_size"] == 1 and by["@2"]["group"] == "@1"


def test_dropping_a_tab_outside_its_group_takes_it_out_and_moves_it(tmux):
    act = lambda payload: window_bar.apply_window_action("s", grouped_tabs(), payload)
    mark = ("set-option", "-w", "-t", "=s:@2", "@ungrouped", "1")
    act({"action": "reorder", "window": "@2", "before": "@5", "ungroup": True})
    assert mark in tmux
    assert [c[4] + c[6] for c in tmux if c[0] == "swap-window"]
    tmux.clear()
    act({"action": "reorder", "window": "@2", "before": "@4"})   # inside the group: only the order changes
    assert mark not in tmux
    tmux.clear()
    moves = []
    real, window_bar.move_before = window_bar.move_before, lambda s, c, t, before: moves.append(before)
    try:
        act({"action": "reorder", "window": "@2", "before": "@7", "ungroup": True})   # between 6 and its tab 7
        act({"action": "reorder", "window": "@2", "before": "@6", "ungroup": True})
    finally:
        window_bar.move_before = real
    assert moves == [None, "@6"]


def test_a_picked_colour_wins_and_colours_the_whole_group():
    tabs = [tab(1, color=4), tab(2), tab(3, color=2), tab(4, color=0)]
    panes = {t["id"]: [f"%{t['id'][1:]}"] for t in tabs}
    info = {f"%{i}": {"key": f"k{i}", "delegated_by": "k1" if i == 4 else None} for i in range(1, 5)}
    by = {t["id"]: t["group_color"] for t in window_bar.group_tabs(tabs, panes, info)}
    assert by == {"@1": 4, "@4": 4, "@2": None, "@3": 2}


def test_menu_colours_a_tab_or_its_whole_group(tmux):
    act = lambda **payload: window_bar.apply_window_action("s", grouped_tabs(), {"action": "color", **payload})
    act(window="@5", color=2)
    act(window="@4", color=0)      # in 1's group
    act(window="@5", color=None)
    assert [c for c in tmux if c[0] == "set-option"] == [
        ("set-option", "-w", "-t", "=s:@5", "@tab_color", "2"),
        ("set-option", "-w", "-t", "=s:@1", "@tab_color", "0"),
        ("set-option", "-w", "-u", "-t", "=s:@5", "@tab_color")]
    tmux.clear()
    for bad in (5, -1, True, "1", "red"):
        assert act(window="@5", color=bad)[0] == HTTPStatus.BAD_REQUEST
    assert not [c for c in tmux if c[0] == "set-option"]


def test_menu_takes_a_tab_out_of_its_group_and_puts_it_back(tmux):
    tabs = grouped_tabs()
    window_bar.apply_window_action("s", tabs, {"action": "ungroup", "window": "@2"})
    window_bar.apply_window_action("s", tabs, {"action": "regroup", "window": "@2"})
    assert ("set-option", "-w", "-t", "=s:@2", "@ungrouped", "1") in tmux
    assert ("set-option", "-w", "-u", "-t", "=s:@2", "@ungrouped") in tmux
    tmux.clear()
    for payload in ({"action": "ungroup"}, {"action": "reorder", "before": None, "ungroup": True}):
        assert window_bar.apply_window_action("s", tabs, {**payload, "window": "@1"})[0] == HTTPStatus.CONFLICT
    assert not [c for c in tmux if c[0] == "set-option"]   # the supervisor's own tab can't leave


def test_tab_shows_what_runs_on_a_third_line_and_lists_it_all_on_hover(monkeypatch):
    item = {"in_tool": {"tool": "Bash", "detail": "tower-update   master", "running_s": 75},
            "background": [{"type": "shell", "description": "Redeploy to staging", "command": "for e in …"},
                           {"type": "subagent", "description": "Fix #2604", "command": None},
                           {"type": "shell", "description": None, "command": "npm run gates"}]}
    lines = window_bar.running_lines(item)
    assert lines == ["⚙ Bash: tower-update master · 1m", "⚙ Redeploy to staging", "🤖 Fix #2604", "⚙ npm run gates"]
    assert window_bar.running_lines({}) == []
    assert len(window_bar.running_lines({"background": [{"type": "shell", "description": "x" * 500}]})[0]) < 130

    monkeypatch.setattr(window_bar, "pane_info", lambda: {
        "%1": {"key": "k", "state": "working", "open": [], "unread": 0, "unread_body": None, "tool": "Read a.py",
               "tools": 2, "subagents": 1, "running": lines[:2]},
        "%2": {"key": "j", "state": "idle", "open": [], "unread": 0, "unread_body": None, "tool": "",
               "tools": 0, "subagents": 1, "running": lines[2:3]}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ("%1", "%2"), "@2": ("%9",)})
    monkeypatch.setattr(window_bar, "_asking", {})
    tab = window_bar.tab_state("s", "@1")
    assert tab["running"] == lines[:3]
    assert tab["doing"] == "⚙ Bash: tower-update master · 1m  +2"
    assert tab["line"] is None            # line 2 no longer repeats the tool: the model shows there
    assert window_bar.tab_state("s", "@2")["doing"] == ""

    monkeypatch.setattr(window_bar, "pane_info", lambda: {
        "%1": {"key": "k", "state": "working", "open": [], "unread": 0, "unread_body": None, "tool": "Read a.py",
               "running": []}})
    assert window_bar.tab_state("s", "@1")["doing"] == "⚙ Read a.py"   # between tool calls: the last one


def test_tab_shows_what_runs_on_a_third_line_and_lists_it_all_on_hover(monkeypatch):
    item = {"in_tool": {"tool": "Bash", "detail": "tower-update   master", "running_s": 75},
            "background": [{"type": "shell", "description": "Redeploy to staging", "command": "for e in …"},
                           {"type": "subagent", "description": "Fix #2604", "command": None},
                           {"type": "shell", "description": None, "command": "npm run gates"}]}
    lines = window_bar.running_lines(item)
    assert lines == ["⚙ Bash: tower-update master · 1m", "⚙ Redeploy to staging", "🤖 Fix #2604", "⚙ npm run gates"]
    assert window_bar.running_lines({}) == []
    assert len(window_bar.running_lines({"background": [{"type": "shell", "description": "x" * 500}]})[0]) < 130

    monkeypatch.setattr(window_bar, "pane_info", lambda: {
        "%1": {"key": "k", "state": "working", "open": [], "unread": 0, "unread_body": None, "tool": "Read a.py",
               "tools": 2, "subagents": 1, "running": lines[:2]},
        "%2": {"key": "j", "state": "idle", "open": [], "unread": 0, "unread_body": None, "tool": "",
               "tools": 0, "subagents": 1, "running": lines[2:3]}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ("%1", "%2"), "@2": ("%9",)})
    monkeypatch.setattr(window_bar, "_asking", {})
    tab = window_bar.tab_state("s", "@1")
    assert tab["running"] == lines[:3]
    assert tab["doing"] == "⚙ Bash: tower-update master · 1m  +2"
    assert tab["line"] is None            # line 2 no longer repeats the tool: the model shows there
    assert window_bar.tab_state("s", "@2")["doing"] == ""

    monkeypatch.setattr(window_bar, "pane_info", lambda: {
        "%1": {"key": "k", "state": "working", "open": [], "unread": 0, "unread_body": None, "tool": "Read a.py",
               "running": []}})
    assert window_bar.tab_state("s", "@1")["doing"] == "⚙ Read a.py"   # between tool calls: the last one


def test_cron_list_and_actions_go_through_agent_tower(monkeypatch):
    import json
    import subprocess
    calls = []

    def fake_run(args, **kw):
        calls.append(args[1:])
        out = {"jobs": [{"name": "hi"}], "problems": []} if args[2] == "list" else {"ok": args[3] == "hi"}
        return subprocess.CompletedProcess(args, 0, json.dumps(out), "")
    monkeypatch.setattr(window_bar.subprocess, "run", fake_run)
    assert window_bar.tower_cron() == (HTTPStatus.OK, {"jobs": [{"name": "hi"}], "problems": []})
    assert post("/cron", {"action": "run", "name": "hi"}, origin="https://evil.example")[0] == HTTPStatus.FORBIDDEN
    assert post("/cron", {"action": "rm", "name": "hi"})[0] == HTTPStatus.BAD_REQUEST   # the browser says "remove"
    assert post("/cron", {"action": "save", "name": "hi"})[0] == HTTPStatus.BAD_REQUEST  # save needs a job
    assert post("/cron", {"action": "run", "name": "hi"})[0] == HTTPStatus.OK
    assert post("/cron", {"action": "pause", "name": "nope"})[0] == HTTPStatus.BAD_REQUEST
    assert ["cron", "queue", "hi"] in calls and ["cron", "pause", "nope"] in calls


def test_tower_parts_come_from_agent_tower(monkeypatch):
    import json
    import subprocess
    seen = []

    def fake_run(args, **kw):
        seen.append(args[1:])
        return subprocess.CompletedProcess(args, 0, json.dumps([{"section": "code"}] if args[1] == "system"
                                                               else {"needs_you": []}), "")
    monkeypatch.setattr(window_bar.subprocess, "run", fake_run)
    assert window_bar.tower_info("home") == (HTTPStatus.OK, {"needs_you": []})
    assert window_bar.tower_info("system") == (HTTPStatus.OK, {"rows": [{"section": "code"}]})
    assert window_bar.tower_info("../etc")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.tower_info("bird")[0] == HTTPStatus.OK
    assert window_bar.tower_info("tokens")[0] == HTTPStatus.OK
    assert seen == [["home", "--json"], ["system", "--json", "--offline"], ["bird", "--json"], ["tokens", "--json"]]


def test_tower_control_sets_the_remote_mcp(monkeypatch):
    import json
    import subprocess
    seen = []

    def fake_run(args, **kw):
        seen.append(args[1:])
        return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True}), "")
    monkeypatch.setattr(window_bar.subprocess, "run", fake_run)
    assert window_bar.tower_info("mcp")[0] == HTTPStatus.OK
    assert window_bar.tower_mcp("mcp-mode", "read")[0] == HTTPStatus.OK
    assert window_bar.tower_mcp("mcp-rotate")[0] == HTTPStatus.OK
    assert window_bar.tower_mcp("mcp-mode", "everything")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.tower_mcp("mcp-approve", "abc")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.tower_mcp("mcp-approve", "--json x y")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.tower_mcp("mcp-public", "http://x")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.tower_mcp("mcp-shell", "x")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.tower_mcp("mcp-approve", "Ab_3-Ab_3-xyz")[0] == HTTPStatus.OK
    assert window_bar.tower_mcp("mcp-public", "https://tower-mcp.x.ts.net")[0] == HTTPStatus.OK
    assert window_bar.tower_mcp("mcp-public", "")[0] == HTTPStatus.OK
    assert seen == [["mcp-remote", "status", "--json"], ["mcp-remote", "mode", "read", "--json"],
                    ["mcp-remote", "rotate", "--json"], ["mcp-remote", "approve", "Ab_3-Ab_3-xyz", "--json"],
                    ["mcp-remote", "public", "https://tower-mcp.x.ts.net", "--json"], ["mcp-remote", "public", "", "--json"]]


def test_the_claude_desktop_bundle_is_only_for_an_mcp_address(monkeypatch):
    import subprocess
    seen = []
    monkeypatch.setattr(window_bar.subprocess, "run",
                        lambda args, **kw: seen.append(args[1:]) or subprocess.CompletedProcess(args, 0, b"PK\x03\x04", b""))
    assert window_bar.tower_mcp_bundle("https://t.example.ts.net/mcp") == (HTTPStatus.OK, b"PK\x03\x04")
    for bad in ("", "javascript:alert(1)", "https://t/mcp?x=1", "https://t/other", "https://t/mcp --url x"):
        assert window_bar.tower_mcp_bundle(bad)[0] == HTTPStatus.BAD_REQUEST
    assert seen == [["mcp-remote", "bundle", "--url", "https://t.example.ts.net/mcp"]]


def test_update_button_runs_tower_update_once(tmp_path, monkeypatch):
    monkeypatch.setattr(window_bar, "UPDATE_LOG", tmp_path / "update-button.log")
    monkeypatch.setattr(window_bar, "PLAN_FILE", tmp_path / "update-plan.json")
    monkeypatch.setattr(window_bar, "PLAN_LOG", tmp_path / "update-plan.log")
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: None)
    status, body = window_bar.start_update()
    assert status == HTTPStatus.SERVICE_UNAVAILABLE and "image" in body["error"]   # a host install has none

    script = tmp_path / "tower-update"                     # a stand-in: prints and waits a moment
    script.write_text("#!/bin/sh\necho \"[tower-update] now on $1 (abc1234)\"\nsleep 1\n")
    script.chmod(0o755)
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: str(script))
    status, body = window_bar.start_update()
    assert status == HTTPStatus.ACCEPTED and body["running"]
    assert window_bar.start_update()[0] == HTTPStatus.CONFLICT          # no second run while one goes
    for _ in range(50):
        if not window_bar.update_state()["running"]:
            break
        time.sleep(0.1)
    state = window_bar.update_state()
    assert not state["running"] and state["log"][-1] == "[tower-update] now on latest (abc1234)"


def test_jupyter_tab_runs_under_its_apps_path_and_marks_the_window_as_a_web_tab(tmux, monkeypatch, tmp_path):
    monkeypatch.setattr(window_bar, "free_port", lambda: 41234)
    monkeypatch.setattr(window_bar, "JUPYTER_THEME", tmp_path / "settings" / "themes.jupyterlab-settings")
    monkeypatch.setattr(window_bar, "JUPYTER_NOTEBOOK", tmp_path / "settings" / "tracker.jupyterlab-settings")
    registered = []
    monkeypatch.setattr(window_bar, "register_jupyter_mcp", lambda port, token: registered.append((port, token)))
    monkeypatch.setattr(window_bar, "pane_path", lambda target: str(tmp_path))
    assert act({"action": "new", "window": "@1", "agent": "jupyter", "name": "a;b"})[0] == HTTPStatus.BAD_REQUEST
    assert act({"action": "new", "window": "@1", "agent": "jupyter"})[0] == HTTPStatus.OK
    new_window = next(call for call in tmux if call[0] == "new-window")
    assert new_window[new_window.index("-n") + 1] == "Jupyter"
    web = next(call for call in tmux if call[:1] == ("set-option",) and "@web" in call)[-1]
    token = web.split("token=")[1]
    assert web == f"/apps/41234/lab?token={token}" and len(token) == 32
    assert window_bar.WEB_PATH.fullmatch(web)
    typed = next(call for call in tmux if call[:1] == ("send-keys",) and "-l" in call)[-1]
    assert typed.startswith("uv tool run --from jupyterlab --with jupyter-collaboration ")   # no pyproject.toml
    assert "jupyter-lab --no-browser" in typed
    assert '"JupyterLab Dark"' in window_bar.JUPYTER_THEME.read_text()
    assert '"windowingMode": "none"' in window_bar.JUPYTER_NOTEBOOK.read_text()
    window_bar.JUPYTER_THEME.write_text('{"theme": "JupyterLab Light"}')   # the user's own choices are kept
    window_bar.JUPYTER_NOTEBOOK.write_text('{"windowingMode": "full"}')
    window_bar.default_jupyter_settings()
    assert "Light" in window_bar.JUPYTER_THEME.read_text()
    assert '"full"' in window_bar.JUPYTER_NOTEBOOK.read_text()
    import time as _time
    for _ in range(50):
        if registered:
            break
        _time.sleep(0.01)
    assert registered == [(41234, token)]
    for flag in ("--ip=127.0.0.1", "--port=41234", "--ServerApp.base_url=/apps/41234/",
                 f"--IdentityProvider.token={token}"):
        assert flag in typed
    (tmp_path / "pyproject.toml").write_text("")
    assert window_bar.jupyter_command(str(tmp_path), 41234, "t").startswith(
        "uv run --with jupyterlab --with jupyter-collaboration --with jupyter-mcp-tools --with ipykernel jupyter lab ")


def test_jupyter_mcp_is_pointed_at_the_new_tab_but_a_foreign_jupyter_server_is_kept(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args[1:3])
        out = monkeypatch.mcp_get if args[1:3] == ["mcp", "get"] else ""
        return subprocess.CompletedProcess(args, 0 if out else 1, out, "")
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: "/bin/claude")
    monkeypatch.setattr(window_bar.subprocess, "run", run)
    monkeypatch.mcp_get = "jupyter:\n  Command: uv tool run --with httpx jupyter-mcp-server@latest"
    window_bar.register_jupyter_mcp(5000, "tok")
    assert calls == [["mcp", "get"], ["mcp", "remove"], ["mcp", "add"]]
    calls.clear()
    monkeypatch.mcp_get = "jupyter:\n  Command: my-own-server"
    window_bar.register_jupyter_mcp(5000, "tok")
    assert calls == [["mcp", "get"]]


def test_only_apps_paths_count_as_web_tabs(monkeypatch):
    rows = ("@1\t0\t1\t1\t\tbash\t/apps/8899/lab?token=ab\t\t3\t\tnb\n"
            "@2\t1\t0\t1\t\tbash\thttps://evil.example/\t\t9\t\tx\n"
            "@3\t2\t0\t1\t\tbash\t/apps/22/\t\t\t\tssh\n"
            "@4\t3\t0\t1\t\tbash\t\t\t\t\tplain\n")
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: rows if args[0] == "list-windows" else "")
    monkeypatch.setattr(window_bar, "attention", lambda: ({}, None))
    monkeypatch.setattr(window_bar, "window_models", lambda session: {})
    monkeypatch.setattr(window_bar, "chrome_tab_counts", lambda: {})
    monkeypatch.setattr(window_bar, "tower_update_label", lambda: None)
    monkeypatch.setattr(window_bar, "tab_state", lambda session, item: {"unread": False, "keys": []})
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {})
    monkeypatch.setattr(window_bar, "pane_info", lambda: {})
    tabs = {tab["id"]: tab for tab in window_bar.windows("s")}
    assert [tabs[i]["web"] for i in ("@1", "@2", "@3", "@4")] == ["/apps/8899/lab?token=ab", None, None, None]
    assert tabs["@1"]["name"] == "nb"
    assert [tabs[i]["color"] for i in ("@1", "@2", "@4")] == [3, None, None]   # 9 is not a colour


def test_only_tabs_the_scheduler_named_count_as_cron_tabs(monkeypatch):
    # ⏰ names are left out of the bar; your own tab that a job typed into (@cron) has no ⏰ and stays.
    rows = "@1\t0\t1\t1\t\tclaude\t\t\t\t\t⏰ inbox\n@2\t1\t0\t1\t\tclaude\t\t\t\t\tmy work ⏰\n"
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: rows if args[0] == "list-windows" else "")
    monkeypatch.setattr(window_bar, "attention", lambda: ({}, None))
    monkeypatch.setattr(window_bar, "window_models", lambda session: {})
    monkeypatch.setattr(window_bar, "chrome_tab_counts", lambda: {})
    monkeypatch.setattr(window_bar, "tower_update_label", lambda: None)
    monkeypatch.setattr(window_bar, "tab_state", lambda session, item: {"unread": False, "keys": []})
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {})
    monkeypatch.setattr(window_bar, "pane_info", lambda: {})
    assert [(tab["id"], tab["cron"]) for tab in window_bar.windows("s")] == [("@1", True), ("@2", False)]


def test_opencode_sessions_can_be_resumed(tmp_path, monkeypatch):
    path = tmp_path / "opencode.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE session (id, parent_id, directory, title, time_updated, time_archived)")
        db.executemany("INSERT INTO session VALUES (?,?,'/work',?,?,?)", [
            ("ses_a1", None, "Fix it", 5000, None), ("ses_b2", "ses_a1", "child", 6000, None),
            ("ses_c3", None, "archived", 7000, 1)])
    monkeypatch.setattr(resume, "OPENCODE_DB", path)
    assert [item["id"] for item in resume.opencode_sessions()] == ["ses_a1"]
    item = resume.find("opencode", "ses_a1")
    assert (resume.tab_name(item), resume.resume_command(item)) == ("Fix it", "AGENT_TOWER_OPENCODE_VIEW=web agent-tower opencode -s ses_a1")
    assert resume.SESSION_ID.fullmatch("ses_a1") and not resume.SESSION_ID.fullmatch("ses_a1; rm")


def opencode_history(tmp_path, monkeypatch):
    """A fake opencode.db with one session's replies, and opencode's model catalog."""
    path = tmp_path / "opencode.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE message (id, session_id, time_created, data)")
        reply = lambda tokens, model="big-pickle": json.dumps(
            {"role": "assistant", "providerID": "opencode", "modelID": model, "tokens": tokens})
        db.executemany("INSERT INTO message VALUES (?,?,?,?)", [
            ("m1", "ses_a1", 1, reply({"total": 23310, "input": 167, "cache": {"read": 23040, "write": 0}})),
            ("m2", "ses_a1", 2, json.dumps({"role": "user"})),
            ("m3", "ses_a1", 3, reply({"total": 29953, "input": 29635, "output": 59, "reasoning": 259,
                                       "cache": {"read": 0, "write": 0}})),
            ("m4", "ses_a1", 4, reply({"total": 0, "input": 0})),                    # aborted: no tokens yet
            ("m5", "ses_b2", 1, reply({"input": 1000, "output": 100, "cache": {"read": 900}}, "unknown-model")),
        ])
    models = tmp_path / "models.json"
    models.write_text(json.dumps({"opencode": {"models": {"big-pickle": {
        "name": "Big Pickle", "limit": {"context": 200_000}}}}}))
    monkeypatch.setattr(resume, "OPENCODE_DB", path)
    monkeypatch.setattr(resume, "OPENCODE_MODELS", models)
    monkeypatch.setattr(resume, "_models_cache", [None, {}])


def test_opencode_tabs_show_model_context_and_tokens(tmp_path, monkeypatch):
    opencode_history(tmp_path, monkeypatch)
    states = resume.opencode_states(["ses_a1", "ses_b2", "ses_none"])
    assert states["ses_a1"] == ("opencode/big-pickle", None, 15, 29953)    # opencode's own "30.0K (15%)"
    assert states["ses_b2"] == ("opencode/unknown-model", None, None, 2000)  # no known window: tokens only
    assert "ses_none" not in states
    assert resume.model_label("opencode/big-pickle") == "Big Pickle"
    assert resume.model_label("opencode/unknown-model") == "unknown-model"
    assert resume.model_label("anthropic/claude-opus-5-5") == "Claude Opus 5.5"
    tower = tmp_path / "tower.db"
    with sqlite3.connect(tower) as db:
        db.execute("CREATE TABLE agents (session_id TEXT, transcript_path TEXT, model TEXT, kind TEXT)")
        db.execute("INSERT INTO agents VALUES ('ses_a1', NULL, 'opencode/big-pickle', 'session')")
    monkeypatch.setattr(resume, "TOWER_DB", tower)
    assert resume.session_states(["ses_a1"]) == {
        "ses_a1": {"model": "opencode/big-pickle", "title": None, "context": 15, "tokens": 29953}}


def test_renaming_an_opencode_tab_leaves_the_name_for_its_plugin(monkeypatch):
    calls = []
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: calls.append(args) or
                        ("%1\tclaude\n%2\topencode\n" if args[0] == "list-panes" else ""))
    started = []
    monkeypatch.setattr(window_bar, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.append(args[0])})())
    window_bar.rename_sessions_in_window("s", "@1", "new name")
    assert started == ["%1"]
    assert ("set-option", "-p", "-t", "%2", "@opencode_title", "new name") in calls


def test_a_running_bash_command_or_background_shell_marks_the_tab(monkeypatch):
    runs = window_bar.runs_shell
    assert runs({"in_tool": {"tool": "Bash"}}) and runs({"background": [{"type": "subagent"}, {"type": "shell"}]})
    assert not runs({}) and not runs({"in_tool": {"tool": "Read"}, "background": [{"type": "subagent"}]})
    assert runs({"background": [{"type": "subagent"}], "children": [{"in_tool": None}, {"in_tool": {"tool": "Bash"}}]})
    assert not runs({"children": [{"in_tool": {"tool": "Read"}, "background": [], "children": []}]})
    base = {"state": "working", "open": [], "unread": 0, "unread_body": None, "tool": ""}
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ["%1", "%2"], "@2": ["%1"]})
    monkeypatch.setattr(window_bar, "pane_info", lambda: {
        "%1": base | {"key": "a", "shell": False}, "%2": base | {"key": "b", "shell": True}})
    assert window_bar.tab_state("s", "@1")["shell"] is True
    assert window_bar.tab_state("s", "@2")["shell"] is False


def test_close_with_learnings_needs_the_skill_and_a_claude_pane(tmux, monkeypatch, tmp_path):
    monkeypatch.setattr(window_bar, "Thread", lambda target, args=(), **kw: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(window_bar, "LEARNINGS_SKILL", tmp_path / "missing.md")
    assert act({"action": "close-learnings", "window": "@2"})[0] == HTTPStatus.CONFLICT
    skill = tmp_path / "SKILL.md"
    skill.write_text("x")
    monkeypatch.setattr(window_bar, "LEARNINGS_SKILL", skill)
    monkeypatch.setattr(window_bar, "claude_pane", lambda session, window: None)
    assert act({"action": "close-learnings", "window": "@2"})[0] == HTTPStatus.CONFLICT
    monkeypatch.setattr(window_bar, "claude_pane", lambda session, window: "%5")
    assert window_bar.apply_window_action("s", [WINDOWS[1]], {"action": "close-learnings", "window": "@2"})[0] \
        == HTTPStatus.CONFLICT   # the last tab stays
    assert act({"action": "close-learnings", "window": "@2"})[0] == HTTPStatus.OK
    assert ("set-option", "-w", "-t", "=s:@2", "@close_after_learnings", "1") in tmux
    assert act({"action": "keep-open", "window": "@2"})[0] == HTTPStatus.OK
    assert ("set-option", "-w", "-u", "-t", "=s:@2", "@close_after_learnings") in tmux


def _learn_run(monkeypatch, screens, questions, marked=lambda: True):
    """Drive learn_then_close with a scripted idle/questions sequence; returns the closed tabs."""
    monkeypatch.setattr(window_bar, "type_when_idle", lambda pane, command, wanted, timeout: command == "/learnings")
    steps = iter(screens)
    monkeypatch.setattr(window_bar, "agent_is_idle", lambda pane: next(steps, True))
    asks = iter(questions)
    monkeypatch.setattr(window_bar, "tab_state", lambda session, window: {"questions": next(asks, None)})
    monkeypatch.setattr(window_bar, "tower_panes", lambda: ({}, {}))
    monkeypatch.setattr(window_bar, "run_tmux", lambda *a: "1\n" if marked() else "\n")
    monkeypatch.setattr(window_bar, "LEARN_SETTLE", 0)
    monkeypatch.setattr(window_bar.time, "sleep", lambda s: None)
    closed = []
    monkeypatch.setattr(window_bar, "close_tab", lambda session, window: closed.append(window))
    window_bar.learn_then_close("s", "@2", "%5", timeout=5)
    return closed


def test_learn_then_close_waits_for_the_turn_and_open_questions(monkeypatch):
    # busy, busy, then idle with questions open twice, then idle and answered: closes
    closed = _learn_run(monkeypatch, [False, False, True, True, True, True], [{"count": 2}, {"count": 2}, None, None])
    assert closed == ["@2"]


def test_learn_then_close_stops_when_keep_open_unsets_the_mark(monkeypatch):
    assert _learn_run(monkeypatch, [False, True, True], [None, None], marked=lambda: False) == []


@pytest.fixture
def voice_pane(monkeypatch):
    """A tab whose active pane runs `command` and shows `screen`; tmux commands are recorded."""
    state = dict(command="claude", screen="❯ \n")
    calls = []

    def fake(*args):
        calls.append(args)
        if args[0] == "display":
            return f"%5\t{state['command']}\n"
        if args[0] == "capture-pane":
            return state["screen"]
        return ""
    monkeypatch.setattr(window_bar, "run_tmux", fake)
    monkeypatch.setattr(window_bar, "windows", lambda session: WINDOWS)
    monkeypatch.setattr(window_bar, "agent_behind", lambda pane, command: command)
    monkeypatch.setattr(window_bar.time, "sleep", lambda seconds: None)
    state["calls"] = calls
    return state


def keys(calls):
    return [args[3:] for args in calls if args[0] == "send-keys"]


def say(payload):
    return act({"action": "voice", "window": "@2", **payload})


def test_voice_send_types_one_line_into_the_agent_then_enter(voice_pane):
    assert say({"voice": "send", "text": " run the\ntests\x1b[2J "})[0] == HTTPStatus.OK
    assert keys(voice_pane["calls"]) == [("-l", "run the tests [2J"), ("Enter",)]


@pytest.mark.parametrize("payload", [{"voice": "send", "text": "   "}, {"voice": "send"}, {"voice": "dance"},
                                     {"voice": "send", "text": "x" * 4001}])
def test_voice_rejects_empty_long_or_unknown(voice_pane, payload):
    assert say(payload)[0] == HTTPStatus.CONFLICT
    assert keys(voice_pane["calls"]) == []


def test_voice_never_types_into_a_shell(voice_pane):
    voice_pane["command"] = "bash"
    status, body = say({"voice": "send", "text": "rm -rf build"})
    assert status == HTTPStatus.CONFLICT and "bash" in body["error"]
    assert keys(voice_pane["calls"]) == []


def test_voice_text_waits_while_a_permission_question_is_open(voice_pane):
    voice_pane["screen"] = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n"
    assert say({"voice": "send", "text": "hello"})[0] == HTTPStatus.CONFLICT
    assert say({"voice": "allow"})[0] == HTTPStatus.OK
    assert say({"voice": "deny"})[0] == HTTPStatus.OK
    assert keys(voice_pane["calls"]) == [("Enter",), ("Escape",)]


def test_voice_yes_needs_an_open_question_with_yes_selected(voice_pane):
    assert say({"voice": "allow"})[0] == HTTPStatus.CONFLICT
    voice_pane["screen"] = "Do you want to proceed?\n  1. Yes\n❯ 2. No\n"
    assert say({"voice": "allow"})[0] == HTTPStatus.CONFLICT
    voice_pane["command"] = "codex"
    assert say({"voice": "deny"})[0] == HTTPStatus.CONFLICT
    assert keys(voice_pane["calls"]) == []


def test_voice_stop_presses_escape_only_mid_turn(voice_pane):
    assert say({"voice": "interrupt"})[0] == HTTPStatus.CONFLICT
    voice_pane["screen"] = "✻ Thinking… (esc to interrupt)\n"
    assert say({"voice": "interrupt"})[0] == HTTPStatus.OK
    assert keys(voice_pane["calls"]) == [("Escape",)]


def options(calls):
    return [args[1:] for args in calls if args[0] == "set-option"]


def test_voice_to_an_opencode_page_goes_through_its_plugin(voice_pane, monkeypatch):
    voice_pane["command"] = "opencode"
    pending = {"value": ""}
    fake = window_bar.run_tmux

    def tmux(*args):
        if args[0] == "show-options":
            return "1\n" if args[-1] == window_bar.OPENCODE_TAKES else pending["value"]
        return fake(*args)
    monkeypatch.setattr(window_bar, "run_tmux", tmux)
    assert say({"voice": "send", "text": "run the tests, über"})[0] == HTTPStatus.OK
    assert keys(voice_pane["calls"]) == []
    (args,) = options(voice_pane["calls"])
    assert args[:4] == ("-p", "-t", "%5", window_bar.OPENCODE_MESSAGE)
    sent = json.loads(args[4])
    assert sent["text"] == "run the tests, über" and sent["id"] and args[4].isascii()
    pending["value"] = args[4]   # the plugin hasn't taken it yet
    status, body = say({"voice": "send", "text": "again"})
    assert status == HTTPStatus.CONFLICT and "waiting" in body["error"]
    assert len(options(voice_pane["calls"])) == 1


def test_voice_to_an_older_opencode_types_into_it(voice_pane):
    voice_pane["command"] = "opencode"   # no @opencode_takes_messages: a plugin older than hand-offs
    assert say({"voice": "send", "text": "hello"})[0] == HTTPStatus.OK
    assert keys(voice_pane["calls"]) == [("-l", "hello"), ("Enter",)]


def test_voice_stop_presses_escape_twice_in_opencode(voice_pane):
    voice_pane["command"] = "opencode"
    voice_pane["screen"] = "  ┃  Build · Claude\n   ⬝⬝⬝⬝ esc interrupt      75.6K (17%)\n"
    assert say({"voice": "interrupt"})[0] == HTTPStatus.OK
    assert keys(voice_pane["calls"]) == [("Escape",), ("Escape",)]


def bottom(voice_pane, in_mode):
    voice_pane["calls"].clear()
    real = window_bar.run_tmux

    def with_mode(*args):
        if args[0] == "display":
            return f"%5\t{voice_pane['command']}\t{in_mode}\n"
        return real(*args)
    window_bar.run_tmux = with_mode
    try:
        return act({"action": "bottom", "window": "@2"})[0], keys(voice_pane["calls"])
    finally:
        window_bar.run_tmux = real


def test_to_bottom_leaves_scrollback_or_presses_ctrl_end_in_claude(voice_pane):
    assert bottom(voice_pane, "1") == (HTTPStatus.OK, [("-X", "cancel")])
    assert bottom(voice_pane, "0") == (HTTPStatus.OK, [("C-End",)])
    voice_pane["command"] = "bash"
    assert bottom(voice_pane, "1") == (HTTPStatus.OK, [("-X", "cancel")])
    assert bottom(voice_pane, "0") == (HTTPStatus.CONFLICT, [])   # nothing typed into a shell


def test_update_button_runs_releases_only(monkeypatch, tmp_path):
    """Tower control's Update button: latest or a release tag, never a branch (that pins the tower to it)."""
    monkeypatch.setattr(window_bar, "UPDATE_LOG", tmp_path / "update-button.log")
    monkeypatch.setattr(window_bar, "PLAN_FILE", tmp_path / "update-plan.json")
    monkeypatch.setattr(window_bar, "PLAN_LOG", tmp_path / "update-plan.log")
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: "/usr/bin/" + name)
    spawned = []
    monkeypatch.setattr(window_bar, "_spawn", lambda args, log: spawned.append(args))
    assert window_bar.start_update("master")[0] == HTTPStatus.BAD_REQUEST
    assert window_bar.start_update("v0.7.90; rm -rf ~")[0] == HTTPStatus.BAD_REQUEST
    status, state = window_bar.start_update("latest")
    assert status == HTTPStatus.ACCEPTED and ["tower-update", "latest"] in spawned
    # No plan yet: one is made in the background, and the page shows "Checking…".
    assert ["tower-update", "--plan"] in spawned and state["checking"] and state["plan"] is None


def test_update_plan_is_reused_until_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(window_bar, "UPDATE_LOG", tmp_path / "update-button.log")
    monkeypatch.setattr(window_bar, "PLAN_FILE", tmp_path / "update-plan.json")
    monkeypatch.setattr(window_bar, "PLAN_LOG", tmp_path / "update-plan.log")
    monkeypatch.setattr(window_bar.shutil, "which", lambda name: "/usr/bin/" + name)
    spawned = []
    monkeypatch.setattr(window_bar, "_spawn", lambda args, log: spawned.append(args))
    (tmp_path / "update-plan.json").write_text(json.dumps({"checked_at": time.time(), "code": {"newest": "v1.0.0"}}))
    state = window_bar.update_state()
    assert state["plan"]["code"]["newest"] == "v1.0.0" and not state["checking"] and spawned == []
    window_bar.update_state(refresh=True)
    assert spawned == [["tower-update", "--plan"]]


def test_peek_keeps_what_is_above_an_agents_input_box(monkeypatch):
    """The session grid's cards show a tab's last lines, without Claude's input box and status lines."""
    agent = "\n".join(["older", "  Should I build the fix as the next PR?", "✻ Churned for 15s", "",
                       "──────────────────────── collections ─", "❯ ", "────────────────────────────────────",
                       "  Opus 5.5 · ctx 31%", "  ⏵⏵ auto mode on"]) + "\n"
    shell = "$ ls\nREADME.md  src\n$ \n\n\n"

    def fake(*args):
        if args[0] == "list-windows":
            return "@1\n@2\nnot-an-id\n"
        return agent if args[-1] == "@1" else shell
    monkeypatch.setattr(window_bar, "run_tmux", fake)
    peeks = window_bar.peek("main")
    assert peeks["@1"] == ["older", "  Should I build the fix as the next PR?", "✻ Churned for 15s"]
    assert peeks["@2"] == ["$ ls", "README.md  src", "$"]
    assert set(peeks) == {"@1", "@2"}


def test_peek_keeps_the_last_lines_only(monkeypatch):
    lines = [f"line {n}" for n in range(30)]
    monkeypatch.setattr(window_bar, "run_tmux", lambda *a: "@1\n" if a[0] == "list-windows" else "\n".join(lines))
    assert window_bar.peek("main")["@1"] == lines[-window_bar.PEEK_LINES:]


def test_load_history_samples_every_20_s_for_an_hour(monkeypatch):
    monkeypatch.setattr(window_bar, "load_history", [])
    sample = {"cpu": 10, "mem": 20, "disk": 30}
    for t in range(0, 4000, 5):
        window_bar.remember_load(sample, now=1000 + t)
    samples = window_bar.load_history
    assert all(b["t"] - a["t"] >= window_bar.LOAD_EVERY_S for a, b in zip(samples, samples[1:]))
    assert samples[-1]["t"] - samples[0]["t"] <= window_bar.LOAD_KEEP_S
    assert samples[-1] == {"t": 1000 + 3980, "cpu": 10, "mem": 20, "disk": 30}


def test_quick_select_switches_without_the_tab_list(monkeypatch):
    calls = []
    def fake(*args):
        calls.append(args)
        if args[-1] == "=s:@404":
            raise window_bar.subprocess.CalledProcessError(1, "tmux")
        return ""
    monkeypatch.setattr(window_bar, "run_tmux", fake)
    monkeypatch.setattr(window_bar, "windows", lambda *a, **k: pytest.fail("quick select must not rebuild the tab list"))
    assert window_bar.quick_select("s", "@2") == (HTTPStatus.OK, {"selected": "@2"})
    assert ("select-window", "-t", "=s:@2") in calls
    assert window_bar.quick_select("s", "@404")[0] == HTTPStatus.NOT_FOUND
    for bad in (None, "2", "@2;kill-server", "=s:@2"):
        assert window_bar.quick_select("s", bad)[0] == HTTPStatus.BAD_REQUEST


def test_an_idle_tab_says_what_it_did_last_and_how_long_ago(monkeypatch):
    base = {"open": [], "unread": 0, "unread_body": None, "tools": 0, "subagents": 0, "running": []}
    monkeypatch.setattr(window_bar, "_pane_info", {
        "%1": {**base, "key": "a", "state": "idle", "tool": "Edit window_bar.py", "idle_for_s": 250},
        "%2": {**base, "key": "b", "state": "working", "tool": "Bash pytest", "idle_for_s": 0},
        "%3": {**base, "key": "c", "state": "idle", "tool": "", "idle_for_s": 9}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda s: {"@1": ["%1"], "@2": ["%2"], "@3": ["%3"]})
    monkeypatch.setattr(window_bar, "_asking", {})
    assert window_bar.tab_state("s", "@1")["last"] == "✓ 4m · Edit window_bar.py"
    assert window_bar.tab_state("s", "@2")["last"] == ""          # working: the doing line says what runs
    assert window_bar.tab_state("s", "@3")["last"] == ""          # nothing done yet
    assert [window_bar.short_age(s) for s in (None, 30, 60, 7200, 200000)] == ["now", "now", "1m", "2h", "2d"]


def test_a_page_beside_its_terminal_is_marked_in_the_web_column():
    assert window_bar.web_page("/apps/41234/?token=ab beside") == {"web": "/apps/41234/?token=ab", "web_beside": True}
    assert window_bar.web_page("/apps/41234/lab") == {"web": "/apps/41234/lab", "web_beside": False}
    assert window_bar.web_page(" beside") == window_bar.web_page("//evil") == {"web": None, "web_beside": False}


def test_a_new_opencode_tab_takes_the_one_kept_ready(tmux, monkeypatch):
    asked = []
    monkeypatch.setattr(window_bar, "take_opencode", lambda *a, **k: asked.append((a, k)) or "@9")
    kept = []
    monkeypatch.setattr(window_bar, "keep_opencode", lambda *a: kept.append(1))
    assert act({"action": "new", "window": "@1", "agent": "opencode", "name": "Pay", "show": "web"})[0] == HTTPStatus.OK
    assert asked[0][0][2:] == ("Pay", "Pay") and asked[0][1] == {"model": None, "view": "web"} and kept == [1]
    assert not [call for call in tmux if "-l" in call or call[0] == "new-window"]   # nothing typed, nothing started
    assert act({"action": "new", "window": "@1", "agent": "opencode", "prompt": "Fix it"})[0] == HTTPStatus.OK
    assert asked[1][1]["prompt"] == "Fix it"


def test_only_a_window_id_counts_as_taken(monkeypatch):
    take = REAL_TAKE
    monkeypatch.setattr(window_bar, "pane_path", lambda address: "/w")
    for code, out, found in ((0, "@12\n", "@12"), (1, "", None), (0, "usage: agent-tower", None)):
        monkeypatch.setattr(window_bar.subprocess, "run",
                            lambda *a, **k: window_bar.subprocess.CompletedProcess(a, code, out, ""))
        assert take("main", "=main:@1", "x") == found


def test_opencode2_sessions_models_and_context(tmp_path, monkeypatch):
    monkeypatch.setattr(resume, "OPENCODE_DB", tmp_path / "opencode.db")
    with sqlite3.connect(tmp_path / "opencode.db") as old:
        old.execute("CREATE TABLE session (id, directory, title, time_updated, parent_id, time_archived)")
        old.executemany("INSERT INTO session VALUES (?, '/w', ?, 1000, NULL, NULL)", [("ses_a", "Old name"), ("ses_b", "Only in 1.x")])
    two = tmp_path / "opencode2"
    (two / "config").mkdir(parents=True)
    (two / "config/opencode.jsonc").write_text('{"model": "claude-agent/opus"}')
    (two / "models.json").write_text(json.dumps({"claude-agent": {"models": {
        "opus": {"name": "Claude Opus 5.5", "limit": {"context": 1000}}, "sonnet": {"name": "Claude Sonnet 5.5"}}}}))
    with sqlite3.connect(two / "opencode.db") as new:
        new.execute("CREATE TABLE session_v2 (id, directory, title, time_updated, parent_id, time_archived, model)")
        new.executemany("INSERT INTO session_v2 VALUES (?, '/w', ?, 2000, NULL, NULL, NULL)", [("ses_a", "New name"), ("ses_c", "Fresh")])
        new.execute("CREATE TABLE session_message (session_id, type, seq, data)")
        used = {"model": {"providerID": "claude-agent", "id": "opus"}, "tokens": {"input": 2, "output": 8, "cache": {"read": 90, "write": 0}}}
        new.executemany("INSERT INTO session_message VALUES ('ses_a', 'assistant', ?, ?)",
                        [(1, json.dumps(used)), (2, json.dumps({**used, "tokens": {"input": 0}}))])   # the latest still runs
    assert {s["id"]: s["title"] for s in resume.opencode_sessions()} == {
        "ses_a": "New name", "ses_b": "Only in 1.x", "ses_c": "Fresh"}
    assert resume.opencode2_states(["ses_a", "ses_c", "ses_b"]) == {
        "ses_a": ("claude-agent/opus", None, 10, 100), "ses_c": ("claude-agent/opus", None, None, None)}
    assert resume.model_label("claude-agent/opus") == "Claude Opus 5.5"
    assert window_bar.opencode_models() == ("claude-agent/opus", ["claude-agent/opus", "claude-agent/sonnet"])


def test_claude_working_for_opencode_is_not_a_session_to_resume(tmp_path):
    path = tmp_path / "x.jsonl"
    entry = {"type": "user", "cwd": "/w", "message": {"content": "hello"}}
    path.write_text(json.dumps(entry) + "\n")
    assert resume._read_claude(path)["first_prompt"] == "hello"
    path.write_text(json.dumps({**entry, "entrypoint": "opencode"}) + "\n")
    assert resume._read_claude(path) is None
