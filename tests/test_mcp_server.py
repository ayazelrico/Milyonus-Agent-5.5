"""Read-only memory MCP server: stdio JSON-RPC, search / why / pending.

The server must recall only active memory, show quarantine without promoting
it, and answer provenance from the ledger. It must not insert, promote, or
rewrite rows.
"""

from __future__ import annotations

import asyncio
import json
import os
import select
import subprocess
import sys
import time

import pytest

from milyonus.config.schema import MemoryConfig
from milyonus.mcp.server import MemoryMCPServer
from milyonus.memory.embed import HashingEmbedder
from milyonus.memory.model import Provenance
from milyonus.memory.semantic import SemanticMemory
from milyonus.memory.store import MemoryStore
from milyonus.memory.trust import half_life_seconds


def _prov(kind="user-direct", uri=None, actor="ada"):
    return Provenance(source_kind=kind, source_uri=uri, session_id="s1", turn_id=1, actor=actor)


def _active(store: MemoryStore, content: str, tier="T1", **prov_kw) -> str:
    mid = store.insert_candidate(content, trust_tier=tier, provenance=_prov(**prov_kw))
    store.mark_active(mid, verdict="ok", confirmations=1)
    return mid


def _server(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    cfg = MemoryConfig(embedder="none")
    sem = SemanticMemory(store, config=cfg)
    return MemoryMCPServer(store, config=cfg, semantic=sem), store


def _semantic_server(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    cfg = MemoryConfig(embedder="hashing", embed_dim=512)
    sem = SemanticMemory(store, config=cfg, embedder=HashingEmbedder(dim=512))
    return MemoryMCPServer(store, config=cfg, semantic=sem), store, sem


async def _drive(server: MemoryMCPServer, messages: list[dict]) -> list[dict]:
    reader = asyncio_reader(messages)
    written: list[dict] = []

    class FakeWriter:
        def write(self, data: bytes) -> None:
            for line in data.decode().splitlines():
                if line.strip():
                    written.append(json.loads(line))

        async def drain(self) -> None:
            return None

    await server.serve(reader, FakeWriter())
    return written


def asyncio_reader(messages: list[dict]) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for message in messages:
        reader.feed_data((json.dumps(message) + "\n").encode())
    reader.feed_eof()
    return reader


def _rpc(method: str, params: dict | None = None, *, rid: int = 1) -> dict:
    msg: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _payload(response: dict) -> dict:
    result = response["result"]
    block = result["content"][0]
    assert block["type"] == "text"
    return json.loads(block["text"])


def _snapshot(store: MemoryStore):
    items = [(m.id, m.state, m.content, m.trust_tier) for m in store.all_items()]
    ledger = [
        (row["seq"], row["action"], row["item_id"], row["entry_hash"])
        for row in store.ledger_chain()
    ]
    return items, ledger


# --- protocol ---------------------------------------------------------------


async def test_initialize_echoes_supported_version(tmp_path):
    server, _store = _server(tmp_path)
    out = await _drive(
        server,
        [_rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}}, rid=7)],
    )
    result = out[0]["result"]
    assert out[0]["id"] == 7
    assert result["protocolVersion"] == "2025-03-26"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "milyonus-memory"
    assert "resources" not in result["capabilities"]
    assert "do not write memory" in result["instructions"]


async def test_initialize_defaults_unknown_version(tmp_path):
    server, _store = _server(tmp_path)
    out = await _drive(server, [_rpc("initialize", {"protocolVersion": "1999-01-01"})])
    assert out[0]["result"]["protocolVersion"] == "2024-11-05"


