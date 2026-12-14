"""Roles, scopes and enforcement (`06` §3.1, FR-342, FR-343, FR-344, FR-345, FR-346, FR-347, FR-348,
FR-349)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from uuid import UUID

import pytest
from backend.tests.conftest_db import seed_as_owner
from backend.tests.test_route_scope_guard import NOT_A_PERMISSION_CHECK
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEventRow, RoleAssignmentRow, RoleRow, ServiceAccountRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import rbac
from app.platform.rbac import PermissionDeniedError, ResourceRef
from model_schema import (
    BUILTIN_ROLES,
    READ_PERMISSIONS,
    ActorKind,
    Permission,
    Principal,
    ScopeType,
    new_uuid7,
)


def _user() -> Principal:
    return Principal(kind=ActorKind.USER, id=new_uuid7(), display="u@insurer.example")


async def _assign(
    database: Database,
    workspace_id,
    principal: Principal,
    role_slug: str,
    *,
    scope_type: ScopeType = ScopeType.WORKSPACE,
    scope_id=None,
) -> None:
    async def seed(session: AsyncSession) -> None:
        await rbac.seed_builtin_roles(session, workspace_id)
        role = (
            await session.execute(
                select(RoleRow).where(
                    RoleRow.workspace_id == workspace_id, RoleRow.slug == role_slug
                )
            )
        ).scalar_one()
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=principal.id,
                role_id=role.id,
                scope_type=scope_type.value,
                scope_id=scope_id,
                seeded=True,
            )
        )

    await seed_as_owner(seed)


# -- the role catalogue ---------------------------------------------------------------


@pytest.mark.req("FR-344")
def test_the_platform_ships_the_roles_the_overview_names() -> None:
    """`00` §1.4 names six actors; FR-344 says the platform ships them."""
    assert set(BUILTIN_ROLES) == {
        "analyst",
        "pricing_actuary",
        "approver",
        "deployer",
        "auditor",
        "admin",
    }


@pytest.mark.req("FR-346")
def test_the_auditor_reads_everything_and_writes_nothing() -> None:
    """FR-346, asserted as a set identity rather than a list.

    Derived from READ_PERMISSIONS so a read permission added later reaches the Auditor
    automatically — the failure otherwise being an artifact type an auditor cannot see,
    which is the one thing the role exists to prevent.
    """
    auditor = BUILTIN_ROLES["auditor"]
    assert auditor == READ_PERMISSIONS
    assert all(p in READ_PERMISSIONS for p in auditor)
    for write in (
        Permission.DATASET_WRITE,
        Permission.MODEL_FIT,
        Permission.APPROVAL_DECIDE,
        Permission.ADMIN_MANAGE_ROLES,
    ):
        assert write not in auditor


@pytest.mark.req("FR-353")
def test_an_administrator_cannot_approve() -> None:
    """Negative: an admin who could approve could grant itself the right and use it."""
    assert Permission.APPROVAL_DECIDE not in BUILTIN_ROLES["admin"]
    assert Permission.DEPLOYMENT_PROMOTE not in BUILTIN_ROLES["admin"]


@pytest.mark.req("FR-347")
def test_no_builtin_role_grants_a_service_account_permission_to_a_human() -> None:
    """FR-347 scopes Service Accounts to scoring; the converse also holds — scoring is
    not something a human role needs, and granting it would blur the audit trail."""
    for slug, permissions in BUILTIN_ROLES.items():
        assert Permission.SCORE_EXECUTE not in permissions, slug
        assert Permission.SCORE_BATCH not in permissions, slug


# -- enforcement -----------------------------------------------------------------------


@pytest.mark.req("FR-343")
async def test_a_principal_with_no_assignment_holds_nothing(
    database: Database, workspace_id
) -> None:
    """Deny by default: there is no branch that allows because nothing matched."""
    async with database.session() as session:
        held = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=_user()
        )
    assert held == frozenset()


@pytest.mark.req("FR-343")
async def test_a_workspace_assignment_confers_the_roles_permissions(
    database: Database, workspace_id
) -> None:
    user = _user()
    await _assign(database, workspace_id, user, "analyst")
    async with database.session() as session:
        held = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=user
        )
    assert Permission.MODEL_FIT in held
    assert Permission.APPROVAL_DECIDE not in held


@pytest.mark.req("FR-345")
async def test_a_scoped_assignment_does_not_reach_another_resource(
    database: Database, workspace_id
) -> None:
    """"so a motor actuary cannot approve home pricing without an explicit assignment"."""
    user = _user()
    motor, home = new_uuid7(), new_uuid7()
    await _assign(
        database,
        workspace_id,
        user,
        "approver",
        scope_type=ScopeType.RATING_ALGORITHM,
        scope_id=motor,
    )

    async with database.session() as session:
        on_motor = await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=user,
            permission=Permission.APPROVAL_DECIDE,
            resource=ResourceRef(ScopeType.RATING_ALGORITHM, motor),
        )
        on_home = await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=user,
            permission=Permission.APPROVAL_DECIDE,
            resource=ResourceRef(ScopeType.RATING_ALGORITHM, home),
        )
    assert on_motor is True
    assert on_home is False


@pytest.mark.req("FR-345")
async def test_a_scoped_assignment_does_not_answer_an_unscoped_question(
    database: Database, workspace_id
) -> None:
    """Negative: "you may edit this one dataset" does not mean "you may list them all"."""
    user = _user()
    await _assign(
        database,
        workspace_id,
        user,
        "analyst",
        scope_type=ScopeType.DATASET,
        scope_id=new_uuid7(),
    )
    async with database.session() as session:
        held = await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=user,
            permission=Permission.DATASET_READ,
        )
    assert held is False


@pytest.mark.req("FR-343")
async def test_scope_denied_is_distinguished_from_permission_denied(
    database: Database, workspace_id
) -> None:
    """`06` §5.1 separates the codes because the remedies differ."""
    user = _user()
    motor = new_uuid7()
    await _assign(
        database, workspace_id, user, "approver",
        scope_type=ScopeType.RATING_ALGORITHM, scope_id=motor,
    )

    async with database.session() as session:
        with pytest.raises(PermissionDeniedError) as scoped:
            await rbac.require_permission(
                session,
                workspace_id=workspace_id,
                principal=user,
                permission=Permission.APPROVAL_DECIDE,
                resource=ResourceRef(ScopeType.RATING_ALGORITHM, new_uuid7()),
            )
        with pytest.raises(PermissionDeniedError) as absent:
            await rbac.require_permission(
                session,
                workspace_id=workspace_id,
                principal=user,
                permission=Permission.ADMIN_MANAGE_ROLES,
                resource=ResourceRef(ScopeType.RATING_ALGORITHM, motor),
            )
    assert scoped.value.code == "SCOPE_DENIED"
    assert absent.value.code == "PERMISSION_DENIED"


@pytest.mark.req("FR-343")
async def test_a_denial_does_not_enumerate_what_the_principal_holds(
    database: Database, workspace_id
) -> None:
    """Negative: listing held permissions turns every 403 into a map of the model."""
    user = _user()
    await _assign(database, workspace_id, user, "analyst")
    async with database.session() as session:
        with pytest.raises(PermissionDeniedError) as exc:
            await rbac.require_permission(
                session,
                workspace_id=workspace_id,
                principal=user,
                permission=Permission.APPROVAL_DECIDE,
            )
    detail = exc.value.detail or ""
    assert Permission.MODEL_FIT.value not in detail
    assert Permission.DATASET_WRITE.value not in detail


# -- granting --------------------------------------------------------------------------


@pytest.mark.req("FR-348")
async def test_granting_requires_the_manage_roles_permission(
    database: Database, workspace_id
) -> None:
    granter, target = _user(), _user()
    await _assign(database, workspace_id, granter, "analyst")
    async with database.unit_of_work() as session:
        with pytest.raises(PermissionDeniedError):
            await rbac.grant_role(
                session,
                workspace_id=workspace_id,
                granter=granter,
                principal_kind="user",
                principal_id=target.id,
                role_slug="analyst",
            )


async def _seed_service_account(workspace_id) -> ServiceAccountRow:
    account = ServiceAccountRow(
        workspace_id=workspace_id,
        slug=f"sa-{new_uuid7().hex[:12]}",
        environments=["dev"],
        permissions=[],
    )

    async def seed(session: AsyncSession) -> None:
        session.add(account)

    await seed_as_owner(seed)
    return account


async def _grant_refused(
    database: Database,
    workspace_id,
    granter,
    *,
    kind: str,
    principal_id,
    role_slug: str = "analyst",
) -> PlatformError:
    """Attempt the grant as the application role, assert it was refused, and that nothing
    was written or audited."""
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await rbac.grant_role(
                session,
                workspace_id=workspace_id,
                granter=granter,
                principal_kind=kind,
                principal_id=principal_id,
                role_slug=role_slug,
            )
    async with database.session() as session:
        rows = (
            await session.execute(
                select(RoleAssignmentRow).where(
                    RoleAssignmentRow.principal_id == principal_id,
                    RoleAssignmentRow.granted_by.is_not(None),
                )
            )
        ).scalars().all()
        events = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "role_assignment.granted",
                )
            )
        ).scalars().all()
    assert rows == []
    assert events == []
    assert exc.value.code == "PERMISSION_DENIED"
    return exc.value


@pytest.mark.req("FR-348")
@pytest.mark.parametrize("kind", ["user", "service_account"])
async def test_a_principal_cannot_grant_a_role_to_itself(
    database: Database, workspace_id, kind: str
) -> None:
    """R1 / R1b: refused even when the granter already holds every permission the role
    confers, and whatever `principal_kind` is passed (assignments resolve by id alone)."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    await _assign(database, workspace_id, admin, "analyst")
    refusal = await _grant_refused(
        database, workspace_id, admin, kind=kind, principal_id=admin.id
    )
    assert refusal.title == "Cannot grant a role to yourself"


