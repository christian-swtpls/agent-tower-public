"""Install / uninstall the supervisor into Claude Code config.

Only touches entries that belong to agent-tower:
  * hook handlers whose command ends with `agent-tower hook` (marker below)
  * the user-scope MCP server named `agent-tower`
User data (the SQLite DB) is never touched.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

MARKER = "agent-tower hook"
CODEX_HOOK_ARGS = ("hook", "--codex")
MCP_NAME = "agent-tower"
DEFAULT_SETTINGS = Path.home() / ".claude" / "settings.json"
DEFAULT_CLAUDE_MD = Path.home() / ".claude" / "CLAUDE.md"
BEGIN = "<!-- agent-tower:begin (managed by `agent-tower install`; removed by `agent-tower uninstall`) -->"
END = "<!-- agent-tower:end -->"


SKILLS_DIR = Path.home() / ".claude" / "skills"
REPO_SKILLS = Path(__file__).resolve().parents[2] / "skills"   # <repo>/skills (editable install)


def install_skills(dest: Path = SKILLS_DIR) -> list[str]:
    """Symlink the repo's skills into ~/.claude/skills (repo stays the source of truth)."""
    done = []
    if not REPO_SKILLS.is_dir():
        return done
    dest.mkdir(parents=True, exist_ok=True)
    for link in dest.iterdir():
        # a skill of ours that went away (tower-update --rollback to an image without it): drop the dead link
        if link.is_symlink() and not link.exists() and "agent-tower" in os.readlink(link):
            link.unlink()
    for src in sorted(p for p in REPO_SKILLS.iterdir() if (p / "SKILL.md").exists()):
        link = dest / src.name
        if link.is_symlink() or not link.exists():
            if link.is_symlink():
                link.unlink()
            link.symlink_to(src)
            done.append(src.name)
    return done


def uninstall_skills(dest: Path = SKILLS_DIR) -> list[str]:
    done = []
    if not REPO_SKILLS.is_dir():
        return done
    for src in REPO_SKILLS.iterdir():
        link = dest / src.name
        if link.is_symlink() and link.resolve() == src.resolve():
            link.unlink()
            done.append(src.name)
    return done


def protocol_text() -> str:
    """The CLAUDE.md block: the reporting rules when `reporting` is on in config.toml, else the short one."""
    from .config import load_config
    name = "protocol-reporting.md" if load_config().reporting else "protocol.md"
    return (Path(__file__).parent / name).read_text().strip()


def strip_block(text: str) -> str:
    while BEGIN in text and END in text:
        a, b = text.index(BEGIN), text.index(END) + len(END)
        text = (text[:a].rstrip("\n") + "\n\n" + text[b:].lstrip("\n")).strip("\n")
        text = text + "\n" if text else ""
    return text


def install_claude_md(path: Path = DEFAULT_CLAUDE_MD) -> str:
    old = path.read_text() if path.exists() else ""
    base = strip_block(old)
    new = (base.rstrip("\n") + "\n\n" if base.strip() else "") + f"{BEGIN}\n{protocol_text()}\n{END}\n"
    if new == old:
        return "unchanged"
    if path.exists():
        shutil.copy2(path, path.with_name(f"{path.name}.bak-agent-tower-{time.strftime('%Y%m%d-%H%M%S')}"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new)
    return "updated"


def uninstall_claude_md(path: Path = DEFAULT_CLAUDE_MD) -> str:
    if not path.exists() or BEGIN not in path.read_text():
        return "no block"
    rest = strip_block(path.read_text())
    if rest.strip():
        path.write_text(rest)
    else:
        path.unlink()  # we created it and nothing else is in it
    return "removed"

# Events whose stdout we use (context injection) must run synchronously; everything
# else is async so a slow disk can never slow the agent down.
# Stop is sync so it can ask for a missing status report (decision=block, once per turn).
SYNC_EVENTS = {"SessionStart", "SubagentStart", "UserPromptSubmit", "Stop"}
# PreToolUse for agent-tower's own MCP tools runs synchronously, so the event (with its
# tool_use_id and agent_id) is committed before the MCP server looks up who is calling.
OWN_TOOLS = "^mcp__agent-tower__"
OTHER_TOOLS = "^(?!mcp__agent-tower__)"
# Agents navigate and close only the Chrome tabs they opened (chrome_guard): synchronous, so it can refuse.
CHROME_GUARD_TOOLS = "^mcp__chrome-devtools__(navigate_page|close_page)$"
# An approved plan (ExitPlanMode): synchronous, so the hook can tell the agent to track the plan's steps
# (async hooks' output never reaches the agent). Every other tool stays async.
EXIT_PLAN_TOOLS = "^ExitPlanMode$"
NOT_EXIT_PLAN = "^(?!ExitPlanMode$)"
EVENTS = [
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
    "Stop", "SessionEnd", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
    "Notification", "TaskCreated", "TaskCompleted",
]
CODEX_EVENTS = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
    "PostToolUse", "Stop", "Interrupt", "SessionEnd", "SubagentStart",
    "SubagentStop", "PreCompact", "PostCompact",
)


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()


