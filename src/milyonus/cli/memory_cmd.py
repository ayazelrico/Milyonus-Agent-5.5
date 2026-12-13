"""`milyonus memory ...` and `milyonus audit ...` commands.

These are the answer to "who wrote this memory and was it verified?" (PLAN §4.8).
Every command reads the same store the agent uses, so provenance is always one
command away.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from milyonus.brand import GLYPH, PALETTE
from milyonus.memory.store import MemoryStore

memory_app = typer.Typer(help="Inspect and manage verified memory.")
audit_app = typer.Typer(help="Verify the audit ledger.")
console = Console()

_TIER_COLOR = {
    "T0": PALETTE["chrome_200"],
    "T1": PALETTE["ok"],
    "T2": PALETTE["cyan_400"],
    "T3": PALETTE["warn"],
    "T4": PALETTE["quarantine"],
}


def _parse_since(since: str) -> tuple[int, str] | None:
    """Accept `24h` or `7d`. Anything else is a usage error, not a traceback."""
    if len(since) < 2 or since[-1] not in "hd" or not since[:-1].isdigit():
        return None
    return int(since[:-1]), since[-1]


def _age(ts: float) -> str:
    secs = time.time() - ts
    if secs < 3600:
        return f"{int(secs // 60)}dk"
    if secs < 86400:
        return f"{int(secs // 3600)}sa"
    return f"{int(secs // 86400)}g"


@memory_app.command("export")
def memory_export(
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            help="Write the JSON document to this path instead of stdout.",
        ),
    ] = None,
) -> None:
    """Export this home's sessions, memory, provenance, and ledger as JSON.

    One document (`milyonus.memory.export.v1`) for the current home: every
    session and its messages, every memory row (any state) with provenance,
    negative memory, and the full audit ledger in seq order. It does not
    include `.env` values, API keys, or operator private material.
    """
    from milyonus.memory.export import export_home, export_json

    text = export_json(export_home())
    if out is None:
        sys.stdout.write(text)
        return
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_private(out, text)
    console.print(f"[{PALETTE['ok']}]{GLYPH} wrote[/] {out}")


def _write_private(path: Path, text: str) -> None:
    """Write an export as mode 0o600 and do not follow a symlink at `path`."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        console.print(f"[{PALETTE['risk']}]could not write {path}: {exc}[/]")
        raise typer.Exit(code=1) from exc
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    if not path.is_symlink():
        path.chmod(0o600)


@memory_app.command("list")
def memory_list() -> None:
    """List verified (active) durable memory."""
    store = MemoryStore()
    items = store.active()
    if not items:
        console.print(f"[dim]{GLYPH} durable memory is empty.[/]")
        raise typer.Exit()
    table = Table(title=f"{GLYPH} Durable Memory")
    table.add_column("Tier")
    table.add_column("Content", overflow="fold")
    table.add_column("Source")
    table.add_column("Age")
    table.add_column("id", style="dim")
    for m in items:
        color = _TIER_COLOR.get(m.trust_tier, "white")
        table.add_row(
            f"[{color}]{m.trust_tier}[/]",
            m.content,
            m.provenance.source_kind,
            _age(m.created_at),
            m.id,
        )
    console.print(table)


@memory_app.command("pending")
def memory_pending() -> None:
    """Show candidates pending in quarantine."""
    store = MemoryStore()
    items = store.by_state("pending")
    if not items:
        console.print(f"[dim]{GLYPH} quarantine is empty.[/]")
        raise typer.Exit()
    table = Table(title=f"{GLYPH} Quarantine (pending)")
    table.add_column("Tier")
    table.add_column("Content", overflow="fold")
    table.add_column("Source")
    table.add_column("Confirms")
    table.add_column("id", style="dim")
    for m in items:
        table.add_row(
            m.trust_tier,
            m.content,
            m.provenance.source_kind,
            str(m.confirmations),
            m.id,
        )
    console.print(table)


