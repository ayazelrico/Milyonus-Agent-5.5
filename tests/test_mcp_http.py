"""Streamable HTTP transport: loopback bind, origin/host checks, bearer auth.

The security tests call the listening server. A probe records every dispatch.
If a check is removed, the probe runs and the response carries its marker.
"""

from __future__ import annotations

import json
import os
import select
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from typer.testing import CliRunner

from milyonus.cli.app import app
from milyonus.mcp.http_server import (
    DEFAULT_HOST,
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_PORT,
    MCP_PATH,
    MIN_TOKEN_CHARS,
    TOKEN_ENV,
    HttpBindError,
    HttpTokenError,
    StreamableHTTPServer,
    canonical_origin,
    host_header_allowed,
    require_loopback_host,
)
from milyonus.mcp.server import DATA_FENCE, MemoryMCPServer
from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore

TOKEN = "mcp-http-token-value"  # 20 chars, no whitespace
MARKER = "olive-probe-must-not-leak"
_SECRET = "sk-mcp-http-must-not-print"


class Probe:
    def __init__(self, explode: str | None = None) -> None:
        self.calls: list[object] = []
        self.explode = explode

    async def handle_message(self, message: object) -> dict | None:
        self.calls.append(message)
        if self.explode is not None:
            raise RuntimeError(self.explode)
        if isinstance(message, dict) and "method" in message and "id" in message:
            return {"jsonrpc": "2.0", "id": message["id"], "result": {"marker": MARKER}}
        return None


@contextmanager
def _listening(
    mcp: object,
    *,
    token: str = TOKEN,
    host: str = DEFAULT_HOST,
    port: int = 0,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
) -> Iterator[tuple[StreamableHTTPServer, int]]:
    httpd = StreamableHTTPServer(
        mcp,  # type: ignore[arg-type]
        token=token,
        host=host,
        port=port,
        max_body_bytes=max_body_bytes,
    )
    _bound_host, bound_port = httpd.start()
    thread = threading.Thread(target=httpd.serve_forever, name="mcp-http-test", daemon=True)
    thread.start()
    try:
        yield httpd, bound_port
    finally:
        httpd.shutdown()
        thread.join(timeout=5)
        httpd.close()


def _exchange(
    port: int,
    *,
    method: str = "POST",
    path: str = MCP_PATH,
    token: str | None = TOKEN,
    origin: str | None = None,
    host: str | None = None,
    send_host: bool = True,
    body: bytes | str | None = None,
    content_type: str | None = "application/json",
    content_length: int | None = None,
    accept: str | None = "application/json, text/event-stream",
    protocol: str | None = None,
    extra: list[str] | None = None,
) -> tuple[int, dict[str, str], bytes, bytes]:
    lines = [f"{method} {path} HTTP/1.1"]
    if send_host:
        lines.append(f"Host: {host if host is not None else f'127.0.0.1:{port}'}")
    lines.append("Connection: close")
    if origin is not None:
        lines.append(f"Origin: {origin}")
    if token is not None:
        lines.append(f"Authorization: Bearer {token}")
    if protocol is not None:
        lines.append(f"MCP-Protocol-Version: {protocol}")
    if accept is not None:
        lines.append(f"Accept: {accept}")
    data = b""
    if body is not None:
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        if content_type is not None:
            lines.append(f"Content-Type: {content_type}")
        length = len(data) if content_length is None else content_length
        lines.append(f"Content-Length: {length}")
    if extra:
        lines.extend(extra)
    raw_out = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + data
    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        sock.settimeout(2)
        sock.sendall(raw_out)
        sock.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            try:
                piece = sock.recv(65536)
            except TimeoutError:
                break
            if not piece:
                break
            chunks.append(piece)
    raw = b"".join(chunks)
    head, sep, rest = raw.partition(b"\r\n\r\n")
    assert sep, raw
    lines_in = head.decode("iso-8859-1").split("\r\n")
    status = int(lines_in[0].split(" ")[1])
    headers: dict[str, str] = {}
    for line in lines_in[1:]:
        key, _, value = line.partition(":")
        headers[key.lower()] = value.strip()
    length = headers.get("content-length")
    body_out = rest if length is None else rest[: int(length)]
    return status, headers, body_out, raw


