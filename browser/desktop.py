"""Stream the shared Chrome's window from the desktop session and send it mouse and keys.

The browser tab shows a live picture of Chrome's window on the X display, so its own tabs, address bar and dialogs
(passkeys, autofill, permissions) all work. Needs ffmpeg (x11grab) and xdotool. The display comes from
DISPLAY and XAUTHORITY in the service environment.
"""
import os
import re
import subprocess
import threading
import time

FFMPEG = "/usr/bin/ffmpeg"
XDOTOOL = "/usr/bin/xdotool"
XCLIP = "/usr/bin/xclip"
FRAME_RATE = 12
JPEG_QUALITY = 7   # ffmpeg -q:v, 2 (best) .. 31
KEY_NAME = re.compile(r"[A-Za-z0-9_]{1,24}")
MODIFIERS = ("ctrl", "alt", "shift", "super")


def display_env():
    return {**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":1")}


def size():
    out = subprocess.check_output([XDOTOOL, "getdisplaygeometry"], env=display_env(), text=True, timeout=3)
    width, height = (int(value) for value in out.split())
    return width, height


def workarea():
    """(x, y, width, height) of the desktop below its panels, else the whole display."""
    try:
        out = subprocess.run(["/usr/bin/xprop", "-root", "_NET_WORKAREA"], env=display_env(), capture_output=True,
                             text=True, timeout=3).stdout
        x, y, width, height = (int(value) for value in out.split("=", 1)[1].split(",")[:4])
        return x, y, width, height
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return (0, 0, *size())


def _frame_extents(window):
    """(left, right, top, bottom) shadow a client-side-decorated window draws around itself."""
    try:
        out = subprocess.run(["/usr/bin/xprop", "-id", window, "_GTK_FRAME_EXTENTS"], env=display_env(),
                             capture_output=True, text=True, timeout=3).stdout
        values = tuple(int(value) for value in out.split("=", 1)[1].split(","))
        return values if len(values) == 4 and all(0 <= value <= 200 for value in values) else (0, 0, 0, 0)
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return 0, 0, 0, 0


def region():
    """(x, y, width, height) of the largest visible Chrome window, else the whole display."""
    screen_w, screen_h = size()
    best = (0, 0, screen_w, screen_h, 0)
    try:
        ids = subprocess.run([XDOTOOL, "search", "--onlyvisible", "--class", "google-chrome|chromium"], env=display_env(),
                             capture_output=True, text=True, timeout=3).stdout.split()
    except (OSError, subprocess.SubprocessError):
        ids = []
    for window in ids:
        try:
            shell = subprocess.run([XDOTOOL, "getwindowgeometry", "--shell", window], env=display_env(),
                                   capture_output=True, text=True, timeout=3).stdout
            geometry = dict(line.split("=", 1) for line in shell.split() if "=" in line)
            x, y, w, h = (int(geometry[key]) for key in ("X", "Y", "WIDTH", "HEIGHT"))
        except (OSError, subprocess.SubprocessError, KeyError, ValueError):
            continue
        # A window that is not maximized draws its own shadow inside its geometry: leave it out.
        left, right, top, bottom = _frame_extents(window)
        x, y, w, h = x + left, y + top, w - left - right, h - top - bottom
        # Clip to the screen; video sizes must be even.
        x, y = max(0, x), max(0, y)
        w, h = min(w, screen_w - x) // 2 * 2, min(h, screen_h - y) // 2 * 2
        if w >= 200 and h >= 200 and w * h > best[4]:
            best = (x, y, w, h, w * h)
    return best[:4]


WINDOW_ID = re.compile(r"0x[0-9a-f]{1,8}")
_TREE_LINE = re.compile(r'^\s*(0x[0-9a-f]+) "(.*)": \(')


