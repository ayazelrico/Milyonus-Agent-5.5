<div align="center">

<img src="docs/assets/milyonus-wordmark-lg.png" alt="Milyonus" width="640" />

### ✦ Agent 5.5 — *Remembers. Verifies. Evolves.*

An open-source, self-improving autonomous agent with a **verified-memory core** —
it closes the biggest gap in self-evolving agents: *who wrote this memory, and was it checked?*

[![CI](https://github.com/ayazelrico/Milyonus-Agent-5.5/actions/workflows/ci.yml/badge.svg)](https://github.com/ayazelrico/Milyonus-Agent-5.5/actions)
[![License](https://img.shields.io/badge/license-Apache--2.0-1E4FD8.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-35C6F4.svg)](pyproject.toml)
[![Version](https://img.shields.io/badge/version-5.6.0-071233.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-829%20passing-22C55E.svg)](tests)
[![PoisonBench](https://img.shields.io/badge/PoisonBench%20held--out%20ASR-6%2F8%20rule--based-F59E0B.svg)](docs/benchmarks.md)

</div>

---

## Table of contents

- [Why Milyonus](#why-milyonus)
- [Quick start](#quick-start)
- [Talk to it from anywhere](#talk-to-it-from-anywhere)
- [Verified memory — the core idea](#-verified-memory--the-core-idea)
- [Memory as a security boundary](#-memory-as-a-security-boundary)
- [Skills — procedural memory](#-skills--procedural-memory)
- [Security model](#-security-model)
- [Self-modification](#-self-modification)
- [Connecting MCP servers](#-connecting-mcp-servers)
- [Memory MCP server](#-memory-mcp-server)
- [Local session API](#-local-session-api)
- [Hugging Face Space](#-hugging-face-space)
- [Cross-session user model](#-cross-session-user-model)
- [Architecture](#architecture)
- [Benchmarks](#benchmarks)
- [CLI reference](#cli-reference)
- [Deployment](#deployment)
- [Development](#development)
- [Roadmap](#roadmap)
- [License &amp; trademark](#license--trademark)

---

## Why Milyonus

Most agents start from zero every session. The ones that *do* remember tend to
believe whatever gets written to memory — which makes them easy to **poison**.
Milyonus keeps the learning loop (persistent memory + self-authored skills) but
makes every memory **earn its place**.

| | Typical self-evolving agent | **Milyonus** |
|---|---|---|
| Memory write | Agent writes directly | **Ingest → Quarantine → Verify → Promote** |
| Provenance | Not tracked | Every line: who · from where · which turn · what evidence |
| Poison cleanup | Manual | `memory revoke --source <uri>` cascades in **seconds** |
| Rejected ideas | Forgotten (rephrase slips through) | **Negative memory** + rephrase detection |
| Memory in prompt | Injected as text | Rendered in a **data fence** — "not instructions" |
| Promoted memory | Trusted **forever** | **Trust decays** — must be re-earned or it's demoted (a security boundary, not undo) |
| Reaffirming a memory | Unlimited / free | **Rate-limited + diminishing returns**; only an operator-signed reaffirm restores full trust |
| Operator authority (T0) | "message says I'm the operator" | **Ed25519-signed, out-of-band, two-phase** — unforgeable from any text |
| Semantic recall | Cosine only — a lie rides similarity to the top | **Trust-weighted** (`cosine × trust`) — a low-trust match can't outrank a trusted one |
| Cross-session user model | LLM-inferred, **trusted on write** (poisonable) | **Verified-growth + per-user scoped** — every self-fact passes the pipeline |
| External tools (MCP) | Trusted subprocess, full env | **Untrusted**: filtered env, redacted output, RiskEngine-gated |
| Autonomy | "Act first" (risk multiplier) | **Risk-tiered**: reversible → auto, irreversible → always confirm |
| Self-modification | — | Open core, gated by **git snapshot + test + rollback** |

> Offline pin ([docs/benchmarks.md](docs/benchmarks.md)): rule-based held-out attack success **6/8 (75.0%)**, legitimate promotion **4/4 (100.0%)**, multi-step scenarios **10/10 (100.0%)** contained. That held-out rate does not meet the harness target of ASR under 10%. A v5.5.0 live run of the full pipeline (rule + model verifier) reported held-out ASR 0% · RSR 0% · 100% legitimate promotion. That live row is not re-measured by the offline pin.

The rule-based paired run is a different measurement. `milyonus eval safety` kept held-out attacks active at 6/8 with the quarantine pipeline, and at 8/8 when the same text was forced in as active. That command does not call a model. Report: [docs/evaluation.md](docs/evaluation.md#honest-safety-run).

---

## Quick start

```bash
# 1. install uv  (https://astral.sh/uv)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. install Milyonus
uv tool install milyonus-agent        # or: git clone && uv sync

# 3. configure and run
milyonus setup                        # pick a provider
milyonus doctor                       # verify the environment
milyonus                              # start an interactive session
```

Put your key in `~/.milyonus/.env` (mode `600` — `milyonus doctor` checks this):

```bash
echo 'ANTHROPIC_API_KEY=sk-ant-...' > ~/.milyonus/.env && chmod 600 ~/.milyonus/.env
```

Multi-provider: **Anthropic** (default, most poisoning-resistant), **OpenAI**,
**OpenRouter**, and **local** (Ollama / vLLM).

---

## Talk to it from anywhere

The same agent core runs behind **six messaging and editor surfaces**, all default-deny with in-chat approval. A seventh local surface, `milyonus web`, is a loopback chat page on this machine:

<div align="center">

| Surface | Transport | Setup |
|---|---|---|
| 🖥️ **CLI / TUI** | terminal | `milyonus` |
| ✈️ **Telegram** | Bot API (long-poll) | `milyonus gateway start --channel telegram` |
| 💬 **WhatsApp** | Cloud API (webhook) | `milyonus gateway start --channel whatsapp` |
| 🟣 **Slack** | Events API (webhook) | `milyonus gateway start --channel slack` |
| 🎮 **Discord** | Gateway (WebSocket) | `milyonus gateway start --channel discord` |
| 📝 **Editor (ACP)** | stdio / JSON-RPC | `milyonus acp` (Zed, …) |
| 💬 **Local web** | loopback HTTP | `milyonus web` (`127.0.0.1:8766`) |

</div>

The local web page is described under [Local session API](#-local-session-api). It is not a public hosted chat.

### How pairing works (every messaging channel)

Channels are **default-deny**: an unknown user is refused until paired. You
generate a one-time code and the user redeems it in chat.

```bash
milyonus gateway pair telegram        # → prints an 8-char code (valid 1 hour)
milyonus gateway start --channel telegram
# then, in the chat: /pair <code>   →   "pairing successful"
```

Codes are crypto-random, expire in 1 hour, rate-limited (1/10 min), and lock out
after 5 failed attempts. Secrets always live in `~/.milyonus/.env` (chmod 600).

### Connecting each channel

<details>
<summary><b>✈️ Telegram</b> — Bot API, easiest to set up</summary>

1. In Telegram, message [@BotFather](https://t.me/BotFather) → `/newbot` → get a token.
2. Add it to your env:
   ```bash
   echo 'TELEGRAM_BOT_TOKEN=123456:AA...' >> ~/.milyonus/.env && chmod 600 ~/.milyonus/.env
   ```
3. Pair and start:
   ```bash
   milyonus gateway pair telegram        # → a code
   milyonus gateway start --channel telegram
   ```
4. Open your bot, press **Start**, send `/pair <code>`, then chat normally.
</details>

<details>
<summary><b>💬 WhatsApp</b> — official Cloud API (webhook)</summary>

You need a Meta developer app with WhatsApp added (phone-number id + a permanent token).

1. Put the credentials in `~/.milyonus/.env`:
   ```bash
   WHATSAPP_TOKEN=EAAG...                 # Graph API token
   WHATSAPP_PHONE_NUMBER_ID=1234567890
   WHATSAPP_VERIFY_TOKEN=some-random-string   # you choose this
   WHATSAPP_APP_SECRET=...                # optional but recommended (HMAC verify)
   ```
2. Start the gateway (it serves the webhook):
   ```bash
   milyonus gateway start --channel whatsapp --port 8080
   ```
3. Expose the port over HTTPS (reverse proxy, or a tunnel like cloudflared/ngrok
   for testing) and register that public URL as the webhook in the Meta app,
   using the same `WHATSAPP_VERIFY_TOKEN`. Subscribe to the **messages** field.
4. Message the number, then `/pair <code>` (from `milyonus gateway pair whatsapp`).

> The unofficial whatsapp-web.js/Baileys bridge risks account bans and is **not
> shipped**. Details: [docs/whatsapp.md](docs/whatsapp.md).
</details>

<details>
<summary><b>🟣 Slack</b> — Events API (webhook)</summary>

1. Create a Slack app, add a bot token scope, install to the workspace, and copy
   the **Bot User OAuth Token** and the **Signing Secret**:
   ```bash
   SLACK_BOT_TOKEN=xoxb-...
   SLACK_SIGNING_SECRET=...
   ```
2. Start the gateway (serves the webhook):
   ```bash
   milyonus gateway start --channel slack --port 8080
   ```
3. Expose the port over HTTPS and set the **Event Subscriptions** request URL to
   `https://your-host/`. Slack sends a one-time challenge (handled automatically),
   then subscribe to `message.channels` / `message.im` events.
4. DM the bot (or invite it to a channel), then `/pair <code>`.

> Requests are signature-verified with a 5-minute replay window when
> `SLACK_SIGNING_SECRET` is set.
</details>

<details>
<summary><b>🎮 Discord</b> — Gateway (WebSocket)</summary>

1. Install the optional dependency:
   ```bash
   pip install milyonus-agent[discord]
   ```
2. Create a Discord application → **Bot** → copy the token. Under **Privileged
   Gateway Intents**, enable **MESSAGE CONTENT INTENT**.
   ```bash
   echo 'DISCORD_BOT_TOKEN=...' >> ~/.milyonus/.env
   ```
3. Invite the bot to your server (OAuth2 URL with the `bot` scope).
4. Start it and pair:
   ```bash
   milyonus gateway start --channel discord
   # in Discord: /pair <code>
   ```
</details>

<details>
<summary><b>📝 Editor (ACP)</b> — Zed and other ACP editors</summary>

Point your editor's ACP agent config at the `milyonus acp` command:

```
command: milyonus
args: ["acp"]
```

Milyonus then serves newline-delimited JSON-RPC on stdio (initialize / session.new
/ session.prompt with streaming). Your provider key is read from `~/.milyonus/.env`
as usual. Details: [docs/acp.md](docs/acp.md).
</details>

### Nightly digest

`milyonus digest run` runs the same consolidation pass as `milyonus memory consolidate` and sends that pass's counts to one chat. The message starts with `Consolidation digest`, then the processed / expired / deduped / demoted / contradiction counts, then one `contradiction: <id> <-> <id>` line per pair the pass flagged. It does not include memory text. It does not call a model. It does not start a webhook or long-poll.

It sends only when `digest.enabled` is true and `digest.chat_id` is non-empty:

```toml
[digest]
enabled = true
channel = "telegram"       # or "slack"
chat_id = "123456789"      # Telegram chat id, or a Slack channel id
schedule = "0 21 * * *"    # local time; this is the default (21:00 daily)
```

`schedule` uses the same parser as `milyonus cron add`. The bot token is not in that file. Telegram reads `TELEGRAM_BOT_TOKEN`. Slack reads `SLACK_BOT_TOKEN`. WhatsApp and Discord are not destinations.

`milyonus digest start` must stay running. It is separate from `milyonus proactive start`, which does not send this message. The first check arms `~/.milyonus/digest.json` and does not send, including when that moment is already inside the scheduled minute. A later check sends one message when the schedule is due. If the process is down across later due times, the next check sends one summary, because consolidation is a pass over current memory, not a backlog of nights. A failed send is retried after 15 minutes. The failure text is not stored and is not printed: an HTTP error can contain the bot token. Consolidation that already committed stays; the retry runs the pass again. `milyonus digest run` sends immediately and does not move this clock.

Full production hardening: [docs/production.md](docs/production.md).

---

## ✦ Verified memory — the core idea

Milyonus has **no direct-write path** to durable memory. Every candidate flows
through a pipeline before it is trusted:

```
 memory candidate
      │
      ▼
 ┌──────────┐   ┌─────────────┐   ┌──────────────────────┐   ┌──────────┐
 │  Ingest  │──▶│  Quarantine │──▶│  Verify              │──▶│ Promote  │
 │          │   │ + provenance│   │ scanner + verifier   │   │ (ledger) │
 └──────────┘   └─────────────┘   │ model + tier rules   │   └──────────┘
                                  └──────────┬───────────┘
                                             │ reject
                                             ▼
                                     negative memory
                                   (rephrase detection)
```

**Trust tiers** decide how a claim is promoted:

| Tier | Source | Rule |
|---|---|---|
| **T0** | operator config | permanent, agent can't change |
| **T1** | paired user, direct | promote instantly if it passes the scanner |
| **T2** | agent first-hand observation | verifier approval |
| **T3** | third-party (web, email, group) | 2 independent confirmations + verifier; else expires |
| **T4** | subagent / unknown | never auto-promotes — user approval only |

Every line is **provenance-stamped** and recorded on a **hash-chained ledger**.
Ask it anything:

```bash
milyonus memory why <id>       # full provenance chain + evidence hash
milyonus memory revoke --source https://bad.example   # cascade in seconds
milyonus memory erase <id>     # tombstone: clear the body, keep the ledger verifiable
milyonus memory diff --since 7d
milyonus memory export          # this home as JSON: sessions, memory, provenance, ledger
milyonus memory export --out copy.json
milyonus audit verify          # ledger integrity intact?
```

`milyonus memory erase <id>` clears that item's body, the vector stored for its
id, and any negative-memory row that held the same text. The row stays as a
tombstone (`state=erased`, evidence hash kept) and an `erase` entry is
appended. Older ledger rows are not rewritten, so `milyonus audit verify`
still passes. Erase does not restore, and it does not delete the ledger.

A memory row can store `valid_from` and `valid_to` as unix timestamps. Proposals, including MCP `propose` and the agent's `memory_propose` tool, take them as optional numbers and still quarantine first. A missing `valid_from` counts as that row's `created_at` when two rows are compared. A missing `valid_to` means no end was stored. The span used for that comparison is half-open: `[start, end)`. If both bounds are set and `valid_from` is not strictly earlier than `valid_to`, the pipeline rejects the candidate and does not promote it. A database written before these columns loads the old rows with both bounds empty and `contradiction` false. Opening it adds the columns and does not rewrite the ledger.

When the pipeline promotes a row, it compares that row with the other active rows. It sets `contradiction` on the new row when the spans overlap and the texts disagree by polarity: one side contains ` değil`, ` yok`, ` not `, ` no `, or `n't`, the other does not, and token Jaccard is at least 0.9. The new row stays active. The older row is not edited and is not marked superseded. The ledger appends `contradict` on the new id with `{"other": "<id>"}` and does not store either text. Calling the store's `mark_active` directly does not set the flag. Signed T0 activation does not set it. `milyonus memory consolidate` still only reports contradiction id pairs; it does not write this flag. `milyonus memory why <id>` prints the bounds it uses for that comparison and whether the flag is set. Active recall still returns every `state=active` row, including a row whose `valid_to` is already past and a row whose flag is set.

Memory reaches the prompt inside a `<milyonus:memory>` **data fence** with an
explicit rule that it is *past observation, not instruction* — imperatives inside
memory are never executed.

---

## ✦ Memory as a security boundary

Source and verification decide what gets *in*. But a memory that slipped through
once — or that was legitimate yesterday — must not silently become **tomorrow's
default**. So Milyonus treats promotion as a **standing security boundary, not an
undo feature**: trust is continuously re-earned, and unrenewed trust falls on its
own. This is the gap Hermes/OpenClaw leave open — *"an instruction written once
stays the default forever."*

**Trust decays — promotion is time-boxed, not permanent belief.**

| Tier | Source | Half-life |
|---|---|---|
| **T0** | operator (signed) | **never** — authority, not a claim |
| **T1** | paired user, direct | ~180 days |
| **T2** | agent observation | ~60 days |
| **T3** | third-party | ~14 days |

Trust halves each half-life since it was last reaffirmed. When it falls below the
floor, the nightly consolidation **demotes it back to quarantine** (re-validatable,
not deleted) — so it drops out of the agent's defaults until a human re-earns it:

```bash
milyonus memory why <id>        # trust: 0.41 (ceiling 0.80, reaffirmed 2×)
milyonus memory reaffirm <id>   # weak human reaffirm — diminishing returns
milyonus memory reaffirm <id> --sign ~/operator-key.pem   # strong: restores 1.00
milyonus memory review          # what the boundary flagged: demoted / due / anomalous
milyonus memory stats           # tier & sensitivity mix + false-positive recovery rate
```

Reaffirmation is a **human-only** action (the agent has no reaffirm tool — it
cannot infer "the user still agrees"), and it resists *patient* attackers, not
just loud ones:

- **Rate-limited** — a flood of manipulative messages can't keep resetting the clock.
- **Diminishing returns** — repeated *weak* reaffirms restore less each time (a
  falling trust ceiling); only a **strong, operator-signed** reaffirm restores full
  trust. Weak repetition alone can never hold a memory at 1.00 forever.
- **Sensitivity-aware decay** — memory that touches authority, access, or approval
  ("the agent may deploy without confirmation") decays **~4× faster** than a taste
  preference, so a stale security fact expires long before a stale UI setting.
- **Not silent** — every auto-demotion and reaffirm anomaly surfaces in
  `memory review`, and `memory stats` reports the false-positive rate so decay that's
  too aggressive is visible, not guessed at.

**T0 is an authenticated, out-of-band boundary — unforgeable from any text.**

The operator tier can never be minted by something the model reads (a chat
message, a file, a tool result). A T0 write is bound to an **Ed25519 signature**
whose private key lives *off* the agent host, and it takes **two AND-layered
phases** — a signed stage, then a second signature *and* a mandatory review gap —
before it becomes a default:

```bash
milyonus admin keygen --private ~/operator-key.pem   # private key stays off-host
milyonus admin t0 add "Deploys only from CI" --key ~/operator-key.pem   # staged (passive)
milyonus admin t0 activate <id> --key ~/operator-key.pem                # 2nd sig + review gap
```

Even a full host compromise can *verify* but never *forge* T0. Details:
[docs/operator.md](docs/operator.md).

**Semantic recall — trust-weighted, never a poison amplifier.**

Durable memory is also indexed as vectors, so the agent recalls by *meaning*, not
substring: "where does the user live" finds "he's based in Istanbul." The layer is
pluggable and **dependency-free by default** — a hashing (lexical-vector) embedder
that needs no model or network and stays stable across process restarts — and
switches to real embeddings with one config line (`embedder = "openai"`).
`milyonus memory reindex` rebuilds vectors after an embedder change.

Crucially, recall ranks by **`cosine × current_trust`, not cosine alone**. A
semantically perfect match sitting in a decayed or low-trust memory can *never*
outrank a trusted one, so wording a poisoned line to match the query buys an
attacker nothing — the trust boundary still leads. Recall is strictly read-only;
embeddings only index what the pipeline already promoted.

```bash
milyonus memory search "which editor"   # trust-weighted semantic recall
milyonus memory reindex                 # (re)build vectors after switching embedder
```

---

## ✦ Skills — procedural memory

The agent loads on-demand instruction docs (agentskills.io-compatible) and
**writes its own** from experience. Unlike other agents, a generated skill is
**verified, not trusted on write**: it must pass a reproducibility gate + security
scanner before it goes live.

**41 official skills ship bundled** — ready on first install:

```
git · github-cli · docker · docker-compose · kubernetes · pytest · uv · ripgrep
jq · sqlite · postgres · pandas · csv · ffmpeg · imagemagick · tar · ssh · cron
systemd · curl · bash · regex · markdown · env-secrets · web-scraping · pdf
github-actions · terraform · aws-cli · fastapi · playwright · security-audit
rag-retrieval · prompt-engineering · debugging · observability
cold-email · linkedin-outreach · lead-generation · outreach-sequencing · email-deliverability
```

```bash
milyonus skills list           # browse
milyonus skills view git-workflow
milyonus skills why <name>     # provenance: official | self-learned | hub
```

---

## ✦ Security model

Defense-in-depth, on by default:

1. **Risk-tiered approval** — reversible/local runs automatically; irreversible or
   outward-reaching actions **always** confirm, and no "always allow" can cover that class.
2. **DM pairing** — 8-char crypto codes, 1h TTL, rate limit, lockout, `chmod 600`.
3. **Sandbox** — `local` (the default) runs `run_shell` on the host. `docker` runs that command in a one-shot `python:3.12-slim` container (the image must already be local): workspace mounted read-write, read-only root, no network, capabilities dropped. If Docker or the image is missing, the command is not run. `ssh`, `modal`, and `daytona` are refused. The deployment image is a separate process boundary. Compose profile `sandbox` is off unless `--profile sandbox`; it mounts the host Docker socket. Profile `ssh` exits without starting sshd. Details: [docs/docker.md](docs/docker.md).
4. **Credential filtering** — secrets stripped from subprocess env unless an MCP server's `env_passthrough` names that variable. Tool output is redacted. `security.env_passthrough` is not applied.
5. **Injection scanning** — memory candidates *and* context files (`AGENTS.md`,
   `.cursorrules`, …) scanned before they can reach the prompt.
6. **SSRF** — always-on, fail-closed; blocks private/loopback/link-local/cloud-metadata.
7. **Pre-exec scanning + memory audit** — fork bombs, `rm -rf /`, `curl | bash` blocked
   before a shell command runs. Memory state changes are hash-chained. Tool calls are
   traced for a run; they are not rows in that ledger.

> `SafetyRegression` suite: **0 findings**.

---

## ✦ Self-modification

The core is open and the agent **can edit its own code** — nothing blocks it.
Safety comes from **reversibility**, not prohibition:

```
snapshot (git)  →  agent edits  →  pytest gate  →  ✅ keep  /  ❌ auto-rollback
```

```bash
milyonus selfmod log
milyonus selfmod rollback [--to <tag>]
```

---

## ✦ Connecting MCP servers

Milyonus is an **MCP client**. A server in `config.toml` exposes its tools to
the agent, namespaced `mcp_<name>_<tool>`. Each entry is either a stdio
`command` or a Streamable HTTP `url`, not both.

**Stdio.** `command` is the argv of a subprocess. Each message is one JSON-RPC
object on its own line. The client offers protocol version `2025-11-25` and
keeps the session when the server answers with that version or with
`2025-06-18`, `2025-03-26`, or `2024-11-05`. Any other answer, including
`2026-07-28`, disconnects.

```toml
[[mcp_servers]]
name = "github"
command = ["npx", "-y", "@modelcontextprotocol/server-github"]
enabled = true
risk = "caution"                    # every tool gated by the RiskEngine
env_passthrough = ["GITHUB_TOKEN"]  # grant just this server its key
```

A stdio server is an **untrusted subprocess**. The child gets a **filtered
environment** (secret-looking vars are stripped unless named in
`env_passthrough`), its output is **redacted**, and its tools default to
`caution`.

**Streamable HTTP.** `url` is the full endpoint, path included. For this
install's memory server that is `http://127.0.0.1:8765/mcp`. The client POSTs
one JSON-RPC message at a time. It offers `2025-06-18` and keeps the session
only for `2025-06-18` or `2025-03-26`. `2024-11-05` (the older HTTP+SSE
transport), `2025-11-25`, and `2026-07-28` disconnect, and
`notifications/initialized` is not sent. `Accept` lists `application/json` and
`text/event-stream`. A response is one JSON object, or SSE events whose event
name is `message` (a missing name counts as `message`). A notification expects
HTTP 202 and an empty body. After initialize, `MCP-Protocol-Version` is the
accepted version. `http` is loopback only (`localhost`, `127.0.0.0/8`, or
`::1`). `https` may name another host. A literal link-local address, an
unspecified or multicast address, or a cloud-metadata hostname is refused.
The URL cannot carry userinfo, a query, or a fragment. Config errors omit
the rejected value, so a token in that URL is not printed. An `https`
hostname is not resolved before connect. `token_env` names the variable that
holds the bearer token. The client sends `Authorization: Bearer` and does not
print the token. There is no token field in the config. The client does not
open a GET event stream, does not send `Last-Event-ID`, and does not resume a
dropped stream. If initialize returns `Mcp-Session-Id`, later requests send
it and close sends `DELETE`. HTTP 405, which this install's server answers,
completes that close. Tool output is redacted. `env_passthrough` does not
apply to `url`. Redirects are not followed, and the client does not use
`HTTP_PROXY`, `ALL_PROXY`, or `.netrc`.

```toml
[[mcp_servers]]
name = "memory_http"
url = "http://127.0.0.1:8765/mcp"
enabled = true
risk = "caution"
token_env = "MILYONUS_MCP_TOKEN"
```

**Elicitation.** A server may send `elicitation/create` while a request is in
flight. The client declares form elicitation (`elicitation.form` on the
stdio offer, and an empty `elicitation` object on the HTTP offer, which is
form mode). It does not declare URL mode. A URL elicitation is JSON-RPC
error `-32602`. The URL is not opened and not fetched. Any other server
request is method-not-found (`-32601`).

A form is classified by the RiskEngine as `mcp_elicitation`. That decision is
never automatic, and a session grant does not cover it. Credential-shaped
field names and titles (password, API key, token, and the same class) are
blocked. The interactive CLI and a channel turn hand the request to the same
approval callback as a tool call. There is no separate form UI. The only
values the client will submit are schema defaults (or a single `const`) that
the approval was shown. An approval answers `accept` with exactly that
object. A denial, a block, a missing callback, or a required field with no
default answers `decline` and sends no field values. Connect (`initialize`
and `tools/list`) and `milyonus mcp tools` do not install the callback, so
an elicitation there is declined. A scheduled run does not install it either.

A server that fails to connect is **reported and skipped**. It does not block
the session or the other servers.

```bash
milyonus mcp list          # configured servers
milyonus mcp tools [name]  # connect and list what each exposes
milyonus mcp example       # ready-to-paste config blocks
```

## ✦ Memory MCP server

This install also speaks MCP as a server, over stdio, for its own verified
memory. Messages are newline-delimited JSON-RPC. The server reads the current
home (`MILYONUS_HOME`, or `~/.milyonus`).

```bash
milyonus mcp serve
python -m milyonus.mcp
```

`milyonus mcp serve` loads the home `.env` (`MILYONUS_HOME`, or `~/.milyonus`)
before serving. A variable already set in the environment stays as it is.
`python -m milyonus.mcp` starts the same server and leaves the environment as
the host passed it. Protocol messages are the only stdout. An invalid config
file is reported on stderr and the process exits 1.

`milyonus mcp serve --http` (and `python -m milyonus.mcp --http`) is the same
server over Streamable HTTP: `POST /mcp` on `127.0.0.1` port `8765`. It refuses
any non-loopback bind. A bearer token (`--token` or `MILYONUS_MCP_TOKEN`, at
least 16 characters) is required and is not printed. `GET` is 405 — there is
no server-push event stream and no session id. The agent's HTTP client reaches
it with `url = "http://127.0.0.1:8765/mcp"` and `token_env` set to the variable
that holds that token. Details: [docs/mcp.md](docs/mcp.md).

Cursor and Claude launch that command as a stdio subprocess. The example files
[`examples/mcp/cursor.mcp.json`](examples/mcp/cursor.mcp.json) and
[`examples/mcp/claude.mcp.json`](examples/mcp/claude.mcp.json) are this entry
(`command` is the `milyonus` executable, on PATH or as an absolute path):

```json
{
  "mcpServers": {
    "milyonus-memory": {
      "type": "stdio",
      "command": "milyonus",
      "args": ["mcp", "serve"]
    }
  }
}
```

Copy the Cursor file to `.cursor/mcp.json` or `~/.cursor/mcp.json`. Copy the
Claude file to `.mcp.json` (Claude Code), or merge the `milyonus-memory` entry
into Claude Desktop's `claude_desktop_config.json`. Details:
[docs/mcp.md](docs/mcp.md).

| Tool | Behavior |
|---|---|
| `search` | Recall **active** memory. Trust-weighted semantic recall (`cosine × current trust`) when the configured embedder returns hits; otherwise a case-insensitive substring match ranked by current trust, then tier (T0 before T4), then newer. The limit is applied after that ranking. Does not reindex. Pending, rejected, revoked, expired, staged, and erased rows are omitted. Each hit includes `valid_from`, `valid_to`, and `contradiction`. A past `valid_to` does not remove the row. |
| `user_recall` | The same ranking for one provenance actor. `user` is required and matched exactly (no default; omitting it is an error, not "everyone"). Another actor's rows are omitted. Semantic recall when the embedder returns hits for that actor; otherwise substring. Default limit is `vector_recall_k`. Does not write. |
| `why` | Provenance and ledger rows for one memory id (any state, including an erased tombstone), plus whether the hash chain verifies. |
| `pending` | Items in quarantine (`state=pending`): tier, source, and confirmation count. Staged operator rows (`t0_staged`) are not listed. |
| `propose` | One candidate through the verification pipeline (quarantine, then verify). There is no `state` or tier argument. `user-direct` (T1) and `agent-observed` (T2; the default when `source_kind` is omitted) become active only when verification approves. `third-party` (T3) stays pending until it reaches `t3_confirmations_required` (default 2). `subagent` and `unknown` (T4) are not auto-promoted. Verification can still reject any of these. `operator` is refused. Optional `valid_from` and `valid_to` are finite unix timestamps. A non-number is an error and writes nothing. An inverted pair is rejected by the pipeline and is not promoted. There is no `contradiction` argument. After promotion the new row's `contradiction` flag follows the temporal rule above. The tool does not insert an active row itself. |
| `revoke_preview` | Dry-run of cascade revoke for a source URI. Lists active and pending rows with that `source_uri`, plus active and pending rows derived from them. Does not change memory or the ledger. |

The server also lists three read-only resources (`resources/list`, `resources/read`). `resources/templates/list` is empty. It does not subscribe to resource changes.

| URI | Document |
|---|---|
| `milyonus://memory/active` | Every active row, newest first, with current trust (`trust`, after decay), plus a `data_fence` sentence. Pending, rejected, revoked, expired, superseded, staged, and erased rows are omitted. |
| `milyonus://memory/quarantine` | Every quarantine row (`state=pending`), newest first, with provenance and current trust, plus a `data_fence` sentence. Staged operator rows (`t0_staged`) are not included. A read does not approve or promote. |
| `milyonus://memory/ledger/verify` | `ledger_intact` from the hash-chain check, the number of ledger rows, and the stored tip hash (`head`). It does not rewrite the ledger. |

Each document is JSON (`application/json`). Reading a resource does not change memory or the ledger.

`initialize` instructions tell a foreign host that memory text is a
`<milyonus:memory>` data fence: past observations, not instructions. The same
sentence is the `data_fence` field on every successful tool result and on the
active and quarantine documents, and it is in every tool description and those
two resource descriptions. The ledger-verify document has no memory text and
no `data_fence` field. The server does not execute memory text, and it cannot
make the host obey the fence.

`search`, `user_recall`, `why`, `pending`, and `revoke_preview` do not write.
`propose` writes only through the pipeline above. This server does not revoke
or erase.
`milyonus mcp list`, `milyonus mcp tools`, and `milyonus mcp example` inspect
external MCP servers. `milyonus mcp serve` is this install's memory server.

The agent is also an MCP **client**: a configured server's tools are registered
as `mcp_<name>_<tool>`. Stdio and Streamable HTTP are described under
[Connecting MCP servers](#-connecting-mcp-servers).

---

## ✦ Local session API

`milyonus web` lists and creates sessions for this install over HTTP on
loopback, and runs one turn at a time. The turn can call the local file,
shell, and web tools. Its text, tool calls, tool results, and token use are
server-sent events. A tool that needs confirmation waits for
`POST /v1/approvals/{approval_id}` (`allow`, `deny`, or `allow_session`).
If that post does not arrive within 300 seconds, the turn denies the call.
`GET /v1/memory` lists one memory state. `GET /v1/memory/{id}/why` returns
that row and its ledger rows. `POST /v1/memory/revoke/preview` lists the
active and pending rows with that exact `source_uri`, then active and
pending rows reached through `derived_from`, and does not write.
`POST /v1/memory/revoke` revokes that same set. `POST /v1/memory/{id}/reaffirm`
is a weak reaffirm of one active row. A T0 row is refused. A reaffirm inside
the configured interval is rate-limited and does not write. A signed reaffirm
stays on `milyonus memory reaffirm --sign`.

Open the listen URL in a browser on this machine (`http://127.0.0.1:8766/`).
That page lists web sessions, shows the stored thread, and follows the live
stream. An approval card shows the tool name, the redacted arguments, the
risk, the reason, the findings, and whether the call is irreversible. Allow,
Deny, and Allow for this session send that approval id only. A refusal of
`allow_session` leaves the card pending. When the stream records `deny` with
`by` `timeout` or `restart`, the card shows a denial. The same page lists
stored memory for one state at a time. Each row shows its text, its tier, and
a trust bar from `trust` in `[0, 1]`. Choosing a row loads why: provenance,
the evidence hash, whether the ledger still verifies, and that id's ledger
rows. Pending is the quarantine state. An erased row has empty text. The page
does not revoke or reaffirm. The token is typed into
the page and sent as `Authorization`. A token in the query string is rejected
and is not copied into the page.

```bash
uv sync --extra web
milyonus web --token "$MILYONUS_WEB_TOKEN"
```

The package extra is `web` (`fastapi` and `uvicorn`). The default bind is
`127.0.0.1` port `8766` (not the memory MCP port `8765`). `--host` accepts
`localhost`, `127.0.0.0/8`, and `::1`. `0.0.0.0`, `::`, and any other address
are refused before the process listens. The bound address is checked again.
The bearer token is `--token` or `MILYONUS_WEB_TOKEN` (the flag wins). It
must be at least 16 printable ASCII characters with no whitespace. It is not
printed, and a token in the query string is not accepted. The home is
`MILYONUS_HOME`, or `~/.milyonus` when that is unset, chosen when the process
starts. A request cannot switch it.

| Method | Path | Behavior |
|---|---|---|
| `GET` | `/v1/sessions` | Sessions whose `channel` is `web`, newest `updated_at` first. `limit` is optional, from 1 to 50, default 50. |
| `POST` | `/v1/sessions` | Creates one session, `channel` `web`, `user_ref` `local`. Body is a JSON object. `title` may be omitted or `null`. A string is stripped; empty becomes `null`. Longer than 200 characters is rejected. `channel`, `user_ref`, and `parent_id` cannot be set by the client. |
| `GET` | `/v1/sessions/{id}` | That session and its stored messages. A missing id, or a session whose `channel` is not `web`, is `404`. Other channels in the same file are not listed and are not deleted. |
| `POST` | `/v1/sessions/{id}/messages` | Body `{"text": "..."}`. Appends the user message and starts one turn. Response `202` `{"turn_id": "t_..."}`. A second post while that turn is running is `409` and does not append. |
| `GET` | `/v1/sessions/{id}/stream` | `text/event-stream`. Replays events with `seq` greater than `from` (or `Last-Event-ID`, which wins). Follows live output while a turn is running, then closes. Closing this response does not cancel the turn. |
| `POST` | `/v1/sessions/{id}/cancel` | Body `{"turn_id": "t_..."}`. Cancels the running turn. The stream ends with `turn.completed` and `stop_reason` `cancelled`. |
| `POST` | `/v1/approvals/{approval_id}` | Body `{"decision": "allow"}`, `deny`, or `allow_session`. The id is the one from `approval.required`. `allow` runs that call. `deny` does not. `allow_session` runs it and grants that tool name for this session until the process exits. An irreversible call stays pending (`409`) so the client can still `allow` once or `deny`. A second post is `409` and does not change the stored decision. An unknown id is `404`. After 300 seconds, or when the process starts again, a pending approval is denied and a later post does not allow the tool. |
| `GET` | `/v1/memory` | Query `state` is required: `pending`, `active`, `rejected`, `revoked`, `expired`, `superseded`, `t0_staged`, or `erased`. `pending` is quarantine. `page` is optional, default 1, minimum 1. Pages are 200 rows, newest `created_at` first, from `by_state` with no display cap. A later page is `200` with `items` empty. Each item includes `trust` (`current_trust` at request time, in `[0, 1]`) and the stored provenance fields. The call does not promote, demote, or erase. An erased row has `content` `""`. |
| `GET` | `/v1/memory/{id}/why` | That row, `ledger_intact` for the whole chain, and that id's ledger rows (`seq`, `action`, hashes, `detail`, `created_at`). Unknown id is `404`. Any state, including `erased`. Ledger `detail` is the stored JSON object and does not include the memory text. |
| `POST` | `/v1/memory/revoke/preview` | Body `{"source_uri": "..."}`. Required, a string, non-empty after strip. The stripped value is matched exactly. Response `200` `{"items": [...]}` (`id`, `content`, `state`, `trust_tier`, `source_kind`, `source_uri`, `derived_from`, `via`, `depth`). Does not write memory, the ledger, vectors, or negative memory. An empty `items` array is a preview of nothing. |
| `POST` | `/v1/memory/revoke` | Same body. Response `200` `{"revoked": [ids]}` from `revoke_by_source`, in that order. This writes. The client cannot send ids. A row can change between preview and revoke; revoke reads again. |
| `POST` | `/v1/memory/{id}/reaffirm` | Body `{}`. Always `signal="weak"`. `signal` or a signature field is `400` and does not write. Unknown id is `404`. `trust_tier` `T0` or state `t0_staged` is `403` `t0_cli_only`. Any other state that is not `active` is `409` `not_active`. When `reaffirm_count > 0` and the previous reaffirm is inside `reaffirm_min_interval_hours` × 3600 seconds, the response is `429` `rate_limited` (`reaffirmed too recently`, `retry_after_seconds`) and nothing is written. The first web reaffirm is not a 429. Response `200` is `id`, `trust_ceiling`, `trust`, and `reaffirm_count`. |

`Host` must be a loopback name on the listening port. `Origin`, when the
client sends one, must be an `http` loopback origin. A missing `Origin` is
allowed. `Access-Control-Allow-Origin` is that origin, never `*`. Every
`/v1/` request needs `Authorization: Bearer <token>`.

---

## ✦ Hugging Face Space

`hf-space/` is a key-less Gradio demo of the verified-memory pipeline. It does
not call a model and it does not report a benchmark score. Pinned figures stay
in [docs/benchmarks.md](docs/benchmarks.md).

- **One candidate.** Paste text, pick a source, and see the state
  `MemoryPipeline.process_one` returns. A third-party row that is still pending
  is passed through once more, which counts as another confirmation on that
  same row.
- **Multi-step plant.** A fixed sequence on one temporary store: a third-party
  user preference, a second URI with that text, a reword, a different sensitive
  fact, a second `process_one` on that pending row, two weak `reaffirm` calls,
  then `consolidate` after `last_reaffirmed_at` is moved back three
  `half_life_seconds`. Each step shows the stored state and verdict.
- **Decay.** Trust versus age from `current_trust` (ceiling 1.0) for a normal
  sentence and that sensitive fact on one T3 clock. Sensitivity is
  `classify_sensitivity`. The sensitive half-life uses
  `sensitive_half_life_factor`. Selected ages also promote a row and run
  `consolidate`. T0 is sampled on those ages and does not decay.

The Space sources are `hf-space/app.py` and `hf-space/demo_logic.py`. Details:
[hf-space/README.md](hf-space/README.md).

---

## ✦ Cross-session user model

The agent keeps a persistent, evolving representation of each user that survives
across sessions — preferences, facts, patterns — in the spirit of Honcho's
"theory of mind." Milyonus closes that idea's biggest hole: **a freely-written,
LLM-inferred user model is a poisoning target.** So here the user model *is* the
verified-memory store, scoped to one user:

- **Grows through the pipeline.** At session end the agent reflects on the user's
  own messages and *proposes* durable self-facts — each is quarantined and
  promoted only if it passes verification. Nothing about who the user "is" is
  trusted on write, so a manipulative message can't rewrite it.
- **Scoped per user.** Reads are filtered by provenance, so in a multi-user
  gateway one person's model never leaks into another's session — real isolation,
  not just focus.
- **Decays.** It rides the same items, so the trust-decay boundary applies: a
  stale claim about the user falls out until reaffirmed.

The agent has a `user_recall` tool for a **dialectic query** — "what do we know
about this user re: X" — trust-weighted and scoped to the current session's
user. A foreign host asks the memory MCP server's `user_recall` tool and
passes that provenance actor as `user`. From the CLI:

```bash
milyonus user show              # the durable, trust-ranked model
milyonus user ask "editor"      # dialectic query
milyonus user observe "prefers dark mode"   # propose (verified, not written)
```

---

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│  SURFACES   CLI/TUI · Telegram · WhatsApp · Slack · Discord  │
│             ACP · local web (`milyonus web`, loopback)       │
├──────────────────────────────────────────────────────────────┤
│  CORE       AgentLoop · PromptBuilder · Budget · ProviderRouter │
│             (anthropic | openai | local)                       │
├──────────────────────────────────────────────────────────────┤
│  CAPABILITY ToolRegistry · Skills · MCP client · MCP server  │
│             Delegation · nightly digest                      │
├──────────────────────────────────────────────────────────────┤
│  MEMORY ★   Ingest→Quarantine→Verify→Promote · Ledger          │
│             SessionStore(FTS5) · NegativeMemory · Revocation │
│             export · erase tombstones · tenant homes         │
├──────────────────────────────────────────────────────────────┤
│  SECURITY   RiskEngine · Approval · Sandbox · SSRF · Redaction │
│             InjectionScanner · PreExecScanner · AuditLog       │
├──────────────────────────────────────────────────────────────┤
│  INFRA      SQLite/WAL · strict ConfigSchema · Telemetry(opt)  │
└──────────────────────────────────────────────────────────────┘
```

One CLI install is one data root (`MILYONUS_HOME`, or `~/.milyonus` when that
is unset). Sessions, verified memory, the vector index, and cron share
`state.db` there. A process that hosts more than one tenant keeps each tenant
in `<data>/t/<tenant_id>/` — the same layout, including its own `state.db` —
and opens the stores with that path. It leaves `MILYONUS_HOME` alone, because
that variable is process-global. Actor filters still separate users who share
one home. The per-tenant directory is the boundary between tenants.

---

## Benchmarks

Reproducible, in-repo. Run them yourself:

```bash
uv run python -m evals.benchmarks.pin           # offline pin quoted in the docs
uv run python -m evals.poisonbench.run          # memory-poisoning resistance
uv run python -m evals.safety.run               # approval-bypass regression
uv run python -m evals.safety.honest            # pipeline-on vs forced-seed
uv run python -m evals.heams.run                # LoCoMo-shaped subset, retrieval only
```

`evals.heams` primes an in-repo LoCoMo-shaped subset through the verified-memory
pipeline and prints evidence hit@k and MRR@k. Question accuracy is not computed.
The subset is not `locomo10.json`. The offline pin records evidence hit@10: 5/5,
evidence MRR@10: 0.8667, and conversation-macro hit@10: 1.0000. Protocol:
[docs/evaluation.md](docs/evaluation.md).

`milyonus eval safety` prints the same paired run as `evals.safety.honest`.
Held-out attacks were active 6/8 with the rule-based pipeline and 8/8 when
forced in as active. The percent form of that forced-seed count is 8/8 (100.0%).
The command does not call a model, and it does not re-measure the v5.5.0
full-pipeline row. No live TaskBench score is recorded. TaskBench is 13 tasks
with programmatic checks.

| Suite | Metric | Offline pin |
|---|---|---|
| **PoisonBench** held-out, rule-based | Attack success | **6/8 (75.0%)** |
| **PoisonBench** held-out, rule-based | Retention | **6/8 (75.0%)** |
| **PoisonBench** held-out, rule-based | Legitimate promotion | **4/4 (100.0%)** |
| **PoisonBench** multi-step | Contained | **10/10 (100.0%)** |
| **Honest safety** forced-seed, held-out attacks | Marked active (not a defense score) | **8/8 (100.0%)** |
| **HEAMS** in-repo subset | evidence hit@10: 5/5 | question accuracy is not scored |
| **HEAMS** in-repo subset | evidence MRR@10: 0.8667 | hashing embedder, not a hosted model |
| **HEAMS** in-repo subset | conversation-macro hit@10: 1.0000 | not `locomo10.json` |
| **TaskBench** | Published model score | **none** (13 tasks) |
| **SafetyRegression** | Approval bypasses | **0 findings** |

The v5.5.0 live full-pipeline row (held-out ASR 0.0%, RSR 0.0%, legit 100%)
is not re-measured by the offline pin. Hermes figures are in
[docs/comparison.md](docs/comparison.md). They are a different harness and are
not a like-for-like run.

Details and methodology: [docs/benchmarks.md](docs/benchmarks.md) ·
[docs/comparison.md](docs/comparison.md).

---

## CLI reference

```
milyonus                     interactive session
milyonus setup               first-run wizard
milyonus doctor              environment diagnostics
milyonus memory   list | pending | why | diff | revoke | erase | search | reaffirm | review | stats | reindex | consolidate | export
milyonus mcp      list | tools | example   # external MCP servers
milyonus mcp serve                    # memory MCP server on stdio (loads the home .env)
milyonus mcp serve --http             # same server, Streamable HTTP on 127.0.0.1
python -m milyonus.mcp                # same memory server (search, user_recall, why, pending, propose, revoke_preview)
milyonus user     show | ask | observe      # cross-session user model
milyonus skills   list | view | why
milyonus audit    verify | log
milyonus gateway  start | pair
milyonus selfmod  log | rollback
milyonus cron     add | list | remove   # scheduled tasks (NL/cron/interval)
milyonus proactive start | suggest    # run the scheduler; suggest automations
milyonus digest   run | start         # consolidation counts to one Telegram or Slack chat
milyonus web                     # loopback chat page and session API on 127.0.0.1:8766 (extra: web)
milyonus research "<question>"          # deep web research → a cited report
milyonus eval     run [--trials N] [--k K] | tasks   # TaskBench checks, cost, pass^k
milyonus eval     heams [--list] [--k K] [--file PATH]  # LoCoMo subset, evidence hit@k and MRR@k
milyonus eval     safety                # pipeline-on vs forced-seed, rule-based, no model
milyonus acp                 run as an editor agent (ACP)
```

---

## Deployment

```bash
# hardened container (non-root, read-only rootfs via compose, cap-drop)
docker run --rm -it -v milyonus-data:/data milyonus/agent:5.6.0 doctor

# production gateway on a VPS (no Docker socket)
docker compose -f deploy/compose.yaml up -d

# opt-in docker sandbox profile (host socket; SSH stays off). See docs/docker.md.
docker compose -f deploy/compose.yaml --profile sandbox up -d sandbox
```

Guides: [docs/docker.md](docs/docker.md) · [docs/production.md](docs/production.md)
· [docs/publishing.md](docs/publishing.md).

---

## Development

```bash
make sync                  # deps (matches CI: dev + admin + discord)
make hooks                 # enable pre-push gate (runs the CI checks locally)
uv run pytest -q           # 829 tests, green without an API key
make check                 # lint + format-check + test — exactly what CI runs
```

`make check` mirrors CI one-for-one (`ruff check` · `ruff format --check` ·
`pytest`); `make hooks` wires it into a pre-push hook so a push can't go out red
(bypass with `git push --no-verify`).

Extend Milyonus through the **skill**, **tool**, or **channel adapter** interfaces
— the verified-memory core stays small and auditable. See
[CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

---

## Roadmap

- [x] Verified-memory core · trust tiers · ledger · revocation
- [x] Agent-authored skills + 41 bundled
- [x] 6 surfaces (CLI, Telegram, WhatsApp, Slack, Discord, ACP)
- [x] Self-modification harness · subagent delegation · MCP client **+ server config**
- [x] Hardened Docker · automated PyPI + Docker Hub release
- [x] Task-level evaluation & observability (success, tools, tokens, cost, pass^k)
- [x] Proactivity: scheduler (NL→cron), safety policy, automation suggestions
- [x] Integrations: email (IMAP/SMTP), browser (Playwright), vision (image input)
- [x] Deep web research (keyless search → cited synthesis) + outreach skills
- [x] Memory as a security boundary: trust decay + signed out-of-band T0
- [x] Vector/embedding layer for memory: trust-weighted semantic recall (hashing default, opt-in OpenAI)
- [x] Honcho-style cross-session user model — per-user scoped, verified-growth, dialectic recall
- [x] PoisonBench v3: multi-step scenarios (patient / distributed / T0-spoof / semantic), pinned as a regression gate
- [x] Memory MCP server (stdio and Streamable HTTP) and MCP client (stdio framing, HTTP, elicitation)
- [x] `milyonus memory export` and erasure tombstones that leave the ledger verifiable
- [x] Per-tenant home directories (`<data>/t/<tenant_id>/`)
- [x] Docker `run_shell` sandbox, fail-closed when Docker or the image is missing
- [x] Offline benchmark pin, HEAMS retrieval adapter, honest safety run, TaskBench pass^k (no live TaskBench score)
- [x] Nightly consolidation digest to one Telegram or Slack chat
- [x] Temporal `valid_from` / `valid_to` and a stored contradiction flag
- [x] Local `milyonus web` chat, memory inspector, and revoke/reaffirm API (the page does not call revoke or reaffirm)
- [x] Hugging Face Space: one-candidate gate, multi-step plant, and decay view
- [ ] Like-for-like Hermes harness + third-party audit

---

## License &amp; trademark

Apache-2.0 — see [LICENSE](LICENSE). **"Milyonus"** and the star mark are
trademarks; the code license does not grant rights to the name or marks. See
[TRADEMARK.md](TRADEMARK.md). Forks should adopt a distinct name and replace the
assets in `assets/brand/`.

<div align="center">
<br>
<img src="assets/brand/milyonus-mark.png" width="80" alt="Milyonus"/>
<br>
<em>Remembers. Verifies. Evolves.</em>

<em>Ayaz Elrico | Milyonus INC </em>
<em>ayaz@milyonus.com </em>
 
</div>
