"""Server-sent event wire format for one web turn.

``data`` is one JSON object on one line. ``id`` is the session ``seq``.
Persisting the row is the caller's job and happens before this text is written
to the socket.
"""

from __future__ import annotations

import json
from typing import Any

from milyonus.security.redact import redact

PREVIEW_LIMIT = 2000


def format_sse(event_type: str, payload: dict[str, Any]) -> str:
    """One SSE event, including the trailing blank line."""
    data = json.dumps(payload, ensure_ascii=False)
    if "\n" in data or "\r" in data:
        raise ValueError("SSE data must be one line")
    return f"id: {payload['seq']}\nevent: {event_type}\ndata: {data}\n\n"


def redact_value(value: Any) -> Any:
    """Redact every string, including dict keys and nested lists."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            redacted_key = redact(key) if isinstance(key, str) else key
            redacted[redacted_key] = redact_value(item)
        return redacted
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    return value


def args_preview(arguments: dict[str, Any]) -> str:
    """``redact(json.dumps(arguments))`` cut to 2000 characters."""
    encoded = json.dumps(arguments, ensure_ascii=False)
    return redact(encoded)[:PREVIEW_LIMIT]


def result_preview(content: str) -> tuple[str, bool]:
    """Redacted tool output, and whether ``content`` itself was longer than 2000."""
    return redact(content)[:PREVIEW_LIMIT], len(content) > PREVIEW_LIMIT
