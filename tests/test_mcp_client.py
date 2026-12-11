"""MCP stdio client: newline framing and protocol-version negotiation.

These tests talk to tests/_stdio_framing_server.py. They fail if the client
goes back to a 64 KiB read, crashes on a non-JSON stdout line, offers only
2024-11-05, or keeps a session whose protocolVersion it does not support.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from milyonus.tools.mcp.client import MCPClient
from milyonus.version import __version__

_SERVER = Path(__file__).parent / "_stdio_framing_server.py"
_OFFERED = "2025-11-25"
_TIMEOUT = 5


async def _start(client: MCPClient) -> None:
    """Bound a handshake so a skipped frame fails the test instead of hanging."""
    await asyncio.wait_for(client.start(), _TIMEOUT)


def _spawn(tmp_path: Path, mode: str, *extra: str) -> tuple[Path, MCPClient]:
    record = tmp_path / f"{mode}.jsonl"
    command = [sys.executable, str(_SERVER), mode, str(record), *extra]
    return record, MCPClient(command)


def _events(record: Path) -> list[dict]:
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines() if line]


def _inbound(record: Path) -> list[dict]:
    return [json.loads(event["raw"]) for event in _events(record) if "raw" in event]


def _offered_version(record: Path) -> str:
    init = next(msg for msg in _inbound(record) if msg.get("method") == "initialize")
    assert init["params"]["clientInfo"] == {"name": "milyonus", "version": __version__}
    assert init["params"]["capabilities"] == {"elicitation": {"form": {}}}
    return init["params"]["protocolVersion"]


async def _reject(tmp_path: Path, answered: str) -> MCPClient:
    record, client = _spawn(tmp_path, "version", answered)
    try:
        with pytest.raises(RuntimeError, match="unsupported MCP protocol version"):
            await _start(client)
    finally:
        await client.close()
    methods = [msg.get("method") for msg in _inbound(record)]
    assert methods == ["initialize"]
    assert _offered_version(record) == _OFFERED
    assert {"event": "stdin-eof"} in _events(record)
    assert client.protocol_version is None
    return client


async def test_offers_latest_and_keeps_echoed_version(tmp_path: Path):
    record, client = _spawn(tmp_path, "version", _OFFERED)
    try:
        await _start(client)
        assert client.protocol_version == _OFFERED
        assert _offered_version(record) == _OFFERED
        tools = await asyncio.wait_for(client.list_tools(), _TIMEOUT)
        assert [tool["name"] for tool in tools] == ["echo"]
        # The argument's newline must stay inside one frame.
        echoed = await asyncio.wait_for(client.call_tool("echo", {"text": "a\nb"}), _TIMEOUT)
        assert echoed == "echo: a\nb"
    finally:
        await client.close()
    call = next(msg for msg in _inbound(record) if msg.get("method") == "tools/call")
    raw = next(event["raw"] for event in _events(record) if "tools/call" in event["raw"])
    assert raw == json.dumps(call)
    assert "\\n" in raw
    note = next(msg for msg in _inbound(record) if msg.get("method") == "notifications/initialized")
    assert "id" not in note


@pytest.mark.parametrize("answered", ["2025-06-18", "2025-03-26", "2024-11-05"])
async def test_accepts_older_handshake_version(tmp_path: Path, answered: str):
    record, client = _spawn(tmp_path, "version", answered)
    try:
        await _start(client)
        assert _offered_version(record) == _OFFERED
        assert client.protocol_version == answered
        assert await asyncio.wait_for(client.list_tools(), _TIMEOUT)
    finally:
        await client.close()


@pytest.mark.parametrize("answered", ["1999-01-01", "2026-07-28", "omit", "1.0.0"])
async def test_rejects_unsupported_protocol_version(tmp_path: Path, answered: str):
    await _reject(tmp_path, answered)


async def test_banner_and_blank_line_do_not_break_framing(tmp_path: Path):
    record, client = _spawn(tmp_path, "banner")
    try:
        await _start(client)
        assert client.protocol_version == _OFFERED
        assert (
            await asyncio.wait_for(client.call_tool("echo", {"text": "hi"}), _TIMEOUT) == "echo: hi"
        )
    finally:
        await client.close()
    assert _offered_version(record) == _OFFERED


async def test_crlf_frames_roundtrip(tmp_path: Path):
    _record, client = _spawn(tmp_path, "crlf")
    try:
        await _start(client)
        echoed = await asyncio.wait_for(client.call_tool("echo", {"text": "crlf"}), _TIMEOUT)
        assert echoed == "echo: crlf"
    finally:
        await client.close()


async def test_utf8_bom_on_first_frame(tmp_path: Path):
    _record, client = _spawn(tmp_path, "bom")
    try:
        await _start(client)
        assert client.protocol_version == _OFFERED
    finally:
        await client.close()


async def test_message_larger_than_default_pipe_limit(tmp_path: Path):
    _record, client = _spawn(tmp_path, "big", "70000")
    try:
        await _start(client)
        out = await asyncio.wait_for(client.call_tool("echo", {}), _TIMEOUT)
        assert out == "a" * 70000
    finally:
        await client.close()


async def test_message_over_client_cap_is_an_error(tmp_path: Path):
    record = tmp_path / "cap.jsonl"
    client = MCPClient(
        [sys.executable, str(_SERVER), "version", str(record), _OFFERED],
        max_message_bytes=32,
    )
    try:
        with pytest.raises(RuntimeError, match="exceeds 32 bytes"):
            await _start(client)
    finally:
        await client.close()
    # The cap fired before a session existed, so initialized was not sent.
    # stdin was closed, which the peer records. A kill would not.
    assert [msg.get("method") for msg in _inbound(record)] == ["initialize"]
    assert {"event": "stdin-eof"} in _events(record)


async def test_two_json_values_on_one_line_is_an_error(tmp_path: Path):
    _record, client = _spawn(tmp_path, "extra")
    try:
        with pytest.raises(RuntimeError, match="more than one JSON value"):
            await _start(client)
    finally:
        await client.close()


async def test_non_utf8_stdout_is_an_error(tmp_path: Path):
    _record, client = _spawn(tmp_path, "binary")
    try:
        with pytest.raises(RuntimeError, match="not UTF-8"):
            await _start(client)
    finally:
        await client.close()


async def test_json_value_that_is_not_an_object_is_an_error(tmp_path: Path):
    _record, client = _spawn(tmp_path, "not-object")
    try:
        with pytest.raises(RuntimeError, match="not a JSON object"):
            await _start(client)
    finally:
        await client.close()


async def test_stdout_closed_mid_frame_is_an_error(tmp_path: Path):
    record, client = _spawn(tmp_path, "partial")
    try:
        with pytest.raises(RuntimeError, match="ended inside a message"):
            await _start(client)
    finally:
        await client.close()
    assert {"event": "stdin-eof"} in _events(record)


async def test_negotiates_with_memory_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The in-repo server does not list 2025-11-25, so the session is 2024-11-05."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MILYONUS_HOME", str(home))
    client = MCPClient(
        [sys.executable, "-m", "milyonus.mcp"],
        env_passthrough=["MILYONUS_HOME"],
    )
    try:
        await _start(client)
        assert client.protocol_version == "2024-11-05"
        names = [tool["name"] for tool in await asyncio.wait_for(client.list_tools(), _TIMEOUT)]
        assert "search" in names and "propose" in names
        body = await asyncio.wait_for(client.call_tool("search", {"query": "olive"}), _TIMEOUT)
        assert '"hits"' in body
    finally:
        await client.close()
