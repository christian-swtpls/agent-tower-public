import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import tab_groups  # noqa: E402

A, B, C, D = ("%032X" % i for i in range(1, 5))
TABS = [
    {"id": A, "owner": {"kind": "agent", "window": "@3", "name": "release", "session": "main"}},
    {"id": B, "owner": {"kind": "you"}},
    {"id": C, "owner": {"kind": "agent", "window": "@3", "name": "release", "session": "main"}},
    {"id": D, "owner": {"kind": "agent", "window": "@12", "name": "a very long tab name that goes on and on"}},
    {"id": "E" * 32, "owner": {"kind": "ended"}},
]
WORKER = {"type": "service_worker", "targetId": "W1", "url": "chrome-extension://abc/tower-tab-groups.js"}


def test_spec_groups_agent_pages_by_tmux_tab_only():
    spec = tab_groups.spec_from(TABS)
    assert spec == [{"key": "@12", "title": "a very long tab name that goes", "color": tab_groups.color_for("@12"),
                     "targets": [D]},
                    {"key": "@3", "title": "release", "color": tab_groups.color_for("@3"), "targets": [A, C]}]
    assert tab_groups.color_for("@3") == tab_groups.color_for("@3") != tab_groups.color_for("@4")


class FakeChrome:
    def __init__(self, workers, log, fail=None):
        self.workers, self.log, self.fail = workers, log, fail

    def __call__(self, timeout=5.0):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.log.append("closed")

    def call(self, method, _session=None, **params):
        self.log.append((method, _session))
        if method == "Target.getTargets":
            return {"targetInfos": self.workers + [{"type": "page", "targetId": A, "url": "https://x/"}]}
        if method == "Target.attachToTarget":
            assert params == {"targetId": "W1", "flatten": True}
            return {"sessionId": "S1"}
        if method == "Runtime.evaluate":
            if self.fail:
                raise self.fail
            assert params["expression"].startswith("towerGroups([") and params["awaitPromise"]
            return {"result": {"value": {"groups": 2, "moved": 3, "ungrouped": 0}}}
        raise AssertionError(method)


def test_pushes_once_per_change_into_the_attached_worker():
    log, clock = [], [100.0]
    tabs = [TABS]
    g = tab_groups.Grouper(lambda: tabs[0], browser=FakeChrome([WORKER], log), clock=lambda: clock[0])
    g.tick()
    assert ("Runtime.evaluate", "S1") in log and g.status.startswith("ok")
    n = len(log)
    clock[0] = 110.0
    g.tick()                                    # nothing changed: nothing sent, still attached
    assert len(log) == n
    tabs[0] = TABS[:1]
    g.tick()                                    # a change: pushed on the same connection, no new attach
    assert log[n:] == [("Runtime.evaluate", "S1")]
    clock[0] = 110.0 + tab_groups.REFRESH_S + 1
    g.tick()                                    # periodic refresh repairs groups dragged apart
    assert log[-1] == ("Runtime.evaluate", "S1")


def test_without_the_extension_it_only_says_so():
    log = []
    g = tab_groups.Grouper(lambda: TABS, browser=FakeChrome([], log))
    g.tick()
    assert "extension not loaded" in g.status and ("Runtime.evaluate", None) not in log and "closed" in log


def test_a_lost_worker_reattaches_next_time():
    log = []
    chrome = FakeChrome([WORKER], log, fail=OSError("worker went away"))
    g = tab_groups.Grouper(lambda: TABS, browser=chrome)
    g.tick()
    assert g.status.startswith("not connected") and g.session is None
    chrome.fail = None
    g.tick()
    assert g.status.startswith("ok") and log.count(("Target.attachToTarget", None)) == 2
