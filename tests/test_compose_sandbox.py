"""Compose sandbox profile: off by default, socket only on that profile, SSH refuses.

Parses deploy/compose.yaml and deploy/Dockerfile. No Docker daemon.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "compose.yaml"
DOCKERFILE = ROOT / "deploy" / "Dockerfile"
DOCKER_MD = ROOT / "docs" / "docker.md"

_CLI_SHA256 = {
    "x86_64": "3fb5d1f13014c18cc54945bc177c58a9056a482dada031e17d12cf2e6922c973",
    "aarch64": "1b27fd739378ef938401e81ce5afb73b7ad7432d4f598814a9ff5f826bb464d2",
}


def _compose() -> dict:
    loaded = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _dockerfile_froms() -> list[str]:
    froms = []
    for line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            continue
        if stripped.upper().startswith("FROM "):
            froms.append(stripped)
    return froms


def test_compose_services_and_ssh_extension():
    doc = _compose()
    assert set(doc["services"]) == {"milyonus", "sandbox", "ssh"}
    notes = doc["x-milyonus"]
    assert notes["docker_sandbox_profile"] == "sandbox"
    assert notes["ssh"] == "off"
    assert notes["ssh_sandbox_implemented"] is False
    assert notes["sshd"] is False


def test_default_service_has_no_socket_and_no_profile():
    gw = _compose()["services"]["milyonus"]
    assert "profiles" not in gw
    assert gw["build"]["target"] == "runtime"
    assert gw["image"] == "milyonus/agent"
    assert gw["command"] == ["gateway", "start"]
    assert gw["volumes"] == ["milyonus-data:/data"]
    assert gw["read_only"] is True
    assert gw["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in gw["security_opt"]
    assert gw["pids_limit"] == 256
    assert "ports" not in gw
    blob = yaml.dump(gw)
    assert "docker.sock" not in blob
    assert "MILYONUS_SANDBOX_BACKEND" not in blob
    assert "DOCKER_HOST" not in blob


def test_sandbox_profile_is_opt_in_and_wires_the_host_daemon():
    sb = _compose()["services"]["sandbox"]
    assert sb["profiles"] == ["sandbox"]
    assert sb["build"]["target"] == "sandbox"
    assert sb["image"] == "milyonus/agent:sandbox"
    assert sb["environment"] == {"MILYONUS_SANDBOX_BACKEND": "docker"}
    assert "DOCKER_HOST" not in sb["environment"]
    assert sb["read_only"] is True
    assert sb["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in sb["security_opt"]
    assert sb["pids_limit"] == 256
    assert sb["restart"] == "unless-stopped"
    assert "ports" not in sb
    assert "milyonus-data:/data" in sb["volumes"]
    sock = [v for v in sb["volumes"] if str(v).endswith(":/var/run/docker.sock")]
    assert sock == ["${MILYONUS_DOCKER_SOCK:-/var/run/docker.sock}:/var/run/docker.sock"]
    workspace = [v for v in sb["volumes"] if "MILYONUS_SANDBOX_WORKSPACE" in str(v)]
    assert len(workspace) == 1
    side = "${MILYONUS_SANDBOX_WORKSPACE:-/var/lib/milyonus/workspace}"
    assert workspace[0] == f"{side}:{side}"
    assert sb["command"][:3] == ["gateway", "start", "--workspace"]
    assert sb["command"][3] == side
    assert sb["group_add"] == ["${DOCKER_GID:-999}"]
    tmpfs = sb["tmpfs"]
    assert any(item.startswith("/tmp:") and "noexec" in item for item in tmpfs)
    docker_tmp = [item for item in tmpfs if item.startswith("/home/milyonus/.docker:")]
    assert len(docker_tmp) == 1
    assert "noexec" in docker_tmp[0]
    assert "uid=10001" in docker_tmp[0]
    assert "gid=10001" in docker_tmp[0]


def test_ssh_profile_is_off_and_refuses():
    ssh = _compose()["services"]["ssh"]
    assert ssh["profiles"] == ["ssh"]
    assert ssh["build"]["target"] == "runtime"
    assert ssh["image"] == "milyonus/agent"
    assert ssh["entrypoint"] == ["python", "-c"]
    script = ssh["command"][0]
    assert "ssh sandbox is not implemented" in script
    assert "does not start sshd" in script
    assert "does not open a port" in script
    assert "does not run shell commands" in script
    assert "sys.exit(1)" in script
    assert ssh["restart"] == "no"
    assert ssh["network_mode"] == "none"
    assert ssh["read_only"] is True
    assert ssh["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in ssh["security_opt"]
    assert ssh["pids_limit"] == 32
    assert ssh["healthcheck"] == {"disable": True}
    assert "ports" not in ssh
    assert "volumes" not in ssh
    assert "environment" not in ssh
    blob = yaml.dump(ssh)
    assert "docker.sock" not in blob
    assert "MILYONUS_SANDBOX_BACKEND" not in blob


def test_no_service_publishes_a_port():
    for service in _compose()["services"].values():
        assert "ports" not in service


def test_dockerfile_default_target_is_runtime_without_the_client():
    froms = _dockerfile_froms()
    assert froms == [
        "FROM python:3.12-slim AS build",
        "FROM python:3.12-slim AS runtime",
        "FROM runtime AS sandbox-cli",
        "FROM runtime AS sandbox",
        "FROM runtime",
    ]
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "DOCKER_CLI_VERSION=29.9.3" in text
    assert "sha256sum -c -" in text
    assert "tar -xzf /tmp/docker.tgz -C /tmp docker/docker" in text
    assert "install -m 0755 /tmp/docker/docker /usr/local/bin/docker" in text
    assert "COPY --from=sandbox-cli /usr/local/bin/docker /usr/local/bin/docker" in text
    assert "dockerd" not in text
    for digest in _CLI_SHA256.values():
        assert digest in text


def test_docker_md_matches_the_profile_contract():
    text = DOCKER_MD.read_text(encoding="utf-8")
    assert "docker compose -f deploy/compose.yaml --profile sandbox up -d sandbox" in text
    assert "MILYONUS_SANDBOX_BACKEND=docker" in text
    assert "does not start sshd" in text
    assert "/var/run/docker.sock" in text
    assert "docker compose -f deploy/compose.yaml up -d" in text
