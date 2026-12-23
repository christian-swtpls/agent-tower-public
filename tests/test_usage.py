"""Tab bar numbers from every coding CLI: cost (tokens.py, list prices) and context (each CLI's own figure)."""
import json
import sys
from pathlib import Path

from agent_tower import cli, subscriptions, tokens

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import resume  # noqa: E402

M = 1_000_000


def test_usage_prices_claude_codex_and_opencode_sessions_alike(conn, cfg, monkeypatch, capsys):
    rows = {"claude": ("claude-session", "claude-opus-5-5"), "codex": ("codex-thread", "gpt-6.2-sol"),
            "opencode": ("ses_open", "claude-sonnet-5-5")}
    for tool, (sid, model) in rows.items():
        tokens._add(conn, tool, sid, "", {(1, model): {"input": M, "output": M, "replies": 1}})
    tokens._add(conn, "opencode", "ses_unknown", "", {(1, "some-local-model"): {"input": M, "replies": 1}})
    conn.commit()
    monkeypatch.setattr(subscriptions, "collect", lambda: [
        {"name": "claude", "signed_in": True, "level": "ok", "limits": [{"name": "5h", "used_pct": 16.0, "stale": None}]},
        {"name": "codex", "signed_in": True, "level": "ok", "limits": [{"name": "week", "used_pct": 0.0, "stale": "reset"}]},
        {"name": "other", "signed_in": False, "limits": []}])
    cli.main(["usage", "claude-session", "codex-thread", "ses_open", "ses_unknown", "not-there"])
    out = json.loads(capsys.readouterr().out)
    assert {sid: s["text"] for sid, s in out["sessions"].items()} == {
        "claude-session": "$24.00", "codex-thread": "$19.00", "ses_open": "$12.00", "ses_unknown": "?"}
    assert [sub["name"] for sub in out["limits"]] == ["claude", "codex"]   # one entry per subscription


def test_statusline_keeps_claudes_own_context_per_session(tmp_path):
    payload = {"session_id": "abc-123", "context_window": {"used_percentage": 53.4}}
    assert subscriptions.save_claude_context(payload, base=tmp_path, now=5)
    assert json.loads((tmp_path / "context" / "abc-123.json").read_text()) == {"pct": 53.4, "at": 5}
    assert not subscriptions.save_claude_context({"session_id": "../x", "context_window": {"used_percentage": 1}},
                                                 base=tmp_path)
    assert not subscriptions.save_claude_context({"session_id": "abc"}, base=tmp_path)


def test_claude_sessions_use_claudes_number_codex_and_opencode_their_own(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "tower.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE agents (session_id, transcript_path, model, kind)")
        claude, codex = tmp_path / "c.jsonl", tmp_path / ".codex" / "x.jsonl"
        codex.parent.mkdir()
        claude.write_text('{"message":{"model":"claude-opus-5-5","usage":{"input_tokens":2,"cache_creation_input_tokens":0,'
                          '"cache_read_input_tokens":211998,"output_tokens":0}}}\n')
        codex.write_text('{"info":{"last_token_usage":{"input_tokens":323681,"total_tokens":324004},'
                         '"model_context_window":475000}}\n')
        c.executemany("INSERT INTO agents VALUES (?,?,?, 'session')",
                      [("claude-s", str(claude), None), ("codex-s", str(codex), None), ("ses_o", None, None)])
    monkeypatch.setattr(resume, "TOWER_DB", db)
    monkeypatch.setattr(resume, "CLAUDE_CONTEXT_DIR", tmp_path / "context")
    monkeypatch.setattr(resume, "codex_names", lambda ids: {})
    monkeypatch.setattr(resume, "opencode_states", lambda ids: {"ses_o": ("big-pickle", None, 40, 80_000)})
    assert resume.session_states(["claude-s"])["claude-s"]["context"] == 21   # its own estimate: 212K of 1M
    subscriptions.save_claude_context({"session_id": "claude-s", "context_window": {"used_percentage": 53}},
                                      base=tmp_path)
    subscriptions.save_claude_context({"session_id": "codex-s", "context_window": {"used_percentage": 1}},
                                      base=tmp_path)   # never read for Codex
    states = resume.session_states(["claude-s", "codex-s", "ses_o"])
    assert {sid: s["context"] for sid, s in states.items()} == {"claude-s": 53, "codex-s": 68, "ses_o": 40}
