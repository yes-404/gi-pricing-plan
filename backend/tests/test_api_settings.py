"""The settings endpoints (`07` §5.1, FR-446, FR-447, FR-448, FR-449)."""

from __future__ import annotations

import pytest
import pytest_asyncio
from backend.tests.conftest_db import seed_as_owner
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.api.deps import DEV_PRINCIPAL_HEADER
from app.config import Environment, Settings
from app.db.models import EnvironmentSettingRow
from app.main import create_app


@pytest.fixture
def api_settings() -> Settings:
    from backend.tests.conftest_db import test_blob_bucket, test_database_url
    from pydantic import SecretStr

    return Settings(
        environment=Environment.LOCAL,
        version="test",
        dev_auth_enabled=True,
        database_url=SecretStr(test_database_url()),
        # Shadows conftest's `api_settings`, so it inherits no bucket — set defensively,
        # not because this file reads a blob today (`conftest_db.test_blob_bucket`).
        blob_bucket=test_blob_bucket(),
    )


@pytest.fixture
def client(api_settings: Settings) -> TestClient:
    with TestClient(create_app(api_settings), raise_server_exceptions=False) as c:
        yield c


@pytest_asyncio.fixture
async def headers(workspace_id, principal, grant) -> dict[str, str]:
    await grant("admin")
    return {
        DEV_PRINCIPAL_HEADER: str(principal.id),
        "Workspace-Id": str(workspace_id),
    }


@pytest_asyncio.fixture
async def unprivileged_headers(workspace_id, principal, membership) -> dict[str, str]:
    """Authenticated, a member, and holding no role (W6b-11).

    The refusal the tests expect must come from the role check. Without membership the
    caller would be refused earlier with `UNAUTHENTICATED` and the permission
    declarations would go untested.
    """
    await membership()
    return {
        DEV_PRINCIPAL_HEADER: str(principal.id),
        "Workspace-Id": str(workspace_id),
    }


@pytest.mark.req("FR-446")
def test_reads_show_the_source_not_only_the_value(client: TestClient, headers) -> None:
    """FR-446: the effective value *and its source* are inspectable."""
    body = client.get("/api/v1/settings", headers=headers).json()
    psi = next(s for s in body if s["key"] == "validation.psi_warn_threshold")
    assert psi["effective_value"] == 0.10
    assert psi["resolved_from"] == "default"
    assert [c["source"] for c in psi["candidates"]] == ["env", "workspace", "default"]
    assert psi["constraints"] == {"min": 0.0, "max": 1.0}


@pytest.mark.req("FR-446")
def test_reads_carry_each_settings_declared_scope(client: TestClient, headers) -> None:
    """FR-446, `07` §4.4: every resolution says which levels its setting may be set at.

    The scope comes from the registry alone. A key that can be set at workspace level and
    one that cannot are told apart without the caller holding a list of its own (#1964).
    """
    body = client.get("/api/v1/settings", headers=headers).json()
    by_key = {s["key"]: s for s in body}
    assert by_key["validation.psi_warn_threshold"]["scope"] == "workspace"
    assert by_key["rating.trace_sample_rate"]["scope"] == "workspace_or_environment"
    # Environment-only: a workspace write is refused, and the read says so beforehand.
    assert by_key["features.date_routing_enabled"]["scope"] == "environment"
    assert all("scope" in s for s in body)


@pytest.mark.req("FR-446")
def test_scope_is_a_required_field_of_the_published_resolution(client: TestClient) -> None:
    """The field is required on every resolution the API returns, not optional."""
    schema = client.get("/openapi.json").json()["components"]["schemas"]["SettingResolution"]
    assert "scope" in schema["required"]


@pytest.mark.req("FR-446")
def test_a_workspace_update_returns_each_settings_declared_scope(
    client: TestClient, headers
) -> None:
    """FR-446, `07` §4.4: `PUT /api/v1/settings` shares `_resolution`, so it carries scope too."""
    response = client.put(
        "/api/v1/settings",
        json={"values": {"validation.psi_warn_threshold": 0.2}},
        headers=headers,
    )
    assert response.status_code == 200
    by_key = {s["key"]: s for s in response.json()}
    assert by_key["validation.psi_warn_threshold"]["scope"] == "workspace"
    assert by_key["features.date_routing_enabled"]["scope"] == "environment"
    assert all("scope" in s for s in by_key.values())


@pytest.mark.req("FR-446")
def test_an_environment_read_returns_each_settings_declared_scope(
    client: TestClient, headers
) -> None:
    """FR-446, `07` §4.4: `GET /api/v1/environments/{slug}/settings` carries scope too."""
    response = client.get("/api/v1/environments/uat/settings", headers=headers)
    assert response.status_code == 200
    by_key = {s["key"]: s for s in response.json()}
    assert by_key["rating.trace_sample_rate"]["scope"] == "workspace_or_environment"
    assert by_key["features.date_routing_enabled"]["scope"] == "environment"
    assert all("scope" in s for s in by_key.values())


@pytest_asyncio.fixture
async def clean_environment_settings():
    """Environments are deployment-wide, so a row written here would outlive the test."""
    yield

    async def _remove(session) -> None:
        await session.execute(delete(EnvironmentSettingRow))

    await seed_as_owner(_remove)


