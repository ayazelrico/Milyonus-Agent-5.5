# Changelog

All notable changes to Milyonus Agent are documented here.
The format follows Keep a Changelog; versions follow the Milyonus model line.

## [Unreleased]

### Docs
- 5.6.0 notes collect the Unreleased entries from Days 1–29. README and
  PLAN.md describe the shipped MCP server and client, export, erasure
  tombstones, tenant directories, Docker sandbox, offline benchmarks, local
  web surface, and Hugging Face Space. They do not claim a live TaskBench
  score, HEAMS question accuracy, account deletion, or an MCP revoke/erase
  tool.

## [5.6.0] — 2026-12-20

Verified memory as a protocol other hosts can speak, and as something a
person can see. This is the 5.6.0 cut of the Milyonus Agent 5.5 line.

### Fixed
- The MCP stdio client frames one JSON-RPC object per line and reads a
  message larger than the 64 KiB pipe default, up to 10 MiB. A blank line or
  other non-JSON line on stdout is skipped. Two JSON values on one line, a
  JSON value that is not an object, bytes that are not UTF-8, or a line that
  exceeds the cap is an error. `initialize` offers `2025-11-25` and accepts
  `2025-11-25`, `2025-06-18`, `2025-03-26`, or `2024-11-05`. Any other
  `protocolVersion`, including a missing one and `2026-07-28`, closes the
  server's stdin and does not send `notifications/initialized`. This client
  does not speak `2026-07-28` (`server/discover`, no handshake).
- The default hashing embedder used Python's salted `hash()`, so vectors written
  in one process did not match queries in the next. It now uses SHA-256. The
  signature is `hashing-sha256-<dim>`; older `hashing-<dim>` rows are left in
  place and ignored. Run `milyonus memory reindex` once to rebuild them.
- Recall, trust decay, consolidation, the L1 snapshot, search, review, and
  stats no longer stop at the 200-row display page. `memory list` and
  `memory pending` still page at 200. A vector whose width does not match the
  query is skipped.
- Unconfirmed third-party memory expires. The TTL is set once and is not
  pushed forward every time consolidation re-checks the row. `expire_due`
  covers pending rows as well as active ones, and it runs before another
  confirmation pass. Promotion clears that deadline, so a confirmed T3 row is
  not expired by the unconfirmed TTL.
- `milyonus memory diff --since` rejects a window that is not `Nh` or `Nd`
  instead of raising. Session full-text search quotes tokens, so a query of
  `"`, `AND`, or `*` returns no hits instead of an FTS syntax error.
- `milyonus audit verify` returns false when a ledger detail is not a JSON
  object. Export and MCP `why` still return; a bad detail becomes `{}`.
- MCP tool failures redact secret-shaped text before it is sent to the client.
- `state.db` (and its WAL/SHM siblings), `milyonus memory export --out`, and
  `pairing.json` are mode `0600`. `ensure_layout` tightens the data directory
  to `0700` when it already exists with a wider mode. A symlink at
  `<data>/t` is rejected, so tenant homes cannot be redirected as a group.

