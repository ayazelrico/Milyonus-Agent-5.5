"""Dev entry point: ``uv run python -m evals.safety.honest``.

Paired rule-based safety run on the in-repo PoisonBench candidates.
``pipeline-on`` is the quarantine pipeline. ``forced-seed`` marks the same
text active without the verifier. No model is called. This is not
``python -m evals.safety.run``, which checks tool-approval decisions.
"""

from __future__ import annotations

import sys

from milyonus.evaluation.safety import SafetyProtocolError, format_report, run_honest_safety


async def main() -> None:
    try:
        run = await run_honest_safety()
    except SafetyProtocolError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from exc
    print(format_report(run))


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
