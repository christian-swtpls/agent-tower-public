"""The Tower's side panels inside OpenCode 2's own dock (opencode2_gui/): what they show for one session, and what the
user does there.

OpenCode's page draws the panels itself, from a GUI plugin (opencode2_gui/init.js). That plugin can't reach the Tower:
it calls the Tower's server plugin (opencode2_plugin.js) through OpenCode's RPC, which runs `agent-tower dock`:

  agent-tower dock state SESSION     -> {"ok", "questions", "drafts", "plan", "needs", "signins", "dagu", "score",
                                         "panes", "version"}, as JSON
  agent-tower dock act SESSION       -> {"ok", "text"}; the action as JSON on stdin:
      {"panel": "questions", "action": "send", "id": 12, "answers": [...]}   also resend, dismiss
      {"panel": "drafts", "action": "stage", "id": 7, "text": "..."}          also shorten, done
      {"panel": "signin", "action": "paste", "pane": "%3", "text": "CODE"}    also cancel
      {"panel": "dagu", "action": "dismiss", "id": 4}                         also log (+ "step": name), answer
                                                                              (+ "step": id), stop

A state call also marks the session as shown in the dock (seen()): the browser then leaves out its own HTML panels and
pills for that tab, which would show the same things twice. A page without the plugin enabled never asks, so it keeps
them.

The same Tower functions as the browser's HTML panels (questions.py, drafts.py, plan.py), so both stay one product.
An action is only taken for the session that asks: a set or draft of another session is refused.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from . import drafts, plan, questions, store, tabs

SEEN_S = 15                   # a page that asked this recently shows the panels itself (window_bar.dock_shown)
PANE = re.compile(r"%[0-9]{1,6}")
SIGNIN_TEXT = {"caption": 300, "code": 64, "hint": 300}   # as window_bar.SIGNIN_TEXT
PANE_LINES, PANE_COLS = 80, 160   # a mirrored side pane: its last lines, each cut to this width
# SGR -> the span's look in OpenCode's theme: red/green/yellow are meaning (the experiment pane's significance), dim is
# weak text, the rest stays the theme's text colour.
SGR_COLOR = {31: "status-danger", 91: "status-danger", 32: "status-success", 92: "status-success",
             33: "status-warning", 93: "status-warning", 90: "text-weak"}
SGR = re.compile(r"\x1b\[([0-9;]*)m")
OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-ln-z]")   # links and other escapes: dropped


def seen_dir(home: Path) -> Path:
    return Path(home) / "dock-seen"


def seen(home: Path, key: str, now: float | None = None) -> None:
    """This session's dock asked just now: its file's time, written at most every few seconds."""
    path = seen_dir(home) / key
    now = time.time() if now is None else now
    try:
        if now - path.stat().st_mtime < SEEN_S / 3:
            return
    except OSError:
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.touch()
        os.utime(path, (now, now))
    except OSError:
        pass


def shown(home: Path, now: float | None = None) -> set[str]:
    """The sessions whose dock asked within SEEN_S: their tabs leave out the HTML panels."""
    now = time.time() if now is None else now
    try:
        return {p.name for p in seen_dir(home).iterdir() if now - p.stat().st_mtime < SEEN_S}
    except OSError:
        return set()


def _questions(conn: sqlite3.Connection, key: str) -> dict | None:
    """The set the dock offers: the open one, else one whose answers could not be delivered."""
    offered = questions.by_session(conn).get(key)
    if not offered:
        return None
    s = questions.load(conn, offered["id"])
    return {"id": s["id"], "state": s["state"], "questions": s["questions"], "error": s["error"],
            "answered": [questions.answer_text(q, a) for q, a in zip(s["questions"], s["answers"])]
            if s["answers"] else None}


def _plan(conn: sqlite3.Connection, key: str) -> dict | None:
    v = plan.view(conn, key)
    if not v or not v["steps"]:
        return None
    return {k: v[k] for k in ("objective", "source", "revision", "done", "total", "worst", "needs_you")} | {
        "steps": [{k: s[k] for k in ("title", "status", "time", "note", "activity")} for s in v["steps"]]}


def _pane(conn: sqlite3.Connection, key: str) -> str | None:
    a = conn.execute("SELECT tmux_pane, ended_at FROM agents WHERE key=?", (key,)).fetchone()
    return a["tmux_pane"] if a and not a["ended_at"] and a["tmux_pane"] and PANE.fullmatch(a["tmux_pane"]) else None


def _agent_needs(conn: sqlite3.Connection, key: str) -> str | None:
    """What the agent itself said it waits for: its open blocker, else its waiting_for."""
    a = conn.execute("SELECT waiting_for FROM agents WHERE key=?", (key,)).fetchone()
    b = conn.execute("SELECT description FROM blockers WHERE agent_key=? AND resolved_at IS NULL ORDER BY id DESC LIMIT 1",
                     (key,)).fetchone()
    return (b["description"] if b else None) or (a["waiting_for"] if a else None) or None


def _needs(conn: sqlite3.Connection, key: str, asking: dict) -> str | None:
    """What the session waits for from the user: a pane of its tab that asks (@needs_you: a staged command, a sign-in),
    else its blocker, else what it said it waits for."""
    for text in asking.values():
        if text:
            return text
    return _agent_needs(conn, key)


def _signin(pane: str, raw: str) -> dict | None:
    """A pane's @signin (qr_panel.record) as the dock shows it, or None; as window_bar.signin_panel."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("url"), str) or not re.match(r"https?://", data["url"]):
        return None
    pid = data.get("pid")
    if isinstance(pid, int) and pid > 0 and not Path(f"/proc/{pid}").exists():
        return None
    out = {"pane": pane, "url": data["url"][:4096], "paste": data.get("paste") is True,
           "since": data["since"] if isinstance(data.get("since"), (int, float)) else 0}
    for k, limit in SIGNIN_TEXT.items():
        if isinstance(data.get(k), str) and data[k].strip():
            out[k] = " ".join(data[k].split())[:limit]
    out["qr"] = qr_lines(out["url"])
    return out


