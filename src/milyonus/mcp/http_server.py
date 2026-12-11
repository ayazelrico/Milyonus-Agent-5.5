"""Streamable HTTP transport for the verified-memory MCP server.

One endpoint, ``POST /mcp``. The server speaks the streamable HTTP rules from
the 2025-03-26 and 2025-06-18 MCP transports:

* a JSON-RPC request is one POST, answered as ``application/json`` or as a
  single ``text/event-stream`` event when the client accepts only SSE;
* a notification or a client response is ``202`` with an empty body;
* ``GET`` is ``405`` — this server does not push messages, does not keep a
  session, and does not replay ``Last-Event-ID``;
* ``DELETE`` is ``405`` — no session id is issued.

Stdio stays the default. This transport never writes protocol bytes to stdout.

Security (local memory is still private):

* the listening socket is loopback. ``0.0.0.0``, ``::``, and any other
  non-loopback address are refused before ``listen``. The bound address is
  checked again from ``getsockname``.
* ``Host`` must be a loopback host on the listening port (``421`` otherwise).
  The machine's DNS name is not an allowed Host. ``server_name`` is not used.
* ``Origin``, when the client sends one, must be an ``http`` loopback origin
  (``403`` otherwise). A missing Origin is allowed (desktop clients omit it).
  ``Access-Control-Allow-Origin`` is the canonical loopback origin, never ``*``,
  and a rejected origin is not copied into the response.
* every request except a loopback CORS preflight needs
  ``Authorization: Bearer <token>``. The token is ``--token`` or
  ``MILYONUS_MCP_TOKEN``, at least 16 printable ASCII characters, with no
  whitespace. It is not read from the query string, not printed, and not
  written into error bodies. A failure is ``401`` and does not dispatch.
* one request at a time. Bodies above 1 MiB are ``413``. ``Transfer-Encoding``
  is rejected.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import sys
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Protocol

from milyonus.mcp.server import MemoryMCPServer

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_MAX_BODY_BYTES = 1_048_576
MCP_PATH = "/mcp"
TOKEN_ENV = "MILYONUS_MCP_TOKEN"
MIN_TOKEN_CHARS = 16

# Streamable HTTP exists from 2025-03-26. 2024-11-05 is the old HTTP+SSE
# transport, which this server does not implement. A missing header means
# 2025-03-26, per the spec.
_HTTP_PROTOCOL_VERSIONS = frozenset({"2025-03-26", "2025-06-18"})
# Same object the MCP HTTP client accepts. The client offers 2025-06-18.
HTTP_PROTOCOL_VERSIONS = _HTTP_PROTOCOL_VERSIONS
_ASSUMED_PROTOCOL = "2025-03-26"

_CORS_ALLOW_HEADERS = (
    "Content-Type, Accept, Authorization, MCP-Protocol-Version, Mcp-Session-Id, Last-Event-ID"
)
_JSON = "application/json; charset=utf-8"
_SSE = "text/event-stream; charset=utf-8"


class HttpBindError(ValueError):
    """The HTTP transport would listen somewhere other than loopback."""


class HttpTokenError(ValueError):
    """No usable bearer token was configured, so the server must not listen."""


class MCPMessageHandler(Protocol):
    """What the transport calls after the HTTP checks succeed."""

    async def handle_message(self, message: Any) -> dict[str, Any] | None: ...


def require_loopback_host(host: object) -> str:
    """Return a normalised loopback bind address, or raise :class:`HttpBindError`.

    Allowed: ``localhost``, and IP addresses for which ``ipaddress`` reports
    ``is_loopback`` (``127.0.0.0/8`` and ``::1``). ``0.0.0.0`` and ``::`` are
    not loopback and are refused.
    """
    if not isinstance(host, str):
        raise HttpBindError("MCP HTTP refuses to bind a non-loopback host")
    raw = host.strip()
    bracketed = len(raw) >= 2 and raw.startswith("[") and raw.endswith("]")
    candidate = raw[1:-1] if bracketed else raw
    if candidate.lower() == "localhost" and not bracketed:
        return "localhost"
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        raise HttpBindError("MCP HTTP refuses to bind a non-loopback host") from None
    if not address.is_loopback:
        raise HttpBindError("MCP HTTP refuses to bind a non-loopback host")
    return str(address)


def require_token(token: object) -> str:
    """Return ``token`` when it is strong enough to start the listener.

    The value is not included in the error. Empty, short, non-ASCII, and
    whitespace-containing tokens are the same failure: do not listen.
    """
    if (
        isinstance(token, str)
        and len(token) >= MIN_TOKEN_CHARS
        and token.isascii()
        and token.isprintable()
        and not any(char.isspace() for char in token)
    ):
        return token
    raise HttpTokenError(
        "MCP HTTP requires a bearer token of at least "
        f"{MIN_TOKEN_CHARS} printable ASCII characters with no whitespace "
        f"(--token or {TOKEN_ENV})"
    )


def tokens_match(provided: str, expected: str) -> bool:
    """Constant-time equality. A short or empty expected token never matches."""
    if len(expected) < MIN_TOKEN_CHARS:
        return False
    return hmac.compare_digest(
        hashlib.sha256(provided.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


def bearer_credential(header: str | None) -> str | None:
    """The token from ``Authorization: Bearer <token>``, or None.

    The scheme is case-insensitive. The credential itself is not. A value with
    embedded whitespace is rejected so a second token cannot hide after it.
    """
    if header is None:
        return None
    text = header.strip()
    scheme, separator, rest = text.partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    credential = rest.strip()
    if not credential or any(char.isspace() for char in credential):
        return None
    return credential


def canonical_origin(header: str | None) -> str | None:
    """Canonical ``http`` loopback origin, or None when the header is unusable.

    ``None`` (header absent) is not passed here. An empty or non-loopback
    value returns None so the caller can answer ``403`` without copying the
    header into the response. The returned string is built from the parsed
    host and port, not from the raw header, so it cannot carry CR/LF.
    """
    if header is None:
        return None
    raw = header.strip()
    if not raw or any(char in raw for char in "\r\n\x00"):
        return None
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme != "http":
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path not in ("",) or parsed.query or parsed.fragment:
        return None
    if hostname is None or not _is_loopback_hostname(hostname):
        return None
    shown = f"[{hostname}]" if ":" in hostname else hostname
    if port is None:
        return f"http://{shown}"
    return f"http://{shown}:{port}"


def host_header_allowed(header: str | None, port: int) -> bool:
    """True when ``Host`` is a loopback name on the listening ``port``.

    The port must be the port we bound. A public DNS name that happens to
    resolve to 127.0.0.1 is rejected: that is the DNS-rebinding Host.
    """
    if header is None or port <= 0 or port > 65535:
        return False
    raw = header.strip()
    if not raw or any(char in raw for char in "\r\n\x00 ,"):
        return False
    try:
        parsed = urllib.parse.urlsplit("//" + raw)
        parsed_port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in ("",) or parsed.query or parsed.fragment:
        return False
    if hostname is None or parsed_port != port:
        return False
    return _is_loopback_hostname(hostname)


def response_mode(accept: str | None) -> str | None:
    """``json``, ``sse``, or None when the client accepts neither.

    A missing header is JSON. When both types are acceptable, JSON is used:
    this server has one response object and does not stream further events.
    """
    if accept is None:
        return "json"
    json_ok = False
    sse_ok = False
    for part in accept.split(","):
        piece = part.strip()
        if not piece:
            continue
        bits = [bit.strip() for bit in piece.split(";")]
        media = bits[0].lower()
        quality = 1.0
        for param in bits[1:]:
            if param.lower().startswith("q="):
                try:
                    quality = float(param[2:].strip())
                except ValueError:
                    quality = 0.0
        if quality <= 0:
            continue
        if media in {"application/json", "application/*", "*/*"}:
            json_ok = True
        elif media in {"text/event-stream", "text/*"}:
            sse_ok = True
    if json_ok:
        return "json"
    if sse_ok:
        return "sse"
    return None


def endpoint_url(host: str, port: int) -> str:
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}{MCP_PATH}"


def _is_loopback_hostname(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _sock_host_is_loopback(host: str) -> bool:
    """``getsockname`` host. A wildcard address is not loopback."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _BadHeader(Exception):
    """The same header was sent more than once."""


