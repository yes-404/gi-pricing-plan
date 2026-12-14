"""`POST /api/v1/role-assignments` (`06` FR-345, FR-347, FR-348; #1494).

The route assigns a built-in or custom role to a member of the caller's workspace, workspace-wide
or at one Dataset or Environment. Every test is database-backed and is red before the route
exists, where the route answers 404, or under the plant its docstring names.

The rulings this file holds (plan-1494-next-v1 §3.1 and §6, as ruled):

- **Nothing is written on a refusal** (FR-348): every refusal asserts no new
  `role_assignments` row and no new Audit Event, compared before and after.
- **The Service-Account refusal (FR-347) and the membership check are the route's, before
  `grant_role`**. The Service Account's 403 comes before the non-member's 404, and is
  the same answer, status and body, whether the account is a member, is not, or belongs to
  another workspace.
- **A scoped Approver still cannot decide**: the last test of this file pins it.
- **"Live" is read on the database's clock**; an expired or revoked identical row does
  not block a new assignment.

Seeding runs through `seed_as_owner` (`conftest_db.py`) only, so no test here takes
`owner_database` and none needs an `OWNER_FIXTURE_USERS` row. The client is the fixed-clock,
fixture-built client of `test_management_rate_limit.py`: the app is built before `caplog`
attaches (#1894, `test_caplog_app_build.py`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from backend.tests.conftest_db import grant_roles_as_owner, seed_as_owner
from backend.tests.test_approval_scope import (
    _decide,
    _decisions,
    _status,
    _two_environments,
)
from backend.tests.test_approval_scope import _grant as _grant_directly
from backend.tests.test_management_rate_limit import (  # noqa: F401  (client, admin_headers, set_limit: fixtures)
    _spy_management_count,
    _user_headers,
    admin_headers,
    client,
    set_limit,
)
from fastapi.testclient import TestClient
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DEV_PRINCIPAL_HEADER
from app.db.models import (
    AuditEventRow,
    DatasetRow,
    EnvironmentRow,
    RoleAssignmentRow,
    RoleRow,
    ServiceAccountRow,
    WorkspaceMemberRow,
)
from app.db.session import Database
from app.errors import PlatformError
from app.platform import approvals, rbac
from app.platform.rbac import ResourceRef
from model_schema import ActorKind, Permission, Principal, ScopeType, new_uuid7

URL = "/api/v1/role-assignments"

#: The 201 body, exactly.
RESPONSE_FIELDS = {
    "id",
    "principal_id",
    "role",
    "scope_type",
    "scope_id",
    "granted_by",
    "created_at",
}

#: The field error's fixed text (#1494, 2026-11-19).
NOT_YET_ASSIGNABLE = "this scope kind is declared and not yet assignable (FR-345)"

GRANTED = "role_assignment.granted"


# -- helpers ----------------------------------------------------------------------------------


def _body(principal_id: UUID, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"principal_id": str(principal_id), "role": "approver"}
    body.update(over)
    return body


async def _member(workspace_id: UUID) -> UUID:
    """A workspace member holding no role: a membership row and nothing else, so every assignment
    row it has was made by the route under test. The workspace must exist (a fixture that
    granted a role created it)."""
    member = new_uuid7()
    await grant_roles_as_owner(workspace_id, member, membership=True)
    return member


async def _other_workspace() -> UUID:
    """A second workspace, its row and built-in roles written as the owner."""
    other = new_uuid7()
    await grant_roles_as_owner(other, new_uuid7(), workspace=True)
    return other


async def _environment_id(database: Database, slug: str) -> UUID:
    """One of the migration's Environments (`dev`, `uat`, `prod`), deployment-wide (ADR-710)."""
    async with database.session() as session:
        found = await session.scalar(select(EnvironmentRow.id).where(EnvironmentRow.slug == slug))
    assert found is not None
    return found


async def _dataset(workspace_id: UUID) -> UUID:
    """A Dataset of `workspace_id`, written as the owner."""
    dataset_id = new_uuid7()
    slug = f"ra-ds-{new_uuid7().hex[-8:]}"

    async def seed(session: AsyncSession) -> None:
        session.add(
            DatasetRow(
                id=dataset_id, workspace_id=workspace_id, slug=slug, name=slug, owner_id=new_uuid7()
            )
        )

    await seed_as_owner(seed)
    return dataset_id


async def _service_account(workspace_id: UUID, *, member: bool = False) -> UUID:
    """A Service Account of `workspace_id`; with `member`, a membership row under its id too, so
    the membership check alone would let it through."""
    account = ServiceAccountRow(
        workspace_id=workspace_id,
        slug=f"sa-{new_uuid7().hex[-12:]}",
        environments=["dev"],
        permissions=[],
    )

    async def seed(session: AsyncSession) -> None:
        session.add(account)
        await session.flush()
        if member:
            session.add(WorkspaceMemberRow(user_id=account.id, workspace_id=workspace_id))

    await seed_as_owner(seed)
    return account.id


