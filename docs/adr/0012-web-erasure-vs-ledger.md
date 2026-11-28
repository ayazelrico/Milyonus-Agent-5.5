# ADR-012: Erasure tombstones versus the hash-chained ledger

**Status:** Accepted (2026-11-28)

Decides PLAN-WEB §10. Days 3 and 4 of `ROADMAP-30D.md` implement export and
erasure. This record does not change runtime behavior.

## Context

Two obligations meet in the same file. Memory is personal data. The audit
ledger is append-only and tamper-evident.

`MemoryStore._ledger_append` (`memory/store.py`) writes the next row as
`sha256(prev_hash + canonical JSON {action, item_id, detail, ts})`.
`verify_ledger` replays that sequence from the genesis hash (`"0" * 64`). It
does not read `memory.content`. Blanking a memory body leaves the chain
verifiable. Deleting or editing a ledger row does not.

Current ledger details do not store the memory body:

| Action | Detail |
|---|---|
| `ingest` | `tier`, `eh` (evidence hash), `sensitivity` |
| `promote` | `verdict`, `confirmations` |
| `reaffirm` | `signal`, `ceiling`, `count`, `interval_s` |
| `demote`, `reject` | `reason` |
| `revoke` | `source` |
| `expire` | `{}` |
| `t0_stage` | `fingerprint`, `eh` |
| `t0_activate` | `{}` |

`evidence_hash` is `sha256` of the content plus provenance (`source_kind`,
`source_uri`, `session_id`, `turn_id`, `actor`). It is a commitment. It is
stored on the memory row and, for `ingest` and `t0_stage`, inside the ledger
as `eh`. It does not reveal the text. Knowing the text, a later auditor can
still check the commitment.

`verdict` and `reason` are short verifier strings. `revoke` stores the source
URI. Those fields can be personal, and historical rows cannot be rewritten
without breaking `verify_ledger`. The chain is allowed to keep that residual.
New details must not start copying the memory body in to "be complete".

Plaintext also lives outside the ledger, so a tombstone of `memory.content`
alone would not erase the person:

- `negative_memory.content` (and `reason`, `source_uri`). `add_negative` does
  not append a ledger row. Rephrase detection (`memory/negative.py`) is lexical
  Jaccard over that plaintext.
- `memory_vector.vec`, written by `VectorIndex` from the same text. The default
  embedder is feature hashing (`memory/embed.py`); a vector can leak token
  presence. `VectorIndex.delete` already removes one id.
- `messages.content`, `messages.tool_json`, and the FTS5 table `messages_fts`
  in the same `state.db` (`core/store.py`).

`memory.content` is `TEXT NOT NULL`. `MemoryState` (`memory/model.py`) is
`pending | active | rejected | revoked | expired | superseded | t0_staged`.
There is no `erased` state and no erase method. Reads that matter for context
already filter `state='active'` (`active`, `active_by_actor`, and therefore
`build_snapshot` and semantic recall).

There is no export command. `milyonus memory` can list, search, and show
`why`; it cannot dump sessions, memory, and provenance together.

## Decision

Erasure tombstones content and keeps the hash chain. The ledger stays
append-only. Export is a JSON document of one tenant home (ADR-011), taken
before erasure when the person wants a copy.

### Tombstone

Erasing one memory item:

1. Set `state='erased'` and `content=''`. The column is `NOT NULL`, so the
   empty string is the nulling. Clear `verdict` and `signature`.
2. Keep `id` and `evidence_hash`. Ledger rows point at `item_id`; the
   commitment stays checkable against a copy the person still holds.
3. Clear personal provenance free text on the row: `source_uri`, `actor`,
   `session_id`. Keep `source_kind`, `trust_tier`, and timestamps. Those
   cleared columns are not inputs to `verify_ledger`.
4. Append one ledger action `erase` with detail `{"eh": "<evidence_hash>"}`.
   Do not include the body, the verdict, or the source URI.
