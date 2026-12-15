"""Who granted a role assignment, when it was granted, and how long an emergency grant lasts.

ADR-2196 (the decision on #2075), FR-348 and FR-349, each with a sentence added 2026-12-11. The
database holds four things:

- the application's own role cannot supply `created_at` on `role_assignments` or `roles`: it
  holds `INSERT` on named columns only, so the database sets the time of every row it writes;
- it cannot set `seeded` either, nor a role's `builtin`, and holds no `UPDATE` on either table;
- a role's slug matches the slug pattern (`ck_roles_slug_pattern`);
- a row is a seeded row, with no granter and not an emergency grant, or it is not seeded and has
  a granter; never both (`ck_role_assignments_seeded_or_granted`);
- an emergency grant expires after it is created and at most `MAX_BREAK_GLASS_HOURS` after
  (`ck_role_assignments_break_glass_within_eight_hours`), and the application computes its
  expiry in the database, from the same `now()` as `created_at`.

The reconciliation run (FR-2163) reports an assignment with no matching grant event (RA1) and
one that is neither seeded nor has a granter (RA2).

**The connection.** Every test of the application's rights runs on `database`, the connection
the application really uses: the login role, with the application's role in force by
membership, as in production. Each states so by reading `current_user` and `session_user`. A
row the application could not write is set up through `seed_as_owner`, in a fresh workspace.
The upgrade and the round trip run Alembic against a scratch database, as the owner.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import re
import secrets
from collections.abc import AsyncIterator
from datetime import timedelta
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from backend.tests.conftest_db import seed_as_owner
from sqlalchemy import CheckConstraint, event, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import AuditEventRow, RoleAssignmentRow, RoleRow
from app.db.session import Database
from app.platform import rbac, reconcile
from model_schema import ActorKind, Permission, Principal, new_uuid7

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_VERSIONS = _REPO_ROOT / "backend" / "migrations" / "versions"

#: The revision of this decision, and the one it follows.
REVISION = "7ab12bb34b7d"
PREVIOUS_REVISION = "8c908b2e1376"

APP_ROLE = "gip_app"
LOGIN_ROLE = "gip_app_login"

PROVENANCE_CHECK = "ck_role_assignments_seeded_or_granted"
BOUND_CHECK = "ck_role_assignments_break_glass_within_eight_hours"
SLUG_CHECK = "ck_roles_slug_pattern"

#: The columns the application's role holds no `UPDATE` on (the acceptance's addition (ii)).
NO_UPDATE = (
    ("role_assignments", "seeded"),
    ("role_assignments", "created_at"),
    ("role_assignments", "granted_by"),
    ("role_assignments", "break_glass"),
    ("role_assignments", "expires_at"),
    ("roles", "created_at"),
)
#: The columns the application's role holds no `INSERT` on.
NO_INSERT = (
    ("role_assignments", "seeded"),
    ("role_assignments", "created_at"),
    ("roles", "created_at"),
    ("roles", "builtin"),
)


def _sqlstate(refused: DBAPIError) -> str | None:
    return getattr(refused.orig, "sqlstate", None) or getattr(
        getattr(refused.orig, "__cause__", None), "sqlstate", None
    )


def _migration() -> ModuleType:
    """The revision's own module, loaded from its file: its constants are what the checks are."""
    (path,) = _VERSIONS.glob(f"{REVISION}_*.py")
    spec = importlib.util.spec_from_file_location(f"revision_{REVISION}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _is_the_application(connection: AsyncConnection) -> None:
    """The connection is the one the application uses: the login role, not the owner, with the
    application's role in force by membership."""
    identity = (await connection.execute(text("SELECT current_user, session_user"))).one()
    assert tuple(identity) == (LOGIN_ROLE, LOGIN_ROLE), identity
    in_force = await connection.execute(
        text("SELECT pg_has_role(current_user, :role, 'USAGE')"), {"role": APP_ROLE}
    )
    assert in_force.scalar_one() is True


async def _insert_role(
    connection: AsyncConnection | AsyncSession,
    workspace_id: UUID,
    permission: Permission = Permission.MODEL_READ,
    *,
    slug: str | None = None,
    created_at: bool = False,
    builtin: bool | None = None,
) -> UUID:
    """A role naming `id, workspace_id, slug, permissions`, and `created_at` or `builtin` only
    when asked: the application's insert names neither, and the database fills both."""
    role_id = new_uuid7()
    columns = "id, workspace_id, slug, permissions"
    values = ":id, :ws, :slug, CAST(:perms AS jsonb)"
    if created_at:
        columns, values = f"{columns}, created_at", f"{values}, now()"
    if builtin is not None:
        columns, values = f"{columns}, builtin", f"{values}, :builtin"
    await connection.execute(
        text(f"INSERT INTO roles ({columns}) VALUES ({values})"),
        {
            "id": role_id,
            "ws": workspace_id,
            "slug": slug or f"provenance_{secrets.token_hex(4)}",
            "perms": json.dumps([permission.value]),
            **({} if builtin is None else {"builtin": builtin}),
        },
    )
    return role_id


async def _insert_assignment(
    connection: AsyncConnection | AsyncSession,
    *,
    workspace_id: UUID,
    role_id: UUID,
    principal_id: UUID | None = None,
    **columns: Any,
) -> UUID:
    """One workspace-wide assignment naming `columns` and nothing else of the optional ones. An
    SQL expression is passed as `text:<expression>`. Returns its id. `break_glass` is named, false
    unless given, as the application's own insert names it: the column has no server default."""
    assignment_id = new_uuid7()
    values: dict[str, Any] = {
        "id": assignment_id,
        "workspace_id": workspace_id,
        "principal_kind": "user",
        "principal_id": principal_id or new_uuid7(),
        "role_id": role_id,
        "scope_type": "workspace",
        "break_glass": False,
        **columns,
    }
    names = ", ".join(values)
    placeholders = ", ".join(
        value[len("text:") :]
        if isinstance(value, str) and value.startswith("text:")
        else f":{name}"
        for name, value in values.items()
    )
    params = {
        name: value
        for name, value in values.items()
        if not (isinstance(value, str) and value.startswith("text:"))
    }
    await connection.execute(
        text(f"INSERT INTO role_assignments ({names}) VALUES ({placeholders})"), params
    )
    return assignment_id


async def _refused(connection: AsyncConnection, statement: Any) -> str | None:
    """The SQLSTATE `statement(connection)` is refused with, or `None` if it ran."""
    try:
        async with connection.begin_nested():
            await statement(connection)
    except DBAPIError as exc:
        return _sqlstate(exc)
    return None


async def _as_the_application(database: Database, work: Any) -> Any:
    """`work(connection)` on the application's own connection, rolled back."""
    async with database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await _is_the_application(connection)
            return await work(connection)
        finally:
            await transaction.rollback()


# --- the column grant (proof 3) ---------------------------------------------------------------


@pytest.mark.req("FR-348")
async def test_the_application_cannot_supply_created_at(database: Database) -> None:
    """T-G1. On the application's connection, an insert naming `created_at` is refused with
    `42501` on both tables; the same insert without it is the control, and is accepted."""

    async def work(connection: AsyncConnection) -> dict[str, str | None]:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        return {
            "roles": await _refused(
                connection, lambda c: _insert_role(c, workspace, created_at=True)
            ),
            "role_assignments": await _refused(
                connection,
                lambda c: _insert_assignment(
                    c,
                    workspace_id=workspace,
                    role_id=role_id,
                    granted_by=new_uuid7(),
                    created_at="text:now()",
                ),
            ),
            "control": await _refused(
                connection,
                lambda c: _insert_assignment(
                    c, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
                ),
            ),
        }

    assert await _as_the_application(database, work) == {
        "roles": "42501",
        "role_assignments": "42501",
        "control": None,
    }


@pytest.mark.req("FR-348")
@pytest.mark.parametrize("granter", [True, False], ids=["with_a_granter", "without_a_granter"])
async def test_the_application_cannot_set_seeded(database: Database, granter: bool) -> None:
    """T-G2. On the application's connection, an insert naming `seeded` is refused with `42501`,
    with a granter or without: the privilege is checked before any check constraint."""

    async def work(connection: AsyncConnection) -> str | None:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        return await _refused(
            connection,
            lambda c: _insert_assignment(
                c,
                workspace_id=workspace,
                role_id=role_id,
                granted_by=new_uuid7() if granter else None,
                seeded=True,
            ),
        )

    assert await _as_the_application(database, work) == "42501"


@pytest.mark.req("FR-348")
async def test_an_insert_that_names_neither_is_accepted_and_the_database_sets_the_time(
    database: Database,
) -> None:
    """T-G3. The application's insert omitting `created_at` and `seeded` is accepted; the row's
    `created_at` is the transaction's own `now()` and it is not a seeded row."""

    async def work(connection: AsyncConnection) -> tuple[bool, bool]:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        assignment_id = await _insert_assignment(
            connection, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
        )
        row = (
            await connection.execute(
                text("SELECT created_at = now(), seeded FROM role_assignments WHERE id = :id"),
                {"id": assignment_id},
            )
        ).one()
        return bool(row[0]), bool(row[1])

    assert await _as_the_application(database, work) == (True, False)


async def _holder(
    connection: AsyncConnection | AsyncSession, workspace_id: UUID, permission: Permission
) -> Principal:
    """A principal holding `permission` in `workspace_id`, written as the application writes."""
    principal = Principal(kind=ActorKind.USER, id=new_uuid7(), display="provenance")
    role_id = await _insert_role(connection, workspace_id, permission)
    await _insert_assignment(
        connection,
        workspace_id=workspace_id,
        role_id=role_id,
        principal_id=principal.id,
        granted_by=new_uuid7(),
    )
    return principal


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_the_two_writers_name_neither_created_at_nor_seeded(database: Database) -> None:
    """T-G4. The insert `grant_role` and `grant_break_glass` send names neither column: the ORM
    leaves out a column with a server default and no value, which the decision asked a run to
    show. Only the column list is read: `RETURNING` may name either."""
    sent: list[str] = []

    def capture(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO ROLE_ASSIGNMENTS"):
            sent.append(statement)

    workspace = new_uuid7()
    event.listen(database.engine.sync_engine, "before_cursor_execute", capture)
    try:
        async with database.session() as session:
            await _is_the_application(await session.connection())
            manager = await _holder(session, workspace, Permission.ADMIN_MANAGE_ROLES)
            breaker = await _holder(session, workspace, Permission.ADMIN_BREAK_GLASS)
            slug = f"provenance_{secrets.token_hex(4)}"
            await _insert_role(session, workspace, slug=slug)
            sent.clear()
            await rbac.grant_role(
                session,
                workspace_id=workspace,
                granter=manager,
                principal_kind="user",
                principal_id=new_uuid7(),
                role_slug=slug,
            )
            await rbac.grant_break_glass(
                session,
                workspace_id=workspace,
                granter=breaker,
                principal_id=new_uuid7(),
                role_slug=slug,
                reason="provenance",
            )
            await session.rollback()
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", capture)
    assert len(sent) == 2, sent
    for statement in sent:
        columns = statement.split(")", 1)[0]
        assert "INSERT INTO role_assignments (" in statement, statement
        assert "created_at" not in columns, statement
        assert "seeded" not in columns, statement


async def _a_row_of_each_table_written_by_the_owner() -> tuple[UUID, UUID]:
    """A role and a seeded assignment, committed by the owner in a fresh workspace."""

    async def seed(session: AsyncSession) -> tuple[UUID, UUID]:
        workspace = new_uuid7()
        role_id = await _insert_role(session, workspace)
        assignment_id = await _insert_assignment(
            session, workspace_id=workspace, role_id=role_id, seeded=True
        )
        return role_id, assignment_id

    return await seed_as_owner(seed)


@pytest.mark.req("FR-348")
async def test_the_application_cannot_update_the_provenance_columns(database: Database) -> None:
    """T-G6. On the application's connection, an update of `role_assignments.seeded` or
    `created_at`, or of `roles.created_at`, is refused with `42501`. Neither the application's
    role nor its login role holds `UPDATE` on any of the six named columns, nor `INSERT` on
    `created_at` or `seeded`."""
    role_id, assignment_id = await _a_row_of_each_table_written_by_the_owner()

    async def work(connection: AsyncConnection) -> dict[str, Any]:
        updates = {
            "role_assignments.seeded": await _refused(
                connection,
                lambda c: c.execute(
                    text("UPDATE role_assignments SET seeded = false WHERE id = :id"),
                    {"id": assignment_id},
                ),
            ),
            "role_assignments.created_at": await _refused(
                connection,
                lambda c: c.execute(
                    text("UPDATE role_assignments SET created_at = now() WHERE id = :id"),
                    {"id": assignment_id},
                ),
            ),
            "roles.created_at": await _refused(
                connection,
                lambda c: c.execute(
                    text("UPDATE roles SET created_at = now() WHERE id = :id"), {"id": role_id}
                ),
            ),
        }
        held = []
        for role in (APP_ROLE, LOGIN_ROLE):
            for privilege, columns in (("UPDATE", NO_UPDATE), ("INSERT", NO_INSERT)):
                for table, column in columns:
                    holds = await connection.execute(
                        text("SELECT has_column_privilege(:role, :table, :column, :privilege)"),
                        {"role": role, "table": table, "column": column, "privilege": privilege},
                    )
                    if holds.scalar_one():
                        held.append(f"{role} {privilege} {table}.{column}")
        return {"updates": updates, "held": held}

    assert await _as_the_application(database, work) == {
        "updates": {
            "role_assignments.seeded": "42501",
            "role_assignments.created_at": "42501",
            "roles.created_at": "42501",
        },
        "held": [],
    }


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-348")
@pytest.mark.parametrize("builtin", [True, False], ids=["true", "false"])
async def test_the_application_cannot_write_builtin(database: Database, builtin: bool) -> None:
    """T-G7. On the application's connection, a role naming `builtin` is refused with `42501`,
    `true` or `false`: the application cannot write a built-in role (#1494 comment 7634429136,
    point 2)."""

    async def work(connection: AsyncConnection) -> str | None:
        return await _refused(
            connection, lambda c: _insert_role(c, new_uuid7(), builtin=builtin)
        )

    assert await _as_the_application(database, work) == "42501"


@pytest.mark.req("FR-344")
async def test_a_role_naming_neither_builtin_nor_created_at_is_accepted_and_is_not_built_in(
    database: Database,
) -> None:
    """T-G8. The application's role insert names neither column; the database makes it a custom
    role (`builtin` defaults to `false`) and sets its time."""

    async def work(connection: AsyncConnection) -> tuple[bool, bool]:
        role_id = await _insert_role(connection, new_uuid7())
        row = (
            await connection.execute(
                text("SELECT builtin, created_at = now() FROM roles WHERE id = :id"),
                {"id": role_id},
            )
        ).one()
        return bool(row[0]), bool(row[1])

    assert await _as_the_application(database, work) == (False, True)


# --- the provenance check and the bound (proof 2) ----------------------------------------------


@pytest.mark.req("FR-348")
async def test_the_application_cannot_write_an_assignment_with_no_granter(
    database: Database,
) -> None:
    """T-P1. On the application's connection, an assignment with no granter is refused by the
    provenance check (`23514`); the same with a granter is the control."""

    async def work(connection: AsyncConnection) -> tuple[str | None, str | None]:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        return (
            await _refused(
                connection,
                lambda c: _insert_assignment(
                    c, workspace_id=workspace, role_id=role_id, granted_by=None
                ),
            ),
            await _refused(
                connection,
                lambda c: _insert_assignment(
                    c, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
                ),
            ),
        )

    assert await _as_the_application(database, work) == ("23514", None)


async def _owner_attempts(*attempts: dict[str, Any]) -> list[str | None]:
    """Each attempt, an assignment's optional columns, written by the owner in a fresh workspace
    inside its own savepoint; the accepted ones are committed. The SQLSTATE of each, or `None`."""

    async def seed(session: AsyncSession) -> list[str | None]:
        workspace = new_uuid7()
        role_id = await _insert_role(session, workspace)
        outcomes: list[str | None] = []
        for columns in attempts:
            try:
                async with session.begin_nested():
                    await _insert_assignment(
                        session, workspace_id=workspace, role_id=role_id, **columns
                    )
            except DBAPIError as exc:
                outcomes.append(_sqlstate(exc))
            else:
                outcomes.append(None)
        return outcomes

    return await seed_as_owner(seed)


_EMERGENCY = {
    "break_glass": True,
    "reason": "provenance",
    "expires_at": "text:now() + interval '1 hour'",
}


@pytest.mark.req("FR-348")
@pytest.mark.usefixtures("database")
async def test_a_seeded_row_needs_no_granter_and_any_other_row_does() -> None:
    """T-P2. As the owner: a seeded row with no granter is accepted; a row that is not seeded
    and has no granter is refused (`23514`); a row with a granter is accepted; a seeded row with
    a granter is refused (`23514`): a row is one or the other, never both."""
    assert await _owner_attempts(
        {"seeded": True, "granted_by": None},
        {"seeded": False, "granted_by": None},
        {"seeded": False, "granted_by": new_uuid7()},
        {"seeded": True, "granted_by": new_uuid7()},
    ) == [None, "23514", None, "23514"]


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
@pytest.mark.usefixtures("database")
async def test_a_seeded_row_is_never_an_emergency_grant() -> None:
    """T-P3. As the owner: a seeded emergency grant is refused (`23514`), with no granter and with
    one."""
    assert await _owner_attempts(
        {"seeded": True, "granted_by": None, **_EMERGENCY},
        {"seeded": True, "granted_by": new_uuid7(), **_EMERGENCY},
    ) == ["23514", "23514"]


@pytest.mark.req("FR-349")
async def test_the_application_cannot_write_an_emergency_grant_outside_the_bound(
    database: Database,
) -> None:
    """T-B1. On the application's connection, an emergency grant expiring nine hours after its
    creation is refused (`23514`), and so is one expiring at its creation; one expiring an hour
    after is the control."""

    async def work(connection: AsyncConnection) -> list[str | None]:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        outcomes = []
        for expiry in ("now() + interval '9 hours'", "now()", "now() + interval '1 hour'"):
            outcomes.append(
                await _refused(
                    connection,
                    lambda c, expiry=expiry: _insert_assignment(
                        c,
                        workspace_id=workspace,
                        role_id=role_id,
                        granted_by=new_uuid7(),
                        break_glass=True,
                        reason="provenance",
                        expires_at=f"text:{expiry}",
                    ),
                )
            )
        return outcomes

    assert await _as_the_application(database, work) == ["23514", "23514", None]


@pytest.mark.req("FR-349")
async def test_an_emergency_grant_of_the_longest_window_is_accepted_and_lasts_exactly_that(
    database: Database,
) -> None:
    """T-B2. `grant_break_glass` with the longest window, on the application's connection, is
    accepted, and the stored expiry is exactly that many hours after the stored creation: the
    database computes both from one `now()`. An expiry computed by the application's clock is
    later than the transaction's start, and the bound refuses it."""
    workspace = new_uuid7()
    async with database.session() as session:
        await _is_the_application(await session.connection())
        breaker = await _holder(session, workspace, Permission.ADMIN_BREAK_GLASS)
        slug = f"provenance_{secrets.token_hex(4)}"
        await _insert_role(session, workspace, slug=slug)
        assignment = await rbac.grant_break_glass(
            session,
            workspace_id=workspace,
            granter=breaker,
            principal_id=new_uuid7(),
            role_slug=slug,
            reason="provenance",
            hours=rbac.MAX_BREAK_GLASS_HOURS,
        )
        window = (
            await session.execute(
                text("SELECT expires_at - created_at FROM role_assignments WHERE id = :id"),
                {"id": assignment.id},
            )
        ).scalar_one()
        await session.rollback()
    assert window == timedelta(hours=rbac.MAX_BREAK_GLASS_HOURS)


@pytest.mark.req("FR-349")
@pytest.mark.usefixtures("database")
async def test_the_bound_is_the_applications_own_longest_window() -> None:
    """T-B3. As the owner, who may set `created_at`: an emergency grant of exactly
    `MAX_BREAK_GLASS_HOURS` is accepted, and one a microsecond longer is refused. The database's
    bound and the application's constant cannot drift apart."""
    hours = rbac.MAX_BREAK_GLASS_HOURS
    base = {"granted_by": new_uuid7(), "break_glass": True, "reason": "provenance"}
    assert await _owner_attempts(
        {
            **base,
            "created_at": "text:now()",
            "expires_at": f"text:now() + interval '{hours} hours'",
        },
        {
            **base,
            "created_at": "text:now()",
            "expires_at": f"text:now() + interval '{hours} hours 1 microsecond'",
        },
    ) == [None, "23514"]


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
@pytest.mark.usefixtures("database")
async def test_each_check_and_its_upgrade_count_are_one_expression() -> None:
    """Each check the database holds is its revision's constant, and the upgrade's count of the
    rows it refuses is built from that same constant (the lead's condition 3, 2026-12-11).

    The stored definition is compared with the constant as PostgreSQL normalises it: the
    constant is added to a temporary copy of the table and both definitions are read back."""
    migration = _migration()
    constants = {
        PROVENANCE_CHECK: ("role_assignments", migration.PROVENANCE),
        BOUND_CHECK: ("role_assignments", migration.BOUND),
        SLUG_CHECK: ("roles", migration.SLUG),
    }

    async def read(session: AsyncSession) -> dict[str, tuple[str, str]]:
        for table in ("role_assignments", "roles"):
            await session.execute(
                text(f"CREATE TEMPORARY TABLE probe_{table} (LIKE {table}) ON COMMIT DROP")
            )
        found = {}
        for name, (table, expression) in constants.items():
            await session.execute(
                text(
                    f"ALTER TABLE probe_{table} ADD CONSTRAINT probe_{name[:40]} "
                    f"CHECK ({expression})"
                )
            )
            stored, probed = (
                await session.execute(
                    text(
                        "SELECT "
                        "(SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        " WHERE conname = :name AND conrelid = CAST(:table AS regclass)), "
                        "(SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        " WHERE conname = :probe AND conrelid = CAST(:probe_table AS regclass))"
                    ),
                    {
                        "name": name,
                        "table": table,
                        "probe": f"probe_{name[:40]}",
                        "probe_table": f"probe_{table}",
                    },
                )
            ).one()
            found[name] = (stored, probed)
        return found

    for name, (stored, probed) in (await seed_as_owner(read)).items():
        assert stored is not None, name
        assert stored == probed, (name, stored, probed)

    statements = [statement for statement, _rule in migration._PRECOUNTS]
    assert statements == [
        "SELECT count(*) FROM role_assignments WHERE NOT ("
        + migration.PROVENANCE.replace("seeded", migration.SEEDED_BY_BACKFILL)
        + ")",
        f"SELECT count(*) FROM role_assignments WHERE NOT ({migration.BOUND})",
        f"SELECT count(*) FROM roles WHERE NOT ({migration.SLUG})",
    ]
    # The pre-count puts the backfill's expression for each `seeded`, a whole word every time.
    marks = re.findall(r"\bseeded\b", migration.PROVENANCE)
    assert migration.PROVENANCE.count("seeded") == len(marks) == 2


