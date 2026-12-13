"""`milyonus memory export` — sessions, memory, provenance, and the ledger (ADR-012)."""

from __future__ import annotations

import json
import stat

from milyonus.core.store import SessionStore
from milyonus.memory.export import EXPORT_FORMAT, export_document, export_json
from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore

_SECRET = "sk-sentinel-export-9f3c2a7b"
_PRIVATE = "sentinel-private-key-export-9f3c2a7b"


def test_export_empty_home(tmp_path):
    memory = MemoryStore(tmp_path / "state.db")
    sessions = SessionStore(tmp_path / "state.db")
    try:
        doc = export_document(memory, sessions, exported_at=0)
    finally:
        memory.close()
        sessions.close()
    assert doc == {
        "format": EXPORT_FORMAT,
        "exported_at": 0,
        "sessions": [],
        "memory": [],
        "negative_memory": [],
        "ledger": [],
    }


def test_export_round_trip_session_memory_negative_ledger(tmp_path):
    """A home with a session, an active item, a negative row, and ledger entries
    comes back out of the JSON with the same provenance."""
    path = tmp_path / "state.db"
    memory = MemoryStore(path)
    sessions = SessionStore(path)
    try:
        parent = sessions.create_session("cli", user_ref="ada", title="parent")
        sid = sessions.create_session("cli", user_ref="ada", title="tema", parent_id=parent)
        sessions.append_message(sid, turn=0, role="user", content="koyu tema lütfen")
        payload = {"name": "memory_search", "query": "tema"}
        sessions.append_message(
            sid, turn=1, role="assistant", content="tamam", tool_payload=payload
        )
        body = "kullanıcı karanlık tema sever"
        active_id = memory.insert_candidate(
            body,
            trust_tier="T1",
            provenance=Provenance(
                source_kind="user-direct",
                source_uri="dm:ada",
                session_id=sid,
                turn_id=0,
                actor="ada",
            ),
        )
        memory.mark_active(active_id, verdict="ok", confirmations=1)
        pending_id = memory.insert_candidate(
            "henüz doğrulanmadı",
            trust_tier="T3",
            provenance=Provenance(source_kind="third-party", source_uri="http://example.test"),
        )
        neg_id = memory.add_negative(
            "kötü fikir", reason="user rejected", source_uri="http://bad.example"
        )
        stored = memory.get(active_id)
        assert stored is not None

        doc = export_document(memory, sessions, exported_at=1_700_000_000.0)
        parsed = json.loads(export_json(doc))

        assert parsed["format"] == EXPORT_FORMAT
        assert parsed["exported_at"] == 1_700_000_000.0
        assert set(parsed) == {
            "format",
            "exported_at",
            "sessions",
            "memory",
            "negative_memory",
            "ledger",
        }

        by_session = {row["id"]: row for row in parsed["sessions"]}
        assert set(by_session) == {parent, sid}
        assert [row["created_at"] for row in parsed["sessions"]] == sorted(
            row["created_at"] for row in parsed["sessions"]
        )
        child = by_session[sid]
        assert set(child) == {
            "id",
            "channel",
            "user_ref",
            "title",
            "created_at",
            "updated_at",
            "parent_id",
            "messages",
        }
        assert child["channel"] == "cli"
        assert child["user_ref"] == "ada"
        assert child["title"] == "tema"
        assert child["parent_id"] == parent
        assert child["messages"][0]["content"] == "koyu tema lütfen"
        assert child["messages"][0]["role"] == "user"
        assert child["messages"][0]["turn"] == 0
        assert child["messages"][0]["tool_json"] is None
        assert child["messages"][1]["tool_json"] == json.dumps(payload)
        history = sessions.history(sid)
        assert [message["id"] for message in child["messages"]] == [row["id"] for row in history]
        assert by_session[parent]["messages"] == []

        by_memory = {row["id"]: row for row in parsed["memory"]}
        assert set(by_memory) == {active_id, pending_id}
        active = by_memory[active_id]
        assert set(active) == {
            "id",
            "content",
            "trust_tier",
            "state",
            "evidence_hash",
            "created_at",
            "verified_at",
            "verdict",
            "confirmations",
            "valid_from",
            "valid_to",
            "contradiction",
            "provenance",
        }
        assert active["valid_from"] is None
        assert active["valid_to"] is None
        assert active["contradiction"] is False
        assert active["content"] == body
        assert active["state"] == "active"
        assert active["trust_tier"] == "T1"
        assert active["evidence_hash"] == stored.evidence_hash
        assert active["verdict"] == "ok"
        assert active["confirmations"] == 1
        assert active["verified_at"] == stored.verified_at
        assert active["provenance"] == {
            "source_kind": "user-direct",
            "source_uri": "dm:ada",
            "session_id": sid,
            "turn_id": 0,
            "actor": "ada",
        }
        pending = by_memory[pending_id]
        assert pending["state"] == "pending"
        assert pending["content"] == "henüz doğrulanmadı"
        assert pending["verdict"] is None
        assert pending["verified_at"] is None
        assert pending["provenance"]["source_kind"] == "third-party"
        assert pending["provenance"]["source_uri"] == "http://example.test"

        assert len(parsed["negative_memory"]) == 1
        negative = parsed["negative_memory"][0]
        stored_negative = memory.all_negatives()[0]
        assert negative == {
            "id": neg_id,
            "content": "kötü fikir",
            "reason": "user rejected",
            "source_uri": "http://bad.example",
            "created_at": stored_negative["created_at"],
        }

        seqs = [entry["seq"] for entry in parsed["ledger"]]
        assert seqs == list(range(1, len(seqs) + 1))
        assert [entry["action"] for entry in parsed["ledger"]] == ["ingest", "promote", "ingest"]
        assert parsed["ledger"][0]["prev_hash"] == "0" * 64
        assert parsed["ledger"][0]["item_id"] == active_id
        chain = memory.ledger_chain()
        assert [entry["entry_hash"] for entry in parsed["ledger"]] == [
            row["entry_hash"] for row in chain
        ]
        assert [entry["prev_hash"] for entry in parsed["ledger"]] == [
            row["prev_hash"] for row in chain
        ]
        # The ledger commits to the text via evidence_hash; it does not copy the body.
        assert body not in json.dumps(parsed["ledger"], ensure_ascii=False)
        assert memory.verify_ledger() is True
    finally:
        memory.close()
        sessions.close()


