"""Load and validate Milyonus config from disk.

The loader is strict (ADR-009): a malformed or unknown key raises ConfigError at
startup rather than silently degrading. A missing config file is fine — defaults
apply — because a first run should just work.

``MILYONUS_SANDBOX_BACKEND``, when set to a non-empty value, replaces
``security.sandbox_backend`` after the file is validated. The value must be one
of the names the schema accepts. Any other value raises ConfigError and is left
out of the message. Unset or empty leaves the file (or the defaults) in charge.
``ssh``, ``modal``, and ``daytona`` still load, and ``run_shell`` still refuses
them.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

from milyonus.config.paths import config_file
from milyonus.config.schema import MilyonusConfig, SecurityConfig


class ConfigError(Exception):
    """Raised when the config file or ``MILYONUS_SANDBOX_BACKEND`` is invalid."""


def _sandbox_backend_names() -> tuple[str, ...]:
    names = get_args(SecurityConfig.model_fields["sandbox_backend"].annotation)
    if not names:
        raise RuntimeError("sandbox_backend has no allowed names")
    return tuple(names)


def _apply_sandbox_backend_env(cfg: MilyonusConfig) -> MilyonusConfig:
    raw = os.environ.get("MILYONUS_SANDBOX_BACKEND")
    if raw is None or raw == "":
        return cfg
    allowed = _sandbox_backend_names()
    if raw not in allowed:
        joined = ", ".join(allowed)
        raise ConfigError(f"MILYONUS_SANDBOX_BACKEND must be one of: {joined}")
    security = cfg.security.model_copy(update={"sandbox_backend": raw})
    return cfg.model_copy(update={"security": security})


def load_config(path: Path | None = None) -> MilyonusConfig:
    """Return the validated config, applying defaults when the file is absent."""
    path = path or config_file()
    if not path.exists():
        cfg = MilyonusConfig()
    else:
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: TOML syntax error: {exc}") from exc
        try:
            cfg = MilyonusConfig.model_validate(raw)
        except ValidationError as exc:
            raise ConfigError(f"{path}: invalid configuration:\n{exc}") from exc
    return _apply_sandbox_backend_env(cfg)
