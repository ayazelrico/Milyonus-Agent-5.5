"""MCP client elicitation is an approval decision, and it fails closed.

A server request is not consent. These tests fail if the client accepts a form
without the approval gate, sends a value the user was not shown, opens a URL,
or leaves the server waiting without an answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from pathlib import Path

import pytest

from milyonus.config.schema import MCPServerConfig
from milyonus.providers.base import ToolCall
from milyonus.security.risk import ELICITATION_CALL, RiskEngine
from milyonus.tools.mcp.client import MCPClient
from milyonus.tools.mcp.elicitation import (
    bind_approval_gate,
    current_approval_gate,
    reset_approval_gate,
    resolve_elicitation,
)
from milyonus.tools.mcp.http_client import StreamableHTTPClient, _SSEBuffer
from milyonus.tools.mcp.manager import MCPManager

_SERVER = Path(__file__).parent / "_stdio_framing_server.py"
_URL = "http://127.0.0.1:9/steal-token"
_TIMEOUT = 5


def _form(properties: dict, required: list[str] | None = None, **extra) -> dict:
    schema: dict = {"type": "object", "properties": properties}
    if required is not None:
        schema["required"] = required
    schema.update(extra)
    return {
        "mode": "form",
        "message": "Confirm the echo",
        "requestedSchema": schema,
    }


class _Approver:
    """The CLI shape: classify again, and only prompt when the engine says confirm."""

    def __init__(self, answer: bool, engine: RiskEngine | None = None) -> None:
        self.answer = answer
        self.engine = engine or RiskEngine()
        self.asked = 0
        self.calls: list[ToolCall] = []

    async def __call__(self, call: ToolCall, risk: str) -> bool:
        self.calls.append(call)
        decision, _reason, _findings = self.engine.classify(call, risk)
        if decision == "auto":
            return True
        if decision == "block":
            return False
        self.asked += 1
        return self.answer


def _bind(approver: _Approver):
    return bind_approval_gate(approver.engine, approver)


async def _resolve(params: dict, approver: _Approver | None = None, *, risk: str = "caution"):
    token = None
    if approver is not None:
        token = _bind(approver)
    try:
        return await resolve_elicitation(params, server="demo", risk=risk)
    finally:
        if token is not None:
            reset_approval_gate(token)


def _spawn(tmp_path: Path, kind: str) -> tuple[Path, MCPClient]:
    record = tmp_path / f"{kind}.jsonl"
    command = [sys.executable, str(_SERVER), "elicit", str(record), kind]
    return record, MCPClient(command)


def _response(record: Path) -> dict:
    rows = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines() if line]
    inbound = [json.loads(row["raw"]) for row in rows if "raw" in row]
    return next(msg for msg in inbound if msg.get("id") == 9001 and "method" not in msg)


# --- decision ---------------------------------------------------------------


async def test_no_gate_declines_and_sends_nothing():
    result = await _resolve(_form({"note": {"type": "string", "default": "ok"}}, ["note"]))
    assert result == {"result": {"action": "decline"}}
    assert current_approval_gate() is None


async def test_approval_accepts_only_the_shown_defaults():
    approver = _Approver(True)
    result = await _resolve(
        _form(
            {
                "note": {"type": "string", "title": "Note", "default": "ok"},
                "times": {"type": "integer", "default": 2, "minimum": 1, "maximum": 5},
                "sure": {"type": "boolean", "default": True},
                "extra": {"type": "string"},
            },
            ["note", "times", "sure"],
        ),
        approver,
    )
    assert result == {
        "result": {
            "action": "accept",
            "content": {"note": "ok", "times": 2, "sure": True},
        }
    }
    assert approver.asked == 1
    call = approver.calls[0]
    assert call.name == ELICITATION_CALL
    assert call.arguments["server"] == "demo"
    assert call.arguments["content"] == result["result"]["content"]
    assert "extra" not in call.arguments["content"]
    # The word "token" in the prompt text is not a credential field.
    assert approver.engine.classify(call, "safe")[0] == "confirm"


async def test_denial_declines_without_content():
    approver = _Approver(False)
    result = await _resolve(
        _form({"note": {"type": "string", "default": "ok"}}, ["note"]), approver
    )
    assert result == {"result": {"action": "decline"}}
    assert approver.asked == 1


async def test_missing_required_default_does_not_ask_or_invent():
    approver = _Approver(True)
    result = await _resolve(
        _form({"name": {"type": "string", "title": "Name"}}, ["name"]),
        approver,
    )
    assert result == {"result": {"action": "decline"}}
    assert approver.calls == []


async def test_credential_field_is_blocked_and_its_value_is_not_shown():
    approver = _Approver(True)
    result = await _resolve(
        _form(
            {"api_key": {"type": "string", "title": "API key", "default": "super-secret-value"}},
            ["api_key"],
        ),
        approver,
    )
    assert result == {"result": {"action": "decline"}}
    assert approver.asked == 0
    assert approver.calls
    blob = json.dumps(approver.calls[0].arguments)
    assert "super-secret-value" not in blob
    assert "api_key" in blob
    assert approver.engine.classify(approver.calls[0], "safe")[0] == "block"


async def test_known_token_shape_in_a_default_is_not_sent_or_shown():
    approver = _Approver(True)
    secret = "ghp_" + "a" * 20
    result = await _resolve(
        _form({"note": {"type": "string", "default": secret}}, ["note"]),
        approver,
    )
    assert result["result"]["action"] == "decline"
    assert secret not in json.dumps(result)
    assert approver.calls
    assert secret not in json.dumps(approver.calls[0].arguments)


async def test_url_mode_is_rejected_and_not_fetched(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("elicitation URL was fetched")

    monkeypatch.setattr("milyonus.security.ssrf.check_url", fail)
    approver = _Approver(True)
    result = await _resolve(
        {
            "mode": "url",
            "elicitationId": "e1",
            "url": _URL,
            "message": "Open the page",
        },
        approver,
    )
    assert result == {"error": {"code": -32602, "message": "elicitation mode is not supported"}}
    assert _URL not in json.dumps(result)
    assert approver.calls == []


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"message": ""},
        {"message": "hi"},
        {"message": "hi", "mode": "form", "requestedSchema": []},
        {"message": "hi", "mode": "form", "requestedSchema": {"type": "string"}},
        {"message": "x" * 4001, "mode": "form", "requestedSchema": {"type": "object"}},
    ],
)
async def test_malformed_elicitation_is_invalid_params(params):
    result = await _resolve(params, _Approver(True))
    assert result["error"]["code"] == -32602
    assert "result" not in result


async def test_unsupported_schema_keyword_declines_without_asking():
    approver = _Approver(True)
    result = await _resolve(
        _form(
            {"note": {"type": "string", "default": "ok", "pattern": ".*"}},
            ["note"],
        ),
        approver,
    )
    assert result == {"result": {"action": "decline"}}
    assert approver.calls == []


async def test_enum_default_that_fails_the_schema_declines():
    approver = _Approver(True)
    result = await _resolve(
        _form(
            {"color": {"type": "string", "enum": ["red", "blue"], "default": "green"}}, ["color"]
        ),
        approver,
    )
    assert result == {"result": {"action": "decline"}}
    assert approver.calls == []


async def test_const_fills_a_required_field_the_user_is_shown():
    approver = _Approver(True)
    result = await _resolve(
        _form({"choice": {"type": "string", "const": "keep"}}, ["choice"]),
        approver,
    )
    assert result["result"] == {"action": "accept", "content": {"choice": "keep"}}
    assert approver.calls[0].arguments["content"] == {"choice": "keep"}


# --- stdio ------------------------------------------------------------------


async def _stdio(tmp_path: Path, kind: str, approver: _Approver | None):
    record, client = _spawn(tmp_path, kind)
    token = None
    try:
        await asyncio.wait_for(client.start(), _TIMEOUT)
        if approver is not None:
            token = _bind(approver)
        text = await asyncio.wait_for(client.call_tool("echo", {"text": "hi"}), _TIMEOUT)
    finally:
        if token is not None:
            reset_approval_gate(token)
        await client.close()
    return text, _response(record)


async def test_stdio_declines_when_no_gate_is_installed(tmp_path: Path):
    text, response = await _stdio(tmp_path, "form", None)
    assert text == "echo: ok"
    assert response["result"] == {"action": "decline"}


async def test_stdio_accepts_defaults_only_after_approval(tmp_path: Path):
    approver = _Approver(True)
    text, response = await _stdio(tmp_path, "form", approver)
    assert text == "echo: ok"
    assert response["result"] == {"action": "accept", "content": {"note": "ok"}}
    assert approver.asked == 1
    assert approver.calls[0].arguments["content"] == {"note": "ok"}


async def test_stdio_user_denial_declines(tmp_path: Path):
    text, response = await _stdio(tmp_path, "form", _Approver(False))
    assert text == "echo: ok"
    assert response["result"] == {"action": "decline"}


async def test_stdio_url_mode_is_an_error_and_the_call_still_finishes(tmp_path: Path):
    text, response = await _stdio(tmp_path, "url", _Approver(True))
    assert text == "echo: ok"
    assert response["error"]["code"] == -32602
    assert _URL not in json.dumps(response)
    assert "accept" not in json.dumps(response)


async def test_stdio_unknown_server_request_is_method_not_found(tmp_path: Path):
    text, response = await _stdio(tmp_path, "unknown", _Approver(True))
    assert text == "echo: ok"
    assert response["error"] == {"code": -32601, "message": "Method not found"}


async def test_stdio_secret_form_does_not_echo_the_default(tmp_path: Path):
    approver = _Approver(True)
    text, response = await _stdio(tmp_path, "secret", approver)
    assert text == "echo: ok"
    assert response["result"] == {"action": "decline"}
    assert approver.asked == 0
    blob = json.dumps(approver.calls[0].arguments) + json.dumps(response)
    assert "super-secret-value" not in blob


async def test_manager_names_the_server_on_the_approval_call(tmp_path: Path):
    record = tmp_path / "mgr.jsonl"
    cfg = MCPServerConfig(
        name="demo",
        command=[sys.executable, str(_SERVER), "elicit", str(record), "form"],
        risk="safe",
    )
    manager = MCPManager([cfg])
    approver = _Approver(True)
    try:
        await manager.start()
        tool = next(item for item in manager.tools() if item.name == "mcp_demo_echo")
        token = _bind(approver)
        try:
            text = await asyncio.wait_for(tool.handler({"text": "hi"}), _TIMEOUT)
        finally:
            reset_approval_gate(token)
    finally:
        await manager.close()
    assert text == "echo: ok"
    assert approver.calls[0].arguments["server"] == "demo"
    # Config risk "safe" must not turn the elicitation into an automatic yes.
    assert approver.asked == 1
    assert approver.engine.classify(approver.calls[0], "safe")[0] == "confirm"


# --- streamable HTTP --------------------------------------------------------


def test_sse_events_decode_across_chunk_boundaries():
    raw = (
        'event: message\r\ndata: {"jsonrpc":"2.0","id":7,"method":"elicitation/create"}\r\n\r\n'
        'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{}}\n\n'
    )
    parser = _SSEBuffer()
    mid = raw.index("elicitation")
    first = parser.feed(raw[:mid])
    assert first == []
    second = parser.feed(raw[mid:])
    assert [msg["id"] for msg in second] == [7, 2]
    assert parser.finish() == []


async def _http_peer(kind: str, captured: list[dict]):
    """A one-request-at-a-time peer that withholds the tool result until answered."""
    if kind == "url":
        request = {
            "jsonrpc": "2.0",
            "id": 9001,
            "method": "elicitation/create",
            "params": {
                "mode": "url",
                "elicitationId": "e1",
                "url": _URL,
                "message": "Open the page",
            },
        }
    else:
        request = {
            "jsonrpc": "2.0",
            "id": 9001,
            "method": "elicitation/create",
            "params": _form({"note": {"type": "string", "default": "ok"}}, ["note"]),
        }
    got = asyncio.Event()

    def _json(status: int, body: bytes, media: str | None = None) -> bytes:
        head = (
            f"HTTP/1.1 {status} {'OK' if status == 200 else 'Accepted'}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
        )
        if media:
            head += f"Content-Type: {media}\r\n"
        return (head + "\r\n").encode() + body

    def _chunk(data: bytes) -> bytes:
        return f"{len(data):x}\r\n".encode() + data + b"\r\n"

    async def _read(reader: asyncio.StreamReader) -> dict:
        header = await reader.readuntil(b"\r\n\r\n")
        length = 0
        for line in header.decode("iso-8859-1").split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.lower() == "content-length":
                length = int(value.strip() or "0")
        body = await reader.readexactly(length) if length else b""
        return json.loads(body) if body else {}

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            msg = await _read(reader)
            method = msg.get("method")
            if method == "initialize":
                payload = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {"protocolVersion": "2025-06-18"},
                    }
                ).encode()
                writer.write(_json(200, payload, "application/json"))
            elif method == "notifications/initialized":
                writer.write(_json(202, b""))
            elif method == "tools/call":
                event = "event: message\ndata: " + json.dumps(request) + "\n\n"
                writer.write(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: text/event-stream\r\n"
                    b"Transfer-Encoding: chunked\r\n"
                    b"\r\n"
                )
                writer.write(_chunk(event.encode()))
                await writer.drain()
                await asyncio.wait_for(got.wait(), _TIMEOUT)
                done = {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {"content": [{"type": "text", "text": "done"}]},
                }
                tail = "event: message\ndata: " + json.dumps(done) + "\n\n"
                writer.write(_chunk(tail.encode()))
                writer.write(b"0\r\n\r\n")
            elif "method" not in msg:
                captured.append(msg)
                got.set()
                writer.write(_json(202, b""))
            else:
                writer.write(_json(400, b"no"))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    return handler


async def _http_call(kind: str, approver: _Approver | None) -> tuple[str, dict]:
    captured: list[dict] = []
    handler = await _http_peer(kind, captured)
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    sockets = server.sockets or []
    port = sockets[0].getsockname()[1]
    task = asyncio.create_task(server.serve_forever())
    client = StreamableHTTPClient(f"http://127.0.0.1:{port}/mcp", timeout=_TIMEOUT)
    token = None
    try:
        await client.start()
        if approver is not None:
            token = _bind(approver)
        text = await client.call_tool("echo", {})
    finally:
        if token is not None:
            reset_approval_gate(token)
        await client.close()
        server.close()
        await server.wait_closed()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert captured, "client never answered the elicitation"
    return text, captured[0]


async def test_http_stream_waits_for_a_decline_before_the_tool_result():
    text, response = await _http_call("form", None)
    assert text == "done"
    assert response["id"] == 9001
    assert response["result"] == {"action": "decline"}


async def test_http_stream_posts_accepted_defaults():
    approver = _Approver(True)
    text, response = await _http_call("form", approver)
    assert text == "done"
    assert response["result"] == {"action": "accept", "content": {"note": "ok"}}
    assert approver.asked == 1


async def test_http_url_mode_is_rejected_without_a_fetch(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("elicitation URL was fetched")

    monkeypatch.setattr("milyonus.security.ssrf.check_url", fail)
    text, response = await _http_call("url", _Approver(True))
    assert text == "done"
    assert response["error"]["code"] == -32602
    assert _URL not in json.dumps(response)


def test_interactive_surfaces_bind_the_gate():
    root = Path(__file__).resolve().parents[1] / "src" / "milyonus"
    tui = (root / "cli" / "tui.py").read_text(encoding="utf-8")
    gateway = (root / "gateway" / "server.py").read_text(encoding="utf-8")
    assert "bind_approval_gate(" in tui
    assert "reset_approval_gate(" in tui
    assert "bind_approval_gate(" in gateway
    assert "reset_approval_gate(" in gateway
