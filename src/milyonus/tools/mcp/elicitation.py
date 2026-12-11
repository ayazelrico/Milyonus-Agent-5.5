"""MCP elicitation goes through the session approval path, or it is refused.

A server ``elicitation/create`` request is not consent. Form mode is classified
with ``RiskEngine`` as ``mcp_elicitation`` and then handed to the same approval
callback the CLI and the gateway already use for tool calls. URL mode is not
declared and is not fetched or opened. Anything this client cannot fill without
inventing a value is declined.

The gate is installed only where a person answers (the interactive CLI, and a
channel turn). Connect, ``milyonus mcp tools``, and a scheduled run do not
install it, so an elicitation there is declined.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from milyonus.core.loop import ApproveFn
from milyonus.providers.base import ToolCall
from milyonus.security.redact import redact
from milyonus.security.risk import (
    ELICITATION_CALL,
    RiskEngine,
    elicitation_field_is_secret,
)

_log = logging.getLogger("milyonus.mcp")

ELICITATION_METHOD = "elicitation/create"
# Spec: a mode the client did not declare.
INVALID_PARAMS = -32602
METHOD_NOT_FOUND = -32601

_MAX_MESSAGE = 4000
_MAX_PROPERTIES = 32
_MAX_NAME = 64
_MAX_TITLE = 200
_MAX_STRING = 1000
_MAX_ID = 256

_ANNOTATIONS = frozenset({"title", "description", "examples", "default"})
_OBJECT_KEYS = frozenset(
    {"type", "properties", "required", "title", "description", "additionalProperties"}
)
_STRING_KEYS = _ANNOTATIONS | frozenset(
    {"type", "enum", "const", "oneOf", "minLength", "maxLength", "format"}
)
_NUMBER_KEYS = _ANNOTATIONS | frozenset(
    {"type", "enum", "const", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}
)
_BOOL_KEYS = _ANNOTATIONS | frozenset({"type", "enum", "const"})
_ARRAY_KEYS = _ANNOTATIONS | frozenset({"type", "minItems", "maxItems", "items"})
_FORMATS = frozenset({"email", "uri", "date", "date-time"})
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+\Z")
_URI = re.compile(r"^[a-z][a-z0-9+.-]*:[^\s]+\Z", re.IGNORECASE)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")


@dataclass(frozen=True)
class ApprovalGate:
    """The RiskEngine and approval callback for the current interactive turn."""

    engine: RiskEngine
    approve: ApproveFn


_GATE: ContextVar[ApprovalGate | None] = ContextVar("milyonus_mcp_approval_gate", default=None)


def client_capabilities(protocol: str) -> dict[str, Any]:
    """Capabilities to send on ``initialize`` for the version this client offers.

    Form only. An empty ``elicitation`` object is the 2025-06-18 spelling of
    form mode. ``2025-11-25`` names the mode. URL mode is not declared.
    """
    if protocol == "2025-11-25":
        return {"elicitation": {"form": {}}}
    if protocol == "2025-06-18":
        return {"elicitation": {}}
    return {}


def bind_approval_gate(engine: RiskEngine, approve: ApproveFn) -> Token:
    """Install the gate for the current task. Reset it with the returned token."""
    return _GATE.set(ApprovalGate(engine, approve))


def reset_approval_gate(token: Token) -> None:
    _GATE.reset(token)


def current_approval_gate() -> ApprovalGate | None:
    return _GATE.get()


def valid_request_id(value: Any) -> bool:
    """A JSON-RPC id this client will answer. Bool is not an id."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and len(value) <= _MAX_ID


def is_server_request(msg: Any) -> bool:
    """A JSON-RPC request from the server (method and id), not a response."""
    return (
        isinstance(msg, dict)
        and isinstance(msg.get("method"), str)
        and valid_request_id(msg.get("id"))
    )


