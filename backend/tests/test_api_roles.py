"""The role routes (`06` §5.1, FR-343, FR-344): `GET /api/v1/roles` and `POST /api/v1/roles`.

Both routes need `admin:manage_roles`. Following the rule #1843 decided for grants, a holder of that
permission may put any permission of the vocabulary into a role it creates: creating a role confers
nothing on its creator, because assigning a role is a separate right that these routes do not offer.

Plain sync tests over the database-backed `api_client`, dev-auth headers from a granted role, as
`test_peril_structures_api.py` does.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
import pytest_asyncio
from backend.tests.conftest_db import grant_roles_as_owner, seed_as_owner
from backend.tests.test_api_datasets import _headers
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import Settings
from app.db.models import RoleRow, WorkspaceMemberRow
from app.db.session import Database
from app.platform import rbac, workspaces
from model_schema import BUILTIN_ROLES, ActorKind, Permission, Principal, new_uuid7

API_SRC = Path(__file__).resolve().parents[1] / "src" / "app" / "api"


@pytest.fixture
def client(api_client: TestClient) -> TestClient:
    """The shared DB-backed client, under the name this module's tests use."""
    return api_client


@pytest_asyncio.fixture
async def admin(workspace_id, principal, grant) -> dict[str, str]:
    """The built-in Admin: `admin:manage_roles`, and the read permissions."""
    await grant("admin")
    return _headers(principal.id, workspace_id)


@pytest_asyncio.fixture
async def stranger(workspace_id, database) -> dict[str, str]:
    """Authenticated into this workspace, holding nothing.

    A member with no role, so the refusal is the permission answering and not the membership check.
    """
    stranger_id = new_uuid7()
    async with database.unit_of_work() as session:
        await workspaces.ensure_workspace(session, workspace_id=workspace_id)

    async def seed(session: Any) -> None:
        session.add(WorkspaceMemberRow(user_id=stranger_id, workspace_id=workspace_id))

    await seed_as_owner(seed)
    return _headers(stranger_id, workspace_id)


@pytest_asyncio.fixture
async def analyst(workspace_id, grant) -> dict[str, str]:
    """An Analyst: the read permissions and more, and not `admin:manage_roles`. A caller that holds
    permissions, unlike `stranger`, shows that the gate is this permission and not any other."""
    analyst_id = new_uuid7()
    await grant("analyst", principal_id=analyst_id)
    return _headers(analyst_id, workspace_id)


def _run[T](work: Callable[[Database], Awaitable[T]]) -> T:
    """Run one coroutine on a loop of our own, disposing the engine it opened (the blocking
    `TestClient` cannot be mixed with an async fixture in a sync test)."""
    from backend.tests.conftest_db import test_database_url

    loop = asyncio.new_event_loop()
    try:
        database = Database(Settings(database_url=test_database_url()))
        try:
            return loop.run_until_complete(work(database))
        finally:
            loop.run_until_complete(database.dispose())
    finally:
        loop.close()


def _roles_named(workspace_id: UUID, slug: str) -> int:
    async def count(database: Database) -> int:
        async with database.session() as session:
            return int(
                await session.scalar(
                    select(func.count())
                    .select_from(RoleRow)
                    .where(RoleRow.workspace_id == workspace_id, RoleRow.slug == slug)
                )
                or 0
            )

    return _run(count)


def _slug() -> str:
    return f"custom_role_{new_uuid7().hex[-8:]}"


def _create(client: TestClient, headers: dict[str, str], slug: str, **overrides: Any) -> Any:
    body: dict[str, Any] = {
        "slug": slug,
        "description": "A custom role.",
        "permissions": ["model:read", "dataset:read"],
        **overrides,
    }
    return client.post("/api/v1/roles", json=body, headers=headers)


@pytest.mark.req("FR-344")
def test_a_role_is_created_and_listed_as_not_built_in(
    client: TestClient, admin: dict[str, str]
) -> None:
    slug = _slug()
    created = _create(client, admin, slug, description="Reviews claims.")
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["slug"], body["builtin"]) == (slug, False)
    assert body["permissions"] == ["dataset:read", "model:read"]
    assert body["description"] == "Reviews claims."

    listed = client.get("/api/v1/roles", headers=admin)
    assert listed.status_code == 200, listed.text
    (item,) = [row for row in listed.json()["items"] if row["slug"] == slug]
    assert item["builtin"] is False
    assert item["permissions"] == ["dataset:read", "model:read"]


