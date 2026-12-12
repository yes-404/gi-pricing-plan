"""Permission resolution and enforcement (`06` §3.1).

> **FR-343** — Permissions are checked in the backend on every request against
> `(principal, permission, resource, scope)`.

The whole module answers one question: *may this principal do this thing to this
resource?* Everything else — roles, assignments, scopes, break-glass — is machinery for
computing that answer, and none of it is consulted anywhere but here.

Three rules shape the design:

* **Deny by default.** An unknown role, an expired grant, a scope that does not cover the
  resource: all mean no. There is no branch that returns "allowed" because nothing matched.
* **Scope is part of the question.** A principal with `approval:decide` workspace-wide and
  one with it on a single Rating Algorithm are different answers to the same permission
  (FR-345).
* **No self-grant.** A principal cannot grant a role to itself, nor to a Service Account
  it owns (FR-348), which is checked here rather than in the route, so every future grant
  path inherits it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RoleAssignmentRow, RoleRow, ServiceAccountRow
from app.errors import PlatformError
from app.observability.logging import get_logger
from app.platform import audit
from model_schema import (
    BUILTIN_ROLES,
    ActorKind,
    FieldError,
    JobSource,
    Permission,
    Principal,
    ScopeType,
)

__all__ = [
    "ENVIRONMENT_SCOPED_WRITES",
    "MAX_BREAK_GLASS_HOURS",
    "NOT_IN_A_CUSTOM_ROLE",
    "SLUG_PATTERN",
    "BuiltinSlugTakenError",
    "PermissionDeniedError",
    "ResourceRef",
    "create_role",
    "effective_permissions",
    "grant_break_glass",
    "grant_role",
    "has_permission",
    "holds_anywhere",
    "list_roles",
    "require_permission",
    "seed_builtin_roles",
]

_log = get_logger("app.rbac")

#: FR-349 wants break-glass time-boxed. A grant measured in days is not an emergency
#: measure, it is a role change with a shorter paper trail.
MAX_BREAK_GLASS_HOURS = 8

#: The permissions the platform checks with an Environment as the resource: promoting a
#: deployment (`deployments.py`) and configuring shadow scoring (`shadow.py`). Those routes load
#: the Environment before they check the permission, so an unknown slug is "not found" for every
#: caller; that is sound only while every role holding one of these also holds `settings:read`,
#: under which the Environments can be listed (FR-343). `create_role` holds custom roles to it,
#: and a test holds this set equal to what the routes check (decided 2026-12-11).
ENVIRONMENT_SCOPED_WRITES: frozenset[Permission] = frozenset(
    {Permission.DEPLOYMENT_PROMOTE, Permission.ADMIN_MANAGE_SETTINGS}
)

#: Permissions a custom role may not list for now (decided 2026-12-11): the emergency grant has
#: its own rules (FR-349), and no built-in role holds the scoring permissions (FR-347). Only
#: `create_role` refuses them; the built-in Admin still holds `admin:break_glass`.
NOT_IN_A_CUSTOM_ROLE: frozenset[Permission] = frozenset(
    {Permission.ADMIN_BREAK_GLASS, Permission.SCORE_EXECUTE, Permission.SCORE_BATCH}
)

#: A role's slug, matched whole: lower case, digits and underscores, from 2 to 63 characters, as
#: the built-in slugs are (`pricing_actuary`). The route's body model anchors it; the writer
#: checks it with `re.fullmatch`, so a trailing newline is not a slug.
SLUG_PATTERN = r"[a-z][a-z0-9_]{1,62}"


class BuiltinSlugTakenError(RuntimeError):
    """A custom role holds a built-in role's slug, so seeding would leave it standing in for it."""


@dataclass(frozen=True)
class ResourceRef:
    """What a permission is being checked against.

    `None` means "no particular resource" — listing datasets, reading the audit log — and
    is satisfied only by a workspace-wide assignment.
    """

    scope_type: ScopeType
    scope_id: UUID


