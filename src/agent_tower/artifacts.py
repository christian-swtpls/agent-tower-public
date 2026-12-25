"""Claude's artifacts (live pages at claude.ai/artifact/…) for tabs that don't have them: opencode and Codex.

Claude Code connects a `claude-artifacts` MCP server by itself in interactive sessions. Headless `claude -p` connects
it too when CLAUDE_CODE_ARTIFACT=1 is set (undocumented; checked on Claude Code 2.1.353). `call` runs one such
`claude -p` and lets it make exactly one call to one of those tools:

- lean: Haiku, no claude.ai connectors, no CLAUDE.md, memory or skills, no session file (about $0.01 and 2 s a call);
- only the user's login is used: `--setting-sources local` in an empty folder skips the user's settings, so none of
  the Tower's hooks run and the helper never shows up as a tab;
- exact: a PreToolUse hook (`guard`) refuses any call whose arguments differ from the ones asked for, so the model
  cannot change a page or publish to the wrong artifact;
- the result is that tool's raw result, read from the event stream, never the model's reply.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PREFIX = "mcp__claude-artifacts__"
TOOL_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
PATH_KEYS = ("path", "file_path", "localFile", "local_file")
ENV = {
    "CLAUDE_CODE_ARTIFACT": "1",
    "CLAUDE_CODE_ARTIFACT_AUTO_OPEN": "0",
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
}
TIMEOUT_S = 300


def local_dirs(arguments) -> list[str]:
    """Folders of the local files named in the arguments (files[].path and the like), so the helper may read them."""
    out: list[str] = []

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in PATH_KEYS and isinstance(x, str) and x.startswith("/"):
                    d = str(Path(x).parent)
                    if d not in out:
                        out.append(d)
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(arguments)
    return out


def command(tool: str, arguments: dict, expected_file: str, claude: str = "claude") -> list[str]:
    name = PREFIX + tool
    prompt = (f"Call the tool {name} exactly once, with exactly these arguments, copied verbatim:\n"
              f"{json.dumps(arguments, ensure_ascii=False)}\n"
              "Call no other tool and change nothing in the arguments. Then reply: done.")
    guard = [sys.executable, "-I", os.path.abspath(__file__), "guard", expected_file]   # by path: no PYTHONPATH needed
    settings = {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [
        {"type": "command", "command": " ".join(_quote(a) for a in guard)}]}]}}
    cmd = [claude, "-p", prompt, "--output-format", "stream-json", "--verbose", "--max-turns", "4",
           "--model", "haiku", "--permission-mode", "dontAsk", "--allowedTools", name,
           "--setting-sources", "local", "--settings", json.dumps(settings),
           "--disable-slash-commands", "--no-session-persistence"]
    for d in local_dirs(arguments):
        cmd += ["--add-dir", d]
    return cmd


def _quote(s: str) -> str:
    return s if re.fullmatch(r"[\w./@:=+-]+", s) else "'" + s.replace("'", "'\\''") + "'"


def parse(stream: str, tool: str) -> dict:
    """The one call to `tool` and its result, from a stream-json transcript."""
    name = PREFIX + tool
    uses: dict[str, dict] = {}
    result = None
    denied: list[str] = []
    final = None
    servers = None
    for line in stream.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if ev.get("subtype") == "init":
            servers = [s for s in ev.get("mcp_servers") or [] if s.get("name") == "claude-artifacts"]
        elif t == "assistant":
            for c in ev.get("message", {}).get("content") or []:
                if c.get("type") == "tool_use" and c.get("name") == name:
                    uses[c.get("id")] = c.get("input")
        elif t == "user":
            content = ev.get("message", {}).get("content")
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") in uses:
                    text = _text(c.get("content"))
                    if c.get("is_error"):
                        denied.append(text)
                    else:
                        result = text
        elif t == "result":
            final = ev
    if result is not None:
        return {"ok": True, **_split(result)}
    if servers is not None and not any(s.get("status") == "connected" for s in servers):
        return {"ok": False, "error": "Claude's artifacts server did not connect in `claude -p` (needs a claude.ai "
                                      "login with artifacts on; CLAUDE_CODE_ARTIFACT may have changed in this "
                                      "Claude Code version)", "servers": servers}
    if denied:
        return {"ok": False, "error": denied[-1]}
    reply = (final or {}).get("result") or (final or {}).get("subtype") or "no result"
    return {"ok": False, "error": f"the helper did not call {tool}: {str(reply)[:300]}"}


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")


def _split(text: str) -> dict:
    """The server answers with a JSON block, sometimes followed by a note for the agent."""
    head, _, rest = text.partition("\n")
    for candidate, note in ((text, ""), (head, rest)):
        try:
            return {"result": json.loads(candidate), **({"note": note.strip()} if note.strip() else {})}
        except ValueError:
            pass
    return {"result": text}


def call(tool: str, arguments: dict | None = None, *, run=subprocess.run, timeout: float = TIMEOUT_S) -> dict:
    tool = (tool or "").removeprefix(PREFIX)
    if not TOOL_RE.match(tool):
        return {"ok": False, "error": f"not a tool name: {tool!r} (e.g. publish_files, get_artifact, guide)"}
    arguments = arguments or {}
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "arguments must be an object"}
    claude = shutil.which("claude")
    if not claude:
        return {"ok": False, "error": "claude (Claude Code) is not installed here; artifacts need it and a claude.ai login"}
    with tempfile.TemporaryDirectory(prefix="tower-artifact-") as work:
        expected = os.path.join(work, "expected.json")
        with open(expected, "w") as f:
            json.dump({"tool": PREFIX + tool, "input": arguments}, f)
        env = {**os.environ, **ENV}
        env.pop("TMUX_PANE", None)
        try:
            p = run(command(tool, arguments, expected, claude), cwd=work, env=env, capture_output=True, text=True,
                    timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"claude -p took longer than {timeout:.0f} s"}
    out = parse(p.stdout or "", tool)
    if not out["ok"] and p.returncode and not (p.stdout or "").strip():
        out["error"] = f"claude -p failed ({p.returncode}): {(p.stderr or '').strip()[-400:]}"
    return out


def open_new(tool: str, arguments: dict | None, out: dict, *, link: str | None = None, popen=subprocess.Popen) -> str | None:
    """A page just created (publish_files without a slug) opens in the tower's Chrome (`tower-link`), as Claude Code
    opens a new artifact in the browser. Updates don't: the page is open already. Returns the URL it opened."""
    result = out.get("result") if out.get("ok") else None
    if (tool or "").removeprefix(PREFIX) != "publish_files" or (arguments or {}).get("slug") or not isinstance(result, dict):
        return None
    url = str(result.get("url") or "")
    link = link or shutil.which("tower-link")
    if not url.startswith("https://claude.ai/") or not link:
        return None
    try:
        popen([link, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              start_new_session=True)
    except OSError:
        return None
    return url


def guard(expected_file: str, stdin=sys.stdin) -> int:
    """PreToolUse hook of the helper: allow only the one tool with exactly the expected arguments (exit 2 blocks)."""
    with open(expected_file) as f:
        want = json.load(f)
    try:
        ev = json.load(stdin)
    except ValueError:
        print("unreadable hook input", file=sys.stderr)
        return 2
    if ev.get("tool_name") != want["tool"]:
        print(f"only {want['tool']} may be called", file=sys.stderr)
        return 2
    if ev.get("tool_input") != want["input"]:
        print("the arguments differ from the ones given; call it again with them copied exactly: "
              + json.dumps(want["input"], ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "guard":
        sys.exit(guard(sys.argv[2]))
    sys.exit("usage: python -m agent_tower.artifacts guard <expected.json>")
