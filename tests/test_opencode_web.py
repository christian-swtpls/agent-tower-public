"""opencode's web page beside its TUI: the launcher (opencode_launch.py) and the proxy that puts the page under
/apps/<port>/ (opencode_web.js), run in node against a stand-in for opencode's server."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_tower import opencode_launch

SRC = Path(__file__).resolve().parents[1] / "src" / "agent_tower"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def node(script: str):
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_launcher_adds_a_port_and_a_password_kept_off_the_command_line():
    command, env = opencode_launch.launch(["-s", "ses_a1"], {"PATH": "/bin", "OPENCODE_SERVER_USERNAME": "me"})
    assert command[:2] == ["opencode", "--port"] and int(command[2]) >= 1000 and command[3:] == ["-s", "ses_a1"]
    assert len(env["OPENCODE_SERVER_PASSWORD"]) == 32 and env["OPENCODE_SERVER_PASSWORD"] not in " ".join(command)
    assert env["AGENT_TOWER_OPENCODE_SESSION"] == "ses_a1"
    assert opencode_launch.session_of(["--session=ses_b"]) == "ses_b" and opencode_launch.session_of(["-c"]) == ""
    assert Path(env["AGENT_TOWER_OPENCODE_WEB"]).is_file() and "OPENCODE_SERVER_USERNAME" not in env


def test_launcher_leaves_a_port_of_the_users_own():
    assert opencode_launch.launch(["--port", "4096"], {"A": "b"}) == (["opencode", "--port", "4096"], {"A": "b"})


PROXY = """
import http from "node:http"
import net from "node:net"
import { startWeb } from %(module)s
const seen = []
const files = {
  "/": ["text/html", '<head><link rel="manifest" href="/site.webmanifest"><link href="/favicon.svg"><script type="module" src="/assets/index-a.js"></script></head>'],
  "/assets/index-a.js": ["text/javascript", 'const f=function(e){return"/"+e};new Worker("/assets/w.js");window.location.reload()'],
  "/assets/a.css": ["text/css", "@font-face{src:url(/assets/f.woff2)}"],
  "/api/x": ["application/json", '{"path":"/assets/keep"}'],
}
const up = http.createServer((req, res) => {
  seen.push({ url: req.url, auth: req.headers.authorization, cookie: req.headers.cookie, origin: req.headers.origin })
  if (req.url === "/event") { res.writeHead(200, { "content-type": "text/event-stream" }); return res.write("data: 1\\n\\n") }
  const [type, body] = files[req.url.split("?")[0]] ?? ["text/plain", "none"]
  res.writeHead(200, { "content-type": type, etag: "x" }); res.end(body)
})
up.on("upgrade", (req, socket) => {
  seen.push({ url: req.url, auth: req.headers.authorization })
  socket.write("HTTP/1.1 101 Switching Protocols\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\n\\r\\nhello")
})
await new Promise((r) => up.listen(0, "127.0.0.1", r))
const web = await startWeb({ target: `http://127.0.0.1:${up.address().port}`, password: "pw", start: () => "/L3c/session/ses_1" })
const base = `http://127.0.0.1:${web.port}`, prefix = `/apps/${web.port}`
const refused = [(await fetch(base + prefix + "/")).status, (await fetch(base + prefix + "/?token=bad")).status,
  (await fetch(base + "/")).status]
const before = seen.length
const first = await fetch(base + web.path)
const html = await first.text()
const headers = { cookie: first.headers.get("set-cookie").split(";")[0], origin: "http://tower", authorization: "Basic tower" }
const get = async (path) => (await fetch(base + prefix + path, { headers })).text()
const js = await get("/assets/index-a.js"), css = await get("/assets/a.css"), api = await get("/api/x?a=1")
const shim = await get("/__tower/shim.js")
const events = await fetch(base + prefix + "/event", { headers })
const event = new TextDecoder().decode((await events.body.getReader().read()).value)
const upgrade = (extra) => new Promise((resolve) => {
  let text = ""
  const s = net.connect(web.port, "127.0.0.1", () => s.write(`GET ${prefix}/pty HTTP/1.1\\r\\nHost: t\\r\\nConnection: Upgrade\\r\\nUpgrade: websocket\\r\\n${extra}\\r\\n`))
  s.on("data", (d) => { text += d; if (/hello|401/.test(text)) { s.destroy(); resolve(text) } })
})
const socket = await upgrade(`Cookie: ${headers.cookie}\\r\\n`), noSocket = await upgrade("")
console.log(JSON.stringify({ refused, before, html, js, css, api, shim, event, socket, noSocket, prefix, seen,
  setCookie: first.headers.get("set-cookie") }))
