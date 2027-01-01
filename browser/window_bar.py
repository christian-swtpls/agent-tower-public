"""Add a touch window bar to ttyd and switch windows in the tmux session each page is attached to."""
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
import hashlib
import json
import signal
import os
import shlex
import shutil
from pathlib import Path
import re
import secrets
import socket
from socketserver import ThreadingUnixStreamServer
import subprocess
import sys
import tomllib
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit

import cdp
import desktop
import devices
import resume
import tab_groups
import tab_load
import score_state
import issue_info
import tab_owners
import time

ROOT = Path(__file__).resolve().parent
TMUX = "/usr/bin/tmux"
WINDOW_ACTION_LOCK = Lock()
NAME_PATTERN = r"[^;\x00-\x1f\x7f]{1,48}"


def run_tmux(*args):
    if TAB_SWITCHING.intersection(args) or ("new-window" in args and "-d" not in args):
        tab_trace(f"server {sys._getframe(1).f_code.co_name} {' '.join(args)}")
    return subprocess.check_output([TMUX, *args], text=True, timeout=3, stderr=subprocess.DEVNULL)


# Tab-switch trace: one timeline of every change of a tab's active window, to find the switches nobody clicked.
# Three writers: tmux (a session-window-changed hook in every session, set by ensure_trace_hooks), this server (each
# tmux command it sends that can move a tab, with the function that sent it) and the page (each change it shows and
# its cause, via POST /client-log?trace=1). Times are UTC with milliseconds; read it with
#   tail -f ~/.local/share/browser-tmux/tab-trace.log
TAB_TRACE = Path.home() / ".local/share/browser-tmux/tab-trace.log"
TAB_TRACE_MAX = 2_000_000
TAB_SWITCHING = {"select-window", "switch-client", "kill-window", "next-window", "previous-window", "last-window",
                 "swap-window", "move-window", "unlink-window"}
TRACE_HOOK = (f"run-shell -b \"printf '%s tmux %s %s %s\\\\n' \\\"$(date -u +%H:%M:%S.%3N)\\\" "
              f"#{{q:hook_session_name}} #{{window_id}} #{{q:window_name}} >> {TAB_TRACE}\"")
TRACE_HOOK_INDEX = 9   # after the hooks a session sets for itself (attach-session.sh sets [0] on each view)
_trace_hooks_checked = 0.0


def tab_trace(line):
    try:
        if TAB_TRACE.exists() and TAB_TRACE.stat().st_size > TAB_TRACE_MAX:
            TAB_TRACE.replace(TAB_TRACE.with_suffix(".old.log"))
        stamp = time.strftime("%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}"
        with TAB_TRACE.open("a") as log:
            log.write(stamp + " " + line.rstrip("\n").replace("\n", "\n             ") + "\n")
    except OSError:
        pass


def ensure_trace_hooks():
    """The trace hook globally and in every session with hooks of its own (a session's own session-window-changed
    hides the global one, and every view has one). At most every 10 s; new views get it on the next check."""
    global _trace_hooks_checked
    if time.monotonic() - _trace_hooks_checked < 10:
        return
    _trace_hooks_checked = time.monotonic()
    hook = f"session-window-changed[{TRACE_HOOK_INDEX}]"
    try:
        if str(TAB_TRACE) not in subprocess.check_output([TMUX, "show-hooks", "-g", "session-window-changed"],
                                                          text=True, timeout=3, stderr=subprocess.DEVNULL):
            subprocess.run([TMUX, "set-hook", "-g", hook, TRACE_HOOK], timeout=3, stderr=subprocess.DEVNULL)
        # attach-session.sh copies it into each view it makes, so a view gets it from its first switch.
        subprocess.run([TMUX, "set-option", "-g", "@tab_trace_hook", TRACE_HOOK], timeout=3, stderr=subprocess.DEVNULL)
        names = sessions()
    except (subprocess.SubprocessError, OSError):
        return
    for name in names:   # "=name:" (a pane target): show-hooks -t refuses a bare "=name"
        try:
            own = subprocess.check_output([TMUX, "show-hooks", "-t", f"={name}:", "session-window-changed"],
                                          text=True, timeout=3, stderr=subprocess.DEVNULL)
            if "[" in own and str(TAB_TRACE) not in own:
                subprocess.run([TMUX, "set-hook", "-t", f"={name}:", hook, TRACE_HOOK], timeout=3,
                               stderr=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError):
            continue   # a view that just went away


VIEW_SEP = "__"   # attach-session.sh names each browser tab's view "<session>__<view id>"


def sessions():
    """Every tmux session, per-device views included."""
    return [name for name in run_tmux("list-sessions", "-F", "#{session_name}").splitlines() if name]


def base_session(name):
    return name.split(VIEW_SEP, 1)[0]


# Workspaces: folders listed under `workspaces` in Agent Tower's config. A tmux session belongs to the one its
# start folder is in (else to the default workspace, everything outside them), and a page only shows sessions,
# waiting agents and past sessions of its own session's workspace.
TOWER_CONFIG = Path.home() / ".config/agent-tower/config.toml"


def workspace_roots():
    try:
        import tomllib
        return [str(Path(root).expanduser().resolve())
                for root in tomllib.loads(TOWER_CONFIG.read_text()).get("workspaces", [])]
    except (OSError, ValueError, TypeError):
        return []


def workspace_for(path, roots):
    """The workspace folder `path` lies in, or "" for everything outside them (as agent_tower.config)."""
    if not path:
        return ""
    p = Path(path).expanduser().resolve()
    inside = [root for root in roots if p == Path(root) or Path(root) in p.parents]
    return max(inside, key=len, default="")


def session_workspaces():
    """Base session name -> its workspace. A per-device view's own start folder is ignored."""
    roots = workspace_roots()
    rows = run_tmux("list-sessions", "-F", "#{session_name}\t#{session_path}").splitlines()
    return {name: workspace_for(path, roots) for name, _, path in (row.partition("\t") for row in rows)
            if VIEW_SEP not in name}


def resolve_session(requested, default):
    """Match attach-session.sh: an unknown or missing session means the default one."""
    return requested if isinstance(requested, str) and requested in sessions() else default


VIEW_ID = re.compile(r"[a-z0-9]{1,32}")


def resolve_view(requested, view, default):
    """(session, missing view id). A page names its own view (attach-session.sh: "<session>__<view>"); it is gone
    while the page is away (it goes with its client) and until the terminal attaches again. Meanwhile the page is
    answered from the base session, with the view's remembered tab as the active one (missing = the view id),
    never with the base session's own tab: that showed another tab for a moment on every return."""
    if not (isinstance(view, str) and VIEW_ID.fullmatch(view)):
        return resolve_session(requested, default), None
    names = sessions()
    base = base_session(requested if isinstance(requested, str) and requested in names else default)
    own = f"{base}{VIEW_SEP}{view}"
    return (own, None) if own in names else (base, view)


def view_tab(view):
    """The tab a view was last on (attach-session.sh keeps it in @view_tab_<view>), or None."""
    try:
        return run_tmux("show-options", "-gqv", f"@view_tab_{view}").strip() or None
    except (subprocess.SubprocessError, OSError):
        return None


def with_view_tab(result, view):
    """The tab list with the missing view's remembered tab as the active one, when that tab still exists."""
    remembered = view_tab(view)
    if not any(window["id"] == remembered for window in result):
        return result
    tab_trace(f"server view {view} missing: showing its tab {remembered}")
    return [dict(window, active=window["id"] == remembered) for window in result]


def select_for_missing_view(view, target, current):
    """A switch while the page's view is gone: remembered for the view (it opens there when the terminal attaches
    again), so the base session, which other things show, does not move. `current` is the tab list, or just the
    window ids (a quick switch: building the tab list runs `agent-tower status`, seconds on a busy box, and a page on
    a slow connection then gave up and showed its old tab while the server had switched, so the tabs flipped)."""
    ids = [window if isinstance(window, str) else window["id"] for window in current]
    if target not in ids:
        return HTTPStatus.NOT_FOUND, {"error": "That tab is no longer available."}
    tab_trace(f"server view {view} missing: select {target} remembered for it")
    run_tmux("set-option", "-g", f"@view_tab_{view}", target)
    if all(isinstance(window, str) for window in current):
        return HTTPStatus.OK, {"selected": target}
    return HTTPStatus.OK, [dict(window, active=window["id"] == target) for window in current]


def window_ids(session):
    """The session's window ids, from one tmux call (no tab states)."""
    return [line for line in run_tmux("list-windows", "-t", f"={session}", "-F", "#{window_id}").split()
            if re.fullmatch(r"@\d+", line)]


TOWER = shutil.which("agent-tower") or str(Path.home() / ".local/bin/agent-tower")
TOWER_CACHE_S = 2.0
LONG_WAIT_S = 15 * 60   # a dot turns red after waiting this long
_tower_cache = (0.0, ({}, {}))


def tower_panes():
    """(pane -> seconds waiting for agents that need the user, session id -> pane for live sessions).

    "Need the user" is what the hooks saw: a permission prompt or question still open (the Tower's notifications);
    towers older than notifications fall back to the NEED YOU flag. Also refreshes pane_info(). Both empty when
    the Tower is missing or fails.

    Once it has an answer, an old one is returned at once while a background thread asks again: `agent-tower status`
    takes seconds on a busy box, and every tab-list request waited for it (one took 54 s under a load of 87)."""
    global _tower_refreshing
    stamp, cached = _tower_cache
    if time.monotonic() - stamp < TOWER_CACHE_S:
        return cached
    if not stamp:   # no answer yet: wait for the first one
        return _refresh_tower()
    with _tower_lock:
        start, _tower_refreshing = not _tower_refreshing, True
    if start:
        Thread(target=_refresh_tower_in_background, daemon=True).start()
    return cached


_tower_lock = Lock()
_tower_refreshing = False


def _refresh_tower_in_background():
    global _tower_refreshing
    try:
        _refresh_tower()
    finally:
        with _tower_lock:
            _tower_refreshing = False


def _refresh_tower():
    global _tower_cache, _pane_info, _tower_good
    waiting, live, info = {}, {}, {}
    try:
        status = json.loads(subprocess.run([TOWER, "status", "--json"], capture_output=True, text=True,
                                           timeout=3, check=True).stdout)
        now = time.time()
        for item in status["sessions"]:
            pane = item.get("nav_pane")
            if not pane:
                continue
            notes = item.get("notifications") or {}
            if "notifications" in item:
                if notes.get("open"):
                    waiting[pane] = int(now - min(n["since"] for n in notes["open"]))
            elif item.get("needs_user"):
                waiting[pane] = int(item.get("idle_for_s") or 0)
            # A blocker the agent reported is a wait on the user too, but only while the session sits idle: agents
            # often forget agent_resume, and a working session is not blocked.
            blockers = list(item.get("blockers") or []) if item.get("state") == "idle" else []
            if blockers:
                waiting[pane] = max(waiting.get(pane, 0), int(item.get("idle_for_s") or 0))
            if item.get("kind", "session") == "session":
                live[item["key"]] = pane
                observed = item.get("observed") or {}
                in_tool = item.get("in_tool") or {}
                counts = item.get("running") or {}
                info[pane] = {"key": item["key"], "state": item.get("state"), "delegated_by": item.get("delegated_by"),
                              "tools": counts.get("tools", 0), "subagents": counts.get("subagents", 0),
                              "running": running_lines(item), "shell": runs_shell(item),
                              "open": [n["body"] for n in notes.get("open") or []],
                              "blockers": blockers, "questions": item.get("questions"), "dagu": item.get("dagu"),
                              "drafts": item.get("drafts"), "speech": item.get("speech"),
                              "unread": notes.get("unread", 0), "unread_body": notes.get("unread_body"),
                              "idle_for_s": item.get("idle_for_s"),
                              "tool": " ".join(filter(None, (in_tool.get("tool") or observed.get("last_tool"),
                                                             in_tool.get("detail") or observed.get("last_tool_detail"))))}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        # A failed or timed-out call (a busy box) keeps the last good answer for a while: blanking it took every
        # tab's model, status and doing lines and its group away until the next call got through (2026-12-31).
        if _tower_good and time.monotonic() - _tower_good < TOWER_KEEP_S:
            _tower_cache = (time.monotonic(), _tower_cache[1])
            return _tower_cache[1]
    else:
        _tower_good = time.monotonic()
    _tower_cache = (time.monotonic(), (waiting, live))
    _pane_info = info
    return waiting, live


TOWER_KEEP_S = 60.0   # how long a failing `agent-tower status` shows the last good answer
_tower_good = 0.0     # monotonic time of the last good answer


_pane_info: dict[str, dict] = {}


def pane_info():
    """Pane -> hook-observed state of its session (from the last tower_panes() refresh)."""
    return _pane_info


STATE_RANK = ("needs_you", "working", "background", "stale", "idle", "dead")
# What a tab shows: five states. Background work (the turn ended, shells or subagents it started still run and it
# resumes by itself) is shown as working; the tooltip tells them apart. The Tower keeps both.
TAB_STATE = {"background": "working"}


def mark_read(keys):
    """The user has these sessions' tab open: their finished turns are read."""
    try:
        subprocess.run([TOWER, "inbox", "read", *keys], capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def panes_needing_input():
    """Pane -> seconds waiting, for agents the Tower lists under NEED YOU and panes that ask through @needs_you."""
    waiting = dict(tower_panes()[0])
    now = time.time()
    for pane in panes_asking():
        waiting[pane] = max(waiting.get(pane, 0), int(now - _asking_since[pane]))
    return waiting


# A program in any pane can ask for the user: `tmux set-option -p @needs_you "paste the code in the browser"`, and
# `tmux set-option -pu @needs_you` when that's done. Its tab then shows "needs input" with that text under the
# name, like an agent waiting on a question. For waits the hooks can't see: a sign-in, a command staged for the
# user to run, a script asking for a confirmation.
_asking: dict[str, str] = {}
_asking_since: dict[str, float] = {}

# A sign-in asks for the HTML panel beside a tab (signin-panel.js) with the pane option @signin, which
# `agent-tower qr --hold` sets while it shows its QR code (agent_tower/qr_panel.py: record): the sign-in page, its code,
# whether it reads a pasted code, and the window whose tab shows it (its own, or the agent's when the sign-in runs out
# of sight in SIGNIN_SESSION). Window id -> its panels, refreshed with @needs_you.
_signins: dict[str, list] = {}
SIGNIN_SESSION = "_signins"   # where a sign-in may run out of sight while its panel is in the agent's tab
SIGNIN_TEXT = {"caption": 300, "code": 64, "hint": 300}


def one_per_url(panels):
    """One panel per sign-in page: the same sign-in started again (an earlier try still waiting) shows once, the newest,
    with the older panes in "also" (Cancel ends them all)."""
    kept = {}
    for panel in sorted(panels, key=lambda p: p["since"], reverse=True):
        first = kept.get(panel["url"])
        if first is None:
            kept[panel["url"]] = {**panel, "also": []}
        elif panel["pane"] != first["pane"] and panel["pane"] not in first["also"]:
            first["also"].append(panel["pane"])
    return list(kept.values())


def signin_panel(pane, window, raw):
    """One pane's @signin as the page gets it, or None: unreadable, or its process is gone (killed before it could
    take the option back)."""
    if not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("url"), str) or not re.match(r"https?://", data["url"]):
        return None
    pid = data.get("pid")
    if isinstance(pid, int) and pid > 0 and not Path(f"/proc/{pid}").exists():
        return None
    target = data.get("window")
    panel = {"pane": pane, "window": target if isinstance(target, str) and re.fullmatch(r"@[0-9]+", target) else window,
             "url": data["url"][:4096], "paste": data.get("paste") is True,
             "since": data["since"] if isinstance(data.get("since"), (int, float)) else 0}
    local = data.get("local_url")
    if isinstance(local, str) and re.match(r"https?://", local):
        panel["local_url"] = local[:4096]
    for key, limit in SIGNIN_TEXT.items():
        if isinstance(data.get(key), str) and data[key].strip():
            panel[key] = " ".join(data[key].split())[:limit]
    return panel


def signin_of(pane):
    """The live panel of `pane`, read again now (the page's request may come after it ended)."""
    panes_asking()
    return next((panel for panels in _signins.values() for panel in panels if panel["pane"] == pane), None)


def panes_asking():
    """Pane -> its @needs_you text, for panes that set one (refreshed on each call, kept for tab_state)."""
    global _asking, _signins
    asking = {}
    try:
        rows = run_tmux("list-panes", "-a", "-F", "#{pane_id}\t#{window_id}\t#{@needs_you}\t#{@signin}")
    except (subprocess.SubprocessError, OSError):
        rows = ""
    signins = {}
    for row in rows.splitlines():
        pane, window, text, raw = (row.split("\t", 3) + ["", "", ""])[:4]
        if text.strip():
            asking[pane] = " ".join(text.split())[:200]
        panel = signin_panel(pane, window, raw)
        if panel:
            signins.setdefault(panel["window"], []).append(panel)
    _signins = {window: one_per_url(panels) for window, panels in signins.items()}
    now = time.time()
    for pane in [p for p in _asking_since if p not in asking]:
        del _asking_since[pane]
    for pane in asking:
        _asking_since.setdefault(pane, now)
    _asking = asking
    return asking


def attention():
    """Window id -> longest wait and session name -> longest wait, over panes that need input."""
    flagged = panes_needing_input()
    window_ids, session_names = {}, {}
    now = time.time()
    # A sign-in waits on the user in the tab that shows its panel, wherever its pane runs.
    waiting = {window: int(now - min(p["since"] or now for p in panels)) for window, panels in _signins.items()}
    if not flagged and not waiting:
        return window_ids, session_names
    for row in run_tmux("list-panes", "-a", "-F", "#{pane_id}\t#{window_id}\t#{session_name}").splitlines():
        pane, _, rest = row.partition("\t")
        window, _, name = rest.partition("\t")
        wait = max(flagged.get(pane, -1), waiting.get(window, -1))
        if wait < 0 or base_session(name) == SIGNIN_SESSION:   # its panel is in the agent's tab
            continue
        window_ids[window] = max(window_ids.get(window, 0), wait)
        base = base_session(name)
        session_names[base] = max(session_names.get(base, 0), wait)
    return window_ids, session_names


def session_attention(names=None):
    waits = {name: s for name, s in attention()[1].items() if names is None or name in names}
    return {"needs_input": sorted(waits), "long_wait": sorted(name for name, s in waits.items() if s >= LONG_WAIT_S)}


_cpu_sample = (0, 0)   # (busy, total) jiffies at the last /system-load call


def system_memory_and_disk():
    """GB in use and in total: RAM (by MemAvailable) and the home filesystem."""
    mem = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in
                                              Path("/proc/meminfo").read_text().splitlines() if ":" in line)}
    disk = shutil.disk_usage(Path.home())
    return {"mem_gb": [(mem["MemTotal"] - mem["MemAvailable"]) / 2**20, mem["MemTotal"] / 2**20],
            "disk_gb": [disk.used / 2**30, disk.total / 2**30]}


