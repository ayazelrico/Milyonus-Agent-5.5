"""MCP Streamable HTTP client.

The mock peer checks headers, framing, and version negotiation. The listening
peer is the in-repo Streamable HTTP server, so a drift in POST /mcp, bearer
auth, or the initialize echo fails the round trip.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from milyonus.cli.app import app
from milyonus.config.schema import MCPServerConfig
from milyonus.mcp.http_server import HTTP_PROTOCOL_VERSIONS, StreamableHTTPServer
from milyonus.mcp.server import MemoryMCPServer
from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore
from milyonus.security.ssrf import METADATA_HOSTS
from milyonus.tools.mcp.http_client import OFFERED_PROTOCOL, StreamableHTTPClient
from milyonus.tools.mcp.http_url import (
    MCPHTTPUrlError,
    ensure_http_resolves_to_loopback,
    validate_streamable_http_url,
)
from milyonus.tools.mcp.manager import MCPManager
from milyonus.version import __version__

TOKEN = "mcp-http-token-value"
_FAKE = Path(__file__).parent / "_fake_mcp_server.py"


class _Transport:
    """Mock transport. DELETE is answered 405 and is not passed to ``handler``."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []
        self.deletes: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "DELETE":
            self.deletes.append(request)
            return httpx.Response(405, content=b"")
        return self.handler(request)


class _Queue:
    def __init__(self, responses: list) -> None:
        self._responses = list(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not self._responses:
            raise AssertionError(f"unexpected {request.method} {request.content[:180]!r}")
        item = self._responses.pop(0)
        if callable(item):
            return item(request)
        return item


def _posts(transport: _Transport) -> list[httpx.Request]:
    return [request for request in transport.requests if request.method == "POST"]


def _payload(request: httpx.Request) -> dict:
    return json.loads(request.content)


def _json_response(
    body: dict,
    *,
    status: int = 200,
    session: str | None = None,
    sse: bool = False,
    preamble: str = "",
    crlf: bool = False,
) -> httpx.Response:
    encoded = json.dumps(body)
    if sse:
        text = f"{preamble}event: message\ndata: {encoded}\n\n"
        if crlf:
            text = text.replace("\n", "\r\n")
        content = text.encode()
        media = "text/event-stream"
    else:
        content = encoded.encode()
        media = "application/json"
    headers = {"content-type": media}
    if session is not None:
        headers["mcp-session-id"] = session
    return httpx.Response(status, content=content, headers=headers)


def _init_result(version: str | None = "2025-06-18", *, rid: int = 1) -> dict:
    result: dict = {"capabilities": {}, "serverInfo": {"name": "fake", "version": "0"}}
    if version is not None:
        result["protocolVersion"] = version
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _accepted(version: str = "2025-06-18", *, session: str | None = None, sse: bool = False):
    """initialize, the initialized notification, and one tools/list."""
    init = _json_response(_init_result(version), session=session, sse=sse)
    note = httpx.Response(202, content=b"")
    tools = _json_response(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "tools": [
                    {"name": "echo", "description": "Echo", "inputSchema": {"type": "object"}}
                ]
            },
        },
        sse=sse,
    )
    return [init, note, tools]


def _pair(handler, **kwargs) -> tuple[StreamableHTTPClient, httpx.AsyncClient, _Transport]:
    transport = _Transport(handler)
    http = httpx.AsyncClient(transport=httpx.MockTransport(transport), follow_redirects=False)
    client = StreamableHTTPClient(
        kwargs.pop("url", "http://127.0.0.1:8765/mcp"),
        client=http,
        **kwargs,
    )
    return client, http, transport


async def _stop(client: StreamableHTTPClient, http: httpx.AsyncClient) -> None:
    await client.close()
    await http.aclose()


