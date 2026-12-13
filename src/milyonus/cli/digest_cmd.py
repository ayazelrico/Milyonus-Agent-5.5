"""`milyonus digest ...` — consolidation counts to one Telegram or Slack chat."""

from __future__ import annotations

import asyncio
import logging

import typer
from rich.console import Console

from milyonus.brand import GLYPH, PALETTE
from milyonus.config.schema import DigestConfig
from milyonus.digest.nightly import DigestError, failure_label

digest_app = typer.Typer(help="Send consolidation counts to one Telegram chat or Slack channel.")
console = Console()

_OFF = (
    "Nightly digest is off. Set digest.enabled = true and digest.chat_id in "
    "config.toml. channel is telegram or slack. The token stays in "
    "TELEGRAM_BOT_TOKEN or SLACK_BOT_TOKEN."
)


def _enabled(settings: DigestConfig) -> None:
    if not settings.enabled:
        console.print(f"[{PALETTE['risk']}]{_OFF}[/]")
        raise typer.Exit(code=1)


def _fail(exc: BaseException) -> None:
    if isinstance(exc, DigestError):
        console.print(f"[{PALETTE['risk']}]{exc}[/]")
    else:
        # Do not print the exception: HTTP errors include the request URL,
        # and the Telegram URL contains the bot token.
        console.print(f"[{PALETTE['risk']}]digest send failed ({failure_label(exc)})[/]")
    raise typer.Exit(code=1) from None


@digest_app.command("run")
def digest_run() -> None:
    """Run consolidation once and send the counts to the configured chat.

    Requires digest.enabled = true and digest.chat_id. Does not call a model.
    Does not move the clock that `digest start` uses.
    """
    from milyonus.config.env import load_env
    from milyonus.config.loader import load_config
    from milyonus.digest.nightly import close_sender, open_digest_sender, run_digest
    from milyonus.memory.pipeline import MemoryPipeline
    from milyonus.memory.store import MemoryStore

    load_env()
    cfg = load_config()
    _enabled(cfg.digest)

    async def _once() -> str:
        sender = open_digest_sender(cfg.digest.channel)
        try:
            pipeline = MemoryPipeline(MemoryStore(), config=cfg.memory)
            delivery = await run_digest(pipeline, sender, cfg.digest.chat_id)
            return delivery.text
        finally:
            await close_sender(sender)

    try:
        text = asyncio.run(_once())
    except Exception as exc:
        _fail(exc)
    else:
        console.print(f"[{PALETTE['ok']}]{GLYPH} sent[/] {cfg.digest.channel} {cfg.digest.chat_id}")
        console.print(text, markup=False)


@digest_app.command("start")
def digest_start(
    poll: float = typer.Option(30.0, help="Seconds between schedule checks"),
) -> None:
    """Stay running and send one summary each time the digest schedule is due.

    The default schedule is 21:00 local time. The first check arms the clock
    and does not send for a slot already in progress. This process must stay
    running; that is an infrastructure choice.
    """
    if poll <= 0:
        console.print(f"[{PALETTE['risk']}]poll must be greater than 0[/]")
        raise typer.Exit(code=1)

    from milyonus.config.env import load_env
    from milyonus.config.loader import load_config
    from milyonus.digest.nightly import (
        DigestClock,
        close_sender,
        open_digest_sender,
        run_digest_loop,
    )
    from milyonus.memory.pipeline import MemoryPipeline
    from milyonus.memory.store import MemoryStore

    load_env()
    cfg = load_config()
    _enabled(cfg.digest)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    async def _loop() -> None:
        sender = open_digest_sender(cfg.digest.channel)
        console.print(
            f"[bold {PALETTE['cyan_400']}]{GLYPH} Digest[/] "
            f"[dim]{cfg.digest.channel} {cfg.digest.chat_id} · {cfg.digest.schedule} · "
            f"every {poll:.0f}s · Ctrl+C to stop[/]"
        )
        try:
            pipeline = MemoryPipeline(MemoryStore(), config=cfg.memory)
            clock = DigestClock()
            await run_digest_loop(
                pipeline,
                sender,
                cfg.digest,
                clock,
                poll_seconds=poll,
            )
        finally:
            await close_sender(sender)

    try:
        asyncio.run(_loop())
    except KeyboardInterrupt:
        console.print(f"\n[{PALETTE['chrome_500']}]Digest stopped.[/]")
    except Exception as exc:
        _fail(exc)