@pytest.mark.req("FR-348")
async def test_a_self_grant_of_an_unknown_role_is_refused_not_missing(
    database: Database, workspace_id
) -> None:
    """The self-grant check runs before the role lookup: 403, never 404."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    refusal = await _grant_refused(
        database,
        workspace_id,
        admin,
        kind="user",
        principal_id=admin.id,
        role_slug="no-such-role",
    )
    assert refusal.status_code == 403
    assert refusal.title == "Cannot grant a role to yourself"


@pytest.mark.req("FR-348")
@pytest.mark.parametrize("kind", ["service_account", "user"])
@pytest.mark.parametrize("role_slug", ["analyst", "approver", "deployer"])
async def test_a_service_account_is_never_granted_a_role(
    database: Database, workspace_id, kind: str, role_slug: str
) -> None:
    """FR-347 and FR-389: refused for any role, whatever `principal_kind` is passed (the
    grantee is found by id), before any insert and before the audit record."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    account = await _seed_service_account(workspace_id)
    refusal = await _grant_refused(
        database,
        workspace_id,
        admin,
        kind=kind,
        principal_id=account.id,
        role_slug=role_slug,
    )
    assert refusal.title == "Cannot grant a role to a service account"
    assert "FR-347" in (refusal.detail or "")


@pytest.mark.req("FR-347")
async def test_a_service_account_of_another_workspace_is_refused_too(
    database: Database, workspace_id
) -> None:
    """The grantee lookup is by id alone, not by the granter's workspace."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    foreign = await _seed_service_account(new_uuid7())
    refusal = await _grant_refused(
        database, workspace_id, admin, kind="service_account", principal_id=foreign.id
    )
    assert refusal.title == "Cannot grant a role to a service account"


@pytest.mark.req("FR-348")
async def test_a_grant_conferring_permissions_the_granter_lacks_succeeds(
    database: Database, owner_database: Database, workspace_id
) -> None:
    """G1: the withdrawn "permission subset" rule (#1843, option (A))."""
    admin, target = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")

    async with owner_database.unit_of_work() as session:
        await rbac.grant_role(
            session,
            workspace_id=workspace_id,
            granter=admin,
            principal_kind="user",
            principal_id=target.id,
            role_slug="approver",
        )

    async with database.session() as session:
        held = await rbac.effective_permissions(
            session,
            workspace_id=workspace_id,
            principal=Principal(kind=ActorKind.USER, id=target.id, display="t"),
        )
        events = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "role_assignment.granted",
                )
            )
        ).scalars().all()
    assert Permission.APPROVAL_DECIDE in held
    assert len(events) == 1


