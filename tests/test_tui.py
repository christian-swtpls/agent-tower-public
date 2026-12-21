from agent_tower import store
from agent_tower.tui import Tower
from conftest import hook


async def test_dashboard_renders_and_interacts(conn, cfg):
    store.ingest_hook(conn, hook("SessionStart"))
    store.register(conn, "s1", "build the tower")
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"))
    store.add_blocker(conn, "s1", "needs approval")
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        t = app.query_one("#agents")
        assert t.row_count == 2
        await pilot.press("space")
        assert t.row_count == 1
        await pilot.press("space", "f", "e", "o", "s", "d", "d", "h")
        await pilot.press("o")
        await pilot.pause()
        svg = app.export_screenshot()
        assert "build" in svg and "needs" in svg and "AGENT" in svg


async def test_runs_render_under_session(conn, cfg):
    from agent_tower import runs
    store.ingest_hook(conn, hook("SessionStart"))
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="train M12"))
    for e in range(3):
        runs.report(conn, "M12", reporter="s1", epoch=e + 1, total_epochs=10,
                    metrics={"val_ndcg10": 0.2 + e / 100, "loss": 2 - e / 10}, target=0.21)
    runs.report(conn, "orphan-run", epoch=1, metrics={"val_auc": 0.7})
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        t = app.query_one("#agents")
        keys = [k.value for k in t.rows]
        assert keys == ["s1", "run:M12", "run:orphan-run"]
        await pilot.press("down")
        await pilot.pause()
        svg = app.export_screenshot()
        assert "METRICS" in svg and "val_ndcg10" in svg and "training" in svg



async def test_finished_items_hidden_by_default(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="live"))
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"))
    store.ingest_hook(conn, hook("SubagentStop", agent_id="a", agent_type="Explore"))
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="old", prompt="x"), ts=1)
    store.ingest_hook(conn, hook("SessionEnd", sid="old", reason="other"), ts=2)
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        t = app.query_one("#agents")
        assert [k.value for k in t.rows] == ["s1"]
        await pilot.press("h")
        await pilot.pause()
        assert {k.value for k in t.rows} == {"s1", "s1/a", "old"}



async def test_old_parent_with_finished_child_hidden(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="old", prompt="x"), ts=1)
    store.ingest_hook(conn, hook("SubagentStart", sid="old", agent_id="a", agent_type="Explore"), ts=2)
    store.ingest_hook(conn, hook("SubagentStop", sid="old", agent_id="a", agent_type="Explore"), ts=3)
    store.ingest_hook(conn, hook("SessionEnd", sid="old", reason="other"), ts=4)
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)):
        assert app.query_one("#agents").row_count == 0



async def test_working_filter_keeps_background_and_header_warns(conn, cfg, monkeypatch):
    from agent_tower import view as v
    monkeypatch.setattr(v, "child_shells", lambda pid: None)
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="bg", prompt="x"))
    store.ingest_hook(conn, hook("Stop", sid="bg", background_tasks=[{"type": "shell", "status": "running",
                                                                     "description": "probes"}]))
    store.ingest_hook(conn, hook("Stop", sid="idle"))
    app = Tower(cfg)
    async with app.run_test(size=(200, 40)) as pilot:
        await pilot.press("5")          # working
        await pilot.pause()
        assert [k.value for k in app.query_one("#agents").rows] == ["bg"]
        assert "FILTER" in app.export_screenshot()


async def test_out_of_date_task_and_running_tool_render(conn, cfg):
    import time
    t0 = time.time()
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="go"), ts=t0 - 3000)
    store.status_update(conn, "s1", current_task="eval on val split", ts=t0 - 2400)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_use_id="a"),
                      ts=t0 - 2000)
    store.ingest_hook(conn, hook("PostToolUse", tool_name="Bash", tool_input={}, tool_use_id="a"), ts=t0 - 1990)
    store.ingest_hook(conn, hook("PreToolUse", tool_name="Bash", tool_input={"command": "python train.py"},
                                 tool_use_id="b"), ts=t0 - 1500)
    app = Tower(cfg)
    async with app.run_test(size=(220, 50)) as pilot:
        await pilot.pause()
        svg = app.export_screenshot().replace("&#160;", " ")
        assert "↻40m" in svg and "◷" in svg and "out of date" in svg and "running" in svg


