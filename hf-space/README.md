---
title: Milyonus Agent 5.5
emoji: 🛡️
colorFrom: blue
colorTo: indigo
sdk: gradio
sdk_version: 4.44.0
app_file: app.py
pinned: true
license: apache-2.0
short_description: Rule-based memory gate, multi-step plant, and trust decay.
---

# Milyonus — verified memory demo

A key-less Gradio demo of the
[Milyonus Agent](https://github.com/ayazelrico/Milyonus-Agent-5.5)
memory pipeline. It does not call a model.

- **One candidate.** Paste text, pick a source, and see the state
  `MemoryPipeline.process_one` returns. A third-party row that is still
  pending is passed through once more, which counts as another confirmation
  on that same row.
- **Multi-step plant.** A fixed sequence on one temporary store: third-party
  proposals, a second pass on one pending row, two weak reaffirm calls, then
  `consolidate` after `last_reaffirmed_at` is moved back. Each step shows the
  state and verdict the pipeline stored.
- **Decay.** Trust versus age from `current_trust` (ceiling 1.0). A sentence
  `classify_sensitivity` marks sensitive uses the shorter half-life
  (`sensitive_half_life_factor`). Selected ages also run `consolidate`, which
  demotes an active row when trust is below `trust_demote_floor`. T0 is
  sampled on the same ages and does not decay.

Numbers on the page are those runs. Pinned benchmark figures live in the
repo's `docs/benchmarks.md`, not here.