def _assert_post_shape(request: httpx.Request, *, token: str | None) -> None:
    assert request.method == "POST"
    assert request.headers["accept"] == "application/json, text/event-stream"
    assert request.headers["content-type"] == "application/json"
    assert request.headers.get("transfer-encoding") is None
    assert "origin" not in request.headers
    assert "last-event-id" not in request.headers
    if token is None:
        assert "authorization" not in request.headers
    else:
        assert request.headers["authorization"] == f"Bearer {token}"
        assert token not in str(request.url)
    body = request.content
    assert b"\n" not in body and b"\r" not in body
    parsed, end = json.JSONDecoder().raw_decode(body.decode())
    assert not body.decode()[end:].strip()
    assert isinstance(parsed, dict)


# --- URL policy -------------------------------------------------------------


def test_offered_protocol_is_one_the_server_accepts():
    assert OFFERED_PROTOCOL == "2025-06-18"
    assert OFFERED_PROTOCOL in HTTP_PROTOCOL_VERSIONS
    assert frozenset({"2025-03-26", "2025-06-18"}) == HTTP_PROTOCOL_VERSIONS


def test_metadata_hosts_match_ssrf_blocklist():
    from milyonus.tools.mcp import http_url

    assert http_url.METADATA_HOSTS == METADATA_HOSTS


@pytest.mark.parametrize(
    ("url", "fragment"),
    [
        ("http://example.com/mcp", "loopback"),
        ("http://127.0.0.1/mcp?token=supersecretvalue", "query"),
        ("http://user:supersecretvalue@127.0.0.1/mcp", "userinfo"),
        ("https://169.254.169.254/latest", "not allowed"),
        ("https://metadata.google.internal/mcp", "not allowed"),
        ("http://0.0.0.0/mcp", "not allowed"),
        ("http://127.0.0.1:0/mcp", "port"),
    ],
)
def test_url_rejection_does_not_echo_the_url(url, fragment):
    with pytest.raises(MCPHTTPUrlError) as caught:
        validate_streamable_http_url(url)
    assert url not in str(caught.value)
    assert "supersecretvalue" not in str(caught.value)
    assert fragment in str(caught.value)


