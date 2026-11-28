# ADR-011: Per-tenant home directory isolation

**Status:** Accepted (2026-11-28)

Decides PLAN-WEB §8.2 option A. Day 2 of `ROADMAP-30D.md` implements it. This
record does not change runtime behavior.

## Context

All runtime state hangs off one data root. `data_root()` in
`src/milyonus/config/paths.py` returns `MILYONUS_HOME` when that environment
variable is set, otherwise `~/.milyonus`. `ensure_layout()` creates the root
plus `memory/`, `skills/`, and `logs/` at mode `0o700`.

One SQLite file, `state.db`, holds every durable store:

| Store | Tables | Path default |
|---|---|---|
| `MemoryStore` (`memory/store.py`) | `memory`, `memory_ledger`, `negative_memory` | `state_db()` |
| `VectorIndex` (`memory/vector.py`) | `memory_vector` | same file as the memory store |
| `SessionStore` (`core/store.py`) | `sessions`, `messages`, `messages_fts` | `state_db()` |
| `CronStore` (`cron/store.py`) | `cron_tasks` | `state_db()` |

Also under the root, and therefore inside the same boundary: `pairing.json`
(`gateway/pairing.py`), `config.toml`, `.env`, `operator.pub`
(`security/operator.py`), tenant-authored skills, and logs. `memory/` is created
and currently has no writer; it is still part of the home.

Each of those stores already accepts an explicit `path`. The environment
variable is process-global: every call to `data_root()` reads it again.

Recall is not a tenant boundary. `build_snapshot` (`memory/render.py`) scopes
the **user-profile** half with `active_by_actor` when `user_ref` is set.
Agent notes come from `store.active()`, which is every active row. `UserModel`
and `SemanticMemory.recall(..., actor=)` are actor-scoped; a recall that omits
`actor` is global. That is correct for a single-operator CLI or gateway, where
channel users are actors inside one install (PLAN-WEB §8.2). On a multi-tenant
web process that shares one `state.db`, agent notes, unscoped recall, negative
memory, sessions, and vectors cross tenants. Two tenants can also collide on
the same `actor` string. Actor filters do not fix that.

The L1 snapshot is not a file. `MemorySnapshot` (`prompt/builder.py`) is built
from whichever `MemoryStore` the process opened, once per session, in the CLI
(`cli/tui.py`), the gateway (`gateway/server.py`), and ACP (`acp/server.py`).
Isolating the store isolates every snapshot. Git snapshots in
`selfmod/harness.py` are commits in the code repository. They are not tenant
memory, and this decision does not move them.

## Decision

**Option A.** Each tenant gets its own home directory, the same shape as today's
data root:

```
<data>/t/<tenant_id>/
  state.db       # sessions, memory, ledger, vectors, cron
  memory/        # reserved; created with the layout
  skills/        # skills this tenant authored
  logs/
  pairing.json
```

`<tenant_id>` is a single path segment. The host rejects empty, absolute, and
`..` ids before joining.

A multi-tenant process opens `MemoryStore`, `SessionStore`, `VectorIndex`, and
`CronStore` with an explicit path under that home. It does not assign
`MILYONUS_HOME` per request. The variable is process-global and would race.
The single-tenant CLI keeps today's rule: `MILYONUS_HOME` or `~/.milyonus` is
one implicit tenant.

Platform secrets stay outside the tenant home. The web host loads provider
keys and the operator public key from the operator config. It does not copy
`.env` into each tenant directory. A CLI install is one tenant, so its
`config.toml` and `.env` remain inside that one home, as they do today.

Option B (`tenant_id` column plus scoped queries) waits for the Postgres
migration in PLAN-WEB §5.3. Until then the schema gains no `tenant_id` column.
A second, partial boundary is how a missed `WHERE` leaks.

Bundled skills ship inside the package. They are not copied into the tenant home.

## Consequences

- Cross-tenant reads require opening another directory. A forgotten `WHERE`
  cannot see another tenant.
- Day 2 adds the path helper and a test that memory, sessions, and the L1
  snapshot written under tenant A are absent from tenant B's snapshot, recall,
  and session list. The test lives where CI already runs (`tests/`, and the
  safety eval if that harness imports it).
- The gateway may keep one shared store. Channel users there are actors inside
  one tenant. The web host must not reuse that process-wide store for a second
  tenant.
- One SQLite file per tenant, WAL included, is the accepted cost through the
  thousands-of-tenants range named in PLAN-WEB §8.2.
- Export and erasure (ADR-012) operate on one home. They do not accept a
  tenant id and then filter a shared database.
