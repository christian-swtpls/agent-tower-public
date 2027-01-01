import subprocess
import time

from agent_tower import home, inbox, store, sysinfo
from conftest import hook


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"})


def test_skills_and_changes_come_from_the_repos(tmp_path):
    p = sysinfo.Paths(home=tmp_path, base=tmp_path / "base")
    repo = p.seeds / "me__skills"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    for path, subject in (("README.md", "readme"), ("skills/pingme/SKILL.md", "pingme: new"),
                          ("skills/pingme/run.sh", "pingme: script"), ("seed/memory/x.md", "memory: x")):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(subject)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", subject)
    (p.claude / "skills").mkdir(parents=True)
    (p.claude / "skills" / "pingme").symlink_to(repo / "skills" / "pingme")
    [skill] = home.skill_changes(p, time.time())
    assert (skill["mark"], skill["skill"], skill["subject"], skill["source"]) == ("+", "pingme", "pingme: script",
                                                                                 "seed")
    changes = home.other_changes(p, time.time())
    assert [(c["source"], c["kind"], c["text"]) for c in changes] == [("seed", "memory", "memory: x"),
                                                                      ("seed", "commit", "readme")]


def test_seed_skills_under_seed_skills_are_listed_and_marked_seed(tmp_path):
    p = sysinfo.Paths(home=tmp_path, base=tmp_path / "base")
    seed, other = p.seeds / "team__team-seed", tmp_path / "work" / "backend"
    for repo, path in ((seed, "seed/skills/board/SKILL.md"), (other, ".claude/skills/db/SKILL.md")):
        (repo / path).parent.mkdir(parents=True)
        git(repo, "init", "-q")
        (repo / path).write_text("x")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", f"{path.split('/')[-2]}: new")
    (seed / "seed" / "CLAUDE.md").write_text("guide")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "guide: rules")
    (p.claude / "skills").mkdir(parents=True)
    (p.claude / "skills" / "board").symlink_to(seed / "seed" / "skills" / "board")
    (p.claude / "skills" / "db").symlink_to(other / ".claude" / "skills" / "db")
    rows = {r["skill"]: r["source"] for r in home.skill_changes(p, time.time())}
    assert rows == {"board": "seed", "db": "backend"}
    assert [(c["source"], c["text"]) for c in home.other_changes(p, time.time())] == [("seed", "guide: rules")]
    text = home.render(None, p, time.time(), network=False)
    assert "team-seed (whole team)" in text and "local = this machine only" in text


def test_tower_skills_take_their_history_from_the_code_checkout(tmp_path):
    p = sysinfo.Paths(home=tmp_path, base=tmp_path / "base")
    code, live = p.base / "code", p.base / "live"
    (code / "skills" / "delegate").mkdir(parents=True)
    git(code, "init", "-q")
    (code / "skills" / "delegate" / "SKILL.md").write_text("v1")
    git(code, "add", "-A")
    git(code, "commit", "-qm", "delegate: new")
    (code / "skills" / "delegate" / "SKILL.md").write_text("v2")
    git(code, "commit", "-qam", "delegate: only with a yes")
    (live / "skills" / "delegate").mkdir(parents=True)       # tower-update copies the code; no .git in live/
    (live / "skills" / "delegate" / "SKILL.md").write_text("v2")
    (p.claude / "skills").mkdir(parents=True)
    (p.claude / "skills" / "delegate").symlink_to(live / "skills" / "delegate")
    [skill] = home.skill_changes(p, time.time())
    assert (skill["mark"], skill["skill"], skill["subject"], skill["source"]) == ("+", "delegate",
                                                                                 "delegate: only with a yes", "tower")


def test_a_renamed_skill_shows_as_removed_and_added(tmp_path):
    p = sysinfo.Paths(home=tmp_path, base=tmp_path / "base")
    repo = p.seeds / "me__skills"
    (repo / "skills" / "plan").mkdir(parents=True)
    git(repo, "init", "-q")
    (repo / "skills" / "plan" / "SKILL.md").write_text("the plan pane skill, long enough to be seen as a rename\n" * 5)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan: new")
    git(repo, "mv", "skills/plan", "skills/side-plan")
    git(repo, "commit", "-qm", "plan becomes side-plan")
    (p.claude / "skills").mkdir(parents=True)
    (p.claude / "skills" / "side-plan").symlink_to(repo / "skills" / "side-plan")
    rows = {r["skill"]: r["mark"] for r in home.skill_changes(p, time.time())}
    assert rows == {"side-plan": "+", "plan": "×"}


def test_repos_show_branch_and_uncommitted_files(tmp_path):
    repo = tmp_path / "ws" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "a").write_text("x")
    assert home.repos([tmp_path / "ws"]) == [{"name": "proj", "branch": "main", "dirty": 1, "ahead": 0, "behind": 0}]


