"""Run consolidation and send the counts to one configured chat.

The message is the consolidation report: processed / expired / deduped /
demoted counts, plus contradiction id pairs. It does not include memory text
and it does not call a model. ``consolidate`` is the existing housekeeping pass.

``run_digest`` sends immediately. ``tick_digest`` is the nightly clock: the
first check arms it, and a later check sends once when ``schedule`` is due.
The default schedule is 21:00 local time. A failed send retries after
``RETRY_AFTER_S`` and does not store the exception text (HTTP errors can
carry the bot token in the URL). Consolidation that already committed is left
in place; the retry runs the pass again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from milyonus.config.paths import data_root
from milyonus.config.schema import DigestConfig
from milyonus.cron.schedule import parse_schedule
from milyonus.gateway.adapter import OutboundMessage
from milyonus.memory.consolidate import ConsolidationReport, consolidate
from milyonus.memory.pipeline import MemoryPipeline

_log = logging.getLogger("milyonus.digest")

# A failed send waits this long before the next attempt. The clock does not
# move to the next night, so the missed slot is still the one being retried.
RETRY_AFTER_S = 900.0


class DigestError(Exception):
    """The digest cannot start. Raised before consolidation when the
    destination or the state file is unusable."""


def digest_state_path() -> Path:
    """Clock file under the data root. Timestamps only; no token and no message."""
    return data_root() / "digest.json"


def format_digest(report: ConsolidationReport) -> str:
    """Plain-text summary. Memory bodies are not included."""
    lines = ["Consolidation digest", report.summary()]
    for left, right in report.contradictions:
        lines.append(f"contradiction: {left} <-> {right}")
    return "\n".join(lines)


@dataclass(slots=True)
class DigestDelivery:
    report: ConsolidationReport
    text: str
    chat_id: str


class DigestSender(Protocol):
    """Anything that can deliver one outbound chat message. Tests pass a fake."""

    async def send(self, message: OutboundMessage) -> None:
        """Send ``message`` to ``message.user_id``."""
        ...


async def run_digest(
    pipeline: MemoryPipeline,
    sender: DigestSender,
    chat_id: str,
    *,
    contradiction_threshold: float = 0.9,
) -> DigestDelivery:
    """Consolidate, then send the summary. ``chat_id`` is checked first, so an
    empty destination does not run the pass."""
    destination = chat_id.strip()
    if destination == "":
        raise DigestError("chat_id is empty")
    report = await consolidate(pipeline, contradiction_threshold=contradiction_threshold)
    text = format_digest(report)
    await sender.send(OutboundMessage(user_id=destination, text=text))
    return DigestDelivery(report=report, text=text, chat_id=destination)


def open_digest_sender(channel: str) -> DigestSender:
    """Build the Telegram or Slack adapter used for one outbound message.

    This does not start polling or a webhook. The token comes from the
    environment. A missing token raises ``DigestError`` before any client is
    created.
    """
    if channel == "telegram":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if token == "":
            raise DigestError("TELEGRAM_BOT_TOKEN is not set.")
        from milyonus.gateway.adapters.telegram import TelegramAdapter

        return TelegramAdapter(token=token)
    if channel == "slack":
        token = os.environ.get("SLACK_BOT_TOKEN", "")
        if token == "":
            raise DigestError("SLACK_BOT_TOKEN is not set.")
        from milyonus.gateway.adapters.slack import SlackAdapter

        return SlackAdapter(bot_token=token)
    raise DigestError("digest channel must be telegram or slack")


async def close_sender(sender: object) -> None:
    close = getattr(sender, "close", None)
    if close is not None:
        await close()


def _opt_number(raw: dict, key: str) -> float | None:
    if key not in raw or raw[key] is None:
        return None
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise DigestError(f"digest state {key} must be a number or null")
    return float(value)


class DigestClock:
    """Persisted arm / last-success / retry timestamps for one data root."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or digest_state_path()
        self.armed_at: float | None = None
        self.last_run: float | None = None
        self.retry_not_before: float | None = None
        self.load()

    def load(self) -> None:
        if self.path.is_symlink():
            raise DigestError(f"refusing to use a symlink at {self.path}")
        if not self.path.exists():
            return
        if not self.path.is_file():
            raise DigestError(f"digest state is not a file: {self.path}")
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise DigestError(f"digest state is not valid JSON: {self.path}") from exc
        if not isinstance(raw, dict):
            raise DigestError(f"digest state is not a JSON object: {self.path}")
        self.armed_at = _opt_number(raw, "armed_at")
        self.last_run = _opt_number(raw, "last_run")
        self.retry_not_before = _opt_number(raw, "retry_not_before")

    def save(self) -> None:
        if self.path.is_symlink():
            raise DigestError(f"refusing to use a symlink at {self.path}")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "armed_at": self.armed_at,
                "last_run": self.last_run,
                "retry_not_before": self.retry_not_before,
            }
        ).encode("utf-8")
        tmp = self.path.with_name(self.path.name + ".tmp")
        if tmp.is_symlink():
            raise DigestError(f"refusing to use a symlink at {tmp}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)
        if not self.path.is_symlink():
            self.path.chmod(0o600)

    def arm(self, now: float) -> None:
        """Record the first observation. A slot already due is not back-filled."""
        if self.armed_at is None:
            self.armed_at = now
            self.save()

    def due(self, schedule: str, now: float) -> bool:
        if self.armed_at is None:
            return False
        if self.retry_not_before is not None and now < self.retry_not_before:
            return False
        baseline = self.last_run if self.last_run is not None else self.armed_at
        return parse_schedule(schedule).next_after(baseline) <= now

    def mark_sent(self, now: float) -> None:
        self.last_run = now
        self.retry_not_before = None
        self.save()

    def mark_retry(self, now: float, retry_after_s: float) -> None:
        self.retry_not_before = now + retry_after_s
        self.save()


async def tick_digest(
    pipeline: MemoryPipeline,
    sender: DigestSender,
    settings: DigestConfig,
    clock: DigestClock,
    *,
    now: float,
    retry_after_s: float = RETRY_AFTER_S,
) -> DigestDelivery | None:
    """Send when the schedule is due. Disabled settings do not arm or consolidate.

    The first enabled check only arms the clock and does not send, including
    when that moment already matches the schedule. A later check sends once
    ``schedule``'s next match is at or before ``now``. A process that starts
    again after that (the clock file already has ``armed_at``) sends one
    catch-up if any due time was missed. One call sends at most one message.
    """
    if not settings.enabled:
        return None
    first_observation = clock.armed_at is None
    clock.arm(now)
    if first_observation or not clock.due(settings.schedule, now):
        return None
    try:
        delivery = await run_digest(pipeline, sender, settings.chat_id)
    except Exception:
        clock.mark_retry(now, retry_after_s)
        raise
    clock.mark_sent(now)
    return delivery


def failure_label(exc: BaseException) -> str:
    """Type name only. Exception text can contain a request URL with the token."""
    return type(exc).__name__


async def run_digest_loop(
    pipeline: MemoryPipeline,
    sender: DigestSender,
    settings: DigestConfig,
    clock: DigestClock,
    *,
    poll_seconds: float,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    retry_after_s: float = RETRY_AFTER_S,
) -> None:
    """Poll until cancelled. One due slot sends one message."""
    while True:
        try:
            await tick_digest(
                pipeline,
                sender,
                settings,
                clock,
                now=now(),
                retry_after_s=retry_after_s,
            )
        except Exception as exc:
            _log.warning("digest send failed (%s)", failure_label(exc))
        await sleep(poll_seconds)