5. `VectorIndex.delete` the id.
6. For `negative_memory` rows that stored this text, blank `content`,
   `reason`, and `source_uri`, or delete the row. Append `erase_negative`
   with the negative id and a hash of the old content, not the content.
   Negative memory is not in the historical chain, so deleting the row is safe.
7. Do not update or delete any existing `memory_ledger` row.

`verify_ledger()` returns true after this. A test that flips any stored
`entry_hash` still returns false. Active recall, the L1 snapshot, and
`UserModel` skip `state='erased'` because they already require `active`.

`MemoryState` gains `"erased"`. `by_state("erased")` is how an inspector lists
tombstones. `revoke_by_source` only walks `active` and `pending`, so it leaves
tombstones alone.

Account erasure (`DELETE /v1/account` in PLAN-WEB §6, when that API exists) is
the same operation over every memory row in the tenant home, plus blanking
`messages.content` and `tool_json` and removing those strings from
`messages_fts`. It is irreversible: the body is gone and there is no restore
path. The ledger remains, so `verify_ledger` still passes. Removing the tenant
directory instead would destroy the chain; that is not this operation. ADR-011's
directory boundary makes "everything for this tenant" a directory walk, not a
`tenant_id` filter.

### What the chain is allowed to keep

Historical `verdict`, `reason`, and `source` strings already inside `detail`
stay. Rewriting them breaks the chain. Implementers treat that residual as
known and keep every new detail free of memory bodies. `eh` may stay; it is
the commitment the chain was built to hold.

### Export

`milyonus memory export` writes one JSON document for the current home (stdout
or `--out`). Shape:

```json
{
  "format": "milyonus.memory.export.v1",
  "exported_at": 0,
  "sessions": [
    {
      "id": "s_…",
      "channel": "cli",
      "user_ref": "local",
      "title": null,
      "created_at": 0,
      "updated_at": 0,
      "parent_id": null,
      "messages": [
        {
          "id": "m_…",
          "turn": 0,
          "role": "user",
          "content": "",
          "tool_json": null,
          "created_at": 0
        }
      ]
    }
  ],
  "memory": [
    {
      "id": "mem_…",
      "content": "",
      "trust_tier": "T1",
      "state": "active",
      "evidence_hash": "",
      "created_at": 0,
      "verified_at": null,
      "verdict": null,
      "confirmations": 0,
      "provenance": {
        "source_kind": "user-direct",
        "source_uri": null,
        "session_id": null,
        "turn_id": null,
        "actor": null
      }
    }
  ],
  "negative_memory": [],
  "ledger": [
    {
      "seq": 1,
      "prev_hash": "",
      "entry_hash": "",
      "action": "ingest",
      "item_id": "mem_…",
      "detail": {},
      "created_at": 0
    }
  ]
}
```

`format` is `milyonus.memory.export.v1`. Sessions come from `SessionStore`,
memory and provenance from `MemoryStore` (every state, including `erased`,
whose `content` is empty), negative rows from `negative_memory`, and every
`memory_ledger` row ordered by `seq` ascending. `ledger_entries` is capped and
newest-first; export does not use that helper as-is.
The document contains no `.env` values, API keys, or `operator` private
material. `operator.pub` is a public key and is not required in the export.

Later, `GET /v1/export` (PLAN-WEB §6) calls this same serializer for the
caller's home. It does not grow a second schema.

## Consequences

- A person can drop a fact from context and from plaintext storage, then still
  run `milyonus audit verify` and see an intact chain plus an `erase` entry.
- The chain proves which actions happened and commits to the old text via
  `eh`. It does not prove the old text to someone who never had it, and it
  does not forget verifier strings already stored in older details.
- Day 3 adds `milyonus memory export` and a round-trip test against a store
  that has a session, an active item, a negative row, and a ledger entry.
- Day 4 adds the tombstone, extends `MemoryState`, and tests that after erase
  the body is gone from the row, the vector table, and negative memory, while
  `verify_ledger()` is true.
- `README.md` does not claim export or erasure until those days land.