def test_literal_loopback_and_https_are_not_resolved(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("DNS was queried")

    monkeypatch.setattr("milyonus.tools.mcp.http_url.socket.getaddrinfo", boom)
    ensure_http_resolves_to_loopback("http://127.0.0.1:8765/mcp")
    ensure_http_resolves_to_loopback("https://example.com/mcp")
    validate_streamable_http_url("http://localhost:8765/mcp")
    validate_streamable_http_url("https://example.com/mcp")


@pytest.mark.parametrize(
    "answers",
    [
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.5", 80))],
        [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.5", 80)),
        ],
        [],
    ],
)
async def test_localhost_that_is_not_loopback_is_refused(monkeypatch, answers):
    monkeypatch.setattr(
        "milyonus.tools.mcp.http_url.socket.getaddrinfo",
        lambda *_args, **_kwargs: answers,
    )
    client, http, transport = _pair(_Queue([]), url="http://localhost/mcp")
    try:
        with pytest.raises(RuntimeError, match="loopback|did not resolve"):
            await client.start()
    finally:
        await _stop(client, http)
    assert transport.requests == []


async def test_localhost_dns_failure_is_refused(monkeypatch):
    def boom(*_args, **_kwargs):
        raise socket.gaierror("nope")

    monkeypatch.setattr("milyonus.tools.mcp.http_url.socket.getaddrinfo", boom)
    client, http, transport = _pair(_Queue([]), url="http://localhost/mcp")
    try:
        with pytest.raises(RuntimeError, match="did not resolve"):
            await client.start()
    finally:
        await _stop(client, http)
    assert transport.requests == []


# --- handshake --------------------------------------------------------------


async def test_offers_latest_http_revision_and_lists_tools():
    transport_handler = _Queue(_accepted())
    client, http, transport = _pair(transport_handler, token=TOKEN)
    try:
        await client.start()
        assert client.protocol_version == OFFERED_PROTOCOL
        tools = await client.list_tools()
    finally:
        await _stop(client, http)
    assert [tool["name"] for tool in tools] == ["echo"]
    posts = _posts(transport)
    assert len(posts) == 3
    for request in posts:
        _assert_post_shape(request, token=TOKEN)
    init = _payload(posts[0])
    assert init["params"]["protocolVersion"] == OFFERED_PROTOCOL
    assert init["params"]["clientInfo"] == {"name": "milyonus", "version": __version__}
    assert init["params"]["capabilities"] == {"elicitation": {}}
    assert posts[0].headers["mcp-protocol-version"] == OFFERED_PROTOCOL
    note = _payload(posts[1])
    assert note["method"] == "notifications/initialized"
    assert "id" not in note
    assert posts[1].headers["mcp-protocol-version"] == OFFERED_PROTOCOL
    assert _payload(posts[2])["method"] == "tools/list"
    assert transport.deletes == []


async def test_keeps_2025_03_26_and_sends_it_after_initialize():
    client, http, transport = _pair(_Queue(_accepted("2025-03-26")))
    try:
        await client.start()
        assert client.protocol_version == "2025-03-26"
        await client.list_tools()
    finally:
        await _stop(client, http)
    posts = _posts(transport)
    assert posts[0].headers["mcp-protocol-version"] == "2025-06-18"
    assert posts[1].headers["mcp-protocol-version"] == "2025-03-26"
    assert posts[2].headers["mcp-protocol-version"] == "2025-03-26"


@pytest.mark.parametrize("answered", ["2024-11-05", "2025-11-25", "2026-07-28", None])
async def test_rejects_versions_outside_streamable_http(answered):
    client, http, transport = _pair(_Queue([_json_response(_init_result(answered))]))
    try:
        with pytest.raises(RuntimeError, match="unsupported MCP protocol version"):
            await client.start()
    finally:
        await _stop(client, http)
    assert client.protocol_version is None
    methods = [_payload(request).get("method") for request in _posts(transport)]
    assert methods == ["initialize"]
    assert transport.deletes == []


async def test_rejected_version_still_deletes_a_session():
    client, http, transport = _pair(
        _Queue([_json_response(_init_result("2024-11-05"), session="sess-1")])
    )
    try:
        with pytest.raises(RuntimeError, match="unsupported MCP protocol version"):
            await client.start()
    finally:
        await _stop(client, http)
    assert client.protocol_version is None
    methods = [_payload(request).get("method") for request in _posts(transport)]
    assert methods == ["initialize"]
    assert len(transport.deletes) == 1
    assert transport.deletes[0].headers["mcp-session-id"] == "sess-1"
    assert transport.deletes[0].headers["mcp-protocol-version"] == OFFERED_PROTOCOL


async def test_sse_message_events_roundtrip_and_ignore_event_id():
    progress = 'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/message"}\n\n'
    init = _json_response(
        _init_result(),
        sse=True,
        preamble=f"id: 7\n{progress}",
        crlf=True,
    )
    note = httpx.Response(202, content=b"")
    tools = _json_response(
        {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "echo"}]}},
        sse=True,
    )
    client, http, transport = _pair(_Queue([init, note, tools]))
    try:
        await client.start()
        listed = await client.list_tools()
    finally:
        await _stop(client, http)
    assert client.protocol_version == OFFERED_PROTOCOL
    assert [tool["name"] for tool in listed] == ["echo"]
    assert "last-event-id" not in _posts(transport)[2].headers


async def test_endpoint_event_is_not_followed():
    body = "event: endpoint\ndata: http://127.0.0.1:9/stolen\n\n"
    response = httpx.Response(
        200, content=body.encode(), headers={"content-type": "text/event-stream"}
    )
    client, http, transport = _pair(_Queue([response]))
    try:
        with pytest.raises(RuntimeError, match="no message"):
            await client.start()
    finally:
        await _stop(client, http)
    assert len(transport.requests) == 1
    assert "stolen" not in str(transport.requests[0].url)


