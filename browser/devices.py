"""Android devices as tower tabs: find them, stream their screen, send them touches, keys and text.

Every device the tower's adb can reach gets its own tab:
- devices on the tower's own adb server: in a container that means `adb connect host:port` ones (a cloud emulator,
  a phone with wireless debugging), since USB isn't passed in;
- phones described in ~/.config/phones/<name>.conf (the `phone` command's files, skills/android-phone) that sit
  behind another machine's adb server (ADB_SERVER=host:port, e.g. a Mac running emulators). On such a server only
  the configured SERIAL is shown (all its devices if SERIAL is unset), never other people's devices by accident.

The picture comes from the device itself: `screenrecord` streams H.264 over adb (which, unlike scrcpy's extra
socket, also works through a remote adb server) and ffmpeg turns it into JPEG frames that each viewer pulls at its
own pace, like the Chrome tab (desktop.Frames). A device whose screenrecord fails falls back to screenshots.
Input goes through one long-lived `adb shell` per device: `input tap/swipe/keyevent/text` with positions sent as
fractions of the screen, so the page needs no device sizes.
"""
import json
import os
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path

HOME = Path.home()
PHONES = HOME / ".config" / "phones"
LEASES = HOME / ".local" / "share" / "phones" / "leases"
FFMPEG = "/usr/bin/ffmpeg"
JPEG_QUALITY = 7      # ffmpeg -q:v, 2 (best) .. 31
MAX_WIDTH = 720       # the stream is scaled down to this; taps use fractions, so any size works
LEASE_IDLE_S = 2 * 3600
SERIAL = re.compile(r"[A-Za-z0-9._:\-]{1,64}")
SERVER = re.compile(r"[A-Za-z0-9.\-]{1,253}:\d{1,5}")
KEYCODES = {"back": 4, "home": 3, "recents": 187, "enter": 66, "backspace": 67, "delete": 112, "tab": 61,
            "escape": 111, "up": 19, "down": 20, "left": 21, "right": 22, "power": 26, "volume_up": 24,
            "volume_down": 25, "menu": 82}


def adb_path():
    """The real adb: never ~/.local/bin/adb, which is the `phone` wrapper and wants a lease."""
    for candidate in (os.environ.get("TOWER_ADB"), HOME / ".local/share/phones/adb-real",
                      HOME / ".local/share/phones/platform-tools/adb", "/usr/bin/adb"):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def adb_env(server):
    env = dict(os.environ)
    env.pop("ANDROID_SERIAL", None)
    if server:
        env["ADB_SERVER_SOCKET"] = "tcp:" + server
    else:
        env.pop("ADB_SERVER_SOCKET", None)
    return env


def adb_command(server, serial, *args):
    adb = adb_path()
    if not adb:
        raise OSError("adb is not installed")
    return [adb, *(["-s", serial] if serial else []), *args], adb_env(server)


def run_adb(server, serial, *args, timeout=10, text=True):
    command, env = adb_command(server, serial, *args)
    return subprocess.run(command, env=env, capture_output=True, timeout=timeout, text=text)


def parse_devices(output):
    """`adb devices -l` -> [{"serial", "state", "model"}]."""
    found = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0] == "List" or not SERIAL.fullmatch(parts[0]):
            continue
        info = dict(part.split(":", 1) for part in parts[2:] if ":" in part)
        found.append({"serial": parts[0], "state": parts[1], "model": info.get("model", "").replace("_", " ")})
    return found


def read_conf(path):
    """KEY=VALUE lines (shell quoting, # comments), as the `phone` command reads them."""
    values = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            parts = shlex.split(value, comments=True)
            values[key.strip()] = " ".join(parts)
    return values


def configured():
    """The phones in ~/.config/phones: {(server, serial): conf}; server "" is the tower's own adb server."""
    phones = {}
    if not PHONES.is_dir():
        return phones
    for path in sorted(PHONES.glob("*.conf")):
        try:
            conf = read_conf(path)
        except (OSError, ValueError):
            continue
        conf["NAME"] = path.stem
        server = conf.get("ADB_SERVER", "")
        if server:
            if SERVER.fullmatch(server):
                phones[(server, conf.get("SERIAL", ""))] = conf
        elif SERIAL.fullmatch(conf.get("ADB", "")):
            phones[("", conf["ADB"])] = conf
    return phones


def holder(name):
    """Who leased this phone with `phone use` (approximate: the page only shows it)."""
    path = LEASES / name
    try:
        if time.time() - path.stat().st_mtime > LEASE_IDLE_S:
            return None
        return json.loads(path.read_text()).get("label")
    except (OSError, ValueError):
        return None


def device_id(server, serial):
    return f"{server}/{serial}"


_cache = (0.0, [])
_cache_lock = threading.Lock()