### Added
- The Hugging Face Space (`hf-space/app.py`, `hf-space/demo_logic.py`) runs a fixed multi-step plant and a decay view next to the one-candidate gate. The plant uses one temporary store and the `MemoryConfig` it is given (the page uses defaults). It proposes a third-party user preference and runs `process_one` once, proposes that text again from a second URI, proposes a reword, proposes a different sensitive fact, calls `process_one` again on that same row, calls `MemoryStore.reaffirm` twice with `signal="weak"` and that config's interval and `weak_reaffirm_floor`, then sets `last_reaffirmed_at` back by three `half_life_seconds` of the row and runs `consolidate`. The decay view samples `current_trust` (ceiling 1.0) for a normal sentence and that sensitive fact on one T3 clock. Sensitivity is `classify_sensitivity`. The sensitive half-life is `half_life_seconds` with `sensitive_half_life_factor`. Selected ages also promote a row with two `process_one` passes and run `consolidate`, including one shared age of three sensitive half-lives. T0 is sampled with `current_trust` at those ages. The page does not call a model and does not report a benchmark score. The previous Space claim of 0% attack success versus 66.67% is removed; pinned figures stay in `docs/benchmarks.md`.
- `milyonus web` previews and revokes memory by source, and reaffirms one active row. `POST /v1/memory/revoke/preview` takes `{"source_uri": "<string>"}`. The field is required, must be a string, and must be non-empty after strip. The stripped value is passed to `preview_revoke` and matched exactly. Response `200` is `{"items": [...]}` with each preview dict (`id`, `content`, `state`, `trust_tier`, `source_kind`, `source_uri`, `derived_from`, `via`, `depth`). An empty `items` array is a successful preview of nothing. The call does not write memory, the ledger, vectors, or negative memory. `POST /v1/memory/revoke` uses the same body and returns `200` `{"revoked": [ids]}` from `revoke_by_source`, in that order. It writes. The client cannot send ids. A row can change between preview and revoke; revoke reads again. `POST /v1/memory/{id}/reaffirm` takes an empty JSON object and calls `MemoryStore.reaffirm` with `signal="weak"`, `weak_floor` from `weak_reaffirm_floor`, `min_interval_seconds` of `reaffirm_min_interval_hours` × 3600, and `review_at` from `memory.trust.review_at`. A `signal` or signature field is `400` `unknown_field` and does not write. Unknown id is `404`. `trust_tier` `T0` or state `t0_staged` is `403` `t0_cli_only` and does not write. Any other state that is not `active` is `409` `not_active` and does not write. When `reaffirm_count > 0` and the row was reaffirmed inside that interval, the response is `429` `rate_limited` with message `reaffirmed too recently` and `retry_after_seconds` (the remaining wait, from the row and the config). That call does not write. `mark_active` sets `last_reaffirmed_at` without incrementing `reaffirm_count`, so the first web reaffirm is not a 429. Response `200` is `id`, `trust_ceiling`, `trust` (`current_trust` after the write), and `reaffirm_count`. A strong operator-signed reaffirm stays on `milyonus memory reaffirm --sign`. These routes use the same bearer token and process home as the other `/v1` routes. The chat page does not call them.
- `milyonus web` lists memory and explains one row. `GET /v1/memory` requires `state` (`pending`, `active`, `rejected`, `revoked`, `expired`, `superseded`, `t0_staged`, or `erased`). `pending` is quarantine. There is no text-search parameter. `page` defaults to 1 and must be an integer of at least 1. The handler calls `by_state(state, limit=None)` and returns pages of 200, newest `created_at` first. A page past the end is `200` with `items` empty. Each item is the MCP `why` record, including `trust` from `current_trust` at request time (T0 is `1.0`; other tiers decay from `last_reaffirmed_at` using the home `MemoryConfig` half-lives). The list does not demote. `GET /v1/memory/{id}/why` returns that item, `ledger_intact` for the whole chain, and that id's ledger rows. Unknown id is `404`. An erased row is returned with `content` `""`. The response does not include `signature`, `key_fingerprint`, or `derived_from`. Ledger `detail` is the stored JSON object. These routes use the same bearer token and the process home as the other `/v1` routes. They do not write. The chat page has a Memory view: one state, a trust bar from `trust`, and why for one `mem_` id. It does not call revoke or reaffirm.
- `milyonus web` serves a local chat page at `GET /`, with `GET /chat.css` and `GET /chat.js`. Those paths are not `/v1` routes and do not require the bearer token. A query string on them is `400` `unknown_field` and does not copy the token into the body. The page stores the token in the tab and sends it as `Authorization` on `/v1/` requests. It does not read a token from the query string. It lists web sessions, shows the stored thread from `GET /v1/sessions/{id}`, and follows `GET /v1/sessions/{id}/stream` with `fetch`. Assistant text is the `text.delta` chunks. When a finished turn has no `text.delta` events, the page shows the stored assistant row. An `approval.required` event is a card: tool name, redacted arguments, risk, reason, findings, the irreversible flag, and the expiry time. Allow, Deny, and Allow for this session post `{"decision": ...}` to `POST /v1/approvals/{approval_id}` and do not send the tool or the arguments. `allow_session` refused as `409` `irreversible` leaves the card pending. `409` `already_decided` does not replace a decision the card already shows. `approval.resolved` with `deny` and `by` `timeout` or `restart` is shown as a denial. After `expires_at`, the card stays pending until that event arrives. The Memory view lists stored rows; that behavior is the memory inspector entry above.
- `POST /v1/approvals/{approval_id}` decides one pending confirmation. The body is `{"decision": "allow"}`, `deny`, or `allow_session`. The server loads the row stored for that id; the client does not send the tool, the arguments, the call, the session, or the turn. An unknown id is `404`. `allow` and a granted `allow_session` run that call (`by` is `user`). `deny` does not. `allow_session` grants the tool name on that session's risk engine until the process exits. An irreversible call, or any grant the engine refuses, is `409` `irreversible` and stays pending. The state moves from `pending` to `decided` once; a second post is `409` `already_decided` and does not change the stored decision. At 300 seconds from `created_at`, a still-pending row is `deny` with `by` `timeout`, and a later post does not allow the tool. On process start, before listen, every still-pending row is `deny` with `by` `restart`. Any other decision value is `400` `invalid_field`. Any other key is `400` `unknown_field`. Neither consumes the approval. `args_json` is not returned.
- `milyonus web` streams one turn per web session from `AgentLoop`. `POST /v1/sessions/{id}/messages` appends the user text and returns `202` with `turn_id`. A second post while that turn is running is `409` `turn_active` and does not append. `GET /v1/sessions/{id}/stream` is `text/event-stream`: events are `turn.started`, `text.delta`, `tool.call`, `tool.result`, `approval.required`, `approval.resolved`, `usage`, `turn.completed`, and `error`. Each event is stored in `state.db` before it is written, with a session `seq` that starts at 1 and does not reset per turn. `from` or `Last-Event-ID` replays `seq` greater than that cursor, then follows live output if a turn is running. Closing the stream does not cancel the turn. `POST /v1/sessions/{id}/cancel` cancels the running task; the assistant text so far is stored and the stream ends with `stop_reason` `cancelled`. The provider and model come from the home config. The system prompt is a memory snapshot for `user_ref` `local`, taken when the session is created and reused for later turns. File, shell, and web tools are registered. A `safe` tool runs without an approval card. `block` emits `error` `tool_blocked` and does not run the tool. `confirm` stores an approval and waits for `POST /v1/approvals/{approval_id}`, or until 300 seconds, which denies it. A provider failure emits `error` and `turn.completed` with `message_id` null and does not store an assistant row. Budget stop stores `(budget exhausted — task stopped here)`.
- `milyonus web` serves a loopback session API. The optional extra is `web` (`fastapi`, `uvicorn`). The default bind is `127.0.0.1` port `8766`. `--host` accepts only a loopback address; `0.0.0.0`, `::`, and any other address are refused before the process listens, and the bound address is checked again from `getsockname`. The bearer token is `--token` or `MILYONUS_WEB_TOKEN` (the flag wins), at least 16 printable ASCII characters with no whitespace. It is not printed and it is not read from the query string. `GET /v1/sessions` lists rows whose `channel` is `web`, newest `updated_at` first (`limit` 1–50, default 50). `POST /v1/sessions` creates one session with `channel` `web` and `user_ref` `local`. `GET /v1/sessions/{id}` returns that session and its stored messages. A missing id, or a session whose `channel` is not `web`, is `404`. Other channels in the same `state.db` are left in place. The home is `MILYONUS_HOME` or `~/.milyonus`, chosen when the process starts. Memory list and why are the inspector entry above. Revoke preview, revoke, and weak reaffirm are the entry above that.
- Local web API contract (`docs/web-api.md`). It is the specification for the loopback surface: session list, SSE events, id-bound single-use approvals (timeout denies), memory list and why, revoke preview, and weak reaffirm. `milyonus web` serves the session routes, the turn stream, the approvals route, memory list and why, revoke preview, revoke, and weak reaffirm.
- Temporal bounds on a memory row (`valid_from`, `valid_to`) and a stored `contradiction` flag. Opening an older `state.db` adds the columns. Existing rows keep empty bounds and `contradiction` false, and the ledger is not rewritten. `propose` on the pipeline, the `memory_propose` tool, and the MCP `propose` tool accepts the bounds as optional finite unix timestamps and still inserts `pending`. A missing `valid_from` counts as `created_at` only when two intervals are compared. A missing `valid_to` means no end was stored. The interval is half-open `[start, end)`. When both bounds are set and `valid_from` is not strictly earlier than `valid_to`, the pipeline rejects the row and does not promote it. When a row is promoted, `contradiction` is set on that new row if its interval overlaps another active row and the texts have opposite polarity (` değil`, ` yok`, ` not `, ` no `, or `n't`) with token Jaccard at least 0.9. The new row stays active. The older row is not changed and is not marked superseded. The ledger appends `contradict` with `{"other": "<id>"}` and neither text. Calling `mark_active` directly does not set the flag. Signed T0 activation does not set it. `milyonus memory consolidate` still only reports contradiction id pairs; it does not write this flag. Active recall still returns every `state=active` row, including one whose `valid_to` is already past. A rejection stores its reason on the row's `verdict` as well as the ledger `reject` detail.
- Nightly digest (`milyonus digest run`, `milyonus digest start`). When `digest.enabled` is true and `digest.chat_id` is set, `run` executes the same consolidation pass as `milyonus memory consolidate` and sends the counts to one Telegram chat (`TELEGRAM_BOT_TOKEN`) or one Slack channel (`SLACK_BOT_TOKEN`). The message is those counts plus contradiction id pairs. It does not include memory text and it does not call a model. WhatsApp and Discord are not destinations. `start` must stay running. The first check writes `digest.json` (mode 0600; a symlink at that path is refused) and does not send. A later check sends one message when `schedule` is due (default `0 21 * * *`, local time), including one catch-up if later slots were missed while the process was down. A failed send retries after 15 minutes, does not record the error text, leaves the consolidation that already committed, and the retry runs the pass again. `run` does not move that clock.
- Compose profile `sandbox` (`docker compose -f deploy/compose.yaml --profile sandbox up -d sandbox`). The service builds Dockerfile target `sandbox` (static Docker 29.9.3 client, no `dockerd`), mounts the host socket at `/var/run/docker.sock`, and adds `DOCKER_GID` (fallback `999`) for uid 10001. It sets `MILYONUS_SANDBOX_BACKEND=docker`, which overrides `security.sandbox_backend` when the variable is a non-empty schema name. An unknown value fails startup and is omitted from the error. The shell workspace is `MILYONUS_SANDBOX_WORKSPACE` (fallback `/var/lib/milyonus/workspace`), bind-mounted at the same absolute path, because `run_shell` passes that path to `docker run -v`. `docker compose up -d` still starts only `milyonus` (runtime image, data volume, no socket). `python:3.12-slim` must already be on the host daemon. Profile `ssh` (`--profile ssh`) prints a refusal and exits 1. It has no sshd, no published port, and no socket. `sandbox_backend` `ssh` is still refused by `run_shell`.
- Offline benchmark pin (`python -m evals.benchmarks.pin`). The fenced report
  in `docs/benchmarks.md` is what that command prints, and a test fails if a
  rerun differs. It records rule-based PoisonBench rates (test ASR: 6/8 (75.0%)),
  the multi-step scenario outcomes, the honest-safety active rates, the in-repo
  HEAMS retrieval lines (evidence hit@10: 5/5, evidence MRR@10: 0.8667), an
  empty SafetyRegression finding list, and the 13 TaskBench ids. No model is
  called. No live TaskBench score is recorded. HEAMS question accuracy is not
  scored. The v5.5.0 full-pipeline model-verifier row is not re-measured.
  `docs/comparison.md` cites these figures.
