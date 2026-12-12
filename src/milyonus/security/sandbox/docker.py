"""One-shot Docker sandbox for ``run_shell``.

Used when ``security.sandbox_backend`` is ``docker``. The command runs in a
throwaway container. If the docker CLI is missing, the daemon does not
answer, or the sandbox image is not already local, this raises
``DockerUnavailable`` and the caller must not run the command on the host.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from pathlib import Path

from milyonus.security.redact import redact, safe_env
from milyonus.security.sandbox import SandboxRefused

# Must already be present. ``--pull never`` refuses to fetch it.
SANDBOX_IMAGE = "python:3.12-slim"
_CONTAINER_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_PROBE_TIMEOUT = 10.0
_MAX_OUTPUT = 100_000
_ENV_PASSTHROUGH = ("LANG", "LC_ALL", "TERM", "USER")


class DockerUnavailable(SandboxRefused):
    """Docker cannot run the command. It was not executed on the host."""


def _detail(raw: bytes) -> str:
    text = redact(raw.decode("utf-8", "replace")).strip().replace("\n", " ")
    if len(text) > 300:
        return text[:300] + "..."
    return text


def _cli_env() -> dict[str, str]:
    """Env for the docker CLI process. Secrets and ``DOCKER_HOST`` stay out.

    The CLI then talks only to the default local socket. Container env is a
    separate, explicit ``-e`` list.
    """
    return safe_env(dict(os.environ))


def _container_env_flags(root: Path) -> list[str]:
    flags = [
        "-e",
        f"PATH={_CONTAINER_PATH}",
        "-e",
        f"HOME={root}",
        "-e",
        "TMPDIR=/tmp",
        "-e",
        "SHELL=/bin/sh",
    ]
    env = safe_env(dict(os.environ))
    for key in _ENV_PASSTHROUGH:
        value = env.get(key)
        if value and "\n" not in value and "\x00" not in value:
            flags.extend(["-e", f"{key}={value}"])
    return flags


def _validate_root(root: Path) -> Path:
    root = root.resolve()
    if root == Path(root.anchor):
        raise DockerUnavailable("refusing to mount the filesystem root; command not run")
    # ``-v src:dst:mode`` cannot represent a colon in the path.
    if ":" in str(root):
        raise DockerUnavailable("workspace path contains ':'; command not run")
    if not root.is_dir():
        raise DockerUnavailable("workspace is not a directory; command not run")
    return root


def _posix_ids() -> tuple[int, int]:
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:
        raise DockerUnavailable("docker sandbox needs a POSIX user id; command not run")
    return int(getuid()), int(getgid())


def docker_run_argv(root: Path, command: str, *, name: str, uid: int, gid: int) -> list[str]:
    """Argv for ``docker run``. ``command`` is one argument to ``sh -c``, not a host shell."""
    argv = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--pull",
        "never",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--pids-limit",
        "256",
        "--read-only",
        "--tmpfs",
        "/tmp:size=64m,noexec,nosuid",
        "--user",
        f"{uid}:{gid}",
        "--label",
        "milyonus.sandbox=run_shell",
        "-v",
        f"{root}:{root}:rw",
        "-w",
        str(root),
    ]
    argv.extend(_container_env_flags(root))
    # Options stay before the image. The command is one argv to ``sh -c``.
    argv.extend(["--entrypoint", "sh", SANDBOX_IMAGE, "-c", command])
    return argv


async def _spawn(argv: list[str], *, stdout: int | None, stderr: int | None):
    try:
        return await asyncio.create_subprocess_exec(
            *argv,
            stdout=stdout,
            stderr=stderr,
            env=_cli_env(),
        )
    except FileNotFoundError as exc:
        raise DockerUnavailable("docker is not installed; command not run") from exc


async def _reap(proc, *, timeout: float) -> tuple[bytes, bytes]:
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.communicate(), timeout=2)
        raise
    return out or b"", err or b""


async def _probe() -> None:
    try:
        proc = await _spawn(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await _reap(proc, timeout=_PROBE_TIMEOUT)
    except TimeoutError as exc:
        raise DockerUnavailable("docker did not answer; command not run") from exc
    if proc.returncode != 0:
        detail = _detail(err)
        message = "docker daemon is not available; command not run"
        if detail:
            message = f"{message}: {detail}"
        raise DockerUnavailable(message)

    try:
        proc = await _spawn(
            ["docker", "image", "inspect", SANDBOX_IMAGE],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await _reap(proc, timeout=_PROBE_TIMEOUT)
    except TimeoutError as exc:
        raise DockerUnavailable("docker did not answer; command not run") from exc
    if proc.returncode != 0:
        detail = _detail(err)
        message = f"sandbox image {SANDBOX_IMAGE} is not present locally; command not run"
        if detail:
            message = f"{message}: {detail}"
        raise DockerUnavailable(message)


async def _force_remove(name: str) -> None:
    try:
        proc = await _spawn(
            ["docker", "rm", "-f", name],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except DockerUnavailable:
        return
    try:
        await asyncio.wait_for(proc.communicate(), timeout=10)
    except TimeoutError:
        proc.kill()


async def run_in_docker(root: Path, command: str, *, timeout: float) -> str:
    """Run ``command`` in a one-shot container.

    Returns the same ``[exit code N]`` text as the host runner, or the same
    timeout line. Raises ``DockerUnavailable`` when the command cannot be
    started in Docker. A timeout kills that container. Neither path runs the
    command on the host.
    """
    root = _validate_root(root)
    uid, gid = _posix_ids()
    await _probe()
    name = f"milyonus-sbx-{uuid.uuid4().hex[:12]}"
    argv = docker_run_argv(root, command, name=name, uid=uid, gid=gid)
    proc = await _spawn(
        argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await _reap(proc, timeout=timeout)
    except TimeoutError:
        await _force_remove(name)
        return f"(timeout: killed after {timeout:.0f}s)"
    text = redact(out.decode("utf-8", "replace")[:_MAX_OUTPUT])
    code = proc.returncode
    # 125 is Docker's own failure (daemon, image, bad flag), not the command.
    if code is None or code == 125:
        detail = _detail(out)
        message = "docker could not start the sandbox; command not run"
        if detail:
            message = f"{message}: {detail}"
        raise DockerUnavailable(message)
    return f"[exit code {code}]\n{text}"