# --- the upgrade (proof 1), on a scratch database ----------------------------------------------


@pytest_asyncio.fixture
async def scratch_database(owner_database: Database) -> AsyncIterator[str]:
    """A fresh, empty database, dropped afterwards. Yields its URL with the owner's credentials
    (`CREATE DATABASE` is DDL)."""
    admin_url = owner_database.engine.url
    name = f"gip_scratch_{secrets.token_hex(6)}"
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable at {admin_url.database}: {type(exc).__name__}")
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


async def _as_the_owner(scratch: str, work: Any) -> Any:
    engine = create_async_engine(scratch)
    try:
        async with engine.begin() as connection:
            return await work(connection)
    finally:
        await engine.dispose()


async def _scalar(scratch: str, statement: str) -> Any:
    async def read(connection: AsyncConnection) -> Any:
        return (await connection.execute(text(statement))).scalar_one()

    return await _as_the_owner(scratch, read)


async def _state(scratch: str) -> dict[str, Any]:
    """The revision's footprint: its two checks, `seeded`, and `gip_app`'s INSERT and UPDATE
    rights on both tables, table-level and on the two left-out columns."""

    async def read(connection: AsyncConnection) -> dict[str, Any]:
        checks = set(
            (
                await connection.execute(
                    text("SELECT conname FROM pg_constraint WHERE conname = ANY(:names)"),
                    {"names": [PROVENANCE_CHECK, BOUND_CHECK, SLUG_CHECK]},
                )
            ).scalars()
        )
        seeded = (
            await connection.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = 'role_assignments' AND column_name = 'seeded'"
                )
            )
        ).scalar_one()
        rights = {}
        for table in ("roles", "role_assignments"):
            for privilege in ("INSERT", "UPDATE"):
                rights[f"{table} {privilege}"] = (
                    await connection.execute(
                        text("SELECT has_table_privilege(:role, :table, :privilege)"),
                        {"role": APP_ROLE, "table": table, "privilege": privilege},
                    )
                ).scalar_one()
            rights[f"{table}.id INSERT"] = (
                await connection.execute(
                    text("SELECT has_column_privilege(:role, :table, 'id', 'INSERT')"),
                    {"role": APP_ROLE, "table": table},
                )
            ).scalar_one()
            rights[f"{table}.created_at INSERT"] = (
                await connection.execute(
                    text("SELECT has_column_privilege(:role, :table, 'created_at', 'INSERT')"),
                    {"role": APP_ROLE, "table": table},
                )
            ).scalar_one()
        rights["roles.builtin INSERT"] = (
            await connection.execute(
                text("SELECT has_column_privilege(:role, 'roles', 'builtin', 'INSERT')"),
                {"role": APP_ROLE},
            )
        ).scalar_one()
        builtin_default = (
            await connection.execute(
                text(
                    "SELECT column_default FROM information_schema.columns "
                    "WHERE table_name = 'roles' AND column_name = 'builtin'"
                )
            )
        ).scalar_one()
        return {
            "checks": checks,
            "seeded": bool(seeded),
            "builtin_default": builtin_default,
            "rights": rights,
        }

    state: dict[str, Any] = await _as_the_owner(scratch, read)
    return state


