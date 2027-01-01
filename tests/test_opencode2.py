"""OpenCode 2 in a tab (opencode2.py) and its page (opencode2_page.js), against stand-ins for OpenCode and tmux."""
import hashlib
import json
import re
import shutil
import sqlite3
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_tower import opencode2, opencode_launch

ROOT = Path(__file__).parent.parent
NODE = shutil.which("node")


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_OPENCODE2_HOME", str(tmp_path / "two"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AGENT_TOWER_OPENCODE", raising=False)


def program(tmp_path, text="#!/bin/sh\n"):
    path = tmp_path / "two/app/bin/opencode"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def test_the_image_installs_the_version_the_plugin_was_checked_on():
    docker = (ROOT / "docker/Dockerfile").read_text()
    assert re.search(r"^ARG OPENCODE2_VERSION=(.+)$", docker, re.M).group(1) == opencode2.VERSION


def test_which_opencode_a_tab_gets(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(opencode2, "main", lambda args: ran.append(args) or 0)
    monkeypatch.setattr(opencode_launch.os, "execvpe", lambda *a: ran.append("1.x"))
    monkeypatch.setattr(shutil, "which", lambda name, **k: "/usr/bin/opencode" if name == "opencode" else None)
    opencode_launch.main([])
    assert opencode_launch.main(["--tower-take"]) == 1   # no OpenCode 2: no spare, and nothing is started
    program(tmp_path)
    opencode_launch.main(["--prompt=x"])
    monkeypatch.setattr(opencode2, "has_session", lambda sid: sid == "ses_new")
    opencode_launch.main(["-s", "ses_new"])
    opencode_launch.main(["-s", "ses_old"])   # a session only 1.x has
    monkeypatch.setenv("AGENT_TOWER_OPENCODE", "1")
    opencode_launch.main([])
    assert ran == ["1.x", ["--prompt=x"], ["-s", "ses_new"], "1.x", "1.x"]


def test_an_image_path_in_the_first_prompt_goes_in_as_an_attachment(tmp_path, monkeypatch):
    shot = tmp_path / "paste-1.png"
    shot.write_bytes(b"\x89PNG")
    sent = []
    monkeypatch.setattr(opencode2, "models_loaded", lambda api, folder: True)
    prompt = f"fix this {shot} and {shot} - not {tmp_path / 'gone.png'} nor a.png"
    opencode2.send_prompt(lambda path, body: sent.append((path, body)), "ses_1", str(tmp_path), prompt)
    assert sent == [("/api/session/ses_1/prompt",
                     {"text": prompt, "files": [{"uri": shot.as_uri(), "name": "paste-1.png"}]})]
    sent.clear()
    opencode2.send_prompt(lambda path, body: sent.append((path, body)), "ses_1", str(tmp_path), "no image")
    assert sent == [("/api/session/ses_1/prompt", {"text": "no image"})]


def test_1x_started_from_an_opencode_2_tab_stays_off_its_database():
    env = opencode_launch.launch([], {"AGENT_TOWER_OPENCODE_SESSION": "ses_a", "OPENCODE_DB": "/two.db", "PATH": "/bin"})[1]
    assert "OPENCODE_DB" not in env and env["PATH"] == "/bin"


def test_the_towers_flags_and_everything_else():
    assert opencode2.parse(["--model", "a/b", "--prompt=- one\n- two"]) == {"model": "a/b", "prompt": "- one\n- two"}
    assert opencode2.parse(["-s", "ses_1"]) == {"session": "ses_1"} and opencode2.parse([]) == {}
    assert opencode2.parse(["auth", "login"]) is None and opencode2.parse(["-c"]) is None


def test_the_config_is_written_once_and_then_the_users(tmp_path, monkeypatch):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/.credentials.json").write_text("{}")
    opencode2.prepare()
    path = tmp_path / "two/config/opencode.jsonc"
    config = json.loads(path.read_text())
    assert config["model"] == "claude-agent/opus" and config["mcp"]["servers"]["agent-tower"]["codemode"] is False
    rules = config["permissions"]
    assert rules[0] == {"action": "external_directory", "resource": "*", "effect": "ask"}   # the last match wins
    assert {"action": "external_directory", "resource": f"{tmp_path}/work/*", "effect": "allow"} in rules
    path.write_text(json.dumps({"model": "mine", "mcp": {"servers": {"agent-tower": {"disabled": True}}}}))
    opencode2.prepare()
    config = json.loads(path.read_text())
    assert config["model"] == "mine" and config["mcp"]["servers"]["agent-tower"] == {"disabled": True} and "permissions" not in config
    path.write_text("{ // my notes\n}")
    opencode2.prepare()
    assert path.read_text() == "{ // my notes\n}"
    assert str(opencode2.PLUGIN) in (tmp_path / "two/config/plugins/agent-tower.js").read_text()


def test_browse_is_one_of_the_towers_servers_when_it_is_installed(monkeypatch):
    monkeypatch.setattr(opencode2.shutil, "which", lambda name: f"/usr/local/bin/{name}" if name == "browse" else None)
    assert opencode2.servers()["browse"] == {"type": "local", "command": ["browse", "mcp"]}
    monkeypatch.setattr(opencode2.shutil, "which", lambda name: None)
    assert "browse" not in opencode2.servers()


def test_the_claude_only_skills_are_the_plugins():
    plugin = (ROOT / "src/agent_tower/opencode_plugin.js").read_text()
    listed = re.search(r"CLAUDE_ONLY_SKILLS = \[(.*?)\]", plugin, re.S).group(1)
    assert set(re.findall(r'"([^"]+)"', listed)) == opencode2.CLAUDE_ONLY_SKILLS


def test_every_skill_gets_a_slash_command_as_in_claude_code(tmp_path):
    skills = tmp_path / ".claude/skills"
    for name, front in {"questions": "name: questions\ndescription: Send the user every open decision. Use when x.",
                        "morning": "description: claude.ai only", "plain": "name: plain", "mine": "description: m",
                        "Bad Name": "description: b"}.items():
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\n{front}\n---\nbody\n")
    commands = tmp_path / "two/config/commands"
    commands.mkdir(parents=True)
    (commands / "mine.md").write_text("my own\n")
    opencode2.prepare()
    assert sorted(p.name for p in commands.iterdir()) == ["mine.md", "plain.md", "questions.md"]
    text = (commands / "questions.md").read_text()
    assert 'description: "Send the user every open decision."' in text and "`questions` skill" in text
    assert "description" not in (commands / "plain.md").read_text() and (commands / "mine.md").read_text() == "my own\n"
    shutil.rmtree(skills / "plain")
    opencode2.prepare()   # its skill is gone: so is our command
    assert sorted(p.name for p in commands.iterdir()) == ["mine.md", "questions.md"]


def test_the_first_start_copies_1xs_sessions_and_leaves_them_alone(tmp_path):
    old = tmp_path / "data/opencode/opencode.db"
    old.parent.mkdir(parents=True)
    with sqlite3.connect(old) as db:
        db.execute("CREATE TABLE session (id)")
        db.execute("INSERT INTO session VALUES ('ses_a')")
    assert opencode2.has_session("ses_a") and not opencode2.has_session("ses_b")
    opencode2.prepare()
    with sqlite3.connect(opencode2.database()) as db:   # as OpenCode 2 does when it opens the copy
        db.execute("ALTER TABLE session RENAME TO session_v2")
        db.execute("INSERT INTO session_v2 VALUES ('ses_c')")
    with sqlite3.connect(old) as db:
        db.execute("INSERT INTO session VALUES ('ses_later')")
    opencode2.prepare()   # not copied again
    assert opencode2.has_session("ses_a") and opencode2.has_session("ses_c") and not opencode2.has_session("ses_later")


def test_only_opencodes_own_folders_move():
    env = opencode2.environment("pw")
    assert env["OPENCODE_DB"].endswith("two/opencode.db") and env["OPENCODE_PASSWORD"] == "pw"
    assert "XDG_CONFIG_HOME" not in env   # git, gh and gcloud look there too


class Tab:
    """A spare on offer, and what take() does with tmux and OpenCode."""

    def __init__(self, tmp_path, monkeypatch, stamp=None):
        program(tmp_path)
        opencode2.spares().mkdir(parents=True)
        self.offer = opencode2.spares() / "7.json"
        self.offer.write_text(json.dumps({"url": "http://x", "password": "p", "page": "/apps/5000/?token=t", "pane": "%7",
                                          "stamp": stamp or opencode2.stamp()}))
        self.tmux, self.asked, self.killed = [], [], []
        monkeypatch.setattr(opencode2, "tmux", lambda *a: self.tmux.append(a) or "@7")
        monkeypatch.setattr(opencode2, "new_session", lambda api, *a: self.asked.append(a) or "ses_n")
        monkeypatch.setattr(opencode2.subprocess, "run", lambda args, **k: self.killed.append(args))


WISH = {"tmux": "main", "after": "=main:@1", "folder": "/w", "label": "pay", "title": "Pay", "prompt": "Go", "model": None, "view": "web"}


def test_a_tab_takes_the_spare(tmp_path, monkeypatch, capsys):
    tab = Tab(tmp_path, monkeypatch)
    assert opencode2.take(WISH) == 0 and capsys.readouterr().out == "@7\n"
    assert tab.asked == [("/w", "Pay", None)] and not tab.killed
    assert json.loads((opencode2.spares() / "7.go").read_text()) == {"session": "ses_n", "folder": "/w", "prompt": "Go"}
    said = [" ".join(call) for call in tab.tmux]
    assert any("@web_beside page" in s and "@web /apps/5000/?token=t&session=ses_n" in s for s in said)
    assert any("move-window -a -s @7 -t =main:@1" in s and "select-window -t =main:@7" in s for s in said)
    assert opencode2.take(WISH) == 1   # there was one


def test_a_spare_from_before_an_update_is_closed_not_used(tmp_path, monkeypatch, capsys):
    tab = Tab(tmp_path, monkeypatch, stamp="old")
    assert opencode2.take(WISH) == 1 and capsys.readouterr().out == ""
    assert tab.killed == [["tmux", "kill-pane", "-t", "%7"]] and not list(opencode2.spares().iterdir())


SERVER = """#!%s
import json, sys, signal
from http.server import BaseHTTPRequestHandler, HTTPServer
signal.signal(signal.SIGTERM, lambda *_: (open(%r, "w").write("asked to stop"), sys.exit()))
class H(BaseHTTPRequestHandler):
    def answer(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        data = {"id": "ses_new"} if self.command == "POST" else []
        body = json.dumps({"data": data}).encode()
        self.send_response(200 if self.headers["authorization"].startswith("Basic ") else 401); self.end_headers(); self.wfile.write(body)
    do_GET = do_POST = answer
    def log_message(self, *a): pass
if sys.argv[1] == "serve": HTTPServer(("127.0.0.1", int(sys.argv[-1])), H).serve_forever()
print(json.dumps(sys.argv[1:]))   # the terminal client
"""


def test_a_whole_tab_starts_and_leaves_nothing(tmp_path):
    ended = tmp_path / "ended"
    program(tmp_path, SERVER % (sys.executable, str(ended)))
    code = "import sys; from agent_tower import opencode2 as o; sys.exit(o.main([]))"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(ROOT / "src"),
           "AGENT_TOWER_OPENCODE2_HOME": str(tmp_path / "two")}
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    client = json.loads(done.stdout.splitlines()[-1])
    assert client[0] == "--server" and client[2:] == ["-s", "ses_new"], done.stderr
    for _ in range(100):
        if ended.exists() and ended.read_text():
            break
        time.sleep(0.1)
    assert ended.read_text() == "asked to stop"


