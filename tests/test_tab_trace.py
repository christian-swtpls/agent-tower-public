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
