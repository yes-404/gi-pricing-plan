"""A role assignment names a role of its own workspace, and is not granted by its own principal
unless it is an emergency grant.

The database holds both rules (FR-345 and FR-348, each with a sentence added 2026-12-07; FR-348
and FR-349 amended the same day):

- a foreign key from `role_assignments (workspace_id, role_id)` to `roles (workspace_id, id)`;
- a check constraint that refuses a row whose `granted_by` equals its `principal_id`, unless the
  row is an emergency grant (`break_glass`).

Every read that joins an assignment to its role also requires the role's workspace to equal the
assignment's: `rbac.effective_permissions`, `rbac.holds_anywhere`, the approval path's
`_roles_of` and the role list of `GET /api/v1/me`.

Three shapes, as `test_application_role_grants_on_roles.py` uses:

- the two refusals, their control and the two emergency grants (one written directly, one
  through `rbac.grant_break_glass`) run on the test database as the application's own role,
  which holds INSERT on both tables, each inside a transaction that is rolled back;
- the four reads run on a scratch database at head with only the foreign key that keeps an
  assignment's role in its own workspace dropped, so a row whose role's workspace differs from
  its own can be written (as the owner) and each read's own filter is what the test sees;
- the upgrade's refusal of such a database, its acceptance of a database holding a self
  emergency grant, and the round trip run Alembic against a scratch database.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from backend.tests.conftest_db import test_blob_bucket as _test_blob_bucket
from backend.tests.conftest_db import test_database_url as _test_database_url
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.api.deps import DEV_PRINCIPAL_HEADER
from app.config import Environment, Settings
from app.db.models import AuditEventRow
from app.db.session import Database
from app.main import create_app
from app.platform import approvals, rbac
from model_schema import ActorKind, Permission, Principal, ScopeType, new_uuid7

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

#: The revision that adds the two rules, and the one it follows.
REVISION = "8c908b2e1376"
PREVIOUS_REVISION = "f6c2d8a41b73"
#: The foreign key that keeps an assignment's role in the assignment's workspace (FR-345).
_WORKSPACE_FOREIGN_KEY = "fk_role_assignments_role_in_workspace"

#: The three constraints the revision adds.
CONSTRAINTS = {
    ("roles", "uq_roles_workspace_id_id"),
    ("role_assignments", "fk_role_assignments_role_in_workspace"),
    ("role_assignments", "ck_role_assignments_not_granted_by_principal"),
}

#: The permission the role under test confers: one no other row of these tests confers.
_PERMISSION = Permission.MODEL_READ

#: The permission of the control role, in the assignment's own workspace: the reads must see it.
_CONTROL = Permission.MODEL_FIT


def _sqlstate(refused: DBAPIError) -> str | None:
    return getattr(refused.orig, "sqlstate", None) or getattr(
        getattr(refused.orig, "__cause__", None), "sqlstate", None
    )


async def _insert_role(
    connection: AsyncConnection, workspace_id: UUID, *, builtin: bool | None = None
) -> UUID:
    """`builtin` is named only when given: at head the application holds no INSERT on it and
    the database fills it; at a revision before 7ab12bb34b7d it has no default, so it is named."""
    role_id = new_uuid7()
    columns = "id, workspace_id, slug, permissions"
    values = ":id, :ws, :slug, CAST(:perms AS jsonb)"
    if builtin is not None:
        columns, values = f"{columns}, builtin", f"{values}, :builtin"
    await connection.execute(
        text(f"INSERT INTO roles ({columns}) VALUES ({values})"),
        {
            "id": role_id,
            "ws": workspace_id,
            "slug": f"workspace_check_{secrets.token_hex(4)}",
            "perms": json.dumps([_PERMISSION.value]),
            **({} if builtin is None else {"builtin": builtin}),
        },
    )
    return role_id


async def _insert_assignment(
    connection: AsyncConnection,
    *,
    workspace_id: UUID,
    principal_id: UUID,
    role_id: UUID,
    granted_by: UUID | None,
    break_glass: bool = False,
) -> UUID:
    """One assignment; an emergency grant (`break_glass`) carries an expiry and a reason, as
    `ck_role_assignments_break_glass_is_time_boxed_and_justified` requires. Returns its id."""
    assignment_id = new_uuid7()
    await connection.execute(
        text(
            "INSERT INTO role_assignments (id, workspace_id, principal_kind, principal_id, "
            "role_id, scope_type, granted_by, break_glass, expires_at, reason) "
            "VALUES (:id, :ws, 'user', :principal, :role, 'workspace', :by, :bg, :expires, "
            ":reason)"
        ),
        {
            "id": assignment_id,
            "ws": workspace_id,
            "principal": principal_id,
            "role": role_id,
            "by": granted_by,
            "bg": break_glass,
            "expires": datetime.now(UTC) + timedelta(hours=1) if break_glass else None,
            "reason": "check" if break_glass else None,
        },
    )
    return assignment_id


async def _refused(connection: AsyncConnection, **assignment: Any) -> str | None:
    """The SQLSTATE the assignment's insert is refused with, or `None` if it ran."""
    try:
        async with connection.begin_nested():
            await _insert_assignment(connection, **assignment)
    except DBAPIError as exc:
        return _sqlstate(exc)
    return None


