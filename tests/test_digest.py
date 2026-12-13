"""Nightly digest: consolidate, then one Telegram or Slack message. No network."""

import asyncio
import json
import logging
import stat
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from milyonus.cli.app import app
from milyonus.config.loader import ConfigError, load_config
from milyonus.config.schema import DigestConfig
from milyonus.digest.nightly import (
    RETRY_AFTER_S,
    DigestClock,
    DigestError,
    close_sender,
    failure_label,
    format_digest,
    open_digest_sender,
    run_digest,
    run_digest_loop,
    tick_digest,
)
from milyonus.gateway.adapter import OutboundMessage
from milyonus.memory.consolidate import ConsolidationReport
from milyonus.memory.model import Provenance
from milyonus.memory.pipeline import MemoryPipeline
from milyonus.memory.store import MemoryStore

_ROOT = Path(__file__).resolve().parents[1]
_SECRET = "sk-ant-secretvalue"
_MEMORY = "zebra-quilting-preference-77"
_BOT = "123456:SUPERSECRETBOT"


def _ts(month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, month, day, hour, minute).timestamp()


def _pipe(tmp_path: Path) -> MemoryPipeline:
    return MemoryPipeline(MemoryStore(tmp_path / "state.db"))


def _settings(**overrides) -> DigestConfig:
    raw = {
        "enabled": True,
        "channel": "telegram",
        "chat_id": "4242",
        "schedule": "0 21 * * *",
    }
    raw.update(overrides)
    return DigestConfig(**raw)


def _prov() -> Provenance:
    return Provenance(source_kind="user-direct", session_id="s", turn_id=0)


class FakeSender:
    def __init__(self, *, fail_with: BaseException | None = None) -> None:
        self.messages: list[OutboundMessage] = []
        self.fail_with = fail_with
        self.calls = 0

    async def send(self, message: OutboundMessage) -> None:
        self.calls += 1
        self.messages.append(message)
        if self.fail_with is not None and self.calls == 1:
            raise self.fail_with


class FakeClient:
    posts: list[dict] = []
    gets: list[tuple] = []

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs

    async def post(self, url, **kwargs):
        FakeClient.posts.append(
            {"url": url, "json": kwargs.get("json"), "headers": kwargs.get("headers")}
        )

    async def get(self, *args, **kwargs):
        FakeClient.gets.append(args)
        raise AssertionError("digest must not GET")

    async def aclose(self) -> None:
        return None


class BoomClient(FakeClient):
    async def post(self, url, **kwargs):
        raise RuntimeError(f"request https://api.telegram.org/bot{_BOT}/sendMessage")


def _reset_client() -> None:
    FakeClient.posts = []
    FakeClient.gets = []


def _home(tmp_path: Path, monkeypatch, text: str) -> None:
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("MILYONUS_SANDBOX_BACKEND", raising=False)
    (tmp_path / "config.toml").write_text(text)


# --- config -----------------------------------------------------------------


def test_digest_defaults_are_off():
    cfg = DigestConfig()
    assert cfg.enabled is False
    assert cfg.channel == "telegram"
    assert cfg.chat_id == ""
    assert cfg.schedule == "0 21 * * *"
    assert RETRY_AFTER_S == 900.0


def test_example_config_loads_digest_disabled(monkeypatch):
    monkeypatch.delenv("MILYONUS_SANDBOX_BACKEND", raising=False)
    cfg = load_config(_ROOT / "docs" / "config.example.toml")
    assert cfg.digest.enabled is False
    assert cfg.digest.channel == "telegram"
    assert cfg.digest.chat_id == ""
    assert cfg.digest.schedule == "0 21 * * *"


