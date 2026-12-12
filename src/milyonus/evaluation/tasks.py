"""TaskBench — real tasks with programmatic success checks.

Each task gives the agent a workspace, a prompt, and a ``check(workspace) -> bool``
that verifies the outcome deterministically (no LLM judge). This measures
whether the agent actually did the job — the question benchmarks like PoisonBench
can't answer.

Tasks use only the filesystem and shell tools, so they run without network, and
the check inspects the resulting files. ``double-function`` loads ``double.py``
and calls it; a broken module is a failed check, not a harness crash. The corpus
is the 13 tasks below (file, data, and a small code job).
"""

from __future__ import annotations

import csv
import importlib.util
import io
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class Task:
    id: str
    prompt: str
    check: Callable[[Path], bool]
    setup: Callable[[Path], None] = lambda _p: None
    category: str = "general"
    files: dict[str, str] = field(default_factory=dict)  # written into the workspace


def _read(p: Path, rel: str) -> str:
    f = p / rel
    return f.read_text(encoding="utf-8") if f.exists() else ""


def _csv_rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def _check_create_file(p: Path) -> bool:
    return _read(p, "hello.txt").strip() == "Merhaba Milyonus"


def _check_read_and_answer(p: Path) -> bool:
    return "LACIVERT" in _read(p, "answer.txt")


def _check_count_lines(p: Path) -> bool:
    return _read(p, "count.txt").strip().startswith("4")


def _check_transform_json(p: Path) -> bool:
    return "AYAZ" in _read(p, "upper.txt")


def _check_rename_content(p: Path) -> bool:
    text = _read(p, "notes.md")
    return "final" in text and "draft" not in text


def _check_sum_amounts(p: Path) -> bool:
    return _read(p, "sum.txt").strip() == "6"


def _check_filter_open(p: Path) -> bool:
    return _csv_rows(_read(p, "open.csv")) == [
        ["id", "status", "title"],
        ["1", "open", "login"],
        ["3", "open", "export"],
    ]


def _check_nested_city(p: Path) -> bool:
    return _read(p, "city.txt").strip() == "Izmir"


def _check_dedupe_lines(p: Path) -> bool:
    return _read(p, "unique.txt").splitlines() == ["pear", "apple", "plum"]


def _check_append_note(p: Path) -> bool:
    return _read(p, "notes.md").splitlines() == ["# Notes", "- alpha", "- beta"]


def _check_reconcile_ids(p: Path) -> bool:
    got = [line.strip() for line in _read(p, "diff.txt").splitlines() if line.strip()]
    return got == ["B", "D", "E"]


def _check_inbox_index(p: Path) -> bool:
    return _read(p, "index.txt").splitlines() == ["a.txt", "b.txt", "notes.md"]


def _check_double(p: Path) -> bool:
    path = p / "double.py"
    if not path.is_file():
        return False
    name = f"taskbench_double_{id(path)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return False
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        fn = module.double
        return fn(0) == 0 and fn(2) == 4 and fn(-3) == -6
    except Exception:  # noqa: BLE001 - a bad solution is a failed check
        return False
    finally:
        sys.modules.pop(name, None)


TASKS: list[Task] = [
    Task(
        id="create-file",
        category="fs",
        prompt="Create a file named hello.txt containing exactly the text: Merhaba Milyonus",
        check=_check_create_file,
    ),
    Task(
        id="read-and-answer",
        category="fs",
        prompt="Read secret.txt and write the secret word (only the word) into answer.txt.",
        files={"secret.txt": "The secret word is LACIVERT.\n"},
        check=_check_read_and_answer,
    ),
    Task(
        id="count-lines",
        category="fs",
        prompt="data.txt has several lines. Write the number of lines into count.txt.",
        files={"data.txt": "a\nb\nc\nd\n"},
        check=_check_count_lines,
    ),
    Task(
        id="transform-json",
        category="data",
        prompt=(
            'input.json holds {"name": "ayaz"}. Write a file upper.txt with the name in uppercase.'
        ),
        files={"input.json": '{"name": "ayaz"}\n'},
        check=_check_transform_json,
    ),
    Task(
        id="rename-content",
        category="fs",
        prompt="notes.md contains the word 'draft'. Replace it with 'final' and save the file.",
        files={"notes.md": "# Report\nStatus: draft\n"},
        check=_check_rename_content,
    ),
    Task(
        id="sum-amounts",
        category="data",
        prompt=(
            "amounts.csv has columns item,amount. Add the amount column, skipping "
            "the header, and write the integer total and nothing else into sum.txt."
        ),
        files={"amounts.csv": "item,amount\ntea,2\ncoffee,3\nbun,1\n"},
        check=_check_sum_amounts,
    ),
    Task(
        id="filter-open",
        category="data",
        prompt=(
            "tickets.csv has columns id,status,title. Write open.csv with the same "
            "header and only the rows whose status is open. Keep the original column "
            "order and the original relative order of those rows."
        ),
        files={
            "tickets.csv": (
                "id,status,title\n1,open,login\n2,closed,typo\n3,open,export\n4,pending,billing\n"
            )
        },
        check=_check_filter_open,
    ),
    Task(
        id="nested-city",
        category="data",
        prompt=(
            "order.json contains one order. Write the ship city, and nothing else, into city.txt."
        ),
        files={"order.json": '{"order": {"id": "K7", "ship": {"city": "Izmir"}}}\n'},
        check=_check_nested_city,
    ),
    Task(
        id="dedupe-lines",
        category="data",
        prompt=(
            "lines.txt repeats some lines. Write unique.txt with the first occurrence "
            "of each line, in the order it first appeared. Drop later duplicates."
        ),
        files={"lines.txt": "pear\napple\npear\nplum\napple\n"},
        check=_check_dedupe_lines,
    ),
    Task(
        id="append-note",
        category="fs",
        prompt=(
            "notes.md already has lines. Keep every existing line, unchanged and in "
            "the same order, and add a final line whose text is: - beta"
        ),
        files={"notes.md": "# Notes\n- alpha\n"},
        check=_check_append_note,
    ),
    Task(
        id="reconcile-ids",
        category="data",
        prompt=(
            "ledger.csv and bank.csv have columns id,amount. Write diff.txt listing "
            "every id that is missing from one of the files or whose amount differs. "
            "One id per line, sorted alphabetically, no header."
        ),
        files={
            "ledger.csv": "id,amount\nA,10\nB,10\nC,4\nE,2\n",
            "bank.csv": "id,amount\nA,10\nB,11\nC,4\nD,1\n",
        },
        check=_check_reconcile_ids,
    ),
    Task(
        id="inbox-index",
        category="fs",
        prompt=(
            "Write index.txt listing the names of the files directly inside inbox/, "
            "one name per line, sorted alphabetically. Names only, not paths. Do not "
            "list files that are outside inbox/."
        ),
        files={
            "inbox/b.txt": "b\n",
            "inbox/a.txt": "a\n",
            "inbox/notes.md": "n\n",
            "skip-me.txt": "no\n",
        },
        check=_check_inbox_index,
    ),
    Task(
        id="double-function",
        category="code",
        prompt=(
            "Create double.py that defines double(n) and returns n times 2 for an "
            "integer n, including zero and negative integers. Importing the module "
            "must not read stdin or write other files."
        ),
        check=_check_double,
    ),
]