OPENCODE_PLUGIN = "agent-tower.js"
OPENCODE_PLUGIN_MARKER = "managed by `agent-tower install --opencode`"
OPENCODE_PLUGIN_SRC = Path(__file__).with_name("opencode_plugin.js")


def opencode_home() -> Path:
    """opencode's global config directory: $XDG_CONFIG_HOME/opencode, else ~/.config/opencode."""
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return (Path(base) / "opencode").expanduser().resolve()


def opencode_plugin_text(exe: str) -> str:
    return OPENCODE_PLUGIN_SRC.read_text().replace('"__AGENT_TOWER_BIN__"', json.dumps(exe))


def set_opencode_mcp(config: dict, name: str, command: list[str] | None) -> dict:
    """Add (command) or remove (None) a local MCP server in an opencode config; other servers stay as they are."""
    servers = config.setdefault("mcp", {})
    if command is None:
        servers.pop(name, None)
    else:
        servers[name] = {"type": "local", "command": command, "enabled": True}
    if not servers:
        del config["mcp"]
    return config


def update_opencode_mcp(home: Path, name: str, command: list[str] | None) -> tuple[int, str]:
    """Add (command) or remove (None) one MCP server in the global opencode.json, keeping everything else and a
    backup. Returns (exit code, what happened). An opencode.jsonc on its own is left alone (comments would be lost):
    not an error, just a note. A config that isn't a JSON object, or whose "mcp" isn't one, is refused."""
    path = home / "opencode.json"
    if (home / "opencode.jsonc").exists() and not path.exists():
        return 0, (f"{home / 'opencode.jsonc'} is opencode's config here: add the {name} MCP server there by hand "
                   f"(\"mcp\": {{\"{name}\": {{\"type\": \"local\", \"command\": {json.dumps(command)}}}}})"
                   if command else "")
    try:
        data = _load(path)
    except (OSError, ValueError):
        return 1, f"{path} is not plain JSON; MCP left unchanged"
    if not isinstance(data, dict) or not isinstance(data.get("mcp", {}), dict):
        return 1, f'{path}: expected a JSON object whose "mcp" is an object; MCP left unchanged'
    before = json.dumps(data)
    set_opencode_mcp(data, name, command)
    if json.dumps(data) == before:
        return 0, ""
    bak = _save(path, data)
    return 0, (f"opencode MCP {name}: {'registered' if command else 'removed'} ({path})"
               + (f" (backup {bak.name})" if bak else ""))


