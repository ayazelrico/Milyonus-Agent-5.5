"""`python -m milyonus.mcp` — verified-memory MCP server.

No arguments: stdio. `--http`: Streamable HTTP on loopback. This entry does not
load the home `.env`; the process environment is whatever the host passed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from milyonus.config.loader import ConfigError
from milyonus.mcp.http_server import HttpBindError, HttpTokenError, run_http
from milyonus.mcp.server import run_stdio


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m milyonus.mcp")
    parser.add_argument(
        "--http",
        action="store_true",
        help="Streamable HTTP on 127.0.0.1 instead of stdio. Refuses non-loopback binds.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Loopback bind address for --http. Default 127.0.0.1.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="TCP port for --http. Default 8765.",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Bearer token for --http. Or set MILYONUS_MCP_TOKEN. Not printed.",
    )
    args = parser.parse_args(argv)
    try:
        if args.http:
            try:
                run_http(token=args.token, host=args.host, port=args.port)
            except OSError as exc:
                print(f"MCP HTTP failed to listen: {exc.strerror or exc}", file=sys.stderr)
                raise SystemExit(1) from exc
        else:
            if args.host is not None or args.port is not None or args.token is not None:
                print("--host, --port, and --token require --http", file=sys.stderr)
                raise SystemExit(2)
            asyncio.run(run_stdio())
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    except (HttpBindError, HttpTokenError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