class PermissionDeniedError(PlatformError):
    """403, with the distinction `06` §5.1 draws between two different refusals.

    `PERMISSION_DENIED` — the principal does not hold this permission anywhere.
    `SCOPE_DENIED` — it holds it, but not on this resource (FR-345): the motor actuary
    reaching for home pricing. Separating them is actionable, because the remedies differ:
    one needs a role, the other needs an assignment on this artifact.

    Neither says what the principal *does* hold. Listing that would turn every denied
    request into an enumeration of the authorisation model.
    """

    def __init__(
        self, permission: Permission, resource: ResourceRef | None, *, held_elsewhere: bool
    ) -> None:
        where = f" on {resource.scope_type.value}:{resource.scope_id}" if resource else ""
        if held_elsewhere:
            super().__init__(
                "SCOPE_DENIED",
                "Out of scope",
                403,
                f"You hold {permission.value} but not{where}. It must be assigned on this "
                "resource (FR-345).",
            )
        else:
            super().__init__(
                "PERMISSION_DENIED",
                "Not permitted",
                403,
                f"This action requires {permission.value}{where}.",
            )
        self.permission = permission
        self.resource = resource


async def seed_builtin_roles(session: AsyncSession, workspace_id: UUID) -> list[RoleRow]:
    """Create the `00` §1.4 roles for a workspace if they are absent (FR-344).

    Idempotent, and a copy rather than a reference: changing the shipped defaults must not
    silently change what an existing workspace's approvers can do, because that is a
    permission change with no audit event and no one to attribute it to.
    """
    existing = {
        row.slug: row
        for row in (
            await session.execute(
                select(RoleRow).where(RoleRow.workspace_id == workspace_id)
            )
        ).scalars()
    }
    taken = sorted(
        slug for slug in BUILTIN_ROLES if slug in existing and not existing[slug].builtin
    )
    if taken:
        raise BuiltinSlugTakenError(
            f"workspace {workspace_id}: custom roles hold built-in slugs {taken}; the built-in "
            "roles are not seeded over them"
        )
    created: list[RoleRow] = []
    for slug, permissions in BUILTIN_ROLES.items():
        if slug in existing:
            continue
        row = RoleRow(
            workspace_id=workspace_id,
            slug=slug,
            description=f"Built-in {slug.replace('_', ' ')} role (00 §1.4).",
            permissions=sorted(p.value for p in permissions),
            builtin=True,
        )
        session.add(row)
        created.append(row)
    await session.flush()
    return created