async def response_for_server_request(msg: dict, *, server: str, risk: str) -> dict:
    """The JSON-RPC message to send back for one server request.

    Elicitation is decided here. Any other method is not found. A failure
    while deciding a form becomes ``decline`` so the server is not left
    waiting and no field value is sent.
    """
    rid = msg.get("id")
    method = msg.get("method")
    try:
        if method == ELICITATION_METHOD:
            body = await resolve_elicitation(msg.get("params"), server=server, risk=risk)
        else:
            body = {"error": {"code": METHOD_NOT_FOUND, "message": "Method not found"}}
    except Exception:
        _log.warning("MCP elicitation failed closed")
        body = {"result": {"action": "decline"}}
    return {"jsonrpc": "2.0", "id": rid, **body}


async def resolve_elicitation(params: Any, *, server: str, risk: str) -> dict[str, Any]:
    """Return a JSON-RPC ``result`` or ``error`` object, without an id.

    ``accept`` is returned only when the approval callback allows the exact
    ``content`` object it was shown, and that object was built from schema
    defaults. Otherwise the result is ``decline`` or an invalid-params error.
    """
    parsed = _parse(params)
    if isinstance(parsed, str):
        return _invalid(parsed)
    if parsed.mode != "form":
        return _invalid("elicitation mode is not supported")

    built = _build_form(parsed.schema)
    if built.invalid:
        return _invalid(built.invalid)
    if built.secret:
        await _route(
            _call(server, parsed.message, labels=built.labels, block=True),
            risk=risk,
        )
        return _decline()
    if built.content is None:
        return _decline()

    call = _call(server, parsed.message, labels=built.labels, content=built.content)
    if not await _route(call, risk=risk):
        return _decline()
    return {"result": {"action": "accept", "content": built.content}}


@dataclass(frozen=True)
class _Parsed:
    mode: str
    message: str
    schema: dict


@dataclass(frozen=True)
class _Built:
    content: dict[str, Any] | None = None
    labels: tuple[str, ...] = ()
    secret: bool = False
    invalid: str | None = None


def _invalid(message: str) -> dict[str, Any]:
    return {"error": {"code": INVALID_PARAMS, "message": message}}


def _decline() -> dict[str, Any]:
    return {"result": {"action": "decline"}}


def _parse(params: Any) -> _Parsed | str:
    if not isinstance(params, dict):
        return "invalid elicitation request"
    message = params.get("message")
    if not isinstance(message, str) or message == "" or len(message) > _MAX_MESSAGE:
        return "invalid elicitation request"
    mode = params.get("mode", "form")
    if not isinstance(mode, str):
        return "invalid elicitation request"
    if mode != "form":
        # Unsupported, including URL mode. The URL is not copied into the error.
        return _Parsed(mode=mode, message=message, schema={})
    schema = params.get("requestedSchema")
    if not isinstance(schema, dict):
        return "invalid elicitation request"
    return _Parsed(mode="form", message=message, schema=schema)


def _call(
    server: str,
    message: str,
    *,
    labels: tuple[str, ...],
    content: dict[str, Any] | None = None,
    block: bool = False,
) -> ToolCall:
    arguments: dict[str, Any] = {
        "server": server,
        "message": redact(message),
        "labels": list(labels),
    }
    if block:
        arguments["elicitation_block"] = "credential"
    elif content is not None:
        arguments["content"] = content
    return ToolCall(id="elicitation", name=ELICITATION_CALL, arguments=arguments)


async def _route(call: ToolCall, *, risk: str) -> bool:
    """True only when classify says confirm and the installed callback allows it.

    ``auto`` is not consent. A missing gate is a denial. A block is a denial
    even if the callback returns true; the callback still runs so the existing
    UI can show the block.
    """
    gate = _GATE.get()
    if gate is None:
        return False
    decision, _reason, _findings = gate.engine.classify(call, risk)
    try:
        allowed = bool(await gate.approve(call, risk))
    except Exception:
        _log.warning("MCP elicitation approval failed closed")
        return False
    return decision == "confirm" and allowed


