"""Docker sandbox for run_shell. Docker is mocked; no daemon is required.

The fail-closed tests install a host-shell spy that raises if the command is
executed outside Docker. Removing that refusal makes those tests fail.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import pytest

from milyonus.acp.server import ACPServer
from milyonus.config.schema import MilyonusConfig, SecurityConfig
from milyonus.cron.store import CronStore, CronTask
from milyonus.evaluation.tasks import Task
from milyonus.gateway.adapter import InboundMessage
from milyonus.gateway.server import GatewayServer
from milyonus.memory.store import MemoryStore
from milyonus.proactive.runner import run_scheduled_task
from milyonus.proactive.scheduler import Scheduler
from milyonus.providers.base import CompletionRequest, StreamEvent
from milyonus.security.sandbox import SandboxRefused
from milyonus.security.sandbox.docker import (
    SANDBOX_IMAGE,
    DockerUnavailable,
    docker_run_argv,
    run_in_docker,
)
from milyonus.tools.registry import ToolRegistry
from milyonus.tools.terminal.tools import _TIMEOUT, make_shell_tool

_SECRET = "sk-ant-abcdefghijklmnop"


class _Proc:
    def __init__(self, *, returncode=0, stdout=b"", stderr=b"", hang=False):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.hang = hang
        self.killed = False

    async def communicate(self):
        if self.hang and not self.killed:
            await asyncio.Event().wait()
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True


class _Docker:
    def __init__(
        self,
        *,
        missing=False,
        info_code=0,
        info_err=b"",
        hang_info=False,
        inspect_code=0,
        inspect_err=b"",
        run_code=0,
        run_out=b"",
        hang_run=False,
    ):
        self.missing = missing
        self.info_code = info_code
        self.info_err = info_err
        self.hang_info = hang_info
        self.inspect_code = inspect_code
        self.inspect_err = inspect_err
        self.run_code = run_code
        self.run_out = run_out
        self.hang_run = hang_run
        self.calls: list[tuple[str, ...]] = []
        self.envs: list[dict[str, str] | None] = []

    async def __call__(self, *argv, **kwargs):
        if self.missing:
            raise FileNotFoundError("docker")
        self.calls.append(tuple(argv))
        self.envs.append(kwargs.get("env"))
        if argv[:2] == ("docker", "info"):
            return _Proc(returncode=self.info_code, stderr=self.info_err, hang=self.hang_info)
        if argv[:3] == ("docker", "image", "inspect"):
            return _Proc(returncode=self.inspect_code, stderr=self.inspect_err)
        if argv[:2] == ("docker", "run"):
            return _Proc(returncode=self.run_code, stdout=self.run_out, hang=self.hang_run)
        if argv[:3] == ("docker", "rm", "-f"):
            return _Proc(returncode=0)
        raise AssertionError(argv)


def _patch_docker(monkeypatch, fake: _Docker) -> None:
    monkeypatch.setattr("milyonus.security.sandbox.docker.asyncio.create_subprocess_exec", fake)


def _patch_host_shell(monkeypatch) -> list:
    calls: list = []

    async def shell(*args, **kwargs):
        calls.append(args)
        raise AssertionError("host shell must not run")

    monkeypatch.setattr("milyonus.tools.terminal.tools.asyncio.create_subprocess_shell", shell)
    return calls


def _run_argv(fake: _Docker) -> tuple[str, ...]:
    runs = [c for c in fake.calls if c[:2] == ("docker", "run")]
    assert len(runs) == 1
    return runs[0]


async def test_local_backend_runs_on_the_host_and_not_in_docker(monkeypatch, tmp_path):
    docker_calls: list = []

    async def docker_exec(*args, **kwargs):
        docker_calls.append(args)
        raise AssertionError("docker must not run for the local backend")

    async def shell(*args, **kwargs):
        assert kwargs["cwd"] == str(tmp_path.resolve())
        assert "OPENAI_API_KEY" not in kwargs["env"]
        return _Proc(returncode=0, stdout=b"hello\n")

    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setattr(
        "milyonus.security.sandbox.docker.asyncio.create_subprocess_exec", docker_exec
    )
    monkeypatch.setattr("milyonus.tools.terminal.tools.asyncio.create_subprocess_shell", shell)
    tool = make_shell_tool(tmp_path)
    assert tool.risk == "danger"
    assert tool.description == "Run a shell command in the working root."
    assert await tool.handler({"command": "echo hello"}) == "[exit code 0]\nhello\n"
    assert docker_calls == []


async def test_docker_run_argv_is_hardened_and_does_not_use_the_host(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", _SECRET)
    monkeypatch.setenv("DOCKER_HOST", "tcp://evil:2375")
    monkeypatch.setenv("HOME", "/home/operator")
    monkeypatch.setenv("PATH", "/opt/host-only/bin")
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("LC_ALL", "en\nEVIL=1")
    fake = _Docker(run_out=b"hello\n")
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)

    root = tmp_path.resolve()
    result = await run_in_docker(root, "echo hi", timeout=5)

    assert result == "[exit code 0]\nhello\n"
    assert shell_calls == []
    assert SANDBOX_IMAGE == "python:3.12-slim"
    kinds = []
    for call in fake.calls:
        if call[:2] == ("docker", "info"):
            kinds.append("info")
        elif call[:3] == ("docker", "image", "inspect"):
            kinds.append("inspect")
            assert call[3] == "python:3.12-slim"
        elif call[:2] == ("docker", "run"):
            kinds.append("run")
    assert kinds == ["info", "inspect", "run"]

    argv = list(_run_argv(fake))
    name = argv[argv.index("--name") + 1]
    uid, gid = os.getuid(), os.getgid()
    assert argv == docker_run_argv(root, "echo hi", name=name, uid=uid, gid=gid)
    assert re.fullmatch(r"milyonus-sbx-[0-9a-f]{12}", name)
    image_at = argv.index(SANDBOX_IMAGE)
    assert argv[image_at - 2 : image_at] == ["--entrypoint", "sh"]
    assert argv[image_at + 1 :] == ["-c", "echo hi"]
    assert "--rm" in argv
    assert argv[argv.index("--pull") + 1] == "never"
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges:true"
    assert argv[argv.index("--pids-limit") + 1] == "256"
    assert "--read-only" in argv
    assert argv[argv.index("--tmpfs") + 1] == "/tmp:size=64m,noexec,nosuid"
    assert argv[argv.index("--user") + 1] == f"{uid}:{gid}"
    assert argv[argv.index("-v") + 1] == f"{root}:{root}:rw"
    assert argv[argv.index("-w") + 1] == str(root)
    assert f"PATH={_container_path()}" in argv
    assert f"HOME={root}" in argv
    assert "/opt/host-only/bin" not in argv
    assert "/home/operator" not in " ".join(argv)
    assert "OPENAI_API_KEY" not in " ".join(argv)
    assert _SECRET not in " ".join(argv)
    assert "DOCKER_HOST" not in " ".join(argv)
    assert "tcp://evil:2375" not in " ".join(argv)
    assert "LANG=C.UTF-8" in argv
    assert "EVIL" not in " ".join(argv)
    for env in fake.envs:
        assert env is not None
        assert "OPENAI_API_KEY" not in env
        assert "DOCKER_HOST" not in env
        assert "PATH" in env


def _container_path() -> str:
    from milyonus.security.sandbox.docker import _CONTAINER_PATH

    return _CONTAINER_PATH


async def test_command_cannot_inject_docker_flags(monkeypatch, tmp_path):
    fake = _Docker(run_out=b"")
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    await run_in_docker(tmp_path, "--privileged -v /:/host", timeout=5)
    argv = list(_run_argv(fake))
    image_at = argv.index(SANDBOX_IMAGE)
    assert "--privileged" not in argv[:image_at]
    assert argv[-2:] == ["-c", "--privileged -v /:/host"]
    assert shell_calls == []
    mounts = [argv[i + 1] for i, token in enumerate(argv) if token == "-v"]
    assert mounts == [f"{tmp_path.resolve()}:{tmp_path.resolve()}:rw"]


@pytest.mark.parametrize("code", [0, 7, 127])
async def test_container_exit_code_is_returned(monkeypatch, tmp_path, code):
    fake = _Docker(run_code=code, run_out=b"out\n")
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    result = await run_in_docker(tmp_path, "true", timeout=5)
    assert result == f"[exit code {code}]\nout\n"
    assert shell_calls == []


async def test_docker_output_is_redacted_and_capped(monkeypatch, tmp_path):
    fake = _Docker(run_out=f"token {_SECRET}\n".encode() + b"x" * 200_000)
    _patch_docker(monkeypatch, fake)
    result = await run_in_docker(tmp_path, "echo", timeout=5)
    assert _SECRET not in result
    assert "[REDACTED]" in result
    assert len(result) < 100_050


async def test_missing_docker_binary_does_not_run_on_the_host(monkeypatch, tmp_path):
    fake = _Docker(missing=True)
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    tool = make_shell_tool(tmp_path, sandbox_backend="docker")
    reg = ToolRegistry()
    reg.register(tool)
    content, is_error = await reg.run("run_shell", {"command": "echo hi"})
    assert is_error is True
    assert "not installed" in content
    assert "command not run" in content
    assert shell_calls == []


async def test_docker_daemon_down_does_not_run_on_the_host(monkeypatch, tmp_path):
    fake = _Docker(info_code=1, info_err=f"Cannot connect {_SECRET}".encode())
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    with pytest.raises(DockerUnavailable, match="daemon is not available") as raised:
        await run_in_docker(tmp_path, "echo hi", timeout=5)
    assert _SECRET not in str(raised.value)
    assert "[REDACTED]" in str(raised.value)
    assert not any(c[:2] == ("docker", "run") for c in fake.calls)
    assert not any(c[:3] == ("docker", "image", "inspect") for c in fake.calls)
    assert shell_calls == []


async def test_docker_info_timeout_does_not_run_on_the_host(monkeypatch, tmp_path):
    monkeypatch.setattr("milyonus.security.sandbox.docker._PROBE_TIMEOUT", 0.05)
    fake = _Docker(hang_info=True)
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    with pytest.raises(DockerUnavailable, match="did not answer"):
        await run_in_docker(tmp_path, "echo hi", timeout=5)
    assert fake.calls[0][:2] == ("docker", "info")
    assert not any(c[:2] == ("docker", "run") for c in fake.calls)
    assert shell_calls == []


async def test_missing_image_does_not_run_on_the_host(monkeypatch, tmp_path):
    fake = _Docker(inspect_code=1, inspect_err=b"No such image")
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    with pytest.raises(DockerUnavailable, match="not present locally"):
        await run_in_docker(tmp_path, "echo hi", timeout=5)
    assert ("docker", "image", "inspect", "python:3.12-slim") in fake.calls
    assert not any(c[:2] == ("docker", "run") for c in fake.calls)
    assert shell_calls == []


async def test_docker_run_125_does_not_fall_back_to_the_host(monkeypatch, tmp_path):
    fake = _Docker(run_code=125, run_out=b"failed to start")
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    with pytest.raises(DockerUnavailable, match="could not start"):
        await run_in_docker(tmp_path, "echo hi", timeout=5)
    assert shell_calls == []


async def test_docker_timeout_kills_the_container_and_not_the_host(monkeypatch, tmp_path):
    fake = _Docker(hang_run=True)
    _patch_docker(monkeypatch, fake)
    shell_calls = _patch_host_shell(monkeypatch)
    result = await run_in_docker(tmp_path, "sleep 100", timeout=0.05)
    assert result.startswith("(timeout: killed after ")
    name = _run_argv(fake)[_run_argv(fake).index("--name") + 1]
    assert ("docker", "rm", "-f", name) in fake.calls
    assert shell_calls == []


async def test_tool_uses_the_host_timeout(monkeypatch, tmp_path):
    seen: dict[str, float] = {}

    async def fake_run(root, command, *, timeout):
        seen["timeout"] = timeout
        return "[exit code 0]\n"

    monkeypatch.setattr("milyonus.tools.terminal.tools.run_in_docker", fake_run)
    shell_calls = _patch_host_shell(monkeypatch)
    tool = make_shell_tool(tmp_path, sandbox_backend="docker")
    assert "python:3.12-slim" in tool.description
    assert "not run" in tool.description
    assert "on the host" not in tool.description
    assert await tool.handler({"command": "echo hi"}) == "[exit code 0]\n"
    assert seen["timeout"] == _TIMEOUT
    assert shell_calls == []


@pytest.mark.parametrize("backend", ["ssh", "modal", "daytona", "Docker", ""])
async def test_unimplemented_backend_is_refused(monkeypatch, tmp_path, backend):
    async def boom(*args, **kwargs):
        raise AssertionError(args)

    monkeypatch.setattr("milyonus.tools.terminal.tools.asyncio.create_subprocess_shell", boom)
    monkeypatch.setattr("milyonus.security.sandbox.docker.asyncio.create_subprocess_exec", boom)
    tool = make_shell_tool(tmp_path, sandbox_backend=backend)
    assert "not run" in tool.description
    reg = ToolRegistry()
    reg.register(tool)
    content, is_error = await reg.run("run_shell", {"command": "echo hi"})
    assert is_error is True
    assert isinstance(content, str)
    assert "not implemented" in content
    assert "command not run" in content
    with pytest.raises(SandboxRefused, match="not implemented"):
        await tool.handler({"command": "echo hi"})


async def test_refused_paths_do_not_call_docker(monkeypatch):
    async def boom(*args, **kwargs):
        raise AssertionError("docker was called")

    monkeypatch.setattr("milyonus.security.sandbox.docker.asyncio.create_subprocess_exec", boom)
    with pytest.raises(DockerUnavailable, match="filesystem root"):
        await run_in_docker(Path("/"), "echo hi", timeout=5)
    with pytest.raises(DockerUnavailable, match="contains ':'"):
        await run_in_docker(Path("/tmp/a:b"), "echo hi", timeout=5)


async def test_missing_workspace_directory_is_refused(monkeypatch, tmp_path):
    async def boom(*args, **kwargs):
        raise AssertionError("docker was called")

    monkeypatch.setattr("milyonus.security.sandbox.docker.asyncio.create_subprocess_exec", boom)
    with pytest.raises(DockerUnavailable, match="not a directory"):
        await run_in_docker(tmp_path / "missing", "echo hi", timeout=5)


async def test_posix_ids_are_required(monkeypatch, tmp_path):
    async def boom(*args, **kwargs):
        raise AssertionError("docker was called")

    monkeypatch.setattr("milyonus.security.sandbox.docker.asyncio.create_subprocess_exec", boom)

    class _NoPosix:
        environ = os.environ

    # os.getuid cannot be deleted on this interpreter; a module without it is
    # the non-POSIX case the sandbox refuses.
    monkeypatch.setattr("milyonus.security.sandbox.docker.os", _NoPosix)
    with pytest.raises(DockerUnavailable, match="POSIX"):
        await run_in_docker(tmp_path, "echo hi", timeout=5)


def test_gateway_passes_sandbox_backend(tmp_path, monkeypatch):
    seen: dict[str, str] = {}
    real = make_shell_tool

    def fake(root, *, sandbox_backend="local"):
        seen["backend"] = sandbox_backend
        return real(root)

    monkeypatch.setattr("milyonus.gateway.server.make_shell_tool", fake)
    cfg = MilyonusConfig(security=SecurityConfig(sandbox_backend="docker"))
    srv = GatewayServer(
        cfg,
        [],
        workspace=tmp_path,
        mem_store=MemoryStore(tmp_path / "state.db"),
    )
    srv._build_loop(object(), InboundMessage("telegram", "u1", "hi"))
    assert seen["backend"] == "docker"
    srv.mem_store.close()


def test_acp_passes_sandbox_backend(tmp_path, monkeypatch):
    seen: dict[str, str] = {}
    real = make_shell_tool

    def fake(root, *, sandbox_backend="local"):
        seen["backend"] = sandbox_backend
        return real(root)

    monkeypatch.setattr("milyonus.acp.server.make_shell_tool", fake)
    cfg = MilyonusConfig(security=SecurityConfig(sandbox_backend="docker"))
    server = ACPServer(cfg, provider=object(), mem_store=MemoryStore(tmp_path / "state.db"))
    created = server._session_new({"cwd": str(tmp_path)})
    server._build_loop(server._sessions[created["sessionId"]])
    assert seen["backend"] == "docker"
    server.mem_store.close()


async def test_eval_passes_sandbox_backend(monkeypatch):
    from milyonus.evaluation.runner import run_task

    seen: dict[str, str] = {}
    real = make_shell_tool

    def fake(root, *, sandbox_backend="local"):
        seen["backend"] = sandbox_backend
        return real(root)

    cfg = MilyonusConfig(security=SecurityConfig(sandbox_backend="docker"))
    monkeypatch.setattr("milyonus.evaluation.runner.make_shell_tool", fake)
    monkeypatch.setattr("milyonus.evaluation.runner.load_env", lambda: None)
    monkeypatch.setattr("milyonus.evaluation.runner.load_config", lambda: cfg)

    class Provider:
        name = "fake"
        model = "m"

        async def stream(self, req: CompletionRequest):
            yield StreamEvent(kind="done", stop_reason="end_turn")

    task = Task(id="t", prompt="hi", check=lambda _p: True)
    await run_task(task, provider=Provider())
    assert seen["backend"] == "docker"


async def test_scheduler_and_runner_pass_sandbox_backend(tmp_path, monkeypatch):
    seen: dict[str, str] = {}
    real = make_shell_tool

    def fake_tool(root, *, sandbox_backend="local"):
        seen["tool"] = sandbox_backend
        return real(root)

    monkeypatch.setattr("milyonus.tools.terminal.tools.make_shell_tool", fake_tool)

    class Provider:
        name = "fake"
        model = "m"

        async def stream(self, req: CompletionRequest):
            yield StreamEvent(kind="text", delta="ok")
            yield StreamEvent(kind="done", stop_reason="end_turn")

    task = CronTask(
        id="t1",
        name="n",
        schedule="1h",
        prompt="hi",
        channel=None,
        user_ref=None,
        enabled=True,
        last_run=None,
        next_run=None,
        created_at=0.0,
        autonomy="safe-only",
    )
    await run_scheduled_task(
        task, provider=Provider(), workspace=tmp_path, sandbox_backend="docker"
    )
    assert seen["tool"] == "docker"

    passed: dict[str, str] = {}

    async def fake_run(
        task, *, provider, workspace, max_output_tokens=4096, sandbox_backend="local"
    ):
        passed["backend"] = sandbox_backend
        return "ok", None, []

    monkeypatch.setattr("milyonus.proactive.scheduler.run_scheduled_task", fake_run)
    store = CronStore(tmp_path / "cron.db")
    store.add("morning", "1h", "Summarize")
    sched = Scheduler(Provider(), workspace=tmp_path, store=store, sandbox_backend="docker")
    import time

    ran = await sched.tick(now=time.time() + 4000)
    assert ran
    assert passed["backend"] == "docker"
    store.close()


def test_proactive_start_passes_sandbox_backend(monkeypatch, tmp_path):
    from milyonus.cli.proactive_cmd import proactive_start

    cfg = MilyonusConfig(security=SecurityConfig(sandbox_backend="docker"))
    captured: dict = {}

    class FakeSched:
        def __init__(self, provider, **kwargs):
            captured["kwargs"] = kwargs

        async def run(self):
            return None

    monkeypatch.setattr("milyonus.config.loader.load_config", lambda: cfg)
    monkeypatch.setattr("milyonus.config.env.load_env", lambda: None)
    monkeypatch.setattr("milyonus.providers.router.build_provider", lambda cfg, **kwargs: object())
    monkeypatch.setattr("milyonus.proactive.scheduler.Scheduler", FakeSched)
    proactive_start(workspace=str(tmp_path), poll=5)
    assert captured["kwargs"]["sandbox_backend"] == "docker"


async def test_tui_passes_sandbox_backend(monkeypatch, tmp_path):
    from milyonus.cli import tui

    cfg = MilyonusConfig(security=SecurityConfig(sandbox_backend="docker"))
    monkeypatch.setenv("MILYONUS_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "load_config", lambda: cfg)
    monkeypatch.setattr(tui, "load_env", lambda: None)
    seen: dict[str, str] = {}

    def fake_registry(root, *groups, sandbox_backend="local"):
        seen["backend"] = sandbox_backend
        raise RuntimeError("stop-after-registry")

    monkeypatch.setattr(tui, "_make_registry", fake_registry)
    with pytest.raises(RuntimeError, match="stop-after-registry"):
        await tui._run_session(tmp_path)
    assert seen["backend"] == "docker"