async def _attempt(
    database: Database, *, same_workspace: bool, self_granted: bool, break_glass: bool = False
) -> str | None:
    """As the application's own role: a role in one workspace, then an assignment naming it, in
    that workspace or in a different one, granted by its own principal or by a different one, as
    an emergency grant or not. Rolled back."""
    role_workspace, principal = new_uuid7(), new_uuid7()
    assignment_workspace = role_workspace if same_workspace else new_uuid7()
    async with database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            role_id = await _insert_role(connection, role_workspace)
            return await _refused(
                connection,
                workspace_id=assignment_workspace,
                principal_id=principal,
                role_id=role_id,
                granted_by=principal if self_granted else new_uuid7(),
                break_glass=break_glass,
            )
        finally:
            await transaction.rollback()


@pytest.mark.req("FR-345")
async def test_an_assignment_naming_a_role_of_a_different_workspace_is_refused(
    database: Database,
) -> None:
    """The foreign key refuses it: `foreign_key_violation` (23503)."""
    assert await _attempt(database, same_workspace=False, self_granted=False) == "23503"


@pytest.mark.req("FR-348")
async def test_an_assignment_granted_by_its_own_principal_is_refused(
    database: Database,
) -> None:
    """It is not an emergency grant, so the check constraint refuses it: `check_violation` (23514).
    FR-348, amended 2026-12-07: the one exception is an emergency grant (FR-349)."""
    assert await _attempt(database, same_workspace=True, self_granted=True) == "23514"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
async def test_an_assignment_of_its_own_workspace_granted_by_another_principal_is_accepted(
    database: Database,
) -> None:
    """The control: the row both rules allow is written."""
    assert await _attempt(database, same_workspace=True, self_granted=False) is None


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_an_emergency_assignment_granted_by_its_own_principal_is_accepted(
    database: Database,
) -> None:
    """FR-348, amended 2026-12-07: the one exception to the self-grant rule is an emergency grant
    (FR-349). The row is written."""
    assert (
        await _attempt(database, same_workspace=True, self_granted=True, break_glass=True) is None
    )


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_a_self_emergency_grant_through_grant_break_glass_is_accepted_and_flagged(
    database: Database, workspace_id: UUID
) -> None:
    """FR-348 and FR-349, amended 2026-12-07: a holder of `admin:break_glass` may grant an
    emergency role to itself. `rbac.grant_break_glass` writes the row, as the application's own
    role, and its audit event is flagged break-glass. Nothing is committed."""
    principal_id = new_uuid7()
    principal = Principal(kind=ActorKind.USER, id=principal_id, display="check")
    target_slug = f"workspace_check_{secrets.token_hex(4)}"
    async with database.session() as session:
        connection = await session.connection()
        for slug, permission in (
            (f"workspace_admin_{secrets.token_hex(4)}", Permission.ADMIN_BREAK_GLASS),
            (target_slug, _PERMISSION),
        ):
            role_id = new_uuid7()
            await connection.execute(
                text(
                    "INSERT INTO roles (id, workspace_id, slug, permissions) "
                    "VALUES (:id, :ws, :slug, CAST(:perms AS jsonb))"
                ),
                {
                    "id": role_id,
                    "ws": workspace_id,
                    "slug": slug,
                    "perms": json.dumps([permission.value]),
                },
            )
            if permission is Permission.ADMIN_BREAK_GLASS:
                await _insert_assignment(
                    connection,
                    workspace_id=workspace_id,
                    principal_id=principal_id,
                    role_id=role_id,
                    granted_by=new_uuid7(),
                )
        assignment = await rbac.grant_break_glass(
            session,
            workspace_id=workspace_id,
            granter=principal,
            principal_id=principal_id,
            role_slug=target_slug,
            reason="check",
        )
        written = (assignment.break_glass, assignment.granted_by, assignment.principal_id)
        afters = [
            event.after or {}
            for event in (
                await session.execute(
                    select(AuditEventRow).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == "break_glass.granted",
                    )
                )
            ).scalars()
        ]
        # Read before the rollback: it expires every row the session loaded.
        await session.rollback()
    assert written == (True, principal_id, principal_id), written
    flagged = [after for after in afters if after.get("principal_id") == str(principal_id)]
    assert len(flagged) == 1, afters
    assert flagged[0]["break_glass"] is True


