"""Revoke-by-source preview, revoke, and weak reaffirm on the local web API.

Preview must not write. Revoke must hit the previewed cascade and nothing
else. Web reaffirm is weak: T0 is refused, and a call inside the configured
interval returns 429 without a write. A removed check fails these tests.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest
from tests.test_web import OTHER, TOKEN, _client, _exchange, _listening

from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore
from milyonus.memory.vector import VectorIndex

_URI = "http://bad.example/source"
_OTHER = "http://ok.example/source"
_PREFIX = "http://bad.example/source/extra"
_KEYS = {
    "id",
    "content",
    "state",
    "trust_tier",
    "source_kind",
    "source_uri",
    "derived_from",
    "via",
    "depth",
}


def _home(monkeypatch, path: Path, *, hours: int | None = None) -> None:
    monkeypatch.setenv("MILYONUS_HOME", str(path))
    if hours is not None:
        (path / "config.toml").write_text(
            f"[memory]\nreaffirm_min_interval_hours = {hours}\n",
            encoding="utf-8",
        )


def _snapshot(db: Path) -> dict[str, object]:
    """Committed memory, ledger, vectors, and negative rows. Does not write."""
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }

        def rows(sql: str) -> list[tuple[object, ...]] | None:
            return [tuple(row) for row in conn.execute(sql)]

        vectors = None
        if "memory_vector" in names:
            vectors = rows("SELECT id, model, dim, vec, updated_at FROM memory_vector ORDER BY id")
        negatives = None
        if "negative_memory" in names:
            negatives = rows(
                "SELECT id, content, reason, source_uri FROM negative_memory ORDER BY id"
            )
        return {
            "tables": tuple(sorted(names)),
            "memory": rows(
                "SELECT id, content, state, trust_tier, source_uri, derived_from, "
                "reaffirm_count, trust_ceiling, last_reaffirmed_at, trust_score "
                "FROM memory ORDER BY id"
            ),
            "ledger": rows(
                "SELECT seq, item_id, action, prev_hash, entry_hash, detail "
                "FROM memory_ledger ORDER BY seq"
            ),
            "vectors": vectors,
            "negatives": negatives,
        }
    finally:
        conn.close()


def _stamp(store: MemoryStore, item_id: str, created_at: float) -> None:
    store._conn.execute("UPDATE memory SET created_at=? WHERE id=?", (created_at, item_id))
    store._conn.commit()


def _plant_cascade(db: Path) -> dict[str, str]:
    store = MemoryStore(db)
    try:
        root = store.insert_candidate(
            "root-from-bad-source",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri=_URI),
        )
        store.mark_active(root, verdict="ok", confirmations=2)
        _stamp(store, root, 1.0)
        pending = store.insert_candidate(
            "pending-from-bad-source",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri=_URI),
        )
        _stamp(store, pending, 2.0)
        child = store.insert_candidate(
            "derived-child",
            trust_tier="T2",
            provenance=Provenance(source_kind="agent-observed", source_uri=_OTHER),
            derived_from=root,
        )
        store.mark_active(child, verdict="ok", confirmations=1)
        _stamp(store, child, 3.0)
        grand = store.insert_candidate(
            "derived-grandchild",
            trust_tier="T2",
            provenance=Provenance(source_kind="agent-observed"),
            derived_from=child,
        )
        store.mark_active(grand, verdict="ok", confirmations=1)
        _stamp(store, grand, 4.0)
        other = store.insert_candidate(
            "unrelated-active",
            trust_tier="T1",
            provenance=Provenance(source_kind="user-direct", source_uri=_OTHER),
        )
        store.mark_active(other, verdict="ok", confirmations=1)
        _stamp(store, other, 5.0)
        prefix = store.insert_candidate(
            "prefix-must-stay",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri=_PREFIX),
        )
        store.mark_active(prefix, verdict="ok", confirmations=2)
        _stamp(store, prefix, 6.0)
        rejected = store.insert_candidate(
            "rejected-same-source",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri=_URI),
        )
        store.mark_rejected(rejected, reason="no")
        _stamp(store, rejected, 7.0)
        bridge = store.insert_candidate(
            "child-of-rejected",
            trust_tier="T2",
            provenance=Provenance(source_kind="agent-observed", source_uri=_OTHER),
            derived_from=rejected,
        )
        store.mark_active(bridge, verdict="ok", confirmations=1)
        _stamp(store, bridge, 8.0)
        erased = store.insert_candidate(
            "erased-derived-secret",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri=_URI),
            derived_from=root,
        )
        store.mark_active(erased, verdict="ok", confirmations=2)
        _stamp(store, erased, 9.0)
        store.erase(erased)
        store.add_negative("do-not-touch-negative", reason="held", source_uri=_URI)
    finally:
        store.close()
    index = VectorIndex(db)
    try:
        index.upsert(root, [1.0, 0.0], model="test-embed")
    finally:
        index.close()
    return {
        "root": root,
        "pending": pending,
        "child": child,
        "grand": grand,
        "other": other,
        "prefix": prefix,
        "rejected": rejected,
        "bridge": bridge,
        "erased": erased,
    }


def _states(db: Path) -> dict[str, str]:
    store = MemoryStore(db)
    try:
        return {item.id: item.state for item in store.all_items()}
    finally:
        store.close()


def test_preview_writes_nothing_and_lists_the_cascade(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    ids = _plant_cascade(db)
    with _listening(db) as (_server, _host, port), _client(port) as client:
        before = _snapshot(db)
        preview = client.post("/v1/memory/revoke/preview", json={"source_uri": f"  {_URI}  "})
        padded = client.post("/v1/memory/revoke/preview", json={"source_uri": f"  {_URI}  "})
        missed = client.post("/v1/memory/revoke/preview", json={"source_uri": "http://bad.example"})
        only_prefix = client.post("/v1/memory/revoke/preview", json={"source_uri": _PREFIX})
        empty = client.post(
            "/v1/memory/revoke/preview", json={"source_uri": "http://missing.example"}
        )
        after = _snapshot(db)
    assert preview.status_code == 200, preview.text
    assert padded.status_code == 200
    body = preview.json()
    assert set(body) == {"items"}
    assert padded.json() == body
    items = body["items"]
    assert [row["id"] for row in items] == [ids["root"], ids["pending"], ids["child"], ids["grand"]]
    by_id = {row["id"]: row for row in items}
    assert set(by_id[ids["root"]]) == _KEYS
    assert by_id[ids["root"]]["via"] == "source"
    assert by_id[ids["root"]]["depth"] == 0
    assert by_id[ids["root"]]["content"] == "root-from-bad-source"
    assert by_id[ids["root"]]["source_uri"] == _URI
    assert by_id[ids["pending"]]["state"] == "pending"
    assert by_id[ids["pending"]]["via"] == "source"
    assert by_id[ids["child"]]["via"] == "derived"
    assert by_id[ids["child"]]["depth"] == 1
    assert by_id[ids["child"]]["derived_from"] == ids["root"]
    assert by_id[ids["grand"]]["via"] == "derived"
    assert by_id[ids["grand"]]["depth"] == 2
    assert ids["other"] not in by_id
    assert ids["prefix"] not in by_id
    assert ids["rejected"] not in by_id
    assert ids["bridge"] not in by_id
    assert ids["erased"] not in by_id
    assert "erased-derived-secret" not in preview.text
    assert missed.json()["items"] == []
    assert [row["id"] for row in only_prefix.json()["items"]] == [ids["prefix"]]
    assert empty.json() == {"items": []}
    assert after == before
    assert before["vectors"] is not None
    assert before["negatives"] is not None


def test_revoke_matches_the_preview_and_rereads(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    ids = _plant_cascade(db)
    with _listening(db) as (_server, _host, port), _client(port) as client:
        preview = client.post("/v1/memory/revoke/preview", json={"source_uri": _URI})
        revoked = client.post("/v1/memory/revoke", json={"source_uri": _URI})
        again = client.post("/v1/memory/revoke", json={"source_uri": _URI})
    assert preview.status_code == 200
    assert revoked.status_code == 200, revoked.text
    expected = [row["id"] for row in preview.json()["items"]]
    assert revoked.json() == {"revoked": expected}
    assert expected == [ids["root"], ids["pending"], ids["child"], ids["grand"]]
    assert again.status_code == 200
    assert again.json() == {"revoked": []}
    states = _states(db)
    for item_id in expected:
        assert states[item_id] == "revoked"
    assert states[ids["other"]] == "active"
    assert states[ids["prefix"]] == "active"
    assert states[ids["rejected"]] == "rejected"
    assert states[ids["bridge"]] == "active"
    assert states[ids["erased"]] == "erased"
    store = MemoryStore(db)
    try:
        assert store.verify_ledger() is True
        actions = [row["action"] for row in store.ledger_chain()]
        assert actions.count("revoke") == 4
        assert store.get(ids["erased"]).content == ""  # type: ignore[union-attr]
    finally:
        store.close()

    # A row that leaves the cascade after preview is not revoked by a cached id.
    fresh = tmp_path / "reread.db"
    store = MemoryStore(fresh)
    try:
        root = store.insert_candidate(
            "reread-root",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri=_URI),
        )
        store.mark_active(root, verdict="ok", confirmations=2)
        child = store.insert_candidate(
            "reread-child",
            trust_tier="T2",
            provenance=Provenance(source_kind="agent-observed"),
            derived_from=root,
        )
        store.mark_active(child, verdict="ok", confirmations=1)
    finally:
        store.close()
    with _listening(fresh) as (_server, _host, port), _client(port) as client:
        listed = client.post("/v1/memory/revoke/preview", json={"source_uri": _URI})
    assert [row["id"] for row in listed.json()["items"]] == [root, child]
    store = MemoryStore(fresh)
    try:
        store.mark_rejected(child, reason="left the cascade")
    finally:
        store.close()
    with _listening(fresh) as (_server, _host, port), _client(port) as client:
        revoked = client.post("/v1/memory/revoke", json={"source_uri": _URI})
        smuggled = client.post(
            "/v1/memory/revoke",
            json={"source_uri": _URI, "ids": [child]},
        )
    assert revoked.json() == {"revoked": [root]}
    assert smuggled.status_code == 400
    assert smuggled.json()["error"] == "unknown_field"
    states = _states(fresh)
    assert states[root] == "revoked"
    assert states[child] == "rejected"


def test_revoke_and_reaffirm_require_a_bearer_and_write_nothing(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    ids = _plant_cascade(db)
    secret = "root-from-bad-source"
    with _listening(db) as (_server, _host, port):
        before = _snapshot(db)
        with _client(port, token=None) as anon:
            missing_preview = anon.post("/v1/memory/revoke/preview", json={"source_uri": _URI})
            missing_revoke = anon.post("/v1/memory/revoke", json={"source_uri": _URI})
            missing_reaffirm = anon.post(f"/v1/memory/{ids['root']}/reaffirm", json={})
        with _client(port, token=OTHER) as wrong:
            denied = wrong.post("/v1/memory/revoke", json={"source_uri": _URI})
        status, _headers, body = _exchange(
            port,
            method="POST",
            path=f"/v1/memory/revoke?token={TOKEN}",
            token=None,
            content_type="application/json",
            body=json.dumps({"source_uri": _URI}).encode(),
        )
        plain, _, plain_body = _exchange(
            port,
            method="POST",
            path="/v1/memory/revoke",
            content_type="text/plain",
            body=json.dumps({"source_uri": _URI}).encode(),
        )
        after = _snapshot(db)
    for response in (missing_preview, missing_revoke, missing_reaffirm, denied):
        assert response.status_code == 401, response.text
        assert response.json()["error"] == "unauthorized"
        assert secret not in response.text
        assert TOKEN not in response.text
        assert OTHER not in response.text
    assert status == 401
    assert TOKEN.encode() not in body
    assert secret.encode() not in body
    assert plain == 415
    assert secret.encode() not in plain_body
    assert after == before
    assert _states(db)[ids["root"]] == "active"


def test_bad_revoke_bodies_do_not_write(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    ids = _plant_cascade(db)
    with _listening(db) as (_server, _host, port), _client(port) as client:
        before = _snapshot(db)
        cases = [
            client.post("/v1/memory/revoke/preview", json={}),
            client.post("/v1/memory/revoke", json={"source_uri": "   "}),
            client.post("/v1/memory/revoke", json={"source_uri": ""}),
            client.post("/v1/memory/revoke", json={"source_uri": 12}),
            client.post("/v1/memory/revoke", json={"source_uri": True}),
            client.post("/v1/memory/revoke/preview", json={"source_uri": _URI, "dry_run": True}),
            client.post("/v1/memory/revoke", json={"source": _URI}),
            client.post(
                "/v1/memory/revoke", content=b"[]", headers={"content-type": "application/json"}
            ),
            client.get("/v1/memory/revoke"),
            client.post(
                "/v1/memory/revoke/preview",
                json={"source_uri": _URI},
                params={"source_uri": _OTHER},
            ),
        ]
        after = _snapshot(db)
    assert cases[0].status_code == 400
    assert cases[0].json()["error"] == "invalid_field"
    for response in cases[1:7]:
        assert response.status_code == 400, response.text
        assert "root-from-bad-source" not in response.text
    assert cases[7].status_code == 400
    assert cases[7].json()["error"] == "invalid_json"
    assert cases[8].status_code == 405
    assert cases[9].status_code == 400
    assert cases[9].json()["error"] == "unknown_field"
    assert after == before
    assert _states(db)[ids["root"]] == "active"
    # Exact match: a different string, including a prefix, revokes nothing.
    with _listening(db) as (_server, _host, port), _client(port) as client:
        upper = client.post("/v1/memory/revoke", json={"source_uri": _URI.upper()})
        prefix = client.post("/v1/memory/revoke", json={"source_uri": "http://bad.example"})
    assert upper.json() == {"revoked": []}
    assert prefix.json() == {"revoked": []}
    assert _states(db)[ids["root"]] == "active"
    assert _states(db)[ids["prefix"]] == "active"


def test_reaffirm_refuses_t0_and_does_not_write(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    secret = "operator-secret-claim-9f3a"
    store = MemoryStore(db)
    try:
        staged = store.stage_t0(secret, signature="sig", key_fingerprint="fp")
        active = store.stage_t0(secret + "-active", signature="sig", key_fingerprint="fp")
        store.activate_t0(active, signature="sig2")
    finally:
        store.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        before = _snapshot(db)
        staged_response = client.post(f"/v1/memory/{staged}/reaffirm", json={})
        active_response = client.post(f"/v1/memory/{active}/reaffirm", json={})
        strong = client.post(f"/v1/memory/{active}/reaffirm", json={"signal": "strong"})
        after = _snapshot(db)
    for response in (staged_response, active_response):
        assert response.status_code == 403, response.text
        assert response.json() == {
            "error": "t0_cli_only",
            "message": "t0 reaffirm stays on the cli",
        }
        assert secret not in response.text
    assert strong.status_code == 400
    assert strong.json()["error"] == "unknown_field"
    assert secret not in strong.text
    assert after == before
    store = MemoryStore(db)
    try:
        assert store.get(staged).state == "t0_staged"  # type: ignore[union-attr]
        assert store.get(active).state == "active"  # type: ignore[union-attr]
        assert store.get(active).trust_tier == "T0"  # type: ignore[union-attr]
        assert store.get(active).reaffirm_count == 0  # type: ignore[union-attr]
        assert "reaffirm" not in [row["action"] for row in store.ledger_chain()]
    finally:
        store.close()


def test_reaffirm_rate_limit_uses_config_and_does_not_write(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path, hours=1)
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    try:
        mid = store.insert_candidate(
            "needs-a-human",
            trust_tier="T1",
            provenance=Provenance(source_kind="user-direct"),
        )
        store.mark_active(mid, verdict="ok", confirmations=1)
        promoted = store.get(mid)
        assert promoted is not None
        assert promoted.reaffirm_count == 0
        assert promoted.last_reaffirmed_at is not None
    finally:
        store.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        first = client.post(f"/v1/memory/{mid}/reaffirm", json={})
        store = MemoryStore(db)
        try:
            written = _snapshot(db)
            row = store.get(mid)
            assert row is not None
            detail = store._conn.execute(
                "SELECT detail FROM memory_ledger WHERE item_id=? AND action='reaffirm'",
                (mid,),
            ).fetchone()
        finally:
            store.close()
        second = client.post(f"/v1/memory/{mid}/reaffirm", json={})
        after_limit = _snapshot(db)
    assert first.status_code == 200, first.text
    assert set(first.json()) == {"id", "trust_ceiling", "trust", "reaffirm_count"}
    assert first.json()["id"] == mid
    assert first.json()["trust_ceiling"] == 1.0
    assert first.json()["trust"] == pytest.approx(1.0, abs=1e-6)
    assert first.json()["reaffirm_count"] == 1
    assert "needs-a-human" not in first.text
    assert row is not None
    assert row.reaffirm_count == 1
    assert detail is not None
    assert json.loads(detail["detail"])["signal"] == "weak"
    assert second.status_code == 429, second.text
    limited = second.json()
    assert set(limited) == {"error", "message", "retry_after_seconds"}
    assert limited["error"] == "rate_limited"
    assert limited["message"] == "reaffirmed too recently"
    retry = limited["retry_after_seconds"]
    assert isinstance(retry, (int, float)) and not isinstance(retry, bool)
    assert 3600 - 30 < retry <= 3600
    assert "needs-a-human" not in second.text
    assert after_limit == written

    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
            (time.time() - 1800, mid),
        )
        conn.commit()
    finally:
        conn.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        still = client.post(f"/v1/memory/{mid}/reaffirm", json={})
    assert still.status_code == 429
    store = MemoryStore(db)
    try:
        assert store.get(mid).reaffirm_count == 1  # type: ignore[union-attr]
        assert [row["action"] for row in store.ledger_chain()].count("reaffirm") == 1
    finally:
        store.close()

    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
            (time.time() - 7200, mid),
        )
        conn.commit()
    finally:
        conn.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        later = client.post(f"/v1/memory/{mid}/reaffirm", json={})
    assert later.status_code == 200, later.text
    assert later.json()["reaffirm_count"] == 2
    assert later.json()["trust_ceiling"] == 1.0


def test_web_reaffirm_is_weak_and_rejects_a_strong_field(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path, hours=0)
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    try:
        mid = store.insert_candidate(
            "repeat-me",
            trust_tier="T1",
            provenance=Provenance(source_kind="user-direct"),
        )
        store.mark_active(mid, verdict="ok", confirmations=1)
    finally:
        store.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        before = _snapshot(db)
        rejected = client.post(
            f"/v1/memory/{mid}/reaffirm",
            json={"signal": "strong", "signature": "not-a-key"},
        )
        assert _snapshot(db) == before
        responses = [client.post(f"/v1/memory/{mid}/reaffirm", json={}) for _ in range(4)]
        missing = client.post("/v1/memory/mem_0123456789ab/reaffirm", json={})
        pending = store_pending(db)
        pending_response = client.post(f"/v1/memory/{pending}/reaffirm", json={})
        pending_after = MemoryStore(db)
        try:
            pending_row = pending_after.get(pending)
        finally:
            pending_after.close()
    assert rejected.status_code == 400
    assert rejected.json()["error"] == "unknown_field"
    assert [response.status_code for response in responses] == [200, 200, 200, 200]
    assert responses[-1].json()["reaffirm_count"] == 4
    assert responses[-1].json()["trust_ceiling"] == pytest.approx(0.9)
    assert responses[-1].json()["trust"] == pytest.approx(0.9, abs=1e-6)
    assert missing.status_code == 404
    assert missing.json() == {"error": "not_found", "message": "no such memory"}
    assert pending_response.status_code == 409
    assert pending_response.json() == {
        "error": "not_active",
        "message": "memory is not active",
    }
    assert pending_row is not None
    assert pending_row.state == "pending"
    assert pending_row.reaffirm_count == 0


def store_pending(db: Path) -> str:
    store = MemoryStore(db)
    try:
        return store.insert_candidate(
            "still-quarantine",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party"),
        )
    finally:
        store.close()


def test_reaffirm_refuses_rejected_and_erased_rows(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    try:
        rejected = store.insert_candidate(
            "nope",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party"),
        )
        store.mark_rejected(rejected, reason="no")
        erased = store.insert_candidate(
            "gone-body",
            trust_tier="T1",
            provenance=Provenance(source_kind="user-direct"),
        )
        store.mark_active(erased, verdict="ok", confirmations=1)
        store.erase(erased)
    finally:
        store.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        before = _snapshot(db)
        rejected_response = client.post(f"/v1/memory/{rejected}/reaffirm", json={})
        erased_response = client.post(f"/v1/memory/{erased}/reaffirm", json={})
        after = _snapshot(db)
    assert rejected_response.status_code == 409
    assert erased_response.status_code == 409
    assert "gone-body" not in erased_response.text
    assert "nope" not in rejected_response.text
    assert after == before


def test_revoke_stays_on_the_process_home(tmp_path, monkeypatch):
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    _home(monkeypatch, home_a)
    ids = _plant_cascade(home_a / "state.db")
    other = _plant_cascade(home_b / "state.db")
    with _listening(home_a / "state.db") as (_server, _host, port):
        monkeypatch.setenv("MILYONUS_HOME", str(home_b))
        with _client(port) as client:
            revoked = client.post("/v1/memory/revoke", json={"source_uri": _URI})
    assert ids["root"] in revoked.json()["revoked"]
    assert _states(home_a / "state.db")[ids["root"]] == "revoked"
    assert _states(home_b / "state.db")[other["root"]] == "active"
