"""The session score (browser/score_state.py, GET /score): totals, the 24 h series, groups, low marks, broken files."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import score_state  # noqa: E402
import window_bar  # noqa: E402

NOW = 1_800_000_000
H = 3600


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(score_state, "_cache", {})
    config = tmp_path / "config.toml"
    config.write_text('[score]\nrepos = { app = "acme/acme-app", backend = "acme/acme-api" }\n')
    monkeypatch.setattr(score_state, "CONFIG", config)
    folder = tmp_path / "tower-score"
    folder.mkdir()
    return folder


def write(folder, key, state):
    (folder / f"{key}.json").write_text(state if isinstance(state, str) else json.dumps(state))


STATE = {
    "ref": "app#2412", "beat": True, "idle_steps": 2, "tab": "score tab",
    "cards": {
        "app#2412": {"score": 40, "col": "Building", "next": "proof", "hint": "post proof"},
        "backend#3013": {"score": 100, "col": "Ready for staging", "next": None},
        "backend#9": {"score": 75, "col": "On staging", "next": "stop"},
        "app#5": {"score": -20, "col": "Waiting", "waiting": "parked work"},
        "app#6": {"score": None, "col": "", "next": None},
        "app#7": {"score": 10, "col": "Review on test", "waiting": "the owner's OK"},
        "app#8": {"score": 30, "col": "Building", "dropped": True},
    },
    "trajectory": [[NOW - 30 * H, "app#2412", 10], [NOW - 30 * H, "backend#3013", 60],
                   [NOW - 5 * H, "app#2412", 25], [NOW - 3 * H, "backend#3013", 100], [NOW - 3 * H, "app#2412", 40]],
}


def test_total_is_the_cards_minus_idle_and_a_missing_beat():
    assert score_state.total(STATE) == 40 + 100 + 75 - 20 + 0 + 10 + 30 - 2
    assert score_state.total({**STATE, "beat": False}) == 233 - 10
    assert score_state.total({**STATE, "beat": False, "ref": None}) == 233   # no current card: nothing to beat
    assert score_state.total({"cards": {}, "ref": "app#1"}) == -10


def test_series_starts_at_the_window_start_and_follows_each_change():
    state = {"beat": True, "ref": "app#1", "idle_steps": 1, "cards": {"app#2412": {"score": 40}, "backend#3013": {"score": 100}},
             "trajectory": STATE["trajectory"]}
    line = score_state.series(state, NOW)
    # before the window: app#2412 10 + backend#3013 60 = 70, minus the idle step of now
    assert line == [[NOW - 24 * H, 69], [NOW - 5 * H, 84], [NOW - 3 * H, 139]]   # two cards changing in the same second make one point


def test_series_has_one_point_per_timestamp_group_change():
    state = {"beat": True, "cards": {"a#1": {}, "a#2": {}}, "trajectory": [[NOW - 2 * H, "a#1", 10], [NOW - 1 * H, "a#1", 10], [NOW - H // 2, "a#2", 5]]}
    line = score_state.series(state, NOW)
    assert line == [[NOW - 24 * H, 0], [NOW - 2 * H, 10], [NOW - H // 2, 15]]   # an unchanged total adds no point


def test_series_ends_at_the_total_and_delta_is_total_minus_window_start(state_dir):
    write(state_dir, "s1", STATE)
    out = score_state.answer("s1", NOW)
    assert out["total"] == 233 - 0 - 0 and out["series"][0][1] == out["total"] - out["delta24h"]
    assert out["beat"] is True and out["idle"] == 2 and out["tab"] == "score tab"
    assert out["last"] == {"at": NOW - 3 * H, "name": "acme-app #2412", "score": 40}


def test_groups_and_low_marks(state_dir):
    write(state_dir, "s1", STATE)
    groups = {g["title"]: {c["ref"]: c for c in g["cards"]} for g in score_state.answer("s1", NOW)["groups"]}
    assert set(groups) == {"Working", "At its stop", "Waiting"}
    assert set(groups["Working"]) == {"app#2412", "app#6"}
    assert set(groups["At its stop"]) == {"backend#3013", "backend#9"}
    assert set(groups["Waiting"]) == {"app#5", "app#7", "app#8"}   # a waiting lane, a waiting reason, dropped
    assert groups["Working"]["app#2412"]["low"] is False
    assert groups["Working"]["app#6"]["low"] is False            # not scored yet is not low
    assert groups["At its stop"]["backend#3013"]["low"] is False  # 100 is done
    assert groups["At its stop"]["backend#9"]["low"] is True      # at its stop below 100
    assert groups["Waiting"]["app#5"]["low"] is True              # negative
    assert groups["Waiting"]["app#7"]["low"] is False
    assert groups["Working"]["app#2412"]["history"] == [[NOW - 30 * H, 10], [NOW - 5 * H, 25], [NOW - 3 * H, 40]]


def test_empty_groups_are_left_out(state_dir):
    write(state_dir, "s1", {"cards": {"app#1": {"score": 5, "col": "Building"}}, "beat": True})
    assert [g["title"] for g in score_state.answer("s1", NOW)["groups"]] == ["Working"]


def test_card_names_and_links():
    assert score_state.card_ref("app#2412") == ("acme-app #2412", "https://github.com/acme/acme-app/issues/2412")
    assert score_state.card_ref("backend#3013") == ("acme-api #3013", "https://github.com/acme/acme-api/issues/3013")
    assert score_state.card_ref("other") == ("other", None)
    assert score_state.card_ref("web#4") == ("web#4", None)   # no repo configured for it


def test_the_score_dir_and_repos_come_from_the_config(tmp_path, monkeypatch):
    monkeypatch.setattr(score_state, "_cache", {})
    score_state.CONFIG.write_text('[score]\ndir = "~/scores"\nrepos = { a-b = "x/y", bad = "no slash" }\n')
    monkeypatch.setenv("HOME", str(tmp_path / "h"))
    assert score_state.state_dir() == tmp_path / "h" / "scores"
    assert score_state.card_ref("a-b-pr#3") == ("y PR #3", "https://github.com/x/y/pull/3")
    assert score_state.card_ref("bad#1") == ("bad#1", None)
    score_state.CONFIG.write_text("not toml [")
    monkeypatch.setattr(score_state, "_cache", {})
    assert score_state.card_ref("a-b#3") == ("a-b#3", None) and score_state.state_dir() == tmp_path / "tower-score"


@pytest.mark.parametrize("content", ["not json", "[]", '{"ref": "app#1"}', '{"cards": []}', '{"cards": {}, "skip": true}'])
def test_unusable_files_give_nothing(state_dir, content):
    write(state_dir, "s1", content)
    assert score_state.answer("s1", NOW) is None and score_state.chip("s1") is None


def test_missing_file_and_unsafe_keys(state_dir, tmp_path):
    assert score_state.answer("nope", NOW) is None
    write(state_dir, "s1.score", STATE)
    for key in ("../x", "s1/../s1", "", None, "a b", "s1.score"):
        assert score_state.load(key) is None


def test_broken_trajectory_rows_are_skipped(state_dir):
    write(state_dir, "s1", {"cards": {"app#1": {"score": 1}}, "beat": True,
                            "trajectory": [[1], "x", [NOW - H, "app#1", "high"], [NOW - H, "app#1", 7], [None, "app#1", 3]]})
    out = score_state.answer("s1", NOW)
    assert out["series"] == [[NOW - 24 * H, 0], [NOW - H, 7]] and out["total"] == 1


def test_a_changed_file_is_read_again(state_dir):
    write(state_dir, "s1", {"cards": {"app#1": {"score": 1}}, "beat": True})
    assert score_state.chip("s1") == {"session": "s1", "total": 1}
    (state_dir / "s1.json").write_text(json.dumps({"cards": {"app#1": {"score": 9}}, "beat": True, "pad": "x" * 9}))
    assert score_state.chip("s1")["total"] == 9


def test_state_dir_follows_xdg_state_home(tmp_path, monkeypatch):
    assert score_state.state_dir() == tmp_path / "tower-score"
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "h"))
    assert score_state.state_dir() == Path.home() / ".local" / "state" / "tower-score"


def test_the_tab_carries_the_score_of_its_session(state_dir, monkeypatch):
    write(state_dir, "s1", STATE)
    monkeypatch.setattr(window_bar, "pane_info", lambda: {"%5": {"key": "s1", "state": "idle", "open": [], "unread": 0},
                                                          "%6": {"key": "s2", "state": "idle", "open": [], "unread": 0}})
    monkeypatch.setattr(window_bar, "_window_panes", lambda session: {"@1": ["%5"], "@2": ["%6"]})
    assert window_bar.tab_state("s", "@1")["score"]["session"] == "s1"
    assert window_bar.tab_state("s", "@2")["score"] is None


def test_the_page_lists_the_score_files():
    assert {"score-panel.js", "score-panel.css"} <= set(window_bar.PAGE_FILES)
    install = (Path(window_bar.__file__).parent / "install.sh").read_text()
    assert all(name in install for name in ("score_state.py", "score-panel.js", "score-panel.css"))


def test_a_range_picks_the_window_and_each_point_says_what_made_it(state_dir):
    write(state_dir, "s1", STATE)
    day = score_state.answer("s1", NOW)
    assert day["hours"] == 24 and len(day["marks"]) == len(day["series"]) and day["marks"][0] is None
    assert day["marks"][-1] == {"name": "acme-app #2412", "score": 40}   # the last of two same-second changes
    week = score_state.answer("s1", NOW, hours=168)
    assert week["series"][0][0] == NOW - 168 * H and len(week["series"]) > len(day["series"])
    hour = score_state.answer("s1", NOW, hours=1)
    assert len(hour["series"]) == 1 and hour["series"][0][0] == NOW - H   # nothing changed in the last hour
    assert score_state.answer("s1", NOW, hours=5)["hours"] == 24   # only the panel's ranges


def test_promotion_refs_link_to_the_pr():
    assert score_state.card_ref("app-pr#2665") == ("acme-app PR #2665",
                                                   "https://github.com/acme/acme-app/pull/2665")


def test_a_dropped_card_leaves_the_chart_too():
    state = {"cards": {"app-pr#1": {"score": 100}}, "trajectory": [[10, "app#9", 50], [20, "app-pr#1", 100]]}
    pts = score_state.series(state, now=30, window=100)
    assert pts[-1][1] == score_state.total(state) == 100


def test_a_restarted_tab_counts_only_what_inherited_cards_gain():
    state = {"cards": {"app#1": {"score": 100, "base": 80}}, "trajectory": [[20, "app#1", 100]]}
    assert score_state.total(state) == 20
    assert score_state.series(state, now=30, window=100)[-1][1] == 20


def test_cards_without_trajectory_rows_count_over_the_whole_window():
    state = {"cards": {"app#1": {"score": 100}, "app#2": {"score": 40}}, "trajectory": [[50, "app#2", 40]]}
    line = score_state.series(state, now=60, window=100)
    assert line[-1][1] == score_state.total(state) == 140
    assert line[0][1] == 100


def test_the_example_config_parses_and_names_no_real_workspace(monkeypatch):
    example = Path(__file__).resolve().parents[1] / "examples" / "config.toml"
    monkeypatch.setattr(score_state, "CONFIG", example)
    monkeypatch.setattr(score_state, "_cache", {})
    assert score_state.card_ref("web-pr#12") == ("acme-web PR #12", "https://github.com/acme-org/acme-web/pull/12")
    assert score_state.state_dir().name == "acme-objective"
