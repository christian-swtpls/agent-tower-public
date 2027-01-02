"""agent-tower CLI."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # hot path: keep `hook` free of argparse and heavy imports
    if argv[:2] == ["hook", "--chrome-guard"]:
        from .chrome_guard import main as guard_main
        return guard_main()
    if argv[:1] == ["hook"]:
        from .hook import main as hook_main
        return hook_main(codex=argv[1:] == ["--codex"], opencode=argv[1:] == ["--opencode"])
    if argv[:1] == ["opencode"]:   # everything after it is opencode's own
        from .opencode_launch import main as opencode_main
        return opencode_main(argv[1:])

    ap = argparse.ArgumentParser(prog="agent-tower",
                                 description="Local supervisor for Claude Code, Codex and opencode sessions")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("home", help="the home pane: what needs you, recent changes, system (default)")
    p.add_argument("--json", action="store_true", help="its sections as data (Tower control in the browser)")
    p = sub.add_parser("ui", help="open the session dashboard")
    p.add_argument("--all", action="store_true", help="show every workspace, not just the one started in")
    p = sub.add_parser("mcp", help="run the stdio MCP server")
    p.add_argument("--codex", action="store_true", help="identify callers by their Codex thread keys")
    for name in ("install", "uninstall"):
        p = sub.add_parser(name, help=f"{name} hooks + MCP registration")
        p.add_argument("--codex", action="store_true", help="configure Codex instead of Claude Code")
        p.add_argument("--opencode", action="store_true", help="configure opencode (plugin, MCP) instead of Claude Code")
        p.add_argument("--settings", type=Path, default=None, help="settings.json to edit (default ~/.claude/settings.json)")
        p.add_argument("--no-mcp", action="store_true", help="skip MCP registration changes")
        p.add_argument("--claude-md", type=Path, default=None, help="CLAUDE.md to edit (default ~/.claude/CLAUDE.md)")
        p.add_argument("--no-claude-md", action="store_true", help="skip the CLAUDE.md protocol block")
        if name == "install":
            p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("status", help="snapshot of all sessions (text, or --json for a supervisor)")
    p.add_argument("--json", action="store_true", help="machine-readable: active sessions, signals, runs")
    p.add_argument("--all", action="store_true", help="include finished sessions")
    p = sub.add_parser("whoami", help="the session key of the Claude session this command runs under (/delegate)")
    p.add_argument("--pane", help="tmux pane to look up instead (default: the calling claude process, then $TMUX_PANE)")
    sub.add_parser("default-agent", help="what a new tab, patrol or /delegate starts when nothing says: opencode when "
                   "OpenCode 2 is installed, else claude (default_agent in config.toml picks another)")
    p = sub.add_parser("browser-calls", help="Chrome tool calls since a time, as JSON (the browser terminal's tab owners)")
    p.add_argument("--since", type=float, required=True, help="unix time")
    p = sub.add_parser("browser-sessions", help="whether sessions ended and when they last used Chrome, as JSON "
                                                "(the browser terminal closes finished sessions' tabs)")
    p.add_argument("keys", nargs="+")
    p.add_argument("--since", type=float, required=True, help="unix time: ignore Chrome calls before it")
    p = sub.add_parser("events", help="print recent events")
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--session", default=None)
    p = sub.add_parser("run", help="report training-run progress (no LLM needed; call from scripts)",
                       description="Example: agent-tower run M12 --epoch 3/20 -m val_ndcg10=0.212 -m loss=1.83 "
                                   "--primary val_ndcg10 --target 0.210")
    p.add_argument("run_id")
    p.add_argument("--epoch", help="N or N/TOTAL")
    p.add_argument("--step", type=int)
    p.add_argument("-m", "--metric", action="append", default=[], help="name=value (repeatable)")
    p.add_argument("--status", choices=["running", "finished", "failed", "stopped"])
    p.add_argument("--name")
    p.add_argument("--primary", help="metric that defines 'best' (default: first val_* metric)")
    p.add_argument("--lower-is-better", action="store_true")
    p.add_argument("--target", type=float, help="score to beat")
    p.add_argument("--link")
    p.add_argument("--note")
    p.add_argument("--session", help="session key to attach to (default: the calling agent session)")
    p = sub.add_parser("register", help="register this session's objective (fallback for sessions without the MCP tools)")
    p.add_argument("objective")
    p.add_argument("--success-criteria")
    p.add_argument("--session", help="session key (default: the calling agent session)")
    p = sub.add_parser("update", help="report status / task / next action (fallback for sessions without the MCP tools)")
    p.add_argument("--status", choices=["starting", "working", "waiting", "blocked", "reviewing", "completed", "failed", "unknown"])
    p.add_argument("--task")
    p.add_argument("--next")
    p.add_argument("--waiting-for")
    p.add_argument("--progress")
    p.add_argument("--plan", help='whole step list: JSON [{"step": ..., "status": "done|now|todo|blocked"}], '
                                  'or one step per line ("[x] done", "[>] now", "[ ] todo")')
    p.add_argument("--session")
    p = sub.add_parser("reopen", help="reopen the agent tabs that were open when tmux went away (the dashboard "
                                      "does this once after a restart)")
    p.add_argument("--dry-run", action="store_true", help="list what would be reopened")
    p = sub.add_parser("runs", help="list training runs")
    p.add_argument("-n", type=int, default=20)
    sub.add_parser("scan-logs", help="read training logs now (the dashboard does this every 15 s)")
    p = sub.add_parser("doctor", help="check paths, database, hooks and MCP registration")
    p.add_argument("--codex", action="store_true", help="check Codex hooks and MCP registration")
    p.add_argument("--opencode", action="store_true", help="check the opencode plugin and MCP registration")
    p.add_argument("--browse", action="store_true",
                   help="check OpenCode in the user's own Chrome: relay, port, address, browser, versions")
    p.add_argument("--open", action="store_true", help="with --browse: also open about:blank in that Chrome and close it")
    sub.add_parser("backup", help="write a DB backup now")
    p = sub.add_parser("system", help="tower version and updates, seed repos, skills, memory, sign-ins (the System tab)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--offline", action="store_true", help="skip the release and sign-in checks (cached values only)")
    p = sub.add_parser("image", help="draw a PNG in this tmux pane (sixel; the browser terminal shows it)")
    p.add_argument("file", nargs="?", help="the PNG")
    p.add_argument("--cols", type=int, help="widest it may get, in cells (default: the pane's width)")
    p.add_argument("--check", action="store_true", help="only say if a client looking at this pane can show "
                   "images: exit 0 yes, 3 no")
    p.add_argument("--hold", action="store_true", help="keep it on screen until stopped: clear the pane, draw it, "
                   "and draw it again after every resize (tmux drops images when a pane changes size)")
    p.add_argument("--caption", default="", help="a line above the image")
    p = sub.add_parser("qr", help="a sign-in panel in this tmux pane: a QR code of URL, links, an optional code")
    p.add_argument("url", nargs="?", help="what the QR code opens (the sign-in page)")
    p.add_argument("--caption", default="", help="a line above the QR code")
    p.add_argument("--code", default="", help="a one-time code to show prominently (GitHub's device flow)")
    p.add_argument("--local-url", default="", help="the link for the tower's own browser (a localhost redirect only "
                   "works there); the link for another browser is always URL")
    p.add_argument("--hold", action="store_true", help="keep it on screen until stopped: redraw after every resize "
                   "and when someone switches to this tab. For a script: start it in the background, kill it after")
    p.add_argument("--keys", action="store_true", help="with --hold, read the terminal: c + Enter copies the code "
                   "(or the link), l + Enter the link. Not for scripts that read the terminal themselves")
    p.add_argument("--hint", default="", help="a line under the links (what the user should do next)")
    p.add_argument("--footer", default="", help="more lines under it")
    p.add_argument("--paste", action="store_true", help="with --hold: the command reads a code typed into this "
                   "terminal; the browser's sign-in panel gets a field that types it here")
    p.add_argument("--panel-window", default="", help="with --hold: the tmux window (@id) whose tab shows the "
                   "browser's sign-in panel (default $AGENT_TOWER_SIGNIN_WINDOW, else this pane's); given, it holds "
                   "even where no client can draw images")
    p.add_argument("--svg", action="store_true", help="no panel: print the QR code of URL as SVG")
    p.add_argument("--copy", metavar="TEXT", help="no panel: put TEXT on the clipboard of the user's device")
    p = sub.add_parser("notify", help="push a notification to the browser terminal's notification devices")
    p.add_argument("message")
    p.add_argument("--title")
    p.add_argument("--session", help="session key (default: the calling session, if any)")
    p.add_argument("--force", action="store_true", help="skip the rate limits")
    p.add_argument("--button", action="append", dest="buttons", metavar="LABEL",
                   help="a button (at most 2); its label comes back as your next message when tapped")
    p = sub.add_parser("ping", help="when this session pushes a notification by itself (the /pingme skill)")
    p.add_argument("action", choices=("on", "off", "list"))
    p.add_argument("kinds", nargs="*", help="input, done, blocked, run (off: none = all)")
    p.add_argument("--delay", type=float, help="seconds to wait before pushing (input/done)")
    p.add_argument("--once", action="store_true", help="drop the rule after its first push")
    p.add_argument("--hours", type=float, default=24, help="expiry; 0 = never (default 24)")
    p.add_argument("--note", help="added to every push of this rule")
    p.add_argument("--everyone", action="store_true", help="rule for every session")
    p.add_argument("--session", help="session key (default: the calling session)")
    p = sub.add_parser("inbox", help="notifications the hooks recorded (list), or mark sessions' ones read (read KEY…)")
    p.add_argument("action", nargs="?", choices=("list", "read"), default="list")
    p.add_argument("keys", nargs="*", help="read: session keys whose notifications the user has seen")
    p.add_argument("--unread", action="store_true", help="list: only unread or still open")
    p.add_argument("-n", type=int, default=30)
    p = sub.add_parser("messages", help="messages between sessions (the message_session tool): sessions, "
                                        "send TO (text on stdin), show ID")
    p.add_argument("action", choices=("sessions", "send", "show", "deliver"))
    p.add_argument("target", nargs="?", help="send: a tab name or session key; show: the message's id")
    p.add_argument("--session", help="the sending session's key (default: the calling session)")
    p = sub.add_parser("mcp-remote", help="the Tower's MCP for your own chat bot over HTTP (Tower control → MCP): "
                                          "status, serve, mode act|read|off, rotate (a new token), calls, "
                                          "bundle --url URL (a Claude Desktop MCP Bundle on stdout), public URL, approve|deny ID, "
                                          "revoke ID (Claude connector sign-ins), node setup|status|off (a Tailscale node in this container "
                                          "that makes the MCP public)")
    p.add_argument("action", nargs="?", default="status", choices=("status", "serve", "mode", "rotate", "calls",
                                                                     "bundle", "public", "approve", "deny", "revoke", "node"))
    p.add_argument("value", nargs="?", help="mode: act, read or off; public: https://… (empty: none); approve, deny: "
                                            "a sign-in's id; revoke: a connection's id; node: setup, status or off")
    p.add_argument("--url", help="bundle: the tower's MCP address, as the client reaches it (https://…/mcp)")
    p.add_argument("--hostname", default="tower-mcp", help="node setup: the node's name, so the address is "
                                                           "https://NAME.<tailnet>.ts.net (default tower-mcp)")
    p.add_argument("--json", action="store_true", help="one line of JSON")
    p = sub.add_parser("questions", help="questions for the user, answered in the browser terminal (the ask_user tool): "
                                         "show ID, or ask (JSON list on stdin)")
    p.add_argument("action", choices=("ask", "show", "send", "resend", "dismiss", "deliver", "request", "request-worker"))
    p.add_argument("args", nargs="*", help="the question list's id; request: a tmux pane")
    p.add_argument("--json", action="store_true", help="show: as JSON")
    p.add_argument("--replace", action="store_true", help="ask: instead of the open ones, not added to them")
    p.add_argument("--session", help="ask: session key (default: the calling session)")
    p = sub.add_parser("dock", help="the Tower's panels in OpenCode 2's dock (opencode2_gui): state SESSION, or act "
                                    "SESSION with the action as JSON on stdin")
    p.add_argument("action", choices=("state", "act"))
    p.add_argument("session", help="the session key (OpenCode's session id)")
    p = sub.add_parser("web", help="the web app (web.py): status, on / off (start page web / terminal), serve")
    p.add_argument("action", nargs="?", default="status", choices=("status", "on", "off", "serve"))
    p.add_argument("--port", type=int, help="serve: the app's port (default 47900)")
    p.add_argument("--opencode-port", type=int, help="serve: its OpenCode server's port (default 47811)")
    p.add_argument("--browser", help="serve: the tower's browser/ folder (default: beside src/)")
    p = sub.add_parser("web-tabs", help="sessions shown in a web tower's tabs (web_tabs.py): sync reopens the ones only "
                                        "unloaded by a server restart")
    p.add_argument("action", choices=("sync",))
    p = sub.add_parser("speech", help="spoken replies the browser reads aloud (the speak tool): say TEXT (or stdin), "
                                      "show ID")
    p.add_argument("action", choices=("say", "show"))
    p.add_argument("args", nargs="*", help="say: the text; show: the spoken reply's id")
    p.add_argument("--json", action="store_true", help="show: as JSON")
    p.add_argument("--session", help="say: session key (default: the calling session)")
    p = sub.add_parser("drafts", help="message drafts beside the session, to copy or stage (the draft_message tool): "
                                      "show ID, add (JSON list on stdin), open, result ID --staged|--failed")
    p.add_argument("action", choices=("add", "show", "open", "stage", "shorten", "done", "result", "deliver"))
    p.add_argument("args", nargs="*", help="the draft's id (show: one or more)")
    p.add_argument("--json", action="store_true", help="show: as JSON")
    p.add_argument("--replace", action="store_true", help="add: put the open drafts away first")
    p.add_argument("--session", help="add, open: session key (default: the calling session)")
    p.add_argument("--staged", action="store_true", help="result: the draft is staged in Slack")
    p.add_argument("--failed", action="store_true", help="result: staging failed (say why with --reason)")
    p.add_argument("--link", help="result --staged: the link to the staged draft")
    p.add_argument("--reason", help="result --failed: why, in words the user can act on")
    p = sub.add_parser("dagu", help="a Dagu workflow beside this session (prototype): open NAME [--start [--param NAME=VALUE]], close")
    p.add_argument("action", choices=("open", "close", "dismiss", "watch"))
    p.add_argument("name", nargs="?", help="the workflow's name; close: only this one; dismiss: a row's id")
    p.add_argument("--start", action="store_true", help="open: start a run too")
    p.add_argument("--param", action="append", default=[], metavar="NAME=VALUE", help="open --start: a value for the run; repeat it")
    p.add_argument("--session", help="session key (default: the calling session)")
    p = sub.add_parser("tab-rename", help="type /rename NAME into an agent pane once it is idle (agent_set_tab's worker)")
    p.add_argument("pane")
    p.add_argument("name")
    sub.add_parser("opencode", help="start opencode with its web page beside it; arguments are opencode's own")
    p = sub.add_parser("plan", help="the plan pane: an agent's steps, live (off until you open it)")
    p.add_argument("session", nargs="?", help="session key (default: the agent in --pane or this tmux pane)")
    p.add_argument("--pane", help="tmux pane of the agent (default: $TMUX_PANE)")
    p.add_argument("--toggle", action="store_true", help="open the pane beside the agent, or close it if open")
    p.add_argument("--width", type=int, default=46, help="pane width in columns (default 46)")
    p = sub.add_parser("usage", help="cost of sessions (any CLI, at list prices) and subscription limits, as JSON "
                                     "(the browser terminal's tabs)")
    p.add_argument("sessions", nargs="*", help="session ids")
    p = sub.add_parser("tokens", help="token use of Claude, Codex and opencode sessions (tokens.py)")
    p.add_argument("--by", choices=("session", "day", "model"), default="session")
    p.add_argument("--days", type=float, default=7, help="how far back (default 7; 0 = everything)")
    p.add_argument("--csv", action="store_true", help="every stored row (session or subagent, hour, model) as CSV")
    p.add_argument("--json", action="store_true", help="live sessions, days and closed sessions as data, as last "
                                                       "counted (Tower control in the browser)")
    p.add_argument("-n", type=int, default=30, help="rows of the table (default 30)")
    sub.add_parser("statusline", help="Claude Code's status line: saves the subscription rate limits for Tower "
                                      "control and prints model, context and 5h/weekly use")
    p = sub.add_parser("bird", help="the drinking bird's frames as JSON (Tower control draws it in the browser)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("cron", help="scheduled jobs that open or resume agent tabs (no action: run the scheduler "
                                    "alone; the Tower home pane runs it otherwise)")
    p.add_argument("action", nargs="?", choices=("list", "add", "save", "rm", "pause", "unpause", "run", "queue", "next",
                                                    "peek", "notes", "report", "choose", "followup", "mute", "deliver", "decision",
                                                    "nudge", "redraft", "worksession"),
                   help="save: a job as JSON on stdin (old_name renames); next EXPR: its next runs; "
                        "peek NAME: its session's screen or last turns; notes NAME: print its handover notes, or "
                        "set them from stdin (empty clears); report NAME --status …: a run's outcome; "
                        "choose NAME: a click on a suggested action, as JSON on stdin; mute NAME: {key, minutes, change} on stdin; decision NAME N: show one; "
                        "nudge NAME: rewrite a draft, JSON on stdin; redraft NAME --actions: a run's new drafts")
    p.add_argument("name", nargs="?")
    p.add_argument("extra", nargs="?", help="deliver, decision: the decision's number")
    p.add_argument("--status", help="report: ok, warn or fail")
    p.add_argument("--message", help="report: one line")
    p.add_argument("--summary", help="report: a few lines on what the run did and found")
    p.add_argument("--digest", help="report: the current state for the user (first line a headline)")
    p.add_argument("--url", help="report: a link to what the run made or changed (a Slack thread, a PR)")
    p.add_argument("--actions", help="report: suggested actions as a JSON list (see the cron_jobs tool); redraft: "
                   "[{id, draft}]")
    p.add_argument("--notes", help="report: the handover notes for the next run")
    p.add_argument("--items", help="report: the old items= (see the cron_jobs tool)")
    p.add_argument("--focusons", help="report: all focusons that need the user now, as a JSON list (cron_jobs tool)")
    p.add_argument("--preview", help="report: the evidence's text, e.g. the staged draft")
    p.add_argument("--when", help="cron expression in local time: minute hour day-of-month month day-of-week")
    p.add_argument("--prompt")
    p.add_argument("--mode", choices=("open", "resume"), help="open: a fresh session every run (default); "
                   "resume: one long session (with --session)")
    p.add_argument("--folder", help="open: the folder of the new tab (default ~)")
    p.add_argument("--session", help="resume: the Claude session id")
    p.add_argument("--model", help="claude --model for every run: opus, sonnet, haiku, fable or a model id "
                                   "(default: the user's default model)")
    p.add_argument("--paused", action="store_true", help="add it paused")
    p.add_argument("--agent", choices=("claude", "opencode"), help="what every run starts: claude or opencode (an "
                   "OpenCode 2 tab; default: the Tower's default agent, `agent-tower default-agent`; a bare --model such as sonnet is Claude Code's through it)")
    p = sub.add_parser("confirm", help="a yes only the user can give, with a passkey on their phone: ask TEXT --key KEY; add NAME "
                       "sets a phone up; keys lists them (docs/confirm.md)")
    p.add_argument("action", choices=("ask", "add", "keys", "show", "answer"))
    p.add_argument("args", nargs="*")
    p.add_argument("--key", action="append", help="ask: a key that may answer, as `add` printed it; repeat it")
    p.add_argument("--minutes", type=int, default=15, help="how long to wait")
    p = sub.add_parser("rules", help="standing rules from the user for the agents: list; set TEXT [--scope S] [--hours H]; "
                       "confirm ID (the user's yes, as in Tower control); end ID (docs/remote-mcp.md)")
    p.add_argument("action", nargs="?", choices=("list", "set", "confirm", "end"), default="list")
    p.add_argument("args", nargs="*")
    p.add_argument("--scope", help="set: all (default), or a tab or session name")
    p.add_argument("--hours", type=float, help="set: ends by itself after this long")
    p = sub.add_parser("push", help="Web Push plumbing for the browser terminal")
    p.add_argument("action", choices=("key", "subscribe", "unsubscribe", "devices", "test", "log", "check", "fire",
                                       "button", "type", "cron", "question", "watch", "watch-fire"))
    p.add_argument("args", nargs="*")
    p.add_argument("--label")
    args = ap.parse_args(argv)

    if args.cmd in ("install", "uninstall") and args.opencode:
        from . import installer
        if args.codex or args.settings or args.claude_md or args.no_claude_md:
            ap.error("use XDG_CONFIG_HOME to choose the opencode configuration directory")
        return installer.configure_opencode(args.cmd, mcp=not args.no_mcp, dry_run=getattr(args, "dry_run", False))
    if args.cmd in ("install", "uninstall") and args.codex:
        from . import installer
        if args.settings or args.claude_md or args.no_claude_md:
            ap.error("use CODEX_HOME to choose the Codex configuration directory")
        return installer.configure_codex(args.cmd, mcp=not args.no_mcp, dry_run=getattr(args, "dry_run", False))

    from .config import load_config
    cfg = load_config()

    if args.cmd in (None, "home"):
        from . import home
        if getattr(args, "json", False):
            print(json.dumps(home.as_json(cfg), default=str))
            return 0
        return home.run(cfg)
    elif args.cmd == "ui":
        from .tui import run
        run(cfg, all_workspaces=getattr(args, "all", False))
    elif args.cmd == "mcp":
        from .mcp_server import main as mcp_main
        mcp_main(codex=args.codex)
    elif args.cmd == "install":
        from . import installer
        installer.install(args.settings or installer.DEFAULT_SETTINGS, mcp=not args.no_mcp, dry_run=args.dry_run,
                          claude_md=None if args.no_claude_md else (args.claude_md or installer.DEFAULT_CLAUDE_MD))
    elif args.cmd == "uninstall":
        from . import installer
        installer.uninstall(args.settings or installer.DEFAULT_SETTINGS, mcp=not args.no_mcp,
                            claude_md=None if args.no_claude_md else (args.claude_md or installer.DEFAULT_CLAUDE_MD))
    elif args.cmd == "statusline":
        from . import subscriptions
        try:
            payload = json.loads(sys.stdin.read() or "{}")
            payload = payload if isinstance(payload, dict) else {}
        except ValueError:
            payload = {}
        try:
            subscriptions.save_claude_limits(payload)
            subscriptions.save_claude_context(payload)
        except OSError:
            pass   # a status line must always print
        print(subscriptions.statusline_text(payload))
    elif args.cmd == "usage":
        from . import db, subscriptions, tokens
        conn = db.connect(cfg.db)
        found = tokens.by_session(conn, args.sessions)
        print(json.dumps({
            "sessions": {sid: {"usd": round(tokens.usd(total), 4), "text": tokens.cost_text(total)}
                         for sid, total in found.items()},
            "limits": [{"name": sub["name"], "level": sub.get("level"),
                        "limits": [{"name": lim["name"], "used_pct": lim["used_pct"], "stale": lim.get("stale")}
                                   for lim in sub["limits"]]}
                       for sub in subscriptions.collect() if sub.get("signed_in") and sub["limits"]]}))
    elif args.cmd == "tokens":
        from . import db, tokens
        conn = db.connect(cfg.db)
        if args.json:   # no scan: the first one reads every transcript and takes longer than the page waits
            print(json.dumps(tokens.stats(conn, Path.home())))
            return 0
        tokens.scan(conn, Path.home())
        tokens.report(conn, Path.home(), by=args.by, days=args.days, as_csv=args.csv, limit=args.n)
    elif args.cmd == "bird":
        from .bird import frames_json
        print(json.dumps(frames_json(), separators=(",", ":")))
    elif args.cmd == "cron":
        from . import cron
        return cron.cli(cfg, args)
    elif args.cmd == "messages":
        from . import messages
        return messages.cli(cfg, args)
    elif args.cmd == "mcp-remote":
        from . import mcp_remote
        return mcp_remote.cli(cfg, args)
    elif args.cmd == "questions":
        from . import questions
        return questions.cli(cfg, args)
    elif args.cmd == "drafts":
        from . import drafts
        return drafts.cli(cfg, args)
    elif args.cmd == "dock":
        from . import dock
        return dock.cli(cfg, args)
    elif args.cmd == "web":
        from . import web
        return web.cli(cfg, args)
    elif args.cmd == "web-tabs":
        from . import web_tabs
        return web_tabs.cli(cfg, args)
    elif args.cmd == "speech":
        from . import speech
        return speech.cli(cfg, args)
    elif args.cmd == "dagu":
        from . import dagu
        return dagu.cli(cfg, args)
    elif args.cmd == "tab-rename":
        from . import tabs
        return 0 if tabs.rename_when_idle(args.pane, args.name) else 1
    elif args.cmd == "inbox":
        from . import db, inbox
        conn = db.connect(cfg.db)
        if args.action == "read":
            print(json.dumps({"read": inbox.mark_read(conn, args.keys, time.time())}))
        else:
            print(json.dumps(inbox.recent(conn, args.n, unread_only=args.unread), indent=1))
    elif args.cmd == "default-agent":
        from .opencode2 import default_agent
        print(default_agent())
    elif args.cmd == "whoami":
        from . import db
        key = whoami(db.connect(cfg.db), args.pane)
        if not key:
            print("no tower session found for this process or pane", file=sys.stderr)
            return 1
        print(key)
    elif args.cmd == "status":
        from . import db, view
        conn = db.connect(cfg.db)

        def pr(vs, depth=0):
            for v in vs:
                print(f"{'  ' * depth}{view.STATUS_STYLE[v.status][0]} {v.status:9} {view.human_age(v.age):>6}  "
                      f"{view.agent_name(v)[:30]:30}  {view.project_label(v.row)[:24]:24}  "
                      f"obj={(v.original_objective or '-')[:50]}  task={(v.row['current_task'] or '-')[:40]}")
                pr(v.children, depth + 1)
        roots = sorted(view.load(conn, cfg), key=view.sort_key("activity"))
        if args.json:
            print(json.dumps(snapshot(conn, cfg, roots, include_finished=args.all), indent=1, default=str))
        else:
            pr(roots)
    elif args.cmd == "browser-calls":
        from . import browser_calls, codex_panes, db
        found = browser_calls.calls(db.connect(cfg.db, readonly=True), args.since)
        for call in found:   # Codex hooks never record a pane: find a live Codex session's pane by its title
            call["pane"] = call["pane"] or codex_panes.find_pane(call["session"])
        print(json.dumps(found))
    elif args.cmd == "browser-sessions":
        from . import browser_calls, db
        print(json.dumps(browser_calls.sessions_state(db.connect(cfg.db, readonly=True), args.keys, args.since)))
    elif args.cmd == "events":
        from . import db
        conn = db.connect(cfg.db)
        q, params = "SELECT * FROM events", []
        if args.session:
            q += " WHERE session_id=? OR agent_key LIKE ?"
            params = [args.session, args.session + "%"]
        for e in reversed(conn.execute(q + " ORDER BY id DESC LIMIT ?", (*params, args.n)).fetchall()):
            print(f"{datetime.fromtimestamp(e['ts']):%H:%M:%S} {e['source']:4} {(e['agent_key'] or '-')[:20]:20} "
                  f"{e['event_type']:20} {e['summary'] or ''}")
    elif args.cmd in ("register", "update"):
        from . import db, store
        from .hook import calling_session
        conn = db.connect(cfg.db)
        key = args.session or calling_session(conn)
        if not key:
            print("agent-tower: can't identify the calling session; pass --session <session_id>", file=sys.stderr)
            return 1
        if args.cmd == "register":
            print(json.dumps({"agent_key": key, **store.register(conn, key, args.objective, args.success_criteria)}))
        else:
            print(json.dumps({"agent_key": key, **store.status_update(
                conn, key, status=args.status, current_task=args.task, next_action=args.next,
                waiting_for=args.waiting_for, progress_summary=args.progress, plan_steps=args.plan)}))
    elif args.cmd == "plan":
        from . import planpane
        if args.toggle:
            return planpane.toggle(args.pane, args.width)
        return planpane.run(cfg, session=args.session, pane=args.pane)
    elif args.cmd == "run":
        return cmd_run(cfg, args)
    elif args.cmd == "confirm":
        from . import confirm
        return confirm.cli(cfg, args)
    elif args.cmd == "rules":
        from . import rules
        return rules.cli(cfg, args)
    elif args.cmd in ("notify", "ping", "push"):
        return cmd_push(cfg, args)
    elif args.cmd == "qr":
        from . import qr_panel
        return qr_panel.main(args.url, args.caption, args.code, args.local_url, args.hold, args.keys, args.hint,
                             args.footer, args.copy, args.paste, args.panel_window, args.svg)
    elif args.cmd == "image":
        from . import inline_image
        return inline_image.main(args.file, args.cols, args.check, args.hold, args.caption)
    elif args.cmd == "reopen":
        from . import reopen
        return reopen.cli(cfg, args.dry_run)
    elif args.cmd == "runs":
        from . import db, runs
        conn = db.connect(cfg.db)
        for rv in runs.load(conn)[: args.n]:
            r = rv.row
            ep = f"ep {r['epoch']}/{r['total_epochs'] or '?'}" if r["epoch"] is not None else ""
            print(f"{rv.status:9} {r['run_id'][:24]:24} {ep:10} {runs.describe_short(rv):60} "
                  f"{(r['session_key'] or '-')[:8]}")
    elif args.cmd == "scan-logs":
        from . import db, logwatch
        print(f"{logwatch.scan(db.connect(cfg.db), cfg.watches)} new points")
    elif args.cmd == "doctor":
        if args.browse:
            return doctor_browse(cfg, open_tab=args.open)
        if args.opencode:
            return doctor_opencode(cfg)
        return doctor(cfg, codex=args.codex)
    elif args.cmd == "backup":
        from . import db
        print(db.backup(db.connect(cfg.db), cfg.backup_dir, cfg.backups_keep))
    elif args.cmd == "system":
        from . import sysinfo
        rows = sysinfo.collect(network=not args.offline)
        print(json.dumps(sysinfo.as_json(rows), indent=1) if args.json else sysinfo.render_text(rows))
    return 0


def whoami(conn, pane: str | None = None) -> str | None:
    """The live session this process runs under: the nearest `claude` ancestor's session, else the newest live
    session in the tmux pane (`pane`, or $TMUX_PANE)."""
    import os
    from .hook import calling_session
    key = None if pane else calling_session(conn)
    pane = pane or os.environ.get("TMUX_PANE")
    if not key and pane:
        row = conn.execute("SELECT key FROM agents WHERE tmux_pane=? AND kind='session' AND ended_at IS NULL"
                           " ORDER BY last_hook_at DESC LIMIT 1", (pane,)).fetchone()
        key = row["key"] if row else None
    return key


def snapshot(conn, cfg, roots, include_finished=False) -> dict:
    """Everything a supervisor needs in one read: sessions (observed vs reported), signals, background work, runs."""
    from . import codex_panes, dagu, drafts, inbox, questions, runs, speech, view
    now = time.time()
    notes = inbox.by_session(conn)
    asked = questions.by_session(conn)
    drafted = drafts.by_session(conn)
    said = speech.by_session(cfg.home)
    flows = dagu.by_session(cfg.home)

    def agent(v):
        r = v.row
        return {
            "key": v.key, "name": view.agent_name(v), "kind": r["kind"], "agent_type": r["agent_type"],
            "status": v.status, "needs_user": v.needs_user, "idle_for_s": int(v.age), "tmux_pane": r["tmux_pane"],
            # Where to point the user. Codex hooks run in a shared server process, so they never record a
            # pane; find a live Codex session's pane by its terminal title instead.
            "nav_pane": r["tmux_pane"] or (codex_panes.find_pane(r["session_id"])
                                           if r["kind"] == "session" and v.is_active else None),
            "project": r["project_path"],
            "branch": r["git_branch"],
            "objective": {"original": v.original_objective, "current": v.objective},
            "reported": {k: r[k] for k in ("reported_status", "current_task", "next_action", "waiting_for",
                                           "progress_summary")} | {
                "age_s": int(now - r["last_report_at"]) if r["last_report_at"] else None,
                "out_of_date": bool(v.report_stale_s)},
            "in_tool": {"tool": v.in_tool["tool"], "detail": v.in_tool["detail"],
                        "running_s": int(now - v.in_tool["since"])} if v.in_tool else None,
            "observed": {"last_tool": r["last_tool"], "last_tool_detail": r["last_tool_detail"],
                         "observed_wait": r["observed_wait"], "tool_calls": r["tool_calls"],
                         "tool_failures": r["tool_failures"], "last_error": r["last_tool_error"],
                         "last_user_prompt": (r["last_prompt"] or "")[:300] or None},
            "background": v.background,
            "blockers": [b["description"] for b in v.open_blockers],
            "signals": [{"level": s.level, "code": s.code, "text": s.text} for s in v.signals],
            "children": [agent(c) for c in v.children if include_finished or c.is_active],
            # The session that started this one in its own tab (/delegate); its tabs are listed under "delegated".
            "delegated_by": r.get("delegated_by") if r["kind"] == "session" else None,
            # Hook-only view for the browser tabs: nothing here depends on what the agent reported.
            "state": hook_state(v, notes.get(v.key)),
            "running": running(conn, v) if r["kind"] == "session" else None,
            "notifications": notes.get(v.key) if r["kind"] == "session" else None,
            "questions": asked.get(v.key) if r["kind"] == "session" else None,
            "drafts": drafted.get(v.key) if r["kind"] == "session" else None,
            "speech": said.get(v.key) if r["kind"] == "session" else None,
            "dagu": flows.get(v.key) if r["kind"] == "session" else None,
        }
    sessions = [agent(v) for v in roots if include_finished or v.is_active]
    delegated: dict[str, list[dict]] = {}
    for a in sessions:
        if a["delegated_by"]:
            delegated.setdefault(a["delegated_by"], []).append(
                {"key": a["key"], "name": a["name"], "kind": "delegated", "status": a["status"],
                 "state": a["state"], "nav_pane": a["nav_pane"]})
    for a in sessions:
        a["delegated"] = delegated.get(a["key"], [])   # tabs it started, apart from its subagents ("children")
    rs = [{"run_id": rv.row["run_id"], "name": rv.row["name"], "status": rv.status, "session": rv.row["session_key"],
           "epoch": rv.row["epoch"], "total_epochs": rv.row["total_epochs"], "primary_metric": rv.pm,
           "latest": rv.latest, "best": rv.best, "target": rv.row["target"], "beat_target": rv.beat_target,
           "sec_per_epoch": rv.epoch_s, "eta_s": rv.eta_s, "link": rv.row["link"],
           "signals": [{"level": lvl, "text": t} for lvl, t in rv.signals]}
          for rv in runs.load(conn) if include_finished or rv.is_active or rv.status in ("failed",)]
    attention = [{"key": a["key"], "name": a["name"], "status": a["status"], "signals": a["signals"],
                  "blockers": a["blockers"], "waiting_for": a["reported"]["waiting_for"]}
                 for a in sessions if a["status"] in ("blocked", "waiting", "stale", "dead") or a["blockers"]
                 or any(s["level"] in ("alert", "warn") for s in a["signals"]) or a["reported"]["waiting_for"]]
    return {"generated_at": now, "counts": view.counts(roots), "attention": attention, "sessions": sessions, "runs": rs}


SUBAGENT_TOOLS = ("Agent", "Task")   # a subagent call stays open until it hands back: counted as a subagent


def running(conn, v) -> dict:
    """What a session has running now, from hooks: tool calls of this turn that have not returned plus background
    shells and monitors (tools), and subagents that started and have not stopped (subagents)."""
    from . import view
    if v.status in ("dead", "completed", "failed"):
        return {"tools": 0, "subagents": 0}
    calls = [t for t in view.open_tools(conn, v.key) if t["tool"] not in SUBAGENT_TOOLS] \
        if v.row["status"] in ("working", "waiting") else []
    shells = [t for t in v.background if t.get("type") not in view.AGENT_TASK_TYPES]
    background_agents = sum(1 for t in v.background if t.get("type") in view.AGENT_TASK_TYPES)
    return {"tools": len(calls) + len(shells), "subagents": max(v.running_children, background_agents)}


def hook_state(v, notes: dict | None) -> str:
    """dead | stale | needs_you (a permission prompt or question is open) | working | background | idle."""
    if v.status in ("dead", "completed", "failed"):
        return v.status
    if notes and notes["open"]:
        return "needs_you"   # an open prompt with nothing happening is waiting, not stale
    if v.status == "stale":
        return "stale"
    if v.row["status"] == "working" or v.in_tool:
        return "working"
    if v.background or v.running_children:
        return "background"
    return "idle"


def cmd_push(cfg, args) -> int:
    from . import db, push
    from .hook import calling_session

    conn = db.connect(cfg.db)

    def out(obj) -> int:
        print(json.dumps(obj, indent=1, default=str))
        return 0 if not isinstance(obj, dict) or obj.get("ok", True) else 1

    def session() -> str | None:
        from .runs import _top_session
        k = args.session or calling_session(conn)
        return _top_session(conn, k) if k else None

    if args.cmd == "notify":
        return out(push.notify(conn, cfg.home, args.message, title=args.title, session_key=session(),
                               force=args.force, buttons=args.buttons))
    if args.cmd == "ping":
        k = "*" if args.everyone else session()
        if not k:
            print("agent-tower: can't identify the calling session; pass --session or --everyone", file=sys.stderr)
            return 1
        if args.action == "on":
            return out(push.set_rules(conn, k, args.kinds or ["input", "done"], delay_s=args.delay, once=args.once,
                                      hours=args.hours or None, note=args.note))
        if args.action == "off":
            return out(push.clear_rules(conn, k, args.kinds or None))
        return out({"session": k, "rules": push.list_rules(conn, None if args.everyone else k),
                    "devices": push.count_subscriptions(conn)})
    a = args.args
    if args.action == "key":
        print(push.public_key(cfg.home))
        return 0
    if args.action == "subscribe":   # the subscription JSON on stdin (window_bar.py)
        return out(push.subscribe(conn, json.loads(sys.stdin.read()), label=args.label))
    if args.action == "unsubscribe":
        return out(push.unsubscribe(conn, json.loads(sys.stdin.read()).get("endpoint", "")))
    if args.action == "devices":
        return out([{"label": r["label"], "since": datetime.fromtimestamp(r["created_at"]).isoformat(" ", "minutes"),
                     "last_ok": r["last_ok_at"] and datetime.fromtimestamp(r["last_ok_at"]).isoformat(" ", "minutes"),
                     "last_error": r["last_error"]} for r in push.subscriptions(conn)])
    if args.action == "test":
        return out(push.notify(conn, cfg.home, " ".join(a) or "Test from Agent Tower: notifications work.",
                               kind="test", force=True))
    if args.action == "log":
        return out([dict(r) for r in conn.execute("SELECT * FROM push_log ORDER BY id DESC LIMIT 20")])
    if args.action == "check":   # detached, from the hook: <key> <kind> <since> <delay>
        key, kind, since, delay = a[0], a[1], float(a[2]), float(a[3])
        time.sleep(max(0.0, since + delay - time.time()))
        return out(push.check(conn, cfg.home, key, kind, since))
    if args.action == "button":  # a notification button was tapped: {"id": push_log id, "action": ...} on stdin
        tap = json.loads(sys.stdin.read() or "{}")
        try:
            push_id = int(tap.get("id"))
        except (TypeError, ValueError):
            return out({"ok": False, "text": "Not a notification button."})
        return out(push.press(conn, push_id, str(tap.get("action") or ""), home=cfg.home))
    if args.action == "cron":    # detached, from a cron report with actions: <job> <report at>
        return out(push.cron_push(conn, cfg.home, a[0], float(a[1])))
    if args.action == "type":    # detached, from a say: button: <pane> <text>
        from . import tabs
        return 0 if tabs.send_when_idle(a[0], a[1], timeout=3600) else 1   # typed, or handed to OpenCode
    if args.action == "question":   # detached, from ask_user: <key> <body>
        return out(push.question_push(conn, cfg.home, a[0], a[1] if len(a) > 1 else ""))
    if args.action == "watch":   # detached, from the hook, for the chat bot's watches: <key> <kind> <since> <delay>
        key, kind, since, delay = a[0], a[1], float(a[2]), float(a[3])
        time.sleep(max(0.0, since + delay - time.time()))
        return out(push.check_watch(conn, cfg.home, key, kind, since))
    if args.action == "watch-fire":   # detached, from an MCP report: <key> <kind> <detail>
        return out(push.fire_watches(conn, cfg.home, a[0], a[1], a[2] if len(a) > 2 else None))
    if args.action == "fire":    # detached, from an MCP report: <key> <kind> <detail>
        return out(push.fire(conn, cfg.home, a[0], a[1], a[2] if len(a) > 2 else None))
    return 2


def cmd_run(cfg, args) -> int:
    """Never fails loudly: training scripts must not die because the tower is broken."""
    try:
        from . import db, runs
        from .hook import calling_session
        metrics = {}
        for m in args.metric:
            k, _, v = m.partition("=")
            metrics[k.strip()] = v
        epoch = total = None
        if args.epoch:
            e, _, t = args.epoch.partition("/")
            epoch, total = int(e), (int(t) if t else None)
        conn = db.connect(cfg.db)
        session = args.session or calling_session(conn)
        res = runs.report(conn, args.run_id, reporter=session, name=args.name, epoch=epoch, total_epochs=total,
                          step=args.step, metrics=metrics, status=args.status, primary_metric=args.primary,
                          higher_is_better=False if args.lower_is_better else None, target=args.target,
                          link=args.link, note=args.note, source="cli")
        print(json.dumps(res))
    except Exception as e:
        print(f"agent-tower run: ignored error: {e}", file=sys.stderr)
    return 0


def doctor_opencode(cfg) -> int:
    """The opencode side: plugin installed and current, MCP registered, hook runs."""
    import shutil
    import subprocess
    from . import installer
    home = installer.opencode_home()
    plugin = home / "plugins" / installer.OPENCODE_PLUGIN
    exe = installer.binary()
    current = plugin.exists() and plugin.read_text() == installer.opencode_plugin_text(exe)
    print(f"opencode  {shutil.which('opencode') or 'NOT ON PATH'}")
    print(f"plugin    {plugin}: " + ("current" if current else "outdated" if plugin.exists() else "missing"))
    try:
        servers = installer._load(home / "opencode.json").get("mcp") or {}
    except ValueError:
        servers = {}
    registered = installer.MCP_NAME in servers
    print(f"mcp       {'registered' if registered else 'not registered'} ({home / 'opencode.json'})")
    t0 = time.time()
    r = subprocess.run([shutil.which("agent-tower") or sys.argv[0], "hook", "--opencode"],
                       input=json.dumps({"hook_event_name": "Doctor"}), capture_output=True, text=True)
    print(f"hook run  exit={r.returncode} {1000 * (time.time() - t0):.0f}ms")
    return 0 if current and registered else 1


def _browse_latest() -> str | None:
    """The newest browse on npm, which the Chrome Web Store's extension follows; None offline."""
    import urllib.request
    try:
        with urllib.request.urlopen("https://registry.npmjs.org/@opencode%2fbrowse-linux-x64", timeout=5) as r:
            return json.load(r).get("dist-tags", {}).get("latest")
    except Exception:
        return None


