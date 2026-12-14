"""Read-only memory list and why for the local web API.

The list is ``MemoryStore.by_state`` with ``limit=None``, sliced into pages of
200. ``trust`` is ``current_trust`` at request time. Neither call promotes,
demotes, erases, revokes, or reaffirms. The item object is the MCP ``why``
record.
"""

from __future__ import annotations

import time
from typing import Any

from milyonus.config.schema import MemoryConfig
from milyonus.mcp.server import _item_record, _ledger_for, _trust
from milyonus.memory.model import MemoryState
from milyonus.memory.store import MemoryStore

PAGE_SIZE = 200

STATES: frozenset[str] = frozenset(
    {
        "pending",
        "active",
        "rejected",
        "revoked",
        "expired",
        "superseded",
        "t0_staged",
        "erased",
    }
)


def list_memory(
    store: MemoryStore,
    config: MemoryConfig,
    *,
    state: MemoryState,
    page: int,
    now: float | None = None,
) -> dict[str, Any]:
    """One page of rows in ``state``, newest ``created_at`` first."""
    moment = time.time() if now is None else now
    rows = store.by_state(state, limit=None)
    start = (page - 1) * PAGE_SIZE
    page_rows = rows[start : start + PAGE_SIZE]
    return {
        "state": state,
        "page": page,
        "page_size": PAGE_SIZE,
        "total": len(rows),
        "items": [_item_record(item, _trust(item, moment, config)) for item in page_rows],
    }


def why_memory(
    store: MemoryStore,
    config: MemoryConfig,
    item_id: str,
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    """The MCP ``why`` document, or ``None`` when the id is not stored."""
    item = store.get(item_id)
    if item is None:
        return None
    moment = time.time() if now is None else now
    return {
        "item": _item_record(item, _trust(item, moment, config)),
        "ledger_intact": store.verify_ledger(),
        "ledger": _ledger_for(store, item.id),
    }
