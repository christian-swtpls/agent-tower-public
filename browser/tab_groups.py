"""Chrome tab groups by tmux tab: each tmux tab's agent pages sit in one named, coloured Chrome tab group.

Chrome's DevTools protocol can't make tab groups, so a small extension does (browser/tab-groups, loaded once from
chrome://extensions → Developer mode → Load unpacked; it stays in the profile). This loop works out the groups from
the tab owners (window_bar.chrome_tabs) and calls `towerGroups(spec)` inside the extension's service worker over a
DevTools connection it keeps open, which also keeps the worker awake. Without the extension it does nothing.
Tabs you opened stay ungrouped, and groups you made yourself are never touched. BROWSER_TMUX_TAB_GROUPS=0 turns it off.
"""
import json
import os
import threading
import time

import cdp

WORKER = "/tower-tab-groups.js"
COLORS = ("blue", "red", "yellow", "green", "pink", "purple", "cyan", "orange")
EVERY_S = 3.0
REFRESH_S = 30.0      # push even when nothing changed, to repair groups someone dragged apart
ENABLED = os.environ.get("BROWSER_TMUX_TAB_GROUPS", "1") != "0"


def color_for(window_id):
    """A stable colour per tmux tab (window ids are @N)."""
    try:
        n = int(str(window_id).lstrip("@"))
    except ValueError:
        n = sum(map(ord, str(window_id)))
    return COLORS[n % len(COLORS)]


def spec_from(tabs):
    """chrome_tabs() rows -> [{key, title, color, targets}] for pages whose agent's tmux tab is still open."""
    groups = {}
    for tab in tabs:
        owner = tab.get("owner") or {}
        if owner.get("kind") != "agent" or not owner.get("window"):
            continue
        g = groups.setdefault(owner["window"], {"key": owner["window"], "title": (owner.get("name") or "agent")[:30],
                                                "color": color_for(owner["window"]), "targets": []})
        g["targets"].append(tab["id"])
    return sorted(groups.values(), key=lambda g: g["key"])


class Grouper:
    def __init__(self, tabs, browser=cdp.Browser, clock=time.time):
        self.tabs, self.browser, self.clock = tabs, browser, clock
        self.chrome = self.session = None
        self.sent, self.sent_at = None, 0.0
        self.status = "starting"

    def _close(self):
        if self.chrome is not None:
            self.chrome.__exit__()
        self.chrome = self.session = None

    def _attach(self):
        """Connect and attach to the extension's worker; False (status says why) when it isn't there."""
        if self.session:
            return True
        self._close()
        chrome = self.browser(timeout=5.0).__enter__()
        workers = [t for t in chrome.call("Target.getTargets")["targetInfos"]
                   if t["type"] == "service_worker" and t["url"].startswith("chrome-extension://")
                   and t["url"].endswith(WORKER)]
        if not workers:
            chrome.__exit__()
            self.status = "extension not loaded (chrome://extensions → Load unpacked → browser/tab-groups)"
            return False
        self.chrome = chrome
        self.session = chrome.call("Target.attachToTarget", targetId=workers[0]["targetId"], flatten=True)["sessionId"]
        self.sent = None      # a fresh worker knows nothing: push again
        return True

    def tick(self):
        spec = spec_from(self.tabs())
        now = self.clock()
        if spec == self.sent and now - self.sent_at < REFRESH_S:
            return
        try:
            if not self._attach():
                return
            reply = self.chrome.call("Runtime.evaluate", _session=self.session,
                                     expression=f"towerGroups({json.dumps(spec)})", awaitPromise=True,
                                     returnByValue=True)
            if "exceptionDetails" in reply:
                self.status = "extension error: " + str(reply["exceptionDetails"].get("exception", {})
                                                         .get("description", "?"))[:200]
                self._close()
                return
            self.sent, self.sent_at = spec, now
            self.status = "ok " + json.dumps(reply.get("result", {}).get("value"))
        except (OSError, ValueError, KeyError) as error:   # Chrome restarting, worker gone: attach again next time
            self.status = f"not connected: {error}"
            self._close()

    def run(self):
        while True:
            try:
                self.tick()
            except Exception as error:   # never let grouping take the window bar down
                self.status = f"error: {error}"
                self._close()
            time.sleep(EVERY_S)

    def start(self):
        if ENABLED:
            threading.Thread(target=self.run, daemon=True).start()
        else:
            self.status = "off (BROWSER_TMUX_TAB_GROUPS=0)"