def system_load():
    """CPU busy % since the previous call (any page's), RAM in use % (MemAvailable), disk in use % of the home
    filesystem, load average, RAM and disk GB."""
    global _cpu_sample
    fields = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    total, idle = sum(fields[:8]), fields[3] + fields[4]   # user..steal; idle + iowait
    busy = total - idle
    last_busy, last_total = _cpu_sample
    _cpu_sample = (busy, total)
    cpu = 100 * (busy - last_busy) / (total - last_total) if last_total and total > last_total else 0
    machine = system_memory_and_disk()
    (disk, disk_total), (mem, mem_total) = machine["disk_gb"], machine["mem_gb"]
    result = {"disk": round(100 * disk / disk_total), "cpu": round(cpu), "mem": round(100 * mem / mem_total),
              "load": [round(x, 2) for x in os.getloadavg()], "cpus": os.cpu_count(),
              "disk_gb": [round(disk), round(disk_total)], "mem_gb": [round(mem, 1), round(mem_total, 1)]}
    remember_load(result)
    return result


# The last hour of CPU, RAM and disk for the phone's machine sheet (phone-bar.js): a sample every LOAD_EVERY_S, taken
# from the pages' own polling of /system-load, so nothing runs while no page is open. Kept in memory only.
LOAD_EVERY_S = 20
LOAD_KEEP_S = 3600
load_history = []
load_history_lock = Lock()


def remember_load(sample, now=None):
    now = time.time() if now is None else now
    with load_history_lock:
        if load_history and now - load_history[-1]["t"] < LOAD_EVERY_S:
            return
        load_history.append({"t": round(now), "cpu": sample["cpu"], "mem": sample["mem"], "disk": sample["disk"]})
        while load_history and load_history[0]["t"] < now - LOAD_KEEP_S:
            load_history.pop(0)


def load_by_tab(session):
    """The meter broken down: CPU and RAM per tab, disk per folder (tab_load.py). Like the rest of the page it names
    only tabs of `session`'s workspace; the others are one row, "elsewhere"."""
    spaces = session_workspaces()
    mine = spaces.get(base_session(session), "")
    tabs, panes = {}, []
    for row in run_tmux("list-panes", "-a", "-F",
                        "#{window_id}\t#{pane_id}\t#{pane_pid}\t#{session_name}\t#{window_name}").splitlines():
        window, pane, pid, name, title = row.split("\t", 4)
        panes.append((window, pane, int(pid)))
        base = base_session(name)
        if spaces.get(base, "") == mine and (window not in tabs or base == base_session(session)):
            tabs[window] = {"id": window, "name": title, "session": base, "here": base == base_session(session)}
    used = tab_load.usage(panes, run_tmux("display-message", "-p", "#{pid}").strip())
    disk, measuring = tab_load.folders({w: dirs for w, dirs in used["dirs"].items() if w in tabs})
    machine = system_memory_and_disk()

    def share(keys):
        rows = [used["rows"][key] for key in keys if key in used["rows"]]
        return {"cpu": round(sum(r["cpu"] for r in rows), 1), "mem_gb": round(sum(r["mem_kb"] for r in rows) / 2**20, 2)}
    counted = share([key for key in used["rows"] if key is not None])
    others = [key for key in used["rows"] if key not in tabs and key not in (None, "chrome")]
    return {"tabs": [{**tab, **share([window])} for window, tab in tabs.items()],
            "chrome": share(["chrome"]), "elsewhere": share(others) if others else None,
            "rest": {"cpu": round(max(0, used["busy"] - counted["cpu"]), 1),
                     "mem_gb": round(max(0, machine["mem_gb"][0] - counted["mem_gb"]), 2)},
            "folders": [{"path": row["path"].replace(str(Path.home()), "~", 1) if tab_load.inside(row["path"], str(Path.home()))
                         else row["path"], "gb": round(row["kb"] / 2**20, 2), "cache": row["cache"],
                         "tabs": [tabs[w]["name"] for w in row["windows"]]} for row in disk],
            "measuring": measuring,
            "disk_rest_gb": round(max(0, machine["disk_gb"][0] - sum(row["kb"] for row in disk) / 2**20), 1), **machine}


_seen_titles: dict[str, str] = {}


USAGE_CACHE_S = 20
_usage_cache = (0.0, (), {"sessions": {}, "limits": []})


def tower_usage(session_ids=()):
    """`agent-tower usage`: each session's cost at list prices (Claude, Codex and opencode alike, tokens.py) and the
    subscriptions' limits. Cached USAGE_CACHE_S; empty when the Tower is missing or fails."""
    global _usage_cache
    ids = tuple(sorted(session_ids))
    stamp, cached_ids, data = _usage_cache
    if time.monotonic() - stamp < USAGE_CACHE_S and set(ids) <= set(cached_ids):
        return data
    try:
        data = json.loads(subprocess.run([TOWER, "usage", *ids], capture_output=True, text=True, timeout=5,
                                         check=True).stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        data = {"sessions": {}, "limits": []}
    _usage_cache = (time.monotonic(), ids, data)
    return data


_window_usage = {}   # window id -> {"cost": "$14.80", "tokens": "212K"}, filled by window_models for windows()


def window_models(session):
    """Window id -> labels of the models running in its panes, for live sessions the Tower tracks.

    Also keeps tab names in step with the sessions: when a session in a one-agent tab gets a new /rename name,
    the tab takes it. Only a change counts (the first sighting is just remembered), so a tab renamed by hand
    keeps its name until the session is renamed again.
    """
    live = tower_panes()[1]
    if not live:
        return {}
    states = resume.session_states(live)
    pane_session = {pane: sid for sid, pane in live.items() if sid in states}
    costs = tower_usage(states).get("sessions", {})
    result, agents_in = {}, {}
    _window_usage.clear()
    rows = run_tmux("list-panes", "-s", "-t", f"={session}", "-F", "#{pane_id}\t#{window_id}\t#{window_name}")
    for row in rows.splitlines():
        pane, window, name = row.split("\t", 2)
        sid = pane_session.get(pane)
        if not sid:
            continue
        agents_in.setdefault(window, []).append((sid, name))
        model, context = states[sid]["model"], states[sid].get("context")
        tokens = resume.short_tokens(states[sid].get("tokens"))
        cost = (costs.get(sid) or {}).get("text")
        # "Claude Opus 5.5 · ctx 53% · $14.80": the model, how full its context is (the CLI's own number where it
        # gives one) and what the session cost so far at list prices. The tokens in context go to the tooltip.
        label = " · ".join(part for part in (resume.model_label(model), f"ctx {context}%" if context is not None else "",
                                             cost or "") if part) if model else None
        if label and label not in result.setdefault(window, []):
            result[window].append(label)
        usage = _window_usage.setdefault(window, {"cost": [], "tokens": []})
        if cost:
            usage["cost"].append(cost)
        if tokens:
            usage["tokens"].append(tokens)
    for window, agents in agents_in.items():
        for sid, name in agents:
            title = states[sid]["title"] or ""
            previous = _seen_titles.get(sid)   # None: first sighting; "": seen with no name yet
            _seen_titles[sid] = title
            if len(agents) == 1 and title and previous is not None and title != previous and title != name \
                    and re.fullmatch(NAME_PATTERN, title.strip()):
                run_tmux("rename-window", "-t", f"={session}:{window}", "--", title.strip())
    return result


TAB_OWNERS_FILE = Path.home() / ".local/share/browser-tmux/tab-owners.json"
owners = tab_owners.Owners(TAB_OWNERS_FILE, TOWER)


def pane_windows():
    """Pane id -> (window id, "index name", tmux session) for every pane."""
    found = {}
    for row in run_tmux("list-panes", "-a", "-F",
                        "#{pane_id}\t#{window_id}\t#{window_index}\t#{window_name}\t#{session_name}").splitlines():
        values = row.split("\t", 4)
        if len(values) == 5:
            found[values[0]] = (values[1], f"{values[2]} {values[3]}", base_session(values[4]))
    return found


def chrome_tabs():
    """Chrome's pages, each with the tmux tab of the agent that opened it (see tab_owners)."""
    try:
        panes = pane_windows()
    except (subprocess.SubprocessError, OSError):
        panes = {}
    tabs = []
    for page in owners.snapshot():
        owner = page["owner"]
        if owner == "you":
            who = {"kind": "you"}
        elif isinstance(owner, dict) and "unsure" in owner:
            who = {"kind": "unsure", "names": [panes[p][1] for p in owner["unsure"] if p in panes]}
        elif isinstance(owner, dict) and owner.get("pane") in panes:
            window, name, session = panes[owner["pane"]]
            who = {"kind": "agent", "window": window, "name": name, "session": session}
        elif isinstance(owner, dict):
            who = {"kind": "ended"}   # its agent's pane is gone
        else:
            who = {"kind": "unknown"}
        tabs.append({"id": page["id"], "title": page.get("title") or page.get("url") or "", "url": page.get("url", ""),
                     "seen": page["seen"], "owner": who})
    return tabs


grouper = tab_groups.Grouper(chrome_tabs)


def profile_pickers():
    """Target ids of Chrome's profile-picker windows ("Who's using Chrome?"), which have no tabs."""
    return [target["targetId"] for target in cdp.targets()
            if target.get("type") == "browser_ui" and target.get("url", "").startswith("chrome://profile-picker")]


def chrome_layout():
    """{"windows": [{"id", "title", "tabs": [page id…], "picker"?}], "tabs": chrome_tabs() each with its "window"}.

    Windows topmost first; each lists the tabs Chrome has in it. A window with no tabs that is Chrome's profile
    picker (the only one, when Chrome has one) is marked "picker" so the menu can name it.
    """
    tabs = chrome_tabs()
    xwindows = desktop.windows()
    try:
        placed = cdp.tab_windows([tab["id"] for tab in tabs])
        pickers = profile_pickers()
    except (OSError, ValueError, KeyError, cdp.CDPError):
        placed, pickers = {}, []
    where = desktop.place_tabs(placed, {tab["id"]: tab["title"] for tab in tabs}, xwindows)
    for tab in tabs:
        tab["window"] = where.get(tab["id"])
    windows = [{"id": window["id"], "title": window["title"],
                "tabs": [tab["id"] for tab in tabs if tab["window"] == window["id"]]} for window in xwindows]
    tabless = [window for window in windows if not window["tabs"]]
    if pickers and len(tabless) == 1:
        tabless[0]["picker"] = True
    return {"windows": windows, "tabs": tabs, "groups": grouper.status}


def close_chrome_window(event):
    """{"id": X window id}: close that Chrome window and every tab in it (see desktop.close_window)."""
    window = event.get("id")
    layout = chrome_layout()
    found = next((item for item in layout["windows"] if item["id"] == window), None)
    if found is None:
        raise ValueError("Not a Chrome window")

    def close_picker():
        if not found.get("picker"):
            return False
        with cdp.Browser() as chrome:
            for target in profile_pickers():
                chrome.call("Target.closeTarget", targetId=target)
        return True
    desktop.close_window(window, found["tabs"], tab_owners.close_page, close_picker)
    return {}


def chrome_tab_counts():
    """Window id -> how many Chrome pages its agents opened."""
    counts = {}
    for tab in chrome_tabs():
        if tab["owner"]["kind"] == "agent":
            counts[tab["owner"]["window"]] = counts.get(tab["owner"]["window"], 0) + 1
    return counts


def close_window_pages(window, panes):
    """After tab `window` closed: close the Chrome pages its panes opened, unless it stays linked in another session."""
    try:
        if window in run_tmux("list-windows", "-a", "-F", "#{window_id}").split():
            return
    except (subprocess.SubprocessError, OSError):
        return   # can't tell whether it is still open: keep its pages
    owners.close_for_panes(panes)


def chrome_tab_action(event):
    """{"action": "activate" | "close", "ids": [page id…]}: only pages Chrome has open right now."""
    action, ids = event.get("action"), event.get("ids")
    if action not in ("activate", "close") or not isinstance(ids, list) or not 0 < len(ids) <= 100 \
            or not all(isinstance(item, str) and tab_owners.TARGET_ID.fullmatch(item) for item in ids):
        raise ValueError("Bad tab action")
    open_ids = {page["id"] for page in owners.snapshot()}
    if action == "activate" and len(ids) != 1:
        raise ValueError("Activate one page")
    for item in ids:
        if item in open_ids:
            tab_owners.chrome_command(action, item)
            if action == "close":
                owners.forget([item])   # the menu redraws right after: it must not list the page again
    return {}


RELEASE_CHECK = Path.home() / ".local/share/agent-tower/release-check.json"
LIVE_VERSION = Path.home() / ".local/share/agent-tower/live/version"   # what tower-update resolved "latest" to


def tower_update_label():
    """'↑ v0.7.0' when the Tower's release check (agent_tower.sysinfo) found a newer release, else None."""
    try:
        check = json.loads(RELEASE_CHECK.read_text())
    except (OSError, ValueError):
        return None
    if not check.get("update") or not check.get("latest"):
        return None
    try:
        if LIVE_VERSION.read_text().strip() == check["latest"]:
            return None   # already updated; the next check clears the flag
    except OSError:
        pass
    return f"↑ {check['latest']}"


PEEK_LINES = 8
PEEK_RULE = re.compile(r"^[\s─━═│┃╭╮╰╯┌┐└┘├┤┬┴┼▔▁-]*$")   # box borders and blank lines carry nothing to read


def peek(session):
    """The last lines each tab's active pane shows, as plain text, for the phone's session grid (phone-bar.js).
    Box borders and blank lines are dropped, so an agent's input box doesn't fill the card."""
    result = {}
    for item in run_tmux("list-windows", "-t", f"={session}", "-F", "#{window_id}").split():
        if not re.fullmatch(r"@[0-9]+", item):
            continue
        try:
            screen = run_tmux("capture-pane", "-p", "-J", "-t", item).splitlines()
        except (subprocess.SubprocessError, OSError):
            continue
        # An agent's screen ends in its input box (a rule, the prompt, a rule) and status lines: keep what is above.
        # Its top border may carry the tab's name ("─── name ─"), so a border is a line that starts with ten ─.
        rules = [at for at, line in enumerate(screen) if line.lstrip().startswith("─" * 10)]
        if rules and len(screen) - rules[-1] <= 8:
            screen = screen[:rules[-2] if len(rules) > 1 and rules[-1] - rules[-2] <= 6 else rules[-1]]
        lines = [line.rstrip()[:120] for line in screen
                 if not PEEK_RULE.match(line) and not line.lstrip().startswith("─" * 10)]
        result[item] = lines[-PEEK_LINES:]
    return result


def windows(session, viewing=False):
    result = []
    update = tower_update_label()
    waiting, _ = attention()
    try:
        models = window_models(session)
    except (subprocess.SubprocessError, OSError):
        models = {}
    chrome_counts = chrome_tab_counts()
    rows = run_tmux("list-windows", "-t", f"={session}", "-F",
                    "#{window_id}\t#{window_index}\t#{window_active}\t#{window_panes}\t#{@box}\t"
                    "#{pane_current_command}\t#{@web}#{?#{==:#{@web_beside},1}, beside,}\t#{@ungrouped}\t#{@tab_color}\t#{@close_after_learnings}\t#{@cron_by_hand}\t"
                    "#{window_name}")
    learnings = learnings_available()
    for row in rows.splitlines():
        values = row.split("\t", 11)
        if len(values) == 12 and not re.fullmatch(r"1?", values[10]):   # an older row: a name with a tab in it
            values = row.split("\t", 10)
        if len(values) == 11:   # a row without @cron_by_hand (older tmux formats, test fakes)
            values = values[:10] + [""] + values[10:]
        if len(values) != 12 or not re.fullmatch(r"@[0-9]+", values[0]):
            continue
        item, index, active, panes, box, command, web, ungrouped, color, closing, by_hand, name = values
        # A sandbox tab shows its box where other tabs show their model, while the container runs.
        labels = models.get(item) or ([f"📦 {box}"] if box and command == "docker" else [])
        if update and TOWER_TAB.fullmatch(name.strip()):
            labels = [*labels, update]   # a newer tower release is out (the Tower's System tab says how)
        if closing == "1":
            labels = [*labels, "📝 closes after learnings"]
        if chrome_counts.get(item):
            labels = [*labels, f"🌐{chrome_counts[item]}"]   # Chrome pages its agent opened
        result.append(dict(id=item, index=index, active=active == "1", panes=int(panes), name=name,
                           needs_input=item in waiting,
                           long_wait=waiting.get(item, 0) >= LONG_WAIT_S, models=labels, **tab_state(session, item),
                           cost=" + ".join(_window_usage.get(item, {}).get("cost", [])) or None,
                           context_tokens=" + ".join(_window_usage.get(item, {}).get("tokens", [])) or None,
                           home=bool(TOWER_TAB.fullmatch(name.strip())) and command not in AGENTS,
                           # By name, not by @cron: a job can type into one of your own tabs, which stays in the bar.
                           cron=name.lstrip().startswith(CRON_CLOCKS),
                           # Reopened by you from Tower control: stays in the bar under the ⏰ tab, never tidied away.
                           cron_by_hand=by_hand == "1",
                           **web_page(web),
                           ungrouped=ungrouped == "1",
                           # Close with learnings: offered when the skill is installed; `closing` while it waits.
                           learnings=learnings, closing=closing == "1",
                           color=int(color) if color in TAB_COLORS else None))
    result = group_tabs(result, _window_panes(session), pane_info())
    seen = [key for window in result if window["active"] and window["unread"] for key in window.pop("keys")]
    for window in result:
        window.pop("keys", None)
    if seen and viewing:
        mark_read(seen)   # the page polls only while visible and says when the terminal (not Chrome) is showing
    return result


# A web tab: a tmux window whose @web option is a page under /apps/<port>/, which the front door (Caddyfile) proxies
# to 127.0.0.1:<port> for the owner only. The page shows that address in a frame instead of the terminal; the window
# keeps running the server, so closing the tab stops it. Any program can mark its own tab:
#   tmux set-option -w -t "$TMUX_PANE" @web /apps/8899/
WEB_PATH = re.compile(r"/apps/[1-9][0-9]{3,4}/[^\s\"'<>\\]*")

def web_page(value):
    """A window's page from its `@web` column. " beside" after it (the window's @web_beside option): the terminal shows
    first and the page is the other view, as for opencode's own web UI (opencode_plugin.js)."""
    path, _, beside = value.strip().partition(" ")
    if not WEB_PATH.fullmatch(path):
        return {"web": None, "web_beside": False}
    return {"web": path, "web_beside": beside == "beside"}


GROUP_COLORS = 5   # window-bar.css: .phone-tab-group-0 … -4
TAB_COLORS = tuple(str(color) for color in range(GROUP_COLORS))   # values of a window's @tab_color, picked in its menu


def group_tabs(tabs, window_panes, info):
    """Tab groups, like Chrome's: tabs a session started with /delegate (their session's `delegated_by`) follow
    their supervisor's tab, nested delegations after their own supervisor, in tmux order otherwise.

    Each tab gets `group` (the top supervisor's window id, or None), `group_parent` (the window it was delegated
    from), `group_size` (on a supervisor: how many tabs follow in its group), `group_last` (the group's last tab)
    and `group_color` (0…GROUP_COLORS-1, from the top supervisor's session key, so it stays while windows come and
    go). Only the order shown changes; tmux keeps its window numbers.

    A colour the user picked (`color`, the window's @tab_color option) wins: on a tab outside a group it is that tab's
    `group_color`, on a top supervisor the whole group's.

    A tab the user took out of its group (`ungrouped`, the window's @ungrouped option) stands on its own, with the
    tabs it started itself; `left_group` says its supervisor's tab is still open, so it can go back."""
    key_window = {info[p]["key"]: window for window, panes in window_panes.items() for p in panes if p in info}
    by_id = {tab["id"]: tab for tab in tabs}
    parent, left = {}, set()
    for tab in tabs:
        for p in window_panes.get(tab["id"], ()):
            up = key_window.get((info.get(p) or {}).get("delegated_by"))
            if up in by_id and up != tab["id"] and not by_id[tab["id"]].get("home") and not by_id[up].get("home"):
                if tab.get("ungrouped"):
                    left.add(tab["id"])
                else:
                    parent[tab["id"]] = up
                break
    for start in list(parent):   # cut a loop (A started B, B started A after a resume) where it is found
        seen, at = set(), start
        while at in parent and at not in seen:
            seen.add(at)
            at = parent[at]
        if at in seen:
            parent.pop(start, None)
    children = {}
    for tab in tabs:
        if tab["id"] in parent:
            children.setdefault(parent[tab["id"]], []).append(tab)
    ordered = []

    def place(tab, root):
        tab.update(group=root, group_parent=parent.get(tab["id"]), group_size=0, group_last=False,
                   left_group=tab["id"] in left)
        ordered.append(tab)
        for child in children.get(tab["id"], ()):
            place(child, root)

    taken = {tab["color"] for tab in tabs if tab["id"] in children and tab["id"] not in parent
             and tab.get("color") is not None}
    for tab in tabs:
        if tab["id"] in parent:
            continue
        start = len(ordered)
        place(tab, tab["id"] if tab["id"] in children else None)
        if tab["id"] in children:
            tab["group_size"] = len(ordered) - start - 1
            ordered[-1]["group_last"] = True
            root_key = next((info[p]["key"] for p in window_panes.get(tab["id"], ()) if p in info), tab["id"])
            color = tab.get("color")
            if color is None:
                color = int.from_bytes(hashlib.sha1(root_key.encode()).digest()[:4], "big") % GROUP_COLORS
                while color in taken and len(taken) < GROUP_COLORS:
                    color = (color + 1) % GROUP_COLORS
            taken.add(color)
            for member in ordered[start:]:
                member["group_color"] = color
    for tab in ordered:
        tab.setdefault("group_color", tab.get("color"))
    return ordered


CRON_CLOCK = "◷"          # agent_tower.cron.CLOCK: in front of every tab cron opens
CRON_CLOCKS = (CRON_CLOCK, "⏰")   # agent_tower.cron.CLOCKS: the older mark too
CRON_TAB_MAX = 48          # agent_tower.cron.TAB_MAX


def cron_tab_name(job):
    """A cron tab's name, as agent_tower.cron.tab_name: "◷ <job>", cut to CRON_TAB_MAX with the ◷ kept."""
    text = re.sub(r"[;\x00-\x1f\x7f]+", " ", " ".join(str(job).split())).strip() or "cron"
    if text.startswith(CRON_CLOCKS):
        text = text[1:].lstrip("\ufe0f").strip() or "cron"
    text = f"{CRON_CLOCK} {text}"
    return (text[:CRON_TAB_MAX - 1] + "…") if len(text) > CRON_TAB_MAX else text


OPENCODE_SPARES = "_opencode"   # as agent_tower.opencode2.SPARE_SESSION: an OpenCode kept ready for the next tab
PATROL_SESSION = "_patrols"   # as agent_tower.cron.PATROL_SESSION: where patrol runs work, out of your tabs


def cron_anchor(session):
    """The last cron tab of the session (@cron or a ◷ name), so a new one opens beside it; None when there is none."""
    try:
        rows = run_tmux("list-windows", "-t", f"={session}", "-F", "#{window_id}\t#{@cron}\t#{window_name}").splitlines()
    except (subprocess.SubprocessError, OSError):
        return None
    cron = [w[0] for w in (row.split("\t", 2) for row in rows if row.count("\t") >= 2)
            if w[1].strip() or w[2].lstrip().startswith(CRON_CLOCKS)]
    return f"={session}:{cron[-1]}" if cron else None
RUNNING_CLIP = 120


def _ago(seconds):
    s = int(seconds or 0)
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}"


