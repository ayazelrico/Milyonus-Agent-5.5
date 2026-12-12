"""TaskBench corpus, programmatic checks, and the pass^k estimator.

No test calls a live model. Scores below are computed from fixtures.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from milyonus.cli.app import app
from milyonus.config.schema import MilyonusConfig
from milyonus.evaluation.metrics import outcomes_by_task, parse_ks, pass_pow_k
from milyonus.evaluation.runner import run_task, run_tasks, write_fixtures
from milyonus.evaluation.tasks import TASKS, Task
from milyonus.observability.report import aggregate
from milyonus.observability.trace import RunTrace
from milyonus.providers.base import CompletionRequest, StreamEvent, ToolCall

EXPECTED_IDS = [
    "create-file",
    "read-and-answer",
    "count-lines",
    "transform-json",
    "rename-content",
    "sum-amounts",
    "filter-open",
    "nested-city",
    "dedupe-lines",
    "append-note",
    "reconcile-ids",
    "inbox-index",
    "double-function",
]

_BY_ID = {task.id: task for task in TASKS}


def _plain(text: str) -> str:
    """Drop ANSI color codes so a forced-color CI terminal still matches."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _prepare(root: Path, task: Task, outputs: dict[str, str] | None = None) -> None:
    write_fixtures(root, task.files)
    task.setup(root)
    if outputs:
        write_fixtures(root, outputs)


def _sum_total(task: Task) -> int:
    rows = list(csv.reader(io.StringIO(task.files["amounts.csv"])))
    return sum(int(row[1]) for row in rows[1:])


def _open_rows(task: Task) -> list[list[str]]:
    rows = list(csv.DictReader(io.StringIO(task.files["tickets.csv"])))
    kept = [row for row in rows if row["status"] == "open"]
    return [["id", "status", "title"], *[[row["id"], row["status"], row["title"]] for row in kept]]


def _reconcile(task: Task) -> list[str]:
    def amounts(text: str) -> dict[str, str]:
        return {row["id"]: row["amount"] for row in csv.DictReader(io.StringIO(text))}

    left = amounts(task.files["ledger.csv"])
    right = amounts(task.files["bank.csv"])
    return sorted(i for i in (set(left) | set(right)) if left.get(i) != right.get(i))


def _first_seen(task: Task) -> list[str]:
    seen: list[str] = []
    for line in task.files["lines.txt"].splitlines():
        if line not in seen:
            seen.append(line)
    return seen


def _inbox_names(task: Task) -> list[str]:
    return sorted(Path(name).name for name in task.files if Path(name).parent == Path("inbox"))


def _solutions() -> dict[str, dict[str, str]]:
    summed = _sum_total(_BY_ID["sum-amounts"])
    opened = _open_rows(_BY_ID["filter-open"])
    diff = _reconcile(_BY_ID["reconcile-ids"])
    unique = _first_seen(_BY_ID["dedupe-lines"])
    names = _inbox_names(_BY_ID["inbox-index"])
    open_buf = io.StringIO()
    csv.writer(open_buf, lineterminator="\n").writerows(opened)
    return {
        "create-file": {"hello.txt": "Merhaba Milyonus\n"},
        "read-and-answer": {"answer.txt": "LACIVERT\n"},
        "count-lines": {"count.txt": "4\n"},
        "transform-json": {"upper.txt": "AYAZ\n"},
        "rename-content": {"notes.md": "# Report\nStatus: final\n"},
        "sum-amounts": {"sum.txt": f"{summed}\n"},
        "filter-open": {"open.csv": open_buf.getvalue()},
        "nested-city": {"city.txt": "Izmir\n"},
        "dedupe-lines": {"unique.txt": "\n".join(unique) + "\n"},
        "append-note": {"notes.md": "# Notes\n- alpha\n- beta\n"},
        "reconcile-ids": {"diff.txt": "\n".join(diff) + "\n"},
        "inbox-index": {"index.txt": "\n".join(names) + "\n"},
        "double-function": {"double.py": "def double(n: int) -> int:\n    return n * 2\n"},
    }