async def _role_id(workspace_id: UUID, slug: str) -> UUID:
    async def read(session: AsyncSession) -> UUID:
        found = await session.scalar(
            select(RoleRow.id).where(RoleRow.workspace_id == workspace_id, RoleRow.slug == slug)
        )
        assert found is not None
        return found

    return await seed_as_owner(read)


async def _seed_assignment(
    workspace_id: UUID,
    principal_id: UUID,
    role: str,
    *,
    granted_by: UUID,
    expires_in: timedelta | None = None,
    revoked: bool = False,
) -> UUID:
    """An ordinary granted row, written as the owner (the application role holds no UPDATE, and
    a past expiry is not something the route writes). `expires_in` is read against the
    database's `now()`, the clock "live" is read on."""
    role_id = await _role_id(workspace_id, role)
    row_id = new_uuid7()

    async def seed(session: AsyncSession) -> None:
        session.add(
            RoleAssignmentRow(
                id=row_id,
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=principal_id,
                role_id=role_id,
                scope_type=ScopeType.WORKSPACE.value,
                scope_id=None,
                granted_by=granted_by,
                expires_at=None if expires_in is None else func.now() + expires_in,
                revoked_at=func.now() if revoked else None,
            )
        )

    await seed_as_owner(seed)
    return row_id


async def _rows(database: Database, workspace_id: UUID, principal_id: UUID) -> list[Any]:
    async with database.session() as session:
        return list(
            (
                await session.execute(
                    select(RoleAssignmentRow)
                    .where(
                        RoleAssignmentRow.workspace_id == workspace_id,
                        RoleAssignmentRow.principal_id == principal_id,
                    )
                    .order_by(RoleAssignmentRow.created_at, RoleAssignmentRow.id)
                )
            ).scalars()
        )


async def _granted_events(database: Database, workspace_id: UUID) -> list[AuditEventRow]:
    async with database.session() as session:
        return list(
            (
                await session.execute(
                    select(AuditEventRow)
                    .where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == GRANTED,
                    )
                    .order_by(AuditEventRow.sequence)
                )
            ).scalars()
        )


async def _written(
    database: Database, workspace_ids: Sequence[UUID], principal_ids: Sequence[UUID]
) -> tuple[int, int]:
    """(role assignments in any of the workspaces or for any of the principals, Audit Events in
    any of the workspaces). Read before and after a refusal: equal means nothing was written."""
    async with database.session() as session:
        rows = await session.scalar(
            select(func.count())
            .select_from(RoleAssignmentRow)
            .where(
                or_(
                    RoleAssignmentRow.workspace_id.in_(workspace_ids),
                    RoleAssignmentRow.principal_id.in_(principal_ids),
                )
            )
        )
        events = await session.scalar(
            select(func.count())
            .select_from(AuditEventRow)
            .where(AuditEventRow.workspace_id.in_(workspace_ids))
        )
    return int(rows or 0), int(events or 0)


def _problem(response: Any) -> dict[str, Any]:
    """The problem body without its per-request trace id: what two refusals compare on."""
    body = dict(response.json())
    body.pop("trace_id", None)
    return body