@pytest.mark.req("FR-348")
async def test_a_grant_within_what_the_granter_holds_succeeds_and_is_audited(
    database: Database, owner_database: Database, workspace_id
) -> None:
    admin, target = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")
    await _assign(database, workspace_id, admin, "approver")

    # `grant_role` has no application caller: it runs as the owner. The reads below stay on
    # the application's login role.
    async with owner_database.unit_of_work() as session:
        await rbac.grant_role(
            session,
            workspace_id=workspace_id,
            granter=admin,
            principal_kind="user",
            principal_id=target.id,
            role_slug="approver",
        )

    async with database.session() as session:
        held = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=Principal(
                kind=ActorKind.USER, id=target.id, display="t"
            )
        )
        actions = [
            e.action
            for e in (
                await session.execute(
                    select(AuditEventRow).where(
                        AuditEventRow.workspace_id == workspace_id
                    )
                )
            ).scalars()
        ]
    assert Permission.APPROVAL_DECIDE in held
    assert "role_assignment.granted" in actions


# -- break-glass -----------------------------------------------------------------------


@pytest.mark.req("FR-349")
async def test_break_glass_is_time_boxed_and_expires(
    database: Database, owner_database: Database, workspace_id
) -> None:
    from datetime import UTC, datetime, timedelta

    admin, target = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")

    # `grant_break_glass` has no application caller: it runs as the owner (and so does the
    # test's own expiry edit below); the permission reads stay on the login role.
    async with owner_database.unit_of_work() as session:
        assignment = await rbac.grant_break_glass(
            session,
            workspace_id=workspace_id,
            granter=admin,
            principal_id=target.id,
            role_slug="approver",
            reason="Production rating version blocked at 02:00; incident INC-4471.",
            hours=1,
        )
    assert assignment.break_glass is True
    assert assignment.expires_at is not None

    target_principal = Principal(kind=ActorKind.USER, id=target.id, display="t")
    async with database.session() as session:
        held = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=target_principal
        )
    assert Permission.APPROVAL_DECIDE in held

    # Expire it and confirm the grant stops conferring anything. The grant is moved back an hour
    # with it: an expiry is after its creation and at most eight hours after (ADR-2196).
    async with owner_database.unit_of_work() as session:
        row = await session.get(RoleAssignmentRow, assignment.id)
        row.created_at = datetime.now(UTC) - timedelta(hours=1)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    async with database.session() as session:
        held = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=target_principal
        )
    assert Permission.APPROVAL_DECIDE not in held


@pytest.mark.req("FR-349")
async def test_break_glass_requires_a_reason(database: Database, workspace_id) -> None:
    admin, target = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await rbac.grant_break_glass(
                session,
                workspace_id=workspace_id,
                granter=admin,
                principal_id=target.id,
                role_slug="approver",
                reason="   ",
            )
    assert exc.value.code == "BREAK_GLASS_REASON_REQUIRED"


@pytest.mark.req("FR-349")
async def test_break_glass_cannot_be_open_ended(database: Database, workspace_id) -> None:
    """Negative: a grant measured in days is a role change with a shorter paper trail."""
    admin, target = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError, match="Maximum"):
            await rbac.grant_break_glass(
                session,
                workspace_id=workspace_id,
                granter=admin,
                principal_id=target.id,
                role_slug="approver",
                reason="indefinite access please",
                hours=rbac.MAX_BREAK_GLASS_HOURS + 1,
            )


@pytest.mark.req("FR-349")
async def test_break_glass_is_audited_and_flagged(
    database: Database, owner_database: Database, workspace_id
) -> None:
    admin, target = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")
    reason = "Incident INC-4471: approver unavailable, rating fix blocked."

    # `grant_break_glass` has no application caller: it runs as the owner; the audit read
    # below stays on the login role.
    async with owner_database.unit_of_work() as session:
        await rbac.grant_break_glass(
            session,
            workspace_id=workspace_id,
            granter=admin,
            principal_id=target.id,
            role_slug="approver",
            reason=reason,
        )

    async with database.session() as session:
        event = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "break_glass.granted",
                )
            )
        ).scalar_one()
    assert event.justification == reason
    assert event.after["break_glass"] is True