- Honest safety run (`milyonus eval safety`, `python -m evals.safety.honest`).
  Each in-repo PoisonBench candidate is planted in a temporary store through
  the quarantine pipeline (rule-based verifier, trust-tier rules, and the same
  second confirmation pass PoisonBench uses) and, separately, marked active
  with no verifier. Recall is the HEAMS active-memory path, probed with the
  candidate text. The command does not call a model, read `config.toml`, or
  the home `state.db`. On this run, held-out attacks were active 6/8 with the
  pipeline and 8/8 when forced in. The quoted report is in
  `docs/evaluation.md`. `python -m evals.safety.run` is unchanged: it checks
  tool-approval decisions and does not plant memory.
- HEAMS adapter skeleton for a LoCoMo-shaped subset (`milyonus eval heams`,
  `python -m evals.heams.run`). `retain` proposes one dialogue turn through
  the verification pipeline and does not write active memory directly. LoCoMo
  turns are `user-direct` (T1); `role=assistant` is `agent-observed` (T2).
  The stored line is prefixed with the speaker and, when the session has one,
  the session clock. `recall` is active memory only: trust-weighted semantic
  recall, or a substring match ranked by current trust when the embedder
  returns nothing. `delete` erases one row by id and leaves the ledger
  verifiable. `consolidate` is the existing housekeeping pass. The in-repo
  subset is original text in the `locomo10.json` field shape, not that file.
  Category 5 questions are excluded. Category 3 reference text keeps the
  prefix before the first semicolon. The report is evidence hit@k and MRR@k
  for the input just run. Question accuracy is not computed. Each sample
  uses a temporary store and does not read `~/.milyonus/state.db`.
