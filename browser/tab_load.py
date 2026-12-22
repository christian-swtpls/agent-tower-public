"""What each tmux tab uses of the machine's CPU and RAM, and which folders fill the disk (/system-load?by=tab).

CPU and RAM: every process counts for the tab whose pane it descends from. One that lost its parent (a dev server left
behind by a finished shell) is matched by the TMUX_PANE it inherited. The shared Chrome gets its own row, since every
agent uses it. RAM is the private and shared-memory part of each process (PSS, so shared pages are split between their
users), without file pages the kernel can drop. What no row explains is "everything else", so the rows add up to the
meter in the bar.

Disk has no owner per tab, so it is listed per folder: the checkouts and worktrees of the repos the tabs work in, and
the usual cache folders, each with the tabs that have a process in it right now. `du` is slow, so a background thread
measures, and sizes are kept for FOLDER_KEEP_S.
"""
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import tab_owners

PROC = Path("/proc")
SAMPLE_S = 0.3         # the first CPU reading waits this long for something to compare with
SAMPLE_KEEP_S = 1.0    # pages asking within this time share one reading
BASELINE_MAX_S = 30.0  # an older reading would average over too long a time
FOLDER_KEEP_S = 600.0
WORKTREES_KEEP_S = 60.0
DU_TIMEOUT_S = 180
HERTZ = os.sysconf("SC_CLK_TCK")
CHROME_PORT = urlsplit(tab_owners.CDP).port
CHROME_FLAG = re.compile(rf"--remote-debugging-port={CHROME_PORT}(?!\d)")
TOWER_HOME = Path(os.environ.get("AGENT_TOWER_HOME") or Path.home() / ".local/share/agent-tower")
DAGU_RUN = re.compile(r"\bdagu\b.*\bstart\b.*--run-id=([\w-]+)")


def cpu_total():
    """(busy, total) jiffies of the machine since boot."""
    fields = [int(v) for v in (PROC / "stat").read_text().split("\n", 1)[0].split()[1:9]]
    return sum(fields) - fields[3] - fields[4], sum(fields)   # without idle and iowait


def processes():
    """pid -> (parent pid, start time, CPU jiffies)."""
    found = {}
    for entry in os.listdir(PROC):
        if not entry.isdigit():
            continue
        try:
            fields = (PROC / entry / "stat").read_text().rpartition(")")[2].split()
            found[int(entry)] = (int(fields[1]), int(fields[19]), int(fields[11]) + int(fields[12]))
        except (OSError, ValueError, IndexError):
            continue   # it just ended
    return found


def memory_kb(pid):
    """RAM the process holds itself, without droppable file pages; 0 when it ended or is not ours to read."""
    try:
        text = (PROC / str(pid) / "smaps_rollup").read_text()
    except OSError:
        return 0
    return sum(int(v) for v in re.findall(r"^Pss_(?:Anon|Shmem):\s+(\d+) kB", text, re.M))