def running_lines(item):
    """What a session runs now, one line each, for the tab's third line and the ⚙/🤖 badge's hover: the tool call in
    progress (with how long it has run), then its background shells (⚙) and subagents (🤖)."""
    lines = []
    in_tool = item.get("in_tool") or {}
    if in_tool.get("tool"):
        text = ": ".join(filter(None, (in_tool["tool"], " ".join(str(in_tool.get("detail") or "").split()))))
        lines.append(f"⚙ {text[:RUNNING_CLIP]} · {_ago(in_tool.get('running_s'))}")
    for b in item.get("background") or []:
        text = " ".join(str(b.get("description") or b.get("command") or b.get("type") or "").split())
        lines.append(("🤖 " if b.get("type") == "subagent" else "⚙ ") + text[:RUNNING_CLIP])
    return lines


def runs_shell(item):
    """True while a Bash command runs, in the turn, as a background shell or in a subagent (the tab's `shell`; the dot pulses for any work)."""
    return (item.get("in_tool") or {}).get("tool") == "Bash" \
        or any(b.get("type") == "shell" for b in item.get("background") or []) \
        or any(runs_shell(child) for child in item.get("children") or [])


def short_age(seconds):
    """'now', '4m', '2h', '3d'."""
    if not isinstance(seconds, (int, float)) or seconds < 60:
        return "now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"


DOCK_SEEN_S = 15   # as agent_tower/dock.py SEEN_S
_dock_cache = (0.0, frozenset())


def dock_shown():
    """Sessions whose OpenCode page draws the Tower's panels itself (agent_tower/dock.py, `dock-seen/<key>`, touched on
    every poll of its dock): their tabs leave out the HTML panels and pills, which would show the same twice."""
    global _dock_cache
    if time.monotonic() - _dock_cache[0] < 1:
        return _dock_cache[1]
    folder = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "agent-tower/dock-seen"
    now = time.time()
    try:
        found = frozenset(p.name for p in folder.iterdir() if now - p.stat().st_mtime < DOCK_SEEN_S)
    except OSError:
        found = frozenset()
    _dock_cache = (time.monotonic(), found)
    return found


def tab_state(session, window):
    """The tab's hook-observed state, over its agent panes: the most urgent of the five tab states (background work
    shows as working, with `background` set), one line (a pane's @needs_you, else the open prompt, else a reported
    blocker, else the unread turn's question or gist), and whether a finished turn is unread."""
    info = pane_info()
    panes = _window_panes(session).get(window, ())
    found = [info[p] for p in panes if p in info]
    states = [f["state"] for f in found if f.get("state") in STATE_RANK]
    state = min(states, key=STATE_RANK.index) if states else None
    dagu = [run for f in found for run in f.get("dagu") or ()]
    # A Dagu run it started wakes it when it ends (`dagu watch`): background work, like a background shell.
    if state == "idle" and any(run.get("state") in ("queued", "running") for run in dagu):
        state = "background"
    background = state == "background"
    state = TAB_STATE.get(state, state)
    signin = _signins.get(window)
    if signin:
        state = "needs_you"
    line = next((f"⏳ {_asking[p]}" for p in panes if p in _asking), None) \
        or next((f"⏳ {p.get('caption') or 'Sign-in'}" for p in signin or ()), None) \
        or next((b for f in found for b in f["open"]), None) \
        or next((f"■ {b}" for f in found for b in f.get("blockers") or ()), None) \
        or next((f["unread_body"] for f in found if f["unread"] and f["unread_body"]), None)
    running = [line for f in found for line in f.get("running") or ()]
    # The third line: what runs now; between tool calls of a working turn, the last tool it ran.
    doing = running[0] if running else next(
        (f"⚙ {f['tool'][:RUNNING_CLIP]}" for f in found if f.get("state") == "working" and f.get("tool")), "")
    # When nothing runs: the last thing it did and how long ago, so an idle tab still says where it got to.
    last = next((f"✓ {short_age(f.get('idle_for_s'))} · {f['tool'][:RUNNING_CLIP]}" for f in found   # age first: never cut
                 if f.get("tool") and f.get("state") != "working"), "")
    return {"state": state, "background": background, "line": line, "unread": any(f["unread"] for f in found),
            "last": last,
            "running": running, "shell": any(f.get("shell") for f in found),
            "doing": doing + (f"  +{len(running) - 1}" if len(running) > 1 else ""),
            "tools": sum(f.get("tools", 0) for f in found), "subagents": sum(f.get("subagents", 0) for f in found),
            # Its list of questions for the user (questions-panel.js), and whether there is an agent to ask for one.
            "questions": next((f["questions"] for f in found if f.get("questions")), None),
            # Its message drafts, to copy or stage (drafts-panel.js).
            "drafts": _merge_drafts(f.get("drafts") for f in found),
            # Its newest spoken reply, to read aloud (speech-panel.js): {id, at}.
            "speech": max((f["speech"] for f in found if f.get("speech")), key=lambda s: s["id"], default=None),
            # Its session score (score-panel.js): the session whose state file the hook wrote, and the total.
            "score": next(filter(None, (score_state.chip(f["key"]) for f in found)), None),
            # The Dagu runs beside it (dagu-panel.js).
            "dagu": dagu or None,
            # A sign-in waiting on the user (signin-panel.js).
            "signin": signin or None,
            "agent": any(f.get("state") != "dead" for f in found),
            "keys": [f["key"] for f in found if f["unread"]]} | (
        # OpenCode's page shows them in its dock: the state and line stay, the panels and pills go.
        {**dict.fromkeys(("questions", "drafts", "score", "dagu", "signin")), "dock": True}
        if dock_shown() & {f["key"] for f in found} else {})


_signin_qr_cache: dict[str, bytes] = {}