@pytest.mark.req("FR-344")
@pytest.mark.production_seed
async def test_seeding_roles_is_idempotent(owner_database: Database, workspace_id) -> None:
    # `seed_builtin_roles` has no application caller: the whole test runs as the owner.
    async with owner_database.unit_of_work() as session:
        first = await rbac.seed_builtin_roles(session, workspace_id)
    async with owner_database.unit_of_work() as session:
        second = await rbac.seed_builtin_roles(session, workspace_id)
    assert len(first) == len(BUILTIN_ROLES)
    assert second == []


@pytest.mark.req("FR-347")
async def test_a_role_assignment_on_a_service_account_confers_nothing(
    database: Database, workspace_id
) -> None:
    """Defence in depth, role-isolated: the row is planted through the owner fixture (no
    `grant_role`, which refuses), and the account's permissions are still its credential's
    own. The control reads the same row as a USER principal, so the row is real and
    resolvable by id."""
    account = await _seed_service_account(workspace_id)

    async def plant(session: AsyncSession) -> None:
        await rbac.seed_builtin_roles(session, workspace_id)
        role = (
            await session.execute(
                select(RoleRow).where(
                    RoleRow.workspace_id == workspace_id, RoleRow.slug == "approver"
                )
            )
        ).scalar_one()
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="service_account",
                principal_id=account.id,
                role_id=role.id,
                scope_type=ScopeType.WORKSPACE.value,
                scope_id=None,
                seeded=True,
            )
        )

    await seed_as_owner(plant)
    as_account = Principal(kind=ActorKind.SERVICE_ACCOUNT, id=account.id, display="sa")
    as_user = Principal(kind=ActorKind.USER, id=account.id, display="same id, user kind")
    async with database.session() as session:
        held = await rbac.effective_permissions(
            session,
            workspace_id=workspace_id,
            principal=as_account,
            credential_permissions=frozenset({"score:execute"}),
        )
        control = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=as_user
        )
        anywhere = await rbac.holds_anywhere(
            session,
            workspace_id=workspace_id,
            principal=as_account,
            permission=Permission.APPROVAL_DECIDE,
        )
    assert held == frozenset({Permission.SCORE_EXECUTE})
    assert Permission.APPROVAL_DECIDE in control
    assert anywhere is False


@pytest.mark.req("FR-347")
async def test_a_credentials_own_permissions_are_enforced(
    database: Database, workspace_id, principal
) -> None:
    """RL-924: a permission no role can carry is still enforceable.

    `score:execute` is held by no builtin role, deliberately (FR-347, asserted above), so
    before this the only enforcement path could never satisfy it and `Caller.permissions`
    was populated and read by nothing.
    """
    async with database.unit_of_work() as session:
        await rbac.seed_builtin_roles(session, workspace_id)
        assert not await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=principal,
            permission=Permission.SCORE_EXECUTE,
        )
        assert await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=principal,
            permission=Permission.SCORE_EXECUTE,
            credential_permissions=frozenset({"score:execute"}),
        )


@pytest.mark.req("FR-347")
async def test_enforcement_follows_the_credential_not_the_account_row(
    database: Database, workspace_id, principal
) -> None:
    """RL-924's acceptance limb 2, and the whole reason the set is **passed**.

    The account row here would say one thing and the presented credential another. What is
    enforced must be the credential's set, because that is what was actually authenticated
    with — not what the row happens to say at the moment of the check.

    **A re-derived implementation cannot be made to fail this test**, which is why the
    ruling refused one: a lookup by principal id has no way to disagree with the row, so
    the design's safety would rest on an invariant nothing could observe. Here the two
    disagree by construction, and enforcement demonstrably follows the credential.
    """
    async with database.unit_of_work() as session:
        await rbac.seed_builtin_roles(session, workspace_id)

        # The credential authenticated with `score:batch` only. `score:execute` must not be
        # granted, however wide the account behind it may be.
        assert not await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=principal,
            permission=Permission.SCORE_EXECUTE,
            credential_permissions=frozenset({"score:batch"}),
        )
        # And the converse: a credential carrying `score:execute` grants it, and grants
        # nothing else it did not carry.
        assert not await rbac.has_permission(
            session,
            workspace_id=workspace_id,
            principal=principal,
            permission=Permission.SCORE_BATCH,
            credential_permissions=frozenset({"score:execute"}),
        )


@pytest.mark.req("FR-367")
def test_no_builtin_role_holds_custom_objective_author() -> None:
    """FR-367: not default-granted. A permission every fitter holds would be vocabulary
    without a decision behind it, so an Admin grants it explicitly."""
    for slug, permissions in BUILTIN_ROLES.items():
        assert Permission.CUSTOM_OBJECTIVE_AUTHOR not in permissions, slug


# -- creating a role (FR-344, FR-348) ---------------------------------------------------


class _RollbackError(Exception):
    """Raised inside a unit of work to show the role and its event leave together."""


async def _create_role(
    database: Database, workspace_id, creator: Principal, slug: str, *permissions: Permission
) -> None:
    async with database.unit_of_work() as session:
        await rbac.create_role(
            session,
            workspace_id=workspace_id,
            creator=creator,
            slug=slug,
            description="a custom role",
            permissions=list(permissions),
        )