def _single_header(headers: Any, name: str) -> str | None:
    values = headers.get_all(name)
    if not values:
        return None
    if len(values) != 1:
        raise _BadHeader(name)
    return values[0]


@dataclass(frozen=True)
class _Outcome:
    status: int
    body: bytes
    content_type: str | None
    extra: tuple[tuple[str, str], ...] = ()


def _cors(origin: str | None, *, preflight: bool = False) -> tuple[tuple[str, str], ...]:
    if origin is None:
        return ()
    headers = [
        ("Access-Control-Allow-Origin", origin),
        ("Vary", "Origin"),
    ]
    if preflight:
        headers.append(("Access-Control-Allow-Methods", "POST"))
        headers.append(("Access-Control-Allow-Headers", _CORS_ALLOW_HEADERS))
        headers.append(("Access-Control-Max-Age", "600"))
    return tuple(headers)


def _problem(status: int, message: str, extra: tuple[tuple[str, str], ...] = ()) -> _Outcome:
    body = json.dumps({"error": message}, ensure_ascii=True).encode("ascii")
    return _Outcome(status, body, _JSON, extra)


def _parse_error() -> _Outcome:
    body = json.dumps(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
        ensure_ascii=True,
    ).encode("ascii")
    return _Outcome(400, body, _JSON)