def signin_qr(url):
    """The QR code of a sign-in's URL as SVG (`agent-tower qr --svg`), kept for the few URLs seen lately."""
    if url not in _signin_qr_cache:
        try:
            r = subprocess.run([TOWER, "qr", "--svg", url], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode or not r.stdout.startswith(b"<svg"):
            return None
        if len(_signin_qr_cache) > 20:
            _signin_qr_cache.clear()
        _signin_qr_cache[url] = r.stdout
    return _signin_qr_cache[url]


def signin_act(action, pane, text=None):
    """(status, body) for POST /signin."""
    if action not in ("paste", "cancel") or not isinstance(pane, str) or not re.fullmatch(r"%[0-9]+", pane):
        return HTTPStatus.BAD_REQUEST, {"text": "Unknown sign-in action."}
    panel = signin_of(pane)
    if not panel:
        return HTTPStatus.GONE, {"text": "This sign-in has ended."}
    try:
        if action == "cancel":
            for each in [pane, *panel.get("also", [])]:
                run_tmux("send-keys", "-t", each, "C-c")
            return HTTPStatus.OK, {"text": "Sign-in cancelled."}
        # A code has no spaces: whitespace is from the copy (a long AWS code wraps over lines on its page).
        code = "".join(text.split()) if isinstance(text, str) else ""
        if not panel["paste"]:
            return HTTPStatus.CONFLICT, {"text": "This sign-in doesn't read a pasted code."}
        if not 0 < len(code) <= 8192 or any(ord(ch) < 32 or ord(ch) == 127 for ch in code):
            return HTTPStatus.BAD_REQUEST, {"text": "That doesn't look like a code: paste it again."}
        run_tmux("send-keys", "-t", pane, "-l", code)
        run_tmux("send-keys", "-t", pane, "Enter")
    except (subprocess.SubprocessError, OSError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"text": "tmux didn't answer: try again."}
    return HTTPStatus.OK, {"text": "Code sent, checking…"}


def _merge_drafts(each):
    """The drafts of every agent pane in the tab as one: {count, ids, key}, or None."""
    found = [d for d in each if d]
    if not found:
        return None
    return {"count": sum(d["count"] for d in found), "ids": sorted((i for d in found for i in d["ids"]), reverse=True),
            "key": ",".join(d["key"] for d in found), "open": max((d.get("open") or 0 for d in found), default=0) or None}


_window_panes_cache = (0.0, None, {})


def _window_panes(session):
    """Window id -> its pane ids, cached for one poll."""
    global _window_panes_cache
    stamp, cached_session, panes = _window_panes_cache
    if cached_session == session and time.monotonic() - stamp < 1:
        return panes
    panes = {}
    for row in run_tmux("list-panes", "-s", "-t", f"={session}", "-F", "#{pane_id}\t#{window_id}").splitlines():
        pane, _, window = row.partition("\t")
        panes.setdefault(window, []).append(pane)
    _window_panes_cache = (time.monotonic(), session, panes)
    return panes


def reorder_window(session, current, position, destination):
    if current and current[0].get("home"):   # the tower tab stays pinned first
        if position == 0:
            return
        destination = max(destination, 1)
    if position == destination:
        return
    address = f"={session}:{current[position]['id']}"
    direction = 1 if position < destination else -1
    commands = []
    for index in range(position + direction, destination + direction, direction):
        commands.extend(("swap-window", "-d", "-s", address, "-t", f"={session}:{current[index]['id']}", ";"))
    active = next(window for window in current if window["active"])
    run_tmux(*commands, "select-window", "-t", f"={session}:{active['id']}")


def move_before(session, current, target, before):
    """Move a tab in front of `before` (None: to the end). The bar shows groups out of tmux order, so the move
    happens in tmux order; a tab that belongs to a group is still shown with its group afterwards."""
    in_tmux = sorted(current, key=lambda window: int(window.get("index") or 0))
    position = next(index for index, window in enumerate(in_tmux) if window["id"] == target)
    remaining = [window["id"] for window in in_tmux if window["id"] != target]
    destination = len(remaining) if before is None else remaining.index(before)
    reorder_window(session, in_tmux, position, destination)


def pane_path(target):
    """Folder of the target's active pane. A -c format would be expanded against the session's current window."""
    return run_tmux("display-message", "-p", "-t", target, "#{pane_current_path}").strip()


def pane_exists(target):
    try:
        run_tmux("display-message", "-p", "-t", target, "#{pane_id}")
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def start_in(pane, command):
    run_tmux("send-keys", "-t", pane, "-l", command)
    run_tmux("send-keys", "-t", pane, "Enter")


AGENTS = ("claude", "codex", "opencode")
# Agents whose session /rename can type once idle. opencode's input box has no prompt character to read, so an
# opencode tab gets its name at launch (AGENT_TOWER_TITLE) and later names through a pane option (rename_opencode).
RENAMEABLE = ("claude", "codex")
PROMPT_LINE = re.compile(r"^\s*(?:\x1b\[[0-9;]*m)*[\u276f\u203a]")   # Claude ❯, Codex ›
DIM_SPAN = re.compile(r"\x1b\[2m.*?(?=\x1b\[(?:0|22)?m|$)")
ESCAPES = re.compile(r"\x1b\[[0-9;]*m")


SHELLS = ("bash", "sh", "zsh", "dash")


def behind_node(pane):
    """Codex from npm runs behind a `node` launcher, which is all tmux reports: `codex` if that is what it is.
    The same as agent_tower.tabs.behind_node, which this script can't import."""
    return agent_behind(pane, "node")


def agent_behind(pane, command):
    """The agent tmux can't see: Codex behind its `node` launcher, or an agent a shell runs in its own process
    group (`bash -c 'claude …; exec bash'`, where tmux reports the shell). Else `command`.
    The same as agent_tower.tabs.agent_behind, which this script can't import."""
    if command != "node" and command not in SHELLS:
        return command
    try:
        tty = run_tmux("display", "-p", "-t", pane, "#{pane_tty}").strip().removeprefix("/dev/")
        rows = subprocess.run(["ps", "-t", tty, "-o", "stat=,comm="], capture_output=True, text=True,
                              timeout=2).stdout.splitlines() if tty else []
    except (subprocess.SubprocessError, OSError):
        return command
    foreground = {row.split(None, 1)[1].strip() for row in rows
                  if len(row.split(None, 1)) == 2 and "+" in row.split(None, 1)[0]}
    if command == "node":
        return "codex" if "codex" in foreground else "node"
    return next((agent for agent in ("claude", "codex", "opencode") if agent in foreground), command)


def agent_is_idle(pane):
    """True when the agent is not mid-turn and its input box holds nothing but the dim placeholder."""
    command = run_tmux("display", "-p", "-t", pane, "#{pane_current_command}").strip()
    if agent_behind(pane, command) not in RENAMEABLE:
        return False
    screen = run_tmux("capture-pane", "-e", "-p", "-t", pane).splitlines()
    if any("esc to interrupt" in ESCAPES.sub("", line) for line in screen):
        return False
    prompts = [line for line in screen if PROMPT_LINE.match(line)]
    if not prompts:
        return False   # still starting up
    typed = ESCAPES.sub("", DIM_SPAN.sub("", prompts[-1])).strip()[1:]
    return not typed.strip()


def prompt_text(pane):
    """What is typed after the agent's prompt character, placeholder removed."""
    screen = run_tmux("capture-pane", "-e", "-p", "-t", pane).splitlines()
    prompts = [line for line in screen if PROMPT_LINE.match(line)]
    return ESCAPES.sub("", DIM_SPAN.sub("", prompts[-1])).strip()[1:].strip() if prompts else None


def rename_session_when_idle(pane, name, still_wanted=lambda: True, timeout=1800, settle=3):
    """Type /rename into a Claude or Codex pane once it is idle, so it never lands in a half-typed prompt."""
    type_when_idle(pane, f"/rename {name}", still_wanted, timeout, settle)


def type_when_idle(pane, command, still_wanted=lambda: True, timeout=1800, settle=3):
    """Type `command` into a Claude or Codex pane once it is idle; True once it was sent.

    The agent must stay idle for `settle` seconds first: at startup Codex can show the prompt and then open a
    dialog (an update offer, say). Enter is pressed only if the command shows up in the prompt; otherwise the
    typed text is cleared and we wait again, so a stray Enter never answers a dialog.
    """
    deadline = time.monotonic() + timeout
    idle_since = None
    while time.monotonic() < deadline and still_wanted():
        try:
            if not agent_is_idle(pane):
                idle_since = None
            elif idle_since is None:
                idle_since = time.monotonic()
            elif time.monotonic() - idle_since >= settle:
                run_tmux("send-keys", "-t", pane, "-l", command)
                time.sleep(0.5)   # let the slash-command popup settle before Enter
                if (prompt_text(pane) or "").startswith(command):
                    run_tmux("send-keys", "-t", pane, "Enter")
                    return True
                run_tmux("send-keys", "-t", pane, "C-u")
                idle_since = None
        except (subprocess.SubprocessError, OSError):
            return False
        time.sleep(1)
    return False


def to_bottom(address):
    """The phone's "to bottom" button: back to the newest output of the tab at `address`. Leaves tmux's scrollback
    (copy mode) when the pane is in it; in a Claude pane it presses Ctrl+End, the key Claude's own "Jump to bottom"
    hint names (a phone keyboard has no End key). Returns why nothing was done, or None."""
    row = run_tmux("display", "-p", "-t", address, "#{pane_id}\t#{pane_current_command}\t#{pane_in_mode}").strip()
    pane, command, in_mode = (row.split("\t") + ["", ""])[:3]
    if not PANE_ID.fullmatch(pane):
        return "That tab is no longer available."
    if in_mode == "1":
        run_tmux("send-keys", "-t", pane, "-X", "cancel")
    elif agent_behind(pane, command) == "claude":
        run_tmux("send-keys", "-t", pane, "C-End")
    else:
        return "Already at the bottom."
    return None


# Close with learnings: the tab's Claude runs /learnings (a skill the workspace installs)
# with the user still there to answer its questions in the side pane, and the tab closes once that turn is over and
# no question is open. The window option marks the tab while it waits; "Keep tab open" unsets it and stops the wait.
LEARNINGS_SKILL = Path.home() / ".claude/skills/learnings/SKILL.md"
CLOSING = "@close_after_learnings"
LEARN_CLOSE_TIMEOUT = 4 * 3600
LEARN_START_WAIT = 60    # seconds to see the /learnings turn start before treating it as already over
LEARN_SETTLE = 10        # seconds idle, with no open question, before the tab closes


def learnings_available():
    return LEARNINGS_SKILL.is_file()


# Voice in a running session (window-bar.html, Ctrl+Option+V or 🎤): what was said goes to the tab's active pane, only
# when an agent runs there, so dictation never runs as a shell command. The same patterns as agent_tower.push, which
# this script can't import.
VOICE_ACTIONS = ("send", "allow", "deny", "interrupt")
VOICE_MAX = 4000
PERMISSION_OPEN = re.compile(r"Do you want to")   # Claude's permission dialog
PERMISSION_YES = re.compile(r"❯\s*1\.\s*Yes\b")   # ... with the cursor on its first option, "1. Yes"
# Mid-turn: Claude and Codex say "esc to interrupt", OpenCode 2's terminal "esc interrupt" ("esc again to interrupt"
# once armed: it stops on the second Esc).
BUSY = re.compile(r"esc (?:again )?(?:to )?interrupt", re.IGNORECASE)
VOICE_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# The Tower's plugin inside opencode takes a message from this pane option and sends it to the tab's session once that
# is idle (agent_tower.tabs.hand_to_opencode, opencode_plugin.js takeMessage); @opencode_takes_messages says it can.
OPENCODE_MESSAGE = "@opencode_message"
OPENCODE_TAKES = "@opencode_takes_messages"


def hand_to_opencode(pane, text):
    """`text` for the plugin in `pane` to send, without waiting for it: an OpenCode page's tab has no input box in
    its terminal the user sees, and a busy session gets it after the turn, as OpenCode queues a prompt.
    Returns why it was refused, or None."""
    if '"text"' in run_tmux("show-options", "-pqv", "-t", pane, OPENCODE_MESSAGE):
        return "A message to this tab is still waiting: try again in a moment."
    # ASCII (json.dumps escapes the rest): tmux replaces other characters when its client has no UTF-8 locale.
    run_tmux("set-option", "-p", "-t", pane, OPENCODE_MESSAGE, json.dumps({"id": secrets.token_hex(16), "text": text}))
    return None


def voice_input(address, payload):
    """Act on what was said in the tab at `address`: type `text` and press Enter (send), answer Claude's permission
    question (allow: Enter on its "1. Yes", deny: Esc) or stop the running turn (interrupt: Esc).
    Returns why it was refused, or None when done. Checks what the screen shows first, so a key never lands in a
    dialog it wasn't meant for."""
    kind = payload.get("voice")
    if kind not in VOICE_ACTIONS:
        return "Unknown voice command."
    text = payload.get("text")
    if kind == "send":
        if not isinstance(text, str):
            return "Nothing was said."
        text = " ".join(VOICE_CONTROL.sub(" ", text).split())   # one line: a newline would send early
        if not text:
            return "Nothing was said."
        if len(text) > VOICE_MAX:
            return f"That is too long to send (over {VOICE_MAX} characters)."
    row = run_tmux("display", "-p", "-t", address, "#{pane_id}\t#{pane_current_command}").strip()
    pane, _, command = row.partition("\t")
    if not PANE_ID.fullmatch(pane):
        return "That tab is no longer available."
    agent = agent_behind(pane, command)
    if agent not in AGENTS:
        return "Voice goes only to a Claude, Codex or OpenCode pane; this one runs " + (command or "nothing") + "."
    screen = run_tmux("capture-pane", "-p", "-t", pane)
    question = agent == "claude" and PERMISSION_OPEN.search(screen)
    if kind == "send":
        if question:
            return "A permission question is open: say yes or no first."
        if agent == "opencode" and run_tmux("show-options", "-pqv", "-t", pane, OPENCODE_TAKES).strip():
            return hand_to_opencode(pane, text)
        run_tmux("send-keys", "-t", pane, "-l", text)
        time.sleep(0.4)   # let the agent take the text in (a long one arrives as a paste) before Enter
        run_tmux("send-keys", "-t", pane, "Enter")
    elif kind in ("allow", "deny"):
        if agent != "claude":
            return "Yes and no answer only Claude's permission questions."
        if not question or (kind == "allow" and not PERMISSION_YES.search(screen)):
            return "No permission question is open in this tab." if not question else \
                "The question's first option isn't selected: answer it in the terminal."
        run_tmux("send-keys", "-t", pane, "Enter" if kind == "allow" else "Escape")
    else:
        if not BUSY.search(screen):
            return "Nothing is running in this tab."
        run_tmux("send-keys", "-t", pane, "Escape")
        if agent == "opencode":   # the first Esc only arms it
            time.sleep(0.2)
            run_tmux("send-keys", "-t", pane, "Escape")
    return None


def claude_pane(session, window):
    """The tab's first pane running Claude, or None."""
    rows = run_tmux("list-panes", "-t", f"={session}:{window}", "-F", "#{pane_id}\t#{pane_current_command}")
    for row in rows.splitlines():
        pane, _, command = row.partition("\t")
        if PANE_ID.fullmatch(pane) and agent_behind(pane, command) == "claude":
            return pane
    return None


def learn_then_close(session, window, pane, timeout=LEARN_CLOSE_TIMEOUT, poll=2):
    """Type /learnings into `pane`, wait until that turn is over and its questions are answered, then close the tab."""
    address = f"={session}:{window}"

    def wanted():
        try:
            return run_tmux("show-options", "-w", "-v", "-t", address, CLOSING).strip() == "1"
        except (subprocess.SubprocessError, OSError):
            return False   # the tab is gone

    deadline = time.monotonic() + timeout
    if not type_when_idle(pane, "/learnings", wanted, timeout):
        return
    sent, started, idle_since = time.monotonic(), False, None
    while time.monotonic() < deadline and wanted():
        try:
            idle = agent_is_idle(pane)
            if not started:
                started = not idle or time.monotonic() - sent >= LEARN_START_WAIT
            else:
                tower_panes()   # refresh the hook-observed state (cached a few seconds)
                if idle and not tab_state(session, window).get("questions"):
                    idle_since = idle_since or time.monotonic()
                    if time.monotonic() - idle_since >= LEARN_SETTLE:
                        close_tab(session, window)
                        return
                else:
                    idle_since = None
        except (subprocess.SubprocessError, OSError):
            return
        time.sleep(poll)


def rename_sessions_in_window(session, window, name):
    rows = run_tmux("list-panes", "-t", f"={session}:{window}", "-F", "#{pane_id}\t#{pane_current_command}")
    still_wanted = lambda: run_tmux("display", "-p", "-t", f"={session}:{window}", "#{window_name}").strip() == name
    for row in rows.splitlines():
        pane, _, command = row.partition("\t")
        command = agent_behind(pane, command)
        if command in RENAMEABLE:
            Thread(target=rename_session_when_idle, args=(pane, name, still_wanted), daemon=True).start()
        elif command == "opencode":
            rename_opencode(pane, name)


OPENCODE_TITLE = "@opencode_title"


def rename_opencode(pane, name):
    """opencode's input box can't be read, so /rename is never typed into it: the Tower's plugin inside opencode
    picks the name up from this pane option within a few seconds, even mid-turn, and titles the session."""
    run_tmux("set-option", "-p", "-t", pane, OPENCODE_TITLE, name)


PROMPT_MAX = 8000
NAMER_SYSTEM = ("Reply with only a short name, 2 to 4 lowercase words joined by hyphens, for a terminal tab where an "
                "AI coding agent works on the task the user describes. No quotes, no punctuation, nothing else.")
PROMPTS_DIR = Path.home() / ".local/share/browser-tmux/prompts"


def provisional_name(prompt):
    """The tab's name until the model has picked one: the prompt's first few words."""
    words = re.findall(r"[A-Za-z0-9]+", prompt.lower())[:4]
    return ("-".join(words) or "prompt")[:40]


def suggest_name(prompt, timeout=30):
    """A 2–4 word kebab-case tab name for the prompt, from Haiku via `claude -p`; None if that fails.

    Uses the box's Claude login. Hooks, MCP servers, settings and session files are off, so the call never shows
    up in the Tower or the Resume picker.
    """
    claude = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    try:
        result = subprocess.run(
            [claude, "-p", "--model", "haiku", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
             "--settings", '{"disableAllHooks":true}', "--no-session-persistence",
             "--system-prompt", NAMER_SYSTEM, prompt[:2000]],
            capture_output=True, text=True, timeout=timeout, cwd=Path.home(), stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        return None
    lines = result.stdout.strip().splitlines()
    if result.returncode or not lines:
        return None
    name = re.sub(r"[^a-z0-9]+", "-", lines[-1].lower()).strip("-")[:48].strip("-")
    return name if len(name) >= 2 else None


CLAUDE_SETTINGS = Path.home() / ".claude/settings.json"
CODEX_DIR = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
OPENCODE_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode/opencode.json"
OPENCODE_STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "opencode/model.json"
CLAUDE_MODELS = ("opus", "sonnet", "haiku", "fable")   # aliases: always the latest of each
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,99}")
MODELS_SHOWN = 9   # one digit key each


def read_table(path):
    """A JSON or TOML file's top-level table; {} when it is missing or broken."""
    try:
        data = (tomllib.loads if path.suffix == ".toml" else json.loads)(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def opencode_models():
    """(the model opencode starts on, favourites then recent ones): its full list is too long for a row of buttons."""
    two = resume.OPENCODE2
    if (two / "models.json").exists():   # OpenCode 2 has run here: Claude's short names (opus, sonnet, …)
        known = read_table(two / "models.json").get("claude-agent") or {}
        return (read_table(two / "config/opencode.jsonc").get("model"),
                [f"claude-agent/{name}" for name in CLAUDE_MODELS if name in (known.get("models") or {})])
    state = read_table(OPENCODE_STATE)
    used = {key: [f"{item['providerID']}/{item['modelID']}" for item in state.get(key) or []
                  if isinstance(item, dict) and item.get("providerID") and item.get("modelID")]
            for key in ("favorite", "recent")}
    default = read_table(OPENCODE_CONFIG).get("model") or next(iter(used["recent"]), None)
    return default, used["favorite"] + used["recent"]


def codex_models():
    cached = read_table(CODEX_DIR / "models_cache.json").get("models")
    return read_table(CODEX_DIR / "config.toml").get("model"), [
        item.get("slug") for item in (cached if isinstance(cached, list) else [])
        if isinstance(item, dict) and item.get("visibility") == "list"]


def default_agent():
    """What the new-tab form starts on (agent_tower.opencode2.default_agent, read the same way here): OpenCode, its
    page first, when OpenCode 2 is installed; `default_agent` in the Tower's config or AGENT_TOWER_DEFAULT_AGENT picks
    another."""
    two = os.environ.get("AGENT_TOWER_OPENCODE") != "1" and any(
        found and os.access(found, os.X_OK) for found in (resume.OPENCODE2 / "app/bin/opencode", shutil.which("opencode2")))
    chosen = os.environ.get("AGENT_TOWER_DEFAULT_AGENT") or read_table(TOWER_CONFIG).get("default_agent")
    if chosen in AGENTS and (chosen != "opencode" or two):
        return chosen
    return "opencode" if two else "claude"


def agent_models():
    """The models the new-tab form offers per agent, the agent's own default first.

    `[models]` in the Tower's config (claude, codex, opencode: lists of model names) replaces an agent's list. The
    default has an empty id: such a tab starts without a model flag, so the agent's own settings decide.
    """
    chosen = read_table(TOWER_CONFIG).get("models")
    chosen = chosen if isinstance(chosen, dict) else {}
    found = {"claude": (read_table(CLAUDE_SETTINGS).get("model"), list(CLAUDE_MODELS)),
             "codex": codex_models(), "opencode": opencode_models()}
    result = {}
    for agent, (default, names) in found.items():
        if isinstance(chosen.get(agent), list):
            names = chosen[agent]
        default = default if isinstance(default, str) else None
        names = [name for name in dict.fromkeys(name for name in names if isinstance(name, str))
                 if MODEL_ID.fullmatch(name) and name != default]
        result[agent] = [{"id": "", "label": model_label(default) if default else "Default"},
                         *({"id": name, "label": model_label(name)} for name in names)][:MODELS_SHOWN]
    return result


def model_label(name):
    """opus -> Opus, anthropic/claude-opus-5-5 -> claude-opus-5-5."""
    short = name.rsplit("/", 1)[-1]
    return short.capitalize() if short in CLAUDE_MODELS else short


def model_flag(model):
    """The launch flag for a model, with its leading space; all three agents call it --model."""
    return f" --model {shlex.quote(model)}" if model else ""


def start_with_prompt(session, window, pane, agent, prompt, provisional, model=None, view=None):
    """Pick the name, put it on the tab (unless renamed meanwhile), then start the agent on the prompt."""
    name = suggest_name(prompt) or provisional
    try:
        if name != provisional and run_tmux("display", "-p", "-t", f"={session}:{window}",
                                            "#{window_name}").strip() == provisional:
            run_tmux("rename-window", "-t", f"={session}:{window}", "--", name)
        # The prompt goes through a file, so newlines and length never meet the shell's line editor.
        PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
        path = PROMPTS_DIR / f"{window.lstrip('@')}-{int(time.time() * 1000)}.txt"
        path.write_text(prompt)
        text = f'"$(cat {shlex.quote(str(path))}; rm -f {shlex.quote(str(path))})"'
        if agent == "claude":
            start_in(pane, f"claude{model_flag(model)} -n {shlex.quote(name)} {text}")
        elif agent == "opencode":
            start_in(pane, opencode_command(name, text, model, view))
        else:
            start_in(pane, f"codex{model_flag(model)} {text}")
            # Codex has no launch flag for a name: /rename once its first turn is done.
            rename_session_when_idle(pane, name, lambda: pane_exists(pane), timeout=4 * 3600)
    except (subprocess.SubprocessError, OSError):
        pass


def opencode_command(name=None, prompt_expr=None, model=None, view=None):
    """The shell line that starts opencode with its web page (`agent-tower opencode`): the name goes to the Tower's plugin, which titles the new session.
    `view` "web": the tab shows the web page first, not the terminal (AGENT_TOWER_OPENCODE_VIEW, read by the plugin).

    The prompt is attached (`--prompt=<text>`): opencode's argument parser reads a separate value that starts with
    "-" as flags, so a prompt like "- continue the work" would become an empty prompt plus --continue."""
    return ((f"AGENT_TOWER_TITLE={shlex.quote(name)} " if name else "")
            + ("AGENT_TOWER_OPENCODE_VIEW=web " if view == "web" else "") + "agent-tower opencode" + model_flag(model)
            + (f" --prompt={prompt_expr}" if prompt_expr else ""))


def take_opencode(session, address, label, name=None, prompt=None, model=None, view=None):
    """The OpenCode kept ready (agent_tower.opencode2), as a new tab after `address`: its window id. None without one,
    or without OpenCode 2; the caller then starts an OpenCode, which takes a few seconds."""
    asked = dict(tmux=session, after=address, folder=pane_path(address), label=label, title=name, prompt=prompt,
                 model=model, view=view)
    try:
        done = subprocess.run(["agent-tower", "opencode", "--tower-take"], input=json.dumps(asked), capture_output=True,
                              text=True, timeout=15)
    except (subprocess.SubprocessError, OSError):
        return None
    window = done.stdout.strip()
    return window if done.returncode == 0 and re.fullmatch(r"@\d+", window) else None


def keep_opencode(delay=8):
    """Have one ready for the next tab, once this one has started (both at once would slow it down)."""
    def later():
        time.sleep(delay)
        try:
            subprocess.run(["agent-tower", "opencode", "--tower-keep"], capture_output=True, timeout=15)
        except (subprocess.SubprocessError, OSError):
            pass
    Thread(target=later, daemon=True).start()


def name_opencode(session, window, prompt, provisional):
    """A name from the prompt for a tab whose OpenCode is running already, unless it was renamed meanwhile."""
    name = suggest_name(prompt)
    try:
        if name and run_tmux("display", "-p", "-t", f"={session}:{window}", "#{window_name}").strip() == provisional:
            run_tmux("rename-window", "-t", f"={session}:{window}", "--", name)
            rename_opencode(f"={session}:{window}", name)
    except (subprocess.SubprocessError, OSError):
        pass


def open_prompt_tab(session, address, agent, prompt, model=None, view=None):
    """Open a tab after `address` that starts `agent` on `prompt`; the tab is named by a model from the prompt."""
    provisional = provisional_name(prompt)
    if agent == "opencode":
        keep_opencode()
        ready = take_opencode(session, address, provisional, prompt=prompt, model=model, view=view)
        if ready:
            Thread(target=name_opencode, args=(session, ready, prompt, provisional), daemon=True).start()
            return HTTPStatus.OK, windows(session)
    created = run_tmux("new-window", "-a", "-P", "-F", "#{window_id}", "-n", provisional,
                       "-c", pane_path(address), "-t", address).strip()
    Thread(target=start_with_prompt, args=(session, created, f"={session}:{created}", agent, prompt, provisional, model, view),
           daemon=True).start()
    return HTTPStatus.OK, windows(session)


BOXES_FILE = Path.home() / ".config/agent-tower/boxes.toml"
BOX_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
BOX_PROMPT = "/tmp/agent-tower-prompt.txt"   # where a box sees the prompt file, mounted read-only
BOX_DEFAULT_COMMAND = "claude --dangerously-skip-permissions"


def _home(path):
    return str(Path(path).expanduser()) if path.startswith("~") else path


def load_boxes(path=None):
    """Sandbox tab types from boxes.toml: id -> settings. Bad entries are skipped; a missing file means none.

    Each [id] table: image (required), label, env_file, volumes (docker -v specs; ~ expands on the host side),
    workdir (inside the box, default ~), command (default claude --dangerously-skip-permissions).
    """
    path = path or BOXES_FILE
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        print(f"boxes: cannot read {path}: {error}", file=sys.stderr)
        return {}
    boxes = {}
    for box_id, entry in data.items():
        if not (BOX_ID.fullmatch(box_id) and isinstance(entry, dict) and isinstance(entry.get("image"), str)):
            print(f"boxes: skipping [{box_id}]: needs a lowercase id and an image", file=sys.stderr)
            continue
        volumes = entry.get("volumes", [])
        if not (isinstance(volumes, list) and all(isinstance(volume, str) for volume in volumes)):
            print(f"boxes: skipping [{box_id}]: volumes must be a list of strings", file=sys.stderr)
            continue
        command = str(entry.get("command", BOX_DEFAULT_COMMAND))
        boxes[box_id] = {
            "label": str(entry.get("label", box_id))[:24],
            "image": entry["image"],
            "env_file": _home(str(entry["env_file"])) if entry.get("env_file") else None,
            "volumes": [_home(volume) for volume in volumes],
            "workdir": str(entry.get("workdir", "~")),
            "command": command,
            "agent": command.split()[0] if command.split() and command.split()[0] in AGENTS else None,
        }
    return boxes


def box_problem(box):
    """Why a box can't start right now, or None."""
    if box["env_file"] and not Path(box["env_file"]).is_file():
        return f"env file missing: {box['env_file']}"
    if not shutil.which("docker"):
        return "docker is not installed"
    try:
        found = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", box["image"]],
                               capture_output=True, timeout=10).returncode == 0
    except (subprocess.SubprocessError, OSError):
        return "docker is not responding"
    return None if found else f"image not found: {box['image']}"


def box_list():
    """The boxes for the new-tab form, each with the reason it can't start (if any)."""
    return [{"id": box_id, "label": box["label"], "image": box["image"], "command": box["command"],
             "takes_prompt": box["agent"] is not None, "problem": box_problem(box)}
            for box_id, box in load_boxes().items()]


def box_command(box_id, box, window, name=None, prompt_file=None):
    """The `docker run` line typed into the tab. Its container is labelled with the tab, for cleanup on close."""
    workdir = box["workdir"]
    cd = "~" + shlex.quote(workdir[1:]) if workdir.startswith("~/") else "~" if workdir == "~" else shlex.quote(workdir)
    inner = f"cd {cd} && exec {box['command']}"
    if box["agent"] == "claude" and name:
        inner += f" -n {shlex.quote(name)}"
    if prompt_file:
        inner += f' "$(cat {BOX_PROMPT})"'
    window_id = window.lstrip("@")
    args = ["docker", "run", "--rm", "-it", "--name", f"{box_id}-{window_id}-{int(time.time())}",
            "--label", f"agent-tower.tab={window}", "--label", f"agent-tower.box={box_id}"]
    if box["env_file"]:
        args += ["--env-file", box["env_file"]]
    for volume in box["volumes"]:
        args += ["-v", volume]
    if prompt_file:
        args += ["-v", f"{prompt_file}:{BOX_PROMPT}:ro"]
    args += [box["image"], "bash", "-c", inner]
    line = shlex.join(args)
    return f"{line}; rm -f {shlex.quote(str(prompt_file))}" if prompt_file else line


def start_box(session, window, box_id, box, name=None, prompt=None, provisional=None):
    """Start the box in the tab; with a prompt, first let the model name the tab (unless renamed meanwhile)."""
    pane = f"={session}:{window}"
    try:
        prompt_file = None
        if prompt:
            name = suggest_name(prompt) or provisional
            if name != provisional and run_tmux("display", "-p", "-t", pane, "#{window_name}").strip() == provisional:
                run_tmux("rename-window", "-t", pane, "--", name)
            PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
            prompt_file = PROMPTS_DIR / f"box-{window.lstrip('@')}-{int(time.time() * 1000)}.txt"
            prompt_file.write_text(prompt)
            prompt_file.chmod(0o644)   # the box's user is not ours
        start_in(pane, box_command(box_id, box, window, name, prompt_file))
    except (subprocess.SubprocessError, OSError):
        pass


def open_box_tab(session, address, box_id, name=None, prompt=None):
    box = load_boxes().get(box_id)
    if box is None:
        return HTTPStatus.BAD_REQUEST, {"error": f"No box called {box_id} in {BOXES_FILE}."}
    if prompt and not box["agent"]:
        return HTTPStatus.BAD_REQUEST, {"error": "This box doesn't run Claude or Codex, so it takes no prompt."}
    provisional = provisional_name(prompt) if prompt else None
    label = provisional or name or box_id
    created = run_tmux("new-window", "-a", "-P", "-F", "#{window_id}", "-n", label,
                       "-c", pane_path(address), "-t", address).strip()
    run_tmux("set-option", "-w", "-t", f"={session}:{created}", "@box", box["label"])
    # Typed into the new tab's shell, so the tab stays open when the box exits.
    Thread(target=start_box, args=(session, created, box_id, box, name, prompt, provisional), daemon=True).start()
    return HTTPStatus.OK, windows(session)


def remove_tab_boxes(window):
    """Remove the containers a closed tab started; closing the tab only detaches them."""
    if not shutil.which("docker"):
        return
    try:
        ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=agent-tower.tab={window}"],
                             capture_output=True, text=True, timeout=10).stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=30)
    except (subprocess.SubprocessError, OSError):
        pass