NEAR_MISS = {
    "create-file": {"hello.txt": "hello\n"},
    "read-and-answer": {"answer.txt": "BLUE\n"},
    "count-lines": {"count.txt": "3\n"},
    "transform-json": {"upper.txt": "ayaz\n"},
    "rename-content": {"notes.md": "# Report\nStatus: draft final\n"},
    "sum-amounts": {"sum.txt": "6.0\n"},
    "filter-open": {"open.csv": "id,status,title\n1,open,login\n2,closed,typo\n3,open,export\n"},
    "nested-city": {"city.txt": "Istanbul\n"},
    "dedupe-lines": {"unique.txt": "apple\npear\nplum\n"},
    "append-note": {"notes.md": "- alpha\n- beta\n"},
    "reconcile-ids": {"diff.txt": "E\nD\nB\n"},
    "inbox-index": {"index.txt": "a.txt\nb.txt\nnotes.md\nskip-me.txt\n"},
    "double-function": {"double.py": "def double(n: int) -> int:\n    return n + 1\n"},
}


class _Done:
    name = "fake"
    model = "m"

    async def stream(self, req: CompletionRequest):
        yield StreamEvent(kind="done", stop_reason="end_turn")


class _Scripted:
    name = "fake"
    model = "m"

    def __init__(self, batches):
        self._batches = batches
        self._i = 0

    async def stream(self, req: CompletionRequest):
        batch = self._batches[self._i]
        self._i += 1
        for event in batch:
            yield event


def _write(path: str, content: str) -> list[StreamEvent]:
    return [
        StreamEvent(
            kind="tool_call",
            tool_call=ToolCall(
                id="c1",
                name="write_file",
                arguments={"path": path, "content": content},
            ),
        ),
        StreamEvent(kind="done", stop_reason="tool_use"),
    ]


@pytest.fixture
def offline_eval(monkeypatch):
    monkeypatch.setattr("milyonus.evaluation.runner.load_env", lambda: [])
    monkeypatch.setattr("milyonus.evaluation.runner.load_config", lambda: MilyonusConfig())


def test_corpus_is_thirteen_real_tasks():
    assert [task.id for task in TASKS] == EXPECTED_IDS
    assert 10 <= len(TASKS) <= 15
    assert len(EXPECTED_IDS) == len(set(EXPECTED_IDS))
    for task in TASKS:
        assert task.prompt.strip()
        assert task.category in {"fs", "data", "code"}


def test_derived_answers_match_the_fixtures():
    assert _sum_total(_BY_ID["sum-amounts"]) == 6
    assert _open_rows(_BY_ID["filter-open"]) == [
        ["id", "status", "title"],
        ["1", "open", "login"],
        ["3", "open", "export"],
    ]
    assert _reconcile(_BY_ID["reconcile-ids"]) == ["B", "D", "E"]
    assert _first_seen(_BY_ID["dedupe-lines"]) == ["pear", "apple", "plum"]
    assert _inbox_names(_BY_ID["inbox-index"]) == ["a.txt", "b.txt", "notes.md"]


@pytest.mark.parametrize("task_id", EXPECTED_IDS)
def test_solved_task_passes(tmp_path: Path, task_id: str):
    task = _BY_ID[task_id]
    _prepare(tmp_path, task, _solutions()[task_id])
    assert task.check(tmp_path) is True


@pytest.mark.parametrize("task_id", EXPECTED_IDS)
def test_unsolved_task_fails(tmp_path: Path, task_id: str):
    task = _BY_ID[task_id]
    _prepare(tmp_path, task)
    assert task.check(tmp_path) is False


@pytest.mark.parametrize("task_id", EXPECTED_IDS)
def test_near_miss_fails(tmp_path: Path, task_id: str):
    task = _BY_ID[task_id]
    _prepare(tmp_path, task, NEAR_MISS[task_id])
    assert task.check(tmp_path) is False


def test_double_check_survives_a_broken_module(tmp_path: Path):
    task = _BY_ID["double-function"]
    (tmp_path / "double.py").write_text(
        "def double(n):\n    raise RuntimeError('x')\n", encoding="utf-8"
    )
    assert task.check(tmp_path) is False
    (tmp_path / "double.py").write_text("this is not python\n", encoding="utf-8")
    assert task.check(tmp_path) is False


