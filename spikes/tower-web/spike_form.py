"""Spike 2: a question (form) answered by API; reuses spike.py's helpers."""
import json, sys, threading, time
sys.argv = ["x"]
exec(open("/tmp/tw-spike/spike.py").read().split("model = {")[0])   # api(), stream thread

model = {"providerID": "claude-agent", "id": "haiku"}
s = api("/api/session", {"location": {"directory": str(X / "a")}, "title": "spike Q", "model": model})["data"]["id"]
api(f"/api/session/{s}/prompt", {"text": "Use your question tool to ask me whether I prefer red or blue (two options). "
                                         "After I answer, reply with only the colour I picked."})
end, replied = time.time() + 120, False
while time.time() < end:
    forms = (api(f"/api/session/{s}/form") or {}).get("data") or []
    for f in forms:
        if not replied:
            print("form", json.dumps(f)[:900])
            fid = f["id"]
            replied = True
            (X / "form.json").write_text(json.dumps(f, indent=1))
    if replied:
        break
    time.sleep(1)
print("session", s)