def doctor_browse(cfg, *, open_tab: bool = False) -> int:
    """OpenCode in the user's own Chrome (dock.py's My Chrome): what the panel checks, and with --open a real tab."""
    from . import dock
    b = dock._browse(cfg.home)
    if b is None:
        print("browse    not installed (or TOWER_BROWSE=off)")
        return 1
    v = b.get("versions") or {}
    print(f"relay     {'running' if b['relay'] else 'NOT RUNNING'}" + (f" on port {b.get('port')}, browse {v.get('relay')}"
                                                                        if b["relay"] else ""))
    print(f"address   {b.get('address') or 'not set'}")
    names = ", ".join(x["name"] + ("" if x["connected"] else " (offline)") for x in b.get("browsers", [])) or "none"
    print(f"browser   {'connected' if b['connected'] else 'NOT CONNECTED'}: {names}"
          + (f", extension {v.get('extension')}" if v.get("extension") else ""))
    print(f"tabs      {len(b.get('tabs', []))} agent or lent tabs")
    latest = _browse_latest()
    if latest and v.get("relay") and latest != v["relay"]:
        print(f"update    browse {latest} is out (the tower has {v['relay']}): raise BROWSE_VERSION in docker/Dockerfile "
              "(docs/releasing.md, \"browse\"); the extension updates itself from the Chrome Web Store")
    for problem in b.get("problems", []):
        print(f"problem   {problem}")
    ok = b["relay"] and b["connected"] and not b.get("problems")
    if open_tab and b["connected"]:
        t0 = time.time()
        code, out = dock._browse_run("navigate", "about:blank", "--json", json.dumps({"group": "tower check"}), timeout=30)
        try:
            tab = json.loads(out).get("tab") if code == 0 else None
        except ValueError:
            tab = None
        closed = tab is not None and dock._browse_run("tabs", "--json", json.dumps({"action": "close", "tab": tab}))[0] == 0
        print(f"open      {'opened and closed a tab' if closed else 'FAILED: ' + dock._short(out, 200)}"
              f" ({1000 * (time.time() - t0):.0f}ms)")
        ok &= closed
    return 0 if ok else 1