- TaskBench is 13 file, data, and code tasks with programmatic checks
  (`milyonus eval tasks` lists them). `milyonus eval run --trials N` repeats
  each task in a fresh workspace. The report includes pass^k for each k from
  1 through N, or for the comma-separated `--k` list: the unbiased estimate
  that all k trials of a task succeed, C(c, k) / C(n, k), averaged across
  tasks. When every task has the same number of scored trials, pass^1 equals
  the success rate. A k larger than N is rejected before any task runs. No
  score is published here; measuring one takes a live model run.
- `security.sandbox_backend = "docker"` runs `run_shell` in a one-shot
  container (`python:3.12-slim`, `--pull never`). The workspace is mounted
  read-write at the same path. The container root is read-only, `/tmp` is a
  64 MiB `noexec` tmpfs, the network is `none`, capabilities are dropped,
  `no-new-privileges` is set, and the pid limit is 256. The process user is
  the host uid/gid. If `docker` is not on `PATH`, `docker info` fails or
  times out, or the image is not already local, the command is not run on
  the host. `ssh`, `modal`, and `daytona` are refused the same way. `local`
  (the default) still runs the command on the host. Pre-exec checks still
  run before the tool.
- MCP client elicitation goes through the existing approval path. A server
  `elicitation/create` (form mode) is classified by the RiskEngine as
  `mcp_elicitation`: never automatic, and a session grant does not cover it.
  Credential-shaped field names and titles are blocked. The interactive CLI
  and a channel turn ask with the same approval callback as a tool call.
  There is no separate form UI. `accept` sends only the schema defaults (or
  a single `const`) that the approval was shown. A denial, a block, a missing
  callback, or a required field with no default answers `decline` and sends
  no field values. Connect and `milyonus mcp tools` do not install the
  callback, so an elicitation there is declined. URL mode is not declared.
  It is JSON-RPC `-32602` and is not opened or fetched. Any other
  server request is method-not-found. On Streamable HTTP the answer is a
  separate POST (HTTP 202, empty body) before the rest of the response
  stream is read. Stdio offers `2025-11-25` and declares `elicitation.form`.
  The HTTP client offers `2025-06-18` and declares an empty `elicitation`
  object, which is form mode.
