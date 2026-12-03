"""`python -m milyonus.mcp` — verified-memory MCP server on stdio."""

from __future__ import annotations

import asyncio
import sys

from milyonus.config.loader import ConfigError
from milyonus.mcp.server import run_stdio


def main() -> None:
    try:
        asyncio.run(run_stdio())
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
