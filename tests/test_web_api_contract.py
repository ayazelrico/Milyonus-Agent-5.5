"""docs/web-api.md stays the local contract.

Day 28 serves the chat page, the listener, the session routes, the turn
stream, ``POST /v1/approvals/{approval_id}``, memory list and why, revoke
preview, revoke, and weak reaffirm. The file must keep the SSE names and
approval rules, and it must not describe those Day 28 routes as unserved.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _contract() -> str:
    return (_ROOT / "docs" / "web-api.md").read_text(encoding="utf-8")


def test_web_api_doc_marks_day_28_routes_served():
    text = _contract()
    assert text.startswith("# Local web API contract\n")
    assert "**Status: contract**" in text
    assert "`milyonus web` is the loopback listener." in text
    assert "Day 27 serves `GET /v1/memory` and `GET /v1/memory/{id}/why`." in text
    assert "Day 28 serves `POST /v1/memory/revoke/preview`" in text
    assert "`POST /v1/memory/revoke`" in text
    assert "`POST /v1/memory/{id}/reaffirm`" in text
    assert "Day 28 is not implemented" not in text
    assert "there is no revoke or reaffirm route" not in text
    assert "Days 27–28 are not implemented" not in text
    assert "no memory route" not in text
    assert "`GET /`" in text
    assert "`POST /v1/approvals/{approval_id}`" in text
    assert "does not accept a decision" not in text
    assert "`POST /v1/sessions/{id}/stream`" in text or "`GET /v1/sessions/{id}/stream`" in text
    assert "`AgentLoop` does not emit server-sent events." not in text
    assert "There is no `milyonus web` command" not in text
    assert "Revoke and reaffirm are not served." not in text
    assert "not call revoke or reaffirm." in text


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


def test_readme_describes_the_session_and_stream_api():
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## ✦ Local session API", 1)[1].split("\n## ", 1)[0]
    assert "milyonus web" in section
    assert "127.0.0.1" in section
    assert "8766" in section
    assert "/v1/sessions" in section
    assert "/v1/sessions/{id}/messages" in section
    assert "/v1/sessions/{id}/stream" in section
    assert "/v1/sessions/{id}/cancel" in section
    assert "text/event-stream" in section
    assert "does not run a turn" not in section
    assert "/v1/approvals/{approval_id}" in section
    assert "allow_session" in section
    assert "300" in section
    assert "http://127.0.0.1:8766/" in section
    assert "Allow for this session" in section
    assert "GET /v1/memory" in section or "`GET` | `/v1/memory`" in section
    assert "/v1/memory/{id}/why" in section
    assert "POST /v1/memory/revoke/preview" in section
    assert "POST /v1/memory/revoke" in section
    assert "POST /v1/memory/{id}/reaffirm" in section
    assert "does not write" in section
    assert "429" in section
    assert "t0_cli_only" in section
    assert (
        "The page does not revoke or reaffirm." in section
        or "does not revoke or reaffirm." in section
    )
    assert "Revoke and reaffirm are not served." not in section


def test_week_4_and_day_30_boxes_are_ticked():
    roadmap = (_ROOT / "ROADMAP-30D.md").read_text(encoding="utf-8")
    assert "- [x] Day 22 — Freeze `docs/web-api.md` contract (PLAN-WEB W0)." in roadmap
    assert "- [x] Day 23 — `milyonus web` FastAPI skeleton + session list (local)." in roadmap
    assert "- [x] Day 24 — SSE streaming from AgentLoop." in roadmap
    assert "- [x] Day 25 — Approvals API (id-bound, TTL=deny, single-use)." in roadmap
    assert "- [x] Day 26 — Chat UI MVP: thread + stream + approval card." in roadmap
    assert "- [x] Day 27 — Memory inspector: list, trust bar, why." in roadmap
    assert "- [x] Day 28 — Revoke-by-source preview + reaffirm (rate limit holds)." in roadmap
    assert "- [x] Day 29 — HF Space: multi-step attack scenario + decay visual." in roadmap
    assert (
        "- [x] Day 30 — 5.6.0 CHANGELOG/README, fix stale PLAN.md, `make check` green." in roadmap
    )
    assert "- [ ] Day 30 —" not in roadmap
