"""MCP (Model Context Protocol) stdio client (PLAN §3.4, §6 layer 4).

Connects to an MCP server subprocess over stdio, lists its tools, and exposes
them as Milyonus Tools. The subprocess is spawned with a filtered environment
(safe_env) so API keys never leak into third-party servers, and tool output is
redacted. Streamable HTTP is a separate client
(``milyonus.tools.mcp.http_client``); it uses the same tool wrapping.

Framing is newline-delimited JSON-RPC, one object per line. A message may be
larger than asyncio's 64 KiB pipe default, up to 10 MiB. A blank or non-JSON
line on stdout is skipped. A line with two JSON values, a JSON value that is
not an object, or bytes that are not UTF-8 is an error.

This client speaks the initialize handshake. It offers ``2025-11-25`` and
accepts ``2025-11-25``, ``2025-06-18``, ``2025-03-26``, and ``2024-11-05``.
Any other ``protocolVersion`` closes the server before
``notifications/initialized``. It does not speak ``2026-07-28`` (no
``initialize``, ``server/discover`` instead).

A server ``elicitation/create`` request is answered through the installed
approval gate (see ``milyonus.tools.mcp.elicitation``). With no gate, or when
the gate does not allow the exact default content, the answer is ``decline``.
URL elicitation is rejected and is not opened. Any other server request is
JSON-RPC method-not-found.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from typing import Any

from milyonus.security.redact import redact, safe_env
from milyonus.tools.mcp.elicitation import (
    client_capabilities,
    is_server_request,
    response_for_server_request,
)
from milyonus.tools.registry import Tool
from milyonus.version import __version__

# Handshake revisions this client can use for initialize, tools/list, and
# tools/call. Newest last. 2026-07-28 dropped the handshake; it is not here.
_HANDSHAKE_PROTOCOL_VERSIONS = frozenset(
    {
        "2024-11-05",
        "2025-03-26",
        "2025-06-18",
        "2025-11-25",
    }
)
# The offer. The spec says to send the newest version the client supports.
_LATEST_PROTOCOL_VERSION = "2025-11-25"
# asyncio's subprocess reader defaults to 64 KiB and drops a longer line.
# 10 MiB matches the reference stdio buffer.
_MAX_MESSAGE_BYTES = 10 * 1024 * 1024
_SHUTDOWN_WAIT = 2.0


def mcp_tool_text(result: dict) -> str:
    """Join MCP text blocks and redact. A result with no text becomes JSON."""
    blocks = result.get("content", [])
    text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    return redact(text or json.dumps(result, ensure_ascii=False))


def bind_mcp_tools(
    caller: Any, specs: list[dict[str, Any]], *, prefix: str, risk: str
) -> list[Tool]:
    """Wrap MCP tool specs as Milyonus tools. ``caller`` must have ``call_tool``."""
    tools: list[Tool] = []
    for spec in specs:
        name = spec["name"]

        async def handler(args: dict, _name: str = name, _caller: Any = caller) -> str:
            return await _caller.call_tool(_name, args)

        tools.append(
            Tool(
                name=f"{prefix}_{name}",
                description=spec.get("description", name),
                parameters=spec.get("inputSchema", {"type": "object"}),
                handler=handler,
                risk=risk,  # type: ignore[arg-type]
            )
        )
    return tools


class MCPClient:
    def __init__(
        self,
        command: list[str],
        *,
        env_passthrough: list[str] | None = None,
        max_message_bytes: int | None = None,
    ):
        self.command = command
        self.env_passthrough = env_passthrough or []
        self._max_message_bytes = (
            _MAX_MESSAGE_BYTES if max_message_bytes is None else max_message_bytes
        )
        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._lock = asyncio.Lock()
        # Set only after the server answers with a version this client accepts.
        self.protocol_version: str | None = None
        # Config name, so an approval prompt can say which server asked.
        # ``danger`` until ``as_tools`` applies the server's configured risk.
        self.server_name = "mcp"
        self.server_risk = "danger"

    async def start(self) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=safe_env(dict(os.environ), extra_allow=self.env_passthrough),
            limit=self._max_message_bytes,
        )
        try:
            result = await self._request(
                "initialize",
                {
                    "protocolVersion": _LATEST_PROTOCOL_VERSION,
                    "capabilities": client_capabilities(_LATEST_PROTOCOL_VERSION),
                    "clientInfo": {"name": "milyonus", "version": __version__},
                },
            )
            version = result.get("protocolVersion") if isinstance(result, dict) else None
            if version not in _HANDSHAKE_PROTOCOL_VERSIONS:
                raise RuntimeError(f"unsupported MCP protocol version: {version!r}")
            self.protocol_version = version
            await self._notify("notifications/initialized", {})
        except BaseException:
            with contextlib.suppress(Exception):
                await self.close()
            raise

    async def _send(self, payload: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("MCP server is not running")
        # json.dumps escapes newlines inside strings. A raw newline would split
        # one message into two frames.
        encoded = json.dumps(payload).encode("utf-8")
        if b"\n" in encoded or b"\r" in encoded:
            raise RuntimeError("refusing to write an MCP message with an embedded newline")
        proc.stdin.write(encoded + b"\n")
        await proc.stdin.drain()

    async def _notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._send(payload)

    async def _read_message(self) -> dict:
        """Read one JSON-RPC object from stdout.

        Lines that are not JSON are skipped (a server log on stdout). The
        caller still has to match ``id`` so a notification in between is not
        taken as the response.
        """
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise RuntimeError("MCP server is not running")
        while True:
            try:
                line = await proc.stdout.readline()
            except ValueError as exc:
                raise RuntimeError(f"MCP message exceeds {self._max_message_bytes} bytes") from exc
            if not line:
                raise RuntimeError("MCP server closed unexpectedly")
            if not line.endswith(b"\n"):
                raise RuntimeError("MCP stdout ended inside a message")
            try:
                text = line.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise RuntimeError("MCP stdout is not UTF-8") from exc
            text = text.rstrip("\r\n")
            if not text.strip():
                continue
            try:
                msg, end = json.JSONDecoder().raw_decode(text)
            except json.JSONDecodeError:
                continue
            if text[end:].strip():
                raise RuntimeError("MCP stdout line contains more than one JSON value")
            if not isinstance(msg, dict):
                raise RuntimeError("MCP message is not a JSON object")
            return msg

    async def _request(self, method: str, params: dict) -> dict:
        async with self._lock:
            self._next_id += 1
            rid = self._next_id
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            while True:
                msg = await self._read_message()
                if is_server_request(msg):
                    if msg.get("id") == rid:
                        raise RuntimeError("MCP server request used the client's request id")
                    await self._send(
                        await response_for_server_request(
                            msg, server=self.server_name, risk=self.server_risk
                        )
                    )
                    continue
                if msg.get("id") == rid:
                    if "error" in msg:
                        raise RuntimeError(redact(str(msg["error"])))
                    result = msg.get("result", {})
                    if not isinstance(result, dict):
                        raise RuntimeError("MCP result is not a JSON object")
                    return result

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
        """Close the server's stdin, then terminate it if it does not exit.

        The spec's stdio shutdown is close-stdin first. ``terminate`` is the
        fallback when the process ignores EOF.
        """
        proc = self._proc
        self._proc = None
        if proc is None or proc.returncode is not None:
            return
        stdin = proc.stdin
        if stdin is not None and not stdin.is_closing():
            stdin.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(stdin.wait_closed(), _SHUTDOWN_WAIT)
        if proc.returncode is not None:
            return
        try:
            await asyncio.wait_for(proc.wait(), _SHUTDOWN_WAIT)
            return
        except TimeoutError:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), _SHUTDOWN_WAIT)
        except TimeoutError:
            proc.kill()
            await proc.wait()