@pytest.mark.req("FR-344")
@pytest.mark.parametrize("slug", ["ab", "claims_reviewer", "a1_2", "a" + "b" * 62])
def test_a_slug_of_lower_case_letters_digits_and_underscores_is_accepted(
    client: TestClient, admin: dict[str, str], slug: str
) -> None:
    """From 2 to 63 characters, the first a lower-case letter (the pattern the maintainer ruled)."""
    created = _create(client, admin, slug)
    assert created.status_code == 201, created.text
    assert created.json()["slug"] == slug


@pytest.mark.req("FR-344")
@pytest.mark.parametrize(
    "slug", ["", "a", "Upper", "1starts_with_a_digit", "has-hyphen", "has space", "x" * 64]
)
def test_a_slug_outside_the_pattern_is_refused_and_stores_nothing(
    client: TestClient, admin: dict[str, str], workspace_id: UUID, slug: str
) -> None:
    response = _create(client, admin, slug)
    assert response.status_code == 422, response.text
    assert _roles_named(workspace_id, slug) == 0


@pytest.mark.req("FR-344")
@pytest.mark.parametrize(
    "permissions", [["model:read", "not:a_permission"], ["MODEL:READ"], [], "model:read"]
)
def test_a_permission_outside_the_vocabulary_or_an_empty_role_is_refused_and_stores_nothing(
    client: TestClient, admin: dict[str, str], workspace_id: UUID, permissions: Any
) -> None:
    """**Negative.** The vocabulary is `model_schema.Permission`; a role listing nothing confers
    nothing."""
    slug = _slug()
    response = _create(client, admin, slug, permissions=permissions)
    assert response.status_code == 422, response.text
    assert _roles_named(workspace_id, slug) == 0


@pytest.mark.req("FR-344")
def test_a_slug_already_in_use_is_a_409_and_the_first_role_is_unchanged(
    client: TestClient, admin: dict[str, str], workspace_id: UUID
) -> None:
    slug = _slug()
    assert _create(client, admin, slug, permissions=["model:read"]).status_code == 201
    again = _create(client, admin, slug, permissions=["dataset:read"])
    assert again.status_code == 409, again.text
    assert again.json()["code"] == "ROLE_ALREADY_EXISTS"
    assert _roles_named(workspace_id, slug) == 1
    (item,) = [
        row
        for row in client.get("/api/v1/roles", headers=admin).json()["items"]
        if row["slug"] == slug
    ]
    assert item["permissions"] == ["model:read"]


@pytest.mark.req("FR-344")
def test_a_built_in_slug_is_a_409_and_the_built_in_role_is_unchanged(
    client: TestClient, admin: dict[str, str], workspace_id: UUID
) -> None:
    response = _create(client, admin, "approver", permissions=["model:read"])
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "ROLE_ALREADY_EXISTS"
    (item,) = [
        row
        for row in client.get("/api/v1/roles", headers=admin).json()["items"]
        if row["slug"] == "approver"
    ]
    assert item["builtin"] is True
    assert item["permissions"] == sorted(p.value for p in BUILTIN_ROLES["approver"])


