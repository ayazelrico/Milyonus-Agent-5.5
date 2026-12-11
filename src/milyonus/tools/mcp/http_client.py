"""MCP Streamable HTTP client.

One endpoint, one JSON-RPC message per ``POST``. This is the streamable HTTP
transport from protocol revisions ``2025-03-26`` and ``2025-06-18``, the same
revisions the in-repo memory server accepts on ``POST /mcp``. It is not the
``2024-11-05`` HTTP+SSE transport (no ``event: endpoint`` follow, no second
URL). It does not speak ``2025-11-25`` or ``2026-07-28``.

The client offers ``2025-06-18``. It keeps the session only when the server
answers ``2025-06-18`` or ``2025-03-26``. Any other ``protocolVersion`` closes
the session before ``notifications/initialized``.

Wire rules, matching the memory server:

* ``Accept`` is ``application/json`` and ``text/event-stream``. A request is
  answered as one JSON object, or as SSE ``event: message`` events. A
  notification is HTTP 202 with an empty body.
* After ``initialize``, ``MCP-Protocol-Version`` is the accepted revision.
  The initialize POST itself sends the offered revision.
* No ``Origin`` header (a non-browser client). No GET stream, no
  ``Last-Event-ID``, and a dropped stream is not resumed.
* ``Mcp-Session-Id`` is stored only from the initialize response, then sent
  on later requests. Close sends ``DELETE`` when a session id was issued.
  HTTP 405 (this server does not keep a session) completes the close.
* ``http`` URLs are loopback. ``https`` may be another host. Redirects are
  not followed. ``HTTP_PROXY`` / ``ALL_PROXY`` / ``.netrc`` are not used, so
  the bearer token is not sent to a proxy.
* The request body is at most the server's 1 MiB cap. A response larger than
  10 MiB (the stdio client's frame cap) is an error.
* Tool text is redacted. The bearer token is not copied into errors.
* A server ``elicitation/create`` on the response stream is answered with a
  separate POST before the rest of that stream is read. The answer is
  ``decline`` unless the approval gate allows the exact default content.
  URL elicitation is rejected and is not opened. The reply expects HTTP 202
  and an empty body. Any other server request is method-not-found.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from milyonus.mcp.http_server import DEFAULT_MAX_BODY_BYTES, HTTP_PROTOCOL_VERSIONS
from milyonus.security.redact import redact
from milyonus.tools.mcp.client import bind_mcp_tools, mcp_tool_text
from milyonus.tools.mcp.elicitation import (
    client_capabilities,
    is_server_request,
    response_for_server_request,
)
from milyonus.tools.mcp.http_url import (
    ensure_http_resolves_to_loopback,
    validate_streamable_http_url,
)
from milyonus.tools.registry import Tool
from milyonus.version import __version__

# Newest revision this client and the memory server's HTTP transport share.
OFFERED_PROTOCOL = "2025-06-18"
# Same ceiling as the stdio client. The server's request cap is smaller.
_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
# Visible ASCII, long enough for a UUID or a JWT, short of an unbounded header.
_MAX_SESSION_ID = 1024
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
# One SSE event ends at a blank line. ``\r\n\r\n`` is checked before ``\n\n``.
_SSE_BOUNDARY = re.compile(r"\r\n\r\n|\n\n|\r\r")


@dataclass(frozen=True)
class _Reply:
    status: int
    media: str | None
    body: bytes
    session: str | None


def _header_token(token: str) -> str:
    """A bearer credential that can sit in one header line, or an error.

    The token is not included in the error.
    """
    if (
        token
        and token.isascii()
        and token.isprintable()
        and not any(char.isspace() for char in token)
    ):
        return token
    raise RuntimeError("MCP HTTP bearer token cannot be sent as a header")


def _media_type(header: str | None) -> str | None:
    if header is None:
        return None
    media = header.split(";", 1)[0].strip().lower()
    return media or None


def _decode_body(body: bytes) -> str:
    try:
        return body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RuntimeError("MCP HTTP response is not UTF-8") from exc


def _decode_object(text: str, *, event: bool) -> dict:
    label = "event" if event else "response"
    try:
        msg, end = json.JSONDecoder().raw_decode(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"MCP HTTP {label} is not JSON") from exc
    if text[end:].strip():
        raise RuntimeError(f"MCP HTTP {label} contains more than one JSON value")
    if not isinstance(msg, dict):
        raise RuntimeError("MCP HTTP message is not a JSON object")
    return msg


def _parse_sse(text: str) -> list[dict]:
    """JSON-RPC objects from SSE ``message`` events.

    A missing event name is ``message``. Other event names are ignored, so an
    old HTTP+SSE ``endpoint`` event is not followed. ``id`` and ``retry`` are
    ignored: this client does not resume with ``Last-Event-ID``.
    """
    messages: list[dict] = []
    data_lines: list[str] = []
    event_name: str | None = None

    def flush() -> None:
        nonlocal data_lines, event_name
        if data_lines and (event_name or "message") == "message":
            raw = "\n".join(data_lines)
            if raw:
                messages.append(_decode_object(raw, event=True))
        data_lines = []
        event_name = None

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized and not normalized.endswith("\n"):
        normalized += "\n"
    for line in normalized.split("\n"):
        if line == "":
            flush()
            continue
        if line.startswith(":"):
            continue
        field, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event_name = value
    flush()
    return messages


def _valid_session_id(value: str) -> str | None:
    """Visible ASCII (0x21–0x7E), no comma, bounded length. Else None."""
    if not value or len(value) > _MAX_SESSION_ID or "," in value:
        return None
    for char in value:
        code = ord(char)
        if code < 0x21 or code > 0x7E:
            return None
    return value


class StreamableHTTPClient:
    """Speak Streamable HTTP to one MCP endpoint and expose its tools."""

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        client: httpx.AsyncClient | None = None,
        max_request_bytes: int | None = None,
        max_response_bytes: int | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.url = validate_streamable_http_url(url)
        self._token = None if token is None else _header_token(token)
        self._http = client
        self._owns_http = client is None
        self._max_request_bytes = _positive_cap(max_request_bytes, DEFAULT_MAX_BODY_BYTES)
        self._max_response_bytes = _positive_cap(max_response_bytes, _MAX_RESPONSE_BYTES)
        self._timeout = timeout
        self._next_id = 0
        self._lock = asyncio.Lock()
        self._session_id: str | None = None
        self.protocol_version: str | None = None
        # Config name, so an approval prompt can say which server asked.
        # ``danger`` until ``as_tools`` applies the server's configured risk.
        self.server_name = "mcp"
        self.server_risk = "danger"

    def _open_http(self) -> httpx.AsyncClient:
        if self._http is None:
            # trust_env off: do not send the bearer token to an HTTP_PROXY.
            # follow_redirects off: do not leak it to a Location target.
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout),
                follow_redirects=False,
                trust_env=False,
            )
            self._owns_http = True
        return self._http

    async def start(self) -> None:
        self._open_http()
        try:
            ensure_http_resolves_to_loopback(self.url)
            async with self._lock:
                result = await self._request_locked(
                    "initialize",
                    {
                        "protocolVersion": OFFERED_PROTOCOL,
                        "capabilities": client_capabilities(OFFERED_PROTOCOL),
                        "clientInfo": {"name": "milyonus", "version": __version__},
                    },
                    adopt_session=True,
                )
                version = result.get("protocolVersion")
                if version not in HTTP_PROTOCOL_VERSIONS:
                    raise RuntimeError(f"unsupported MCP protocol version: {version!r}")
                self.protocol_version = version
                await self._notify_locked("notifications/initialized", {})
        except BaseException:
            with contextlib.suppress(Exception):
                await self.close()
            raise

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._request("tools/list", {})
        return result.get("tools", [])

    async def call_tool(self, name: str, arguments: dict) -> str:
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        return mcp_tool_text(result)

    async def as_tools(self, *, prefix: str = "mcp", risk: str = "caution") -> list[Tool]:
        """Wrap the server's tools as Milyonus Tools (namespaced by prefix)."""
        self.server_risk = risk
        return bind_mcp_tools(self, await self.list_tools(), prefix=prefix, risk=risk)

    async def close(self) -> None:
        """DELETE the session when one was issued, then close an owned client.

        HTTP 405 means the server kept no session. That completes the close.
        Failures here are ignored so teardown still finishes.
        """
        session = self._session_id
        self._session_id = None
        http = self._http
        if self._owns_http:
            self._http = None
        if http is None:
            return
        try:
            if session is not None:
                await self._delete(http, session)
        finally:
            if self._owns_http:
                with contextlib.suppress(Exception):
                    await http.aclose()

    def _protocol_header(self) -> str:
        return self.protocol_version or OFFERED_PROTOCOL

    def _headers(self, *, body: bool) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self._protocol_header(),
        }
        if body:
            headers["Content-Type"] = "application/json"
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id is not None:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _scrub(self, text: str) -> str:
        if self._token:
            text = text.replace(self._token, "[REDACTED]")
        return redact(text)

    def _fail(self, message: str, body: bytes | None = None) -> RuntimeError:
        text = message
        if body:
            snippet = body[:200].decode("utf-8", errors="replace")
            text = f"{message}: {snippet}"
        return RuntimeError(self._scrub(text))

    async def _request(self, method: str, params: dict) -> dict:
        async with self._lock:
            return await self._request_locked(method, params, adopt_session=False)

    async def _request_locked(self, method: str, params: dict, *, adopt_session: bool) -> dict:
        self._next_id += 1
        rid = self._next_id
        matched: dict | None = None
        async for msg in self._iter_post_messages(
            {"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
            adopt_session=adopt_session,
        ):
            if is_server_request(msg):
                if msg.get("id") == rid:
                    raise RuntimeError("MCP server request used the client's request id")
                await self._reply_to_server(msg)
                continue
            if msg.get("id") != rid:
                continue
            if matched is not None:
                raise RuntimeError("MCP HTTP response id was repeated")
            matched = msg
        if matched is None:
            raise RuntimeError("MCP HTTP response id did not match")
        if "error" in matched:
            raise RuntimeError(self._scrub(str(matched["error"])))
        result = matched.get("result", {})
        if not isinstance(result, dict):
            raise RuntimeError("MCP result is not a JSON object")
        return result

    async def _reply_to_server(self, msg: dict) -> None:
        """POST the JSON-RPC response for a server request. Expect 202, no body.

        This runs while the original response stream is still open, so the
        server can finish that stream after it sees the decision.
        """
        payload = await response_for_server_request(
            msg, server=self.server_name, risk=self.server_risk
        )
        reply = await self._post(payload, adopt_session=False)
        self._reject_redirect(reply)
        if reply.status != 202:
            raise self._fail(f"MCP HTTP client response returned {reply.status}", reply.body)
        if reply.body.strip():
            raise RuntimeError("MCP HTTP client response returned a body")

    async def _notify_locked(self, method: str, params: dict | None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        reply = await self._post(payload, adopt_session=False)
        self._reject_redirect(reply)
        if reply.status != 202:
            raise self._fail(f"MCP HTTP notification returned {reply.status}", reply.body)
        if reply.body.strip():
            raise RuntimeError("MCP HTTP notification returned a body")

    def _reject_redirect(self, reply: _Reply) -> None:
        if reply.status in _REDIRECTS:
            raise RuntimeError("MCP HTTP redirect was not followed")

    async def _post(self, payload: dict, *, adopt_session: bool) -> _Reply:
        http = self._http
        if http is None:
            raise RuntimeError("MCP server is not running")
        encoded = json.dumps(payload).encode("utf-8")
        if b"\n" in encoded or b"\r" in encoded:
            raise RuntimeError("refusing to write an MCP message with an embedded newline")
        if len(encoded) > self._max_request_bytes:
            raise RuntimeError(f"MCP HTTP request exceeds {self._max_request_bytes} bytes")
        try:
            async with http.stream(
                "POST", self.url, headers=self._headers(body=True), content=encoded
            ) as response:
                reply = await self._read_response(response)
        except httpx.HTTPError as exc:
            raise self._fail(f"MCP HTTP request failed ({type(exc).__name__})") from exc
        self._take_session(reply.session, adopt=adopt_session)
        return reply

    async def _iter_post_messages(self, payload: dict, *, adopt_session: bool):
        """Yield JSON-RPC objects from one POST as soon as each one is complete.

        The session id is taken from the headers before the body is read, so a
        server request in the body can be answered on a second connection
        while this stream is still open. A non-200 response does not adopt a
        session.
        """
        http = self._http
        if http is None:
            raise RuntimeError("MCP server is not running")
        encoded = json.dumps(payload).encode("utf-8")
        if b"\n" in encoded or b"\r" in encoded:
            raise RuntimeError("refusing to write an MCP message with an embedded newline")
        if len(encoded) > self._max_request_bytes:
            raise RuntimeError(f"MCP HTTP request exceeds {self._max_request_bytes} bytes")
        try:
            async with http.stream(
                "POST", self.url, headers=self._headers(body=True), content=encoded
            ) as response:
                status = response.status_code
                if status in _REDIRECTS:
                    await self._drain(response)
                    raise RuntimeError("MCP HTTP redirect was not followed")
                session_values = response.headers.get_list("mcp-session-id")
                if len(session_values) > 1:
                    raise RuntimeError("MCP HTTP session id was duplicated")
                if status != 200:
                    body = await self._collect(response)
                    raise self._fail(f"MCP HTTP request returned {status}", body)
                session = session_values[0] if session_values else None
                self._take_session(session, adopt=adopt_session)
                media = _media_type(response.headers.get("content-type"))
                async for msg in self._iter_body(response, media):
                    yield msg
        except httpx.HTTPError as exc:
            raise self._fail(f"MCP HTTP request failed ({type(exc).__name__})") from exc

    async def _drain(self, response: httpx.Response) -> None:
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > self._max_response_bytes:
                return

    async def _collect(self, response: httpx.Response) -> bytes:
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > self._max_response_bytes:
                raise RuntimeError(f"MCP HTTP response exceeds {self._max_response_bytes} bytes")
            buf.extend(chunk)
        return bytes(buf)

    async def _iter_body(self, response: httpx.Response, media: str | None):
        if media == "application/json":
            yield _decode_object(_decode_body(await self._collect(response)), event=False)
            return
        if media != "text/event-stream":
            raise RuntimeError("MCP HTTP response is not JSON or event-stream")
        decoder = codecs.getincrementaldecoder("utf-8")()
        parser = _SSEBuffer()
        total = 0
        count = 0
        try:
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > self._max_response_bytes:
                    raise RuntimeError(
                        f"MCP HTTP response exceeds {self._max_response_bytes} bytes"
                    )
                for msg in parser.feed(decoder.decode(chunk)):
                    count += 1
                    yield msg
            for msg in parser.feed(decoder.decode(b"", final=True)):
                count += 1
                yield msg
            for msg in parser.finish():
                count += 1
                yield msg
        except UnicodeDecodeError as exc:
            raise RuntimeError("MCP HTTP response is not UTF-8") from exc
        if count == 0:
            raise RuntimeError("MCP HTTP event stream had no message")

    async def _read_response(self, response: httpx.Response) -> _Reply:
        status = response.status_code
        media = _media_type(response.headers.get("content-type"))
        session_values = response.headers.get_list("mcp-session-id")
        if len(session_values) > 1:
            raise RuntimeError("MCP HTTP session id was duplicated")
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > self._max_response_bytes:
                raise RuntimeError(f"MCP HTTP response exceeds {self._max_response_bytes} bytes")
            buf.extend(chunk)
        session = session_values[0] if session_values else None
        return _Reply(status=status, media=media, body=bytes(buf), session=session)

    def _take_session(self, raw: str | None, *, adopt: bool) -> None:
        if raw is None:
            return
        text = raw.strip()
        if _valid_session_id(text) is None:
            raise RuntimeError("MCP HTTP session id is not valid")
        if self._session_id is None:
            if not adopt:
                raise RuntimeError("MCP HTTP session id arrived after initialize")
            self._session_id = text
            return
        if text != self._session_id:
            raise RuntimeError("MCP HTTP session id changed")

    async def _delete(self, http: httpx.AsyncClient, session: str) -> None:
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self._protocol_header(),
            "Mcp-Session-Id": session,
        }
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with http.stream("DELETE", self.url, headers=headers) as response:
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > self._max_response_bytes:
                        break
                if response.status_code not in {200, 202, 204, 405}:
                    return
        except httpx.HTTPError:
            return


class _SSEBuffer:
    """Split an SSE byte stream into JSON-RPC objects as each event completes."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, text: str) -> list[dict]:
        self._buf += text
        found: list[dict] = []
        while True:
            match = _SSE_BOUNDARY.search(self._buf)
            if match is None:
                break
            event = self._buf[: match.end()]
            self._buf = self._buf[match.end() :]
            found.extend(_parse_sse(event))
        return found

    def finish(self) -> list[dict]:
        if not self._buf:
            return []
        tail = self._buf
        self._buf = ""
        return _parse_sse(tail)


def _positive_cap(value: int | None, default: int) -> int:
    chosen = default if value is None else value
    if isinstance(chosen, bool) or not isinstance(chosen, int) or chosen < 1:
        raise ValueError("MCP HTTP body cap must be a positive integer")
    return chosen
