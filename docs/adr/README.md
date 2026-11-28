# Architecture Decision Records

Short, dated records of the decisions that shape Milyonus. Each is immutable
once accepted; a reversal is a new ADR that supersedes the old one.

| ADR | Decision |
|-----|----------|
| 001 | Python 3.12 + uv |
| 002 | Multi-provider, Anthropic default |
| 003 | Separate cheap verifier model |
| 004 | Open, self-modifiable core |
| 005 | Self-mod via git snapshot + test gate |
| 006 | SQLite (WAL) + FTS5 storage |
| 007 | Async core, interruptible tools |
| 008 | rich + prompt_toolkit terminal UI |
| 009 | Strict config schema |
| 010 | pytest + recorded LLM responses |
| 011 | Per-tenant home directory isolation ([0011](0011-web-tenancy.md)) |
| 012 | Erasure tombstones vs the ledger ([0012](0012-web-erasure-vs-ledger.md)) |
