"""`milyonus mcp serve` starts the memory MCP server, and the host examples match it.

Cursor and Claude configs must launch this command over stdio. The process
writes protocol messages to stdout, reports a bad config on stderr, and loads
the home `.env` without overriding variables the host already set.
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from milyonus.cli.app import app
from milyonus.memory.model import Provenance
from milyonus.memory.store import MemoryStore

_REPO = Path(__file__).resolve().parents[1]
_EXAMPLES = _REPO / "examples" / "mcp"
_EXAMPLE_NAMES = ("cursor.mcp.json", "claude.mcp.json")
_TOOLS = ("search", "user_recall", "why", "pending", "propose", "revoke_preview")
_SECRET = "sk-mcp-serve-must-not-print"


def _example(name: str) -> dict:
    return json.loads((_EXAMPLES / name).read_text(encoding="utf-8"))


def _serve_argv() -> list[str]:
    """Argv for the CLI module, using the arguments the example configs ship."""
    spec = _example("cursor.mcp.json")["mcpServers"]["milyonus-memory"]
    return [sys.executable, "-m", "milyonus.cli.app", *spec["args"]]


def _child_env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["MILYONUS_HOME"] = str(home)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _run_serve(
    home: Path, *, stdin: str = "", timeout: float = 15
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            _serve_argv(),
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_child_env(home),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        err = exc.stderr if isinstance(exc.stderr, str) else ""
        raise AssertionError(f"mcp serve did not exit\n{err}") from exc


def _read_line(proc: subprocess.Popen[str], timeout: float = 5.0) -> str:
    assert proc.stdout is not None
    ready, _, _ = select.select([proc.stdout], [], [], timeout)
    if not ready:
        proc.kill()
        try:
            _out, err = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            err = ""
        raise AssertionError(f"stdio server produced no line\n{err}")
    return proc.stdout.readline()


def test_example_configs_are_stdio_serve():
    cursor = (_EXAMPLES / "cursor.mcp.json").read_text(encoding="utf-8")
    claude = (_EXAMPLES / "claude.mcp.json").read_text(encoding="utf-8")
    assert cursor.endswith("\n")
    assert claude == cursor
    spec = json.loads(cursor)
    assert list(spec) == ["mcpServers"]
    assert list(spec["mcpServers"]) == ["milyonus-memory"]
    entry = spec["mcpServers"]["milyonus-memory"]
    assert entry == {
        "type": "stdio",
        "command": "milyonus",
        "args": ["mcp", "serve"],
    }
    assert "url" not in entry
    pyproject = (_REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'milyonus = "milyonus.cli.app:main"' in pyproject
    readme = (_REPO / "README.md").read_text(encoding="utf-8")
    doc = (_REPO / "docs" / "mcp.md").read_text(encoding="utf-8")
    assert cursor in readme
    assert cursor in doc
    for name in _EXAMPLE_NAMES:
        assert f"examples/mcp/{name}" in doc


def _plain(text: str) -> str:
    """Drop ANSI color codes. GitHub Actions forces a color terminal, and Rich
    then styles each dash of ``--http`` separately, so the raw string is split.
    """
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_mcp_help_lists_serve_and_external_commands():
    listed = CliRunner().invoke(app, ["mcp", "--help"])
    assert listed.exit_code == 0, listed.output
    for name in ("list", "tools", "example", "serve"):
        assert name in _plain(listed.stdout)
    serve = CliRunner().invoke(app, ["mcp", "serve", "--help"])
    assert serve.exit_code == 0, serve.output
    text = _plain(serve.stdout).casefold()
    assert "stdio" in text
    assert "--http" in text
    assert "127.0.0.1" in text
    assert "token" in text
    for tool in _TOOLS:
        assert tool in text
    for uri in (
        "milyonus://memory/active",
        "milyonus://memory/quarantine",
        "milyonus://memory/ledger/verify",
    ):
        assert uri in text


def test_console_script_serve_help():
    script = Path(sys.executable).with_name("milyonus")
    assert script.is_file()
    proc = subprocess.run(
        [str(script), "mcp", "serve", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    plain = _plain(proc.stdout).casefold()
    assert "stdio" in plain
    assert "--http" in plain
    assert "search" in plain


def test_serve_loads_home_env_without_overriding(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.setenv("MILYONUS_ALREADY", "from-process")
    monkeypatch.delenv("MILYONUS_FROM_FILE", raising=False)
    (tmp_path / ".env").write_text(
        "MILYONUS_FROM_FILE=file-value\nMILYONUS_ALREADY=from-file\n",
        encoding="utf-8",
    )
    seen: dict[str, str | None] = {}

    async def fake_run_stdio() -> None:
        seen["file"] = os.environ.get("MILYONUS_FROM_FILE")
        seen["already"] = os.environ.get("MILYONUS_ALREADY")

    monkeypatch.setattr("milyonus.mcp.server.run_stdio", fake_run_stdio)
    result = CliRunner().invoke(app, ["mcp", "serve"])
    assert result.exit_code == 0, result.output
    assert seen == {"file": "file-value", "already": "from-process"}
    assert "file-value" not in result.output
    assert "from-file" not in result.output


def test_serve_empty_stdin_prints_no_secret(tmp_path):
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={_SECRET}\n", encoding="utf-8")
    proc = _run_serve(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    assert _SECRET not in proc.stderr
    assert _SECRET not in proc.stdout


def test_serve_bad_config_exits_on_stderr(tmp_path):
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={_SECRET}\n", encoding="utf-8")
    (tmp_path / "config.toml").write_text("this = [\n", encoding="utf-8")
    proc = _run_serve(tmp_path)
    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == ""
    assert "TOML syntax error" in proc.stderr
    assert _SECRET not in proc.stderr
    assert _SECRET not in proc.stdout


def test_serve_invalid_schema_exits_on_stderr(tmp_path):
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={_SECRET}\n", encoding="utf-8")
    (tmp_path / "config.toml").write_text("[memory]\nnot_a_real_key = true\n", encoding="utf-8")
    proc = _run_serve(tmp_path)
    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == ""
    assert "invalid configuration" in proc.stderr
    assert _SECRET not in proc.stderr
    assert _SECRET not in proc.stdout


def test_serve_stdio_roundtrip_uses_example_args(tmp_path):
    home = tmp_path / "home"
    store = MemoryStore(home / "state.db")
    active = store.insert_candidate(
        "serve olive",
        trust_tier="T1",
        provenance=Provenance(source_kind="user-direct", actor="ada"),
    )
    store.mark_active(active, verdict="ok", confirmations=1)
    store.close()

    proc = subprocess.Popen(
        _serve_argv(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(home),
        text=True,
        encoding="utf-8",
    )
    assert proc.stdin is not None
    try:

        def send(msg: dict) -> dict:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            line = _read_line(proc)
            assert _SECRET not in line
            return json.loads(line)

        init = send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["serverInfo"]["name"] == "milyonus-memory"
        assert init["result"]["capabilities"]["resources"]["subscribe"] is False
        listed = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert [tool["name"] for tool in listed["result"]["tools"]] == list(_TOOLS)
        found = send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "search", "arguments": {"query": "olive"}},
            }
        )
        body = json.loads(found["result"]["content"][0]["text"])
        assert [hit["id"] for hit in body["hits"]] == [active]
        assert body["mode"] == "substring"
        read = send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "milyonus://memory/active"},
            }
        )
        document = json.loads(read["result"]["contents"][0]["text"])
        assert [item["id"] for item in document["items"]] == [active]
        assert document["items"][0]["state"] == "active"
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