TOWER_TAB = re.compile(r"(agent )?tower", re.IGNORECASE)   # same rule as restore/tmux-claude-restore


def free_port():
    """A free local TCP port; the kernel hands out ephemeral ports, inside the range WEB_PATH allows."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def jupyter_command(folder, port, token):
    """JupyterLab for a web tab: served under /apps/<port>/ behind the front door, which only lets the owner in.
    The token still guards the port itself against other programs (and pages in the shared Chrome) on this
    machine; the frame's first load signs in with it. allow_remote_access: the Host is the tower's address, not
    localhost. In a uv project its environment is used, so notebooks import the project's packages.
    JUPYTER_EXTRAS add real-time collaboration and the jupyter-mcp-server tools, so an agent edits and runs the
    same live notebook the user sees (register_jupyter_mcp), instead of writing the file under them."""
    flags = (f"--no-browser --ip=127.0.0.1 --port={port} --ServerApp.base_url=/apps/{port}/ "
             f"--IdentityProvider.token={token} --ServerApp.allow_remote_access=True")
    extras = " ".join(f"--with {package}" for package in JUPYTER_EXTRAS)
    if (Path(folder) / "pyproject.toml").exists():
        return f"uv run --with jupyterlab {extras} jupyter lab {flags}"
    return f"uv tool run --from jupyterlab {extras} jupyter-lab {flags}"


JUPYTER_EXTRAS = ("jupyter-collaboration", "jupyter-mcp-tools", "ipykernel")
JUPYTER_THEME = Path.home() / ".jupyter/lab/user-settings/@jupyterlab/apputils-extension/themes.jupyterlab-settings"
JUPYTER_NOTEBOOK = Path.home() / ".jupyter/lab/user-settings/@jupyterlab/notebook-extension/tracker.jupyterlab-settings"
# jupyter-mcp-server 2.2.6 imports httpx without declaring it.
JUPYTER_MCP = ("uv", "tool", "run", "--with", "httpx", "jupyter-mcp-server@latest")


def default_jupyter_settings():
    """Jupyter's defaults for a web tab, each written only if the user has no settings file of their own for it:
    - dark, like the tower;
    - every notebook cell rendered up front (windowingMode none). The default ("full") renders only the cells it
      measures as visible, and a notebook opened in a frame that is hidden or still sizing measured none, so it
      stayed on a bare "…" (and the web-tab loader waits for the first cell)."""
    for path, text in ((JUPYTER_THEME, '{\n    "theme": "JupyterLab Dark",\n    "adaptive-theme": false\n}\n'),
                       (JUPYTER_NOTEBOOK, '{\n    "windowingMode": "none"\n}\n')):
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def register_jupyter_mcp(port, token):
    """Point Claude Code's user-scope `jupyter` MCP server at this Jupyter (the newest Jupyter tab wins). A
    `jupyter` server the user set up for something else is left alone. Sessions started after this see it; a
    running session reconnects with /mcp."""
    claude = shutil.which("claude")
    if not claude:
        return
    try:
        current = subprocess.run([claude, "mcp", "get", "jupyter"], capture_output=True, text=True, timeout=60)
        if current.returncode == 0 and "jupyter-mcp-server" not in current.stdout:
            return
        if current.returncode == 0:
            subprocess.run([claude, "mcp", "remove", "jupyter", "-s", "user"], capture_output=True, timeout=60)
        subprocess.run([claude, "mcp", "add", "jupyter", "-s", "user",
                        "-e", f"JUPYTER_URL=http://127.0.0.1:{port}/apps/{port}", "-e", f"JUPYTER_TOKEN={token}",
                        "-e", "ALLOW_IMG_OUTPUT=true", "--", *JUPYTER_MCP], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def open_jupyter(session, address, name):
    """New tab after `address` running JupyterLab in its folder, shown as a web tab (WEB_PATH)."""
    folder = pane_path(address)
    port, token = free_port(), secrets.token_hex(16)
    try:
        default_jupyter_settings()
    except OSError:
        pass
    Thread(target=register_jupyter_mcp, args=(port, token), daemon=True).start()
    created = run_tmux("new-window", "-a", "-P", "-F", "#{window_id}", "-n", name or "Jupyter",
                       "-c", folder, "-t", address).strip()
    pane = f"={session}:{created}"
    run_tmux("set-option", "-w", "-t", pane, "@web", f"/apps/{port}/lab?token={token}")
    # Typed into the tab's shell, so its output stays readable (the tab menu's "Show terminal") after it stops.
    start_in(pane, jupyter_command(folder, port, token))
    run_tmux("select-window", "-t", pane)
    return HTTPStatus.OK, windows(session)


def open_tower(session, address):
    """Go to the session's Tower dashboard tab, or open one after `address` if it has none."""
    rows = run_tmux("list-windows", "-t", f"={session}", "-F", "#{window_id}\t#{window_name}\t#{pane_current_command}")
    for row in rows.splitlines():
        window, name, command = row.split("\t")
        if TOWER_TAB.fullmatch(name.strip()) and command not in AGENTS:
            run_tmux("select-window", "-t", f"={session}:{window}")
            return HTTPStatus.OK, windows(session)
    # Started in the session's workspace folder, so the Tower shows only that workspace's sessions.
    folder = session_workspaces().get(base_session(session), "") or str(Path.home())
    created = run_tmux("new-window", "-a", "-P", "-F", "#{window_id}", "-n", "tower",
                       "-c", folder, "-t", address).strip()
    start_in(f"={session}:{created}", TOWER)   # typed into the shell, so the tab stays when the Tower exits
    return HTTPStatus.OK, windows(session)


def close_tab(session, window):
    """Close one tab: its processes end if the window is linked only here; its sandboxes and Chrome pages go too."""
    address = f"={session}:{window}"
    try:
        # Read first: once the tab is gone, so are its panes.
        panes = run_tmux("list-panes", "-t", address, "-F", "#{pane_id}").split()
    except (subprocess.SubprocessError, OSError):
        panes = []
    run_tmux("unlink-window", "-k", "-t", address)
    Thread(target=remove_tab_boxes, args=(window,), daemon=True).start()
    if panes:
        Thread(target=close_window_pages, args=(window, panes), daemon=True).start()


PANE_ID = re.compile(r"%[0-9]+")


def pane_layout(session, window):
    """Where each pane of tab `window` sits, in terminal cells, for the page's per-pane close buttons.

    `agent` marks a pane running Claude, Codex or opencode (the Tower knows it by its session, or tmux by its command).
    A zoomed tab shows one pane over the whole area, so only that pane is listed, at the origin."""
    if not re.fullmatch(r"@[0-9]+", window or ""):
        return {"panes": []}
    tower_panes()   # refreshes pane_info()
    known = pane_info()
    address = f"={session}:{window}"
    rows = run_tmux("list-panes", "-t", address, "-F",
                    "#{pane_id}\t#{pane_left}\t#{pane_top}\t#{pane_width}\t#{pane_height}\t#{pane_active}\t"
                    "#{window_zoomed_flag}\t#{pane_current_command}")
    found = []
    for row in rows.splitlines():
        values = row.split("\t", 7)
        if len(values) != 8 or not PANE_ID.fullmatch(values[0]):
            continue
        pane, left, top, width, height, active, zoomed, command = values
        command = agent_behind(pane, command)
        found.append(dict(id=pane, left=int(left), top=int(top), width=int(width), height=int(height),
                          active=active == "1", zoomed=zoomed == "1", command=command,
                          agent=command in AGENTS or pane in known))
    if len(found) < 2:
        return {"panes": []}
    if found[0]["zoomed"]:
        found = [dict(pane, left=0, top=0) for pane in found if pane["active"]]
    # Rows the terminal shows above the panes: tmux's status line when it is on at the top.
    status = run_tmux("display", "-p", "-t", address, "#{status}|#{status-position}").strip()
    return {"panes": found, "top_rows": 1 if status.endswith("|top") and not status.startswith("off") else 0}


def quick_select(session, target):
    """Switch tabs without rebuilding the tab list (the slow part under load): the page has already shown the switch
    and refreshes the list itself. No WINDOW_ACTION_LOCK, so it never queues behind a slow action."""
    if not isinstance(target, str) or not re.fullmatch(r"@\d+", target):
        return HTTPStatus.BAD_REQUEST, {"error": "Choose a tab."}
    try:
        run_tmux("select-window", "-t", f"={session}:{target}")
    except subprocess.CalledProcessError:
        return HTTPStatus.NOT_FOUND, {"error": "That tab is no longer available."}
    return HTTPStatus.OK, {"selected": target}


