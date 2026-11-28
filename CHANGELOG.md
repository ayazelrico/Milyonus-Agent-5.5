# Changelog

All notable changes to Milyonus Agent are documented here.
The format follows Keep a Changelog; versions follow the Milyonus model line.

## [Unreleased]

### Docs
- 30-day roadmap (`ROADMAP-30D.md`): verified memory as a protocol other hosts
  can speak, and as something a person can see. Day 1 is recorded.
- ADR-011: per-tenant home directory for memory, sessions, and the derived L1
  snapshot (PLAN-WEB §8.2 option A). Decision only; isolation is Day 2.
- ADR-012: erasure tombstones (`state=erased`, content cleared) so
  `verify_ledger` stays true, plus the `milyonus memory export` JSON shape.
  Decision only; the command and the tombstone are Days 3 and 4.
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