def devices(max_age=3.0):
    """[{id, name, serial, server, model, desc, holder}] of every online device; cached, as each page polls it."""
    global _cache
    with _cache_lock:
        if time.monotonic() - _cache[0] < max_age:
            return _cache[1]
        phones = configured()
        found = {}
        for server in sorted({""} | {server for server, _ in phones}):
            try:
                result = run_adb(server, None, "devices", "-l", timeout=5)
            except (OSError, subprocess.SubprocessError):
                continue
            if result.returncode:
                continue
            for device in parse_devices(result.stdout):
                if device["state"] != "device":
                    continue
                conf = phones.get((server, device["serial"])) or phones.get((server, ""))
                if server and not conf:
                    continue   # someone else's adb server: only the devices configured for it
                name = conf["NAME"] if conf else (device["model"] or device["serial"])
                found[(server, device["serial"])] = {
                    "id": device_id(server, device["serial"]), "name": name, "serial": device["serial"],
                    "server": server, "model": device["model"], "desc": (conf or {}).get("DESC", ""),
                    "holder": holder(conf["NAME"]) if conf else None}
        _cache = (time.monotonic(), sorted(found.values(), key=lambda item: (item["name"], item["id"])))
        return _cache[1]


def find(ident):
    """The device with this id, if it is online right now (ids from the page are never trusted otherwise)."""
    return next((device for device in devices() if device["id"] == ident), None)


def screen_size(device):
    """(width, height) in pixels, from `wm size` (an override wins over the physical size)."""
    output = run_adb(device["server"], device["serial"], "shell", "wm", "size", timeout=8).stdout
    sizes = dict(re.findall(r"(Physical|Override) size: (\d+x\d+)", output))
    width, height = map(int, (sizes.get("Override") or sizes.get("Physical") or "0x0").split("x"))
    if not width or not height:
        raise ValueError("unknown screen size")
    return width, height


def stream_size(width, height):
    """The recorded size: at most MAX_WIDTH wide, even numbers (the H.264 encoder wants them)."""
    if width > MAX_WIDTH:
        width, height = MAX_WIDTH, round(height * MAX_WIDTH / width)
    return width - width % 2, height - height % 2


