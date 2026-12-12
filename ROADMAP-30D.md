# Milyonus Agent 5.5 — 30-day roadmap

## Intent

Theme: **make verified memory an ecosystem protocol, and make it visible.**

The agent already verifies memory inside one process: quarantine, trust tiers, a
hash-chained ledger. These 30 days turn that core into something another host
can speak (MCP, export, erasure that leaves the ledger honest) and something a
person can see (a local web surface with the trust rail, then a public decay
demo). Week 1 decides the two privacy boundaries and stands up the server.
Week 2 makes the protocol safe to host. Week 3 measures it and publishes the
method. Week 4 shows the trust rail.

An ADR records a decision. It does not mean the code already does that thing.
README claims stay limited to behavior that has shipped.

## How daily work happens

Each day's agent takes the **first unchecked item** below, implements that item
only, and ticks its box in the same pull request.

- One roadmap item per pull request.
- Pull request title prefix: `[Day N]`.
- Tests pass, and `make check` passes. In this repo that target is `ruff check`,
  `ruff format --check`, and `pytest`.
- Update `CHANGELOG.md` at the repository root under `## [Unreleased]`. There is
  no `docs/CHANGELOG`.
- Never overstate capabilities in `README.md`. Describe only behavior the code
  implements.

## Week 1 — foundation + MCP server v0

- [x] Day 1 — ADRs: tenancy A, erase-vs-ledger; 30-day intent note.
- [x] Day 2 — Tenant directory isolation + 'no cross-tenant leak' test.
- [x] Day 3 — `milyonus memory export` (sessions + memory + provenance JSON).
- [x] Day 4 — Erase tombstones; ledger hashes stay verifiable.
- [x] Day 5 — MCP server skeleton (stdio; tools search / why / pending).
- [x] Day 6 — `propose` tool (pipeline only, never direct write) + revoke preview.
- [x] Day 7 — `milyonus mcp serve` + Cursor/Claude example configs + tests.

## Week 2 — protocol product + honesty

- [x] Day 8 — MCP resources (active / quarantine / ledger verify).
- [x] Day 9 — Trust-weighted recall + `user_recall`; data-fence instructions for foreign hosts.
- [x] Day 10 — Streamable HTTP transport for the server.
- [x] Day 11 — MCP client: fix stdio framing + protocol version.
- [x] Day 12 — MCP client: HTTP/streamable transport.
- [x] Day 13 — Elicitation -> existing approval / RiskEngine path.
- [x] Day 14 — Docker sandbox: wire `sandbox_backend` into run_shell; fail closed if Docker missing.

## Week 3 — proof

- [x] Day 15 — TaskBench: 10–15 real tasks + pass^k metric.
- [x] Day 16 — HEAMS adapter skeleton (LoCoMo or LongMemEval subset, protocol documented).
- [ ] Day 17 — Honest safety run: pipeline-on vs forced-seed; publish methodology.
- [ ] Day 18 — docs/benchmarks.md + comparison update; regression pin.
- [ ] Day 19 — Docker sandbox profile in compose (SSH optional).
- [ ] Day 20 — Nightly digest: consolidate -> channel message (Telegram/Slack).
- [ ] Day 21 — Temporal facts `valid_from`/`valid_to` + contradiction flag.

## Week 4 — Trust Rail visibility

- [ ] Day 22 — Freeze `docs/web-api.md` contract (PLAN-WEB W0).
- [ ] Day 23 — `milyonus web` FastAPI skeleton + session list (local).
- [ ] Day 24 — SSE streaming from AgentLoop.
- [ ] Day 25 — Approvals API (id-bound, TTL=deny, single-use).
- [ ] Day 26 — Chat UI MVP: thread + stream + approval card.
- [ ] Day 27 — Memory inspector: list, trust bar, why.
- [ ] Day 28 — Revoke-by-source preview + reaffirm (rate limit holds).
- [ ] Day 29 — HF Space: multi-step attack scenario + decay visual.
- [ ] Day 30 — 5.6.0 CHANGELOG/README, fix stale PLAN.md, `make check` green.
