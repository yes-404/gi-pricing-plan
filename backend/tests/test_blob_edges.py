"""FR-420, #1901 — the owner places the collector's function reads beyond the first eleven.

A blob an owner place names survives a run whatever its `ref_count` holds. The function reads, as
owners: the schema's other blob fields a query can read, `blob_edges` (a blob named from inside
another blob's body) and `blob_pins` (the blobs kept for good). Each test below makes the blob's
count read unreferenced, ages the blob, runs the function, and expects the row to stay.

The privileges of the two new tables are the second half: `blob_edges` is `SELECT` and `INSERT`
only, `blob_pins` is `SELECT` only, so what the login role can write there only adds protection.
All run as the login role (the `database` fixture); the pin is seeded as the owner, the only role
that writes one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from backend.tests.conftest_db import seed_as_owner
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BlobEdgeRow, BlobPinRow, BlobRow, TransparencyArtifactRow
from app.db.session import Database
from app.platform import blobs
from app.platform.blobs import BlobStore, record_edges, split_gc_rows
from model_schema import new_uuid7

_CALL = text("SELECT deleted_sha256, deleted_bytes FROM blob_gc_delete_unreferenced(:cutoff)")


async def _put(database: Database, blob_store: BlobStore, label: str) -> str:
    async with database.unit_of_work() as session:
        ref = await blob_store.put(session, f"{label} {new_uuid7()}".encode(), "text/plain")
    return ref.sha256


async def _make_it_look_unreferenced_and_old(database: Database, *digests: str) -> None:
    """The count reads unreferenced and the grace period has passed."""
    async with database.unit_of_work() as session:
        await session.execute(
            update(BlobRow).where(BlobRow.sha256.in_(digests)).values(ref_count=0)
        )

    async def _backdate(session: AsyncSession) -> None:
        await session.execute(
            update(BlobRow)
            .where(BlobRow.sha256.in_(digests))
            .values(created_at=datetime.now(UTC) - timedelta(days=60))
        )

    await seed_as_owner(_backdate)


async def _run(database: Database) -> list[str]:
    async with database.unit_of_work() as session:
        rows = await session.execute(_CALL, {"cutoff": datetime.now(UTC) - timedelta(days=2)})
        deleted, _held = split_gc_rows(rows.all())
        return [sha for sha, _ in deleted]


async def _exists(database: Database, digest: str) -> bool:
    async with database.session() as session:
        return await session.get(BlobRow, digest) is not None


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_blob_a_visible_owner_names_survives_whatever_its_count_holds(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """A transparency artifact's payload names the blob (one of the places listed in #1901)."""
    digest = await _put(database, blob_store, "visible-owner")
    async with database.unit_of_work() as session:
        session.add(
            TransparencyArtifactRow(
                id=new_uuid7(),
                workspace_id=workspace_id,
                model_id=new_uuid7(),
                payload={"shap_summary": {"dependence_blob": {"sha256": digest}}},
            )
        )
    await _make_it_look_unreferenced_and_old(database, digest)

    assert digest not in await _run(database)
    assert await _exists(database, digest)


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_blob_an_edge_names_survives_whatever_its_count_holds(
    database: Database, blob_store: BlobStore
) -> None:
    parent = await _put(database, blob_store, "edge-parent")
    child = await _put(database, blob_store, "edge-child")
    async with database.unit_of_work() as session:
        await record_edges(session, parent, [child])
    await _make_it_look_unreferenced_and_old(database, child)

    assert child not in await _run(database)
    assert await _exists(database, child)


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_blob_a_pin_names_survives_whatever_its_count_holds(
    database: Database, blob_store: BlobStore
) -> None:
    digest = await _put(database, blob_store, "pinned")

    async def _pin(session: AsyncSession) -> None:
        session.add(BlobPinRow(sha256=digest))

    await seed_as_owner(_pin)
    await _make_it_look_unreferenced_and_old(database, digest)

    assert digest not in await _run(database)
    assert await _exists(database, digest)


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_an_edge_goes_with_its_parent_and_the_child_is_then_collectable(
    database: Database, blob_store: BlobStore
) -> None:
    """Nothing names the parent, so a run deletes it and its edges; the child survives that run
    (the edge named it when the statement read the owners) and goes in the next."""
    parent = await _put(database, blob_store, "edge-parent-gone")
    child = await _put(database, blob_store, "edge-child-later")
    async with database.unit_of_work() as session:
        await record_edges(session, parent, [child])
    await _make_it_look_unreferenced_and_old(database, parent, child)

    first = await _run(database)
    assert parent in first
    assert child not in first
    async with database.session() as session:
        remaining = (
            await session.execute(select(BlobEdgeRow).where(BlobEdgeRow.parent_digest == parent))
        ).all()
    assert remaining == []

    assert child in await _run(database)


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_the_application_role_can_add_an_edge_and_cannot_change_or_remove_one(
    database: Database,
) -> None:
    """Held by the catalogue, not by reading the migration: what the login role holds."""
    async with database.session() as session:
        held = {
            (table, privilege): (
                await session.execute(
                    text("SELECT has_table_privilege(current_user, :t, :p)"),
                    {"t": table, "p": privilege},
                )
            ).scalar_one()
            for table in ("blob_edges", "blob_pins")
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        }
    assert held[("blob_edges", "SELECT")] is True
    assert held[("blob_edges", "INSERT")] is True
    for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
        assert held[("blob_edges", privilege)] is False, privilege
    assert held[("blob_pins", "SELECT")] is True
    for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert held[("blob_pins", privilege)] is False, privilege


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_an_edge_is_written_in_the_parents_transaction_and_rolls_back_with_it(
    database: Database, blob_store: BlobStore
) -> None:
    class _RollBackError(Exception):
        pass

    digests: list[str] = []

    async def _put_and_roll_back() -> None:
        async with database.unit_of_work() as session:
            for label in ("rb-p", "rb-c"):
                put = await blob_store.put(session, f"{label} {new_uuid7()}".encode(), "t/p")
                digests.append(put.sha256)
            await record_edges(session, digests[0], [digests[1]])
            raise _RollBackError

    with pytest.raises(_RollBackError):
        await _put_and_roll_back()
    parent, child = digests

    async with database.session() as session:
        assert await session.get(BlobRow, parent) is None
        assert await session.get(BlobRow, child) is None
        edges = (
            await session.execute(select(BlobEdgeRow).where(BlobEdgeRow.parent_digest == parent))
        ).all()
    assert edges == []


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_an_edge_cannot_exist_without_its_parent_row(database: Database) -> None:
    async def _record() -> None:
        async with database.unit_of_work() as session:
            await record_edges(session, "a" * 64, ["b" * 64])

    with pytest.raises(DBAPIError, match=r"foreign key|violates"):
        await _record()


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_recording_the_same_edge_twice_is_idempotent(
    database: Database, blob_store: BlobStore
) -> None:
    parent = await _put(database, blob_store, "edge-twice-p")
    child = await _put(database, blob_store, "edge-twice-c")
    async with database.unit_of_work() as session:
        await record_edges(session, parent, [child, child])
    async with database.unit_of_work() as session:
        await record_edges(session, parent, [child])
    async with database.session() as session:
        count = (
            await session.execute(
                text("SELECT count(*) FROM blob_edges WHERE parent_digest = :p"), {"p": parent}
            )
        ).scalar_one()
    assert count == 1
    assert blobs.record_edges is record_edges


@pytest.mark.req("FR-420")
@pytest.mark.parametrize(
    ("file", "function"),
    [
        ("backend/src/app/platform/rate_tables.py", "build_cells_artifact"),
        ("backend/src/app/worker/scoring_handlers.py", "_score_batch_handler._store_summary"),
    ],
)
def test_each_writer_of_a_manifest_records_its_edges_after_putting_the_parent(
    file: str, function: str
) -> None:
    """The two places that name a blob from inside another blob's body: the diff builder's
    manifest and a score batch's summary. Each calls `record_edges` after its parent's `put`, in
    the same function (so the same unit of work). No database; the rollback and the foreign key are
    held above."""
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).resolve().parents[2] / file).read_text(encoding="utf-8"))
    target = function.split(".")[-1]
    node = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == target
    )
    lines = {"put": [], "record_edges": []}
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            name = (
                call.func.attr
                if isinstance(call.func, ast.Attribute)
                else getattr(call.func, "id", "")
            )
            if name in lines:
                lines[name].append(call.lineno)
    assert lines["record_edges"], f"{function} records no edge"
    assert max(lines["put"]) < min(lines["record_edges"]), "the edge is recorded before the put"