def apply_window_action(session, current, payload):
    action, target = payload.get("action", "select"), payload.get("window")
    position = next((index for index, window in enumerate(current) if window["id"] == target), None)
    if position is None:
        return HTTPStatus.NOT_FOUND, {"error": "That tab is no longer available."}
    address = f"={session}:{target}"
    if action == "select":
        run_tmux("select-window", "-t", address)
    elif action == "new":
        agent, name, prompt = payload.get("agent", "shell"), payload.get("name"), payload.get("prompt")
        if agent == "tower":
            return open_tower(session, address)
        if agent == "jupyter":
            if name is not None and not (isinstance(name, str) and re.fullmatch(NAME_PATTERN, name.strip())):
                return HTTPStatus.BAD_REQUEST, {"error": "Use 1–48 characters without semicolons."}
            return open_jupyter(session, address, name.strip() if name else None)
        if prompt is not None and not (isinstance(prompt, str) and prompt.strip() and len(prompt) <= PROMPT_MAX):
            return HTTPStatus.BAD_REQUEST, {"error": f"Use a prompt of 1–{PROMPT_MAX} characters."}
        if name is not None and not (isinstance(name, str) and re.fullmatch(NAME_PATTERN, name.strip())):
            return HTTPStatus.BAD_REQUEST, {"error": "Use 1–48 characters without semicolons."}
        if agent == "box":
            box_id = payload.get("box")
            if not (isinstance(box_id, str) and BOX_ID.fullmatch(box_id)):
                return HTTPStatus.BAD_REQUEST, {"error": "Choose a box."}
            return open_box_tab(session, address, box_id, name.strip() if name else None,
                                prompt.strip() if prompt else None)
        if agent not in ("shell", "claude", "codex", "opencode"):
            return HTTPStatus.BAD_REQUEST, {"error": "Choose Claude, Codex, OpenCode or Shell."}
        model = payload.get("model") or None
        if model is not None and not (agent in AGENTS and isinstance(model, str) and MODEL_ID.fullmatch(model)):
            return HTTPStatus.BAD_REQUEST, {"error": "That model can't be used here."}
        view = payload.get("show") or None   # `view` is the browser page's own id
        if view is not None and not (agent == "opencode" and view in ("web", "terminal")):
            return HTTPStatus.BAD_REQUEST, {"error": "Only OpenCode opens as Web or Terminal."}
        if prompt is not None:
            if agent not in AGENTS:
                return HTTPStatus.BAD_REQUEST, {"error": "Only Claude, Codex and OpenCode take a prompt."}
            if not (isinstance(prompt, str) and prompt.strip() and len(prompt) <= PROMPT_MAX):
                return HTTPStatus.BAD_REQUEST, {"error": f"Use a prompt of 1–{PROMPT_MAX} characters."}
            return open_prompt_tab(session, address, agent, prompt.strip(), model, view)
        if name is not None and not (isinstance(name, str) and re.fullmatch(NAME_PATTERN, name.strip())):
            return HTTPStatus.BAD_REQUEST, {"error": "Use 1–48 characters without semicolons."}
        name = name.strip() if name else None
        label = name or (agent if agent != "shell" else None)
        if agent == "opencode":
            keep_opencode()
            if take_opencode(session, address, label, name, model=model, view=view):
                return HTTPStatus.OK, windows(session)
        created = run_tmux("new-window", "-a", "-P", "-F", "#{window_id}", *(("-n", label) if label else ()),
                           "-c", pane_path(address), "-t", address).strip()
        pane = f"={session}:{created}"
        # Typed into the new tab's shell, so the shell stays open when the agent exits.
        if agent == "claude":
            start_in(pane, "claude" + model_flag(model) + (f" -n {shlex.quote(name)}" if name else ""))
        elif agent == "opencode":
            start_in(pane, opencode_command(name, model=model, view=view))
        elif agent == "codex":
            start_in(pane, "codex" + model_flag(model))
            if name:
                # Codex has no launch flag for a name. Wait until it is ready, which can take a while when it
                # first asks whether to trust the folder; give up only if the tab goes away.
                Thread(target=rename_session_when_idle, args=(pane, name, lambda: pane_exists(pane)),
                       kwargs={"timeout": 600}, daemon=True).start()
    elif action == "resume":
        return resume_session(session, address, payload)
    elif action in ("split-right", "split-down"):
        # Split the window's active pane; the new pane opens in the same folder and gets focus.
        run_tmux("split-window", "-h" if action == "split-right" else "-v",
                 "-c", pane_path(address), "-t", address)
        run_tmux("select-window", "-t", address)
    elif action == "unsplit":
        # Move the active pane into its own tab after this one; nothing is closed.
        if current[position]["panes"] < 2:
            return HTTPStatus.CONFLICT, {"error": "This tab has only one pane."}
        run_tmux("break-pane", "-a", "-d", "-s", address, "-t", address)
    elif action == "close-pane":
        # Kill one pane of this tab. A pane running an agent (Claude, Codex, opencode) needs `confirmed`; a shell pane does not.
        pane = payload.get("pane")
        if not (isinstance(pane, str) and PANE_ID.fullmatch(pane)):
            return HTTPStatus.BAD_REQUEST, {"error": "Choose a pane."}
        layout = {item["id"]: item for item in pane_layout(session, target)["panes"]}
        if len(layout) < 2:
            return HTTPStatus.CONFLICT, {"error": "This tab has only one pane."}
        if pane not in layout:
            return HTTPStatus.NOT_FOUND, {"error": "That pane is no longer in this tab."}
        if layout[pane]["agent"] and payload.get("confirmed") is not True:
            return HTTPStatus.BAD_REQUEST, {"error": "Confirm before closing an agent pane."}
        run_tmux("kill-pane", "-t", pane)
    elif action == "rename":
        name = payload.get("name")
        if not isinstance(name, str) or not re.fullmatch(NAME_PATTERN, name.strip()):
            return HTTPStatus.BAD_REQUEST, {"error": "Use 1–48 characters without semicolons."}
        run_tmux("rename-window", "-t", address, "--", name.strip())
        run_tmux("set-option", "-w", "-t", address, "@name_locked", "1")   # agents' agent_set_tab leaves it alone
        rename_sessions_in_window(session, target, name.strip())
    elif action == "color":
        # A tab in a group colours the whole group, so the colour goes on the top supervisor's window.
        color = payload.get("color")
        if color is not None and (type(color) is not int or str(color) not in TAB_COLORS):
            return HTTPStatus.BAD_REQUEST, {"error": "Choose one of the colours."}
        colored = f"={session}:{current[position].get('group') or target}"
        if color is None:
            run_tmux("set-option", "-w", "-u", "-t", colored, "@tab_color")
        else:
            run_tmux("set-option", "-w", "-t", colored, "@tab_color", str(color))
    elif action in ("left", "right"):
        adjacent = position + (-1 if action == "left" else 1)
        if not 0 <= adjacent < len(current):
            return HTTPStatus.CONFLICT, {"error": "That tab is already at the edge."}
        before = current[adjacent]["id"] if action == "left" else (current[adjacent + 1]["id"]
                                                                      if adjacent + 1 < len(current) else None)
        move_before(session, current, target, before)
    elif action == "bring":
        # A patrol run's tab, from the hidden patrol session into this one, beside the other patrol tabs: yours now.
        run = payload.get("patrol_window")
        if not (isinstance(run, str) and re.fullmatch(r"@\d+", run)):
            return HTTPStatus.BAD_REQUEST, {"error": "Choose a patrol run."}
        try:
            hidden = run_tmux("list-windows", "-t", f"={PATROL_SESSION}", "-F", "#{window_id}").split()
        except (subprocess.SubprocessError, OSError):
            hidden = []
        if run not in hidden:
            return HTTPStatus.NOT_FOUND, {"error": "That run's tab is gone."}
        run_tmux("move-window", "-a", "-s", f"={PATROL_SESSION}:{run}", "-t", cron_anchor(session) or address)
        run_tmux("set-option", "-w", "-t", f"={session}:{run}", "@cron_by_hand", "1")
        run_tmux("select-window", "-t", f"={session}:{run}")
    elif action == "reorder":
        remaining = [window["id"] for window in current if window["id"] != target]
        if "before" not in payload or payload["before"] not in [None, *remaining]:
            return HTTPStatus.BAD_REQUEST, {"error": "That drop position is no longer available."}
        before = payload["before"]
        if payload.get("ungroup") is True:
            if not current[position].get("group_parent"):
                return HTTPStatus.CONFLICT, {"error": "That tab is no longer in a group."}
            run_tmux("set-option", "-w", "-t", address, "@ungrouped", "1")
            # Dropped between another group's tabs: those show together, so it goes after them.
            at = next((index for index, window in enumerate(current) if window["id"] == before), len(current))
            while at < len(current) and current[at].get("group_parent"):
                at += 1
            before = current[at]["id"] if at < len(current) else None
        move_before(session, current, target, before)
    elif action == "ungroup":
        if not current[position].get("group_parent"):
            return HTTPStatus.CONFLICT, {"error": "That tab is no longer in a group."}
        run_tmux("set-option", "-w", "-t", address, "@ungrouped", "1")
    elif action == "regroup":
        run_tmux("set-option", "-w", "-u", "-t", address, "@ungrouped")
    elif action == "close":
        if payload.get("confirmed") is not True:
            return HTTPStatus.BAD_REQUEST, {"error": "Confirm before closing a tab."}
        if len(current) <= 1:
            return HTTPStatus.CONFLICT, {"error": "The last tab must stay open."}
        close_tab(session, target)
    elif action == "close-learnings":
        if not learnings_available():
            return HTTPStatus.CONFLICT, {"error": "No learnings skill is installed (~/.claude/skills/learnings)."}
        if len(current) <= 1:
            return HTTPStatus.CONFLICT, {"error": "The last tab must stay open."}
        pane = claude_pane(session, target)
        if not pane:
            return HTTPStatus.CONFLICT, {"error": "No Claude session runs in this tab."}
        run_tmux("set-option", "-w", "-t", address, CLOSING, "1")
        Thread(target=learn_then_close, args=(session, target, pane), daemon=True).start()
    elif action == "keep-open":
        run_tmux("set-option", "-w", "-u", "-t", address, CLOSING)
    elif action == "voice":
        refused = voice_input(address, payload)
        if refused:
            return HTTPStatus.CONFLICT, {"error": refused}
    elif action == "bottom":
        refused = to_bottom(address)
        if refused:
            return HTTPStatus.CONFLICT, {"error": refused}
    elif action == "close_group":
        # Closes the tabs the confirm listed (`windows`) that are still in this tab's group: a tab that joined the
        # group after the confirm opened stays open.
        listed = payload.get("windows")
        if payload.get("confirmed") is not True or not isinstance(listed, list):
            return HTTPStatus.BAD_REQUEST, {"error": "Confirm before closing a group."}
        group = current[position].get("group")
        if not group:
            return HTTPStatus.CONFLICT, {"error": "That tab is no longer in a group."}
        closing = [w["id"] for w in current if w.get("group") == group and w["id"] in listed and not w.get("home")]
        if not closing:
            return HTTPStatus.CONFLICT, {"error": "The group's tabs changed: open the menu again."}
        if len(closing) >= len(current):
            return HTTPStatus.CONFLICT, {"error": "The last tab must stay open."}
        for window in closing:
            close_tab(session, window)
    else:
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown tab action."}
    return HTTPStatus.OK, windows(session)


def opencode_shown():
    """OpenCode session id -> a live pane that shows it (its @opencode_session, set when the tab opened it). The Tower's
    record of a session's pane can be wrong or cleared (another tab's server ran its turn), the pane option is not."""
    try:
        out = run_tmux("list-panes", "-a", "-F", "#{pane_id}\t#{@opencode_session}")
    except (subprocess.SubprocessError, OSError):
        return {}
    shown = {}
    for line in (out or "").splitlines():
        pane, _, sid = line.partition("\t")
        if pane and resume.SESSION_ID.fullmatch(sid.strip()) and sid.strip().startswith("ses_"):
            shown.setdefault(sid.strip(), pane)
    return shown


def live_sessions():
    """Session id -> the pane it is open in: the Tower's live sessions, and OpenCode sessions any pane shows."""
    return {**tower_panes()[1], **opencode_shown()}


def resume_sessions(workspace=None):
    """Past Claude and Codex sessions for the Resume picker, from `workspace` only when given; open ones are marked."""
    items = resume.all_sessions(frozenset(live_sessions()))
    if workspace is None:
        return items
    roots = workspace_roots()
    return [item for item in items if workspace_for(item["cwd"], roots) == workspace]


def resume_session(session, address, payload):
    """Open a past session in a new tab after `address`, or go to its tab if it is already open."""
    tool, session_id = payload.get("tool"), payload.get("id")
    if tool not in AGENTS or not isinstance(session_id, str) or not resume.SESSION_ID.fullmatch(session_id):
        return HTTPStatus.BAD_REQUEST, {"error": "Choose a session to resume."}
    pane = (live_sessions() if tool == "opencode" else tower_panes()[1]).get(session_id)
    if pane and pane_exists(pane):
        where, window, name = run_tmux("display-message", "-p", "-t", pane,
                                       "#{session_name}\t#{window_id}\t#{window_name}").strip().split("\t")
        if where != session:
            return HTTPStatus.CONFLICT, {"error": f"Already open in tmux session {where}, tab {name}."}
        run_tmux("select-window", "-t", f"={session}:{window}")
        return HTTPStatus.OK, windows(session)
    item = resume.find(tool, session_id)
    if item is None:
        return HTTPStatus.NOT_FOUND, {"error": "That session is no longer on this machine."}
    folder = item["cwd"] if item["cwd"] and Path(item["cwd"]).is_dir() else str(Path.home())
    job = payload.get("cron")
    if isinstance(job, str) and job.strip():
        # A cron job's run, reopened from Tower control: one of the job's tabs, in the cron group on the left.
        name, address = cron_tab_name(job), cron_anchor(session) or address
    else:
        job, name = None, resume.tab_name(item)
    created = run_tmux("new-window", "-a", "-P", "-F", "#{window_id}", "-n", name,
                       "-c", folder, "-t", address).strip()
    if job:
        run_tmux("set-option", "-w", "-t", f"={session}:{created}", "@cron", job.strip())
        run_tmux("set-option", "-w", "-t", f"={session}:{created}", "@cron_by_hand", "1")
    # Typed into the new tab's shell, so the shell stays open when the agent exits.
    start_in(f"={session}:{created}", resume.resume_command(item))
    return HTTPStatus.OK, windows(session)


PASTE_DIR = Path.home() / ".local/share/browser-tmux/pastes"
# Touch and clipboard events from a page opened with ?debug, to see what a real phone does.
CLIENT_LOG = Path.home() / ".local/share/browser-tmux/client-log.txt"
CLIENT_LOG_MAX = 1_000_000


def append_client_log(lines):
    try:
        if CLIENT_LOG.exists() and CLIENT_LOG.stat().st_size > CLIENT_LOG_MAX:
            CLIENT_LOG.replace(CLIENT_LOG.with_suffix(".old.txt"))
        with CLIENT_LOG.open("a") as log:
            log.write(time.strftime("%H:%M:%S ") + lines.rstrip("\n").replace("\n", "\n         ") + "\n")
    except OSError:
        pass
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
KEEP_PASTES_S = 7 * 24 * 3600


def save_image(data, kind):
    """Save a pasted image in PASTE_DIR (dropping ones older than KEEP_PASTES_S) and return its path."""
    PASTE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = time.time()
    for old in PASTE_DIR.iterdir():
        if old.is_file() and now - old.stat().st_mtime > KEEP_PASTES_S:
            old.unlink(missing_ok=True)
    path = PASTE_DIR / f"paste-{time.strftime('%Y%m%d-%H%M%S')}-{int(now * 1000) % 1000:03d}.{IMAGE_TYPES[kind]}"
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def paste_image(session, data, kind):
    """Save a pasted image and bracket-paste its path into the session's active pane.

    The image lives in the browser's clipboard, not on this machine, so tmux cannot paste it.
    Claude Code turns a pasted image path into an attached image.
    """
    path = save_image(data, kind)
    buffer = f"browser-paste-{path.stem}"
    subprocess.run([TMUX, "load-buffer", "-b", buffer, "-"], input=f"{path} ".encode(),
                   check=True, timeout=3, stderr=subprocess.DEVNULL)
    run_tmux("paste-buffer", "-p", "-d", "-b", buffer, "-t", f"={session}:")
    return str(path)


# Changes to ttyd's own page (ttyd only sets options with its -t flags, which live in the image). enableSixel
# loads xterm.js's ImageAddon: sixel and iTerm inline images, for `agent-tower image`.
# The other two keep the terminal connected on a phone. A phone closes a page's connection as soon as it leaves the
# screen (another tab or app, a locked screen), usually with an error first, and ttyd stops reconnecting after any
# error and waits for Enter on "Press ⏎ to Reconnect". The error no longer turns reconnecting off, and each retry goes
# through RECONNECT_SCRIPT, which waits until the page is on screen and online.
TERMINAL_OPTIONS = (("enableSixel:!1", "enableSixel:!0"),
                    ('"error",(()=>this.doReconnect=!1)', '"error",(()=>{})'),
                    ('1e3!==e.code&&s)r.showOverlay("Reconnecting..."),t().then(i)',
                     '1e3!==e.code&&s)r.showOverlay("Reconnecting..."),window.ttydRetry(()=>t().then(i))'))

# Retries a dropped terminal connection: at once, then with growing pauses (up to 8 s) while it keeps failing, and
# only while the page is on screen and online; coming back on screen or online retries at once. A phone can also
# hand back a connection that looks open but died while the page was away, so after more than 15 s off screen the
# page drops it and reconnects (tmux keeps the session; only the view reattaches).
RECONNECT_SCRIPT = """<script>(()=>{const W=window.WebSocket;window.WebSocket=class extends W{constructor(u,p){super(u,p);
if([].concat(p||[]).includes('tty'))window.ttydSocket=this}};let pend=null,timer=0,fails=0,last=0,hidden=0;
const run=()=>{clearTimeout(timer);timer=0;if(!pend||document.hidden||!navigator.onLine)return;const f=pend;pend=null;
last=Date.now();f()};window.ttydRetry=f=>{pend=f;fails=Date.now()-last>10000?0:Math.min(fails+1,4);clearTimeout(timer);
timer=setTimeout(run,fails?500*2**fails:200)};document.addEventListener('visibilitychange',()=>{if(document.hidden){
hidden=Date.now();return}const s=window.ttydSocket;if(hidden&&Date.now()-hidden>15000&&s&&s.readyState===1)
s.close(4000,'back on screen');hidden=0;fails=0;run()});addEventListener('online',()=>{fails=0;run()});
addEventListener('pageshow',run)})()</script>"""

PAGE_FILES = ("window-bar.html", "window-bar.css", "chrome-window.js", "chrome-window.css", "tower-control.js", "tower-control.css",
              "web-tabs.js", "web-tabs.css", "side-panel.js", "questions-panel.js", "questions-panel.css",
              "drafts-panel.js", "drafts-panel.css", "speech-panel.js", "speech-panel.css", "score-panel.js", "score-panel.css", "dagu-panel.js", "dagu-panel.css", "signin-panel.js", "signin-panel.css", "chat-peek.js", "phone-bar.js", "phone-bar.css", "icons.js", "icons.css", "hover-refs.js", "hover-refs.css")


def page_version():
    """Hash of the files the page is built from; open pages reload themselves when it changes."""
    digest = hashlib.sha1()
    for name in PAGE_FILES:
        path = ROOT / name
        if path.exists():
            digest.update(path.read_bytes())
    digest.update(repr(TERMINAL_OPTIONS).encode())
    digest.update(RECONNECT_SCRIPT.encode())
    return digest.hexdigest()[:8]