QR_QUIET = 2   # light modules around the code: the panel around it is dark


def qr_lines(url: str) -> list[str]:
    """The QR code of URL as text for OpenCode's dock, which shows no images: two module rows per line in half blocks,
    drawn light on the dark panel (a light character is a light module), with a light quiet zone. [] if too long."""
    from . import qrcode
    try:
        m = qrcode.matrix(url)
    except ValueError:
        return []
    n = len(m) + 2 * QR_QUIET
    light = [[True] * n for _ in range(QR_QUIET)] + \
            [[True] * QR_QUIET + [not x for x in row] + [True] * QR_QUIET for row in m] + \
            [[True] * n for _ in range(QR_QUIET + (n % 2))]
    glyph = {(True, True): "█", (True, False): "▀", (False, True): "▄", (False, False): " "}
    return ["".join(glyph[(top[x], bottom[x])] for x in range(n)) for top, bottom in zip(light[::2], light[1::2])]


def spans(line: str) -> list[dict]:
    """One terminal line with ANSI colours as the dock's rich-text segments: {"text", "color"?, "bold"?}."""
    out, look, at = [], {}, 0
    for m in SGR.finditer(line):
        if m.start() > at:
            out.append({"text": line[at:m.start()], **look})
        at = m.end()
        for code in (int(c) if c else 0 for c in m.group(1).split(";")):
            if code == 0:
                look = {}
            elif code == 1:
                look["bold"] = True
            elif code == 2:
                look["color"] = "text-weak"
            elif code in (22, 39):
                look.pop("bold" if code == 22 else "color", None)
            elif code in SGR_COLOR:
                look["color"] = SGR_COLOR[code]
    if at < len(line):
        out.append({"text": line[at:], **look})
    return [x for x in out if x["text"]]


def _mirror(pane: str, title: str) -> dict:
    """A side pane of the tab that asks to be shown in the dock (`tmux set -p @dock_title TITLE`, e.g. the experiment
    pane): what it shows now, its colours kept. A pane beside the agent is hidden behind OpenCode's page."""
    text = tabs.tmux("capture-pane", "-p", "-e", "-t", pane)
    lines = [OSC.sub("", l) for l in text.rstrip("\n").split("\n")][-PANE_LINES:]
    out = []
    for line in lines:
        segs, width = [], 0
        for seg in spans(line):
            room = PANE_COLS - width
            if room <= 0:
                break
            seg["text"] = seg["text"][:room]
            width += len(seg["text"])
            segs.append(seg)
        out.append(segs)
    while out and not out[-1]:
        out.pop()
    return {"pane": pane, "title": " ".join(title.split())[:60], "lines": out}