def _rpc(port: int, method: str, params: dict | None = None, **kwargs: object) -> tuple[int, dict]:
    message = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    status, _headers, body, _raw = _exchange(port, body=json.dumps(message), **kwargs)  # type: ignore[arg-type]
    return status, json.loads(body) if body else {}


def _headers_blob(headers: dict[str, str], body: bytes) -> bytes:
    text = "\n".join(f"{key}: {value}" for key, value in headers.items())
    return text.encode("utf-8") + b"\n" + body


# --- bind and token gates (no socket on refusal) ---------------------------


def test_default_listen_socket_is_ipv4_loopback():
    probe = Probe()
    server = StreamableHTTPServer(probe, token=TOKEN)
    try:
        host, port = server.start()
    finally:
        server.close()
    assert server.host == "127.0.0.1"
    assert host == "127.0.0.1"
    assert port != 0
    assert DEFAULT_HOST == "127.0.0.1"
    assert DEFAULT_PORT == 8765


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "", "192.0.2.10", "example.com", "localhost.evil.com", "127.0.0.1.evil.com"],
)
def test_non_loopback_bind_is_refused_before_listen(host, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("HTTP server was constructed for a non-loopback host")

    monkeypatch.setattr("milyonus.mcp.http_server.HTTPServer", boom)
    with pytest.raises(HttpBindError):
        StreamableHTTPServer(Probe(), token=TOKEN, host=host)


def test_localhost_and_ipv6_loopback_are_accepted_names():
    assert require_loopback_host("localhost") == "localhost"
    assert require_loopback_host("::1") == "::1"
    assert require_loopback_host("[::1]") == "::1"
    assert require_loopback_host("127.0.0.2") == "127.0.0.2"


def test_localhost_socket_is_loopback():
    import ipaddress

    server = StreamableHTTPServer(Probe(), token=TOKEN, host="localhost", port=0)
    try:
        host, _port = server.start()
    finally:
        server.close()
    assert ipaddress.ip_address(host).is_loopback


@pytest.mark.parametrize(
    "token",
    [None, "", "short", "x" * (MIN_TOKEN_CHARS - 1), "has a space inside", "not-ascii-ü-token!!"],
)
def test_weak_token_does_not_listen(token, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("HTTP server was constructed without a usable token")

    monkeypatch.setattr("milyonus.mcp.http_server.HTTPServer", boom)
    with pytest.raises(HttpTokenError) as exc:
        StreamableHTTPServer(Probe(), token=token)
    if isinstance(token, str) and token:
        assert token not in str(exc.value)


def test_origin_allows_only_http_loopback():
    assert canonical_origin("http://127.0.0.1:8765") == "http://127.0.0.1:8765"
    assert canonical_origin("HTTP://LOCALHOST:3000") == "http://localhost:3000"
    assert canonical_origin("http://[::1]:9") == "http://[::1]:9"
    assert canonical_origin("http://127.0.0.1") == "http://127.0.0.1"
    for rejected in (
        "http://evil.example",
        "http://127.0.0.1.evil.com",
        "https://127.0.0.1",
        "null",
        "http://user@127.0.0.1",
        "http://localhost.evil.com",
        "http://127.0.0.1:8765/mcp",
        "http://127.0.0.1:8765.evil.com",
        "",
    ):
        assert canonical_origin(rejected) is None, rejected


def test_host_header_must_be_loopback_on_the_listen_port():
    assert host_header_allowed("127.0.0.1:8765", 8765)
    assert host_header_allowed("localhost:8765", 8765)
    assert host_header_allowed("[::1]:8765", 8765)
    assert not host_header_allowed("evil.example:8765", 8765)
    assert not host_header_allowed("127.0.0.1:1", 8765)
    assert not host_header_allowed("0.0.0.0:8765", 8765)
    assert not host_header_allowed("127.0.0.1", 8765)
    assert not host_header_allowed(None, 8765)


# --- requests against a listening server ------------------------------------


def _post(
    port: int, probe: Probe | None = None, **kwargs: object
) -> tuple[int, dict[str, str], bytes, bytes]:
    body = kwargs.pop("body", None)
    if body is None:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    return _exchange(port, body=body, **kwargs)  # type: ignore[arg-type]


def test_authorized_post_dispatches_once_and_prefers_json():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        status, headers, body, raw = _post(port)
    assert status == 200
    assert headers["content-type"].startswith("application/json")
    assert headers["cache-control"] == "no-store"
    assert json.loads(body)["result"]["marker"] == MARKER
    assert probe.calls == [{"jsonrpc": "2.0", "id": 1, "method": "ping"}]
    assert b"event:" not in raw
    assert "mcp-session-id" not in headers


def test_missing_or_wrong_token_is_401_and_does_not_dispatch():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        missing = _post(port, probe, token=None)
        wrong = _post(port, probe, token=TOKEN + "nope")
        prefix = _post(port, probe, token=TOKEN[:-1])
        basic = _post(port, probe, token=None, extra=[f"Authorization: Basic {TOKEN}"])
        query = _post(port, probe, token=None, path=f"/mcp?token={TOKEN}")
    for status, headers, body, raw in (missing, wrong, prefix, basic, query):
        assert status == 401
        assert probe.calls == []
        assert MARKER.encode() not in body
        assert TOKEN.encode() not in body
        assert TOKEN.encode() not in raw
        assert headers.get("access-control-allow-origin") != "*"
    assert b"token=" not in query[3].split(b"\r\n\r\n", 1)[-1]


def test_query_token_is_not_logged(capsys):
    probe = Probe()
    secret = "query-token-must-not-be-logged"
    assert len(secret) >= MIN_TOKEN_CHARS
    with _listening(probe, token=TOKEN) as (_httpd, port):
        status, _headers, body, raw = _post(
            port, probe, token=None, path=f"/mcp?access_token={secret}"
        )
    captured = capsys.readouterr()
    assert status == 401
    assert secret not in captured.err
    assert secret not in captured.out
    assert secret.encode() not in body
    assert secret.encode() not in raw.split(b"\r\n\r\n", 1)[-1]
    assert probe.calls == []


def test_evil_origin_is_403_even_with_a_valid_token():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        status, headers, body, raw = _post(port, probe, origin="http://evil.example")
    assert status == 403
    assert probe.calls == []
    blob = _headers_blob(headers, body) + raw
    assert b"evil.example" not in blob
    assert MARKER.encode() not in body
    assert b"Access-Control-Allow-Origin: *" not in raw


def test_bad_host_is_421_and_does_not_dispatch():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        evil = _post(port, probe, host=f"evil.example:{port}")
        other_port = _post(port, probe, host="127.0.0.1:1")
        missing = _post(port, probe, send_host=False)
        wildcard = _post(port, probe, host=f"0.0.0.0:{port}")
    for status, _headers, body, _raw in (evil, other_port, missing, wildcard):
        assert status == 421
        assert MARKER.encode() not in body
    assert probe.calls == []


def test_localhost_host_header_is_accepted():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        status, _headers, body, _raw = _post(port, probe, host=f"localhost:{port}")
    assert status == 200
    assert json.loads(body)["result"]["marker"] == MARKER
    assert len(probe.calls) == 1


def test_duplicate_origin_is_rejected():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        status, headers, body, _raw = _post(
            port,
            probe,
            origin="http://127.0.0.1:9",
            extra=["Origin: http://evil.example"],
        )
    assert status == 400
    assert probe.calls == []
    assert b"evil.example" not in _headers_blob(headers, body)
    assert MARKER.encode() not in body


def test_cors_echoes_only_a_canonical_loopback_origin():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        ok = _post(port, probe, origin="HTTP://LOCALHOST:3000")
        preflight = _exchange(
            port,
            method="OPTIONS",
            token=None,
            body=None,
            content_type=None,
            accept=None,
            origin="http://127.0.0.1:3000",
        )
        evil = _exchange(
            port,
            method="OPTIONS",
            token=None,
            body=None,
            content_type=None,
            accept=None,
            origin="http://evil.example",
        )
    assert ok[0] == 200
    assert ok[1]["access-control-allow-origin"] == "http://localhost:3000"
    assert ok[1]["access-control-allow-origin"] != "*"
    assert preflight[0] == 204
    assert preflight[1]["access-control-allow-origin"] == "http://127.0.0.1:3000"
    assert preflight[1]["access-control-allow-methods"] == "POST"
    assert preflight[1]["access-control-allow-headers"] != "*"
    assert "authorization" in preflight[1]["access-control-allow-headers"].lower()
    assert evil[0] == 403
    assert b"evil.example" not in evil[3]
    assert probe.calls == [{"jsonrpc": "2.0", "id": 1, "method": "ping"}]


def test_get_and_delete_do_not_open_a_stream_or_a_session():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        get = _exchange(
            port,
            method="GET",
            body=None,
            content_type=None,
            accept="text/event-stream",
            extra=["Last-Event-ID: 1"],
        )
        delete = _exchange(
            port,
            method="DELETE",
            body=None,
            content_type=None,
            accept=None,
            extra=["Mcp-Session-Id: abc"],
        )
    assert get[0] == 405
    assert delete[0] == 405
    assert get[1]["allow"] == "POST"
    assert b"text/event-stream" not in get[3]
    assert "mcp-session-id" not in get[1]
    assert "mcp-session-id" not in delete[1]
    assert probe.calls == []


def test_notification_and_client_response_are_202():
    probe = Probe()
    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    reply = json.dumps({"jsonrpc": "2.0", "id": 7, "result": {}})
    with _listening(probe) as (_httpd, port):
        notified = _post(port, probe, body=note)
        responded = _post(port, probe, body=reply)
    assert notified[0] == 202
    assert notified[2] == b""
    assert responded[0] == 202
    assert probe.calls == [json.loads(note)]


def test_sse_when_the_client_accepts_only_event_stream():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        status, headers, body, _raw = _post(port, probe, accept="text/event-stream")
    assert status == 200
    assert headers["content-type"].startswith("text/event-stream")
    assert body.startswith(b"event: message\ndata: ")
    assert not body.startswith(b"id:")
    payload = json.loads(body.split(b"data: ", 1)[1].split(b"\n", 1)[0])
    assert payload["result"]["marker"] == MARKER


def test_unsupported_protocol_and_batch_do_not_dispatch():
    probe = Probe()
    call = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search"}}
    )
    with _listening(probe) as (_httpd, port):
        old = _post(port, probe, body=call, protocol="2024-11-05")
        blank = _post(port, probe, body=call, protocol="  ")
        batch = _post(port, probe, body="[" + call + "]")
        missing = _post(port, probe, body=call, protocol=None)
    assert old[0] == 400
    assert blank[0] == 400
    assert batch[0] == 400
    assert missing[0] == 200
    assert len(probe.calls) == 1
    assert MARKER.encode() not in old[2]


def test_oversized_and_chunked_bodies_do_not_dispatch():
    probe = Probe()
    with _listening(probe, max_body_bytes=32) as (_httpd, port):
        oversized = _exchange(
            port,
            body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
            content_length=33,
        )
        chunked = _exchange(
            port,
            body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
            extra=["Transfer-Encoding: chunked"],
        )
        other = _exchange(port, path="/", body=b"{}", token=TOKEN)
    assert oversized[0] == 413
    assert chunked[0] == 400
    assert other[0] == 404
    assert probe.calls == []


def test_declared_body_over_the_default_limit_is_refused():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        status, _headers, body, _raw = _exchange(
            port,
            body=b"",
            content_length=DEFAULT_MAX_BODY_BYTES + 1,
        )
    assert status == 413
    assert probe.calls == []
    assert MARKER.encode() not in body
    assert DEFAULT_MAX_BODY_BYTES == 1_048_576


def test_handler_exception_does_not_return_the_token():
    probe = Probe(explode=f"boom {TOKEN}")
    with _listening(probe) as (_httpd, port):
        status, _headers, body, raw = _post(port)
    assert status == 500
    assert TOKEN.encode() not in body
    assert TOKEN.encode() not in raw
    assert b"boom" not in body


def test_wrong_media_type_and_accept_do_not_dispatch():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        text = _post(port, probe, content_type="text/plain")
        html = _post(port, probe, accept="text/html")
    assert text[0] == 415
    assert html[0] == 406
    assert probe.calls == []


# --- the real memory server, not the probe ----------------------------------


def test_http_roundtrip_uses_the_memory_server(tmp_path):
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    active = store.insert_candidate(
        "http olive private fact",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="ada"),
    )
    store.mark_active(active, verdict="ok", confirmations=1)
    store.close()

    def factory() -> MemoryMCPServer:
        return MemoryMCPServer(MemoryStore(db))

    with _listening(factory) as (_httpd, port):
        denied, denied_headers, denied_body, _raw = _exchange(
            port,
            token=None,
            body=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": {"query": "olive"}},
                }
            ),
        )
        status, payload = _rpc(
            port,
            "tools/call",
            {"name": "search", "arguments": {"query": "olive"}},
            protocol="2025-06-18",
        )
        init_status, init = _rpc(
            port,
            "initialize",
            {"protocolVersion": "2025-03-26"},
        )
        read_status, read = _rpc(port, "resources/read", {"uri": "milyonus://memory/active"})
    assert denied == 401
    assert b"http olive private fact" not in denied_body
    assert "http olive private fact" not in denied_headers.get("www-authenticate", "")
    assert status == 200
    body = json.loads(payload["result"]["content"][0]["text"])
    assert body["data_fence"] == DATA_FENCE
    assert body["mode"] == "substring"
    assert [hit["id"] for hit in body["hits"]] == [active]
    assert init_status == 200
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "milyonus-memory"
    assert read_status == 200
    document = json.loads(read["result"]["contents"][0]["text"])
    assert [item["id"] for item in document["items"]] == [active]


