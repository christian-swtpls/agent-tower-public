"""The session score of a scored agent session, for the Score panel (score-panel.js, `GET /score`).

A hook in another repo writes one JSON state file per Claude session, `<score dir>/<session_id>.json`. The score dir
and the card links come from the tower's config.toml, so nothing workspace-specific lives here:

    [score]
    dir = "~/.local/state/my-objective"           # default: $XDG_STATE_HOME (else ~/.local/state)/tower-score
    repos = { app = "my-org/my-app" }             # card ref "app#12" -> my-app #12, "app-pr#12" -> my-app PR #12
 Keys used here: `cards` ({ref: {score, col, next, hint,
waiting, dropped}}), `trajectory` ([[unix_ts, ref, score], ...]), `ref` (the current card), `beat`, `idle_steps`,
`tab`, `skip`. Files ending `.score.json` are another thing and never read.

Session total = sum of the card scores (null counts 0) - idle_steps - 10 while there is a current card and no beat.
Everything here is a pure function of the file and of `now`, so tests feed it tmp files.
"""
import json
import os
import re
import time
import tomllib
from pathlib import Path

DAY_S = 24 * 3600
NO_BEAT_PENALTY = 10
KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")   # a session id: never a path
WORKING_COLS = ("Building", "Backlog", "", None)
STOP_SCORE = 100   # a card at its stop below this is not finished
GROUPS = ("Working", "At its stop", "Waiting")

CONFIG = Path.home() / ".config/agent-tower/config.toml"
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

_cache: dict[str, tuple[float, object]] = {}   # path -> (mtime_ns, parsed)


def config():
    """The config.toml's [score] table; {} when the file, the table or the TOML is missing or broken."""
    try:
        mtime = CONFIG.stat().st_mtime_ns
        hit = _cache.get(str(CONFIG))
        if hit and hit[0] == mtime:
            return hit[1]
        table = tomllib.loads(CONFIG.read_text()).get("score")
    except (OSError, ValueError):
        return {}
    table = table if isinstance(table, dict) else {}
    _cache[str(CONFIG)] = (mtime, table)
    return table


def state_dir():
    configured = config().get("dir")
    if isinstance(configured, str) and configured:
        return Path(configured).expanduser()
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "tower-score"


def load(key):
    """The session's state dict, or None: no such file, broken JSON, not an object, no `cards`, or `skip` set."""
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        return None
    path = state_dir() / f"{key}.json"
    try:
        mtime = path.stat().st_mtime_ns
        hit = _cache.get(str(path))
        if hit and hit[0] == mtime:
            return hit[1]
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or not isinstance(state.get("cards"), dict) or state.get("skip"):
        state = None
    if len(_cache) > 200:
        _cache.clear()
    _cache[str(path)] = (mtime, state)
    return state


# The v1 bridge to the planned generic objectives (docs/objectives.md on PR #95, not merged): a card ref like
# "app#12" names a GitHub issue of the repo that [score].repos maps "app" to. Generic objectives will carry their own
# name and url, and this one function goes away.
def card_ref(ref):
    """(display name, url) of a card ref; a ref with no configured repo shows as itself with no link."""
    m = re.fullmatch(r"([A-Za-z0-9_.]+(?:-[A-Za-z0-9_.]+)*?)(-pr)?#([0-9]+)", ref) if isinstance(ref, str) else None
    repos = config().get("repos")
    full = repos.get(m[1]) if m and isinstance(repos, dict) else None
    if not isinstance(full, str) or not REPO_RE.fullmatch(full):
        return str(ref), None
    name = full.split("/")[1]
    if m[2]:   # a promotion: the PR that was put on staging
        return f"{name} PR #{m[3]}", f"https://github.com/{full}/pull/{m[3]}"
    return f"{name} #{m[3]}", f"https://github.com/{full}/issues/{m[3]}"


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def penalty(state):
    idle = _num(state.get("idle_steps")) or 0
    return idle + (NO_BEAT_PENALTY if state.get("ref") and not state.get("beat") else 0)


def total(state):
    cards = state["cards"]
    return int(sum((_num(c.get("score")) or 0) - (_num(c.get("base")) or 0) for c in cards.values() if isinstance(c, dict))
               - penalty(state))   # base: a restarted tab's inherited card counts only what it gains


