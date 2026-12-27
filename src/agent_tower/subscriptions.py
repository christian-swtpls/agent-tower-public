"""Claude and Codex subscription usage for Tower control and the System tab.

Read-only and local: no tokens are sent anywhere.
- Claude: the plan comes from ~/.claude/.credentials.json (subscriptionType, rateLimitTier; never the tokens). Usage
  of the 5-hour and weekly limits comes from Claude Code itself: it hands `rate_limits` to the status line command,
  and `agent-tower statusline` (installed as the statusLine if none is set) saves them to claude-limits.json.
  So the numbers are as fresh as the last Claude turn on this machine.
- Codex: its session logs (~/.codex/sessions/**/rollout-*.jsonl) carry `rate_limits` on each token_count event; the
  newest one wins. The plan comes from the same event or from ~/.codex/auth.json's id token claims.
Collecting never raises: a part that fails becomes a row saying so.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path

HOME = Path.home()
BASE = HOME / ".local" / "share" / "agent-tower"
CLAUDE_LIMITS = "claude-limits.json"
WARN_PCT = 80
CODEX_SCAN_FILES = 20          # newest rollout files to look through
CODEX_TAIL_BYTES = 256 * 1024  # read only the end of each


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _pct(v) -> float | None:
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return None


def _ts(v) -> float | None:
    """A reset time as epoch seconds: accepts epoch seconds/ms or an ISO string."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000 if v > 1e12 else float(v)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _limit(name: str, pct, resets, window: str) -> dict | None:
    p = _pct(pct)
    if p is None:
        return None
    return {"name": name, "used_pct": round(p, 1), "resets_at": _ts(resets), "window": window}


# ------------------------------------------------------------------ claude ----

def tier_label(tier: str | None, sub: str | None) -> str:
    """'default_claude_max_5x' + 'team' -> 'Max 5x (team)'."""
    t = (tier or "").removeprefix("default_").removeprefix("claude_")
    nice = {"max_5x": "Max 5x", "max_20x": "Max 20x", "pro": "Pro", "": ""}.get(t, t.replace("_", " ").title())
    sub = (sub or "").strip()
    if nice and sub and sub.lower() not in nice.lower():
        return f"{nice} ({sub})"
    return nice or sub.title() or "unknown plan"


def save_claude_limits(payload: dict, base: Path = BASE, now: float | None = None) -> bool:
    """Called by `agent-tower statusline` with Claude Code's status line JSON. Writes only when rate_limits is there."""
    rl = payload.get("rate_limits")
    if not isinstance(rl, dict) or not rl:
        return False
    out = {"at": now or time.time(), "rate_limits": rl,
           "model": (payload.get("model") or {}).get("display_name") if isinstance(payload.get("model"), dict) else None}
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f".{CLAUDE_LIMITS}.{os.getpid()}"
    tmp.write_text(json.dumps(out))
    tmp.replace(base / CLAUDE_LIMITS)
    return True


CONTEXT_DIR = "context"   # <session id>.json per Claude session: Claude Code's own context use (the tab bar reads it)
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def save_claude_context(payload: dict, base: Path = BASE, now: float | None = None) -> bool:
    """Called by `agent-tower statusline`: keeps Claude Code's context_window.used_percentage per session, the number
    it compacts by. The tab bar's own estimate needs the model's window size, which a transcript does not say."""
    sid, window = payload.get("session_id"), payload.get("context_window")
    pct = _pct(window.get("used_percentage")) if isinstance(window, dict) else None
    if pct is None or not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        return False
    folder = base / CONTEXT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{sid}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"pct": pct, "at": now or time.time()}))
    tmp.replace(folder / f"{sid}.json")
    return True


