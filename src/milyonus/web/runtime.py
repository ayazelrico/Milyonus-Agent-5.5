"""Bind and token gates for the local web listener.

The acceptance rules are the memory MCP HTTP helpers (`require_loopback_host`,
`require_token`). The messages name this command and `MILYONUS_WEB_TOKEN`.
A refused host or token never includes the rejected value.
"""

from __future__ import annotations

import ipaddress

from milyonus.mcp.http_server import (
    MIN_TOKEN_CHARS,
    HttpBindError,
    HttpTokenError,
    require_loopback_host,
    require_token,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766
TOKEN_ENV = "MILYONUS_WEB_TOKEN"

_TOKEN_MESSAGE = (
    "milyonus web requires a bearer token of at least "
    f"{MIN_TOKEN_CHARS} printable ASCII characters with no whitespace "
    f"(--token or {TOKEN_ENV})"
)
_HOST_MESSAGE = "milyonus web refuses to bind a non-loopback host"
_PORT_MESSAGE = "milyonus web port must be an integer from 0 to 65535"


class WebBindError(ValueError):
    """The web server would listen somewhere other than loopback."""


class WebTokenError(ValueError):
    """No usable bearer token was configured, so the server must not listen."""


def check_token(token: object) -> str:
    """Return ``token`` when it meets the same bar as ``require_token``."""
    try:
        return require_token(token)
    except HttpTokenError:
        raise WebTokenError(_TOKEN_MESSAGE) from None


def check_host(host: object) -> str:
    """Return a normalised loopback bind address, or raise :class:`WebBindError`."""
    try:
        return require_loopback_host(host)
    except HttpBindError:
        raise WebBindError(_HOST_MESSAGE) from None


def check_port(port: object) -> int:
    """Return ``port`` when it is an integer from 0 to 65535.

    ``True`` is rejected. A bool is an ``int`` subclass, and it is not a port.
    """
    if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
        raise WebBindError(_PORT_MESSAGE)
    return port


def bound_host_is_loopback(host: str) -> bool:
    """``getsockname`` host. A wildcard address is not loopback."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def listen_url(host: str, port: int) -> str:
    """Loopback origin of the listening socket, without a path or a token."""
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}"