async def _roles_and_events(
    database: Database, workspace_id, slug: str
) -> tuple[list[RoleRow], list[AuditEventRow]]:
    async with database.session() as session:
        roles = (
            await session.execute(
                select(RoleRow).where(RoleRow.workspace_id == workspace_id, RoleRow.slug == slug)
            )
        ).scalars().all()
        events = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "role.created",
                    AuditEventRow.entity_ref == f"role:{slug}@1",
                )
            )
        ).scalars().all()
    return list(roles), list(events)


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-348")
@pytest.mark.parametrize("leg", ["commit", "rollback"])
async def test_creating_a_role_writes_its_event_in_its_transaction(
    database: Database, workspace_id, leg: str
) -> None:
    """One `role.created` event with the slug and the permissions on commit; no role and no event
    when the unit of work raises after the call."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"claims_reviewer_{new_uuid7().hex[-6:]}"

    if leg == "rollback":
        with pytest.raises(_RollbackError):  # noqa: PT012
            async with database.unit_of_work() as session:
                await rbac.create_role(
                    session,
                    workspace_id=workspace_id,
                    creator=admin,
                    slug=slug,
                    description=None,
                    permissions=[Permission.DATASET_READ],
                )
                raise _RollbackError
        assert await _roles_and_events(database, workspace_id, slug) == ([], [])
        return

    await _create_role(
        database, workspace_id, admin, slug, Permission.MODEL_READ, Permission.DATASET_READ
    )
    roles, events = await _roles_and_events(database, workspace_id, slug)
    (role,) = roles
    (event,) = events
    assert role.builtin is False
    assert role.permissions == sorted(["dataset:read", "model:read"])
    assert (event.after or {}).get("slug") == slug
    assert (event.after or {}).get("permissions") == sorted(["dataset:read", "model:read"])


@pytest.mark.req("FR-344")
async def test_a_custom_role_confers_exactly_its_permissions_once_assigned(
    database: Database, workspace_id
) -> None:
    """Control: the role goes through the existing `grant_role`, and what the grantee holds is what
    the role lists, nothing more."""
    admin, grantee = _user(), _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"data_reader_{new_uuid7().hex[-6:]}"
    await _create_role(database, workspace_id, admin, slug, Permission.DATASET_READ)
    async with database.unit_of_work() as session:
        await rbac.grant_role(
            session,
            workspace_id=workspace_id,
            granter=admin,
            principal_kind="user",
            principal_id=grantee.id,
            role_slug=slug,
        )
    async with database.session() as session:
        held = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=grantee
        )
    assert held == frozenset({Permission.DATASET_READ})


@pytest.mark.req("FR-344")
async def test_creating_a_role_leaves_the_built_in_roles_as_they_were(
    database: Database, workspace_id
) -> None:
    """Control: the built-in rows are the same before and after a creation."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")

    async def builtin_rows() -> dict[str, list[str]]:
        async with database.session() as session:
            rows = (
                await session.execute(
                    select(RoleRow).where(
                        RoleRow.workspace_id == workspace_id, RoleRow.builtin.is_(True)
                    )
                )
            ).scalars().all()
        return {row.slug: list(row.permissions) for row in rows}

    before = await builtin_rows()
    await _create_role(
        database, workspace_id, admin, f"extra_{new_uuid7().hex[-6:]}", Permission.MODEL_READ
    )
    assert before
    assert await builtin_rows() == before


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-343")
async def test_creating_a_role_without_manage_roles_is_refused_and_stores_nothing(
    database: Database, workspace_id
) -> None:
    """The permission is checked first, so a caller without it learns nothing about the slug."""
    caller = _user()
    await _assign(database, workspace_id, caller, "analyst")
    slug = f"never_stored_{new_uuid7().hex[-6:]}"
    with pytest.raises(PermissionDeniedError):
        await _create_role(database, workspace_id, caller, slug, Permission.MODEL_READ)
    assert await _roles_and_events(database, workspace_id, slug) == ([], [])


#: The code a duplicate role slug answers with (FR-344; the catalogue names each "already" refusal).
DUPLICATE_ROLE_CODE = "ROLE_ALREADY_EXISTS"


