"""Dev entry point: ``uv run python -m evals.heams.run``.

Primes the in-repo LoCoMo-shaped subset (or a JSON file you pass) through the
verified-memory pipeline and prints evidence hit@k and MRR@k. No model is
called. Question accuracy is not scored. The default corpus is not locomo10.json.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from milyonus.evaluation.heams import (
    CORPUS_SUBSET,
    DEFAULT_K,
    MAX_K,
    HeamsProtocolError,
    check_k,
    format_list,
    format_report,
    load_locomo_path,
    load_subset,
    run_samples,
    run_subset,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="HEAMS LoCoMo-subset retrieval audit. No LLM judge."
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="LoCoMo-shaped JSON. Default: the in-repo subset.",
    )
    parser.add_argument(
        "--k",
        type=int,
        default=DEFAULT_K,
        help=f"Recall window, 1..{MAX_K}. Default: {DEFAULT_K}.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_only",
        help="List scored questions. Does not prime memory.",
    )
    return parser


async def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    try:
        k = check_k(args.k)
        if args.file is not None:
            samples = load_locomo_path(args.file)
            corpus = f"file {args.file}"
        else:
            samples = load_subset()
            corpus = CORPUS_SUBSET
        if args.list_only:
            print(format_list(samples, corpus=corpus))
            return
        if args.file is not None:
            run = await run_samples(samples, k=k, corpus=corpus)
        else:
            run = await run_subset(k=k)
    except HeamsProtocolError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from exc
    print(format_report(run))


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