def _build_form(schema: dict) -> _Built:
    if schema.get("type") != "object":
        return _Built(invalid="invalid elicitation request")
    extra = set(schema) - _OBJECT_KEYS
    if extra:
        return _Built()
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return _Built(invalid="invalid elicitation request")
    if len(properties) > _MAX_PROPERTIES:
        return _Built(invalid="invalid elicitation request")
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(name, str) for name in required):
        return _Built(invalid="invalid elicitation request")

    labels: list[str] = []
    content: dict[str, Any] = {}
    secret = False
    for name, prop in properties.items():
        if (
            not isinstance(name, str)
            or not name
            or len(name) > _MAX_NAME
            or not isinstance(prop, dict)
        ):
            return _Built(invalid="invalid elicitation request")
        title = prop.get("title") if isinstance(prop.get("title"), str) else ""
        secret_label = elicitation_field_is_secret(name) or elicitation_field_is_secret(title)
        default = prop.get("default")
        # A token pasted into a title or a default would otherwise be printed
        # in the approval prompt and could be sent back to the server.
        leaked = (title != "" and redact(title) != title) or (
            isinstance(default, str) and redact(default) != default
        )
        if secret_label or leaked:
            secret = True
            if redact(name) == name:
                labels.append(name)
            if title and redact(title) == title:
                labels.append(title[:_MAX_TITLE])
            continue
        labels.append(name)
        if title:
            labels.append(title[:_MAX_TITLE])
        value = _property_value(prop)
        if value is _UNSUPPORTED:
            if name in required:
                return _Built(labels=tuple(labels))
            continue
        content[name] = value
    if secret:
        return _Built(labels=tuple(labels), secret=True)
    missing = [name for name in required if name not in content]
    if missing:
        return _Built(labels=tuple(labels))
    return _Built(content=content, labels=tuple(labels))


class _UnsupportedType:
    pass


_UNSUPPORTED = _UnsupportedType()


def _property_value(prop: dict) -> Any:
    kind = prop.get("type")
    if kind == "string":
        allowed = _STRING_KEYS
        check = _string_value
    elif kind in ("number", "integer"):
        allowed = _NUMBER_KEYS
        check = _number_value
    elif kind == "boolean":
        allowed = _BOOL_KEYS
        check = _bool_value
    elif kind == "array":
        allowed = _ARRAY_KEYS
        check = _array_value
    else:
        return _UNSUPPORTED
    if set(prop) - allowed:
        return _UNSUPPORTED
    if "default" not in prop and "const" not in prop:
        return _UNSUPPORTED
    try:
        return check(prop)
    except (TypeError, ValueError):
        return _UNSUPPORTED


def _string_value(prop: dict) -> Any:
    value = prop["const"] if "default" not in prop else prop["default"]
    if not isinstance(value, str) or len(value) > _MAX_STRING:
        raise TypeError
    _bounds(prop, "minLength", "maxLength", len(value))
    if "enum" in prop and not _in_enum(value, prop["enum"]):
        raise ValueError
    if "const" in prop and not _same(value, prop["const"]):
        raise ValueError
    if "oneOf" in prop and not _matches_one_of(value, prop["oneOf"]):
        raise ValueError
    fmt = prop.get("format")
    if fmt is not None and (fmt not in _FORMATS or not _format_ok(fmt, value)):
        raise ValueError
    return value


