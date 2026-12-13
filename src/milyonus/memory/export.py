"""JSON export of one home: sessions, memory, provenance, and the ledger.

The document shape is ADR-012 (`milyonus.memory.export.v1`). A later
`GET /v1/export` is specified to call `export_document` for the caller's home.
It does not grow a second schema. This module does not read `.env`, API keys,
or operator private material.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from milyonus.config.paths import state_db
from milyonus.core.store import SessionRow, SessionStore
from milyonus.memory.model import MemoryItem
from milyonus.memory.store import MemoryStore, ledger_detail

EXPORT_FORMAT = "milyonus.memory.export.v1"


def export_document(
    memory: MemoryStore,
    sessions: SessionStore,
    *,
    exported_at: float | None = None,
) -> dict[str, Any]:
    """Serialize one home. Read-only: stores are not modified."""
    return {
        "format": EXPORT_FORMAT,
        "exported_at": time.time() if exported_at is None else exported_at,
        "sessions": [_session(sessions, row) for row in sessions.all_sessions()],
        "memory": [_memory_item(item) for item in memory.all_items()],
        "negative_memory": [_negative(row) for row in memory.all_negatives()],
        "ledger": [_ledger(row) for row in memory.ledger_chain()],
    }


def export_home(
    db_path: Path | None = None,
    *,
    exported_at: float | None = None,
) -> dict[str, Any]:
    """Open the home's `state.db` (or `db_path`), export it, and close both stores."""
    path = state_db() if db_path is None else db_path
    memory = MemoryStore(path)
    try:
        sessions = SessionStore(path)
        try:
            return export_document(memory, sessions, exported_at=exported_at)
        finally:
            sessions.close()
    finally:
        memory.close()


def export_json(document: dict[str, Any]) -> str:
    """UTF-8 JSON text, stable key order from `export_document`, trailing newline."""
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


def _session(sessions: SessionStore, row: SessionRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "channel": row.channel,
        "user_ref": row.user_ref,
        "title": row.title,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "parent_id": row.parent_id,
        "messages": [_message(message) for message in sessions.history(row.id)],
    }


def _message(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "turn": row["turn"],
        "role": row["role"],
        "content": row["content"],
        "tool_json": row["tool_json"],
        "created_at": row["created_at"],
    }


def _memory_item(item: MemoryItem) -> dict[str, Any]:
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
        "valid_from": item.valid_from,
        "valid_to": item.valid_to,
        "contradiction": item.contradiction,
        "provenance": {
            "source_kind": provenance.source_kind,
            "source_uri": provenance.source_uri,
            "session_id": provenance.session_id,
            "turn_id": provenance.turn_id,
            "actor": provenance.actor,
        },
    }


def _negative(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "content": row["content"],
        "reason": row["reason"],
        "source_uri": row["source_uri"],
        "created_at": row["created_at"],
    }


def _ledger(row: Any) -> dict[str, Any]:
    return {
        "seq": row["seq"],
        "prev_hash": row["prev_hash"],
        "entry_hash": row["entry_hash"],
        "action": row["action"],
        "item_id": row["item_id"],
        "detail": ledger_detail(row["detail"]),
        "created_at": row["created_at"],
    }
