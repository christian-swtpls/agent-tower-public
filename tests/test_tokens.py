"""Token use per session (tokens.py): what each agent's files count for, and the recent sessions that show it."""
import io
import json
import sqlite3

from agent_tower import home, tokens

SID = "11111111-2222-3333-4444-555555555555"


def reply(mid, out, at="2026-12-15T09:10:00.000Z", **usage):
    return json.dumps({"type": "assistant", "timestamp": at, "message": {"id": mid, "model": "claude-opus-5-5", "usage": {
        "input_tokens": 1, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 100, "output_tokens": out,
        "cache_creation": {"ephemeral_1h_input_tokens": 4}, "output_tokens_details": {"thinking_tokens": 2}, **usage}}}) + "\n"


def transcript(root, name=f"{SID}.jsonl"):
    path = root / ".claude/projects/-work" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_claude_reply_counts_once_and_scans_go_on_from_the_offset(conn, tmp_path):
    path = transcript(tmp_path)
    path.write_text(reply("a", 5) + '{"type":"user"}\n' + reply("a", 5) + reply("b", 7)[:40])   # b is half written
    tokens.scan(conn, tmp_path)
    assert tokens.by_session(conn, [SID])[SID] == {"replies": 1, "input": 1, "cache_write": 10, "cache_write_1h": 4,
                                                   "cache_read": 100, "output": 5, "thinking": 2}
    path.write_text(reply("a", 5) + '{"type":"user"}\n' + reply("a", 5) + reply("b", 7))
    with path.open("a") as f:
        f.write(reply("b", 7))
    sub = transcript(tmp_path, f"{SID}/subagents/agent-x1.jsonl")
    sub.write_text(reply("c", 30, at="2026-12-15T11:00:00Z"))
    tokens.scan(conn, tmp_path)
    assert tokens.scan(conn, tmp_path) == 0
    assert tokens.by_session(conn, [SID])[SID]["output"] == 42
    assert [tuple(r) for r in conn.execute("SELECT agent_id, replies, output FROM token_usage ORDER BY hour")] == [
        ("", 2, 12), ("x1", 1, 30)]
    path.unlink()   # Claude Code deletes old transcripts: the counts stay
    tokens.scan(conn, tmp_path)
    assert tokens.by_session(conn, [SID])[SID]["replies"] == 3


def test_codex_counts_the_growth_of_its_running_total(conn, tmp_path):
    def count(total, cached, out):
        return json.dumps({"type": "event_msg", "timestamp": "2026-12-15T09:00:00Z", "payload": {
            "type": "token_count", "info": {"total_token_usage": {
                "input_tokens": total, "cached_input_tokens": cached, "output_tokens": out,
                "reasoning_output_tokens": 1, "total_tokens": total + out}}}}) + "\n"
    day = tmp_path / ".codex/sessions/2026/12/15"
    day.mkdir(parents=True)
    (day / f"rollout-2026-12-15T09-00-00-{SID}.jsonl").write_text(
        '{"type":"turn_context","payload":{"model":"gpt-x"}}\n'
        '{"type":"event_msg","payload":{"type":"token_count","info":null}}\n'
        + count(100, 60, 5) + count(100, 60, 5) + count(300, 200, 9))
    tokens.scan(conn, tmp_path)
    row = conn.execute("SELECT * FROM token_usage").fetchone()
    assert (row["tool"], row["session_id"], row["model"]) == ("codex", SID, "gpt-x")
    assert (row["replies"], row["input"], row["cache_read"], row["output"]) == (2, 100, 200, 9)


def opencode(root):
    path = tokens.opencode_db(root)
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE session (id, parent_id, directory, title, time_updated, time_archived)")
    db.execute("CREATE TABLE message (session_id, time_created, data)")
    for sid, parent in (("ses_root", None), ("ses_child", "ses_root")):
        db.execute("INSERT INTO session VALUES (?,?,'/work','Fix it',1000,NULL)", (sid, parent))
        message(db, sid)
    db.commit()
    return db


def message(db, sid):
    db.execute("INSERT INTO message VALUES (?, 7200000, ?)", (sid, json.dumps({
        "role": "assistant", "modelID": "m", "tokens": {"input": 1, "output": 20, "reasoning": 5,
                                                        "cache": {"read": 3, "write": 2}}})))


def test_opencode_sessions_are_summed_again_when_they_change(conn, tmp_path):
    db = opencode(tmp_path)
    assert tokens.scan(conn, tmp_path) == 2 and tokens.scan(conn, tmp_path) == 0
    assert tokens.by_session(conn, ["ses_root"])["ses_root"]["output"] == 50   # thinking and the child session included
    message(db, "ses_root")
    db.execute("UPDATE session SET time_updated=2000 WHERE id='ses_root'")
    db.commit()
    assert tokens.scan(conn, tmp_path) == 1
    assert [tuple(r) for r in conn.execute("SELECT agent_id, replies, output FROM token_usage ORDER BY agent_id")] == [
        ("", 2, 50), ("ses_child", 1, 25)]
    out = io.StringIO()
    tokens.report(conn, tmp_path, days=0, as_csv=True, out=out)
    assert len(out.getvalue().splitlines()) == 3 and "ses_root,ses_child,Fix it,/work,m,1," in out.getvalue()