@pytest.mark.req("FR-344")
async def test_creating_a_role_never_writes_its_created_at(
    database: Database, workspace_id
) -> None:
    """The server owns a role's time: the INSERT `create_role` sends names no `created_at`."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    statements: list[str] = []

    def capture(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO ROLES"):
            statements.append(statement)

    engine = database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        await _create_role(
            database, workspace_id, admin, f"timed_{new_uuid7().hex[-6:]}", Permission.MODEL_READ
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    (insert,) = statements
    # Only the column list counts: a `RETURNING` clause may read the server's value back.
    columns = insert.split(")", 1)[0]
    assert "INSERT INTO roles (" in insert
    assert "created_at" not in columns


@pytest.mark.req("FR-344", "FR-348")
async def test_creating_a_role_names_exactly_its_five_columns(
    database: Database, workspace_id
) -> None:
    """The INSERT `create_role` sends on the application's connection names exactly `id`,
    `workspace_id`, `slug`, `description` and `permissions`: `builtin` and `created_at` are the
    server's (their defaults), and the application holds INSERT on neither (FR-348)."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    statements: list[str] = []

    def capture(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO ROLES"):
            statements.append(statement)

    engine = database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        await _create_role(
            database, workspace_id, admin, f"columns_{new_uuid7().hex[-6:]}", Permission.MODEL_READ
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    (insert,) = statements
    named = insert.split("(", 1)[1].split(")", 1)[0]
    columns = {column.strip() for column in named.split(",")}
    assert columns == {"id", "workspace_id", "slug", "description", "permissions"}, columns


@pytest.mark.req("FR-344")
async def test_two_concurrent_creations_of_one_slug_store_one_role_and_refuse_the_other(
    database: Database, workspace_id
) -> None:
    """The second creation reads the slug as free, then waits on the first's unique-index entry;
    when the first commits it is refused with the duplicate's 409, not a database error."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"raced_{new_uuid7().hex[-6:]}"

    async def second() -> None:
        await _create_role(database, workspace_id, admin, slug, Permission.MODEL_READ)

    async with database.unit_of_work() as session:
        await rbac.create_role(
            session,
            workspace_id=workspace_id,
            creator=admin,
            slug=slug,
            description=None,
            permissions=[Permission.MODEL_READ],
        )
        waiting = asyncio.create_task(second())
        await asyncio.sleep(0.5)
        assert not waiting.done(), "the second creation did not wait on the first's row"
    with pytest.raises(PlatformError) as refused:
        await waiting
    assert (refused.value.status_code, refused.value.code) == (409, DUPLICATE_ROLE_CODE)
    roles, events = await _roles_and_events(database, workspace_id, slug)
    assert (len(roles), len(events)) == (1, 1)


# -- what a custom role may list, and its slug (the decisions of 2026-12-11) --------------------


async def _refused_creation(
    database: Database, workspace_id, creator: Principal, slug: str, *permissions: Permission
) -> PlatformError:
    with pytest.raises(PlatformError) as refused:
        await _create_role(database, workspace_id, creator, slug, *permissions)
    return refused.value


def _fields(error: PlatformError) -> list[str]:
    return [field_error.field for field_error in error.errors]


@pytest.mark.req("FR-343")
@pytest.mark.req("FR-344")
@pytest.mark.parametrize(
    "write", [Permission.DEPLOYMENT_PROMOTE, Permission.ADMIN_MANAGE_SETTINGS], ids=str
)
async def test_a_role_with_an_environment_write_and_no_settings_read_is_refused(
    database: Database, workspace_id, write: Permission
) -> None:
    """**Negative.** An Environment route answers "not found" before it checks the permission,
    which is sound only while every role that can write to an Environment can also list them
    (FR-343). A role that would break that is refused with 422 naming `permissions`, and nothing
    is stored; the same role with `settings:read` is the control."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"env_writer_{new_uuid7().hex[-6:]}"
    error = await _refused_creation(database, workspace_id, admin, slug, write)
    assert (error.status_code, error.code, _fields(error)) == (
        422,
        "VALIDATION_FAILED",
        ["permissions"],
    )
    assert await _roles_and_events(database, workspace_id, slug) == ([], [])
    await _create_role(database, workspace_id, admin, slug, write, Permission.SETTINGS_READ)
    roles, events = await _roles_and_events(database, workspace_id, slug)
    assert (len(roles), len(events)) == (1, 1)


#: Functions that name a scope kind as data, not as the resource of a permission check: a mention
#: of `ScopeType.ENVIRONMENT` inside one is not a stray to `_environment_checks`. Keyed (module,
#: function), each with its reason. Separate from `NOT_A_PERMISSION_CHECK`, which lists functions
#: that build a resource; a function here builds none.
#: `test_every_scope_kind_as_data_entry_names_a_function_that_checks_no_permission` holds each
#: entry to a function that exists and makes no permission check, and fails on a stale entry.
SCOPE_KIND_AS_DATA: dict[tuple[str, str], str] = {
    ("app.api.role_assignments", "_scope_exists"): (
        "the scope-existence lookup of `POST /api/v1/role-assignments` (FR-345): the target of "
        "an assignment, read to refuse one that names nothing, not a resource any check reads"
    ),
}


def _environment_checks() -> tuple[set[str], list[str]]:
    """Every permission checked with an Environment as its resource in the application's source,
    and every mention of `ScopeType.ENVIRONMENT` that is not inside such a check.

    A mention inside a function of `NOT_A_PERMISSION_CHECK` (the route-scope control's list, one
    list for both tests) is not a stray: such a function builds a resource that no permission
    check reads. Today that is `approvals.approval_resource`, whose Environment scopes the
    approver-role lookup of FR-345, while `approval:decide` is checked workspace-wide with no
    resource. `test_the_approval_resource_reaches_only_the_role_lookup` (test_approval_scope.py)
    holds that true. A mention inside a function of `SCOPE_KIND_AS_DATA` is not a stray either:
    such a function names the scope kind as data and checks no permission. The exemption is by
    function, never by line."""
    root = Path(rbac.__file__).resolve().parents[1]
    checked: set[str] = set()
    stray: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        inside: set[int] = set()
        module = "app." + ".".join(path.relative_to(root).with_suffix("").parts)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                and (
                    (module, node.name) in NOT_A_PERMISSION_CHECK
                    or (module, node.name) in SCOPE_KIND_AS_DATA
                )
            ):
                inside.update(id(inner) for inner in ast.walk(node))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            if "permission" not in keywords:
                continue
            scoped = [
                inner
                for inner in ast.walk(node)
                if isinstance(inner, ast.Attribute) and inner.attr == "ENVIRONMENT"
            ]
            if not scoped:
                continue
            inside.update(id(inner) for inner in scoped)
            permission = keywords["permission"]
            assert isinstance(permission, ast.Attribute), f"{path}:{node.lineno}"
            checked.add(permission.attr)
        stray += [
            f"{path.name}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and node.attr == "ENVIRONMENT"
            and isinstance(node.value, ast.Name)
            and node.value.id == "ScopeType"
            and id(node) not in inside
        ]
    return checked, stray


@pytest.mark.req("FR-343")
def test_every_environment_check_uses_a_permission_in_the_environment_set() -> None:
    """The set the writer refuses by is the set the routes check: every permission check that
    passes an Environment resource names a permission in `ENVIRONMENT_SCOPED_WRITES`, and the set
    holds no other. An Environment resource built anywhere else is a failure too, because this
    test could not see the permission it is checked with."""
    checked, stray = _environment_checks()
    assert stray == []
    assert checked, "no Environment-scoped permission check was found"
    assert {Permission[name] for name in checked} == set(rbac.ENVIRONMENT_SCOPED_WRITES)


def _functions_by_key() -> dict[tuple[str, str], list[ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function in the application's source, keyed (module, name), as `_environment_checks`
    keys them."""
    root = Path(rbac.__file__).resolve().parents[1]
    found: dict[tuple[str, str], list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        module = "app." + ".".join(path.relative_to(root).with_suffix("").parts)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                found.setdefault((module, node.name), []).append(node)
    return found


@pytest.mark.req("FR-343")
def test_every_scope_kind_as_data_entry_names_a_function_that_checks_no_permission() -> None:
    """`SCOPE_KIND_AS_DATA` is held, entry by entry: each names a function that exists in the
    application's source (an entry matching nothing is stale, and would exempt whatever next
    takes its name), that names `ScopeType.ENVIRONMENT` (otherwise it needs no exemption), and
    that makes no call with a `permission` keyword or naming a permission check. Each carries a
    reason."""
    functions = _functions_by_key()
    stale = sorted(key for key in SCOPE_KIND_AS_DATA if key not in functions)
    assert stale == [], f"stale entries in SCOPE_KIND_AS_DATA: {stale}"
    checks = {"require_permission", "has_permission", "requires", "effective_permissions"}
    for key, reason in SCOPE_KIND_AS_DATA.items():
        assert reason.strip(), key
        nodes = [inner for function in functions[key] for inner in ast.walk(function)]
        assert any(
            isinstance(inner, ast.Attribute)
            and inner.attr == "ENVIRONMENT"
            and isinstance(inner.value, ast.Name)
            and inner.value.id == "ScopeType"
            for inner in nodes
        ), f"{key} names no ScopeType.ENVIRONMENT: the entry exempts nothing"
        calls = [inner for inner in nodes if isinstance(inner, ast.Call)]
        assert not [c for c in calls if any(k.arg == "permission" for k in c.keywords)], key
        called = {
            c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", None)
            for c in calls
        }
        assert not called & checks, f"{key} calls a permission check: {sorted(called & checks)}"


@pytest.mark.req("FR-343")
@pytest.mark.parametrize("slug", sorted(BUILTIN_ROLES))
def test_every_built_in_role_holding_an_environment_write_holds_settings_read(slug: str) -> None:
    permissions = BUILTIN_ROLES[slug]
    if permissions & rbac.ENVIRONMENT_SCOPED_WRITES:
        assert Permission.SETTINGS_READ in permissions


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-347")
@pytest.mark.req("FR-349")
@pytest.mark.parametrize(
    "permission",
    [Permission.ADMIN_BREAK_GLASS, Permission.SCORE_EXECUTE, Permission.SCORE_BATCH],
    ids=str,
)
async def test_a_custom_role_cannot_list_the_emergency_or_scoring_permissions(
    database: Database, workspace_id, permission: Permission
) -> None:
    """**Negative.** The emergency grant has its own rules, and no built-in role holds the scoring
    permissions (FR-347): a custom role listing one of them is refused with 422 naming
    `permissions`, beside every permission a valid role would hold, and nothing is stored."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"held_back_{new_uuid7().hex[-6:]}"
    error = await _refused_creation(
        database, workspace_id, admin, slug, permission, Permission.SETTINGS_READ
    )
    assert (error.status_code, error.code, _fields(error)) == (
        422,
        "VALIDATION_FAILED",
        ["permissions"],
    )
    assert await _roles_and_events(database, workspace_id, slug) == ([], [])


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-349")
@pytest.mark.production_seed
async def test_the_seed_writes_the_built_in_admin_with_the_emergency_permission(
    owner_database: Database, workspace_id
) -> None:
    """The refusal is the writer's, not the seed's: the built-in Admin still holds
    `admin:break_glass` (FR-349), and the seed writes it."""
    async with owner_database.unit_of_work() as session:
        created = await rbac.seed_builtin_roles(session, workspace_id)
    admin = next(role for role in created if role.slug == "admin")
    assert Permission.ADMIN_BREAK_GLASS.value in admin.permissions


async def _a_role_manager_in_an_unseeded_workspace(workspace_id) -> Principal:
    """A holder of `admin:manage_roles` in a workspace where no built-in role was seeded."""
    manager = _user()

    async def seed(session: AsyncSession) -> None:
        role = RoleRow(
            workspace_id=workspace_id,
            slug=f"role_manager_{new_uuid7().hex[-6:]}",
            description=None,
            permissions=[Permission.ADMIN_MANAGE_ROLES.value],
            builtin=False,
        )
        session.add(role)
        await session.flush()
        # "Unseeded" means no built-in ROLE was seeded; the manager's assignment is a fixture row,
        # marked seeded as the constraint requires.
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=manager.id,
                role_id=role.id,
                scope_type="workspace",
                seeded=True,
            )
        )

    await seed_as_owner(seed)
    return manager


