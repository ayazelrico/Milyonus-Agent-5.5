"""Read-only MCP server for verified memory (stdio, newline-delimited JSON-RPC).

Speaks the subset the in-repo client already uses: `initialize`,
`notifications/initialized`, `ping`, `tools/list`, and `tools/call`. One JSON-RPC
message per line. Nothing but protocol messages is written to stdout.

Tools, and only these tools:

  search   — recall over active memory. Trust-weighted semantic recall when the
             configured embedder already has vectors; otherwise a case-insensitive
             substring match. Does not reindex and does not return quarantine.
  why      — provenance plus the ledger rows for one memory id, and whether the
             hash chain still verifies.
  pending  — items in quarantine (`state=pending`).

There is no write tool. Proposing a candidate stays on the memory pipeline; this
server never inserts, promotes, revokes, or erases.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any

from milyonus.config.schema import MemoryConfig
from milyonus.memory.model import MemoryItem
from milyonus.memory.semantic import SemanticMemory
from milyonus.memory.store import MemoryStore
from milyonus.memory.trust import current_trust
from milyonus.version import __version__

# Versions this server can answer. The in-repo client sends 2024-11-05.
# A requested version in this set is echoed; anything else gets the client version.
_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
_DEFAULT_PROTOCOL = "2024-11-05"

_SUBSTRING_LIMIT = 20
_SEARCH_LIMIT_MAX = 50
_PENDING_LIMIT_MAX = 200

_SERVER_INSTRUCTIONS = (
    "Verified-memory server. search recalls active memory only. "
    "why returns one item's provenance and ledger rows. "
    "pending lists quarantined items. These tools do not write memory."
)


class _ToolError(Exception):
    """A tool-call failure the model should see (`isError`), not a transport error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _tool_specs() -> list[dict[str, Any]]:
    read_only = {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    return [
        {
            "name": "search",
            "description": (
                "Read-only recall over active verified memory, the same set as "
                "`milyonus memory search`. Uses trust-weighted semantic recall "
                "(cosine × current trust) when the configured embedder returns "
                "hits; otherwise a case-insensitive substring match. Does not "
                "reindex. Pending, rejected, revoked, expired, staged, and "
                "erased rows are omitted. Does not write."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Text to recall from active memory.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _SEARCH_LIMIT_MAX,
                        "description": (
                            "Maximum hits. Defaults to the configured semantic "
                            f"recall size, or {_SUBSTRING_LIMIT} for substring."
                        ),
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            "annotations": read_only,
        },
        {
            "name": "why",
            "description": (
                "Provenance and ledger history for one memory id, any state "
                "including an erased tombstone. Returns the stored row, its "
                "source, the ledger entries for that id, and whether the hash "
                "chain verifies. Does not modify the store."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Memory id, for example mem_abc123.",
                    }
                },
                "required": ["id"],
                "additionalProperties": False,
            },
            "annotations": read_only,
        },
        {
            "name": "pending",
            "description": (
                "List memory items still in quarantine (state pending), with "
                "tier, source, and confirmation count. Does not approve, reject, "
                "or promote them. Staged operator rows (t0_staged) are not listed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _PENDING_LIMIT_MAX,
                        "description": f"Maximum rows. Defaults to {_PENDING_LIMIT_MAX}.",
                    }
                },
                "additionalProperties": False,
            },
            "annotations": read_only,
        },
    ]