_BEFORE = {
    "checks": set(),
    "seeded": False,
    "builtin_default": None,
    "rights": {
        "roles.builtin INSERT": True,
        "roles INSERT": True,
        "roles UPDATE": False,
        "roles.id INSERT": True,
        "roles.created_at INSERT": True,
        "role_assignments INSERT": True,
        "role_assignments UPDATE": False,
        "role_assignments.id INSERT": True,
        "role_assignments.created_at INSERT": True,
    },
}
_AFTER = {
    "checks": {PROVENANCE_CHECK, BOUND_CHECK, SLUG_CHECK},
    "seeded": True,
    "builtin_default": "false",
    "rights": {
        "roles.builtin INSERT": False,
        "roles INSERT": False,
        "roles UPDATE": False,
        "roles.id INSERT": True,
        "roles.created_at INSERT": False,
        "role_assignments INSERT": False,
        "role_assignments UPDATE": False,
        "role_assignments.id INSERT": True,
        "role_assignments.created_at INSERT": False,
    },
}


async def _at_the_previous_revision_with(scratch: str, **columns: Any) -> UUID:
    """The scratch database at the previous revision, holding one assignment the owner wrote."""
    cfg = _alembic_config()
    await _alembic(command.upgrade, cfg, PREVIOUS_REVISION)

    async def write(connection: AsyncConnection) -> UUID:
        workspace = new_uuid7()
        # The previous revision gives `builtin` no server default: the owner names it.
        role_id = await _insert_role(connection, workspace, builtin=False)
        return await _insert_assignment(
            connection, workspace_id=workspace, role_id=role_id, **columns
        )

    assignment_id: UUID = await _as_the_owner(scratch, write)
    return assignment_id


