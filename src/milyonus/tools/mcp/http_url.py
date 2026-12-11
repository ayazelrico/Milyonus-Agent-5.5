"""Streamable HTTP endpoint checks for the MCP client.

``http`` is loopback only, the same bind rule as the memory server. ``https``
may name another host. The bearer token is never taken from the URL: userinfo,
query, and fragment are rejected, and the rejection does not repeat the URL.

This module does not open a socket. ``http://localhost`` is resolved later,
at connect time, and refused if any address is not loopback. An ``https``
hostname is not resolved here, so this check does not see the address a name
returns.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse

from milyonus.security.ssrf import METADATA_HOSTS


class MCPHTTPUrlError(ValueError):
    """The URL is not an endpoint this client will open.

    The message does not include the URL. A query or userinfo can hold a
    bearer token, and that value must not be copied into a startup error.
    """


def _reject(message: str) -> None:
    raise MCPHTTPUrlError(message)


def validate_streamable_http_url(url: object) -> str:
    """Return ``url`` when this client may open it.

    The URL is the full endpoint, path included. Nothing here appends
    ``/mcp``. International hostnames have to be written in punycode: the
    URL must be printable ASCII without whitespace.
    """
    if not isinstance(url, str) or not url:
        _reject("MCP HTTP URL must be an http loopback or https endpoint")
    if any(ord(char) < 33 or ord(char) > 126 for char in url):
        _reject("MCP HTTP URL must be printable ASCII without whitespace")
    if "?" in url or "#" in url or "\\" in url:
        _reject("MCP HTTP URL must not include a query, fragment, or backslash")
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        _reject("MCP HTTP URL port is not valid")
    # urlsplit lowercases the scheme, so ``HTTP://`` is checked as http.
    if parsed.scheme not in {"http", "https"}:
        _reject("MCP HTTP URL must be http or https")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        _reject("MCP HTTP URL must not include userinfo")
    if parsed.query or parsed.fragment:
        _reject("MCP HTTP URL must not include a query or fragment")
    if hostname is None or hostname == "" or hostname.lower() in METADATA_HOSTS:
        _reject("MCP HTTP URL host is not allowed")
    if port is not None and (port < 1 or port > 65535):
        _reject("MCP HTTP URL port is not valid")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and _blocked_address(address):
        _reject("MCP HTTP URL host is not allowed")
    if parsed.scheme == "http" and not _is_loopback_name(hostname):
        _reject("MCP HTTP URL must be a loopback address")
    return url


def _blocked_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Link-local, unspecified, and multicast. Loopback is allowed."""
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _blocked_address(mapped)
    return bool(ip.is_link_local or ip.is_unspecified or ip.is_multicast)


def _is_loopback_name(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return bool(ip.is_loopback)


def ensure_http_resolves_to_loopback(url: str) -> None:
    """Refuse ``http://localhost`` when a resolved address is not loopback.

    Literal loopback addresses are not resolved. ``https`` URLs are not
    resolved here.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http":
        return
    hostname = parsed.hostname
    if hostname is None or not _is_loopback_name(hostname):
        raise RuntimeError("MCP HTTP URL must be a loopback address")
    if hostname.lower() != "localhost":
        return
    port = parsed.port or 80
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise RuntimeError("MCP HTTP localhost did not resolve") from exc
    if not infos:
        raise RuntimeError("MCP HTTP localhost did not resolve")
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise RuntimeError("MCP HTTP localhost did not resolve to a loopback address") from exc
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        if not ip.is_loopback:
            raise RuntimeError("MCP HTTP localhost did not resolve to a loopback address")
