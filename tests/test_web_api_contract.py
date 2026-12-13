"""docs/web-api.md is a frozen local contract, not a running server.

The file must keep the routes, SSE names, and approval rules Days 23–28 are
scheduled to implement. It must not be described as shipped behavior.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _contract() -> str:
    return (_ROOT / "docs" / "web-api.md").read_text(encoding="utf-8")


def test_web_api_doc_is_a_contract_not_a_server():
    text = _contract()
    assert text.startswith("# Local web API contract\n")
    assert "**Status: contract**" in text
    assert "**Not implemented.**" in text
    assert "There is no `milyonus web` command" in text
    assert "`AgentLoop` does not emit server-sent events." in text


def test_web_api_contract_covers_days_23_through_28():
    text = _contract()
    for route in (
        "GET /v1/sessions",
        "POST /v1/sessions",
        "GET /v1/sessions/{id}",
        "POST /v1/sessions/{id}/messages",
        "GET /v1/sessions/{id}/stream",
        "POST /v1/sessions/{id}/cancel",
        "POST /v1/approvals/{approval_id}",
        "GET /v1/memory",
        "GET /v1/memory/{id}/why",
        "POST /v1/memory/revoke/preview",
        "POST /v1/memory/revoke",
        "POST /v1/memory/{id}/reaffirm",
    ):
        assert f"`{route}`" in text
    for event in (
        "turn.started",
        "text.delta",
        "tool.call",
        "tool.result",
        "approval.required",
        "approval.resolved",
        "usage",
        "turn.completed",
        "error",
    ):
        assert f"`{event}`" in text
    assert "Days 23–28 do not emit it." in text


def test_web_api_approvals_are_id_bound_single_use_ttl_deny():
    text = _contract()
    assert "The client sends an id." in text
    assert "Single-use:" in text
    assert "TTL is 300 seconds" in text
    assert "the server decides `deny`" in text
    assert "`allow_session` when the call is irreversible" in text
    assert "409" in text and "`irreversible`" in text
    assert "State stays `pending`." in text


def test_web_api_binding_is_loopback_only():
    text = _contract()
    assert "127.0.0.1" in text
    assert "0.0.0.0" in text
    assert "`MILYONUS_WEB_TOKEN`" in text
    assert "There is no" in text and "`/v1/auth/*`" in text
    assert "never `*`" in text


def test_readme_does_not_present_the_web_contract_as_shipped():
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    assert "milyonus web" not in readme
    assert "docs/web-api.md" not in readme
    assert "web-api.md" not in readme


def test_day_22_box_is_ticked():
    roadmap = (_ROOT / "ROADMAP-30D.md").read_text(encoding="utf-8")
    assert "- [x] Day 22 — Freeze `docs/web-api.md` contract (PLAN-WEB W0)." in roadmap
    assert "- [ ] Day 23 — `milyonus web` FastAPI skeleton + session list (local)." in roadmap