def _classify(msg: Any) -> str:
    """``request``, ``notification``, ``response``, or ``invalid``.

    A JSON array is invalid here. Streamable HTTP carries one message per POST,
    and this server does not implement batches.
    """
    if isinstance(msg, list) or not isinstance(msg, dict):
        return "invalid"
    method = msg.get("method")
    has_method = isinstance(method, str) and bool(method)
    has_id = "id" in msg
    if has_method and has_id:
        return "request"
    if has_method and not has_id:
        return "notification"
    if not has_method and has_id and ("result" in msg or "error" in msg):
        return "response"
    return "invalid"


class StreamableHTTPServer:
    """Loopback HTTP listener in front of :meth:`MemoryMCPServer.handle_message`.

    ``mcp`` may be a handler, or a zero-argument factory. The factory runs on
    the thread that serves requests, which is the thread a sqlite store must
    be created on. ``run_http`` builds the store on that same thread.
    """

    def __init__(
        self,
        mcp: MCPMessageHandler | Callable[[], MCPMessageHandler],
        *,
        token: object,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    ) -> None:
        # Validate before any socket exists.
        self.host = require_loopback_host(host)
        self.token = require_token(token)
        if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
            raise HttpBindError("MCP HTTP port must be an integer from 0 to 65535")
        if (
            isinstance(max_body_bytes, bool)
            or not isinstance(max_body_bytes, int)
            or max_body_bytes < 1
            or max_body_bytes > DEFAULT_MAX_BODY_BYTES
        ):
            raise HttpBindError(f"MCP HTTP body limit must be 1..{DEFAULT_MAX_BODY_BYTES} bytes")
        self.port = port
        self.max_body_bytes = max_body_bytes
        self._factory: Callable[[], MCPMessageHandler] | None
        if callable(getattr(mcp, "handle_message", None)):
            self._mcp: MCPMessageHandler | None = mcp  # type: ignore[assignment]
            self._factory = None
        elif callable(mcp):
            self._mcp = None
            self._factory = mcp
        else:
            raise TypeError("MCP HTTP server requires a handle_message handler or a factory")
        self._httpd: HTTPServer | None = None
        self._listen_port = 0

    def start(self) -> tuple[str, int]:
        """Bind the loopback socket and return ``(host, port)`` from getsockname."""
        if self._httpd is not None:
            return self.bound_address
        handler = self._handler_class()
        httpd = HTTPServer((self.host, self.port), handler, bind_and_activate=True)
        sock_host, sock_port = httpd.socket.getsockname()[:2]
        if not _sock_host_is_loopback(sock_host):
            httpd.server_close()
            raise HttpBindError("MCP HTTP refuses to bind a non-loopback host")
        self._httpd = httpd
        self._listen_port = int(sock_port)
        return str(sock_host), self._listen_port

    @property
    def bound_address(self) -> tuple[str, int]:
        if self._httpd is None:
            raise HttpBindError("MCP HTTP is not listening")
        host, port = self._httpd.socket.getsockname()[:2]
        return str(host), int(port)

    def serve_forever(self) -> None:
        if self._httpd is None:
            self.start()
        # A factory opens sqlite on this thread, before the first request.
        self._handler()
        assert self._httpd is not None
        self._httpd.serve_forever(poll_interval=0.05)

    def shutdown(self) -> None:
        """Unblock :meth:`serve_forever`. Only call this while it is running."""
        if self._httpd is not None:
            self._httpd.shutdown()

    def close(self) -> None:
        if self._httpd is not None:
            self._httpd.server_close()
            self._httpd = None

    def _handler(self) -> MCPMessageHandler:
        if self._mcp is None:
            if self._factory is None:
                raise TypeError("MCP HTTP server has no handler")
            built = self._factory()
            if not callable(getattr(built, "handle_message", None)):
                raise TypeError("MCP HTTP factory must return a handle_message handler")
            self._mcp = built
        return self._mcp

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        transport = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            timeout = 15

            def handle_one_request(self) -> None:
                try:
                    self.raw_requestline = self.rfile.readline(65537)
                    if len(self.raw_requestline) > 65536:
                        self.close_connection = True
                        return
                    if not self.raw_requestline:
                        self.close_connection = True
                        return
                    if not self.parse_request():
                        return
                    transport.handle_http(self)
                    self.wfile.flush()
                except TimeoutError:
                    self.close_connection = True
                except Exception:
                    self.close_connection = True
                    transport._write_internal_error(self)

            def log_message(self, fmt: str, *args: Any) -> None:
                # The request target can carry a query string. Do not log it.
                return

            def log_error(self, fmt: str, *args: Any) -> None:
                return

            def log_request(self, code: object = "-", size: object = "-") -> None:
                return

        return Handler

    def handle_http(self, handler: BaseHTTPRequestHandler) -> None:
        try:
            outcome = self._decide(handler)
        except Exception:
            self._write_internal_error(handler)
            return
        self._write(handler, outcome)

    def _write_internal_error(self, handler: BaseHTTPRequestHandler) -> None:
        # Fixed body. Exception text can contain the bearer token or a row.
        try:
            self._write(handler, _problem(500, "internal error"))
        except Exception:
            return

    def _write(self, handler: BaseHTTPRequestHandler, outcome: _Outcome) -> None:
        # send_response_only does not log the request line.
        if getattr(handler, "_milyonus_started", False):
            return
        handler._milyonus_started = True
        handler.send_response_only(outcome.status)
        handler.send_header("Server", "milyonus-memory")
        handler.send_header("Date", handler.date_time_string())
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Connection", "close")
        if outcome.content_type is not None:
            handler.send_header("Content-Type", outcome.content_type)
        for key, value in outcome.extra:
            handler.send_header(key, value)
        handler.send_header("Content-Length", str(len(outcome.body)))
        handler.end_headers()
        if outcome.body:
            handler.wfile.write(outcome.body)

    def _decide(self, handler: BaseHTTPRequestHandler) -> _Outcome:
        target = handler.path or ""
        if not target.startswith("/"):
            return _problem(404, "not found")
        path = urllib.parse.urlsplit(target).path
        if path != MCP_PATH:
            return _problem(404, "not found")

        try:
            host = _single_header(handler.headers, "Host")
            origin_raw = _single_header(handler.headers, "Origin")
            authorization = _single_header(handler.headers, "Authorization")
            protocol = _single_header(handler.headers, "MCP-Protocol-Version")
            content_type = _single_header(handler.headers, "Content-Type")
            accept = _single_header(handler.headers, "Accept")
            transfer = _single_header(handler.headers, "Transfer-Encoding")
            content_length = _single_header(handler.headers, "Content-Length")
        except _BadHeader:
            return _problem(400, "duplicated header")

        if not host_header_allowed(host, self._listen_port):
            return _problem(421, "invalid host")

        origin: str | None
        if origin_raw is None:
            origin = None
        else:
            origin = canonical_origin(origin_raw)
            if origin is None:
                # Do not attach the rejected Origin to the response.
                return _problem(403, "invalid origin")

        command = handler.command.upper()
        if command == "OPTIONS":
            if origin is None:
                return _problem(405, "method not allowed", (("Allow", "POST"),))
            return _Outcome(204, b"", None, _cors(origin, preflight=True))

        # The query string is not a credential. `?token=` must not authenticate.
        if not tokens_match(bearer_credential(authorization) or "", self.token):
            extra = _cors(origin) + (("WWW-Authenticate", 'Bearer realm="milyonus-memory"'),)
            return _problem(401, "unauthorized", extra)

        if command != "POST":
            # GET would be the server-push SSE stream. This server has nothing
            # to push and does not resume a stream from Last-Event-ID.
            return _problem(405, "method not allowed", _cors(origin) + (("Allow", "POST"),))

        if protocol is not None and protocol.strip() not in _HTTP_PROTOCOL_VERSIONS:
            return _problem(400, "unsupported protocol version", _cors(origin))

        if transfer is not None:
            return _problem(400, "chunked transfer is not accepted", _cors(origin))

        if (
            content_type is None
            or content_type.split(";", 1)[0].strip().lower() != "application/json"
        ):
            return _problem(415, "unsupported media type", _cors(origin))

        mode = response_mode(accept)
        if mode is None:
            return _problem(406, "not acceptable", _cors(origin))

        body, failure = self._read_body(content_length, handler)
        if failure is not None:
            return _Outcome(
                failure.status, failure.body, failure.content_type, failure.extra + _cors(origin)
            )
        assert body is not None

        try:
            text = body.decode("utf-8")
            msg = json.loads(text)
        except (UnicodeDecodeError, ValueError):
            parsed = _parse_error()
            return _Outcome(parsed.status, parsed.body, parsed.content_type, _cors(origin))

        kind = _classify(msg)
        if kind == "invalid":
            return _problem(400, "invalid json-rpc message", _cors(origin))
        if kind in {"notification", "response"}:
            if kind == "notification":
                try:
                    self._dispatch(msg)
                except Exception:
                    return _problem(500, "internal error", _cors(origin))
            return _Outcome(202, b"", None, _cors(origin))

        try:
            result = self._dispatch(msg)
        except Exception:
            return _problem(500, "internal error", _cors(origin))
        if not isinstance(result, dict):
            return _problem(500, "internal error", _cors(origin))
        encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
        if mode == "sse":
            # One event, then the handler closes the connection. No id field:
            # events are not resumable.
            line = json.dumps(result, ensure_ascii=False)
            if "\n" in line or "\r" in line:
                line = json.dumps(result, ensure_ascii=True)
            payload = f"event: message\ndata: {line}\n\n".encode()
            return _Outcome(200, payload, _SSE, _cors(origin))
        return _Outcome(200, encoded, _JSON, _cors(origin))

    def _read_body(
        self, content_length: str | None, handler: BaseHTTPRequestHandler
    ) -> tuple[bytes | None, _Outcome | None]:
        if content_length is None:
            return None, _problem(411, "content length required")
        text = content_length.strip()
        if not text.isdigit() or len(text) > 10:
            return None, _problem(400, "invalid content length")
        length = int(text)
        if length > self.max_body_bytes:
            return None, _problem(413, "request body too large")
        if length <= 0:
            return None, _problem(400, "empty body")
        body = handler.rfile.read(length)
        if len(body) != length:
            return None, _problem(400, "truncated body")
        return body, None

    def _dispatch(self, msg: Any) -> dict[str, Any] | None:
        return asyncio.run(self._handler().handle_message(msg))