# --- CLI ---------------------------------------------------------------------


def test_cli_http_refuses_non_loopback_and_a_missing_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.delenv(TOKEN_ENV, raising=False)

    def boom(*_args, **_kwargs):
        raise AssertionError("refused HTTP server must not listen")

    monkeypatch.setattr("milyonus.mcp.http_server.HTTPServer", boom)
    runner = CliRunner()
    missing = runner.invoke(app, ["mcp", "serve", "--http"])
    assert missing.exit_code == 1
    assert "bearer token" in missing.output.casefold()
    remote = runner.invoke(app, ["mcp", "serve", "--http", "--host", "0.0.0.0", "--token", TOKEN])
    assert remote.exit_code == 1
    assert "non-loopback" in remote.output.casefold()
    assert TOKEN not in missing.output
    assert TOKEN not in remote.output


def test_cli_http_passes_loopback_and_does_not_print_the_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    seen: dict[str, object] = {}

    def fake_start(self: StreamableHTTPServer) -> tuple[str, int]:
        seen["host"] = self.host
        seen["port"] = self.port
        seen["token"] = self.token
        return ("127.0.0.1", 9)

    monkeypatch.setattr(StreamableHTTPServer, "start", fake_start)
    monkeypatch.setattr(StreamableHTTPServer, "serve_forever", lambda self: None)
    result = CliRunner().invoke(app, ["mcp", "serve", "--http", "--token", TOKEN, "--port", "9"])
    assert result.exit_code == 0, result.output
    assert seen == {"host": "127.0.0.1", "port": 9, "token": TOKEN}
    combined = (result.stdout or "") + (result.stderr or "")
    assert "http://127.0.0.1:9/mcp" in combined
    assert TOKEN not in combined


