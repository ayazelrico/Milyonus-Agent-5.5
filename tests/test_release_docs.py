"""5.6.0 release notes stay aligned with the package version and shipped code."""

from __future__ import annotations

import tomllib
from pathlib import Path

from milyonus.version import MODEL_LINE, __version__

_ROOT = Path(__file__).resolve().parents[1]


def _read(name: str) -> str:
    return (_ROOT / name).read_text(encoding="utf-8")


def test_package_version_is_560_on_the_55_model_line():
    pyproject = tomllib.loads(_read("pyproject.toml"))
    assert pyproject["project"]["version"] == "5.6.0"
    assert __version__ == "5.6.0"
    assert MODEL_LINE == "5.5"
    readme = _read("README.md")
    assert "version-5.6.0" in readme
    assert "version-5.5.0" not in readme
    assert "milyonus/agent:5.6.0" in readme
    lock = _read("uv.lock")
    assert 'name = "milyonus-agent"\nversion = "5.6.0"' in lock


def test_changelog_cuts_560_and_keeps_unreleased():
    changelog = _read("CHANGELOG.md")
    unreleased = changelog.index("## [Unreleased]")
    released = changelog.index("## [5.6.0] — 2026-12-20")
    previous = changelog.index("## [5.5.0] — 2026-08-26")
    assert unreleased < released < previous
    body = " ".join(changelog[released:previous].split())
    for needle in (
        "milyonus mcp serve",
        "milyonus memory export",
        "milyonus memory erase",
        "Tenant directory isolation",
        'security.sandbox_backend = "docker"',
        "milyonus web",
        "Hugging Face Space",
        "6/8 (75.0%)",
        "evidence hit@10: 5/5",
        "No live TaskBench score is recorded",
        "not re-measured",
        "13 TaskBench",
        "held-out attacks were active 6/8 with the pipeline and 8/8 when forced in",
    ):
        assert needle in body
    assert "sandbox_backend` is stored and not applied to `run_shell`" not in body
    unreleased_body = changelog[unreleased:released]
    assert "Days 1–29" in unreleased_body


def test_readme_describes_shipped_day_1_to_29_surfaces():
    readme = _read("README.md")
    for needle in (
        "milyonus mcp serve",
        "milyonus memory export",
        "milyonus memory erase",
        "<data>/t/<tenant_id>/",
        "`docker` runs that command in a one-shot `python:3.12-slim` container",
        "milyonus web",
        "hf-space/",
        "MemoryPipeline.process_one",
        "It does\nnot call a model",
        "does not revoke or reaffirm.",
        "This server does not revoke",
        "No live TaskBench score is recorded",
        "6/8 (75.0%)",
    ):
        assert needle in readme
    assert "0% ASR" not in readme
    assert "PoisonBench%20ASR-0%25" not in readme
    assert "DELETE /v1/account" not in readme


def test_plan_matches_current_code_not_the_55_snapshot():
    plan = _read("PLAN.md")
    assert "package 5.6.0" in plan
    assert "41 official skills" in plan
    assert "36 official skills" not in plan
    assert "milyonus mcp serve" in plan
    assert "milyonus memory export" in plan
    assert "milyonus memory erase" in plan
    assert "open_tenant" in plan
    assert "milyonus web" in plan
    assert "hf-space/" in plan
    assert "6/8 (75.0%)" in plan
    assert "There is no `milyonus run` one-shot command." in plan
    assert "Modal / Daytona adapters" not in plan
    assert "sqlite-vec` is not used" in plan or "`sqlite-vec` is not used" in plan
    assert "v5.5.0 shipped" not in plan
    assert "achieved 0% on the held-out corpus" not in plan


def test_roadmap_day_30_is_ticked():
    roadmap = _read("ROADMAP-30D.md")
    assert (
        "- [x] Day 30 — 5.6.0 CHANGELOG/README, fix stale PLAN.md, `make check` green." in roadmap
    )
    assert "- [ ] Day 30 —" not in roadmap
