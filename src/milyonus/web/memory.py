"""Memory list, why, revoke-by-source, and weak reaffirm for the local web API.

``list_memory`` and ``why_memory`` read. The list is ``MemoryStore.by_state``
with ``limit=None``, sliced into pages of 200. ``trust`` is ``current_trust``
at request time. Neither call promotes, demotes, erases, revokes, or
reaffirms. The item object is the MCP ``why`` record.

``preview_source`` is ``preview_revoke`` and does not write. ``revoke_source``
is ``revoke_by_source``. ``reaffirm_memory`` is a weak reaffirm: T0 stays on
the CLI, and a call inside the configured interval raises in the store and
writes nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from milyonus.config.schema import MemoryConfig
from milyonus.mcp.server import _item_record, _ledger_for, _trust
from milyonus.memory.model import MemoryItem, MemoryState
from milyonus.memory.store import MemoryStore, ReaffirmError
from milyonus.memory.trust import review_at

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


@dataclass(frozen=True, slots=True)
class MemoryRefusal:
    """A memory call the web API turns into an error body and does not write."""

    status: int
    code: str
    message: str
    retry_after_seconds: float | None = None


def preview_source(store: MemoryStore, source_uri: str) -> dict[str, Any]:
    """The ``preview_revoke`` rows for this exact source. Does not write."""
    return {"items": store.preview_revoke(source_uri)}


def revoke_source(store: MemoryStore, source_uri: str) -> dict[str, Any]:
    """Ids ``revoke_by_source`` revoked, in that order."""
    return {"revoked": store.revoke_by_source(source_uri)}


def _retry_after(item: MemoryItem, config: MemoryConfig, now: float) -> float:
    """Seconds left in the reaffirm interval. Never negative. Not parsed from text."""
    interval = float(config.reaffirm_min_interval_hours * 3600)
    if item.last_reaffirmed_at is None:
        return 0.0
    return max(0.0, interval - (now - item.last_reaffirmed_at))


def reaffirm_memory(
    store: MemoryStore,
    config: MemoryConfig,
    item_id: str,
    *,
    now: float | None = None,
) -> dict[str, Any] | MemoryRefusal:
    """Weak reaffirm of one active row.

    ``signal`` is always ``"weak"``. A T0 row and a ``t0_staged`` row are
    refused before the store is asked to write. Any other non-active state is
    refused the same way. Inside the interval, ``MemoryStore.reaffirm`` raises
    ``ReaffirmError`` and does not write; ``retry_after_seconds`` is computed
    from the row and the config.
    """
    moment = time.time() if now is None else now
    item = store.get(item_id)
    if item is None:
        return MemoryRefusal(404, "not_found", "no such memory")
    if item.trust_tier == "T0" or item.state == "t0_staged":
        return MemoryRefusal(403, "t0_cli_only", "t0 reaffirm stays on the cli")
    if item.state != "active":
        return MemoryRefusal(409, "not_active", "memory is not active")
    try:
        store.reaffirm(
            item_id,
            review_at=review_at(item.trust_tier, moment, config),
            min_interval_seconds=config.reaffirm_min_interval_hours * 3600,
            signal="weak",
            weak_floor=config.weak_reaffirm_floor,
        )
    except ReaffirmError:
        current = store.get(item_id)
        if current is None:
            return MemoryRefusal(404, "not_found", "no such memory")
        when = time.time() if now is None else now
        return MemoryRefusal(
            429,
            "rate_limited",
            "reaffirmed too recently",
            retry_after_seconds=_retry_after(current, config, when),
        )
    updated = store.get(item_id)
    if updated is None:
        return MemoryRefusal(404, "not_found", "no such memory")
    trust_now = time.time() if now is None else now
    return {
        "id": updated.id,
        "trust_ceiling": updated.trust_ceiling,
        "trust": _trust(updated, trust_now, config),
        "reaffirm_count": updated.reaffirm_count,
    }