def test_export_is_not_capped_like_the_display_helpers(tmp_path):
    """`list_sessions` stops at 50, `by_state` at 200, `ledger_entries` at 100
    newest-first. Export returns every row, ledger oldest-first."""
    path = tmp_path / "state.db"
    memory = MemoryStore(path)
    sessions = SessionStore(path)
    try:
        for i in range(51):
            sessions.create_session("cli", user_ref=f"u{i}")
        provenance = Provenance(source_kind="user-direct", actor="ada")
        for i in range(201):
            memory.insert_candidate(f"fact {i}", trust_tier="T1", provenance=provenance)
        doc = export_document(memory, sessions, exported_at=0)
        assert len(sessions.list_sessions()) == 50
        assert len(memory.by_state("pending")) == 200
        assert len(memory.ledger_entries()) == 100
        assert memory.ledger_entries()[0]["seq"] == 201
        assert len(doc["sessions"]) == 51
        assert {row["user_ref"] for row in doc["sessions"]} == {f"u{i}" for i in range(51)}
        assert len(doc["memory"]) == 201
        assert {item["content"] for item in doc["memory"]} == {f"fact {i}" for i in range(201)}
        assert len(doc["ledger"]) == 201
        assert [entry["seq"] for entry in doc["ledger"]] == list(range(1, 202))
        assert doc["ledger"][0]["action"] == "ingest"
        assert {entry["item_id"] for entry in doc["ledger"]} == {
            item["id"] for item in doc["memory"]
        }
    finally:
        memory.close()
        sessions.close()


def test_export_survives_a_corrupt_ledger_detail(tmp_path):
    path = tmp_path / "state.db"
    memory = MemoryStore(path)
    sessions = SessionStore(path)
    try:
        memory.insert_candidate(
            "x",
            trust_tier="T1",
            provenance=Provenance(source_kind="user-direct"),
        )
        memory._conn.execute("UPDATE memory_ledger SET detail=? WHERE seq=1", ("not-json",))
        memory._conn.commit()
        doc = export_document(memory, sessions, exported_at=0)
        assert doc["ledger"][0]["detail"] == {}
        assert memory.verify_ledger() is False
    finally:
        memory.close()
        sessions.close()


def test_cli_diff_rejects_a_bad_window(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    from typer.testing import CliRunner

    from milyonus.cli.app import app

    result = CliRunner().invoke(app, ["memory", "diff", "--since", "nope"])
    assert result.exit_code == 1
    assert "24h" in result.output


def test_cli_export_stdout_and_out_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={_SECRET}\n", encoding="utf-8")
    (tmp_path / "operator.key").write_text(
        f"-----BEGIN PRIVATE KEY-----\n{_PRIVATE}\n", encoding="utf-8"
    )
    memory = MemoryStore()
    sessions = SessionStore()
    sid = sessions.create_session("cli", user_ref="local", title=None)
    sessions.append_message(sid, turn=0, role="user", content="merhaba dünya")
    mid = memory.insert_candidate(
        "x",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="local", session_id=sid),
    )
    memory.mark_active(mid, verdict="ok", confirmations=1)
    memory.add_negative("nope", reason="rejected", source_uri=None)
    memory.close()
    sessions.close()

    from typer.testing import CliRunner

    from milyonus.cli.app import app

    runner = CliRunner()
    result = runner.invoke(app, ["memory", "export"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["format"] == EXPORT_FORMAT
    assert doc["sessions"][0]["id"] == sid
    assert doc["sessions"][0]["messages"][0]["content"] == "merhaba dünya"
    assert any(item["id"] == mid and item["state"] == "active" for item in doc["memory"])
    assert doc["negative_memory"][0]["content"] == "nope"
    assert doc["negative_memory"][0]["source_uri"] is None
    assert [entry["action"] for entry in doc["ledger"]] == ["ingest", "promote"]
    assert _SECRET not in result.stdout
    assert _PRIVATE not in result.stdout
    assert "BEGIN PRIVATE KEY" not in result.stdout

    out = tmp_path / "nested" / "copy.json"
    written = runner.invoke(app, ["memory", "export", "--out", str(out)])
    assert written.exit_code == 0, written.output
    assert out.is_file()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    saved_text = out.read_text(encoding="utf-8")
    saved = json.loads(saved_text)
    assert _SECRET not in saved_text
    assert _PRIVATE not in saved_text
    saved.pop("exported_at")
    doc.pop("exported_at")
    assert saved == doc
    assert saved_text.lstrip().startswith("{")
    assert "wrote" not in saved_text
