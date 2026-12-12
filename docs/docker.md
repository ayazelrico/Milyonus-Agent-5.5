# Docker

Milyonus ships a hardened multi-stage image (`deploy/Dockerfile`): a uv build
stage produces a frozen venv, and a slim non-root runtime stage runs it. Bundled
skills travel inside the package, so the image is self-contained.

## Build

```bash
make docker-build         # or:
docker build -f deploy/Dockerfile -t milyonus/agent:5.5.0 .
```

## Run

State (config, memory, skills, secrets) lives in a `/data` volume owned by the
non-root `milyonus` user (uid 10001).

```bash
# one-off diagnostics
docker run --rm -it \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 \
  -v milyonus-data:/data milyonus/agent:5.5.0 doctor

# an interactive session (add your key to the volume's .env first)
docker run --rm -it -v milyonus-data:/data milyonus/agent:5.5.0 chat
```

Put secrets in the volume's `.env` (never bake them into the image):

```bash
docker run --rm -v milyonus-data:/data milyonus/agent:5.5.0 \
  sh -c 'echo ANTHROPIC_API_KEY=sk-ant-... > /data/.env && chmod 600 /data/.env'
```

## Gateway with compose (production)

`deploy/compose.yaml` runs the gateway with the full hardening set: read-only
root filesystem, `cap_drop: ALL`, `no-new-privileges`, `pids_limit`, and a
size-limited noexec `/tmp`.

```bash
cp deploy/compose.yaml .
echo 'ANTHROPIC_API_KEY=sk-ant-...' > milyonus.env
echo 'TELEGRAM_BOT_TOKEN=...'      >> milyonus.env
docker compose up -d
docker compose logs -f
```

The image declares a `HEALTHCHECK` (`milyonus --version`) so orchestrators can
tell when it is live.

## Per-command shell sandbox

`security.sandbox_backend` chooses where `run_shell` executes. This is not the
deployment image above. That image is the agent process. This sandbox is one
new container per shell command.

| Value | What `run_shell` does |
|---|---|
| `local` (default) | Runs the command on the host, in the working root. |
| `docker` | Runs the command in a new container. If Docker is missing, the command is not run. |
| `ssh`, `modal`, `daytona` | Refused. The command is not run. |

`docker` uses a container named `milyonus-sbx-` plus 12 hex characters, from the
local image `python:3.12-slim`. The image is not pulled (`--pull never`).
`docker info` must succeed, and `docker image inspect python:3.12-slim` must
succeed, before the command starts. Each of those probes gives up after 10
seconds.

`docker run` is invoked with:

- `--rm`, `--network none`, `--cap-drop ALL`, `--security-opt no-new-privileges:true`, `--pids-limit 256`, `--read-only`
- `--tmpfs /tmp:size=64m,noexec,nosuid`
- the workspace bind-mounted read-write at the same path (`-v <root>:<root>:rw`), and that path as the working directory
- `--user` set to the host uid and gid
- `--entrypoint sh`, then `-c` and the command as one argument (it is not parsed by a shell on the host)

The container environment is `PATH` (a fixed image path, not the host `PATH`),
`HOME` (the workspace), `TMPDIR=/tmp`, `SHELL=/bin/sh`, plus `LANG`, `LC_ALL`,
`TERM`, and `USER` when those are set and contain no newline. Secret-shaped
host variables are not passed in. `DOCKER_HOST` is not passed, so this uses
the default local Docker socket only.

A workspace of `/`, a path that contains `:`, or a path that is not a directory
is refused before Docker is called.

If `docker` is not on `PATH`, `docker info` fails or times out, or the image is
not present locally, `run_shell` errors and does not run the command on the
host. Exit 125 from `docker run` is treated as Docker failing to start the
sandbox (a command that itself exits 125 is reported the same way). A timeout
(120 seconds, the same limit as a host command) kills that container with
`docker rm -f`. It does not retry on the host.

No memory or CPU limit is set on this container. Pre-exec checks still run
before the command is started. `milyonus doctor` does not check Docker.
