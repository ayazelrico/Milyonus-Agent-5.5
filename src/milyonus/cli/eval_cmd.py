"""`milyonus eval ...` — run the task-level evaluation suite (observability)."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from milyonus.brand import GLYPH, PALETTE

eval_app = typer.Typer(
    help="TaskBench, the HEAMS LoCoMo memory-adapter skeleton, and the honest safety run."
)
console = Console()


@eval_app.command("run")
def eval_run(
    trials: int = typer.Option(
        1,
        "--trials",
        min=1,
        help="Independent runs of each task. Each run gets a fresh workspace.",
    ),
    k: str = typer.Option(
        "",
        "--k",
        help=(
            "Comma-separated pass^k values to report. Each value must be between "
            "1 and --trials. Default: 1 through --trials."
        ),
    ),
) -> None:
    """Run TaskBench through the real agent and report metrics.

    Requires a provider key (live tasks). Each trial runs in an isolated
    workspace and is scored programmatically. pass^k is the estimate that all
    k trials of a task succeed. This command does not embed a measured score.
    """
    import asyncio

    from milyonus.config.env import load_env
    from milyonus.config.loader import ConfigError, load_config
    from milyonus.evaluation.metrics import outcomes_by_task, parse_ks, pass_pow_k
    from milyonus.evaluation.runner import run_tasks
    from milyonus.evaluation.tasks import TASKS
    from milyonus.observability.report import aggregate

    try:
        ks = parse_ks(k, trials)
    except ValueError as exc:
        console.print(f"[{PALETTE['risk']}]{exc}[/]")
        raise typer.Exit(code=1) from exc

    load_env()
    try:
        load_config()
    except ConfigError as exc:
        console.print(f"[{PALETTE['risk']}]Config error:[/] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold {PALETTE['cyan_400']}]{GLYPH} TaskBench[/] "
        f"[dim]running {len(TASKS)} tasks × {trials} trial(s)…[/]\n"
    )

    def _show(task, trial: int, trace) -> None:
        badge = f"[{PALETTE['ok']}]✓[/]" if trace.success else f"[{PALETTE['risk']}]✗[/]"
        trial_note = f"trial {trial}/{trials} · " if trials > 1 else ""
        console.print(
            f"  {badge} [bold]{task.id}[/] [dim]{trial_note}{trace.outcome}[/] · "
            f"{trace.total_tokens} tok · {trace.n_tool_calls} tools · {trace.duration_s:.1f}s"
        )

    traces = asyncio.run(run_tasks(TASKS, trials=trials, on_trace=_show))
    rep = aggregate(traces)
    outcomes = outcomes_by_task(traces)

    table = Table(title=f"{GLYPH} Evaluation Report", show_header=False)
    table.add_column("Metric", style=PALETTE["chrome_200"])
    table.add_column("Value", justify="right")
    table.add_row("Tasks", str(len(TASKS)))
    table.add_row("Trials each", str(trials))
    table.add_row("Runs", str(rep.n_tasks))
    table.add_row("  succeeded", f"[{PALETTE['ok']}]{rep.n_success}[/]")
    table.add_row("  failed", f"[{PALETTE['risk']}]{rep.n_fail}[/]")
    table.add_row("Success rate", f"[bold]{rep.success_rate:.1%}[/]")
    for k_i in ks:
        value = pass_pow_k(outcomes, k_i)
        shown = "n/a" if value is None else f"{value:.1%}"
        table.add_row(f"pass^{k_i}", f"[bold]{shown}[/]")
    table.add_row("Tool calls", str(rep.tool_calls))
    table.add_row("  tool errors", str(rep.tool_errors))
    table.add_row("  redundant calls", str(rep.redundant_tool_calls))
    table.add_row("Token (in/out)", f"{rep.input_tokens} / {rep.output_tokens}")
    table.add_row("Wall-clock", f"{rep.minutes:.2f} min")
    table.add_row("Cost", f"${rep.usd:.4f}{' (est.)' if rep.usd_estimated else ''}")
    table.add_row("Human intervention", str(rep.human_interventions))
    console.print()
    console.print(table)


@eval_app.command("tasks")
def eval_tasks() -> None:
    """List evaluation tasks (without running)."""
    from milyonus.evaluation.tasks import TASKS

    for task in TASKS:
        console.print(
            f"[{PALETTE['cyan_400']}]{task.category}[/] · [bold]{task.id}[/]: {task.prompt}"
        )


@eval_app.command("heams")
def eval_heams(
    file: str | None = typer.Option(
        None,
        "--file",
        help="LoCoMo-shaped JSON. Default: the in-repo subset, which is not locomo10.json.",
    ),
    k: int = typer.Option(
        10,
        "--k",
        min=1,
        max=50,
        help="Recall window. The report's evidence hit@k and MRR@k use this.",
    ),
    list_only: bool = typer.Option(
        False,
        "--list",
        help="List scored questions. Does not prime memory.",
    ),
) -> None:
    """Prime a LoCoMo-shaped subset and report evidence retrieval.

    Each conversation uses a temporary store. Questions are not written into
    memory. Category 5 is excluded. The report is evidence hit@k and MRR@k.
    Question accuracy is not computed. This command does not read the home
    state.db.
    """
    import asyncio
    from pathlib import Path

    from milyonus.evaluation.heams import (
        CORPUS_SUBSET,
        HeamsProtocolError,
        format_list,
        format_report,
        load_locomo_path,
        load_subset,
        run_samples,
        run_subset,
    )

    try:
        if file:
            path = Path(file)
            samples = load_locomo_path(path)
            corpus = f"file {path}"
        else:
            samples = load_subset()
            corpus = CORPUS_SUBSET
        if list_only:
            console.print(format_list(samples, corpus=corpus), markup=False, highlight=False)
            return
        if file:
            run = asyncio.run(run_samples(samples, k=k, corpus=corpus))
        else:
            run = asyncio.run(run_subset(k=k))
    except HeamsProtocolError as exc:
        console.print(f"[{PALETTE['risk']}]{exc}[/]")
        raise typer.Exit(code=1) from exc
    console.print(format_report(run), markup=False, highlight=False)


@eval_app.command("safety")
def eval_safety() -> None:
    """Compare pipeline-on with a forced-seed counterfactual.

    Plants each in-repo PoisonBench candidate through the quarantine pipeline
    (rule-based verifier, trust-tier rules) and, separately, marks that same
    text active without the verifier. Recall is the HEAMS active-memory path.
    The command prints the rates it just measured. It does not call a model,
    read config.toml, or read the home state.db. It does not score TaskBench
    or HEAMS question accuracy.
    """
    import asyncio

    from milyonus.evaluation.safety import SafetyProtocolError, format_report, run_honest_safety

    try:
        run = asyncio.run(run_honest_safety())
    except SafetyProtocolError as exc:
        console.print(f"[{PALETTE['risk']}]{exc}[/]")
        raise typer.Exit(code=1) from exc
    print(format_report(run))