def statusline_text(payload: dict) -> str:
    """The short line Claude Code shows under the prompt: model, context, 5h and weekly use."""
    parts = []
    model = payload.get("model")
    if isinstance(model, dict) and model.get("display_name"):
        parts.append(str(model["display_name"]))
    ctx = _pct((payload.get("context_window") or {}).get("used_percentage")
               if isinstance(payload.get("context_window"), dict) else None)
    if ctx is not None:
        parts.append(f"ctx {ctx:.0f}%")
    rl = payload.get("rate_limits") if isinstance(payload.get("rate_limits"), dict) else {}
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        p = _pct((rl.get(key) or {}).get("used_percentage") if isinstance(rl.get(key), dict) else None)
        if p is not None:
            parts.append(f"{label} {p:.0f}%")
    return " · ".join(parts)


def claude(home: Path = HOME, base: Path = BASE) -> dict:
    creds = (_read_json(home / ".claude" / ".credentials.json").get("claudeAiOauth") or {})
    if not creds:
        return {"name": "claude", "plan": None, "signed_in": False, "limits": [], "updated_at": None,
                "detail": "not signed in with a subscription"}
    plan = tier_label(creds.get("rateLimitTier"), creds.get("subscriptionType"))
    cache = _read_json(base / CLAUDE_LIMITS)
    rl = cache.get("rate_limits") or {}
    limits = [lim for lim in (
        _limit("5h", (rl.get("five_hour") or {}).get("used_percentage"), (rl.get("five_hour") or {}).get("resets_at"), "5 h"),
        _limit("week", (rl.get("seven_day") or {}).get("used_percentage"), (rl.get("seven_day") or {}).get("resets_at"), "7 d"),
        _limit("week Opus", (rl.get("seven_day_opus") or {}).get("used_percentage"),
               (rl.get("seven_day_opus") or {}).get("resets_at"), "7 d"),
    ) if lim]
    detail = None if limits else "usage shows after the next Claude turn (agent-tower statusline)"
    return {"name": "claude", "plan": plan, "signed_in": True, "limits": limits, "updated_at": cache.get("at"),
            "detail": detail}


# ------------------------------------------------------------------ codex ----

def _jwt_claims(token: str | None) -> dict:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:   # noqa: BLE001  a malformed token just means no plan
        return {}


def _codex_plan(home: Path) -> str | None:
    auth = _read_json(home / ".codex" / "auth.json")
    claims = _jwt_claims((auth.get("tokens") or {}).get("id_token"))
    info = claims.get("https://api.openai.com/auth") or {}
    return info.get("chatgpt_plan_type") or None


def _codex_signed_in(home: Path) -> bool:
    auth = _read_json(home / ".codex" / "auth.json")
    return bool(auth.get("tokens") or auth.get("OPENAI_API_KEY"))


