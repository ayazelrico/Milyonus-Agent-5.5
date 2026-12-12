"""Shell tool: run a command in the working root.

Classified "danger": a shell command can do irreversible or outward-reaching
things, so the loop routes it through approval. Output is captured with a
timeout and truncated so a runaway command cannot flood the context.

``sandbox_backend="local"`` (the default) runs on the host. ``"docker"`` runs
in a one-shot container and fails closed when Docker or the sandbox image is
missing. Any other value is refused and does not run on the host.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from milyonus.security.redact import redact, safe_env
from milyonus.security.sandbox import SandboxRefused
from milyonus.security.sandbox.docker import run_in_docker
from milyonus.tools.registry import Tool

_MAX_OUTPUT = 100_000
_TIMEOUT = 120.0

_LOCAL_DESCRIPTION = "Run a shell command in the working root."
_DOCKER_DESCRIPTION = (
    "Run a shell command in a one-shot python:3.12-slim container "
    "(the image must already be local). The workspace is mounted read-write; "
    "the root is read-only, there is no network, capabilities are dropped, "
    "and new privileges are denied. If Docker or the image is missing, the "
    "command is not run."
)
_REFUSED_DESCRIPTION = "Shell is unavailable for this sandbox backend. The command is not run."


def make_shell_tool(root: Path, *, sandbox_backend: str = "local") -> Tool:
    root = root.resolve()

    async def _run_local(command: str) -> str:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=safe_env(dict(os.environ)),  # strip secrets from the child env
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=_TIMEOUT)
        except TimeoutError:
            proc.kill()
            return f"(timeout: killed after {_TIMEOUT:.0f}s)"
        text = redact(out.decode("utf-8", "replace")[:_MAX_OUTPUT])
        return f"[exit code {proc.returncode}]\n{text}"

    async def run_shell(args: dict[str, Any]) -> str:
        command = args["command"]
        if sandbox_backend == "local":
            return await _run_local(command)
        if sandbox_backend != "docker":
            raise SandboxRefused(
                f"sandbox backend {sandbox_backend!r} is not implemented; command not run"
            )
        return await run_in_docker(root, command, timeout=_TIMEOUT)

    if sandbox_backend == "docker":
        description = _DOCKER_DESCRIPTION
    elif sandbox_backend == "local":
        description = _LOCAL_DESCRIPTION
    else:
        description = _REFUSED_DESCRIPTION

    return Tool(
        name="run_shell",
        description=description,
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string", "description": "Command to run"}},
            "required": ["command"],
        },
        handler=run_shell,
        risk="danger",
    )
