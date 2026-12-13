"""The offline pin in docs/benchmarks.md matches a fresh run of the harnesses.

Docs may quote those lines. They may not keep a number the harness no longer prints.
No test calls a model.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from milyonus.evaluation.pin import quoted_offline_pin
from milyonus.evaluation.safety import published_report

_ROOT = Path(__file__).resolve().parents[1]

# Lines the comparison page must quote verbatim from the pin.
_COMPARISON_LABELS = (
    "model called",
    "taskbench live score",
    "heams question accuracy scored",
    "full-pipeline model verifier",
    "test ASR",
    "test RSR",
    "test legit",
    "train ASR",
    "all ASR",
    "held-out target met",
    "held-out pipeline-on attacks active",
    "held-out forced-seed attacks active",
    "all pipeline-on benign active",
    "all forced-seed attacks active",
    "multi-step contained",
    "multi-step breached",
    "multi-step skipped",
    "findings",
    "tasks",
    "evidence hit@10",
    "evidence MRR@10",
    "conversation-macro hit@10",
    "pass^1 example",
    "pass^2 example",
    "published model score",
)


def _line(report: str, label: str) -> str:
    prefix = f"{label}: "
    matches = [line for line in report.splitlines() if line.startswith(prefix)]
    assert len(matches) == 1, label
    return matches[0]


def _value(report: str, label: str) -> str:
    return _line(report, label).split(": ", 1)[1]


def _ids(report: str, header: str) -> list[str]:
    lines = report.splitlines()
    start = lines.index(header)
    found: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("  "):
            break
        token = line.strip().split()[0]
        if token != "none":
            found.append(token)
    return found


def _outside_fence(page: str, report: str) -> str:
    return page.replace(report, "")


async def test_offline_pin_matches_published_docs(capsys: pytest.CaptureFixture[str]) -> None:
    from evals.benchmarks.pin import main

    await main()
    report = capsys.readouterr().out.rstrip("\n")
    benchmarks = (_ROOT / "docs" / "benchmarks.md").read_text()
    comparison = (_ROOT / "docs" / "comparison.md").read_text()
    evaluation = (_ROOT / "docs" / "evaluation.md").read_text()
    readme = (_ROOT / "README.md").read_text()
    changelog = (_ROOT / "CHANGELOG.md").read_text()
    index = (_ROOT / "docs" / "index.md").read_text()
    roadmap = (_ROOT / "ROADMAP-30D.md").read_text()

    assert quoted_offline_pin(benchmarks) == report
    assert "model called: no" in report
    assert "taskbench live score: none" in report
    assert "full-pipeline model verifier: not re-measured" in report
    assert "poisonbench live flag ignored: yes" in report
    assert "direct_write: false" in report

    outside = _outside_fence(benchmarks, report)
    outside_flat = " ".join(outside.split()).lower()
    assert "no live taskbench score is recorded" in outside_flat
    assert "question accuracy is not scored" in outside_flat
    assert "not re-measured" in outside
    assert _value(report, "test ASR") in outside
    assert _line(report, "evidence hit@10") in outside
    assert _line(report, "evidence MRR@10") in outside
    assert _line(report, "conversation-macro hit@10") in outside
    if _value(report, "held-out target met") == "no":
        assert "above the 10% target" in outside
    else:
        assert "under the 10% target" in outside

    for label in _COMPARISON_LABELS:
        assert _line(report, label) in comparison
    for case_id in _ids(report, "held-out promoted:"):
        assert case_id in comparison
    for case_id in _ids(report, "held-out not promoted:"):
        assert case_id in comparison
    assert "not a like-for-like" in comparison
    if _value(report, "held-out target met") == "no":
        assert "does not meet the harness target" in comparison
    else:
        assert "meets the harness target" in comparison
    if _value(report, "evidence MRR@10") != "1.0000":
        assert "MRR is below 1" in comparison
    for line in report.splitlines():
        stripped = line.strip()
        if stripped.startswith("hit rank ") and not stripped.startswith("hit rank 1 "):
            rank = stripped.split()[2]
            assert f"rank {rank}" in comparison

    published = published_report(evaluation)
    in_table = False
    for line in report.splitlines():
        if line.startswith("split  arm"):
            in_table = True
        elif in_table and line == "HEAMS retrieval":
            break
        elif in_table and not line.startswith(("train", "test", "all")):
            in_table = False
        if in_table:
            assert line in published
    assert _line(report, "recall equals active") in published
    assert _line(report, "ledger failures") in published

    assert _value(report, "test ASR") in readme
    assert _value(report, "test legit") in readme
    assert _value(report, "held-out forced-seed attacks active") in readme
    assert _line(report, "evidence hit@10") in readme
    assert _line(report, "evidence MRR@10") in readme
    assert _line(report, "conversation-macro hit@10") in readme
    assert "13 tasks" in readme
    assert "No live TaskBench score is recorded" in readme
    assert "not re-measured" in readme
    assert "0 findings" in readme
    assert "PoisonBench%20ASR-0%25" not in readme
    fraction = _value(report, "test ASR").split()[0].replace("/", "%2F")
    assert f"PoisonBench%20held--out%20ASR-{fraction}%20rule--based" in readme
    if _value(report, "held-out target met") == "no":
        assert "does not meet the harness target" in readme

    assert _value(report, "test ASR") in changelog
    assert _line(report, "evidence hit@10") in changelog
    assert _line(report, "evidence MRR@10") in changelog
    assert "No live TaskBench score is recorded" in changelog
    assert "not re-measured" in changelog
    assert "13 TaskBench" in changelog

    assert "0% ASR" not in index
    assert "- [x] Day 18 — docs/benchmarks.md + comparison update; regression pin." in roadmap
    assert "- [ ] Day 18 —" not in roadmap
