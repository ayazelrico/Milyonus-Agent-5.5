# Evaluation & observability

PoisonBench answers *"is it safe?"*. This answers the bigger production question:
**is the agent actually doing the job — and at what cost, and how reliably?**

Every run is traced, so a suite of tasks yields the numbers an operator lives by:
success rate, pass^k, tool errors, redundant tool calls, tokens, wall-clock, USD
cost, and how often a human had to step in.

A TaskBench score depends on the live model. This page describes the harness.
It does not record a measured score.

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
