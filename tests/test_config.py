"""Tests for the strict config schema — the guarantee that a typo fails loud."""

import pytest

from milyonus.config.loader import ConfigError, load_config
from milyonus.config.schema import MilyonusConfig


def test_defaults_are_valid():
    cfg = MilyonusConfig()
    assert cfg.provider.name == "anthropic"
    assert cfg.memory.direct_write is False  # core guarantee
    assert cfg.security.ssrf_protection is True


def test_unknown_key_rejected(tmp_path):
    bad = tmp_path / "config.toml"
    bad.write_text('[provider]\nnaem = "anthropic"\n')  # typo: naem
    with pytest.raises(ConfigError):
        load_config(bad)


def test_direct_write_cannot_be_enabled(tmp_path):
    bad = tmp_path / "config.toml"
    bad.write_text("[memory]\ndirect_write = true\n")
    with pytest.raises(ConfigError):
        load_config(bad)


def test_ssrf_cannot_be_disabled(tmp_path):
    bad = tmp_path / "config.toml"
    bad.write_text("[security]\nssrf_protection = false\n")
    with pytest.raises(ConfigError):
        load_config(bad)


def test_missing_file_uses_defaults(tmp_path):
    cfg = load_config(tmp_path / "does-not-exist.toml")
    assert isinstance(cfg, MilyonusConfig)


def test_valid_partial_override(tmp_path):
    good = tmp_path / "config.toml"
    good.write_text('[provider]\nmodel = "claude-sonnet-5"\n')
    cfg = load_config(good)
    assert cfg.provider.model == "claude-sonnet-5"
    assert cfg.provider.name == "anthropic"  # default preserved


def test_sandbox_backend_env_overrides_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_SANDBOX_BACKEND", "docker")
    path = tmp_path / "config.toml"
    path.write_text('[security]\nsandbox_backend = "local"\n')
    assert load_config(path).security.sandbox_backend == "docker"


def test_sandbox_backend_empty_env_keeps_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MILYONUS_SANDBOX_BACKEND", "")
    path = tmp_path / "config.toml"
    path.write_text('[security]\nsandbox_backend = "docker"\n')
    assert load_config(path).security.sandbox_backend == "docker"


def test_sandbox_backend_unset_env_keeps_default(tmp_path, monkeypatch):
    monkeypatch.delenv("MILYONUS_SANDBOX_BACKEND", raising=False)
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.security.sandbox_backend == "local"


def test_sandbox_backend_env_accepts_ssh_name(tmp_path, monkeypatch):
    # Loading ssh does not make run_shell implement it. Refusal is in test_sandbox.
    monkeypatch.setenv("MILYONUS_SANDBOX_BACKEND", "ssh")
    assert load_config(tmp_path / "missing.toml").security.sandbox_backend == "ssh"


def test_sandbox_backend_env_rejects_unknown_without_echoing_it(tmp_path, monkeypatch):
    secret = "sk-ant-secretvalue"
    monkeypatch.setenv("MILYONUS_SANDBOX_BACKEND", secret)
    with pytest.raises(ConfigError) as caught:
        load_config(tmp_path / "missing.toml")
    message = str(caught.value)
    assert secret not in message
    assert "local" in message and "docker" in message
