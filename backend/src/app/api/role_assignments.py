"""Role assignments over HTTP (`06` §5.1, FR-345, FR-347, FR-348).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/role-assignments` | **201** Assign a role, workspace-wide or at one scope |

Needs `admin:manage_roles`, held by the route's own dependency, so a caller without it is
refused before anything is read. The scope kinds `workspace`, `dataset` and `environment` are
assignable; `model_family` and `rating_algorithm` are declared and not yet assignable (FR-345).

**Every refusal is made before anything is written** (FR-348): the shape of the scope, the
self-grant, the scope's existence, the Service Account (FR-347) and the membership are all
checked here, before `rbac.grant_role` stores the row and records the Audit Event. A refused
grant leaves no row, no event and no log line.

A scope's existence is a lookup of data, not a permission check: the assignment's target is
not a resource any check here is made against, so no resource reference is built.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.authz import requires
from app.api.deps import Caller
from app.api.responses import problems
from app.db.models import DatasetRow, EnvironmentRow, WorkspaceMemberRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import rbac
from model_schema import FieldError, Permission, ScopeType

__all__ = ["router"]

router = APIRouter(tags=["platform"])

ManageRoles = Annotated[Caller, Depends(requires(Permission.ADMIN_MANAGE_ROLES))]

#: The body's role rule: `rbac.SLUG_PATTERN`, anchored, which also bounds its length.
SLUG_PATTERN = f"^{rbac.SLUG_PATTERN}$"

#: FR-345 (added 2026-12-14, #1494): declared scope kinds that are not yet assignable.
NOT_YET_ASSIGNABLE: frozenset[ScopeType] = frozenset(
    {ScopeType.MODEL_FAMILY, ScopeType.RATING_ALGORITHM}
)

#: The fixed text of the field error for a scope kind in `NOT_YET_ASSIGNABLE`.
NOT_YET_ASSIGNABLE_MESSAGE = "this scope kind is declared and not yet assignable (FR-345)"


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(_database)]


class AssignRole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    principal_id: UUID
    role: str = Field(pattern=SLUG_PATTERN, examples=["approver"])
    scope_type: ScopeType = ScopeType.WORKSPACE
    scope_id: UUID | None = Field(
        default=None,
        description="Required for a scoped assignment; absent for a workspace-wide one.",
    )


class RoleAssignmentGranted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    principal_id: UUID
    role: str
    scope_type: ScopeType
    scope_id: UUID | None
    granted_by: UUID
    created_at: datetime


def _invalid(field: str, message: str) -> PlatformError:
    return PlatformError(
        "VALIDATION_FAILED",
        "Request validation failed",
        422,
        f"{message[0].upper()}{message[1:]}.",
        errors=(FieldError(field=field, code="VALIDATION_FAILED", message=message),),
    )


def _check_shape(body: AssignRole) -> None:
    """422 for a scope kind not yet assignable, and for a `scope_id` that does not fit its kind:
    a workspace-wide assignment names no scope, and a scoped one names exactly one."""
    if body.scope_type in NOT_YET_ASSIGNABLE:
        raise _invalid("scope_type", NOT_YET_ASSIGNABLE_MESSAGE)
    if body.scope_type is ScopeType.WORKSPACE:
        if body.scope_id is not None:
            raise _invalid("scope_id", "a workspace-wide assignment takes no scope_id")
    elif body.scope_id is None:
        raise _invalid("scope_id", "a scoped assignment needs a scope_id")


def _no_such_scope() -> PlatformError:
    # One answer for every cause: another workspace's Dataset and an id that names nothing are
    # not told apart, and the id is not echoed.
    return PlatformError(
        "NOT_FOUND", "Scope not found", 404, "The scope_id names nothing in this workspace."
    )


async def _scope_exists(
    session: AsyncSession, workspace_id: UUID, scope_type: ScopeType, scope_id: UUID
) -> bool:
    """Whether the assignment's scope names something here: a Dataset of the caller's workspace,
    or an Environment (deployment-wide, ADR-710). The scope kind is data here, not a resource
    any permission is checked against."""
    if scope_type is ScopeType.DATASET:
        found = await session.scalar(
            select(DatasetRow.id).where(
                DatasetRow.id == scope_id, DatasetRow.workspace_id == workspace_id
            )
        )
    elif scope_type is ScopeType.ENVIRONMENT:
        found = await session.scalar(select(EnvironmentRow.id).where(EnvironmentRow.id == scope_id))
    else:
        return False
    return found is not None


async def _require_member(session: AsyncSession, workspace_id: UUID, principal_id: UUID) -> None:
    """404 unless the grantee is a member of this workspace; a membership of another workspace
    is not one of this. Reads only."""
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


@router.post(
    "/role-assignments",
    summary="Assign a role to a member",
    status_code=status.HTTP_201_CREATED,
    responses=problems(401, 403, 404, 409, 422),
)
async def assign_role(
    body: AssignRole, caller: ManageRoles, database: DatabaseDep
) -> RoleAssignmentGranted:
    """**201** with the assignment. In order: 422 for the scope's shape; 403 for a self-grant
    (FR-348); 404 for a scope that names nothing here; 403 for a Service Account (FR-347); 404
    for a grantee who is not a member; 404 for an unknown role; 409 `ROLE_ALREADY_ASSIGNED` for
    an identical live assignment."""
    _check_shape(body)
    rbac.refuse_self_grant(caller.principal, body.principal_id)
    async with database.unit_of_work() as session:
        if body.scope_id is not None and not await _scope_exists(
            session, caller.workspace_id, body.scope_type, body.scope_id
        ):
            raise _no_such_scope()
        await rbac.refuse_service_account(session, body.principal_id)
        await _require_member(session, caller.workspace_id, body.principal_id)
        row = await rbac.grant_role(
            session,
            workspace_id=caller.workspace_id,
            granter=caller.principal,
            principal_kind="user",
            principal_id=body.principal_id,
            role_slug=body.role,
            scope_type=body.scope_type,
            scope_id=body.scope_id,
        )
        granted_by = row.granted_by
        if granted_by is None:  # `grant_role` stores the granter's id; checked, not assumed
            raise RuntimeError("grant_role stored a role assignment without its granter")
        return RoleAssignmentGranted(
            id=row.id,
            principal_id=row.principal_id,
            role=body.role,
            scope_type=ScopeType(row.scope_type),
            scope_id=row.scope_id,
            granted_by=granted_by,
            created_at=row.created_at,
        )
