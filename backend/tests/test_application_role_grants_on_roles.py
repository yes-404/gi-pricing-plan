"""The application's own database role may INSERT into `roles` and `role_assignments` only.

The grants revision `b7e4c2a91d36` made `roles` and `role_assignments` read-only to the application
(the seed wrote them as the owner). The revision under test grants `INSERT` on those two tables
only, so a route that creates a role or assigns one can write its row. It grants no `UPDATE`, no
`DELETE`, no `TRUNCATE`, no `REFERENCES` and no `TRIGGER`; the other three seed-only tables
(`workspaces`, `workspace_members`, `subject_purges`) stay read-only.

Two shapes, as `test_migration_dataset_version_envelope.py` uses: the grant tests run on the test
database as the application's role (each write inside a transaction that is rolled back), and the
round trip runs Alembic against a scratch database.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import secrets
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from backend.tests.conftest_db import test_database_url as _test_database_url
from backend.tests.test_application_role import _APP_ROLE
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.db.session import Database
from model_schema import new_uuid7

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
#: The revision this slice adds, and the one it follows (`main`'s head when it was written).
REVISION = "f6c2d8a41b73"
PREVIOUS_REVISION = "d5b9f20c8a14"

WRITABLE = ("roles", "role_assignments")
READ_ONLY = ("workspaces", "workspace_members", "subject_purges")


def _sqlstate(refused: DBAPIError) -> str | None:
    return getattr(refused.orig, "sqlstate", None) or getattr(
        getattr(refused.orig, "__cause__", None), "sqlstate", None
    )


async def _refused(connection: AsyncConnection, statement: str) -> str | None:
    """The SQLSTATE the statement is refused with, or `None` if it ran. Each attempt runs in a
    savepoint, so one refusal does not abort the transaction the next attempt uses."""
    try:
        async with connection.begin_nested():
            await connection.execute(text(statement))
    except DBAPIError as exc:
        return _sqlstate(exc)
    return None


async def _insert_a_role_and_an_assignment(
    connection: AsyncConnection, *, builtin: bool | None = None
) -> None:
    """`builtin` is named only when given: at head the application holds no INSERT on it and
    the database fills it; at a revision before 7ab12bb34b7d it has no default, so it is named."""
    role_id, workspace_id = new_uuid7(), new_uuid7()
    columns = "id, workspace_id, slug, permissions"
    values = ":id, :ws, :slug, CAST(:perms AS jsonb)"
    if builtin is not None:
        columns, values = f"{columns}, builtin", f"{values}, :builtin"
    await connection.execute(
        text(f"INSERT INTO roles ({columns}) VALUES ({values})"),
        {
            "id": role_id,
            "ws": workspace_id,
            "slug": f"grant_check_{secrets.token_hex(4)}",
            "perms": json.dumps(["model:read"]),
            **({} if builtin is None else {"builtin": builtin}),
        },
    )
    await connection.execute(
        text(
            "INSERT INTO role_assignments "
            "(id, workspace_id, principal_kind, principal_id, role_id, scope_type, break_glass, "
            "granted_by) "
            "VALUES (:id, :ws, 'user', :principal, :role, 'workspace', false, :granter)"
        ),
        {
            "id": new_uuid7(),
            "ws": workspace_id,
            "principal": new_uuid7(),
            "role": role_id,
            "granter": new_uuid7(),
        },
    )


@pytest.mark.req("FR-344")
async def test_the_application_role_can_insert_a_role_and_an_assignment(
    database: Database,
) -> None:
    """T1. Both inserts run as the application's role, and nothing is kept (it is rolled back)."""
    async with database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await _insert_a_role_and_an_assignment(connection)
            counts = [
                (
                    await connection.execute(text(f"SELECT count(*) FROM {table}"))
                ).scalar_one()
                for table in WRITABLE
            ]
        finally:
            await transaction.rollback()
    assert all(count >= 1 for count in counts), counts


@pytest.mark.req("FR-344")
@pytest.mark.parametrize("table", WRITABLE)
@pytest.mark.parametrize(
    "statement",
    ["UPDATE {t} SET {c} = {c} WHERE false", "DELETE FROM {t} WHERE false"],
    ids=["update", "delete"],
)
async def test_the_application_role_cannot_update_or_delete_on_the_two_tables(
    database: Database, table: str, statement: str
) -> None:
    """T2. The privilege check runs before any row is read, so a statement that matches nothing is
    refused all the same: `insufficient_privilege` (42501). The UPDATE names a column its own table
    has: a missing column is refused at parse (42703), which would not test the privilege."""
    column = {"roles": "builtin", "role_assignments": "break_glass"}[table]
    async with database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            assert await _refused(connection, statement.format(t=table, c=column)) == "42501"
        finally:
            await transaction.rollback()


@pytest.mark.req("FR-344")
@pytest.mark.parametrize("privilege", ["UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"])
@pytest.mark.parametrize("table", WRITABLE)
async def test_the_application_role_holds_no_privilege_beyond_select_and_insert(
    database: Database, table: str, privilege: str
) -> None:
    """Q1. The census map names the privileges it lists; a table-level `INSERT` grants none of these
    five, and this says so for the two tables, so a later wider grant is a failing test."""
    async with database.engine.connect() as connection:
        held = (
            await connection.execute(
                text("SELECT has_table_privilege(current_user, :t, :p)"),
                {"t": table, "p": privilege},
            )
        ).scalar_one()
    assert held is False