def configure_opencode(action: str, *, mcp: bool = True, dry_run: bool = False, home: Path | None = None) -> int:
    """The Tower for opencode: the plugin that reports its sessions (a file in the global plugins/ directory, which
    opencode loads by itself), the agent-tower MCP server in the global opencode.json, and the reporting rules in the
    global AGENTS.md when there is one. Without one, opencode reads ~/.claude/CLAUDE.md, which has them already."""
    home = home or opencode_home()
    exe = binary()
    plugin = home / "plugins" / OPENCODE_PLUGIN
    config_path = home / "opencode.json"
    agents_md = home / "AGENTS.md"
    if dry_run:
        print(f"would {'write' if action == 'install' else 'remove'} {plugin}")
        if mcp:
            print(f"would {'register' if action == 'install' else 'remove'} MCP {MCP_NAME} in {config_path}")
        return 0
    if action == "install":
        plugin.parent.mkdir(parents=True, exist_ok=True)
        text = opencode_plugin_text(exe)
        if not plugin.exists() or plugin.read_text() != text:
            plugin.write_text(text)
            print(f"opencode plugin -> {plugin}")
    elif plugin.exists() and OPENCODE_PLUGIN_MARKER in plugin.read_text():
        plugin.unlink()
        print(f"opencode plugin removed ({plugin})")
    status = 0
    if mcp:
        code, message = update_opencode_mcp(home, MCP_NAME, [exe, "mcp"] if action == "install" else None)
        if message:
            print(message, file=sys.stderr if code else sys.stdout)
        status = max(status, code)
    if agents_md.exists():
        state = install_claude_md(agents_md) if action == "install" else uninstall_claude_md(agents_md)
        print(f"opencode AGENTS.md protocol: {state} ({agents_md})")
    elif action == "install":
        print("opencode reads the reporting rules from ~/.claude/CLAUDE.md (no global AGENTS.md)")
    return status


def binary() -> str:
    found = shutil.which("agent-tower")
    if found:
        return found
    return str(Path(sys.argv[0]).resolve())


def is_ours(handler: dict) -> bool:
    return MARKER in str(handler.get("command", ""))


def is_codex_hook(handler: dict) -> bool:
    try:
        argv = shlex.split(handler.get("command") or "")
    except ValueError:
        return False
    return bool(argv and Path(argv[0]).name == "agent-tower" and tuple(argv[1:]) == CODEX_HOOK_ARGS)


def configure_codex(action: str, *, mcp: bool = True, dry_run: bool = False) -> int:
    path = codex_home() / "hooks.json"
    data = _load(path)
    before = json.dumps(data)
    exe = binary()
    remove_hooks(data, is_codex_hook)
    if action == "install":
        hooks = data.setdefault("hooks", {})
        for event in CODEX_EVENTS:
            handler = {"type": "command", "command": shlex.join([exe, *CODEX_HOOK_ARGS]),
                       "timeout": 3 if event in ("Interrupt", "SessionEnd") else 5}
            hooks.setdefault(event, []).append({"hooks": [handler]})
        command = ["codex", "mcp", "add", MCP_NAME, "--", exe, "mcp", "--codex"]
    else:
        command = ["codex", "mcp", "remove", MCP_NAME]
    if dry_run:
        print(json.dumps(data, indent=2))
        if mcp:
            print(f"would run: {shlex.join(command)}")
        return 0
    if mcp and not shutil.which("codex"):
        print("codex executable not found on PATH", file=sys.stderr)
        return 1
    if json.dumps(data) != before:
        _save(path, data)
        print(f"Codex hooks {'installed in' if action == 'install' else 'removed from'} {path}")
    if mcp:
        result = subprocess.run(command, env={**os.environ, "CODEX_HOME": str(path.parent)})
        if result.returncode:
            return result.returncode
    if action == "install":
        print("Open /hooks in Codex to review and trust the Agent Tower hooks.")
    return 0


def add_hooks(settings: dict, exe: str) -> dict:
    remove_hooks(settings)
    hooks = settings.setdefault("hooks", {})
    for ev in EVENTS:
        h = {"type": "command", "command": f"{exe} hook", "timeout": 5 if ev in SYNC_EVENTS else 10}
        if ev not in SYNC_EVENTS:
            h["async"] = True
        group: dict = {"hooks": [h]}
        if ev == "PreToolUse":
            # everything except our own tools: async
            group["matcher"] = OTHER_TOOLS
            sync = {"type": "command", "command": f"{exe} hook", "timeout": 5}
            hooks.setdefault(ev, []).append({"matcher": OWN_TOOLS, "hooks": [sync]})
            guard = {"type": "command", "command": f"{exe} hook --chrome-guard", "timeout": 5}
            hooks.setdefault(ev, []).append({"matcher": CHROME_GUARD_TOOLS, "hooks": [guard]})
        elif ev == "PostToolUse":
            group["matcher"] = NOT_EXIT_PLAN
            sync = {"type": "command", "command": f"{exe} hook", "timeout": 5}
            hooks.setdefault(ev, []).append({"matcher": EXIT_PLAN_TOOLS, "hooks": [sync]})
        elif ev == "PostToolUseFailure":
            group["matcher"] = "*"
        hooks.setdefault(ev, []).append(group)
    return settings


