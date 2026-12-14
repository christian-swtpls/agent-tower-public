"""Android device tabs (browser/devices.py): finding devices, scoping remote adb servers, input validation."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import devices  # noqa: E402

LOCAL = """List of devices attached
10.0.0.5:5555          device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 device:emu64x transport_id:3
emulator-5556          offline
pixel-8:41234          unauthorized
"""
MAC = """List of devices attached
emulator-5554          device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 device:emu64a transport_id:11
emulator-5556          device product:sdk_gphone64_arm64 model:Pixel_9 device:emu64a transport_id:12
"""


@pytest.fixture
def adb(monkeypatch, tmp_path):
    """Fake adb servers: "" = the tower's own, "mac:5037" = a remote one; no real adb is run."""
    monkeypatch.setattr(devices, "PHONES", tmp_path / "phones")
    monkeypatch.setattr(devices, "LEASES", tmp_path / "leases")
    monkeypatch.setattr(devices, "_cache", (0.0, []))
    outputs = {"": LOCAL, "mac:5037": MAC}
    calls = []

    def fake(server, serial, *args, timeout=10, text=True):
        calls.append((server, serial, args))
        if args[:2] == ("devices", "-l"):
            return subprocess.CompletedProcess(args, 0, outputs.get(server, ""), "")
        if args[:3] == ("shell", "wm", "size"):
            return subprocess.CompletedProcess(args, 0, "Physical size: 1080x2400\n", "")
        return subprocess.CompletedProcess(args, 1, "", "")
    monkeypatch.setattr(devices, "run_adb", fake)
    (tmp_path / "phones").mkdir()
    return tmp_path / "phones", calls


def test_parse_devices():
    found = devices.parse_devices(LOCAL)
    assert [(d["serial"], d["state"]) for d in found] == [
        ("10.0.0.5:5555", "device"), ("emulator-5556", "offline"), ("pixel-8:41234", "unauthorized")]
    assert found[0]["model"] == "sdk gphone64 x86 64"


def test_only_online_devices_get_tabs(adb):
    ids = [d["id"] for d in devices.devices()]
    assert ids == ["/10.0.0.5:5555"]


def test_remote_server_shows_only_the_configured_serial(adb):
    phones, _ = adb
    (phones / "mac.conf").write_text('DESC="Mac emulator"\nADB_SERVER=mac:5037\nSERIAL=emulator-5554\n')
    found = {d["id"]: d for d in devices.devices()}
    assert set(found) == {"/10.0.0.5:5555", "mac:5037/emulator-5554"}   # not emulator-5556 on the Mac
    assert found["mac:5037/emulator-5554"]["name"] == "mac"
    assert found["mac:5037/emulator-5554"]["desc"] == "Mac emulator"


def test_remote_server_without_serial_shows_all_its_devices(adb):
    phones, _ = adb
    (phones / "mac.conf").write_text("ADB_SERVER=mac:5037\n")
    ids = {d["id"] for d in devices.devices()}
    assert {"mac:5037/emulator-5554", "mac:5037/emulator-5556"} <= ids


def test_bad_config_values_are_ignored(adb):
    phones, calls = adb
    (phones / "evil.conf").write_text("ADB_SERVER=$(touch /tmp/x):5037\n")
    (phones / "broken.conf").write_text('ADB="unterminated\n')
    assert [d["id"] for d in devices.devices()] == ["/10.0.0.5:5555"]
    assert {call[0] for call in calls} == {""}


def test_lease_holder_shown(adb):
    phones, _ = adb
    (phones / "cloud.conf").write_text("ADB=10.0.0.5:5555\n")
    devices.LEASES.mkdir()
    (devices.LEASES / "cloud").write_text('{"holder": "%3", "label": "main:2 claude", "since": "x"}')
    found = devices.devices()
    assert found[0]["name"] == "cloud" and found[0]["holder"] == "main:2 claude"


def test_find_only_trusts_online_ids(adb):
    assert devices.find("/10.0.0.5:5555")
    assert devices.find("evil:1/emulator-5554") is None
    assert devices.find("/emulator-5556") is None   # offline


@pytest.fixture
def device(adb, monkeypatch):
    monkeypatch.setattr(devices, "_sizes", {})
    monkeypatch.setattr(devices, "_streams", {})
    return devices.find("/10.0.0.5:5555")


def test_tap_and_swipe_in_pixels(device):
    assert devices.input_command(device, {"type": "tap", "x": 0.5, "y": 0.25}) == "input tap 540 600"
    assert devices.input_command(device, {"type": "tap", "x": 1, "y": 1}) == "input tap 1079 2399"
    assert devices.input_command(device, {"type": "swipe", "x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2, "ms": 250}) \
        == "input swipe 540 1920 540 480 250"


def test_keys(device):
    assert devices.input_command(device, {"type": "key", "key": "back"}) == "input keyevent 4"
    with pytest.raises(ValueError):
        devices.input_command(device, {"type": "key", "key": "reboot"})


def test_text_is_quoted_and_spaces_encoded(device):
    assert devices.input_command(device, {"type": "text", "text": "hi there"}) == "input text hi%sthere"
    assert devices.input_command(device, {"type": "text", "text": "a'; reboot"}) == """input text 'a'"'"';%sreboot'"""
    with pytest.raises(ValueError):
        devices.input_command(device, {"type": "text", "text": "grüß"})


@pytest.mark.parametrize("event", [
    {"type": "tap", "x": 1.5, "y": 0.1}, {"type": "tap", "x": "0.1", "y": 0.1}, {"type": "tap", "x": True, "y": 0},
    {"type": "swipe", "x1": 0, "y1": 0, "x2": 1, "y2": 1, "ms": 0}, {"type": "text", "text": ""},
    {"type": "shell", "command": "reboot"}])
def test_bad_input_rejected(device, event):
    with pytest.raises(ValueError):
        devices.input_command(device, event)


def test_stream_size_even_and_capped():
    assert devices.stream_size(1080, 2400) == (720, 1600)
    assert devices.stream_size(721, 1601) == (720, 1598)
    assert devices.stream_size(480, 801) == (480, 800)