async def test_kill_needs_double_press_and_targets_session_pid(conn, cfg, monkeypatch):
    import os
    from agent_tower import tui, view
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="live"))
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"))
    conn.execute("UPDATE agents SET pid=424242 WHERE key='s1'")
    monkeypatch.setattr(view, "pid_alive", lambda pid: True if pid else None)
    killed = []
    monkeypatch.setattr(tui.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        app.selected = "s1/a"            # subagent selected -> kills its parent session
        await pilot.press("k")
        assert killed == []
        await pilot.press("k")
        assert killed == [(424242, tui.signal.SIGTERM)]


async def test_needs_you_badge_pinned_and_filter(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="busy", prompt="go"))
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="ask", prompt="go"), ts=1)
    store.ingest_hook(conn, hook("Stop", sid="ask"), ts=2)
    store.status_update(conn, "ask", status="waiting", waiting_for="GO on deploy")
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        t = app.query_one("#agents")
        assert [k.value for k in t.rows][0] == "ask"          # pinned on top despite older activity
        svg = app.export_screenshot()
        assert "NEEDS" in svg and "NEED" in svg
        await pilot.press("n")
        await pilot.pause()
        assert [k.value for k in t.rows] == ["ask"]
        await pilot.press("n")
        await pilot.pause()
        assert t.row_count == 2


async def test_double_click_goes_to_pane(conn, cfg, monkeypatch):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="a", prompt="go"))
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="b", prompt="go"), ts=1)
    app = Tower(cfg)
    went = []
    monkeypatch.setattr(app, "action_goto_pane", lambda: went.append(app.selected))
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.click("#agents", offset=(20, 1))     # row 1 (a), single click
        await pilot.click("#agents", offset=(20, 2))     # row 2 (b), different session
        await pilot.pause()
        assert went == []
        await pilot.click("#agents", offset=(21, 2))     # row 2 (b), one cell to the right
        await pilot.pause()
        assert went == ["b"]
        await pilot.click("#agents", offset=(20, 0), times=2)
        await pilot.pause()
        assert went == ["b"]


async def test_double_click_routes_shared_codex_thread_to_its_pane(conn, cfg, monkeypatch):
    from agent_tower import codex_panes, tui

    sid = "01a22e1f-10ed-7353-8835-1072889e6d7b"
    store.ingest_hook(conn, hook("UserPromptSubmit", sid=sid, prompt="codex work"), {"codex": True})
    monkeypatch.setenv("TMUX", "/tmp/test-tmux,42,1")
    commands = []

    class Result:
        returncode, stderr = 0, ""

    def run(command, **kwargs):
        commands.append(command)
        return Result()

    monkeypatch.setattr(codex_panes, "find_pane", lambda key: "%22" if key == sid else None)
    monkeypatch.setattr(tui.subprocess, "run", run)
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.click("#agents", offset=(20, 1), times=2)
        await pilot.pause()
    assert ["tmux", "switch-client", "-t", "%22"] in commands


async def test_codex_rename_refreshes_row_and_overview_without_hook_event(conn, cfg, monkeypatch, tmp_path):
    import sqlite3

    sid = "01a22db8-e7e2-7510-a8ac-456030af6451"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    with sqlite3.connect(tmp_path / "state_5.sqlite") as state:
        state.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, name TEXT)")
        state.execute("INSERT INTO threads VALUES (?, 'Original name')", (sid,))
    store.ingest_hook(conn, hook("UserPromptSubmit", sid=sid, prompt="first prompt"), {"codex": True})
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        table = app.query_one("#agents")
        assert table.get_cell(sid, "agent").plain.strip() == "Original name"
        with state:
            state.execute("UPDATE threads SET name='Renamed Codex thread' WHERE id=?", (sid,))
        app.refresh_data()
        await pilot.pause()
        assert table.get_cell(sid, "agent").plain.strip() == "Renamed Codex thread"
        assert app._detail_sig[1] == "Renamed Codex thread"
    state.close()


