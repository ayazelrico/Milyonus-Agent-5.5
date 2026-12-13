"""Web-layer tables in ``state.db``.

Turns, the event log, approval rows, and the frozen system prompt live here.
Nothing in this module alters ``sessions``, ``messages``, or ``memory``.
The connection is opened on the serving thread and is not shared.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from milyonus.config.paths import create_private_db, restrict_db_file, state_db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS web_turns (
    id                    TEXT PRIMARY KEY,
    session_id            TEXT NOT NULL,
    state                 TEXT NOT NULL,
    stop_reason           TEXT,
    user_turn             INTEGER NOT NULL,
    assistant_message_id  TEXT,
    created_at            REAL NOT NULL,
    ended_at              REAL
);
CREATE INDEX IF NOT EXISTS idx_web_turns_session ON web_turns(session_id, state);

CREATE TABLE IF NOT EXISTS web_turn_events (
    session_id    TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    turn_id       TEXT NOT NULL,
    type          TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    created_at    REAL NOT NULL,
    PRIMARY KEY (session_id, seq)
);

CREATE TABLE IF NOT EXISTS web_approvals (
    id            TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    call_id       TEXT NOT NULL,
    tool          TEXT NOT NULL,
    args_json     TEXT NOT NULL,
    risk          TEXT NOT NULL,
    reason        TEXT NOT NULL,
    irreversible  INTEGER NOT NULL,
    state         TEXT NOT NULL,
    decision      TEXT,
    decided_by    TEXT,
    created_at    REAL NOT NULL,
    expires_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS web_session_prompt (
    session_id  TEXT PRIMARY KEY,
    prompt      TEXT NOT NULL,
    created_at  REAL NOT NULL
);
"""


def settle_pending_approvals(path: Path | None) -> None:
    """Deny every still-pending approval. Called before the socket listens.

    A restarted process has no waiter, so an old id cannot authorize a call.
    """
    store = WebStore(path)
    try:
        store.deny_pending_restart()
    finally:
        store.close()


class WebStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_db()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        create_private_db(self.path)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        restrict_db_file(self.path)

    def close(self) -> None:
        restrict_db_file(self.path)
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def deny_pending_restart(self) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE web_approvals SET state='decided', decision='deny', "
                "decided_by='restart' WHERE state='pending'"
            )

    def get_prompt(self, session_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT prompt FROM web_session_prompt WHERE session_id=?",
            (session_id,),
        ).fetchone()
        return None if row is None else str(row["prompt"])

    def save_prompt(self, session_id: str, prompt: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO web_session_prompt(session_id, prompt, created_at) "
                "VALUES(?,?,?)",
                (session_id, prompt, time.time()),
            )

    def insert_turn(self, turn_id: str, session_id: str, user_turn: int) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO web_turns(id, session_id, state, user_turn, created_at) "
                "VALUES(?,?, 'running', ?, ?)",
                (turn_id, session_id, user_turn, time.time()),
            )

    def get_turn(self, turn_id: str) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM web_turns WHERE id=?", (turn_id,)).fetchone()

    def turn_state(self, turn_id: str) -> str | None:
        row = self._conn.execute("SELECT state FROM web_turns WHERE id=?", (turn_id,)).fetchone()
        return None if row is None else str(row["state"])

    def set_state(self, turn_id: str, state: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE web_turns SET state=? WHERE id=?", (state, turn_id))

    def finish_turn(self, turn_id: str, stop_reason: str, message_id: str | None) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE web_turns SET state='done', stop_reason=?, "
                "assistant_message_id=?, ended_at=? WHERE id=?",
                (stop_reason, message_id, time.time(), turn_id),
            )

    def running_turn_id(self, session_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT id FROM web_turns WHERE session_id=? AND state IN ('running', 'cancelling') "
            "ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return None if row is None else str(row["id"])

    def append_event(
        self,
        session_id: str,
        turn_id: str,
        event_type: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        """Insert the next session event and return the object sent as ``data``.

        The caller publishes the event only after this returns, so the row is
        committed before any socket write.
        """
        with self._tx() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS seq FROM web_turn_events WHERE session_id=?",
                (session_id,),
            ).fetchone()
            seq = int(row["seq"])
            payload: dict[str, Any] = {"turn_id": turn_id, "seq": seq}
            for key, value in fields.items():
                if key not in payload:
                    payload[key] = value
            conn.execute(
                "INSERT INTO web_turn_events(session_id, seq, turn_id, type, payload_json, "
                "created_at) VALUES(?,?,?,?,?,?)",
                (
                    session_id,
                    seq,
                    turn_id,
                    event_type,
                    json.dumps(payload, ensure_ascii=False),
                    time.time(),
                ),
            )
        return payload

    def events_after(self, session_id: str, seq: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT seq, type, payload_json FROM web_turn_events "
            "WHERE session_id=? AND seq>? ORDER BY seq ASC",
            (session_id, seq),
        ).fetchall()

    def insert_approval(
        self,
        approval_id: str,
        *,
        session_id: str,
        turn_id: str,
        call_id: str,
        tool: str,
        args_json: str,
        risk: str,
        reason: str,
        irreversible: bool,
        created_at: float,
        expires_at: float,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO web_approvals(id, session_id, turn_id, call_id, tool, args_json, "
                "risk, reason, irreversible, state, created_at, expires_at) "
                "VALUES(?,?,?,?,?,?,?,?,?, 'pending', ?, ?)",
                (
                    approval_id,
                    session_id,
                    turn_id,
                    call_id,
                    tool,
                    args_json,
                    risk,
                    reason,
                    1 if irreversible else 0,
                    created_at,
                    expires_at,
                ),
            )

    def get_approval(self, approval_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM web_approvals WHERE id=?", (approval_id,)
        ).fetchone()

    def pending_for_turn(self, turn_id: str) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM web_approvals WHERE turn_id=? AND state='pending' ORDER BY created_at",
            (turn_id,),
        ).fetchall()

    def decide_approval(self, approval_id: str, decision: str, by: str) -> bool:
        """Move ``pending`` to ``decided`` once. Return whether this call won."""
        with self._tx() as conn:
            cursor = conn.execute(
                "UPDATE web_approvals SET state='decided', decision=?, decided_by=? "
                "WHERE id=? AND state='pending'",
                (decision, by, approval_id),
            )
            return cursor.rowcount == 1
