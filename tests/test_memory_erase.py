"""Erasure tombstones (ADR-012). The ledger stays verifiable.

``test_erase_tombstone_keeps_ledger_hashes_verifiable`` is the guarantee.
It fails if erase deletes or rewrites a ledger row, if ``verify_ledger`` stops
checking every stored ``entry_hash``, or if the body survives in the memory
row, the vector table, or negative memory.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from milyonus.core.store import SessionStore
from milyonus.memory.export import export_document
from milyonus.memory.model import Provenance
from milyonus.memory.render import build_snapshot
from milyonus.memory.store import EraseError, MemoryStore
from milyonus.memory.vector import VectorIndex

_BODY = "secret-fact-the-user-lives-in-ankara-9f3c"
_URI = "https://personal.example/ada-profile"
_ACTOR = "ada-lovelace"
_SESSION = "s_session_ada"
_REASON = "user-rejected-because-private-reason-9f3c"
_VERDICT = "verifier-said-ok-9f3c"
_SIBLING = "sibling-fact-that-must-stay-9f3c"
_OTHER_NEG = "unrelated-negative-that-must-stay-9f3c"


def _chain(store: MemoryStore) -> list[dict]:
    return [
        {
            "seq": row["seq"],
            "prev_hash": row["prev_hash"],
            "entry_hash": row["entry_hash"],
            "action": row["action"],
            "item_id": row["item_id"],
            "detail": row["detail"],
            "created_at": row["created_at"],
        }
        for row in store.ledger_chain()
    ]


def _flip(digest: str) -> str:
    first = "0" if digest[0] != "0" else "1"
    return first + digest[1:]


def _plant(store: MemoryStore) -> tuple[str, str, str, str]:
    mid = store.insert_candidate(
        _BODY,
        trust_tier="T1",
        provenance=Provenance(
            source_kind="user-direct",
            source_uri=_URI,
            session_id=_SESSION,
            turn_id=3,
            actor=_ACTOR,
        ),
    )
    store.mark_active(mid, verdict=_VERDICT, confirmations=1)
    store._conn.execute("UPDATE memory SET signature=? WHERE id=?", ("sig-9f3c", mid))
    store._conn.commit()
    sibling = store.insert_candidate(
        _SIBLING,
        trust_tier="T1",
        provenance=Provenance(
            source_kind="user-direct",
            source_uri="https://keep.example/sibling",
            session_id="s_keep",
            turn_id=1,
            actor="keep-actor",
        ),
    )
    store.mark_active(sibling, verdict="keep", confirmations=1)
    neg_a = store.add_negative(_BODY, reason=_REASON, source_uri=_URI)
    neg_b = store.add_negative(_BODY, reason=_REASON, source_uri=_URI)
    store.add_negative(_OTHER_NEG, reason="keep-me", source_uri="https://keep.example/neg")
    return mid, sibling, neg_a, neg_b


def test_erase_tombstone_keeps_ledger_hashes_verifiable(tmp_path):
    """Prior entry hashes stay byte-identical, and flipping any of them fails.

    Removing the guarantee (rewriting or deleting ledger rows, dropping the
    body into the new detail, leaving the vector or the negative plaintext,
    or making ``verify_ledger`` ignore a stored hash) fails this test.
    """
    path = tmp_path / "state.db"
    store = MemoryStore(path)
    index = VectorIndex(path)
    mid, sibling, neg_a, neg_b = _plant(store)
    evidence = store.get(mid).evidence_hash
    created_at = store.get(mid).created_at
    verified_at = store.get(mid).verified_at
    index.upsert(mid, [1.0, 0.0, 0.0], model="hashing-test")
    index.upsert(sibling, [0.0, 1.0, 0.0], model="hashing-test")
    before = _chain(store)
    promote = next(row for row in before if row["action"] == "promote" and row["item_id"] == mid)
    assert _VERDICT in promote["detail"]

    erased = store.erase(mid)

    assert erased.id == mid
    assert erased.state == "erased"
    assert erased.content == ""
    assert erased.verdict is None
    assert erased.evidence_hash == evidence
    assert erased.trust_tier == "T1"
    assert erased.provenance.source_kind == "user-direct"
    assert erased.provenance.source_uri is None
    assert erased.provenance.actor is None
    assert erased.provenance.session_id is None
    assert erased.provenance.turn_id == 3
    assert erased.created_at == created_at
    assert erased.verified_at == verified_at
    row = store._conn.execute(
        "SELECT content, state, signature, verdict, source_uri, actor, session_id, "
        "evidence_hash FROM memory WHERE id=?",
        (mid,),
    ).fetchone()
    assert row["content"] == ""
    assert row["state"] == "erased"
    assert row["signature"] is None
    assert row["verdict"] is None
    assert row["source_uri"] is None
    assert row["actor"] is None
    assert row["session_id"] is None
    assert row["evidence_hash"] == evidence

    assert [item.id for item in store.by_state("erased")] == [mid]
    assert mid not in {item.id for item in store.active()}
    assert store.find_similar_active(_BODY, "user-direct") is None
    sibling_item = store.get(sibling)
    assert sibling_item is not None
    assert sibling_item.state == "active"
    assert sibling_item.content == _SIBLING

    assert index.has(mid, model="hashing-test") is False
    assert index.has(sibling, model="hashing-test") is True
    vector_left = store._conn.execute(
        "SELECT COUNT(*) AS c FROM memory_vector WHERE id=?", (mid,)
    ).fetchone()
    assert vector_left["c"] == 0

    content_hash = hashlib.sha256(_BODY.encode("utf-8")).hexdigest()
    for nid in (neg_a, neg_b):
        neg = store._conn.execute("SELECT * FROM negative_memory WHERE id=?", (nid,)).fetchone()
        assert neg["content"] == ""
        assert neg["reason"] == ""
        assert neg["source_uri"] is None
    other = store._conn.execute(
        "SELECT * FROM negative_memory WHERE content=?", (_OTHER_NEG,)
    ).fetchone()
    assert other is not None
    assert other["reason"] == "keep-me"
    assert other["source_uri"] == "https://keep.example/neg"

    after = _chain(store)
    assert after[: len(before)] == before
    assert [row["action"] for row in after[len(before) :]] == [
        "erase",
        "erase_negative",
        "erase_negative",
    ]
    erase_row = after[len(before)]
    assert erase_row["item_id"] == mid
    assert json.loads(erase_row["detail"]) == {"eh": evidence}
    assert _BODY not in erase_row["detail"]
    assert _URI not in erase_row["detail"]
    assert _VERDICT not in erase_row["detail"]
    neg_rows = after[len(before) + 1 :]
    assert [row["item_id"] for row in neg_rows] == [neg_a, neg_b]
    for neg_row in neg_rows:
        assert json.loads(neg_row["detail"]) == {"eh": content_hash}
        assert _BODY not in neg_row["detail"]
        assert _REASON not in neg_row["detail"]
    # Historical promote detail is still the verifier string. Rewriting it
    # would change ``before`` and is not erasure.
    assert after[before.index(promote)]["detail"] == promote["detail"]
    assert store.verify_ledger() is True

    joined = "\n".join((row["detail"] or "") for row in after)
    assert _BODY not in joined
    for text_row in store._conn.execute("SELECT content, verdict, source_uri, actor FROM memory"):
        for value in text_row:
            assert _BODY not in (value or "")
    for text_row in store._conn.execute("SELECT content, reason, source_uri FROM negative_memory"):
        blob = " ".join(value or "" for value in text_row)
        assert _BODY not in blob
        assert _REASON not in blob

    snapshot = build_snapshot(store)
    assert _BODY not in snapshot.user_profile
    assert _BODY not in snapshot.agent_notes
    assert _SIBLING in snapshot.user_profile

    store.close()
    index.close()
    reopened = MemoryStore(path)
    try:
        assert reopened.verify_ledger() is True
        assert reopened.get(mid).content == ""
        assert _chain(reopened) == after
        sessions = SessionStore(path)
        try:
            doc = export_document(reopened, sessions, exported_at=0)
        finally:
            sessions.close()
        exported = next(item for item in doc["memory"] if item["id"] == mid)
        assert exported["state"] == "erased"
        assert exported["content"] == ""
        assert exported["evidence_hash"] == evidence
        assert exported["verdict"] is None
        assert exported["provenance"]["source_uri"] is None
        assert exported["provenance"]["actor"] is None
        assert exported["provenance"]["session_id"] is None
        assert exported["provenance"]["source_kind"] == "user-direct"
        actions = [entry["action"] for entry in doc["ledger"]]
        assert actions[-3:] == ["erase", "erase_negative", "erase_negative"]
        assert doc["ledger"][len(before)]["detail"] == {"eh": evidence}

        stored = _chain(reopened)
        for row in stored:
            original = row["entry_hash"]
            reopened._conn.execute(
                "UPDATE memory_ledger SET entry_hash=? WHERE seq=?",
                (_flip(original), row["seq"]),
            )
            reopened._conn.commit()
            assert reopened.verify_ledger() is False
            reopened._conn.execute(
                "UPDATE memory_ledger SET entry_hash=? WHERE seq=?",
                (original, row["seq"]),
            )
            reopened._conn.commit()
        assert reopened.verify_ledger() is True
    finally:
        reopened.close()


def test_erase_without_vector_table_or_negative(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    mid = store.insert_candidate(
        "plain fact",
        trust_tier="T2",
        provenance=Provenance(source_kind="agent-observed"),
    )
    before = [row["entry_hash"] for row in store.ledger_chain()]
    erased = store.erase(mid)
    assert erased.state == "erased"
    assert erased.content == ""
    assert store.verify_ledger() is True
    after = _chain(store)
    assert [row["entry_hash"] for row in after[:-1]] == before
    assert after[-1]["action"] == "erase"
    assert json.loads(after[-1]["detail"]) == {"eh": erased.evidence_hash}
    store.close()


def test_second_erase_does_not_append_or_sweep_blank_negatives(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    mid = store.insert_candidate(
        _BODY,
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor=_ACTOR),
    )
    store.erase(mid)
    blank = store.add_negative("", reason="do-not-touch", source_uri="https://keep.example/blank")
    frozen = _chain(store)
    again = store.erase(mid)
    assert again.state == "erased"
    assert _chain(store) == frozen
    kept = store._conn.execute("SELECT * FROM negative_memory WHERE id=?", (blank,)).fetchone()
    assert kept["reason"] == "do-not-touch"
    assert kept["source_uri"] == "https://keep.example/blank"
    assert store.verify_ledger() is True
    store.close()


def test_erase_unknown_id_leaves_the_chain(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    mid = store.insert_candidate(
        "stays",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct"),
    )
    before = _chain(store)
    with pytest.raises(EraseError):
        store.erase("mem_missing")
    assert _chain(store) == before
    assert store.get(mid).content == "stays"
    assert store.verify_ledger() is True
    store.close()


def test_revoke_leaves_tombstone(tmp_path):
    store = MemoryStore(tmp_path / "state.db")
    mid, sibling, _neg_a, _neg_b = _plant(store)
    # Plant shares one body across two negatives; the sibling uses a different
    # source. Point a third active row at the erased item's original URI.
    same_source = store.insert_candidate(
        "still from that source",
        trust_tier="T3",
        provenance=Provenance(source_kind="third-party", source_uri=_URI),
    )
    store.mark_active(same_source, verdict="ok", confirmations=2)
    store.erase(mid)
    revoked = store.revoke_by_source(_URI)
    assert mid not in revoked
    assert same_source in revoked
    assert store.get(mid).state == "erased"
    assert store.get(mid).content == ""
    assert store.get(sibling).state == "active"
    assert store.verify_ledger() is True
    actions = [row["action"] for row in store.ledger_chain() if row["item_id"] == mid]
    assert actions == ["ingest", "promote", "erase"]
    store.close()


def test_cli_erase_hides_body_and_audit_verify_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    store = MemoryStore()
    mid = store.insert_candidate(
        _BODY,
        trust_tier="T1",
        provenance=Provenance(
            source_kind="user-direct",
            source_uri=_URI,
            session_id=_SESSION,
            actor=_ACTOR,
        ),
    )
    store.mark_active(mid, verdict=_VERDICT, confirmations=1)
    store.add_negative(_BODY, reason=_REASON, source_uri=_URI)
    store.close()

    from typer.testing import CliRunner

    from milyonus.cli.app import app

    runner = CliRunner()
    erased = runner.invoke(app, ["memory", "erase", mid])
    assert erased.exit_code == 0, erased.output
    assert mid in erased.output
    assert "tombstone" in erased.output
    assert _BODY not in erased.output
    assert _URI not in erased.output
    assert _REASON not in erased.output
    assert _ACTOR not in erased.output

    verified = runner.invoke(app, ["audit", "verify"])
    assert verified.exit_code == 0, verified.output
    assert "intact" in verified.output
    assert _BODY not in verified.output

    missing = runner.invoke(app, ["memory", "erase", "mem_missing"])
    assert missing.exit_code == 1
    assert _BODY not in missing.output

    again = runner.invoke(app, ["memory", "erase", mid])
    assert again.exit_code == 0, again.output
    assert "already a tombstone" in again.output
    assert _BODY not in again.output

    reopened = MemoryStore()
    try:
        assert reopened.verify_ledger() is True
        item = reopened.get(mid)
        assert item.state == "erased"
        assert item.content == ""
        assert [row["action"] for row in reopened.ledger_chain()].count("erase") == 1
    finally:
        reopened.close()