async def test_closed_session_moves_to_history_on_refresh(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="closed-tab", prompt="open"))
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        table = app.query_one("#agents")
        assert app.selected == "closed-tab"
        assert table.row_count == 1

        store.ingest_hook(conn, hook("SessionEnd", sid="closed-tab", reason="other"))
        app.refresh_data()
        await pilot.pause()
        assert app.selected is None
        assert table.row_count == 0
        assert app.query_one("#events").row_count == 0

        await pilot.press("h")
        assert app.selected == "closed-tab"
        assert table.row_count == 1


async def test_action_bar_buttons_send_to_session_pane(conn, cfg, monkeypatch):
    from agent_tower import tui, view
    store.ingest_hook(conn, hook("UserPromptSubmit", prompt="live"))
    store.ingest_hook(conn, hook("SubagentStart", agent_id="a", agent_type="Explore"))
    conn.execute("UPDATE agents SET pid=424242, tmux_pane='%7' WHERE key='s1'")
    monkeypatch.setattr(view, "pid_alive", lambda pid: True if pid else None)
    calls = []

    class R:
        returncode, stderr = 0, ""
    monkeypatch.setattr(tui.subprocess, "run", lambda cmd, **kw: (calls.append(cmd) if "send-keys" in cmd else None) or R())
    killed = []
    monkeypatch.setattr(tui.os, "kill", lambda pid, sig: killed.append(pid))
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        app.selected = "s1/a"                      # subagent row -> its session's pane
        await pilot.click("#btn-continue")
        assert calls == [["tmux", "send-keys", "-t", "%7", "-l", "continue"], ["tmux", "send-keys", "-t", "%7", "Enter"]]
        calls.clear()
        await pilot.press("p")
        assert calls[0][:5] == ["tmux", "send-keys", "-t", "%7", "-l"] and "agent_status_update" in calls[0][5]
        await pilot.click("#btn-kill")
        await pilot.pause(0.3)          # Button ignores clicks during its 0.2s press effect
        await pilot.click("#btn-kill")
        assert killed == [424242]


def test_bird_moods():
    from agent_tower.bird import Bird
    b = Bird()
    b.set_mood(needs=0, working=0, background=0)
    b.advance(1)
    assert b.mood == "idle" and b.key()[0] == 0
    assert len(b.render_frame().plain.split("\n")) == 8
    b.set_mood(0, 3, 0)
    angles = set()
    for _ in range(40):
        b.advance(0.125)
        angles.add(b.key()[0])
    assert max(angles) >= 60                          # it actually dips
    b.set_mood(1, 3, 0)
    b.advance(0.125)
    assert b.key()[0] == 0 and "!" in b.render_frame().plain


async def test_bird_in_detail_pane_follows_tower_mood(conn, cfg):
    from agent_tower.tui import BirdView
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="ask", prompt="go"), ts=1)
    store.ingest_hook(conn, hook("Stop", sid="ask"), ts=2)
    store.status_update(conn, "ask", status="waiting", waiting_for="GO")
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.pause(0.3)
        assert app.query_one(BirdView).bird.mood == "needs"
        await pilot.press("a")
        assert not app.query_one(BirdView).display


async def test_bird_appears_only_on_wide_terminals(cfg):
    from agent_tower.tui import BirdView

    app = Tower(cfg)
    async with app.run_test(size=(80, 30)) as pilot:
        bird = app.query_one(BirdView)
        assert not bird.display
        await pilot.resize_terminal(110, 30)
        assert bird.display
        await pilot.resize_terminal(80, 30)
        assert not bird.display
        await pilot.press("a")
        await pilot.resize_terminal(110, 30)
        assert not bird.display


