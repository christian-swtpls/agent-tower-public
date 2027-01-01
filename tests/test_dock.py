"""The Tower's panels in OpenCode 2's dock: what `agent-tower dock` gives the page (dock.py), the RPC that runs it
(opencode2_plugin.js), and the GUI plugin that draws it (opencode2_gui/init.js) against a stand-in for OpenCode's host."""
import json
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from conftest import hook

from agent_tower import dagu, dock, drafts, opencode2, plan, questions, store, tabs

NODE = shutil.which("node")
SRC = Path(__file__).parent.parent / "src" / "agent_tower"
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
ASK = [{"title": "Deploy window", "question": "When?", "options": [{"label": "Tonight", "recommended": True}, "Later"]},
       {"title": "Notes", "question": "Anything else?"}]
DRAFT = {"title": "Reply to Jason", "to": "DM Jason", "text": "ship it"}


@pytest.fixture
def spawned():
    calls = []
    return calls, lambda *args: calls.append(args)


def test_state_has_the_sessions_questions_drafts_and_plan(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    empty = dock.state(conn, "s1")
    assert empty["questions"] is None and empty["drafts"] == [] and empty["plan"] is None
    set_id = questions.ask(conn, "s1", ASK)["id"]
    drafts.add(conn, "s1", [DRAFT])
    plan.set_plan(conn, "s1", [{"step": "Build it", "status": "now"}, {"step": "Ship it", "status": "todo"}], "test")
    s = dock.state(conn, "s1")
    assert s["questions"]["id"] == set_id and s["questions"]["state"] == "open" and len(s["questions"]["questions"]) == 2
    assert [d["title"] for d in s["drafts"]] == ["Reply to Jason"]
    assert [x["title"] for x in s["plan"]["steps"]] == ["Build it", "Ship it"] and s["plan"]["total"] == 2
    assert s["version"] != empty["version"] and dock.state(conn, "s1")["version"] == s["version"]
    assert dock.state(conn, "s2")["questions"] is None   # another session sees none of it


def test_actions_reach_the_tower_for_this_sessions_items_only(conn, spawned):
    calls, spawn = spawned
    set_id = questions.ask(conn, "s1", ASK)["id"]
    draft = drafts.add(conn, "s1", [DRAFT])["ids"][0]
    assert dock.act(conn, "s2", {"panel": "questions", "action": "dismiss", "id": set_id})["gone"]
    assert dock.act(conn, "s2", {"panel": "drafts", "action": "done", "id": draft})["gone"]
    assert not dock.act(conn, "s1", {"panel": "questions", "action": "dismiss", "id": "1"})["ok"]
    assert not dock.act(conn, "s1", {"panel": "elsewhere", "action": "dismiss", "id": set_id})["ok"]
    assert not dock.act(conn, "s1", None)["ok"]
    answers = [{"picked": [0]}, {"text": "all good"}]
    assert dock.act(conn, "s1", {"panel": "questions", "action": "send", "id": set_id, "answers": answers},
                    spawn=spawn)["ok"]
    assert questions.load(conn, set_id)["state"] == "answered" and calls
    assert dock.act(conn, "s1", {"panel": "drafts", "action": "done", "id": draft})["ok"]
    assert dock.state(conn, "s1")["drafts"] == []


@pytest.fixture
def tab(conn, monkeypatch):
    """Session s1 runs in pane %5 of window @2; pane %8 there asks for the user and shows a sign-in, as does %9 out of
    sight for @2; %6 in another window has a sign-in of its own."""
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    signin = json.dumps({"url": "https://accounts.example/device", "caption": "gcloud", "code": "AB-12", "paste": True})
    away = json.dumps({"url": "https://sso.example/", "window": "@2"})
    rows = {"%5": ("@2", "", "", ""), "%8": ("@2", "paste the code", "", signin), "%9": ("@7", "", "", away),
            "%6": ("@3", "", "", signin), "%4": ("@2", "", "Experiment", ""), "%3": ("@3", "", "Other tab", "")}
    calls = []

    def tmux(*args):
        if args[0] == "display":
            return "@2\n" if args[-2] == "%5" else ""
        if args[0] == "list-panes":
            listed = "".join(f"{p}\t{w}\t{t}\t{d}\t{r}\n" for p, (w, t, d, r) in rows.items())
            return listed + listed   # every window linked into a second session (grouped tabs): listed twice
        if args[0] == "capture-pane":
            return f"\x1b[1mE31\x1b[0m · 12:18\n\nC5 \x1b[32m+0.012\x1b[0m \x1b[2m+0.007\x1b[0m {'x' * 300}\n\n\n"
        calls.append(args)
        return ""
    monkeypatch.setattr(tabs, "tmux", tmux)
    return calls


def test_state_has_what_the_tab_waits_for_and_its_signins(conn, tab):
    s = dock.state(conn, "s1")
    assert s["needs"] == "paste the code"
    assert [(x["pane"], x.get("caption"), x["paste"]) for x in s["signins"]] == [("%8", "gcloud", True),
                                                                                 ("%9", None, False)]
    assert dock.state(conn, "s2")["signins"] == [] and dock.state(conn, "s2")["needs"] is None


def test_side_panes_of_the_tab_that_ask_for_the_dock_are_mirrored_with_their_colours(conn, tab):
    (mirror,) = dock.state(conn, "s1")["panes"]   # the other tab's marked pane is not this session's
    assert mirror["pane"] == "%4" and mirror["title"] == "Experiment"
    assert mirror["lines"][0] == [{"text": "E31", "bold": True}, {"text": " · 12:18"}]
    assert mirror["lines"][1] == [] and len(mirror["lines"]) == 3   # blank lines inside kept, trailing ones dropped
    row = mirror["lines"][2]
    assert row[1] == {"text": "+0.012", "color": "status-success"} and row[3] == {"text": "+0.007", "color": "text-weak"}
    assert sum(len(x["text"]) for x in row) == dock.PANE_COLS


def test_spans_follow_sgr_codes_and_drop_other_escapes():
    assert dock.spans("\x1b[31;1m-0.017\x1b[22m x\x1b[39m y") == [
        {"text": "-0.017", "color": "status-danger", "bold": True}, {"text": " x", "color": "status-danger"},
        {"text": " y"}]
    assert dock.OSC.sub("", "a\x1b]8;;http://x\x1b\\link\x1b]8;;\x1b\\ b\x1b[2K") == "alink b"


def test_needs_falls_back_to_the_blocker_then_what_the_agent_waits_for(conn):
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    conn.execute("UPDATE agents SET waiting_for='your go' WHERE key='s1'")
    assert dock.state(conn, "s1")["needs"] == "your go"
    conn.execute("INSERT INTO blockers(agent_key, description, created_at) VALUES ('s1', 'prod creds', 2)")
    assert dock.state(conn, "s1")["needs"] == "prod creds"


def test_signin_actions_type_only_into_this_sessions_signin(conn, tab):
    paste = {"panel": "signin", "action": "paste", "pane": "%8"}
    assert dock.act(conn, "s1", {**paste, "text": " 4/0Ab\ncd "})["ok"]
    assert tab == [("send-keys", "-t", "%8", "-l", "4/0Abcd"), ("send-keys", "-t", "%8", "Enter")]
    tab.clear()
    assert not dock.act(conn, "s1", {**paste, "text": "a\x03b"})["ok"]
    assert not dock.act(conn, "s1", {**paste, "pane": "%9", "text": "x"})["ok"]    # that one reads no code
    assert dock.act(conn, "s1", {**paste, "pane": "%6", "text": "x"})["gone"]     # another tab's
    assert dock.act(conn, "s2", {**paste, "text": "x"})["gone"]
    assert not dock.act(conn, "s1", {**paste, "pane": "%8; ls", "text": "x"})["ok"]
    assert tab == []
    assert dock.act(conn, "s1", {"panel": "signin", "action": "cancel", "pane": "%9"})["ok"]
    assert tab == [("send-keys", "-t", "%9", "C-c")]


def test_dagu_runs_beside_the_session_and_putting_one_away(conn, cfg, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_DAGU_URL", "http://127.0.0.1:18095/apps/18095")
    with closing(dagu.store_in(cfg.home)) as own:
        for dag, state in (("deploy", "waiting"), ("health", "failed")):
            own.execute("INSERT INTO dagu_panels(session_key,dag,opened_at,run_id,state,total,done,step,params) "
                        "VALUES ('s1',?,1,'r',?,4,2,'approve','ENV=prod')", (dag, state))
    runs = dock.state(conn, "s1", cfg.home)["dagu"]
    # newest first
    assert [(r["name"], r["state"], r["ended"]) for r in runs] == [("health ENV=prod", "failed", True),
                                                                    ("deploy ENV=prod", "waiting", False)]
    assert runs[1]["path"] == "/apps/18095/dags/deploy"
    assert not dock.act(conn, "s1", {"panel": "dagu", "action": "dismiss", "id": runs[1]["id"]}, home=cfg.home)["ok"]
    assert dock.act(conn, "s2", {"panel": "dagu", "action": "dismiss", "id": runs[0]["id"]}, home=cfg.home)["gone"]
    assert dock.act(conn, "s1", {"panel": "dagu", "action": "dismiss", "id": runs[0]["id"]}, home=cfg.home)["ok"]
    assert [r["name"] for r in dock.state(conn, "s1", cfg.home)["dagu"]] == ["deploy ENV=prod"]


def test_score_comes_from_the_projects_state_file(conn, tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
    import score_state
    monkeypatch.setattr(score_state, "CONFIG", tmp_path / "config.toml")   # no [score]: the default dir
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert dock.state(conn, "s1")["score"] is None
    (tmp_path / "state/tower-score").mkdir(parents=True)
    (tmp_path / "state/tower-score/s1.json").write_text(json.dumps(
        {"cards": {"CHR-1": {"score": 40, "col": "Building", "next": "wire it"}}, "beat": True, "idle_steps": 2}))
    sc = dock.state(conn, "s1")["score"]
    assert sc["total"] == 38 and sc["groups"][0]["cards"][0]["next"] == "wire it"


def test_a_state_call_marks_the_session_shown_in_the_dock(tmp_path):
    dock.seen(tmp_path, "ses_a", now=100)
    dock.seen(tmp_path, "ses_b", now=50)
    assert dock.shown(tmp_path, now=110) == {"ses_a"}
    assert dock.shown(tmp_path / "none", now=110) == set()


def test_the_config_names_the_dock_plugin_once_at_this_installs_path(tmp_path):
    opencode2.prepare()
    path = tmp_path / "two/config/opencode.jsonc"
    assert json.loads(path.read_text())["plugins"] == [str(opencode2.GUI)]
    config = json.loads(path.read_text())
    config["plugins"] = ["/old/checkout/agent_tower/opencode2_gui", "/mine/plugin"]
    path.write_text(json.dumps(config))
    opencode2.prepare()
    assert json.loads(path.read_text())["plugins"] == ["/mine/plugin", str(opencode2.GUI)]
    assert (opencode2.GUI / "plugin.toml").exists() and 'capabilities = ["server-rpc"]' in (
        opencode2.GUI / "plugin.toml").read_text()


RPC = """
import { DOCK_RPC, dockHandlers } from %(plugin)s
const ran = []
const h = dockHandlers(async (args, payload) => { ran.push([args, payload]); return args[1] === "state" ? '{"ok":true}' : "not json" })
const out = {
  methods: Object.keys(DOCK_RPC.methods),
  patterns: JSON.stringify(DOCK_RPC).includes("pattern"),
  state: await h.state({ session: "ses_abc" }),
  act: await h.act({ session: "ses_abc", action: { panel: "drafts" } }),
  bad: await h.state({ session: "ses_1; rm -rf /" }),
  ran,
}
console.log(JSON.stringify(out))
"""


@needs_node
def test_the_rpc_runs_the_tower_for_a_session_id_only():
    js = RPC % {"plugin": json.dumps((SRC / "opencode2_plugin.js").as_uri())}
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["methods"] == ["state", "act"] and not out["patterns"]   # OpenCode refuses `pattern` in RPC schemas
    assert out["state"] == {"ok": True} and out["act"]["ok"] is False and out["bad"]["ok"] is False
    assert out["ran"] == [[["dock", "state", "ses_abc"], {}], [["dock", "act", "ses_abc"], {"panel": "drafts"}]]


# The GUI plugin against a stand-in host: ui.* nodes are plain objects, the RPC answers from `answers`.
GUI = r"""
const Module = require("module")
const nodes = (kind) => (...args) => ({ kind, args })
const ui = new Proxy({}, { get: (_, k) => nodes(k) })
const panels = {}, pills = {}, rpc = [], opened = []
const answers = { state: %(state)s, act: { ok: true, text: "Done." } }
const signal = () => { let v = 0; const cbs = []; return { Fire: () => { v++; cbs.forEach((f) => f()) }, Version: () => v, Connect: (f) => cbs.push(f) } }
const editor = (t) => { const s = signal(); return { Text: () => t, SetText: (x) => { t = x; s.Fire() }, Version: s.Version, Changed: s } }
const ctx = {
  GetService: (n) => n === "Server"
    ? { RpcAsync: async (id, method, input) => { rpc.push([id, method, input]); return { ok: true, json: { output: answers[method] } } } }
    : { OpenPanel: (id) => opened.push(id), Narrow: () => false },
  CreateSignal: signal, CreateEditor: editor,
  AddPanel: (spec) => { panels[spec.id] = spec }, AddComposerPill: (spec) => { pills[spec.id] = spec },
}
const tasks = []
globalThis.task = { spawn: (f, ...a) => { const p = f(...a); if (a.length) tasks.push(p) }, wait: () => new Promise(() => {}) }
const real = Module._load
Module._load = (name, ...rest) => name === "@opencode/ui" ? ui
  : name === "@opencode/plugin" ? { defineWindow: (f) => f } : real(name, ...rest)
const setup = require(%(init)s)
setup(ctx)
const view = { Memo: (_, __, f) => f() }
const props = { sessionId: "ses_abc", width: 400 }
const text = (n) => JSON.stringify(n)
;(async () => {
  for (const id in pills) pills[id].show(props)   // the first look asks the Tower
  await Promise.all(tasks)
  const out = {
    panels: Object.fromEntries(Object.entries(panels).map(([id, p]) => [id, { mobile: p.mobile, body: text(p.render(view, props)) }])),
    enabled: Object.fromEntries(Object.entries(panels).filter(([, p]) => p.enabled).map(([id, p]) => [id, p.enabled("ses_abc")])),
    pills: Object.fromEntries(Object.entries(pills).map(([id, p]) => [id, p.show(props)])),
    rpc,
  }
  pills.questions.run()
  out.opened = opened
  console.log(JSON.stringify(out))
})()
"""


@needs_node
def test_a_session_with_nothing_open_offers_only_the_plan(conn):
    js = GUI % {"state": json.dumps(dock.state(conn, "ses_abc")), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    enabled = json.loads(r.stdout)["enabled"]
    assert "plan" not in enabled   # no has(): always offered, for its Start planning switch
    assert enabled["questions"] is False and enabled["drafts"] is False


@needs_node
def test_the_gui_plugin_draws_the_panels_and_pills_from_the_towers_state(conn):
    questions.ask(conn, "ses_abc", ASK)
    drafts.add(conn, "ses_abc", [DRAFT])
    state = dock.state(conn, "ses_abc")
    js = GUI % {"state": json.dumps(state), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert set(out["panels"]) == {"questions", "drafts", "plan", "signin", "dagu", "score", "panes", "browse"}
    # On a phone a panel replaces the chat ("drawer" stacked a second copy over it when opened from More).
    assert all(p["mobile"]["kind"] == "menu" for p in out["panels"].values())
    assert "Deploy window" in out["panels"]["questions"]["body"] and "Tonight" in out["panels"]["questions"]["body"]
    assert "questions-foot" in out["panels"]["questions"]["body"] and "Send answers" in out["panels"]["questions"]["body"]
    assert "0 of 2 answered" in out["panels"]["questions"]["body"]
    assert out["pills"]["plan"] is None and out["pills"]["panes"] is None   # no plan, no side pane
    assert "Reply to Jason" in out["panels"]["drafts"]["body"] and "No plan" in out["panels"]["plan"]["body"]
    assert out["pills"]["questions"]["label"] == "2 questions for you" and out["pills"]["drafts"]["label"] == "1 message draft"
    assert out["rpc"][0] == ["agent-tower", "state", {"session": "ses_abc"}] and out["opened"] == ["questions"]
    # only with something (Plan always: its Start planning switch); here a question set and a draft are open
    assert out["enabled"] == {"questions": True, "drafts": True, "signin": False, "dagu": False, "score": False,
                              "panes": False, "browse": False}
    assert out["pills"]["needs"] is None and out["pills"]["score"] is None
    for icon in ("question", "draft", "plan", "key", "flow", "score", "bell", "table"):
        assert (SRC / f"opencode2_gui/icons/{icon}.svg").exists()


@needs_node
def test_the_gui_plugin_offers_open_in_slack_before_the_draft_is_staged(conn):
    """A draft with a channel shows Open in Slack right away (it showed only once staged, with a link)."""
    drafts.add(conn, "ses_abc", [{**DRAFT, "slack_channel_id": "C0CR1PC4G48", "thread_ts": "1798466214.424339"},
                                 {**DRAFT, "title": "No channel"}])
    js = GUI % {"state": json.dumps(dock.state(conn, "ses_abc")), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    body = json.loads(r.stdout)["panels"]["drafts"]["body"]
    assert body.count("Open in Slack") == 1 and "app_redirect?channel=C0CR1PC4G48" in body


@needs_node
def test_the_gui_plugin_squeezes_a_wide_side_pane_and_offers_plan_and_pane_pills(conn):
    state = dock.state(conn, "ses_abc")
    # A table padded out to an 80-column terminal: too wide for a 400 pt panel at 10 pt.
    state["panes"] = [{"pane": "%1", "title": "Experiment", "lines": [
        [{"text": "arm" + " " * 21 + "nDCG@10" + " " * 35 + "vs ref"}],
        [{"text": "E44 seq+ctx" + " " * 13 + "0.2163" + " " * 36}, {"text": "+0.0062", "fg": "green"}],
        [{"text": " " * 80}]]}]
    state["plan"] = {"objective": "Roll out", "source": "agent_status_update · 07:24", "revision": None, "done": 1,
                     "total": 3, "worst": "blocked", "needs_you": False,
                     "steps": [{"title": "Dry run", "status": "done", "time": "8m", "note": None, "activity": None}]}
    state["dagu"] = [{"id": 3, "name": "ux", "state": "running", "done": 0, "total": 2, "step": "prep",
                      "path": "/apps/1/dags/ux", "ended": False}]
    js = GUI % {"state": json.dumps(state), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    body = out["panels"]["panes"]["body"]
    # Columns blank on every line are cut to two; the columns stay aligned.
    assert f'"arm{" " * 10}nDCG@10  vs ref"' in body and '"E44 seq+ctx  0.2163   "' in body and '"+0.0062"' in body
    assert out["pills"]["panes"]["label"] == "Experiment"
    assert out["pills"]["plan"] == {"label": "Plan 1/3", "title": "Plan: 1 of 3 steps done", "tone": "danger", "icon": "plan"}
    assert "updated 07:24" in out["panels"]["plan"]["body"] and "agent_status_update" not in out["panels"]["plan"]["body"]
    assert "Open in Dagu" in out["panels"]["dagu"]["body"] and "Now: prep" in out["panels"]["dagu"]["body"]


def test_a_dagu_run_step_by_step_its_log_and_the_users_answer(conn, cfg, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_DAGU_URL", "http://127.0.0.1:18095/apps/18095")
    node = lambda name, state, start=None, end=None, **step: {"statusLabel": state, "startedAt": start, "finishedAt": end,
                                                              "step": {"id": name, "name": name, **step}}
    now = {"statusLabel": "waiting", "params": "ENV=prod", "nodes": [
        node("build", "succeeded", "2026-12-25T10:00:00Z", "2026-12-25T10:00:30Z"),
        node("ok", "waiting", "2026-12-25T10:00:30Z", approval={"prompt": "Go?"}),
        node("ship", "not_started")]}
    before = {"dagRunId": "old", "params": "ENV=prod", "finishedAt": "2026-12-24T10:01:00Z", "nodes": [
        node("build", "succeeded", "2026-12-24T10:00:00Z", "2026-12-24T10:00:20Z"),
        node("ship", "succeeded", "2026-12-24T10:00:40Z", "2026-12-24T10:01:00Z")]}
    calls = []

    def api(path, body=None):
        calls.append((path, body))
        if path.startswith("/dags/deploy/dag-runs"):
            return {"dagRuns": [before]}
        if path.endswith("/log?tail=40"):
            return {"content": "built\n"}
        if path == "/dag-runs/deploy/r1":
            return {"dagRunDetails": now}
        return {}
    monkeypatch.setattr(dagu, "api", api)
    with closing(dagu.store_in(cfg.home)) as own:
        own.execute("INSERT INTO dagu_panels(session_key,dag,opened_at,run_id,state,total,done,step,params) "
                    "VALUES ('s1','deploy',1,'r1','waiting',3,1,'ok','ENV=prod')")
    run = dock.state(conn, "s1", cfg.home)["dagu"][0]
    assert [(x["name"], x["state"], x["took"], x["last"], x["asks"]) for x in run["steps"]] == [
        ("build", "succeeded", 30.0, 20.0, False), ("ok", "waiting", run["steps"][1]["took"], None, True),
        ("ship", "not_started", None, 20.0, False)]
    assert run["question"] == {"step": "ok", "name": "ok", "prompt": "Go?", "plain": True, "kind": "approval", "ready": True}
    act = lambda **a: dock.act(conn, "s1", {"panel": "dagu", "id": run["id"], **a}, home=cfg.home)
    assert act(action="log", step="build") == {"ok": True, "log": "built\n", "text": ""}
    assert act(action="log", step="ship")["text"] == "Not started yet."
    assert act(action="answer", step="build")["gone"]
    assert act(action="answer", step="ok")["ok"] and ("/dag-runs/deploy/r1/steps/ok/approve", {}) in calls
    assert act(action="stop")["ok"] and ("/dag-runs/deploy/r1/stop", {}) in calls
    assert dock.act(conn, "s2", {"panel": "dagu", "id": run["id"], "action": "stop"}, home=cfg.home)["gone"]
    now["statusLabel"] = "succeeded"   # an ended run is kept: Dagu is not asked again
    now["nodes"][1]["statusLabel"] = now["nodes"][2]["statusLabel"] = "succeeded"
    dagu.detail(cfg.home, "deploy", "r1")
    asked = len(calls)
    assert dagu.detail(cfg.home, "deploy", "r1")["question"] is None and len(calls) == asked
    assert dagu.detail(cfg.home, "deploy", "r1", "succeeded")["question"] is None and len(calls) == asked
    now["statusLabel"] = now["nodes"][2]["statusLabel"] = "running"   # retried: same run id, it runs again
    assert dagu.detail(cfg.home, "deploy", "r1", "running")["steps"][2]["state"] == "running" and len(calls) > asked


def test_dagus_empty_answer_to_an_action_is_no_error(monkeypatch):
    class Answer:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return self.body
    monkeypatch.setenv("AGENT_TOWER_DAGU_URL", "http://127.0.0.1:18095/apps/18095")
    monkeypatch.setattr(dagu.urllib.request, "urlopen", lambda req, timeout: Answer(b""))
    assert dagu.api("/dag-runs/d/r/stop", {}) == {}
    monkeypatch.setattr(dagu.urllib.request, "urlopen", lambda req, timeout: Answer(b'{"a": 1}'))
    assert dagu.api("/dags") == {"a": 1}


def test_a_signins_qr_code_is_text_in_half_blocks_light_on_the_dark_panel():
    from agent_tower import qrcode
    url = "https://github.com/login/device"
    lines = dock.qr_lines(url)
    m, q = qrcode.matrix(url), dock.QR_QUIET
    n = len(m) + 2 * q
    assert len(lines) == (n + 1) // 2 and {len(x) for x in lines} == {n}
    assert set(lines[0]) == {"█"}   # the quiet zone is light
    # module (row y, column x) of the code is dark exactly where the character leaves that half unlit
    for y in (0, 7, len(m) - 1):
        for x in range(len(m)):
            row, half = divmod(y + q, 2)
            c = lines[row][x + q]
            lit = c == "█" or c == ("▀" if half == 0 else "▄")
            assert lit is (not m[y][x])
    assert dock.qr_lines("x" * 4000) == []


def test_planning_is_off_by_default_and_the_plan_panel_turns_it_on_and_off(conn, monkeypatch):
    from agent_tower import messages
    monkeypatch.setenv("AGENT_TOWER_PLANNING", "0")
    delivered = []
    monkeypatch.setattr(messages, "_spawn", delivered.append)
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    assert store.register(conn, "s1", "ship it", ts=2)["planning"] is False
    steps = [{"step": "Build it", "status": "now"}, {"step": "Ship it", "status": "todo"}]
    answer = store.status_update(conn, "s1", plan_steps=steps, ts=3)
    assert answer["ok"] and "Planning is off" in answer["plan"]   # the agent learns it, and stops sending
    s = dock.state(conn, "s1")
    assert s["planning"] is False and s["plan"] is None   # not even the list made up from status reports

    assert dock.act(conn, "s1", {"panel": "plan", "action": "start"})["ok"]
    assert delivered == ["s1"]   # the agent is told to send its steps
    text = conn.execute("SELECT text FROM session_messages WHERE to_key='s1'").fetchone()["text"]
    assert "agent_status_update(plan=" in text
    assert "plan" not in store.status_update(conn, "s1", plan_steps=steps, ts=4)
    s = dock.state(conn, "s1")
    assert s["planning"] is True and [x["title"] for x in s["plan"]["steps"]] == ["Build it", "Ship it"]

    assert dock.act(conn, "s1", {"panel": "plan", "action": "stop"})["ok"]
    assert dock.state(conn, "s1")["plan"] is None
    assert conn.execute("SELECT count(*) FROM plans WHERE agent_key='s1'").fetchone()[0] == 0
    monkeypatch.setenv("AGENT_TOWER_PLANNING", "1")   # the tower's default on: a session switched off stays off
    assert dock.state(conn, "s1")["planning"] is False
    assert not dock.act(conn, "s1", {"panel": "plan", "action": "pause"})["ok"]


# ---------------------------------------------------------------- My Chrome (OpenCode Browse)

FAKE_BROWSE = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["BROWSE_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1:3] == ["status", "--json"]:
    print(open(os.environ["BROWSE_STATUS"]).read())
elif sys.argv[1] == "pair" and "--revoke" not in sys.argv:
    print("Pairing code: AB12-CD34\nOpen the Extensions menu ...")
    sys.exit(1)   # as browse does when nobody redeemed it within --wait-seconds
'''


@pytest.fixture
def browse(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "browse"
    exe.write_text(FAKE_BROWSE)
    exe.chmod(0o755)
    status = tmp_path / "status.json"
    log = tmp_path / "browse.log"
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("TOWER_BROWSE", "on")
    monkeypatch.setenv("BROWSE_STATUS", str(status))
    monkeypatch.setenv("BROWSE_LOG", str(log))
    monkeypatch.setenv("TOWER_BROWSE_ADDRESS", "devbox.tail.ts.net:19988")

    def set_status(connected, browsers=(), tabs=()):
        status.write_text(json.dumps({"connected": connected, "relay": {"endpoint": "http://127.0.0.1:19988"}, "extension": {
            "connected": connected, "pairingState": "paired" if connected else "not-seen", "browsers": list(browsers)},
            "tabs": list(tabs)}))
    calls = lambda: [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
    return set_status, calls


def test_my_chrome_is_offered_only_with_browse(conn, monkeypatch):
    assert dock.state(conn, "s1")["browse"] is None   # TOWER_BROWSE=off (conftest), or no browse on PATH


def test_my_chrome_pairs_shows_tabs_and_acts_through_browse(conn, tmp_path, browse):
    set_status, calls = browse
    set_status(False)
    b = dock.state(conn, "s1", tmp_path)["browse"]
    assert b["relay"] and not b["connected"] and b["pairing"] is None and b["address"] == "devbox.tail.ts.net:19988"
    assert b["port"] == 19988
    r = dock.act(conn, "s1", {"panel": "browse", "action": "pair"}, home=tmp_path)
    assert r["ok"] and r["code"] == "AB12-CD34"
    pairing = dock.state(conn, "s1", tmp_path)["browse"]["pairing"]
    assert pairing["code"] == "AB12-CD34" and pairing["minutes"] == 10
    # The code is used: a browser connects, and the code is no longer shown.
    set_status(True, browsers=[{"id": "b1", "name": "Chrome 159"}], tabs=[
        {"tab": 12, "title": "Amplitude", "url": "https://amplitude.com", "handoff": {"message": "Sign in, then Continue"}},
        {"tab": "work-mail", "title": "Mail", "busy": True},
        {"tab": 30, "title": "Sheets", "lent": True}])
    b = dock.state(conn, "s1", tmp_path)["browse"]
    assert b["connected"] and b["pairing"] is None and b["browsers"] == [{"id": "b1", "name": "Chrome 159", "connected": True}]
    assert [(t["id"], t["lent"], t["handoff"]) for t in b["tabs"]] == [
        ("12", False, "Sign in, then Continue"), ("work-mail", False, None), ("30", True, None)]
    for action, item in (("show", "12"), ("takeback", "30"), ("unpair", "b1"), ("close", "all")):
        assert dock.act(conn, "s1", {"panel": "browse", "action": action, "id": item}, home=tmp_path)["ok"]
    ran = [c for c in calls() if c[:2] != ["status", "--json"]]
    assert ran == [["pair", "--wait-seconds", "0"], ["show", "12"],
                   ["tabs", "--json", json.dumps({"action": "close", "tab": "30"})], ["pair", "--revoke", "b1"],
                   ["tabs", "--json", json.dumps({"action": "close", "tabs": ["12", "work-mail"]})]]   # never the lent one
    # Nothing but ids reaches browse's command line.
    assert not dock.act(conn, "s1", {"panel": "browse", "action": "show", "id": "--help"}, home=tmp_path)["ok"]
    assert not dock.act(conn, "s1", {"panel": "browse", "action": "unpair", "id": 5}, home=tmp_path)["ok"]


@needs_node
def test_the_gui_plugin_draws_my_chrome_in_its_three_states_and_a_pill_for_a_handoff(conn):
    base = dock.state(conn, "ses_abc")
    blank = {"relay": True, "port": 19989, "connected": False, "browsers": [], "tabs": [], "pairing": None, "address": None,
             "store": dock.BROWSE_STORE}
    looks = {
        "setup": blank,
        "pairing": {**blank, "pairing": {"code": "AB12-CD34", "expires": 1798200000, "minutes": 7}, "address": "devbox:19988"},
        "connected": {**blank, "connected": True, "browsers": [{"id": "b1", "name": "Chrome 159", "connected": True}],
                      "tabs": [{"id": "12", "title": "Amplitude", "url": "", "lent": False, "busy": False,
                                "handoff": "Sign in, then Continue"},
                               {"id": "30", "title": "Sheets", "url": "", "lent": True, "busy": False, "handoff": None}]},
    }
    out = {}
    for name, b in looks.items():
        js = GUI % {"state": json.dumps({**base, "browse": b}), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        out[name] = json.loads(r.stdout)
    assert "Pair my Chrome" in out["setup"]["panels"]["browse"]["body"]
    assert "tailscale serve --bg --tcp 19989 tcp://127.0.0.1:19989" in out["setup"]["panels"]["browse"]["body"]
    assert out["setup"]["enabled"]["browse"] is True and out["setup"]["pills"]["browse"] is None
    assert all(w in out["pairing"]["panels"]["browse"]["body"] for w in ("AB12-CD34", "devbox:19988", "valid for 7 more min"))
    assert out["pairing"]["panels"]["browse"]["body"].count('"icon":"copy"') == 2   # the code and the address
    body = out["connected"]["panels"]["browse"]["body"]
    assert all(w in body for w in ("Chrome 159", "Unpair", "waiting for you", "Show", "Take back", "Close all"))
    assert out["connected"]["pills"]["browse"]["label"] == "Your Chrome waits for you"
    assert (SRC / "opencode2_gui/icons/globe.svg").exists()


def test_my_chrome_takes_the_address_from_a_file_when_the_env_has_none(conn, tmp_path, browse, monkeypatch):
    set_status, _ = browse
    set_status(False)
    monkeypatch.delenv("TOWER_BROWSE_ADDRESS")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert dock.state(conn, "s1", tmp_path)["browse"]["address"] is None
    (tmp_path / ".config/agent-tower").mkdir(parents=True)
    (tmp_path / ".config/agent-tower/browse-address").write_text("box.tail.ts.net:19988\n")
    assert dock.state(conn, "s1", tmp_path)["browse"]["address"] == "box.tail.ts.net:19988"


def test_my_chrome_names_what_stands_in_the_way_with_its_fix(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    ok = {"relay": True, "port": 19988, "connected": True, "address": "box:19988", "compatible": True}
    assert dock.browse_problems(ok) == []
    assert "isn't running" in dock.browse_problems({"relay": False})[0]
    # the outside port differs: the extension's pairing proof names it, so every code is refused
    assert "port 19981 but the relay listens on 19988" in dock.browse_problems({**ok, "address": "box:19981"})[0]
    assert "No relay address" in dock.browse_problems({**ok, "address": None})[0]
    skew = dock.browse_problems({**ok, "compatible": False, "versions": {"relay": "0.5.2", "extension": "0.7.0"},
                                 "next_step": "Update browse in the tower."})
    assert "(0.7.0)" in skew[0] and "Update browse" in skew[0]
    # a refused pairing, until a later pairing or connection, and only while recent
    log = tmp_path / "browse/logs/relay.log"
    log.parent.mkdir(parents=True)
    log.write_text('2026-12-25T15:32:41.594Z extension.rejected reason="wrong pairing code" exhausted=false\n')
    at = 1798212761.594
    found = dock.browse_problems({**ok, "connected": False}, now=at + 60)
    assert found and "15:32 UTC: wrong pairing code" in found[0] and "same port" in found[0]
    assert dock.browse_problems({**ok, "connected": False}, now=at + 7200) == []
    log.write_text(log.read_text() + "2026-12-25T15:51:04.338Z extension.paired profile=browse\n")
    assert dock.browse_problems({**ok, "connected": False}, now=at + 60) == []


@needs_node
def test_the_gui_plugin_shows_my_chromes_problems_above_each_state(conn):
    base = dock.state(conn, "ses_abc")
    b = {"relay": True, "port": 19988, "connected": False, "browsers": [], "tabs": [], "pairing": None,
         "address": "box:19981", "store": dock.BROWSE_STORE, "problems": ["The address uses port 19981 but …"]}
    js = GUI % {"state": json.dumps({**base, "browse": b}), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    body = json.loads(r.stdout)["panels"]["browse"]["body"]
    assert "The address uses port 19981 but" in body and "status-warning" in body


def test_the_same_signin_started_twice_shows_once_and_cancel_ends_both(conn, monkeypatch):
    store.ingest_hook(conn, hook("SessionStart"), ctx={"tmux_pane": "%5"}, ts=1)
    old = json.dumps({"url": "https://example.com/device", "caption": "demo", "since": 100, "window": "@2"})
    new = json.dumps({"url": "https://example.com/device", "caption": "demo", "since": 200, "window": "@2"})
    rows = {"%5": ("@2", ""), "%11": ("@9", old), "%12": ("@9", new)}
    calls = []

    def tmux(*args):
        if args[0] == "display":
            return "@2\n"
        if args[0] == "list-panes":
            return "".join(f"{p}\t{w}\t\t\t{r}\n" for p, (w, r) in rows.items())
        calls.append(args)
        return ""
    monkeypatch.setattr(tabs, "tmux", tmux)
    (shown,) = dock.state(conn, "s1")["signins"]
    assert shown["pane"] == "%12" and shown["also"] == ["%11"]   # the newest, the older one behind it
    assert dock.act(conn, "s1", {"panel": "signin", "action": "cancel", "pane": "%12"})["ok"]
    assert calls == [("send-keys", "-t", "%12", "C-c"), ("send-keys", "-t", "%11", "C-c")]


def test_score_line_reads_the_step_line_at_even_ticks():
    now = 100_000.0
    to = now // dock._score_round(24) * dock._score_round(24)
    start = to - 24 * 3600
    line = dock._score_line([[start - 50, 10], [start + 12 * 3600, 40], [now - 10, 55]], 24, now=now)
    assert line["from"] == int(start) and line["to"] == int(to)
    v = line["values"]
    assert len(v) == dock.SCORE_TICKS + 1
    assert v[0] == 10 and v[dock.SCORE_TICKS // 2 - 1] == 10 and v[dock.SCORE_TICKS // 2] == 40
    assert v[-1] == 55   # a change after the rounded end still shows as now
    assert dock._score_line([], 24, now=now) is None


def test_score_line_per_range():
    now = 1_000_000.0
    series = [[now - 3 * 86400, 5], [now - 3 * 3600, 20], [now - 1800, 30]]
    one, six, week = (dock._score_line(series, h, now=now) for h in (1, 6, 168))
    assert one["to"] - one["from"] == 3600 and one["values"][0] == 20 and one["values"][-1] == 30
    assert six["values"][0] == 5 and six["values"][-1] == 30
    assert week["values"][0] == 5 and week["to"] % 1800 == 0


def test_done_in_the_plan_panel_clears_what_the_agent_waits_for_and_tells_it(conn, monkeypatch):
    """The "Needs you" pill opens the Plan panel; its Done resolves the blocker, clears waiting_for, tells the agent."""
    from agent_tower import messages
    delivered = []
    monkeypatch.setattr(messages, "_spawn", delivered.append)
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    assert dock.act(conn, "s1", {"panel": "plan", "action": "done"})["gone"]   # nothing waits
    conn.execute("UPDATE agents SET waiting_for='your go' WHERE key='s1'")
    store.add_blocker(conn, "s1", "Alessio to grant the secrets", ts=2)
    s = dock.state(conn, "s1")
    assert s["needs"] == "Alessio to grant the secrets" and s["needs_pane"] is False
    # The agent changed it after the card was drawn: nothing clears.
    stale = dock.act(conn, "s1", {"panel": "plan", "action": "done", "need": "an older need"})
    assert stale["gone"] and dock.state(conn, "s1")["needs"] == "Alessio to grant the secrets" and delivered == []
    assert dock.act(conn, "s1", {"panel": "plan", "action": "done", "need": "Alessio to grant the secrets"})["ok"]
    assert delivered == ["s1"]
    text = conn.execute("SELECT text FROM session_messages WHERE to_key='s1'").fetchone()["text"]
    assert "Alessio to grant the secrets" in text and "marked" in text
    # Only what the card showed: the agent's waiting_for is next, and Done on it clears it.
    assert dock.state(conn, "s1")["needs"] == "your go"
    assert dock.act(conn, "s1", {"panel": "plan", "action": "done", "need": "your go"})["ok"]
    assert dock.state(conn, "s1")["needs"] is None


@needs_node
def test_the_plan_panel_says_what_the_session_needs_even_with_planning_off(conn, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_PLANNING", "0")
    store.ingest_hook(conn, hook("SessionStart", "ses_abc"), ts=1)
    conn.execute("UPDATE agents SET waiting_for='Alessio (Owner) to grant the two secrets' WHERE key='ses_abc'")
    state = dock.state(conn, "ses_abc")
    assert state["planning"] is False
    js = GUI % {"state": json.dumps(state), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    body = out["panels"]["plan"]["body"]
    assert out["pills"]["needs"]["icon"] == "bell"
    assert "Alessio (Owner) to grant the two secrets" in body and "needsdone" in body and "Planning is off" in body
    # A pane asks as well: both show, Done only for the agent's own need.
    state.update(needs="paste the code", needs_pane=True)
    js = GUI % {"state": json.dumps(state), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    body = json.loads(r.stdout)["panels"]["plan"]["body"]
    assert "paste the code" in body and "answer it there" in body and "Alessio (Owner)" in body and "needsdone" in body
    state.update(agent_needs=None)   # only the pane: no Done
    js = GUI % {"state": json.dumps(state), "init": json.dumps(str(SRC / "opencode2_gui/init.js"))}
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert "needsdone" not in json.loads(r.stdout)["panels"]["plan"]["body"]


def test_done_on_a_status_only_block_leaves_the_tab_unblocked(conn, monkeypatch):
    from agent_tower import messages
    monkeypatch.setattr(messages, "_spawn", lambda key: None)
    store.ingest_hook(conn, hook("SessionStart"), ts=1)
    store.status_update(conn, "s1", status="blocked", waiting_for="your go", ts=2)
    assert dock.act(conn, "s1", {"panel": "plan", "action": "done", "need": "your go"})["ok"]
    row = conn.execute("SELECT waiting_for, reported_status FROM agents WHERE key='s1'").fetchone()
    assert row["waiting_for"] is None and row["reported_status"] == "working"