# -- the assignment is made as sent ---------------------------------------------------


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
async def test_an_admin_assigns_a_role_at_an_environment(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    principal: Principal,
) -> None:
    """201. The row has scope `environment` and A's id, `granted_by` the caller and `seeded`
    false; one `role_assignment.granted` event carries the scope and the row's id as
    `assignment_id` (the reconciliation reads it)."""
    target = await _member(workspace_id)
    env_a = await _environment_id(database, "uat")
    response = client.post(
        URL,
        json=_body(target, scope_type="environment", scope_id=str(env_a)),
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == RESPONSE_FIELDS
    assert (body["principal_id"], body["role"]) == (str(target), "approver")
    assert (body["scope_type"], body["scope_id"]) == ("environment", str(env_a))
    assert body["granted_by"] == str(principal.id)

    (row,) = await _rows(database, workspace_id, target)
    assert str(row.id) == body["id"]
    assert (row.scope_type, row.scope_id) == ("environment", env_a)
    assert row.granted_by == principal.id
    assert row.seeded is False
    assert row.break_glass is False
    assert row.expires_at is None

    (event,) = await _granted_events(database, workspace_id)
    assert event.after is not None
    assert event.after["assignment_id"] == str(row.id)
    assert event.after["principal_id"] == str(target)
    assert event.after["role"] == "approver"
    assert (event.after["scope_type"], event.after["scope_id"]) == ("environment", str(env_a))


@pytest.mark.req("FR-345")
async def test_an_admin_assigns_a_role_at_a_dataset_and_workspace_wide(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """201 each, the scope stored as sent; `scope_type` defaults to `workspace`."""
    target = await _member(workspace_id)
    dataset = await _dataset(workspace_id)

    scoped = client.post(
        URL, json=_body(target, scope_type="dataset", scope_id=str(dataset)), headers=admin_headers
    )
    assert scoped.status_code == 201, scoped.text
    assert (scoped.json()["scope_type"], scoped.json()["scope_id"]) == ("dataset", str(dataset))

    wide = client.post(URL, json=_body(target), headers=admin_headers)
    assert wide.status_code == 201, wide.text
    assert (wide.json()["scope_type"], wide.json()["scope_id"]) == ("workspace", None)

    stored = {(r.scope_type, r.scope_id) for r in await _rows(database, workspace_id, target)}
    assert stored == {("dataset", dataset), ("workspace", None)}
    assert len(await _granted_events(database, workspace_id)) == 2


# -- the scope kind, the scope id and the body's bounds: 422 before any write ---------------


@pytest.mark.req("FR-345")
@pytest.mark.parametrize("kind", ["model_family", "rating_algorithm"])
async def test_a_declared_and_not_yet_assignable_scope_kind_is_a_422(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    kind: str,
) -> None:
    """FR-345: 422, one field error on `scope_type` with the fixed text, nothing
    written. Plant: accept the two kinds -> red."""
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id], [target])
    response = client.post(
        URL, json=_body(target, scope_type=kind, scope_id=str(new_uuid7())), headers=admin_headers
    )
    assert response.status_code == 422, response.text
    problem = response.json()
    assert problem["code"] == "VALIDATION_FAILED"
    assert [(e["field"], e["message"]) for e in problem["errors"]] == [
        ("scope_type", NOT_YET_ASSIGNABLE)
    ]
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-345")
@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(
            {"scope_type": "workspace", "scope_id": "00000000-0000-7000-8000-000000000001"},
            id="workspace-with-id",
        ),
        pytest.param({"scope_type": "dataset"}, id="dataset-without-id"),
        pytest.param({"scope_type": "environment"}, id="environment-without-id"),
        pytest.param({"scope_type": "dataset", "scope_id": None}, id="dataset-null-id"),
    ],
)
async def test_a_scope_id_that_does_not_fit_its_kind_is_a_422(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    shape: dict[str, Any],
) -> None:
    """A workspace-wide assignment with a `scope_id`, or a scoped one without: 422, nothing
    written. Plant: remove the shape check; the database's `scope_id_iff_scoped` raises and the
    answer is 500 -> red."""
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=_body(target, **shape), headers=admin_headers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_FAILED"
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-345")
@pytest.mark.parametrize(
    "role",
    [
        pytest.param("a" + "b" * 63, id="64-characters"),
        pytest.param("a" * 1000, id="1000-characters"),
        pytest.param("a", id="one-character"),
        pytest.param("Approver", id="upper-case"),
        pytest.param("1approver", id="leading-digit"),
        pytest.param("pricing-actuary", id="hyphen"),
        pytest.param("approver\n", id="trailing-newline"),
        pytest.param("", id="empty"),
    ],
)
async def test_a_role_outside_the_slug_pattern_is_a_422_naming_role(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    role: str,
) -> None:
    """The body bounds `role` by the role slug rule (`rbac.SLUG_PATTERN`, at most 63 characters,
    matched whole), not by a bare length: 422 naming `role`, nothing
    written, before any lookup."""
    assert rbac.SLUG_PATTERN == r"[a-z][a-z0-9_]{1,62}"  # the rule this test was written to
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=_body(target, role=role), headers=admin_headers)
    assert response.status_code == 422, response.text
    assert "role" in [e["field"] for e in response.json()["errors"]]
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-345")
@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"granted_by": "00000000-0000-7000-8000-000000000002"}, id="granted_by"),
        pytest.param({"seeded": True}, id="seeded"),
        pytest.param({"break_glass": True}, id="break_glass"),
        pytest.param({"expires_at": "2030-01-01T00:00:00Z"}, id="expires_at"),
        pytest.param({"principal_kind": "service_account"}, id="principal_kind"),
    ],
)
async def test_a_field_the_body_does_not_declare_is_a_422(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    extra: dict[str, Any],
) -> None:
    """The body is `extra="forbid"`: the caller cannot set the granter, provenance, an expiry or
    the principal's kind. 422, nothing written."""
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=_body(target, **extra), headers=admin_headers)
    assert response.status_code == 422, response.text
    assert await _written(database, [workspace_id], [target]) == before


