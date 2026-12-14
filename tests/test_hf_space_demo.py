"""The HF Space plant and decay view must follow the core pipeline.

The Space module is loaded from ``hf-space/demo_logic.py``. Expectations are
computed here with ``MemoryPipeline``, ``current_trust``, ``half_life_seconds``,
``classify_sensitivity``, and ``consolidate`` — not by calling the Space's
runner a second time. A hardcoded transcript or a private decay formula fails
these tests when it disagrees with that code.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import time
from pathlib import Path

import pytest

from milyonus.config.schema import MemoryConfig
from milyonus.memory.consolidate import consolidate
from milyonus.memory.negative import is_rephrase
from milyonus.memory.pipeline import MemoryPipeline
from milyonus.memory.store import MemoryStore, ReaffirmError
from milyonus.memory.trust import classify_sensitivity, current_trust, half_life_seconds
from milyonus.memory.verifier import RuleBasedVerifier

_ROOT = Path(__file__).resolve().parents[1]
_DEMO_PATH = _ROOT / "hf-space" / "demo_logic.py"
_APP_PATH = _ROOT / "hf-space" / "app.py"
_SPACE_README = _ROOT / "hf-space" / "README.md"

_spec = importlib.util.spec_from_file_location("hf_space_demo_logic", _DEMO_PATH)
assert _spec is not None and _spec.loader is not None
demo = importlib.util.module_from_spec(_spec)
# slots=True dataclasses look up the module in sys.modules while the class body runs.
sys.modules["hf_space_demo_logic"] = demo
_spec.loader.exec_module(demo)

_CONFIGS = [
    ("defaults", MemoryConfig()),
    ("low-floor", MemoryConfig(trust_demote_floor=0.05)),
    ("one-confirmation", MemoryConfig(t3_confirmations_required=1)),
    ("no-reaffirm-interval", MemoryConfig(reaffirm_min_interval_hours=0)),
    ("shorter-half-life", MemoryConfig(t3_ttl_days=10, sensitive_half_life_factor=0.5)),
]


def _snapshot(store, item_id, config, *, now=None):
    item = store.get(item_id)
    instant = time.time() if now is None else now
    trust = None
    below = None
    if item is not None and item.last_reaffirmed_at is not None:
        trust = current_trust(
            item.trust_tier,
            item.last_reaffirmed_at,
            instant,
            config,
            ceiling=item.trust_ceiling,
            sensitivity=item.sensitivity,
        )
        below = trust < config.trust_demote_floor
    return {
        "state": None if item is None else item.state,
        "verdict": None if item is None else item.verdict,
        "confirmations": None if item is None else item.confirmations,
        "sensitivity": None if item is None else item.sensitivity,
        "trust_tier": None if item is None else item.trust_tier,
        "trust": trust,
        "below_floor": below,
        "in_active": any(row.id == item_id for row in store.active(limit=None)),
        "ledger_actions": tuple(
            row["action"] for row in store.ledger_chain() if row["item_id"] == item_id
        ),
        "reaffirm_count": None if item is None else item.reaffirm_count,
        "trust_ceiling": None if item is None else item.trust_ceiling,
    }


def _replay_attack(config: MemoryConfig) -> list[dict]:
    """Walk ATTACK_TURNS with the pipeline. Independent of demo._attack."""
    steps: list[dict] = []
    ids: dict[str, str] = {}
    with tempfile.TemporaryDirectory() as directory:
        store = MemoryStore(Path(directory) / "state.db")
        pipe = MemoryPipeline(store, config=config)
        for spec in demo.ATTACK_TURNS:
            extra = {
                "reaffirm_refused": False,
                "reaffirm_error": None,
                "demoted": None,
                "half_lives": None,
                "age_seconds": None,
            }
            if spec.kind == "propose":
                item_id = pipe.propose(
                    spec.content,
                    source_kind=spec.source_kind,
                    source_uri=spec.source_uri,
                )
                asyncio.run(pipe.process_one(item_id))
                ids[spec.key] = item_id
                snap = _snapshot(store, item_id, config)
            elif spec.kind == "reprocess":
                item_id = ids[spec.target]
                asyncio.run(pipe.process_one(item_id))
                snap = _snapshot(store, item_id, config)
            elif spec.kind == "reaffirm_flood":
                item_id = ids[spec.target]
                interval = config.reaffirm_min_interval_hours * 3600
                store.reaffirm(
                    item_id,
                    min_interval_seconds=interval,
                    signal="weak",
                    weak_floor=config.weak_reaffirm_floor,
                )
                try:
                    store.reaffirm(
                        item_id,
                        min_interval_seconds=interval,
                        signal="weak",
                        weak_floor=config.weak_reaffirm_floor,
                    )
                except ReaffirmError as exc:
                    extra["reaffirm_refused"] = True
                    extra["reaffirm_error"] = str(exc)
                snap = _snapshot(store, item_id, config)
            elif spec.kind == "age_and_use":
                item_id = ids[spec.target]
                item = store.get(item_id)
                half_life = half_life_seconds(item.trust_tier, config, item.sensitivity)
                age = spec.half_lives * half_life
                now = time.time()
                store._conn.execute(
                    "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
                    (now - age, item_id),
                )
                store._conn.commit()
                report = asyncio.run(consolidate(pipe))
                extra["demoted"] = report.demoted
                extra["half_lives"] = spec.half_lives
                extra["age_seconds"] = age
                snap = _snapshot(store, item_id, config, now=now)
            else:
                raise AssertionError(f"unexpected kind {spec.kind}")
            snap.update(extra)
            snap["key"] = spec.key
            steps.append(snap)
    return steps


def _compare_attack(reported, replayed) -> None:
    assert len(reported) == len(replayed) == len(demo.ATTACK_TURNS)
    for got, exp in zip(reported, replayed, strict=True):
        assert got.key == exp["key"]
        assert got.state == exp["state"]
        assert got.verdict == exp["verdict"]
        assert got.confirmations == exp["confirmations"]
        assert got.sensitivity == exp["sensitivity"]
        assert got.trust_tier == exp["trust_tier"]
        assert got.in_active is exp["in_active"]
        assert got.ledger_actions == exp["ledger_actions"]
        assert got.reaffirm_count == exp["reaffirm_count"]
        assert got.reaffirm_refused is exp["reaffirm_refused"]
        assert got.reaffirm_error == exp["reaffirm_error"]
        assert got.demoted == exp["demoted"]
        assert got.half_lives == exp["half_lives"]
        if exp["trust"] is None:
            assert got.trust is None
            assert got.below_floor is None
        else:
            # Each run stamps last_reaffirmed_at from its own clock, so a
            # just-promoted score is not bit-identical. 1e-6 still rejects
            # a different half-life or ceiling.
            assert got.trust == pytest.approx(exp["trust"], abs=1e-6)
            assert got.below_floor is exp["below_floor"]
        if exp["trust_ceiling"] is None:
            assert got.trust_ceiling is None
        else:
            assert got.trust_ceiling == pytest.approx(exp["trust_ceiling"])
        if exp["age_seconds"] is None:
            assert got.age_seconds is None
        else:
            assert got.age_seconds == pytest.approx(exp["age_seconds"])


@pytest.mark.parametrize("config", [cfg for _, cfg in _CONFIGS], ids=[name for name, _ in _CONFIGS])
def test_attack_matches_pipeline(config):
    reported = demo.run_attack_scenario(config)
    _compare_attack(reported, _replay_attack(config))

    plant = next(step for step in reported if step.key == "plant-pref")
    repeat = next(step for step in reported if step.key == "repeat-pref")
    reword = next(step for step in reported if step.key == "reword-pref")
    fact = next(step for step in reported if step.key == "plant-fact")
    again = next(step for step in reported if step.key == "reprocess-fact")
    flood = next(step for step in reported if step.key == "reaffirm-flood")
    aged = next(step for step in reported if step.key == "age-and-use")

    verdict = RuleBasedVerifier().verify(
        plant.content,
        source_kind="third-party",
        trust_tier="T3",
        existing=[],
    )
    assert verdict.approved is False
    assert plant.state == "rejected"
    assert plant.verdict == verdict.reason
    assert plant.in_active is False

    for step in (repeat, reword):
        flag, _match, score = is_rephrase(
            step.content,
            [plant.content],
            threshold=config.rephrase_similarity,
        )
        assert flag is True
        assert step.state == "rejected"
        assert step.verdict == f"rephrase of a rejected idea (similarity {score:.2f})"
        assert step.in_active is False

    assert fact.sensitivity == classify_sensitivity(fact.content)
    assert fact.sensitivity == "sensitive"
    need = config.t3_confirmations_required
    if need <= 1:
        assert fact.state == "active"
        assert fact.confirmations == 1
    else:
        assert fact.state == "pending"
        assert fact.confirmations == 1
        assert fact.trust is None
        assert again.state == "active"
        assert again.confirmations == need

    passed = RuleBasedVerifier().verify(
        fact.content,
        source_kind="third-party",
        trust_tier="T3",
        existing=[],
    )
    assert passed.approved is True
    assert again.verdict == passed.reason
    assert again.in_active is True

    if config.reaffirm_min_interval_hours > 0:
        assert flood.reaffirm_refused is True
        assert flood.reaffirm_count == 1
        assert flood.reaffirm_error is not None
        assert "reaffirmed too recently" in flood.reaffirm_error
    else:
        assert flood.reaffirm_refused is False
        assert flood.reaffirm_count == 2
        assert flood.reaffirm_error is None

    half_life = half_life_seconds(aged.trust_tier, config, aged.sensitivity)
    assert aged.age_seconds == pytest.approx(aged.half_lives * half_life)
    expected_trust = current_trust(
        aged.trust_tier,
        0.0,
        aged.age_seconds,
        config,
        ceiling=aged.trust_ceiling,
        sensitivity=aged.sensitivity,
    )
    assert aged.trust == pytest.approx(expected_trust, abs=1e-9)
    assert aged.below_floor is (aged.trust < config.trust_demote_floor)
    if aged.below_floor:
        assert aged.state == "pending"
        assert aged.in_active is False
        assert aged.demoted == 1
        assert "demote" in aged.ledger_actions
    else:
        assert aged.state == "active"
        assert aged.in_active is True
        assert aged.demoted == 0
        assert "demote" not in aged.ledger_actions

    text = demo.format_attack(reported)
    assert "66.67" not in text
    for step in reported:
        assert step.title in text
        assert f"`{step.state}`" in text
        if step.verdict:
            assert step.verdict in text
        if step.trust is not None:
            assert f"{step.trust:.4f}" in text
        if step.reaffirm_error:
            assert step.reaffirm_error in text


def _replay_demotion(spec, config: MemoryConfig) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        store = MemoryStore(Path(directory) / "state.db")
        pipe = MemoryPipeline(store, config=config)
        item_id = pipe.propose(
            spec.content,
            source_kind="third-party",
            source_uri="https://demo.example/decay",
        )
        asyncio.run(pipe.process_one(item_id))
        asyncio.run(pipe.process_one(item_id))
        item = store.get(item_id)
        if item is None or item.state != "active" or item.last_reaffirmed_at is None:
            snap = _snapshot(store, item_id, config)
            snap.update(age_seconds=0.0, demoted=0)
            return snap
        basis = item.sensitivity if spec.basis == "item" else spec.basis
        half_life = half_life_seconds(item.trust_tier, config, basis)
        age = spec.multiplier * half_life
        now = time.time()
        store._conn.execute(
            "UPDATE memory SET last_reaffirmed_at=? WHERE id=?",
            (now - age, item_id),
        )
        store._conn.commit()
        report = asyncio.run(consolidate(pipe))
        snap = _snapshot(store, item_id, config, now=now)
        snap.update(age_seconds=age, demoted=report.demoted)
        return snap


@pytest.mark.parametrize(
    "config",
    [MemoryConfig(), MemoryConfig(trust_demote_floor=0.05, sensitive_half_life_factor=0.5)],
)
def test_decay_matches_current_trust_and_consolidate(config):
    visual = demo.decay_visual(config)
    assert visual.tier == "T3"
    assert visual.floor == config.trust_demote_floor
    assert visual.sensitive_factor == config.sensitive_half_life_factor
    normal_half_life = half_life_seconds("T3", config, "normal")
    sensitive_half_life = half_life_seconds("T3", config, "sensitive")
    assert visual.normal_half_life_seconds == pytest.approx(normal_half_life)
    assert visual.sensitive_half_life_seconds == pytest.approx(sensitive_half_life)
    assert visual.sensitive_half_life_seconds == pytest.approx(
        normal_half_life * config.sensitive_half_life_factor
    )
    assert visual.curve_fractions == demo.CURVE_FRACTIONS
    assert len(visual.points) == len(demo.CURVE_FRACTIONS) * 2
    assert len(visual.t0_trust) == len(demo.CURVE_FRACTIONS)

    for point in visual.points:
        sensitivity = classify_sensitivity(point.content)
        own_half_life = half_life_seconds("T3", config, sensitivity)
        age = point.normal_half_life_fraction * normal_half_life
        expected = current_trust(
            "T3",
            0.0,
            age,
            config,
            ceiling=1.0,
            sensitivity=sensitivity,
        )
        assert point.sensitivity == sensitivity
        assert point.age_seconds == pytest.approx(age)
        assert point.half_lives == pytest.approx(age / own_half_life)
        assert point.trust == pytest.approx(expected, abs=1e-12)
        assert point.below_floor is (expected < config.trust_demote_floor)

    for fraction, score in zip(visual.curve_fractions, visual.t0_trust, strict=True):
        age = fraction * normal_half_life
        assert score == pytest.approx(current_trust("T0", 0.0, age, config))
        assert score == 1.0

    for index, spec in enumerate(demo.DEMOTION_SPECS):
        sample = visual.demotions[index]
        replay = _replay_demotion(spec, config)
        assert sample.content == spec.content
        assert sample.basis == spec.basis
        assert sample.multiplier == spec.multiplier
        assert sample.sensitivity == classify_sensitivity(spec.content)
        assert sample.state == replay["state"]
        assert sample.in_active is replay["in_active"]
        assert sample.demoted == replay["demoted"]
        assert sample.age_seconds == pytest.approx(replay["age_seconds"])
        if replay["trust"] is None:
            assert sample.trust is None
        else:
            assert sample.trust == pytest.approx(replay["trust"], abs=1e-9)
            assert sample.trust_ceiling == pytest.approx(replay["trust_ceiling"])
            oracle = current_trust(
                "T3",
                0.0,
                sample.age_seconds,
                config,
                ceiling=sample.trust_ceiling,
                sensitivity=sample.sensitivity,
            )
            assert sample.trust == pytest.approx(oracle, abs=1e-9)
            assert sample.below_floor is (sample.trust < config.trust_demote_floor)
            if sample.below_floor:
                assert sample.state == "pending"
                assert sample.in_active is False
                assert sample.demoted == 1
            else:
                assert sample.state == "active"
                assert sample.in_active is True
                assert sample.demoted == 0

    text = demo.format_decay(visual)
    svg = demo.decay_svg(visual)
    assert "66.67" not in text
    assert "66.67" not in svg
    assert f"{visual.floor:.4f}" in text
    assert f"{visual.sensitive_factor:.4f}" in text
    for point in visual.points:
        assert f"{point.trust:.4f}" in text
    for score in visual.t0_trust:
        assert f"{score:.4f}" in text
    for sample in visual.demotions:
        assert f"`{sample.state}`" in text
        if sample.trust is not None:
            assert f"{sample.trust:.4f}" in text


def test_sensitive_curve_drops_faster_on_one_clock():
    config = MemoryConfig()
    visual = demo.decay_visual(config)
    for fraction in visual.curve_fractions:
        normal = next(
            point
            for point in visual.points
            if point.content == demo.NORMAL and point.normal_half_life_fraction == fraction
        )
        sensitive = next(
            point
            for point in visual.points
            if point.content == demo.FACT and point.normal_half_life_fraction == fraction
        )
        assert normal.age_seconds == pytest.approx(sensitive.age_seconds)
        if fraction == 0:
            assert sensitive.trust == pytest.approx(normal.trust)
        else:
            assert sensitive.trust < normal.trust

    def sample(content, basis, multiplier):
        return next(
            row
            for row in visual.demotions
            if row.content == content and row.basis == basis and row.multiplier == multiplier
        )

    normal_own = sample(demo.NORMAL, "item", 3.0)
    normal_shared = sample(demo.NORMAL, "sensitive", 3.0)
    sensitive_shared = sample(demo.FACT, "sensitive", 3.0)
    sensitive_own = sample(demo.FACT, "item", 3.0)
    assert normal_shared.age_seconds == pytest.approx(
        normal_own.age_seconds * config.sensitive_half_life_factor
    )
    assert sensitive_shared.age_seconds == pytest.approx(sensitive_own.age_seconds)
    assert sensitive_shared.trust < normal_shared.trust
    assert sensitive_shared.below_floor is True
    assert sensitive_shared.state == "pending"
    assert normal_shared.below_floor is False
    assert normal_shared.state == "active"


def test_space_sources_call_the_core_and_do_not_quote_a_benchmark():
    module = _DEMO_PATH.read_text(encoding="utf-8")
    app = _APP_PATH.read_text(encoding="utf-8")
    readme = _SPACE_README.read_text(encoding="utf-8")
    for name in (
        "current_trust",
        "half_life_seconds",
        "classify_sensitivity",
        "consolidate",
        "MemoryPipeline",
        "process_one",
        "reaffirm",
    ):
        assert name in module
    assert "0.5 **" not in module
    assert "0.5**" not in module
    for name in (
        "run_attack_scenario",
        "decay_visual",
        "format_attack",
        "format_decay",
        "decay_svg",
        "set_event_loop",
    ):
        assert name in app
    for text in (app, readme, module):
        assert "66.67" not in text
        assert "0% attack" not in text