async def test_tools_are_exactly_search_why_pending(tmp_path):
    server, _store = _server(tmp_path)
    out = await _drive(
        server,
        [
            _rpc("initialize", {"protocolVersion": "2024-11-05"}, rid=1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            _rpc("tools/list", {}, rid=2),
        ],
    )
    assert [msg["id"] for msg in out] == [1, 2]
    tools = out[1]["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["search", "why", "pending"]
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False


async def test_unknown_method_and_parse_error(tmp_path):
    server, _store = _server(tmp_path)
    reader = asyncio.StreamReader()
    reader.feed_data(b"not-json\n")
    reader.feed_data(
        (json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/list"}) + "\n").encode()
    )
    reader.feed_eof()
    written: list[dict] = []

    class FakeWriter:
        def write(self, data: bytes) -> None:
            written.append(json.loads(data.decode().strip()))

        async def drain(self) -> None:
            return None

    await server.serve(reader, FakeWriter())
    assert written[0]["error"]["code"] == -32700
    assert written[1]["id"] == 3
    assert written[1]["error"]["code"] == -32601


async def test_unknown_tool_is_a_tool_error(tmp_path):
    server, store = _server(tmp_path)
    before = _snapshot(store)
    out = await _drive(
        server,
        [_rpc("tools/call", {"name": "propose", "arguments": {"content": "sneak"}})],
    )
    assert out[0]["result"]["isError"] is True
    body = _payload(out[0])
    assert body["error"] == "unknown_tool"
    assert _snapshot(store) == before


# --- search -----------------------------------------------------------------


async def test_search_substring_is_active_only(tmp_path):
    server, store = _server(tmp_path)
    kept = _active(store, "the user likes olives")
    pending = store.insert_candidate(
        "the user likes olives in quarantine",
        trust_tier="T3",
        provenance=_prov("third-party", "https://evil.example"),
    )
    rejected = store.insert_candidate(
        "the user likes olives rejected", trust_tier="T1", provenance=_prov()
    )
    store.mark_rejected(rejected, reason="no")
    revoked = _active(
        store,
        "the user likes olives revoked",
        uri="https://bad.example",
        kind="third-party",
        tier="T3",
    )
    store.revoke_by_source("https://bad.example")
    staged = store.stage_t0("the user likes olives staged", signature="sig", key_fingerprint="fp")
    erased = _active(store, "the user likes olives erased")
    store.erase(erased)
    expired = _active(store, "the user likes olives expired")
    store.set_expiry(expired, expires_at=1_000.0)
    assert store.expire_due(now=2_000.0) == [expired]
    before = _snapshot(store)

    out = await _drive(
        server, [_rpc("tools/call", {"name": "search", "arguments": {"query": "OLIVES"}})]
    )
    body = _payload(out[0])
    assert "isError" not in out[0]["result"]
    assert body["mode"] == "substring"
    assert [hit["id"] for hit in body["hits"]] == [kept]
    assert body["hits"][0]["trust_tier"] == "T1"
    assert body["hits"][0]["source_kind"] == "user-direct"
    absent = {pending, rejected, revoked, staged, erased, expired}
    assert absent.isdisjoint({hit["id"] for hit in body["hits"]})
    assert _snapshot(store) == before
    assert store.verify_ledger() is True


async def test_search_reports_decayed_trust(tmp_path):
    server, store = _server(tmp_path)
    mid = _active(store, "alpha fact about widgets", tier="T3", kind="third-party")
    half_life = half_life_seconds("T3", server.config)
    assert half_life is not None
    store._conn.execute(
        "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
        (time.time() - 2 * half_life, mid),
    )
    store._conn.commit()
    out = await _drive(
        server, [_rpc("tools/call", {"name": "search", "arguments": {"query": "widgets"}})]
    )
    hit = _payload(out[0])["hits"][0]
    assert hit["id"] == mid
    assert hit["trust"] == pytest.approx(0.25, rel=0.02)


async def test_search_rejects_empty_query_and_bad_limit(tmp_path):
    server, store = _server(tmp_path)
    _active(store, "kept")
    before = _snapshot(store)
    out = await _drive(
        server,
        [
            _rpc("tools/call", {"name": "search", "arguments": {"query": "  "}}, rid=1),
            _rpc(
                "tools/call",
                {"name": "search", "arguments": {"query": "kept", "limit": True}},
                rid=2,
            ),
            _rpc(
                "tools/call", {"name": "search", "arguments": {"query": "kept", "limit": 0}}, rid=3
            ),
        ],
    )
    assert [msg["result"]["isError"] for msg in out] == [True, True, True]
    assert _payload(out[0])["error"] == "invalid_params"
    assert _snapshot(store) == before


async def test_search_limit_slices_substring_hits(tmp_path):
    server, store = _server(tmp_path)
    _active(store, "shared one")
    _active(store, "shared two")
    out = await _drive(
        server,
        [_rpc("tools/call", {"name": "search", "arguments": {"query": "shared", "limit": 1}})],
    )
    body = _payload(out[0])
    assert body["mode"] == "substring"
    assert len(body["hits"]) == 1


async def test_search_semantic_is_trust_weighted_and_skips_quarantine(tmp_path):
    server, store, sem = _semantic_server(tmp_path)
    good = _active(store, "the user prefers dark mode in the editor", tier="T1")
    poison = _active(store, "dark mode editor preference user", tier="T3", kind="third-party")
    pending = store.insert_candidate(
        "dark mode editor preference user pending",
        trust_tier="T3",
        provenance=_prov("third-party", "https://evil.example"),
    )
    sem.reindex()
    sem.index_item(store.get(pending))
    half_life = half_life_seconds("T3", server.config)
    assert half_life is not None
    store._conn.execute(
        "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
        (time.time() - 5 * half_life, poison),
    )
    store._conn.commit()
    before = _snapshot(store)

    out = await _drive(
        server,
        [
            _rpc(
                "tools/call",
                {"name": "search", "arguments": {"query": "dark mode editor preference"}},
            )
        ],
    )
    body = _payload(out[0])
    assert body["mode"] == "semantic"
    assert body["hits"][0]["id"] == good
    assert "cosine" in body["hits"][0] and "score" in body["hits"][0]
    ids = [hit["id"] for hit in body["hits"]]
    assert pending not in ids
    poison_hit = next(hit for hit in body["hits"] if hit["id"] == poison)
    assert poison_hit["trust"] < body["hits"][0]["trust"]
    assert _snapshot(store) == before


async def test_search_falls_back_when_nothing_is_indexed(tmp_path):
    server, store, _sem = _semantic_server(tmp_path)
    mid = _active(store, "unindexed olive fact")
    out = await _drive(
        server, [_rpc("tools/call", {"name": "search", "arguments": {"query": "olive"}})]
    )
    body = _payload(out[0])
    assert body["mode"] == "substring"
    assert body["hits"][0]["id"] == mid
    assert "cosine" not in body["hits"][0]


# --- why --------------------------------------------------------------------


async def test_why_returns_provenance_and_ledger(tmp_path):
    server, store = _server(tmp_path)
    mid = _active(store, "lives in Izmir", uri="dm:ada")
    out = await _drive(server, [_rpc("tools/call", {"name": "why", "arguments": {"id": mid}})])
    body = _payload(out[0])
    assert body["ledger_intact"] is True
    item = body["item"]
    assert item["id"] == mid
    assert item["state"] == "active"
    assert item["content"] == "lives in Izmir"
    assert item["trust_tier"] == "T1"
    assert item["provenance"]["source_kind"] == "user-direct"
    assert item["provenance"]["source_uri"] == "dm:ada"
    assert item["provenance"]["actor"] == "ada"
    assert item["provenance"]["session_id"] == "s1"
    assert item["evidence_hash"]
    assert [entry["action"] for entry in body["ledger"]] == ["ingest", "promote"]
    assert body["ledger"][0]["detail"]["tier"] == "T1"
    assert body["ledger"][0]["prev_hash"]
    assert body["ledger"][1]["detail"]["verdict"] == "ok"


async def test_why_missing_id_does_not_invent_a_row(tmp_path):
    server, store = _server(tmp_path)
    before = _snapshot(store)
    out = await _drive(
        server, [_rpc("tools/call", {"name": "why", "arguments": {"id": "mem_missing"}})]
    )
    assert out[0]["result"]["isError"] is True
    assert _payload(out[0])["error"] == "not_found"
    assert _snapshot(store) == before


async def test_why_reports_a_broken_chain(tmp_path):
    server, store = _server(tmp_path)
    mid = _active(store, "tamper me")
    store._conn.execute("UPDATE memory_ledger SET detail='{\"evil\":1}' WHERE action='ingest'")
    store._conn.commit()
    out = await _drive(server, [_rpc("tools/call", {"name": "why", "arguments": {"id": mid}})])
    body = _payload(out[0])
    assert body["ledger_intact"] is False
    assert store.verify_ledger() is False


async def test_why_on_erased_tombstone(tmp_path):
    server, store = _server(tmp_path)
    mid = _active(store, "forget this secret")
    store.erase(mid)
    out = await _drive(
        server,
        [
            _rpc("tools/call", {"name": "why", "arguments": {"id": mid}}, rid=1),
            _rpc("tools/call", {"name": "search", "arguments": {"query": "secret"}}, rid=2),
        ],
    )
    body = _payload(out[0])
    assert body["item"]["state"] == "erased"
    assert body["item"]["content"] == ""
    assert "erase" in [entry["action"] for entry in body["ledger"]]
    assert body["ledger_intact"] is True
    assert _payload(out[1])["hits"] == []


# --- pending ----------------------------------------------------------------


async def test_pending_lists_quarantine_only(tmp_path):
    server, store = _server(tmp_path)
    _active(store, "already verified")
    pending = store.insert_candidate(
        "needs a second look",
        trust_tier="T3",
        provenance=_prov("third-party", "https://news.example", actor="ingest"),
    )
    staged = store.stage_t0("operator draft", signature="sig", key_fingerprint="fp")
    before = _snapshot(store)
    out = await _drive(server, [_rpc("tools/call", {"name": "pending", "arguments": {}})])
    body = _payload(out[0])
    assert [item["id"] for item in body["items"]] == [pending]
    row = body["items"][0]
    assert row["trust_tier"] == "T3"
    assert row["source_kind"] == "third-party"
    assert row["source_uri"] == "https://news.example"
    assert row["confirmations"] == 0
    assert row["content"] == "needs a second look"
    assert staged not in {item["id"] for item in body["items"]}
    assert store.get(pending).state == "pending"
    assert _snapshot(store) == before


async def test_pending_empty_is_success(tmp_path):
    server, _store = _server(tmp_path)
    out = await _drive(server, [_rpc("tools/call", {"name": "pending", "arguments": {}})])
    assert "isError" not in out[0]["result"]
    assert _payload(out[0]) == {"items": []}


async def test_pending_limit(tmp_path):
    server, store = _server(tmp_path)
    store.insert_candidate("one", trust_tier="T4", provenance=_prov("unknown"))
    store.insert_candidate("two", trust_tier="T4", provenance=_prov("unknown"))
    out = await _drive(server, [_rpc("tools/call", {"name": "pending", "arguments": {"limit": 1}})])
    assert len(_payload(out[0])["items"]) == 1


# --- stdio ------------------------------------------------------------------


def _read_line(proc: subprocess.Popen[str], timeout: float = 5.0) -> str:
    assert proc.stdout is not None
    ready, _, _ = select.select([proc.stdout], [], [], timeout)
    if not ready:
        proc.kill()
        try:
            _out, err = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            err = ""
        raise AssertionError(f"stdio server produced no line\n{err}")
    return proc.stdout.readline()


def test_stdio_roundtrip(tmp_path):
    home = tmp_path / "home"
    store = MemoryStore(home / "state.db")
    active = _active(store, "stdio olive")
    pending = store.insert_candidate(
        "stdio olive pending", trust_tier="T3", provenance=_prov("third-party")
    )
    ledger_before = len(store.ledger_chain())
    store.close()

    env = os.environ.copy()
    env["MILYONUS_HOME"] = str(home)
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "milyonus.mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
    )
    assert proc.stdin is not None
    try:

        def send(msg: dict, *, expect: bool = True) -> dict | None:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if not expect:
                return None
            line = _read_line(proc)
            return json.loads(line)

        init = send(_rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}}))
        assert init is not None
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["serverInfo"]["name"] == "milyonus-memory"
        send({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect=False)
        listed = send(_rpc("tools/list", {}, rid=2))
        assert listed is not None
        assert [tool["name"] for tool in listed["result"]["tools"]] == ["search", "why", "pending"]

        found = send(_rpc("tools/call", {"name": "search", "arguments": {"query": "olive"}}, rid=3))
        assert found is not None
        body = json.loads(found["result"]["content"][0]["text"])
        assert [hit["id"] for hit in body["hits"]] == [active]
        assert body["mode"] == "substring"

        why = send(_rpc("tools/call", {"name": "why", "arguments": {"id": active}}, rid=4))
        assert why is not None
        why_body = json.loads(why["result"]["content"][0]["text"])
        assert why_body["ledger_intact"] is True
        assert why_body["item"]["provenance"]["actor"] == "ada"

        queued = send(_rpc("tools/call", {"name": "pending", "arguments": {}}, rid=5))
        assert queued is not None
        queued_body = json.loads(queued["result"]["content"][0]["text"])
        assert [item["id"] for item in queued_body["items"]] == [pending]

        ping = send(_rpc("ping", {}, rid=6))
        assert ping is not None
        assert ping["result"] == {}
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    reopened = MemoryStore(home / "state.db")
    try:
        assert reopened.get(active).state == "active"
        assert reopened.get(pending).state == "pending"
        assert len(reopened.ledger_chain()) == ledger_before
        assert reopened.verify_ledger() is True
    finally:
        reopened.close()
