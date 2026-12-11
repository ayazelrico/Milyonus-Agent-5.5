"""Per-tenant home directories (ADR-011).

A multi-tenant process passes an explicit path. It does not flip
MILYONUS_HOME. Memory, sessions, vectors, cron, and the L1 snapshot written
under tenant A must be absent from tenant B, even when both use the same
actor string.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from milyonus.config.paths import (
    TenantPathError,
    data_root,
    ensure_tenant_layout,
    tenant_home,
    tenant_state_db,
)
from milyonus.gateway.pairing import PairingManager
from milyonus.memory.pipeline import MemoryPipeline
from milyonus.memory.render import build_snapshot
from milyonus.memory.semantic import SemanticMemory
from milyonus.memory.usermodel import UserModel
from milyonus.tenancy import open_tenant

# Distinctive tokens. Shared wording around them is intentional: actor-scoped
# recall would still see both if they lived in one state.db.
_SECRET = "zephyrquilting9f3c2a"
_OTHER = "marbleharbor1c8e70"
_ACTOR = "ada"


def _tree_bytes(root: Path) -> bytes:
    chunks: list[bytes] = []
    if not root.exists():
        return b""
    for path in root.rglob("*"):
        if path.is_file():
            chunks.append(path.read_bytes())
    return b"".join(chunks)


def _snap(store, user_ref: str | None = None) -> str:
    snap = build_snapshot(store, user_ref=user_ref)
    return f"{snap.user_profile}\n{snap.agent_notes}"


@pytest.mark.parametrize(
    "tenant_id",
    [
        "",
        " ",
        "\n",
        ".",
        "..",
        "../etc",
        "..\\etc",
        "/etc/passwd",
        "a/b",
        "a\\b",
        "foo/../../etc",
        "alpha/",
        " alpha",
        "alpha ",
        "a\x00b",
    ],
)
def test_tenant_id_rejected_before_join(tmp_path, tenant_id):
    with pytest.raises(TenantPathError):
        tenant_home(tenant_id, root=tmp_path)
    with pytest.raises(TenantPathError):
        ensure_tenant_layout(tenant_id, root=tmp_path)
    assert not (tmp_path / "t").exists()


def test_tenant_id_must_be_a_string(tmp_path):
    for bad in (None, 1, Path("alpha")):
        with pytest.raises(TenantPathError):
            tenant_home(bad, root=tmp_path)  # type: ignore[arg-type]


def test_tenant_container_symlink_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "t").symlink_to(outside, target_is_directory=True)
    with pytest.raises(TenantPathError):
        ensure_tenant_layout("acme", root=tmp_path)
    assert not (outside / "acme").exists()
    assert not (outside / "memory").exists()


def test_tenant_home_rejects_symlink_that_leaves_the_container(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    container = tmp_path / "t"
    container.mkdir()
    (container / "evil").symlink_to(outside, target_is_directory=True)
    with pytest.raises(TenantPathError):
        ensure_tenant_layout("evil", root=tmp_path)
    assert not (outside / "memory").exists()
    assert not (outside / "state.db").exists()


def test_tenant_home_rejects_alias_of_another_tenant(tmp_path):
    real = ensure_tenant_layout("alpha", root=tmp_path)
    (real.parent / "alias").symlink_to(real, target_is_directory=True)
    with pytest.raises(TenantPathError):
        tenant_home("alias", root=tmp_path)


def test_layout_matches_one_data_root_and_keeps_secrets_out(tmp_path):
    home = ensure_tenant_layout("acme-1", root=tmp_path)
    assert home == tmp_path.resolve() / "t" / "acme-1"
    assert tenant_state_db("acme-1", root=tmp_path) == home / "state.db"
    for path in (home, home.parent, home / "memory", home / "skills", home / "logs"):
        assert path.is_dir()
        assert path.stat().st_mode & 0o777 == 0o700
    assert list((home / "skills").iterdir()) == []
    assert list((home / "memory").iterdir()) == []
    for name in (".env", "config.toml", "operator.pub", "state.db"):
        assert not (home / name).exists()


def test_open_tenant_does_not_assign_milyonus_home(tmp_path, monkeypatch):
    env_home = tmp_path / "env-home"
    monkeypatch.setenv("MILYONUS_HOME", str(env_home))
    before = os.environ["MILYONUS_HOME"]

    def _boom():
        raise AssertionError("process-global state_db() was consulted")

    for module in (
        "milyonus.core.store",
        "milyonus.memory.store",
        "milyonus.memory.vector",
        "milyonus.cron.store",
    ):
        monkeypatch.setattr(f"{module}.state_db", _boom)

    with open_tenant("alpha", root=tmp_path / "data") as opened:
        assert opened.home == (tmp_path / "data").resolve() / "t" / "alpha"
        assert opened.state_db == opened.home / "state.db"
        assert opened.memory.path == opened.state_db
        assert opened.sessions.path == opened.state_db
        assert opened.vectors.path == opened.state_db
        assert opened.cron.path == opened.state_db
        assert os.environ["MILYONUS_HOME"] == before
        assert data_root() == env_home.resolve()
        assert not str(opened.state_db).startswith(str(data_root()))
    assert not env_home.exists()


async def test_no_cross_tenant_leak(tmp_path, monkeypatch):
    """Tenant A's memory, sessions, vectors, cron, and L1 snapshot stay out of B.

    Both tenants use the same actor string. That filter is not the boundary.
    """
    env_home = tmp_path / "env-home"
    monkeypatch.setenv("MILYONUS_HOME", str(env_home))
    root = tmp_path / "data"

    with (
        open_tenant("alpha", root=root) as alpha,
        open_tenant("beta", root=root) as beta,
    ):
        assert alpha.state_db != beta.state_db
        assert os.environ["MILYONUS_HOME"] == str(env_home)

        sem_a = SemanticMemory(alpha.memory, index=alpha.vectors)
        sem_b = SemanticMemory(beta.memory, index=beta.vectors)
        pipe_a = MemoryPipeline(alpha.memory, semantic=sem_a)
        pipe_b = MemoryPipeline(beta.memory, semantic=sem_b)

        user_a = pipe_a.propose(
            f"the user keeps the passphrase {_SECRET} in a paper notebook",
            source_kind="user-direct",
            actor=_ACTOR,
        )
        note_a = pipe_a.propose(
            f"whiteboard codename {_SECRET} belongs to the alpha workspace",
            source_kind="agent-observed",
            actor=_ACTOR,
        )
        assert await pipe_a.process_one(user_a) == "active"
        assert await pipe_a.process_one(note_a) == "active"
        alpha.memory.add_negative(
            f"rejected idea {_SECRET}", reason="no", source_uri="alpha://secret"
        )

        user_b = pipe_b.propose(
            f"the user keeps the passphrase {_OTHER} in a paper notebook",
            source_kind="user-direct",
            actor=_ACTOR,
        )
        note_b = pipe_b.propose(
            f"whiteboard codename {_OTHER} belongs to the beta workspace",
            source_kind="agent-observed",
            actor=_ACTOR,
        )
        assert await pipe_b.process_one(user_b) == "active"
        assert await pipe_b.process_one(note_b) == "active"

        sid_a = alpha.sessions.create_session(
            "cli", user_ref=_ACTOR, title=f"alpha session {_SECRET}"
        )
        alpha.sessions.append_message(sid_a, turn=1, role="user", content=f"session body {_SECRET}")
        sid_b = beta.sessions.create_session("cli", user_ref=_ACTOR, title=f"beta session {_OTHER}")
        beta.sessions.append_message(sid_b, turn=1, role="user", content=f"session body {_OTHER}")

        alpha.cron.add("alpha-job", "1h", f"cron prompt {_SECRET}", user_ref=_ACTOR)
        beta.cron.add("beta-job", "1h", f"cron prompt {_OTHER}", user_ref=_ACTOR)

        (alpha.home / "skills" / "note.md").write_text(_SECRET)
        code = PairingManager(alpha.home / "pairing.json").new_code("telegram")

        # L1 snapshot, scoped and unscoped. Same actor on both sides.
        snap_a = _snap(alpha.memory, _ACTOR)
        assert _SECRET in snap_a
        for snap_b in (_snap(beta.memory, _ACTOR), _snap(beta.memory)):
            assert _SECRET not in snap_b
            assert _OTHER in snap_b

        # Semantic recall (unscoped and actor-scoped) and the lexical user-model path.
        a_ids = {m.id for m in alpha.memory.active()}
        assert a_ids
        shared = "passphrase notebook"
        for hits in (sem_b.recall(shared), sem_b.recall(shared, actor=_ACTOR)):
            assert hits, "beta recall should see beta's own memory"
            assert a_ids.isdisjoint({h.item.id for h in hits})
            assert all(_SECRET not in h.item.content for h in hits)
            assert any(_OTHER in h.item.content for h in hits)
        assert all(_SECRET not in h.item.content for h in sem_b.recall(_SECRET))
        assert any(_SECRET in h.item.content for h in sem_a.recall(_SECRET))

        model_b = UserModel(beta.memory, user_ref=_ACTOR, semantic=sem_b)
        assert all(_SECRET not in item.content for item, _score in model_b.ask(_SECRET))
        assert any(_OTHER in item.content for item, _score in model_b.ask(_OTHER))

        assert sem_a.embedder is not None
        qvec = sem_a.embedder.embed([_SECRET])[0]
        vector_ids = {
            item_id
            for item_id, _score in beta.vectors.search(qvec, model=sem_a.embedder.signature, k=8)
        }
        assert a_ids.isdisjoint(vector_ids)
        assert beta.vectors.count() >= 1
        assert alpha.vectors.count() >= 1

        titles = [s.title or "" for s in beta.sessions.list_sessions()]
        assert all(_SECRET not in title for title in titles)
        assert any(_OTHER in title for title in titles)
        assert beta.sessions.search(_SECRET) == []
        assert beta.sessions.search(_OTHER)

        prompts = [task.prompt for task in beta.cron.list()]
        assert all(_SECRET not in prompt for prompt in prompts)
        assert any(_OTHER in prompt for prompt in prompts)
        assert any(_SECRET in task.prompt for task in alpha.cron.list())

        assert all(_SECRET not in row["content"] for row in beta.memory.negatives())
        assert any(_SECRET in row["content"] for row in alpha.memory.negatives())
        assert not (beta.home / "skills" / "note.md").exists()
        assert not (beta.home / "pairing.json").exists()
        alpha_home, beta_home = alpha.home, beta.home

    assert not env_home.exists()
    beta_bytes = _tree_bytes(beta_home)
    alpha_bytes = _tree_bytes(alpha_home)
    assert _SECRET.encode() not in beta_bytes
    assert code.encode() not in beta_bytes
    assert _SECRET.encode() in alpha_bytes
    assert code.encode() in alpha_bytes
