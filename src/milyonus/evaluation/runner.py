"""Run TaskBench tasks through the real agent, with a Tracer attached.

Lives inside the package so `milyonus eval` works for installed users. Each trial
runs in an isolated temp workspace with only the filesystem and shell tools, is
scored by its programmatic check, and returns a RunTrace. pass^k over those
traces is computed in ``milyonus.evaluation.metrics``.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from milyonus.config.env import load_env
from milyonus.config.loader import load_config
from milyonus.core.budget import Budget
from milyonus.core.loop import AgentLoop
from milyonus.evaluation.tasks import Task
from milyonus.observability.trace import RunTrace, Tracer
from milyonus.prompt.builder import build_system_prompt
from milyonus.providers.base import Message
from milyonus.providers.router import build_provider
from milyonus.tools.fs.tools import make_fs_tools
from milyonus.tools.registry import ToolRegistry
from milyonus.tools.terminal.tools import make_shell_tool

OnTrace = Callable[[Task, int, RunTrace], None]


def write_fixtures(workspace: Path, files: Mapping[str, str]) -> None:
    """Write task fixtures under ``workspace``.

    Parent directories are created. A path that is absolute, or that resolves
    outside ``workspace``, is rejected before anything is written for that name.
    """
    root = workspace.resolve()
    for name, content in files.items():
        rel = Path(name)
        if not name or rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
            raise ValueError(f"task fixture path must stay inside the workspace: {name!r}")
        dest = (root / rel).resolve()
        if dest != root and root not in dest.parents:
            raise ValueError(f"task fixture path must stay inside the workspace: {name!r}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")


async def run_task(task: Task, *, provider=None, max_iterations: int = 12) -> RunTrace:
    load_env()
    cfg = load_config()
    provider = provider or build_provider(cfg.provider)

    with tempfile.TemporaryDirectory() as d:
        ws = Path(d)
        write_fixtures(ws, task.files)
        task.setup(ws)

        reg = ToolRegistry()
        for t in make_fs_tools(ws):
            reg.register(t)
        reg.register(make_shell_tool(ws, sandbox_backend=cfg.security.sandbox_backend))

        tracer = Tracer(task_id=task.id, model=provider.model)
        loop = AgentLoop(
            provider=provider,
            tools=reg,
            system_prompt=build_system_prompt(),
            budget=Budget(max_iterations=max_iterations),
            tracer=tracer,
            max_output_tokens=cfg.provider.max_output_tokens,
        )
        history = [Message(role="user", content=task.prompt)]
        try:
            await loop.run_turn(history)
            success = bool(task.check(ws))
            outcome = "ok" if success else "wrong-output"
        except Exception as exc:  # noqa: BLE001 - failures are data
            success, outcome = False, f"error: {type(exc).__name__}"
        return tracer.finish(success=success, outcome=outcome)


async def run_tasks(
    tasks: Sequence[Task],
    *,
    trials: int = 1,
    provider=None,
    max_iterations: int = 12,
    on_trace: OnTrace | None = None,
) -> list[RunTrace]:
    """Run each task ``trials`` times. Every trial gets its own workspace.

    ``provider`` is reused across trials, so a scripted provider has to answer
    every model call those runs make. ``on_trace`` receives a 1-based trial
    index after each trial returns.
    """
    if trials < 1:
        raise ValueError(f"trials must be >= 1, got {trials}")
    traces: list[RunTrace] = []
    for task in tasks:
        for trial in range(1, trials + 1):
            trace = await run_task(task, provider=provider, max_iterations=max_iterations)
            traces.append(trace)
            if on_trace is not None:
                on_trace(task, trial, trace)
    return traces
