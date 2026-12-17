"""Dagu in the image (docker/dagu.sh): when it starts, what it gets, and that the files agree on its address."""
import os
import re
import stat
import subprocess
import time
from pathlib import Path

DOCKER = Path(__file__).resolve().parents[1] / "docker"


def start(tmp_path, what="server", **env):
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    for name in ("dagu", "caddy"):
        (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" > "{tmp_path}/{name}.tmp"; env >> "{tmp_path}/{name}.tmp"; mv "{tmp_path}/{name}.tmp" "{tmp_path}/{name}.ran"\n')
        (fake / name).chmod(0o755)
    return subprocess.Popen([DOCKER / "dagu.sh", what], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={"HOME": str(tmp_path), "PATH": f"{fake}:{os.environ['PATH']}", "OPENAI_API_KEY": "secret", **env})


def stop(process):
    try:
        os.killpg(process.pid, 9)
    except ProcessLookupError:
        pass
    process.wait()


def workflow(tmp_path):
    folder = tmp_path / ".config/agent-tower/workflows"
    folder.mkdir(parents=True)
    (folder / "hello.yaml").write_text("steps: []\n")


def test_without_a_workflow_nothing_starts(tmp_path):
    process = start(tmp_path)
    time.sleep(1)
    assert process.poll() is None and not (tmp_path / "dagu.ran").exists()
    stop(process)


def test_switched_off_it_never_starts(tmp_path):
    workflow(tmp_path)
    process = start(tmp_path, TOWER_DAGU="off")
    time.sleep(1)
    assert process.poll() is None and not (tmp_path / "dagu.ran").exists()
    stop(process)


def test_server_and_gate_share_a_password_nobody_else_can_read(tmp_path):
    workflow(tmp_path)
    both = [start(tmp_path, what) for what in ("server", "gate")]
    assert [p.wait(timeout=20) for p in both] == [0, 0]
    home = tmp_path / ".local/share/dagu"
    password = (home / "password").read_text()
    assert re.fullmatch(r"[0-9a-f]{48}", password)
    assert stat.S_IMODE((home / "password").stat().st_mode) == 0o600
    assert [p.name for p in home.glob("password*")] == ["password"]
    server = (tmp_path / "dagu.ran").read_text()
    assert "--host 127.0.0.1 --port 18096" in server and "DAGU_BASE_PATH=/apps/18095" in server
    assert password not in server and "OPENAI_API_KEY" not in server   # the steps would see both
    assert "DAGU_GATE_AUTH=Basic " in (tmp_path / "caddy.ran").read_text()
    assert "write_dags: false" in (home / "config.yaml").read_text()
    assert "hist_retention_days: 30" in (home / "base.yaml").read_text()


def test_the_files_agree_on_dagus_address():
    assert "AGENT_TOWER_DAGU_URL=http://127.0.0.1:18095/apps/18095" in (DOCKER / "Dockerfile").read_text()
    assert "DAGU_GATE_PORT:-18095" in (DOCKER / "dagu.sh").read_text()
    assert "reverse_proxy 127.0.0.1:18095" in (DOCKER / "Caddyfile").read_text()