def _tab(pane: str | None) -> tuple[dict, list, list]:
    """The tab's panes that ask for the user ({pane: @needs_you}), its sign-ins and the side panes it shows in the dock,
    from tmux: the session's window, and sign-ins elsewhere that name it (one run out of sight)."""
    if not pane:
        return {}, [], []
    window = tabs.tmux("display", "-p", "-t", pane, "#{window_id}").strip()
    if not window:
        return {}, [], []
    asking, signins, mirrors, seen = {}, [], [], set()
    for row in tabs.tmux("list-panes", "-a", "-F",
                         "#{pane_id}\t#{window_id}\t#{@needs_you}\t#{@dock_title}\t#{@signin}").splitlines():
        p, w, text, title, raw = (row.split("\t", 4) + ["", "", "", ""])[:5]
        if p in seen:   # a window linked into several sessions (grouped tabs) is listed once per session
            continue
        seen.add(p)
        if w == window and title.strip() and p != pane:
            mirrors.append(_mirror(p, title))
        target = None
        if raw.strip():
            try:
                target = json.loads(raw).get("window")
            except (ValueError, AttributeError):
                target = None
        here = w == window
        if here and text.strip():
            asking[p] = " ".join(text.split())[:200]
        if raw.strip() and (target == window or (here and not target)):
            found = _signin(p, raw)
            if found:
                signins.append(found)
    return asking, one_per_url(signins), mirrors


def one_per_url(signins: list[dict]) -> list[dict]:
    """One sign-in per page: the same one started again (an earlier try still waiting) shows once, the newest, with the
    older panes in "also" (Cancel ends them all); as window_bar.one_per_url."""
    kept: dict[str, dict] = {}
    for s in sorted(signins, key=lambda s: s["since"], reverse=True):
        if s["url"] not in kept:
            kept[s["url"]] = {**s, "also": []}
        elif s["pane"] not in kept[s["url"]]["also"]:
            kept[s["url"]]["also"].append(s["pane"])
    return list(kept.values())


SCORE_TICKS = 288   # the dock's chart draws evenly spaced values: the step line, read every 5 min of 24 h
SCORE_RANGES_H = (1, 6, 24, 168)   # the range buttons, as the browser's score panel (score_state.RANGES_H)


def _score_round(hours: float) -> int:
    """How far the line's end is rounded down: about a tick, so the dock's state changes only when the line can."""
    return 60 if hours <= 6 else 300 if hours <= 24 else 1800


def _score_line(series: list, hours: float, now: float | None = None) -> dict | None:
    """The score's step line (score_state.series: [ts, total] at each change, a total holds until the next) read at
    even ticks over the last `hours` up to now, the end rounded down (_score_round)."""
    points = sorted((float(ts), v) for ts, v in series if isinstance(v, (int, float)))
    if not points:
        return None
    step = _score_round(hours)
    to = (time.time() if now is None else now) // step * step
    start = to - hours * 3600
    values, i, held = [], 0, points[0][1]
    for n in range(SCORE_TICKS + 1):
        at = start + (to - start) * n / SCORE_TICKS
        while i < len(points) and points[i][0] <= at:
            held = points[i][1]
            i += 1
        values.append(held)
    values[-1] = points[-1][1]   # now: also a change since the rounded end
    return {"from": int(start), "to": int(to), "values": values}


def _score(key: str) -> dict | None:
    """The session score (browser/score_state.py), when its project writes one; none without the browser's files."""
    browser = Path(__file__).resolve().parents[2] / "browser"
    if not (browser / "score_state.py").exists():
        return None
    sys.path.insert(0, str(browser))
    try:
        import score_state
        data = score_state.answer(key)
        week = score_state.answer(key, hours=max(SCORE_RANGES_H)) if data else None
    except Exception:   # another project's file: never the dock's failure
        return None
    finally:
        sys.path.remove(str(browser))
    if not data:
        return None
    return {"total": data["total"], "delta24h": data["delta24h"], "beat": data["beat"], "idle": data["idle"],
            # one line per range button, all read from the longest range's changes
            "lines": {str(h): _score_line((week or {}).get("series") or [], h) for h in SCORE_RANGES_H},
            "groups": [{"title": g["title"], "cards": [{k: c.get(k) for k in ("name", "url", "score", "next", "hint",
                                                                                 "waiting", "low")} for c in g["cards"]]}
                       for g in data["groups"]]}