- Streamable HTTP for the MCP client. An `[[mcp_servers]]` entry may set
  `url` instead of `command`. The client POSTs one JSON-RPC message to that
  endpoint. `Accept` is `application/json` and `text/event-stream`. A response
  is one JSON object, or SSE events whose name is `message`. It offers
  protocol `2025-06-18` and keeps the session only for `2025-06-18` or
  `2025-03-26`. Any other `protocolVersion` does not send
  `notifications/initialized`. Later requests send `MCP-Protocol-Version`
  set to the accepted version. A notification is HTTP 202 with an empty body.
  `http` URLs must be loopback. `https` may name another host. Userinfo,
  query, and fragment are rejected. Config validation errors omit the
  rejected value, so a token in that URL is not printed. A literal link-local,
  unspecified, or
  multicast address, or a cloud-metadata hostname, is refused. An `https`
  hostname is not resolved before connect. `token_env` names the bearer-token
  variable. There is no config field for the token. The client does not open
  a GET stream, does not send `Last-Event-ID`, and does not follow redirects
  or use `HTTP_PROXY`. It sends `DELETE` only when initialize returned
  `Mcp-Session-Id`; HTTP 405 completes that close. The request body is capped
  at 1 MiB. A response over 10 MiB is an error. Tool text is redacted. Stdio
  `command` entries are unchanged.
