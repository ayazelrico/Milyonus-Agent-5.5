# Milyonus Agent 5.5 — hardened runtime image.
# Multi-stage: build a self-contained venv with uv, then a slim non-root runtime.

FROM python:3.12-slim AS build

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
# Copy only what the build needs (bundled skills live under src/milyonus/).
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# Frozen, no dev deps -> reproducible runtime venv at /app/.venv.
RUN uv sync --frozen --no-dev

FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="Milyonus Agent" \
      org.opencontainers.image.description="Self-improving agent that remembers, verifies, evolves." \
      org.opencontainers.image.version="5.5.0" \
      org.opencontainers.image.licenses="Apache-2.0"

# Non-root user; state lives in a volume owned by it.
RUN useradd --create-home --uid 10001 milyonus \
    && mkdir -p /data && chown milyonus:milyonus /data
COPY --from=build --chown=milyonus:milyonus /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    MILYONUS_HOME=/data \
    PYTHONUNBUFFERED=1
USER milyonus
WORKDIR /app
VOLUME ["/data"]

# Liveness: the CLI must resolve and report its version.
HEALTHCHECK --interval=1m --timeout=10s --start-period=10s --retries=3 \
    CMD ["milyonus", "--version"]

ENTRYPOINT ["milyonus"]
CMD ["--help"]

# Opt-in image for the compose `sandbox` profile. The published image is the
# runtime stage above: this stage is built only with `--target sandbox`.
# The client is the static `docker` binary. The tarball's daemon is not
# installed. Checksums are for docker-29.9.3.tgz from download.docker.com.
FROM runtime AS sandbox-cli
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
ARG TARGETARCH
ARG DOCKER_CLI_VERSION=29.9.3
RUN set -eu; \
    arch="${TARGETARCH:-}"; \
    if [ -z "$arch" ]; then arch="$(uname -m)"; fi; \
    case "$arch" in \
      amd64|x86_64) darch=x86_64; sum=3fb5d1f13014c18cc54945bc177c58a9056a482dada031e17d12cf2e6922c973 ;; \
      arm64|aarch64) darch=aarch64; sum=1b27fd739378ef938401e81ce5afb73b7ad7432d4f598814a9ff5f826bb464d2 ;; \
      *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/docker.tgz \
      "https://download.docker.com/linux/static/stable/${darch}/docker-${DOCKER_CLI_VERSION}.tgz"; \
    echo "${sum}  /tmp/docker.tgz" | sha256sum -c -; \
    tar -xzf /tmp/docker.tgz -C /tmp docker/docker; \
    install -m 0755 /tmp/docker/docker /usr/local/bin/docker; \
    rm -rf /tmp/docker.tgz /tmp/docker

FROM runtime AS sandbox
USER root
COPY --from=sandbox-cli /usr/local/bin/docker /usr/local/bin/docker
USER milyonus

# `docker build` without `--target` uses the last stage. Repeating runtime
# here keeps milyonus/agent free of the docker client.
FROM runtime
