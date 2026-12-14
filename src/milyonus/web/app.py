"""FastAPI app for the local session API and one streamed turn per session.

Routes: ``GET /`` (the chat page), ``GET /chat.css``, ``GET /chat.js``,
``GET`` and ``POST /v1/sessions``, ``GET /v1/sessions/{id}``,
``POST /v1/sessions/{id}/messages``, ``GET /v1/sessions/{id}/stream``, and
``POST /v1/sessions/{id}/cancel``, ``POST /v1/approvals/{approval_id}``,
``GET /v1/memory``, ``GET /v1/memory/{id}/why``,
``POST /v1/memory/revoke/preview``, ``POST /v1/memory/revoke``, and
``POST /v1/memory/{id}/reaffirm``. The chat page is not a ``/v1`` route and
does not call revoke or reaffirm. Web reaffirm is the weak signal. A T0 row
is refused. A reaffirm inside the configured interval does not write.

The session store and the memory store are opened in the lifespan, on the
thread that serves requests, and closed when that process stops. One worker.
Neither connection is handed to a thread pool. The event stream is an ASGI
response: the gate does not buffer the body.

Host, origin, and bearer checks use the memory MCP HTTP helpers. A failed
check does not run the route. Error bodies are ``{"error", "message"}`` and
do not copy the bearer token, ``Host``, or ``Origin``.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response, StreamingResponse

from milyonus.config.loader import ConfigError, load_config
from milyonus.config.schema import MemoryConfig
from milyonus.core.store import SessionRow, SessionStore
from milyonus.mcp.http_server import (
    bearer_credential,
    canonical_origin,
    host_header_allowed,
    tokens_match,
)
from milyonus.memory.model import MemoryState
from milyonus.memory.store import MemoryStore
from milyonus.web.memory import STATES as _MEMORY_STATES
from milyonus.web.memory import (
    MemoryRefusal,
    list_memory,
    preview_source,
    reaffirm_memory,
    revoke_source,
    why_memory,
)
from milyonus.web.runtime import WebBindError, check_token
from milyonus.web.sse import format_sse
from milyonus.web.turns import TurnAccepted, TurnBusy, TurnRunner, TurnUnavailable

_JSON = "application/json; charset=utf-8"
_STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()
_CSP = (
    "default-src 'none'; "
    "style-src 'self'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
_MAX_TITLE = 200
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 50
_SESSION_ITEM = re.compile(r"^/v1/sessions/([^/]+)$")
_LIMIT_TEXT = re.compile(r"[0-9]{1,4}")
_ALLOW_HEADERS = "Authorization, Content-Type"
_AUTH_REALM = 'Bearer realm="milyonus-web"'

_MSG_BAD_HOST = "host is not loopback"
_MSG_ORIGIN = "origin is not an http loopback origin"
_MSG_UNAUTHORIZED = "missing or wrong bearer token"
_MSG_NO_SESSION = "no such session"
_MSG_NOT_FOUND = "not found"
_MSG_INVALID_JSON = "body is not a json object"
_MSG_UNKNOWN_FIELD = "unknown field"
_MSG_INVALID_FIELD = "invalid field"
_MSG_MEDIA = "content type is not json"
_MSG_METHOD = "method not allowed"
_MSG_DUP = "duplicated header"
_MSG_INTERNAL = "internal error"
_MSG_TURN_ACTIVE = "a turn is already running"
_MSG_NOT_RUNNING = "turn is not running"
_MSG_NO_TURN = "no such turn"
_MSG_NO_APPROVAL = "no such approval"
_MSG_NO_MEMORY = "no such memory"
_MSG_ALREADY_DECIDED = "approval already decided"
_MSG_IRREVERSIBLE = "session grant refused"
_CURSOR = re.compile(r"^[0-9]+$")
_CURSOR_MAX = 2**63 - 1
_PAGE_TEXT = re.compile(r"[0-9]{1,19}")
_MESSAGES = re.compile(r"^/v1/sessions/([^/]+)/messages$")
_STREAM = re.compile(r"^/v1/sessions/([^/]+)/stream$")
_CANCEL = re.compile(r"^/v1/sessions/([^/]+)/cancel$")
_APPROVAL = re.compile(r"^/v1/approvals/([^/]+)$")
_MEMORY_WHY = re.compile(r"^/v1/memory/([^/]+)/why$")
_REAFFIRM = re.compile(r"^/v1/memory/([^/]+)/reaffirm$")
_REVOKE = "/v1/memory/revoke"
_REVOKE_PREVIEW = "/v1/memory/revoke/preview"
_DECISIONS = frozenset({"allow", "deny", "allow_session"})


class _DupHeader(Exception):
    """The same header was sent more than once."""


def _ui_file(name: str, media_type: str) -> Response:
    """Return one chat-page file. ``name`` is not taken from the request."""
    path = (_STATIC_DIR / name).resolve()
    if path.parent != _STATIC_DIR or not path.is_file():
        return _error(500, "internal", _MSG_INTERNAL)
    response = Response(content=path.read_bytes(), media_type=media_type)
    response.headers["Content-Security-Policy"] = _CSP
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _json_response(status: int, payload: dict[str, Any]) -> Response:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return Response(content=body, status_code=status, media_type=_JSON)


def _error(status: int, code: str, message: str) -> Response:
    return _json_response(status, {"error": code, "message": message})


def _one(headers: Any, name: str) -> str | None:
    values = headers.getlist(name)
    if not values:
        return None
    if len(values) != 1:
        raise _DupHeader
    return values[0]


def _is_json_content_type(value: str | None) -> bool:
    if value is None:
        return False
    parts = [part.strip() for part in value.split(";")]
    if not parts or parts[0].lower() != "application/json":
        return False
    for param in parts[1:]:
        if not param:
            continue
        key, separator, rest = param.partition("=")
        if not separator:
            continue
        if key.strip().lower() == "charset" and rest.strip().strip('"').lower() not in {
            "utf-8",
            "utf8",
        }:
            return False
    return True


def _route_methods(path: str) -> str | None:
    """Methods a route actually implements, without ``OPTIONS``."""
    if path == "/v1/sessions":
        return "GET, POST"
    if path in {_REVOKE, _REVOKE_PREVIEW} or _REAFFIRM.match(path):
        return "POST"
    if _MESSAGES.match(path) or _CANCEL.match(path) or _APPROVAL.match(path):
        return "POST"
    if _STREAM.match(path) or _SESSION_ITEM.match(path):
        return "GET"
    if path == "/v1/memory" or _MEMORY_WHY.match(path):
        return "GET"
    return None


def _unknown_query(request: Request, allowed: frozenset[str]) -> Response | None:
    for key in request.query_params:
        if key not in allowed:
            return _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    for key in allowed:
        if len(request.query_params.getlist(key)) > 1:
            return _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return None


def _parse_limit(raw: str) -> int | None:
    if _LIMIT_TEXT.fullmatch(raw) is None:
        return None
    value = int(raw)
    if value < 1 or value > _MAX_LIMIT:
        return None
    return value


def _public_session(row: SessionRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "channel": row.channel,
        "user_ref": row.user_ref,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "title": row.title,
        "parent_id": row.parent_id,
    }


def _public_message(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "turn": row["turn"],
        "role": row["role"],
        "content": row["content"],
        "tool_json": row["tool_json"],
        "created_at": row["created_at"],
    }


def _parse_cursor(raw: str) -> int | None:
    if _CURSOR.fullmatch(raw) is None:
        return None
    value = int(raw)
    if value > _CURSOR_MAX:
        return None
    return value


def _parse_page(raw: str) -> int | None:
    if _PAGE_TEXT.fullmatch(raw) is None:
        return None
    value = int(raw)
    if value < 1 or value > _CURSOR_MAX:
        return None
    return value


def _runner(request: Request) -> TurnRunner:
    runner = request.app.state.runner
    if not isinstance(runner, TurnRunner):
        raise RuntimeError("turn runner is not open")
    return runner


def _store(request: Request) -> SessionStore:
    store = request.app.state.sessions
    if not isinstance(store, SessionStore):
        raise RuntimeError("session store is not open")
    return store


def _memory_store(request: Request) -> MemoryStore:
    store = request.app.state.memory
    if not isinstance(store, MemoryStore):
        raise RuntimeError("memory store is not open")
    return store


def _memory_config(request: Request) -> MemoryConfig:
    config = request.app.state.memory_config
    if not isinstance(config, MemoryConfig):
        raise RuntimeError("memory config is not loaded")
    return config


def _title(body: dict[str, Any]) -> tuple[str | None, Response | None]:
    if "title" not in body or body["title"] is None:
        return None, None
    value = body["title"]
    if not isinstance(value, str):
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    stripped = value.strip()
    if stripped == "":
        return None, None
    if len(stripped) > _MAX_TITLE:
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return stripped, None


async def _list_sessions(request: Request) -> Response:
    bad = _unknown_query(request, frozenset({"limit"}))
    if bad is not None:
        return bad
    values = request.query_params.getlist("limit")
    if not values:
        limit = _DEFAULT_LIMIT
    else:
        parsed = _parse_limit(values[0])
        if parsed is None:
            return _error(400, "invalid_field", _MSG_INVALID_FIELD)
        limit = parsed
    rows = _store(request).list_sessions(limit=limit, channel="web")
    return _json_response(200, {"sessions": [_public_session(row) for row in rows]})


async def _create_session(request: Request) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    raw = await request.body()
    try:
        parsed = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return _error(400, "invalid_json", _MSG_INVALID_JSON)
    if not isinstance(parsed, dict):
        return _error(400, "invalid_json", _MSG_INVALID_JSON)
    if any(key != "title" for key in parsed):
        return _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    title, title_error = _title(parsed)
    if title_error is not None:
        return title_error
    sid = _store(request).create_session("web", user_ref="local", title=title)
    runner = request.app.state.runner
    if isinstance(runner, TurnRunner):
        runner.note_session(sid)
    return _json_response(201, {"id": sid})


async def _read_session(request: Request, session_id: str) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    store = _store(request)
    row = store.get_session(session_id)
    if row is None or row.channel != "web":
        return _error(404, "not_found", _MSG_NO_SESSION)
    payload = _public_session(row)
    payload["messages"] = [_public_message(message) for message in store.history(row.id)]
    return _json_response(200, payload)


def _web_session(request: Request, session_id: str) -> Response | None:
    row = _store(request).get_session(session_id)
    if row is None or row.channel != "web":
        return _error(404, "not_found", _MSG_NO_SESSION)
    return None


async def _read_object(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
    raw = await request.body()
    try:
        parsed = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, _error(400, "invalid_json", _MSG_INVALID_JSON)
    if not isinstance(parsed, dict):
        return None, _error(400, "invalid_json", _MSG_INVALID_JSON)
    return parsed, None


def _message_text(body: dict[str, Any]) -> tuple[str | None, Response | None]:
    if any(key != "text" for key in body):
        return None, _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    value = body.get("text")
    if not isinstance(value, str) or value.strip() == "":
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return value.strip(), None


def _approval_decision(body: dict[str, Any]) -> tuple[str | None, Response | None]:
    if any(key != "decision" for key in body):
        return None, _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    value = body.get("decision")
    if not isinstance(value, str) or value not in _DECISIONS:
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return value, None


def _cancel_id(body: dict[str, Any]) -> tuple[str | None, Response | None]:
    if any(key != "turn_id" for key in body):
        return None, _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    value = body.get("turn_id")
    if not isinstance(value, str) or value.strip() == "":
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return value, None


def _stream_cursor(request: Request) -> tuple[int | None, Response | None]:
    bad = _unknown_query(request, frozenset({"from"}))
    if bad is not None:
        return None, bad
    headers = request.headers.getlist("last-event-id")
    if len(headers) > 1:
        return None, _error(400, "invalid_field", _MSG_DUP)
    if len(headers) == 1:
        parsed = _parse_cursor(headers[0])
        if parsed is None:
            return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
        return parsed, None
    values = request.query_params.getlist("from")
    if not values:
        return 0, None
    parsed = _parse_cursor(values[0])
    if parsed is None:
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return parsed, None


async def _post_message(request: Request, session_id: str) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    missing = _web_session(request, session_id)
    if missing is not None:
        return missing
    body, body_error = await _read_object(request)
    if body_error is not None:
        return body_error
    assert body is not None
    text, text_error = _message_text(body)
    if text_error is not None:
        return text_error
    assert text is not None
    try:
        result = _runner(request).start_turn(session_id, text)
    except TurnUnavailable:
        return _error(500, "internal", _MSG_INTERNAL)
    if isinstance(result, TurnBusy):
        return _json_response(
            409,
            {"error": "turn_active", "message": _MSG_TURN_ACTIVE, "turn_id": result.turn_id},
        )
    assert isinstance(result, TurnAccepted)
    return _json_response(202, {"turn_id": result.turn_id})


async def _cancel_turn(request: Request, session_id: str) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    missing = _web_session(request, session_id)
    if missing is not None:
        return missing
    body, body_error = await _read_object(request)
    if body_error is not None:
        return body_error
    assert body is not None
    turn_id, turn_error = _cancel_id(body)
    if turn_error is not None:
        return turn_error
    assert turn_id is not None
    outcome = _runner(request).cancel_turn(session_id, turn_id)
    if outcome == "not_found":
        return _error(404, "not_found", _MSG_NO_TURN)
    if outcome == "not_running":
        return _error(409, "not_running", _MSG_NOT_RUNNING)
    return _json_response(202, {"turn_id": turn_id, "status": "cancelling"})


async def _decide_approval(request: Request, approval_id: str) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    body, body_error = await _read_object(request)
    if body_error is not None:
        return body_error
    assert body is not None
    decision, decision_error = _approval_decision(body)
    if decision_error is not None:
        return decision_error
    assert decision is not None
    outcome = _runner(request).submit_decision(approval_id, decision)
    if outcome == "not_found":
        return _error(404, "not_found", _MSG_NO_APPROVAL)
    if outcome == "decided":
        return _error(409, "already_decided", _MSG_ALREADY_DECIDED)
    if outcome == "irreversible":
        return _error(409, "irreversible", _MSG_IRREVERSIBLE)
    if outcome != "ok":
        return _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return _json_response(200, {"approval_id": approval_id, "decision": decision, "by": "user"})


async def _event_stream(runner: TurnRunner, session_id: str, cursor: int) -> AsyncIterator[str]:
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    runner.subscribe(session_id, queue)
    try:
        last = cursor
        cached = runner.events_after(session_id, last)
        running = runner.is_running(session_id)
        for event in cached:
            last = int(event["payload"]["seq"])
            yield format_sse(event["type"], event["payload"])
        if not running:
            return
        while True:
            event = await queue.get()
            seq = int(event["payload"]["seq"])
            if seq <= last:
                continue
            last = seq
            yield format_sse(event["type"], event["payload"])
            if event["type"] == "turn.completed":
                return
    finally:
        runner.unsubscribe(session_id, queue)


async def _stream(request: Request, session_id: str) -> Response:
    missing = _web_session(request, session_id)
    if missing is not None:
        return missing
    cursor, cursor_error = _stream_cursor(request)
    if cursor_error is not None:
        return cursor_error
    assert cursor is not None
    runner = _runner(request)
    return StreamingResponse(
        _event_stream(runner, session_id, cursor),
        media_type="text/event-stream",
    )


async def _list_memory(request: Request) -> Response:
    bad = _unknown_query(request, frozenset({"state", "page"}))
    if bad is not None:
        return bad
    states = request.query_params.getlist("state")
    if len(states) != 1 or states[0] not in _MEMORY_STATES:
        return _error(400, "invalid_field", _MSG_INVALID_FIELD)
    pages = request.query_params.getlist("page")
    if not pages:
        page = 1
    else:
        parsed = _parse_page(pages[0])
        if parsed is None:
            return _error(400, "invalid_field", _MSG_INVALID_FIELD)
        page = parsed
    try:
        store = _memory_store(request)
        config = _memory_config(request)
    except RuntimeError:
        return _error(500, "internal", _MSG_INTERNAL)
    state = cast(MemoryState, states[0])
    return _json_response(200, list_memory(store, config, state=state, page=page, now=time.time()))


async def _why(request: Request, memory_id: str) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    try:
        store = _memory_store(request)
        config = _memory_config(request)
    except RuntimeError:
        return _error(500, "internal", _MSG_INTERNAL)
    document = why_memory(store, config, memory_id, now=time.time())
    if document is None:
        return _error(404, "not_found", _MSG_NO_MEMORY)
    return _json_response(200, document)


def _source_uri(body: dict[str, Any]) -> tuple[str | None, Response | None]:
    """The exact string ``preview_revoke`` matches, after a non-empty strip."""
    if any(key != "source_uri" for key in body):
        return None, _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    value = body.get("source_uri")
    if not isinstance(value, str) or value.strip() == "":
        return None, _error(400, "invalid_field", _MSG_INVALID_FIELD)
    return value.strip(), None


async def _revoke(request: Request, *, preview: bool) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    body, body_error = await _read_object(request)
    if body_error is not None:
        return body_error
    assert body is not None
    source, source_error = _source_uri(body)
    if source_error is not None:
        return source_error
    assert source is not None
    try:
        store = _memory_store(request)
    except RuntimeError:
        return _error(500, "internal", _MSG_INTERNAL)
    if preview:
        return _json_response(200, preview_source(store, source))
    return _json_response(200, revoke_source(store, source))


def _refusal(result: MemoryRefusal) -> Response:
    if result.retry_after_seconds is None:
        return _error(result.status, result.code, result.message)
    return _json_response(
        result.status,
        {
            "error": result.code,
            "message": result.message,
            "retry_after_seconds": result.retry_after_seconds,
        },
    )


async def _reaffirm(request: Request, memory_id: str) -> Response:
    bad = _unknown_query(request, frozenset())
    if bad is not None:
        return bad
    body, body_error = await _read_object(request)
    if body_error is not None:
        return body_error
    assert body is not None
    if body:
        return _error(400, "unknown_field", _MSG_UNKNOWN_FIELD)
    try:
        store = _memory_store(request)
        config = _memory_config(request)
    except RuntimeError:
        return _error(500, "internal", _MSG_INTERNAL)
    result = reaffirm_memory(store, config, memory_id)
    if isinstance(result, MemoryRefusal):
        return _refusal(result)
    return _json_response(200, result)


def _authorize(request: Request) -> tuple[Response | None, str | None]:
    """Return ``(response, cors_origin)``.

    ``response`` is set when the route must not run. ``cors_origin`` is the
    canonical loopback origin to echo, or ``None`` when ``Origin`` was absent
    or rejected. A rejected origin is not returned and is not copied.
    """
    host = _one(request.headers, "host")
    origin_raw = _one(request.headers, "origin")
    authorization = _one(request.headers, "authorization")
    content_type = _one(request.headers, "content-type")

    port = request.app.state.listen_port
    if not host_header_allowed(host, port):
        return _error(421, "bad_host", _MSG_BAD_HOST), None

    cors_origin: str | None = None
    if origin_raw is not None:
        cors_origin = canonical_origin(origin_raw)
        if cors_origin is None:
            return _error(403, "origin", _MSG_ORIGIN), None

    path = request.url.path
    if request.method == "OPTIONS" and path.startswith("/v1/"):
        # Browser preflight does not send Authorization. The memory MCP HTTP
        # listener makes the same exception. A missing Origin is not a
        # preflight (curl); that request is 405 on a known route.
        methods = _route_methods(path)
        if cors_origin is None:
            if methods is None:
                return _error(404, "not_found", _MSG_NOT_FOUND), None
            response = _error(405, "invalid_field", _MSG_METHOD)
            response.headers["Allow"] = methods
            return response, None
        if methods is None:
            return _error(404, "not_found", _MSG_NOT_FOUND), cors_origin
        response = Response(status_code=204)
        response.headers["Access-Control-Allow-Methods"] = f"{methods}, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = _ALLOW_HEADERS
        response.headers["Access-Control-Max-Age"] = "600"
        return response, cors_origin

    if path.startswith("/v1/") and not tokens_match(
        bearer_credential(authorization) or "", request.app.state.token
    ):
        response = _error(401, "unauthorized", _MSG_UNAUTHORIZED)
        response.headers["WWW-Authenticate"] = _AUTH_REALM
        return response, cors_origin

    if (
        request.method == "POST"
        and path.startswith("/v1/")
        and not _is_json_content_type(content_type)
    ):
        return _error(415, "unsupported_media_type", _MSG_MEDIA), cors_origin

    return None, cors_origin


def _stamp(response: Response, origin: str | None) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Server"] = "milyonus-web"
    if origin is not None:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    return response


def create_app(
    *,
    token: str,
    listen_port: int,
    db_path: Path | None = None,
    runner: TurnRunner | None = None,
) -> FastAPI:
    """Build the app. The store opens when the lifespan starts, not here.

    ``listen_port`` is the port from ``getsockname`` after a loopback bind.
    ``token`` must already meet ``require_token``. ``db_path`` ``None`` opens
    the current home (``MILYONUS_HOME`` or ``~/.milyonus``) at startup.
    """
    checked = check_token(token)
    if (
        isinstance(listen_port, bool)
        or not isinstance(listen_port, int)
        or listen_port < 1
        or listen_port > 65535
    ):
        raise WebBindError("milyonus web port must be an integer from 1 to 65535")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = SessionStore(app.state.db_path)
        app.state.sessions = store
        memory: MemoryStore | None = None
        active: TurnRunner | None = None
        try:
            memory = MemoryStore(app.state.db_path)
            app.state.memory = memory
            try:
                app.state.memory_config = load_config().memory
            except ConfigError:
                app.state.memory_config = None
            active = app.state.runner_seed or TurnRunner()
            active.bind(store)
            app.state.runner = active
            yield
        finally:
            if active is not None:
                await active.aclose()
            if memory is not None:
                memory.close()
            store.close()
            app.state.sessions = None
            app.state.memory = None
            app.state.memory_config = None
            app.state.runner = None

    app = FastAPI(
        title="Milyonus",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        lifespan=lifespan,
    )
    app.state.token = checked
    app.state.listen_port = listen_port
    app.state.db_path = db_path
    app.state.sessions = None
    app.state.memory = None
    app.state.memory_config = None
    app.state.runner_seed = runner
    app.state.runner = None

    class _Gate:
        """Auth gate that stamps headers without buffering a streaming body."""

        def __init__(self, asgi_app: Any) -> None:
            self.asgi_app = asgi_app

        async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] != "http":
                await self.asgi_app(scope, receive, send)
                return
            request = Request(scope, receive)
            try:
                blocked, origin = _authorize(request)
            except _DupHeader:
                response = _stamp(_error(400, "invalid_field", _MSG_DUP), None)
                await response(scope, receive, send)
                return
            if blocked is not None:
                await _stamp(blocked, origin)(scope, receive, send)
                return

            started = False

            async def send_stamped(message: dict[str, Any]) -> None:
                nonlocal started
                if message["type"] == "http.response.start":
                    started = True
                    headers = MutableHeaders(scope=message)
                    headers["Cache-Control"] = "no-store"
                    headers["X-Content-Type-Options"] = "nosniff"
                    headers["Server"] = "milyonus-web"
                    if origin is not None:
                        headers["Access-Control-Allow-Origin"] = origin
                        headers["Vary"] = "Origin"
                await send(message)

            try:
                await self.asgi_app(scope, receive, send_stamped)
            except asyncio.CancelledError:
                raise
            except Exception:
                if started:
                    raise
                response = _stamp(_error(500, "internal", _MSG_INTERNAL), origin)
                await response(scope, receive, send)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404:
            response = _error(404, "not_found", _MSG_NOT_FOUND)
        elif exc.status_code == 405:
            response = _error(405, "invalid_field", _MSG_METHOD)
            if exc.headers and exc.headers.get("allow"):
                response.headers["Allow"] = exc.headers["allow"]
        else:
            response = _error(exc.status_code, "invalid_field", _MSG_INVALID_FIELD)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> Response:
        # The framework's 422 body echoes the payload. Do not send that.
        return _error(400, "invalid_json", _MSG_INVALID_JSON)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> Response:
        # Exception text can contain a row or a header. Keep a fixed body.
        return _error(500, "internal", _MSG_INTERNAL)

    @app.get("/v1/sessions")
    async def list_sessions(request: Request) -> Response:
        return await _list_sessions(request)

    @app.post("/v1/sessions")
    async def create_session_route(request: Request) -> Response:
        return await _create_session(request)

    @app.get("/v1/sessions/{session_id}")
    async def read_session(request: Request, session_id: str) -> Response:
        return await _read_session(request, session_id)

    @app.post("/v1/sessions/{session_id}/messages")
    async def post_message(request: Request, session_id: str) -> Response:
        return await _post_message(request, session_id)

    @app.post("/v1/sessions/{session_id}/cancel")
    async def cancel_turn(request: Request, session_id: str) -> Response:
        return await _cancel_turn(request, session_id)

    @app.get("/v1/sessions/{session_id}/stream")
    async def stream_session(request: Request, session_id: str) -> Response:
        return await _stream(request, session_id)

    @app.post("/v1/approvals/{approval_id}")
    async def decide_approval(request: Request, approval_id: str) -> Response:
        return await _decide_approval(request, approval_id)

    @app.get("/v1/memory")
    async def list_memory_route(request: Request) -> Response:
        return await _list_memory(request)

    @app.get("/v1/memory/{memory_id}/why")
    async def why_memory_route(request: Request, memory_id: str) -> Response:
        return await _why(request, memory_id)

    @app.post("/v1/memory/revoke/preview")
    async def revoke_preview_route(request: Request) -> Response:
        return await _revoke(request, preview=True)

    @app.post("/v1/memory/revoke")
    async def revoke_route(request: Request) -> Response:
        return await _revoke(request, preview=False)

    @app.post("/v1/memory/{memory_id}/reaffirm")
    async def reaffirm_route(request: Request, memory_id: str) -> Response:
        return await _reaffirm(request, memory_id)

    def _chat_asset(request: Request, filename: str, media_type: str) -> Response:
        bad = _unknown_query(request, frozenset())
        if bad is not None:
            return bad
        return _ui_file(filename, media_type)

    @app.get("/")
    async def chat_page(request: Request) -> Response:
        return _chat_asset(request, "index.html", "text/html")

    @app.get("/chat.css")
    async def chat_css(request: Request) -> Response:
        return _chat_asset(request, "chat.css", "text/css")

    @app.get("/chat.js")
    async def chat_script(request: Request) -> Response:
        return _chat_asset(request, "chat.mjs", "text/javascript")

    app.add_middleware(_Gate)
    return app
