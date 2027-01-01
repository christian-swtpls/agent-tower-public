"""delegate.sh opens an OpenCode tab in the web app's sidebar when the web app is the start page (docs/web.md)."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/delegate/scripts/delegate.sh"


def _fake_web_app():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            ok = self.path == "/web/api/folders"
            self.send_response(200 if ok else 404)
            self.end_headers()
            self.wfile.write(b'{"folders": []}' if ok else b"")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append((self.path, body))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"id": "ses_new123"}')

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def _run(tmp_path, start, where=None):
    server, seen = _fake_web_app()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    status = json.dumps({"start": start, "address": "/web/", "port": server.server_port})
    (bin_dir / "agent-tower").write_text(
        "#!/bin/sh\n"
        f"case \"$1 $2\" in 'web status') echo '{status}';; whoami*) echo ses_parent;; "
        "default-agent*) echo opencode;; esac\n")
    (bin_dir / "agent-tower").chmod(0o755)
    brief = tmp_path / "brief.md"
    brief.write_text("-starts with a dash\nand \"quotes\"\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "XDG_STATE_HOME": str(tmp_path / "state"),
           "DELEGATE_AGENT": "opencode"}
    env.pop("TMUX", None)
    env.pop("DELEGATE_SESSION", None)
    if where:
        env["DELEGATE_WHERE"] = where
    try:
        r = subprocess.run(["bash", str(SCRIPT), "impl-9", str(brief), str(tmp_path)], env=env,
                           capture_output=True, text=True, timeout=30)
    finally:
        server.shutdown()
    return r, seen


def test_web_start_page_opens_the_tab_in_the_web_app(tmp_path):
    r, seen = _run(tmp_path, "web")
    assert r.returncode == 0, r.stderr
    assert "started: web:impl-9" in r.stdout and "ses_new123" in r.stdout
    [(path, body)] = seen
    assert path == "/web/api/new"
    assert body["title"] == "impl-9"
    assert body["prompt"] == "-starts with a dash\nand \"quotes\"\n"
    assert body["folder"] == str(tmp_path.resolve())
    assert "web\timpl-9" in (tmp_path / "state/agent-tower/delegations.tsv").read_text()


def test_terminal_start_page_keeps_tmux(tmp_path):
    r, seen = _run(tmp_path, "terminal")
    assert seen == []
    assert "not in tmux" in r.stderr   # it went on to the tmux path (no tmux in the test)


def test_where_tmux_skips_the_web_app(tmp_path):
    r, seen = _run(tmp_path, "web", where="tmux")
    assert seen == [] and "not in tmux" in r.stderr