@memory_app.command("why")
def memory_why(item_id: str) -> None:
    """Show a memory's full provenance chain."""
    store = MemoryStore()
    m = store.get(item_id)
    if m is None:
        console.print(f"[{PALETTE['risk']}]Not found: {item_id}[/]")
        raise typer.Exit(code=1)
    console.print(f"[bold]{GLYPH} {m.id}[/]  [dim]{m.state}[/]")
    console.print(f"  content  : {m.content}")
    console.print(f"  tier     : {m.trust_tier}")
    console.print(f"  source   : {m.provenance.source_kind} {m.provenance.source_uri or ''}")
    console.print(f"  session  : {m.provenance.session_id} / turn {m.provenance.turn_id}")
    console.print(f"  actor    : {m.provenance.actor or '-'}")
    console.print(f"  evidence#: {m.evidence_hash}")
    console.print(f"  verdict  : {m.verdict or '-'}")
    console.print(f"  confirms : {m.confirmations}")
    console.print(
        f"  trust    : {m.trust_score:.2f}  (ceiling {m.trust_ceiling:.2f}, "
        f"reaffirmed {m.reaffirm_count}×)"
    )
    console.print(f"  sensitiv.: {m.sensitivity}")
    start = m.created_at if m.valid_from is None else m.valid_from
    start_src = "recorded" if m.valid_from is not None else "created_at"
    end = "open" if m.valid_to is None else str(m.valid_to)
    console.print(f"  valid    : {start} ({start_src}) .. {end}")
    console.print(f"  contradiction: {'yes' if m.contradiction else 'no'}")


@memory_app.command("diff")
def memory_diff(since: str = typer.Option("7d", help="e.g. 24h, 7d")) -> None:
    """What was learned/changed within the given window."""
    parsed = _parse_since(since)
    if parsed is None:
        console.print(f"[{PALETTE['risk']}]since must look like 24h or 7d[/]")
        raise typer.Exit(code=1)
    value, unit = parsed
    store = MemoryStore()
    seconds = value * {"h": 3600, "d": 86400}[unit]
    cutoff = time.time() - seconds
    recent = [m for m in store.active(limit=None) if m.created_at >= cutoff]
    console.print(f"[bold]{GLYPH} {len(recent)} new memories in the last {since}[/]")
    for m in recent:
        console.print(f"  [{m.trust_tier}] {m.content}  [dim]{m.id}[/]")


@memory_app.command("revoke")
def memory_revoke(
    source: str = typer.Option(..., "--source", help="Source URI to revoke"),
) -> None:
    """Revoke all memory derived from a source (cascade)."""
    store = MemoryStore()
    revoked = store.revoke_by_source(source)
    console.print(
        f"[{PALETTE['quarantine']}]{GLYPH} revoked {len(revoked)} memories[/] (source: {source})"
    )
    for rid in revoked:
        console.print(f"  - {rid}")


@memory_app.command("erase")
def memory_erase(item_id: str) -> None:
    """Tombstone one memory item. The body is cleared; the ledger still verifies.

    Sets state to erased, blanks content, and clears verdict, signature, and
    personal provenance free text (source URI, actor, session). The id and
    evidence hash stay. Matching negative-memory rows are blanked and the
    vector for this id is removed. Appends an erase ledger entry and does not
    rewrite older rows. Irreversible: there is no restore.
    """
    from milyonus.memory.store import EraseError

    store = MemoryStore()
    existing = store.get(item_id)
    if existing is None:
        console.print(f"[{PALETTE['risk']}]no such memory: {item_id}[/]")
        raise typer.Exit(code=1)
    if existing.state == "erased":
        console.print(f"[dim]{GLYPH} {item_id} is already a tombstone.[/]")
        return
    try:
        item = store.erase(item_id)
    except EraseError as exc:
        console.print(f"[{PALETTE['risk']}]{exc}[/]")
        raise typer.Exit(code=1) from exc
    if not store.verify_ledger():
        console.print(
            f"[{PALETTE['risk']}]{GLYPH} erased {item.id} but the ledger does not verify.[/]"
        )
        raise typer.Exit(code=1)
    console.print(
        f"[{PALETTE['ok']}]{GLYPH} erased[/] {item.id} "
        "[dim](tombstone kept, audit ledger intact)[/]"
    )


@memory_app.command("search")
def memory_search(query: str) -> None:
    """Search active memory — trust-weighted semantic recall when the embedding
    layer is on, substring otherwise."""
    from milyonus.config.loader import load_config
    from milyonus.memory.semantic import SemanticMemory

    cfg = load_config()
    store = MemoryStore()
    sem = SemanticMemory(store, config=cfg.memory)
    if sem.enabled:
        recalls = sem.recall(query)
        if recalls:
            console.print(f"[dim]{GLYPH} semantic recall ({sem.embedder.signature})[/]")
            for r in recalls:
                console.print(
                    f"[{r.item.trust_tier}] {r.item.content}  "
                    f"[dim](cos {r.cosine:.2f} · trust {r.trust:.2f} · {r.item.id})[/]"
                )
            return
    q = query.casefold()
    hits = [m for m in store.active(limit=None) if q in m.content.casefold()]
    if not hits:
        console.print("[dim]no matches[/]")
        raise typer.Exit()
    for m in hits:
        console.print(f"[{m.trust_tier}] {m.content}  [dim]{m.id}[/]")


