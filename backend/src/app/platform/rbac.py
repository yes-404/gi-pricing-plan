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

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RoleAssignmentRow, RoleRow, ServiceAccountRow, WorkspaceMemberRow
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
    "refuse_self_grant",
    "refuse_service_account",
    "require_permission",
    "seed_builtin_roles",
    "store_role_assignment",
]

_log = get_logger("app.rbac")

#: FR-349 wants break-glass time-boxed. A grant measured in days is not an emergency
#: measure, it is a role change with a shorter paper trail.
MAX_BREAK_GLASS_HOURS = 8

#: The permissions the platform checks with an Environment as the resource: promoting a
#: deployment (`deployments.py`) and configuring shadow scoring (`shadow.py`). Every role holding
#: one of these also holds `settings:read`, under which the Environments can be listed: a role
#: that can write to an Environment can see the Environments it writes to. `create_role` holds
#: custom roles to it, and a test holds this set equal to what the routes check (FR-344, decided
#: 2026-12-11). It is a role-design guard, no longer FR-343's condition for answering "not
#: found" before the permission check, which rests on membership since 2026-12-14.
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


def _live() -> ColumnElement[bool]:
    """A role assignment is live when it is not revoked and its expiry, if any, is after the
    transaction's time (FR-345, FR-349). `now()` is the time the transaction's rows and events
    are stamped with, so the permission read, the duplicate rule and the writers read one clock:
    an assignment expiring exactly at that time is not live."""
    return and_(
        RoleAssignmentRow.revoked_at.is_(None),
        or_(RoleAssignmentRow.expires_at.is_(None), RoleAssignmentRow.expires_at > func.now()),
    )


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
                _live(),
            )
        )
    ).all()

    granted: set[Permission] = set()
    for assignment, role in rows:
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
                _live(),
            )
        )
    ).all()
    return any(permission.value in role.permissions for _assignment, role in rows)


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
            f"a role listing {', '.join(writes)} also lists settings:read (FR-344)",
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


def refuse_self_grant(granter: Principal, principal_id: UUID) -> None:
    """Refuse a grant whose grantee is the granter itself (FR-348).

    Compares ids only, never `principal_kind`: `effective_permissions` selects assignments by
    `principal_id` alone, so a kind-aware check could be bypassed by passing a different kind
    with the granter's own id (or a Service Account's id).
    """
    if principal_id == granter.id:
        raise PlatformError(
            "PERMISSION_DENIED",
            "Cannot grant a role to yourself",
            403,
            "A principal cannot grant a role to itself (FR-348).",
        )


async def refuse_service_account(session: AsyncSession, principal_id: UUID) -> None:
    """Refuse a grant whose grantee is a Service Account (FR-347, FR-389).

    The grantee is looked up by id, whatever `principal_kind` says (assignments resolve by id
    alone), and in any workspace, so the answer is the same for an account of this workspace and
    one of another. Reads only; a refusal writes nothing.
    """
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


async def require_member(session: AsyncSession, workspace_id: UUID, principal_id: UUID) -> None:
    """Refuse a grant whose grantee is not a member of the workspace (FR-345, FR-349): 404, the
    same answer for an id that names nobody and for a member of another workspace. Reads only;
    a refusal writes nothing. Each grant route calls it before the grant is stored."""
    member = await session.scalar(
        select(WorkspaceMemberRow.id).where(
            WorkspaceMemberRow.workspace_id == workspace_id,
            WorkspaceMemberRow.user_id == principal_id,
        )
    )
    if member is None:
        raise PlatformError(
            "NOT_FOUND", "Member not found", 404, "No such member in this workspace."
        )


#: Namespace of the role-assignment advisory lock, distinct from the audit chain's
#: (`0x47495041`), the blob digests' (`0x47495042`) and the dataset versions' (`0x47495044`).
_ASSIGNMENT_LOCK_NAMESPACE = 0x4749_5052  # "GIPR"


