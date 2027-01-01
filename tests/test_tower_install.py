"""scripts/tower-install (the host installer, docs/install.md) against a stand-in docker, and docker/auth-caddy.sh (the
page's sign-in, incl. TOWER_AUTH=tailscale) against a real Caddy."""
import json
import os
import shutil
import socket
import stat
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
INSTALL = ROOT / "scripts/tower-install"

FAKE_DOCKER = r"""#!/bin/bash
echo "$*" >> "$FAKE_LOG"
case "$*" in
  "ps -a "*) printf '%s\n' "${FAKE_PS:-}" ;;
  "inspect -f {{range .Mounts}}"*) echo old_work-home ;;
  "inspect -f {{.Image}} "*) echo sha256:abc ;;
  "inspect -f {{range .Config.Env}}{{println .}}{{end}} sha256:abc") printf 'PATH=/x\nHOME=/home/user\nTOWER_PORT=8080\n' ;;
  "inspect -f {{range .Config.Env}}"*) printf 'PATH=/x\nHOME=/home/user\nTOWER_PORT=8080\nTOWER_AUTH=none\nTOWER_PASSWORD=old-secret\nGH_TOKEN=gho_x\n' ;;
  "port "*" 8080/tcp") echo 127.0.0.1:8085 ;;
  "port "*) printf '8080/tcp -> 127.0.0.1:8085\n19990/tcp -> 127.0.0.1:19990\n' ;;
  "volume inspect "*) [ -f "$FAKE_LOG.vol" ] || exit 1 ;;
  "volume create "*) touch "$FAKE_LOG.vol" ;;
  "exec "*"/tower-tailscale/bin/tailscale "*"status --json --peers=false") [ -n "${FAKE_INNER:-}" ] && printf '{"Self": {"DNSName": "%s."}}\n' "$FAKE_INNER" ;;
  "exec "*"mcp-remote status --json") [ -n "${FAKE_PUBLIC:-}" ] && echo '{"public_url": "https://x"}' ;;
  "compose "*"exec -T "*"-ts tailscale status --json --peers=false") printf '{"Self": {"DNSName": "%s.", "Tags": ["tag:tower"], "CapMap": {"https": null}}}\n' "${FAKE_INNER:-work.t.ts.net}" ;;
esac
exit 0
"""