# --- scratch databases ------------------------------------------------------------------------


@pytest_asyncio.fixture
async def scratch_database(owner_database: Database) -> AsyncIterator[str]:
    """A fresh, empty database, dropped afterwards. Yields its URL with the owner's credentials,
    from `owner_database`'s own engine (the owner: `CREATE DATABASE` is DDL)."""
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


def _application_url(scratch: str) -> str:
    """The application's own role's URL on the scratch database."""
    database = make_url(scratch).database
    application = make_url(_test_database_url()).set(database=database)
    return application.render_as_string(hide_password=False)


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


async def _constraints(scratch: str) -> set[tuple[str, str]]:
    async def read(connection: AsyncConnection) -> set[tuple[str, str]]:
        rows = await connection.execute(
            text(
                "SELECT c.conrelid::regclass::text, c.conname FROM pg_constraint c "
                "WHERE c.conname = ANY(:names)"
            ),
            {"names": [name for _, name in CONSTRAINTS]},
        )
        return {(str(table), str(name)) for table, name in rows}

    found: set[tuple[str, str]] = await _as_the_owner(scratch, read)
    return found


async def _at_head_with_a_role_of_a_different_workspace(
    scratch: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[UUID, UUID, str, str]:
    """Migrate the scratch database to head, drop the one foreign key that keeps an assignment's
    role in its own workspace, then write as the owner: two workspaces, a membership of the
    principal in the second, a role in the first, and an assignment in the second naming that
    role. The control: a second role, in the second workspace, also assigned to the principal
    there. Returns the second workspace, the principal, the first role's slug and the control
    role's slug."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch)
    await _alembic(command.upgrade, _alembic_config(), "head")
    role_workspace, assignment_workspace, principal = new_uuid7(), new_uuid7(), new_uuid7()
    slug = f"workspace_check_{secrets.token_hex(4)}"
    control_slug = f"workspace_control_{secrets.token_hex(4)}"

    async def drop_the_key(connection: AsyncConnection) -> int:
        # Why this one key is dropped: it refuses an assignment whose role is in another
        # workspace, so with it in place no such row can exist and a read's own workspace
        # filter is never exercised. Dropping it, and only it, in this scratch database lets
        # the row be written, so each read below is tested on its own filter, against today's
        # schema and code.
        await connection.execute(
            text(f"ALTER TABLE role_assignments DROP CONSTRAINT {_WORKSPACE_FOREIGN_KEY}")
        )
        left: int = (
            await connection.execute(
                text("SELECT count(*) FROM pg_constraint WHERE conname = :name"),
                {"name": _WORKSPACE_FOREIGN_KEY},
            )
        ).scalar_one()
        return left

    assert await _as_the_owner(scratch, drop_the_key) == 0

    async def write(connection: AsyncConnection) -> None:
        for workspace in (role_workspace, assignment_workspace):
            await connection.execute(
                text("INSERT INTO workspaces (id, slug, name) VALUES (:id, :slug, :name)"),
                {"id": workspace, "slug": f"ws-{workspace.hex}", "name": "check"},
            )
        await connection.execute(
            text(
                "INSERT INTO workspace_members (id, user_id, workspace_id) VALUES (:id, :user, :ws)"
            ),
            {"id": new_uuid7(), "user": principal, "ws": assignment_workspace},
        )
        for role_slug, workspace, permission in (
            (slug, role_workspace, _PERMISSION),
            (control_slug, assignment_workspace, _CONTROL),
        ):
            role_id = new_uuid7()
            await connection.execute(
                text(
                    "INSERT INTO roles (id, workspace_id, slug, permissions, builtin) "
                    "VALUES (:id, :ws, :slug, CAST(:perms AS jsonb), false)"
                ),
                {
                    "id": role_id,
                    "ws": workspace,
                    "slug": role_slug,
                    "perms": json.dumps([permission.value]),
                },
            )
            # At head every assignment has a granter, or is a seeded row: a granter that is not
            # the principal satisfies both of the database's rules on the column.
            await _insert_assignment(
                connection,
                workspace_id=assignment_workspace,
                principal_id=principal,
                role_id=role_id,
                granted_by=new_uuid7(),
            )

    await _as_the_owner(scratch, write)
    return assignment_workspace, principal, slug, control_slug


def _principal(principal_id: UUID) -> Principal:
    return Principal(kind=ActorKind.USER, id=principal_id, display="check")


async def _with_the_application(scratch: str, work: Any) -> Any:
    database = Database(Settings(database_url=SecretStr(_application_url(scratch))))
    try:
        async with database.session() as session:
            return await work(session)
    finally:
        await database.dispose()


@pytest.mark.req("FR-345")
async def test_effective_permissions_leaves_out_a_role_of_a_different_workspace(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control role's permission is granted; the different workspace's role's is not."""
    # The setup drops the one foreign key that keeps an assignment's role in its own workspace:
    # with it in place the cross-workspace row cannot exist, and this read's filter is not tested.
    setup = await _at_head_with_a_role_of_a_different_workspace(scratch_database, monkeypatch)
    workspace, principal, _, _ = setup
    granted = await _with_the_application(
        scratch_database,
        lambda session: rbac.effective_permissions(
            session, workspace_id=workspace, principal=_principal(principal)
        ),
    )
    assert granted == frozenset({_CONTROL}), granted


@pytest.mark.req("FR-345")
async def test_holds_anywhere_leaves_out_a_role_of_a_different_workspace(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control role's permission is held; the different workspace's role's is not."""
    # The setup drops the one foreign key that keeps an assignment's role in its own workspace:
    # with it in place the cross-workspace row cannot exist, and this read's filter is not tested.
    setup = await _at_head_with_a_role_of_a_different_workspace(scratch_database, monkeypatch)
    workspace, principal, _, _ = setup

    async def holds(session: Any) -> tuple[bool, bool]:
        return (
            await rbac.holds_anywhere(
                session,
                workspace_id=workspace,
                principal=_principal(principal),
                permission=_PERMISSION,
            ),
            await rbac.holds_anywhere(
                session,
                workspace_id=workspace,
                principal=_principal(principal),
                permission=_CONTROL,
            ),
        )

    held, control = await _with_the_application(scratch_database, holds)
    assert control is True
    assert held is False


@pytest.mark.req("FR-345")
@pytest.mark.parametrize("resource", ["none", "environment"])
async def test_the_approval_roles_leave_out_a_role_of_a_different_workspace(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch, resource: str
) -> None:
    """The control role is listed; the different workspace's role is not. Both assignments
    are workspace-wide, so they cover no particular resource and an Environment alike (the
    resource a `deployment` request's role check passes): only the role's workspace decides."""
    # The setup drops the one foreign key that keeps an assignment's role in its own workspace:
    # with it in place the cross-workspace row cannot exist, and this read's filter is not tested.
    setup = await _at_head_with_a_role_of_a_different_workspace(scratch_database, monkeypatch)
    workspace, principal, slug, control_slug = setup
    checked = (
        rbac.ResourceRef(scope_type=ScopeType.ENVIRONMENT, scope_id=new_uuid7())
        if resource == "environment"
        else None
    )
    roles = await _with_the_application(
        scratch_database,
        lambda session: approvals._roles_of(session, workspace, _principal(principal), checked),
    )
    assert slug not in roles, roles
    assert roles == {control_slug}, roles


@pytest.mark.req("FR-345")
async def test_me_lists_no_role_of_a_different_workspace(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control role is listed; the different workspace's role is not."""
    # The setup drops the one foreign key that keeps an assignment's role in its own workspace:
    # with it in place the cross-workspace row cannot exist, and this read's filter is not tested.
    setup = await _at_head_with_a_role_of_a_different_workspace(scratch_database, monkeypatch)
    workspace, principal, slug, control_slug = setup
    settings = Settings(
        environment=Environment.LOCAL,
        version="test",
        dev_auth_enabled=True,
        database_url=SecretStr(_application_url(scratch_database)),
        blob_bucket=_test_blob_bucket(),
    )
    headers = {DEV_PRINCIPAL_HEADER: str(principal), "Workspace-Id": str(workspace)}

    def get_me() -> Any:
        with TestClient(create_app(settings), raise_server_exceptions=False) as client:
            return client.get("/api/v1/me", headers=headers)

    response = await asyncio.to_thread(get_me)
    assert response.status_code == 200, response.text
    roles = [entry["role"] for entry in response.json()["roles"]]
    assert slug not in roles, roles
    assert roles == [control_slug], roles


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
async def test_the_upgrade_refuses_a_database_holding_a_row_either_rule_refuses(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the previous revision the owner writes one row each rule refuses. The upgrade fails,
    names each rule with its count, names no row's content, and leaves the database as it was."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    await _alembic(command.upgrade, cfg, PREVIOUS_REVISION)
    role_workspace, other_workspace = new_uuid7(), new_uuid7()
    principals = (new_uuid7(), new_uuid7())

    async def write(connection: AsyncConnection) -> list[UUID]:
        role_id = await _insert_role(connection, role_workspace, builtin=False)
        first = await _insert_assignment(
            connection,
            workspace_id=other_workspace,
            principal_id=principals[0],
            role_id=role_id,
            granted_by=None,
        )
        second = await _insert_assignment(
            connection,
            workspace_id=role_workspace,
            principal_id=principals[1],
            role_id=role_id,
            granted_by=principals[1],
        )
        return [role_id, first, second]

    identifiers = await _as_the_owner(scratch_database, write)

    try:
        await _alembic(command.upgrade, cfg, REVISION)
    except Exception as exc:
        message = str(exc)
    else:
        message = "the upgrade ran"
    workspace_rule = "rule 'a role assignment names a role of its own workspace'"
    grant_rule = (
        "rule 'a role assignment is not granted by its own principal "
        "unless it is an emergency grant'"
    )
    assert f"{workspace_rule}: 1 existing row(s) do not hold" in message, message
    assert f"{grant_rule}: 1 existing row(s) do not hold" in message, message
    for principal in principals:
        assert str(principal) not in message, message
    for identifier in (role_workspace, other_workspace, *identifiers):
        assert str(identifier) not in message, message

    assert (
        await _scalar(scratch_database, "SELECT version_num FROM alembic_version")
        == PREVIOUS_REVISION
    )
    assert await _scalar(scratch_database, "SELECT count(*) FROM role_assignments") == 2
    assert await _constraints(scratch_database) == set()


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_the_upgrade_accepts_a_database_holding_a_self_emergency_grant(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the previous revision the owner writes an emergency grant by its own principal, of a
    role of its own workspace. Both rules allow it (FR-348, amended 2026-12-07), so the upgrade
    runs and adds the three constraints, and the row is kept."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    await _alembic(command.upgrade, cfg, PREVIOUS_REVISION)
    workspace, principal = new_uuid7(), new_uuid7()

    async def write(connection: AsyncConnection) -> None:
        role_id = await _insert_role(connection, workspace, builtin=False)
        await _insert_assignment(
            connection,
            workspace_id=workspace,
            principal_id=principal,
            role_id=role_id,
            granted_by=principal,
            break_glass=True,
        )

    await _as_the_owner(scratch_database, write)
    await _alembic(command.upgrade, cfg, REVISION)
    assert await _scalar(scratch_database, "SELECT version_num FROM alembic_version") == REVISION
    assert await _constraints(scratch_database) == CONSTRAINTS
    assert await _scalar(scratch_database, "SELECT count(*) FROM role_assignments") == 1


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
async def test_the_upgrade_and_downgrade_round_trip_names_the_three_constraints(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()

    await _alembic(command.upgrade, cfg, REVISION)
    assert await _constraints(scratch_database) == CONSTRAINTS

    await _alembic(command.downgrade, cfg, PREVIOUS_REVISION)
    assert await _constraints(scratch_database) == set()

    await _alembic(command.upgrade, cfg, REVISION)
    assert await _constraints(scratch_database) == CONSTRAINTS
