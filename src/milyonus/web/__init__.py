"""Local loopback web API.

`milyonus web` serves the chat page at `GET /`, the session list, one streamed
turn per web session, and `POST /v1/approvals/{approval_id}`. The memory routes
are not in this package.
"""
