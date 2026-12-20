# Docker

Milyonus ships a hardened multi-stage image (`deploy/Dockerfile`): a uv build
stage produces a frozen venv, and a slim non-root runtime stage runs it. Bundled
skills travel inside the package, so the image is self-contained.

## Build

```bash
make docker-build         # or:
docker build -f deploy/Dockerfile -t milyonus/agent:5.6.0 .
```

## Run

State (config, memory, skills, secrets) lives in a `/data` volume owned by the
non-root `milyonus` user (uid 10001).

```bash
# one-off diagnostics
docker run --rm -it \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 \
  -v milyonus-data:/data milyonus/agent:5.6.0 doctor

# an interactive session (add your key to the volume's .env first)
docker run --rm -it -v milyonus-data:/data milyonus/agent:5.6.0 chat
```

Put secrets in the volume's `.env` (never bake them into the image):

```bash
docker run --rm -v milyonus-data:/data milyonus/agent:5.6.0 \
  sh -c 'echo ANTHROPIC_API_KEY=sk-ant-... > /data/.env && chmod 600 /data/.env'
```

## Gateway with compose (production)

`deploy/compose.yaml` runs the gateway with the full hardening set: read-only
root filesystem, `cap_drop: ALL`, `no-new-privileges`, `pids_limit`, and a
size-limited noexec `/tmp`. The service is `milyonus`. Its build target is
`runtime`. That image has no `docker` client, and the service mounts only the
`milyonus-data` volume.

The compose file lives in `deploy/`. Its build context is the repo root
(`..` from that directory), and `env_file` is `deploy/milyonus.env`. Run the
file from the repo root. `milyonus.env` is gitignored.

```bash
echo 'ANTHROPIC_API_KEY=sk-ant-...' > deploy/milyonus.env
echo 'TELEGRAM_BOT_TOKEN=...'      >> deploy/milyonus.env
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml logs -f
```

`docker compose -f deploy/compose.yaml up -d` starts `milyonus` only. The
`sandbox` and `ssh` profiles stay off.

The image declares a `HEALTHCHECK` (`milyonus --version`) so orchestrators can
tell when it is live.

## Compose profile: sandbox

Profile `sandbox` is the service that can run the per-command Docker sandbox
below from inside the gateway container. It is off until you select it.

```bash
export DOCKER_GID="$(stat -c '%g' /var/run/docker.sock)"
export MILYONUS_SANDBOX_WORKSPACE=/var/lib/milyonus/workspace
mkdir -p "$MILYONUS_SANDBOX_WORKSPACE"
chown 10001:10001 "$MILYONUS_SANDBOX_WORKSPACE"
docker compose -f deploy/compose.yaml --profile sandbox up -d sandbox
```

`docker compose --profile sandbox up -d` with no service name also starts
`milyonus`. That is a second gateway on the same data volume and the same bot
token. Name the service, as above. If `milyonus` is already up, stop it
(`docker compose -f deploy/compose.yaml stop milyonus`) before relying on
`sandbox`.

What this service changes relative to `milyonus`:

- Image target `sandbox` (`milyonus/agent:sandbox`). That target adds the
  static Docker 29.9.3 client at `/usr/local/bin/docker`. It does not add
  `dockerd`. `docker build` without `--target` still builds the runtime image.
- `MILYONUS_SANDBOX_BACKEND=docker`. When that variable is a non-empty schema
  name, it overrides `security.sandbox_backend` from `config.toml`. An unknown
  value fails startup and the value is omitted from the error. Unset or empty
  leaves the file in charge. This profile sets `docker`, including when the
  file says `local`.
- The host Docker socket is mounted at `/var/run/docker.sock` (override the
  source with `MILYONUS_DOCKER_SOCK`). `DOCKER_HOST` is not set. `run_shell`
  strips `DOCKER_HOST` anyway and talks only to the default socket.
- `DOCKER_GID` is a supplementary group on uid 10001 so that user can open the
  socket. Use the numeric gid from `stat -c '%g' /var/run/docker.sock`. The
  file's fallback is `999`, which is not looked up from the host. A wrong gid
  makes `docker info` fail, and the command is not run.
- `MILYONUS_SANDBOX_WORKSPACE` must be an absolute host path, not `/`, and it
  must not contain `:`. The fallback is `/var/lib/milyonus/workspace`. The
  directory is bind-mounted at that same path, and `gateway start --workspace`
  is set to it. `run_shell` passes that path to `docker run -v <root>:<root>`.
  A symlink is resolved inside the container first; use a real directory.
  `chown 10001:10001` the directory so the sandbox user can write. Config and
  memory stay on the named volume at `/data`. Shell commands use
  `MILYONUS_SANDBOX_WORKSPACE`. A one-shot container sees that host directory.
  It does not see the named volume.

These two variables use fallbacks so `docker compose up` can interpolate the
file while the sandbox service stays off. Set them before `--profile sandbox`.

`python:3.12-slim` must already be present on the host daemon (`--pull never`).
Building `milyonus/agent` pulls that base during the image build; a host that
has never built or pulled it still fails closed.

The socket is host Docker control for any process in this container that can
run the client. The one-shot command containers keep the flags in the next
section (read-only root, no network, dropped capabilities). Those flags do not
apply to the socket. The agent container itself stays read-only, with
`cap_drop: ALL`, `no-new-privileges`, `pids_limit: 256`, and a noexec `/tmp`.
`/home/milyonus/.docker` is a 16 MiB noexec tmpfs for the client, uid 10001.
The pid limit counts processes in the agent container. Each one-shot container
has its own pid limit of 256 from `docker run`.

## Compose profile: ssh

Profile `ssh` is off unless you pass `--profile ssh`. The service runs
`python -c`, writes a refusal to stderr, and exits 1. `restart` is `no`.
The service has `network_mode: none`, no published ports, no volumes, and no
Docker socket. Its healthcheck is disabled. It does not start sshd.

```bash
docker compose -f deploy/compose.yaml --profile ssh up ssh
```

`sandbox_backend = "ssh"` is still refused by `run_shell`. This profile does
not change that. `--profile ssh` with no service name also starts `milyonus`,
which stays the runtime image.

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