async def test_dashboard_fits_phone_and_keeps_selection_during_resize(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="first", prompt="first task"))
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="second", prompt="second task"))
    app = Tower(cfg)
    async with app.run_test(size=(38, 40)) as pilot:
        agents = app.query_one("#agents")
        actions = app.query_one("#actions")
        assert [column.key.value for column in agents.ordered_columns] == ["status", "agent", "reported task"]
        assert all(button.region.right <= actions.region.right for button in actions.children)
        assert str(app.query_one("#btn-goto").label) == "Go"
        assert "OBSERVED" in app.export_screenshot()
        await pilot.press("down")
        selected = app.selected
        assert agents.cursor_row == 1

        for width, extra_column in [(80, "attention"), (110, "next"), (180, "observed"), (50, None), (32, None)]:
            await pilot.resize_terminal(width, 40)
            assert agents.virtual_size.width <= agents.size.width
            assert app.selected == selected
            assert agents.cursor_row == 1
            if extra_column:
                assert extra_column in agents.columns

        assert [column.key.value for column in agents.ordered_columns] == ["status", "agent"]
        await pilot.press("e")
        await pilot.pause()
        events = app.query_one("#events")
        assert events.row_count > 0
        assert events.virtual_size.width <= events.size.width


async def test_needs_you_panel_shows_the_question(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="ask", prompt="go"), ts=1)
    store.ingest_hook(conn, hook("Stop", sid="ask", last_assistant_message="Change set ready. OK to execute it in prod?"), ts=2)
    store.status_update(conn, "ask", status="waiting", waiting_for="OK to execute the prod change set")
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.pause(0.3)
        app.selected = "ask"
        app._detail_sig = None
        app.render_detail()
        panel = app.needs_you_panel(app.by_key["ask"])
        body = panel.renderable.plain
        assert "OK to execute the prod change set" in body
        assert "OK to execute it in prod?" in body


async def test_supervisor_window_hidden(conn, cfg, monkeypatch):
    from agent_tower import view
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="work", prompt="go"))
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="sup", prompt="watch"), ts=1)
    conn.execute("UPDATE agents SET tmux_pane='%9' WHERE key='sup'")
    conn.execute("UPDATE agents SET tmux_pane='%3' WHERE key='work'")
    monkeypatch.setattr(view, "tmux_window_names", lambda *a, **k: {"%9": "supervisor", "%3": "api"})
    app = Tower(cfg)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.pause()
        assert [k.value for k in app.query_one("#agents").rows] == ["work"]


def test_bird_sprite_sheets_roundtrip_and_play(tmp_path):
    from agent_tower import bird as B
    paths = B.export_starters(tmp_path)
    assert [p.name for p in paths] == ["bird_dip.png", "bird_needs.png", "bird_idle.png"]
    sp = B.Sprites(tmp_path)
    assert sp.ok and len(sp.sheets["dip"]) == 11 and len(sp.sheets["needs"]) == 2
    b = B.Bird(sp)
    b.set_mood(0, 2, 0)
    seen = set()
    for _ in range(80):
        b.advance(0.125)
        seen.add(b.key()[1])
    assert len(seen) > 5                                  # walks through the cycle
    assert len(b.render_frame().plain.split("\n")) == 8
    b.set_mood(1, 0, 0)
    b.advance(0.5)
    assert b.key()[0] == "needs"
    assert not sp.reload()                                # unchanged -> no reload
    (tmp_path / "bird_idle.png").write_bytes(b"junk")
    import os, time
    os.utime(tmp_path / "bird_idle.png", (time.time() + 5, time.time() + 5))
    assert sp.reload() and sp.error and sp.ok             # broken file reported, rest still works


def test_bird_scale2_square_pixels():
    from agent_tower.bird import Bird
    b = Bird()
    b.set_mood(1, 0, 0)
    b.advance(0.1)
    lines = b.render_frame(2).plain.split("\n")
    assert len(lines) == 16 and all(len(l) == 40 for l in lines) and "!" in lines[0]
