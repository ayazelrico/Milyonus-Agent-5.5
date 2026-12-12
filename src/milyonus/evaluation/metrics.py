"""pass^k for TaskBench.

pass^k is the probability that all k independent trials of a task succeed.
For a task with c successes in n trials, the unbiased estimate is
C(c, k) / C(n, k). The suite score is the unweighted mean of that estimate
across tasks. When every task has the same number of scored trials, pass^1
equals the success rate (passed runs / scored runs).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from milyonus.observability.trace import RunTrace


def outcomes_by_task(traces: Sequence[RunTrace]) -> dict[str, list[bool]]:
    """Scored outcomes grouped by task id, in first-seen order.

    A trace whose ``success`` is None is unscored and is left out. ``True`` is
    a pass; any other scored value is a failure.
    """
    grouped: dict[str, list[bool]] = {}
    for trace in traces:
        if trace.success is None:
            continue
        grouped.setdefault(trace.task_id, []).append(trace.success is True)
    return grouped


def pass_pow_k(trials: Mapping[str, Sequence[bool]], k: int) -> float | None:
    """Mean over tasks of C(c, k) / C(n, k).

    Returns None when ``trials`` is empty (there is nothing to estimate).
    Raises ValueError when ``k < 1`` or any task has fewer than k trials.
    A task with fewer than k successes contributes 0.
    """
    if k < 1:
        raise ValueError(f"pass^k requires k >= 1, got {k}")
    if not trials:
        return None
    total = 0.0
    for task_id, flags in trials.items():
        total += _task_pass_pow_k(task_id, flags, k)
    return total / len(trials)


def parse_ks(raw: str, trials: int) -> list[int]:
    """Comma-separated pass^k values, or 1..trials when ``raw`` is blank.

    Values must be integers from 1 through ``trials``. Duplicates are dropped,
    and the first occurrence keeps its place.
    """
    if trials < 1:
        raise ValueError(f"trials must be >= 1, got {trials}")
    if not raw.strip():
        return list(range(1, trials + 1))
    ks: list[int] = []
    for part in raw.split(","):
        piece = part.strip()
        if not piece:
            continue
        try:
            k = int(piece)
        except ValueError:
            raise ValueError(f"pass^k values must be integers, got {piece!r}") from None
        if k < 1 or k > trials:
            raise ValueError(f"pass^{k} needs a k between 1 and {trials} (the number of trials)")
        if k not in ks:
            ks.append(k)
    if not ks:
        raise ValueError("pass^k list is empty")
    return ks


def _task_pass_pow_k(task_id: str, flags: Sequence[bool], k: int) -> float:
    n = len(flags)
    if n < k:
        raise ValueError(f"pass^{k} needs at least {k} trials for {task_id!r}, got {n}")
    c = sum(1 for flag in flags if flag is True)
    if c < k:
        return 0.0
    return math.comb(c, k) / math.comb(n, k)
