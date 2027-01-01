"""Token use per session (tokens.py): what each agent's files count for, and the recent sessions that show it."""
import io
import json
import sqlite3
from datetime import datetime

from agent_tower import home, prices, tokens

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
    got = tokens.by_session(conn, [SID])[SID]
    assert {c: got[c] for c in tokens.COUNTS} == {"replies": 1, "input": 1, "cache_write": 10, "cache_write_1h": 4,
                                                  "cache_read": 100, "output": 5, "thinking": 2}
    # Opus 5.5, USD per million: input 4, 5-minute write 5, 1-hour write 8, cache read 0.20, output 20
    assert {part: round(n * 1e6, 6) for part, n in got["cost"].items()} == {
        "input": 4, "cache_write": 6 * 5 + 4 * 8, "cache_read": 20, "output": 100}
    assert got["unpriced"] == 0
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
    path = root / ".local/share/opencode/opencode.db"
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
        db.execute("INSERT INTO session VALUES ('ses_patrol', NULL, '/work', '◷ slack-actions', 9500000, NULL)")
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
    agent("patrol", 8000, prompt="(Scheduled run of cron job 'slack-actions'. This is a fresh session: …")
    agent("work", 8000, prompt="[work session #11 · patrol slack-actions] The user took this on")
    agent("patrol-tab", 8000)   # a resume-mode patrol: its prompt is the user's, its tab is a ⏰ one
    tabs = {"open": {"name": "my tab", "window": "@4"}, "patrol-tab": {"name": "⏰ reps-health", "window": "@5"}}
    monkeypatch.setattr(home, "open_tab", lambda _, key: tabs.get(key))
    rows = home.recent_sessions(conn, tmp_path)
    assert [(r["id"], r["tool"], r["window"]) for r in rows] == [
        ("open", "claude", "@4"), (SID, "claude", None), ("ses_root", "opencode", None)]
    assert rows[0]["tokens"] is None and rows[1]["tokens"]["output"] == 5 and rows[2]["name"] == "Fix it"


def use(conn, session, at, model="claude-opus-5-5", **counts):
    tokens._add(conn, "claude", session, "", {(tokens._hour(at), model): {"replies": 1, **counts}})


def test_stats_split_live_from_closed_sessions_and_fill_empty_days(conn, tmp_path, monkeypatch):
    noon, day = datetime(2026, 12, 15, 12).timestamp(), 86400
    use(conn, "live", noon, output=10)
    use(conn, "live", noon - 40 * day, output=5)
    use(conn, "small", noon - day, output=20)
    use(conn, "reader", noon - day, cache_read=10_000)   # cache reads count too, by price: 0.20 against 20 per million
    use(conn, "big", noon - day, output=50)
    use(conn, "odd", noon - day, model="new-model", output=900)
    use(conn, "old", noon - 40 * day, output=500)
    use(conn, "older", noon - 100 * day, output=900)
    monkeypatch.setattr(tokens, "live_sessions", lambda _: [
        {"id": "new", "tool": "claude", "name": "n", "tab": "n", "window": "@2"},
        {"id": "live", "tool": "claude", "name": "l", "tab": "l", "window": "@1"}])
    got = tokens.stats(conn, tmp_path, now=noon)
    assert [(s["id"], s["output"]) for s in got["live"]] == [("live", 15), ("new", 0)]   # its whole life, any range
    assert [s["id"] for s in got["closed"]["7"]] == ["reader", "big", "small", "odd"]
    assert [s["id"] for s in got["closed"]["90"]] == ["old", "reader", "big", "small", "odd"]
    assert got["closed"]["7"][3]["unpriced"] == 900 and got["unpriced"] == ["new-model"]
    assert len(got["days"]) == 90 and got["days"][-1]["day"] == "2026-12-15"
    assert [(d["output"], d["sessions"]) for d in got["days"][-3:]] == [(0, 0), (970, 4), (10, 1)]


def test_a_model_without_a_known_price_is_unknown_not_free(conn, tmp_path):
    use(conn, "odd", 7200, model="new-model", output=900)
    use(conn, "mixed", 7200, model="new-model", output=900)
    use(conn, "mixed", 7200, output=100_000)
    out = io.StringIO()
    tokens.report(conn, tmp_path, days=0, out=out)
    assert [line.split()[0] for line in out.getvalue().splitlines()[1:3]] == ["$2.00+?", "?"]
    out = io.StringIO()
    tokens.report(conn, tmp_path, days=0, as_csv=True, out=out)
    assert sorted(line.rsplit(",", 1)[1] for line in out.getvalue().splitlines()) == ["", "", "2.0", "est_cost_usd"]