async def effective_permissions(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    principal: Principal,
    resource: ResourceRef | None = None,
    credential_permissions: frozenset[str] = frozenset(),
) -> frozenset[Permission]:
    """Every permission the principal holds here, right now.

    Used by the API to tell the frontend what to show (FR-343's second sentence). The
    frontend hides what a user cannot do; this is what it hides *by*, and it is the same
    computation the enforcement uses — a second implementation would let the UI offer a
    control the backend then refuses.

    **`credential_permissions` is the set the presented credential actually authenticated
    with** (RL-924). A Service Account's grants live on its own record, not in a role —
    `score:execute` and `score:batch` are held by no builtin role, deliberately (FR-347) —
    so a computation that reads only role assignments can never see them, and until this
    parameter existed `Caller.permissions` was populated and consulted by nothing.

    **Passed, never looked up.** A principal-id lookup would return what the account row says
    *now*; this returns what the credential in hand authenticated with. Today they are equal
    (`auth/service.py:230` copies the row straight through), but by coincidence of the current
    implementation rather than by construction — and the day a credential carries a subset of
    its account's grants, a re-derivation would silently enforce the larger set.

    Defaulting to empty keeps every existing caller unchanged: only the paths holding a
    `Caller` pass anything, so nothing that authenticates a user gains a permission.
    """
    if principal.id is None:
        return frozenset()
    if principal.kind is ActorKind.SERVICE_ACCOUNT:
        # Defence in depth (FR-347, FR-389): a Service Account is never granted a role, and a
        # role assignment on its id, however it got there, confers nothing. Only the
        # credential's own grants count.
        return frozenset(Permission(p) for p in credential_permissions)

    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(RoleAssignmentRow, RoleRow)
            .join(
                RoleRow,
                (RoleRow.id == RoleAssignmentRow.role_id)
                # FR-345 (added 2026-12-07): the role is of the assignment's own workspace.
                & (RoleRow.workspace_id == RoleAssignmentRow.workspace_id),
            )
            .where(
                RoleAssignmentRow.workspace_id == workspace_id,
                RoleAssignmentRow.principal_id == principal.id,
                RoleAssignmentRow.revoked_at.is_(None),
            )
        )
    ).all()

    granted: set[Permission] = set()
    for assignment, role in rows:
        if assignment.expires_at is not None and assignment.expires_at <= now:
            continue  # an expired grant is not a grant (FR-349)
        if not _covers(assignment, resource):
            continue
        granted |= {Permission(p) for p in role.permissions}

    # A credential's own grants are workspace-wide: a Service Account is scoped by
    # environment and workspace, never to one dataset, and `ALLOWED_PERMISSIONS`
    # (`api/service_accounts.py`) admits only `score:execute` and `score:batch`, neither of
    # which is resource-scoped. If a resource-scoped permission is ever added there, this
    # union has to learn `_covers`' question — RL-924 names that as its override.
    granted |= {Permission(p) for p in credential_permissions}
    return frozenset(granted)


def _covers(assignment: RoleAssignmentRow, resource: ResourceRef | None) -> bool:
    """Does this assignment's scope reach the resource being acted on (FR-345)?"""
    if assignment.scope_type == ScopeType.WORKSPACE.value:
        return True
    if resource is None:
        # A scoped assignment cannot satisfy a question about no particular resource:
        # "list every dataset" is not answered by "you may edit this one dataset".
        return False
    return (
        assignment.scope_type == resource.scope_type.value
        and assignment.scope_id == resource.scope_id
    )


async def holds_anywhere(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    principal: Principal,
    permission: Permission,
) -> bool:
    """Does the principal hold this permission under **any** scope?

    Only used to choose between `PERMISSION_DENIED` and `SCOPE_DENIED`. Distinct from
    `effective_permissions(resource=None)`, which deliberately answers a narrower question:
    a scoped assignment does not satisfy a question about no particular resource, so asking
    it "anywhere?" returns nothing and every scoped refusal reads as if the principal never
    held the permission at all.
    """
    if principal.id is None or principal.kind is ActorKind.SERVICE_ACCOUNT:
        return False  # a Service Account holds no role (FR-347, FR-389)

    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(RoleAssignmentRow, RoleRow)
            .join(
                RoleRow,
                (RoleRow.id == RoleAssignmentRow.role_id)
                # FR-345 (added 2026-12-07): the role is of the assignment's own workspace.
                & (RoleRow.workspace_id == RoleAssignmentRow.workspace_id),
            )
            .where(
                RoleAssignmentRow.workspace_id == workspace_id,
                RoleAssignmentRow.principal_id == principal.id,
                RoleAssignmentRow.revoked_at.is_(None),
            )
        )
    ).all()
    return any(
        permission.value in role.permissions
        and (assignment.expires_at is None or assignment.expires_at > now)
        for assignment, role in rows
    )


async def has_permission(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    principal: Principal,
    permission: Permission,
    resource: ResourceRef | None = None,
    credential_permissions: frozenset[str] = frozenset(),
) -> bool:
    return permission in await effective_permissions(
        session,
        workspace_id=workspace_id,
        principal=principal,
        resource=resource,
        credential_permissions=credential_permissions,
    )


