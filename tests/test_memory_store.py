"""Memory store: no-direct-write, ledger integrity, and cascade revocation."""

import os
import stat

from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore


def _store(tmp_path):
    return MemoryStore(tmp_path / "state.db")


def _prov(kind="user-direct", uri=None):
    return Provenance(source_kind=kind, source_uri=uri, session_id="s1", turn_id=0)


def test_candidate_enters_pending_not_active(tmp_path):
    s = _store(tmp_path)
    mid = s.insert_candidate("x", trust_tier="T1", provenance=_prov())
    item = s.get(mid)
    assert item.state == "pending"  # never active on insert
    assert s.active() == []


def test_promote_via_mark_active(tmp_path):
    s = _store(tmp_path)
    mid = s.insert_candidate("x", trust_tier="T1", provenance=_prov())
    s.mark_active(mid, verdict="ok", confirmations=1)
    assert s.get(mid).state == "active"
    assert len(s.active()) == 1


def test_ledger_records_ingest_and_promote(tmp_path):
    s = _store(tmp_path)
    mid = s.insert_candidate("x", trust_tier="T1", provenance=_prov())
    s.mark_active(mid, verdict="ok", confirmations=1)
    actions = [e["action"] for e in s.ledger_entries()]
    assert "ingest" in actions and "promote" in actions
    assert s.verify_ledger() is True


def test_ledger_detects_tampering(tmp_path):
    s = _store(tmp_path)
    mid = s.insert_candidate("x", trust_tier="T1", provenance=_prov())
    s.mark_active(mid, verdict="ok", confirmations=1)
    # Tamper: flip content of a ledger entry directly.
    s._conn.execute("UPDATE memory_ledger SET detail='{\"evil\":1}' WHERE seq=1")
    s._conn.commit()
    assert s.verify_ledger() is False


def test_cascade_revocation(tmp_path):
    s = _store(tmp_path)
    root = s.insert_candidate(
        "kaynaktan olgu", trust_tier="T3", provenance=_prov("third-party", "http://bad")
    )
    s.mark_active(root, verdict="ok", confirmations=2)
    child = s.insert_candidate(
        "türev olgu",
        trust_tier="T3",
        provenance=_prov("agent-observed"),
        derived_from=root,
    )
    s.mark_active(child, verdict="ok", confirmations=1)
    revoked = s.revoke_by_source("http://bad")
    assert set(revoked) == {root, child}  # child cascaded
    assert s.get(root).state == "revoked"
    assert s.get(child).state == "revoked"


def test_negative_memory(tmp_path):
    s = _store(tmp_path)
    s.add_negative("kötü fikir", reason="user rejected", source_uri=None)
    assert len(s.negatives()) == 1


def test_state_db_is_owner_only_under_a_wide_umask(tmp_path):
    old = os.umask(0)
    try:
        s = _store(tmp_path)
        mode = stat.S_IMODE(s.path.stat().st_mode)
        s.close()
    finally:
        os.umask(old)
    assert mode == 0o600


def test_pending_row_expires(tmp_path):
    s = _store(tmp_path)
    mid = s.insert_candidate("x", trust_tier="T3", provenance=_prov("third-party"))
    s.set_expiry(mid, expires_at=1000.0)
    assert s.expire_due(now=1000.0) == [mid]
    assert s.get(mid).state == "expired"
    assert s.verify_ledger() is True
    s.close()


def test_verify_ledger_rejects_non_json_detail(tmp_path):
    s = _store(tmp_path)
    s.insert_candidate("x", trust_tier="T1", provenance=_prov())
    s._conn.execute("UPDATE memory_ledger SET detail=? WHERE seq=1", ("not-json",))
    s._conn.commit()
    assert s.verify_ledger() is False
    s.close()


def test_expiry(tmp_path):
    s = _store(tmp_path)
    mid = s.insert_candidate("x", trust_tier="T3", provenance=_prov("third-party"))
    s.mark_active(mid, verdict="ok", confirmations=2)
    s.set_expiry(mid, expires_at=1000.0)
    expired = s.expire_due(now=2000.0)
    assert mid in expired
    assert s.get(mid).state == "expired"