def doctor(cfg, *, codex: bool = False) -> int:
    import shutil
    import subprocess
    from . import db, installer
    ok = True
    print(f"home      {cfg.home}")
    print(f"db        {cfg.db}  ({cfg.db.stat().st_size // 1024} KiB)" if cfg.db.exists() else f"db        {cfg.db} (missing)")
    print(f"log       {cfg.log_path}")
    conn = db.connect(cfg.db)
    print(f"schema    v{conn.execute('PRAGMA user_version').fetchone()[0]}  journal={conn.execute('PRAGMA journal_mode').fetchone()[0]}")
    n = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    last = conn.execute("SELECT max(ts) FROM events WHERE source='hook'").fetchone()[0]
    print(f"events    {n}  last hook {('%.0fs ago' % (time.time() - last)) if last else 'never'}")
    print(f"binary    {shutil.which('agent-tower') or 'NOT ON PATH'}")
    path = installer.codex_home() / "hooks.json" if codex else installer.DEFAULT_SETTINGS
    expected = installer.CODEX_EVENTS if codex else installer.EVENTS
    matches = installer.is_codex_hook if codex else installer.is_ours
    hooks = installer._load(path).get("hooks") or {}
    missing = [event for event in expected
               if not any(matches(h) for group in hooks.get(event, []) for h in group.get("hooks", []))]
    print(f"hooks     {len(expected) - len(missing)}/{len(expected)} installed"
          + (f"  missing: {', '.join(missing)}" if missing else ""))
    ok &= not missing
    try:
        r = subprocess.run(["codex" if codex else "claude", "mcp", "get", installer.MCP_NAME],
                           capture_output=True, text=True, timeout=20)
        print(f"mcp       {'registered' if r.returncode == 0 else 'not registered'}")
        ok &= r.returncode == 0
    except Exception as e:
        print(f"mcp       check failed: {e}")
        if codex:
            ok = False
    t0 = time.time()
    command = [shutil.which("agent-tower") or sys.argv[0], "hook"]
    if codex:
        command.append("--codex")
    r = subprocess.run(command, input=json.dumps({"hook_event_name": "Doctor"}), capture_output=True, text=True)
    print(f"hook run  exit={r.returncode} {1000 * (time.time() - t0):.0f}ms")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