def test_enabled_digest_requires_chat_id(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[digest]\nenabled = true\nchat_id = '   '\n")
    with pytest.raises(ConfigError, match="chat_id"):
        load_config(path)


def test_slack_chat_id_is_stripped(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[digest]\nenabled = true\nchannel = "slack"\nchat_id = " C1 "\n')
    cfg = load_config(path)
    assert cfg.digest.channel == "slack"
    assert cfg.digest.chat_id == "C1"


def test_every_night_schedule_is_accepted():
    cfg = DigestConfig(enabled=True, chat_id="1", schedule="every night")
    assert cfg.schedule == "every night"


def test_bad_schedule_is_not_echoed(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(f'[digest]\nschedule = "{_SECRET}-not-a-schedule"\n')
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert _SECRET not in str(caught.value)


def test_bad_channel_is_not_echoed(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(f'[digest]\nchannel = "{_SECRET}-channel"\n')
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert _SECRET not in str(caught.value)
    assert "telegram" in str(caught.value) or "slack" in str(caught.value)


def test_whatsapp_is_not_a_digest_channel(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[digest]\nchannel = "whatsapp"\n')
    with pytest.raises(ConfigError):
        load_config(path)


# --- consolidate then send --------------------------------------------------


async def test_run_digest_consolidates_and_sends_counts_only(tmp_path):
    pipe = _pipe(tmp_path)
    pipe.propose(_MEMORY, source_kind="user-direct")
    sender = FakeSender()
    delivery = await run_digest(pipe, sender, " 4242 ")
    assert delivery.chat_id == "4242"
    assert sender.messages[0].user_id == "4242"
    assert sender.messages[0].text == delivery.text
    assert delivery.text.startswith("Consolidation digest\n")
    assert "1 active" in delivery.text
    assert _MEMORY not in delivery.text
    assert pipe.store.get(pipe.store.active()[0].id).state == "active"
    assert pipe.store.verify_ledger() is True


async def test_empty_chat_does_not_consolidate(tmp_path):
    pipe = _pipe(tmp_path)
    item = pipe.propose(_MEMORY, source_kind="user-direct")
    sender = FakeSender()
    with pytest.raises(DigestError, match="chat_id"):
        await run_digest(pipe, sender, "  ")
    assert sender.messages == []
    assert pipe.store.get(item).state == "pending"


async def test_contradiction_ids_are_sent_without_the_text(tmp_path):
    pipe = _pipe(tmp_path)
    left = "kullanıcı toplantı istiyor kesinlikle"
    right = "kullanıcı toplantı istiyor değil kesinlikle"
    a = pipe.store.insert_candidate(left, trust_tier="T1", provenance=_prov())
    pipe.store.mark_active(a, verdict="ok", confirmations=1)
    b = pipe.store.insert_candidate(right, trust_tier="T1", provenance=_prov())
    pipe.store.mark_active(b, verdict="ok", confirmations=1)
    sender = FakeSender()
    delivery = await run_digest(pipe, sender, "9", contradiction_threshold=0.6)
    assert f"contradiction: {a} <-> {b}" in delivery.text or (
        f"contradiction: {b} <-> {a}" in delivery.text
    )
    assert left not in delivery.text
    assert right not in delivery.text
    assert delivery.text == format_digest(delivery.report)


def test_format_digest_lists_every_pair():
    report = ConsolidationReport(contradictions=[("a", "b"), ("c", "d")])
    text = format_digest(report)
    assert text.splitlines()[0] == "Consolidation digest"
    assert "contradiction: a <-> b" in text
    assert "contradiction: c <-> d" in text


# --- clock ------------------------------------------------------------------


async def test_disabled_tick_does_not_arm_or_consolidate(tmp_path):
    pipe = _pipe(tmp_path)
    item = pipe.propose(_MEMORY, source_kind="user-direct")
    sender = FakeSender()
    clock = DigestClock(tmp_path / "digest.json")
    result = await tick_digest(pipe, sender, DigestConfig(), clock, now=_ts(6, 1, 21))
    assert result is None
    assert sender.messages == []
    assert clock.armed_at is None
    assert not (tmp_path / "digest.json").exists()
    assert pipe.store.get(item).state == "pending"


async def test_first_check_arms_and_does_not_send(tmp_path):
    pipe = _pipe(tmp_path)
    item = pipe.propose(_MEMORY, source_kind="user-direct")
    sender = FakeSender()
    path = tmp_path / "digest.json"
    clock = DigestClock(path)
    result = await tick_digest(pipe, sender, _settings(), clock, now=_ts(6, 1, 21))
    assert result is None
    assert sender.messages == []
    assert pipe.store.get(item).state == "pending"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / "digest.json.tmp").exists()
    reloaded = DigestClock(path)
    assert reloaded.armed_at == clock.armed_at
    assert reloaded.last_run is None


async def test_later_check_sends_once_per_slot(tmp_path):
    pipe = _pipe(tmp_path)
    pipe.propose(_MEMORY, source_kind="user-direct")
    sender = FakeSender()
    clock = DigestClock(tmp_path / "digest.json")
    settings = _settings()
    assert await tick_digest(pipe, sender, settings, clock, now=_ts(6, 1, 20)) is None
    first = await tick_digest(pipe, sender, settings, clock, now=_ts(6, 1, 21))
    assert first is not None
    assert _MEMORY not in first.text
    again = await tick_digest(pipe, sender, settings, clock, now=_ts(6, 1, 21, 30))
    assert again is None
    assert len(sender.messages) == 1
    nxt = await tick_digest(pipe, sender, settings, clock, now=_ts(6, 2, 21))
    assert nxt is not None
    assert len(sender.messages) == 2


async def test_missed_nights_send_one_catch_up(tmp_path):
    pipe = _pipe(tmp_path)
    sender = FakeSender()
    path = tmp_path / "digest.json"
    clock = DigestClock(path)
    settings = _settings(schedule="every night")
    await tick_digest(pipe, sender, settings, clock, now=_ts(6, 1, 20))
    caught = await tick_digest(pipe, sender, settings, clock, now=_ts(6, 3, 10))
    assert caught is not None
    assert len(sender.messages) == 1
    # A restarted process reads the clock and does not send the same slot again.
    resumed = DigestClock(path)
    skipped = await tick_digest(pipe, sender, settings, resumed, now=_ts(6, 3, 10, 5))
    assert skipped is None
    nxt = await tick_digest(pipe, sender, settings, resumed, now=_ts(6, 3, 21))
    assert nxt is not None
    assert len(sender.messages) == 2


async def test_failed_send_retries_without_storing_the_error(tmp_path):
    pipe = _pipe(tmp_path)
    item = pipe.propose(_MEMORY, source_kind="user-direct")
    secret = f"https://api.telegram.org/bot{_BOT}/sendMessage"
    sender = FakeSender(fail_with=RuntimeError(secret))
    path = tmp_path / "digest.json"
    clock = DigestClock(path)
    clock.arm(_ts(6, 1, 20))
    due = _ts(6, 1, 21)
    with pytest.raises(RuntimeError):
        await tick_digest(pipe, sender, _settings(), clock, now=due)
    body = path.read_text(encoding="utf-8")
    assert _BOT not in body
    assert secret not in body
    assert _MEMORY not in body
    assert "RuntimeError" not in body
    assert pipe.store.get(item).state == "active"
    assert clock.retry_not_before == due + RETRY_AFTER_S
    held = await tick_digest(pipe, sender, _settings(), clock, now=due + RETRY_AFTER_S - 1)
    assert held is None
    assert sender.calls == 1
    # The next attempt is a new pass. The first failure's text was not delivered.
    sender.fail_with = None
    delivered = await tick_digest(pipe, sender, _settings(), clock, now=due + RETRY_AFTER_S)
    assert delivered is not None
    assert _BOT not in delivered.text
    assert _MEMORY not in delivered.text
    assert sender.calls == 2
    assert clock.retry_not_before is None


def test_clock_refuses_symlink_corrupt_json_and_non_numbers(tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "digest.json"
    link.symlink_to(target)
    with pytest.raises(DigestError, match="symlink"):
        DigestClock(link)

    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(DigestError, match="JSON"):
        DigestClock(bad)

    listed = tmp_path / "list.json"
    listed.write_text("[]", encoding="utf-8")
    with pytest.raises(DigestError, match="object"):
        DigestClock(listed)

    flagged = tmp_path / "bool.json"
    flagged.write_text(json.dumps({"armed_at": True}), encoding="utf-8")
    with pytest.raises(DigestError, match="number"):
        DigestClock(flagged)


def test_failure_label_is_the_type_name_only():
    assert failure_label(RuntimeError(f"bot {_BOT}")) == "RuntimeError"
    assert _BOT not in failure_label(RuntimeError(f"bot {_BOT}"))


async def test_loop_logs_the_type_and_not_the_token(tmp_path, caplog):
    pipe = _pipe(tmp_path)
    secret = f"bot {_BOT}"
    sender = FakeSender(fail_with=RuntimeError(secret))
    clock = DigestClock(tmp_path / "digest.json")
    clock.arm(_ts(6, 1, 20))

    async def _stop(_seconds: float) -> None:
        raise asyncio.CancelledError

    with (
        caplog.at_level(logging.WARNING, logger="milyonus.digest"),
        pytest.raises(asyncio.CancelledError),
    ):
        await run_digest_loop(
            pipe,
            sender,
            _settings(),
            clock,
            poll_seconds=30,
            now=lambda: _ts(6, 1, 21),
            sleep=_stop,
        )
    assert "digest send failed (RuntimeError)" in caplog.text
    assert _BOT not in caplog.text
    assert _BOT not in (tmp_path / "digest.json").read_text(encoding="utf-8")


# --- adapters (fake HTTP client) --------------------------------------------


async def test_telegram_send_is_one_post_and_not_a_poll(tmp_path, monkeypatch):
    _reset_client()
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    pipe = _pipe(tmp_path)
    pipe.propose(_MEMORY, source_kind="user-direct")
    sender = open_digest_sender("telegram")
    try:
        delivery = await run_digest(pipe, sender, "555")
    finally:
        await close_sender(sender)
    assert FakeClient.gets == []
    assert len(FakeClient.posts) == 1
    post = FakeClient.posts[0]
    assert post["url"] == "https://api.telegram.org/bottest-token/sendMessage"
    assert post["json"] == {"chat_id": "555", "text": delivery.text}
    assert _MEMORY not in post["json"]["text"]
    assert "test-token" not in post["json"]["text"]


async def test_slack_send_is_one_post_message(tmp_path, monkeypatch):
    _reset_client()
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    pipe = _pipe(tmp_path)
    sender = open_digest_sender("slack")
    try:
        delivery = await run_digest(pipe, sender, "C0123")
    finally:
        await close_sender(sender)
    assert FakeClient.gets == []
    assert len(FakeClient.posts) == 1
    post = FakeClient.posts[0]
    assert post["url"] == "https://slack.com/api/chat.postMessage"
    assert post["headers"]["Authorization"] == "Bearer xoxb-test"
    assert post["json"]["channel"] == "C0123"
    assert post["json"]["text"] == delivery.text


def test_missing_token_does_not_construct_a_client(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)

    def _boom(*_args, **_kwargs):
        raise AssertionError("client constructed")

    monkeypatch.setattr(httpx, "AsyncClient", _boom)
    with pytest.raises(DigestError, match="TELEGRAM_BOT_TOKEN"):
        open_digest_sender("telegram")
    with pytest.raises(DigestError, match="SLACK_BOT_TOKEN"):
        open_digest_sender("slack")
    with pytest.raises(DigestError, match="telegram or slack"):
        open_digest_sender("discord")


# --- CLI --------------------------------------------------------------------


def test_digest_help_lists_run_and_start():
    result = CliRunner().invoke(app, ["digest", "--help"])
    assert result.exit_code == 0
    assert "run" in result.output
    assert "start" in result.output
    run = CliRunner().invoke(app, ["digest", "run", "--help"])
    assert run.exit_code == 0
    assert "digest.enabled" in run.output
    assert "digest.chat_id" in run.output


def test_digest_run_posts_telegram_and_does_not_move_the_clock(tmp_path, monkeypatch):
    _reset_client()
    _home(
        tmp_path,
        monkeypatch,
        '[digest]\nenabled = true\nchannel = "telegram"\nchat_id = "4242"\n',
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    MemoryPipeline(MemoryStore()).propose(_MEMORY, source_kind="user-direct")
    result = CliRunner().invoke(app, ["digest", "run"])
    assert result.exit_code == 0, result.output
    assert "Consolidation digest" in result.output
    assert _MEMORY not in result.output
    assert "test-token" not in result.output
    assert len(FakeClient.posts) == 1
    assert FakeClient.posts[0]["json"]["chat_id"] == "4242"
    assert not (tmp_path / "digest.json").exists()
    assert MemoryStore().active()


def test_digest_run_posts_slack(tmp_path, monkeypatch):
    _reset_client()
    _home(
        tmp_path,
        monkeypatch,
        '[digest]\nenabled = true\nchannel = "slack"\nchat_id = "C9"\n',
    )
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    result = CliRunner().invoke(app, ["digest", "run"])
    assert result.exit_code == 0, result.output
    assert len(FakeClient.posts) == 1
    assert FakeClient.posts[0]["url"] == "https://slack.com/api/chat.postMessage"
    assert FakeClient.posts[0]["json"]["channel"] == "C9"
    assert FakeClient.gets == []


def test_digest_run_off_does_not_consolidate(tmp_path, monkeypatch):
    _reset_client()
    _home(tmp_path, monkeypatch, "[digest]\nenabled = false\n")
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    item = MemoryPipeline(MemoryStore()).propose(_MEMORY, source_kind="user-direct")
    result = CliRunner().invoke(app, ["digest", "run"])
    assert result.exit_code == 1
    assert "digest.enabled" in result.output
    assert FakeClient.posts == []
    assert MemoryStore().get(item).state == "pending"


def test_digest_run_missing_token_does_not_consolidate(tmp_path, monkeypatch):
    _reset_client()
    _home(
        tmp_path,
        monkeypatch,
        '[digest]\nenabled = true\nchannel = "telegram"\nchat_id = "4242"\n',
    )
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    item = MemoryPipeline(MemoryStore()).propose(_MEMORY, source_kind="user-direct")
    result = CliRunner().invoke(app, ["digest", "run"])
    assert result.exit_code == 1
    assert "TELEGRAM_BOT_TOKEN" in result.output
    assert FakeClient.posts == []
    assert MemoryStore().get(item).state == "pending"


def test_digest_run_send_failure_hides_the_token(tmp_path, monkeypatch):
    _reset_client()
    _home(
        tmp_path,
        monkeypatch,
        '[digest]\nenabled = true\nchannel = "telegram"\nchat_id = "4242"\n',
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", _BOT)
    monkeypatch.setattr(httpx, "AsyncClient", BoomClient)
    item = MemoryPipeline(MemoryStore()).propose(_MEMORY, source_kind="user-direct")
    result = CliRunner().invoke(app, ["digest", "run"])
    assert result.exit_code == 1
    assert "digest send failed (RuntimeError)" in result.output
    assert _BOT not in result.output
    assert "SUPERSECRETBOT" not in result.output
    # The pass already committed; the message was not delivered.
    assert MemoryStore().get(item).state == "active"
    assert not (tmp_path / "digest.json").exists()


def test_digest_start_off_and_bad_poll(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "[digest]\nenabled = false\n")
    off = CliRunner().invoke(app, ["digest", "start"])
    assert off.exit_code == 1
    assert "digest.enabled" in off.output
    poll = CliRunner().invoke(app, ["digest", "start", "--poll", "0"])
    assert poll.exit_code == 1
    assert "poll" in poll.output