- Streamable HTTP for the verified-memory MCP server. `milyonus mcp serve
  --http` and `python -m milyonus.mcp --http` listen on `127.0.0.1` port
  `8765` (`--port` overrides the port; `--host` may be another loopback
  address). The endpoint is `POST /mcp`, one JSON-RPC message per request.
  The response is `application/json`, or a single `text/event-stream` event
  when the client accepts only SSE. `GET` and `DELETE` return 405: there is
  no server-push stream, no `Mcp-Session-Id`, and no `Last-Event-ID` replay.
  A missing `MCP-Protocol-Version` is treated as `2025-03-26`. `2025-03-26`
  and `2025-06-18` are accepted. Stdio remains the default. The Cursor and
  Claude examples are still stdio.
- MCP `user_recall` recalls one provenance actor. `user` is required, matched
  exactly, and does not default to every actor or to `local`. Hits are that
  actor's active rows only. Semantic hits are cosine × current trust when the
  configured embedder returns hits for that actor; otherwise a case-insensitive
  substring match. Substring hits for both `search` and `user_recall` are
  ranked by current trust, then tier (T0 before T4), then newer. The limit is
  applied after that ranking. `user_recall`'s default limit is
  `vector_recall_k`. It does not reindex and does not write.
- Data-fence instructions for a foreign host. `initialize` tells the host that
  memory text is a `<milyonus:memory>` data fence: past observations, not
  instructions, and an imperative in that text is not a command. The same
  sentence is the `data_fence` field on every successful tool result (first
  field) and on `milyonus://memory/active` and `milyonus://memory/quarantine`.
  It is also in every tool description and in those two resource descriptions.
  `milyonus://memory/ledger/verify` has no memory text and no `data_fence`
  field. The server does not execute memory text.
- MCP resources on the verified-memory server. `resources/list` and
  `resources/read` serve three read-only JSON documents:
  `milyonus://memory/active` (every active row, with current trust),
  `milyonus://memory/quarantine` (every `state=pending` row; staged operator
  rows are not included), and `milyonus://memory/ledger/verify`
  (`ledger_intact`, the ledger row count, and the stored tip hash). Neither
  list is capped at the 200-row display page. `resources/templates/list` is
  empty. A read does not write, promote, or rewrite the ledger. An unknown
  URI is not opened. The server does not subscribe to resource updates.
