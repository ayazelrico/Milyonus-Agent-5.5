"""Listen on loopback and serve the local chat page, session API, and memory inspector.

Token, host, and port are checked before the socket is created. The bound
address is checked from ``getsockname`` before ``listen``. The session store
opens later, on the serving thread, and only if the process actually serves.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
from pathlib import Path

import uvicorn

from milyonus.web.app import create_app
from milyonus.web.runtime import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    WebBindError,
    bound_host_is_loopback,
    check_host,
    check_port,
    check_token,
    listen_url,
)
from milyonus.web.store import settle_pending_approvals
from milyonus.web.turns import TurnRunner

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "WebBindError",
    "WebServer",
    "listen_url",
    "run_web",
]


def _bind(host: str, port: int) -> socket.socket:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise WebBindError("milyonus web refuses to bind a non-loopback host") from None
    if not infos:
        raise WebBindError("milyonus web refuses to bind a non-loopback host")
    family, socktype, proto, _canon, sockaddr = infos[0]
    sock = socket.socket(family, socktype, proto)
    try:
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(sockaddr)
    except OSError:
        sock.close()
        raise
    return sock


class WebServer:
    """One loopback listener for one home directory.

    Constructing the object does not bind. :meth:`start` binds and, only after
    ``getsockname`` is loopback, listens. :meth:`serve_forever` runs the app.
    """

    def __init__(
        self,
        *,
        token: object,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        db_path: Path | None = None,
        runner: TurnRunner | None = None,
    ) -> None:
        self.token = check_token(token)
        self.host = check_host(host)
        self.port = check_port(port)
        self.db_path = db_path
        self.runner = runner
        self.listen_host = ""
        self.listen_port = 0
        self._sock: socket.socket | None = None
        self._server: uvicorn.Server | None = None

    def start(self) -> tuple[str, int]:
        """Bind, confirm loopback, and listen. Return ``(host, port)``."""
        if self._sock is not None:
            return self.listen_host, self.listen_port
        sock = _bind(self.host, self.port)
        try:
            bound_host, bound_port = sock.getsockname()[:2]
            if not bound_host_is_loopback(str(bound_host)):
                raise WebBindError("milyonus web refuses to bind a non-loopback host")
            app = create_app(
                token=self.token,
                listen_port=int(bound_port),
                db_path=self.db_path,
                runner=self.runner,
            )
            config = uvicorn.Config(
                app,
                host=str(bound_host),
                port=int(bound_port),
                log_level="warning",
                access_log=False,
                lifespan="on",
                workers=1,
                proxy_headers=False,
                server_header=False,
                use_colors=False,
                timeout_graceful_shutdown=2,
            )
            self._server = uvicorn.Server(config)
            self._server.install_signal_handlers = False
            # Pending approvals from a previous process cannot authorize a call.
            # getsockname was loopback. Listen only after both checks.
            settle_pending_approvals(self.db_path)
            sock.listen(socket.SOMAXCONN)
        except Exception:
            sock.close()
            self._server = None
            raise
        self._sock = sock
        self.listen_host = str(bound_host)
        self.listen_port = int(bound_port)
        return self.listen_host, self.listen_port

    @property
    def started(self) -> bool:
        return self._server is not None and bool(self._server.started)

    def serve_forever(self) -> None:
        """Serve until :meth:`shutdown`. Signal handlers only on the main thread."""
        if self._server is None or self._sock is None:
            self.start()
        assert self._server is not None and self._sock is not None
        self._server.install_signal_handlers = threading.current_thread() is threading.main_thread()
        asyncio.run(self._server.serve(sockets=[self._sock]))

    def shutdown(self) -> None:
        """Ask :meth:`serve_forever` to return. Safe before it has started."""
        if self._server is not None:
            self._server.should_exit = True

    def close(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None


def run_web(
    *,
    token: object,
    host: str | None = None,
    port: int | None = None,
    db_path: Path | None = None,
) -> None:
    """Listen until interrupted. The URL is written to stderr. The token is not.

    The store for ``db_path``, or the current home when ``db_path`` is omitted,
    opens on the serving thread after the socket is listening.
    """
    import sys

    server = WebServer(
        token=token,
        host=DEFAULT_HOST if host is None else host,
        port=DEFAULT_PORT if port is None else port,
        db_path=db_path,
    )
    bound_host, bound_port = server.start()
    print(f"listening on {listen_url(bound_host, bound_port)}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return
    finally:
        server.shutdown()
        server.close()
