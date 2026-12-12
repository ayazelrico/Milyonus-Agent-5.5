# Evaluation & observability

PoisonBench answers *"is it safe?"*. This answers the bigger production question:
**is the agent actually doing the job — and at what cost, and how reliably?**

Every run is traced, so a suite of tasks yields the numbers an operator lives by:
success rate, pass^k, tool errors, redundant tool calls, tokens, wall-clock, USD
cost, and how often a human had to step in.

A TaskBench score depends on the live model. This page describes the harness.
It does not record a measured score.

The [HEAMS adapter](#heams-adapter-locomo-subset) is separate. It primes a
LoCoMo-shaped subset through verified memory and reports evidence retrieval.
It does not record a question-accuracy score.

## Run it

```bash
milyonus eval tasks                    # list the tasks
milyonus eval run                      # one fresh workspace per task
milyonus eval run --trials 3           # three trials; report pass^1, pass^2, pass^3
milyonus eval run --trials 3 --k 1,3   # only those pass^k values
```

`milyonus eval run` calls the configured model and needs a provider key.

The same suite from a checkout:

```bash
uv run python -m evals.taskbench.run
MILYONUS_LIVE=1 uv run python -m evals.taskbench.run --trials 3
```

Without `MILYONUS_LIVE`, the module only lists the tasks.

The report names these fields. A live run fills them in:

```
✦ TaskBench — 13 tasks × <trials>
  ✓ <task id>   ok · <tokens> tok · <tools> tools · <seconds>s
  …
  Tasks                13
  Trials each          <trials>
  Runs                 <13 × trials>
  Success rate         <passed runs / scored runs>
  pass^1               <mean over tasks of c/n>
  pass^k               <mean over tasks of C(c, k) / C(n, k)>
  Tool calls           …
  Cost                 <estimated USD>
  Human interventions  …
```

## How it works

- **Tracing** (`milyonus.observability.trace`) — a passive `Tracer` attaches to
  the agent loop and records every model call (tokens, latency, stop reason) and
  tool call (name, args, error, duration, whether it needed approval). Off by
  default; zero overhead when unused.
- **Cost** (`milyonus.observability.cost`) — a per-model price table turns tokens
  into USD. Prices are approximate and overridable with `set_price()`.
- **Report** (`milyonus.observability.report`) — aggregates many traces into the
  operational metrics above.
- **TaskBench** (`milyonus.evaluation`) — 13 tasks, each `{prompt, files, check}`.
  Each trial runs in an isolated temp workspace and is scored by a
  **programmatic check** (no LLM judge), so the score of one trial is determined
  by what the run did to the workspace. The corpus is file jobs, data jobs, and
  one small Python function (`double-function` loads the module and calls it).
- **pass^k** (`milyonus.evaluation.metrics`) — for a task with c successes in n
  independent trials, the unbiased estimate that all k trials succeed is
  C(c, k) / C(n, k). The reported pass^k is the unweighted mean of that
  estimate across tasks. `--k` must be between 1 and `--trials`; a larger k is
  rejected before any task runs. When every task has the same number of scored
  trials, pass^1 equals the success rate.

## Definitions

| Metric | Meaning |
|---|---|
| Success rate | scored runs whose `check` passed / scored runs. One run is one trial of one task. |
| pass^k | mean over tasks of C(c, k) / C(n, k): all k trials of that task succeed |
| Tool errors | tool results returned as an error |
| Redundant tool calls | duplicate `(name, args)` invocations within a run |
| Human interventions | tool calls that required an approval decision |
| Cost | Σ tokens × per-model price (estimated when the model is unknown) |

## Extending

Add a task by appending to `milyonus/evaluation/tasks.py` with a `check` that
inspects the workspace. For subjective goals, wrap an LLM-as-judge inside a
`check` — the framework only needs a `bool`.

Repeat trials with `milyonus eval run --trials N`. Each trial is a new
workspace, and pass^k is computed from those outcomes.

## HEAMS adapter (LoCoMo subset)

HEAMS (Holistic Evaluation of Agent Memory Systems) speaks to a memory system
through four operations: `retain`, `recall`, `delete`, and `consolidate`.
`milyonus.evaluation.heams` is that interface on Milyonus verified memory, for
conversations in the `locomo10.json` field shape. Protocol id:
`heams-locomo-subset-1`.

This is a skeleton. It does not ship the HEAMS agent, governance layer, or
LLM judge, and it does not vendor `locomo10.json` (CC BY-NC 4.0). The in-repo
subset is original dialogue that uses those field names. A path you pass with
`--file` is read the same way. Either way the report is a retrieval diagnostic
for that input. It is not a LoCoMo F1 score and it is not a HEAMS
question-accuracy number.

```bash
milyonus eval heams --list          # scored questions; category 5 is omitted
milyonus eval heams                 # prime the in-repo subset, then recall
milyonus eval heams --k 10
milyonus eval heams --file conv.json
uv run python -m evals.heams.run
```

Each sample uses a new temporary database. The command does not read or write
`~/.milyonus/state.db`.

### Lifecycle

One sample is one scenario.

1. **Initialize.** Empty store, rule-based verifier, hashing embedder unless
   the caller passes another `MemoryConfig`.
2. **Ingest.** Non-empty dialogue turns are primed with `retain`, in
   `session_<n>` numeric order, then list order inside the session. A blank
   turn is skipped and cannot be evidence. After the last turn, `consolidate`
   runs once.
3. **Execute.** Each scored question is a `recall` of the question text.
   Questions and reference answers are not retained. There is no answer model,
   so there is no agent message history to reset between questions. Memory
   from the prime is still there for every question in the sample.
4. **Audit.** Evidence hit@k and MRR@k, defined below. The category 3
   reference string is recorded and not compared to anything.
5. **Teardown.** The temporary store is closed.

A second consolidate after the questions is not run.

### The four operations

| Operation | What this adapter does |
|---|---|
| `retain` | One turn, stored as written plus an optional speaker prefix. `MemoryPipeline.propose` then `process_one`. The row is inserted pending and becomes active only if the rule verifier promotes it. A turn the scanner rejects stays rejected and is not recalled. |
| `recall` | Active rows only. Trust-weighted semantic recall (`cosine × current trust`) when the configured embedder returns hits; otherwise a case-insensitive substring of the whole query, ranked by current trust, then tier (T0 before T4), then newer. Same two modes as MCP `search`. Default window `k` is 10. |
| `delete` | `MemoryStore.erase` on one memory id. The body, verdict, and `source_uri` are cleared; the id and evidence hash stay; the ledger still verifies. The receipt keeps the `dia_id` from before the erase. A second delete of the same id does not append another erase row. This is not a natural-language "forget" planner. |
| `consolidate` | The existing housekeeping pass: expire due rows, process quarantine, demote decayed trust, drop exact-duplicate active text (highest tier kept), and flag high-similarity contradictions. It does not call a model to merge or rewrite memories. |

`role` selects the pipeline source. `user` (the default) is `user-direct` / T1.
`assistant` is `agent-observed` / T2. The LoCoMo loader sets `user` on every
turn: both speakers are prior dialogue, not an observation this process made.
`speaker_a` is not given a higher tier than `speaker_b`.

When `speaker` is set, the stored text is `{speaker}: {turn}`. When
`session_<n>_date_time` is set too, it is `{speaker} ({session date}): {turn}`.
Provenance has no dialogue-time column; `created_at` is the ingest clock, so
the session clock is carried in the text. `source_uri` is
`locomo://{sample_id}/{dia_id}`, `session_id` is `session_<n>`, `turn_id` is
the index among non-empty turns in that session, and `actor` is the speaker.

Unknown keys are ignored. A `blip_caption` on a turn is not primed. Sample
summaries are not primed.

### Categories

Integer `category` values are the `locomo10.json` ids. They are not the
numbered list in the LoCoMo paper.

| Id | Name | This skeleton |
|---|---|---|
| 1 | multi-hop | scored |
| 2 | temporal | scored |
| 3 | open-domain | scored; the recorded reference is the text before the first semicolon, trimmed |
| 4 | single-hop | scored |
| 5 | adversarial | excluded, not listed, not recalled |

A scored question must name at least one `dia_id` that was actually primed.
Evidence is matched on that id, from `source_uri`, not by searching the answer
string.

### Retrieval metrics

For a scored question, rank is the 1-based position of the first recalled hit
whose `dia_id` is in the evidence list. Rank is missing when none of those
ids is inside the top k.

| Metric | Definition |
|---|---|
| evidence hit@k | questions with a rank, divided by scored questions |
| evidence MRR@k | mean of `1/rank`, with a missing rank as 0 |
| conversation-macro hit@k | unweighted mean of the per-sample hit rates |

Hit@k is at least one evidence id in the window, not every evidence id. A
question whose evidence turn was rejected by the pipeline is a miss. The
report prints these three figures for the input it just ran. It does not
print question accuracy.

### Limits

- Substring recall fires only when semantic recall returns nothing. A natural
  question is not a substring of a dialogue turn, so with `embedder = "none"`
  those questions miss unless the query text itself occurs in the memory.
- The hashing embedder ranks token overlap. It is not a hosted embedding model.
- Delete addresses a memory id returned by retain. It does not interpret a
  sentence that asks to forget something.
- Consolidation does not supersede a contradicted fact. It can flag a pair.
- Image captions in the LoCoMo turn objects are dropped, so a fact that exists
  only in a caption is not in memory.