async def require_permission(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    principal: Principal,
    permission: Permission,
    resource: ResourceRef | None = None,
    credential_permissions: frozenset[str] = frozenset(),
) -> None:
    """Raise `PermissionDeniedError` unless the principal holds it here (FR-343)."""
    if not await has_permission(
        session,
        workspace_id=workspace_id,
        principal=principal,
        permission=permission,
        resource=resource,
        credential_permissions=credential_permissions,
    ):
        _log.info(
            "permission denied",
            extra={
                "permission": permission.value,
                "principal_kind": principal.kind.value,
                "scope": resource.scope_type.value if resource else "workspace",
            },
        )
        # Distinguish "you never had this" from "not here" — the remedies differ.
        held_elsewhere = resource is not None and await holds_anywhere(
            session, workspace_id=workspace_id, principal=principal, permission=permission
        )
        raise PermissionDeniedError(permission, resource, held_elsewhere=held_elsewhere)


async def list_roles(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    limit: int,
    count_cap: int,
    after: UUID | None = None,
) -> tuple[Sequence[RoleRow], int]:
    """One page of the workspace's roles in creation order, built-in and custom together (FR-344).

    Ids are UUIDv7 and therefore time-ordered, so one column is both the sort and the cursor;
    `limit + 1` rows are fetched and the caller drops the extra one. No permission check here:
    the route's dependency holds `admin:manage_roles`. `limit` and `count_cap` are parameters
    because the pagination constants live in `app.api.pagination`.
    """
    query = (
        select(RoleRow)
        .where(RoleRow.workspace_id == workspace_id)
        .order_by(RoleRow.id)
        .limit(limit + 1)
    )
    if after is not None:
        query = query.where(RoleRow.id > after)
    rows = (await session.execute(query)).scalars().all()
    counted = (
        select(RoleRow.id).where(RoleRow.workspace_id == workspace_id).limit(count_cap).subquery()
    )
    total = int(await session.scalar(select(func.count()).select_from(counted)) or 0)
    return rows, total


async def create_role(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    creator: Principal,
    slug: str,
    description: str | None,
    permissions: Sequence[Permission],
) -> RoleRow:
    """Create a custom role in the workspace, with one `role.created` Audit Event (FR-344, FR-348).

    The creator must hold `admin:manage_roles`. It may list any permission of the vocabulary,
    including one it does not hold (#1843, option (A) as amended; it covers creation, decided
    2026-12-11): creating a role confers nothing on its creator, because assigning a role is a
    separate right (`grant_role`). Refused with 422 naming `slug`: a slug that does not match
    `SLUG_PATTERN` whole. Refused with 422 naming `permissions`: a permission of
    `NOT_IN_A_CUSTOM_ROLE`, or one of `ENVIRONMENT_SCOPED_WRITES` without `settings:read`.
    Refused with 409: a built-in role's slug, by its name, and a slug already used in this
    workspace. A permission listed twice is stored once.
    """
    await require_permission(
        session,
        workspace_id=workspace_id,
        principal=creator,
        permission=Permission.ADMIN_MANAGE_ROLES,
    )
    if re.fullmatch(SLUG_PATTERN, slug) is None:
        raise _invalid(
            "slug", "Not a role slug", f"a role's slug matches {SLUG_PATTERN} whole"
        )
    listed = sorted({permission.value for permission in permissions})
    held_back = sorted(p.value for p in NOT_IN_A_CUSTOM_ROLE if p.value in listed)
    if held_back:
        raise _invalid(
            "permissions",
            "Not a permission a custom role may list",
            f"a custom role may not list {', '.join(held_back)}",
        )
    writes = sorted(p.value for p in ENVIRONMENT_SCOPED_WRITES if p.value in listed)
    if writes and Permission.SETTINGS_READ.value not in listed:
        raise _invalid(
            "permissions",
            "An Environment write needs settings:read",
            f"a role listing {', '.join(writes)} also lists settings:read (FR-343)",
        )
    if slug in BUILTIN_ROLES:
        raise _role_already_exists(slug)
    taken = (
        await session.execute(
            select(RoleRow.id).where(RoleRow.workspace_id == workspace_id, RoleRow.slug == slug)
        )
    ).first() is not None
    if taken:
        raise _role_already_exists(slug)

    role = RoleRow(
        workspace_id=workspace_id,
        slug=slug,
        description=description,
        permissions=listed,
    )
    session.add(role)
    try:
        await session.flush()
    except IntegrityError as exc:
        # Two concurrent creations of one slug: the unique constraint decides, with the same
        # answer. Any other integrity failure is not a duplicate and is not renamed as one.
        if _ROLE_SLUG_CONSTRAINT not in str(exc.orig):
            raise
        raise _role_already_exists(slug) from None
    # `builtin` and `created_at` are the server's: the INSERT names neither, and the application
    # holds INSERT on neither (FR-348). The flushed row is read back so `builtin` is the stored
    # value, never an unloaded attribute, when the caller reads it.
    await session.refresh(role, ["builtin"])

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=creator,
        source=JobSource.API,
        action="role.created",
        entity_ref=f"role:{slug}@1",
        after={
            "slug": slug,
            "description": description,
            "permissions": listed,
            "builtin": False,
        },
    )
    return role


