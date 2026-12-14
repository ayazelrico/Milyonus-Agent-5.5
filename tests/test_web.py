"""Local `milyonus web` listener: loopback, bearer, and the session routes.

Security checks hit the listening server. A removed check lets the route run,
and the assertion on the status (or on a row that must not exist) fails.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from milyonus.cli.app import app
from milyonus.core.store import SessionStore
from milyonus.mcp.http_server import require_loopback_host
from milyonus.web.runtime import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    TOKEN_ENV,
    WebBindError,
    WebTokenError,
    bound_host_is_loopback,
    check_host,
    listen_url,
)
from milyonus.web.serve import WebServer

TOKEN = "web-session-token-ok"  # 20 chars, no whitespace
OTHER = "other-web-token-ok!!"
_SECRET = "sk-web-must-not-print"
_ID = r"^s_[0-9a-f]{12}$"


@contextmanager
def _listening(
    db: Path,
    *,
    token: str = TOKEN,
    host: str = DEFAULT_HOST,
    port: int = 0,
) -> Iterator[tuple[WebServer, str, int]]:
    server = WebServer(token=token, host=host, port=port, db_path=db)
    bound_host, bound_port = server.start()
    failed: list[BaseException] = []

    def _run() -> None:
        try:
            server.serve_forever()
        except BaseException as exc:  # pragma: no cover - surfaced below
            failed.append(exc)

    thread = threading.Thread(target=_run, name="milyonus-web-test", daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if server.started:
            break
        if failed:
            raise failed[0]
        time.sleep(0.01)
    else:
        server.shutdown()
        thread.join(timeout=2)
        raise TimeoutError("milyonus web did not start listening")
    try:
        yield server, bound_host, bound_port
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.close()
        if thread.is_alive():
            raise RuntimeError("web server thread did not stop")
        if failed:
            raise failed[0]


def _client(port: int, *, token: str | None = TOKEN, origin: str | None = None) -> httpx.Client:
    headers: dict[str, str] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if origin is not None:
        headers["Origin"] = origin
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers=headers,
        timeout=5.0,
        trust_env=False,
    )


def _exchange(
    port: int,
    *,
    method: str = "GET",
    path: str = "/v1/sessions",
    token: str | None = TOKEN,
    origin: str | None = None,
    host: str | None = None,
    send_host: bool = True,
    body: bytes | None = None,
    content_type: str | None = None,
    extra: list[str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    lines = [f"{method} {path} HTTP/1.1"]
    if send_host:
        lines.append(f"Host: {host if host is not None else f'127.0.0.1:{port}'}")
    lines.append("Connection: close")
    if origin is not None:
        lines.append(f"Origin: {origin}")
    if token is not None:
        lines.append(f"Authorization: Bearer {token}")
    if content_type is not None:
        lines.append(f"Content-Type: {content_type}")
    data = b"" if body is None else body
    if body is not None:
        lines.append(f"Content-Length: {len(data)}")
    if extra:
        lines.extend(extra)
    raw_out = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii", errors="surrogateescape") + data
    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        sock.settimeout(2)
        sock.sendall(raw_out)
        chunks: list[bytes] = []
        while True:
            try:
                piece = sock.recv(65536)
            except TimeoutError:
                break
            if not piece:
                break
            chunks.append(piece)
    raw = b"".join(chunks)
    head, sep, rest = raw.partition(b"\r\n\r\n")
    assert sep, raw
    lines_in = head.decode("iso-8859-1").split("\r\n")
    status = int(lines_in[0].split(" ")[1])
    headers: dict[str, str] = {}
    for line in lines_in[1:]:
        key, _, value = line.partition(":")
        headers[key.lower()] = value.strip()
    length = headers.get("content-length")
    body_out = rest if length is None else rest[: int(length)]
    return status, headers, body_out


def _body(payload: bytes) -> dict:
    return json.loads(payload.decode("utf-8"))


def _titles(port: int) -> list[str | None]:
    with _client(port) as client:
        response = client.get("/v1/sessions")
    assert response.status_code == 200, response.text
    return [row["title"] for row in response.json()["sessions"]]


# --- gates, before listen ---------------------------------------------------


def test_defaults_are_ipv4_loopback_on_the_web_port():
    assert DEFAULT_HOST == "127.0.0.1"
    assert DEFAULT_PORT == 8766
    assert DEFAULT_PORT != 8765
    server = WebServer(token=TOKEN)
    assert server.host == "127.0.0.1"
    assert server.port == 8766
    assert listen_url("127.0.0.1", 8766) == "http://127.0.0.1:8766"
    assert listen_url("::1", 9) == "http://[::1]:9"


@pytest.mark.parametrize("host", ["localhost", "::1", "[::1]", "127.0.0.2", "127.1.2.3"])
def test_web_accepts_the_same_loopback_names_as_mcp(host):
    server = WebServer(token=TOKEN, host=host, port=0)
    assert server.host == require_loopback_host(host)
    assert server.host == check_host(host)


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "", "192.0.2.10", "example.com", "localhost.evil.com"],
)
def test_non_loopback_bind_is_refused_before_listen(host, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("socket created for a refused host")

    monkeypatch.setattr("milyonus.web.serve.socket.socket", boom)
    with pytest.raises(WebBindError) as exc:
        WebServer(token=TOKEN, host=host)
        if host:
            assert host not in str(exc.value)
    assert "non-loopback" in str(exc.value)


@pytest.mark.parametrize("token", [None, "", "short-token", "has whitespace!!!!", "ü" * 20, 16])
def test_weak_token_is_refused_before_listen(token, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("socket created without a usable token")

    monkeypatch.setattr("milyonus.web.serve.socket.socket", boom)
    with pytest.raises(WebTokenError) as exc:
        WebServer(token=token)
    text = str(exc.value)
    assert "MILYONUS_WEB_TOKEN" in text
    if isinstance(token, str) and token:
        assert token not in text


@pytest.mark.parametrize("port", [-1, 65536, True, False])
def test_port_is_refused_before_listen(port, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("socket created for a refused port")

    monkeypatch.setattr("milyonus.web.serve.socket.socket", boom)
    with pytest.raises(WebBindError):
        WebServer(token=TOKEN, port=port)


def test_public_getsockname_does_not_listen(monkeypatch):
    class _Sock:
        def __init__(self) -> None:
            self.listened = False
            self.closed = False

        def getsockname(self) -> tuple[str, int]:
            return ("192.0.2.10", 9)

        def listen(self, backlog: int) -> None:
            self.listened = True

        def close(self) -> None:
            self.closed = True

    sock = _Sock()
    monkeypatch.setattr("milyonus.web.serve._bind", lambda host, port: sock)
    server = WebServer(token=TOKEN, port=0)
    with pytest.raises(WebBindError):
        server.start()
    assert sock.listened is False
    assert sock.closed is True
    assert bound_host_is_loopback("192.0.2.10") is False
    assert bound_host_is_loopback("0.0.0.0") is False
    assert bound_host_is_loopback("127.0.0.1") is True


def test_default_listen_socket_is_ipv4_loopback(tmp_path):
    db = tmp_path / "state.db"
    server = WebServer(token=TOKEN, db_path=db)
    try:
        host, port = server.start()
        assert host == "127.0.0.1"
        assert port != 0
        assert server.listen_port == port
    finally:
        server.close()


# --- session routes ---------------------------------------------------------


def test_create_list_and_thread_roundtrip(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        empty = client.get("/v1/sessions")
        assert empty.status_code == 200
        assert empty.json() == {"sessions": []}
        assert empty.headers["content-type"] == "application/json; charset=utf-8"
        created = client.post("/v1/sessions", json={"title": "  café  "})
        assert created.status_code == 201
        body = created.json()
        assert set(body) == {"id"}
        assert isinstance(body["id"], str)
        assert re.fullmatch(_ID, body["id"])
        listed = client.get("/v1/sessions")
        assert listed.status_code == 200
        row = listed.json()["sessions"][0]
        assert set(row) == {
            "id",
            "channel",
            "user_ref",
            "created_at",
            "updated_at",
            "title",
            "parent_id",
        }
        assert row["id"] == body["id"]
        assert row["channel"] == "web"
        assert row["user_ref"] == "local"
        assert row["title"] == "café"
        assert row["parent_id"] is None
        assert isinstance(row["created_at"], float | int)
        assert not isinstance(row["created_at"], bool)
        thread = client.get(f"/v1/sessions/{body['id']}")
        assert thread.status_code == 200
        assert thread.json()["messages"] == []
        assert thread.json()["title"] == "café"
        again = client.post(
            "/v1/sessions",
            content=b"{}",
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        assert again.status_code == 201
        assert again.json()["id"] != body["id"]
    store = SessionStore(db)
    try:
        rows = store.list_sessions(channel="web")
        assert len(rows) == 2
        assert all(row.channel == "web" and row.user_ref == "local" for row in rows)
        assert any(row.title is None for row in rows)
    finally:
        store.close()


def test_omitted_and_blank_titles_are_null(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        for payload in ({}, {"title": None}, {"title": "   "}):
            created = client.post("/v1/sessions", json=payload)
            assert created.status_code == 201, payload
        titles = _titles(port)
    assert titles == [None, None, None]


def test_title_length_limit_does_not_write(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        ok = client.post("/v1/sessions", json={"title": "a" * 200})
        assert ok.status_code == 201
        bad = client.post("/v1/sessions", json={"title": "b" * 201})
        assert bad.status_code == 400
        assert bad.json() == {"error": "invalid_field", "message": "invalid field"}
        assert "b" * 201 not in bad.text
        wrong_type = client.post("/v1/sessions", json={"title": 1})
        assert wrong_type.status_code == 400
        assert wrong_type.json()["error"] == "invalid_field"
        assert _titles(port) == ["a" * 200]


def test_unknown_field_does_not_write(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        for payload in (
            {"title": "nope", "channel": "cli"},
            {"title": "nope", "user_ref": "other"},
            {"title": "nope", "parent_id": "s_0123456789ab"},
            {"title": "nope", "pinned": True},
        ):
            response = client.post("/v1/sessions", json=payload)
            assert response.status_code == 400, payload
            assert response.json() == {"error": "unknown_field", "message": "unknown field"}
        assert _titles(port) == []


def test_bad_json_and_content_type_do_not_write(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        cases = [
            (b"", "application/json", 400, "invalid_json"),
            (b"[]", "application/json", 400, "invalid_json"),
            (b'"hi"', "application/json", 400, "invalid_json"),
            (b"null", "application/json", 400, "invalid_json"),
            (b"{", "application/json", 400, "invalid_json"),
            (b"{}", "text/plain", 415, "unsupported_media_type"),
            (b"{}", "application/json; charset=latin-1", 415, "unsupported_media_type"),
            (b"{}", None, 415, "unsupported_media_type"),
        ]
        for body, content_type, status, code in cases:
            headers = {} if content_type is None else {"Content-Type": content_type}
            response = client.post("/v1/sessions", content=body, headers=headers)
            assert response.status_code == status, (body, content_type, response.text)
            assert response.json()["error"] == code
            assert response.headers["content-type"].startswith("application/json")
        utf8 = client.post(
            "/v1/sessions",
            content=b'{"title":"ok"}',
            headers={"Content-Type": "application/json;charset=UTF-8"},
        )
        assert utf8.status_code == 201
        assert _titles(port) == ["ok"]


def test_list_is_web_only_newest_first_and_limit_is_bounded(tmp_path):
    db = tmp_path / "state.db"
    store = SessionStore(db)
    cli = store.create_session("cli", user_ref="me", title="cli-secret")
    store.append_message(cli, turn=0, role="user", content="secret cli text")
    web_ids = []
    for index in range(51):
        web_ids.append(store.create_session("web", user_ref="local", title=f"w{index}"))
    other = store.create_session("web", user_ref="someone-else", title="other-user")
    with store._tx() as conn:
        for index, sid in enumerate(web_ids):
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (float(index), sid))
        conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (1000.0, other))
        conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (2000.0, cli))
    store.close()

    with _listening(db) as (_server, _host, port), _client(port) as client:
        listed = client.get("/v1/sessions")
        assert listed.status_code == 200
        rows = listed.json()["sessions"]
        assert len(rows) == 50
        assert rows[0]["title"] == "other-user"
        assert rows[0]["user_ref"] == "someone-else"
        assert all(row["channel"] == "web" for row in rows)
        assert all(row["title"] != "cli-secret" for row in rows)
        assert "secret cli text" not in listed.text
        assert [row["id"] for row in rows].count(web_ids[0]) == 0
        one = client.get("/v1/sessions", params={"limit": "1"})
        assert [row["title"] for row in one.json()["sessions"]] == ["other-user"]
        for raw in ("0", "51", "-1", "1.5", "abc", "", "1e1", " 1"):
            bad = client.get("/v1/sessions", params={"limit": raw})
            assert bad.status_code == 400, raw
            assert bad.json()["error"] == "invalid_field"
        extra = client.get("/v1/sessions", params={"limit": "1", "pinned": "1"})
        assert extra.status_code == 400
        assert extra.json()["error"] == "unknown_field"
        missing = client.get(f"/v1/sessions/{cli}")
        assert missing.status_code == 404
        assert missing.json() == {"error": "not_found", "message": "no such session"}
        assert "secret cli text" not in missing.text
        assert "cli-secret" not in missing.text
    store = SessionStore(db)
    try:
        assert store.get_session(cli) is not None
        assert store.history(cli)[0]["content"] == "secret cli text"
    finally:
        store.close()


def test_thread_returns_stored_messages_without_parsing_tool_json(tmp_path):
    db = tmp_path / "state.db"
    store = SessionStore(db)
    sid = store.create_session("web", user_ref="local", title="thread")
    store.append_message(sid, turn=1, role="assistant", content="second")
    store.append_message(sid, turn=0, role="user", content="first")
    store.append_message(
        sid, turn=2, role="assistant", content="", tool_payload={"name": "read_file"}
    )
    stored_tool = store.history(sid)[2]["tool_json"]
    assert isinstance(stored_tool, str)
    plain = store.history(sid)[0]["tool_json"]
    store.close()

    with _listening(db) as (_server, _host, port), _client(port) as client:
        response = client.get(f"/v1/sessions/{sid}")
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [item["content"] for item in messages] == ["first", "second", ""]
    assert [item["turn"] for item in messages] == [0, 1, 2]
    assert [item["role"] for item in messages] == ["user", "assistant", "assistant"]
    assert messages[0]["tool_json"] is None
    assert plain is None
    assert messages[2]["tool_json"] == stored_tool
    assert isinstance(messages[2]["tool_json"], str)
    assert set(messages[0]) == {"id", "turn", "role", "content", "tool_json", "created_at"}


def test_later_day_routes_are_not_served(tmp_path):
    db = tmp_path / "state.db"
    store = SessionStore(db)
    sid = store.create_session("web", user_ref="local", title="only")
    store.close()
    paths = [
        ("POST", "/v1/auth/magic-link"),
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
        ("POST", "/v1/export"),
        ("DELETE", "/v1/account"),
    ]
    with _listening(db) as (_server, _host, port), _client(port) as client:
        for method, path in paths:
            payload = {"text": "hello"} if method == "POST" else None
            response = client.request(method, path, json=payload)
            assert response.status_code == 404, path
            assert response.json()["error"] == "not_found"
            assert "hello" not in response.text
    store = SessionStore(db)
    try:
        assert [row["content"] for row in store.history(sid)] == []
    finally:
        store.close()


def test_home_does_not_change_per_request(tmp_path, monkeypatch):
    home_a = tmp_path / "a"
    home_b = tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    monkeypatch.setenv("MILYONUS_HOME", str(home_a))
    with _listening(home_a / "state.db") as (_server, _host, port):
        monkeypatch.setenv("MILYONUS_HOME", str(home_b))
        with _client(port) as client:
            created = client.post("/v1/sessions", json={"title": "stays"})
            assert created.status_code == 201
    assert (home_a / "state.db").exists()
    assert not (home_b / "state.db").exists()
    store = SessionStore(home_a / "state.db")
    try:
        assert [row.title for row in store.list_sessions(channel="web")] == ["stays"]
    finally:
        store.close()


# --- auth, host, origin -----------------------------------------------------


def test_missing_or_wrong_bearer_does_not_run_the_route(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port):
        with _client(port, token=None) as anon:
            missing = anon.get("/v1/sessions")
            leaked = anon.post("/v1/sessions", json={"title": "should-not-exist"})
        with _client(port, token=OTHER) as wrong:
            denied = wrong.get("/v1/sessions")
        with _client(port) as client:
            kept = client.post("/v1/sessions", json={"title": "kept"})
            listed = client.get("/v1/sessions")
            query = client.get("/v1/sessions", params={"token": TOKEN})
    assert missing.status_code == 401
    assert leaked.status_code == 401
    assert denied.status_code == 401
    for response in (missing, leaked, denied):
        assert response.json() == {
            "error": "unauthorized",
            "message": "missing or wrong bearer token",
        }
        assert TOKEN not in response.text
        assert OTHER not in response.text
        assert "should-not-exist" not in response.text
        assert TOKEN not in response.headers.get("www-authenticate", "")
    assert kept.status_code == 201
    assert [row["title"] for row in listed.json()["sessions"]] == ["kept"]
    assert query.status_code == 400
    assert query.json()["error"] == "unknown_field"
    assert TOKEN not in query.text


def test_query_token_does_not_authenticate(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port):
        status, headers, body = _exchange(
            port,
            path=f"/v1/sessions?token={TOKEN}",
            token=None,
        )
    assert status == 401
    assert TOKEN.encode() not in body
    blob = "\n".join(headers.values()).encode() + body
    assert TOKEN.encode() not in blob
    assert b"sessions" not in body or b"unauthorized" in body


def test_bad_host_is_421_and_is_not_copied(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port):
        status, headers, body = _exchange(port, host=f"evil.example:{port}")
        wrong_port, _, wrong_body = _exchange(port, host="127.0.0.1:1")
        local, local_headers, local_body = _exchange(port, host=f"localhost:{port}")
        missing, _, missing_body = _exchange(port, send_host=False)
        again, _, again_body = _exchange(port)
    assert status == 421
    assert _body(body) == {"error": "bad_host", "message": "host is not loopback"}
    assert b"evil.example" not in body
    assert "evil.example" not in "\n".join(headers.values())
    assert wrong_port == 421
    assert b"sessions" not in wrong_body
    assert local == 200
    # HTTP/1.1 without Host is rejected by the parser (400) before the app.
    # The listener must still accept the next request.
    assert missing == 400
    assert b"sessions" not in missing_body
    assert again == 200
    assert _body(again_body) == {"sessions": []}
    assert _body(local_body) == {"sessions": []}
    assert "access-control-allow-origin" not in local_headers


def test_origin_must_be_http_loopback_and_is_not_star(tmp_path):
    db = tmp_path / "state.db"
    evil = "http://evil.example"
    ok = "http://127.0.0.1:5173"
    with _listening(db) as (_server, _host, port):
        status, headers, body = _exchange(port, origin=evil)
        https, https_headers, https_body = _exchange(port, origin="https://127.0.0.1")
        with _client(port, origin=ok) as client:
            allowed = client.get("/v1/sessions")
        with _client(port, origin="http://localhost:9") as client:
            local = client.get("/v1/sessions")
    assert status == 403
    assert _body(body) == {"error": "origin", "message": "origin is not an http loopback origin"}
    assert evil.encode() not in body
    assert "evil.example" not in "\n".join(headers.values())
    assert "access-control-allow-origin" not in headers
    assert https == 403
    assert b"https://127.0.0.1" not in https_body
    assert "access-control-allow-origin" not in https_headers
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == ok
    assert allowed.headers["access-control-allow-origin"] != "*"
    assert local.status_code == 200
    assert local.headers["access-control-allow-origin"] == "http://localhost:9"


def test_preflight_does_not_require_a_token_and_does_not_open_unknown_routes(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port):
        status, headers, body = _exchange(
            port, method="OPTIONS", path="/v1/sessions", token=None, origin="http://127.0.0.1:3000"
        )
        no_origin, _, _ = _exchange(port, method="OPTIONS", path="/v1/sessions", token=None)
        unknown, _, unknown_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/export",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        revoke, revoke_headers, revoke_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/memory/revoke",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        preview, preview_headers, preview_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/memory/revoke/preview",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        reaffirm, reaffirm_headers, reaffirm_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/memory/mem_0123456789ab/reaffirm",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        memory, memory_headers, memory_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/memory",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        why, why_headers, why_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/memory/mem_0123456789ab/why",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        approval, approval_headers, approval_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/approvals/a_0123456789ab",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        stream, stream_headers, stream_body = _exchange(
            port,
            method="OPTIONS",
            path="/v1/sessions/s_0123456789ab/stream",
            token=None,
            origin="http://127.0.0.1:3000",
        )
        item, item_headers, _ = _exchange(
            port,
            method="OPTIONS",
            path="/v1/sessions/s_0123456789ab",
            token=None,
            origin="http://localhost:1",
        )
    assert status == 204
    assert body == b""
    assert headers["access-control-allow-origin"] == "http://127.0.0.1:3000"
    assert headers["access-control-allow-origin"] != "*"
    assert "GET" in headers["access-control-allow-methods"]
    assert "POST" in headers["access-control-allow-methods"]
    assert "Authorization" in headers["access-control-allow-headers"]
    assert no_origin == 405
    assert unknown == 404
    assert b"memory" not in unknown_body
    assert revoke == 204
    assert revoke_body == b""
    assert revoke_headers["access-control-allow-methods"] == "POST, OPTIONS"
    assert preview == 204
    assert preview_body == b""
    assert preview_headers["access-control-allow-methods"] == "POST, OPTIONS"
    assert reaffirm == 204
    assert reaffirm_body == b""
    assert reaffirm_headers["access-control-allow-methods"] == "POST, OPTIONS"
    assert memory == 204
    assert memory_body == b""
    assert memory_headers["access-control-allow-methods"] == "GET, OPTIONS"
    assert why == 204
    assert why_body == b""
    assert why_headers["access-control-allow-methods"] == "GET, OPTIONS"
    assert approval == 204
    assert approval_body == b""
    assert "POST" in approval_headers["access-control-allow-methods"]
    assert "GET" not in approval_headers["access-control-allow-methods"]
    assert stream == 204
    assert stream_body == b""
    assert "GET" in stream_headers["access-control-allow-methods"]
    assert "POST" not in stream_headers["access-control-allow-methods"]
    assert item == 204
    assert "GET" in item_headers["access-control-allow-methods"]
    assert "POST" not in item_headers["access-control-allow-methods"]


def test_duplicate_authorization_does_not_authenticate(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port):
        status, _, body = _exchange(
            port,
            token=None,
            extra=[
                "Authorization: Bearer not-the-real-token",
                f"Authorization: Bearer {TOKEN}",
            ],
        )
    assert status == 400
    assert _body(body)["error"] == "invalid_field"
    assert TOKEN.encode() not in body
    assert b"sessions" not in body or b"invalid field" in body


def test_wrong_token_with_a_valid_origin_still_401(tmp_path):
    db = tmp_path / "state.db"
    origin = "http://127.0.0.1:4242"
    with (
        _listening(db) as (_server, _host, port),
        _client(port, token=OTHER, origin=origin) as client,
    ):
        response = client.post("/v1/sessions", json={"title": "nope"})
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == origin
    assert OTHER not in response.text
    assert "nope" not in response.text


# --- CLI --------------------------------------------------------------------


def test_cli_help_names_the_loopback_listener():
    result = CliRunner().invoke(app, ["web", "--help"])
    assert result.exit_code == 0
    text = result.output
    assert "127.0.0.1" in text
    assert "8766" in text
    assert "MILYONUS_WEB_TOKEN" in text
    assert "loopback" in text.casefold()
    assert "0.0.0.0" in text


def test_cli_refuses_a_missing_token_and_a_public_host(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.delenv(TOKEN_ENV, raising=False)

    def boom(*_args, **_kwargs):
        raise AssertionError("refused web server must not listen")

    monkeypatch.setattr("milyonus.web.serve.socket.socket", boom)
    runner = CliRunner()
    missing = runner.invoke(app, ["web"])
    assert missing.exit_code == 1
    assert "bearer token" in missing.output.casefold()
    remote = runner.invoke(app, ["web", "--host", "0.0.0.0", "--token", TOKEN])
    assert remote.exit_code == 1
    assert "non-loopback" in remote.output.casefold()
    assert TOKEN not in missing.output
    assert TOKEN not in remote.output


def test_cli_passes_loopback_and_does_not_print_the_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    seen: dict[str, object] = {}

    def fake_start(self: WebServer) -> tuple[str, int]:
        seen["host"] = self.host
        seen["port"] = self.port
        seen["token"] = self.token
        return ("127.0.0.1", 9)

    monkeypatch.setattr(WebServer, "start", fake_start)
    monkeypatch.setattr(WebServer, "serve_forever", lambda self: None)
    result = CliRunner().invoke(app, ["web", "--token", TOKEN, "--port", "9"])
    assert result.exit_code == 0, result.output
    assert seen == {"host": "127.0.0.1", "port": 9, "token": TOKEN}
    combined = (result.stdout or "") + (result.stderr or "") + (result.output or "")
    assert "http://127.0.0.1:9" in combined
    assert TOKEN not in combined


def test_cli_flag_wins_over_env_and_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.setenv(TOKEN_ENV, OTHER)
    (tmp_path / ".env").write_text(
        f"{TOKEN_ENV}={TOKEN}\nOPENAI_API_KEY={_SECRET}\n",
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def fake_start(self: WebServer) -> tuple[str, int]:
        seen["token"] = self.token
        return ("127.0.0.1", 8766)

    monkeypatch.setattr(WebServer, "start", fake_start)
    monkeypatch.setattr(WebServer, "serve_forever", lambda self: None)
    result = CliRunner().invoke(app, ["web", "--token", TOKEN])
    assert result.exit_code == 0, result.output
    assert seen["token"] == TOKEN
    combined = (result.stdout or "") + (result.stderr or "") + (result.output or "")
    assert TOKEN not in combined
    assert OTHER not in combined
    assert _SECRET not in combined


def test_cli_token_from_env_file_is_not_printed(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    (tmp_path / ".env").write_text(f"{TOKEN_ENV}={TOKEN}\n", encoding="utf-8")
    seen: dict[str, object] = {}

    def fake_start(self: WebServer) -> tuple[str, int]:
        seen["token"] = self.token
        return ("127.0.0.1", 8766)

    monkeypatch.setattr(WebServer, "start", fake_start)
    monkeypatch.setattr(WebServer, "serve_forever", lambda self: None)
    result = CliRunner().invoke(app, ["web"])
    assert result.exit_code == 0, result.output
    assert seen["token"] == TOKEN
    combined = (result.stdout or "") + (result.stderr or "") + (result.output or "")
    assert TOKEN not in combined


def test_post_to_a_session_is_not_a_message_route(tmp_path):
    db = tmp_path / "state.db"
    with _listening(db) as (_server, _host, port), _client(port) as client:
        created = client.post("/v1/sessions", json={"title": "x"})
        sid = created.json()["id"]
        posted = client.post(f"/v1/sessions/{sid}", json={"text": "hello"})
        assert posted.status_code == 405
        assert posted.json() == {"error": "invalid_field", "message": "method not allowed"}
        thread = client.get(f"/v1/sessions/{sid}")
        assert thread.json()["messages"] == []