def command_line(pid):
    try:
        return (PROC / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def inherited_pane(pid, server):
    """The pane a process was started in, from its environment; only if that was this tmux server."""
    try:
        env = dict(part.split(b"=", 1) for part in (PROC / str(pid) / "environ").read_bytes().split(b"\0") if b"=" in part)
    except OSError:
        return None
    parts = env.get(b"TMUX", b"").split(b",")
    if len(parts) < 3 or parts[-2].decode("utf-8", "replace") != str(server):
        return None
    return env.get(b"TMUX_PANE", b"").decode("utf-8", "replace") or None


def dagu_panes(procs, home=TOWER_HOME):
    """pid -> tmux pane of the session that started that Dagu run (`agent-tower dagu open --start`).

    Dagu's server starts every run, so a run descends from no pane and has no TMUX_PANE: without this a workflow's
    tests and builds land in "everything else". The run id is on the `dagu start` command line; dagu.db knows the
    session, tower.db its pane."""
    runs = {}
    for pid in procs:
        if m := DAGU_RUN.search(command_line(pid)):
            runs[pid] = m.group(1)
    if not runs:
        return {}
    try:
        with sqlite3.connect(f"file:{home / 'dagu.db'}?mode=ro", uri=True, timeout=1) as d, \
                sqlite3.connect(f"file:{home / 'tower.db'}?mode=ro", uri=True, timeout=1) as t:
            marks = ",".join("?" * len(runs))
            session = dict(d.execute(f"SELECT run_id, session_key FROM dagu_panels WHERE run_id IN ({marks})",
                                     list(set(runs.values()))).fetchall())
            keys = list(set(session.values()))
            pane = dict(t.execute(f"SELECT key, tmux_pane FROM agents WHERE key IN ({','.join('?' * len(keys))})",
                                  keys).fetchall()) if keys else {}
    except sqlite3.Error:
        return {}
    return {pid: pane.get(session.get(run)) for pid, run in runs.items() if pane.get(session.get(run))}


def working_dir(pid):
    try:
        return os.readlink(PROC / str(pid) / "cwd")
    except OSError:
        return None


def assign(procs, pane_pids, chrome, orphan_pane):
    """pid -> window id, "chrome" or None, by the nearest ancestor that is a pane or the shared Chrome.

    `pane_pids`: pane's first pid -> window id; `orphan_pane(pid)`: the window of a process outside every pane."""
    owner = {pid: window for pid, window in pane_pids.items() if pid in procs}
    owner.update({pid: "chrome" for pid in chrome})

    def of(pid):
        path = []
        while pid in procs and pid not in owner and pid not in path:
            path.append(pid)
            pid = procs[pid][0]
        result = owner.get(pid)
        for each in reversed(path):   # from the top down: what an orphan started follows it
            result = result or orphan_pane(each)
            owner[each] = result
        return result

    return {pid: of(pid) for pid in procs}


_lock = threading.Lock()
_baseline = None   # (monotonic time, machine jiffies, processes) of the last reading
_reading = None    # (monotonic time, its result)


def usage(panes, server):
    """{"rows": {window id | "chrome" | None: {"cpu", "mem_kb"}}, "busy": machine CPU %, "dirs": {window id: {cwd}}}.

    `panes`: [(window id, pane id, pid)]."""
    global _baseline, _reading
    with _lock:
        if _reading and time.monotonic() - _reading[0] < SAMPLE_KEEP_S:
            return _reading[1]
        before = _baseline
        if not before or time.monotonic() - before[0] > BASELINE_MAX_S:
            before = (time.monotonic(), cpu_total(), processes())
            time.sleep(SAMPLE_S)
        machine, procs = cpu_total(), processes()
        _baseline = (time.monotonic(), machine, procs)
        elapsed = max(1, machine[1] - before[1][1])   # jiffies of all cores together, so a row's % is of the machine
        by_pane = {pane: window for window, pane, _ in panes}
        chrome = {pid for pid in procs if CHROME_FLAG.search(command_line(pid)) and "--type=" not in command_line(pid)}
        runs = dagu_panes(procs)
        owner = assign(procs, {pid: window for window, _, pid in panes}, chrome,
                       lambda pid: by_pane.get(inherited_pane(pid, server) or runs.get(pid)))
        rows, dirs = {}, {}
        for pid, (_, start, jiffies) in procs.items():
            row = rows.setdefault(owner[pid], {"cpu": 0.0, "mem_kb": 0})
            was = before[2].get(pid)
            # A process that started since the last reading used all its time in between.
            row["cpu"] += 100 * max(0, jiffies - (was[2] if was and was[1] == start else 0)) / elapsed
            row["mem_kb"] += memory_kb(pid)
            if owner[pid] not in (None, "chrome") and (cwd := working_dir(pid)):
                dirs.setdefault(owner[pid], set()).add(cwd)
        result = {"rows": rows, "busy": 100 * (machine[0] - before[1][0]) / elapsed, "dirs": dirs}
        _reading = (time.monotonic(), result)
        return result


# ---- disk ------------------------------------------------------------------------------------------------------------

def cache_folders():
    home = Path.home()
    return [str(p) for p in (home / ".cache", home / ".npm", home / ".claude", home / ".local/share",
                             Path(tempfile.gettempdir())) if p.is_dir()]


def repo_top(path):
    """The checkout or worktree `path` lies in, or None."""
    at = Path(path)
    for folder in (at, *at.parents):
        if (folder / ".git").exists():
            return str(folder)
    return None


_worktrees: dict[str, tuple[float, list[str]]] = {}


def worktrees(top):
    """Every checkout of the repo at `top`, itself included."""
    kept = _worktrees.get(top)
    if kept and time.monotonic() - kept[0] < WORKTREES_KEEP_S:
        return kept[1]
    try:
        out = subprocess.run(["git", "-C", top, "worktree", "list", "--porcelain"], capture_output=True, text=True,
                             timeout=5, check=True).stdout
        found = [line[9:] for line in out.splitlines() if line.startswith("worktree ") and os.path.isdir(line[9:])]
    except (OSError, subprocess.SubprocessError):
        found = [top]
    _worktrees[top] = (time.monotonic(), found)
    return found


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def measure(folder, others):
    """Size in kB of `folder` on its own filesystem, without the listed folders inside it; None when du fails."""
    nested = [re.sub(r"([*?\[\\])", r"\\\1", other) for other in others if other != folder and inside(other, folder)]
    skip = [f"--exclude={path}" for path in nested]
    try:
        out = subprocess.run(["nice", "-n", "19", "du", "-skx", *skip, "--", folder], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, timeout=DU_TIMEOUT_S).stdout
        return int(out.split()[0])   # du also exits 1 when one file was unreadable or went away
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


_sizes: dict[str, tuple[float, int | None]] = {}   # folder -> (when, kB)
_measuring: threading.Thread | None = None
_sizes_lock = threading.Lock()


def _measure_all(todo, listed):
    for folder in todo:
        _sizes[folder] = (time.monotonic(), measure(folder, listed))


def folders(dirs):
    """({"path", "kb", "cache", "windows"} per folder, largest first; whether sizes are still being measured)."""
    global _measuring
    caches = cache_folders()
    tops = {top for cwds in dirs.values() for cwd in cwds if (top := repo_top(cwd))}
    checkouts = {tree for top in tops for tree in worktrees(top)}
    listed = sorted(checkouts | set(caches))
    with _sizes_lock:
        now = time.monotonic()
        todo = [f for f in listed if f not in _sizes or now - _sizes[f][0] > FOLDER_KEEP_S]
        if todo and not (_measuring and _measuring.is_alive()):
            _measuring = threading.Thread(target=_measure_all, args=(todo, listed), daemon=True)
            _measuring.start()
    users = {}
    for window, cwds in dirs.items():
        for cwd in cwds:
            home = max((f for f in listed if inside(cwd, f)), key=len, default=None)
            if home:
                users.setdefault(home, set()).add(window)
    rows = [{"path": f, "kb": _sizes[f][1], "cache": f in caches and f not in checkouts,
             "windows": sorted(users.get(f, ()))} for f in listed if f in _sizes and _sizes[f][1] is not None]
    return sorted(rows, key=lambda row: -row["kb"]), any(f not in _sizes for f in listed)