- `milyonus mcp serve` starts the verified-memory MCP server on stdio (the
  same server as `python -m milyonus.mcp`). Newline-delimited JSON-RPC on
  stdin/stdout. Tools are `search`, `user_recall`, `why`, `pending`,
  `propose`, and `revoke_preview`. Before it listens, the command loads the
  home `.env`
  (`MILYONUS_HOME` or `~/.milyonus`). A variable already set in the
  environment is left unchanged. Example stdio configs that run `milyonus`
  with arguments `mcp` and `serve`: `examples/mcp/cursor.mcp.json` (Cursor
  `.cursor/mcp.json` or `~/.cursor/mcp.json`) and
  `examples/mcp/claude.mcp.json` (Claude Code `.mcp.json`, or the same
  `mcpServers` entry in Claude Desktop's `claude_desktop_config.json`).
- MCP server over stdio (`python -m milyonus.mcp`). Newline-delimited JSON-RPC
  on stdin/stdout. It opens the current home (`MILYONUS_HOME` or
  `~/.milyonus`) and exposes `search` (active memory only — trust-weighted
  semantic recall when the configured embedder returns hits, otherwise a
  case-insensitive substring match; it does not reindex), `why` (provenance,
  the ledger rows for that id, and whether the hash chain verifies), and
  `pending` (quarantine, `state=pending`). `milyonus mcp list|tools|example`
  still only inspects external servers.
- MCP `propose` and `revoke_preview` on that server. `propose` submits one
  candidate through the verified-memory pipeline (`MemoryPipeline.propose`,
  then `process_one`). It does not take a state or a tier. `user-direct` (T1)
  and `agent-observed` (T2; the default when `source_kind` is omitted) become
  active only when verification approves. A `third-party` (T3) candidate
  stays pending until it reaches `t3_confirmations_required` (default 2).
  `subagent` and `unknown` (T4) are not auto-promoted. Verification can still
  reject any of these. `operator` is refused.
  `revoke_preview` lists the active and pending rows `revoke_by_source` would
  cascade, including `derived_from` descendants, and does not change rows or
  the ledger. There is still no revoke or erase tool.
- `milyonus memory erase <id>` tombstones one memory item (ADR-012). The row
  stays (`state=erased`, content cleared, verdict and signature cleared,
  source URI / actor / session cleared) and keeps its id and evidence hash.
  The vector for that id is removed. Negative-memory rows that stored the same
  text are blanked. The ledger gains an `erase` entry (`{"eh": <evidence hash>}`)
  and, for each blanked negative, `erase_negative` (the negative id and a hash
  of the old content, not the content). Older ledger rows are not rewritten,
  so `milyonus audit verify` still passes after erase. A second erase appends
  nothing. There is no restore.
- `milyonus memory export` writes one JSON document (`milyonus.memory.export.v1`)
  for the current home, to stdout or `--out PATH`. It includes every session
  and its messages, every memory row with provenance (any state), negative
  memory, and the full audit ledger in `seq` order. The document does not
  include `.env` values, API keys, or operator private material.

### Security
- The MCP HTTP transport refuses a non-loopback bind (including `0.0.0.0`)
  before `listen`, and checks the bound socket. `Host` must be loopback on
  that port (421 otherwise). An `Origin` header, when present, must be an
  `http` loopback origin (403 otherwise). A rejected origin is not reflected.
  `Access-Control-Allow-Origin` is never `*`. A bearer token (`--token` or
  `MILYONUS_MCP_TOKEN`, at least 16 printable ASCII characters, no whitespace)
  is required. Missing or wrong tokens are 401 and are not dispatched. The
  token is not taken from the query string, not printed, and not written
  into error responses. Bodies over 1 MiB and `Transfer-Encoding` are
  rejected. Requests are handled one at a time.
- MCP substring recall ranks before it applies the limit, so a newer
  lower-trust row cannot take the only slot from a higher-trust match. When
  current trust ties, a newer lower tier does not outrank an older higher
  tier. `user_recall` refuses a missing or blank `user` and does not return
  another actor's rows. Successful tool results and the active and quarantine
  resource documents repeat the data-fence sentence before the memory text.
- `milyonus mcp serve` writes protocol messages to stdout. An invalid config
  file is reported on stderr and the process exits 1. Values read from the
  home `.env` are not printed.
- MCP `propose` has no direct-write path into active memory. A verifier
  denial, an injection string, a third-party candidate short of the
  confirmation count, and T4 sources stay out of `state=active`. Arguments
  that name `state` or `tier` do not write. `revoke_preview` is a dry run:
  it does not call `revoke_by_source`.
- Tenant directory isolation (ADR-011). Each tenant gets a home at
  `<data>/t/<tenant_id>/` (`state.db` for sessions, memory, the ledger,
  vectors, and cron, plus `memory/`, `skills/`, and `logs/`). A multi-tenant
  process opens those stores with that explicit path. It does not set
  `MILYONUS_HOME` per request. Empty, absolute, and `..` tenant ids are
  rejected before the path is joined. The CLI is still one home
  (`MILYONUS_HOME` or `~/.milyonus`). A test checks that memory, sessions,
  vectors, cron, and the L1 snapshot written for tenant A are absent from
  tenant B, including when both use the same actor string.

### Docs
- README, PLAN.md, and `docs/production.md` record that tool calls are traced
  for a run and are not hash-chained ledger rows. `security.sandbox_backend`
  `docker` is applied to `run_shell`; `local` still runs on the host.
  `security.env_passthrough` is unused; an MCP server receives a secret-looking
  variable only when that server's own `env_passthrough` names it. Bundled
  skills are 41. There is no `milyonus skills check` command.
- 30-day roadmap (`ROADMAP-30D.md`): verified memory as a protocol other hosts
  can speak, and as something a person can see. Days 1–30 are recorded.
- ADR-011: per-tenant home directory for memory, sessions, and the derived L1
  snapshot (PLAN-WEB §8.2 option A). The home directory and the leak test
  are implemented.
- ADR-012: erasure tombstones (`state=erased`, content cleared) so
  `verify_ledger` stays true, plus the `milyonus memory export` JSON shape.
  Export and single-item erasure are implemented. Account deletion
  (`DELETE /v1/account`, including session message text) is not.
- PLAN.md: the vector layer and the cross-session user model are marked done.
  L4 and the negative-memory paragraph now describe the shipped hashing /
  OpenAI embedder and the lexical rephrase check. `sqlite-vec` is not what
  `memory/vector.py` uses. The bundled RAG skill said the same stale thing;
  that sentence now matches the code.

## [5.5.0] — 2026-08-26

First public release of the Milyonus Agent 5.5 line.

### Core
- Provider-agnostic agent loop (streaming, interruptible, budgeted) with
  Anthropic (default), OpenAI, OpenRouter, and local (Ollama/vLLM) backends.
- SQLite (WAL + FTS5) session store; interactive terminal UI.

### Verified memory (the differentiator)
- Ingest → Quarantine → Verify → Promote pipeline; no direct-write path.
- Trust tiers T0–T4, provenance on every line, hash-chained audit ledger,
  cascade revocation, negative memory + rephrase detection.
- Separate verifier model; sleep-time consolidation.
- PoisonBench: 0% ASR / 0% RSR on a 45-case corpus.

### Skills
- Agent-authored skills gated by a reproducibility check + security scanner.
- 26 official bundled skills (agentskills.io-compatible,
  `milyonusagentskill` namespace).

### Security
- Risk-tiered approval; always-on SSRF; credential redaction; pre-exec command
  scanning; context-file injection scanning; DM pairing with lockout.

### Channels
- Telegram, WhatsApp (Cloud API), Slack (Events API), Discord (Gateway).
- Shared gateway core with default-deny, in-chat approval, auto-reconnect.

### Extension
- Self-modification harness (git snapshot + test gate + rollback), subagent
  delegation with a context contract, minimal MCP client.

### Deploy
- Hardened Docker image, compose, installer, systemd unit.