def _points(state):
    """The trajectory as sorted (ts, ref, score) with broken rows dropped, and only the cards the session still
    has: a card it dropped (a gatekeeper's old issue claims) would keep counting in the chart but not in the total."""
    rows = []
    cards = state.get("cards") if isinstance(state.get("cards"), dict) else None
    for row in state.get("trajectory") or ():
        if cards is not None and isinstance(row, (list, tuple)) and len(row) == 3 and row[1] not in cards:
            continue
        if isinstance(row, (list, tuple)) and len(row) == 3 and _num(row[0]) is not None and isinstance(row[1], str) \
                and (_num(row[2]) is not None or row[2] is None):
            base = _num(((cards or {}).get(row[1]) or {}).get("base")) if isinstance((cards or {}).get(row[1]), dict) else None
            rows.append((row[0], row[1], (row[2] or 0) - (base or 0)))
    return sorted(rows, key=lambda r: r[0])


def series(state, now, window=DAY_S, marks=None):
    """[[ts, session total], ...] oldest first: the value at the window start, then one point per change inside it.
    The trajectory knows card scores only, so the idle and no-beat penalties of now are taken off every point: the
    last point is the total shown. `marks`, a list, gets one entry per point: what made it ({"name", "score"} of the
    card whose change it was; None for the window start)."""
    start = now - window
    latest: dict[str, float] = {}
    # A card with no trajectory row (carried over from an earlier session, whose rows were cut) counts as it stands
    # now over the whole window: otherwise the chart ends below the total shown above it.
    seen = {ref for _, ref, _ in _points(state)}
    for ref, card in (state.get("cards") or {}).items():
        if ref not in seen and isinstance(card, dict):
            latest[ref] = (_num(card.get("score")) or 0) - (_num(card.get("base")) or 0)
    out = []
    rest = []
    for ts, ref, score in _points(state):
        if ts <= start:
            latest[ref] = score
        else:
            rest.append((ts, ref, score))
    off = penalty(state)
    out.append([int(start), int(sum(latest.values()) - off)])
    why = [None]
    for ts, ref, score in rest:
        if ts > now:
            break
        latest[ref] = score
        value = int(sum(latest.values()) - off)
        mark = {"name": card_ref(ref)[0], "score": score}
        if out[-1][0] == int(ts) and len(out) > 1:   # several cards changed in the same second: one point
            out[-1][1] = value
            why[-1] = mark
        else:
            out.append([int(ts), value])
            why.append(mark)
    keep = [i for i, p in enumerate(out) if i == 0 or p[1] != out[i - 1][1]]   # a change back to the same total is no point
    if marks is not None:
        marks.extend(why[i] for i in keep)
    return [out[i] for i in keep]


def group_of(card):
    col = card.get("col")
    # Which board columns mean "waiting" is the scorer's business: it sets `waiting` on those cards.
    if card.get("dropped") or card.get("waiting"):
        return "Waiting"
    return "Working" if col in WORKING_COLS else "At its stop"


RANGES_H = (1, 6, 24, 168)   # the panel's range buttons, in hours


def compute(state, now=None, tab=None, hours=24):
    """The /score answer for a loaded state."""
    now = time.time() if now is None else now
    points = _points(state)
    history: dict[str, list] = {}
    for ts, ref, score in points:
        history.setdefault(ref, []).append([int(ts), score])
    groups = {title: [] for title in GROUPS}
    for ref, card in state["cards"].items():
        if not isinstance(card, dict):
            continue
        score = _num(card.get("score"))
        title = group_of(card)
        name, url = card_ref(ref)
        low = score is not None and (score < 0 or (title == "At its stop" and score < STOP_SCORE))
        groups[title].append({"ref": ref, "name": name, "url": url, "score": score, "col": card.get("col"),
                              "next": card.get("next"), "hint": card.get("hint"), "waiting": card.get("waiting") or None,
                              "low": low, "history": history.get(ref, [])})
    hours = hours if hours in RANGES_H else 24
    marks: list = []
    line = series(state, now, hours * 3600, marks)
    last = None
    if points:
        at, ref, score = points[-1]
        last = {"at": int(at), "name": card_ref(ref)[0], "score": score}
    now_total = total(state)
    return {"total": now_total, "delta24h": now_total - line[0][1], "hours": hours, "marks": marks,
            "beat": bool(state.get("beat")),
            "idle": int(_num(state.get("idle_steps")) or 0), "tab": tab or state.get("tab"), "series": line,
            "groups": [{"title": t, "cards": groups[t]} for t in GROUPS if groups[t]], "last": last}


def answer(key, now=None, tab=None, hours=24):
    """compute() for a session key, or None when there is no usable state file. `hours`: the line's range."""
    state = load(key)
    return None if state is None else compute(state, now, tab, hours)


def chip(key):
    """What the tab carries for the chip: {session, total}, or None when the session is not scored."""
    state = load(key)
    return None if state is None else {"session": key, "total": total(state)}