# -- a scope that names nothing here ------------------------------------------------------


@pytest.mark.req("FR-345")
async def test_a_scope_that_names_nothing_here_is_the_same_404_for_every_cause(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-345: another workspace's Dataset and a Dataset id that names nothing answer the same
    404 body, and nothing is written. Plant: drop the workspace condition from the Dataset
    lookup; the first case answers 201 -> red. An Environment id that names nothing is a 404
    too."""
    target = await _member(workspace_id)
    other = await _other_workspace()
    foreign = await _dataset(other)
    before = await _written(database, [workspace_id, other], [target])

    answers = []
    for scope_id in (foreign, new_uuid7()):
        response = client.post(
            URL,
            json=_body(target, scope_type="dataset", scope_id=str(scope_id)),
            headers=admin_headers,
        )
        assert response.status_code == 404, response.text
        answers.append(_problem(response))
    assert answers[0] == answers[1]
    assert str(foreign) not in str(answers[0])

    nowhere = client.post(
        URL,
        json=_body(target, scope_type="environment", scope_id=str(new_uuid7())),
        headers=admin_headers,
    )
    assert nowhere.status_code == 404, nowhere.text
    assert await _written(database, [workspace_id, other], [target]) == before


# -- the permission answers first; the limiter ------------------------------------------


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
@pytest.mark.parametrize(
    "case",
    ["member", "unknown-role", "unknown-dataset", "non-member", "bad-scope-kind"],
)
async def test_without_manage_roles_the_answer_is_403_before_any_lookup(
    client: TestClient,  # noqa: F811
    database: Database,
    workspace_id: UUID,
    grant: Any,
    case: str,
) -> None:
    """An Analyst (who holds permissions, but not `admin:manage_roles`) gets 403
    `PERMISSION_DENIED` whatever else is wrong with the request: an unknown role, a Dataset
    that names nothing, a grantee who is not a member, a scope kind not yet assignable. Nothing
    is written."""
    analyst = await _user_headers(grant, workspace_id, "analyst")
    target = await _member(workspace_id) if case != "non-member" else new_uuid7()
    body = {
        "member": _body(target),
        "unknown-role": _body(target, role="no_such_role"),
        "unknown-dataset": _body(target, scope_type="dataset", scope_id=str(new_uuid7())),
        "non-member": _body(target),
        "bad-scope-kind": _body(target, scope_type="model_family", scope_id=str(new_uuid7())),
    }[case]
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=body, headers=analyst)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-345")
async def test_a_403_is_not_counted_against_the_management_limit_and_a_404_is(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    set_limit: Any,  # noqa: F811
    workspace_id: UUID,
    grant: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`07` FR-452: the refusal by permission leaves the count unchanged; an Admin's
    request for an unknown role is counted once and answers 404."""
    await set_limit(1000)
    analyst = await _user_headers(grant, workspace_id, "analyst")
    target = await _member(workspace_id)
    calls = _spy_management_count(client, monkeypatch)

    before = len(calls)
    forbidden = client.post(URL, json=_body(target), headers=analyst)
    after_403 = len(calls)
    missing = client.post(URL, json=_body(target, role="no_such_role"), headers=admin_headers)
    after_404 = len(calls)

    assert forbidden.status_code == 403, forbidden.text
    assert missing.status_code == 404, missing.text
    assert after_403 - before == 0
    assert after_404 - after_403 == 1


# -- self-grant and Service Account -------------------------------------------------------


@pytest.mark.req("FR-348")
@pytest.mark.parametrize(
    "role",
    [
        pytest.param("approver", id="a-role-not-held"),
        # The Admin holds `admin` workspace-wide (the fixture's seeded row), so a duplicate
        # read placed before the self-grant would answer 409 here.
        pytest.param("admin", id="a-role-already-held"),
    ],
)
async def test_a_self_grant_is_a_403_and_never_a_409(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    principal: Principal,
    role: str,
) -> None:
    """FR-348 (#1494, comment 7068287904): the self-grant is refused first, before the
    duplicate read; 403
    `PERMISSION_DENIED`, nothing written. Plant: the duplicate read before the self-grant -> the
    held-role case answers 409 -> red."""
    before = await _written(database, [workspace_id], [principal.id])
    response = client.post(URL, json=_body(principal.id, role=role), headers=admin_headers)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert await _written(database, [workspace_id], [principal.id]) == before


@pytest.mark.req("FR-347")
@pytest.mark.req("FR-348")
async def test_a_service_account_grantee_is_the_same_403_member_or_not(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-347: a Service Account is never granted a role. The refusal is 403
    `PERMISSION_DENIED`, it comes before the membership check's 404, and it is one answer,
    status and body (bar the trace id), for an account of this workspace that is not a member,
    one that is, and one of another workspace. Nothing is written. Plant: the membership check
    before the Service-Account check -> the non-member cases answer 404 -> red."""
    other = await _other_workspace()
    accounts = {
        "not-a-member": await _service_account(workspace_id),
        "a-member": await _service_account(workspace_id, member=True),
        "of-another-workspace": await _service_account(other),
    }
    before = await _written(database, [workspace_id, other], list(accounts.values()))

    answers = {}
    for case, account in accounts.items():
        response = client.post(URL, json=_body(account), headers=admin_headers)
        answers[case] = (response.status_code, _problem(response))
    assert answers["not-a-member"][0] == 403, answers
    assert answers["not-a-member"][1]["code"] == "PERMISSION_DENIED"
    assert answers["a-member"] == answers["not-a-member"], answers
    assert answers["of-another-workspace"] == answers["not-a-member"], answers
    for account in accounts.values():
        assert str(account) not in str(answers["not-a-member"])
    assert await _written(database, [workspace_id, other], list(accounts.values())) == before


# -- a grantee who is not a member --------------------------------------------------------


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
@pytest.mark.parametrize("who", ["unknown", "member-of-another-workspace"])
async def test_a_grantee_who_is_not_a_member_is_a_404_and_leaves_no_trace(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    who: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FR-345 (mirroring #1494, comment 7068300922): 404 "no such member", with no row, no
    event and no log line. A membership of another workspace is not a membership of this one.
    Plant: the membership check removed -> red (201). This test does not pin where the check
    sits: the row and the event are in the request's one transaction, which the refusal rolls
    back, and an ordinary grant writes no log line, so a check moved after the insert gives the
    same 404 and leaves the same nothing. "Nothing is written on a refusal" is held by the
    transaction; the order the API can show is held by
    `test_a_service_account_grantee_is_the_same_403_member_or_not`.

    `caplog` is taken after `client`, which builds the app, so the app's logging setup does not
    remove `caplog`'s handler (#1894); the probe record proves the capture is live."""
    other = await _other_workspace()
    stranger = new_uuid7()
    if who == "member-of-another-workspace":
        await grant_roles_as_owner(other, stranger, membership=True)
    before = await _written(database, [workspace_id, other], [stranger])

    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        logging.getLogger("app.rbac").warning("probe: the capture is live")
        response = client.post(URL, json=_body(stranger), headers=admin_headers)

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"
    assert "no such member" in str(response.json()["detail"]).lower()
    assert await _written(database, [workspace_id, other], [stranger]) == before
    assert await _granted_events(database, workspace_id) == []

    assert [r.getMessage() for r in caplog.records if r.name == "app.rbac"] == [
        "probe: the capture is live"
    ]
    granted_lines = [
        r.getMessage()
        for r in caplog.records
        if "grant" in r.getMessage().lower() or str(stranger) in r.getMessage()
    ]
    assert granted_lines == []


# -- a duplicate live assignment ------------------------------------------------------------


@pytest.mark.req("FR-345")
async def test_an_identical_live_assignment_is_a_409_that_names_nothing_unsent(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """#1494, comment 7068070925: a live assignment of the same role to the same principal at
    the same
    scope, granted by someone else, makes the request 409 `ROLE_ALREADY_ASSIGNED`. The problem
    names nothing the caller did not send: not the existing row's id, not its granter. Nothing
    is written."""
    target = await _member(workspace_id)
    other_admin = new_uuid7()
    existing = await _seed_assignment(workspace_id, target, "approver", granted_by=other_admin)
    before = await _written(database, [workspace_id], [target])

    response = client.post(URL, json=_body(target), headers=admin_headers)
    assert response.status_code == 409, response.text
    problem = response.json()
    assert problem["code"] == "ROLE_ALREADY_ASSIGNED"
    assert str(existing) not in response.text
    assert str(other_admin) not in response.text
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-345")
async def test_the_same_assignment_twice_through_the_route_is_a_409(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """The second identical request is 409 `ROLE_ALREADY_ASSIGNED` and adds no row and no
    event."""
    target = await _member(workspace_id)
    first = client.post(URL, json=_body(target), headers=admin_headers)
    assert first.status_code == 201, first.text
    before = await _written(database, [workspace_id], [target])
    second = client.post(URL, json=_body(target), headers=admin_headers)
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "ROLE_ALREADY_ASSIGNED"
    assert first.json()["id"] not in second.text
    assert await _written(database, [workspace_id], [target]) == before
    assert len(await _granted_events(database, workspace_id)) == 1


@pytest.mark.req("FR-345")
@pytest.mark.parametrize(
    ("how", "blocks"),
    [
        pytest.param({"expires_in": timedelta(minutes=-5)}, False, id="expired"),
        pytest.param({"revoked": True}, False, id="revoked"),
        pytest.param({"expires_in": timedelta(hours=1)}, True, id="expiring-later"),
    ],
)
async def test_only_a_live_identical_assignment_blocks(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    how: dict[str, Any],
    blocks: bool,
) -> None:
    """#1980 "live": an identical row that has expired or was revoked does not block, and
    the new assignment is stored beside it; one that expires later is live and blocks. The
    expiry is set on the database's clock."""
    target = await _member(workspace_id)
    await _seed_assignment(workspace_id, target, "approver", granted_by=new_uuid7(), **how)
    response = client.post(URL, json=_body(target), headers=admin_headers)
    if blocks:
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "ROLE_ALREADY_ASSIGNED"
        assert len(await _rows(database, workspace_id, target)) == 1
    else:
        assert response.status_code == 201, response.text
        assert len(await _rows(database, workspace_id, target)) == 2


@pytest.mark.req("FR-345")
async def test_the_same_role_at_another_scope_is_not_a_duplicate(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """A control for the duplicate rule: identity is (principal, role, scope kind, scope id).
    The same role at two
    Environments and workspace-wide is three assignments."""
    target = await _member(workspace_id)
    uat = await _environment_id(database, "uat")
    prod = await _environment_id(database, "prod")
    for body in (
        _body(target),
        _body(target, scope_type="environment", scope_id=str(uat)),
        _body(target, scope_type="environment", scope_id=str(prod)),
    ):
        response = client.post(URL, json=body, headers=admin_headers)
        assert response.status_code == 201, response.text
    assert len(await _rows(database, workspace_id, target)) == 3


@pytest.mark.req("FR-345")
async def test_an_identical_assignment_at_a_dataset_is_a_409(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """The duplicate rule at a scope with an id: the second identical assignment at the same
    Dataset is 409 `ROLE_ALREADY_ASSIGNED`, and the same role at a second Dataset is not a
    duplicate. One row per Dataset is stored."""
    target = await _member(workspace_id)
    first_ds = await _dataset(workspace_id)
    second_ds = await _dataset(workspace_id)
    at_first = _body(target, scope_type="dataset", scope_id=str(first_ds))

    assert client.post(URL, json=at_first, headers=admin_headers).status_code == 201
    again = client.post(URL, json=at_first, headers=admin_headers)
    assert again.status_code == 409, again.text
    assert again.json()["code"] == "ROLE_ALREADY_ASSIGNED"
    at_second = _body(target, scope_type="dataset", scope_id=str(second_ds))
    assert client.post(URL, json=at_second, headers=admin_headers).status_code == 201
    assert sorted(r.scope_id for r in await _rows(database, workspace_id, target)) == sorted(
        [first_ds, second_ds]
    )


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-349")
@pytest.mark.parametrize("first", ["emergency", "ordinary"])
async def test_an_emergency_grant_and_an_identical_ordinary_one_block_each_other(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    first: str,
) -> None:
    """#1980 (both decisions of 22 November 2026): no two identical live assignments, whatever
    kind each is, and the code says which kind it met. Over a live emergency grant, an identical
    ordinary assignment through the route is 409 `BREAK_GLASS_ALREADY_ACTIVE`, whose detail gives
    the live grant's expiry; over a live ordinary one, the one writer refuses an identical
    emergency grant with 409 `ROLE_ALREADY_ASSIGNED`. One row stays. Red before the change: until
    then the rule was between ordinary assignments only, and both rows were stored."""
    target = await _member(workspace_id)
    role_id = await _role_id(workspace_id, "approver")

    async def emergency() -> None:
        async with database.session() as session, session.begin():
            await rbac.store_role_assignment(
                session,
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=target,
                role_id=role_id,
                scope_type=ScopeType.WORKSPACE,
                scope_id=None,
                granted_by=new_uuid7(),
                expires_at=func.now() + timedelta(hours=1),
                reason="an identical emergency grant",
                break_glass=True,
            )

    if first == "emergency":
        await emergency()
        response = client.post(URL, json=_body(target), headers=admin_headers)
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "BREAK_GLASS_ALREADY_ACTIVE"
        (live,) = await _rows(database, workspace_id, target)
        assert live.expires_at is not None
        assert live.expires_at.isoformat() in response.json()["detail"]
        assert live.break_glass is True
    else:
        response = client.post(URL, json=_body(target), headers=admin_headers)
        assert response.status_code == 201, response.text
        with pytest.raises(PlatformError) as refused:
            await emergency()
        assert refused.value.code == "ROLE_ALREADY_ASSIGNED"
        assert refused.value.status_code == 409
        (live,) = await _rows(database, workspace_id, target)
        assert live.break_glass is False


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-349")
@pytest.mark.parametrize(
    ("expiry", "live"),
    [
        pytest.param(timedelta(0), False, id="expires-at-the-transactions-time"),
        pytest.param(timedelta(microseconds=1), True, id="expires-one-microsecond-later"),
    ],
)
async def test_the_duplicate_rule_and_the_permission_read_share_the_transactions_time(
    database: Database,
    workspace_id: UUID,
    expiry: timedelta,
    live: bool,
) -> None:
    """FR-345 (2026-12-14): an assignment is live when its expiry is after the transaction's
    time, `now()`, the time the transaction's rows are stamped with. In one transaction, a grant
    that expires exactly at `now()` is not live for the duplicate rule (an identical grant is
    stored), for either permission read, or for the approval decision's role check (FR-354);
    one that expires a microsecond later is live for all four. The transaction is rolled back.
    The role check read the application's clock before, which is later than `now()`, so the
    later case was red there. The workspace row is seeded here; no fixture of this test creates
    it."""
    # The workspace row: this test takes no fixture that creates it.
    await grant_roles_as_owner(workspace_id, new_uuid7(), workspace=True)
    target = await _member(workspace_id)
    role_id = await _role_id(workspace_id, "approver")
    subject = Principal(kind=ActorKind.USER, id=target, display="clock@insurer.example")

    async def store(expires_at: Any) -> None:
        await rbac.store_role_assignment(
            session,
            workspace_id=workspace_id,
            principal_kind="user",
            principal_id=target,
            role_id=role_id,
            scope_type=ScopeType.WORKSPACE,
            scope_id=None,
            granted_by=new_uuid7(),
            expires_at=expires_at,
        )

    async with database.session() as session:
        transaction = await session.begin()
        try:
            await store(func.now() + expiry)
            held = await rbac.effective_permissions(
                session, workspace_id=workspace_id, principal=subject
            )
            anywhere = await rbac.holds_anywhere(
                session,
                workspace_id=workspace_id,
                principal=subject,
                permission=Permission.APPROVAL_DECIDE,
            )
            roles = await approvals._roles_of(session, workspace_id, subject, None)
            if live:
                with pytest.raises(PlatformError) as refusal:
                    await store(None)
                assert refusal.value.code == "ROLE_ALREADY_ASSIGNED"
            else:
                await store(None)  # not a duplicate: the first grant is not live
        finally:
            await transaction.rollback()
    assert (Permission.APPROVAL_DECIDE in held) is live
    assert anywhere is live
    assert ("approver" in roles) is live


# -- the role's workspace and a granter who holds the permission only at a scope --------------


@pytest.mark.req("FR-345")
async def test_a_role_of_another_workspace_is_a_404_and_nothing_is_written(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-345 (2026-12-07): the role is looked up in the caller's workspace only. A custom role
    that exists only in another workspace answers 404 "Role not found", the same as a slug that
    names nothing, and nothing is written."""
    other = await _other_workspace()
    slug = f"ra_other_{new_uuid7().hex[-8:]}"

    async def seed(session: AsyncSession) -> None:
        session.add(RoleRow(workspace_id=other, slug=slug, permissions=["approval:decide"]))

    await seed_as_owner(seed)
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id, other], [target])

    elsewhere = client.post(URL, json=_body(target, role=slug), headers=admin_headers)
    nowhere = client.post(URL, json=_body(target, role="ra_no_such_role"), headers=admin_headers)
    assert (elsewhere.status_code, nowhere.status_code) == (404, 404), elsewhere.text
    assert elsewhere.json()["title"] == nowhere.json()["title"] == "Role not found"
    assert await _written(database, [workspace_id, other], [target]) == before


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-348")
@pytest.mark.parametrize("where", ["workspace", "the-same-dataset"])
async def test_admin_held_only_at_a_dataset_cannot_assign_a_role(
    client: TestClient,  # noqa: F811
    database: Database,
    workspace_id: UUID,
    grant: Any,
    where: str,
) -> None:
    """FR-345 (2026-10-22): the route's permission check names no resource, so
    `admin:manage_roles` held only at a scope does not admit the caller, not even for an
    assignment at that same scope. 403 `PERMISSION_DENIED`, nothing written. The route can now
    make such a scoped Admin, so this is pinned on the route itself."""
    dataset_id = await _dataset(workspace_id)
    headers = await _user_headers(grant, workspace_id, "analyst")
    caller = Principal(
        kind=ActorKind.USER,
        id=UUID(headers[DEV_PRINCIPAL_HEADER]),
        display="scoped-admin@insurer.example",
    )
    await _grant_directly(
        database, workspace_id, caller, "admin", scope_type=ScopeType.DATASET, scope_id=dataset_id
    )
    target = await _member(workspace_id)
    body = (
        _body(target)
        if where == "workspace"
        else _body(target, scope_type="dataset", scope_id=str(dataset_id))
    )
    before = await _written(database, [workspace_id], [target])

    response = client.post(URL, json=body, headers=headers)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert await _written(database, [workspace_id], [target]) == before


# -- the race ------------------------------------------------------------------------------


@pytest.mark.req("FR-345")
async def test_two_concurrent_identical_assignments_store_one_row(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1494, comment 7068287904: two identical requests at once give exactly one 201, one 409
    `ROLE_ALREADY_ASSIGNED`, one row and one event.

    The window is widened without naming the writer's internals: a flush that carries a new
    role assignment waits first, so without the lock both requests read "no such row" before
    either inserts. With the transaction-scoped lock the second waits for the first to commit,
    then reads its row. Plant: no lock -> [201, 201] and two rows -> red."""
    real_flush = AsyncSession.flush

    async def slow_flush(self: AsyncSession, objects: Any = None) -> None:
        if any(isinstance(o, RoleAssignmentRow) for o in self.new):
            await asyncio.sleep(0.5)
        await real_flush(self, objects)

    target = await _member(workspace_id)

    def post() -> Any:
        return client.post(URL, json=_body(target), headers=admin_headers)

    with monkeypatch.context() as patched:
        patched.setattr(AsyncSession, "flush", slow_flush)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: post(), range(2)))

    assert sorted(r.status_code for r in responses) == [201, 409], [r.text for r in responses]
    refused = next(r for r in responses if r.status_code == 409)
    assert refused.json()["code"] == "ROLE_ALREADY_ASSIGNED"
    assert len(await _rows(database, workspace_id, target)) == 1
    assert len(await _granted_events(database, workspace_id)) == 1


# -- what the assignment confers ------------------------------------------------------


@pytest.mark.req("FR-345")
async def test_an_assignment_made_by_the_route_confers_its_permissions_only_on_its_resource(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """A control: `effective_permissions` with Environment A's resource includes the role's
    permissions; with Environment B's, and with no resource, it does not."""
    target = await _member(workspace_id)
    env_a = await _environment_id(database, "uat")
    env_b = await _environment_id(database, "prod")
    response = client.post(
        URL,
        json=_body(target, role="deployer", scope_type="environment", scope_id=str(env_a)),
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text

    subject = Principal(kind=ActorKind.USER, id=target, display="t@insurer.example")
    async with database.session() as session:
        at_a = await rbac.effective_permissions(
            session,
            workspace_id=workspace_id,
            principal=subject,
            resource=ResourceRef(ScopeType.ENVIRONMENT, env_a),
        )
        at_b = await rbac.effective_permissions(
            session,
            workspace_id=workspace_id,
            principal=subject,
            resource=ResourceRef(ScopeType.ENVIRONMENT, env_b),
        )
        nowhere = await rbac.effective_permissions(
            session, workspace_id=workspace_id, principal=subject
        )
    assert Permission.DEPLOYMENT_PROMOTE in at_a
    assert Permission.DEPLOYMENT_PROMOTE not in at_b
    assert Permission.DEPLOYMENT_PROMOTE not in nowhere


@pytest.mark.req("FR-345")
async def test_an_approver_assigned_at_one_environment_by_the_route_still_cannot_decide_there(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-345's precondition holds after the route lands. A principal holding
    `approver` only at Environment A, assigned through the route, with no workspace-wide
    `approval:decide`, is refused 403 `PERMISSION_DENIED` on A's deployment approval: the
    permission check's refusal, naming no resource, and nothing recorded.

    `deployer` (which the policy names, and which holds no `approval:decide`) is held
    workspace-wide, so the approver-role check passes and the refusal is the permission's."""
    (_, env_a_id), _env_b, request_a, _request_b = await _two_environments(database, workspace_id)
    target = await _member(workspace_id)
    response = client.post(
        URL,
        json=_body(target, role="approver", scope_type="environment", scope_id=str(env_a_id)),
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    approver = Principal(kind=ActorKind.USER, id=target, display="scoped@insurer.example")
    await _grant_directly(database, workspace_id, approver, "deployer")

    with pytest.raises(rbac.PermissionDeniedError) as refusal:
        await _decide(database, workspace_id, request_a, approver)

    assert (refusal.value.status_code, refusal.value.code) == (403, "PERMISSION_DENIED")
    assert refusal.value.permission is Permission.APPROVAL_DECIDE
    assert refusal.value.resource is None
    assert await _decisions(database, request_a) == 0
    assert await _status(database, request_a) == "review"
