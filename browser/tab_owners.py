"""Which agent opened each page of the shared Chrome.

Chrome never records which DevTools client opened a page, but agent-tower's hooks log every chrome-devtools call (and
every `tower-link`) with its start and end. A thread polls Chrome's page list once a second and notes when each page
first shows up; a page that showed up while one session's Chrome call was running belongs to that session. Two
sessions at once: the page's URL decides, else it is marked unsure. No call running: you opened it. Pages that were
already open when the service started stay unknown. Owners are kept in a small JSON file, so they survive restarts.

Two surer signals come first. `tower-link` (every session's BROWSER, so also links Claude Code opens itself, such as
artifact previews) writes the page it opened, with its pane and session, to link-owners.jsonl next to that file: that
owner wins. A popup or sign-in window opened from a page takes that page's owner (Chrome's openerId).

When a tmux tab closes, the pages its panes opened are closed too (close_for_panes), including pages whose owner is
only decided after the tab is gone. That holds however the tab went away (the menu, an agent exiting, `exit`, a
killed window): each poll notes the live tmux panes, and a pane seen alive that is gone counts as closed.

Two more rules keep agents' tabs from piling up (pages the user opened are never touched):
  * a cap: each tab a session opens beyond AGENT_TAB_CAP closes that session's oldest one
  * a lifetime: a session's tabs close once it ended (exit, /clear) or has not used Chrome for AGENT_TAB_IDLE_S
"""
import html
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import cdp
from urllib.parse import urlsplit

CDP = os.environ.get("BROWSER_TMUX_CDP", "http://127.0.0.1:9222")
POLL_S = 1.0
SLACK_S = 2.5      # a page can show up this long after its call ended (one poll, plus hook lag)
SETTLE_S = 60.0    # a page waits at most this long for a still-running call to end
LOOKBACK_S = 900   # calls that started this long before a page showed up can still own it
CLOSED_KEEP_S = SETTLE_S + 30   # how long a closed tab's panes still claim pages whose owner is undecided
TARGET_ID = re.compile(r"[0-9A-F]{32}")