class Stream:
    """One shared capture per device; viewers pull the newest frame (see desktop.Frames). Stops when unwatched.

    screenrecord only sends a frame when the screen changes, and the decoder hands a frame over only once the next
    one starts, so the stream alone stops one step short of where the screen came to rest (mid-animation). So a
    settle thread takes one real screenshot whenever things went quiet for SETTLE_S after a frame or an input: the
    stream carries the motion, the screenshot the exact final picture (and a quick first one).
    """
    IDLE_S = 10
    RECORD_S = 170   # screenrecord stops by itself after 180 s; start the next one just before
    SETTLE_S = 0.6

    def __init__(self, device):
        self.device = device
        self.ready = threading.Condition()
        self.frame, self.kind, self.seq, self.last_request = b"", "image/jpeg", 0, 0.0
        self.threads = []
        self.size = None
        self.activity, self.settled = time.monotonic(), False

    def latest(self, after, timeout=2.0):
        """(seq, data, content type); seq == after means nothing new yet (a still screen sends no frames)."""
        with self.ready:
            self.last_request = time.monotonic()
            if not any(thread.is_alive() for thread in self.threads):
                self.threads = [threading.Thread(target=target, daemon=True) for target in (self._run, self._settle)]
                for thread in self.threads:
                    thread.start()
            self.ready.wait_for(lambda: self.seq > after and self.frame, timeout)
            return self.seq, self.frame, self.kind

    def poke(self):
        """Something was sent to the device: take a fresh screenshot once it settles."""
        with self.ready:
            self.activity, self.settled = time.monotonic(), False

    def _publish(self, frame, kind, settled=False):
        with self.ready:
            self.frame, self.kind, self.seq = frame, kind, self.seq + 1
            if not settled:
                self.activity, self.settled = time.monotonic(), False
            self.ready.notify_all()

    def _watched(self):
        return time.monotonic() - self.last_request < self.IDLE_S

    def _run(self):
        failures = 0
        while self._watched():
            try:
                self.size = screen_size(self.device)
                if failures < 3:
                    before, started = self.seq, time.monotonic()
                    self._record()
                    quick = time.monotonic() - started < 5
                    failures = failures + 1 if quick and self.seq == before else 0
                else:
                    while self._watched():   # no working screenrecord: screenshots only
                        self._publish(self.screenshot(), "image/jpeg", settled=True)
                        time.sleep(0.3)
            except (OSError, subprocess.SubprocessError, ValueError):
                time.sleep(2)

    def _settle(self):
        while self._watched():
            time.sleep(0.15)
            with self.ready:
                due = not self.settled and time.monotonic() - self.activity > self.SETTLE_S
                if due:
                    self.settled = True
            if due:
                try:
                    self._publish(self.screenshot(), "image/jpeg", settled=True)
                except (OSError, subprocess.SubprocessError, ValueError):
                    pass

    def screenshot(self):
        """One screenshot as a JPEG of the stream's size (screencap's PNG is large on a slow link's far side)."""
        result = run_adb(self.device["server"], self.device["serial"], "exec-out", "screencap", "-p",
                         timeout=10, text=False)
        if result.returncode or not result.stdout.startswith(b"\x89PNG"):
            raise ValueError("screencap failed")
        width, height = stream_size(*(self.size or screen_size(self.device)))
        jpeg = subprocess.run([FFMPEG, "-loglevel", "error", "-f", "png_pipe", "-i", "pipe:0", "-vf",
                               f"scale={width}:{height}", "-frames:v", "1", "-f", "mjpeg", "-pix_fmt", "yuvj420p",
                               "-q:v", str(JPEG_QUALITY), "-"], input=result.stdout, capture_output=True, timeout=10)
        if jpeg.returncode or not jpeg.stdout.startswith(b"\xff\xd8"):
            raise ValueError("screenshot conversion failed")
        return jpeg.stdout

    def _record(self):
        width, height = stream_size(*self.size)
        command, env = adb_command(self.device["server"], self.device["serial"], "exec-out", "screenrecord",
                                   "--output-format=h264", "--bit-rate", "4000000", "--size", f"{width}x{height}",
                                   "--time-limit", str(self.RECORD_S + 10), "-")
        record = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        # No -fflags nobuffer: with it ffmpeg never starts on this raw stream. yuvj420p: mjpeg wants full range.
        decode = subprocess.Popen([FFMPEG, "-loglevel", "error", "-flags", "low_delay", "-probesize", "32",
                                   "-analyzeduration", "0", "-f", "h264", "-i", "pipe:0", "-f", "image2pipe",
                                   "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", str(JPEG_QUALITY), "-"],
                                  stdin=record.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        record.stdout.close()   # ffmpeg owns it now
        started, buffer = time.monotonic(), b""
        try:
            while chunk := decode.stdout.read1(65536):
                buffer += chunk
                # A JPEG ends with FF D9; inside the image data FF is always escaped, so this is the frame end.
                while (end := buffer.find(b"\xff\xd9")) != -1:
                    frame, buffer = buffer[:end + 2], buffer[end + 2:]
                    start = frame.find(b"\xff\xd8")
                    if start != -1:
                        self._publish(frame[start:], "image/jpeg")
                if not self._watched() or time.monotonic() - started > self.RECORD_S:
                    return
        finally:
            for process in (decode, record):
                process.kill()
                process.wait()


class Shell:
    """A long-lived `adb shell` that runs one input command per line (a new adb per tap would add ~100 ms)."""

    def __init__(self, device):
        self.device = device
        self.lock = threading.Lock()
        self.process = None

    def run(self, line):
        with self.lock:
            for _ in range(2):
                if self.process is None or self.process.poll() is not None:
                    command, env = adb_command(self.device["server"], self.device["serial"], "shell")
                    self.process = subprocess.Popen(command, env=env, stdin=subprocess.PIPE,
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    self.process.stdin.write((line + "\n").encode())
                    self.process.stdin.flush()
                    return
                except (BrokenPipeError, OSError):
                    self.process = None
            raise OSError("adb shell is not available")


_streams, _shells, _sizes = {}, {}, {}
_registry_lock = threading.Lock()


def stream(device):
    with _registry_lock:
        if device["id"] not in _streams:
            _streams[device["id"]] = Stream(device)
        return _streams[device["id"]]


def _shell(device):
    with _registry_lock:
        if device["id"] not in _shells:
            _shells[device["id"]] = Shell(device)
        return _shells[device["id"]]


def _size(device):
    known = _streams.get(device["id"])
    if known and known.size:
        return known.size
    if device["id"] not in _sizes:
        _sizes[device["id"]] = screen_size(device)
    return _sizes[device["id"]]


def _fraction(event, key):
    value = event.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
        raise ValueError(f"Bad {key}")
    return value


def _pixels(device, fx, fy):
    width, height = _size(device)
    return min(width - 1, int(fx * width)), min(height - 1, int(fy * height))


def input_command(device, event):
    """The `input …` shell line for one event from the page."""
    kind = event.get("type")
    if kind == "tap":
        return "input tap %d %d" % _pixels(device, _fraction(event, "x"), _fraction(event, "y"))
    if kind == "swipe":
        duration = event.get("ms", 300)
        if not isinstance(duration, int) or isinstance(duration, bool) or not 1 <= duration <= 10000:
            raise ValueError("Bad duration")
        x1, y1 = _pixels(device, _fraction(event, "x1"), _fraction(event, "y1"))
        x2, y2 = _pixels(device, _fraction(event, "x2"), _fraction(event, "y2"))
        return f"input swipe {x1} {y1} {x2} {y2} {duration}"
    if kind == "key":
        code = KEYCODES.get(event.get("key"))
        if code is None:
            raise ValueError("Bad key")
        return f"input keyevent {code}"
    if kind == "text":
        text = event.get("text")
        if not isinstance(text, str) or not text or len(text) > 2000:
            raise ValueError("Bad text")
        if not all(" " <= char <= "~" for char in text):
            raise ValueError("Only plain ASCII text can be typed this way; use the device's own keyboard")
        # `input text` stops at a real space and turns %s into one (a literal "%s" can't be typed this way).
        return "input text " + shlex.quote(text.replace(" ", "%s"))
    raise ValueError("Unknown input")


def apply_input(device, event):
    _shell(device).run(input_command(device, event))
    known = _streams.get(device["id"])
    if known:
        known.poke()
    return {}
