"""Per-command sandbox for shell execution.

``local`` runs on the host. ``docker`` is implemented in ``docker.py``.
``ssh``, ``modal``, and ``daytona`` are refused by ``run_shell`` and do not
run on the host.
"""

from __future__ import annotations


class SandboxRefused(RuntimeError):
    """A shell command was refused and was not executed."""