def test_the_database_is_not_locked_while_a_transcript_is_parsed(conn, cfg, tmp_path, monkeypatch):
    """Hooks of every session write to it; a second scan that counted the lines meanwhile wins, never both."""
    from agent_tower import db
    transcript(tmp_path).write_text(reply("a", 5))
    parse, other = tokens._claude_lines, db.connect(cfg.db)
    other.execute("PRAGMA busy_timeout=0")

    def parse_while_another_scan_runs(lines, state):
        monkeypatch.setattr(tokens, "_claude_lines", parse)
        assert tokens.scan(other, tmp_path) == 1
        return parse(lines, state)
    monkeypatch.setattr(tokens, "_claude_lines", parse_while_another_scan_runs)
    assert tokens.scan(conn, tmp_path) == 0
    assert tokens.by_session(conn, [SID])[SID]["replies"] == 1


def test_recent_sessions(conn, tmp_path, monkeypatch):
    with opencode(tmp_path) as db:
        db.execute("INSERT INTO session VALUES ('ses_old', NULL, '/work', 'Archived', 9000, 9000)")
    path = transcript(tmp_path)
    path.write_text(reply("a", 5))
    tokens.scan(conn, tmp_path)

    def agent(key, at, pane="%1", prompt="do it", file=str(path)):
        conn.execute("INSERT INTO agents(key, session_id, started_at, last_activity_at, tmux_pane, first_prompt, "
                     "transcript_path) VALUES (?,?,?,?,?,?,?)", (key, key, at, at, pane, prompt, file))
    agent(SID, 5000)
    agent("headless", 6000, pane=None)
    agent("unused", 6000, prompt=None)
    agent("gone", 6000, file="/nowhere/x.jsonl")      # closed, its transcript deleted: nothing to resume
    agent("open", 7000, file="/nowhere/y.jsonl")
    monkeypatch.setattr(home, "open_tab", lambda _, key: {"name": "my tab", "window": "@4"} if key == "open" else None)
    rows = home.recent_sessions(conn, tmp_path)
    assert [(r["id"], r["tool"], r["window"]) for r in rows] == [
        ("open", "claude", "@4"), (SID, "claude", None), ("ses_root", "opencode", None)]
    assert rows[0]["tokens"] is None and rows[1]["tokens"]["output"] == 5 and rows[2]["name"] == "Fix it"


def test_stats_split_live_from_closed_sessions_and_fill_empty_days(conn, tmp_path, monkeypatch):
    from datetime import datetime
    noon = datetime(2026, 12, 15, 12).timestamp()

    def use(session, days_ago, out, cache_read=0):
        tokens._add(conn, "claude", session, "", {(tokens._hour(noon - days_ago * 86400), "m"): {
            "replies": 1, "input": 1, "cache_write": 2, "cache_read": cache_read, "output": out}})
    use("live", 0, 10)
    use("live", 40, 5)
    use("small", 1, 20, cache_read=10**9)   # cache reads don't decide the order
    use("big", 1, 50)
    use("old", 40, 500)
    use("older", 100, 900)
    monkeypatch.setattr(tokens, "live_sessions", lambda _: [
        {"id": "new", "tool": "claude", "name": "n", "tab": "n", "window": "@2"},
        {"id": "live", "tool": "claude", "name": "l", "tab": "l", "window": "@1"}])
    got = tokens.stats(conn, tmp_path, now=noon)
    assert [(s["id"], s["output"]) for s in got["live"]] == [("live", 15), ("new", 0)]   # its whole life, any range
    assert [s["id"] for s in got["closed"]["7"]] == ["big", "small"]
    assert [s["id"] for s in got["closed"]["90"]] == ["old", "big", "small"]
    assert len(got["days"]) == 90 and got["days"][-1]["day"] == "2026-12-15"
    assert [(d["output"], d["sessions"]) for d in got["days"][-3:]] == [(0, 0), (70, 2), (10, 1)]


def test_live_sessions_need_an_open_tab_and_a_running_process(conn, monkeypatch):
    from agent_tower import push, view
    for key, pane, pid, ended in (("a", "%1", 1, None), ("dead", "%2", 2, None), ("ended", "%3", 1, 9),
                                  ("closed", "%9", 1, None)):
        conn.execute("INSERT INTO agents(key, session_id, started_at, last_activity_at, tmux_pane, pid, ended_at) "
                     "VALUES (?,?,1,1,?,?,?)", (key, key, pane, pid, ended))
    monkeypatch.setattr(push, "_tmux", lambda *a: "%1\n%2\n%3")
    monkeypatch.setattr(view, "pid_alive", lambda pid: pid == 1)
    monkeypatch.setattr(home, "open_tab", lambda _, key: {"name": key, "window": "@1"})
    assert [s["id"] for s in tokens.live_sessions(conn)] == ["a"]
