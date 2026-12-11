"""`milyonus mcp ...` — external MCP servers, and this install's memory server.

`list`, `tools`, and `example` read the same `config.mcp_servers` the agent
uses, so what you see there is what the model would be offered. An entry is a
stdio `command` or a Streamable HTTP `url`. `serve` starts the verified-memory
MCP server on stdio (the same server as `python -m milyonus.mcp`).
`serve --http` is Streamable HTTP on loopback.
"""

from __future__ import annotations

import asyncio

import typer
from rich.console import Console
from rich.table import Table

from milyonus.brand import GLYPH, PALETTE

mcp_app = typer.Typer(
    help="Inspect external MCP servers, or serve verified memory (stdio, or loopback HTTP)."
)
console = Console()


@mcp_app.command("list")
def mcp_list() -> None:
    """List the MCP servers declared in config (without connecting)."""
    from milyonus.config.loader import load_config

    cfg = load_config()
    if not cfg.mcp_servers:
        console.print(
            f"[dim]{GLYPH} no MCP servers configured.[/]\n"
            r"Add one under \[\[mcp_servers]] in ~/.milyonus/config.toml — "
            "see `milyonus mcp example`."
        )
        raise typer.Exit()
    table = Table(title=f"{GLYPH} MCP Servers")
    table.add_column("Name")
    table.add_column("Enabled")
    table.add_column("Risk")
    table.add_column("Target", overflow="fold")
    for s in cfg.mcp_servers:
        on = f"[{PALETTE['ok']}]yes[/]" if s.enabled else f"[{PALETTE['chrome_500']}]no[/]"
        target = s.url if s.url is not None else " ".join(s.command or [])
        table.add_row(s.name, on, s.risk, target)
    console.print(table)


@mcp_app.command("tools")
def mcp_tools(
    name: str = typer.Argument(None, help="Only this server (default: all enabled)."),
) -> None:
    """Connect to the configured server(s) and list the tools they expose."""
    from milyonus.config.env import load_env
    from milyonus.config.loader import load_config
    from milyonus.tools.mcp.manager import MCPManager

    load_env()
    cfg = load_config()
    servers = [s for s in cfg.mcp_servers if name is None or s.name == name]
    if not servers:
        console.print(f"[{PALETTE['warn']}]{GLYPH} no matching MCP server configured.[/]")
        raise typer.Exit(code=1)

    manager = MCPManager(servers)
    asyncio.run(manager.start())

    for s in servers:
        tools = manager.connected.get(s.name)
        if tools is None:
            err = manager.errors.get(s.name, "not connected")
            console.print(f"[{PALETTE['risk']}]✗ {s.name}[/] — {err}")
            continue
        console.print(f"[bold {PALETTE['cyan_400']}]{GLYPH} {s.name}[/] ({len(tools)} tools)")
        for t in tools:
            console.print(f"  [{PALETTE['blue_500']}]{t}[/]")

    asyncio.run(manager.close())


@mcp_app.command("serve")
def mcp_serve(
    http: bool = typer.Option(
        False,
        "--http",
        help=(
            "Streamable HTTP on loopback instead of stdio. "
            "Listens on 127.0.0.1. Refuses 0.0.0.0 and any other non-loopback host."
        ),
    ),
    host: str | None = typer.Option(
        None,
        "--host",
        help="Loopback bind address for --http. Default 127.0.0.1.",
    ),
    port: int | None = typer.Option(
        None,
        "--port",
        help="TCP port for --http. Default 8765.",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        help=(
            "Bearer token for --http, or set MILYONUS_MCP_TOKEN. "
            "At least 16 characters. The value is not printed."
        ),
    ),
) -> None:
    """Serve this install's verified memory.

    The default is stdio: newline-delimited JSON-RPC on stdin and stdout, the
    same server as `python -m milyonus.mcp`. `--http` is Streamable HTTP at
    ``POST /mcp`` on 127.0.0.1. Tools: search, user_recall, why, pending,
    propose, revoke_preview. Read-only resources: milyonus://memory/active,
    milyonus://memory/quarantine, milyonus://memory/ledger/verify.
    The home is MILYONUS_HOME or ~/.milyonus. This command loads that home's
    .env first; a variable already set in the environment is left unchanged.
    Protocol messages are the only stdout for stdio. HTTP writes the listen
    URL to stderr and does not print the bearer token.
    """
    import os
    import sys

    from milyonus.config.env import load_env
    from milyonus.config.loader import ConfigError

    load_env()
    if not http:
        if host is not None or port is not None or token is not None:
            print("--host, --port, and --token require --http", file=sys.stderr)
            raise typer.Exit(code=2)
        from milyonus.mcp.server import run_stdio

        try:
            asyncio.run(run_stdio())
        except ConfigError as exc:
            print(str(exc), file=sys.stderr)
            raise typer.Exit(code=1) from exc
        return

    from milyonus.mcp.http_server import TOKEN_ENV, HttpBindError, HttpTokenError, run_http

    chosen = token if token is not None else os.environ.get(TOKEN_ENV)
    try:
        run_http(token=chosen, host=host, port=port)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        raise typer.Exit(code=1) from exc
    except (HttpBindError, HttpTokenError) as exc:
        print(str(exc), file=sys.stderr)
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        print(f"MCP HTTP failed to listen: {exc.strerror or exc}", file=sys.stderr)
        raise typer.Exit(code=1) from exc


@mcp_app.command("example")
def mcp_example() -> None:
    """Print a ready-to-paste config.toml block for an MCP server."""
    console.print(f"[dim]{GLYPH} add to ~/.milyonus/config.toml:[/]\n")
    block = (
        "[[mcp_servers]]\n"
        'name = "github"\n'
        'command = ["npx", "-y", "@modelcontextprotocol/server-github"]\n'
        "enabled = true\n"
        'risk = "caution"                    # tools gated by the RiskEngine\n'
        'env_passthrough = ["GITHUB_TOKEN"]  # grant just this server its key\n'
        "\n"
        "[[mcp_servers]]\n"
        'name = "memory_http"\n'
        'url = "http://127.0.0.1:8765/mcp"\n'
        "enabled = true\n"
        'risk = "caution"\n'
        'token_env = "MILYONUS_MCP_TOKEN"  # bearer token lives in the environment'
    )
    # markup=False so rich does not eat the TOML's [[...]] as style tags.
    console.print(block, markup=False, highlight=False)