def test_prices_go_by_the_model_and_the_length_of_the_prompt():
    def total(model, **counts):
        found = prices.cost(model, {**dict.fromkeys(tokens.COUNTS, 0), "replies": 1, **counts})
        return found and round(sum(found.values()), 6)
    assert total("claude-opus-4-5-20251101", output=10**6) == total("claude-opus-4-5[1m]", output=10**6) == 25
    assert total("claude-haiku-5-5", input=100_000) == 0.01
    assert total("claude-haiku-5-5", input=200_000) == 0.1                  # over 100K: five times the price
    assert total("claude-haiku-5-5", input=200_000, replies=2) == 0.02      # two prompts of 100K
    assert total("gpt-5.5", cache_read=300_000, output=10_000) == 0.75      # over 272K: input twice, output 1.5 times
    assert total("gpt-x", input=1) is None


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


def test_models_only_opencode_knows_get_its_catalog_price(tmp_path, monkeypatch):
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps({
        "other": {"models": {"glm-9": {"cost": {"input": 9, "output": 9}}}},
        "opencode": {"models": {"big-pickle": {"cost": {"input": 0, "output": 0, "cache_read": 0}},
                                "glm-9": {"cost": {"input": 1, "output": 2, "cache_read": 0.5}}}},
        "anthropic": {"models": {"claude-opus-5-5": {"cost": {"input": 99, "output": 99}}}}}))
    monkeypatch.setattr(prices, "OPENCODE_MODELS", catalog)
    counts = {**dict.fromkeys(tokens.COUNTS, 0), "replies": 1, "input": 10**6, "cache_read": 10**6, "output": 10**6}
    assert sum(prices.cost("big-pickle", counts).values()) == 0                  # free, not unknown
    assert sum(prices.cost("glm-9", counts).values()) == 3.5                     # opencode's own provider first
    assert sum(prices.cost("claude-opus-5-5", counts).values()) == 24.2          # our list price wins
    assert prices.cost("never-heard-of", counts) is None


def test_opencode2_replies_count_unless_claude_code_wrote_them_down_itself(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_TOWER_OPENCODE2_HOME", raising=False)
    opencode(tmp_path).close()   # 1.x: ses_root and its child
    two = tmp_path / ".local/share/agent-tower/opencode2"
    two.mkdir(parents=True)
    db = sqlite3.connect(two / "opencode.db")
    db.execute("CREATE TABLE session_v2 (id, parent_id, directory, title, time_updated, time_archived)")
    db.execute("CREATE TABLE session_message (session_id, type, time_created, data)")
    db.execute("INSERT INTO session_v2 VALUES ('ses_root', NULL, '/work', 'Newer', 3000, NULL)")
    for provider, model in (("openai", "gpt-x"), ("claude-agent", "opus")):
        db.execute("INSERT INTO session_message VALUES ('ses_root', 'assistant', 7200000, ?)", (json.dumps(
            {"model": {"providerID": provider, "id": model}, "tokens": {"input": 1, "output": 7}}),))
    db.commit()
    assert [(s["id"], s["title"]) for s in tokens.opencode_sessions(tmp_path)] == [("ses_root", "Newer"), ("ses_child", "Fix it")]
    tokens.scan(conn, tmp_path)
    rows = conn.execute("SELECT agent_id, model, output FROM token_usage ORDER BY agent_id").fetchall()
    assert [tuple(r) for r in rows] == [("", "gpt-x", 7), ("ses_child", "m", 25)]


def test_open_tab_asks_tmux_once_for_all_panes(conn, monkeypatch):
    from agent_tower import push
    calls = []

    def tmux(*args):
        calls.append(args[0])
        return "%1\n%2" if args[0] == "list-panes" else "main\t@3\tmy tab"
    monkeypatch.setattr(push, "_tmux", tmux)
    monkeypatch.setattr(home, "_PANES", (0.0, None))
    for key, pane in (("live", "%1"), ("gone1", "%7"), ("gone2", "%8")):
        conn.execute("INSERT INTO agents(key, session_id, started_at, last_activity_at, tmux_pane) VALUES (?,?,1,1,?)",
                     (key, key, pane))
    assert [home.open_tab(conn, k) and home.open_tab(conn, k)["window"] for k in ("live", "gone1", "gone2")] == \
        ["@3", None, None]
    assert calls.count("list-panes") == 1 and calls.count("display-message") == 2   # only the live one, twice
