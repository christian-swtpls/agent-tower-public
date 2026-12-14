import sqlite3
from types import SimpleNamespace

from agent_tower import codex_panes

SESSION = "01a22e1f-10ed-7353-8835-1072889e6d7b"
OTHER = "01a22db8-e7e2-7510-a8ac-456030af6451"


def test_find_pane_prefers_id_over_thread_name(monkeypatch):
    output = f"%1\tcodex\t⠦ Thread | project | {SESSION[:29]}...\n%2\tbash\t{SESSION}\n"
    monkeypatch.setattr(codex_panes.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=output))
    assert codex_panes.find_pane(SESSION) == "%1"


def test_named_codex_pane_requires_unique_thread_and_pane(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    output = "%2\tcodex\t[ ! ] Action Required | A thread | project\n"
    monkeypatch.setattr(codex_panes.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=output))
    with sqlite3.connect(tmp_path / "state_5.sqlite") as conn:
        conn.execute("CREATE TABLE threads(id TEXT, name TEXT, archived INT)")
        conn.execute("INSERT INTO threads VALUES (?, 'A thread', 0)", (SESSION,))
    assert codex_panes.find_pane(SESSION) == "%2"

    output += "%3\tcodex\tA thread | project\n"
    assert codex_panes.find_pane(SESSION) is None
    output = "%2\tcodex\tA thread | project\n"
    with sqlite3.connect(tmp_path / "state_5.sqlite") as conn:
        conn.execute("INSERT INTO threads VALUES (?, 'A thread', 0)", (OTHER,))
    assert codex_panes.find_pane(SESSION) is None
