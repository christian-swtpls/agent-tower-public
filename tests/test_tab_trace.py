import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import window_bar  # noqa: E402


def test_tmux_commands_that_move_a_tab_are_traced_with_their_caller(tmp_path, monkeypatch):
    monkeypatch.setattr(window_bar, "TAB_TRACE", tmp_path / "tab-trace.log")
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: "")

    def quick_select_like():
        window_bar.run_tmux("select-window", "-t", "=main:@3")

    quick_select_like()
    window_bar.run_tmux("new-window", "-d", "-n", "quiet")     # -d: the active tab stays
    window_bar.run_tmux("list-windows", "-t", "=main")          # reads only
    window_bar.run_tmux("new-window", "-a", "-n", "loud")
    lines = (tmp_path / "tab-trace.log").read_text().splitlines()
    assert [line.split(" ", 1)[1] for line in lines] == [
        "server quick_select_like select-window -t =main:@3",
        "server test_tmux_commands_that_move_a_tab_are_traced_with_their_caller new-window -a -n loud",
    ]


def test_page_trace_lines_go_to_the_trace_not_the_client_log(tmp_path, monkeypatch):
    monkeypatch.setattr(window_bar, "TAB_TRACE", tmp_path / "tab-trace.log")
    window_bar.tab_trace("page abc active @1(a)->@2(b) cause=poll\npage abc visible")
    text = (tmp_path / "tab-trace.log").read_text()
    assert "cause=poll" in text and text.count("\n") == 2


TABS = [dict(id="@1", active=True), dict(id="@2", active=False)]


def fake_tmux(monkeypatch, tmp_path, names, options):
    monkeypatch.setattr(window_bar, "TAB_TRACE", tmp_path / "tab-trace.log")
    monkeypatch.setattr(window_bar, "sessions", lambda: names)
    calls = []

    def run(*args):
        calls.append(args)
        if args[:2] == ("show-options", "-gqv"):
            return options.get(args[2], "") + "\n"
        if args[0] == "set-option":
            options[args[2]] = args[3]
        return ""
    monkeypatch.setattr(window_bar, "run_tmux", run)
    return calls


def test_a_page_uses_its_view_when_it_exists_even_before_it_knows_it(tmp_path, monkeypatch):
    fake_tmux(monkeypatch, tmp_path, ["main", "main__abc"], {})
    assert window_bar.resolve_view(None, "abc", "main") == ("main__abc", None)
    assert window_bar.resolve_view("main", "abc", "main") == ("main__abc", None)
    assert window_bar.resolve_view("main", None, "main") == ("main", None)
    assert window_bar.resolve_view("main", "Bad;id", "main") == ("main", None)


def test_a_missing_view_shows_its_remembered_tab_not_the_base_sessions(tmp_path, monkeypatch):
    fake_tmux(monkeypatch, tmp_path, ["main"], {"@view_tab_abc": "@2"})
    assert window_bar.resolve_view("main__abc", "abc", "main") == ("main", "abc")
    assert [w["id"] for w in window_bar.with_view_tab(TABS, "abc") if w["active"]] == ["@2"]
    fake_tmux(monkeypatch, tmp_path, ["main"], {"@view_tab_abc": "@9"})   # that tab was closed since
    assert window_bar.with_view_tab(TABS, "abc") == TABS


def test_a_switch_while_the_view_is_missing_is_remembered_and_moves_nothing(tmp_path, monkeypatch):
    options = {}
    calls = fake_tmux(monkeypatch, tmp_path, ["main"], options)
    status, result = window_bar.select_for_missing_view("abc", "@2", TABS)
    assert status == 200 and options == {"@view_tab_abc": "@2"}
    assert [w["id"] for w in result if w["active"]] == ["@2"]
    assert not any(call[0] == "select-window" for call in calls)
    assert window_bar.select_for_missing_view("abc", "@9", TABS)[0] == 404


def test_a_quick_switch_while_the_view_is_missing_needs_only_the_window_ids(tmp_path, monkeypatch):
    """The quick path must not build the tab list (it runs `agent-tower status`, seconds on a busy box)."""
    options = {}
    fake_tmux(monkeypatch, tmp_path, ["main"], options)
    status, result = window_bar.select_for_missing_view("abc", "@2", ["@1", "@2"])
    assert (status, result, options) == (200, {"selected": "@2"}, {"@view_tab_abc": "@2"})
    assert window_bar.select_for_missing_view("abc", "@9", ["@1", "@2"])[0] == 404


def test_window_ids_reads_one_tmux_list(monkeypatch):
    monkeypatch.setattr(window_bar, "run_tmux", lambda *args: "@1\n@22\n\n" if args[0] == "list-windows" else "")
    assert window_bar.window_ids("main") == ["@1", "@22"]


def test_tab_states_answer_from_the_old_status_while_a_new_one_is_asked_for(monkeypatch):
    """Once there is an answer, a slow `agent-tower status` no longer holds up the tab list."""
    import threading
    release, asked = threading.Event(), []

    def slow_refresh():
        asked.append(1)
        release.wait(5)
        window_bar._tower_cache = (window_bar.time.monotonic(), ({"%1": 9}, {}))
        return window_bar._tower_cache[1]
    monkeypatch.setattr(window_bar, "_refresh_tower", slow_refresh)
    monkeypatch.setattr(window_bar, "_tower_cache", (window_bar.time.monotonic() - 60, ({"%1": 1}, {})))
    monkeypatch.setattr(window_bar, "_tower_refreshing", False)
    assert window_bar.tower_panes() == ({"%1": 1}, {})   # at once, the old answer
    assert window_bar.tower_panes() == ({"%1": 1}, {})   # still old; no second refresh started
    release.set()
    for _ in range(100):
        if not window_bar._tower_refreshing:
            break
        window_bar.time.sleep(0.01)
    assert asked == [1] and window_bar.tower_panes() == ({"%1": 9}, {})
