"""A Tailscale node inside the tower's container, for the public MCP (docs/remote-mcp.md), when the host has no
tower-install to run one beside it: `agent-tower mcp-remote node setup|status|off`.

setup, step by step (each says what it did; safe to run again):
  1. Tailscale (TS_VERSION, linux, this machine's arch) into ~/.local/share/tower-tailscale/bin, checked against the
     sha256 Tailscale publishes next to it.
  2. start.sh there (tailscaled detached: userspace networking, its own state dir, socket, log, pid file, --port=0),
     linked into ~/.config/agent-tower/start.d so the container starts it again after a restart; then run it.
  3. `tailscale up --hostname=NAME --advertise-tags=tag:tower`: prints Tailscale's sign-in link the first time.
  4. The node must carry tag:tower and may use Funnel, else it stops and says what the tailnet policy needs.
  5. Funnel publishes only the MCP and its sign-in (PATHS), each to the same path on the tower's page; never /.
  6. Tells the remote MCP its public address (mcp_remote.set_public).
  7. Waits for the public DNS name (up to 10 min the first time) and checks through it: / must be 404 (else Funnel is
     turned off at once), /mcp 401, the OAuth metadata 200.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request
from pathlib import Path

TS_VERSION = "1.106.6"
PKGS = "https://pkgs.tailscale.com/stable"
TAG = "tag:tower"
PATHS = ("/mcp", "/token", "/revoke", "/register", "/authorize",
         "/.well-known/oauth-protected-resource", "/.well-known/oauth-authorization-server")
DNS_WAIT_S = 600

START_SH = """#!/usr/bin/env bash
# Start this tower's own tailscaled (userspace networking), detached. Safe to run again: does nothing when the daemon
# from the pid file still runs. Written by `agent-tower mcp-remote node setup`; linked into start.d.
set -euo pipefail
D="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PID="$D/tailscaled.pid"; SOCK="$D/tailscaled.sock"; LOG="$D/tailscaled.log"
if [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2>/dev/null && grep -q tailscaled "/proc/$(cat "$PID")/cmdline" 2>/dev/null; then
  echo "tailscaled already running (pid $(cat "$PID"))"; exit 0
fi
rm -f "$PID"; mkdir -p "$D/state"
setsid nohup "$D/bin/tailscaled" --tun=userspace-networking --statedir="$D/state" --socket="$SOCK" --port=0 \\
  >>"$LOG" 2>&1 </dev/null &
echo $! >"$PID"
for _ in $(seq 1 50); do
  [ -S "$SOCK" ] && { echo "tailscaled started (pid $(cat "$PID"))"; exit 0; }
  kill -0 "$(cat "$PID")" 2>/dev/null || { echo "tailscaled exited, see $LOG" >&2; rm -f "$PID"; exit 1; }
  sleep 0.2
done
echo "tailscaled runs (pid $(cat "$PID")) but has no socket after 10 s, see $LOG" >&2; exit 1
"""

POLICY_HINT = (
    'In the Tailscale admin console (Access controls) the policy needs: "tagOwners": {"tag:tower": ["autogroup:admin"]}, '
    '"nodeAttrs": [{"target": ["tag:tower"], "attr": ["funnel"]}], and DNS → HTTPS Certificates enabled. '
    "Then run this again (docs/install.md, Tailscale once per tailnet).")


def folder() -> Path:
    return Path(os.environ.get("TOWER_TS_DIR") or Path.home() / ".local/share/tower-tailscale")


def start_d() -> Path:
    return Path.home() / ".config/agent-tower/start.d"


def arch() -> str:
    m = platform.machine().lower()
    return {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(m, m)


def say(msg: str) -> None:
    print(f"[node] {msg}", flush=True)


def ts(*args: str, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    d = folder()
    return subprocess.run([str(d / "bin/tailscale"), f"--socket={d / 'tailscaled.sock'}", *args],
                          check=check, text=True, capture_output=capture)


# ---------------------------------------------------------------- 1. the binaries

def install(version: str = TS_VERSION) -> str:
    d = folder()
    have = d / "bin/tailscale"
    if have.exists():
        out = subprocess.run([str(have), "version"], text=True, capture_output=True).stdout.split()
        if out and out[0] == version:
            return f"Tailscale {version} already in {d / 'bin'}"
    name = f"tailscale_{version}_{arch()}.tgz"
    dl = d / "dl"
    dl.mkdir(parents=True, exist_ok=True)
    tgz = dl / name
    urllib.request.urlretrieve(f"{PKGS}/{name}", tgz)
    want = urllib.request.urlopen(f"{PKGS}/{name}.sha256", timeout=30).read().decode().split()[0].strip()
    got = hashlib.sha256(tgz.read_bytes()).hexdigest()
    if got != want:
        tgz.unlink(missing_ok=True)
        raise SystemExit(f"sha256 mismatch for {name}: published {want}, downloaded {got}")
    with tarfile.open(tgz) as t:
        for member in ("tailscale", "tailscaled"):
            src = t.extractfile(f"tailscale_{version}_{arch()}/{member}")
            (d / "bin").mkdir(exist_ok=True)
            target = d / "bin" / member
            with open(target, "wb") as f:
                shutil.copyfileobj(src, f)
            target.chmod(0o755)
    return f"Tailscale {version} ({arch()}) in {d / 'bin'}, sha256 {got[:12]}… matches the published one"


# ---------------------------------------------------------------- 2. start.sh, start.d, run

def start() -> str:
    d = folder()
    script = d / "start.sh"
    script.write_text(START_SH)
    script.chmod(0o755)
    start_d().mkdir(parents=True, exist_ok=True)
    link = start_d() / "10-tailscale"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(script)
    r = subprocess.run([str(script)], text=True, capture_output=True)
    if r.returncode:
        raise SystemExit(f"start.sh failed: {(r.stderr or r.stdout).strip()}")
    return f"{r.stdout.strip()}; starts again after a container restart ({link})"


# ---------------------------------------------------------------- 3./4. sign in, tag, funnel

def self_status() -> dict:
    s = json.loads(ts("status", "--json").stdout)
    me = s.get("Self") or {}
    caps = list(me.get("Capabilities") or []) + list((me.get("CapMap") or {}).keys())
    return {"backend": s.get("BackendState"), "dns": (me.get("DNSName") or "").rstrip("."), "tags": me.get("Tags") or [],
            "funnel": any("funnel" in c for c in caps), "online": me.get("Online")}


def up(hostname: str) -> str:
    st = self_status()
    if st["backend"] == "Running" and TAG in st["tags"]:
        return f"signed in as {st['dns']}"
    say("Sign in: open the link below and approve the node (it waits for you).")
    ts("up", f"--hostname={hostname}", f"--advertise-tags={TAG}", capture=False)
    return f"signed in as {self_status()['dns']}"


def check_node() -> dict:
    st = self_status()
    if TAG not in st["tags"]:
        raise SystemExit(f"the node has no {TAG} (tags: {st['tags'] or 'none'}). {POLICY_HINT}")
    if not st["funnel"]:
        raise SystemExit(f"the node may not use Funnel. {POLICY_HINT}")
    return st


def publish(port: int = 8080) -> list[str]:
    for p in PATHS:
        ts("funnel", "--bg", f"--set-path={p}", f"http://127.0.0.1:{port}{p}")
    cfg = json.loads(ts("serve", "status", "--json").stdout or "{}")
    handlers = sorted(h for web in (cfg.get("Web") or {}).values() for h in (web.get("Handlers") or {}))
    if "/" in handlers:
        ts("funnel", "reset", check=False)
        raise SystemExit("/ was published: Funnel turned off. Remove the / handler and run this again.")
    return handlers


# ---------------------------------------------------------------- 7. from the internet

def public_ip(name: str, wait_s: int = DNS_WAIT_S) -> str | None:
    end = time.time() + wait_s
    while True:
        try:
            data = json.load(urllib.request.urlopen(f"https://dns.google/resolve?name={name}&type=A", timeout=15))
            ips = [a["data"] for a in data.get("Answer") or [] if a.get("type") == 1]
            if ips:
                return ips[0]
        except OSError:
            pass
        if time.time() > end:
            return None
        time.sleep(15)


def probe(name: str, ip: str, path: str) -> int:
    r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-m", "20", "-w", "%{http_code}", "--resolve",
                        f"{name}:443:{ip}", f"https://{name}{path}"], text=True, capture_output=True)
    return int(r.stdout or 0)


EXPECT = {"/": 404, "/mcp": 401, "/.well-known/oauth-protected-resource/mcp": 200}


def verify(name: str) -> dict:
    ip = public_ip(name)
    if not ip:
        return {"ok": False, "error": f"no public DNS record for {name} after {DNS_WAIT_S // 60} min (Funnel allowed? "
                                      "HTTPS certificates on?): run `agent-tower mcp-remote node status` later"}
    got = {p: probe(name, ip, p) for p in EXPECT}
    if got["/"] != 404:
        ts("funnel", "reset", check=False)
        return {"ok": False, "ip": ip, "got": got, "error": "/ answered from the internet: Funnel turned off at once"}
    return {"ok": got == EXPECT, "ip": ip, "got": got}


# ---------------------------------------------------------------- the commands

def setup(home: Path, hostname: str) -> int:
    from . import mcp_remote
    say("1/7 " + install())
    say("2/7 " + start())
    say("3/7 " + up(hostname))
    st = check_node()
    say(f"4/7 {st['dns']} has {TAG} and may use Funnel")
    say("5/7 published only: " + ", ".join(publish()))
    out = mcp_remote.set_public(home, f"https://{st['dns']}")
    say(f"6/7 public address {out['public_url']}")
    say("7/7 checking from the internet (the first time the DNS name can take up to 10 min)…")
    v = verify(st["dns"])
    say(("ok " if v["ok"] else "NOT OK ") + json.dumps({k: v[k] for k in v if k != "ok"}))
    if v["ok"]:
        say(f"Done. Connector URL: {out['connector_url']}. Tower control → MCP has the Add to Claude QR code.")
    return 0 if v["ok"] else 1


# ---------------------------------------------------------------- from Tower control: setup in the background

LOGIN = re.compile(r"https://login\.tailscale\.com/a/[A-Za-z0-9]+")
HOSTNAME = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")


def _setup_pid() -> int | None:
    try:
        pid = int((folder() / "setup.pid").read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def start_setup(hostname: str) -> dict:
    """Tower control's button: `node setup` detached, its output in setup.log (progress() reads it)."""
    if not HOSTNAME.fullmatch(hostname or ""):
        return {"ok": False, "error": "a name of lowercase letters, digits and -, e.g. tower-mcp"}
    if _setup_pid():
        return {"ok": True, "running": True, "note": "the setup runs already"}
    d = folder()
    d.mkdir(parents=True, exist_ok=True)
    exe = shutil.which("agent-tower") or "agent-tower"
    with open(d / "setup.log", "w") as log:
        p = subprocess.Popen([exe, "mcp-remote", "node", "setup", "--hostname", hostname], stdout=log,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    (d / "setup.pid").write_text(str(p.pid))
    return {"ok": True, "running": True}


def progress() -> dict | None:
    """What Tower control shows while (and after) a setup ran: its last lines, and the Tailscale sign-in link while it
    waits for one. None when no setup ever ran from here."""
    log = folder() / "setup.log"
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return None
    running = _setup_pid() is not None
    lines = [x for x in text.splitlines() if x.strip()]
    signed_in = any("3/7 signed in" in x for x in lines)
    login = LOGIN.findall(text)
    return {"running": running, "lines": lines[-10:],
            "login_url": login[-1] if login and running and not signed_in else None,
            "done": not running and any(x.startswith("[node] Done.") for x in lines)}


def status() -> dict:
    d = folder()
    if not (d / "bin/tailscale").exists():
        return {"ok": False, "installed": False, "hint": "agent-tower mcp-remote node setup"}
    try:
        st = self_status()
        funnel = ts("funnel", "status", check=False).stdout
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        return {"ok": False, "installed": True, "running": False, "error": str(e),
                "hint": f"{d / 'start.sh'} (or agent-tower mcp-remote node setup)"}
    return {"ok": True, "installed": True, "running": True, **st, "funnel_status": funnel.strip(),
            "start_d": (start_d() / "10-tailscale").exists()}


def off() -> dict:
    ts("funnel", "reset", check=False)
    return {"ok": True, "note": "Funnel is off: nothing of the tower is on the internet. The node itself keeps running "
                                "(its tailnet address still works); `node setup` turns it on again."}