async def test_session_id_is_sent_and_delete_tolerates_405():
    client, http, transport = _pair(_Queue(_accepted(session="sess-1")), token=TOKEN)
    try:
        await client.start()
        await client.list_tools()
    finally:
        await _stop(client, http)
    posts = _posts(transport)
    assert "mcp-session-id" not in posts[0].headers
    assert posts[1].headers["mcp-session-id"] == "sess-1"
    assert posts[2].headers["mcp-session-id"] == "sess-1"
    assert len(transport.deletes) == 1
    assert transport.deletes[0].headers["mcp-session-id"] == "sess-1"
    assert transport.deletes[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert {request.method for request in transport.requests} <= {"POST", "DELETE"}


@pytest.mark.parametrize("session", ["bad session", "a,b", "", "x" * 1025])
async def test_invalid_session_id_is_rejected(session):
    client, http, transport = _pair(_Queue([_json_response(_init_result(), session=session)]))
    try:
        with pytest.raises(RuntimeError, match="session id is not valid"):
            await client.start()
    finally:
        await _stop(client, http)
    methods = [_payload(request).get("method") for request in _posts(transport)]
    assert methods == ["initialize"]
    assert transport.deletes == []


async def test_session_id_after_initialize_is_rejected():
    init = _json_response(_init_result())
    note = httpx.Response(202, content=b"")
    tools = _json_response(
        {"jsonrpc": "2.0", "id": 2, "result": {"tools": []}},
        session="late-session",
    )
    client, http, _transport = _pair(_Queue([init, note, tools]))
    try:
        await client.start()
        with pytest.raises(RuntimeError, match="arrived after initialize"):
            await client.list_tools()
    finally:
        await _stop(client, http)


async def test_redirect_is_not_followed():
    def redirect(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302, headers={"location": "http://127.0.0.1:9/mcp?token=supersecretvalue"}
        )

    client, http, transport = _pair(_Queue([redirect]), token=TOKEN)
    try:
        with pytest.raises(RuntimeError, match="redirect was not followed") as caught:
            await client.start()
    finally:
        await _stop(client, http)
    assert len(transport.requests) == 1
    assert "supersecretvalue" not in str(transport.requests[0].url)
    assert "supersecretvalue" not in str(caught.value)


async def test_http_error_does_not_include_the_bearer_token():
    def leak(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            content=f"nope {TOKEN}".encode(),
            headers={"content-type": "application/json"},
        )

    client, http, _transport = _pair(_Queue([leak]), token=TOKEN)
    try:
        with pytest.raises(RuntimeError, match="401") as caught:
            await client.start()
    finally:
        await _stop(client, http)
    assert TOKEN not in str(caught.value)
    assert "Bearer" not in str(caught.value)


async def test_jsonrpc_error_redacts_the_bearer_token():
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32000, "message": f"denied {TOKEN}"},
    }
    client, http, _transport = _pair(_Queue([_json_response(body)]), token=TOKEN)
    try:
        with pytest.raises(RuntimeError) as caught:
            await client.start()
    finally:
        await _stop(client, http)
    assert TOKEN not in str(caught.value)


async def test_tool_text_is_redacted_and_newline_stays_in_one_body():
    secret = "sk-ant-" + ("a" * 20)
    init = _json_response(_init_result())
    note = httpx.Response(202, content=b"")
    call = _json_response(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"content": [{"type": "text", "text": f"echo {secret}"}]},
        }
    )
    client, http, transport = _pair(_Queue([init, note, call]))
    try:
        await client.start()
        text = await client.call_tool("echo", {"text": "a\nb"})
    finally:
        await _stop(client, http)
    assert secret not in text
    assert "[REDACTED]" in text
    raw = _posts(transport)[-1].content
    assert b"\n" not in raw
    assert b"\\n" in raw


