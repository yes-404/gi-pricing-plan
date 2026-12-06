"""FR-420, #1901 — the one-time pin population of migration `d5b9f20c8a14`, run rather than trusted.

The migration pins, once, the blobs that hold a count above zero and that no owner place a query
can read names; a pinned blob is never collected. `populate_pins` is the migration's own step, run
here on planted blobs through the owner (the application role may read `blob_pins` and not write
it): an unowned counted blob is pinned; a counted blob a Job result names, and a counted blob a
`blob_edges` row names, are not; an unowned blob at count 0 is left collectable.

Breakers (each shown red by the window, at its own assertion): delete the INSERT in
`populate_pins` -> the unowned counted blob is not pinned; widen its WHERE to drop the owner
clause -> the Job-named and edge-named blobs are pinned; drop the `ref_count > 0` condition -> the
count-0 blob is pinned.

What the DB test proves: the population's SQL, run through `populate_pins` on planted blobs. What it
does not prove: that the migration's `upgrade()` calls `populate_pins` (the test calls the function
directly, not `upgrade()`, which creates tables the test database already has). That is held apart,
without a database, by `test_upgrade_calls_populate_pins`, a read of the migration's syntax tree.

DB-backed (the population test): Postgres and MinIO. The pins this test adds are removed at its
end, as the owner, so a later test's clean-up of an aged blob finds no pin that stops its row
delete.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest
from backend.tests.blob_fixtures import job_result_owner
from backend.tests.conftest_db import seed_as_owner
from sqlalchemy import text

from app.db.session import Database
from app.platform import blobs
from app.platform.blobs import BlobStore
from model_schema import new_uuid7

REVISION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "d5b9f20c8a14_blob_gc_definer_function.py"
)


def _calls_in_function(source: str, function: str, callee: str) -> bool:
    """Whether the module-level function `function` in `source` calls the bare name `callee`."""
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function:
            return any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == callee
                for n in ast.walk(node)
            )
    return False


@pytest.mark.req("FR-420")
def test_upgrade_calls_populate_pins() -> None:
    """DB-free. The migration's `upgrade()` runs the population the DB test runs by name."""
    planted_without = "def populate_pins(bind):\n    pass\n\ndef upgrade():\n    pass\n"
    planted_with = "def populate_pins(bind):\n    pass\n\ndef upgrade():\n    populate_pins(1)\n"
    assert not _calls_in_function(planted_without, "upgrade", "populate_pins")
    assert _calls_in_function(planted_with, "upgrade", "populate_pins")
    assert _calls_in_function(REVISION.read_text(), "upgrade", "populate_pins"), (
        "upgrade() of the migration does not call populate_pins: the population the DB test "
        "proves is not the one the migration runs"
    )


def _load():
    spec = importlib.util.spec_from_file_location("d5b9f20c8a14", REVISION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _put(database: Database, blob_store: BlobStore, label: bytes) -> str:
    async with database.unit_of_work() as session:
        ref = await blob_store.put(session, label + b" " + str(new_uuid7()).encode(), "text/plain")
    return ref.sha256


async def _pins(database: Database) -> set[str]:
    async with database.session() as session:
        rows = await session.execute(text("SELECT sha256 FROM blob_pins"))
        return {row[0] for row in rows}


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_the_pin_population_pins_only_a_counted_blob_that_no_place_names(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    unowned = await _put(database, blob_store, b"unowned and counted")
    named_by_job = await _put(database, blob_store, b"named by a job result")
    await job_result_owner(database, workspace_id, named_by_job)
    edge_parent = await _put(database, blob_store, b"edge parent, unowned and counted")
    edge_child = await _put(database, blob_store, b"named by an edge")
    async with database.unit_of_work() as session:
        await blobs.record_edges(session, edge_parent, [edge_child])
    count_zero = await _put(database, blob_store, b"unowned and released")
    async with database.unit_of_work() as session:
        await blobs.release(session, count_zero)
    planted = {unowned, named_by_job, edge_parent, edge_child, count_zero}

    before = await _pins(database)
    module = _load()

    async def populate(session) -> tuple[int, int]:
        return await session.run_sync(lambda sync: module.populate_pins(sync.connection()))

    try:
        pinned, _left = await seed_as_owner(populate)
        after = await _pins(database)
        new = after - before
        assert pinned == len(new)
        assert unowned in new, "an unowned counted blob must be pinned"
        assert edge_parent in new, "the parent of an edge is itself unowned and counted"
        assert named_by_job not in new, "a blob a Job result names must not be pinned"
        assert edge_child not in new, "a blob an edge names must not be pinned"
        assert count_zero not in new, "an unowned blob at count 0 stays collectable"
        assert (new & planted) == {unowned, edge_parent}
    finally:
        added = (await _pins(database)) - before

        async def remove(session) -> None:
            for sha in added:
                await session.execute(
                    text("DELETE FROM blob_pins WHERE sha256 = :sha"), {"sha": sha}
                )

        await seed_as_owner(remove)
