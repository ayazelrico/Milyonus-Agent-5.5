"""Temporal bounds on facts, and a contradiction flag set only by the pipeline."""

from __future__ import annotations

import hashlib
import json
import sqlite3

from milyonus.memory.consolidate import consolidate
from milyonus.memory.model import Provenance
from milyonus.memory.negative import contradicts, jaccard
from milyonus.memory.pipeline import MemoryPipeline
from milyonus.memory.store import MemoryStore

PLAIN = "alpha bravo charlie delta echo foxtrot golf hotel india juliet"
NEGATED = "alpha bravo charlie delta echo foxtrot golf hotel india not juliet"


def _pipe(tmp_path) -> MemoryPipeline:
    return MemoryPipeline(MemoryStore(tmp_path / "state.db"))


def _prov() -> Provenance:
    return Provenance(source_kind="user-direct", session_id="s", turn_id=0)


def test_polarity_pair_meets_the_default_threshold():
    assert jaccard(PLAIN, NEGATED) >= 0.9
    assert contradicts(PLAIN, NEGATED)
    assert not contradicts(PLAIN, PLAIN + " kilo")


def test_old_database_loads_without_bounds_or_a_rewritten_ledger(tmp_path):
    path = tmp_path / "state.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE memory (
            id TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            trust_tier TEXT NOT NULL,
            state TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            source_uri TEXT,
            session_id TEXT,
            turn_id INTEGER,
            actor TEXT,
            evidence_hash TEXT NOT NULL,
            created_at REAL NOT NULL,
            verified_at REAL,
            verdict TEXT,
            confirmations INTEGER NOT NULL DEFAULT 0,
            expires_at REAL,
            superseded_by TEXT,
            derived_from TEXT,
            trust_score REAL NOT NULL DEFAULT 1.0,
            last_reaffirmed_at REAL,
            review_at REAL,
            reaffirm_count INTEGER NOT NULL DEFAULT 0,
            signature TEXT,
            key_fingerprint TEXT,
            trust_ceiling REAL NOT NULL DEFAULT 1.0,
            sensitivity TEXT NOT NULL DEFAULT 'normal'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE memory_ledger (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            prev_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL,
            action TEXT NOT NULL,
            item_id TEXT,
            detail TEXT,
            created_at REAL NOT NULL
        )
        """
    )
    detail = {"eh": "abc", "sensitivity": "normal", "tier": "T1"}
    prev = "0" * 64
    ts = 10.0
    body = json.dumps(
        {"action": "ingest", "item_id": "mem_old", "detail": detail, "ts": ts},
        sort_keys=True,
        ensure_ascii=False,
    )
    entry = hashlib.sha256((prev + body).encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO memory(id,content,trust_tier,state,source_kind,evidence_hash,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("mem_old", "legacy fact", "T1", "active", "user-direct", "abc", ts),
    )
    conn.execute(
        "INSERT INTO memory_ledger(prev_hash,entry_hash,action,item_id,detail,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (prev, entry, "ingest", "mem_old", json.dumps(detail), ts),
    )
    conn.commit()
    conn.close()

    store = MemoryStore(path)
    try:
        columns = {row[1] for row in store._conn.execute("PRAGMA table_info(memory)")}
        assert {"valid_from", "valid_to", "contradiction"} <= columns
        item = store.get("mem_old")
        assert item is not None
        assert item.content == "legacy fact"
        assert item.state == "active"
        assert item.valid_from is None
        assert item.valid_to is None
        assert item.contradiction is False
        assert store.verify_ledger() is True
        assert store.ledger_chain()[0]["entry_hash"] == entry
    finally:
        store.close()

    reopened = MemoryStore(path)
    try:
        item = reopened.get("mem_old")
        assert item is not None
        assert item.contradiction is False
        assert reopened.verify_ledger() is True
        assert reopened.ledger_chain()[0]["entry_hash"] == entry
    finally:
        reopened.close()


def test_mark_active_does_not_set_the_contradiction_flag(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    first = store.insert_candidate(PLAIN, trust_tier="T1", provenance=_prov())
    second = store.insert_candidate(NEGATED, trust_tier="T1", provenance=_prov())
    store.mark_active(first, verdict="ok", confirmations=1)
    store.mark_active(second, verdict="ok", confirmations=1)
    assert store.get(first).contradiction is False
    assert store.get(second).contradiction is False
    assert "contradict" not in [row["action"] for row in store.ledger_chain()]
    assert store.verify_ledger() is True
    store.close()


def test_t0_activation_does_not_set_the_contradiction_flag(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    kept = store.insert_candidate(PLAIN, trust_tier="T1", provenance=_prov())
    store.mark_active(kept, verdict="ok", confirmations=1)
    staged = store.stage_t0(NEGATED, signature="sig", key_fingerprint="fp")
    store.activate_t0(staged, signature="sig2")
    assert store.get(staged).state == "active"
    assert store.get(staged).contradiction is False
    assert store.get(kept).contradiction is False
    assert "contradict" not in [row["action"] for row in store.ledger_chain()]
    store.close()


async def test_promotion_flags_an_overlapping_contradiction(tmp_path):
    pipe = _pipe(tmp_path)
    older = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=100)
    assert await pipe.process_one(older) == "active"
    newer = pipe.propose(NEGATED, source_kind="user-direct", valid_from=50, valid_to=200)
    assert await pipe.process_one(newer) == "active"

    new_item = pipe.store.get(newer)
    old_item = pipe.store.get(older)
    assert new_item is not None and old_item is not None
    assert new_item.contradiction is True
    assert new_item.valid_from == 50
    assert new_item.valid_to == 200
    assert old_item.contradiction is False
    assert old_item.state == "active"
    assert new_item.state == "active"

    rows = [row for row in pipe.store.ledger_chain() if row["item_id"] == newer]
    assert [row["action"] for row in rows] == ["ingest", "promote", "contradict"]
    flagged = json.loads(rows[-1]["detail"])
    assert flagged == {"other": older}
    assert PLAIN not in rows[-1]["detail"]
    assert NEGATED not in rows[-1]["detail"]
    ingest = json.loads(rows[0]["detail"])
    assert ingest["valid_from"] == 50
    assert ingest["valid_to"] == 200
    assert "alpha" not in rows[0]["detail"]
    assert pipe.store.verify_ledger() is True
    assert pipe.store.flag_contradiction(newer, other_id=older) is False
    assert [row["action"] for row in pipe.store.ledger_chain() if row["item_id"] == newer] == [
        "ingest",
        "promote",
        "contradict",
    ]


async def test_a_bound_that_only_touches_is_not_a_contradiction(tmp_path):
    pipe = _pipe(tmp_path)
    ended = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=100)
    assert await pipe.process_one(ended) == "active"
    sequential = pipe.propose(NEGATED, source_kind="user-direct", valid_from=100, valid_to=200)
    assert await pipe.process_one(sequential) == "active"
    assert pipe.store.get(sequential).contradiction is False
    assert pipe.store.get(sequential).state == "active"
    assert pipe.store.verify_ledger() is True


async def test_a_new_fact_does_not_contradict_one_that_already_ended(tmp_path):
    pipe = _pipe(tmp_path)
    ended = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=1)
    assert await pipe.process_one(ended) == "active"
    current = pipe.propose(NEGATED, source_kind="user-direct")
    assert await pipe.process_one(current) == "active"
    assert pipe.store.get(current).contradiction is False
    assert pipe.store.get(current).valid_from is None
    assert pipe.store.get(ended) in pipe.store.active(limit=None)
    assert pipe.store.verify_ledger() is True


async def test_same_polarity_overlap_is_not_flagged(tmp_path):
    pipe = _pipe(tmp_path)
    older = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=100)
    await pipe.process_one(older)
    newer = pipe.propose(PLAIN + " kilo", source_kind="user-direct", valid_from=0, valid_to=100)
    assert await pipe.process_one(newer) == "active"
    assert pipe.store.get(newer).contradiction is False


async def test_overlap_inside_the_earlier_span_is_flagged(tmp_path):
    pipe = _pipe(tmp_path)
    older = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=100)
    await pipe.process_one(older)
    newer = pipe.propose(NEGATED, source_kind="user-direct", valid_from=99, valid_to=200)
    assert await pipe.process_one(newer) == "active"
    assert pipe.store.get(newer).contradiction is True
    assert pipe.store.get(older).contradiction is False


async def test_inverted_interval_is_rejected_and_not_promoted(tmp_path):
    pipe = _pipe(tmp_path)
    mid = pipe.propose(PLAIN, source_kind="user-direct", valid_from=10, valid_to=10)
    assert await pipe.process_one(mid) == "rejected"
    item = pipe.store.get(mid)
    assert item is not None
    assert item.state == "rejected"
    assert item.contradiction is False
    assert item.verdict == "valid_from must be earlier than valid_to"
    assert pipe.store.negatives() == []
    assert pipe.store.active() == []
    reason = json.loads(
        [row for row in pipe.store.ledger_chain() if row["action"] == "reject"][0]["detail"]
    )
    assert reason == {"reason": "valid_from must be earlier than valid_to"}
    assert pipe.store.verify_ledger() is True


async def test_approval_rejects_an_inverted_interval_and_flags_a_valid_one(tmp_path):
    pipe = _pipe(tmp_path)
    kept = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=10_000_000_000)
    assert await pipe.process_one(kept) == "active"

    inverted = pipe.store.insert_candidate(
        NEGATED,
        trust_tier="T4",
        provenance=Provenance(source_kind="subagent"),
        valid_from=5,
        valid_to=1,
    )
    assert pipe.approve_pending(inverted) == "rejected"
    assert pipe.store.get(inverted).state == "rejected"
    assert pipe.store.get(inverted).contradiction is False

    pending = pipe.propose(NEGATED, source_kind="subagent", valid_from=0, valid_to=10)
    assert await pipe.process_one(pending) == "pending"
    assert pipe.store.get(pending).contradiction is False
    assert pipe.approve_pending(pending) == "active"
    assert pipe.store.get(pending).contradiction is True
    actions = [row["action"] for row in pipe.store.ledger_chain() if row["item_id"] == pending]
    assert actions == ["ingest", "promote", "contradict"]
    assert pipe.store.verify_ledger() is True


async def test_third_party_flag_waits_until_promotion(tmp_path):
    from milyonus.config.schema import MemoryConfig

    pipe = MemoryPipeline(
        MemoryStore(tmp_path / "state.db"),
        config=MemoryConfig(t3_confirmations_required=2),
    )
    older = pipe.propose(PLAIN, source_kind="user-direct")
    assert await pipe.process_one(older) == "active"
    newer = pipe.propose(
        NEGATED, source_kind="third-party", source_uri="http://example.test", valid_from=0
    )
    assert await pipe.process_one(newer) == "pending"
    assert pipe.store.get(newer).contradiction is False
    assert await pipe.process_one(newer) == "active"
    assert pipe.store.get(newer).contradiction is True
    assert pipe.store.verify_ledger() is True


async def test_two_overlapping_facts_are_named_oldest_first(tmp_path):
    pipe = _pipe(tmp_path)
    first = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=50)
    second = pipe.propose(PLAIN, source_kind="user-direct", valid_from=0, valid_to=50)
    await pipe.process_one(first)
    await pipe.process_one(second)
    assert pipe.store.get(second).contradiction is False
    pipe.store._conn.execute("UPDATE memory SET created_at=? WHERE id=?", (10, first))
    pipe.store._conn.execute("UPDATE memory SET created_at=? WHERE id=?", (20, second))
    pipe.store._conn.commit()
    newer = pipe.propose(NEGATED, source_kind="user-direct", valid_from=0, valid_to=50)
    assert await pipe.process_one(newer) == "active"
    others = [
        json.loads(row["detail"])["other"]
        for row in pipe.store.ledger_chain()
        if row["item_id"] == newer and row["action"] == "contradict"
    ]
    assert others == [first, second]
    assert pipe.store.get(first).contradiction is False
    assert pipe.store.get(second).contradiction is False


async def test_consolidation_lists_a_pair_without_writing_the_flag(tmp_path):
    pipe = _pipe(tmp_path)
    first = pipe.store.insert_candidate(PLAIN, trust_tier="T1", provenance=_prov())
    second = pipe.store.insert_candidate(NEGATED, trust_tier="T1", provenance=_prov())
    pipe.store.mark_active(first, verdict="ok", confirmations=1)
    pipe.store.mark_active(second, verdict="ok", confirmations=1)
    report = await consolidate(pipe)
    assert (first, second) in report.contradictions or (second, first) in report.contradictions
    assert pipe.store.get(first).contradiction is False
    assert pipe.store.get(second).contradiction is False
    assert "contradict" not in [row["action"] for row in pipe.store.ledger_chain()]


async def test_memory_tool_passes_bounds_and_does_not_store_a_bad_number(tmp_path):
    pipe = _pipe(tmp_path)
    from milyonus.memory.tool import make_memory_tools

    tools = {tool.name: tool for tool in make_memory_tools(pipe, session_id="s", user_ref="ada")}
    propose = tools["memory_propose"].handler
    kept = await propose({"content": PLAIN, "source_kind": "user-direct", "valid_from": 0})
    assert kept.startswith("added to memory")
    assert "contradiction" not in kept
    before = len(pipe.store.all_items())
    bad = await propose({"content": NEGATED, "source_kind": "user-direct", "valid_to": "later"})
    assert bad.startswith("rejected:")
    assert len(pipe.store.all_items()) == before
    flagged = await propose(
        {
            "content": NEGATED,
            "source_kind": "user-direct",
            "valid_from": 0,
            "valid_to": 10,
        }
    )
    assert "contradiction flagged" in flagged
    assert pipe.store.verify_ledger() is True


def test_memory_why_prints_bounds_and_the_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    store = MemoryStore()
    mid = store.insert_candidate(
        PLAIN, trust_tier="T1", provenance=_prov(), valid_from=1.5, valid_to=9.0
    )
    store.mark_active(mid, verdict="ok", confirmations=1)
    store.close()

    from typer.testing import CliRunner

    from milyonus.cli.app import app

    result = CliRunner().invoke(app, ["memory", "why", mid])
    assert result.exit_code == 0, result.output
    assert "1.5 (recorded)" in result.output
    assert "9.0" in result.output
    assert "contradiction: no" in result.output