class MemoryMCPServer:
    """MCP server bound to one memory store. The transport is injectable."""

    def __init__(
        self,
        store: MemoryStore | None = None,
        *,
        config: MemoryConfig | None = None,
        semantic: SemanticMemory | None = None,
    ) -> None:
        self.config = config or MemoryConfig()
        self.store = store or MemoryStore()
        self.semantic = semantic or SemanticMemory(self.store, config=self.config)
        self._writer: asyncio.StreamWriter | None = None

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Read newline-delimited JSON-RPC until EOF."""
        self._writer = writer
        while True:
            line = await reader.readline()
            if not line:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                await self._write(_error(None, -32700, "parse error"))
                continue
            response = self._dispatch(msg)
            if response is not None:
                await self._write(response)

    async def _write(self, obj: dict) -> None:
        assert self._writer is not None
        self._writer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self._writer.drain()

    def _dispatch(self, msg: Any) -> dict | None:
        if isinstance(msg, list) or not isinstance(msg, dict):
            return _error(None, -32600, "invalid request")
        method = msg.get("method")
        has_id = "id" in msg
        mid = msg.get("id")
        if not isinstance(method, str) or not method:
            if not has_id:
                return None
            return _error(mid, -32600, "invalid request")
        try:
            if method == "initialize":
                result = _initialize(msg.get("params"))
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": _tool_specs()}
            elif method == "tools/call":
                result = self._tools_call(msg.get("params"))
            elif method.startswith("notifications/"):
                return None
            else:
                if not has_id:
                    return None
                return _error(mid, -32601, f"unknown method: {method}")
        except _RpcError as exc:
            if not has_id:
                return None
            return _error(mid, exc.code, exc.message)
        if not has_id:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def _tools_call(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise _RpcError(-32602, "invalid params")
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or not name:
            return _tool_failure("invalid_params", "tool name is required")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _tool_failure("invalid_params", "arguments must be an object")
        try:
            if name == "search":
                payload = self._search(arguments)
            elif name == "why":
                payload = self._why(arguments)
            elif name == "pending":
                payload = self._pending(arguments)
            else:
                return _tool_failure("unknown_tool", f"unknown tool: {name}")
        except _ToolError as exc:
            return _tool_failure(exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 - a tool failure must not drop the session
            return _tool_failure("internal", str(exc))
        return _tool_ok(payload)

    def _search(self, arguments: dict) -> dict[str, Any]:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            raise _ToolError("invalid_params", "query is required")
        query = query.strip()
        explicit_limit = arguments.get("limit")
        if self.semantic.enabled:
            limit = _bounded_int(
                explicit_limit,
                default=self.config.vector_recall_k,
                lo=1,
                hi=_SEARCH_LIMIT_MAX,
            )
            recalls = self.semantic.recall(query, k=limit)
            if recalls:
                hits = [_semantic_hit(r.item, r.cosine, r.trust, r.score) for r in recalls]
                return {"mode": "semantic", "query": query, "hits": hits}
        limit = _bounded_int(
            explicit_limit,
            default=_SUBSTRING_LIMIT,
            lo=1,
            hi=_SEARCH_LIMIT_MAX,
        )
        needle = query.casefold()
        now = time.time()
        hits = []
        for item in self.store.active():
            if needle not in item.content.casefold():
                continue
            hits.append(_substring_hit(item, _trust(item, now, self.config)))
            if len(hits) >= limit:
                break
        return {"mode": "substring", "query": query, "hits": hits}

    def _why(self, arguments: dict) -> dict[str, Any]:
        item_id = arguments.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise _ToolError("invalid_params", "id is required")
        item_id = item_id.strip()
        item = self.store.get(item_id)
        if item is None:
            raise _ToolError("not_found", f"not found: {item_id}")
        now = time.time()
        return {
            "item": _item_record(item, _trust(item, now, self.config)),
            "ledger_intact": self.store.verify_ledger(),
            "ledger": _ledger_for(self.store, item.id),
        }

    def _pending(self, arguments: dict) -> dict[str, Any]:
        limit = _bounded_int(
            arguments.get("limit"),
            default=_PENDING_LIMIT_MAX,
            lo=1,
            hi=_PENDING_LIMIT_MAX,
        )
        items = [
            {
                "id": item.id,
                "content": item.content,
                "trust_tier": item.trust_tier,
                "source_kind": item.provenance.source_kind,
                "source_uri": item.provenance.source_uri,
                "actor": item.provenance.actor,
                "confirmations": item.confirmations,
                "created_at": item.created_at,
                "evidence_hash": item.evidence_hash,
                "sensitivity": item.sensitivity,
            }
            for item in self.store.by_state("pending", limit=limit)
        ]
        return {"items": items}


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _initialize(params: Any) -> dict[str, Any]:
    requested = ""
    if isinstance(params, dict):
        version = params.get("protocolVersion")
        if isinstance(version, str):
            requested = version
    protocol = requested if requested in _PROTOCOL_VERSIONS else _DEFAULT_PROTOCOL
    return {
        "protocolVersion": protocol,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "milyonus-memory", "version": __version__},
        "instructions": _SERVER_INSTRUCTIONS,
    }


def _bounded_int(value: Any, *, default: int, lo: int, hi: int) -> int:
    if value is None:
        return default
    # JSON `true` becomes bool, and bool is a subclass of int.
    if isinstance(value, bool) or not isinstance(value, int):
        raise _ToolError("invalid_params", "limit must be an integer")
    if value < lo or value > hi:
        raise _ToolError("invalid_params", f"limit must be between {lo} and {hi}")
    return value


def _trust(item: MemoryItem, now: float, config: MemoryConfig) -> float:
    return current_trust(
        item.trust_tier,
        item.last_reaffirmed_at,
        now,
        config,
        ceiling=item.trust_ceiling,
        sensitivity=item.sensitivity,
    )


def _semantic_hit(item: MemoryItem, cosine: float, trust: float, score: float) -> dict[str, Any]:
    return {
        "id": item.id,
        "content": item.content,
        "trust_tier": item.trust_tier,
        "source_kind": item.provenance.source_kind,
        "trust": trust,
        "cosine": cosine,
        "score": score,
    }


def _substring_hit(item: MemoryItem, trust: float) -> dict[str, Any]:
    return {
        "id": item.id,
        "content": item.content,
        "trust_tier": item.trust_tier,
        "source_kind": item.provenance.source_kind,
        "trust": trust,
    }


def _item_record(item: MemoryItem, trust: float) -> dict[str, Any]:
    provenance = item.provenance
    return {
        "id": item.id,
        "content": item.content,
        "trust_tier": item.trust_tier,
        "state": item.state,
        "evidence_hash": item.evidence_hash,
        "created_at": item.created_at,
        "verified_at": item.verified_at,
        "verdict": item.verdict,
        "confirmations": item.confirmations,
        "expires_at": item.expires_at,
        "trust_score": item.trust_score,
        "trust": trust,
        "trust_ceiling": item.trust_ceiling,
        "last_reaffirmed_at": item.last_reaffirmed_at,
        "reaffirm_count": item.reaffirm_count,
        "sensitivity": item.sensitivity,
        "provenance": {
            "source_kind": provenance.source_kind,
            "source_uri": provenance.source_uri,
            "session_id": provenance.session_id,
            "turn_id": provenance.turn_id,
            "actor": provenance.actor,
        },
    }


def _ledger_for(store: MemoryStore, item_id: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for row in store.ledger_chain():
        if row["item_id"] != item_id:
            continue
        raw = row["detail"]
        entries.append(
            {
                "seq": row["seq"],
                "action": row["action"],
                "prev_hash": row["prev_hash"],
                "entry_hash": row["entry_hash"],
                "detail": json.loads(raw) if raw else {},
                "created_at": row["created_at"],
            }
        )
    return entries


def _tool_ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


def _tool_failure(code: str, message: str) -> dict[str, Any]:
    body = {"error": code, "message": message}
    return {
        "content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
        "isError": True,
    }


def _error(mid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


async def run_stdio(server: MemoryMCPServer | None = None) -> None:
    """Serve MCP over the process stdin/stdout.

    With no server argument, opens the memory store for the current home
    (`MILYONUS_HOME` or `~/.milyonus`) and uses that home's memory config.
    """
    if server is None:
        from milyonus.config.loader import load_config

        cfg = load_config()
        server = MemoryMCPServer(config=cfg.memory)
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    w_transport, w_protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout
    )
    writer = asyncio.StreamWriter(w_transport, w_protocol, reader, loop)
    await server.serve(reader, writer)
