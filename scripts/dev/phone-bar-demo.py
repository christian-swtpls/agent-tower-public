"""Serve the browser terminal page from this checkout on its own socket, for a side-by-side demo.

Unlike `window_bar.py` run directly, it starts neither the tab-owner watcher nor the Chrome tab grouper: the live
server already runs both, and two copies would write the same files. Pair it with phone-bar-demo.caddy.
Usage: python3 scripts/dev/phone-bar-demo.py <socket> <tmux session>
"""
import os
import sys
from pathlib import Path

os.environ["BROWSER_TMUX_TAB_GROUPS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "browser"))
import window_bar  # noqa: E402

socket_name, session_name = sys.argv[1:]
Path(socket_name).unlink(missing_ok=True)
with window_bar.ThreadingUnixStreamServer(socket_name, window_bar.handler(session_name, "same-host")) as server:
    server.daemon_threads = True
    server.serve_forever()
