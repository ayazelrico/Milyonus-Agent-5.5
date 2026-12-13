"""The verified-memory pipeline: Ingest -> Quarantine -> Verify -> Promote.

This is the only path from a memory candidate to durable memory (PLAN §4.3).
The agent never writes memory directly; it calls `propose`, which quarantines,
and `process_pending`, which verifies and promotes/rejects according to the
trust-tier rules (PLAN §4.2):

  T0 operator      — set by config, not through this pipeline.
  T1 user-direct   — promote immediately if it passes the injection scan.
  T2 agent-observed— promote with a verifier approval.
  T3 third-party   — needs N confirmations AND verifier approval; else expires.
  T4 subagent/unknown — never auto-promotes; waits for explicit user approval.

Every rejection is written to negative memory so a rephrase is caught next time.

A candidate may carry ``valid_from`` and ``valid_to``. Promotion compares the
new row with other active rows. When the validity intervals overlap and the
texts are a lexical contradiction, the new row's ``contradiction`` flag is
set and a ``contradict`` ledger row names the other id. The older row is not
rewritten. ``mark_active`` by itself does not set the flag.
"""

from __future__ import annotations

import time

from milyonus.config.schema import MemoryConfig
from milyonus.memory.model import (
    SOURCE_DEFAULT_TIER,
    Provenance,
    SourceKind,
    TrustTier,
    validity_overlaps,
)
from milyonus.memory.negative import DEFAULT_CONTRADICTION_THRESHOLD, contradicts, is_rephrase
from milyonus.memory.store import MemoryStore
from milyonus.memory.trust import review_at
from milyonus.memory.verifier import RuleBasedVerifier, Verdict