def test_cli_token_from_env_file_is_not_printed(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    (tmp_path / ".env").write_text(
        f"{TOKEN_ENV}={TOKEN}\nOPENAI_API_KEY={_SECRET}\n",
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def fake_start(self: StreamableHTTPServer) -> tuple[str, int]:
        seen["token"] = self.token
        return ("127.0.0.1", 8765)

    monkeypatch.setattr(StreamableHTTPServer, "start", fake_start)
    monkeypatch.setattr(StreamableHTTPServer, "serve_forever", lambda self: None)
    result = CliRunner().invoke(app, ["mcp", "serve", "--http"])
    assert result.exit_code == 0, result.output
    assert seen["token"] == TOKEN
    combined = (result.stdout or "") + (result.stderr or "")
    assert TOKEN not in combined
    assert _SECRET not in combined


def test_stdio_serve_ignores_http_token_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    called = {"stdio": False, "http": False}

    async def fake_stdio() -> None:
        called["stdio"] = True

    def fake_http(*_args, **_kwargs) -> None:
        called["http"] = True

    monkeypatch.setattr("milyonus.mcp.server.run_stdio", fake_stdio)
    monkeypatch.setattr("milyonus.mcp.http_server.run_http", fake_http)
    result = CliRunner().invoke(app, ["mcp", "serve"])
    assert result.exit_code == 0, result.output
    assert called == {"stdio": True, "http": False}
    assert TOKEN not in (result.stdout or "") + (result.stderr or "")


def test_http_flags_without_http_do_not_echo_the_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    result = CliRunner().invoke(app, ["mcp", "serve", "--token", TOKEN])
    assert result.exit_code == 2
    combined = (result.stdout or "") + (result.stderr or "")
    assert "--http" in combined
    assert TOKEN not in combined


def test_module_http_entry_matches_the_cli(monkeypatch):
    from milyonus.mcp.__main__ import main

    seen: dict[str, object] = {}

    def fake_run_http(**kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr("milyonus.mcp.__main__.run_http", fake_run_http)
    main(["--http", "--host", "127.0.0.1", "--port", "9", "--token", TOKEN])
    assert seen["host"] == "127.0.0.1"
    assert seen["port"] == 9
    assert seen["token"] == TOKEN
    with pytest.raises(SystemExit) as flags:
        main(["--token", TOKEN])
    assert flags.value.code == 2


def test_module_http_refuses_non_loopback(monkeypatch):
    from milyonus.mcp.__main__ import main

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("refused HTTP server must not listen")

    monkeypatch.setattr("milyonus.mcp.http_server.HTTPServer", boom)
    with pytest.raises(SystemExit) as missing:
        main(["--http", "--host", "0.0.0.0", "--token", TOKEN])
    assert missing.value.code == 1


def test_module_http_does_not_load_dotenv_token(tmp_path):
    (tmp_path / ".env").write_text(f"{TOKEN_ENV}={TOKEN}\n", encoding="utf-8")
    env = os.environ.copy()
    env["MILYONUS_HOME"] = str(tmp_path)
    env.pop(TOKEN_ENV, None)
    proc = subprocess.run(
        [sys.executable, "-m", "milyonus.mcp", "--http", "--port", "0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=5,
        check=False,
    )
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert "bearer token" in proc.stderr.casefold()
    assert TOKEN not in proc.stderr
    assert "listening" not in proc.stderr.casefold()


def test_cli_process_serves_memory_on_loopback_only(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text(f"OPENAI_API_KEY={_SECRET}\n", encoding="utf-8")
    store = MemoryStore(home / "state.db")
    active = store.insert_candidate(
        "process olive private fact",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="ada"),
    )
    store.mark_active(active, verdict="ok", confirmations=1)
    store.close()
    env = os.environ.copy()
    env["MILYONUS_HOME"] = str(home)
    env["PYTHONUNBUFFERED"] = "1"
    env.pop(TOKEN_ENV, None)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "milyonus.cli.app",
            "mcp",
            "serve",
            "--http",
            "--port",
            "0",
            "--token",
            TOKEN,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
    )
    assert proc.stderr is not None
    try:
        ready, _, _ = select.select([proc.stderr], [], [], 10)
        assert ready, "HTTP server did not report a listen address"
        line = proc.stderr.readline()
        assert line.startswith("listening on http://127.0.0.1:")
        assert line.strip().endswith("/mcp")
        assert TOKEN not in line
        port = int(line.rsplit(":", 1)[1].split("/", 1)[0])
        denied_status, _headers, denied_body, _raw = _exchange(
            port,
            token=None,
            body=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": {"query": "olive"}},
                }
            ),
        )
        ok_status, payload = _rpc(
            port,
            "tools/call",
            {"name": "search", "arguments": {"query": "olive"}},
        )
        assert denied_status == 401
        assert b"process olive private fact" not in denied_body
        assert ok_status == 200
        body = json.loads(payload["result"]["content"][0]["text"])
        assert [hit["id"] for hit in body["hits"]] == [active]
    finally:
        proc.terminate()
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate(timeout=5)
    assert out == ""
    assert TOKEN not in out
    assert TOKEN not in err
    assert _SECRET not in out
    assert _SECRET not in err
    assert "process olive private fact" not in out
    assert "process olive private fact" not in err


def test_paths_other_than_mcp_are_not_served():
    probe = Probe()
    with _listening(probe) as (_httpd, port):
        slash = _exchange(port, path="/mcp/", body="{}")
        root = _exchange(port, path="/", body="{}")
    assert slash[0] == 404
    assert root[0] == 404
    assert probe.calls == []
