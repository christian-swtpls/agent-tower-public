"""A minimal DevTools (CDP) client over Chrome's browser websocket, with the standard library only.

The HTTP endpoints (/json/list, /json/new, /json/close) cover pages, but which window a tab is in and which tab opened
a popup (openerId) are only on the websocket. One short-lived connection per batch of commands is enough here.
"""
import base64
import json
import os
import socket
import struct
import urllib.request
from urllib.parse import urlsplit

CDP = os.environ.get("BROWSER_TMUX_CDP", "http://127.0.0.1:9222")


class CDPError(OSError):
    pass


class Browser:
    """`with Browser() as chrome: chrome.call("Target.getTargets")`."""

    def __init__(self, base=CDP, timeout=3.0):
        self.base, self.timeout, self.sock, self.next_id, self.buffer = base, timeout, None, 0, b""

    def __enter__(self):
        with urllib.request.urlopen(self.base + "/json/version", timeout=self.timeout) as response:
            ws = urlsplit(json.load(response)["webSocketDebuggerUrl"])
        host = urlsplit(self.base)
        self.sock = socket.create_connection((host.hostname, host.port or 80), timeout=self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {ws.path} HTTP/1.1\r\nHost: {host.netloc}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
                          .encode())
        while b"\r\n\r\n" not in self.buffer:
            self._fill()
        head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            self.sock.close()
            raise CDPError("websocket handshake refused")
        return self

    def __exit__(self, *_):
        try:
            self.sock.close()
        except OSError:
            pass

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise CDPError("connection closed")
        self.buffer += chunk

    def _take(self, count):
        while len(self.buffer) < count:
            self._fill()
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def _send(self, text):
        data = text.encode()
        mask = os.urandom(4)
        length = len(data)
        if length < 126:
            header = struct.pack("!BB", 0x81, 0x80 | length)
        elif length < 1 << 16:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, length)
        self.sock.sendall(header + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))

    def _receive(self):
        """The next complete text message (fragments joined; control frames skipped)."""
        parts = []
        while True:
            first, second = self._take(2)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._take(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._take(8))[0]
            mask = self._take(4) if second & 0x80 else None
            payload = self._take(length)
            if mask:
                payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
            opcode = first & 0x0F
            if opcode == 0x8:
                raise CDPError("connection closed")
            if opcode in (0x9, 0xA):
                continue   # ping / pong
            parts.append(payload)
            if first & 0x80:
                return b"".join(parts).decode()

    def call(self, method, _session=None, **params):
        """One command; `_session` sends it into an attached target (Target.attachToTarget with flatten)."""
        self.next_id += 1
        mine = self.next_id
        message = {"id": mine, "method": method, "params": params}
        if _session:
            message["sessionId"] = _session
        self._send(json.dumps(message))
        while True:
            reply = json.loads(self._receive())
            if reply.get("id") == mine:
                if "error" in reply:
                    raise CDPError(reply["error"].get("message", "error"))
                return reply.get("result", {})


def targets():
    """Chrome's targets with openerId where Chrome knows it: [{"targetId", "type", "url", "title", "openerId"?}]."""
    with Browser() as chrome:
        return chrome.call("Target.getTargets")["targetInfos"]


def tab_windows(ids):
    """Target id -> {"windowId", "bounds"} for each page Chrome can place in a window."""
    found = {}
    with Browser() as chrome:
        for target in ids:
            try:
                found[target] = chrome.call("Browser.getWindowForTarget", targetId=target)
            except CDPError:
                pass
    return found
