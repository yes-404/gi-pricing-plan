"""FR-343 (dated 2026-12-14): an Environment-scoped route answers 404 for an unknown
Environment before it checks permission, because Environment names are deployment-wide and are
not confidential among members of any workspace in the deployment. That order is acceptable
only because a principal that is a member of no workspace never reaches it: the caller's
workspace is resolved first, in the route's dependencies, and is refused with 403
`UNAUTHENTICATED` before the handler looks the Environment up.

These tests pin that order for a non-member on each of the five Environment writes: an unknown
Environment is a 403, never a 404, so the answer says nothing about which Environments exist.
Each body is the authorisation sweep's valid body for that route (`RESOURCE_BACKED`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from backend.tests.test_api_authorisation_sweep import RESOURCE_BACKED
from fastapi.testclient import TestClient

from app.api.deps import DEV_PRINCIPAL_HEADER
from model_schema import new_uuid7

UNKNOWN = "no-such-environment"

#: The five Environment writes, each with the sweep's valid body and the unknown Environment.
ENVIRONMENT_WRITES = [
    pytest.param(
        method,
        path.replace("{env}", UNKNOWN),
        body,
        id=path.rsplit("/", 1)[-1],
    )
    for (method, path), (_, body) in sorted(RESOURCE_BACKED.items())
    if path.startswith("/api/v1/environments/{env}/")
]


def test_the_non_member_cases_are_the_five_environment_writes() -> None:
    """The parametrisation below is derived from the sweep's table; this holds it to the five
    Environment writes, so a table change cannot shrink it unnoticed."""
    assert sorted(case.id for case in ENVIRONMENT_WRITES) == [
        "deployment-requests",
        "deployments",
        "rollback",
        "routing",
        "shadow",
    ]


@pytest.mark.req("FR-343")
@pytest.mark.parametrize(("method", "path", "body"), ENVIRONMENT_WRITES)
def test_a_member_of_no_workspace_is_refused_before_the_environment_is_looked_up(
    api_client: TestClient, workspace_id: UUID, method: str, path: str, body: dict[str, Any]
) -> None:
    """A principal with no membership anywhere names an Environment that does not exist and
    a valid body: 403 `UNAUTHENTICATED`, not 404. A 404 here would tell a non-member which
    Environment names exist."""
    headers = {DEV_PRINCIPAL_HEADER: str(new_uuid7()), "Workspace-Id": str(workspace_id)}
    response = api_client.request(method, path, headers=headers, json=body)
    assert response.status_code != 404, response.json()
    assert response.status_code == 403, response.json()
    assert response.json().get("code") == "UNAUTHENTICATED", response.json()