def run_http(
    server: MemoryMCPServer | Callable[[], MemoryMCPServer] | None = None,
    *,
    token: str | None = None,
    host: str | None = None,
    port: int | None = None,
) -> None:
    """Listen until interrupted. The listening URL is written to stderr.

    The bearer token is not written. Token, bind address, and port are checked
    before the memory store is opened and before the socket is bound. With no
    ``server``, the store for the current home is opened on this thread.
    ``serve_forever`` then runs on this same thread. A factory is called later,
    on the serving thread, for callers that serve somewhere else.
    """
    chosen_token = require_token(token if token is not None else os.environ.get(TOKEN_ENV))
    chosen_host = require_loopback_host(DEFAULT_HOST if host is None else host)
    chosen_port = DEFAULT_PORT if port is None else port
    if (
        isinstance(chosen_port, bool)
        or not isinstance(chosen_port, int)
        or chosen_port < 0
        or chosen_port > 65535
    ):
        raise HttpBindError("MCP HTTP port must be an integer from 0 to 65535")
    handler: MemoryMCPServer | Callable[[], MemoryMCPServer]
    if server is None:
        from milyonus.config.loader import load_config

        handler = MemoryMCPServer(config=load_config().memory)
    else:
        handler = server
    httpd = StreamableHTTPServer(
        handler,
        token=chosen_token,
        host=chosen_host,
        port=chosen_port,
    )
    bound_host, bound_port = httpd.start()
    print(f"listening on {endpoint_url(bound_host, bound_port)}", file=sys.stderr, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        return
    finally:
        httpd.close()


# Re-exported so callers can document the version a missing header implies.
ASSUMED_PROTOCOL = _ASSUMED_PROTOCOL