class MemoryPipeline:
    def __init__(
        self,
        store: MemoryStore,
        *,
        config: MemoryConfig | None = None,
        verifier=None,
        semantic=None,
        contradiction_threshold: float = DEFAULT_CONTRADICTION_THRESHOLD,
    ) -> None:
        self.store = store
        self.config = config or MemoryConfig()
        # RuleBasedVerifier is always the floor; a ModelVerifier can be injected.
        self.verifier = verifier or RuleBasedVerifier()
        # Optional semantic layer: a promoted memory is embedded for recall.
        # Indexing failures never block a promotion (recall is best-effort).
        self.semantic = semantic
        # Same default consolidate() uses for its pair list. This path writes
        # the stored flag; consolidation does not.
        self.contradiction_threshold = contradiction_threshold

    def _index(self, item_id: str) -> None:
        if self.semantic is None:
            return
        item = self.store.get(item_id)
        if item is not None and item.state == "active":
            self.semantic.index_item(item)

    # --- ingest ---------------------------------------------------------

    def propose(
        self,
        content: str,
        *,
        source_kind: SourceKind,
        source_uri: str | None = None,
        session_id: str | None = None,
        turn_id: int | None = None,
        actor: str | None = None,
        derived_from: str | None = None,
        tier: TrustTier | None = None,
        valid_from: float | None = None,
        valid_to: float | None = None,
    ) -> str:
        """Quarantine a candidate. Returns the pending item id. Nothing is
        promoted here — promotion happens in process_pending.

        ``valid_from`` and ``valid_to`` are optional unix timestamps. An
        inverted pair is still quarantined; ``process_one`` rejects it.
        """
        prov = Provenance(
            source_kind=source_kind,
            source_uri=source_uri,
            session_id=session_id,
            turn_id=turn_id,
            actor=actor,
        )
        resolved_tier = tier or SOURCE_DEFAULT_TIER[source_kind]
        return self.store.insert_candidate(
            content,
            trust_tier=resolved_tier,
            provenance=prov,
            derived_from=derived_from,
            valid_from=valid_from,
            valid_to=valid_to,
        )

    def _promote(
        self,
        item_id: str,
        *,
        verdict: str,
        confirmations: int,
        review_at: float | None = None,
    ) -> None:
        self.store.mark_active(
            item_id,
            verdict=verdict,
            confirmations=confirmations,
            review_at=review_at,
        )
        self._flag_contradictions(item_id)
        self._index(item_id)

    def _reject_inverted_interval(self, item) -> bool:
        """Reject a stored pair that is not strictly ordered. No negative row."""
        if item.valid_from is None or item.valid_to is None:
            return False
        if item.valid_from < item.valid_to:
            return False
        self.store.mark_rejected(item.id, reason="valid_from must be earlier than valid_to")
        return True

    def _flag_contradictions(self, item_id: str) -> None:
        """Flag the new active row against overlapping active contradictions.

        One ledger ``contradict`` row per other id, oldest other first. The
        other row is not updated.
        """
        item = self.store.get(item_id)
        if item is None or item.state != "active":
            return
        others = [other for other in self.store.active(limit=None) if other.id != item.id]
        others.sort(key=lambda other: (other.created_at, other.id))
        for other in others:
            if not validity_overlaps(item, other):
                continue
            if not contradicts(item.content, other.content, threshold=self.contradiction_threshold):
                continue
            self.store.flag_contradiction(item.id, other_id=other.id)

    # --- verify + promote ----------------------------------------------

    async def _verify(self, content: str, item) -> Verdict:
        existing = [m.content for m in self.store.active(limit=None)]
        result = self.verifier.verify(
            content,
            source_kind=item.provenance.source_kind,
            trust_tier=item.trust_tier,
            existing=existing,
        )
        # ModelVerifier.verify is async; RuleBasedVerifier.verify is sync.
        if hasattr(result, "__await__"):
            result = await result
        return result

    async def process_one(self, item_id: str) -> str:
        """Evaluate a single pending item. Returns its resulting state."""
        item = self.store.get(item_id)
        if item is None or item.state != "pending":
            return item.state if item else "missing"

        # A deadline that has passed is not another confirmation. Unconfirmed
        # T3 rows carry expires_at; re-processing them must not slide it.
        now = time.time()
        if item.expires_at is not None and item.expires_at <= now:
            self.store.expire_due(now)
            current = self.store.get(item_id)
            return current.state if current else "missing"

        if self._reject_inverted_interval(item):
            return "rejected"

        # 1. Rephrase-of-rejected check (negative memory).
        prior_neg = [n["content"] for n in self.store.negatives()]
        rephrase, matched, score = is_rephrase(
            item.content, prior_neg, threshold=self.config.rephrase_similarity
        )
        if rephrase:
            self.store.mark_rejected(
                item_id, reason=f"rephrase of a rejected idea (similarity {score:.2f})"
            )
            return "rejected"

        # 2. Verifier (rule-based floor, optional model on top).
        verdict = await self._verify(item.content, item)
        if not verdict.approved:
            self.store.mark_rejected(item_id, reason=verdict.reason)
            self.store.add_negative(
                item.content, reason=verdict.reason, source_uri=item.provenance.source_uri
            )
            return "rejected"

        # 3. Tier-specific promotion rules.
        tier = item.trust_tier
        if tier == "T1":
            self._promote(
                item_id,
                verdict=verdict.reason,
                confirmations=1,
                review_at=review_at(tier, time.time(), self.config),
            )
            return "active"
        if tier == "T2":
            self._promote(
                item_id,
                verdict=verdict.reason,
                confirmations=1,
                review_at=review_at(tier, time.time(), self.config),
            )
            return "active"
        if tier == "T3":
            needed = self.config.t3_confirmations_required
            if item.confirmations + 1 >= needed:
                self._promote(
                    item_id,
                    verdict=verdict.reason,
                    confirmations=item.confirmations + 1,
                    review_at=review_at(tier, time.time(), self.config),
                )
                return "active"
            # Not enough confirmations yet: keep pending. The deadline is the
            # first time this was seen, not "N days after the last re-check" —
            # consolidation re-enters this path and must not push the TTL out
            # forever. mark_active clears it if the claim later promotes.
            self.store.add_confirmation(item_id)
            if item.expires_at is None:
                self.store.set_expiry(
                    item_id, expires_at=time.time() + self.config.t3_ttl_days * 86400
                )
            return "pending"
        # T4 and anything else: never auto-promote.
        return "pending"

    async def process_pending(self) -> dict[str, int]:
        """Process all pending items. Returns a count of resulting states."""
        counts = {"active": 0, "rejected": 0, "pending": 0}
        for item in self.store.by_state("pending", limit=None):
            state = await self.process_one(item.id)
            counts[state] = counts.get(state, 0) + 1
        return counts

    def approve_pending(self, item_id: str) -> str:
        """Explicit user approval promotes a pending item regardless of tier
        (the only path for T4). Ledgered as a normal promotion."""
        item = self.store.get(item_id)
        if item is None or item.state != "pending":
            return "missing"
        if self._reject_inverted_interval(item):
            return "rejected"
        self._promote(item_id, verdict="user approval", confirmations=item.confirmations)
        return "active"