def _env_number(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


AGENT_TAB_CAP = int(_env_number("BROWSER_TMUX_AGENT_TAB_CAP", 3))              # 0: no cap
AGENT_TAB_IDLE_S = _env_number("BROWSER_TMUX_AGENT_TAB_IDLE_H", 4) * 3600       # 0: tabs never expire
LIFETIME_EVERY_S = 60.0
CLOSE_RETRY_S = 15.0   # a page closed by a rule is not closed again for this long (Chrome may lag)


def chrome_pages():
    """Chrome's open pages (not workers or extensions): [{"id", "url", "title"}].

    /json/list HTML-escapes titles ("what&#39;s"); they are unescaped here, as the window bar shows them as text."""
    with urllib.request.urlopen(CDP + "/json/list", timeout=2) as response:
        return [{"id": item["id"], "url": item.get("url", ""), "title": html.unescape(item.get("title") or "")}
                for item in json.load(response) if item.get("type") == "page" and "id" in item]


def chrome_command(command, target):
    """activate or close one page."""
    with urllib.request.urlopen(f"{CDP}/json/{command}/{target}", timeout=3):
        pass


def close_page(target):
    """Close one page; one that is already gone is skipped."""
    try:
        chrome_command("close", target)
    except OSError:
        pass


def chrome_openers():
    """Page id -> id of the page that opened it, for pages Chrome knows an opener of."""
    return {target["targetId"]: target["openerId"] for target in cdp.targets()
            if target.get("type") == "page" and target.get("openerId")}


def read_links(path):
    """Owners tower-link wrote, page id -> {"session", "pane", "link": True}; later lines win, bad lines skipped.

    `link` marks pages opened for the user (sign-ins, links from a pane): the cap and the lifetime rule skip them."""
    found = {}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and TARGET_ID.fullmatch(str(item.get("id", ""))) and item.get("pane"):
            found[item["id"]] = {"session": item.get("session") or None, "pane": str(item["pane"]), "link": True}
    return found


def _same_page(called, seen):
    """The call named this page: same host and path, ignoring the query (sign-in redirects add their own)."""
    if not called or not seen:
        return False
    a, b = urlsplit(called), urlsplit(seen)
    return a.netloc.lower() == b.netloc.lower() and a.path.rstrip("/") == b.path.rstrip("/")


def decide(page, calls, now):
    """Owner of `page` ({"seen", "url"}) from the Chrome calls, or None to decide later.

    Returns {"session", "pane"}, {"unsure": [panes…]}, or "you"."""
    seen = page["seen"]
    during = [call for call in calls
              if call["start"] - 0.5 <= seen and (call["end"] is None or seen <= call["end"] + SLACK_S)]
    if any(call["end"] is None for call in during) and now - seen < SETTLE_S:
        return None   # a call is still running: wait for it to end
    if now - seen < SLACK_S:
        return None   # its call's hook may not be logged yet
    owners = {call["session"]: call for call in during}
    if not owners:
        return "you"
    if len(owners) > 1:
        named = {call["session"]: call for call in during if _same_page(call["url"], page["url"])}
        if len(named) == 1:
            owners = named
        else:
            return {"unsure": sorted({call["pane"] for call in owners.values() if call["pane"]})}
    call = next(iter(owners.values()))
    return {"session": call["session"], "pane": call["pane"]}


def tmux_panes():
    """Every live tmux pane id, or None when tmux can't be asked (then nothing counts as gone)."""
    try:
        out = subprocess.run(["tmux", "list-panes", "-a", "-F", "#{pane_id}"], capture_output=True, text=True,
                             timeout=2, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return set(out.split()) or None


class Owners:
    def __init__(self, state_file, tower, pages=chrome_pages, clock=time.time, close=close_page,
                 openers=None, link_log=None, live_panes=tmux_panes, cap=None, idle_s=None):
        self.state_file, self.tower, self.pages, self.clock, self.close = Path(state_file), tower, pages, clock, close
        self.cap = AGENT_TAB_CAP if cap is None else cap
        self.idle_s = AGENT_TAB_IDLE_S if idle_s is None else idle_s
        self.ruled = {}          # page id -> when a rule last closed it
        self.capped = None       # page ids the cap has counted (None until the first poll: those never count)
        self.lifetime_at = 0.0
        self.live_panes = live_panes
        self.alive = set()    # panes seen alive at the last poll; one missing later closed with its tab
        self.openers = openers   # None: ask Chrome (chrome_openers)
        self.link_log = Path(link_log) if link_log else self.state_file.parent / "link-owners.jsonl"
        self.links, self.links_stamp = {}, None
        self.lock = threading.Lock()
        self.closed = {}      # pane id of a closed tmux tab -> until when its undecided pages are still closed
        self.known = {}       # page id -> {"seen": time or None, "url", "title", "owner"}
        self.started = False
        try:
            saved = json.loads(self.state_file.read_text())
            self.saved = {key: value for key, value in saved.items() if TARGET_ID.fullmatch(key)}
        except (OSError, ValueError, AttributeError):
            self.saved = {}

    def calls(self, since):
        try:
            out = subprocess.run([self.tower, "browser-calls", "--since", str(since)], capture_output=True,
                                 text=True, timeout=5, check=True).stdout
            return [call for call in json.loads(out) if isinstance(call, dict) and "start" in call]
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    def poll(self):
        current = self.pages()
        now = self.clock()
        changed = False
        with self.lock:
            ids = {page["id"] for page in current}
            for page in current:
                entry = self.known.get(page["id"])
                if entry is None:
                    # Pages already open when the service started keep a saved owner, or stay unknown.
                    entry = self.saved.get(page["id"]) or {"seen": now if self.started else None, "owner": None}
                    self.known[page["id"]] = entry
                    changed = True
                entry["url"], entry["title"] = page["url"], page["title"]
            for gone in set(self.known) - ids:
                del self.known[gone]
                changed = True
            self.started = True
        if self._apply_links():
            changed = True
        with self.lock:
            pending = {key: entry for key, entry in self.known.items() if entry["owner"] is None and entry["seen"]}
        if pending:
            changed = self._apply_openers(pending) or changed
            pending = [entry for entry in pending.values() if entry["owner"] is None]
        if pending:
            calls = self.calls(min(entry["seen"] for entry in pending) - LOOKBACK_S)
            if calls is not None:
                with self.lock:
                    for entry in pending:
                        owner = decide(entry, calls, now)
                        if owner is not None:
                            entry["owner"] = owner
                            changed = True
        self._note_gone_panes(now)
        doomed = []
        with self.lock:
            self.closed = {pane: until for pane, until in self.closed.items() if until > now}
            if self.closed:
                doomed = [key for key, entry in self.known.items() if self._closed_owner(entry["owner"])]
        for key in doomed:
            self.close(key)
        for key in self._over_cap(now) + self._finished(now):
            self.ruled[key] = now
            self.close(key)
        if changed:
            self.save()

    def _agent_pages(self, now):
        """{session: [(seen, page id)]} of pages one session opened, minus those a rule closed a moment ago."""
        self.ruled = {key: at for key, at in self.ruled.items() if now - at < CLOSE_RETRY_S}
        by = {}
        with self.lock:
            for key, entry in self.known.items():
                owner = entry["owner"]
                if isinstance(owner, dict) and owner.get("session") and "unsure" not in owner \
                        and not owner.get("link") and key not in self.ruled:
                    by.setdefault(owner["session"], []).append((entry["seen"] or 0.0, key))
        return by

    def _over_cap(self, now):
        """Each tab a session opens beyond `cap` closes that session's oldest one, one for one.

        Tabs open when the service started (or the rule was switched on) don't count as opened, so an agent already
        over the cap is never swept mid-task; it shrinks as it opens new ones."""
        if self.cap <= 0:
            return []
        by = self._agent_pages(now)
        current = {key for pages in by.values() for _, key in pages}
        if self.capped is None:
            self.capped = current
            return []
        out = []
        for pages in by.values():
            new = sum(1 for _, key in pages if key not in self.capped)
            extra = min(new, len(pages) - self.cap)
            if extra > 0:
                out += [key for _, key in sorted(pages)[:extra]]
        self.capped = current | self.ruled.keys()
        return out

    def _finished(self, now):
        """Tabs of sessions that ended, or have not used Chrome (nor opened a tab) for `idle_s`. Once a minute."""
        if self.idle_s <= 0 or now - self.lifetime_at < LIFETIME_EVERY_S:
            return []
        self.lifetime_at = now
        by = self._agent_pages(now)
        if not by:
            return []
        state = self.sessions(sorted(by), now - self.idle_s)
        if state is None:
            return []
        out = []
        for session, pages in by.items():
            info = state.get(session)
            if info is None:
                continue                         # unknown to the tower: leave it
            last = max([info.get("last_chrome") or 0.0] + [seen for seen, _ in pages])
            if info.get("ended") or now - last > self.idle_s:
                out += [key for _, key in pages]
        return out

    def sessions(self, keys, since):
        try:
            out = subprocess.run([self.tower, "browser-sessions", *keys, "--since", str(since)],
                                 capture_output=True, text=True, timeout=5, check=True).stdout
            found = json.loads(out)
            return found if isinstance(found, dict) else None
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    def _note_gone_panes(self, now):
        """Panes seen alive that are gone now: their tab closed some other way than the menu (an agent exited,
        `exit`, a killed window). Panes never seen alive in this run (old ids after a reboot) don't count."""
        panes = self.live_panes() if self.live_panes else None
        if not panes:
            return
        gone = self.alive - panes
        self.alive = panes
        if gone:
            with self.lock:
                self.closed.update({pane: now + CLOSED_KEEP_S for pane in gone})

    def _apply_links(self):
        """Give pages tower-link opened to the pane that ran it, over any owner worked out from timing."""
        try:
            stat = self.link_log.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if stamp != self.links_stamp:
            self.links, self.links_stamp = (read_links(self.link_log) if stamp else {}), stamp
        changed = False
        with self.lock:
            for key, owner in self.links.items():
                entry = self.known.get(key)
                if entry is not None and entry["owner"] != owner:
                    entry["owner"] = owner
                    changed = True
        return changed

    def _apply_openers(self, pending):
        """A page opened from another page (popup, sign-in window) takes that page's owner once it has one."""
        try:
            openers = (self.openers or chrome_openers)()
        except (OSError, ValueError, KeyError, cdp.CDPError):
            return False
        changed = False
        with self.lock:
            for key, entry in pending.items():
                opener = self.known.get(openers.get(key))
                if opener is not None and opener["owner"] is not None:
                    entry["owner"] = opener["owner"]
                    changed = True
        return changed

    def _closed_owner(self, owner):
        """The page was opened from panes of closed tabs only (one pane, or every pane it was unsure between)."""
        if not isinstance(owner, dict):
            return False
        panes = owner["unsure"] if "unsure" in owner else [owner.get("pane")]
        return bool(panes) and all(pane in self.closed for pane in panes)

    def close_for_panes(self, panes):
        """A tmux tab with these panes closed: close the pages they opened, now and once undecided ones settle."""
        with self.lock:
            until = self.clock() + CLOSED_KEEP_S
            self.closed.update({pane: until for pane in panes if pane})
            doomed = [key for key, entry in self.known.items() if self._closed_owner(entry["owner"])]
        for key in doomed:
            self.close(key)

    def forget(self, ids):
        """Pages just closed on request: drop them now, so a list read before the next poll no longer shows them."""
        with self.lock:
            dropped = [key for key in ids if self.known.pop(key, None) is not None]
        if dropped:
            self.save()

    def save(self):
        with self.lock:
            data = {key: {"seen": value["seen"], "owner": value["owner"]} for key, value in self.known.items()}
        try:
            temp = self.state_file.with_suffix(".tmp")
            temp.write_text(json.dumps(data))
            temp.replace(self.state_file)
        except OSError:
            pass

    def snapshot(self):
        """[{"id", "url", "title", "seen", "owner"}] in Chrome's order."""
        with self.lock:
            return [{"id": key, **value} for key, value in self.known.items()]

    def run(self):
        while True:
            try:
                self.poll()
            except (OSError, ValueError, KeyError):
                pass   # Chrome restarting or not up yet
            time.sleep(POLL_S)

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