def page():
    html = (ROOT / "terminal.html").read_text()
    for default, wanted in TERMINAL_OPTIONS:
        if default not in html:
            print(f"window-bar: ttyd page has no {default!r}; a newer ttyd? (TERMINAL_OPTIONS)", file=sys.stderr)
        html = html.replace(default, wanted, 1)
    css = "".join((ROOT / name).read_text() for name in ("icons.css", "window-bar.css", "chrome-window.css", "device-tabs.css",
                                                                  "tower-control.css", "web-tabs.css", "questions-panel.css",
                                                                  "drafts-panel.css", "speech-panel.css", "score-panel.css", "dagu-panel.css", "signin-panel.css", "phone-bar.css", "hover-refs.css"))
    # Give this browser tab its own tmux view (see attach-session.sh): a second ?arg= with an id kept for the
    # tab's lifetime. It must run before ttyd's script, which builds its connection URL from the address.
    view = ("<script>(()=>{const q=new URLSearchParams(location.search),a=q.getAll('arg');"
            "let v=sessionStorage.getItem('tmuxView');"
            "if(!/^[a-z0-9]{8}$/.test(v||'')){v=(Math.random().toString(36)+'00000000').slice(2,10);"
            "sessionStorage.setItem('tmuxView',v)}"
            "if(a[1]!==v){q.delete('arg');q.append('arg',a[0]||'');q.append('arg',v);"
            "history.replaceState(null,'',location.pathname+'?'+q+location.hash)}})()</script>")
    view += f"<script>window.pageVersion='{page_version()}'</script>" + RECONNECT_SCRIPT
    html = html.replace("<head>", "<head>" + view, 1)
    keyboard = '<meta name="viewport" content="width=device-width,initial-scale=1,interactive-widget=resizes-content">'
    html = re.sub(r'<link rel="icon"[^>]*>', '', html)
    html = re.sub(r"<title>[^<]*</title>", "<title>Agent Tower</title>", html, count=1)
    keyboard += ('<link rel="icon" href="/icon.svg" type="image/svg+xml"><meta name="theme-color" content="#14161c">'
                 '<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials"><link rel="apple-touch-icon" href="/icon-192.png">'
                 '<meta name="apple-mobile-web-app-capable" content="yes">')
    bar = f"<script>{(ROOT / 'icons.js').read_text()}</script>" + (ROOT / "window-bar.html").read_text() + "".join(
        f"<script>{(ROOT / name).read_text()}</script>" for name in ("chrome-window.js", "device-tabs.js", "tower-control.js", "web-tabs.js",
                                                                         "side-panel.js", "questions-panel.js", "drafts-panel.js", "speech-panel.js", "score-panel.js", "dagu-panel.js",
                                                                         "signin-panel.js", "chat-peek.js", "phone-bar.js", "hover-refs.js"))
    return (html.replace("</head>", f"{keyboard}<style>{css}</style></head>", 1)
            .replace("</body>", f"{bar}</body>", 1)).encode()


MANIFEST = {"name": "Agent Tower", "short_name": "Tower", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#14161c", "theme_color": "#14161c",
            "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                      {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"}]}


def device_label(user_agent):
    """'iPhone Safari', 'Mac Chrome', …: how a 🔔 device is listed in `agent-tower push devices`."""
    ua = user_agent or ""
    device = next((name for key, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                          ("Macintosh", "Mac"), ("Windows", "Windows"), ("Linux", "Linux"))
                   if key in ua), "Device")
    browser = next((name for key, name in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"),
                                           ("CriOS/", "Chrome"), ("Safari/", "Safari")) if key in ua), "")
    return f"{device} {browser}".strip()


def tower_push(action, body=None, label=None):
    """Run `agent-tower push <action>`: the push keys and devices live with the Tower, not here."""
    args = [TOWER, "push", action] + (["--label", label] if label else [])
    r = subprocess.run(args, input=json.dumps(body) if body is not None else "", capture_output=True, text=True,
                       timeout=30)
    if action == "key":
        return r.returncode == 0, {"key": r.stdout.strip()}
    try:
        return r.returncode == 0, json.loads(r.stdout)
    except ValueError:
        return False, {"error": (r.stderr or r.stdout).strip()[-300:] or "agent-tower push failed"}


def tower_confirm(action, request_id, answer=None):
    """A question for the user's phone (`agent-tower confirm`): its text for the page, or the page's signed answer."""
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{22}", request_id) or request_id.startswith("-"):
        return HTTPStatus.NOT_FOUND, {"error": "no such question"}
    try:
        r = subprocess.run([TOWER, "confirm", action, request_id], input=json.dumps(answer) if answer is not None else "",
                           capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Agent Tower unavailable"}
    return (HTTPStatus.OK if r.returncode == 0 else HTTPStatus.CONFLICT), data


CRON_ACTIONS = {"run": "queue", "pause": "pause", "unpause": "unpause", "remove": "rm", "save": "save",
                "next": "next", "peek": "peek"}


def tower_cron(action="list", name=None, job=None):
    """The Tower's cron jobs (`agent-tower cron list`) for the Tower control pane, or one of its actions. "run" is
    queued for the scheduler in the Tower home pane: this service runs outside tmux, so it cannot open tabs."""
    if action == "list":
        args, stdin = [TOWER, "cron", "list"], None
    elif action == "save" and isinstance(job, dict):
        args, stdin = [TOWER, "cron", "save"], json.dumps(job)
    elif action == "mute" and isinstance(job, dict) and isinstance(name, str) and name:
        args, stdin = [TOWER, "cron", "mute", name], json.dumps(job)   # {"key", "minutes", "change"}
    elif action in ("choose", "followup", "nudge") and isinstance(job, dict) and isinstance(name, str) and name:
        # a click on a suggested action: {"run": report at, "action": id, "text", "confirm"}; a follow-up: {"text"}
        args, stdin = [TOWER, "cron", action, name], json.dumps(job)
    elif action in CRON_ACTIONS and action != "save" and isinstance(name, str) and name:
        args, stdin = [TOWER, "cron", CRON_ACTIONS[action], name], None
    else:
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown cron action."}
    try:
        r = subprocess.run(args, input=stdin or "", capture_output=True, text=True, timeout=15)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "agent-tower cron is unavailable (an older Tower?)"}
    if action in ("list", "next", "peek"):
        return HTTPStatus.OK, data
    if action in ("choose", "followup", "nudge"):   # refused (stale, expired, taken) is an answer for the card, not an error
        return HTTPStatus.OK, {**tower_cron()[1], "choice": data}
    if not data.get("ok"):
        return HTTPStatus.BAD_REQUEST, data
    return HTTPStatus.OK, tower_cron()[1]


def agent_pane(session, window):
    """The tab's agent to talk to: the selected pane if an agent runs there, else the first one that has one."""
    tower_panes()
    info = pane_info()
    if not re.fullmatch(r"@[0-9]+", str(window or "")):
        return None
    rows = run_tmux("list-panes", "-t", f"={session}:{window}", "-F", "#{pane_active}\t#{pane_id}").splitlines()
    panes = [row.partition("\t")[2] for row in sorted(rows, key=lambda row: not row.startswith("1"))]
    return next((pane for pane in panes if info.get(pane, {}).get("state", "dead") != "dead"), None)


def tower_questions(action, set_id=None, pane=None, answers=None):
    """`agent-tower questions`: the list a session sent the user (show), what they did with it (send, resend,
    dismiss), or a request for one (request). The Tower decides; its `text` is shown to the user."""
    global _tower_cache
    if action == "request":
        args = ["request", pane]
    elif action in ("show", "send", "resend", "dismiss") and type(set_id) is int and set_id > 0:
        args = [action, str(set_id)] + (["--json"] if action == "show" else [])
    else:
        return HTTPStatus.BAD_REQUEST, {"text": "Unknown questions action."}
    try:
        r = subprocess.run([TOWER, "questions", *args], input=json.dumps({"answers": answers}), capture_output=True,
                           text=True, timeout=15)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"text": "Agent Tower did not answer. Your answers are still here."}
    _tower_cache = (0.0, _tower_cache[1])   # the next poll shows the tab without its dot
    return HTTPStatus.OK if data.get("ok") else HTTPStatus.CONFLICT, data


def tower_speech(speech_id):
    """`agent-tower speech show ID --json`: the text of a spoken reply, for the page to read aloud."""
    try:
        r = subprocess.run([TOWER, "speech", "show", str(speech_id), "--json"], capture_output=True, text=True,
                           timeout=10)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"text": "Agent Tower did not answer."}
    return (HTTPStatus.OK, data) if data.get("ok") else (HTTPStatus.NOT_FOUND, {"text": "That reply is gone."})


SPEECH_CLAIM_S = 120
_speech_claims: dict[int, tuple[str, float]] = {}


def claim_speech(speech_id, device, now=None):
    """(status, body) for POST /speech: only one of the user's open pages reads a reply aloud, the first to claim it.
    Pages the user touched lately claim at once, the others a little later (speech-panel.js), so it plays where they
    are. The same page may claim again (Replay)."""
    if type(speech_id) is not int or speech_id < 1 or not isinstance(device, str) or not re.fullmatch(r"[a-z0-9]{6,32}", device):
        return HTTPStatus.BAD_REQUEST, {"text": "Unknown spoken reply."}
    now = now or time.monotonic()
    for old in [k for k, (_, at) in _speech_claims.items() if now - at > SPEECH_CLAIM_S]:
        del _speech_claims[old]
    holder = _speech_claims.setdefault(speech_id, (device, now))[0]
    return HTTPStatus.OK, {"won": holder == device}


def tower_drafts(action, ids=None, text=None):
    """`agent-tower drafts`: the drafts a session put beside its terminal (show), and what the user did with one
    (stage or shorten with the edited text, done). The Tower decides; its `text` is shown to the user."""
    global _tower_cache
    if not isinstance(ids, list) or not ids or len(ids) > 40 or any(type(i) is not int or i < 1 for i in ids):
        return HTTPStatus.BAD_REQUEST, {"text": "Unknown draft."}
    if action == "show":
        args = ["show", *map(str, ids), "--json"]
    elif action in ("stage", "shorten", "done") and len(ids) == 1 and (action == "done" or isinstance(text, str)):
        args = [action, str(ids[0])]
    else:
        return HTTPStatus.BAD_REQUEST, {"text": "Unknown drafts action."}
    try:
        r = subprocess.run([TOWER, "drafts", *args], input=json.dumps({"text": text}), capture_output=True,
                           text=True, timeout=15)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"text": "Agent Tower did not answer. The draft is still here."}
    _tower_cache = (0.0, _tower_cache[1])   # the next poll shows the new state
    return HTTPStatus.OK if data.get("ok") else HTTPStatus.CONFLICT, data


def tower_dagu(action, panel):
    """The ✕ on a Dagu run that has ended (`agent-tower dagu dismiss`)."""
    global _tower_cache
    if action != "dismiss" or type(panel) is not int or panel <= 0:
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown action."}
    try:
        r = subprocess.run([TOWER, "dagu", "dismiss", str(panel)], capture_output=True, text=True, timeout=15)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Agent Tower did not answer."}
    _tower_cache = (0.0, _tower_cache[1])
    return HTTPStatus.OK if data.get("ok") else HTTPStatus.CONFLICT, data


TOWER_PARTS = {"home": ["home", "--json"], "system": ["system", "--json", "--offline"], "bird": ["bird", "--json"],
               "tokens": ["tokens", "--json"], "mcp": ["mcp-remote", "status", "--json"]}


def tower_info(part):
    """Tower control's other sections: the home pane's data (`agent-tower home --json`) or the System rows."""
    if part not in TOWER_PARTS:
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown part."}
    try:
        r = subprocess.run([TOWER, *TOWER_PARTS[part]], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": f"agent-tower {part} is unavailable (an older Tower?)"}
    return HTTPStatus.OK, {"rows": data} if part == "system" else data


MCP_ACTIONS = {"mcp-mode": "mode", "mcp-rotate": "rotate", "mcp-public": "public", "mcp-approve": "approve",
               "mcp-deny": "deny", "mcp-revoke": "revoke", "mcp-node": "node"}


def tower_mcp(action, value=""):
    """Tower control → MCP (`agent-tower mcp-remote`): the mode (act, read, off), a new token, the public address for
    Claude's connectors, a connector's sign-in approved or denied, a connection revoked, a Tailscale node set up."""
    if action not in MCP_ACTIONS:
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown action."}
    if action == "mcp-mode" and value not in ("act", "read", "off"):
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown mode."}
    if action in ("mcp-approve", "mcp-deny", "mcp-revoke") and not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", value):
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown id."}
    if action == "mcp-public" and value and not re.fullmatch(r"https://[A-Za-z0-9.-]+(/mcp)?/?", value):
        return HTTPStatus.BAD_REQUEST, {"error": "An https address, e.g. https://tower-mcp.example.ts.net"}
    if action == "mcp-node" and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}", value):
        return HTTPStatus.BAD_REQUEST, {"error": "A name of lowercase letters, digits and -, e.g. tower-mcp"}
    args = ([MCP_ACTIONS[action]] + ([] if action == "mcp-rotate" else [value])) if action != "mcp-node" \
        else ["node", "start", "--hostname", value]   # the setup runs on in the background; status shows it
    try:
        r = subprocess.run([TOWER, "mcp-remote", *args, "--json"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        data = json.loads(r.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "agent-tower mcp-remote is unavailable (an older Tower?)"}
    return (HTTPStatus.OK if data.get("ok") else HTTPStatus.BAD_REQUEST), data


def tower_mcp_bundle(url):
    """Tower control → MCP → Add to Claude Desktop: an MCP Bundle (.mcpb) for this tower's address, with the token."""
    if not re.fullmatch(r"https?://[^\s/?#]+/mcp", url or ""):
        return HTTPStatus.BAD_REQUEST, {"error": "Unknown address."}
    try:
        r = subprocess.run([TOWER, "mcp-remote", "bundle", "--url", url], capture_output=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        r = None
    if r is None or r.returncode != 0 or not r.stdout.startswith(b"PK"):
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "agent-tower mcp-remote bundle is unavailable (an older Tower?)"}
    return HTTPStatus.OK, r.stdout


UPDATE_LOG = Path.home() / ".local/share/agent-tower/update-button.log"
PLAN_FILE = Path.home() / ".local/share/agent-tower/update-plan.json"   # written by tower-update --plan
PLAN_LOG = PLAN_FILE.with_suffix(".log")
PLAN_EVERY_S = 10 * 60
UPDATE_REF = re.compile(r"latest|v\d+\.\d+\.\d+")   # what the Update button may run: releases only


def _running(pid_file, word):
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 0)
        return word in Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return False


def _spawn(args, log_file):
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with open(log_file, "w") as log:
        log.write(f"$ {' '.join(args)}\n")
        log.flush()
        proc = subprocess.Popen([shutil.which(args[0]) or args[0], *args[1:]], stdin=subprocess.DEVNULL,
                                stdout=log if log_file != PLAN_LOG else subprocess.DEVNULL, stderr=log,
                                start_new_session=True)   # survives the window bar an update restarts
    log_file.with_suffix(".pid").write_text(str(proc.pid))


# The web app (src/agent_tower/web.py, docs/web.md): while the start page is "web", the window bar keeps it running,
# detached like the update (it outlives a window bar restart); tower-update stops it when its code changed
# ("web-app", tower_update.py), and it is started again here.
TOWER_HOME = Path(os.environ.get("AGENT_TOWER_HOME") or Path.home() / ".local/share/agent-tower").expanduser()
WEB_SETTING = TOWER_HOME / "web-app.json"
WEB_LOG = Path(os.environ.get("TOWER_STATE") or Path.home() / ".local/share/browser-tmux") / "web-app.log"
WEB_APP_PATH = "/web/"


def web_start():
    try:
        return json.loads(WEB_SETTING.read_text()).get("start") == "web"
    except (OSError, ValueError, AttributeError):
        return False


class WebAppKeeper:
    EVERY_S = 10
    RETRY_S = 30   # a start that keeps failing (no OpenCode 2, a broken config) is retried this often, not every pass

    def __init__(self):
        self.started = 0.0

    def running(self):
        return _running(WEB_LOG.with_suffix(".pid"), b"server.mjs")

    def check(self):
        want, running = web_start(), self.running()
        if want and not running and time.monotonic() - self.started > self.RETRY_S:
            self.started = time.monotonic()
            _spawn(["agent-tower", "web", "serve", "--browser", str(ROOT)], WEB_LOG)
        elif not want and running:
            try:
                os.kill(int(WEB_LOG.with_suffix(".pid").read_text().strip()), signal.SIGTERM)
            except (OSError, ValueError):
                pass

    def run(self):
        while True:
            try:
                self.check()
            except Exception as error:   # never the window bar's end
                append_client_log(f"server: web app keeper: {error}")
            time.sleep(self.EVERY_S)

    def start(self):
        Thread(target=self.run, daemon=True).start()


web_keeper = WebAppKeeper()


def update_plan(refresh=False):
    """The last `tower-update --plan` (what runs, the code update with its changes, what waits for a new image),
    and whether a new one is being made. Starts one when it is older than PLAN_EVERY_S or older than the last
    update, so the page never waits on git or the registry."""
    try:
        data = json.loads(PLAN_FILE.read_text())
    except (OSError, ValueError):
        data = None
    checking = _running(PLAN_LOG.with_suffix(".pid"), b"tower-update")
    try:
        updated_at = UPDATE_LOG.stat().st_mtime
    except OSError:
        updated_at = 0
    stale = not data or refresh or time.time() - data.get("checked_at", 0) > PLAN_EVERY_S \
        or data.get("checked_at", 0) < updated_at
    if stale and not checking and shutil.which("tower-update") \
            and not _running(UPDATE_LOG.with_suffix(".pid"), b"tower-update"):
        _spawn(["tower-update", "--plan"], PLAN_LOG)
        checking = True
    return data, checking


def update_state(refresh=False):
    """Tower control's Tower card: the update plan, whether this machine has tower-update (towers in the image
    do), whether an update runs, and the last lines of the last one."""
    running = _running(UPDATE_LOG.with_suffix(".pid"), b"tower-update")
    try:
        lines = [line for line in UPDATE_LOG.read_text(errors="replace").splitlines() if line.strip()][-6:]
        at = UPDATE_LOG.stat().st_mtime
    except OSError:
        lines, at = [], None
    available = bool(shutil.which("tower-update"))
    plan, checking = update_plan(refresh) if available else (None, False)
    return {"available": available, "running": running, "log": lines, "at": at, "plan": plan, "checking": checking,
            "start": "web" if web_start() else "terminal", "web_running": web_keeper.running()}


def set_web_start(value):
    """Tower control's Start page: "web" (the web app at /web/) or "terminal"; the keeper starts or stops the app."""
    if value not in ("web", "terminal"):
        return HTTPStatus.BAD_REQUEST, {"error": "The start page is web or terminal."}
    WEB_SETTING.parent.mkdir(parents=True, exist_ok=True)
    new = WEB_SETTING.with_name(f".{WEB_SETTING.name}.{os.getpid()}")
    new.write_text(json.dumps({"start": value}) + "\n")
    new.replace(WEB_SETTING)
    web_keeper.started = 0.0   # start now, not after a failed try's wait
    Thread(target=web_keeper.check, daemon=True).start()
    return HTTPStatus.OK, update_state()


def start_update(ref="latest"):
    """Runs `tower-update <ref>` on its own (new session), so it survives the window bar it restarts. Only
    releases: `latest` updates to the newest one and follows releases from then on."""
    if not UPDATE_REF.fullmatch(ref or ""):
        return HTTPStatus.BAD_REQUEST, {"error": "Only latest or a release tag (vX.Y.Z)."}
    state = update_state()
    if not state["available"]:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "tower-update is not on this machine (only in the Tower image)."}
    if state["running"]:
        return HTTPStatus.CONFLICT, {**state, "error": "An update is already running."}
    _spawn(["tower-update", ref], UPDATE_LOG)
    return HTTPStatus.ACCEPTED, update_state()