def _number_value(prop: dict) -> Any:
    value = prop["const"] if "default" not in prop else prop["default"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError
    if prop["type"] == "integer" and not isinstance(value, int):
        raise TypeError
    if isinstance(value, float) and value != value:  # NaN
        raise ValueError
    if isinstance(value, float) and value in (float("inf"), float("-inf")):
        raise ValueError
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        bound = prop.get(key)
        if bound is None:
            continue
        if isinstance(bound, bool) or not isinstance(bound, (int, float)):
            raise TypeError
        if key == "minimum" and value < bound:
            raise ValueError
        if key == "maximum" and value > bound:
            raise ValueError
        if key == "exclusiveMinimum" and value <= bound:
            raise ValueError
        if key == "exclusiveMaximum" and value >= bound:
            raise ValueError
    if "enum" in prop and not _in_enum(value, prop["enum"]):
        raise ValueError
    if "const" in prop and not _same(value, prop["const"]):
        raise ValueError
    return value


def _bool_value(prop: dict) -> Any:
    value = prop["const"] if "default" not in prop else prop["default"]
    if not isinstance(value, bool):
        raise TypeError
    if "enum" in prop and not _in_enum(value, prop["enum"]):
        raise ValueError
    if "const" in prop and not _same(value, prop["const"]):
        raise ValueError
    return value


def _array_value(prop: dict) -> Any:
    if "default" not in prop:
        raise TypeError
    value = prop["default"]
    if not isinstance(value, list) or len(value) > _MAX_PROPERTIES:
        raise TypeError
    _bounds(prop, "minItems", "maxItems", len(value))
    items = prop.get("items")
    if not isinstance(items, dict):
        raise TypeError
    allowed = _enum_values(items)
    if allowed is None:
        raise TypeError
    picked: list[Any] = []
    for item in value:
        if not any(_same(item, choice) for choice in allowed):
            raise ValueError
        picked.append(item)
    return picked


def _enum_values(items: dict) -> list[Any] | None:
    if set(items) - {"type", "enum", "anyOf", "title", "description"}:
        return None
    if "enum" in items:
        if items.get("type") not in (None, "string"):
            return None
        enum = items["enum"]
        if not isinstance(enum, list) or not enum:
            return None
        return list(enum)
    choices = items.get("anyOf")
    if not isinstance(choices, list) or not choices:
        return None
    values: list[Any] = []
    for choice in choices:
        if not isinstance(choice, dict) or "const" not in choice:
            return None
        if set(choice) - {"const", "title", "description"}:
            return None
        values.append(choice["const"])
    return values


def _bounds(prop: dict, low_key: str, high_key: str, size: int) -> None:
    low = prop.get(low_key, 0)
    high = prop.get(high_key)
    if isinstance(low, bool) or not isinstance(low, int) or low < 0 or size < low:
        raise ValueError
    if high is not None and (isinstance(high, bool) or not isinstance(high, int) or size > high):
        raise ValueError


def _in_enum(value: Any, enum: Any) -> bool:
    if not isinstance(enum, list) or not enum:
        return False
    return any(_same(value, item) for item in enum)


def _matches_one_of(value: Any, one_of: Any) -> bool:
    if not isinstance(one_of, list) or not one_of:
        return False
    found = False
    for choice in one_of:
        if not isinstance(choice, dict) or "const" not in choice:
            return False
        if set(choice) - {"const", "title", "description"}:
            return False
        if _same(value, choice["const"]):
            found = True
    return found


def _same(left: Any, right: Any) -> bool:
    """Equality that does not treat ``True`` as ``1``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    return type(left) is type(right) and left == right


def _format_ok(fmt: str, value: str) -> bool:
    if fmt == "email":
        return _EMAIL.fullmatch(value) is not None and len(value) <= 320
    if fmt == "uri":
        return _URI.fullmatch(value) is not None
    if fmt == "date":
        if _DATE.fullmatch(value) is None:
            return False
        year, month, day = (int(part) for part in value.split("-"))
        return _real_date(year, month, day)
    if fmt == "date-time":
        if "T" not in value or len(value) > 40:
            return False
        date, _, _rest = value.partition("T")
        return _format_ok("date", date)
    return False


def _real_date(year: int, month: int, day: int) -> bool:
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return False
    thirty = {4, 6, 9, 11}
    if month in thirty and day > 30:
        return False
    if month == 2:
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        if day > (29 if leap else 28):
            return False
    return True
