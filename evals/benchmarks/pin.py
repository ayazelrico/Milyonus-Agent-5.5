"""Dev entry point: ``uv run python -m evals.benchmarks.pin``.

Prints the offline benchmark pin quoted in ``docs/benchmarks.md``. No model is
called. This does not score TaskBench and does not score HEAMS question accuracy.
"""

from __future__ import annotations

import sys

from milyonus.evaluation.pin import BenchmarkPinError, offline_pin_report


async def main() -> None:
    try:
        report = await offline_pin_report()
    except BenchmarkPinError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from exc
    print(report)


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
