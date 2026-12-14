"""Chat page served by `milyonus web`: thread, stream, and approval card.

The page is not a ``/v1`` route. It does not accept a bearer token in the query
string, and it posts decisions only through the existing approvals route.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tests.test_web import TOKEN, _client, _exchange, _listening

from milyonus.brand import PALETTE

_ROOT = Path(__file__).resolve().parents[1]
_STATIC = _ROOT / "src" / "milyonus" / "web" / "static"
_SECRET = "query-token-must-not-echo"


def test_chat_page_assets_match_the_tree_and_need_no_bearer(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port, token=None) as anon:
        page = anon.get("/")
        script = anon.get("/chat.js")
        style = anon.get("/chat.css")
        denied = anon.get("/v1/sessions")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert page.headers["content-security-policy"]
    assert "unsafe-inline" not in page.headers["content-security-policy"]
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert 'src="/chat.js"' in page.text
    assert 'href="/chat.css"' in page.text
    assert "<script>" not in page.text.replace('<script type="module" src="/chat.js"></script>', "")
    assert "onclick=" not in page.text
    assert TOKEN not in page.text
    assert page.content == (_STATIC / "index.html").read_bytes()
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    assert script.content == (_STATIC / "chat.mjs").read_bytes()
    assert b"allow_session" in script.content
    assert b"/v1/approvals/" in script.content
    assert b"/v1/sessions/" in script.content
    assert b"text/event-stream" in script.content
    assert b"innerHTML" not in script.content
    assert b"EventSource" not in script.content
    assert b"location.search" not in script.content
    assert b"/v1/memory?state=" in script.content
    assert b"/v1/memory/${id}/why" in script.content
    assert b"/v1/memory/revoke" not in script.content
    assert b"reaffirm" not in script.content
    assert b'setAttribute("role", "meter")' in script.content
    assert b"pending (quarantine)" in page.content
    assert style.status_code == 200
    assert style.headers["content-type"].startswith("text/css")
    css = style.text
    for name in (
        "navy_900",
        "navy_700",
        "blue_500",
        "cyan_400",
        "chrome_200",
        "chrome_500",
        "ink",
        "ok",
        "warn",
        "risk",
        "quarantine",
    ):
        assert PALETTE[name] in css
    assert denied.status_code == 401


def test_chat_page_rejects_a_token_query_and_a_public_host(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port):
        status, _headers, body = _exchange(
            port, method="GET", path=f"/?token={_SECRET}", token=None
        )
        script, _script_headers, script_body = _exchange(
            port, method="GET", path=f"/chat.js?token={_SECRET}", token=None
        )
        style, _style_headers, style_body = _exchange(
            port, method="GET", path="/chat.css?extra=1", token=None
        )
        host, _host_headers, host_body = _exchange(
            port, method="GET", path="/", token=None, host="evil.example"
        )
    assert status == 400
    assert script == 400
    assert style == 400
    assert _SECRET.encode() not in body
    assert _SECRET.encode() not in script_body
    assert b"extra" not in style_body
    assert host == 421
    assert b"evil.example" not in host_body


def test_chat_page_does_not_replace_the_api(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        page = client.get("/")
        created = client.post("/v1/sessions", json={"title": "from the api"})
        memory = client.get("/v1/memory")
        docs = client.get("/docs")
    assert page.status_code == 200
    assert TOKEN not in page.text
    assert "Memory" in page.text
    assert created.status_code == 201
    assert memory.status_code == 400
    assert memory.json()["error"] == "invalid_field"
    assert docs.status_code == 404


def test_cli_help_names_the_chat_page():
    from typer.testing import CliRunner

    from milyonus.cli.app import app

    result = CliRunner().invoke(app, ["web", "--help"])
    assert result.exit_code == 0
    # GitHub Actions forces a color terminal. Rich then puts reset codes
    # between wrapped words, so the path is not one contiguous string.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    text = " ".join(plain.split())
    assert "GET /" in text
    assert "approval card" in text
    assert "query string" in text
    assert "GET /v1/memory" in text
    assert "GET /v1/memory/{id}/why" in text
    assert "POST /v1/memory/revoke/preview" in text
    assert "POST /v1/memory/revoke" in text
    assert "POST /v1/memory/{id}/reaffirm" in text
    assert "does not call revoke or reaffirm" in text
    assert "Revoke and reaffirm are not served." not in text


def test_chat_state_records_timeout_denial_and_keeps_irreversible_pending():
    script = Path(__file__).resolve().parent / "chat_ui_check.mjs"
    result = subprocess.run(
        ["node", str(script)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