def _dagu(home: Path, key: str) -> list[dict]:
    from . import dagu
    try:
        # newest first: the run that just started (or ended) on top, older ones below
        runs = list(reversed(dagu.by_session(home).get(key) or []))
    except (sqlite3.Error, OSError):
        return []
    out = []
    for r in runs:
        row = {"id": r["id"], "name": dagu.name_of(r["dag"], r["params"]), "state": r["state"], "done": r["done"],
               "total": r["total"], "step": r["step"], "path": r["path"],
               "ended": r["state"] in dagu.ENDED, "superseded": r.get("superseded", False), "steps": [],
               "question": None}
        if r["run"]:
            try:   # the run step by step: Dagu restarts or is busy, and the row says what the watcher last saw
                row.update({k: v for k, v in dagu.detail(home, r["dag"], r["run"], r["state"]).items() if k in ("steps", "question")})
            except (OSError, ValueError, KeyError):
                pass
        out.append(row)
    return out


# ---------------------------------------------------------------- My Chrome (OpenCode Browse)
# The Chrome on the user's own computer, through the browse extension there and browse's relay in the tower
# (docs/opencode.md, "Your own Chrome"). One relay for the whole tower, so every session's panel shows the same.

BROWSE_STORE = "https://chromewebstore.google.com/detail/opencode-browse/mfnicocicmmlkpjnaffgihfjhdgjkdjg"
BROWSE_CODE_S = 600            # `browse pair`: a code works once, within 10 minutes
BROWSE_CODE = re.compile(r"Pairing code:\s*([A-Z0-9]{4}-[A-Z0-9]{4})")
BROWSE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")   # a tab's or browser's id, as browse prints them
BROWSE_TABS = 20


def _browse_bin() -> str | None:
    import shutil
    if os.environ.get("TOWER_BROWSE", "on") == "off":
        return None
    return shutil.which("browse")


def _browse_run(*args: str, timeout: float = 5) -> tuple[int, str]:
    import subprocess
    exe = _browse_bin()
    if not exe:
        return 127, ""
    try:
        done = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "OPENCODE_BROWSER_AUTO_UPDATE": "off", "OPENCODE_BROWSER_NO_OPEN": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return done.returncode, done.stdout + done.stderr


def _browse_address() -> str | None:
    """Where the user's browser reaches the relay, "<host's tailnet name>:<published port>": TOWER_BROWSE_ADDRESS, else
    the first line of ~/.config/agent-tower/browse-address (settable without restarting OpenCode)."""
    found = os.environ.get("TOWER_BROWSE_ADDRESS", "").strip()
    if not found:
        try:
            found = (Path.home() / ".config/agent-tower/browse-address").read_text().strip().splitlines()[0]
        except (OSError, IndexError):
            found = ""
    return found[:200] or None


def _pairing_file(home: Path) -> Path:
    return Path(home) / "browse-pairing.json"


def _short(text, limit: int = 120) -> str:
    return " ".join(str(text or "").split())[:limit]


