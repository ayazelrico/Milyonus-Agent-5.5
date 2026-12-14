# Local web API contract

**Status: contract** (specification).

`milyonus web` is the loopback listener. It serves the chat page at `GET /`,
`GET`/`POST /v1/sessions`,
`GET /v1/sessions/{id}`, one turn per web session
(`POST /v1/sessions/{id}/messages`, `GET /v1/sessions/{id}/stream`, and
`POST /v1/sessions/{id}/cancel`), `POST /v1/approvals/{approval_id}`,
`GET /v1/memory`, `GET /v1/memory/{id}/why`,
`POST /v1/memory/revoke/preview`, `POST /v1/memory/revoke`, and
`POST /v1/memory/{id}/reaffirm`.
Day 26 is that chat page. Day 27 serves `GET /v1/memory` and `GET /v1/memory/{id}/why`.
Day 28 serves `POST /v1/memory/revoke/preview`, `POST /v1/memory/revoke`, and
`POST /v1/memory/{id}/reaffirm`. This document is
the freeze for the local server. It is not a manual for the routes that are
not implemented.

This is the local surface only: one operator, one home directory, loopback.
It is the Week 4 slice of [PLAN-WEB.md](../PLAN-WEB.md) §6 (W0). It is not the
hosted product in that plan (magic link, cookies, CSRF, `app.milyonus.com`,
account erasure over HTTP). Those routes stay in the plan and are listed under
[Out of this freeze](#out-of-this-freeze) so later days do not treat them as
already specified here.

A conforming server must match this document. Day 23 matches the listener and
session sections. Day 24 matches the turns and the stream. Where PLAN-WEB §6
and this file disagree, this file wins for the local server.

## What Days 23–28 implement

| Day | This contract's piece | New routes |
|---|---|---|
| 23 | Loopback listener, bearer, session list | `GET`/`POST /v1/sessions`, `GET /v1/sessions/{id}` |
| 24 | One turn per session, SSE from `AgentLoop` | `POST .../messages`, `GET .../stream`, `POST .../cancel` |
| 25 | Approvals | `POST /v1/approvals/{approval_id}` |
| 26 | Chat UI reads the thread, the stream, and the approval card | `GET /` (no new `/v1` route) |
| 27 | Memory list and why | `GET /v1/memory`, `GET /v1/memory/{id}/why` |
| 28 | Revoke preview, revoke, reaffirm | `POST /v1/memory/revoke/preview`, `POST /v1/memory/revoke`, `POST /v1/memory/{id}/reaffirm` |

Day 26 adds no `/v1` route. `GET /` is the chat page. `GET /chat.css` and
`GET /chat.js` are that page's stylesheet and script. A query string on those
three paths is `400` `unknown_field`, and the token is not copied into the
body. They do not require the bearer token. The page reads
`GET /v1/sessions/{id}` (the thread), `GET /v1/sessions/{id}/stream`, and
`approval.required`, and posts `allow`, `deny`, or `allow_session` to
`POST /v1/approvals/{approval_id}`.

Day 27 adds the memory list and why on that same page. The page calls
`GET /v1/memory` and `GET /v1/memory/{id}/why`. It shows one state at a time,
a trust bar from the item's `trust`, and the why document for one id. It does
not call revoke or reaffirm.

## Local-only binding

The listener follows the same loopback rules as the memory MCP HTTP transport
(`require_loopback_host`, `host_header_allowed`, `canonical_origin`,
`bearer_credential`, `require_token` in `src/milyonus/mcp/http_server.py`).

- Default bind is `127.0.0.1` port `8766`. Port `8765` is the MCP HTTP default
  and is not this server's default.
- `--host` accepts only what `require_loopback_host` accepts: `localhost`, and
  IP addresses for which `ipaddress` reports `is_loopback` (`127.0.0.0/8` and
  `::1`). `0.0.0.0`, `::`, and any other non-loopback address are refused
  before `listen`. The process exits non-zero and does not listen. The bound
  address is checked again from `getsockname`.
- `Host` must be a loopback name on the listening port. Anything else,
  including a public DNS name that resolves to `127.0.0.1`, is `421`. The
  response body does not copy the header.
- `Origin`, when the client sends one, must be an `http` loopback origin
  (any port). Otherwise `403`. A missing `Origin` is allowed, so curl works.
  `Access-Control-Allow-Origin` is that canonical origin, never `*`. A
  rejected origin is not copied into the response.
- Every `/v1/` request needs `Authorization: Bearer <token>`. The token is
  `--token` or `MILYONUS_WEB_TOKEN` (the flag wins if both are set). It is at
  least 16 printable ASCII characters with no whitespace, the same bar as
  `require_token`. It is not read from the query string, not printed, and not
  written into an error body. A missing or wrong token is `401` and does not
  run the handler. A token that fails `require_token` means the process does
  not listen.
- This token is not a user account and not a tenant id. There is no
  `/v1/auth/*` route. The home is `MILYONUS_HOME` when that variable is set,
  otherwise `~/.milyonus` (ADR-011, one implicit tenant). The process does
  not switch home per request and does not accept a tenant id from the client.

Command:

```
milyonus web [--host 127.0.0.1] [--port 8766] [--token <secret>]
```

This command serves the chat page, the session routes, the turn stream, the approvals
route, the memory list and why routes, and the revoke and reaffirm routes below.

## Common rules

Timestamps are Unix seconds, the same `time.time()` floats the SQLite stores
use. They are JSON numbers, not ISO-8601 strings.

JSON bodies are `application/json; charset=utf-8`. A `POST` with any other
`Content-Type` is `415`. A body that is not a JSON object is `400`
`invalid_json`. Unknown keys are `400` `unknown_field`, and the handler does
not write.

Error body, for every non-2xx JSON response:

```json
{"error": "not_found", "message": "no such session"}
```

`message` is a short stable phrase. It does not include a traceback, the
bearer token, `Host`, or `Origin`. SSE `error` events use a different object;
see [SSE events](#sse-events).

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_json`, `unknown_field`, `invalid_field` | Bad JSON, extra key, or a field of the wrong type or range |
| 401 | `unauthorized` | Missing or wrong bearer |
| 403 | `origin` | `Origin` is not an `http` loopback origin |
| 403 | `t0_cli_only` | Web reaffirm of a T0 row |
| 404 | `not_found` | Unknown id, or a session whose `channel` is not `web` |
| 409 | `turn_active`, `already_decided`, `irreversible`, `not_running`, `not_active` | Conflict; see the route |
| 415 | `unsupported_media_type` | `POST` body is not JSON |
| 421 | `bad_host` | `Host` is not loopback on the bound port |
| 429 | `rate_limited` | Reaffirm inside the configured interval |

Ids the stores already mint:

| Kind | Shape | Where |
|---|---|---|
| Session | `s_` + 12 hex chars | `SessionStore.create_session` |
| Message | `m_` + 12 hex chars | `SessionStore.append_message` |
| Memory | `mem_` + 12 hex chars | `MemoryStore` insert |

Ids this contract adds, same width, web-layer only:

| Kind | Shape |
|---|---|
| Turn | `t_` + 12 hex chars |
| Approval | `a_` + 12 hex chars |

Web-layer rows live in the same `state.db` as sessions and memory. Days 23–28
do not add columns to `sessions`, `messages`, or `memory`. There is no
`pinned`, `archived_at`, or `tenant_id` on `sessions`. `SessionStore` holds
one SQLite connection; a conforming server does not share that connection
across threads. The same rule applies to `MemoryStore`.

## Sessions

`SessionRow` (`src/milyonus/core/store.py`) is `id`, `channel`, `user_ref`,
`created_at`, `updated_at`, `title`, `parent_id`. The list and the thread
return those fields. They do not add `pinned`.

### `GET /v1/sessions`

Query `limit`: optional integer, default 50, minimum 1, maximum 50. Anything
else is `400` `invalid_field`.

Response `200`:

```json
{
  "sessions": [
    {
      "id": "s_0123456789ab",
      "channel": "web",
      "user_ref": "local",
      "created_at": 1700000000.0,
      "updated_at": 1700000001.0,
      "title": null,
      "parent_id": null
    }
  ]
}
```

Only rows with `channel` equal to `web`, ordered by `updated_at` descending,
the same order as `list_sessions`. CLI, Telegram, WhatsApp, Slack, and Discord
rows in the same file are not listed and are not deleted.

### `POST /v1/sessions`

Body: `{"title": "<string>"}`. `title` may be omitted or `null`. A string is
stripped; empty after strip is stored as `null`. Longer than 200 characters is
`400` `invalid_field`.

The server calls `create_session("web", user_ref="local", title=...)`. The
client cannot set `channel`, `user_ref`, or `parent_id`. `parent_id` stays
`null` (edit-and-resend is not this freeze).

Response `201`: `{"id": "s_0123456789ab"}`.

### `GET /v1/sessions/{id}`

The thread. `404` `not_found` when the id is missing or `channel` is not
`web`.

Response `200`: the session object above, plus `messages`. Messages are
`SessionStore.history`: ordered by `turn`, then `created_at`. Each item is the
export shape (`memory/export.py`):

```json
{
  "id": "m_0123456789ab",
  "turn": 0,
  "role": "user",
  "content": "hello",
  "tool_json": null,
  "created_at": 1700000000.0
}
```

`tool_json` is the stored TEXT column, or `null`. The server does not parse
it. Days 23–28 do not write tool rows. The tool timeline is the SSE
`tool.call` / `tool.result` events, not this array.

## Turns and the stream

### `POST /v1/sessions/{id}/messages`

Body: `{"text": "<string>"}`. `text` is required. After strip it must be
non-empty, or `400` `invalid_field`. There is no `system` field, no
`attachments` field, and no history field. The client does not set the system
prompt.

`404` when the session is missing or not `channel=web`.

One active turn per session. A second `POST` while a turn is `running` is
`409` `turn_active` and includes that turn id:

```json
{"error": "turn_active", "message": "a turn is already running", "turn_id": "t_0123456789ab"}
```

The extra `turn_id` field appears only on this error. The second request does
not append a message and does not queue.

On success the server appends the user message first, then starts the turn.
The user row's `turn` is one greater than the highest `turn` in the session,
or `0` when the session has no messages. That matches the TUI counter in
`cli/tui.py` (user row, then the assistant row at `turn + 1`). Response `202`:

```json
{"turn_id": "t_0123456789ab"}
```

The runner keeps one `list[Message]` per web session, the list `AgentLoop.run_turn`
mutates. The first turn after process start rebuilds it from stored `user` and
`assistant` rows only (`role` and `content`). `tool_json` is not turned into
tool calls. Tool results the loop appended stay in that in-memory list until
the process exits. After a restart the model sees stored user and assistant
text only.

The system prompt is `build_system_prompt` with a memory snapshot from
`build_snapshot` for `user_ref="local"`, taken when the session is created and
reused for later turns of that session. The request does not carry a prompt.
Skill index and workspace context files are not required by this freeze.

The budget is one `Budget` per session for the life of the process:
`max_iterations=50`, `max_tokens` = `provider.max_output_tokens * 200`, the
same numbers the TUI uses. The provider and model come from the home config,
not from the request.

`AgentLoop` calls `approve` only when the tool's declared `risk` is not
`safe`. A missing tool is treated as `danger` (`loop.py`). A tool declared
`safe` does not enter `approve`, even when `RiskEngine._is_irreversible`
would be true. This contract does not change that. Those calls do not raise
an approval card.

Inside `approve` the runner calls `RiskEngine.classify(call, risk)`:

| Classify decision | What the runner does |
|---|---|
| `auto` | Return true. No approval row. |
| `block` | Return false. No approval row. Emit SSE `error` with `code` `tool_blocked`. The loop still tells the model `(user denied this tool)`. |
| `confirm` | Insert an approval, emit `approval.required`, wait. `allow` and a granted `allow_session` return true. `deny`, timeout, and restart return false. |

One `RiskEngine` per web session id. `grant_session` writes an in-memory set
on that object (`session_grants`), keyed by tool name only. The grant dies
with the process. It must not be a process-wide engine, or one chat's
`allow_session` would cover another chat.

This contract does not bind MCP elicitation (`mcp_elicitation`) to
`/v1/approvals`. Without a gate, that path stays declined.

### `POST /v1/sessions/{id}/cancel`

Body: `{"turn_id": "t_..."}`. Cancels the in-flight task. Closing the SSE
connection does not cancel the turn.

| Case | Response |
|---|---|
| `turn_id` is the running turn | `202` `{"turn_id": "t_...", "status": "cancelling"}` |
| That turn is already cancelling | `202`, same body |
| Unknown id, or session not `web` | `404` `not_found` |
| Turn exists but is not running | `409` `not_running` |

The stream then ends that turn with `turn.completed` and `stop_reason`
`cancelled`. Assistant text accumulated so far is stored (it may be empty)
at `user_turn + 1`.

### `GET /v1/sessions/{id}/stream`

`Content-Type: text/event-stream; charset=utf-8`. `404` when the session is
missing or not `web`.

Query `from`: optional integer `>= 0`. Replay events whose `seq` is greater
than `from`, then follow live output if a turn is running. If no turn is
running, replay and close the response. `Last-Event-ID`, when it is an
integer `>= 0`, overrides `from`. A non-integer cursor is `400`
`invalid_field` and is not a stream.

`seq` is an integer per session, starting at 1, increasing by 1 for every
event in that session. It does not restart at each turn. PLAN-WEB §6.2 says
"monotonic `seq` per turn" and also `GET .../stream?from=<seq>` on the
session. A session-level cursor cannot be per-turn, so this freeze uses one
session `seq`. Every payload still carries `turn_id`.

Each event is persisted before it is written to the socket. Wire format, one
event, then a blank line:

```
id: 4
event: text.delta
data: {"turn_id":"t_0123456789ab","seq":4,"text":"Hi"}

```

`id` is the decimal `seq`. `data` is one JSON object on one line.

Web-layer event log (not a core table):

| Column | Meaning |
|---|---|
| `session_id` | Web session id |
| `seq` | Session cursor, primary key with `session_id` |
| `turn_id` | Turn that produced the event |
| `type` | Event name below |
| `payload_json` | The JSON object sent as `data` |
| `created_at` | Unix seconds |

## SSE events

Every object includes `turn_id` and `seq`. Names and payloads:

### `turn.started`

```json
{"turn_id": "t_0123456789ab", "seq": 1, "session_id": "s_0123456789ab"}
```

Emitted after the user message is stored and before `run_turn`.

### `text.delta`

Mapped from `AgentLoop.on_text`. `text` is that chunk, unmodified.

```json
{"turn_id": "t_0123456789ab", "seq": 2, "text": "Hi"}
```

### `tool.call`

Mapped from `on_tool`, which runs when the provider emits a `tool_call`,
before `approve` and before `tools.run`.

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 3,
  "call_id": "toolu_1",
  "name": "run_shell",
  "args_preview": "{\"command\": \"ls\"}",
  "risk": "danger"
}
```

`call_id` and `name` are `ToolCall.id` and `ToolCall.name`. `risk` is the
tool's declared `RiskLevel`: `safe`, `caution`, or `danger`. `args_preview`
is `redact(json.dumps(arguments))` cut to 2000 characters. The unredacted
arguments are not written to `turn_events` and are not sent on the socket.

### `tool.result`

Emitted only after `ToolRegistry.run` returns. A `block`, a user deny, or a
timeout does not emit `tool.result`.

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 5,
  "call_id": "toolu_1",
  "ok": true,
  "duration_ms": 12,
  "preview": "file.txt",
  "truncated": false,
  "full_ref": null
}
```

`ok` is true when the tool result's `is_error` is false. `duration_ms` is
the integer wall time of that `run` call. `preview` is `redact(content)` cut
to 2000 characters. `truncated` is true when the content is longer.
`full_ref` is `null` in this freeze. There is no separate blob store.

### `approval.required`

Emitted only for classify decision `confirm`, after the approval row is
inserted.

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 4,
  "approval_id": "a_0123456789ab",
  "call_id": "toolu_1",
  "name": "run_shell",
  "args": {"command": "ls"},
  "risk": "danger",
  "reason": "danger-class tool",
  "findings": [{"signal": "pipe_to_shell", "severity": "warn", "detail": "..."}],
  "irreversible": false,
  "expires_at": 1700000300.0
}
```

`reason` and `findings` come from `classify`. A finding is `PreExecFinding`:
`signal`, `severity` (`warn` or `block`), `detail`. `irreversible` is
`RiskEngine._is_irreversible(call)`. `args` is the arguments object with
every string redacted by `redact`, including nested objects and lists. The
execution copy stays in process memory and in the approval row's `args_json`.
HTTP and SSE do not return `args_json`. `expires_at` is `created_at + 300`.

The Day 26 approval card is this event: name, redacted args, `risk`,
`reason`, `findings`, the irreversible flag, and the three decisions. The
page posts one decision and does not send the tool, the arguments, the call,
the session, or the turn. `409` `irreversible` leaves the card pending.
`409` `already_decided` does not replace a decision the card already shows.
`approval.resolved` is the recorded outcome. `deny` with `by` `timeout` or
`restart` is a denial. A passed `expires_at` stays pending on the card until
that event arrives.

### `approval.resolved`

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 6,
  "approval_id": "a_0123456789ab",
  "decision": "deny",
  "by": "timeout"
}
```

`decision` is `allow`, `deny`, or `allow_session`. `by` is `user`,
`timeout`, or `restart`.

### `usage`

One event per provider `usage` stream event, after `Budget.record`.

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 7,
  "input_tokens": 10,
  "output_tokens": 4,
  "cost_usd": 0.00012,
  "cost_estimated": false,
  "pressure": 0.02
}
```

