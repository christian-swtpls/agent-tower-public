import base64
import io
import json
import os

from agent_tower import cli, subscriptions

NOW = 1_800_000_000.0


def _creds(home, tier="default_claude_max_5x", sub="team"):
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "secret-a", "refreshToken": "secret-r", "subscriptionType": sub, "rateLimitTier": tier}}))


def test_tier_label():
    assert subscriptions.tier_label("default_claude_max_5x", "team") == "Max 5x (team)"
    assert subscriptions.tier_label("default_claude_max_20x", "max") == "Max 20x"
    assert subscriptions.tier_label(None, "pro") == "Pro"


def test_claude_plan_without_usage_then_with_statusline_cache(tmp_path):
    home, base = tmp_path / "home", tmp_path / "base"
    _creds(home)
    c = subscriptions.claude(home, base)
    assert c["plan"] == "Max 5x (team)" and c["limits"] == [] and "statusline" in c["detail"]
    payload = {"model": {"display_name": "Opus 5.5"}, "context_window": {"used_percentage": 9.4},
               "rate_limits": {"five_hour": {"used_percentage": 42.2, "resets_at": NOW + 3600},
                               "seven_day": {"used_percentage": 85}}}
    assert subscriptions.save_claude_limits(payload, base, now=NOW)
    assert subscriptions.statusline_text(payload) == "Opus 5.5 · ctx 9% · 5h 42% · 7d 85%"
    c = subscriptions.claude(home, base)
    assert [(lim["name"], lim["used_pct"]) for lim in c["limits"]] == [("5h", 42.2), ("week", 85.0)]
    assert c["updated_at"] == NOW and c["detail"] is None
    assert "secret" not in json.dumps(subscriptions.collect(home, base, NOW))   # tokens never leave the file


def test_statusline_without_rate_limits_keeps_the_last_reading(tmp_path):
    base = tmp_path / "base"
    subscriptions.save_claude_limits({"rate_limits": {"five_hour": {"used_percentage": 10}}}, base, now=NOW)
    assert not subscriptions.save_claude_limits({"model": {"display_name": "x"}}, base)
    assert json.loads((base / subscriptions.CLAUDE_LIMITS).read_text())["at"] == NOW


def test_warn_level_and_reset_windows(tmp_path):
    home, base = tmp_path / "home", tmp_path / "base"
    _creds(home)
    subscriptions.save_claude_limits({"rate_limits": {"five_hour": {"used_percentage": 91, "resets_at": NOW - 60},
                                                      "seven_day": {"used_percentage": 30}}}, base, now=NOW - 7200)
    claude = subscriptions.collect(home, base, NOW)[0]
    assert claude["level"] == "ok"                      # the 91 % window has reset since
    assert claude["limits"][0]["stale"] == "reset"
    assert subscriptions.summary(claude, NOW) == "Max 5x (team) · 5h reset · week 30%"
    subscriptions.save_claude_limits({"rate_limits": {"seven_day": {"used_percentage": 80}}}, base, now=NOW)
    assert subscriptions.collect(home, base, NOW)[0]["level"] == "warn"


def test_codex_not_signed_in(tmp_path):
    c = subscriptions.codex(tmp_path)
    assert c == {"name": "codex", "plan": None, "signed_in": False, "limits": [], "updated_at": None,
                 "detail": "not signed in"}


def test_codex_reads_newest_rate_limits_from_session_logs(tmp_path):
    claims = base64.urlsafe_b64encode(json.dumps(
        {"https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}}).encode()).decode().rstrip("=")
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "auth.json").write_text(json.dumps({"tokens": {"id_token": f"h.{claims}.s"}}))
    day = tmp_path / ".codex" / "sessions" / "2026" / "12" / "13"
    day.mkdir(parents=True)
    ev = lambda pct: json.dumps({"timestamp": "2027-01-15T08:00:00Z", "type": "event_msg", "payload": {
        "type": "token_count", "rate_limits": {
            "primary": {"used_percent": pct, "window_minutes": 300, "resets_at": NOW + 600},
            "secondary": {"used_percent": 12.5, "window_minutes": 10080, "resets_in_seconds": 3600}}}})
    old, new = day / "rollout-a.jsonl", day / "rollout-b.jsonl"
    old.write_text(ev(99) + "\n")
    new.write_text(ev(5) + "\n" + ev(20) + "\n" + '{"type":"event_msg","payload":{"type":"agent_message"}}\n')
    os.utime(old, (NOW - 100, NOW - 100))
    os.utime(new, (NOW, NOW))
    c = subscriptions.codex(tmp_path)
    assert c["plan"] == "Plus" and c["signed_in"]
    assert [(lim["name"], lim["used_pct"], lim["window"]) for lim in c["limits"]] == [("5h", 20.0, "5 h"),
                                                                                      ("week", 12.5, "7 d")]
    assert c["limits"][1]["resets_at"] == c["updated_at"] + 3600


def test_a_broken_part_becomes_a_row(tmp_path, monkeypatch):
    monkeypatch.setattr(subscriptions, "codex", lambda home: 1 / 0)
    rows = subscriptions.collect(tmp_path, tmp_path / "b", NOW)
    assert rows[1]["name"] == "codex" and "ZeroDivisionError" in rows[1]["detail"]


def test_statusline_command_prints_and_never_fails(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(subscriptions, "BASE", tmp_path)
    monkeypatch.setattr(subscriptions.save_claude_limits, "__defaults__", (tmp_path, None))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"model": {"display_name": "Opus 5.5"}, "rate_limits": {"five_hour": {"used_percentage": 3}}})))
    cli.main(["statusline"])
    assert capsys.readouterr().out.strip() == "Opus 5.5 · 5h 3%"
    assert (tmp_path / subscriptions.CLAUDE_LIMITS).exists()
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    cli.main(["statusline"])
    assert capsys.readouterr().out == "\n"


def test_a_reading_older_than_its_window_is_not_live_and_never_warns(tmp_path):
    home, base = tmp_path / "home", tmp_path / "base"
    _creds(home)
    subscriptions.save_claude_limits({"rate_limits": {"five_hour": {"used_percentage": 91, "resets_at": NOW + 3600},
                                                      "seven_day": {"used_percentage": 85, "resets_at": NOW + 86400}}},
                                     base, now=NOW - 6 * 3600)   # read 6 h ago: past the 5 h window, not the week
    claude = subscriptions.collect(home, base, NOW)[0]
    assert [lim["stale"] for lim in claude["limits"]] == ["old", None]
    assert claude["level"] == "warn"   # the week bar is still live and at 85 %
    subscriptions.save_claude_limits({"rate_limits": {"seven_day": {"used_percentage": 85, "resets_at": NOW + 86400}}},
                                     base, now=NOW - 3 * 86400)   # 3 days old: nothing is live
    claude = subscriptions.collect(home, base, NOW)[0]
    assert claude["limits"][0]["stale"] == "old" and claude["level"] == "ok"
    assert "week 85% (not live)" in subscriptions.summary(claude, NOW)


def test_codex_plan_names_read_like_a_person_would_say_them():
    assert subscriptions.codex_plan_label("self_serve_business_prolite") == "Business"
    assert subscriptions.codex_plan_label("plus") == "Plus" and subscriptions.codex_plan_label(None) is None
