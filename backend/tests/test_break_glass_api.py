"""`POST /api/v1/break-glass` (`06` FR-349, FR-347, FR-348; #1494, #1980).

The one route that creates an emergency elevation: a time-boxed, reason-required, audited grant of
one role, workspace-wide, to a member of the caller's workspace. Every test is database-backed and
is red before the route exists, where the route answers 404, or under the plant its docstring
names.

The rulings this file holds:

- **The permission first** (#1494 D2): a caller without `admin:break_glass` gets 403 whatever
  else is wrong with the request, through the route and through `rbac.grant_break_glass` alike.
- **Nothing is written on a refusal** (FR-348): every refusal asserts no new `role_assignments`
  row and no new Audit Event, compared before and after.
- **The Service Account refusal and the membership check are the route's, made first**, as on
  the role-assignment route (FR-349's order, amended 2026-12-14): the Service Account's 403
  (FR-347, #1884 item 3), then the non-member's 404, both before `grant_break_glass` checks the
  reason or the role, so a refused grant leaves no row, no event and no warning. A blank reason
  to a non-member is therefore the member's 404. `grant_break_glass` keeps its own Service
  Account refusal for a direct caller, and a request with two faults answers for the earlier
  stage.
- **An emergency grant may be made to oneself** (#1494, comment 7481631577).
- **No two identical live assignments, whatever kind each is** (#1980, both decisions of
  22 November 2026): an emergency grant over a live emergency grant of the same role is 409
  `BREAK_GLASS_ALREADY_ACTIVE`, whose detail gives the live grant's expiry and nothing else; over a
  live identical ordinary assignment it is 409 `ROLE_ALREADY_ASSIGNED`. The same role at another
  scope does not block, and an expired grant does not block.

Seeding runs through `seed_as_owner` (`conftest_db.py`) only, so no test here takes
`owner_database` and none needs an `OWNER_FIXTURE_USERS` row. The client is the fixed-clock,
fixture-built client of `test_management_rate_limit.py`: the app is built before `caplog`
attaches (#1894).
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from backend.tests.conftest_db import grant_roles_as_owner, seed_as_owner
from backend.tests.test_management_rate_limit import (  # noqa: F401  (client, admin_headers, set_limit: fixtures)
    _spy_management_count,
    _user_headers,
    admin_headers,
    client,
    set_limit,
)
from backend.tests.test_role_assignments_api import (
    _environment_id,
    _member,
    _other_workspace,
    _role_id,
    _rows,
    _seed_assignment,
    _service_account,
    _written,
)
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DEV_PRINCIPAL_HEADER
from app.db.models import AuditEventRow, RoleAssignmentRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import rbac
from model_schema import ActorKind, Principal, ScopeType, new_uuid7

URL = "/api/v1/break-glass"

#: A reason a person would write. It is stored in the row and in the event's `justification`, and
#: nowhere else.
REASON = "Incident 4471: the approver is unavailable and the rating fix is blocked."

#: The 201 body, exactly.
RESPONSE_FIELDS = {
    "id",
    "principal_id",
    "role",
    "expires_at",
    "break_glass",
    "granted_by",
    "created_at",
}

GRANTED = "break_glass.granted"

#: The warning `grant_break_glass` logs after a stored grant.
WARNING = "break-glass elevation granted"


# -- helpers ----------------------------------------------------------------------------------


def _body(principal_id: UUID, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "principal_id": str(principal_id),
        "role": "approver",
        "reason": REASON,
        "hours": 2,
    }
    body.update(over)
    return body


def _caller_id(headers: dict[str, str]) -> UUID:
    return UUID(headers[DEV_PRINCIPAL_HEADER])


async def _events(database: Database, workspace_id: UUID) -> list[AuditEventRow]:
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


async def _seed_emergency(
    workspace_id: UUID,
    principal_id: UUID,
    role: str,
    *,
    granted_by: UUID,
    created_ago: timedelta,
    lasts: timedelta,
) -> UUID:
    """An emergency grant written as the owner, created `created_ago` before the database's
    `now()` and lasting `lasts` (at most 8 hours, the database's bound). A grant created three
    hours ago that lasted two has expired; one created now that lasts one is live."""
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
                created_at=func.now() - created_ago,
                expires_at=func.now() - created_ago + lasts,
                reason="seeded emergency",
                break_glass=True,
            )
        )

    await seed_as_owner(seed)
    return row_id


async def _seed_scoped(
    workspace_id: UUID, principal_id: UUID, role: str, *, granted_by: UUID, environment: UUID
) -> None:
    """An ordinary live assignment of `role` at one Environment, written as the owner."""
    role_id = await _role_id(workspace_id, role)

    async def seed(session: AsyncSession) -> None:
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=principal_id,
                role_id=role_id,
                scope_type=ScopeType.ENVIRONMENT.value,
                scope_id=environment,
                granted_by=granted_by,
            )
        )

    await seed_as_owner(seed)


# -- the grant --------------------------------------------------------------------------------


@pytest.mark.req("FR-349")
async def test_an_admin_grants_a_time_boxed_role_with_a_reason(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """201 with the stored grant. The row is workspace-wide, flagged as an emergency grant, has
    the caller as its granter and the reason, and lasts exactly the hours sent: the database
    computes the expiry from the same `now()` as the creation time (ADR-2196)."""
    target = await _member(workspace_id)
    response = client.post(URL, json=_body(target), headers=admin_headers)
    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == RESPONSE_FIELDS
    assert body["break_glass"] is True
    assert body["principal_id"] == str(target)
    assert body["role"] == "approver"
    assert body["granted_by"] == str(_caller_id(admin_headers))

    (row,) = await _rows(database, workspace_id, target)
    assert str(row.id) == body["id"]
    assert row.break_glass is True
    assert row.scope_type == ScopeType.WORKSPACE.value
    assert row.scope_id is None
    assert row.granted_by == _caller_id(admin_headers)
    assert row.reason == REASON
    assert row.expires_at is not None
    assert row.expires_at - row.created_at == timedelta(hours=2)


@pytest.mark.req("FR-349")
async def test_the_grant_records_one_flagged_event_that_is_its_notification(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-349 (#1494 D4): until alerting exists, the `break_glass.granted` event is the
    notification. One event, its `justification` the reason, its `after` naming the assignment
    and the expiry. Plant: no audit call -> red."""
    target = await _member(workspace_id)
    response = client.post(URL, json=_body(target), headers=admin_headers)
    assert response.status_code == 201, response.text

    (event,) = await _events(database, workspace_id)
    (row,) = await _rows(database, workspace_id, target)
    assert event.justification == REASON
    assert event.after is not None
    assert event.after["assignment_id"] == str(row.id)
    assert event.after["principal_id"] == str(target)
    assert event.after["break_glass"] is True
    assert row.expires_at is not None
    assert event.after["expires_at"] == row.expires_at.isoformat()


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
async def test_an_admin_may_elevate_itself(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """#1494, comment 7481631577: the emergency grant is the one self-grant the platform allows.
    The database's `not_granted_by_principal` check admits it for an emergency grant."""
    admin = _caller_id(admin_headers)
    response = client.post(URL, json=_body(admin), headers=admin_headers)
    assert response.status_code == 201, response.text
    rows = [r for r in await _rows(database, workspace_id, admin) if r.break_glass]
    assert len(rows) == 1
    assert rows[0].granted_by == admin


# -- refusals ---------------------------------------------------------------------------------


@pytest.mark.req("FR-349")
@pytest.mark.parametrize(
    ("over", "code"),
    [
        pytest.param({"reason": ""}, "BREAK_GLASS_REASON_REQUIRED", id="empty-reason"),
        pytest.param({"reason": "   \n\t"}, "BREAK_GLASS_REASON_REQUIRED", id="blank-reason"),
        pytest.param({"reason": "x" * 2001}, "VALIDATION_FAILED", id="reason-of-2001"),
        pytest.param({"hours": 0}, "VALIDATION_FAILED", id="zero-hours"),
        pytest.param({"hours": 9}, "VALIDATION_FAILED", id="nine-hours"),
        pytest.param({"hours": -1}, "VALIDATION_FAILED", id="negative-hours"),
        pytest.param({"hours": True}, "VALIDATION_FAILED", id="hours-true"),
        pytest.param({"hours": "2"}, "VALIDATION_FAILED", id="hours-string"),
        pytest.param({"extra": 1}, "VALIDATION_FAILED", id="undeclared-field"),
    ],
)
async def test_a_reason_or_a_window_out_of_bounds_is_a_422_and_stores_nothing(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    over: dict[str, Any],
    code: str,
) -> None:
    """FR-349: reason-required (a blank reason is `BREAK_GLASS_REASON_REQUIRED`), at most 2000
    characters (#1494 D5), a window of 1 to 8 hours, and no field the body does not declare. The
    window is a JSON integer: `true` and `"2"` are refused, not read as hours. Red before the
    change, for those two: a one-hour and a two-hour grant were stored."""
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=_body(target, **over), headers=admin_headers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-349")
@pytest.mark.parametrize("case", ["member", "blank-reason", "unknown-role", "non-member"])
async def test_without_the_emergency_permission_the_answer_is_403_before_anything_else(
    client: TestClient,  # noqa: F811
    database: Database,
    workspace_id: UUID,
    grant: Any,
    case: str,
) -> None:
    """#1494 D2: an Analyst gets 403 `PERMISSION_DENIED` whatever else is wrong with the
    request. Nothing is written."""
    analyst = await _user_headers(grant, workspace_id, "analyst")
    target = await _member(workspace_id) if case != "non-member" else new_uuid7()
    body = {
        "member": _body(target),
        "blank-reason": _body(target, reason="   "),
        "unknown-role": _body(target, role="no_such_role"),
        "non-member": _body(target),
    }[case]
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=body, headers=analyst)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-349")
async def test_grant_break_glass_checks_the_permission_before_the_reason(
    database: Database, workspace_id: UUID, grant: Any
) -> None:
    """#1494 D2, at the function: a caller without `admin:break_glass` who sends a blank reason
    is refused for the permission (403), not for the reason (422). Red before the change: the
    reason was checked first."""
    analyst = _caller_id(await _user_headers(grant, workspace_id, "analyst"))
    target = await _member(workspace_id)
    caller = Principal(kind=ActorKind.USER, id=analyst)
    with pytest.raises(PlatformError) as refused:
        async with database.session() as session, session.begin():
            await rbac.grant_break_glass(
                session,
                workspace_id=workspace_id,
                granter=caller,
                principal_id=target,
                role_slug="approver",
                reason="   ",
                hours=1,
            )
    assert refused.value.status_code == 403
    assert refused.value.code == "PERMISSION_DENIED"


@pytest.mark.req("FR-347")
@pytest.mark.req("FR-349")
async def test_grant_break_glass_refuses_a_service_account_itself(
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-349's order (amended 2026-12-14): `grant_break_glass` keeps its own Service Account
    refusal, with the route's 403 and text, for a direct caller. The account is a member, so no
    membership answer could stand in for it. Red when that refusal is removed: the row is
    stored."""
    account = await _service_account(workspace_id, member=True)
    admin = Principal(kind=ActorKind.USER, id=_caller_id(admin_headers))
    before = await _written(database, [workspace_id], [account])
    with pytest.raises(PlatformError) as refused:
        async with database.session() as session, session.begin():
            await rbac.grant_break_glass(
                session,
                workspace_id=workspace_id,
                granter=admin,
                principal_id=account,
                role_slug="approver",
                reason=REASON,
                hours=1,
            )
    assert refused.value.status_code == 403
    assert refused.value.code == "PERMISSION_DENIED"
    assert refused.value.title == "Cannot grant a role to a service account"
    assert await _written(database, [workspace_id], [account]) == before


@pytest.mark.req("FR-349")
@pytest.mark.parametrize(
    ("case", "status", "code"),
    [
        pytest.param("no-permission", 403, "PERMISSION_DENIED", id="no-permission-and-nine-hours"),
        pytest.param(
            "service-account-blank-reason",
            403,
            "PERMISSION_DENIED",
            id="service-account-and-blank-reason",
        ),
        pytest.param(
            "service-account-unknown-role",
            403,
            "PERMISSION_DENIED",
            id="service-account-and-unknown-role",
        ),
        pytest.param(
            "service-account-nine-hours",
            422,
            "VALIDATION_FAILED",
            id="service-account-and-nine-hours",
        ),
        pytest.param(
            "non-member-nine-hours", 422, "VALIDATION_FAILED", id="non-member-and-nine-hours"
        ),
        pytest.param(
            "blank-reason-unknown-role",
            422,
            "BREAK_GLASS_REASON_REQUIRED",
            id="blank-reason-and-unknown-role",
        ),
    ],
)
async def test_two_faults_at_once_get_the_earlier_stages_answer(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    grant: Any,
    case: str,
    status: int,
    code: str,
) -> None:
    """FR-349's order at each boundary: permission, body, Service Account, membership, reason,
    role. A request with two faults answers for the earlier stage. The Service Account here is a
    member, so its 403 is not the membership's 404. Red when the role is looked up before the
    reason: the last case answers 404."""
    headers = admin_headers
    if case == "no-permission":
        headers = await _user_headers(grant, workspace_id, "analyst")
    if case.startswith("service-account"):
        target = await _service_account(workspace_id, member=True)
    elif case.startswith("non-member"):
        target = new_uuid7()
    else:
        target = await _member(workspace_id)
    body = {
        "no-permission": _body(target, hours=9),
        "service-account-blank-reason": _body(target, reason="   "),
        "service-account-unknown-role": _body(target, role="no_such_role"),
        "service-account-nine-hours": _body(target, hours=9),
        "non-member-nine-hours": _body(target, hours=9),
        "blank-reason-unknown-role": _body(target, reason="   ", role="no_such_role"),
    }[case]
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=body, headers=headers)
    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-349")
async def test_an_unknown_role_is_a_404_and_stores_nothing(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    target = await _member(workspace_id)
    before = await _written(database, [workspace_id], [target])
    response = client.post(URL, json=_body(target, role="no_such_role"), headers=admin_headers)
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-347")
@pytest.mark.req("FR-349")
@pytest.mark.parametrize("member", [False, True], ids=["not-a-member", "a-member"])
async def test_a_service_account_grantee_is_a_403_and_stores_nothing(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    member: bool,
) -> None:
    """FR-347 (#1884 item 3): a Service Account is never granted a role, an emergency one
    included. The same 403 and text as `grant_role`'s, member or not. Red before the change: a
    row was written."""
    account = await _service_account(workspace_id, member=member)
    before = await _written(database, [workspace_id], [account])
    response = client.post(URL, json=_body(account), headers=admin_headers)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert response.json()["title"] == "Cannot grant a role to a service account"
    assert await _written(database, [workspace_id], [account]) == before


@pytest.mark.req("FR-348")
@pytest.mark.req("FR-349")
@pytest.mark.parametrize("who", ["unknown", "member-of-another-workspace"])
async def test_a_grantee_who_is_not_a_member_is_a_404_and_leaves_no_trace(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    who: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#1494, comment 7068300922: 404 "no such member", with no row, no event and no warning,
    because the check is made before the grant is stored. Plant: the membership check after the
    grant, relying on the rollback -> red on the warning.

    `caplog` is taken after `client`, which builds the app (#1894); the probe record proves the
    capture is live."""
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
    assert await _events(database, workspace_id) == []
    assert [r.getMessage() for r in caplog.records if r.name == "app.rbac"] == [
        "probe: the capture is live"
    ]
    assert [r for r in caplog.records if r.getMessage() == WARNING] == []


@pytest.mark.req("FR-349")
async def test_a_blank_reason_to_a_non_member_is_the_members_404(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """FR-349's order (amended 2026-12-14): the route checks the membership before
    `grant_break_glass` checks the reason, so a blank reason to a non-member answers the
    member's 404, not the reason's 422. Red before the change: the route answers 404 with no
    member detail; under the plant that checks the membership after the reason, 422."""
    stranger = new_uuid7()
    before = await _written(database, [workspace_id], [stranger])
    response = client.post(URL, json=_body(stranger, reason="   "), headers=admin_headers)
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"
    assert "no such member" in str(response.json()["detail"]).lower()
    assert await _written(database, [workspace_id], [stranger]) == before


# -- one live grant of a role (#1980) --------------------------------------------------------


@pytest.mark.req("FR-349")
async def test_a_second_live_emergency_grant_is_a_409_that_gives_only_the_live_expiry(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """#1980 (22 November 2026): one emergency elevation of one role for one principal is one
    window. A second grant while the first is live is 409 `BREAK_GLASS_ALREADY_ACTIVE`; its
    detail gives the live grant's expiry and nothing else. Nothing is written. Red before the
    change: two rows."""
    target = await _member(workspace_id)
    first = client.post(URL, json=_body(target), headers=admin_headers)
    assert first.status_code == 201, first.text
    before = await _written(database, [workspace_id], [target])

    second = client.post(URL, json=_body(target, hours=4), headers=admin_headers)

    assert second.status_code == 409, second.text
    problem = second.json()
    assert problem["code"] == "BREAK_GLASS_ALREADY_ACTIVE"
    (row,) = await _rows(database, workspace_id, target)
    assert row.expires_at is not None
    assert row.expires_at.isoformat() in problem["detail"]
    for unsent in (str(row.id), str(row.role_id), REASON, str(_caller_id(admin_headers))):
        assert unsent not in second.text
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-349")
async def test_a_live_identical_ordinary_assignment_blocks_an_emergency_grant(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
) -> None:
    """#1980 (the follow-up of 22 November 2026): an emergency grant of a role the principal
    already holds live at the same scope by an ordinary assignment is 409
    `ROLE_ALREADY_ASSIGNED`: there is nothing to elevate. Nothing is written."""
    target = await _member(workspace_id)
    await _seed_assignment(workspace_id, target, "approver", granted_by=_caller_id(admin_headers))
    before = await _written(database, [workspace_id], [target])

    response = client.post(URL, json=_body(target), headers=admin_headers)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "ROLE_ALREADY_ASSIGNED"
    assert await _written(database, [workspace_id], [target]) == before


@pytest.mark.req("FR-349")
@pytest.mark.parametrize("held", ["at-one-environment", "expired-emergency", "expired-ordinary"])
async def test_what_does_not_block_an_emergency_grant(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    held: str,
) -> None:
    """#1980: an assignment of the same role at another scope is not identical, and an expired
    one is not live; neither blocks. The grant is 201 and the earlier row stays as it was."""
    target = await _member(workspace_id)
    admin = _caller_id(admin_headers)
    if held == "at-one-environment":
        environment = await _environment_id(database, "uat")
        await _seed_scoped(
            workspace_id, target, "approver", granted_by=admin, environment=environment
        )
    elif held == "expired-emergency":
        await _seed_emergency(
            workspace_id,
            target,
            "approver",
            granted_by=admin,
            created_ago=timedelta(hours=3),
            lasts=timedelta(hours=2),
        )
    else:
        await _seed_assignment(
            workspace_id, target, "approver", granted_by=admin, expires_in=-timedelta(hours=1)
        )

    response = client.post(URL, json=_body(target), headers=admin_headers)

    assert response.status_code == 201, response.text
    assert len(await _rows(database, workspace_id, target)) == 2


@pytest.mark.req("FR-349")
async def test_two_identical_emergency_grants_at_once_store_one(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    database: Database,
    workspace_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1980: the same lock serialises the two rules. Two identical grants at once give one 201,
    one 409 `BREAK_GLASS_ALREADY_ACTIVE`, one row and one event. The window is widened as on the
    role-assignment route: a flush carrying a new role assignment waits first. Plant: no
    duplicate read for an emergency grant -> [201, 201] and two rows -> red."""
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
    assert refused.json()["code"] == "BREAK_GLASS_ALREADY_ACTIVE"
    assert len(await _rows(database, workspace_id, target)) == 1
    assert len(await _events(database, workspace_id)) == 1


# -- the management limit ---------------------------------------------------------------------


@pytest.mark.req("FR-452")
async def test_a_403_is_not_counted_against_the_management_limit_and_a_404_is(
    client: TestClient,  # noqa: F811
    admin_headers: dict[str, str],  # noqa: F811
    set_limit: Any,  # noqa: F811
    workspace_id: UUID,
    grant: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`07` FR-452: the refusal by permission leaves the count unchanged; an Admin's request for
    an unknown role is counted once and answers 404."""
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