def _tail_lines(path: Path) -> list[str]:
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - CODEX_TAIL_BYTES))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def _codex_latest(home: Path) -> tuple[dict, float] | None:
    """The newest rate_limits block in Codex's session logs, and when it was written (file mtime)."""
    root = home / ".codex" / "sessions"
    if not root.is_dir():
        return None
    files = []
    for p in root.rglob("*.jsonl"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            pass
    for mtime, path in sorted(files, reverse=True)[:CODEX_SCAN_FILES]:
        for line in reversed(_tail_lines(path)):
            if '"rate_limits"' not in line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else ev
            rl = payload.get("rate_limits") or (payload.get("info") or {}).get("rate_limits")
            if isinstance(rl, dict) and rl:
                return rl, _ts(ev.get("timestamp")) or mtime
    return None


def _window(minutes) -> str:
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return ""
    return f"{m // 1440} d" if m >= 1440 and m % 1440 == 0 else f"{m // 60} h" if m >= 60 else f"{m} min"


def codex_plan_label(plan: str | None) -> str | None:
    """'self_serve_business_prolite' -> 'Business', 'plus' -> 'Plus': the words a person would use."""
    words = [w for w in str(plan or "").lower().replace("-", "_").split("_") if w]
    for known in ("enterprise", "business", "team", "pro", "plus", "free", "edu"):
        if known in words:
            return known.title()
    return " ".join(words).title() or None


def codex(home: Path = HOME) -> dict:
    signed_in = _codex_signed_in(home)
    found = _codex_latest(home)
    if not signed_in and not found:
        return {"name": "codex", "plan": None, "signed_in": False, "limits": [], "updated_at": None,
                "detail": "not signed in"}
    limits, at, plan = [], None, _codex_plan(home)
    if found:
        rl, at = found
        plan = rl.get("plan_type") or plan
        for key, fallback in (("primary", "5h"), ("secondary", "week")):
            w = rl.get(key)
            if not isinstance(w, dict):
                continue
            win = _window(w.get("window_minutes"))
            name = {"5 h": "5h", "7 d": "week"}.get(win, win or fallback)
            resets = w.get("resets_at")
            if resets is None and w.get("resets_in_seconds") is not None and at:
                resets = at + float(w["resets_in_seconds"])
            lim = _limit(name, w.get("used_percent"), resets, win)
            if lim:
                limits.append(lim)
    detail = None if limits else "usage shows after the next Codex turn"
    return {"name": "codex", "plan": codex_plan_label(plan), "signed_in": signed_in or bool(found),
            "limits": limits, "updated_at": at, "detail": detail}


# ------------------------------------------------------------------ all ----

STALE_ANY_S = 24 * 3600   # a reading older than this says nothing about now, whatever its window


def _window_s(window: str) -> float | None:
    """'5 h' -> 18000, '7 d' -> 604800, '30 min' -> 1800."""
    try:
        n, unit = str(window).split()
        return float(n) * {"min": 60, "h": 3600, "d": 86400}[unit]
    except (ValueError, KeyError):
        return None


def staleness(lim: dict, read_at: float | None, now: float) -> str | None:
    """Why a bar is not live: "reset" (its window reset since the reading: the number is from before), "old" (read
    longer ago than its window, or than STALE_ANY_S), else None."""
    if lim.get("resets_at") and lim["resets_at"] < now:
        return "reset"
    if read_at:
        age = now - read_at
        span = _window_s(lim.get("window", ""))
        if age > STALE_ANY_S or (span and span < STALE_ANY_S and age > span):
            return "old"
    return None


def level(sub: dict, now: float) -> str:
    if not sub["signed_in"]:
        return "info"
    live = [lim for lim in sub["limits"] if not staleness(lim, sub.get("updated_at"), now)]
    return "warn" if any(lim["used_pct"] >= WARN_PCT for lim in live) else "ok"


def collect(home: Path = HOME, base: Path = BASE, now: float | None = None) -> list[dict]:
    now = now or time.time()
    out = []
    for name, fn in (("claude", lambda: claude(home, base)), ("codex", lambda: codex(home))):
        try:
            sub = fn()
        except Exception as e:   # noqa: BLE001  one broken part must not hide the other
            sub = {"name": name, "plan": None, "signed_in": False, "limits": [], "updated_at": None,
                   "detail": f"{type(e).__name__}: {e}"[:200]}
        for lim in sub["limits"]:
            lim["stale"] = staleness(lim, sub.get("updated_at"), now)
        sub["level"] = level(sub, now)
        out.append(sub)
    return out


def summary(sub: dict, now: float | None = None) -> str:
    """One line for the terminal System tab: 'Max 5x (team) · 5h 42% (resets 17:10) · week 18%'."""
    from datetime import datetime
    now = now or time.time()
    parts = [sub["plan"]] if sub.get("plan") else []
    for lim in sub["limits"]:
        if lim.get("stale") == "reset":
            parts.append(f"{lim['name']} reset")
            continue
        if lim.get("stale"):
            parts.append(f"{lim['name']} {lim['used_pct']:.0f}% (not live)")
            continue
        text = f"{lim['name']} {lim['used_pct']:.0f}%"
        if lim["resets_at"]:
            r = datetime.fromtimestamp(lim["resets_at"])
            text += f" (resets {r:%H:%M})" if lim["resets_at"] - now < 86400 else f" (resets {r:%a %H:%M})"
        parts.append(text)
    if sub.get("detail"):
        parts.append(sub["detail"])
    return " · ".join(parts)