#: The unique constraint on a role's slug within its workspace (`roles (workspace_id, slug)`).
_ROLE_SLUG_CONSTRAINT = "uq_roles_workspace_slug"


def _invalid(field: str, title: str, message: str) -> PlatformError:
    return PlatformError(
        "VALIDATION_FAILED",
        title,
        422,
        f"{message[0].upper()}{message[1:]}.",
        errors=(FieldError(field=field, code="VALIDATION_FAILED", message=message),),
    )


def _role_already_exists(slug: str) -> PlatformError:
    return PlatformError(
        "ROLE_ALREADY_EXISTS",
        "A role with this slug exists",
        409,
        f"The workspace already has a role {slug!r}; a role's slug is never reused, built-in "
        "roles included.",
    )


async def grant_role(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    granter: Principal,
    principal_kind: str,
    principal_id: UUID,
    role_slug: str,
    scope_type: ScopeType = ScopeType.WORKSPACE,
    scope_id: UUID | None = None,
) -> RoleAssignmentRow:
    """Assign a role, refusing a grant to oneself or to a Service Account (FR-348, FR-347).

    The granter must hold `admin:manage_roles`; it may then grant any role, including one
    conferring permissions it does not hold (#1843, option (A) as amended). A Service
    Account is never granted a role (FR-347, FR-389), and no principal grants a role to
    itself.
    """
    await require_permission(
        session,
        workspace_id=workspace_id,
        principal=granter,
        permission=Permission.ADMIN_MANAGE_ROLES,
    )

    # Compare ids only, never `principal_kind`: `effective_permissions` selects assignments
    # by `principal_id` alone, so a kind-aware check could be bypassed by passing a
    # different kind with the granter's own id (or a Service Account's id). Before the role
    # lookup, so a self-grant of an unknown role answers 403, not 404.
    if principal_id == granter.id:
        raise PlatformError(
            "PERMISSION_DENIED",
            "Cannot grant a role to yourself",
            403,
            "A principal cannot grant a role to itself (FR-348).",
        )

    role = (
        await session.execute(
            select(RoleRow).where(
                RoleRow.workspace_id == workspace_id, RoleRow.slug == role_slug
            )
        )
    ).scalar_one_or_none()
    if role is None:
        raise PlatformError(
            "NOT_FOUND", "Role not found", 404, f"No role {role_slug!r} in this workspace."
        )

    # FR-347 and FR-389: a Service Account is never granted a role. The grantee is looked up
    # by id, whatever `principal_kind` says (assignments resolve by id alone), and in any
    # workspace; refused before any insert and before the audit record.
    is_service_account = (
        await session.execute(
            select(ServiceAccountRow.id).where(ServiceAccountRow.id == principal_id)
        )
    ).first() is not None
    if is_service_account:
        raise PlatformError(
            "PERMISSION_DENIED",
            "Cannot grant a role to a service account",
            403,
            "A service account is never granted a role (FR-347, FR-389).",
        )

    assignment = RoleAssignmentRow(
        workspace_id=workspace_id,
        principal_kind=principal_kind,
        principal_id=principal_id,
        role_id=role.id,
        scope_type=scope_type.value,
        scope_id=scope_id,
        granted_by=granter.id,
    )
    session.add(assignment)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=granter,
        source=JobSource.API,
        action="role_assignment.granted",
        entity_ref=f"role:{role_slug}@1",
        after={
            "assignment_id": str(assignment.id),
            "principal_id": str(principal_id),
            "role": role_slug,
            "scope_type": scope_type.value,
            "scope_id": str(scope_id) if scope_id else None,
        },
    )
    return assignment