def windows():
    """Visible Chrome windows, topmost first: [{"id": "0x…", "title": …}].

    Agents can open more than one window (new_window, popups, sign-in flows); the picture shows only the area of
    the largest, so the page lists them all and can bring one to the front. `xwininfo -tree` prints the root's
    children top to bottom, with or without a window manager (a manager's frame comes first, its client inside).
    """
    env = display_env()
    try:
        visible = subprocess.run([XDOTOOL, "search", "--onlyvisible", "--class", "google-chrome|chromium"], env=env,
                                 capture_output=True, text=True, timeout=3).stdout.split()
        tree = subprocess.run(["/usr/bin/xwininfo", "-root", "-tree"], env=env, capture_output=True, text=True,
                              timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    wanted = {hex(int(window)) for window in visible if window.isdigit()}
    found, seen = [], set()
    for line in tree.splitlines():
        match = _TREE_LINE.match(line)
        if not match or match[1] not in wanted or match[1] in seen:
            continue
        seen.add(match[1])
        geometry = re.search(r"\)\s+(\d+)x(\d+)\+-?\d+\+-?\d+\s+\+(-?\d+)\+(-?\d+)", line)
        if geometry and (int(geometry[1]) < 200 or int(geometry[2]) < 200):
            continue   # menus, bubbles and other small helper windows
        title = re.sub(r" - (Google Chrome|Chromium)$", "", match[2]) or "Chrome"
        window = {"id": match[1], "title": title}
        if geometry:
            window["box"] = [int(geometry[3]), int(geometry[4]), int(geometry[1]), int(geometry[2])]
        found.append(window)
    return found


def place_tabs(placed, tabs, xwindows, slack=120):
    """Page id -> X window id: which listed window each tab is in.

    `placed` is Chrome's Browser.getWindowForTarget per page ({"windowId", "bounds"}); Chrome's window ids are not X
    ids, so each Chrome window is matched to the X window closest in position and size (a window manager's frame
    makes them differ a little). When two are equally close, the one titled like one of its tabs wins (an X window
    is titled after its front tab). `tabs` gives page titles: {page id: title}.
    """
    groups = {}
    for page, found in placed.items():
        bounds = found.get("bounds") or {}
        box = [bounds.get(key) for key in ("left", "top", "width", "height")]
        if all(isinstance(value, (int, float)) for value in box):
            groups.setdefault(found.get("windowId"), {"box": box, "pages": []})["pages"].append(page)
    taken, result = set(), {}
    for group in sorted(groups.values(), key=lambda item: -len(item["pages"])):
        titles = {tabs.get(page) for page in group["pages"]}
        best = None
        for window in xwindows:
            if window["id"] in taken or "box" not in window:
                continue
            distance = sum(abs(a - b) for a, b in zip(group["box"], window["box"]))
            if distance > slack:
                continue
            key = (distance // 8, window["title"] not in titles)
            if best is None or key < best[0]:
                best = (key, window["id"])
        if best:
            taken.add(best[1])
            result.update({page: best[1] for page in group["pages"]})
    return result


def close_window(window, pages, close_page, close_picker=None):
    """Close one of windows().

    With tabs (`pages`): close them over DevTools, and Chrome closes the window with its last tab. Without tabs
    (Chrome's profile picker and the like): `close_picker()` first, which closes a profile picker over DevTools and
    says whether there was one; else Ctrl+Shift+W, sent only once that window really has the keyboard, so the keys
    can never land in another window. Never destroys or kills the X window, which would take Chrome down."""
    if not isinstance(window, str) or not WINDOW_ID.fullmatch(window):
        raise ValueError("Bad window")
    if window not in {found["id"] for found in windows()}:
        raise ValueError("Not a Chrome window")
    if pages:
        for page in pages:
            close_page(page)
        return
    if close_picker and close_picker():
        return
    raise_window(window)
    focused = subprocess.run([XDOTOOL, "getwindowfocus"], env=display_env(), capture_output=True, text=True,
                             timeout=3).stdout.strip()
    if not focused.isdigit() or int(focused) != int(window, 16):
        raise ValueError("Could not give that window the keyboard")
    _xdotool("key", "--clearmodifiers", "ctrl+shift+w")


def raise_window(window):
    """Bring one of windows() to the front and give it the keyboard."""
    if not isinstance(window, str) or not WINDOW_ID.fullmatch(window):
        raise ValueError("Bad window")
    if window not in {found["id"] for found in windows()}:
        raise ValueError("Not a Chrome window")
    # A window manager wants _NET_ACTIVE_WINDOW (windowactivate); without one (the Docker tower) raise and focus.
    try:
        _xdotool("windowactivate", window)
    except subprocess.SubprocessError:
        _xdotool("windowraise", window)
        _xdotool("windowfocus", window)
    global _region_cache
    _region_cache = (0.0, None)


_region_cache = (0.0, None)


def cached_region(max_age=1.0):
    """region(), reused for a second: input events come many times a second and the window rarely moves."""
    global _region_cache
    if _region_cache[1] is None or time.monotonic() - _region_cache[0] > max_age:
        _region_cache = (time.monotonic(), region())
    return _region_cache[1]


class Frames:
    """One shared capture of Chrome's window; each viewer pulls the newest frame when it is ready for one.

    Pushing a stream lets frames pile up in buffers on a slow link (a phone on mobile data), so the picture
    falls seconds behind. Pulling paces each viewer to its own connection and it always gets the latest frame.
    The capture stops after IDLE_S without requests and follows the window when it moves or resizes.
    """
    IDLE_S = 10
    REGION_CHECK_S = 2

    def __init__(self):
        self.ready = threading.Condition()
        self.frame, self.seq, self.last_request = b"", 0, 0.0
        self.thread = None

    def latest(self, after, timeout=2.0):
        """(seq, jpeg) of the newest frame after `after`, waiting up to `timeout`; seq 0 if none came."""
        with self.ready:
            self.last_request = time.monotonic()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
            if not self.ready.wait_for(lambda: self.seq > after and self.frame, timeout):
                return 0, b""
            return self.seq, self.frame

    def _run(self):
        try:
            while time.monotonic() - self.last_request < self.IDLE_S:
                area = region()
                self._capture(area)
        except (OSError, subprocess.SubprocessError, ValueError):
            time.sleep(1)

    def _capture(self, area):
        x, y, width, height = area
        command = [FFMPEG, "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "1", "-framerate", str(FRAME_RATE),
                   "-video_size", f"{width}x{height}", "-i", f"{os.environ.get('DISPLAY', ':1')}+{x},{y}",
                   "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", str(JPEG_QUALITY), "-"]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=display_env())
        buffer = b""
        checked = time.monotonic()
        try:
            while chunk := process.stdout.read1(65536):
                buffer += chunk
                # A JPEG ends with FF D9; inside the image data FF is always escaped, so this is the frame end.
                while (end := buffer.find(b"\xff\xd9")) != -1:
                    frame, buffer = buffer[:end + 2], buffer[end + 2:]
                    start = frame.find(b"\xff\xd8")
                    if start != -1:
                        with self.ready:
                            self.frame, self.seq = frame[start:], self.seq + 1
                            self.ready.notify_all()
                now = time.monotonic()
                if now - self.last_request > self.IDLE_S:
                    return
                if now - checked > self.REGION_CHECK_S:
                    checked = now
                    if region() != area:
                        return   # the window moved or resized: capture the new area
        finally:
            process.kill()
            process.wait()


frames = Frames()


def _xdotool(*args):
    subprocess.run([XDOTOOL, *args], env=display_env(), timeout=5, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _point(event, area):
    """Window-relative position from the page -> screen position."""
    left, top, width, height = area
    x, y = event.get("x"), event.get("y")
    if not all(isinstance(value, (int, float)) for value in (x, y)):
        raise ValueError("Missing position")
    return str(left + int(max(0, min(width - 1, x)))), str(top + int(max(0, min(height - 1, y))))


def _combo(event):
    """xdotool key combo such as ctrl+shift+t, from a key name and modifier names."""
    key, mods = event.get("key"), event.get("modifiers", [])
    if not isinstance(key, str) or not KEY_NAME.fullmatch(key):
        raise ValueError("Bad key")
    if not isinstance(mods, list) or any(mod not in MODIFIERS for mod in mods):
        raise ValueError("Bad modifiers")
    return "+".join([*dict.fromkeys(mods), key])


def apply_input(event):
    """Apply one input event. Returns a dict for the response (copy returns the copied text)."""
    kind = event.get("type")
    area = cached_region()
    button = event.get("button", 1)
    if kind in ("down", "up", "click") and button not in (1, 2, 3):
        raise ValueError("Bad button")
    if kind == "move":
        _xdotool("mousemove", *_point(event, area))
    elif kind in ("down", "up"):
        _xdotool("mousemove", *_point(event, area), "mouse" + kind, str(button))
    elif kind == "click":
        _xdotool("mousemove", *_point(event, area), "click", str(button))
    elif kind == "wheel":
        steps = event.get("steps")
        if not isinstance(steps, int) or steps == 0 or abs(steps) > 30:
            raise ValueError("Bad wheel steps")
        # X buttons 4/5 scroll up/down, 6/7 left/right.
        wheel_button = ("5" if steps > 0 else "4") if not event.get("horizontal") else ("7" if steps > 0 else "6")
        _xdotool("mousemove", *_point(event, area), "click", "--repeat", str(abs(steps)), "--delay", "0",
                 wheel_button)
    elif kind == "key":
        _xdotool("key", "--clearmodifiers", _combo(event))
    elif kind == "text":
        text = event.get("text")
        if not isinstance(text, str) or not text or len(text) > 20000:
            raise ValueError("Bad text")
        _xdotool("type", "--clearmodifiers", "--delay", "4", "--", text)
    elif kind == "copy":
        _xdotool("key", "--clearmodifiers", "ctrl+c")
        time.sleep(0.15)
        try:
            text = subprocess.run([XCLIP, "-o", "-selection", "clipboard"], env=display_env(), timeout=3,
                                  capture_output=True, text=True).stdout
        except (OSError, subprocess.SubprocessError):
            text = ""
        return {"text": text}
    else:
        raise ValueError("Unknown input")
    return {}