def test_home_lists_what_needs_you(conn, tmp_path, monkeypatch):
    store.ingest_hook(conn, hook("PermissionRequest", tool_name="Bash", tool_input={"command": "rm x"}), ts=1)
    conn.execute("UPDATE agents SET tmux_pane='%5' WHERE session_id='s1'")
    monkeypatch.setattr("agent_tower.home.live_panes", lambda: None)   # the faked panes are not in tmux
    monkeypatch.setattr("agent_tower.push.tab_of", lambda conn, key: {"name": "econ", "window": "@5"})
    text = home.render(conn, sysinfo.Paths(home=tmp_path, base=tmp_path), 61, network=False)
    assert "econ" in text and "Permission: rm x" in text and "1m" in text
    assert inbox.by_session(conn)["s1"]["open"]


def test_needs_you_leaves_out_closed_tabs(conn, monkeypatch):
    for sid, ts in (("open", 1), ("ended", 2), ("gone", 3), ("old", 4), ("new", 5), ("notab", 6)):
        store.ingest_hook(conn, hook("PermissionRequest", sid=sid, tool_name="Bash", tool_input={"command": sid}), ts=ts)
    key = {r["session_id"]: r["key"] for r in conn.execute("SELECT key, session_id FROM agents")}
    pane = {"open": "%1", "ended": "%2", "gone": "%3", "old": "%4", "new": "%4"}
    for sid, p in pane.items():
        conn.execute("UPDATE agents SET tmux_pane=?, started_at=? WHERE session_id=?",
                     (p, 100 if sid == "new" else 1, sid))
    conn.execute("UPDATE agents SET ended_at=9 WHERE session_id='ended'")
    windows = {"%1": "@1", "%2": "@2", "%4": "@4"}                       # %3: the tab was closed
    by_key = {key[sid]: windows.get(p) for sid, p in pane.items()}
    monkeypatch.setattr("agent_tower.home.live_panes", lambda: None)   # the faked panes are not in tmux
    monkeypatch.setattr("agent_tower.push.tab_of", lambda conn, k: {"name": k[:4], "window": by_key.get(k)}
                        if by_key.get(k) else {"name": k[:4]})
    got = {n["session_key"] for n in home.needs_you(conn)}
    # "old" lost its pane to "new" (tmux reused the id); "notab" never had one
    assert got == {key["open"], key["new"]}


def test_needs_you_leaves_out_patrol_tabs(conn, monkeypatch):
    for sid, ts in (("mine", 1), ("patrol", 2)):
        store.ingest_hook(conn, hook("PermissionRequest", sid=sid, tool_name="Bash", tool_input={"command": sid}), ts=ts)
    key = {r["session_id"]: r["key"] for r in conn.execute("SELECT key, session_id FROM agents")}
    conn.execute("UPDATE agents SET tmux_pane='%1' WHERE session_id='mine'")
    conn.execute("UPDATE agents SET tmux_pane='%2' WHERE session_id='patrol'")
    names = {key["mine"]: "econ", key["patrol"]: home.CLOCKS[0] + " slack-actions"}
    monkeypatch.setattr("agent_tower.home.live_panes", lambda: None)   # the faked panes are not in tmux
    monkeypatch.setattr("agent_tower.push.tab_of", lambda conn, k: {"name": names[k], "window": "@" + names[k][:1]})
    # a patrol's turns reach the user through its focusons, not Overview's Needs you
    assert [n["session_key"] for n in home.needs_you(conn)] == [key["mine"]]


def test_copies_of_seed_notes_are_not_local_and_local_notes_do_not_bury_the_seed(tmp_path):
    p = sysinfo.Paths(home=tmp_path, base=tmp_path / "base")
    seed = p.seeds / "team__team-seed"
    (seed / "seed" / "memory").mkdir(parents=True)
    git(seed, "init", "-q")
    (seed / "seed" / "memory" / "gate.md").write_text("the gate")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "memory: gate")
    mem = p.claude / "projects" / "-home-user-work" / "memory"
    mem.mkdir(parents=True)
    (mem / "gate.md").write_text("the gate")            # the tower's unedited copy
    for i in range(5):
        (mem / f"note{i}.md").write_text(str(i))
    rows = home.other_changes(p, time.time())
    assert sorted((r["source"], r["text"]) for r in rows) == [
        ("local", f"note{i}") for i in range(5)] + [("seed", "memory: gate")]
    text = home.render(None, p, time.time(), network=False)
    assert "memory: gate" in text and "+ 2 more local memory notes" in text


def test_home_as_json_has_every_section_and_survives_a_broken_one(cfg, monkeypatch):
    import json

    from agent_tower import home
    monkeypatch.setattr(home, "repos", lambda workspaces: 1 / 0)
    out = home.as_json(cfg, now=1_000_000.0)
    assert {"tower", "access", "subscriptions", "needs_you", "no_tab", "skills", "changes", "repos", "days"} <= set(out)
    assert out["repos"] is None and "repos: ZeroDivisionError" in out["errors"][0]
    json.dumps(out, default=str)


def test_sessions_without_a_tab_carry_what_resume_needs(conn, cfg):
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="c1", prompt="hi"), ts=1)
    store.ingest_hook(conn, hook("UserPromptSubmit", sid="x1", prompt="hi",
                                 transcript_path="/home/u/.codex/sessions/2026/12/13/rollout-x1.jsonl"), ts=2)
    rows = {r["id"]: r for r in home.no_tab(conn, cfg)}
    assert rows["c1"]["tool"] == "claude" and rows["x1"]["tool"] == "codex"
