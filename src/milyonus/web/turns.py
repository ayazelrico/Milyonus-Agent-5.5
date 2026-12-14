"""One turn per web session, streamed from ``AgentLoop``.

The loop's ``on_text`` and ``on_tool`` sinks become ``text.delta`` and
``tool.call``. A provider wrapper emits ``usage`` only after ``Budget.record``,
because the loop records the event when it resumes the generator. Tool results
are timed around ``ToolRegistry.run``. ``approve`` follows ``RiskEngine`` for
that session only.

``POST /v1/approvals/{approval_id}`` calls ``submit_decision``. A ``confirm``
decision waits for that call. The TTL, and a pending row at process start,
deny the call.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from milyonus.config.loader import load_config
from milyonus.config.schema import MilyonusConfig
from milyonus.core.budget import Budget
from milyonus.core.loop import AgentLoop
from milyonus.core.store import SessionStore
from milyonus.memory.render import build_snapshot
from milyonus.memory.store import MemoryStore
from milyonus.observability.cost import cost_of
from milyonus.prompt.builder import build_system_prompt
from milyonus.providers.base import (
    CompletionRequest,
    Message,
    Provider,
    ProviderError,
    StreamEvent,
    ToolCall,
)
from milyonus.providers.router import build_provider
from milyonus.security.redact import redact
from milyonus.security.risk import RiskEngine
from milyonus.tools.registry import ToolRegistry
from milyonus.web.sse import args_preview, redact_value, result_preview
from milyonus.web.store import WebStore

# The loop returns this exact string when the budget stops the turn. It is not
# delivered through ``on_text``.
_BUDGET_NOTE = "(budget exhausted — task stopped here)"
APPROVAL_TTL_SECONDS = 300.0

_DECISIONS = frozenset({"allow", "deny", "allow_session"})


class TurnUnavailable(Exception):
    """The turn could not be prepared. No user message was stored."""


@dataclass(frozen=True, slots=True)
class TurnAccepted:
    turn_id: str


@dataclass(frozen=True, slots=True)
class TurnBusy:
    turn_id: str


@dataclass(slots=True)
class _Live:
    turn_id: str
    user_turn: int
    chunks: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    started: bool = False
    finished: bool = False


class _Observe:
    """Forward a provider stream and surface usage after the loop records it.

    ``yield`` suspends until ``AgentLoop`` has handled the event and asks for
    the next one. ``Budget.record`` runs in that gap, so ``on_usage`` sees the
    updated pressure.
    """

    def __init__(
        self,
        inner: Provider,
        on_usage: Callable[[Any], None],
        on_stop: Callable[[str | None], None],
    ) -> None:
        self._inner = inner
        self._on_usage = on_usage
        self._on_stop = on_stop
        self.name = inner.name
        self.model = inner.model

    async def stream(self, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        async for event in self._inner.stream(request):
            if event.kind == "done":
                self._on_stop(event.stop_reason)
            yield event
            if event.kind == "usage" and event.usage is not None:
                self._on_usage(event.usage)


class _TimedTools:
    """Registry view that emits ``tool.result`` only when ``run`` returns.

    Calls announced by ``on_tool`` run in that order. A denied or blocked call
    is skipped and does not produce ``tool.result``.
    """

    def __init__(self, inner: ToolRegistry, on_result: Callable[..., None]) -> None:
        self._inner = inner
        self._on_result = on_result
        self._queue: list[ToolCall] = []
        self._skip: set[str] = set()
        self._ran: set[str] = set()

    def reset(self) -> None:
        self._queue.clear()
        self._skip.clear()
        self._ran.clear()

    def announce(self, call: ToolCall) -> None:
        self._queue.append(call)

    def skip(self, call_id: str) -> None:
        self._skip.add(call_id)

    def get(self, name: str) -> Any:
        return self._inner.get(name)

    def schemas(self) -> list[Any]:
        return self._inner.schemas()

    async def run(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        call = self._take(name, args)
        started = time.perf_counter()
        content, is_error = await self._inner.run(name, args)
        duration_ms = int((time.perf_counter() - started) * 1000)
        self._on_result(call, content, is_error, duration_ms)
        return content, is_error

    def _take(self, name: str, args: dict[str, Any]) -> ToolCall:
        for call in self._queue:
            if call.id in self._skip or call.id in self._ran:
                continue
            self._ran.add(call.id)
            return call
        return ToolCall(id="", name=name, arguments=dict(args))


def default_tools(config: MilyonusConfig, workspace: Path) -> ToolRegistry:
    """File, shell, and web tools. MCP stays disconnected, so elicitation is declined."""
    from milyonus.tools.fs.tools import make_fs_tools
    from milyonus.tools.terminal.tools import make_shell_tool
    from milyonus.tools.web.tools import make_web_tools

    registry = ToolRegistry()
    for tool in make_fs_tools(workspace):
        registry.register(tool)
    registry.register(make_shell_tool(workspace, sandbox_backend=config.security.sandbox_backend))
    for tool in make_web_tools():
        registry.register(tool)
    return registry


class TurnRunner:
    """In-process turn state for one home directory.

    History, budget, risk grants, and the system prompt are per web session
    and live until this process exits. The prompt row is the snapshot taken
    when the session is first seen, so a restart does not rebuild it.
    """

    def __init__(
        self,
        *,
        provider: Provider | None = None,
        tools: ToolRegistry | None = None,
        config: MilyonusConfig | None = None,
        approval_ttl: float = APPROVAL_TTL_SECONDS,
        workspace: Path | None = None,
    ) -> None:
        self._provider_obj = provider
        self._tools_obj = tools
        self._config_obj = config
        self.approval_ttl = approval_ttl
        self._workspace = workspace
        self.sessions: SessionStore | None = None
        self.web: WebStore | None = None
        self.memory: MemoryStore | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self._histories: dict[str, list[Message]] = {}
        self._budgets: dict[str, Budget] = {}
        self._risks: dict[str, RiskEngine] = {}
        self._loops: dict[str, AgentLoop] = {}
        self._timed: dict[str, _TimedTools] = {}
        self._live: dict[str, _Live] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._subs: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}
        self._waiters: dict[str, asyncio.Future[bool]] = {}

    def bind(self, sessions: SessionStore) -> None:
        self.sessions = sessions
        self.web = WebStore(sessions.path)
        self.memory = MemoryStore(sessions.path)
        self.loop = asyncio.get_running_loop()
        self.thread = threading.current_thread()
        self.web.deny_pending_restart()

    async def aclose(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=1)
        self._close_stores()

    def _close_stores(self) -> None:
        if self.web is not None:
            self.web.close()
            self.web = None
        if self.memory is not None:
            self.memory.close()
            self.memory = None

    def note_session(self, session_id: str) -> None:
        """Freeze the system prompt when a session is created.

        A failure here does not fail session creation. The first turn tries
        again and reports ``internal`` if the prompt still cannot be built.
        """
        try:
            self._ensure_prompt(session_id)
        except Exception:
            return

    def budget_for(self, session_id: str) -> Budget | None:
        return self._budgets.get(session_id)

    def subscribe(self, session_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.setdefault(session_id, []).append(queue)

    def unsubscribe(self, session_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        subscribers = self._subs.get(session_id)
        if subscribers is None:
            return
        if queue in subscribers:
            subscribers.remove(queue)
        if not subscribers:
            self._subs.pop(session_id, None)

    def events_after(self, session_id: str, seq: int) -> list[dict[str, Any]]:
        assert self.web is not None
        events: list[dict[str, Any]] = []
        for row in self.web.events_after(session_id, seq):
            events.append(
                {"type": str(row["type"]), "payload": json.loads(str(row["payload_json"]))}
            )
        return events

    def is_running(self, session_id: str) -> bool:
        assert self.web is not None
        return self.web.running_turn_id(session_id) is not None

    def start_turn(self, session_id: str, text: str) -> TurnAccepted | TurnBusy:
        self._ensure_ready(session_id)
        assert self.web is not None and self.sessions is not None and self.loop is not None
        active = self.web.running_turn_id(session_id)
        if active is not None:
            return TurnBusy(active)
        user_turn = self._next_user_turn(session_id)
        self.sessions.append_message(session_id, turn=user_turn, role="user", content=text)
        self._histories[session_id].append(Message(role="user", content=text))
        turn_id = self._mint("t_")
        self.web.insert_turn(turn_id, session_id, user_turn)
        task = self.loop.create_task(self._run(session_id, turn_id, user_turn), name=turn_id)
        self._tasks[turn_id] = task
        return TurnAccepted(turn_id)

    def cancel_turn(self, session_id: str, turn_id: str) -> str:
        assert self.web is not None
        row = self.web.get_turn(turn_id)
        if row is None or str(row["session_id"]) != session_id:
            return "not_found"
        state = str(row["state"])
        if state == "done":
            return "not_running"
        if state == "cancelling":
            return "cancelling"
        self.web.set_state(turn_id, "cancelling")
        task = self._tasks.get(turn_id)
        if task is not None:
            task.cancel()
        return "cancelling"

    def submit_decision(self, approval_id: str, decision: str) -> str:
        """Resolve one pending approval. Safe to call from outside the server thread.

        Returns ``ok``, ``not_found``, ``decided``, ``irreversible``, or ``invalid``.
        ``irreversible`` leaves the row pending and the waiter blocked. A pending
        row at or past ``expires_at`` is denied (``by`` is ``timeout``) and
        reported as ``decided``, so a late allow cannot run the tool.
        """
        if self.loop is None or self.thread is None:
            raise RuntimeError("turn runner is not bound")
        if threading.current_thread() is self.thread:
            return self._submit_sync(approval_id, decision)
        future = asyncio.run_coroutine_threadsafe(
            self._submit_async(approval_id, decision), self.loop
        )
        return future.result(timeout=5)

    async def _submit_async(self, approval_id: str, decision: str) -> str:
        return self._submit_sync(approval_id, decision)

    def _submit_sync(self, approval_id: str, decision: str) -> str:
        assert self.web is not None
        if decision not in _DECISIONS:
            return "invalid"
        row = self.web.get_approval(approval_id)
        if row is None:
            return "not_found"
        if str(row["state"]) != "pending":
            return "decided"
        if time.time() >= float(row["expires_at"]):
            if self.web.decide_approval(approval_id, "deny", "timeout"):
                self._publish_decision(row, approval_id, "deny", "timeout")
            return "decided"
        session_id = str(row["session_id"])
        if decision == "allow_session":
            call = ToolCall(
                id=str(row["call_id"]),
                name=str(row["tool"]),
                arguments=json.loads(str(row["args_json"])),
            )
            granted = self._risks[session_id].grant_session(
                call, irreversible=bool(row["irreversible"])
            )
            if not granted:
                return "irreversible"
        if not self.web.decide_approval(approval_id, decision, "user"):
            return "decided"
        self._publish_decision(row, approval_id, decision, "user")
        return "ok"

    def _publish_decision(self, row: Any, approval_id: str, decision: str, by: str) -> None:
        """Store is already updated. Emit ``approval.resolved`` and wake the waiter."""
        self._emit(
            str(row["session_id"]),
            str(row["turn_id"]),
            "approval.resolved",
            {"approval_id": approval_id, "decision": decision, "by": by},
        )
        waiter = self._waiters.get(approval_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(decision in {"allow", "allow_session"})

    def _ensure_ready(self, session_id: str) -> None:
        try:
            if session_id not in self._histories:
                self._histories[session_id] = self._rebuild(session_id)
            if session_id in self._loops:
                return
            prompt = self._ensure_prompt(session_id)
            config = self._config()
            budget = Budget(
                max_iterations=50,
                max_tokens=config.provider.max_output_tokens * 200,
            )
            self._budgets[session_id] = budget
            self._risks[session_id] = RiskEngine()
            timed = _TimedTools(
                self._tools(),
                lambda call, content, is_error, duration_ms: self._on_tool_result(
                    session_id, call, content, is_error, duration_ms
                ),
            )
            self._timed[session_id] = timed
            observer = _Observe(
                self._provider(),
                lambda usage: self._on_usage(session_id, usage),
                lambda stop: self._on_stop(session_id, stop),
            )

            async def on_text(chunk: str) -> None:
                live = self._live[session_id]
                live.chunks.append(chunk)
                self._emit(session_id, live.turn_id, "text.delta", {"text": chunk})

            async def on_tool(call: ToolCall) -> None:
                timed.announce(call)
                live = self._live[session_id]
                tool = self._tools().get(call.name)
                declared = tool.risk if tool is not None else "danger"
                self._emit(
                    session_id,
                    live.turn_id,
                    "tool.call",
                    {
                        "call_id": call.id,
                        "name": call.name,
                        "args_preview": args_preview(call.arguments),
                        "risk": declared,
                    },
                )

            async def approve(call: ToolCall, risk: str) -> bool:
                return await self._approve(session_id, call, risk)

            self._loops[session_id] = AgentLoop(
                provider=observer,
                tools=timed,  # type: ignore[arg-type]
                system_prompt=prompt,
                budget=budget,
                approve=approve,
                on_text=on_text,
                on_tool=on_tool,
                max_output_tokens=config.provider.max_output_tokens,
            )
        except TurnUnavailable:
            raise
        except Exception as exc:
            raise TurnUnavailable from exc

    async def _run(self, session_id: str, turn_id: str, user_turn: int) -> None:
        live = _Live(turn_id=turn_id, user_turn=user_turn)
        self._live[session_id] = live
        self._timed[session_id].reset()
        try:
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                self._finish_cancel(session_id, live)
                return
            if self._state(turn_id) == "cancelling":
                self._finish_cancel(session_id, live)
                return
            self._emit(session_id, turn_id, "turn.started", {"session_id": session_id})
            live.started = True
            try:
                answer = await self._loops[session_id].run_turn(self._histories[session_id])
            except asyncio.CancelledError:
                self._finish_cancel(session_id, live)
                return
            except ProviderError as exc:
                self._finish_provider_error(session_id, live, redact(str(exc)))
                return
            except Exception:
                self._finish_provider_error(session_id, live, "provider request failed")
                return
            if self._state(turn_id) == "cancelling":
                self._finish_cancel(session_id, live, text=answer)
                return
            stop = "budget" if answer == _BUDGET_NOTE else (live.stop_reason or "end_turn")
            self._finish_ok(session_id, live, answer, stop)
        finally:
            if not live.finished:
                self._finish_provider_error(session_id, live, "provider request failed")
            self._live.pop(session_id, None)
            self._tasks.pop(turn_id, None)

    async def _approve(self, session_id: str, call: ToolCall, risk: str) -> bool:
        decision, reason, findings = self._risks[session_id].classify(call, risk)
        if decision == "auto":
            return True
        if decision == "block":
            self._timed[session_id].skip(call.id)
            live = self._live[session_id]
            self._emit(
                session_id,
                live.turn_id,
                "error",
                {
                    "code": "tool_blocked",
                    "message": reason,
                    "retryable": False,
                    "call_id": call.id,
                },
            )
            return False
        allowed = await self._confirm(session_id, call, risk, reason, findings)
        if not allowed:
            self._timed[session_id].skip(call.id)
        return allowed

    async def _confirm(
        self,
        session_id: str,
        call: ToolCall,
        risk: str,
        reason: str,
        findings: list[Any],
    ) -> bool:
        assert self.web is not None and self.loop is not None
        live = self._live[session_id]
        approval_id = self._mint("a_")
        created = time.time()
        expires = created + self.approval_ttl
        irreversible = self._risks[session_id]._is_irreversible(call)
        self.web.insert_approval(
            approval_id,
            session_id=session_id,
            turn_id=live.turn_id,
            call_id=call.id,
            tool=call.name,
            args_json=json.dumps(call.arguments, ensure_ascii=False),
            risk=risk,
            reason=reason,
            irreversible=irreversible,
            created_at=created,
            expires_at=expires,
        )
        self._emit(
            session_id,
            live.turn_id,
            "approval.required",
            {
                "approval_id": approval_id,
                "call_id": call.id,
                "name": call.name,
                "args": redact_value(call.arguments),
                "risk": risk,
                "reason": reason,
                "findings": [
                    {"signal": item.signal, "severity": item.severity, "detail": item.detail}
                    for item in findings
                ],
                "irreversible": irreversible,
                "expires_at": expires,
            },
        )
        waiter: asyncio.Future[bool] = self.loop.create_future()
        self._waiters[approval_id] = waiter
        timeout = max(0.0, expires - time.time())
        try:
            return await asyncio.wait_for(waiter, timeout)
        except TimeoutError:
            if self.web.decide_approval(approval_id, "deny", "timeout"):
                self._emit(
                    session_id,
                    live.turn_id,
                    "approval.resolved",
                    {"approval_id": approval_id, "decision": "deny", "by": "timeout"},
                )
            return False
        finally:
            self._waiters.pop(approval_id, None)

    def _on_usage(self, session_id: str, usage: Any) -> None:
        live = self._live.get(session_id)
        budget = self._budgets.get(session_id)
        if live is None or budget is None:
            return
        cost = cost_of(self._provider().model, usage.input_tokens, usage.output_tokens)
        self._emit(
            session_id,
            live.turn_id,
            "usage",
            {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": cost.usd,
                "cost_estimated": cost.estimated,
                "pressure": budget.pressure(),
            },
        )

    def _on_stop(self, session_id: str, stop: str | None) -> None:
        live = self._live.get(session_id)
        if live is not None:
            live.stop_reason = stop

    def _on_tool_result(
        self,
        session_id: str,
        call: ToolCall,
        content: str,
        is_error: bool,
        duration_ms: int,
    ) -> None:
        live = self._live.get(session_id)
        if live is None:
            return
        preview, truncated = result_preview(content)
        self._emit(
            session_id,
            live.turn_id,
            "tool.result",
            {
                "call_id": call.id,
                "ok": not is_error,
                "duration_ms": duration_ms,
                "preview": preview,
                "truncated": truncated,
                "full_ref": None,
            },
        )

    def _finish_ok(self, session_id: str, live: _Live, answer: str, stop: str) -> None:
        if live.finished:
            return
        live.finished = True
        message_id = self._store_assistant(session_id, live.user_turn, answer)
        assert self.web is not None
        self.web.finish_turn(live.turn_id, stop, message_id)
        self._emit(
            session_id,
            live.turn_id,
            "turn.completed",
            {"stop_reason": stop, "message_id": message_id},
        )

    def _finish_cancel(self, session_id: str, live: _Live, text: str | None = None) -> None:
        if live.finished:
            return
        live.finished = True
        if not live.started:
            self._emit(session_id, live.turn_id, "turn.started", {"session_id": session_id})
            live.started = True
        self._deny_outstanding(session_id, live.turn_id)
        stored = "".join(live.chunks) if text is None else text
        self._note_partial_history(session_id, stored)
        message_id = self._store_assistant(session_id, live.user_turn, stored)
        assert self.web is not None
        self.web.finish_turn(live.turn_id, "cancelled", message_id)
        self._emit(
            session_id,
            live.turn_id,
            "turn.completed",
            {"stop_reason": "cancelled", "message_id": message_id},
        )

    def _finish_provider_error(self, session_id: str, live: _Live, message: str) -> None:
        if live.finished:
            return
        live.finished = True
        if not live.started:
            self._emit(session_id, live.turn_id, "turn.started", {"session_id": session_id})
            live.started = True
        self._deny_outstanding(session_id, live.turn_id)
        shown = message if message else "provider request failed"
        self._emit(
            session_id,
            live.turn_id,
            "error",
            {"code": "provider", "message": shown, "retryable": True, "call_id": None},
        )
        assert self.web is not None
        self.web.finish_turn(live.turn_id, "error", None)
        self._emit(
            session_id,
            live.turn_id,
            "turn.completed",
            {"stop_reason": "error", "message_id": None},
        )

    def _deny_outstanding(self, session_id: str, turn_id: str) -> None:
        """A cancelled or failed turn denies approvals that were still waiting.

        ``by`` is ``user`` because the operator stopped the turn. The contract's
        other values are ``timeout`` and ``restart``.
        """
        assert self.web is not None
        for row in self.web.pending_for_turn(turn_id):
            approval_id = str(row["id"])
            if not self.web.decide_approval(approval_id, "deny", "user"):
                continue
            self._emit(
                session_id,
                turn_id,
                "approval.resolved",
                {"approval_id": approval_id, "decision": "deny", "by": "user"},
            )

    def _note_partial_history(self, session_id: str, text: str) -> None:
        history = self._histories.get(session_id)
        if history is None:
            return
        if history and history[-1].role == "assistant":
            return
        history.append(Message(role="assistant", content=text))

    def _store_assistant(self, session_id: str, user_turn: int, content: str) -> str:
        assert self.sessions is not None
        return self.sessions.append_message(
            session_id, turn=user_turn + 1, role="assistant", content=content
        )

    def _emit(self, session_id: str, turn_id: str, event_type: str, fields: dict[str, Any]) -> None:
        assert self.web is not None
        payload = self.web.append_event(session_id, turn_id, event_type, fields)
        event = {"type": event_type, "payload": payload}
        for queue in list(self._subs.get(session_id, ())):
            queue.put_nowait(event)

    def _ensure_prompt(self, session_id: str) -> str:
        assert self.web is not None and self.memory is not None
        existing = self.web.get_prompt(session_id)
        if existing is not None:
            return existing
        snapshot = build_snapshot(self.memory, config=self._config().memory, user_ref="local")
        prompt = build_system_prompt(memory=snapshot)
        self.web.save_prompt(session_id, prompt)
        return prompt

    def _rebuild(self, session_id: str) -> list[Message]:
        assert self.sessions is not None
        messages: list[Message] = []
        for row in self.sessions.history(session_id):
            role = str(row["role"])
            if role not in {"user", "assistant"}:
                continue
            messages.append(Message(role=role, content=str(row["content"] or "")))  # type: ignore[arg-type]
        return messages

    def _next_user_turn(self, session_id: str) -> int:
        assert self.sessions is not None
        rows = self.sessions.history(session_id)
        if not rows:
            return 0
        return max(int(row["turn"]) for row in rows) + 1

    def _config(self) -> MilyonusConfig:
        if self._config_obj is None:
            self._config_obj = load_config()
        return self._config_obj

    def _provider(self) -> Provider:
        if self._provider_obj is None:
            self._provider_obj = build_provider(self._config().provider)
        return self._provider_obj

    def _tools(self) -> ToolRegistry:
        if self._tools_obj is None:
            workspace = self._workspace if self._workspace is not None else Path.cwd()
            self._tools_obj = default_tools(self._config(), workspace)
        return self._tools_obj

    def _state(self, turn_id: str) -> str | None:
        assert self.web is not None
        return self.web.turn_state(turn_id)

    def _mint(self, prefix: str) -> str:
        assert self.web is not None
        for _ in range(5):
            value = f"{prefix}{uuid.uuid4().hex[:12]}"
            if prefix == "t_" and self.web.get_turn(value) is None:
                return value
            if prefix == "a_" and self.web.get_approval(value) is None:
                return value
        raise RuntimeError("could not mint an id")