def handler(default_session, origin):
    class WindowBar(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass

        def send(self, status, data, kind="application/json"):
            content = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Page-Version", page_version())
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path == "/" and web_start() and "terminal" not in parse_qs(url.query, keep_blank_values=True):
                # The start page is the web app; the terminal tower stays at /?terminal (its sidebar links there).
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", WEB_APP_PATH)   # a #tab= stays on: browsers keep it across a redirect
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            elif url.path == "/":
                self.send(HTTPStatus.OK, page(), "text/html")
                append_client_log(f"server: page {page_version()} loaded by {self.headers.get('User-Agent', '?')}")
            elif url.path == "/desktop/frame":
                try:
                    after = int(query.get("after", ["0"])[0])
                except ValueError:
                    after = 0
                seq, jpeg = desktop.frames.latest(after)
                if not seq:
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Desktop unavailable"})
                else:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpeg)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Frame", str(seq))
                    self.end_headers()
                    self.wfile.write(jpeg)
            elif url.path == "/desktop/region":
                try:
                    self.send(HTTPStatus.OK, dict(zip(("x", "y", "width", "height"), desktop.region())))
                except (subprocess.SubprocessError, OSError, ValueError):
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Desktop unavailable"})
            elif url.path == "/desktop/tabs":
                self.send(HTTPStatus.OK, chrome_layout())
            elif url.path == "/devices":
                self.send(HTTPStatus.OK, {"devices": devices.devices(), "adb": bool(devices.adb_path())})
            elif url.path == "/device/frame":
                self.device_frame(query)
            elif url.path == "/desktop/windows":
                self.send(HTTPStatus.OK, {"windows": desktop.windows()})
            elif url.path == "/desktop/workarea":
                try:
                    self.send(HTTPStatus.OK, dict(zip(("x", "y", "width", "height"), desktop.workarea())))
                except (subprocess.SubprocessError, OSError, ValueError):
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Desktop unavailable"})
            elif url.path == "/limits":   # the subscriptions' 5-hour and weekly use, any CLI that has them
                self.send(HTTPStatus.OK, {"limits": tower_usage().get("limits", [])})
            elif url.path == "/system-load":
                try:
                    by_tab = query.get("by") == ["tab"]
                    if "history" in query:
                        with load_history_lock:
                            self.send(HTTPStatus.OK, {"now": round(time.time()), "samples": list(load_history)})
                        return
                    self.send(HTTPStatus.OK, load_by_tab(resolve_session(query.get("session", [None])[0], default_session))
                              if by_tab else system_load())
                except (subprocess.SubprocessError, OSError, ValueError, KeyError):
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Load unavailable"})
            elif url.path == "/sw.js":
                self.send(HTTPStatus.OK, (ROOT / "sw.js").read_bytes(), "text/javascript")
            elif url.path == "/manifest.webmanifest":
                self.send(HTTPStatus.OK, json.dumps(MANIFEST).encode(), "application/manifest+json")
            elif url.path == "/push/key":
                try:
                    ok, data = tower_push("key")
                    self.send(HTTPStatus.OK if ok and data["key"] else HTTPStatus.SERVICE_UNAVAILABLE, data)
                except (subprocess.SubprocessError, OSError):
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Agent Tower unavailable"})
            elif url.path == "/push/confirm":
                self.send(HTTPStatus.OK, (ROOT / "confirm.html").read_bytes(), "text/html")
            elif url.path == "/push/confirm.json":
                self.send(*tower_confirm("show", query.get("id", [""])[0]))
            elif url.path in ("/icon-192.png", "/icon-badge.png"):   # Android shows SVG notification icons blank
                self.send(HTTPStatus.OK, (ROOT / url.path[1:]).read_bytes(), "image/png")
            elif url.path == "/icon.svg":
                self.send(HTTPStatus.OK, (ROOT / "icon.svg").read_bytes(), "image/svg+xml")
            elif url.path == "/signin-qr":
                panel = signin_of(query.get("pane", [""])[0])
                image = signin_qr(panel["url"]) if panel else None
                self.send(HTTPStatus.OK, image, "image/svg+xml") if image else self.send(HTTPStatus.NOT_FOUND, {})
            elif url.path == "/tmux-sessions":
                try:
                    names = sessions()
                    current = base_session(resolve_session(query.get("session", [None])[0], default_session))
                    spaces = session_workspaces()
                    mine = {name for name, space in spaces.items() if space == spaces.get(current, "")}
                    names = [name for name in names if base_session(name) in mine]
                    names = [name for name in names if name not in (PATROL_SESSION, SIGNIN_SESSION, OPENCODE_SPARES)]   # patrol runs', sign-ins' own
                    self.send(HTTPStatus.OK, {"sessions": [name for name in names if VIEW_SEP not in name],
                                              "views": [name for name in names if VIEW_SEP in name],
                                              "default": default_session, **session_attention(mine)})
                except (subprocess.SubprocessError, OSError):
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "tmux unavailable"})
            elif url.path == "/resume-sessions":
                try:
                    session = base_session(resolve_session(query.get("session", [None])[0], default_session))
                    self.send(HTTPStatus.OK, {"sessions": resume_sessions(session_workspaces().get(session, ""))})
                except OSError:
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Sessions unavailable"})
            elif url.path == "/boxes":
                self.send(HTTPStatus.OK, {"boxes": box_list(), "file": str(BOXES_FILE), "models": agent_models(),
                                               "default_agent": default_agent()})
            elif url.path == "/cron":
                self.send(*tower_cron())
            elif url.path == "/questions":
                set_id = query.get("id", [""])[0]
                self.send(*tower_questions("show", int(set_id) if re.fullmatch(r"[0-9]{1,12}", set_id) else None))
            elif url.path == "/drafts":
                ids = query.get("ids", [""])[0]
                self.send(*tower_drafts("show", [int(i) for i in ids.split(",")]
                                        if re.fullmatch(r"[0-9]{1,12}(,[0-9]{1,12}){0,39}", ids) else None))
            elif url.path == "/speech":
                speech_id = query.get("id", [""])[0]
                self.send(*(tower_speech(int(speech_id)) if re.fullmatch(r"[0-9]{1,12}", speech_id)
                            else (HTTPStatus.BAD_REQUEST, {"text": "Unknown spoken reply."})))
            elif url.path == "/score":
                hours = query.get("hours", ["24"])[0]
                data = score_state.answer(query.get("session", [""])[0], hours=int(hours) if hours.isdigit() else 24)
                if data is None:
                    self.send(HTTPStatus.NOT_FOUND, {"text": "No score for this session."})
                else:
                    self.send(HTTPStatus.OK, data)
            elif url.path == "/issue":   # hover cards (hover-refs.js): one issue or PR, or the repo prefixes
                ref = parse_qs(url.query, keep_blank_values=True).get("ref")
                self.send(*issue_info.answer(ref[0] if ref else None, more=query.get("more") == ["1"]))
            elif url.path in ("/hover-refs.js", "/hover-refs.css"):   # for pages outside this one (OpenCode's)
                self.send(HTTPStatus.OK, (ROOT / url.path[1:]).read_bytes(),
                          "text/javascript" if url.path.endswith(".js") else "text/css")
            elif url.path == "/tower" and query.get("part", [""])[0] == "mcp-bundle":   # Tower control → MCP
                status, data = tower_mcp_bundle(query.get("url", [""])[0])
                if status != HTTPStatus.OK:
                    self.send(status, data)
                    return
                self.send_response(status)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="agent-tower.mcpb"')
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            elif url.path == "/tower":
                part = query.get("part", [""])[0]
                self.send(*((HTTPStatus.OK, update_state("refresh" in query)) if part == "update"
                            else tower_info(part)))
            elif url.path == "/tmux-windows":
                ensure_trace_hooks()
                try:
                    session, missing = resolve_view(query.get("session", [None])[0], query.get("view", [None])[0],
                                                    default_session)
                    if "layout" in query:   # the panes of one tab, for the page's close buttons
                        self.send(HTTPStatus.OK, pane_layout(session, query["layout"][0]))
                        return
                    if "peek" in query:   # the last lines of every tab, for the phone's session grid
                        self.send(HTTPStatus.OK, peek(session))
                        return
                    viewing = query.get("viewing", ["0"])[0] == "1" and not missing
                    result = windows(session, viewing=viewing)
                    self.send(HTTPStatus.OK, with_view_tab(result, missing) if missing else result)
                except (subprocess.SubprocessError, OSError):
                    self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "tmux session unavailable"})
            else:
                self.send(HTTPStatus.NOT_FOUND, {})

        def origin_ok(self):
            """The request comes from our own page. "same-host" (the Docker image, where the published port isn't
            known inside) accepts an Origin naming the Host the request was sent to."""
            sent = self.headers.get("Origin")
            if origin == "same-host":
                host = self.headers.get("Host")
                return bool(sent and host) and sent in (f"http://{host}", f"https://{host}")
            return sent == origin

        def client_log(self):
            if not self.origin_ok():
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("Invalid length")
                lines = self.rfile.read(length).decode("utf-8", "replace")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            if parse_qs(urlsplit(self.path).query).get("trace") == ["1"]:
                tab_trace(lines)
            else:
                append_client_log(lines)
            self.send(HTTPStatus.OK, {})

        def do_POST(self):
            url = urlsplit(self.path)
            if url.path == "/paste-image":
                self.paste_image(parse_qs(url.query))
                return
            if url.path in ("/desktop/input", "/desktop/raise", "/desktop/tabs", "/desktop/close-window"):
                self.desktop_input({"/desktop/input": desktop.apply_input,
                                    "/desktop/raise": lambda event: desktop.raise_window(event.get("id")) or {},
                                    "/desktop/tabs": chrome_tab_action,
                                    "/desktop/close-window": close_chrome_window}[url.path])
                return
            if url.path == "/device/input":
                self.device_input(parse_qs(url.query))
                return
            if url.path == "/client-log":
                self.client_log()
                return
            if url.path == "/push/confirm":
                self.confirm_action()
                return
            if url.path in ("/push/subscribe", "/push/unsubscribe", "/push/test", "/push/button"):
                self.push_action(url.path.rsplit("/", 1)[1])
                return
            if url.path == "/cron":
                self.cron_action()
                return
            if url.path == "/questions":
                self.questions_action()
                return
            if url.path == "/drafts":
                self.drafts_action()
                return
            if url.path == "/speech":
                self.speech_action()
                return
            if url.path == "/dagu":
                self.dagu_action()
                return
            if url.path == "/signin":
                self.signin_action()
                return
            if url.path == "/tower":   # Tower control's Update button
                if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                    self.send(HTTPStatus.FORBIDDEN, {})
                    return
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)) or b"{}")
                except ValueError:
                    body = {}
                action = str(body.get("action") or "update")
                if action in MCP_ACTIONS:   # Tower control → MCP
                    self.send(*tower_mcp(action, str(body.get("mode") or body.get("value") or "")))
                elif action == "start-page":   # Tower control → Start page
                    self.send(*set_web_start(str(body.get("value") or "")))
                else:
                    self.send(*start_update(str(body.get("ref") or "latest")))
                return
            if self.path != "/tmux-windows":
                self.send(HTTPStatus.NOT_FOUND, {})
                return
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 32768:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            agent = self.headers.get("User-Agent", "")
            device = next((name for name in ("iPhone", "iPad", "Android", "Mac", "Windows", "Linux") if name in agent), "?")
            tab_trace(f"server request {payload.get('action', 'select')} window={payload.get('window')} "
                      f"session={payload.get('session')} quick={bool(payload.get('quick'))} device={device}")
            try:
                session, missing = resolve_view(payload.get("session"), payload.get("view"), default_session)
                if payload.get("action", "select") == "select" and missing:
                    status, result = select_for_missing_view(
                        missing, payload.get("window"), window_ids(session) if payload.get("quick") else windows(session))
                    self.send(status, {"selected": payload.get("window")} if payload.get("quick") and status == HTTPStatus.OK
                              else result)
                    return
                if payload.get("action") == "select" and payload.get("quick"):
                    self.send(*quick_select(session, payload.get("window")))
                    return
                with WINDOW_ACTION_LOCK:
                    status, result = apply_window_action(session, windows(session), payload)
                self.send(status, result)
            except (subprocess.SubprocessError, OSError):
                self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "tmux session unavailable"})

        def cron_action(self):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            self.send(*tower_cron(payload.get("action"), payload.get("name"), payload.get("job")))

        def questions_action(self):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 262144:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            action, pane = payload.get("action"), None
            if action == "show":
                action = None   # reading is GET
            if action == "request":
                try:
                    pane = agent_pane(resolve_session(payload.get("session"), default_session), payload.get("window"))
                except (subprocess.SubprocessError, OSError):
                    pass
                if pane is None:
                    self.send(HTTPStatus.CONFLICT, {"text": "No agent runs in this tab."})
                    return
            self.send(*tower_questions(action, payload.get("id"), pane, payload.get("answers")))

        def drafts_action(self):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 262144:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            action = payload.get("action")
            self.send(*tower_drafts(None if action == "show" else action, [payload.get("id")], payload.get("text")))

        def speech_action(self):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            self.send(*claim_speech(payload.get("id"), payload.get("device")))

        def signin_action(self):
            """The sign-in panel's buttons: paste (type the code into the sign-in's pane, then Enter) and cancel
            (Ctrl-C there). Only for a pane that shows a panel now; paste only where it asked for one."""
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            self.send(*signin_act(payload.get("action"), payload.get("pane"), payload.get("text")))

        def dagu_action(self):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            self.send(*tower_dagu(payload.get("action"), payload.get("id")))

        def confirm_action(self):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) or not isinstance(payload.get("answer"), dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            self.send(*tower_confirm("answer", payload.get("id"), payload["answer"]))

        def push_action(self, action):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    raise ValueError("Invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
                return
            try:
                label = None
                if action == "subscribe":
                    hint = payload.pop("device", None)   # the page knows an iPad; its user agent says Mac
                    label = hint if isinstance(hint, str) and re.fullmatch(r"[\w ]{1,40}", hint) \
                        else device_label(self.headers.get("User-Agent"))
                ok, data = tower_push(action, payload if action != "test" else None, label)
                if action == "button":   # a refused button is an answer for the user, not a failure here
                    ok = isinstance(data, dict) and "text" in data
                self.send(HTTPStatus.OK if ok else HTTPStatus.BAD_GATEWAY, data)
            except (subprocess.SubprocessError, OSError):
                self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Agent Tower unavailable"})

        def desktop_input(self, apply):
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("Invalid length")
                event = json.loads(self.rfile.read(length))
                if not isinstance(event, dict):
                    raise ValueError("Invalid payload")
                self.send(HTTPStatus.OK, apply(event))
            except (ValueError, UnicodeError):
                self.send(HTTPStatus.BAD_REQUEST, {})
            except (subprocess.SubprocessError, OSError):
                self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Desktop unavailable"})

        def device_frame(self, query):
            """The newest picture of one device's screen (devices.Stream); 204 while it hasn't changed."""
            device = devices.find(query.get("id", [""])[0])
            if not device:
                self.send(HTTPStatus.NOT_FOUND, {"error": "No such device online"})
                return
            try:
                after = int(query.get("after", ["0"])[0])
            except ValueError:
                after = 0
            seq, image, kind = devices.stream(device).latest(after)
            if not seq:
                self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Device screen unavailable"})
            elif seq <= after:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            else:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(image)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame", str(seq))
                self.end_headers()
                self.wfile.write(image)

        def device_input(self, query):
            """{"type": "tap" | "swipe" | "key" | "text", …} for one device (devices.input_command)."""
            if not self.origin_ok() or self.headers.get_content_type() != "application/json":
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            device = devices.find(query.get("id", [""])[0])
            if not device:
                self.send(HTTPStatus.NOT_FOUND, {"error": "No such device online"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384:
                    raise ValueError("Invalid length")
                event = json.loads(self.rfile.read(length))
                if not isinstance(event, dict):
                    raise ValueError("Invalid payload")
                self.send(HTTPStatus.OK, devices.apply_input(device, event))
            except (ValueError, UnicodeError) as error:
                self.send(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except (subprocess.SubprocessError, OSError):
                self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Device unavailable"})

        def paste_image(self, query):
            kind = self.headers.get_content_type()
            if not self.origin_ok() or kind not in IMAGE_TYPES:
                self.send(HTTPStatus.FORBIDDEN, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_IMAGE_BYTES:
                self.send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Images up to 20 MB can be pasted."})
                return
            data = self.rfile.read(length)
            try:
                if query.get("save", [None])[0] == "1":
                    # Only saved: the new-tab dialog puts the path into the prompt the agent starts on.
                    self.send(HTTPStatus.OK, {"path": str(save_image(data, kind))})
                    return
                session = resolve_session(query.get("session", [None])[0], default_session)
                self.send(HTTPStatus.OK, {"path": paste_image(session, data, kind)})
            except (subprocess.SubprocessError, OSError):
                self.send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Could not paste the image"})

    return WindowBar


if __name__ == "__main__":
    socket_name, session_name, expected_origin = sys.argv[1:]
    Path(socket_name).unlink(missing_ok=True)   # left over when the last run was killed; bind would fail forever
    owners.start()
    grouper.start()
    web_keeper.start()
    with ThreadingUnixStreamServer(socket_name, handler(session_name, expected_origin)) as server:
        server.daemon_threads = True
        server.serve_forever()