def _browse(home: Path | None) -> dict | None:
    """What the My Chrome panel shows: is the relay up, which browsers are connected, the agents' tabs and the ones the
    user lent, and a pairing code still in force. None without browse (the panel isn't offered)."""
    if not _browse_bin():
        return None
    code, out = _browse_run("status", "--json")
    try:
        status = json.loads(out) if code == 0 else None
    except ValueError:
        status = None
    if not isinstance(status, dict):
        out = {"relay": False, "connected": False, "browsers": [], "tabs": [], "pairing": None,
               "address": _browse_address(), "store": BROWSE_STORE}
        return out | {"problems": browse_problems(out)}
    ext = status.get("extension") if isinstance(status.get("extension"), dict) else {}
    browsers = []
    for b in ext.get("browsers") or []:
        if isinstance(b, dict):
            bid = str(b.get("id") or b.get("name") or "")
            browsers.append({"id": bid if BROWSE_ID.fullmatch(bid) else "",
                             "name": _short(b.get("name") or b.get("browser") or b.get("profile") or bid or "Browser", 60),
                             "connected": b.get("connected") is not False})
    tabs = []
    for t in (status.get("tabs") or [])[:BROWSE_TABS]:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("tab") if t.get("tab") is not None else t.get("id", ""))
        handoff = t.get("handoff")
        tabs.append({"id": tid if BROWSE_ID.fullmatch(tid) else "", "title": _short(t.get("title") or t.get("url") or "Tab", 80),
                     "url": _short(t.get("url"), 200), "lent": bool(t.get("lent")), "busy": bool(t.get("busy")),
                     "handoff": _short(handoff.get("message") if isinstance(handoff, dict) else handoff, 200) or None
                     if handoff else None})
    connected = bool(ext.get("connected") or ext.get("browserConnected") or status.get("connected"))
    pairing = None
    try:
        saved = json.loads(_pairing_file(home).read_text()) if home else None
        # until it expires, or a browser more than when it was made has connected (it was used)
        if isinstance(saved, dict) and saved.get("expires", 0) > time.time() and len(browsers) <= saved.get("was", 0):
            # minutes left, not a clock time: OpenCode runs in the tower's time zone, not the user's
            pairing = {"code": saved["code"], "expires": int(saved["expires"]),
                       "minutes": max(1, int(-((time.time() - saved["expires"]) // 60)))}
    except (OSError, ValueError, KeyError):
        pass
    try:   # the relay's port: the same outside, which the setup steps name
        port = int(str((status.get("relay") or {}).get("endpoint", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, AttributeError):
        port = None
    out = {"relay": True, "port": port, "connected": connected,
           "state": _short(ext.get("pairingState") or status.get("pairingState"), 40),
           "browsers": browsers, "tabs": tabs, "pairing": pairing, "address": _browse_address(), "store": BROWSE_STORE,
           "versions": {"relay": _short((status.get("relay") or {}).get("version"), 20) or None,
                        "extension": _short(ext.get("version"), 20) or None},
           "compatible": ext.get("protocolCompatible") is not False,
           "next_step": _short(ext.get("nextStep") or status.get("nextStep"), 300) or None}
    return out | {"problems": browse_problems(out)}


BROWSE_LOG_BYTES = 65536
BROWSE_REJECT_S = 3600          # a refused pairing this recent is worth saying


def _browse_log() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(state) / "browse/logs/relay.log"


def _last_rejection(now: float | None = None) -> dict | None:
    """The relay's latest refused pairing, when no pairing or connection came after it and it is recent."""
    from datetime import datetime
    try:
        with _browse_log().open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - BROWSE_LOG_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        stamp, _, rest = line.partition(" ")
        if rest.startswith(("extension.paired", "extension.connected")):
            return None
        if rest.startswith("extension.rejected"):
            try:
                at = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
            if (time.time() if now is None else now) - at > BROWSE_REJECT_S:
                return None
            reason = re.search(r'reason="([^"]*)"', rest)
            return {"at": at, "reason": reason.group(1) if reason else "refused"}
    return None


def browse_problems(b: dict, now: float | None = None) -> list[str]:
    """What stands between the user's Chrome and the agents, each with its fix, for the panel and `doctor --browse`."""
    out = []
    if not b.get("relay"):
        out.append("browse's relay isn't running in the tower: start it (`browse serve`; the image's entrypoint does "
                   "unless TOWER_BROWSE=off) and see ~/.local/state/browse/logs/relay.log.")
        return out
    address, port = b.get("address"), b.get("port")
    outside = address.rsplit(":", 1)[-1] if address and ":" in address else None
    if outside and port and outside != str(port):
        out.append(f"The address uses port {outside} but the relay listens on {port}: the extension's pairing proof "
                   f"names the port it connects to, so every code is refused. Publish and forward {port} on the host "
                   f"(the same port outside and in) and set the address to …:{port}.")
    if not address:
        out.append("No relay address set: put \"<host's tailnet name>:<port>\" in ~/.config/agent-tower/browse-address "
                   "(or TOWER_BROWSE_ADDRESS in the tower's env file).")
    if b.get("compatible") is False:
        v = b.get("versions") or {}
        out.append(f"Your extension ({v.get('extension') or '?'}) and the tower's browse ({v.get('relay') or '?'}) don't "
                   f"speak the same version: {b.get('next_step') or 'update the older side'}")
    refused = _last_rejection(now)
    if refused and not b.get("connected"):
        when = time.strftime("%H:%M UTC", time.gmtime(refused["at"]))
        hint = " Check that the host forwards the same port the relay listens on." if "code" in refused["reason"] else ""
        out.append(f"The relay refused your Chrome at {when}: {refused['reason']}.{hint}")
    return out


def browse_act(home: Path | None, action: dict) -> dict:
    """The My Chrome panel's buttons: pair (a one-time code), cancel (forget it here), show (bring a tab that waits for
    the user to the front), close (an agent tab, or all of them), takeback (a lent tab goes back to the user, which
    is what closing it does) and unpair (a browser)."""
    what = action.get("action")
    if not _browse_bin():
        return {"ok": False, "text": "browse isn't installed in this tower."}
    if what == "pair":
        code, out = _browse_run("pair", "--wait-seconds", "0")
        found = BROWSE_CODE.search(out)
        if not found:
            return {"ok": False, "text": _short(out, 200) or "browse didn't give a pairing code."}
        was = len((_browse(None) or {}).get("browsers") or [])
        if home:
            path = _pairing_file(home)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"code": found.group(1), "expires": time.time() + BROWSE_CODE_S, "was": was}))
        return {"ok": True, "text": "Enter the code in the extension.", "code": found.group(1)}
    if what == "cancel":
        if home:
            _pairing_file(home).unlink(missing_ok=True)
        return {"ok": True, "text": "Code put away (it expires by itself)."}
    target = action.get("id")
    if what == "close" and target == "all":
        ids = [t["id"] for t in (_browse(home) or {}).get("tabs", []) if t["id"] and not t["lent"]]
        if not ids:
            return {"ok": True, "text": "No agent tabs open."}
        code, out = _browse_run("tabs", "--json", json.dumps({"action": "close", "tabs": ids}))
        return {"ok": code == 0, "text": "Agent tabs closed." if code == 0 else _short(out, 200)}
    if not isinstance(target, str) or not BROWSE_ID.fullmatch(target):
        return {"ok": False, "text": "Unknown tab or browser."}
    if what == "show":
        code, out = _browse_run("show", target)
        return {"ok": code == 0, "text": "Brought to the front in your Chrome." if code == 0 else _short(out, 200)}
    if what in ("close", "takeback"):
        code, out = _browse_run("tabs", "--json", json.dumps({"action": "close", "tab": target}))
        done = "Given back to you." if what == "takeback" else "Tab closed."
        return {"ok": code == 0, "text": done if code == 0 else _short(out, 200)}
    if what == "unpair":
        code, out = _browse_run("pair", "--revoke", target)
        return {"ok": code == 0, "text": "Unpaired." if code == 0 else _short(out, 200)}
    return {"ok": False, "text": "Unknown action."}


def state(conn: sqlite3.Connection, key: str, home: Path | None = None) -> dict:
    pane = _pane(conn, key)
    asking, signins, mirrors = _tab(pane)
    out = {"ok": True, "session": key, "questions": _questions(conn, key),
           "drafts": [drafts.public(d) for d in drafts.open_drafts(conn, key)],
           "plan": _plan(conn, key), "planning": plan.planning_on(conn, key), "needs": _needs(conn, key, asking),
           "needs_pane": any(asking.values()), "agent_needs": _agent_needs(conn, key), "signins": signins,
           "dagu": _dagu(home, key) if home else [], "score": _score(key), "panes": mirrors,
           "browse": _browse(home)}
    # The page redraws only when this changes.
    out["version"] = hashlib.sha1(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return out


def act(conn: sqlite3.Connection, key: str, action: dict, *, spawn=None, home: Path | None = None) -> dict:
    if not isinstance(action, dict):
        return {"ok": False, "text": "Unknown action."}
    panel, what, item = action.get("panel"), action.get("action"), action.get("id")
    if panel == "signin":
        return signin_act(conn, key, action)
    if panel == "dagu":
        return dagu_act(conn, home, key, action) if home else {"ok": False, "text": "Unknown action."}
    if panel == "plan":
        return plan_act(conn, key, what, action.get("need"))
    if panel == "browse":
        return browse_act(home, action)
    if type(item) is not int or item < 1:
        return {"ok": False, "text": "Unknown item."}
    if panel == "questions":
        s = questions.load(conn, item)
        if s is None or s["session_key"] != key:
            return {"ok": False, "gone": True, "text": "These questions are not this session's."}
        if what == "send":
            return questions.send(conn, item, action.get("answers"), spawn=spawn)
        if what == "resend":
            return questions.resend(conn, item, spawn=spawn)
        if what == "dismiss":
            return questions.dismiss(conn, item)
    elif panel == "drafts":
        d = drafts.load(conn, item)
        if d is None or d["session_key"] != key:
            return {"ok": False, "gone": True, "text": "This draft is not this session's."}
        if what in ("stage", "shorten"):
            return drafts.stage(conn, item, action.get("text"), shorten=what == "shorten", spawn=spawn)
        if what == "done":
            return drafts.done(conn, item)
    return {"ok": False, "text": "Unknown action."}


def signin_act(conn: sqlite3.Connection, key: str, action: dict) -> dict:
    """Paste a code into this session's sign-in, or cancel it (Ctrl-C), as the browser's sign-in panel does."""
    pane = action.get("pane")
    if not isinstance(pane, str) or not PANE.fullmatch(pane):
        return {"ok": False, "text": "Unknown sign-in."}
    found = next((s for s in _tab(_pane(conn, key))[1] if s["pane"] == pane), None)   # only this tab's
    if not found:
        return {"ok": False, "gone": True, "text": "This sign-in has ended."}
    if action.get("action") == "cancel":
        for each in [pane, *found.get("also", [])]:
            tabs.tmux("send-keys", "-t", each, "C-c")
        return {"ok": True, "text": "Sign-in cancelled."}
    if action.get("action") != "paste":
        return {"ok": False, "text": "Unknown action."}
    if not found["paste"]:
        return {"ok": False, "text": "This sign-in doesn't read a pasted code."}
    text = action.get("text")
    code = "".join(text.split()) if isinstance(text, str) else ""   # a long code wraps over lines on its page
    if not 0 < len(code) <= 8192 or any(ord(ch) < 32 or ord(ch) == 127 for ch in code):
        return {"ok": False, "text": "That doesn't look like a code: paste it again."}
    tabs.tmux("send-keys", "-t", pane, "-l", code)
    tabs.tmux("send-keys", "-t", pane, "Enter")
    return {"ok": True, "text": "Code sent, checking…"}


NEEDS_DONE = ("The user marked this as done in the Plan panel: \"{need}\". It no longer shows as waiting on them. "
              "Carry on, or ask them if something is still missing.")


def done_need(conn: sqlite3.Connection, key: str, need: str) -> bool:
    """Clear exactly what the card showed: the newest open blocker with that text, and waiting_for only if it still
    says that (resume cleared every blocker, unseen). False if it changed meanwhile. A tab left with no open blocker
    is no longer 'blocked', also when the agent only reported the status."""
    now = time.time()
    with store.tx(conn):
        if _agent_needs(conn, key) != need:
            return False
        b = conn.execute("SELECT id FROM blockers WHERE agent_key=? AND resolved_at IS NULL AND description=? "
                         "ORDER BY id DESC LIMIT 1", (key, need)).fetchone()
        if b:
            conn.execute("UPDATE blockers SET resolved_at=?, resolution=? WHERE id=?",
                         (now, "the user marked it done in the Plan panel", b["id"]))
        conn.execute("UPDATE agents SET waiting_for=NULL WHERE key=? AND waiting_for=?", (key, need))
        if not conn.execute("SELECT 1 FROM blockers WHERE agent_key=? AND resolved_at IS NULL", (key,)).fetchone():
            conn.execute("UPDATE agents SET reported_status='working' WHERE key=? AND reported_status='blocked'", (key,))
        store._mcp_event(conn, key, "agent_resume", "the user marked it done in the Plan panel", {"need": need}, now)
    return True


PLANNING_ON = ("The user turned planning on for this session in its Plan panel: send your whole step list now with "
               "agent_status_update(plan=[...]) and keep it current while you work.")


def plan_act(conn: sqlite3.Connection, key: str, what, shown=None) -> dict:
    """The Plan panel's Start planning / Stop planning. Starting tells the agent (a Tower message, delivered once it is
    idle) to send its steps; stopping drops the list it had, and the agent learns at its next plan that it was not kept."""
    from . import messages
    if what not in ("start", "stop", "done"):
        return {"ok": False, "text": "Unknown action."}
    if not conn.execute("SELECT 1 FROM agents WHERE key=?", (key,)).fetchone():
        return {"ok": False, "text": "Unknown session."}
    if what == "done":   # the "Needs you" card: what the agent waited for is done; the agent hears it
        need = _agent_needs(conn, key)
        if not need:
            return {"ok": False, "gone": True, "text": "Nothing waits on you from the agent (a pane of this tab may still ask)."}
        if shown is not None and shown != need:   # the agent changed it after the card was drawn: not what they saw
            return {"ok": False, "gone": True, "text": "That changed meanwhile: the card shows what it waits for now."}
        if not done_need(conn, key, need):
            return {"ok": False, "gone": True, "text": "That changed meanwhile: the card shows what it waits for now."}
        messages._add(conn, None, "Plan panel", None, key, key, NEEDS_DONE.format(need=need[:300]), time.time())
        messages._spawn(key)
        return {"ok": True, "text": "Done: the agent hears it once it is idle."}
    on = what == "start"
    plan.set_planning(conn, key, on)
    if not on:
        conn.execute("DELETE FROM plans WHERE agent_key=?", (key,))
        return {"ok": True, "text": "Planning is off for this session."}
    messages._add(conn, None, "Plan panel", None, key, key, PLANNING_ON, time.time())
    messages._spawn(key)
    return {"ok": True, "text": "Planning is on: the agent sends its steps once it is idle."}


def dagu_act(conn: sqlite3.Connection, home: Path, key: str, action: dict) -> dict:
    """A run of this session: put away (one that ended), a step's log, the OK to a plain question, stop.

    Only from the user's click in the panel, as in the HTML panel: an agent never answers a run's question (a
    convention, not a lock: whoever reaches Dagu's API can)."""
    from . import dagu
    item, what = action.get("id"), action.get("action", "dismiss")
    row = None
    if type(item) is int and item >= 1:
        row = next((r for r in dagu.by_session(home).get(key) or [] if r["id"] == item), None)
    if row is None:
        return {"ok": False, "gone": True, "text": "This run is not this session's."}
    if what == "dismiss":
        with closing(dagu.store_in(home)) as own:
            r = dagu.dismiss(conn, own, item)
        return {"ok": r.get("ok", False), "text": r.get("error") or "Run put away."}
    if not row["run"]:
        return {"ok": False, "text": "This workflow has no run yet."}
    try:
        steps = dagu.detail(home, row["dag"], row["run"], row["state"])
        if what == "log":
            step = next((x for x in steps["steps"] if x["name"] == action.get("step")), None)
            if step is None:
                return {"ok": False, "text": "No such step in this run."}
            if step["state"] == "not_started":
                return {"ok": True, "log": "", "text": "Not started yet."}
            return {"ok": True, "log": dagu.step_log(row["dag"], row["run"], step["name"]), "text": ""}
        if what == "answer":
            q = steps["question"]
            if not q or q["step"] != action.get("step"):
                return {"ok": False, "gone": True, "text": "This question is no longer open."}
            if not q["plain"]:
                return {"ok": False, "text": "It has fields to fill in: answer it in Dagu's page."}
            if not q["ready"]:
                return {"ok": False, "text": "Another step still runs: Dagu takes the answer once it is done."}
            dagu.answer(row["dag"], row["run"], q["step"], q.get("kind", "task"))
            return {"ok": True, "text": "Sent. It goes on…"}
        if what == "stop":
            if row["state"] in dagu.ENDED:
                return {"ok": False, "text": "This run has ended."}
            dagu.stop(row["dag"], row["run"])
            return {"ok": True, "text": "Stopping…"}
    except (OSError, ValueError, KeyError) as error:   # HTTPError is an OSError
        return {"ok": False, "text": f"Dagu: {error}"}
    return {"ok": False, "text": "Unknown action."}


def cli(cfg, args) -> int:
    from . import db
    conn = db.connect(cfg.db)
    if args.action == "state":
        result = state(conn, args.session, cfg.home)
        seen(cfg.home, args.session)
    else:
        try:
            action = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            action = None
        result = act(conn, args.session, action, home=cfg.home)
    print(json.dumps(result))
    return 0 if result.get("ok") else 1
