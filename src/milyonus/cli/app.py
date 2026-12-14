"""Milyonus CLI entry point.

This is the single binary users invoke as `milyonus` (alias `mil`). In F0 it
exposes the first live surface: version, banner, and `doctor`. Later phases add
`run`, `setup`, `memory`, `skills`, `gateway`, `cron`, `selfmod`, and `audit`
as subcommands on this same app.
"""

from __future__ import annotations

import typer
from rich.console import Console

from milyonus import __version__
from milyonus.brand import GLYPH, PALETTE, PRODUCT

app = typer.Typer(
    name="milyonus",
    help=f"{GLYPH} {PRODUCT} — remembers, verifies, evolves.",
    no_args_is_help=False,
    invoke_without_command=True,
    add_completion=False,
)
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(
            f"[bold {PALETTE['cyan_400']}]{GLYPH} {PRODUCT}[/] "
            f"[{PALETTE['chrome_200']}]v{__version__}[/]"
        )
        raise typer.Exit()


@app.callback()
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the version and exit.",
    ),
) -> None:
    """Milyonus Agent command-line interface. Starts an interactive session
    when called with no arguments."""
    # No subcommand -> start the interactive session (the default surface).
    if ctx.invoked_subcommand is None:
        from milyonus.cli.tui import run_tui

        raise typer.Exit(code=run_tui())


@app.command()
def doctor() -> None:
    """Run environment and health diagnostics."""
    from milyonus.cli.doctor import run_doctor

    raise typer.Exit(code=run_doctor())


@app.command()
def setup() -> None:
    """First-run setup wizard: provider and key."""
    from milyonus.cli.setup import run_setup

    raise typer.Exit(code=run_setup())


@app.command()
def acp() -> None:
    """Run as an ACP server (editor integration, stdio/JSON-RPC)."""
    import asyncio

    from milyonus.acp.server import run_stdio
    from milyonus.config.env import load_env
    from milyonus.config.loader import load_config

    load_env()
    asyncio.run(run_stdio(load_config()))


@app.command()
def research(
    query: str = typer.Argument(..., help="The research question"),
    sources: int = typer.Option(6, help="Max sources to read"),
    subqueries: int = typer.Option(3, help="How many sub-queries to plan"),
) -> None:
    """Deep web research: plan, search, read sources, synthesize a cited report."""
    from milyonus.cli.research_cmd import run_research

    raise typer.Exit(code=run_research(query, sources=sources, subqueries=subqueries))


@app.command()
def chat() -> None:
    """Start an interactive terminal session (same as bare `milyonus`)."""
    from milyonus.cli.tui import run_tui

    raise typer.Exit(code=run_tui())


@app.command()
def web(
    host: str = typer.Option(
        "127.0.0.1",
        "--host",
        help=(
            "Loopback bind address. Default 127.0.0.1. "
            "localhost, 127.0.0.0/8, and ::1 are accepted. "
            "0.0.0.0 and any other address are refused."
        ),
    ),
    port: int = typer.Option(8766, "--port", help="TCP port. Default 8766."),
    token: str | None = typer.Option(
        None,
        "--token",
        help=(
            "Bearer token, or set MILYONUS_WEB_TOKEN. "
            "At least 16 characters. The value is not printed."
        ),
    ),
) -> None:
    """Serve the local chat page and session API on loopback.

    Listens on 127.0.0.1 port 8766 unless --host or --port is set. The host
    must be loopback. The bound address is checked again before the process
    accepts connections. Open the listen URL for the chat page (GET /): the
    thread, the live stream, an approval card, and the memory inspector.
    That page is not a /v1 route, and it does not read the token from the
    query string. API routes: GET and POST /v1/sessions, GET
    /v1/sessions/{id}, POST /v1/sessions/{id}/messages, GET
    /v1/sessions/{id}/stream, POST /v1/sessions/{id}/cancel, POST
    /v1/approvals/{approval_id}, GET /v1/memory, and GET
    /v1/memory/{id}/why. New sessions are channel web for user_ref local.
    One turn runs at a time and streams server-sent events. A tool
    that needs confirmation waits for that approval post: allow and
    allow_session run the call, deny does not. allow_session on an
    irreversible call stays pending. A second post does not change the
    decision. After 300 seconds, or when this process starts, a pending
    approval is denied. GET /v1/memory lists one state. GET
    /v1/memory/{id}/why returns that row and its ledger. POST
    /v1/memory/revoke/preview lists the rows a source revoke would hit
    and does not write. POST /v1/memory/revoke revokes that source and
    rows derived from it. POST /v1/memory/{id}/reaffirm is a weak
    reaffirm. A T0 row is refused. A reaffirm inside the configured
    interval is rate-limited and does not write. The chat page does not
    call revoke or reaffirm. The bearer token is --token or
    MILYONUS_WEB_TOKEN (the flag wins). It is not printed. The home is
    MILYONUS_HOME or ~/.milyonus, read when the process starts. This
    command loads that home's .env first; a variable already set in the
    environment is left unchanged. The listen URL is written to stderr.
    Install the optional extra: pip install 'milyonus-agent[web]'.
    """
    import os
    import sys

    from milyonus.config.env import load_env

    load_env()
    chosen = token if token is not None else os.environ.get("MILYONUS_WEB_TOKEN")
    try:
        from milyonus.web.runtime import WebBindError, WebTokenError
        from milyonus.web.serve import run_web
    except ImportError:
        print(
            "milyonus web needs the optional web extra: pip install 'milyonus-agent[web]'",
            file=sys.stderr,
        )
        raise typer.Exit(code=1) from None
    try:
        run_web(token=chosen, host=host, port=port)
    except WebTokenError as exc:
        print(str(exc), file=sys.stderr)
        raise typer.Exit(code=1) from exc
    except WebBindError as exc:
        print(str(exc), file=sys.stderr)
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        print(f"milyonus web failed to listen: {exc.strerror or exc}", file=sys.stderr)
        raise typer.Exit(code=1) from exc


from milyonus.cli.admin_cmd import admin_app  # noqa: E402
from milyonus.cli.cron_cmd import cron_app  # noqa: E402
from milyonus.cli.digest_cmd import digest_app  # noqa: E402
from milyonus.cli.eval_cmd import eval_app  # noqa: E402
from milyonus.cli.gateway_cmd import gateway_app  # noqa: E402
from milyonus.cli.mcp_cmd import mcp_app  # noqa: E402
from milyonus.cli.memory_cmd import audit_app, memory_app  # noqa: E402
from milyonus.cli.proactive_cmd import proactive_app  # noqa: E402
from milyonus.cli.selfmod_cmd import selfmod_app  # noqa: E402
from milyonus.cli.skills_cmd import skills_app  # noqa: E402
from milyonus.cli.user_cmd import user_app  # noqa: E402

app.add_typer(memory_app, name="memory")
app.add_typer(admin_app, name="admin")
app.add_typer(audit_app, name="audit")
app.add_typer(skills_app, name="skills")
app.add_typer(gateway_app, name="gateway")
app.add_typer(selfmod_app, name="selfmod")
app.add_typer(eval_app, name="eval")
app.add_typer(cron_app, name="cron")
app.add_typer(proactive_app, name="proactive")
app.add_typer(digest_app, name="digest")
app.add_typer(mcp_app, name="mcp")
app.add_typer(user_app, name="user")


def main() -> None:
    """console_scripts entry point."""
    app()


if __name__ == "__main__":
    main()
