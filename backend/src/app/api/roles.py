"""Roles over HTTP (`06` §5.1, FR-344).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/roles` | One page of the workspace's roles, built-in and custom together |
| `POST` | `/api/v1/roles` | **201** Create a custom role |

Both need `admin:manage_roles`, held by the route's own dependency, so a caller without it is
refused before anything is read. A role's slug is its key; a role cannot be edited or deleted
here (an edit would change what every existing assignment confers, which is its own decision).

A holder of `admin:manage_roles` may list any permission of the vocabulary in a role it
creates, as the rule decided for grants says (#1843): creating a role confers nothing on its
creator, because assigning a role is a separate right that these routes do not offer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.authz import requires
from app.api.deps import Caller
from app.api.pagination import (
    COUNT_CAP,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Page,
    decode_cursor,
    encode_cursor,
)
from app.api.responses import problems
from app.db.models import RoleRow
from app.db.session import Database
from app.platform import rbac
from model_schema import Permission

__all__ = ["router"]

router = APIRouter(tags=["platform"])

ManageRoles = Annotated[Caller, Depends(requires(Permission.ADMIN_MANAGE_ROLES))]

#: The body's slug rule: `rbac.SLUG_PATTERN`, anchored. The writer checks the same rule itself.
SLUG_PATTERN = f"^{rbac.SLUG_PATTERN}$"


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(_database)]


class CreateRole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(pattern=SLUG_PATTERN, examples=["claims_reviewer"])
    description: str | None = None
    permissions: list[Permission] = Field(
        min_length=1,
        description="Any permission of the vocabulary; a role that lists none confers nothing.",
    )


class RoleView(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    slug: str
    description: str | None
    permissions: list[Permission]
    builtin: bool
    created_at: datetime


class RoleFilter(BaseModel):
    """`GET /roles`'s query string: the page, and nothing else (a mistyped parameter is a 422)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    cursor: str | None = None


RoleFilterDep = Annotated[RoleFilter, Query()]


def _view(row: RoleRow) -> RoleView:
    return RoleView(
        slug=row.slug,
        description=row.description,
        permissions=[Permission(value) for value in row.permissions],
        builtin=row.builtin,
        created_at=row.created_at,
    )


@router.get(
    "/roles",
    summary="List the workspace's roles",
    responses=problems(401, 403, 422),
)
async def list_roles(
    caller: ManageRoles, database: DatabaseDep, filters: RoleFilterDep
) -> Page[RoleView]:
    """One page, in creation order: the built-in roles first, then the custom ones. The built-in
    roles come first only because they are seeded before any custom role."""
    after = decode_cursor(filters.cursor)
    async with database.session() as session:
        rows, total = await rbac.list_roles(
            session,
            workspace_id=caller.workspace_id,
            limit=filters.limit,
            count_cap=COUNT_CAP,
            after=after,
        )
    has_more = len(rows) > filters.limit
    page_rows = list(rows[: filters.limit])
    return Page[RoleView](
        items=[_view(row) for row in page_rows],
        next_cursor=encode_cursor(page_rows[-1].id) if has_more and page_rows else None,
        total_estimate=total,
    )


@router.post(
    "/roles",
    summary="Create a custom role",
    status_code=status.HTTP_201_CREATED,
    responses=problems(401, 403, 409, 422),
)
async def create_role(body: CreateRole, caller: ManageRoles, database: DatabaseDep) -> RoleView:
    """**201** with the role. A slug already in use, a built-in slug included, is a 409."""
    async with database.unit_of_work() as session:
        row = await rbac.create_role(
            session,
            workspace_id=caller.workspace_id,
            creator=caller.principal,
            slug=body.slug,
            description=body.description,
            permissions=body.permissions,
        )
        return _view(row)
