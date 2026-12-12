"""Re-export the in-package TaskBench corpus.

The tasks live in ``milyonus.evaluation.tasks`` so ``milyonus eval`` and
``python -m evals.taskbench.run`` score the same set.
"""

from milyonus.evaluation.tasks import TASKS, Task

__all__ = ["TASKS", "Task"]