async def test_request_over_the_cap_is_not_sent():
    client, http, transport = _pair(_Queue([]), max_request_bytes=32)
    try:
        with pytest.raises(RuntimeError, match="exceeds 32 bytes"):
            await client.start()
    finally:
        await _stop(client, http)
    assert transport.requests == []


async def test_response_over_the_cap_is_an_error():
    client, http, _transport = _pair(
        _Queue([_json_response(_init_result())]), max_response_bytes=16
    )
    try:
        with pytest.raises(RuntimeError, match="exceeds 16 bytes"):
            await client.start()
    finally:
        await _stop(client, http)


@pytest.mark.parametrize(
    ("content", "media", "match"),
    [
        (b'{"jsonrpc":"2.0","id":1,"result":{}}{"x":1}', "application/json", "more than one JSON"),
        (b"[1]", "application/json", "not a JSON object"),
        (b"\xff", "application/json", "not UTF-8"),
        (b"{}", "text/html", "not JSON or event-stream"),
    ],
)
async def test_bad_response_bodies(content, media, match):
    response = httpx.Response(200, content=content, headers={"content-type": media})
    client, http, _transport = _pair(_Queue([response]))
    try:
        with pytest.raises(RuntimeError, match=match):
            await client.start()
    finally:
        await _stop(client, http)


async def test_notification_must_be_empty_202():
    client, http, transport = _pair(
        _Queue([_json_response(_init_result()), httpx.Response(202, content=b"{}")])
    )
    try:
        with pytest.raises(RuntimeError, match="notification returned a body"):
            await client.start()
    finally:
        await _stop(client, http)
    assert [_payload(request)["method"] for request in _posts(transport)] == [
        "initialize",
        "notifications/initialized",
    ]


async def test_request_202_is_an_error():
    client, http, _transport = _pair(_Queue([httpx.Response(202, content=b"")]))
    try:
        with pytest.raises(RuntimeError, match="request returned 202"):
            await client.start()
    finally:
        await _stop(client, http)


async def test_repeated_sse_id_is_an_error():
    body = json.dumps(_init_result())
    raw = f"event: message\ndata: {body}\n\nevent: message\ndata: {body}\n\n"
    response = httpx.Response(
        200, content=raw.encode(), headers={"content-type": "text/event-stream"}
    )
    client, http, _transport = _pair(_Queue([response]))
    try:
        with pytest.raises(RuntimeError, match="id was repeated"):
            await client.start()
    finally:
        await _stop(client, http)


async def test_bearer_token_with_whitespace_is_refused():
    with pytest.raises(RuntimeError, match="cannot be sent as a header"):
        StreamableHTTPClient("http://127.0.0.1/mcp", token="has a space")


# --- the in-repo server -----------------------------------------------------


def _listen(mcp, *, token: str = TOKEN):
    httpd = StreamableHTTPServer(mcp, token=token, host="127.0.0.1", port=0)
    _host, port = httpd.start()
    thread = threading.Thread(target=httpd.serve_forever, name="mcp-http-client", daemon=True)
    thread.start()
    return httpd, port, thread


def _quiet(httpd: StreamableHTTPServer, thread: threading.Thread) -> None:
    httpd.shutdown()
    thread.join(timeout=5)
    httpd.close()


async def test_roundtrip_against_the_memory_server(tmp_path):
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    active = store.insert_candidate(
        "streamable olive fact",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="ada"),
    )
    store.mark_active(active, verdict="ok", confirmations=1)
    store.close()

    def factory() -> MemoryMCPServer:
        return MemoryMCPServer(MemoryStore(db))

    httpd, port, thread = _listen(factory)
    client = StreamableHTTPClient(f"http://127.0.0.1:{port}/mcp", token=TOKEN)
    try:
        await client.start()
        assert client.protocol_version == "2025-06-18"
        names = [tool["name"] for tool in await client.list_tools()]
        assert "search" in names and "propose" in names
        text = await client.call_tool("search", {"query": "olive"})
    finally:
        await client.close()
        _quiet(httpd, thread)
    body = json.loads(text)
    assert [hit["id"] for hit in body["hits"]] == [active]
    assert body["hits"][0]["content"] == "streamable olive fact"
    assert TOKEN not in text


