"""Dev entry point: ``uv run python -m evals.taskbench.run``.

Delegates to the in-package runner so the CLI and this script stay in sync.
Set MILYONUS_LIVE=1 to actually run the agent (needs a provider key). Repeated
trials are fresh workspaces; the report includes pass^k.

This module does not print a measured score unless you set MILYONUS_LIVE and
have a provider configured. The default invocation only lists the tasks.
"""

from __future__ import annotations

import argparse
import asyncio
import os


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="List or run TaskBench.")
    parser.add_argument(
        "--trials",
        type=int,
        default=1,
        help="Independent runs of each task (live mode). Each run gets a fresh workspace.",
    )
    parser.add_argument(
        "--k",
        default="",
        help="Comma-separated pass^k values. Default: 1 through --trials. Live mode only.",
    )
    return parser


async def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    from milyonus.evaluation.tasks import TASKS

    if not os.environ.get("MILYONUS_LIVE"):
        print(f"✦ TaskBench — {len(TASKS)} tasks (set MILYONUS_LIVE=1 to run):")
        for task in TASKS:
            print(f"  [{task.category}] {task.id}: {task.prompt[:70]}")
        return

    from milyonus.evaluation.metrics import outcomes_by_task, parse_ks, pass_pow_k
    from milyonus.evaluation.runner import run_tasks
    from milyonus.observability.report import aggregate

    try:
        ks = parse_ks(args.k, args.trials)
    except ValueError as exc:
        print(exc)
        raise SystemExit(1) from exc

    print(f"✦ TaskBench — {len(TASKS)} tasks × {args.trials} trial(s)")

    def _show(task, trial: int, trace) -> None:
        mark = "✓" if trace.success else "✗"
        trial_note = f"trial {trial}/{args.trials} · " if args.trials > 1 else ""
        print(
            f"  {mark} {task.id:16} {trial_note}{trace.total_tokens:>6} tok · {trace.duration_s:.1f}s"
        )

    traces = await run_tasks(list(TASKS), trials=args.trials, on_trace=_show)
    print("\n── Evaluation report ──")
    print(aggregate(traces).table())
    outcomes = outcomes_by_task(traces)
    for k in ks:
        value = pass_pow_k(outcomes, k)
        shown = "n/a" if value is None else f"{value:.1%}"
        print(f"  pass^{k}  {shown}")


if __name__ == "__main__":
    asyncio.run(main())