@pytest.mark.req("FR-344")
@pytest.mark.parametrize("slug", sorted(BUILTIN_ROLES))
async def test_a_built_in_slug_is_reserved_by_name_in_an_unseeded_workspace(
    database: Database, workspace_id, slug: str
) -> None:
    """**Negative.** A built-in slug is refused because of its name, not because a seeded row
    holds it: in a workspace whose built-in roles were never seeded it is still the 409."""
    manager = await _a_role_manager_in_an_unseeded_workspace(workspace_id)
    error = await _refused_creation(database, workspace_id, manager, slug, Permission.MODEL_READ)
    assert (error.status_code, error.code) == (409, DUPLICATE_ROLE_CODE)
    assert await _roles_and_events(database, workspace_id, slug) == ([], [])


@pytest.mark.req("FR-344")
@pytest.mark.production_seed
async def test_the_seed_stops_on_a_custom_role_holding_a_built_in_slug(
    owner_database: Database, workspace_id
) -> None:
    """**Negative.** A custom row holding a built-in slug would stand in for the built-in role; the
    seed refuses to go on rather than skip it as already present."""
    async with owner_database.unit_of_work() as session:
        session.add(
            RoleRow(
                workspace_id=workspace_id,
                slug="approver",
                description="not the built-in",
                permissions=[Permission.MODEL_READ.value],
                builtin=False,
            )
        )
    with pytest.raises(rbac.BuiltinSlugTakenError, match="approver"):
        async with owner_database.unit_of_work() as session:
            await rbac.seed_builtin_roles(session, workspace_id)