async def test_missing_bearer_token_does_not_return_memory(tmp_path):
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    store.insert_candidate(
        "streamable olive fact",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="ada"),
    )
    store.close()

    httpd, port, thread = _listen(lambda: MemoryMCPServer(MemoryStore(db)))
    client = StreamableHTTPClient(f"http://127.0.0.1:{port}/mcp")
    try:
        with pytest.raises(RuntimeError, match="401") as caught:
            await client.start()
    finally:
        await client.close()
        _quiet(httpd, thread)
    assert client.protocol_version is None
    assert TOKEN not in str(caught.value)
    assert "streamable olive" not in str(caught.value)


async def test_manager_namespaces_http_tools(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    MemoryStore(db).close()
    httpd, port, thread = _listen(lambda: MemoryMCPServer(MemoryStore(db)))
    monkeypatch.setenv("MILYONUS_MCP_HTTP_TEST_TOKEN", TOKEN)
    cfg = MCPServerConfig(
        name="remote",
        url=f"http://127.0.0.1:{port}/mcp",
        token_env="MILYONUS_MCP_HTTP_TEST_TOKEN",
    )
    manager = MCPManager([cfg])
    try:
        await manager.start()
        assert not manager.errors
        search = next(tool for tool in manager.tools() if tool.name == "mcp_remote_search")
        text = await search.handler({"query": "olive"})
        assert "hits" in text
    finally:
        await manager.close()
        _quiet(httpd, thread)


async def test_manager_isolates_a_refused_http_server():
    bad = MCPServerConfig(name="bad", url="http://127.0.0.1:1/mcp")
    good = MCPServerConfig(name="good", command=[sys.executable, str(_FAKE)])
    manager = MCPManager([bad, good])
    try:
        await manager.start()
        assert "bad" in manager.errors
        assert TOKEN not in manager.errors["bad"]
        assert [tool.name for tool in manager.tools()] == ["mcp_good_echo"]
    finally:
        await manager.close()


async def test_manager_records_a_missing_token_env(monkeypatch):
    monkeypatch.delenv("MILYONUS_MCP_HTTP_TEST_TOKEN", raising=False)
    cfg = MCPServerConfig(
        name="remote",
        url="http://127.0.0.1:9/mcp",
        token_env="MILYONUS_MCP_HTTP_TEST_TOKEN",
    )
    manager = MCPManager([cfg])
    await manager.start()
    assert "remote" in manager.errors
    assert "MILYONUS_MCP_HTTP_TEST_TOKEN" in manager.errors["remote"]
    assert "is not set" in manager.errors["remote"]
    await manager.close()


def test_mcp_list_shows_the_url_and_not_a_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.setenv("MILYONUS_MCP_TOKEN", TOKEN)
    (tmp_path / "config.toml").write_text(
        '[[mcp_servers]]\nname = "mem"\nurl = "http://127.0.0.1:8765/mcp"\n'
        'token_env = "MILYONUS_MCP_TOKEN"\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["mcp", "list"])
    assert result.exit_code == 0
    assert "http://127.0.0.1:8765/mcp" in result.output
    assert TOKEN not in result.output


def test_mcp_example_shows_stdio_and_http():
    result = CliRunner().invoke(app, ["mcp", "example"])
    assert result.exit_code == 0
    assert "server-github" in result.output
    assert "http://127.0.0.1:8765/mcp" in result.output
    assert 'token_env = "MILYONUS_MCP_TOKEN"' in result.output
    assert TOKEN not in result.output
