"""agent-tower mcp-remote node: the parts that need no network or tailscaled."""
import json
import subprocess

import pytest

from agent_tower import ts_node


@pytest.fixture
def fake_ts(monkeypatch, tmp_path):
    """Records tailscale calls; `serve status --json` answers with the handlers in state."""
    monkeypatch.setenv("TOWER_TS_DIR", str(tmp_path))
    calls, state = [], {"handlers": list(ts_node.PATHS), "tags": ["tag:tower"], "funnel": True}

    def ts(*args, check=True, capture=True):
        calls.append(args)
        out = ""
        if args[:2] == ("serve", "status"):
            out = json.dumps({"Web": {"x.ts.net:443": {"Handlers": {h: {} for h in state["handlers"]}}}})
        if args[:1] == ("status",):
            caps = {"https://tailscale.com/cap/funnel": None} if state["funnel"] else {}
            out = json.dumps({"BackendState": "Running", "Self": {"DNSName": "x.ts.net.", "Tags": state["tags"],
                                                                   "CapMap": caps}})
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(ts_node, "ts", ts)
    return calls, state


def test_publish_sets_exactly_the_mcp_paths_each_to_the_same_path(fake_ts):
    calls, _ = fake_ts
    assert ts_node.publish() == sorted(ts_node.PATHS)
    funnel = [c for c in calls if c[0] == "funnel"]
    assert [c[2] for c in funnel] == [f"--set-path={p}" for p in ts_node.PATHS]
    assert all(c[3] == "http://127.0.0.1:8080" + c[2].split("=", 1)[1] for c in funnel)
    assert "/" not in ts_node.PATHS


def test_a_published_root_turns_funnel_off_at_once(fake_ts):
    calls, state = fake_ts
    state["handlers"] = list(ts_node.PATHS) + ["/"]
    with pytest.raises(SystemExit, match="Funnel turned off"):
        ts_node.publish()
    assert ("funnel", "reset") in calls


@pytest.mark.parametrize("tags, funnel, says", [([], True, "no tag:tower"), (["tag:tower"], False, "may not use Funnel")])
def test_a_node_without_the_tag_or_funnel_stops_with_the_policy_it_needs(fake_ts, tags, funnel, says):
    _, state = fake_ts
    state.update(tags=tags, funnel=funnel)
    with pytest.raises(SystemExit, match=says) as e:
        ts_node.check_node()
    assert "nodeAttrs" in str(e.value)


def test_verify_turns_funnel_off_when_the_page_answers(fake_ts, monkeypatch):
    calls, _ = fake_ts
    monkeypatch.setattr(ts_node, "public_ip", lambda name, wait_s=0: "203.0.113.7")
    monkeypatch.setattr(ts_node, "probe", lambda name, ip, path: 200)
    out = ts_node.verify("x.ts.net")
    assert out["ok"] is False and "turned off" in out["error"] and ("funnel", "reset") in calls
    monkeypatch.setattr(ts_node, "probe", lambda name, ip, path: ts_node.EXPECT[path])
    assert ts_node.verify("x.ts.net")["ok"] is True


def test_start_sh_finds_its_folder_through_the_start_d_link():
    assert 'readlink -f "$0"' in ts_node.START_SH and "--tun=userspace-networking" in ts_node.START_SH
    assert "--port=0" in ts_node.START_SH and "tailscaled.pid" in ts_node.START_SH


@pytest.mark.parametrize("machine, want", [("x86_64", "amd64"), ("aarch64", "arm64"), ("arm64", "arm64")])
def test_arch(monkeypatch, machine, want):
    monkeypatch.setattr(ts_node.platform, "machine", lambda: machine)
    assert ts_node.arch() == want


def test_progress_shows_the_sign_in_link_only_while_it_waits(monkeypatch, tmp_path):
    monkeypatch.setenv("TOWER_TS_DIR", str(tmp_path))
    assert ts_node.progress() is None
    log = tmp_path / "setup.log"
    log.write_text("[node] 1/7 ok\n[node] 2/7 ok\nTo authenticate, visit:\n\n\thttps://login.tailscale.com/a/abc123\n")
    monkeypatch.setattr(ts_node, "_setup_pid", lambda: 4242)
    p = ts_node.progress()
    assert p["running"] and p["login_url"] == "https://login.tailscale.com/a/abc123" and not p["done"]
    log.write_text(log.read_text() + "[node] 3/7 signed in as x.ts.net\n")
    assert ts_node.progress()["login_url"] is None
    monkeypatch.setattr(ts_node, "_setup_pid", lambda: None)
    log.write_text(log.read_text() + "[node] Done. Connector URL: https://x.ts.net/mcp.\n")
    assert ts_node.progress() == {**ts_node.progress(), "running": False, "done": True}


def test_start_setup_refuses_a_bad_name(monkeypatch, tmp_path):
    monkeypatch.setenv("TOWER_TS_DIR", str(tmp_path))
    assert ts_node.start_setup("Bad Name!")["ok"] is False
