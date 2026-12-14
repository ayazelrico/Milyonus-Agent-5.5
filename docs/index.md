# ✦ Milyonus Agent

**Remembers. Verifies. Evolves.**

An open-source, self-improving autonomous agent with a verified-memory core.

- [Benchmarks](benchmarks.md) — offline pin for rule-based PoisonBench, HEAMS retrieval, and TaskBench (no live score).
- [Evaluation](evaluation.md) — TaskBench harness, HEAMS adapter, honest safety run.
- [Comparison](comparison.md) — how Milyonus differs from Hermes-style agents, using the offline pin.
- [Production](production.md) — the deployment checklist.
- [Architecture Decisions](adr/README.md) — the choices that shape the project.
- [Memory MCP server](mcp.md) — verified memory over stdio, or Streamable HTTP on loopback.
- [Web API contract](web-api.md) — local loopback chat page, session list, one streamed turn, and id-bound approvals (`milyonus web`). Memory routes in that contract are not implemented.

See the [README](https://github.com/ayazelrico/Milyonus-Agent-5.5) for install and
quick start.