@pytest.mark.req("FR-344")
@pytest.mark.parametrize("table", READ_ONLY)
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO {t} DEFAULT VALUES",
        "UPDATE {t} SET {c} = {c} WHERE false",
        "DELETE FROM {t} WHERE false",
    ],
    ids=["insert", "update", "delete"],
)
async def test_the_other_three_seed_only_tables_stay_read_only(
    database: Database, table: str, statement: str
) -> None:
    """T3. `workspaces`, `workspace_members` and `subject_purges` are unchanged by the revision."""
    column = {"workspaces": "id", "workspace_members": "user_id", "subject_purges": "id"}[table]
    async with database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            assert await _refused(connection, statement.format(t=table, c=column)) == "42501"
        finally:
            await transaction.rollback()


# --------------------------------------------------------------------------------------
# The round trip, through Alembic, on a scratch database
# --------------------------------------------------------------------------------------


@pytest_asyncio.fixture
async def scratch_database(owner_database: Database) -> AsyncIterator[str]:
    """A throwaway database with no migrations applied, dropped on the way out. Yields its URL
    with the owner's credentials, which come from the owner fixture's own engine."""
    admin_url = owner_database.engine.url  # the owner: CREATE DATABASE is DDL
    name = f"gip_scratch_{secrets.token_hex(6)}"
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"PostgreSQL not reachable at {admin_url.database}: {type(exc).__name__}")

    try:
        yield admin_url.set(database=name).render_as_string(hide_password=False)
    finally:
        async with engine.connect() as conn:
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        await engine.dispose()


def _alembic_config() -> Config:
    cfg = Config(str(_REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO_ROOT / "backend" / "migrations"))
    cfg.set_main_option("prepend_sys_path", str(_REPO_ROOT / "backend" / "src"))
    return cfg


async def _alembic(function: Any, cfg: Config, revision: str) -> None:
    """Off the test's loop: `backend/migrations/env.py` calls `asyncio.run` at import."""
    await asyncio.to_thread(function, cfg, revision)


def _url(scratch: str, *, application: bool) -> str:
    """The scratch database's URL: the owner's (`scratch` itself, as the fixture yields it), or
    the application's own role's on the same database."""
    if not application:
        return scratch
    database = make_url(scratch).database
    application = make_url(_test_database_url()).set(database=database)
    return application.render_as_string(hide_password=False)


async def _privilege(scratch: str, table: str, privilege: str) -> bool:
    """Whether the application's role holds `privilege` on `table` in the scratch database."""
    engine = create_async_engine(_url(scratch, application=False))
    try:
        async with engine.connect() as connection:
            return bool(
                (
                    await connection.execute(
                        text("SELECT has_table_privilege(:role, :t, :p)"),
                        {"role": _APP_ROLE, "t": table, "p": privilege},
                    )
                ).scalar_one()
            )
    finally:
        await engine.dispose()


async def _as_the_application(scratch: str, work: Any) -> Any:
    """Run `work(connection)` as the application's own role on the scratch database, committed."""
    engine = create_async_engine(_url(scratch, application=True))
    try:
        async with engine.begin() as connection:
            return await work(connection)
    finally:
        await engine.dispose()


@pytest.mark.req("FR-344")
async def test_the_upgrade_and_downgrade_round_trip_on_a_scratch_database(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T4. Upgrade gives the application's role `INSERT` on the two tables and nothing else new;
    the downgrade restores `SELECT` only on both; upgrading again gives `INSERT` again."""
    monkeypatch.setenv(
        "GIP_MIGRATION_DATABASE_URL", _url(scratch_database, application=False)
    )
    cfg = _alembic_config()

    await _alembic(command.upgrade, cfg, REVISION)
    for table in WRITABLE:
        assert await _privilege(scratch_database, table, "INSERT") is True, table
        assert await _privilege(scratch_database, table, "UPDATE") is False, table
    for table in READ_ONLY:
        assert await _privilege(scratch_database, table, "INSERT") is False, table

    await _alembic(command.downgrade, cfg, PREVIOUS_REVISION)
    for table in WRITABLE:
        assert await _privilege(scratch_database, table, "INSERT") is False, table
        assert await _privilege(scratch_database, table, "SELECT") is True, table

    await _alembic(command.upgrade, cfg, REVISION)
    for table in WRITABLE:
        assert await _privilege(scratch_database, table, "INSERT") is True, table


@pytest.mark.req("FR-344")
async def test_the_downgrade_keeps_application_written_rows_and_refuses_new_inserts(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that holds a row written by the application's own role in each of the two tables:
    after the downgrade the rows are still there and the application can read them, and it can no
    longer insert."""
    monkeypatch.setenv(
        "GIP_MIGRATION_DATABASE_URL", _url(scratch_database, application=False)
    )
    cfg = _alembic_config()
    await _alembic(command.upgrade, cfg, REVISION)
    await _as_the_application(
        scratch_database, lambda c: _insert_a_role_and_an_assignment(c, builtin=False)
    )

    await _alembic(command.downgrade, cfg, PREVIOUS_REVISION)

    async def read_and_try_to_insert(
        connection: AsyncConnection,
    ) -> tuple[list[int], list[str | None]]:
        counts = [
            (await connection.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()
            for table in WRITABLE
        ]
        refusals = []
        for table in WRITABLE:
            refusals.append(await _refused(connection, f"INSERT INTO {table} DEFAULT VALUES"))
        return counts, refusals

    counts, refusals = await _as_the_application(scratch_database, read_and_try_to_insert)
    assert counts == [1, 1], counts
    assert refusals == ["42501", "42501"], refusals