def _assignment_lock_key(
    workspace_id: UUID,
    principal_id: UUID,
    role_id: UUID,
    scope_type: ScopeType,
    scope_id: UUID | None,
) -> int:
    """Map an assignment's identity to a signed 32-bit advisory-lock key.

    The first four bytes of a BLAKE2b digest over the identity's string forms. A collision costs
    contention between two unrelated assignments, never correctness: the lock only serialises
    the live-duplicate read and the insert that follows it.
    """
    identity = "|".join(
        (
            str(workspace_id),
            str(principal_id),
            str(role_id),
            scope_type.value,
            "" if scope_id is None else str(scope_id),
        )
    )
    digest = hashlib.blake2b(identity.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big", signed=True)


async def _lock_assignment(
    session: AsyncSession,
    workspace_id: UUID,
    principal_id: UUID,
    role_id: UUID,
    scope_type: ScopeType,
    scope_id: UUID | None,
) -> None:
    """Serialise writers of one assignment identity.

    Transaction-scoped, so it releases on commit or rollback without an explicit unlock: an
    unlock that a failure path could skip would block every later grant of the same identity.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)").bindparams(
            ns=_ASSIGNMENT_LOCK_NAMESPACE,
            key=_assignment_lock_key(workspace_id, principal_id, role_id, scope_type, scope_id),
        )
    )


def _already_assigned() -> PlatformError:
    return PlatformError(
        "ROLE_ALREADY_ASSIGNED",
        "This role is already assigned",
        409,
        "The principal already holds this role at this scope.",
    )


def _emergency_grant_live(expires_at: datetime) -> PlatformError:
    # The live grant's expiry and nothing else: not its id, its reason or who granted it (FR-349).
    return PlatformError(
        "BREAK_GLASS_ALREADY_ACTIVE",
        "An emergency grant of this role is already live",
        409,
        f"An emergency grant of this role is live until {expires_at.isoformat()}.",
    )


async def store_role_assignment(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    principal_kind: str,
    principal_id: UUID,
    role_id: UUID,
    scope_type: ScopeType,
    scope_id: UUID | None,
    granted_by: UUID | None,
    expires_at: datetime | ColumnElement[Any] | None = None,
    reason: str | None = None,
    break_glass: bool = False,
) -> RoleAssignmentRow:
    """The one writer of a role assignment (FR-345, #1980).

    No two identical live assignments: the same workspace, principal, role, scope kind and
    scope id are never both live. The rule is held here, in one place, and a census test fails
    if any other code inserts the row:

    1. a transaction-scoped advisory lock on the assignment's identity, so two concurrent
       writers of the same identity are serialised and the second reads the first's row;
    2. the live-duplicate read, for either kind of write: an identical row of either kind that
       is live at the transaction's time (`_live`, the one fragment the permission read uses
       too) refuses the write. The code says which kind the live row is (FR-345, FR-349):
       a live emergency grant gives 409 `BREAK_GLASS_ALREADY_ACTIVE`, with its expiry and
       nothing else; a live ordinary assignment gives 409 `ROLE_ALREADY_ASSIGNED`, naming
       nothing the caller did not send;
    3. the insert, flushed.

    `expires_at` is a timestamp or a SQL expression (an emergency grant's expiry is computed by
    the database in the insert). Every refusal the caller owes (permission, self-grant,
    Service Account, membership, role lookup) is made before this is called.
    """
    await _lock_assignment(session, workspace_id, principal_id, role_id, scope_type, scope_id)

    # An emergency row first, so the answer names an emergency grant whenever one is live.
    live = (
        await session.execute(
            select(RoleAssignmentRow.break_glass, RoleAssignmentRow.expires_at)
            .where(
                RoleAssignmentRow.workspace_id == workspace_id,
                RoleAssignmentRow.principal_id == principal_id,
                RoleAssignmentRow.role_id == role_id,
                RoleAssignmentRow.scope_type == scope_type.value,
                RoleAssignmentRow.scope_id.is_not_distinct_from(scope_id),
                _live(),
            )
            .order_by(RoleAssignmentRow.break_glass.desc())
            .limit(1)
        )
    ).first()
    if live is not None:
        live_break_glass, live_expires_at = live
        if not live_break_glass:
            raise _already_assigned()
        if live_expires_at is None:  # `break_glass_is_time_boxed_and_justified` forbids it
            raise RuntimeError("a live emergency grant has no expiry")
        raise _emergency_grant_live(live_expires_at)

    assignment = RoleAssignmentRow(
        workspace_id=workspace_id,
        principal_kind=principal_kind,
        principal_id=principal_id,
        role_id=role_id,
        scope_type=scope_type.value,
        scope_id=scope_id,
        granted_by=granted_by,
        expires_at=expires_at,
        reason=reason,
        break_glass=break_glass,
    )
    session.add(assignment)
    await session.flush()
    return assignment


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

    # Before the role lookup, so a self-grant of an unknown role answers 403, not 404.
    refuse_self_grant(granter, principal_id)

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

    # Refused before any insert and before the audit record.
    await refuse_service_account(session, principal_id)

    assignment = await store_role_assignment(
        session,
        workspace_id=workspace_id,
        principal_kind=principal_kind,
        principal_id=principal_id,
        role_id=role.id,
        scope_type=scope_type,
        scope_id=scope_id,
        granted_by=granter.id,
    )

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

    Refuses in FR-349's order, writing nothing before the last step: 403 without
    `admin:break_glass`, before any other check; 422 for a blank reason or a window out of
    bounds; 404 for an unknown role; 403 for a Service Account grantee (FR-347), with the text
    of an ordinary grant's refusal; then the store, whose duplicate rule answers 409. The
    route makes the Service Account and membership checks first, as the role-assignment route
    does; this function keeps its own Service Account refusal for a direct caller, and does
    not know membership, as `grant_role` does not.
    """
    await require_permission(
        session,
        workspace_id=workspace_id,
        principal=granter,
        permission=Permission.ADMIN_BREAK_GLASS,
    )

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

    await refuse_service_account(session, principal_id)

    # The database computes the expiry from the same `now()` as `created_at`, in the same
    # insert (ADR-2196): an expiry read from this process's clock is later than the transaction's
    # start, and a grant of the longest window would then exceed the database's bound.
    assignment = await store_role_assignment(
        session,
        workspace_id=workspace_id,
        principal_kind="user",
        principal_id=principal_id,
        role_id=role.id,
        scope_type=ScopeType.WORKSPACE,
        scope_id=None,
        granted_by=granter.id,
        expires_at=func.now() + timedelta(hours=hours),
        reason=reason,
        break_glass=True,
    )
    await session.refresh(assignment, ["expires_at"])
    expires_at = assignment.expires_at
    if expires_at is None:  # the insert above set it; checked, not assumed
        raise RuntimeError("grant_break_glass stored an emergency grant without its expiry")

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