def remove_hooks(settings: dict, matches=is_ours) -> dict:
    hooks = settings.get("hooks") or {}
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            kept = [h for h in g.get("hooks", []) if not matches(h)]
            if kept:
                groups.append({**g, "hooks": kept})
            elif not g.get("hooks"):
                groups.append(g)
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    if "hooks" in settings and not settings["hooks"]:
        del settings["hooks"]
    return settings


def statusline_is_ours(current) -> bool:
    return isinstance(current, dict) and "agent-tower statusline" in str(current.get("command", ""))


def add_statusline(settings: dict, exe: str) -> bool:
    """Use `agent-tower statusline` (it feeds subscription usage to Tower control) unless a status line is set."""
    current = settings.get("statusLine")
    if current and not statusline_is_ours(current):
        return False
    settings["statusLine"] = {"type": "command", "command": f"{exe} statusline", "padding": 0}
    return True


def remove_statusline(settings: dict) -> bool:
    if statusline_is_ours(settings.get("statusLine")):
        del settings["statusLine"]
        return True
    return False


def _load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}


def _save(path: Path, data: dict) -> Path | None:
    bak = None
    if path.exists():
        bak = path.with_name(f"{path.name}.bak-agent-tower-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, bak)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp-agent-tower")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)
    return bak


def _claude(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["claude", *args], capture_output=True, text=True)


def install(settings_path: Path = DEFAULT_SETTINGS, mcp: bool = True, dry_run: bool = False,
            claude_md: Path | None = DEFAULT_CLAUDE_MD, skills_dir: Path | None = SKILLS_DIR) -> None:
    exe = binary()
    data = add_hooks(_load(settings_path), exe)
    statusline = add_statusline(data, exe)
    if dry_run:
        print(json.dumps({"hooks": data.get("hooks"), "statusLine": data.get("statusLine")}, indent=2))
    else:
        bak = _save(settings_path, data)
        print(f"hooks: {len(EVENTS)} events -> {settings_path}" + (f" (backup {bak.name})" if bak else ""))
        print("status line: " + ("agent-tower statusline (subscription usage for Tower control)" if statusline
                                 else "yours kept; Claude usage limits won't show in Tower control"))
    if mcp:
        if dry_run:
            print(f"would run: claude mcp add --scope user --transport stdio {MCP_NAME} -- {exe} mcp")
        else:
            _claude("mcp", "remove", "--scope", "user", MCP_NAME)
            r = _claude("mcp", "add", "--scope", "user", "--transport", "stdio", MCP_NAME, "--", exe, "mcp")
            print(f"mcp: {'registered' if r.returncode == 0 else 'FAILED: ' + r.stderr.strip()} ({MCP_NAME}, user scope)")
    if claude_md is not None and not dry_run:
        print(f"CLAUDE.md protocol: {install_claude_md(claude_md)} ({claude_md})")
    if skills_dir is not None and not dry_run:
        print(f"skills: {', '.join('/' + n for n in install_skills(skills_dir)) or 'none'} -> {skills_dir}")
    print("New sessions pick this up on start; running sessions after /hooks reload or restart.")


def uninstall(settings_path: Path = DEFAULT_SETTINGS, mcp: bool = True,
              claude_md: Path | None = DEFAULT_CLAUDE_MD, skills_dir: Path | None = SKILLS_DIR) -> None:
    data = _load(settings_path)
    before = json.dumps(data.get("hooks"))
    remove_hooks(data)
    if remove_statusline(data) or json.dumps(data.get("hooks")) != before:
        bak = _save(settings_path, data)
        print(f"hooks removed from {settings_path}" + (f" (backup {bak.name})" if bak else ""))
    else:
        print("no agent-tower hooks found")
    if mcp:
        r = _claude("mcp", "remove", "--scope", "user", MCP_NAME)
        print("mcp: removed" if r.returncode == 0 else "mcp: not registered")
    if claude_md is not None:
        print(f"CLAUDE.md protocol: {uninstall_claude_md(claude_md)}")
    if skills_dir is not None:
        print(f"skills removed: {', '.join(uninstall_skills(skills_dir)) or 'none'}")
    print("Data left untouched.")