process.exit(0)
"""


@needs_node
def test_proxy_serves_the_page_under_the_tower_path_to_its_tab_only():
    r = node(PROXY % {"module": json.dumps((SRC / "opencode_web.js").as_uri())})
    prefix = r["prefix"]
    assert r["refused"] == [401, 401, 404] and r["before"] == 0   # nothing reached opencode without the token
    assert f"Path={prefix}/; HttpOnly; SameSite=Strict" in r["setCookie"]
    assert r["html"].startswith(f'<head><script src="{prefix}/__tower/shim.js"></script><style>') and "titlebar-v2" in r["html"]
    assert "manifest" not in r["html"]
    assert f'href="{prefix}/favicon.svg"' in r["html"] and f'src="{prefix}/assets/index-a.js"' in r["html"]
    assert r["js"] == f'const f=function(e){{return"{prefix}/"+e}};new Worker("{prefix}/assets/w.js");window.__towerReload()'
    assert r["css"] == f"@font-face{{src:url({prefix}/assets/f.woff2)}}"
    assert r["api"] == '{"path":"/assets/keep"}'   # data is never rewritten
    assert '"/L3c/session/ses_1"' in r["shim"] and r["event"] == "data: 1\n\n"
    assert "101 Switching" in r["socket"] and "401" in r["noSocket"]
    # opencode sees its own paths and password, and neither the Tower's sign-in nor the token
    assert {s["auth"] for s in r["seen"]} == {"Basic b3BlbmNvZGU6cHc="}
    assert not any(s.get("cookie") or s.get("origin") or "token" in s["url"] for s in r["seen"])
    assert [s["url"] for s in r["seen"]] == ["/", "/assets/index-a.js", "/assets/a.css", "/api/x?a=1", "/event", "/pty"]


PAGE = """
import { AgentTower } from %(plugin)s
const { startPage, pagePath } = AgentTower.internals
const run = async (options, extra = {}) => {
  const calls = []
  const env = { AGENT_TOWER_OPENCODE_WEB: %(module)s, TMUX_PANE: "%%1", OPENCODE_SERVER_PASSWORD: "pw", ...extra }
  const page = await startPage({ serverUrl: "http://127.0.0.1:1", shown: { directory: "/w" }, env,
    tmux: async (args) => { calls.push(args); return args[0] === "display" ? options : "" } })
  return { page: page?.path ?? null, set: calls.filter((c) => c[0] === "set-option"), left: "AGENT_TOWER_OPENCODE_WEB" in env }
}
console.log(JSON.stringify({ fresh: await run("\\t\\n"), again: await run("/apps/1234/\\t1\\n"),
  jupyter: await run("/apps/1234/lab\\t\\n"), open: await run("\\t\\n", { OPENCODE_SERVER_PASSWORD: "" }), web: await run("\\t\\n", { AGENT_TOWER_OPENCODE_VIEW: "web" }),
  paths: [pagePath("/w", "ses_1"), pagePath("/w", "")] }))
process.exit(0)
"""


@needs_node
def test_plugin_marks_its_tab_and_leaves_another_programs_page():
    r = node(PAGE % {"plugin": json.dumps((SRC / "opencode_plugin.js").as_uri()),
                     "module": json.dumps(str(SRC / "opencode_web.js"))})
    for case in ("fresh", "again"):
        assert r[case]["page"] and r[case]["set"][0][-1] == r[case]["page"] and "@web_beside" in r[case]["set"][0]
        assert r[case]["left"] is False   # an opencode started by this one's shell tool gets no page
        assert "1" in r[case]["set"][0]   # the terminal shows first
    assert "page" in r["web"]["set"][0]   # opened as Web: the page does
    assert r["jupyter"]["page"] is None and not r["jupyter"]["set"]
    assert r["open"]["page"] is None      # never without a password
    assert r["paths"] == ["/L3c/session/ses_1", "/L3c/session"]


def test_a_web_tabs_page_steps_aside_for_every_full_screen_view():
    """Else it shares the column: Tower control got the lower half of a phone's screen, under the page."""
    import re
    browser = Path(__file__).resolve().parent.parent / "browser"
    modes = set()
    for name in ("chrome-window", "device-tabs", "tower-control"):
        modes |= set(re.findall(r"\.([a-z]+-mode) #terminal-container \{ display: none", (browser / f"{name}.css").read_text()))
    assert modes == {"chrome-mode", "device-mode", "control-mode"}
    rule = re.search(r"([^\n]*) \{ display: none; \}", (browser / "web-tabs.css").read_text().split(".web-view[hidden]", 1)[1]).group(1)
    assert all(f".{mode}" in rule for mode in modes)