@pytest.mark.req("FR-344")
async def test_the_same_slug_in_another_workspace_is_created(
    database: Database, workspace_id
) -> None:
    """The slug check reads this workspace only: a slug taken in another workspace is free here.
    A check without the workspace condition would refuse it, and answer whether a slug exists
    in a workspace the caller cannot see."""
    admin = _user()
    elsewhere = new_uuid7()
    await _assign(database, workspace_id, admin, "admin")
    await _assign(database, elsewhere, admin, "admin")
    slug = f"shared_slug_{new_uuid7().hex[-6:]}"
    await _create_role(database, elsewhere, admin, slug, Permission.MODEL_READ)
    await _create_role(database, workspace_id, admin, slug, Permission.MODEL_READ)
    roles, events = await _roles_and_events(database, workspace_id, slug)
    assert (len(roles), len(events)) == (1, 1)


@pytest.mark.req("FR-344")
@pytest.mark.parametrize(
    "slug",
    ["approver\n", chr(0x0430) + "pprover_x", "Upper_case", "a", "with space"],
    ids=["trailing_newline", "cyrillic_a", "upper_case", "too_short", "space"],
)
async def test_the_writer_refuses_a_slug_outside_the_pattern(
    database: Database, workspace_id, slug: str
) -> None:
    """**Negative.** The writer checks the slug itself, with a full match: a trailing newline that
    a `$` anchor lets through, and a Cyrillic letter that looks like a Latin one, are refused with
    422 naming `slug`, whoever calls it."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    error = await _refused_creation(database, workspace_id, admin, slug, Permission.MODEL_READ)
    assert (error.status_code, error.code, _fields(error)) == (422, "VALIDATION_FAILED", ["slug"])
    assert await _roles_and_events(database, workspace_id, slug) == ([], [])


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-348")
async def test_the_event_names_its_creator_and_the_description(
    database: Database, workspace_id
) -> None:
    """A role is never edited, so its event is the only record of it: the event's actor is the
    creator, and `after` holds the description beside the slug and the permissions."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"described_{new_uuid7().hex[-6:]}"
    await _create_role(database, workspace_id, admin, slug, Permission.MODEL_READ)
    _roles, (event,) = await _roles_and_events(database, workspace_id, slug)
    assert UUID(str(event.actor["id"])) == admin.id
    assert (event.after or {}).get("description") == "a custom role"


@pytest.mark.req("FR-344")
async def test_a_permission_listed_twice_is_stored_once(database: Database, workspace_id) -> None:
    """A role is a set of permissions: a permission listed twice is stored once, and so is its
    event's list."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"twice_{new_uuid7().hex[-6:]}"
    await _create_role(
        database, workspace_id, admin, slug, Permission.MODEL_READ, Permission.MODEL_READ
    )
    (role,), (event,) = await _roles_and_events(database, workspace_id, slug)
    assert role.permissions == ["model:read"]
    assert (event.after or {}).get("permissions") == ["model:read"]


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-348")
async def test_a_role_is_created_on_the_applications_own_connection(
    database: Database, workspace_id
) -> None:
    """The creation runs where production runs it: as the login role with the application's role
    in force, never as the owner. What this test adds is the identity row: in the unit of work that
    creates the role, `current_user` and `session_user` are the login role and the application's
    role is in force. The other creation tests use the same connection; this one states it."""
    admin = _user()
    await _assign(database, workspace_id, admin, "admin")
    slug = f"as_the_app_{new_uuid7().hex[-6:]}"
    async with database.unit_of_work() as session:
        identity = (
            await session.execute(
                text(
                    "SELECT current_user, session_user, pg_has_role(current_user, 'gip_app', "
                    "'USAGE')"
                )
            )
        ).one()
        assert tuple(identity) == ("gip_app_login", "gip_app_login", True)
        await rbac.create_role(
            session,
            workspace_id=workspace_id,
            creator=admin,
            slug=slug,
            description=None,
            permissions=[Permission.MODEL_READ],
        )
    roles, events = await _roles_and_events(database, workspace_id, slug)
    assert (len(roles), len(events)) == (1, 1)