`input_tokens` and `output_tokens` are that completion's `Usage`, not a
running sum. `cost_usd` and `cost_estimated` are `cost_of(model, input,
output)` from `observability/cost.py`. `pressure` is `Budget.pressure()`
after `record` (0.0–1.0).

### `turn.completed`

Always the last event of a turn that was accepted (including cancel, budget
stop, and provider failure).

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 8,
  "stop_reason": "end_turn",
  "message_id": "m_0123456789ab"
}
```

`message_id` is the assistant row. `stop_reason` is the provider `done`
value when the turn finishes normally. It is `budget` when the loop returns
the exact string `(budget exhausted — task stopped here)`. It is `cancelled`
after cancel, and `error` after `ProviderError`. The assistant row is still
appended for budget and cancel. It is not appended for `ProviderError` (the
TUI does not store one either); `message_id` is then `null`.

### `error`

Not terminal by itself. `turn.completed` still follows when the turn ends.

```json
{
  "turn_id": "t_0123456789ab",
  "seq": 9,
  "code": "provider",
  "message": "provider request failed",
  "retryable": true,
  "call_id": null
}
```

| `code` | When | `retryable` | `call_id` |
|---|---|---|---|
| `provider` | `ProviderError`. `message` is `redact` of the exception text. | true | `null` |
| `tool_blocked` | Classify decision `block`. `message` is the classify reason. | false | the tool call id |

`memory.proposed` is a PLAN-WEB §6.2 name. Days 23–28 do not emit it.
`run_turn` does not propose memory. A client ignores an event name it does
not know.

## Approvals

`POST /v1/approvals/{approval_id}`

Body: `{"decision": "allow"}`. `decision` is `allow`, `deny`, or
`allow_session`. Any other value is `400` `invalid_field`. Any other key is
`400` `unknown_field`. Neither consumes the approval.

The client sends an id. It does not send the tool name, the arguments, the
`call_id`, the session, or the turn. The server loads the row it stored when
it emitted `approval.required`. Unknown id is `404` `not_found`.

The row is bound to the session, turn, and `call_id` from that moment.
Single-use: `state` moves from `pending` to `decided` once. A second `POST`
is `409` `already_decided` and does not change `decision` or `by`.

| `decision` | Result |
|---|---|
| `allow` | `200`. `by` is `user`. The waiter returns true. `grant_session` is not called. |
| `deny` | `200`. `by` is `user`. The waiter returns false. |
| `allow_session` when `grant_session` returns true | `200`. `by` is `user`. The waiter returns true. The grant is the tool name on that session's `RiskEngine`. |
| `allow_session` when the call is irreversible, or `grant_session` returns false | `409` `irreversible`. State stays `pending`. The waiter keeps waiting. The user can still `allow` once or `deny`. |

`grant_session` already refuses the irreversible class and `mcp_elicitation`.
The irreversible predicate is `RiskEngine._is_irreversible`.

TTL is 300 seconds from `created_at`. This freeze does not make that number
configurable. When the row is still `pending` at `expires_at`, the server decides `deny`
(`by` is `timeout`), resolves the waiter false, and emits `approval.resolved`.
A late `POST` is `409` `already_decided`.

On process start, before listen, every still-`pending` approval is decided
`deny` with `by` `restart`. There is no live waiter after a restart, so an
old id cannot authorize a call. The approval row is the audit record
(`state`, `decision`, `decided_by`, `reason`, `call_id`). A tool decision is
not a memory-ledger action. `args_json` is not returned by any route in this
contract.

Approval columns: `id`, `session_id`, `turn_id`, `call_id`, `tool`,
`args_json`, `risk`, `reason`, `irreversible`, `state` (`pending` or
`decided`), `decision`, `decided_by`, `created_at`, `expires_at`.

Success body:

```json
{"approval_id": "a_0123456789ab", "decision": "allow", "by": "user"}
```

## Memory inspector

List and why read `MemoryStore`. They do not promote, demote, or erase.
States are `MemoryState`: `pending`, `active`, `rejected`, `revoked`,
`expired`, `superseded`, `t0_staged`, `erased`. The UI word "quarantine" is
the state `pending`. There is no `q` parameter. `MemoryStore` has no text
search; `by_state` is the list.

### `GET /v1/memory`

Query `state` is required and must be one of those eight strings. Query
`page` is an optional integer, default 1, minimum 1.

The handler calls `by_state(state, limit=None)` (newest `created_at` first,
the store's order) and slices pages of 200. It does not use the display
default of 200 as the whole result. `page` past the end is `200` with
`items` empty.

Response `200`:

```json
{
  "state": "active",
  "page": 1,
  "page_size": 200,
  "total": 1,
  "items": []
}
```

Each item is the MCP `why` item object (`_item_record` in
`src/milyonus/mcp/server.py`):

| Field | Meaning |
|---|---|
| `id`, `content`, `trust_tier`, `state` | The row |
| `evidence_hash`, `created_at`, `verified_at`, `verdict`, `confirmations`, `expires_at` | Provenance and verifier bookkeeping |
| `trust_score` | The stored column |
| `trust` | `current_trust(...)` at request time. This is the trust bar, in `[0, 1]`. |
| `trust_ceiling`, `last_reaffirmed_at`, `reaffirm_count`, `sensitivity` | Reaffirm bookkeeping. `sensitivity` is `normal` or `sensitive`. |
| `valid_from`, `valid_to`, `contradiction` | Half-open bounds. `contradiction` is a boolean. |
| `provenance` | `source_kind`, `source_uri`, `session_id`, `turn_id`, `actor` |

`trust` uses `memory/trust.py`: `ceiling * 0.5 ** (age / half_life)`, age
since `last_reaffirmed_at`. T0's half-life is `None`, so `trust` is `1.0`.
Half-lives come from `MemoryConfig`: T1 `t1_review_days` (default 180), T2
`t2_review_days` (default 60), T3 and T4 `t3_ttl_days` (default 14).
`sensitivity` `sensitive` multiplies the half-life by
`sensitive_half_life_factor` (default 0.25). The list does not demote.
Demotion stays in consolidation (`trust_demote_floor`, default 0.25).

T0 rows and `t0_staged` rows may appear in the list. This API does not stage
or activate T0. Signing stays on the CLI (PLAN-WEB §8.5).

An `erased` row has `content` `""`. The id and `evidence_hash` remain
(ADR-012).

### `GET /v1/memory/{id}/why`

`404` `not_found` when `MemoryStore.get` returns `None`. Any state, including
`erased`.

Response `200`, the same document MCP `why` returns (not the MCP content
envelope):

```json
{
  "item": {},
  "ledger_intact": true,
  "ledger": [
    {
      "seq": 1,
      "action": "ingest",
      "prev_hash": "0000000000000000000000000000000000000000000000000000000000000000",
      "entry_hash": "<sha256 hex>",
      "detail": {},
      "created_at": 1700000000.0
    }
  ]
}
```

`item` is the object above. `ledger_intact` is `verify_ledger()` for the
whole chain, not a check of this id alone. `ledger` is that id's rows in
chain order: `seq`, `action`, `prev_hash`, `entry_hash`, `detail`
(`ledger_detail`, a JSON object, or `{}` when the stored detail is not one),
`created_at`. Detail does not include the memory body.

## Revoke and reaffirm

### `POST /v1/memory/revoke/preview`

Body: `{"source_uri": "<string>"}`. Required, non-empty after strip. The
match is exact, the same string `preview_revoke` uses.

Response `200`: `{"items": [ ... ]}`. Each item is a `preview_revoke` dict:
`id`, `content`, `state`, `trust_tier`, `source_kind`, `source_uri`,
`derived_from`, `via` (`source` or `derived`), `depth` (integer, 0 for a
direct source match). The call does not write memory, the ledger, vectors,
or negative memory. An empty `items` array is a successful preview of nothing.

The client does not send a list of ids. The cascade is whatever
`preview_revoke` returns: active and pending rows with that `source_uri`,
then active and pending rows reached through `derived_from`.

### `POST /v1/memory/revoke`

Same body. Response `200`: `{"revoked": ["mem_0123456789ab"]}`. The ids are
the list `revoke_by_source` returns, in that order. This writes. It is not
the preview. A row can change between preview and revoke; the revoke reads
again. The client still cannot send ids to delete.

### `POST /v1/memory/{id}/reaffirm`

Body: an empty object, or no unknown keys. There is no `signal` field and no
signature field. If either is sent, `400` `unknown_field`, and the store is
not called. The web reaffirm is always the weak signal. A strong
(operator-signed) reaffirm stays on `milyonus memory reaffirm --sign`.

| Case | Response |
|---|---|
| Unknown id | `404` `not_found` |
| `trust_tier` is `T0`, or `state` is `t0_staged` | `403` `t0_cli_only` |
| `state` is not `active` | `409` `not_active` |
| `reaffirm_count > 0` and `now - last_reaffirmed_at` is below the interval | `429` `rate_limited` |
| Otherwise | `200` |

The interval is `MemoryConfig.reaffirm_min_interval_hours` (default 24) times
3600, passed as `min_interval_seconds`. The rate limit applies only against a
previous reaffirm. `mark_active` also sets `last_reaffirmed_at`, and the store
does not count that as a reaffirm (`reaffirm_count` is still 0). The first
web reaffirm is not a 429.

`429` body:

```json
{
  "error": "rate_limited",
  "message": "reaffirmed too recently",
  "retry_after_seconds": 3600.0
}
```

`retry_after_seconds` is the remaining wait, a non-negative number. The
handler computes it from the row and the config. It does not parse the
exception text. The store's `ReaffirmError` is the backing check; calling
`reaffirm` inside the interval raises and does not write.

The `200` call is `MemoryStore.reaffirm` with `signal="weak"`,
`weak_floor` = `weak_reaffirm_floor` (default 0.5), `min_interval_seconds` as
above, and `review_at` from `memory.trust.review_at`. Weak ceilings drop by
0.1 after the third reaffirm and do not fall below `weak_floor`. The return
value is the ceiling applied.

```json
{
  "id": "mem_0123456789ab",
  "trust_ceiling": 1.0,
  "trust": 1.0,
  "reaffirm_count": 1
}
```

`trust` is `current_trust` after the write. `reaffirm_count` is the stored
count after the write.

## Out of this freeze

PLAN-WEB §6 also lists routes this local contract does not specify and Days
23–28 do not implement:

- `POST /v1/auth/magic-link`, `POST /v1/auth/verify`, `POST /v1/auth/logout`
- `PATCH /v1/sessions/{id}`, `DELETE /v1/sessions/{id}`, `pinned`
- `GET /v1/search`
- Attachments on `POST .../messages`, `POST /v1/files`
- `GET /v1/skills`, `GET /v1/skills/{name}`
- `GET /v1/usage`
- `GET /v1/settings`, `PUT /v1/settings`
- `GET /v1/audit/verify` as its own route (`why` already returns `ledger_intact`; `milyonus audit verify` remains the CLI)
- `GET /v1/export`, `DELETE /v1/account` (export and erase exist as CLI commands; ADR-012)
- SSE `memory.proposed`
- Cookie sessions, CSRF double-submit, HSTS, and a public CORS allowlist

`GET /v1/export` and `DELETE /v1/account` are not implemented. This document
does not add them.