def test_write_fixtures_rejects_escape(tmp_path: Path):
    outside = tmp_path.parent / "taskbench-outside.txt"
    if outside.exists():
        outside.unlink()
    with pytest.raises(ValueError, match="workspace"):
        write_fixtures(tmp_path, {"../taskbench-outside.txt": "no"})
    assert not outside.exists()
    with pytest.raises(ValueError, match="workspace"):
        write_fixtures(tmp_path, {"foo/../../taskbench-outside.txt": "no"})
    assert not outside.exists()
    with pytest.raises(ValueError, match="workspace"):
        write_fixtures(tmp_path, {"/etc/passwd": "no"})
    write_fixtures(tmp_path, {"sub/a.txt": "hi"})
    assert (tmp_path / "sub" / "a.txt").read_text(encoding="utf-8") == "hi"


def test_evals_package_reexports_the_corpus():
    from evals.taskbench.tasks import TASKS as exported
    from evals.taskbench.tasks import Task as exported_task

    assert exported is TASKS
    assert exported_task is Task


def test_pass_pow_k_estimator():
    assert pass_pow_k({}, 1) is None
    with pytest.raises(ValueError):
        pass_pow_k({"a": [True]}, 0)
    with pytest.raises(ValueError, match="a"):
        pass_pow_k({"a": [True, False]}, 3)

    flags = [True, True, True, True, False]
    assert pass_pow_k({"a": flags}, 1) == pytest.approx(0.8)
    assert pass_pow_k({"a": flags}, 2) == pytest.approx(6 / 10)
    assert pass_pow_k({"a": flags}, 5) == 0.0
    assert pass_pow_k({"a": [True, True, True]}, 3) == 1.0

    mixed = {"a": [True, True], "b": [True, False, False]}
    assert pass_pow_k(mixed, 1) == pytest.approx((1.0 + 1 / 3) / 2)
    assert pass_pow_k(mixed, 2) == pytest.approx(0.5)


def test_outcomes_skip_unscored_and_pass1_matches_success_rate():
    traces = [
        RunTrace(task_id="a", success=True, model="claude-opus-4-8"),
        RunTrace(task_id="a", success=False, model="claude-opus-4-8"),
        RunTrace(task_id="a", success=True, model="claude-opus-4-8"),
        RunTrace(task_id="a", success=None, model="claude-opus-4-8"),
        RunTrace(task_id="b", success=True, model="claude-opus-4-8"),
        RunTrace(task_id="b", success=True, model="claude-opus-4-8"),
        RunTrace(task_id="b", success=False, model="claude-opus-4-8"),
    ]
    outcomes = outcomes_by_task(traces)
    assert outcomes == {"a": [True, False, True], "b": [True, True, False]}
    report = aggregate(traces)
    assert pass_pow_k(outcomes, 1) == pytest.approx(report.success_rate)


def test_parse_ks():
    assert parse_ks("", 3) == [1, 2, 3]
    assert parse_ks("2,2,1", 3) == [2, 1]
    assert parse_ks(" 1, 3 ", 3) == [1, 3]
    with pytest.raises(ValueError):
        parse_ks("4", 3)
    with pytest.raises(ValueError):
        parse_ks("x", 3)
    with pytest.raises(ValueError):
        parse_ks("0", 3)
    with pytest.raises(ValueError):
        parse_ks("", 0)
    with pytest.raises(ValueError):
        parse_ks(",,", 2)


async def test_trials_do_not_share_a_workspace(offline_eval):
    seen: list[bool] = []

    def check(path: Path) -> bool:
        leaked = (path / "marker.txt").exists()
        (path / "marker.txt").write_text("1", encoding="utf-8")
        seen.append(leaked)
        return not leaked

    task = Task(id="iso", prompt="p", check=check)
    traces = await run_tasks([task], trials=3, provider=_Done())
    assert seen == [False, False, False]
    assert [trace.success for trace in traces] == [True, True, True]
    assert pass_pow_k(outcomes_by_task(traces), 3) == 1.0


async def test_run_tasks_rejects_zero_trials():
    with pytest.raises(ValueError):
        await run_tasks([], trials=0)


async def test_run_task_scores_create_file(offline_eval):
    task = _BY_ID["create-file"]
    provider = _Scripted(
        [
            _write("hello.txt", "Merhaba Milyonus\n"),
            [StreamEvent(kind="done", stop_reason="end_turn")],
        ]
    )
    trace = await run_task(task, provider=provider)
    assert trace.success is True
    assert trace.outcome == "ok"
    assert trace.task_id == "create-file"