def _snap(store: MemoryStore):
    items = [(m.id, m.state, m.content) for m in store.all_items()]
    ledger = [(row["seq"], row["action"], row["entry_hash"]) for row in store.ledger_chain()]
    negatives = [(row["id"], row["content"]) for row in store.negatives()]
    return items, ledger, negatives


def test_preview_revoke_matches_cascade_and_does_not_write(tmp_path):
    """The dry-run lists the same ids revoke would hit, and then leaves them."""
    s = _store(tmp_path)
    root = s.insert_candidate(
        "root", trust_tier="T3", provenance=_prov("third-party", "http://bad")
    )
    s.mark_active(root, verdict="ok", confirmations=2)
    child = s.insert_candidate(
        "child", trust_tier="T3", provenance=_prov("agent-observed"), derived_from=root
    )
    s.mark_active(child, verdict="ok", confirmations=1)
    grand = s.insert_candidate("grand", trust_tier="T2", provenance=_prov(), derived_from=child)
    s.mark_active(grand, verdict="ok", confirmations=1)
    other = s.insert_candidate(
        "other", trust_tier="T1", provenance=_prov("user-direct", "http://ok")
    )
    s.mark_active(other, verdict="ok", confirmations=1)
    rejected = s.insert_candidate(
        "nope", trust_tier="T3", provenance=_prov("third-party", "http://bad")
    )
    s.mark_rejected(rejected, reason="no")
    # Cascade does not travel through a rejected row.
    bridge = s.insert_candidate(
        "bridge",
        trust_tier="T2",
        provenance=_prov("agent-observed", "http://else"),
        derived_from=rejected,
    )
    s.mark_active(bridge, verdict="ok", confirmations=1)
    # Erased child of the root: revocation must not walk into a tombstone.
    erased = s.insert_candidate(
        "gone",
        trust_tier="T3",
        provenance=_prov("third-party", "http://bad"),
        derived_from=root,
    )
    s.mark_active(erased, verdict="ok", confirmations=2)
    s.erase(erased)
    pending = s.insert_candidate(
        "queued", trust_tier="T3", provenance=_prov("third-party", "http://bad")
    )

    before = _snap(s)
    preview = s.preview_revoke("http://bad")
    assert _snap(s) == before
    assert s.preview_revoke("http://bad") == preview
    by_id = {row["id"]: row for row in preview}
    assert set(by_id) == {root, pending, child, grand}
    assert by_id[root]["via"] == "source" and by_id[root]["depth"] == 0
    assert by_id[pending]["via"] == "source" and by_id[pending]["state"] == "pending"
    assert by_id[child]["via"] == "derived" and by_id[child]["depth"] == 1
    assert by_id[child]["derived_from"] == root
    assert by_id[grand]["via"] == "derived" and by_id[grand]["depth"] == 2
    assert bridge not in by_id
    assert erased not in by_id
    assert other not in by_id
    assert s.verify_ledger() is True

    revoked = s.revoke_by_source("http://bad")
    assert revoked == [row["id"] for row in preview]
    assert s.get(other).state == "active"
    assert s.get(bridge).state == "active"
    assert s.get(rejected).state == "rejected"
    assert s.get(erased).state == "erased"
    assert s.get(erased).content == ""
    assert s.verify_ledger() is True


def test_preview_revoke_stops_on_a_cycle(tmp_path):
    s = _store(tmp_path)
    first = s.insert_candidate(
        "a", trust_tier="T3", provenance=_prov("third-party", "http://cycle")
    )
    s.mark_active(first, verdict="ok", confirmations=2)
    second = s.insert_candidate("b", trust_tier="T2", provenance=_prov(), derived_from=first)
    s.mark_active(second, verdict="ok", confirmations=1)
    s._conn.execute("UPDATE memory SET derived_from=? WHERE id=?", (second, first))
    s._conn.commit()
    before = _snap(s)
    preview = s.preview_revoke("http://cycle")
    assert {row["id"] for row in preview} == {first, second}
    assert len(preview) == 2
    assert _snap(s) == before
    assert set(s.revoke_by_source("http://cycle")) == {first, second}
