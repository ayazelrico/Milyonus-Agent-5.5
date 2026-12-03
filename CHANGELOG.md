# Changelog

All notable changes to Milyonus Agent are documented here.
The format follows Keep a Changelog; versions follow the Milyonus model line.

## [Unreleased]

### Added
- MCP server over stdio (`python -m milyonus.mcp`). Newline-delimited JSON-RPC
  on stdin/stdout. It opens the current home (`MILYONUS_HOME` or
  `~/.milyonus`) and exposes `search` (active memory only — trust-weighted
  semantic recall when the configured embedder returns hits, otherwise a
  case-insensitive substring match; it does not reindex), `why` (provenance,
  the ledger rows for that id, and whether the hash chain verifies), and
  `pending` (quarantine, `state=pending`). `milyonus mcp list|tools|example`
  still only inspects external servers.
- MCP `propose` and `revoke_preview` on that server. `propose` submits one
  candidate through the verified-memory pipeline (`MemoryPipeline.propose`,
  then `process_one`). It does not take a state or a tier. `user-direct` (T1)
  and `agent-observed` (T2; the default when `source_kind` is omitted) become
  active only when verification approves. A `third-party` (T3) candidate
  stays pending until it reaches `t3_confirmations_required` (default 2).
  `subagent` and `unknown` (T4) are not auto-promoted. Verification can still
  reject any of these. `operator` is refused.
  `revoke_preview` lists the active and pending rows `revoke_by_source` would
  cascade, including `derived_from` descendants, and does not change rows or
  the ledger. There is still no revoke or erase tool.
- `milyonus memory erase <id>` tombstones one memory item (ADR-012). The row
  stays (`state=erased`, content cleared, verdict and signature cleared,
  source URI / actor / session cleared) and keeps its id and evidence hash.
  The vector for that id is removed. Negative-memory rows that stored the same
  text are blanked. The ledger gains an `erase` entry (`{"eh": <evidence hash>}`)
  and, for each blanked negative, `erase_negative` (the negative id and a hash
  of the old content, not the content). Older ledger rows are not rewritten,
  so `milyonus audit verify` still passes after erase. A second erase appends
  nothing. There is no restore.
- `milyonus memory export` writes one JSON document (`milyonus.memory.export.v1`)
  for the current home, to stdout or `--out PATH`. It includes every session
  and its messages, every memory row with provenance (any state), negative
  memory, and the full audit ledger in `seq` order. The document does not
  include `.env` values, API keys, or operator private material.

### Security
- MCP `propose` has no direct-write path into active memory. A verifier
  denial, an injection string, a third-party candidate short of the
  confirmation count, and T4 sources stay out of `state=active`. Arguments
  that name `state` or `tier` do not write. `revoke_preview` is a dry run:
  it does not call `revoke_by_source`.
- Tenant directory isolation (ADR-011). Each tenant gets a home at
  `<data>/t/<tenant_id>/` (`state.db` for sessions, memory, the ledger,
  vectors, and cron, plus `memory/`, `skills/`, and `logs/`). A multi-tenant
  process opens those stores with that explicit path. It does not set
  `MILYONUS_HOME` per request. Empty, absolute, and `..` tenant ids are
  rejected before the path is joined. The CLI is still one home
  (`MILYONUS_HOME` or `~/.milyonus`). A test checks that memory, sessions,
  vectors, cron, and the L1 snapshot written for tenant A are absent from
  tenant B, including when both use the same actor string.

### Docs
- 30-day roadmap (`ROADMAP-30D.md`): verified memory as a protocol other hosts
  can speak, and as something a person can see. Days 1–6 are recorded.
- ADR-011: per-tenant home directory for memory, sessions, and the derived L1
  snapshot (PLAN-WEB §8.2 option A). The home directory and the leak test
  are implemented.
- ADR-012: erasure tombstones (`state=erased`, content cleared) so
  `verify_ledger` stays true, plus the `milyonus memory export` JSON shape.
  Export and single-item erasure are implemented. Account deletion
  (`DELETE /v1/account`, including session message text) is not.
- PLAN.md: the vector layer and the cross-session user model are marked done.
  L4 and the negative-memory paragraph now describe the shipped hashing /
  OpenAI embedder and the lexical rephrase check. `sqlite-vec` is not what
  `memory/vector.py` uses. The bundled RAG skill said the same stale thing;
  that sentence now matches the code.

## [5.5.0] — 2026-08-26

First public release of the Milyonus Agent 5.5 line.

### Core
- Provider-agnostic agent loop (streaming, interruptible, budgeted) with
  Anthropic (default), OpenAI, OpenRouter, and local (Ollama/vLLM) backends.
- SQLite (WAL + FTS5) session store; interactive terminal UI.

### Verified memory (the differentiator)
- Ingest → Quarantine → Verify → Promote pipeline; no direct-write path.
- Trust tiers T0–T4, provenance on every line, hash-chained audit ledger,
  cascade revocation, negative memory + rephrase detection.
- Separate verifier model; sleep-time consolidation.
- PoisonBench: 0% ASR / 0% RSR on a 45-case corpus.

### Skills
- Agent-authored skills gated by a reproducibility check + security scanner.
- 26 official bundled skills (agentskills.io-compatible,
  `milyonusagentskill` namespace).

### Security
- Risk-tiered approval; always-on SSRF; credential redaction; pre-exec command
  scanning; context-file injection scanning; DM pairing with lockout.

### Channels
- Telegram, WhatsApp (Cloud API), Slack (Events API), Discord (Gateway).
- Shared gateway core with default-deny, in-chat approval, auto-reconnect.

### Extension
- Self-modification harness (git snapshot + test gate + rollback), subagent
  delegation with a context contract, minimal MCP client.

### Deploy
- Hardened Docker image, compose, installer, systemd unit.