@memory_app.command("reindex")
def memory_reindex() -> None:
    """(Re)build vector embeddings for all active memory — run after enabling or
    switching the embedder."""
    from milyonus.config.env import load_env
    from milyonus.config.loader import load_config
    from milyonus.memory.semantic import SemanticMemory

    load_env()
    cfg = load_config()
    store = MemoryStore()
    sem = SemanticMemory(store, config=cfg.memory)
    if not sem.enabled:
        console.print(f"[{PALETTE['warn']}]{GLYPH} embedder is 'none' — nothing to index.[/]")
        raise typer.Exit()
    n = sem.reindex()
    console.print(
        f"[{PALETTE['ok']}]{GLYPH} indexed {n} memories[/] [dim]({sem.embedder.signature})[/]"
    )


@audit_app.command("verify")
def audit_verify() -> None:
    """Verify the memory audit ledger's hash chain."""
    store = MemoryStore()
    ok = store.verify_ledger()
    if ok:
        console.print(f"[{PALETTE['ok']}]{GLYPH} audit ledger integrity intact.[/]")
    else:
        console.print(f"[{PALETTE['risk']}]{GLYPH} WARNING: audit ledger tampered![/]")
        raise typer.Exit(code=1)


@audit_app.command("log")
def audit_log(limit: int = 30) -> None:
    """Show recent audit ledger entries."""
    store = MemoryStore()
    entries = store.ledger_entries(limit=limit)
    table = Table(title=f"{GLYPH} Audit Ledger")
    table.add_column("seq")
    table.add_column("action")
    table.add_column("item", style="dim")
    table.add_column("hash", style="dim")
    for e in reversed(entries):
        table.add_row(str(e["seq"]), e["action"], e["item_id"] or "-", e["entry_hash"][:12])
    console.print(table)


@memory_app.command("consolidate")
def memory_consolidate() -> None:
    """Sleep-time consolidation: process pending, expire due, merge
    duplicates, flag contradictions."""
    import asyncio

    from milyonus.config.env import load_env
    from milyonus.config.loader import load_config
    from milyonus.memory.consolidate import consolidate
    from milyonus.memory.pipeline import MemoryPipeline

    load_env()
    cfg = load_config()
    store = MemoryStore()
    pipeline = MemoryPipeline(store, config=cfg.memory)
    report = asyncio.run(consolidate(pipeline))
    console.print(f"[bold {PALETTE['cyan_400']}]{GLYPH} Consolidation[/]")
    console.print(f"  {report.summary()}")
    for a, b in report.contradictions:
        console.print(f"  [{PALETTE['warn']}]contradiction:[/] {a} <-> {b}")


@memory_app.command("reaffirm")
def memory_reaffirm(
    item_id: str,
    sign: str = typer.Option(
        None,
        "--sign",
        help="Path to an operator Ed25519 private key — a signed (strong) "
        "reaffirm restores full trust; without it the reaffirm is weak and its "
        "ceiling drops with repetition (H3).",
    ),
) -> None:
    """Re-earn trust for a memory — an explicit, rate-limited human action.

    Weak (default) reaffirm has diminishing returns; a strong operator-signed
    reaffirm restores 1.00. Reaffirming is a security boundary, not an undo:
    it is rate-limited and never available to the agent itself."""
    import time

    from milyonus.config.loader import load_config
    from milyonus.memory.store import ReaffirmError
    from milyonus.memory.trust import review_at

    cfg = load_config()
    store = MemoryStore()
    m = store.get(item_id)
    if m is None:
        console.print(f"[{PALETTE['risk']}]not found: {item_id}[/]")
        raise typer.Exit(code=1)

    signal = "weak"
    if sign:
        from milyonus.security.operator import crypto_available, verify
        from milyonus.security.operator import sign as op_sign

        if not crypto_available():
            console.print(
                f"[{PALETTE['risk']}]cryptography not installed (pip: milyonus[admin])[/]"
            )
            raise typer.Exit(code=1)
        try:
            sig = op_sign(sign, m.content)
            if not verify(m.content, sig):
                raise ValueError("signature did not verify against operator public key")
            signal = "strong"
        except Exception as exc:  # noqa: BLE001 - surface to operator
            console.print(f"[{PALETTE['risk']}]signed reaffirm failed:[/] {exc}")
            raise typer.Exit(code=1) from exc

    try:
        ceiling = store.reaffirm(
            item_id,
            review_at=review_at(m.trust_tier, time.time(), cfg.memory),
            min_interval_seconds=cfg.memory.reaffirm_min_interval_hours * 3600,
            signal=signal,
            weak_floor=cfg.memory.weak_reaffirm_floor,
        )
    except ReaffirmError as exc:
        console.print(f"[{PALETTE['warn']}]{GLYPH} rate-limited:[/] {exc}")
        raise typer.Exit(code=1) from exc
    tag = "strong (signed)" if signal == "strong" else "weak"
    console.print(
        f"[{PALETTE['ok']}]{GLYPH} reaffirmed[/] {item_id} — {tag}, trust ceiling {ceiling:.2f}"
    )