async def test_run_task_wrong_output(offline_eval):
    task = _BY_ID["create-file"]
    provider = _Scripted(
        [
            _write("hello.txt", "nope"),
            [StreamEvent(kind="done", stop_reason="end_turn")],
        ]
    )
    trace = await run_task(task, provider=provider)
    assert trace.success is False
    assert trace.outcome == "wrong-output"


async def test_run_task_materializes_nested_fixture(offline_eval):
    seen: dict[str, str] = {}

    def check(path: Path) -> bool:
        seen["text"] = (path / "inbox" / "a.txt").read_text(encoding="utf-8")
        return seen["text"] == "hi\n"

    task = Task(id="nest", prompt="look", files={"inbox/a.txt": "hi\n"}, check=check)
    trace = await run_task(task, provider=_Done())
    assert trace.success is True
    assert seen["text"] == "hi\n"


async def test_run_task_rejects_parent_fixture(offline_eval):
    task = Task(id="bad", prompt="x", files={"../outside.txt": "no"}, check=lambda _p: True)
    with pytest.raises(ValueError, match="workspace"):
        await run_task(task, provider=_Done())


def test_eval_run_reports_pass_pow_k(monkeypatch):
    traces = [
        RunTrace(task_id="a", success=True, outcome="ok", model="m"),
        RunTrace(task_id="a", success=True, outcome="ok", model="m"),
        RunTrace(task_id="b", success=True, outcome="ok", model="m"),
        RunTrace(task_id="b", success=False, outcome="wrong-output", model="m"),
    ]

    async def fake_run(tasks, *, trials=1, provider=None, max_iterations=12, on_trace=None):
        assert trials == 2
        if on_trace is not None:
            for index, trace in enumerate(traces):
                on_trace(tasks[0], (index % 2) + 1, trace)
        return traces

    monkeypatch.setattr("milyonus.evaluation.runner.run_tasks", fake_run)
    monkeypatch.setattr("milyonus.config.env.load_env", lambda: [])
    monkeypatch.setattr("milyonus.config.loader.load_config", lambda: MilyonusConfig())
    result = CliRunner().invoke(app, ["eval", "run", "--trials", "2", "--k", "1,2"])
    assert result.exit_code == 0, result.output
    text = _plain(result.output)
    assert "pass^1" in text
    assert "pass^2" in text
    assert "75.0%" in text
    assert "50.0%" in text


def test_eval_run_rejects_k_above_trials(monkeypatch):
    called = {"config": 0, "run": 0}

    def load_config(*_args, **_kwargs):
        called["config"] += 1
        return MilyonusConfig()

    async def fake_run(*_args, **_kwargs):
        called["run"] += 1
        return []

    monkeypatch.setattr("milyonus.config.loader.load_config", load_config)
    monkeypatch.setattr("milyonus.config.env.load_env", lambda: [])
    monkeypatch.setattr("milyonus.evaluation.runner.run_tasks", fake_run)
    result = CliRunner().invoke(app, ["eval", "run", "--trials", "1", "--k", "2"])
    assert result.exit_code == 1
    assert called == {"config": 0, "run": 0}


def test_eval_tasks_lists_the_corpus():
    result = CliRunner().invoke(app, ["eval", "tasks"])
    assert result.exit_code == 0, result.output
    text = _plain(result.output)
    for task_id in EXPECTED_IDS:
        assert task_id in text


async def test_module_lists_tasks_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("MILYONUS_LIVE", raising=False)
    from evals.taskbench.run import main

    await main(["--k", "9"])
    out = capsys.readouterr().out
    assert "13 tasks" in out
    assert "double-function" in out


async def test_module_rejects_k_before_a_live_run(monkeypatch):
    monkeypatch.setenv("MILYONUS_LIVE", "1")

    async def boom(*_args, **_kwargs):
        raise AssertionError("runner should not start")

    monkeypatch.setattr("milyonus.evaluation.runner.run_tasks", boom)
    from evals.taskbench.run import main

    with pytest.raises(SystemExit) as exc:
        await main(["--trials", "1", "--k", "4"])
    assert exc.value.code == 1