async def grant_break_glass(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    granter: Principal,
    principal_id: UUID,
    role_slug: str,
    reason: str,
    hours: int = 1,
) -> RoleAssignmentRow:
    """Emergency elevation: time-boxed, reason-required, audited (FR-349).

    Deliberately **not** subject to the no-self-grant rule of `grant_role` — the point
    of break-glass is to exceed what the granter normally holds. What replaces that
    protection is the expiry, the mandatory reason, the audit event flagged as break-glass,
    and the fact that it cannot be quiet.
    """
    if not reason.strip():
        raise PlatformError(
            "BREAK_GLASS_REASON_REQUIRED",
            "Break-glass requires a reason",
            422,
            "FR-349: emergency elevation is reason-required. An unexplained grant is a "
            "permission change wearing an emergency label.",
        )
    if not 0 < hours <= MAX_BREAK_GLASS_HOURS:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Break-glass window is too long",
            422,
            f"Maximum {MAX_BREAK_GLASS_HOURS} hours. A longer grant is a role change with "
            "a shorter paper trail.",
        )

    await require_permission(
        session,
        workspace_id=workspace_id,
        principal=granter,
        permission=Permission.ADMIN_BREAK_GLASS,
    )

    role = (
        await session.execute(
            select(RoleRow).where(
                RoleRow.workspace_id == workspace_id, RoleRow.slug == role_slug
            )
        )
    ).scalar_one_or_none()
    if role is None:
        raise PlatformError(
            "NOT_FOUND", "Role not found", 404, f"No role {role_slug!r} in this workspace."
        )

    # The database computes the expiry from the same `now()` as `created_at`, in the same
    # insert (ADR-2196): an expiry read from this process's clock is later than the transaction's
    # start, and a grant of the longest window would then exceed the database's bound.
    assignment = RoleAssignmentRow(
        workspace_id=workspace_id,
        principal_kind="user",
        principal_id=principal_id,
        role_id=role.id,
        scope_type=ScopeType.WORKSPACE.value,
        granted_by=granter.id,
        expires_at=func.now() + timedelta(hours=hours),
        reason=reason,
        break_glass=True,
    )
    session.add(assignment)
    await session.flush()
    await session.refresh(assignment, ["expires_at"])
    expires_at = assignment.expires_at
    assert expires_at is not None  # the insert above set it

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=granter,
        source=JobSource.API,
        action="break_glass.granted",
        entity_ref=f"role:{role_slug}@1",
        justification=reason,
        after={
            "assignment_id": str(assignment.id),
            "principal_id": str(principal_id),
            "role": role_slug,
            "expires_at": expires_at.isoformat(),
            "break_glass": True,
        },
    )
    _log.warning(
        "break-glass elevation granted",
        extra={"role": role_slug, "expires_at": expires_at.isoformat()},
    )
    return assignment
