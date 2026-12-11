"""MCP server configuration + manager: connect, namespace, isolate failures."""

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from milyonus.config.schema import MCPServerConfig, MilyonusConfig
from milyonus.tools.mcp.manager import MCPManager
from milyonus.tools.registry import ToolRegistry

_FAKE = Path(__file__).parent / "_fake_mcp_server.py"


def _server(name: str, *, enabled: bool = True, risk: str = "caution") -> MCPServerConfig:
    return MCPServerConfig(
        name=name,
        command=[sys.executable, str(_FAKE)],
        enabled=enabled,
        risk=risk,
    )


# --- config validation ------------------------------------------------------


def test_config_rejects_bad_name():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="Bad Name!", command=["x"])


def test_config_rejects_empty_command():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="ok", command=[])


def test_top_level_config_defaults_empty():
    assert MilyonusConfig().mcp_servers == []


def test_http_server_config_accepts_loopback_url():
    cfg = MCPServerConfig(
        name="mem",
        url="http://127.0.0.1:8765/mcp",
        token_env="MILYONUS_MCP_TOKEN",
    )
    assert cfg.command is None
    assert cfg.url == "http://127.0.0.1:8765/mcp"
    assert cfg.token_env == "MILYONUS_MCP_TOKEN"


def test_https_server_config_accepts_a_remote_host():
    cfg = MCPServerConfig(name="remote", url="https://mcp.example/mcp")
    assert cfg.url == "https://mcp.example/mcp"
    assert cfg.token_env is None


def test_uppercase_http_scheme_is_still_loopback_only():
    cfg = MCPServerConfig(name="mem", url="HTTP://127.0.0.1:8765/mcp")
    assert cfg.url == "HTTP://127.0.0.1:8765/mcp"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/mcp",
        "http://192.0.2.10/mcp",
        "http://169.254.169.254/mcp",
        "https://169.254.169.254/mcp",
        "https://metadata.google.internal/mcp",
        "http://user:secret@127.0.0.1/mcp",
        "http://127.0.0.1/mcp?token=secret",
        "http://127.0.0.1/mcp#frag",
        "ftp://127.0.0.1/mcp",
        "http://127.0.0.1:0/mcp",
        "HTTP://example.com/mcp",
    ],
)
def test_http_server_config_rejects_unsafe_url(url):
    with pytest.raises(ValidationError):
        MCPServerConfig(name="mem", url=url)


def test_rejected_url_error_does_not_repeat_a_query_secret():
    secret = "supersecretvalue"
    raw = {"mcp_servers": [{"name": "mem", "url": f"http://127.0.0.1/mcp?token={secret}"}]}
    with pytest.raises(ValidationError) as caught:
        MilyonusConfig.model_validate(raw)
    assert secret not in caught.value.errors()[0]["msg"]
    assert secret not in str(caught.value)


def test_config_needs_command_or_url():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="mem")


def test_config_rejects_command_and_url_together():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="mem", command=["x"], url="http://127.0.0.1/mcp")


def test_token_env_is_only_for_url():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="mem", command=["x"], token_env="MILYONUS_MCP_TOKEN")


def test_env_passthrough_is_only_for_stdio():
    with pytest.raises(ValidationError):
        MCPServerConfig(
            name="mem",
            url="http://127.0.0.1/mcp",
            env_passthrough=["GITHUB_TOKEN"],
        )


def test_config_has_no_bearer_token_field():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="mem", url="http://127.0.0.1/mcp", token="mcp-http-token-value")


def test_token_env_must_be_a_variable_name():
    with pytest.raises(ValidationError):
        MCPServerConfig(name="mem", url="http://127.0.0.1/mcp", token_env="not a name")


def test_toml_http_server(tmp_path):
    from milyonus.config.loader import load_config

    path = tmp_path / "config.toml"
    path.write_text(
        "[[mcp_servers]]\n"
        'name = "mem"\n'
        'url = "http://[::1]:8765/mcp"\n'
        'token_env = "MILYONUS_MCP_TOKEN"\n',
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.mcp_servers[0].url == "http://[::1]:8765/mcp"
    assert cfg.mcp_servers[0].command is None
    assert cfg.mcp_servers[0].token_env == "MILYONUS_MCP_TOKEN"


# --- manager: connect + namespace + call ------------------------------------


async def test_manager_connects_and_namespaces():
    mgr = MCPManager([_server("demo")])
    await mgr.start()
    try:
        assert not mgr.errors
        tools = mgr.tools()
        assert [t.name for t in tools] == ["mcp_demo_echo"]
        assert tools[0].risk == "caution"
        out, is_err = await tools[0].handler({"text": "hi"}), False
        assert out == "echo: hi" and not is_err
    finally:
        await mgr.close()


async def test_risk_override_applied():
    mgr = MCPManager([_server("danger", risk="danger")])
    await mgr.start()
    try:
        assert mgr.tools()[0].risk == "danger"
    finally:
        await mgr.close()


async def test_disabled_server_skipped():
    mgr = MCPManager([_server("off", enabled=False)])
    await mgr.start()
    assert mgr.tools() == [] and not mgr.errors
    await mgr.close()


async def test_failing_server_isolated():
    good = _server("good")
    bad = MCPServerConfig(name="bad", command=["definitely-not-a-real-binary-xyz"])
    mgr = MCPManager([bad, good])
    await mgr.start()
    try:
        # the bad server is recorded but the good one still connects
        assert "bad" in mgr.errors
        assert [t.name for t in mgr.tools()] == ["mcp_good_echo"]
    finally:
        await mgr.close()


async def test_register_into_skips_collisions():
    reg = ToolRegistry()
    mgr = MCPManager([_server("demo")])
    await mgr.start()
    try:
        assert mgr.register_into(reg) == 1
        assert "mcp_demo_echo" in reg.names()
        # second registration of the same tool name is skipped, not an error
        assert mgr.register_into(reg) == 0
    finally:
        await mgr.close()
