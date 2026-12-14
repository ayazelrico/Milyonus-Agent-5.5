"""Local loopback web API.

`milyonus web` serves the chat page at `GET /`, the session list, one streamed
turn per web session, `POST /v1/approvals/{approval_id}`, `GET /v1/memory`, and
`GET /v1/memory/{id}/why`. Revoke and reaffirm are not in this package.
"""