async def _upgrade_refused(scratch: str) -> str:
    try:
        await _alembic(command.upgrade, _alembic_config(), REVISION)
    except Exception as exc:
        return str(exc)
    return "the upgrade ran"


@pytest.mark.req("FR-2163")
async def test_the_upgrade_names_each_row_it_marks_seeded_a_seed_row_and_a_direct_row_alike(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """At the previous revision the owner writes, in one workspace, a row as the seed writes it
    (a built-in role, no granter) and two rows written directly (a custom role, no granter), with
    the same role and principal, one workspace-wide and one scoped to a dataset; in a second
    workspace, 51 rows with no granter. The upgrade cannot tell the seed's row from the direct
    ones: it marks every one seeded. It prints, per workspace, the count it marked and each row's
    assignment id, role, principal and scope; over 50 rows it prints the first 50 and says so.
    The two direct rows differ only by their id and scope, and the list tells them apart."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    await _alembic(command.upgrade, _alembic_config(), PREVIOUS_REVISION)
    one, many = sorted([new_uuid7(), new_uuid7()], key=str)
    seed_principal, direct_principal = new_uuid7(), new_uuid7()

    dataset = new_uuid7()

    def line(assignment: UUID, role: UUID, principal: UUID, scope: str) -> str:
        return f"  assignment {assignment} role {role} principal {principal} scope {scope}"

    async def write(connection: AsyncConnection) -> tuple[list[str], list[str]]:
        seed_role = await _insert_role(connection, one, slug="approver", builtin=True)
        direct_role = await _insert_role(connection, one, builtin=False)
        seed_row = await _insert_assignment(
            connection, workspace_id=one, role_id=seed_role, principal_id=seed_principal
        )
        direct_wide = await _insert_assignment(
            connection, workspace_id=one, role_id=direct_role, principal_id=direct_principal
        )
        direct_scoped = await _insert_assignment(
            connection,
            workspace_id=one,
            role_id=direct_role,
            principal_id=direct_principal,
            scope_type="dataset",
            scope_id=dataset,
        )
        one_lines = [
            line(seed_row, seed_role, seed_principal, "workspace -"),
            line(direct_wide, direct_role, direct_principal, "workspace -"),
            line(direct_scoped, direct_role, direct_principal, f"dataset {dataset}"),
        ]
        role = await _insert_role(connection, many, builtin=False)
        rows = []
        for _ in range(51):
            principal = new_uuid7()
            assignment = await _insert_assignment(
                connection, workspace_id=many, role_id=role, principal_id=principal
            )
            rows.append((str(role), str(principal), str(assignment)))
        many_lines = [line(UUID(a), UUID(r), UUID(p), "workspace -") for r, p, a in sorted(rows)]
        return one_lines, many_lines

    one_lines, many_lines = await _as_the_owner(scratch_database, write)
    capsys.readouterr()
    await _alembic(command.upgrade, _alembic_config(), REVISION)
    lines = capsys.readouterr().out.splitlines()

    seeded = "SELECT count(*) FILTER (WHERE seeded) FROM role_assignments"
    assert await _scalar(scratch_database, seeded) == 54
    first = lines.index(f"workspace {one}: 3 row(s) marked seeded")
    assert sorted(lines[first + 1 : first + 4]) == sorted(one_lines), lines
    second = lines.index(f"workspace {many}: 51 row(s) marked seeded; the first 50 are listed")
    listed = lines[second + 1 : second + 52]
    assert listed[:50] == many_lines[:50], lines
    assert not listed[50:] or not listed[50].startswith("  assignment "), lines


@pytest.mark.req("FR-349")
async def test_the_upgrade_refuses_a_database_holding_an_emergency_grant_outside_the_bound(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-U1. At the previous revision the owner writes an emergency grant of nine hours. The
    upgrade fails naming the bound and its count, names nothing of the row, and changes nothing."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    granter = new_uuid7()
    assignment_id = await _at_the_previous_revision_with(
        scratch_database,
        granted_by=granter,
        break_glass=True,
        reason="provenance",
        expires_at="text:now() + interval '9 hours'",
    )
    message = await _upgrade_refused(scratch_database)
    rule = "rule 'an emergency grant expires after it is created and at most 8 hours after'"
    assert f"{rule}: 1 existing row(s) do not hold" in message, message
    # Only the bound refuses the row: the provenance rule, as the migration names it, is absent.
    migration = _migration()
    (provenance_rule,) = [
        name
        for statement, name in migration._PRECOUNTS
        if migration.SEEDED_BY_BACKFILL in statement
    ]
    assert f"rule '{provenance_rule}'" not in message, message
    for identifier in (granter, assignment_id):
        assert str(identifier) not in message, message
    assert (
        await _scalar(scratch_database, "SELECT version_num FROM alembic_version")
        == PREVIOUS_REVISION
    )
    assert await _scalar(scratch_database, "SELECT count(*) FROM role_assignments") == 1
    assert await _state(scratch_database) == _BEFORE


@pytest.mark.req("FR-348")
async def test_the_upgrade_refuses_a_database_holding_an_emergency_grant_with_no_granter(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-U2. At the previous revision the owner writes an emergency grant with no granter. The
    backfill does not mark an emergency grant, so the provenance check would refuse it: the
    upgrade fails naming that rule and its count, and changes nothing."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    await _at_the_previous_revision_with(
        scratch_database,
        granted_by=None,
        break_glass=True,
        reason="provenance",
        expires_at="text:now() + interval '1 hour'",
    )
    message = await _upgrade_refused(scratch_database)
    rule = (
        "rule 'a role assignment is a seeded row with no granter that is not a"
        "n emergency grant, or is not seeded and has a granter'"
    )
    assert f"{rule}: 1 existing row(s) do not hold" in message, message
    assert "at most 8 hours" not in message, message
    assert (
        await _scalar(scratch_database, "SELECT version_num FROM alembic_version")
        == PREVIOUS_REVISION
    )
    assert await _state(scratch_database) == _BEFORE


@pytest.mark.req("FR-348")
async def test_the_upgrade_marks_an_existing_row_with_no_granter_as_seeded(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-U3. At the previous revision the owner writes an ordinary row with no granter, as the
    seed does, and one with a granter. The upgrade runs; the first is a seeded row, the second
    is not."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    seeded = await _at_the_previous_revision_with(scratch_database, granted_by=None)

    async def write(connection: AsyncConnection) -> UUID:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace, builtin=False)
        return await _insert_assignment(
            connection, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
        )

    granted = await _as_the_owner(scratch_database, write)
    await _alembic(command.upgrade, _alembic_config(), REVISION)
    for assignment_id, expected in ((seeded, True), (granted, False)):
        assert (
            await _scalar(
                scratch_database,
                f"SELECT seeded FROM role_assignments WHERE id = '{assignment_id}'",
            )
            is expected
        )
    assert await _state(scratch_database) == _AFTER


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_the_upgrade_and_downgrade_round_trip(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-U4. Upgrade, downgrade, upgrade: at each step the two checks, `seeded` and the
    application's rights are as the revision says. A row written while the revision stood is
    kept by the downgrade."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    await _alembic(command.upgrade, cfg, PREVIOUS_REVISION)
    assert await _state(scratch_database) == _BEFORE

    await _alembic(command.upgrade, cfg, REVISION)
    assert await _state(scratch_database) == _AFTER

    async def write(connection: AsyncConnection) -> None:
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        await _insert_assignment(
            connection, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
        )

    await _as_the_owner(scratch_database, write)
    await _alembic(command.downgrade, cfg, PREVIOUS_REVISION)
    assert await _state(scratch_database) == _BEFORE
    assert await _scalar(scratch_database, "SELECT count(*) FROM role_assignments") == 1

    await _alembic(command.upgrade, cfg, REVISION)
    assert await _state(scratch_database) == _AFTER


# --- the reconciliation (proof 4) --------------------------------------------------------------


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_each_grant_event_names_its_assignment(database: Database) -> None:
    """T-D4. The events `grant_role` and `grant_break_glass` write carry the stored row's id."""
    workspace = new_uuid7()
    async with database.session() as session:
        await _is_the_application(await session.connection())
        manager = await _holder(session, workspace, Permission.ADMIN_MANAGE_ROLES)
        breaker = await _holder(session, workspace, Permission.ADMIN_BREAK_GLASS)
        slug = f"provenance_{secrets.token_hex(4)}"
        await _insert_role(session, workspace, slug=slug)
        granted = await rbac.grant_role(
            session,
            workspace_id=workspace,
            granter=manager,
            principal_kind="user",
            principal_id=new_uuid7(),
            role_slug=slug,
        )
        emergency = await rbac.grant_break_glass(
            session,
            workspace_id=workspace,
            granter=breaker,
            principal_id=new_uuid7(),
            role_slug=slug,
            reason="provenance",
        )
        expected = {
            "role_assignment.granted": str(granted.id),
            "break_glass.granted": str(emergency.id),
        }
        named = {
            row.action: (row.after or {}).get("assignment_id")
            for row in (
                await session.execute(
                    select(AuditEventRow).where(AuditEventRow.workspace_id == workspace)
                )
            ).scalars()
        }
        await session.rollback()
    assert named == expected


async def _reconciled(database: Database, workspace: UUID) -> reconcile.WorkspaceReport:
    async with database.session() as session:
        return await reconcile.reconcile(session, workspace)


def _assignment_rules(report: reconcile.WorkspaceReport) -> list[tuple[str, str]]:
    return sorted((m.rule, m.ref) for m in report.mismatches if m.rule.startswith("RA"))


@pytest.mark.req("FR-2163")
async def test_the_run_reports_an_assignment_with_no_grant_event(database: Database) -> None:
    """T-D1 (RA1). The owner writes an assignment with a granter that is not seeded, and no
    event. The run reports it by its id; a seeded row beside it is counted and not reported."""

    async def seed(session: AsyncSession) -> tuple[UUID, UUID]:
        workspace = new_uuid7()
        role_id = await _insert_role(session, workspace)
        await _insert_assignment(session, workspace_id=workspace, role_id=role_id, seeded=True)
        assignment_id = await _insert_assignment(
            session, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
        )
        return workspace, assignment_id

    workspace, assignment_id = await seed_as_owner(seed)
    report = await _reconciled(database, workspace)
    assert _assignment_rules(report) == [("RA1", f"role_assignment:{assignment_id}")]
    assert (report.assignments_checked, report.assignments_seeded) == (2, 1)


@pytest.mark.req("FR-2163")
async def test_the_run_covers_a_workspace_that_only_a_role_assignment_names(
    database: Database,
) -> None:
    """The owner writes a role and an assignment with a granter in a workspace with no
    `workspaces` row, no event and no governed record. The run's workspace ids hold it, as an id
    with no workspace row, and the run reports the assignment (RA1)."""

    async def seed(session: AsyncSession) -> tuple[UUID, UUID]:
        workspace = new_uuid7()
        role_id = await _insert_role(session, workspace)
        assignment_id = await _insert_assignment(
            session, workspace_id=workspace, role_id=role_id, granted_by=new_uuid7()
        )
        return workspace, assignment_id

    workspace, assignment_id = await seed_as_owner(seed)
    async with database.session() as session:
        ids, without_row = await reconcile.workspace_ids(session)
    assert workspace in ids
    assert workspace in without_row
    report = await _reconciled(database, workspace)
    assert _assignment_rules(report) == [("RA1", f"role_assignment:{assignment_id}")]


@pytest.mark.req("FR-2163")
async def test_the_run_finds_no_mismatch_for_the_applications_own_grants(
    database: Database,
) -> None:
    """T-D3, the database control. The two granters hold their roles by seeded rows the owner
    wrote. A role granted through `grant_role` and an emergency grant through
    `grant_break_glass`, committed with their events, reconcile clean, and the two seeded rows
    are counted."""
    slug = f"provenance_{secrets.token_hex(4)}"

    async def seed(session: AsyncSession) -> tuple[UUID, Principal, Principal]:
        workspace = new_uuid7()
        granters = []
        for permission in (Permission.ADMIN_MANAGE_ROLES, Permission.ADMIN_BREAK_GLASS):
            granter = Principal(kind=ActorKind.USER, id=new_uuid7(), display="provenance")
            role_id = await _insert_role(session, workspace, permission)
            await _insert_assignment(
                session,
                workspace_id=workspace,
                role_id=role_id,
                principal_id=granter.id,
                seeded=True,
            )
            granters.append(granter)
        await _insert_role(session, workspace, slug=slug)
        return workspace, granters[0], granters[1]

    workspace, manager, breaker = await seed_as_owner(seed)
    async with database.unit_of_work() as session:
        await rbac.grant_role(
            session,
            workspace_id=workspace,
            granter=manager,
            principal_kind="user",
            principal_id=new_uuid7(),
            role_slug=slug,
        )
        await rbac.grant_break_glass(
            session,
            workspace_id=workspace,
            granter=breaker,
            principal_id=new_uuid7(),
            role_slug=slug,
            reason="provenance",
        )
    report = await _reconciled(database, workspace)
    assert report.chain == "intact"
    assert _assignment_rules(report) == []
    assert (report.assignments_checked, report.assignments_seeded) == (4, 2)


@pytest.mark.req("FR-2163")
async def test_the_run_reports_an_assignment_neither_seeded_nor_granted(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-D2 (RA2). On a scratch database at the revision, the owner drops the provenance check
    (a database written around it) and writes an assignment with no granter and no marker. The
    run reports it."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    await _alembic(command.upgrade, _alembic_config(), REVISION)

    async def write(connection: AsyncConnection) -> tuple[UUID, UUID]:
        await connection.execute(
            text(f"ALTER TABLE role_assignments DROP CONSTRAINT {PROVENANCE_CHECK}")
        )
        workspace = new_uuid7()
        role_id = await _insert_role(connection, workspace)
        return workspace, await _insert_assignment(
            connection, workspace_id=workspace, role_id=role_id, granted_by=None
        )

    workspace, assignment_id = await _as_the_owner(scratch_database, write)
    # The run is the current code's, so the scratch database is brought to the head first:
    # the reconciliation's queries read a later revision's columns (`approval_requests.
    # evidence_ids`, b3e5d81c4a27). This stays right while the revisions after this one touch no
    # `role_assignments` column: none restores the dropped check or writes `role_assignments`.
    await _alembic(command.upgrade, _alembic_config(), "head")
    scratch = Database(Settings(database_url=scratch_database))
    try:
        report = await _reconciled(scratch, workspace)
    finally:
        await scratch.dispose()
    assert ("RA2", f"role_assignment:{assignment_id}") in _assignment_rules(report)


# --- the slug's pattern (#1494 comment 7634429136, point 2) ------------------------------------


@pytest.mark.req("FR-344")
def test_the_slug_pattern_is_one_rule_in_the_migration_the_model_and_the_writer() -> None:
    """The migration's check, the model's declared check and the writer's `re.fullmatch` are one
    pattern: the check anchors the writer's pattern at both ends, and the model declares the
    migration's expression. A drift in any of the three fails here, with no database."""
    migration = _migration()
    assert f"^{rbac.SLUG_PATTERN}$" == migration.SLUG_PATTERN, (
        migration.SLUG_PATTERN,
        rbac.SLUG_PATTERN,
    )
    (declared,) = [
        constraint
        for constraint in RoleRow.__table__.constraints
        if isinstance(constraint, CheckConstraint) and str(constraint.name).endswith("slug_pattern")
    ]
    assert str(declared.sqltext) == migration.SLUG, (str(declared.sqltext), migration.SLUG)


@pytest.mark.req("FR-349")
def test_the_emergency_bound_is_one_number_in_the_migration_the_model_and_the_writer() -> None:
    """The model's declared bound is the migration's expression, and the migration's hours are the
    writer's `rbac.MAX_BREAK_GLASS_HOURS`. A drift in any of the three fails here, with no
    database."""
    migration = _migration()
    assert migration.BOUND_HOURS == rbac.MAX_BREAK_GLASS_HOURS, (
        migration.BOUND_HOURS,
        rbac.MAX_BREAK_GLASS_HOURS,
    )
    (declared,) = [
        constraint
        for constraint in RoleAssignmentRow.__table__.constraints
        if isinstance(constraint, CheckConstraint)
        and str(constraint.name).endswith("break_glass_within_eight_hours")
    ]
    assert str(declared.sqltext) == migration.BOUND, (str(declared.sqltext), migration.BOUND)


@pytest.mark.req("FR-344")
@pytest.mark.usefixtures("database")
async def test_the_database_refuses_a_role_whose_slug_breaks_the_pattern() -> None:
    """T-C1. As the owner, who holds every column: a slug with a trailing newline, an upper-case
    letter, or a single letter is refused by the slug check (`23514`); the built-in slugs are the
    control, and are accepted."""
    bad = ["approver\n", "A_upper", "a"]

    async def seed(session: AsyncSession) -> list[str | None]:
        workspace = new_uuid7()
        outcomes: list[str | None] = []
        for slug in [*bad, "approver", "pricing_actuary"]:
            try:
                async with session.begin_nested():
                    await _insert_role(session, workspace, slug=slug, builtin=False)
            except DBAPIError as exc:
                outcomes.append(_sqlstate(exc))
            else:
                outcomes.append(None)
        return outcomes

    assert await seed_as_owner(seed) == ["23514", "23514", "23514", None, None]


@pytest.mark.req("FR-344")
async def test_the_upgrade_refuses_a_database_holding_a_role_whose_slug_breaks_the_pattern(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-U5. At the previous revision the owner writes a role whose slug breaks the pattern. The
    upgrade fails naming the slug rule and its count, names nothing of the row, and changes
    nothing."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    await _alembic(command.upgrade, _alembic_config(), PREVIOUS_REVISION)

    async def write(connection: AsyncConnection) -> UUID:
        return await _insert_role(connection, new_uuid7(), slug="Not A Slug", builtin=False)

    role_id = await _as_the_owner(scratch_database, write)
    message = await _upgrade_refused(scratch_database)
    rule = (
        "rule 'a role's slug is a lower-case letter, then 1 to 62 lower-case letters, digits or "
        "underscores'"
    )
    assert f"{rule}: 1 existing row(s) do not hold" in message, message
    assert "Not A Slug" not in message, message
    assert str(role_id) not in message, message
    assert (
        await _scalar(scratch_database, "SELECT version_num FROM alembic_version")
        == PREVIOUS_REVISION
    )
    assert await _state(scratch_database) == _BEFORE
