"""Spike: one OpenCode 2 server, sessions in two folders, events streamed, permissions answered by API."""
import base64, json, sys, threading, time, urllib.request
from pathlib import Path

X = Path("/tmp/tw-spike")
URL = "http://127.0.0.1:47811"
AUTH = "Basic " + base64.b64encode(f"opencode:{(X / 'pw').read_text().strip()}".encode()).decode()
events = []


def api(path, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(URL + path, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"authorization": AUTH, "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def stream():
    req = urllib.request.Request(URL + "/api/event", headers={"authorization": AUTH, "accept": "text/event-stream"})
    with urllib.request.urlopen(req, timeout=600) as r:
        for line in r:
            line = line.decode().strip()
            if line.startswith("data:"):
                try:
                    ev = json.loads(line[5:])
                except ValueError:
                    continue
                ev["_t"] = time.time()
                events.append(ev)


threading.Thread(target=stream, daemon=True).start()
time.sleep(1)

pass
for _ in range(40):
    ms = api("/api/model?location%5Bdirectory%5D=" + str(X / "a"))  # may not need location
    if any(m["providerID"] == "claude-agent" for m in ms["data"]):
        break
    time.sleep(0.5)

model = {"providerID": "claude-agent", "id": "haiku"}
sa = api("/api/session", {"location": {"directory": str(X / "a")}, "title": "spike A", "model": model})["data"]["id"]
sb = api("/api/session", {"location": {"directory": str(X / "b")}, "title": "spike B", "model": model})["data"]["id"]
print("sessions", sa, sb)
for s, f in ((sa, "a"), (sb, "b")):
    api(f"/api/session/{s}/prompt", {"text": f"Run the shell command `pwd > where.txt && echo hi-{f}` and then reply with exactly its output."})

answered = set()
end = time.time() + 180
while time.time() < end:
    reqs = []
    for s in (sa, sb):
        r = api(f"/api/session/{s}/permission")
        reqs += [(s, p) for p in (r.get("data") or [])]
    for s, p in reqs:
        if p["id"] not in answered:
            print("permission", s, json.dumps(p)[:300])
            print("reply", api(f"/api/session/{s}/permission/{p['id']}/reply", {"decision": "once"}))
            answered.add(p["id"])
    done = [(X / f / "where.txt").exists() for f in "ab"]
    active = api("/api/session/active")
    if all(done) and not active.get("data"):
        break
    time.sleep(1)

print("files:", [(X / f / "where.txt").read_text().strip() if (X / f / "where.txt").exists() else None for f in "ab"])
types = {}
for e in events:
    t = e.get("type") or e.get("payload", {}).get("type")
    types[t] = types.get(t, 0) + 1
print("event types:", json.dumps(types, indent=0))
(X / "events.json").write_text(json.dumps(events, indent=1))