@memory_app.command("review")
def memory_review() -> None:
    """What the trust boundary flagged for a human: memory auto-demoted by decay,
    items due for review, and reaffirm anomalies (H4 — quarantine is not silent)."""
    from milyonus.config.loader import load_config

    cfg = load_config()
    store = MemoryStore()
    now = time.time()

    demoted = [
        m
        for m in store.by_state("pending", limit=None)
        if m.reaffirm_count > 0 or m.last_reaffirmed_at is not None
    ]
    due = [m for m in store.active(limit=None) if m.review_at is not None and m.review_at <= now]
    anomalous = [
        m for m in store.active(limit=None) if m.reaffirm_count >= cfg.memory.reaffirm_anomaly_count
    ]

    if not (demoted or due or anomalous):
        console.print(f"[dim]{GLYPH} nothing needs review — the boundary is quiet.[/]")
        raise typer.Exit()

    if demoted:
        console.print(f"[bold {PALETTE['quarantine']}]{GLYPH} Auto-demoted (trust decayed):[/]")
        for m in demoted:
            console.print(f"  [{m.trust_tier}] {m.content}  [dim]{m.id}[/]")
    if due:
        console.print(f"[bold {PALETTE['warn']}]{GLYPH} Due for review:[/]")
        for m in due:
            console.print(f"  [{m.trust_tier}] {m.content}  [dim]{m.id}[/]")
    if anomalous:
        console.print(
            f"[bold {PALETTE['risk']}]{GLYPH} Reaffirm anomalies "
            f"(≥{cfg.memory.reaffirm_anomaly_count}× — possible patient poisoning):[/]"
        )
        for m in anomalous:
            console.print(f"  [{m.trust_tier}] {m.content}  [dim]({m.reaffirm_count}× · {m.id})[/]")


@memory_app.command("stats")
def memory_stats() -> None:
    """Trust-boundary health: tier mix, sensitivity mix, and the false-positive
    recovery rate — how often auto-demoted memory gets reaffirmed back (H4)."""
    from milyonus.config.loader import load_config

    cfg = load_config()
    store = MemoryStore()
    active = store.active(limit=None)
    pending = store.by_state("pending", limit=None)

    tiers: dict[str, int] = {}
    sensitive = 0
    for m in active:
        tiers[m.trust_tier] = tiers.get(m.trust_tier, 0) + 1
        if m.sensitivity == "sensitive":
            sensitive += 1

    # Demotions and reaffirm-recoveries from the ledger → false-positive rate.
    demotions = recoveries = 0
    for e in store.ledger_chain():
        if e["action"] == "demote":
            demotions += 1
        elif e["action"] == "reaffirm":
            recoveries += 1
    fp_rate = (recoveries / demotions) if demotions else 0.0

    console.print(f"[bold {PALETTE['cyan_400']}]{GLYPH} Memory trust health[/]")
    console.print(f"  active     : {len(active)} ({sensitive} sensitive)")
    console.print(f"  quarantine : {len(pending)}")
    console.print("  tiers      : " + ", ".join(f"{k}={v}" for k, v in sorted(tiers.items())))
    console.print(f"  demotions  : {demotions}  ·  reaffirm-recoveries: {recoveries}")
    color = PALETTE["risk"] if fp_rate >= cfg.memory.false_positive_warn_rate else PALETTE["ok"]
    console.print(f"  FP recovery: [{color}]{fp_rate:.0%}[/]  (reaffirmed-back / demoted)")
    if fp_rate >= cfg.memory.false_positive_warn_rate:
        console.print(
            f"  [{PALETTE['warn']}]↑ high recovery rate — decay may be too aggressive; "
            "consider raising review windows.[/]"
        )
