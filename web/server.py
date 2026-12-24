"""Start the app on a free port and open it in the browser."""

from __future__ import annotations

import errno
import logging
import socket
import sys
import threading
import webbrowser

from werkzeug.serving import make_server

from blab.errors import UserFacingError
from blab.library import Library

from . import engine_pool
from .app import ANY_ADDRESS, LOCAL_NAMES, create_app
from .jobs import Runner

_BUSY = {errno.EADDRINUSE, errno.EACCES, 10013, 10048}  # the last two are Windows' own


def run(host: str, port: int, tries: int, open_browser: bool = True) -> bool:
    """Serve until Ctrl-C. False if an analysis was still busy when we stopped."""
    host = host.strip("[]") or "127.0.0.1"
    free = find_port(host, port, tries)
    lib = Library()
    runner = Runner(lib)
    app = create_app(lib, runner, host)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # not a line per request
    try:
        server = make_server(host, free, app, threaded=True)
    except SystemExit:  # werkzeug's answer to a port that was taken a moment ago
        raise UserFacingError(f"Port {free} is in use. Try again, or pass --port.") from None
    shown = "127.0.0.1" if host in ANY_ADDRESS else f"[{host}]" if ":" in host else host
    url = f"http://{shown}:{server.port}"
    if free != port and port:
        print(f"Port {port} is in use, so this is on port {free}.")
    print(f"Blunder Lab is running at {url} (press Ctrl-C to stop)")
    if host.lower() not in LOCAL_NAMES:
        print(
            "Warning: other devices on your network can open this too. There is no password: "
            "anyone who can reach it can see and delete your data. Use it only on a network "
            "you trust.",
            file=sys.stderr,
        )
    sys.stdout.flush()
    if open_browser:
        # The socket is listening already, so the browser cannot be too early.
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    finally:
        clean = runner.shutdown()
        engine_pool.close()
    return clean


def find_port(host: str, first: int, tries: int) -> int:
    """The first port from ``first`` on that nobody is using."""
    if first == 0:
        return 0
    last = min(first + tries, 65536)
    for port in range(first, last):
        try:
            family = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][0]
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                if sys.platform == "win32":  # there, a second program could share the port
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:  # a port that was closed a minute ago is free
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((host, port))
                return port
        except OSError as exc:
            if exc.errno not in _BUSY:
                raise UserFacingError(f"Cannot use the address {host}: {exc.strerror or exc}") from exc
    raise UserFacingError(
        f"Ports {first} to {last - 1} are all in use. Pick another one with --port."
    )
