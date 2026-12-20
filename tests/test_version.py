"""Version is single-sourced and matches the packaging metadata."""

from importlib.metadata import version
from pathlib import Path

from milyonus import __version__

_ROOT = Path(__file__).resolve().parents[1]


def test_version_string():
    assert __version__ == "5.6.0"


def test_version_matches_metadata():
    assert version("milyonus-agent") == __version__


def test_pyproject_version_matches_module():
    text = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{__version__}"' in text
