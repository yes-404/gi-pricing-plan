"""Emergency grants over HTTP (`06` §5.1, FR-349).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/break-glass` | **201** Grant one role, workspace-wide, for 1 to 8 hours |

Needs `admin:break_glass`, held by the route's own dependency, so a caller without it is
refused before the body is validated (a body that is not JSON at all is 422 first, as on every
route). As on the role-assignment route, the route refuses a Service
Account grantee (FR-347) and then a grantee who is not a member; `rbac.grant_break_glass` then
checks the reason, the window and the role before it stores the row, records the
`break_glass.granted` Audit Event and logs the warning (FR-349's order). A refused grant leaves
no row, no event and no log line.

The holder of `admin:break_glass` may grant to itself (FR-349, the maintainer's decision of
2026-12-07): the controls are the reason, the expiry and the flagged audit event.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.authz import requires
from app.api.deps import Caller
from app.api.responses import problems
from app.db.session import Database
from app.platform import rbac
from model_schema import Permission

__all__ = ["router"]

router = APIRouter(tags=["platform"])

BreakGlass = Annotated[Caller, Depends(requires(Permission.ADMIN_BREAK_GLASS))]

#: The body's role rule: `rbac.SLUG_PATTERN`, anchored, which also bounds its length.
SLUG_PATTERN = f"^{rbac.SLUG_PATTERN}$"

#: FR-349: the longest reason an emergency grant takes.
MAX_REASON_LENGTH = 2000


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(_database)]


class GrantBreakGlass(BaseModel):
    model_config = ConfigDict(extra="forbid")

    principal_id: UUID
    role: str = Field(pattern=SLUG_PATTERN, examples=["approver"])
    # No lower bound here: a blank reason is `BREAK_GLASS_REASON_REQUIRED`, which
    # `grant_break_glass` raises after the permission check (FR-349's order).
    reason: str = Field(max_length=MAX_REASON_LENGTH)
    # Strict: JSON `true` or `"2"` is refused, never read as a number of hours.
    hours: int = Field(ge=1, le=rbac.MAX_BREAK_GLASS_HOURS, strict=True)


class BreakGlassGranted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    principal_id: UUID
    role: str
    expires_at: datetime
    break_glass: bool
    granted_by: UUID
    created_at: datetime


@router.post(
    "/break-glass",
    summary="Grant a role for an emergency",
    status_code=status.HTTP_201_CREATED,
    responses=problems(401, 403, 404, 409, 422),
)
async def grant_break_glass(
    body: GrantBreakGlass, caller: BreakGlass, database: DatabaseDep
) -> BreakGlassGranted:
    """**201** with the emergency grant. In FR-349's order: 403 without `admin:break_glass`;
    422 for a body out of bounds; 403 for a Service Account grantee; 404 for a grantee who is
    not a member; 422 for a blank reason; 404 for an unknown role; 409
    `BREAK_GLASS_ALREADY_ACTIVE` over a live emergency grant, or `ROLE_ALREADY_ASSIGNED` over
    a live ordinary one."""
    async with database.unit_of_work() as session:
        await rbac.refuse_service_account(session, body.principal_id)
        await rbac.require_member(session, caller.workspace_id, body.principal_id)
        row = await rbac.grant_break_glass(
            session,
            workspace_id=caller.workspace_id,
            granter=caller.principal,
            principal_id=body.principal_id,
            role_slug=body.role,
            reason=body.reason,
            hours=body.hours,
        )
        granted_by, expires_at = row.granted_by, row.expires_at
        if granted_by is None or expires_at is None:  # stored by the grant; checked, not assumed
            raise RuntimeError("grant_break_glass stored an emergency grant without its granter")
        return BreakGlassGranted(
            id=row.id,
            principal_id=row.principal_id,
            role=body.role,
            expires_at=expires_at,
            break_glass=row.break_glass,
            granted_by=granted_by,
            created_at=row.created_at,
        )