def test_a_server_that_fails_says_why(tmp_path):
    program(tmp_path, "#!/bin/sh\necho 'bad config' >&2; exit 3\n")
    code = "import sys; from agent_tower import opencode2 as o; sys.exit(o.main([]))"
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=60, env={
        "PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(ROOT / "src"),
        "AGENT_TOWER_OPENCODE2_HOME": str(tmp_path / "two")})
    assert done.returncode == 1 and "bad config" in done.stderr


PAGE = """
import { createServer } from "node:http"
import { startPage } from %s
const seen = []
const up = createServer((req, res) => {
  seen.push([req.method, req.url, req.headers.authorization, req.headers.cookie ?? null])
  if (/^\/(\?|$)/.test(req.url)) return res.writeHead(200, { "content-type": "text/html" }).end('<meta charset="utf-8"><script src="app.js?v=abc"></script>')
  if (req.url === "/api/plugin/gui?id=opencode2_gui&include=files") return res.end(JSON.stringify({ data: { files: [
    { path: "init.js", content: "x" }, { path: "plugin.toml", content: "y" }] } }))
  if (req.url.startsWith("/api/session/")) return res.end(JSON.stringify({ data: [{ type: "user", text: "hi" }] }))
  res.writeHead(200, { "content-type": "application/wasm" }).end("bytes")
})
await new Promise((r) => up.listen(0, "127.0.0.1", r))
const free = createServer(); await new Promise((r) => free.listen(0, "127.0.0.1", r)); const assetsPort = free.address().port
await new Promise((r) => free.close(r))
const target = `http://127.0.0.1:${up.address().port}`
let listening = 0
const page = await startPage({ target, password: "secret-pw", secret: "s", assetsPort, onListening: () => listening++ })
const other = await startPage({ target, password: "secret-pw", secret: "other tower", assetsPort })
await new Promise((r) => setTimeout(r, 100))
const at = (p, path, headers = {}) => fetch(`http://127.0.0.1:${p.port}/apps/${p.port}${path}`, { headers, redirect: "manual" })
const out = {}
out.stranger = (await at(page, "/")).status
const first = await fetch(`http://127.0.0.1:${page.port}${page.path}&session=ses_1`)
out.first = first.status; out.html = await first.text(); out.cookie = first.headers.get("set-cookie")
const cookie = { cookie: out.cookie.split(";")[0] }
await at(page, "/api/thing?x=1", cookie); out.thing = seen.at(-1)
out.listeningBefore = listening
await at(page, "/api/event?directory=x", cookie); await at(page, "/api/event", cookie); out.listening = listening
const big = await at(page, "/app_bg.wasm?v=abc", cookie)
out.big = [big.status, big.headers.get("location")]; out.assetsPort = assetsPort
const got = await fetch(`http://127.0.0.1:${assetsPort}/apps/${assetsPort}/app_bg.wasm?v=abc`)
out.got = [got.status, got.headers.get("cache-control"), await got.text()]
out.notShared = (await fetch(`http://127.0.0.1:${assetsPort}/apps/${assetsPort}/api/session/ses_1/message`)).status
const theirs = await fetch(`http://127.0.0.1:${other.port}${other.path}`)
out.distrusts = (await at(other, "/app_bg.wasm?v=abc", { cookie: theirs.headers.get("set-cookie").split(";")[0] })).status
out.preview = await (await at(page, "/__tower/preview?session=ses_1", cookie)).json()
out.badPreview = (await at(page, "/__tower/preview?session=../x", cookie)).status
out.tools = (await (await at(page, "/__tower/tools.js", cookie)).text()).includes("SpeechRecognition")
out.inner = await (await at(page, "/?session=ses_1&inner=1", cookie)).text()
out.darkJs = await (await at(page, "/__tower/dark.js", cookie)).text()
out.dark = out.darkJs.includes("prefers-color-scheme"); out.port = page.port
console.log(JSON.stringify(out)); process.exit()
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_page_lets_its_tab_in_and_shares_the_big_files():
    js = PAGE % json.dumps(opencode2.PAGE.as_uri())
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["stranger"] == 401 and out["first"] == 200
    assert "session=ses_1&amp;inner=1" in out["html"] and "token" not in out["html"] and "secret-pw" not in out["html"]
    assert "HttpOnly" in out["cookie"] and "SameSite=Strict" in out["cookie"]
    method, url, auth, cookie = out["thing"]
    assert (method, url, cookie) == ("GET", "/api/thing?x=1", None) and auth.startswith("Basic ")
    assert (out["listeningBefore"], out["listening"]) == (0, 1)   # once, when its event stream opens
    assert out["big"] == [307, f"/apps/{out['assetsPort']}/app_bg.wasm?v=abc"]
    assert out["got"] == [200, "private, max-age=31536000, immutable", "bytes"] and out["notShared"] == 404
    assert out["distrusts"] == 200   # a program it can't trust holds the port: it serves the file itself
    assert out["preview"] == {"messages": [{"from": "user", "text": "hi"}]} and out["badPreview"] == 400 and out["tools"]
    # Always dark: its own page loads dark.js before anything of OpenCode's.
    assert out["inner"] == '<meta charset="utf-8"><script src="__tower/dark.js"></script><script src="app.js?v=abc"></script>'
    assert out["dark"]
    # The Tower's dock plugin is trusted for this page's address and these files, without OpenCode's dialog.
    want = hashlib.sha256(b"init.js\0x\0plugin.toml\0y\0").hexdigest()
    assert f'location.origin + "/apps/{out["port"]}/agent-tower-dock", "{want}")' in out["darkJs"]
    # OpenCode's sound effects start off in a browser that has no OpenCode settings yet, and never override a choice.
    assert 'if (!localStorage.getItem(k))' in out["darkJs"] and '\\"agentEnabled\\":false' in out["darkJs"]


def test_a_new_tab_tries_a_fresh_server_when_the_first_never_answers(monkeypatch, tmp_path):
    import os as _os
    import signal as _signal
    from agent_tower import opencode2 as o

    class Proc:
        def poll(self):
            return None

    starts, sent, stopped, readies = [], [], [], []
    monkeypatch.setattr(o, "start", lambda folder, env, log: (starts.append(1), Proc(), None,
                                                             {"url": "u", "password": "p", "page": None})[1:])
    monkeypatch.setattr(o, "connect_claude", lambda api, folder: None)
    monkeypatch.setattr(o, "stop", lambda *procs: stopped.append(procs))
    monkeypatch.setattr(o, "hide_page", lambda *a: None)
    monkeypatch.setattr(o, "models_loaded", lambda *a: True)
    monkeypatch.setattr(o, "save_models", lambda *a: None)
    monkeypatch.setattr(o, "gone", lambda *a: True)
    monkeypatch.setattr(o, "warn", lambda *a: None)
    monkeypatch.setattr(o, "send_prompt", lambda api, session, folder, prompt: sent.append((session, folder, prompt)))
    monkeypatch.setattr(_signal, "signal", lambda *a: None)

    def exit_(code):
        raise SystemExit(code)
    monkeypatch.setattr(o.os, "_exit", exit_)

    def ready(api, about):
        readies.append(1)
        if len(readies) == 1:
            raise TimeoutError("timed out")   # the first server's first request never came back
        return {"session": "ses_x", "folder": "/f"}

    r, w = _os.pipe()
    with pytest.raises(SystemExit):
        o.watch(1, w, "/f", {}, tmp_path / "log", "say hi", ready)
    told = json.loads(_os.read(r, 4096))
    assert len(starts) == 2 and told["session"] == "ses_x" and sent == [("ses_x", "/f", "say hi")]
    assert len(stopped) >= 1   # the stuck server was stopped


def test_a_new_tab_gives_up_after_two_servers_that_never_answer(monkeypatch, tmp_path):
    import os as _os
    import signal as _signal
    from agent_tower import opencode2 as o

    class Proc:
        def poll(self):
            return None

    monkeypatch.setattr(o, "start", lambda folder, env, log: (Proc(), None, {"url": "u", "password": "p", "page": None}))
    for name in ("connect_claude", "hide_page", "warn"):
        monkeypatch.setattr(o, name, lambda *a: None)
    monkeypatch.setattr(o, "stop", lambda *procs: None)
    monkeypatch.setattr(_signal, "signal", lambda *a: None)

    def exit_(code):
        raise SystemExit(code)
    monkeypatch.setattr(o.os, "_exit", exit_)

    def ready(api, about):
        raise TimeoutError("timed out")

    r, w = _os.pipe()
    with pytest.raises(SystemExit):
        o.watch(1, w, "/f", {}, tmp_path / "log", None, ready)
    assert "timed out" in json.loads(_os.read(r, 4096))["error"]


def test_a_tab_says_so_when_the_machine_has_no_file_watchers_left(monkeypatch, tmp_path):
    from agent_tower import opencode2 as o
    assert o.watchers_left()   # this machine has a few
    monkeypatch.setattr(o, "binary", lambda: "/bin/true")
    monkeypatch.setattr(o, "watchers_left", lambda: False)
    with pytest.raises(o.Failed, match="Too many OpenCode tabs"):
        o.start(str(tmp_path), {}, tmp_path / "log")

def test_the_first_prompt_waits_until_the_page_listens_but_not_forever():
    from agent_tower import opencode2 as o

    def page(script):
        return subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    t0 = time.monotonic()
    assert o.wait_for_page(page("import time; print('noise', flush=True); time.sleep(0.3); print('listening', flush=True)"), 5)
    assert time.monotonic() - t0 < 4
    t0 = time.monotonic()
    assert not o.wait_for_page(page("import time; time.sleep(5)"), 0.5)   # nobody looks at the tab: send anyway
    assert time.monotonic() - t0 < 2
    assert not o.wait_for_page(page("pass"), 5)   # the page ended
    assert not o.wait_for_page(None)


def test_a_spare_whose_pane_is_gone_ends_instead_of_waiting_forever(tmp_path):
    offer, go = tmp_path / "7.json", tmp_path / "7.go"
    dead = subprocess.Popen(["true"]); dead.wait()
    offer.write_text("{}")
    assert opencode2.wait_to_be_taken(offer, go, dead.pid) is None and not offer.exists()
    # Its offer already dropped by a take() that found it from before an update: the same.
    assert opencode2.wait_to_be_taken(offer, go, dead.pid) is None


def test_a_spare_still_goes_to_the_tab_that_takes_it(tmp_path):
    offer, go = tmp_path / "7.json", tmp_path / "7.go"
    go.write_text(json.dumps({"session": "ses_n"}))
    assert opencode2.wait_to_be_taken(offer, go, os.getpid()) == {"session": "ses_n"} and not go.exists()


def test_the_sweep_ends_spares_whose_pane_is_gone_and_only_those():
    code = "import time; time.sleep(30)"
    lost = subprocess.Popen([sys.executable, "-c", code, "opencode", "--tower-spare"], env={"TMUX_PANE": "%9991"})
    kept = subprocess.Popen([sys.executable, "-c", code, "opencode", "--tower-spare"], env={"TMUX_PANE": "%9992"})
    other = subprocess.Popen([sys.executable, "-c", code, "opencode"], env={"TMUX_PANE": "%9993"})
    try:
        time.sleep(0.2)
        mine = {lost.pid, kept.pid, other.pid}   # never the machine's own spares
        assert opencode2.sweep_spares({"%9992"}, only=mine) == 1
        assert lost.wait(5) == -15 and kept.poll() is None and other.poll() is None
    finally:
        for p in (lost, kept, other):
            p.kill()


HOLDER = """
import { createServer } from "node:http"
import { createHmac } from "node:crypto"
import { startPage } from %s
// An upstream OpenCode page, and a holder of the shared port whose proof is right but which cannot serve the file.
const up = createServer((req, res) => {
  if (/^\\/(\\?|$)/.test(req.url)) return res.writeHead(200, { "content-type": "text/html" }).end('<script src="app.js?v=abc"></script>')
  if (req.url === "/api/plugin/gui?id=opencode2_gui&include=files") return res.end(JSON.stringify({ data: { files: [] } }))
  res.writeHead(200, { "content-type": "application/wasm" }).end("bytes")
})
await new Promise((r) => up.listen(0, "127.0.0.1", r))
const holder = createServer((req, res) => {
  const nonce = req.url.slice(4)
  if (req.url.startsWith("/ok?")) return res.end(createHmac("sha256", "s").update(`abc ${nonce}`).digest("hex"))
  res.writeHead(404).end()
})
await new Promise((r) => holder.listen(0, "127.0.0.1", r))
const target = `http://127.0.0.1:${up.address().port}`
const page = await startPage({ target, password: "secret-pw", secret: "s", assetsPort: holder.address().port })
await new Promise((r) => setTimeout(r, 100))
const first = await fetch(`http://127.0.0.1:${page.port}${page.path}&session=ses_1`)
const cookie = { cookie: first.headers.get("set-cookie").split(";")[0] }
const got = await fetch(`http://127.0.0.1:${page.port}/apps/${page.port}/app_bg.wasm?v=abc`, { headers: cookie, redirect: "manual" })
console.log(JSON.stringify({ status: got.status, location: got.headers.get("location"), body: await got.text() }))
process.exit()
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_tab_serves_the_file_itself_when_the_holder_cannot():
    js = HOLDER % json.dumps(opencode2.PAGE.as_uri())
    r = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    # A holder that answers its proof but 404s the file must not get the tab redirected to it.
    assert out == {"status": 200, "location": None, "body": "bytes"}
