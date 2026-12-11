"""Filesystem layout for Milyonus state under ~/.milyonus/.

All runtime state lives under a single data root so a deployment is one directory
to back up, move, or wipe. The root can be overridden with MILYONUS_HOME.

A multi-tenant process does not point that variable at each tenant. It passes
an explicit directory from `tenant_home()` (`<data>/t/<tenant_id>/`, ADR-011)
into the stores. The CLI keeps one implicit tenant: this data root.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path


def data_root() -> Path:
    """Return the Milyonus data root (~/.milyonus by default)."""
    override = os.environ.get("MILYONUS_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".milyonus"


def config_file() -> Path:
    return data_root() / "config.toml"


def state_db() -> Path:
    return data_root() / "state.db"


def memory_dir() -> Path:
    return data_root() / "memory"


def skills_dir() -> Path:
    return data_root() / "skills"


def logs_dir() -> Path:
    return data_root() / "logs"


def env_file() -> Path:
    return data_root() / ".env"


def _chmod_dir(path: Path, mode: int = 0o700) -> None:
    """Tighten a real directory. Symlinks are left alone so a link cannot retarget chmod."""
    try:
        info = path.lstat()
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    path.chmod(mode)


def restrict_db_file(path: Path) -> None:
    """Make a sqlite database and its WAL/SHM siblings readable only by the owner.

    `mkdir(mode=0o700)` does not change a directory that already exists, and
    sqlite creates the database with the process umask (often 0o644). Personal
    memory then sits world-readable whenever the parent directory is not 0o700.
    """
    for candidate in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            info = candidate.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            continue
        candidate.chmod(0o600)


def create_private_db(path: Path) -> None:
    """Create `path` as mode 0o600 when it is missing, then tighten WAL siblings."""
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    restrict_db_file(path)


def ensure_layout() -> Path:
    """Create the data root and standard subdirectories if missing.

    Directories are mode 0o700, including ones that already existed with a
    wider mode. They hold credentials and verified memory. Returns the data root.
    """
    root = data_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _chmod_dir(root)
    for sub in (memory_dir(), skills_dir(), logs_dir()):
        sub.mkdir(mode=0o700, parents=True, exist_ok=True)
        _chmod_dir(sub)
    return root


def introduced_marker() -> Path:
    return data_root() / ".introduced"


def is_first_run() -> bool:
    """True until the agent has introduced itself once."""
    return not introduced_marker().exists()


def mark_introduced() -> None:
    m = introduced_marker()
    m.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    m.touch()


class TenantPathError(ValueError):
    """A tenant id is not one path segment under `<data>/t/` (ADR-011)."""


def validate_tenant_id(tenant_id: str) -> str:
    """Return `tenant_id` when it is a single path segment.

    Empty ids, absolute paths, `.`, `..`, and any id that contains a separator
    are rejected before the id is joined onto a directory.
    """
    if not isinstance(tenant_id, str):
        raise TenantPathError("tenant id must be a string")
    if tenant_id.strip() == "":
        raise TenantPathError("tenant id is empty")
    if tenant_id != tenant_id.strip():
        raise TenantPathError("tenant id must not have surrounding whitespace")
    if any(ch in tenant_id for ch in ("/", "\\", "\x00")):
        raise TenantPathError("tenant id must be a single path segment")
    if tenant_id in {".", ".."}:
        raise TenantPathError("tenant id must not be '.' or '..'")
    path = Path(tenant_id)
    if path.is_absolute() or len(path.parts) != 1 or path.parts[0] != tenant_id:
        raise TenantPathError("tenant id must be a single path segment")
    return tenant_id


def _host_data_directory(root: Path | None) -> Path:
    if root is None:
        return data_root()
    return Path(root).expanduser().resolve()


def tenant_home(tenant_id: str, *, root: Path | None = None) -> Path:
    """Return `<root>/t/<tenant_id>` without creating it.

    `root` is the host data directory. When it is omitted, `data_root()`
    (`MILYONUS_HOME` or `~/.milyonus`) is read once. This function does not
    assign `MILYONUS_HOME`. A symlink that resolves outside `<root>/t/` is
    rejected so one tenant id cannot alias another home.
    """
    tid = validate_tenant_id(tenant_id)
    base = _host_data_directory(root)
    container_path = base / "t"
    # Resolve would follow a symlink and park every tenant outside the host root.
    if container_path.is_symlink():
        raise TenantPathError("tenant directory must not be a symlink")
    container = container_path.resolve()
    home_path = container / tid
    if home_path.is_symlink():
        raise TenantPathError("tenant home must not be a symlink")
    home = home_path.resolve()
    if home.parent != container or home.name != tid:
        raise TenantPathError("tenant home escapes the tenant directory")
    return home


def tenant_state_db(tenant_id: str, *, root: Path | None = None) -> Path:
    """Path of this tenant's `state.db` (sessions, memory, vectors, cron)."""
    return tenant_home(tenant_id, root=root) / "state.db"


def ensure_tenant_layout(tenant_id: str, *, root: Path | None = None) -> Path:
    """Create `<root>/t/<tenant_id>/{memory,skills,logs}` at mode `0o700`.

    Does not create `.env`, `config.toml`, or `operator.pub`. Those stay on the
    single-tenant data root. A multi-tenant host keeps platform secrets outside
    every tenant home. Bundled skills are not copied here.
    """
    home = tenant_home(tenant_id, root=root)
    container = home.parent
    container.mkdir(mode=0o700, parents=True, exist_ok=True)
    if container.is_symlink() or home.is_symlink():
        raise TenantPathError("tenant directory must not be a symlink")
    _chmod_dir(container)
    home.mkdir(mode=0o700, exist_ok=True)
    if home.is_symlink():
        raise TenantPathError("tenant home must not be a symlink")
    _chmod_dir(home)
    for name in ("memory", "skills", "logs"):
        sub = home / name
        if sub.is_symlink():
            raise TenantPathError(f"tenant {name} directory must not be a symlink")
        sub.mkdir(mode=0o700, exist_ok=True)
        if sub.is_symlink():
            raise TenantPathError(f"tenant {name} directory must not be a symlink")
        _chmod_dir(sub)
    return home
