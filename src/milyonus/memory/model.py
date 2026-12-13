"""Core value types for the verified-memory system (PLAN §4)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

# Trust tiers (PLAN §4.2). Higher tier = stronger claim to promotion.
TrustTier = Literal["T0", "T1", "T2", "T3", "T4"]

# Where a candidate came from — drives which tier is even allowed.
SourceKind = Literal[
    "operator",  # config.toml (T0)
    "user-direct",  # paired user's own words in DM/CLI (T1)
    "agent-observed",  # agent's first-hand deterministic observation (T2)
    "third-party",  # web / email / document / group chat (T3)
    "subagent",  # child agent summary (T4)
    "unknown",  # anything else (T4)
]

# Lifecycle state of a memory row. `erased` is a tombstone: the body is gone,
# the id and evidence hash remain, and the ledger is not rewritten (ADR-012).
MemoryState = Literal[
    "pending",
    "active",
    "rejected",
    "revoked",
    "expired",
    "superseded",
    "t0_staged",
    "erased",
]


@dataclass(slots=True)
class Provenance:
    """The sealed record of where a memory came from (PLAN §4.3)."""

    source_kind: SourceKind
    source_uri: str | None = None
    session_id: str | None = None
    turn_id: int | None = None
    actor: str | None = None  # who asserted it (user ref, tool name, subagent id)


@dataclass(slots=True)
class MemoryItem:
    id: str
    content: str
    trust_tier: TrustTier
    state: MemoryState
    provenance: Provenance
    evidence_hash: str
    created_at: float
    verified_at: float | None = None
    verdict: str | None = None  # verifier's short verdict string
    confirmations: int = 0
    expires_at: float | None = None
    superseded_by: str | None = None
    # Trust-as-a-boundary (decays since last reaffirmation).
    trust_score: float = 1.0
    last_reaffirmed_at: float | None = None
    review_at: float | None = None
    reaffirm_count: int = 0
    trust_ceiling: float = 1.0
    sensitivity: str = "normal"  # normal | sensitive (security/authority)
    # Half-open validity [valid_from, valid_to). None means the bound was not
    # stored. Comparison treats a missing start as created_at and a missing
    # end as open. contradiction is set by the pipeline, not on insert.
    valid_from: float | None = None
    valid_to: float | None = None
    contradiction: bool = False


def finite_timestamp(value: object, name: str) -> float | None:
    """A unix time, or None. Rejects bools and non-finite numbers."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite number or None")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number or None")
    return number


def validity_overlaps(left: MemoryItem, right: MemoryItem) -> bool:
    """Whether two facts' half-open intervals share a time.

    A missing ``valid_from`` uses ``created_at``. A missing ``valid_to`` means
    no end was stored. The interval is ``[start, end)``. An empty interval
    (start >= end) overlaps nothing. Touching at a bound is not an overlap.
    """
    left_start = left.created_at if left.valid_from is None else left.valid_from
    right_start = right.created_at if right.valid_from is None else right.valid_from
    left_end = math.inf if left.valid_to is None else left.valid_to
    right_end = math.inf if right.valid_to is None else right.valid_to
    if left_start >= left_end or right_start >= right_end:
        return False
    return left_start < right_end and right_start < left_end


# Default tier for each source kind (PLAN §4.2).
SOURCE_DEFAULT_TIER: dict[SourceKind, TrustTier] = {
    "operator": "T0",
    "user-direct": "T1",
    "agent-observed": "T2",
    "third-party": "T3",
    "subagent": "T4",
    "unknown": "T4",
}
