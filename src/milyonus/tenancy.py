"""Open one tenant's stores on an explicit home directory (ADR-011).

A multi-tenant process calls `open_tenant` and uses the returned stores. It
does not assign `MILYONUS_HOME` per request: that variable is process-global
and would race. The single-tenant CLI and the channel gateway keep today's
rule — one implicit home from `data_root()` — and do not go through here.
Channel users inside that one home remain actors, not tenants.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from milyonus.config.paths import ensure_tenant_layout
from milyonus.core.store import SessionStore
from milyonus.cron.store import CronStore
from milyonus.memory.store import MemoryStore
from milyonus.memory.vector import VectorIndex


@dataclass(slots=True)
class TenantStores:
    """Stores for one tenant, all opened on that tenant's `state.db`."""

    tenant_id: str
    home: Path
    memory: MemoryStore
    sessions: SessionStore
    vectors: VectorIndex
    cron: CronStore

    @property
    def state_db(self) -> Path:
        return self.home / "state.db"

    def close(self) -> None:
        first: Exception | None = None
        for store in (self.memory, self.sessions, self.vectors, self.cron):
            try:
                store.close()
            except Exception as exc:  # noqa: BLE001 - still close the other stores
                if first is None:
                    first = exc
        if first is not None:
            raise first

    def __enter__(self) -> TenantStores:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_tenant(tenant_id: str, *, root: Path | None = None) -> TenantStores:
    """Create the tenant home and open its stores on `<home>/state.db`.

    `MemoryStore`, `SessionStore`, `VectorIndex`, and `CronStore` each receive
    that path. `MILYONUS_HOME` is not read in order to choose the file when
    `root` is passed, and it is never assigned.
    """
    home = ensure_tenant_layout(tenant_id, root=root)
    db = home / "state.db"
    memory: MemoryStore | None = None
    sessions: SessionStore | None = None
    vectors: VectorIndex | None = None
    cron: CronStore | None = None
    try:
        memory = MemoryStore(db)
        sessions = SessionStore(db)
        vectors = VectorIndex(db)
        cron = CronStore(db)
    except Exception:
        for store in (cron, vectors, sessions, memory):
            if store is not None:
                store.close()
        raise
    assert memory is not None and sessions is not None and vectors is not None and cron is not None
    return TenantStores(
        tenant_id=tenant_id,
        home=home,
        memory=memory,
        sessions=sessions,
        vectors=vectors,
        cron=cron,
    )
