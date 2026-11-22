"""FR-420, #1550 (c) — `blob_gc_delete_unreferenced`, the only DELETE path on `blobs` (slice 3b).

The application role holds no `DELETE` on `blobs` and runs the collector's one statement through an
owner-owned `SECURITY DEFINER` function. Against real PostgreSQL, as the application's login role
(the `database` fixture): the privileges that matter are the ones that role actually holds.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from backend.tests.conftest_db import seed_as_owner
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BlobRow, ScoringTraceRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import blobs
from app.platform.blobs import BLOB_OWNERS, BlobOwner, BlobStore, blob_key, split_gc_rows
from model_schema import Principal, new_uuid7

_SIGNATURE = "public.blob_gc_delete_unreferenced(timestamptz)"
_CALL = text("SELECT deleted_sha256, deleted_bytes FROM blob_gc_delete_unreferenced(:cutoff)")


async def _age(digest: str, days: int) -> None:
    async def _backdate(session: AsyncSession) -> None:
        await session.execute(
            update(BlobRow)
            .where(BlobRow.sha256 == digest)
            .values(created_at=datetime.now(UTC) - timedelta(days=days))
        )

    await seed_as_owner(_backdate)


async def _aged_unreferenced_blob(
    database: Database, blob_store: BlobStore, *, days: int = 60
) -> str:
    async with database.unit_of_work() as session:
        ref = await blob_store.put(session, f"gc-function {new_uuid7()}".encode(), "text/plain")
    async with database.unit_of_work() as session:
        assert await blobs.release(session, ref.sha256) == 0
    await _age(ref.sha256, days)
    return ref.sha256


async def _counted_blob(database: Database, blob_store: BlobStore, *, days: int) -> str:
    """A blob holding the reference its `put` took (count 1), `days` old, that no place names."""
    async with database.unit_of_work() as session:
        ref = await blob_store.put(session, f"gc-counted {new_uuid7()}".encode(), "text/plain")
    await _age(ref.sha256, days)
    return ref.sha256


async def _object_exists(blob_store: BlobStore, digest: str) -> bool:
    return await asyncio.to_thread(blob_store._object_exists, blob_key(digest))


async def _collect(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> blobs.GarbageCollectionReport:
    return await blob_store.collect_garbage(
        database, actor=principal, workspace_id=workspace_id, dry_run=False, grace_days=30
    )


@pytest.mark.req("FR-420")
async def test_a_counted_blob_that_no_place_names_is_held_and_the_rest_of_the_run_collects(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """An aged blob with a count above zero that no owner place, edge or pin names is held: the
    function never collects it, and collects an unreferenced blob beside it in the same run. The
    run then ends with `BLOB_GC_UNNAMED_BLOB`, whose detail lists the held digests and no other.
    This test does not use `no_leftover_unnamed_blobs`: it asserts membership, so a blob an
    earlier test left is held as well and changes nothing here."""
    held = await _counted_blob(database, blob_store, days=60)
    deletable = await _aged_unreferenced_blob(database, blob_store)
    with pytest.raises(PlatformError) as raised:
        await _collect(database, blob_store, workspace_id, principal)
    assert raised.value.code == "BLOB_GC_UNNAMED_BLOB"
    async with database.session() as session:
        assert await session.get(BlobRow, deletable) is None
        assert await session.get(BlobRow, held) is not None
    assert held in raised.value.detail
    assert deletable not in raised.value.detail
    # The object, not only the row: the held blob's object is still in the blob store after the
    # run, and the collected blob's object is gone.
    assert await _object_exists(blob_store, held)
    assert not await _object_exists(blob_store, deletable)


@pytest.mark.req("FR-420")
def test_split_gc_rows_reads_a_null_byte_count_as_held() -> None:
    """A row whose byte count is null is a held blob; a row with a byte count is a deleted one."""
    deleted, held = split_gc_rows([("a" * 64, 7), ("b" * 64, None), ("c" * 64, 0)])
    assert deleted == [("a" * 64, 7), ("c" * 64, 0)]
    assert held == ["b" * 64]
    assert split_gc_rows([]) == ([], [])


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_counted_blob_a_place_names_does_not_refuse_the_run(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """The positive control: a counted blob that a trace row names is no refusal, and the run
    deletes the unreferenced blob beside it."""
    named = await _counted_blob(database, blob_store, days=60)
    async with database.unit_of_work() as session:
        session.add(
            ScoringTraceRow(
                workspace_id=workspace_id,
                quote_id=f"quote-{new_uuid7()}",
                rating_version_ref="rating_version:motor-gb@3",
                bundle_hash="sha256:" + "0" * 64,
                sample_reason="rate",
                blob_sha256=named,
                status="complete",
            )
        )
    deletable = await _aged_unreferenced_blob(database, blob_store)
    report = await _collect(database, blob_store, workspace_id, principal)
    assert deletable in report.deleted
    async with database.session() as session:
        assert await session.get(BlobRow, named) is not None


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_counted_blob_younger_than_the_cutoff_is_outside_the_check(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """A blob between its `put` and the row that names it is younger than the cutoff, so it is
    not a refusal."""
    young = await _counted_blob(database, blob_store, days=0)
    await _collect(database, blob_store, workspace_id, principal)
    async with database.session() as session:
        assert await session.get(BlobRow, young) is not None


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_cutoff_inside_the_one_day_floor_is_refused_and_deletes_nothing(
    database: Database, blob_store: BlobStore
) -> None:
    """F3. The floor is in the function, so `now()` from the login role deletes nothing."""
    digest = await _aged_unreferenced_blob(database, blob_store)

    with pytest.raises(DBAPIError, match="BLOB_GC_CUTOFF_TOO_RECENT"):
        async with database.unit_of_work() as session:
            await session.execute(_CALL, {"cutoff": datetime.now(UTC)})

    async with database.session() as session:
        assert await session.get(BlobRow, digest) is not None


@pytest.mark.req("FR-420")
async def test_the_function_is_owned_pinned_and_executable_by_the_application_role_only(
    database: Database,
) -> None:
    """F4 and the definer hardening, read from the catalogue as the login role."""
    async with database.session() as session:
        facts = (
            await session.execute(
                text(
                    "SELECT p.prosecdef AS secdef, p.proconfig::text[] AS config, "
                    "p.proowner = (SELECT relowner FROM pg_class WHERE oid = 'blobs'::regclass) "
                    "  AS owned_by_the_table_owner, "
                    "EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = 0) "
                    "  AS public_can_execute, "
                    "has_function_privilege('gip_app', p.oid, 'EXECUTE') AS app_can_execute, "
                    "has_table_privilege('gip_app', 'blobs', 'DELETE') AS app_can_delete, "
                    "has_schema_privilege('gip_app', 'public', 'CREATE') AS app_can_create "
                    "FROM pg_proc p WHERE p.oid = to_regprocedure(:sig)"
                ),
                {"sig": _SIGNATURE},
            )
        ).one()

    assert facts.secdef is True
    assert list(facts.config) == ["search_path=pg_catalog, public, pg_temp"]
    assert facts.owned_by_the_table_owner is True
    assert facts.public_can_execute is False  # PostgreSQL grants PUBLIC EXECUTE by default
    assert facts.app_can_execute is True
    assert facts.app_can_delete is False
    # A pinned search_path that includes a schema the caller can write to is not pinned.
    assert facts.app_can_create is False


@pytest.mark.req("FR-420")
async def test_the_function_body_has_no_dynamic_sql_and_one_parameter(database: Database) -> None:
    """Condition (i): no dynamic SQL, no caller-supplied identifier; the only parameter is the
    cutoff. Red against a body that builds SQL with `EXECUTE format(...)`."""
    async with database.session() as session:
        row = (
            await session.execute(
                text(
                    "SELECT p.prosrc, p.pronargs FROM pg_proc p WHERE p.oid = to_regprocedure(:sig)"
                ),
                {"sig": _SIGNATURE},
            )
        ).one()
    body = row.prosrc.upper()
    assert row.pronargs == 1
    assert "EXECUTE " not in body
    assert "FORMAT(" not in body
    assert "QUOTE_IDENT" not in body


def _normalised(sql: str) -> str:
    return " ".join(sql.split())


async def _function_body(database: Database) -> str:
    async with database.session() as session:
        return str(
            (
                await session.execute(
                    text("SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(:sig)"),
                    {"sig": _SIGNATURE},
                )
            ).scalar_one()
        )


@pytest.mark.req("FR-420")
async def test_the_function_body_is_the_collectors_specification(database: Database) -> None:
    """The drift test. The function's `prosrc` contains each statement of
    `render_gc_function_statements()` (whitespace-normalised), so the owner list in the code and
    the one frozen in the migration cannot diverge: a `BlobOwner` added without a migration that
    replaces the function makes this fail, and the function would otherwise go on deleting blobs the
    new owner names."""
    body = _normalised(await _function_body(database))
    for statement in blobs.GC_FUNCTION_STATEMENTS:
        assert _normalised(statement) in body


@pytest.mark.req("FR-420")
async def test_the_drift_test_sees_a_new_owner(database: Database) -> None:
    """The negative control: a rendering over the owners plus one more is NOT in the body, so the
    test above is red the day `BLOB_OWNERS` gains an entry the function does not have."""
    extra = BlobOwner("zz.planted", "SELECT sha256 FROM zz_planted")
    planted = blobs.render_gc_function_statements((*BLOB_OWNERS, extra))
    body = _normalised(await _function_body(database))
    assert any(_normalised(statement) not in body for statement in planted)


_DELAY_FUNCTION = (
    "CREATE FUNCTION public.zz_gc_delay() RETURNS trigger LANGUAGE plpgsql AS "
    "$f$ BEGIN PERFORM pg_sleep(2); RETURN OLD; END $f$"
)
_DELAY_TRIGGER = (
    "CREATE TRIGGER zz_gc_delay BEFORE DELETE ON blobs FOR EACH ROW "
    "EXECUTE FUNCTION public.zz_gc_delay()"
)


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_an_owner_row_committed_while_the_delete_runs_rolls_the_run_back(
    database: Database,
    owner_database: Database,
    blob_store: BlobStore,
    workspace_id,
    principal: Principal,
) -> None:
    """#1855 (iv), the third statement. An owner row that took NO reference commits while the
    function's `DELETE` is running: the `DELETE`'s snapshot was taken before it, so it is not seen
    there (3a's collector then deleted the row and the object, probed). A `BEFORE DELETE` trigger
    that sleeps 2 s per row, created here as the owner and dropped after, holds the `DELETE` open
    so the interleaving is deterministic. The third statement looks again with a fresh snapshot,
    sees the owner row, and the run rolls back: nothing is deleted, `BLOB_GC_OWNER_APPEARED`."""
    digest = await _aged_unreferenced_blob(database, blob_store, days=400)
    async with owner_database.engine.begin() as connection:
        await connection.execute(text(_DELAY_FUNCTION))
        await connection.execute(text(_DELAY_TRIGGER))
    try:
        collector = asyncio.create_task(
            blob_store.collect_garbage(
                database, actor=principal, workspace_id=workspace_id, dry_run=False, grace_days=300
            )
        )
        asleep = False
        for _ in range(300):
            async with owner_database.session() as session:
                asleep = bool(
                    (
                        await session.execute(
                            text(
                                "SELECT count(*) FROM pg_stat_activity WHERE "
                                "datname = current_database() AND wait_event = 'PgSleep'"
                            )
                        )
                    ).scalar_one()
                )
            if asleep:
                break
            await asyncio.sleep(0.02)
        assert asleep, "the DELETE never reached the planted delay"
        async with database.unit_of_work() as session:  # the login role may INSERT a trace row
            session.add(
                ScoringTraceRow(
                    workspace_id=new_uuid7(),
                    quote_id=f"quote-{new_uuid7()}",
                    rating_version_ref="rating_version:motor-gb@3",
                    bundle_hash="sha256:" + "0" * 64,
                    sample_reason="rate",
                    blob_sha256=digest,
                    status="complete",
                )
            )  # committed while the DELETE is mid-statement, no reference taken
        with pytest.raises(PlatformError) as raised:
            await collector
    finally:
        async with owner_database.engine.begin() as connection:
            await connection.execute(text("DROP TRIGGER IF EXISTS zz_gc_delay ON blobs"))
            await connection.execute(text("DROP FUNCTION IF EXISTS public.zz_gc_delay()"))

    assert raised.value.code == "BLOB_GC_OWNER_APPEARED"
    async with database.session() as session:
        assert await session.get(BlobRow, digest) is not None  # the delete was rolled back


_PLANTED_BODY = "BEGIN RETURN QUERY SELECT 'x'::text, 1::bigint WHERE false; END"


async def _definer_refusal(owner_database: Database, *plant: str) -> str:
    """Apply each statement of `plant` as the owner, one execute each (asyncpg takes one statement
    per prepared call), in a transaction that is always rolled back, run the startup check on that
    connection, and return the refusal's message ('' when it did not refuse)."""
    from app.db.immutability import LeastPrivilegeError, assert_definer_functions_pinned

    async with owner_database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            for statement in plant:
                await connection.execute(text(statement))
            try:
                await assert_definer_functions_pinned(connection)
            except LeastPrivilegeError as exc:
                return str(exc)
            return ""
        finally:
            await transaction.rollback()


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_a_replaced_definer_body_naming_the_migration(
    owner_database: Database,
) -> None:
    """Condition (iii): a function whose body was replaced is a refusal to start, and the message
    names the migration that owns it."""
    message = await _definer_refusal(
        owner_database,
        "CREATE OR REPLACE FUNCTION public.blob_gc_delete_unreferenced(p_cutoff timestamptz) "
        "RETURNS TABLE (deleted_sha256 text, deleted_bytes bigint) LANGUAGE plpgsql "
        "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp "
        f"AS $fn${_PLANTED_BODY}$fn$",
    )
    assert "d5b9f20c8a14_blob_gc_definer_function" in message
    assert "not the pinned one" in message


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_a_changed_search_path(owner_database: Database) -> None:
    message = await _definer_refusal(
        owner_database,
        "ALTER FUNCTION public.blob_gc_delete_unreferenced(timestamptz) SET search_path = public",
    )
    assert "search_path" in message
    assert "d5b9f20c8a14_blob_gc_definer_function" in message


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_an_unpinned_definer_function(
    owner_database: Database,
) -> None:
    message = await _definer_refusal(
        owner_database,
        "CREATE FUNCTION public.zz_unpinned_definer() RETURNS integer LANGUAGE sql "
        "SECURITY DEFINER AS $f$ SELECT 1 $f$",
    )
    assert "zz_unpinned_definer" in message
    assert "no migration pinned" in message


_FN = "public.blob_gc_delete_unreferenced(timestamptz)"


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_a_function_whose_execute_is_open_to_everyone(
    owner_database: Database,
) -> None:
    message = await _definer_refusal(owner_database, f"GRANT EXECUTE ON FUNCTION {_FN} TO PUBLIC")
    assert "privileges" in message
    assert "d5b9f20c8a14_blob_gc_definer_function" in message


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_a_function_not_owned_by_the_table_owner(
    owner_database: Database,
) -> None:
    message = await _definer_refusal(owner_database, f"ALTER FUNCTION {_FN} OWNER TO gip_app")
    assert "owned by" in message
    assert "d5b9f20c8a14_blob_gc_definer_function" in message


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_a_second_function_of_the_same_name(
    owner_database: Database,
) -> None:
    """The same body under another argument list is still a second function of the name."""
    message = await _definer_refusal(
        owner_database,
        "CREATE FUNCTION public.blob_gc_delete_unreferenced(p_cutoff timestamptz, p_x integer) "
        "RETURNS TABLE (deleted_sha256 text, deleted_bytes bigint) LANGUAGE plpgsql "
        "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp "
        f"AS $fn${_PLANTED_BODY}$fn$",
    )
    assert "defined 2 times" in message


@pytest.mark.req("FR-420")
async def test_the_startup_check_refuses_a_definer_function_in_any_other_schema(
    owner_database: Database,
) -> None:
    message = await _definer_refusal(
        owner_database,
        "CREATE SCHEMA zz_other_schema",
        "CREATE FUNCTION zz_other_schema.zz_definer() RETURNS integer LANGUAGE sql "
        "SECURITY DEFINER AS $f$ SELECT 1 $f$",
    )
    assert "zz_other_schema.zz_definer" in message
    assert "no migration pinned" in message


@pytest.mark.req("FR-420")
async def test_a_startup_check_that_cannot_read_the_catalogue_refuses() -> None:
    """A read that fails is a refusal to start, never a pass."""
    from app.db.immutability import LeastPrivilegeError, assert_definer_functions_pinned

    class _Unreadable:
        async def execute(self, *args: object, **kwargs: object) -> object:
            raise PermissionError("permission denied for table pg_proc")

    with pytest.raises(LeastPrivilegeError, match="could not read"):
        await assert_definer_functions_pinned(_Unreadable())  # type: ignore[arg-type]


@pytest.mark.req("FR-420")
async def test_the_startup_check_passes_on_the_migrated_head(owner_database: Database) -> None:
    """The positive control: nothing planted, nothing refused."""
    assert await _definer_refusal(owner_database, "SELECT 1") == ""