@pytest.mark.req("FR-344")
def test_the_role_list_is_cursor_paginated_in_creation_order(
    client: TestClient, admin: dict[str, str]
) -> None:
    created = [_slug() for _ in range(3)]
    for slug in created:
        assert _create(client, admin, slug).status_code == 201
    seen: list[str] = []
    cursor: str | None = None
    totals: set[int] = set()
    while True:
        url = "/api/v1/roles?limit=4" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=admin)
        assert page.status_code == 200, page.text
        body = page.json()
        assert len(body["items"]) <= 4
        seen += [row["slug"] for row in body["items"]]
        totals.add(body["total_estimate"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == len(BUILTIN_ROLES) + 3
    assert [slug for slug in seen if slug in created] == created
    assert totals == {len(BUILTIN_ROLES) + 3}


@pytest.mark.req("FR-343")
@pytest.mark.req("FR-344")
@pytest.mark.parametrize("who", ["stranger", "analyst"])
def test_listing_roles_without_manage_roles_is_refused(
    client: TestClient, admin: dict[str, str], request: pytest.FixtureRequest, who: str
) -> None:
    """**Negative.** The permission answers before any lookup: `stranger` is a member holding
    nothing and the Analyst holds other permissions, so the 403 is neither an empty list that
    happens to look the same nor any permission answering for this one."""
    headers = request.getfixturevalue(who)
    response = client.get("/api/v1/roles", headers=headers)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"


@pytest.mark.req("FR-343")
@pytest.mark.req("FR-344")
@pytest.mark.parametrize("who", ["stranger", "analyst"])
def test_creating_a_role_without_manage_roles_is_refused_and_stores_nothing(
    client: TestClient,
    admin: dict[str, str],
    request: pytest.FixtureRequest,
    workspace_id: UUID,
    who: str,
) -> None:
    """**Negative.** The refusal comes before the body is read for a duplicate, and nothing is
    stored."""
    slug = _slug()
    response = client.post(
        "/api/v1/roles",
        json={"slug": slug, "description": None, "permissions": ["model:read"]},
        headers=request.getfixturevalue(who),
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert _roles_named(workspace_id, slug) == 0


@pytest.mark.req("FR-344")
def test_the_role_list_stops_at_the_workspace_boundary(
    client: TestClient, admin: dict[str, str], workspace_id: UUID
) -> None:
    """**Negative.** A role of another workspace is not listed, and the built-in roles of this one
    are. The page and its count hold exactly this workspace's roles: on a database holding many
    workspaces, a list without its workspace condition would still leave the newest role of
    another workspace past the first page, so its absence alone proves nothing."""
    elsewhere = _slug()

    async def seed(session: Any) -> None:
        session.add(
            RoleRow(
                workspace_id=new_uuid7(),
                slug=elsewhere,
                description="a role in another workspace",
                permissions=["model:read"],
                builtin=False,
            )
        )

    _run(lambda _database: seed_as_owner(seed))
    response = client.get("/api/v1/roles", headers=admin)
    assert response.status_code == 200, response.text
    page = response.json()
    slugs = {item["slug"] for item in page["items"]}
    assert elsewhere not in slugs
    assert slugs == set(BUILTIN_ROLES), slugs
    assert page["total_estimate"] == len(BUILTIN_ROLES), page["total_estimate"]


@pytest.mark.req("FR-344")
def test_a_role_may_confer_a_permission_its_creator_does_not_hold(
    client: TestClient, workspace_id: UUID, principal: Principal
) -> None:
    """The rule #1843 decided for grants, stated in the test's name so it is visible: the creator
    holds `admin:manage_roles` and nothing else, and the role it creates lists
    `approval:decide`. Creating the role does not give the creator that permission, because
    assigning a role is a separate right that these routes do not add."""
    creator = new_uuid7()
    slug = _slug()

    async def seed_creator(session: Any) -> None:
        await rbac.seed_builtin_roles(session, workspace_id)
        session.add(
            RoleRow(
                workspace_id=workspace_id,
                slug="roles_manager_only",
                description="holds admin:manage_roles and nothing else",
                permissions=["admin:manage_roles"],
                builtin=False,
            )
        )

    async def prepare(_database: Database) -> None:
        await grant_roles_as_owner(workspace_id, creator, workspace=True, membership=True)
        await seed_as_owner(seed_creator)
        await grant_roles_as_owner(workspace_id, creator, "roles_manager_only")

    _run(prepare)
    headers = _headers(creator, workspace_id)
    response = client.post(
        "/api/v1/roles",
        json={"slug": slug, "description": None, "permissions": ["approval:decide"]},
        headers=headers,
    )
    assert response.status_code == 201, response.text

    async def held(database: Database) -> tuple[frozenset[Permission], list[str]]:
        creator_principal = Principal(kind=ActorKind.USER, id=creator, display="creator")
        async with database.session() as session:
            permissions = await rbac.effective_permissions(
                session, workspace_id=workspace_id, principal=creator_principal
            )
            role = (
                await session.execute(
                    select(RoleRow).where(
                        RoleRow.workspace_id == workspace_id, RoleRow.slug == slug
                    )
                )
            ).scalar_one()
        return permissions, list(role.permissions)

    creator_holds, role_lists = _run(held)
    assert role_lists == ["approval:decide"]
    assert Permission.APPROVAL_DECIDE not in creator_holds
    assert creator_holds == frozenset({Permission.ADMIN_MANAGE_ROLES})


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-345")
@pytest.mark.req("FR-349")
def test_each_grant_route_reaches_only_its_own_grant_function() -> None:
    """A name of a grant function in a module under `app/api` is a route that reaches it. The
    role-assignment route reaches `grant_role` (FR-345, built 2026-12-14) and the emergency-grant
    route reaches `grant_break_glass` (FR-349); no route reaches the one writer
    `store_role_assignment`, which makes neither function's checks and writes no event."""
    watched = {"grant_role", "grant_break_glass", "store_role_assignment"}
    reached = sorted(
        f"{path.name}: {node.attr if isinstance(node, ast.Attribute) else node.id}"
        for path in API_SRC.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if (isinstance(node, ast.Attribute) and node.attr in watched)
        or (isinstance(node, ast.Name) and node.id in watched)
    )
    assert reached == ["break_glass.py: grant_break_glass", "role_assignments.py: grant_role"]


@pytest.mark.req("FR-344")
@pytest.mark.req("FR-345")
@pytest.mark.req("FR-349")
def test_the_app_registers_the_role_assignment_and_break_glass_routes(
    client: TestClient,
) -> None:
    paths = set(cast(Any, client.app).openapi()["paths"])
    assert {p for p in paths if "role-assignments" in p} == {"/api/v1/role-assignments"}
    assert {p for p in paths if "break-glass" in p} == {"/api/v1/break-glass"}
    assert "/api/v1/roles" in paths


def _refused_fields(response: Any) -> list[str]:
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_FAILED", response.text
    return [error["field"] for error in response.json()["errors"]]


@pytest.mark.req("FR-343")
@pytest.mark.req("FR-344")
@pytest.mark.parametrize("write", ["deployment:promote", "admin:manage_settings"])
def test_a_role_with_an_environment_write_and_no_settings_read_is_a_422(
    client: TestClient, admin: dict[str, str], workspace_id: UUID, write: str
) -> None:
    """**Negative.** The route answers the writer's refusal as a 422 naming `permissions`, and
    stores nothing."""
    slug = _slug()
    response = _create(client, admin, slug, permissions=[write])
    assert _refused_fields(response) == ["permissions"]
    assert _roles_named(workspace_id, slug) == 0


@pytest.mark.req("FR-344")
@pytest.mark.parametrize("permission", ["admin:break_glass", "score:execute", "score:batch"])
def test_a_role_listing_the_emergency_or_a_scoring_permission_is_a_422(
    client: TestClient, admin: dict[str, str], workspace_id: UUID, permission: str
) -> None:
    """**Negative.** A custom role may not list `admin:break_glass`, `score:execute` or
    `score:batch`: 422 naming `permissions`, and nothing is stored."""
    slug = _slug()
    response = _create(client, admin, slug, permissions=[permission, "settings:read"])
    assert _refused_fields(response) == ["permissions"]
    assert _roles_named(workspace_id, slug) == 0


@pytest.mark.req("FR-344")
@pytest.mark.parametrize(
    "slug", ["approver\n", chr(0x0430) + "pprover_x"], ids=["trailing_newline", "cyrillic_a"]
)
def test_a_slug_with_a_trailing_newline_or_a_look_alike_letter_is_a_422(
    client: TestClient, admin: dict[str, str], workspace_id: UUID, slug: str
) -> None:
    """**Negative.** Neither is a slug: 422, and nothing is stored."""
    response = _create(client, admin, slug)
    assert response.status_code == 422, response.text
    assert _roles_named(workspace_id, slug) == 0
