"""Memory inspector: list one state, trust at request time, and why.

A removed bearer check, a removed state filter, or a serializer that adds
signature, fingerprint, derived_from, or an erased body fails these tests.
Revoke and reaffirm stay unregistered.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest
from tests.test_web import OTHER, TOKEN, _client, _exchange, _listening

from milyonus.config.schema import MemoryConfig
from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore
from milyonus.memory.trust import half_life_seconds

_ITEM_KEYS = {
    "id",
    "content",
    "trust_tier",
    "state",
    "evidence_hash",
    "created_at",
    "verified_at",
    "verdict",
    "confirmations",
    "expires_at",
    "trust_score",
    "trust",
    "trust_ceiling",
    "last_reaffirmed_at",
    "reaffirm_count",
    "sensitivity",
    "valid_from",
    "valid_to",
    "contradiction",
    "provenance",
}
_PROVENANCE_KEYS = {"source_kind", "source_uri", "session_id", "turn_id", "actor"}
_LEDGER_KEYS = {"seq", "action", "prev_hash", "entry_hash", "detail", "created_at"}
_FORBIDDEN = ("signature", "key_fingerprint", "derived_from", "review_at", "superseded_by")


def _home(monkeypatch, path: Path) -> None:
    monkeypatch.setenv("MILYONUS_HOME", str(path))


def _plant(db: Path, content: str, *, tier: str = "T1", kind: str = "user-direct") -> str:
    store = MemoryStore(db)
    try:
        return store.insert_candidate(
            content,
            trust_tier=tier,  # type: ignore[arg-type]
            provenance=Provenance(source_kind=kind),  # type: ignore[arg-type]
        )
    finally:
        store.close()


def _ledger_len(db: Path) -> int:
    store = MemoryStore(db)
    try:
        return len(store.ledger_chain())
    finally:
        store.close()


def test_memory_ui_refuses_aliases_and_unsafe_ids():
    script = Path(__file__).resolve().parent / "memory_ui_check.mjs"
    result = subprocess.run(
        ["node", str(script)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_list_and_why_require_bearer_and_do_not_return_the_row(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    secret = "quarantine-secret-body-9f3a"
    _plant(db, secret, tier="T3", kind="third-party")
    with _listening(db) as (_server, _host, port):
        with _client(port, token=None) as anon:
            missing = anon.get("/v1/memory", params={"state": "pending"})
            missing_why = anon.get("/v1/memory/mem_0123456789ab/why")
        with _client(port, token=OTHER) as wrong:
            denied = wrong.get("/v1/memory", params={"state": "pending"})
        status, _headers, body = _exchange(
            port,
            path=f"/v1/memory?state=pending&token={TOKEN}",
            token=None,
        )
    for response in (missing, missing_why, denied):
        assert response.status_code == 401
        assert secret not in response.text
        assert TOKEN not in response.text
    assert status == 401
    assert secret.encode() not in body
    assert TOKEN.encode() not in body


def test_list_is_one_state_and_does_not_write(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    pending_secret = "pending-only-secret-aa11"
    active_secret = "active-only-secret-bb22"
    store = MemoryStore(db)
    pending_id = store.insert_candidate(
        pending_secret,
        trust_tier="T3",
        provenance=Provenance(
            source_kind="third-party",
            source_uri="https://example.test/pending",
            actor="stranger",
        ),
    )
    active_id = store.insert_candidate(
        active_secret,
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="local"),
        derived_from=pending_id,
    )
    store.mark_active(active_id, verdict="ok", confirmations=1, review_at=424242.5)
    store.close()
    before = _ledger_len(db)
    with _listening(db) as (_server, _host, port), _client(port) as client:
        active = client.get("/v1/memory", params={"state": "active"})
        pending = client.get("/v1/memory", params={"state": "pending"})
        alias = client.get("/v1/memory", params={"state": "quarantine"})
        both = client.get("/v1/memory", params=[("state", "active"), ("state", "pending")])
        searched = client.get("/v1/memory", params={"state": "active", "q": pending_secret})
        why = client.get(f"/v1/memory/{active_id}/why")
    assert active.status_code == 200
    assert pending_secret not in active.text
    assert pending_id not in active.text
    body = active.json()
    assert body["state"] == "active"
    assert body["page"] == 1
    assert body["page_size"] == 200
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [active_id]
    item = body["items"][0]
    assert set(item) == _ITEM_KEYS
    assert set(item["provenance"]) == _PROVENANCE_KEYS
    assert item["content"] == active_secret
    assert item["state"] == "active"
    assert 0.0 <= item["trust"] <= 1.0
    for word in _FORBIDDEN:
        assert word not in active.text
    assert "424242.5" not in active.text
    assert pending.status_code == 200
    assert active_secret not in pending.text
    assert pending.json()["items"][0]["id"] == pending_id
    assert pending.json()["items"][0]["content"] == pending_secret
    assert pending.json()["items"][0]["state"] == "pending"
    assert alias.status_code == 400
    assert alias.json()["error"] == "invalid_field"
    assert pending_secret not in alias.text
    assert both.status_code == 400
    assert pending_secret not in both.text
    assert searched.status_code == 400
    assert searched.json()["error"] == "unknown_field"
    assert pending_secret not in searched.text
    assert why.status_code == 200
    assert pending_secret not in why.text
    assert _ledger_len(db) == before
    again = MemoryStore(db)
    try:
        assert again.get(active_id).state == "active"  # type: ignore[union-attr]
        assert again.get(pending_id).state == "pending"  # type: ignore[union-attr]
        assert again.get(active_id).reaffirm_count == 0  # type: ignore[union-attr]
    finally:
        again.close()


def test_pages_follow_created_at_and_stop_at_200(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    store = MemoryStore(db)
    ids = [
        store.insert_candidate(
            f"row-{index}",
            trust_tier="T4",
            provenance=Provenance(source_kind="unknown"),
        )
        for index in range(201)
    ]
    store.close()
    conn = sqlite3.connect(db)
    try:
        for index, mid in enumerate(ids):
            conn.execute("UPDATE memory SET created_at=? WHERE id=?", (float(index), mid))
        conn.commit()
    finally:
        conn.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        first = client.get("/v1/memory", params={"state": "pending", "page": "1"})
        second = client.get("/v1/memory", params={"state": "pending", "page": "2"})
        third = client.get("/v1/memory", params={"state": "pending", "page": "3"})
        missing = client.get("/v1/memory", params={"state": "pending", "page": "0"})
        text = client.get("/v1/memory", params={"state": "pending", "page": "1.5"})
    assert first.status_code == 200
    page = first.json()
    assert page["total"] == 201
    assert page["page_size"] == 200
    assert len(page["items"]) == 200
    assert page["items"][0]["id"] == ids[-1]
    assert page["items"][-1]["id"] == ids[1]
    assert second.status_code == 200
    assert [item["id"] for item in second.json()["items"]] == [ids[0]]
    assert third.status_code == 200
    assert third.json()["items"] == []
    assert third.json()["total"] == 201
    assert missing.status_code == 400
    assert text.status_code == 400
    assert "row-0" not in missing.text
    assert "row-200" not in text.text


def test_trust_is_current_and_the_list_does_not_demote(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    frozen = 1_700_000_000.0
    config = MemoryConfig()
    half_life = half_life_seconds("T3", config, "sensitive")
    assert half_life is not None
    store = MemoryStore(db)
    sensitive = store.insert_candidate(
        "password reset stays active",
        trust_tier="T3",
        provenance=Provenance(source_kind="third-party", actor="local"),
    )
    store.mark_active(sensitive, verdict="ok", confirmations=1)
    plain = store.insert_candidate(
        "likes dark mode",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="local"),
    )
    store.mark_active(plain, verdict="ok", confirmations=1)
    staged = store.stage_t0(
        "operator rule",
        signature="sig-do-not-leak-9f3a",
        key_fingerprint="fp-do-not-leak-9f3a",
    )
    store.close()
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
            (frozen - half_life, sensitive),
        )
        conn.execute(
            "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
            (frozen - (10 * 365 * 86400), staged),
        )
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setattr("milyonus.web.app.time.time", lambda: frozen)
    with _listening(db) as (_server, _host, port), _client(port) as client:
        listed = client.get("/v1/memory", params={"state": "active"})
        staged_list = client.get("/v1/memory", params={"state": "t0_staged"})
    assert listed.status_code == 200
    by_id = {item["id"]: item for item in listed.json()["items"]}
    assert by_id[sensitive]["trust"] == pytest.approx(0.5)
    assert by_id[sensitive]["sensitivity"] == "sensitive"
    assert by_id[sensitive]["state"] == "active"
    assert by_id[plain]["trust"] == pytest.approx(1.0)
    assert "sig-do-not-leak-9f3a" not in listed.text
    assert staged_list.status_code == 200
    staged_item = staged_list.json()["items"][0]
    assert staged_item["id"] == staged
    assert staged_item["trust"] == 1.0
    assert staged_item["trust_tier"] == "T0"
    assert "sig-do-not-leak-9f3a" not in staged_list.text
    assert "fp-do-not-leak-9f3a" not in staged_list.text
    kept = MemoryStore(db)
    try:
        assert kept.get(sensitive).state == "active"  # type: ignore[union-attr]
    finally:
        kept.close()


def test_erased_body_is_absent_from_the_list_and_the_ledger(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    secret = "erased-body-must-not-return-cc33"
    store = MemoryStore(db)
    mid = store.insert_candidate(
        secret,
        trust_tier="T2",
        provenance=Provenance(
            source_kind="agent-observed",
            source_uri="file:///tmp/note",
            session_id="s_0123456789ab",
            turn_id=3,
            actor="local",
        ),
        valid_from=10.0,
        valid_to=20.0,
    )
    store.mark_active(mid, verdict="kept", confirmations=1)
    evidence = store.get(mid).evidence_hash  # type: ignore[union-attr]
    store.erase(mid)
    store.close()
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE memory SET contradiction=1 WHERE id=?", (mid,))
        conn.commit()
    finally:
        conn.close()
    with _listening(db) as (_server, _host, port), _client(port) as client:
        listed = client.get("/v1/memory", params={"state": "erased"})
        active = client.get("/v1/memory", params={"state": "active"})
        why = client.get(f"/v1/memory/{mid}/why")
        missing = client.get("/v1/memory/mem_0123456789ab/why")
        extra = client.get(f"/v1/memory/{mid}/why", params={"verbose": "1"})
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["content"] == ""
    assert item["evidence_hash"] == evidence
    assert item["contradiction"] is True
    assert item["valid_from"] == 10.0
    assert item["valid_to"] == 20.0
    assert secret not in listed.text
    assert active.status_code == 200
    assert active.json()["items"] == []
    assert secret not in active.text
    assert why.status_code == 200
    document = why.json()
    assert set(document) == {"item", "ledger_intact", "ledger"}
    assert document["ledger_intact"] is True
    assert document["item"]["content"] == ""
    assert document["item"]["provenance"]["source_kind"] == "agent-observed"
    assert document["item"]["provenance"]["actor"] is None
    assert secret not in why.text
    actions = []
    for row in document["ledger"]:
        assert set(row) == _LEDGER_KEYS
        assert isinstance(row["detail"], dict)
        actions.append(row["action"])
        assert secret not in str(row["detail"])
    assert actions[0] == "ingest"
    assert "erase" in actions
    assert missing.status_code == 404
    assert missing.json() == {"error": "not_found", "message": "no such memory"}
    assert secret not in missing.text
    assert extra.status_code == 400
    assert extra.json()["error"] == "unknown_field"
    assert secret not in extra.text


def test_home_does_not_change_for_memory(tmp_path, monkeypatch):
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    _home(monkeypatch, home_a)
    visible = "visible-in-home-a"
    hidden = "hidden-in-home-b-dd44"
    _plant(home_a / "state.db", visible)
    store = MemoryStore(home_a / "state.db")
    try:
        mid = store.insert_candidate(
            "promoted-in-a",
            trust_tier="T1",
            provenance=Provenance(source_kind="user-direct"),
        )
        # The planted pending row is not this one. Promote a second row.
        store.mark_active(mid, verdict="ok", confirmations=1)
    finally:
        store.close()
    _plant(home_b / "state.db", hidden, tier="T1", kind="user-direct")
    with _listening(home_a / "state.db") as (_server, _host, port):
        monkeypatch.setenv("MILYONUS_HOME", str(home_b))
        with _client(port) as client:
            listed = client.get("/v1/memory", params={"state": "active"})
            switched = client.get(
                "/v1/memory",
                params={"state": "active", "home": str(home_b / "state.db")},
            )
    assert listed.status_code == 200
    assert visible not in listed.text
    assert "promoted-in-a" in listed.text
    assert hidden not in listed.text
    assert switched.status_code == 400
    assert hidden not in switched.text
    assert not any("hidden-in-home-b" in path.name for path in home_a.rglob("*"))


def test_revoke_and_reaffirm_are_not_served(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    db = tmp_path / "state.db"
    secret = "still-pending-after-revoke-post"
    mid = _plant(db, secret)
    before = _ledger_len(db)
    with _listening(db) as (_server, _host, port), _client(port) as client:
        revoke = client.post("/v1/memory/revoke", json={"source_uri": "https://example.test"})
        preview = client.post("/v1/memory/revoke/preview", json={"source_uri": "x"})
        reaffirm = client.post(f"/v1/memory/{mid}/reaffirm", json={})
        posted_why = client.post(f"/v1/memory/{mid}/why", json={})
        listed = client.get("/v1/memory", params={"state": "pending"})
    for response in (revoke, preview, reaffirm):
        assert response.status_code == 404, response.text
        assert secret not in response.text
        assert "revoked" not in response.text
    assert posted_why.status_code == 405
    assert secret not in posted_why.text
    assert listed.status_code == 200
    assert listed.json()["items"][0]["state"] == "pending"
    assert listed.json()["items"][0]["content"] == secret
    assert _ledger_len(db) == before