@pytest.fixture
def run(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    towers = tmp_path / "towers"

    def run(*args, ok=True, **env):
        e = {**os.environ, "DOCKER": str(docker), "FAKE_LOG": str(log), "HOME": str(tmp_path), **env}
        e.pop("TS_AUTHKEY", None)
        r = subprocess.run(["bash", str(INSTALL), "--dir", str(towers), "--yes", *args], env=e, text=True,
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        assert (r.returncode == 0) == ok, r.stdout + r.stderr
        return r

    run.dir = towers
    run.log = log
    return run


def conf(d, name):
    return dict(line.split("=", 1) for line in (d / f"towers/{name}.conf").read_text().splitlines()
                if "=" in line and not line.startswith("#"))


def test_a_first_tower_gets_a_password_its_own_volume_and_a_local_port(run):
    run("add", "work", "--no-start")
    c = conf(run.dir, "work")
    assert c["TAILSCALE"] == "off" and c["VOLUME"] == "tower-work-home" and c["PUBLIC"] == "off"
    env = run.dir / "env/work.env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert len([l for l in env.read_text().splitlines() if l.startswith("TOWER_PASSWORD=")][0]) > len("TOWER_PASSWORD=") + 20
    compose = (run.dir / "compose.yaml").read_text()
    assert "  work:\n" in compose and "TOWER_AUTH: password" in compose and "work-ts" not in compose
    assert f'"127.0.0.1:{c["PORT"]}:8080"' in compose and "work-home: {name: tower-work-home}" in compose
    assert "tower-net: {external: true}" in compose
    assert "compose" not in run.log.read_text() if run.log.exists() else True   # --no-start: nothing started


def test_each_tower_gets_its_own_ports(run):
    run("add", "work", "--no-start")
    run("add", "research", "--no-start")
    a, b = conf(run.dir, "work"), conf(run.dir, "research")
    assert int(b["PORT"]) > int(a["PORT"]) and int(b["BROWSE_PORT"]) == int(a["BROWSE_PORT"]) + 1
    compose = (run.dir / "compose.yaml").read_text()
    assert f'TOWER_BROWSE_PORT: "{b["BROWSE_PORT"]}"' in compose
    run("add", "work", "--no-start", ok=False)          # taken
    run("add", "Bad_Name", "--no-start", ok=False)


def test_tailscale_and_public_make_a_sidecar_that_serves_the_page_and_funnels_443(run):
    run("add", "work", "--public", "--allow", "me@example.com", "--authkey", "tskey-auth-abc", "--no-start")
    c = conf(run.dir, "work")
    assert c["TAILSCALE"] == "on" and c["PUBLIC"] == "on" and c["LOGINS"] == "me@example.com"
    compose = (run.dir / "compose.yaml").read_text()
    assert "TOWER_AUTH: tailscale" in compose and 'TOWER_LOGINS: "me@example.com"' in compose
    assert "  work-ts:\n" in compose and "network_mode: service:work" in compose
    assert "--advertise-tags=tag:tower" in compose and "work-ts: {name: tower-work-ts}" in compose
    key = run.dir / "env/work-ts.env"
    assert key.read_text() == "TS_AUTHKEY=tskey-auth-abc\n" and stat.S_IMODE(key.stat().st_mode) == 0o600
    serve = json.loads((run.dir / "tailscale/work.json").read_text())
    site = "${TS_CERT_DOMAIN}:443"
    assert serve["Web"][site]["Handlers"] == {"/": {"Proxy": "http://127.0.0.1:8080"}}
    assert serve["AllowFunnel"] == {site: True}
    assert serve["TCP"][c["BROWSE_PORT"]] == {"TCPForward": f"127.0.0.1:{c['BROWSE_PORT']}"}

    run("public", "work", "off", "--no-start")
    assert "AllowFunnel" not in json.loads((run.dir / "tailscale/work.json").read_text())
    run("tailscale", "work", "off", "--no-start")
    compose = (run.dir / "compose.yaml").read_text()
    assert "work-ts" not in compose and "TOWER_AUTH: password" in compose


def test_an_oauth_client_secret_joins_as_a_permanent_node(run):
    run("add", "work", "--tailscale", "--authkey", "tskey-client-k123", "--no-start")
    assert (run.dir / "env/work-ts.env").read_text() == \
        "TS_AUTHKEY=tskey-client-k123?ephemeral=false&preauthorized=true\n"
    run("add", "other", "--tailscale", "--authkey", "not-a-key", "--no-start", ok=False)


def test_adopt_keeps_the_volume_port_and_own_settings_of_a_running_tower(run):
    run("adopt", "work", "--no-start", FAKE_PS="agent-tower-work-1 agent-tower")
    c = conf(run.dir, "work")
    assert c["VOLUME"] == "old_work-home" and c["PORT"] == "8085" and c["BROWSE_PORT"] == "19990"
    env = (run.dir / "env/work.env").read_text()
    assert "TOWER_PASSWORD=old-secret" in env and "GH_TOKEN=gho_x" in env
    assert "PATH=" not in env and "TOWER_PORT" not in env and "TOWER_AUTH" not in env   # the image's, or ours
    assert "work-home: {name: old_work-home}" in (run.dir / "compose.yaml").read_text()
    assert "rm -f" not in run.log.read_text()             # --no-start leaves the old container alone
    run("adopt", "nothing", "--no-start", FAKE_PS="", ok=False)


def test_remove_forgets_the_tower_but_keeps_its_volume(run):
    run("add", "work", "--no-start")
    run("add", "research", "--no-start")
    # --yes answers the question with its default (no): nothing happens
    run("remove", "research", ok=False)
    assert (run.dir / "towers/research.conf").exists()


# ------------------------------------------------------------------------------------------------- the page's sign-in

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def own_address():
    """An address of this machine other than loopback (a request from it is not from the tower's Tailscale)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return None


def auth_snippet(**env):
    r = subprocess.run(["bash", str(ROOT / "docker/auth-caddy.sh")], env={**os.environ, **env}, text=True,
                       capture_output=True)
    return r


@pytest.fixture
def caddy(tmp_path):
    if not shutil.which("caddy"):
        pytest.skip("no caddy")
    procs = []

    def start(**env):
        r = auth_snippet(**env)
        assert r.returncode == 0, r.stderr
        (tmp_path / "auth.caddy").write_text(r.stdout)
        port = free_port()
        (tmp_path / "Caddyfile").write_text(f"""{{
\tadmin off
\tauto_https off
\torder route before basic_auth
}}
:{port} {{
\t@public header Tailscale-Funnel-Request *
\troute {{
\t\trespond @public 404
\t\timport {tmp_path}/auth.caddy
\t}}
\trespond "page" 200
}}
""")
        p = subprocess.Popen(["caddy", "run", "--config", str(tmp_path / "Caddyfile"), "--adapter", "caddyfile"],
                             stdout=subprocess.DEVNULL, stderr=open(tmp_path / "caddy.log", "w"))
        procs.append(p)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)

        def get(host="127.0.0.1", **headers):
            req = urllib.request.Request(f"http://{host}:{port}/", headers=headers)
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code
        return get

    yield start
    for p in procs:
        p.terminate()
        p.wait()


def test_tailscale_sign_in_lets_listed_logins_from_the_tower_node_in(caddy):
    get = caddy(TOWER_AUTH="tailscale", TOWER_LOGINS="me@example.com, you@example.com", TOWER_PASSWORD="pw")
    assert get(**{"Tailscale-User-Login": "me@example.com"}) == 200
    assert get(**{"Tailscale-User-Login": "you@example.com"}) == 200
    assert get(**{"Tailscale-User-Login": "mallory@example.com"}) == 401   # not listed: the password
    assert get() == 401                                                    # no login: the password
    assert get(**{"Tailscale-Funnel-Request": "?1", "Tailscale-User-Login": "me@example.com"}) == 404
    import base64
    assert get(Authorization="Basic " + base64.b64encode(b"tower:pw").decode()) == 200
    other = own_address()
    if other:   # the host's port or another container: a login header proves nothing there
        assert get(other, **{"Tailscale-User-Login": "me@example.com"}) == 401


def test_tailscale_sign_in_without_a_list_or_a_password(caddy):
    get = caddy(TOWER_AUTH="tailscale", TOWER_LOGINS="", TOWER_PASSWORD="")
    assert get(**{"Tailscale-User-Login": "anyone@example.com"}) == 200
    assert get() == 403


def test_logins_cannot_inject_caddy_config():
    r = auth_snippet(TOWER_AUTH="tailscale", TOWER_LOGINS="a@b}\nrespond 200 {", TOWER_PASSWORD="")
    inside = r.stdout.split("{\n", 1)[1].split("\n}\n", 1)[0].splitlines()
    assert "}" not in "".join(inside) and all(l.startswith(("\tremote_ip ", "\theader Tailscale-User-Login ")) for l in inside)
    assert auth_snippet(TOWER_AUTH="password", TOWER_PASSWORD="").returncode == 1
    assert auth_snippet(TOWER_AUTH="nope").returncode == 1


def test_the_image_ships_the_installer():
    assert "COPY scripts/tower-install /opt/agent-tower/tower-install" in (ROOT / "docker/Dockerfile").read_text()
    entry = (ROOT / "docker/entrypoint.sh").read_text()
    assert 'if [ "${1:-}" = installer ]; then exec cat /opt/agent-tower/tower-install; fi' in entry


def test_adopt_moves_a_node_inside_the_container_into_its_sidecar_with_the_same_name(run, tmp_path):
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "curl").write_text("#!/bin/sh\necho 401\n")   # the page answers: the tower is up
    (stubs / "curl").chmod(0o755)
    run("adopt", "work", FAKE_PS="agent-tower-work-1 agent-tower", FAKE_INNER="research.t.ts.net",
        PATH=f"{stubs}:{os.environ['PATH']}")
    c = conf(run.dir, "work")
    assert c["TAILSCALE"] == "on" and c["TS_NAME"] == "research" and c["PUBLIC"] == "off"
    log = run.log.read_text().splitlines()
    stop = log.index("stop agent-tower-work-1")
    move = next(i for i, line in enumerate(log) if line.startswith("run --rm --user 0"))
    assert stop < move < log.index("rm -f agent-tower-work-1")
    assert "-v old_work-home:/home/user -v tower-work-ts:/ts" in log[move]
    assert "rm -f /home/user/.config/agent-tower/start.d/10-tailscale" in log[move] and "state.in-sidecar" in log[move]
    assert "TS_HOSTNAME: research" in (run.dir / "compose.yaml").read_text()
    assert not any("TS_AUTHKEY" in line for line in log)   # its state is the login: no key asked


def test_adopt_with_a_node_inside_refuses_no_start(run):
    r = run("adopt", "work", "--no-start", FAKE_PS="agent-tower-work-1 agent-tower", FAKE_INNER="research.t.ts.net",
            ok=False)
    assert "without --no-start" in r.stderr + r.stdout
    assert "stop agent-tower-work-1" not in run.log.read_text()