@pytest.mark.req("FR-446")
def test_an_environment_update_returns_each_settings_declared_scope(
    client: TestClient, headers, clean_environment_settings
) -> None:
    """FR-446, `07` §4.4: `PUT /api/v1/environments/{slug}/settings` carries scope too."""
    response = client.put(
        "/api/v1/environments/uat/settings",
        json={"values": {"rating.trace_sample_rate": 0.25}},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    by_key = {s["key"]: s for s in response.json()}
    assert by_key["rating.trace_sample_rate"]["scope"] == "workspace_or_environment"
    assert by_key["validation.psi_warn_threshold"]["scope"] == "workspace"
    assert all("scope" in s for s in by_key.values())


@pytest.mark.req("FR-448")
def test_updating_a_setting_changes_the_effective_value(
    client: TestClient, headers
) -> None:
    response = client.put(
        "/api/v1/settings",
        json={"values": {"validation.psi_warn_threshold": 0.2}},
        headers=headers,
    )
    assert response.status_code == 200
    psi = next(
        s for s in response.json() if s["key"] == "validation.psi_warn_threshold"
    )
    assert psi["effective_value"] == 0.2
    assert psi["resolved_from"] == "workspace"


@pytest.mark.req("FR-447")
def test_an_invalid_value_is_refused_with_a_typed_problem(
    client: TestClient, headers
) -> None:
    response = client.put(
        "/api/v1/settings",
        json={"values": {"validation.psi_warn_threshold": 5}},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "SETTING_INVALID"


@pytest.mark.req("FR-447")
def test_an_unknown_setting_is_a_404(client: TestClient, headers) -> None:
    response = client.put(
        "/api/v1/settings", json={"values": {"nope.nope": 1}}, headers=headers
    )
    assert response.status_code == 404


@pytest.mark.req("FR-449")
def test_flags_are_reported_as_flags(client: TestClient, headers) -> None:
    body = client.get("/api/v1/settings", headers=headers).json()
    flags = {s["key"]: s for s in body if s["feature_flag"]}
    assert "features.expression_objectives_enabled" in flags
    assert all(f["effective_value"] is False for f in flags.values())


@pytest.mark.req("FR-387")
def test_settings_require_authentication(api_settings: Settings) -> None:
    # The lifespan now checks the stores' tenant markers (FR-436), so the app needs a real
    # database and bucket even to prove it refuses an unauthenticated caller.
    settings = api_settings.model_copy(update={"dev_auth_enabled": False})
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        assert client.get("/api/v1/settings").status_code == 401


@pytest.mark.req("FR-16")
async def test_settings_are_scoped_to_the_callers_workspace(
    client: TestClient, headers, workspace_id, principal, database
) -> None:
    """Negative: an override in one workspace must not leak into another.

    The caller is granted `admin` in *both* workspaces, so the assertion is about data
    isolation rather than about being refused — without the second grant the request is
    denied at the permission layer and the test would pass without testing anything.
    """
    from sqlalchemy import select

    from app.db.models import RoleAssignmentRow, RoleRow, WorkspaceMemberRow
    from app.platform import rbac, workspaces
    from model_schema import ScopeType, new_uuid7

    client.put(
        "/api/v1/settings",
        json={"values": {"validation.psi_warn_threshold": 0.4}},
        headers=headers,
    )

    other_workspace = new_uuid7()
    async def _seed(session):
        # The workspace row must exist for the membership FK (FR-395), and the caller
        # must *be* a member here (W6b-11): the `Workspace-Id` header is checked against
        # the memberships the database holds, so a role without membership would now
        # refuse with `WORKSPACE_SCOPE_DENIED` instead of answering from the second
        # workspace. The caller is a member of both, so the header selects this one.
        await workspaces.ensure_workspace(session, workspace_id=other_workspace)
        await rbac.seed_builtin_roles(session, other_workspace)
        role = (
            await session.execute(
                select(RoleRow).where(
                    RoleRow.workspace_id == other_workspace, RoleRow.slug == "admin"
                )
            )
        ).scalar_one()
        session.add(
            RoleAssignmentRow(
                workspace_id=other_workspace,
                principal_kind="user",
                principal_id=principal.id,
                role_id=role.id,
                scope_type=ScopeType.WORKSPACE.value,
                seeded=True,
            )
        )
        session.add(
            WorkspaceMemberRow(user_id=principal.id, workspace_id=other_workspace)
        )
    await seed_as_owner(_seed)

    other = {
        DEV_PRINCIPAL_HEADER: str(principal.id),
        "Workspace-Id": str(other_workspace),
    }
    body = client.get("/api/v1/settings", headers=other).json()
    psi = next(s for s in body if s["key"] == "validation.psi_warn_threshold")
    assert psi["effective_value"] == 0.10
    assert psi["resolved_from"] == "default"


@pytest.mark.req("FR-343")
def test_reading_settings_needs_a_role(client: TestClient, unprivileged_headers) -> None:
    response = client.get("/api/v1/settings", headers=unprivileged_headers)
    assert response.status_code == 403
    assert response.json()["code"] == "PERMISSION_DENIED"


@pytest.mark.req("FR-346")
async def test_an_auditor_can_read_settings_but_not_change_them(
    client: TestClient, workspace_id, grant
) -> None:
    """FR-346: read everything, write nothing — including here."""
    from model_schema import new_uuid7

    auditor = new_uuid7()
    await grant("auditor", principal_id=auditor)
    headers = {
        DEV_PRINCIPAL_HEADER: str(auditor),
        "Workspace-Id": str(workspace_id),
    }
    assert client.get("/api/v1/settings", headers=headers).status_code == 200
    response = client.put(
        "/api/v1/settings",
        json={"values": {"validation.psi_warn_threshold": 0.2}},
        headers=headers,
    )
    assert response.status_code == 403
