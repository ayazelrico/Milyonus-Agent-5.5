"""Local loopback web API.

`milyonus web` serves the chat page at `GET /`, the session list, one streamed
turn per web session, `POST /v1/approvals/{approval_id}`, `GET /v1/memory`,
`GET /v1/memory/{id}/why`, `POST /v1/memory/revoke/preview`,
`POST /v1/memory/revoke`, and `POST /v1/memory/{id}/reaffirm`. The chat page
does not call revoke or reaffirm. Web reaffirm is the weak signal.
"""
