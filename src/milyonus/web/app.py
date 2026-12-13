"""FastAPI app for the local session API.

Day 23 routes only: ``GET`` and ``POST /v1/sessions``, ``GET /v1/sessions/{id}``.
The session store is opened in the lifespan, on the thread that serves
requests, and closed when that process stops. Routes call it directly on that
thread. One worker. The connection is not handed to a thread pool.

Host, origin, and bearer checks use the memory MCP HTTP helpers. A failed
check does not run the route. Error bodies are ``{"error", "message"}`` and
do not copy the bearer token, ``Host``, or ``Origin``.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from milyonus.core.store import SessionRow, SessionStore
from milyonus.mcp.http_server import (
    bearer_credential,
    canonical_origin,
    host_header_allowed,
    tokens_match,
)
from milyonus.web.runtime import WebBindError, check_token

_JSON = "application/json; charset=utf-8"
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


class _DupHeader(Exception):
    """The same header was sent more than once."""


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
    """Methods a Day 23 route actually implements, without ``OPTIONS``."""
    if path == "/v1/sessions":
        return "GET, POST"
    if _SESSION_ITEM.match(path):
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


def _store(request: Request) -> SessionStore:
    store = request.app.state.sessions
    if not isinstance(store, SessionStore):
        raise RuntimeError("session store is not open")
    return store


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


def create_app(*, token: str, listen_port: int, db_path: Path | None = None) -> FastAPI:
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
        try:
            yield
        finally:
            store.close()
            app.state.sessions = None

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

    # HTTP middleware, not a raw ASGI wrapper. Day 23 responses are one JSON
    # body. A later streaming response should not be built on this wrapper.
    @app.middleware("http")
    async def gate(request: Request, call_next):  # type: ignore[no-untyped-def]
        try:
            blocked, origin = _authorize(request)
        except _DupHeader:
            return _stamp(_error(400, "invalid_field", _MSG_DUP), None)
        if blocked is not None:
            return _stamp(blocked, origin)
        try:
            response = await call_next(request)
        except Exception:
            response = _error(500, "internal", _MSG_INTERNAL)
        return _stamp(response, origin)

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

    return app
