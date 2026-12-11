# Memory MCP server

`milyonus mcp serve` serves this install's verified memory over stdio. A host
starts that command as a subprocess and speaks newline-delimited JSON-RPC on
the process stdin and stdout. It is the same server as `python -m milyonus.mcp`.

The home is `MILYONUS_HOME` when that variable is set, and `~/.milyonus`
otherwise. `milyonus mcp serve` loads `<home>/.env` into the process
environment before it listens. A variable that is already set stays as it is.
`python -m milyonus.mcp` starts the same server and leaves the environment
as the host passed it.

Protocol messages are the only bytes written to stdout. An invalid config
file (TOML syntax or schema) is reported on stderr, and the process exits 1.

## Tools

The server reports its name as `milyonus-memory`. The tools are the ones the
server implements today:

| Tool | Behavior |
|---|---|
| `search` | Recall over **active** memory. Trust-weighted semantic recall when the configured embedder returns hits; otherwise a case-insensitive substring match. Does not reindex. Quarantine and other non-active rows are omitted. |
| `why` | Provenance and ledger rows for one memory id, any state, and whether the hash chain verifies. |
| `pending` | Items in quarantine (`state=pending`). |
| `propose` | One candidate through the verification pipeline. The tool does not insert an active row itself. |
| `revoke_preview` | Dry-run of cascade revoke for a source URI. Does not change memory or the ledger. |

`search`, `why`, `pending`, and `revoke_preview` do not write. There is no
revoke tool and no erase tool. Tier rules for `propose` are in the Memory
MCP server section of the [README](../README.md).

## Resources

`initialize` advertises `resources` with `subscribe` false and `listChanged`
false. The documents are fixed. `resources/templates/list` returns no
templates, and a `cursor` is rejected. `resources/list` returns names and
URIs only; it does not include memory text.

| URI | `resources/read` body |
|---|---|
| `milyonus://memory/active` | JSON `{"items": [...]}`. Every active row, newest first, the same fields as `why`'s item (including current `trust`). Other states are omitted. Not capped at the 200-row display page. |
| `milyonus://memory/quarantine` | JSON `{"items": [...]}`. Every `state=pending` row, newest first, same item fields. `t0_staged` is not quarantine. A read does not approve or promote. Not capped at 200. |
| `milyonus://memory/ledger/verify` | JSON `ledger_intact` (`MemoryStore.verify_ledger`), `entries` (ledger row count), and `head` (stored tip `entry_hash`, or `null` when the chain is empty). Does not rewrite the ledger. |

An unknown URI, including a `file://` path, is JSON-RPC error `-32002` and is
not opened. A missing `uri` is `-32602`. Each content block is
`application/json`. A read does not change memory or the ledger.

`milyonus mcp list`, `milyonus mcp tools`, and `milyonus mcp example` inspect
external MCP servers from `config.toml`. They do not start this server.

## Host configs

Both example files are the same stdio entry. `command` is the `milyonus`
executable (`milyonus = milyonus.cli.app:main`). It has to be on the host's
PATH, or `command` has to be an absolute path to that executable. The
arguments are `mcp` and `serve`.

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

| Host | Example file | Where the host reads it |
|---|---|---|
| Cursor | `examples/mcp/cursor.mcp.json` | `.cursor/mcp.json` in a project, or `~/.cursor/mcp.json` for every project |
| Claude Code | `examples/mcp/claude.mcp.json` | `.mcp.json` in the project, or the `mcpServers` object in `~/.claude.json` |
| Claude Desktop | `examples/mcp/claude.mcp.json` | the `mcpServers` object in `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`; Windows: `%APPDATA%\Claude\claude_desktop_config.json`) |

The config key `milyonus-memory` is the name the host shows. It is not a
protocol field.

To point the server at a home other than `~/.milyonus`, set `MILYONUS_HOME` in
the host's `env` object. That variable is the process environment, so the
command then loads `<that home>/.env`:

```json
"env": {
  "MILYONUS_HOME": "/absolute/path/to/milyonus-home"
}
```

Leave API keys out of a committed config. Put them in the home `.env`, or in
the host's `env` object on a machine-local config. A key that is already in
the process environment wins over the file.
