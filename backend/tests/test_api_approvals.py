"""The approval API (`06` §5.1) — the state machine over HTTP."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
import pytest_asyncio
from backend.tests.conftest_db import grant_roles_as_owner, seed_as_owner
from backend.tests.dry_run_reports import stored_dry_run_report
from fastapi.testclient import TestClient

from app.api.deps import DEV_PRINCIPAL_HEADER
from app.config import Environment, Settings
from app.db.models import (
    CustomMetricRow,
    CustomObjectiveRow,
    DatasetRow,
    DatasetVersionRow,
    DiagnosticsRow,
    ModelRow,
    PerilStructureRow,
    RatingVersionRow,
    ValidationRuleRow,
)
from app.db.session import Database
from app.main import create_app
from model_schema import (
    TEMPLATE_APPLICABILITY,
    DatasetKind,
    DatasetStatus,
    MetricDirection,
    ModelStatus,
    ObjectiveTemplate,
    Severity,
    ValidationLayer,
    new_uuid7,
)

MODEL_SLUG = "motor-ad-frequency"
MODEL = f"model:{MODEL_SLUG}@7"

#: Who created the fixture model: nobody who submits or decides in these tests.
MODEL_AUTHOR = new_uuid7()

#: Every artifact type a module in this build can resolve a reference for (FR-386).
#: `rating_version` is deliberately absent — it has a policy entry and no module, and
#: `test_an_artifact_type_no_module_can_resolve_fails_closed` is what says so.
RESOLVABLE = (
    "model",
    "custom_objective",
    "custom_metric",
    "peril_structure",
    "validation_rule",
    "dataset_version",
)


@pytest.fixture
def api_settings() -> Settings:
    from backend.tests.conftest_db import test_blob_bucket, test_database_url
    from pydantic import SecretStr

    return Settings(
        environment=Environment.LOCAL,
        version="test",
        dev_auth_enabled=True,
        database_url=SecretStr(test_database_url()),
        # Shadows conftest's `api_settings`, so it inherits no bucket — without this the
        # app it builds runs on the production default while every fixture store uses the
        # test bucket. **Set defensively, not because this file reads a blob today**: the
        # line must not read as conditional on that, because the day someone adds a blob
        # path here the 404 they get would have its cause two files away.
        blob_bucket=test_blob_bucket(),
    )


@pytest.fixture
def client(api_settings: Settings) -> TestClient:
    with TestClient(create_app(api_settings), raise_server_exceptions=False) as c:
        yield c


#: Every approvable type: `RESOLVABLE` plus `rating_version`, whose resolver
#: (`api/approvals.py::_resolve_rating_version`) arrived after that tuple was written.
APPROVABLE = (*RESOLVABLE, "rating_version")

#: The action each type's creation path records, restated here from the create paths
#: themselves (`modelling.reserve`'s `model.reserved`, and `<type>.created` for the rest)
#: rather than imported from the check, so a wrong entry in the check's table fails a test.
CREATION_ACTION = {
    "model": "model.reserved",
    "custom_objective": "custom_objective.created",
    "custom_metric": "custom_metric.created",
    "peril_structure": "peril_structure.created",
    "validation_rule": "validation_rule.created",
    "dataset_version": "dataset_version.created",
    "rating_version": "rating_version.created",
    # Added 2026-10-04 (WK-674 Slice 2, `RL-1401`): the eighth type. A Deployment Request is
    # created only by `platform.deployments`, so the generic parametrised tests over
    # `APPROVABLE` do not reach it; `tests/test_deployments.py` does.
    "deployment": "deployment_request.created",
}


def _headers(principal_id, workspace_id) -> dict[str, str]:
    """Headers for a caller granted in `workspace_id` (W6b-11).

    `Workspace-Id` names a membership — `grant` seeds one — so the selection is checked
    and accepted. The old `x-dev-workspace-id` pin, which bypassed the membership check,
    is gone.
    """
    return {
        DEV_PRINCIPAL_HEADER: str(principal_id),
        "Workspace-Id": str(workspace_id),
    }


@pytest_asyncio.fixture
async def submitter_headers(workspace_id, principal, grant) -> dict[str, str]:
    await grant("analyst")
    return _headers(principal.id, workspace_id)


@pytest_asyncio.fixture
async def approver_headers(workspace_id, grant) -> dict[str, str]:
    approver = new_uuid7()
    await grant("approver", principal_id=approver)
    return _headers(approver, workspace_id)


#: The shipped template's own declaration, not a hand-written one. `objectives.resolve_ref`
#: and `metrics.resolve_ref` both re-validate the row through the contract on the way out,
#: so a stub `{}` here is refused by `Applicability` before the route can answer at all.
_APPLICABILITY = TEMPLATE_APPLICABILITY[ObjectiveTemplate.POISSON].model_dump(mode="json")


async def _record_creation(session, workspace_id, artifact_type: str, ref: str, author) -> None:
    """Record `ref`'s creation Audit Event, as the owning module's create path does."""
    from app.platform import audit
    from model_schema import ActorKind, JobSource, Principal

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=Principal(kind=ActorKind.USER, id=author, display="author@insurer.example"),
        source=JobSource.API,
        action=CREATION_ACTION[artifact_type],
        entity_ref=ref,
    )


async def _create_artifact(
    database: Database,
    workspace_id,
    artifact_type: str,
    slug: str,
    version: int,
    status: str = "review",
) -> None:
    """One row of `artifact_type` at `slug@version`, so a reference to it resolves.

    Written straight to the table rather than through each owning module's create path.
    FR-386 asks whether the version exists; `06` FR-351, enforced on the generic route since
    2026-09-28 (the approval status bypass), asks that it be **in review**. So a row is
    written in its type's review state by default, with whatever a CHECK requires of a
    status past `draft`; `status="draft"` is the negative case. `dataset_version` has no
    review state: its reviewable state is `validated` (FR-351's 2026-09-28 clause), which
    the default `status="review"` stands for here.
    """
    async with database.unit_of_work() as session:
        if artifact_type == "model":
            session.add(
                model := ModelRow(
                    workspace_id=workspace_id,
                    model_family_slug=slug,
                    version=version,
                    status=ModelStatus.DRAFT.value,
                    dataset_version_id=new_uuid7(),
                    spec={},
                    spec_hash=f"v2:sha256:{new_uuid7().hex}",
                )
            )
            if status != "draft":
                # `record_fit`'s order, the only shape `models_fit_immutable` admits.
                await session.flush()
                diagnostics = DiagnosticsRow(
                    workspace_id=workspace_id, model_id=model.id, payload={}
                )
                session.add(diagnostics)
                await session.flush()
                model.fit_result = {}
                model.diagnostics_id = diagnostics.id
                model.status = status
        elif artifact_type == "custom_objective":
            session.add(
                CustomObjectiveRow(
                    workspace_id=workspace_id,
                    slug=slug,
                    version=version,
                    kind="template",
                    template=ObjectiveTemplate.POISSON.value,
                    params={},
                    applicability=_APPLICABILITY,
                    status=status,
                    certificate_id=None if status == "draft" else new_uuid7(),
                )
            )
        elif artifact_type == "custom_metric":
            session.add(
                CustomMetricRow(
                    workspace_id=workspace_id,
                    slug=slug,
                    version=version,
                    kind="template",
                    template=ObjectiveTemplate.POISSON.value,
                    params={},
                    applicability=_APPLICABILITY,
                    direction=MetricDirection.LOWER_IS_BETTER.value,
                    status=status,
                    certificate_id=None if status == "draft" else new_uuid7(),
                )
            )
        elif artifact_type == "peril_structure":
            session.add(
                PerilStructureRow(
                    workspace_id=workspace_id,
                    slug=slug,
                    version=version,
                    status=status,
                    perils=[],
                    excluded_perils=[],
                    reconciliation=None if status == "draft" else {"status": "pass"},
                )
            )
        elif artifact_type == "validation_rule":
            rule = ValidationRuleRow(
                workspace_id=workspace_id,
                slug=slug,
                version=version,
                layer=ValidationLayer.STRUCTURAL.value,
                check="range",
                severity=Severity.FAIL.value,
                body={},
                authored_by=new_uuid7(),
                status=status,
            )
            session.add(rule)
            if status != "draft":
                # A rule past `draft` has a dry run that executed (PL-1408, DP-3): the
                # approval reads the stored report, so a bare id is "cannot be read".
                await stored_dry_run_report(session, workspace_id=workspace_id, rule=rule)
        elif artifact_type == "dataset_version":
            # The only one that takes two rows: the slug in the reference is the
            # **dataset's** and the version is the snapshot's, which is why
            # `datasets.resolve_artifact_ref` is the only one of the six that joins.
            dataset = DatasetRow(
                workspace_id=workspace_id, slug=slug, name=slug, owner_id=new_uuid7()
            )
            session.add(dataset)
            await session.flush()
            session.add(
                DatasetVersionRow(
                    workspace_id=workspace_id,
                    dataset_id=dataset.id,
                    version=version,
                    status="validated" if status == "review" else status,
                    validation_report_id=new_uuid7() if status == "review" else None,
                    kind=DatasetKind.INGESTED.value,
                    # OQ-568 (c): a version names its own provenance (the row's
                    # envelope columns are non-null since 2057e7372a9a).
                    slug=slug,
                    created_by=new_uuid7(),
                    currency="GBP",
                )
            )
        elif artifact_type == "rating_version":
            session.add(
                RatingVersionRow(
                    workspace_id=workspace_id,
                    slug=slug,
                    version=version,
                    status=status,
                    dataset_version_id=new_uuid7(),
                    model_ref=MODEL,
                    created_by=new_uuid7(),
                )
            )
        else:  # pragma: no cover - a new member of RESOLVABLE with no factory
            raise AssertionError(f"no factory for {artifact_type!r}")


async def _allow_the_type(
    client: TestClient, workspace_id, grant, database, artifact_type: str
) -> None:
    """Give `artifact_type` a policy entry where `06` §4.2's defaults have none.

    Not a workaround. `submit` refuses an unpolicied type *before* it resolves anything, on
    purpose, so a workspace that has never said how a dataset version gets approved does not
    reach FR-386's check at all — and
    `test_the_missing_policy_is_answered_before_the_missing_artifact` is what pins that
    order. Reaching the check means saying so first.

    The policy reader is a member but holds no role (W6b-11): approval-policy needs only
    authentication, so without membership the read would be refused with `UNAUTHENTICATED`
    before the handler ran.
    """
    from app.db.models import WorkspaceMemberRow
    from app.platform import workspaces

    reader = new_uuid7()
    async def _seed(session):
        await workspaces.ensure_workspace(session, workspace_id=workspace_id)
        session.add(WorkspaceMemberRow(user_id=reader, workspace_id=workspace_id))
    await seed_as_owner(_seed)
    policy = client.get(
        "/api/v1/approval-policy", headers=_headers(reader, workspace_id)
    ).json()
    if any(entry["artifact_type"] == artifact_type for entry in policy["policies"]):
        return
    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    policy["policies"].append(
        {
            "artifact_type": artifact_type,
            "approvers_required": 1,
            "approver_roles": ["approver"],
            "evidence": [],
        }
    )
    response = client.put(
        "/api/v1/approval-policy", json=policy, headers=_headers(admin, workspace_id)
    )
    assert response.status_code == 200, response.text


@pytest_asyncio.fixture(autouse=True)
async def the_model_every_test_here_pins(database: Database, workspace_id) -> None:
    """`MODEL` and the two versions beside it, as rows a decision can actually move.

    Autouse and unconditional since FR-386: submission now resolves the reference it is
    asked to pin, so `model:motor-ad-frequency@7` naming nothing would make every test in
    this module a `404`. The module was written against a route that accepted any
    well-formed string, which is the defect FR-386 records.

    `review`, not `draft`, and on a `validated` dataset version with diagnostics — because
    a resolved reference is one `_carry_to_the_artifact` then follows through. A `draft`
    model would refuse `draft → approved` (FR-202) and a model on an unvalidated
    version would refuse as `ARTIFACT_FLAGGED` (FR-205), and the approval tests would
    then be measuring the model lifecycle rather than the approval one. That the two are now
    joined at all is the change: before FR-386 these requests pinned nothing, so the
    decision moved nothing and no state on the other side had to be coherent.
    """
    async with database.unit_of_work() as session:
        dataset = DatasetRow(
            workspace_id=workspace_id, slug=MODEL_SLUG, name=MODEL_SLUG, owner_id=new_uuid7()
        )
        session.add(dataset)
        await session.flush()
        version = DatasetVersionRow(
            workspace_id=workspace_id,
            dataset_id=dataset.id,
            version=1,
            status=DatasetStatus.VALIDATED.value,
            kind=DatasetKind.INGESTED.value,
            validation_report_id=new_uuid7(),
            # OQ-568 (c): the envelope columns are non-null since 2057e7372a9a.
            slug=MODEL_SLUG,
            created_by=new_uuid7(),
            currency="GBP",
        )
        session.add(version)
        await session.flush()
        for number in (7, 8, 9):
            model = ModelRow(
                workspace_id=workspace_id,
                model_family_slug=MODEL_SLUG,
                version=number,
                status=ModelStatus.DRAFT.value,
                dataset_version_id=version.id,
                spec={},
                spec_hash=f"v2:sha256:{new_uuid7().hex}",
            )
            session.add(model)
            await session.flush()
            diagnostics = DiagnosticsRow(
                workspace_id=workspace_id, model_id=model.id, payload={}
            )
            session.add(diagnostics)
            await session.flush()
            # `record_fit`'s order: the numbers, the pointer and the status in one UPDATE,
            # which is the only shape `models_fit_immutable` admits.
            model.fit_result = {}
            model.diagnostics_id = diagnostics.id
            model.status = ModelStatus.REVIEW.value
            await session.flush()
            # The creation event `modelling.reserve` records: its actor is the version's
            # author (`06` FR-353 as amended 2026-09-28), and without it every decision on
            # this model fails closed as APPROVAL_AUTHOR_UNRESOLVED.
            await _record_creation(
                session, workspace_id, "model", f"model:{MODEL_SLUG}@{number}", MODEL_AUTHOR
            )


@pytest.mark.req("FR-351")
def test_submitting_returns_a_request_in_review(
    client: TestClient, submitter_headers
) -> None:
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit on 2026H1."},
        headers=submitter_headers,
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "review"
    assert body["artifact_ref"] == MODEL
    assert body["approvers_required"] == 1


@pytest.mark.req("FR-353")
async def test_the_submitter_cannot_approve_even_holding_the_approver_role(
    client: TestClient, workspace_id, principal, grant, submitter_headers
) -> None:
    """R1 end to end, and the grant is what makes it a test of R1.

    Without also granting the submitter `approver`, the route's permission dependency
    refuses first and the response says PERMISSION_DENIED — which would pass while proving
    nothing about separation of duties.
    """
    await grant("approver")

    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit."},
        headers=submitter_headers,
    ).json()

    response = client.post(
        f"/api/v1/approval-requests/{created['id']}/decide",
        json={"decision": "approve"},
        headers=submitter_headers,
    )
    assert response.status_code == 403
    assert response.json()["code"] == "SUBMITTER_CANNOT_APPROVE"


@pytest.mark.req("FR-351")
def test_an_approver_approves(
    client: TestClient, submitter_headers, approver_headers
) -> None:
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit."},
        headers=submitter_headers,
    ).json()

    body = client.post(
        f"/api/v1/approval-requests/{created['id']}/decide",
        json={"decision": "approve", "comment": "Diagnostics clean."},
        headers=approver_headers,
    ).json()
    assert body["status"] == "approved"
    assert body["approvers_recorded"] == 1
    assert body["decisions"][0]["comment"] == "Diagnostics clean."


@pytest.mark.req("FR-351")
def test_a_decision_without_the_decision_flag_is_refused_by_the_database(
    client: TestClient, submitter_headers, approver_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**Broken input** for the positive control above: with `approval_decision()` made a
    no-op, the same approval reaches the database without the flag and `approval_guard()`
    refuses it, named, rather than the request becoming `approved`."""
    from contextlib import asynccontextmanager

    from app.platform import approvals as approvals_service

    @asynccontextmanager
    async def no_flag(session):  # type: ignore[no-untyped-def]
        yield

    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit."},
        headers=submitter_headers,
    ).json()
    monkeypatch.setattr(approvals_service, "approval_decision", no_flag)

    response = client.post(
        f"/api/v1/approval-requests/{created['id']}/decide",
        json={"decision": "approve"},
        headers=approver_headers,
    )
    assert response.status_code == 500
    assert response.json()["code"] == "APPROVAL_OUTSIDE_DECISION_PATH"
    monkeypatch.undo()
    url = f"/api/v1/approval-requests/{created['id']}"
    still = client.get(url, headers=approver_headers).json()
    assert still["status"] == "review"


@pytest.mark.req("FR-343")
async def test_deciding_requires_the_permission(
    client: TestClient, submitter_headers, workspace_id, membership
) -> None:
    """Negative: an analyst may submit but not decide.

    The decider holds a membership but no role (W6b-11), so the refusal must come from
    the role check — asserted by code, not just by status.
    """
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit."},
        headers=submitter_headers,
    ).json()
    other = new_uuid7()
    await membership(principal_id=other)
    response = client.post(
        f"/api/v1/approval-requests/{created['id']}/decide",
        json={"decision": "approve"},
        headers={
            DEV_PRINCIPAL_HEADER: str(other),
            "Workspace-Id": str(workspace_id),
        },
    )
    assert response.status_code == 403
    assert response.json()["code"] == "PERMISSION_DENIED"


async def _a_deployed_rating_version_request(
    client: TestClient, database: Database, workspace_id, submitter_headers
) -> dict:
    """A request for a Rating Version that has a Deployment, planted as a real row."""
    from backend.tests.test_score import plant_deployment

    await _create_artifact(database, workspace_id, "rating_version", "rv-deployed", 1)
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "rating_version:rv-deployed@1", "change_summary": "Ship."},
        headers=submitter_headers,
    )
    assert created.status_code == 201, created.text
    await plant_deployment(database, workspace_id, "dev", "rating_version:rv-deployed@1")
    return created.json()


@pytest.mark.req("FR-357")
async def test_withdrawing_after_deployment_is_refused(
    client: TestClient, database: Database, workspace_id, submitter_headers, approver_headers
) -> None:
    """The server derives liveness from the Deployment rows (RL-880; `PL-1392` Task 6): the body
    says nothing about it, and a Rating Version with a Deployment is refused."""
    created = await _a_deployed_rating_version_request(
        client, database, workspace_id, submitter_headers
    )
    response = client.post(
        f"/api/v1/approval-requests/{created['id']}/withdraw",
        json={"reason": "changed my mind"},
        headers=approver_headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "WITHDRAW_AFTER_DEPLOY_FORBIDDEN"
    still = client.get(f"/api/v1/approval-requests/{created['id']}", headers=approver_headers)
    assert still.json()["status"] == "review"


@pytest.mark.req("FR-357")
async def test_a_client_can_no_longer_assert_that_the_artifact_is_not_live(
    client: TestClient, database: Database, workspace_id, submitter_headers, approver_headers
) -> None:
    """The field is gone and the body keeps `extra="forbid"` (`PL-1392` C11): a client still
    sending `artifact_is_live: false` is refused 422 (the key itself is not echoed: it is named
    `<key>`), and nothing withdraws."""
    created = await _a_deployed_rating_version_request(
        client, database, workspace_id, submitter_headers
    )
    response = client.post(
        f"/api/v1/approval-requests/{created['id']}/withdraw",
        json={"reason": "changed my mind", "artifact_is_live": False},
        headers=approver_headers,
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_FAILED"
    # A key the sender chose is not echoed back: the 422 names it `<key>` (#1713), still an
    # `extra_forbidden` refusal of that one key.
    assert [(e["field"], e["code"]) for e in response.json()["errors"]] == [
        ("<key>", "EXTRA_FORBIDDEN")
    ]
    assert "artifact_is_live" not in response.text
    still = client.get(f"/api/v1/approval-requests/{created['id']}", headers=approver_headers)
    assert still.json()["status"] == "review"


@pytest.mark.req("FR-357")
async def test_a_rating_version_with_no_deployment_can_still_be_withdrawn(
    client: TestClient, database: Database, workspace_id, submitter_headers, approver_headers
) -> None:
    """Positive control: the same request with no Deployment withdraws, so the refusal above is
    the Deployment's and not a route that refuses every withdrawal of a Rating Version."""
    await _create_artifact(database, workspace_id, "rating_version", "rv-undeployed", 1)
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "rating_version:rv-undeployed@1", "change_summary": "Ship."},
        headers=submitter_headers,
    ).json()
    response = client.post(
        f"/api/v1/approval-requests/{created['id']}/withdraw",
        json={"reason": "changed my mind"},
        headers=approver_headers,
    )
    assert response.status_code == 200, response.text


@pytest.mark.req("FR-351")
def test_a_malformed_artifact_reference_is_refused(
    client: TestClient, submitter_headers
) -> None:
    """ID-3: the reference is the pin. A malformed one pins nothing."""
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "model:motor-ad-frequency", "change_summary": "x"},
        headers=submitter_headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_FAILED"


@pytest.mark.req("FR-351")
def test_requests_are_listable_and_filterable(
    client: TestClient, submitter_headers, approver_headers
) -> None:
    """Listing and filtering, which the inbox will need.

    Deliberately **not** marked FR-358: that requirement is about evidence rendered
    inline — diffs, diagnostics, dislocation, GIPP — and none of those artifacts exist
    before WK-660 and WK-661. A marker here would claim the requirement in the traceability record
    while the closure record says it is deferred, and the two must not disagree.
    """
    for i in (7, 8, 9):
        client.post(
            "/api/v1/approval-requests",
            json={"artifact_ref": f"model:motor-ad-frequency@{i}", "change_summary": "x"},
            headers=submitter_headers,
        )
    body = client.get("/api/v1/approval-requests?status=review", headers=approver_headers).json()
    assert body["total_estimate"] == 3
    assert all(i["status"] == "review" for i in body["items"])


@pytest.mark.req("FR-354")
def test_the_default_policy_is_the_documented_one(
    client: TestClient, submitter_headers
) -> None:
    """`06` §4.2: a rating version needs two approvers, a model one."""
    body = client.get("/api/v1/approval-policy", headers=submitter_headers).json()
    required = {p["artifact_type"]: p["approvers_required"] for p in body["policies"]}
    assert required["rating_version"] == 2
    assert required["model"] == 1
    assert body["submitter_may_approve"] is False
    assert body.get("expedited") is None, "the defaults permit no expedited request (FR-385)"


@pytest.mark.req("FR-354")
async def test_replacing_the_policy_requires_admin(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    policy = client.get("/api/v1/approval-policy", headers=submitter_headers).json()
    denied = client.put("/api/v1/approval-policy", json=policy, headers=submitter_headers)
    assert denied.status_code == 403

    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    allowed = client.put(
        "/api/v1/approval-policy",
        json=policy,
        headers=_headers(admin, workspace_id),
    )
    assert allowed.status_code == 200


@pytest.mark.req("FR-353")
async def test_a_policy_that_disables_separation_of_duties_is_refused(
    client: TestClient, workspace_id, grant
) -> None:
    """Negative: `06` R1 cannot be configured away, so the API must refuse to store it."""
    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    response = client.put(
        "/api/v1/approval-policy",
        json={"policies": [], "submitter_may_approve": True},
        headers=_headers(admin, workspace_id),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_FAILED"


@pytest.mark.req("FR-16")
async def test_another_workspaces_request_is_404(
    client: TestClient, submitter_headers, principal, database
) -> None:
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit."},
        headers=submitter_headers,
    ).json()
    # The detail route needs only authentication, so the caller reaches the handler and
    # the 404 is about the workspace scope rather than about being refused a permission.
    # The submitter must *be* a member of the other workspace (W6b-11): the `Workspace-Id`
    # header is checked against the memberships the database holds, never trusted.
    from app.db.models import WorkspaceMemberRow
    from app.platform import workspaces

    other = new_uuid7()
    async def _seed(session):
        await workspaces.ensure_workspace(session, workspace_id=other)
        session.add(WorkspaceMemberRow(user_id=principal.id, workspace_id=other))
    await seed_as_owner(_seed)
    response = client.get(
        f"/api/v1/approval-requests/{created['id']}",
        headers=_headers(principal.id, other),
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


# -- resolution at submission (FR-386) --------------------------------------------------


@pytest.mark.req("FR-386")
def test_a_reference_to_a_version_that_was_never_created_is_refused(
    client: TestClient, submitter_headers
) -> None:
    """The defect FR-386 records, as a test.

    `motor-ad-frequency` exists at 7, 8 and 9; `@99` does not. Before this the request was
    created anyway, and it could then be *approved* — the owning module cannot move an
    artifact that does not exist, so the decision moved nothing and there was nothing for a
    reader to reconcile it against. FR-356 makes an approval pinned to an exact version;
    a pin to a version that was never created is a pin to nothing.
    """
    response = client.post(
        "/api/v1/approval-requests",
        json={
            "artifact_ref": f"model:{MODEL_SLUG}@99",
            "change_summary": "Refit on 2026H1.",
        },
        headers=submitter_headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"


@pytest.mark.req("FR-386")
@pytest.mark.parametrize("artifact_type", RESOLVABLE)
async def test_every_resolvable_type_refuses_a_version_that_does_not_exist(
    client: TestClient, workspace_id, grant, database, submitter_headers, artifact_type: str
) -> None:
    """Negative, once per artifact type a module in this build can look up.

    Parametrized rather than written six times because the requirement is about the *route*
    and not about any one module: a type that reaches `_resolve_the_artifact` and is not
    refused is a type whose entry in the fan-out is missing or wrong, and the failure names
    which one.
    """
    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    slug = f"{artifact_type.replace('_', '-')}-never-created"
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": f"{artifact_type}:{slug}@3", "change_summary": "x"},
        headers=submitter_headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"


@pytest.mark.req("FR-386")
@pytest.mark.parametrize("artifact_type", RESOLVABLE)
async def test_every_resolvable_type_still_accepts_the_version_that_exists(
    client: TestClient,
    database: Database,
    workspace_id,
    grant,
    submitter_headers,
    artifact_type: str,
) -> None:
    """The positive control the negative test needs to mean anything.

    A resolver that refused everything would pass the six tests above and break the
    platform. This is the same six references, with the row present.
    """
    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    slug = f"{artifact_type.replace('_', '-')}-exists"
    await _create_artifact(database, workspace_id, artifact_type, slug, 3)
    ref = f"{artifact_type}:{slug}@3"
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": ref, "change_summary": "x"},
        headers=submitter_headers,
    )
    assert response.status_code == 201, response.text
    assert response.json()["artifact_ref"] == ref
    assert response.json()["status"] == "review"


@pytest.mark.req("FR-386")
def test_an_artifact_type_no_module_can_resolve_fails_closed(
    client: TestClient, submitter_headers
) -> None:
    """Negative: `rating_version` has a policy entry (`06` §4.2) and no module — `03` is
    unbuilt — so nothing here can say whether the version exists.

    **Decided, not accidental.** `07`'s `JOB_HANDLER_NOT_REGISTERED` settles what a platform
    deployable before every kind has an implementation owes the caller: say the capability
    is absent, rather than accept the work and leave nothing to explain the silence.
    Accepting the submission would recreate FR-386's own defect one level up — a request
    that can be decided and moves nothing.

    **The code is `ARTIFACT_TYPE_NOT_RESOLVABLE`**, registered in `GOVERNANCE_ERROR_CODES`
    and declared in `06` §5.1's ownership block on 2026-08-22. It shipped for an hour on
    `VALIDATION_FAILED`, which was wrong in a way worth recording: that code tells the
    caller their input was bad when it was not — the reference is well formed, its type is
    in `ARTIFACT_TYPES`, and the policy admits it. What is absent is a module in this
    build, which is a fact about the deployment and not about the request.
    """
    response = client.post(
        "/api/v1/approval-requests",
        json={
            "artifact_ref": "rating_version:motor-gb-comprehensive@1",
            "change_summary": "First deployable bundle.",
        },
        headers=submitter_headers,
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["title"] == "No module in this deployment can resolve this artifact type"
    assert body["code"] == "ARTIFACT_TYPE_NOT_RESOLVABLE"


@pytest.mark.req("FR-260")
def test_a_regression_suite_reference_cannot_be_put_through_approval(
    client: TestClient, submitter_headers
) -> None:
    """Negative (WK-672 Slice 2, PL-1189; the lead's ruling on the `regression_suite`
    artifact type). `regression_suite` joined `ARTIFACT_TYPES` so a Rating Version's
    evidence can pin a suite version by reference (`03` §4.3). It is a reference only: the
    suite is not approvable (DP-S2-1 (A)), so a request naming one is refused and nothing
    is created.

    The refusal is the earliest one the route has: no workspace approval policy names the
    type, so it never reaches artifact resolution (and so never
    `ARTIFACT_TYPE_NOT_RESOLVABLE`, which is the refusal for a type that *has* a policy
    entry and no module). And the type has no creation action, so #861's author check
    could not resolve an Author for it either.
    """
    from app.platform import approvals

    assert "regression_suite" not in approvals.CREATION_ACTIONS
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "regression_suite:motor-gb-core@1", "change_summary": "x"},
        headers=submitter_headers,
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "VALIDATION_FAILED"
    assert body["title"] == "No approval policy for this artifact type"


@pytest.mark.req("FR-386")
def test_the_missing_policy_is_answered_before_the_missing_artifact(
    client: TestClient, submitter_headers
) -> None:
    """Order, not just outcome. `dataset_version` earns two correct refusals in a workspace
    on the default policy — no policy entry, and no such version — and the one the submitter
    can act on is the policy.

    Resolution therefore sits *after* the policy check in `approvals.submit`, not before it
    and not in the route ahead of the call. Answering "no such version" first would send the
    submitter off to create a version that still could not be approved.
    """
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "dataset_version:never-created@1", "change_summary": "x"},
        headers=submitter_headers,
    )
    assert response.status_code == 422, response.text
    assert response.json()["title"] == "No approval policy for this artifact type"


# -- the author may not approve (FR-353 as amended 2026-09-28) -------------------------

async def _create_authored(
    database: Database, workspace_id, artifact_type: str, slug: str, version: int, author
) -> str:
    """`_create_artifact`, plus the creation Audit Event a real create path records.

    The event is what names the author (`06` FR-353 as amended): its actor is the person
    the approval check compares against.
    """
    await _create_artifact(database, workspace_id, artifact_type, slug, version)
    ref = f"{artifact_type}:{slug}@{version}"
    async with database.unit_of_work() as session:
        await _record_creation(session, workspace_id, artifact_type, ref, author)
    return ref


@pytest.mark.req("FR-353")
@pytest.mark.parametrize("decision", ["approve", "reject", "request_changes"])
@pytest.mark.parametrize("artifact_type", APPROVABLE)
async def test_the_author_cannot_decide_on_a_version_someone_else_submitted(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers,
    artifact_type: str, decision: str,
) -> None:
    """FR-353 as amended: neither the submitter nor the author may decide on a version.

    The author holds the approver role and is not the submitter, so neither the route's
    permission check nor R1's submitter check can be what refuses — only the author check
    can. Every approvable type, and every decision: a rejection is a decision too.
    """
    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    author = new_uuid7()
    await grant("approver", principal_id=author)
    slug = f"{artifact_type.replace('_', '-')}-authored"
    ref = await _create_authored(database, workspace_id, artifact_type, slug, 1, author)

    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": ref, "change_summary": "Authored elsewhere."},
        headers=submitter_headers,
    )
    assert created.status_code == 201, created.text

    response = client.post(
        f"/api/v1/approval-requests/{created.json()['id']}/decide",
        json={"decision": decision, "comment": "Reviewed."},
        headers=_headers(author, workspace_id),
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "AUTHOR_CANNOT_APPROVE"


@pytest.mark.req("FR-353")
@pytest.mark.parametrize("artifact_type", APPROVABLE)
async def test_a_version_with_no_creation_event_cannot_be_approved(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers,
    approver_headers, artifact_type: str,
) -> None:
    """Fail closed: with no creation Audit Event there is no author to compare against, and
    an approval that cannot be checked is refused rather than allowed."""
    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    slug = f"{artifact_type.replace('_', '-')}-unevented"
    await _create_artifact(database, workspace_id, artifact_type, slug, 1)

    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": f"{artifact_type}:{slug}@1", "change_summary": "x"},
        headers=submitter_headers,
    )
    assert created.status_code == 201, created.text

    response = client.post(
        f"/api/v1/approval-requests/{created.json()['id']}/decide",
        json={"decision": "approve"},
        headers=approver_headers,
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "APPROVAL_AUTHOR_UNRESOLVED"


@pytest.mark.req("FR-353")
def test_the_check_knows_the_creation_action_of_every_approvable_type() -> None:
    """The check's table and the create paths' actions are one mapping, over all eight
    (`deployment` is `APPROVABLE`'s eighth in the policy, not its generic-route tests')."""
    from app.platform import approvals

    assert dict(approvals.CREATION_ACTIONS) == CREATION_ACTION
    assert set(CREATION_ACTION) == set(APPROVABLE) | {"deployment"}


# -- only a version in review can be put to a decision (`06` FR-351) --------------------

#: Each approvable type's reviewable state (`06` FR-351, clause of 2026-09-28): `review`,
#: except `dataset_version`, whose lifecycle has none and is reviewable once `validated`.
REVIEWABLE_STATE = {t: "validated" if t == "dataset_version" else "review" for t in APPROVABLE}


@pytest.mark.req("FR-351")
@pytest.mark.parametrize("artifact_type", APPROVABLE)
async def test_a_version_not_in_review_cannot_be_put_to_a_decision(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers,
    artifact_type: str,
) -> None:
    """Negative: the generic route refuses a **draft** version, naming its state.

    Without this, a version that never passed its module's own submission — and so none of
    the gates that submission enforces — could be approved through `POST /approval-requests`.
    """
    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    slug = f"{artifact_type.replace('_', '-')}-draft"
    await _create_artifact(database, workspace_id, artifact_type, slug, 1, status="draft")

    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": f"{artifact_type}:{slug}@1", "change_summary": "x"},
        headers=submitter_headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "APPROVAL_SUBJECT_NOT_IN_REVIEW"
    assert "'draft'" in response.json()["detail"]


@pytest.mark.req("FR-351")
@pytest.mark.parametrize(
    ("status", "accepted"), [("draft", False), ("failed", False), ("validated", True)]
)
async def test_a_dataset_version_is_reviewable_only_once_validated(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers,
    status: str, accepted: bool,
) -> None:
    """`dataset_version` has no `review` state; its reviewable state is `validated`.

    Approving one records a governance sign-off and moves nothing: there is no decision hook
    for a dataset version, so its row keeps its status whatever is decided.
    """
    await _allow_the_type(client, workspace_id, grant, database, "dataset_version")
    slug = f"ds-{status}"
    await _create_artifact(
        database, workspace_id, "dataset_version", slug, 1,
        status="review" if status == "validated" else status,
    )
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": f"dataset_version:{slug}@1", "change_summary": "x"},
        headers=submitter_headers,
    )
    if accepted:
        assert response.status_code == 201, response.text
    else:
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "APPROVAL_SUBJECT_NOT_IN_REVIEW"
        assert f"'{status}'" in response.json()["detail"]


# -- what a decision does to the version, per type (`06` FR-351, FR-355) ------------------

#: The version's status after each outcome, from its reviewable state. A type with no
#: decision hook does not move at all: that is asserted, not a transition invented for it.
_OUTCOMES = ("approve", "first_of_two", "reject", "request_changes")


def _moves(approved: str, open_: str, returned: str) -> dict[str, str]:
    return dict(zip(_OUTCOMES, (approved, open_, returned, returned), strict=True))


_AFTER = {
    "model": _moves("approved", "review", "fitted"),
    "custom_objective": _moves("approved", "review", "certified"),
    "custom_metric": _moves("approved", "review", "certified"),
    "rating_version": _moves("approved", "review", "draft"),
    # FR-191, FR-355 (FD-1456): a structure's non-approval returns it to `reconciled` (never
    # `draft`: the reconciliation stays on the row, `VALID_PERIL_STRUCTURE_TRANSITIONS`).
    "peril_structure": _moves("approved", "review", "reconciled"),
    # FR-355: the pre-submission state of a rule is `draft` (`01` §4.5 step 1).
    "validation_rule": _moves("approved", "review", "draft"),
    "dataset_version": dict.fromkeys(_OUTCOMES, "validated"),
}


def _returns_as(prefix: str, return_state: str) -> Callable[[str], str]:
    """A return from review is `<prefix>.returned`; any other move keeps `<prefix>.<state>`.

    `06` §4.5's dated note (06-governance.md:574, #1783 C1, Q3 (a2)): the four types that
    return to a pre-submission state (reject, request_changes and withdraw alike) record
    `<type>.returned`, where they used to record the return state's own name.
    """
    return lambda to: f"{prefix}.returned" if to == return_state else f"{prefix}.{to}"


#: The action each hooked type's decision records on the version.
_MOVE_ACTION = {
    "model": _returns_as("model", "fitted"),
    "custom_objective": _returns_as("custom_objective", "certified"),
    "custom_metric": _returns_as("custom_metric", "certified"),
    "rating_version": lambda to: (
        "rating_version.approved" if to == "approved" else "rating_version.returned_to_draft"
    ),
    "validation_rule": lambda to: f"validation_rule.{to}",
    "peril_structure": _returns_as("peril_structure", "reconciled"),
}


async def _require_two_approvals(
    client: TestClient, workspace_id, grant, database, artifact_type: str
) -> None:
    """Make `artifact_type` need two approvers, so a first approval is distinguishable."""
    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    policy = client.get("/api/v1/approval-policy", headers=_headers(admin, workspace_id)).json()
    for entry in policy["policies"]:
        if entry["artifact_type"] == artifact_type:
            entry["approvers_required"] = 2
    response = client.put(
        "/api/v1/approval-policy", json=policy, headers=_headers(admin, workspace_id)
    )
    assert response.status_code == 200, response.text


async def _version_status(
    database: Database, workspace_id, artifact_type: str, slug: str, version: int
) -> str:
    from sqlalchemy import select

    table = {
        "model": (ModelRow, ModelRow.model_family_slug),
        "custom_objective": (CustomObjectiveRow, CustomObjectiveRow.slug),
        "custom_metric": (CustomMetricRow, CustomMetricRow.slug),
        "peril_structure": (PerilStructureRow, PerilStructureRow.slug),
        "validation_rule": (ValidationRuleRow, ValidationRuleRow.slug),
        "rating_version": (RatingVersionRow, RatingVersionRow.slug),
        "dataset_version": (DatasetVersionRow, DatasetVersionRow.slug),
    }[artifact_type]
    row, slug_column = table
    async with database.session() as session:
        return (
            await session.execute(
                select(row.status).where(
                    row.workspace_id == workspace_id, slug_column == slug, row.version == version
                )
            )
        ).scalar_one()


async def _decision_moves(database: Database, workspace_id, artifact_type: str, ref: str) -> list:
    """Every event on the version from its own module except its creation and submission."""
    from sqlalchemy import select

    from app.db.models import AuditEventRow

    async with database.session() as session:
        rows = (
            await session.execute(
                select(AuditEventRow.action, AuditEventRow.before, AuditEventRow.after)
                .where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.entity_ref == ref,
                    AuditEventRow.action.like(f"{artifact_type}.%"),
                    AuditEventRow.action.not_in(
                        (CREATION_ACTION[artifact_type], f"{artifact_type}.submitted")
                    ),
                )
                .order_by(AuditEventRow.at)
            )
        ).all()
    return [(a, (b or {}).get("status"), (af or {}).get("status")) for a, b, af in rows]


@pytest.mark.req("FR-351")
@pytest.mark.req("FR-355")
@pytest.mark.parametrize("outcome", _OUTCOMES)
@pytest.mark.parametrize("artifact_type", APPROVABLE)
async def test_a_decision_moves_the_version_as_fr_355_says_and_records_it_truly(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers,
    artifact_type: str, outcome: str,
) -> None:
    """Table-driven over every approvable type and every outcome of a two-approver policy.

    The version's status follows FR-355's mapping for its type; a type with no decision hook
    does not move. Where it moves, the one Audit Event its module writes names the move, and
    its `before` is the state the version was really in.
    """
    await _require_two_approvals(client, workspace_id, grant, database, artifact_type)
    if artifact_type == "model":
        # The autouse model: `review`, on a validated dataset version with diagnostics, so an
        # approval is not refused for the model's own reasons (FR-205, FR-202).
        slug, version, ref = MODEL_SLUG, 7, MODEL
    else:
        slug, version = f"{artifact_type.replace('_', '-')}-table", 1
        ref = await _create_authored(
            database, workspace_id, artifact_type, slug, version, new_uuid7()
        )
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": ref, "change_summary": "Table case."},
        headers=submitter_headers,
    )
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]

    first, second = new_uuid7(), new_uuid7()
    for who in (first, second):
        await grant("approver", principal_id=who)
    decisions = {
        "approve": [(first, "approve"), (second, "approve")],
        "first_of_two": [(first, "approve")],
        "reject": [(first, "reject")],
        "request_changes": [(first, "request_changes")],
    }[outcome]
    for who, decision in decisions:
        response = client.post(
            f"/api/v1/approval-requests/{request_id}/decide",
            json={"decision": decision, "comment": "Reviewed."},
            headers=_headers(who, workspace_id),
        )
        assert response.status_code == 200, response.text

    expected = _AFTER[artifact_type][outcome]
    assert await _version_status(database, workspace_id, artifact_type, slug, version) == expected
    moves = await _decision_moves(database, workspace_id, artifact_type, ref)
    if expected == REVIEWABLE_STATE[artifact_type]:
        assert moves == []
    else:
        assert moves == [
            (_MOVE_ACTION[artifact_type](expected), REVIEWABLE_STATE[artifact_type], expected)
        ]


@pytest.mark.req("FR-355")
@pytest.mark.req("FR-368")
@pytest.mark.parametrize("outcome", ["reject", "request_changes", "withdraw"])
@pytest.mark.parametrize(
    "artifact_type", ["model", "custom_objective", "custom_metric", "peril_structure"]
)
async def test_a_returned_event_names_the_approval_request_whose_decision_caused_it(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers,
    artifact_type: str, outcome: str,
) -> None:
    """The path from a `<type>.returned` event to its decision (`06` §4.5's dated note): the
    request id in the returned event's `after` names the approval request, and the decision's
    own event is on the same entity and shares its trace. Rejecting, requesting changes and
    withdrawing all return the version, so all three are pinned."""
    from sqlalchemy import select

    from app.db.models import AuditEventRow

    await _allow_the_type(client, workspace_id, grant, database, artifact_type)
    if artifact_type == "model":
        ref = MODEL
    else:
        ref = await _create_authored(
            database, workspace_id, artifact_type,
            f"{artifact_type.replace('_', '-')}-table", 1, new_uuid7(),
        )
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": ref, "change_summary": "Return case."},
        headers=submitter_headers,
    )
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    approver = new_uuid7()
    await grant("approver", principal_id=approver)
    if outcome == "withdraw":
        response = client.post(
            f"/api/v1/approval-requests/{request_id}/withdraw",
            json={"reason": "changed my mind"},
            headers=_headers(approver, workspace_id),
        )
    else:
        response = client.post(
            f"/api/v1/approval-requests/{request_id}/decide",
            json={"decision": outcome, "comment": "Reviewed."},
            headers=_headers(approver, workspace_id),
        )
    assert response.status_code == 200, response.text

    async with database.session() as session:
        events = (
            await session.execute(
                select(AuditEventRow)
                .where(AuditEventRow.workspace_id == workspace_id, AuditEventRow.entity_ref == ref)
                .order_by(AuditEventRow.sequence)
            )
        ).scalars().all()
    returned = [e for e in events if e.action == f"{artifact_type}.returned"]
    assert [(e.after or {}).get("approval_request_id") for e in returned] == [request_id]
    decision = [
        e for e in events
        if e.action.startswith("approval_request.") and e.action != "approval_request.submitted"
    ]
    assert len(decision) == 1
    assert decision[0].trace_id == returned[0].trace_id


@pytest.mark.req("FR-450")
@pytest.mark.parametrize("declared", [True, False])
async def test_a_submission_past_the_body_limit_writes_no_request_and_no_event(
    client: TestClient, database: Database, workspace_id, submitter_headers, declared: bool
) -> None:
    """A caller who may submit, a well-formed body one byte past the 1 MiB default: a 413,
    and the workspace holds the same approval requests and audit events as before."""
    import json

    from sqlalchemy import func, select

    from app.api.body_limit import MIB
    from app.db.models import ApprovalRequestRow, AuditEventRow

    async def counts() -> tuple[int, int]:
        async with database.session() as session:
            requests = await session.scalar(
                select(func.count())
                .select_from(ApprovalRequestRow)
                .where(ApprovalRequestRow.workspace_id == workspace_id)
            )
            events = await session.scalar(
                select(func.count())
                .select_from(AuditEventRow)
                .where(AuditEventRow.workspace_id == workspace_id)
            )
        return int(requests or 0), int(events or 0)

    empty = json.dumps({"artifact_ref": MODEL, "change_summary": ""}).encode()
    body = json.dumps(
        {"artifact_ref": MODEL, "change_summary": "x" * (MIB + 1 - len(empty))}
    ).encode()
    assert len(body) == MIB + 1
    before = await counts()

    def chunks() -> Iterator[bytes]:
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    response = client.post(
        "/api/v1/approval-requests",
        content=body if declared else chunks(),
        headers={**submitter_headers, "content-type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert await counts() == before


# ---------------------------------------------------------------------------------------
# FR-352's checklist limb and FR-356's pinned evidence (WK-677 slice 1, decided on the Work's
# issue, 2026-12-07 and 2026-12-12). A policy entry lists checklist items, each a short key and
# a label; a submission answers by key, and a refusal names the key of each item that is
# missing or unchecked.

_CHECKLIST_ITEM = {
    "key": "dislocation-reviewed",
    "label": "Dislocation reviewed with the pricing committee",
}


async def _a_model_entry_with_a_checklist(
    client: TestClient, workspace_id, grant, artifact_type: str = "model"
) -> None:
    """Put the workspace's policy with `MODEL`'s type (or `artifact_type`) carrying one
    checklist item.

    The policy is read and written back through `/api/v1/approval-policy`, as an admin
    would. The PUT's own status is asserted with its body as the message: before the
    checklist exists, the policy model refuses the `checklist` key (`extra="forbid"`), and
    that refusal is what this assertion prints.
    """
    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    policy = client.get("/api/v1/approval-policy", headers=_headers(admin, workspace_id)).json()
    model_entries = [e for e in policy["policies"] if e["artifact_type"] == artifact_type]
    assert len(model_entries) == 1, policy
    model_entries[0]["checklist"] = [_CHECKLIST_ITEM]
    response = client.put(
        "/api/v1/approval-policy", json=policy, headers=_headers(admin, workspace_id)
    )
    assert response.status_code == 200, (
        f"the policy refused an entry's `checklist`: {response.status_code} {response.text}"
    )


@pytest.mark.req("FR-352")
async def test_a_submission_missing_a_checklist_item_is_refused_naming_its_key(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit on 2026H1."},
        headers=submitter_headers,
    )
    _refused_naming_the_key(response, "CHECKLIST_INCOMPLETE")


@pytest.mark.req("FR-352")
async def test_a_submission_with_a_checklist_item_unchecked_is_refused_naming_its_key(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = client.post(
        "/api/v1/approval-requests",
        json={
            "artifact_ref": MODEL,
            "change_summary": "Refit on 2026H1.",
            "checklist": [{"key": _CHECKLIST_ITEM["key"], "checked": False}],
        },
        headers=submitter_headers,
    )
    _refused_naming_the_key(response, "CHECKLIST_INCOMPLETE")


@pytest.mark.req("FR-352")
async def test_a_submission_with_every_checklist_item_checked_is_accepted(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = client.post(
        "/api/v1/approval-requests",
        json={
            "artifact_ref": MODEL,
            "change_summary": "Refit on 2026H1.",
            "checklist": [{"key": _CHECKLIST_ITEM["key"], "checked": True}],
        },
        headers=submitter_headers,
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "review"


def _submit_with(client: TestClient, headers, checklist: list[dict]) -> Any:
    return client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit on 2026H1.", "checklist": checklist},
        headers=headers,
    )


def _refused_naming_the_key(response: Any, code: str) -> None:
    """422 with `code` as the problem's code and its one field error's, on `checklist`, naming
    the item's key (FR-352, as ruled 2026-12-14: an incomplete checklist is
    `CHECKLIST_INCOMPLETE`; a malformed answer list, such as a repeated key, is
    `VALIDATION_FAILED`)."""
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == code, body
    errors = body["errors"]
    assert [(e["field"], e["code"]) for e in errors] == [("checklist", code)], errors
    assert _CHECKLIST_ITEM["key"] in errors[0]["message"], errors


@pytest.mark.req("FR-352")
async def test_a_checklist_answering_one_key_twice_alike_is_refused_naming_it(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    """Two answers for one key are refused even when both are `checked: true`."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    answer = {"key": _CHECKLIST_ITEM["key"], "checked": True}
    _refused_naming_the_key(
        _submit_with(client, submitter_headers, [answer, answer]), "VALIDATION_FAILED"
    )


@pytest.mark.req("FR-352")
async def test_a_checklist_answering_one_key_both_ways_is_refused_naming_it(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    """`unchecked` then `checked` for one key is refused, not read as the last answer."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    key = _CHECKLIST_ITEM["key"]
    answers = [{"key": key, "checked": False}, {"key": key, "checked": True}]
    _refused_naming_the_key(_submit_with(client, submitter_headers, answers), "VALIDATION_FAILED")


@pytest.mark.req("FR-352")
@pytest.mark.parametrize("checked", ["true", 1], ids=["string", "integer"])
async def test_a_checklist_answer_is_checked_only_by_a_json_true(
    checked: Any, client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    """An attestation is the JSON boolean `true`, never a string or a number read as one."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    answers = [{"key": _CHECKLIST_ITEM["key"], "checked": checked}]
    response = _submit_with(client, submitter_headers, answers)
    assert response.status_code == 422, response.text
    # A wrong type is a malformed answer list, never an incomplete checklist (FR-352).
    assert response.json()["code"] == "VALIDATION_FAILED", response.text


@pytest.mark.req("FR-352")
async def test_a_checklist_refusal_names_the_key_and_never_the_label(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = _submit_with(client, submitter_headers, [])
    _refused_naming_the_key(response, "CHECKLIST_INCOMPLETE")
    assert _CHECKLIST_ITEM["label"] not in response.text, response.text


@pytest.mark.req("FR-352")
async def test_a_submission_of_101_checklist_answers_is_refused_by_its_shape(
    client: TestClient, submitter_headers
) -> None:
    """At most 100 answers: the bound is the shape's, so the refusal comes before the policy.

    Under the default policy no entry lists an item and distinct keys are not refused, so the
    only thing that can refuse 101 answers here is the bound. Predicted red before it: 201.
    """
    answers = [{"key": f"item-{i}", "checked": True} for i in range(101)]
    response = _submit_with(client, submitter_headers, answers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_FAILED", response.text
    errors = response.json()["errors"]
    assert [(e["field"], e["code"]) for e in errors] == [("checklist", "TOO_LONG")], errors


@pytest.mark.req("FR-352")
async def test_a_policy_entry_of_101_checklist_items_is_refused(
    client: TestClient, workspace_id, grant
) -> None:
    """An entry lists at most 100 items, the most a submission may answer.

    Predicted red before the bound: the PUT answers 200.
    """
    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    policy = client.get("/api/v1/approval-policy", headers=_headers(admin, workspace_id)).json()
    indices = [i for i, e in enumerate(policy["policies"]) if e["artifact_type"] == "model"]
    assert len(indices) == 1, policy
    index = indices[0]
    policy["policies"][index]["checklist"] = [
        {"key": f"item-{i}", "label": f"Item {i}"} for i in range(101)
    ]
    response = client.put(
        "/api/v1/approval-policy", json=policy, headers=_headers(admin, workspace_id)
    )
    assert response.status_code == 422, response.text
    errors = response.json()["errors"]
    assert [(e["field"], e["code"]) for e in errors] == [
        (f"policies.{index}.checklist", "TOO_LONG")
    ], errors


async def _a_fitted_model(database: Database, workspace_id, grant, slug: str) -> tuple[Any, Any]:
    """A `fitted` GLM version `slug@1` with its diagnostics (`_create_artifact`), and the
    headers of a `pricing_actuary`, who holds `model:submit`."""
    from sqlalchemy import select

    await _create_artifact(database, workspace_id, "model", slug, 1, status="fitted")
    async with database.session() as session:
        model_id = (
            await session.execute(
                select(ModelRow.id).where(
                    ModelRow.workspace_id == workspace_id, ModelRow.model_family_slug == slug
                )
            )
        ).scalar_one()
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    return model_id, _headers(submitter, workspace_id)


@pytest.mark.req("FR-352")
async def test_a_model_whose_entry_lists_an_item_is_refused_at_its_own_submit_route(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """The model's submit route carries no checklist yet: its body has only `change_summary`,
    so it submits no answers, and an entry that lists an item refuses it naming the key. The
    `If-Match` is the model's tag as the route computes it (`etag_for` over the identity and
    the status). The model stays `fitted`."""
    from app.api.concurrency import etag_for

    model_id, headers = await _a_fitted_model(database, workspace_id, grant, "checklist-module")
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "Refit on 2026H1."},
        headers={**headers, "If-Match": etag_for("model", "checklist-module@1", "fitted")},
    )
    _refused_naming_the_key(response, "CHECKLIST_INCOMPLETE")
    assert await _version_status(database, workspace_id, "model", "checklist-module", 1) == (
        "fitted"
    )


@pytest.mark.req("FR-351")
@pytest.mark.req("FR-352")
async def test_a_fitted_model_is_refused_by_its_state_before_its_checklist(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """The general route takes a version already in review (FR-351), and the version is
    resolved before the checklist is read (FR-352, as ruled 2026-12-14): a `fitted` model with
    no answers under an entry that lists an item is refused 409 for its state, not 422 naming
    the entry's keys. With the module-route test above: under such an entry, a model has no
    route to review until its own route carries the checklist."""
    _, headers = await _a_fitted_model(database, workspace_id, grant, "checklist-general")
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "model:checklist-general@1", "change_summary": "Refit on 2026H1."},
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "APPROVAL_SUBJECT_NOT_IN_REVIEW"
    assert _CHECKLIST_ITEM["key"] not in response.text, response.text


@pytest.mark.req("FR-352")
@pytest.mark.req("FR-386")
async def test_a_version_never_created_is_refused_before_its_checklist(
    client: TestClient, workspace_id, grant, submitter_headers
) -> None:
    """A reference to a version that does not exist is refused 404 (FR-386) before the
    checklist is read, so the refusal does not list the entry's keys."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": f"model:{MODEL_SLUG}@999", "change_summary": "Refit on 2026H1."},
        headers=submitter_headers,
    )
    assert response.status_code == 404, response.text
    assert _CHECKLIST_ITEM["key"] not in response.text, response.text


@pytest.mark.req("FR-352")
async def test_a_dataset_version_whose_entry_lists_an_item_is_submitted_by_the_general_route(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """A Dataset Version has no submit route of its own and is submitted by the general route,
    which carries the checklist: with the item answered, it is accepted."""
    await _allow_the_type(client, workspace_id, grant, database, "dataset_version")
    await _a_model_entry_with_a_checklist(client, workspace_id, grant, "dataset_version")
    await _create_artifact(database, workspace_id, "dataset_version", "checklist-dv", 1)
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    response = client.post(
        "/api/v1/approval-requests",
        json={
            "artifact_ref": "dataset_version:checklist-dv@1",
            "change_summary": "Annual refresh.",
            "checklist": [{"key": _CHECKLIST_ITEM["key"], "checked": True}],
        },
        headers=_headers(submitter, workspace_id),
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "review"


async def _submitted_events(database: Database, workspace_id, ref: str) -> list[Any]:
    from sqlalchemy import select

    from app.db.models import AuditEventRow

    async with database.session() as session:
        return list(
            (
                await session.execute(
                    select(AuditEventRow.after).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.entity_ref == ref,
                        AuditEventRow.action == "approval_request.submitted",
                    )
                )
            ).scalars()
        )


@pytest.mark.req("FR-352")
@pytest.mark.req("FR-356")
async def test_the_submission_event_records_the_answers_and_the_entrys_items(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers
) -> None:
    """The submission's Audit Event records the answers as sent, in their order, and the
    entry's item keys as they stood at submission (FR-352, FR-356, as ruled 2026-12-14). Two
    of the answers are for keys the entry does not list, one checked and one not: they are
    accepted and recorded as sent."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    answers = [
        {"key": "extra-unchecked", "checked": False},
        {"key": _CHECKLIST_ITEM["key"], "checked": True},
        {"key": "extra-checked", "checked": True},
    ]
    response = _submit_with(client, submitter_headers, answers)
    assert response.status_code == 201, response.text
    assert await _submitted_events(database, workspace_id, MODEL) == [
        {
            "status": "review",
            "approvers_required": 1,
            "expedited": False,
            "evidence_ids": [],
            "checklist_answers": answers,
            "checklist_item_keys": [_CHECKLIST_ITEM["key"]],
        }
    ]


@pytest.mark.req("FR-352")
@pytest.mark.parametrize(
    "key",
    ["Not a key", "UPPER", "-leading", "line\nbreak"],
    ids=["space", "upper", "hyphen", "newline"],
)
async def test_an_answer_key_outside_the_item_pattern_is_refused_and_records_nothing(
    key: str, client: TestClient, database: Database, workspace_id, grant, submitter_headers
) -> None:
    """An answer's key has the item key's pattern, so an unlisted answer recorded as sent is
    a key and never free text (FR-352, as ruled 2026-12-14). A key outside it is a malformed
    answer list: 422 `VALIDATION_FAILED` by the shape, and nothing is written."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    answers = [{"key": _CHECKLIST_ITEM["key"], "checked": True}, {"key": key, "checked": True}]
    response = _submit_with(client, submitter_headers, answers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_FAILED", response.text
    assert await _submitted_events(database, workspace_id, MODEL) == []


@pytest.mark.req("FR-352")
async def test_a_refused_checklist_records_no_submission_event(
    client: TestClient, database: Database, workspace_id, grant, submitter_headers
) -> None:
    """A submission refused for its checklist writes nothing: no request and no event."""
    await _a_model_entry_with_a_checklist(client, workspace_id, grant)
    answers = [{"key": _CHECKLIST_ITEM["key"], "checked": False}]
    _refused_naming_the_key(
        _submit_with(client, submitter_headers, answers), "CHECKLIST_INCOMPLETE"
    )
    assert await _submitted_events(database, workspace_id, MODEL) == []
    listed = client.get("/api/v1/approval-requests", headers=submitter_headers)
    assert listed.status_code == 200, listed.text
    assert [r for r in listed.json()["items"] if r["artifact_ref"] == MODEL] == []


@pytest.mark.req("FR-356")
def test_a_request_records_the_evidence_ids_it_was_submitted_with(
    client: TestClient, submitter_headers
) -> None:
    response = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": MODEL, "change_summary": "Refit on 2026H1."},
        headers=submitter_headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert "evidence_ids" in body, f"the request records no evidence ids: {sorted(body)}"
    assert body["evidence_ids"] == [], "the general route pins no evidence by id"


@pytest.mark.req("FR-352")
def test_no_default_policy_entry_lists_a_checklist_item() -> None:
    """The default policy asks no checklist of any type, so every path behaves as before.

    This ties the eight paths that reach `approvals.submit` to "an entry with no items":
    each one's existing test submits under the default policy and must stay green. They are
    test_submitting_returns_a_request_in_review (the general route), and the module paths'
    test_the_creation_event_is_recorded_with_the_request_reference_and_the_submitter,
    test_the_approval_decision_reaches_the_metric,
    test_submission_moves_the_model_to_review_and_creates_the_request,
    test_the_approval_decision_reaches_the_objective,
    test_a_reconciled_structure_reaches_review_with_an_approval_request,
    test_create_submit_approve_a_rating_version and
    test_the_module_submit_creates_the_request.
    """
    from model_schema.approvals import DEFAULT_POLICY

    assert DEFAULT_POLICY.policies
    for entry in DEFAULT_POLICY.policies:
        assert entry.checklist == (), entry.artifact_type


@pytest.mark.req("FR-351")
async def test_a_module_opened_request_cannot_be_reopened_by_the_general_route(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """A characterisation, green before the expedited slice: a version whose request a module
    path opened (`approvals.submit`, which each module submit route calls) is refused by
    `POST /api/v1/approval-requests` with 409 (`uq_approval_requests_open_artifact`). So an
    expedited marker carried only by the general route could not be added to a request a
    module route opened. The request is opened through `approvals.submit` directly: a model
    row written straight to the table has no stored payload the model's own route accepts."""
    from app.platform import approvals as approvals_service
    from model_schema import ActorKind, ArtifactRef, Principal

    await _create_artifact(database, workspace_id, "model", "module-opened", 1)
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    headers = _headers(submitter, workspace_id)
    async with database.unit_of_work() as session:
        await approvals_service.submit(
            session,
            workspace_id=workspace_id,
            submitter=Principal(kind=ActorKind.USER, id=submitter, display="s@insurer.example"),
            artifact_ref=ArtifactRef.parse("model:module-opened@1"),
            change_summary="Refit on 2026H1.",
        )
    again = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "model:module-opened@1", "change_summary": "Expedite it."},
        headers=headers,
    )
    assert again.status_code == 409, again.text
    assert again.json()["title"] == "This artifact version is already under review"


# ---------------------------------------------------------------------------------------
# FR-385's expedited request (WK-677 slice 2; the policy shape decided on #1668, E-b): a policy
# may carry `expedited: {approvers_required}`, and absent means no expedited request is
# accepted. An expedited submission carries a non-blank reason; its count is the smaller of
# the entry's and the expedited one, at least 1. The evidence and checklist are unchanged.
# A Dataset Version is the type the general route reaches, so these tests submit one.

_EXPEDITED_REF = "dataset_version:expedite-dv@1"


async def _an_expedited_policy(
    client: TestClient, workspace_id, grant, database, *, entry: int, expedited: int | None
) -> None:
    """The `dataset_version` entry needs `entry` approvers, and the policy's `expedited`
    needs `expedited` (absent when `None`). Read and written back through the policy route,
    as an admin would; the PUT's refusal is printed, which is the red before the slice."""
    await _allow_the_type(client, workspace_id, grant, database, "dataset_version")
    admin = new_uuid7()
    await grant("admin", principal_id=admin)
    policy = client.get("/api/v1/approval-policy", headers=_headers(admin, workspace_id)).json()
    for item in policy["policies"]:
        if item["artifact_type"] == "dataset_version":
            item["approvers_required"] = entry
    policy.pop("expedited", None)
    if expedited is not None:
        policy["expedited"] = {"approvers_required": expedited}
    response = client.put(
        "/api/v1/approval-policy", json=policy, headers=_headers(admin, workspace_id)
    )
    assert response.status_code == 200, (
        f"the policy refused `expedited`: {response.status_code} {response.text}"
    )


async def _a_submitter(database: Database, workspace_id, grant) -> dict[str, str]:
    """A `pricing_actuary`, and the dataset version they put forward, `validated`, with the
    creation Audit Event that names its author (FR-353), someone else."""
    await _create_authored(
        database, workspace_id, "dataset_version", "expedite-dv", 1, new_uuid7()
    )
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    return _headers(submitter, workspace_id)


def _submit_expedited(client: TestClient, headers, **fields: Any) -> Any:
    return client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": _EXPEDITED_REF, "change_summary": "Hotfix.", **fields},
        headers=headers,
    )


async def _nothing_written(database: Database, workspace_id) -> None:
    """A refused submission writes no request and no submission event."""
    from sqlalchemy import select

    from app.db.models import ApprovalRequestRow, AuditEventRow

    async with database.session() as session:
        rows = (
            await session.execute(
                select(ApprovalRequestRow.id).where(
                    ApprovalRequestRow.workspace_id == workspace_id,
                    ApprovalRequestRow.artifact_ref == _EXPEDITED_REF,
                )
            )
        ).all()
        events = (
            await session.execute(
                select(AuditEventRow.id).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "approval_request.submitted",
                    AuditEventRow.entity_ref == _EXPEDITED_REF,
                )
            )
        ).all()
    assert (rows, events) == ([], []), "a refused submission wrote a request or an event"


def _refused_on(response: Any, field: str) -> None:
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "VALIDATION_FAILED", body
    assert [e["field"] for e in body["errors"]] == [field], body["errors"]


@pytest.mark.req("FR-385")
async def test_an_expedited_submission_needs_the_reduced_count(
    client: TestClient, database: Database, workspace_id, grant, approver_headers
) -> None:
    """Entry 2, `expedited` 1: the request stores 1, and one approval approves it."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=2, expedited=1)
    headers = await _a_submitter(database, workspace_id, grant)
    created = _submit_expedited(
        client, headers, expedited=True, expedited_reason="A filing error in the live table."
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["approvers_required"], body["expedited"]) == (1, True)
    decided = client.post(
        f"/api/v1/approval-requests/{body['id']}/decide",
        json={"decision": "approve", "comment": "Checked."},
        headers=approver_headers,
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "approved"


@pytest.mark.req("FR-385")
async def test_the_expedited_count_is_never_above_the_entrys(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """Entry 1, `expedited` 3: an expedited request never needs more than a normal one."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=3)
    headers = await _a_submitter(database, workspace_id, grant)
    created = _submit_expedited(client, headers, expedited=True, expedited_reason="Urgent.")
    assert created.status_code == 201, created.text
    assert created.json()["approvers_required"] == 1


@pytest.mark.req("FR-385")
async def test_an_expedited_submission_is_refused_when_the_policy_permits_none(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """No `expedited` in the policy: the marker is refused on `expedited`, nothing written."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=None)
    headers = await _a_submitter(database, workspace_id, grant)
    response = _submit_expedited(client, headers, expedited=True, expedited_reason="Urgent.")
    _refused_on(response, "expedited")
    await _nothing_written(database, workspace_id)


@pytest.mark.req("FR-385")
@pytest.mark.parametrize("reason", [None, "", "   "], ids=["missing", "empty", "blank"])
async def test_an_expedited_submission_without_a_reason_is_refused(
    client: TestClient, database: Database, workspace_id, grant, reason: str | None
) -> None:
    """The reason is what the exception log reports, so the marker needs a non-blank one."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    headers = await _a_submitter(database, workspace_id, grant)
    fields: dict[str, Any] = {"expedited": True}
    if reason is not None:
        fields["expedited_reason"] = reason
    _refused_on(_submit_expedited(client, headers, **fields), "expedited_reason")
    await _nothing_written(database, workspace_id)


@pytest.mark.req("FR-385")
async def test_a_reason_without_the_marker_is_refused(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """A reason on a normal submission would read as an exception that was never taken."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    headers = await _a_submitter(database, workspace_id, grant)
    response = _submit_expedited(client, headers, expedited=False, expedited_reason="Urgent.")
    _refused_on(response, "expedited_reason")
    await _nothing_written(database, workspace_id)


@pytest.mark.req("FR-385")
async def test_an_expedited_submission_is_held_to_the_same_evidence_and_checklist(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """FR-385 shortens the count, not the evidence: an expedited submission that leaves the
    entry's checklist item unanswered is refused naming the key, as a normal one is."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    await _a_model_entry_with_a_checklist(client, workspace_id, grant, "dataset_version")
    headers = await _a_submitter(database, workspace_id, grant)
    response = _submit_expedited(client, headers, expedited=True, expedited_reason="Urgent.")
    _refused_naming_the_key(response, "CHECKLIST_INCOMPLETE")
    await _nothing_written(database, workspace_id)


@pytest.mark.req("FR-385")
async def test_the_submission_event_records_the_marker_and_its_reason(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """The submission's Audit Event carries the marker and the reason; a normal submission's
    carries `expedited: false` and no reason."""
    from sqlalchemy import select

    from app.db.models import AuditEventRow

    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    headers = await _a_submitter(database, workspace_id, grant)
    created = _submit_expedited(client, headers, expedited=True, expedited_reason="Urgent.")
    assert created.status_code == 201, created.text
    await _create_artifact(database, workspace_id, "dataset_version", "normal-dv", 1)
    normal = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "dataset_version:normal-dv@1", "change_summary": "Refresh."},
        headers=headers,
    )
    assert normal.status_code == 201, normal.text
    async with database.session() as session:
        events = dict(
            (
                await session.execute(
                    select(AuditEventRow.entity_ref, AuditEventRow.after).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == "approval_request.submitted",
                    )
                )
            ).all()
        )
    expedited_after = events[_EXPEDITED_REF] or {}
    normal_after = events["dataset_version:normal-dv@1"] or {}
    assert (expedited_after.get("expedited"), expedited_after.get("expedited_reason")) == (
        True,
        "Urgent.",
    ), expedited_after
    assert normal_after.get("expedited") is False, normal_after
    assert "expedited_reason" not in normal_after or normal_after["expedited_reason"] is None


@pytest.mark.req("FR-385")
async def test_a_row_holds_a_reason_only_with_the_marker(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """The table holds the pair together (`expedited_reason_iff_expedited`). A row written
    straight to the table, a copy of a real request with a new id, is refused by the CHECK
    (23514) both ways: not expedited with a reason, and expedited with none. An INSERT, which
    the application's role holds on the whole table; its UPDATE grant names other columns, so an
    UPDATE would be refused for the grant before the CHECK."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    headers = await _a_submitter(database, workspace_id, grant)
    created = _submit_expedited(client, headers, expedited=True, expedited_reason="Outage.")
    assert created.status_code == 201, created.text
    async with database.session() as session:
        columns = (
            await session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'approval_requests' ORDER BY ordinal_position"
                )
            )
        ).scalars().all()
    substitute = {
        "id": "CAST(:new_id AS uuid)",
        "expedited": "CAST(:expedited AS boolean)",
        "expedited_reason": "CAST(:reason AS text)",
    }
    statement = text(
        f"INSERT INTO approval_requests ({', '.join(columns)}) "
        f"SELECT {', '.join(substitute.get(c, c) for c in columns)} "
        "FROM approval_requests WHERE id = CAST(:id AS uuid)"
    )
    for expedited, reason in ((False, "A reason without the marker."), (True, None)):
        with pytest.raises(DBAPIError) as exc:
            async with database.unit_of_work() as session:
                await session.execute(
                    statement,
                    {
                        "new_id": str(new_uuid7()),
                        "expedited": expedited,
                        "reason": reason,
                        "id": created.json()["id"],
                    },
                )
        orig = exc.value.orig
        sqlstate = getattr(orig, "sqlstate", None) or getattr(
            getattr(orig, "__cause__", None), "sqlstate", None
        )
        assert sqlstate == "23514", (expedited, reason, exc.value)


@pytest.mark.req("FR-385")
@pytest.mark.req("FR-386")
async def test_a_marker_on_a_version_never_created_is_refused_for_the_version(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """The artifact is resolved before the marker is checked, as before the checklist (FR-352):
    a version that does not exist is refused 404, not 422 for a marker the policy does not
    permit."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=None)
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    response = client.post(
        "/api/v1/approval-requests",
        json={
            "artifact_ref": "dataset_version:expedite-dv@999",
            "change_summary": "Hotfix.",
            "expedited": True,
            "expedited_reason": "Outage.",
        },
        headers=_headers(submitter, workspace_id),
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"


# ---------------------------------------------------------------------------------------
# FR-385's exception log: `GET /api/v1/approval-exceptions`, under `audit:read`, read-only and
# cursor-paginated. It lists every expedited request, whatever its status, newest first, each
# with its reason. The reason is shown only to a holder of `audit:read`: a request read
# (`ApprovalRequest`) carries the marker and never the reason.

_EXCEPTIONS = "/api/v1/approval-exceptions"


async def _an_auditor(workspace_id, grant) -> dict[str, str]:
    auditor = new_uuid7()
    await grant("auditor", principal_id=auditor)
    return _headers(auditor, workspace_id)


async def _expedited_requests(
    client: TestClient, database: Database, workspace_id, grant, approver_headers
) -> tuple[str, str, str]:
    """Three requests in one workspace: `dv-approved` expedited and approved, `dv-rejected`
    expedited and rejected, `dv-normal` not expedited. Returns their ids in that order."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    headers = _headers(submitter, workspace_id)
    ids = []
    for slug, fields in (
        ("dv-approved", {"expedited": True, "expedited_reason": "Reason A."}),
        ("dv-rejected", {"expedited": True, "expedited_reason": "Reason B."}),
        ("dv-normal", {}),
    ):
        await _create_authored(database, workspace_id, "dataset_version", slug, 1, new_uuid7())
        created = client.post(
            "/api/v1/approval-requests",
            json={"artifact_ref": f"dataset_version:{slug}@1", "change_summary": "Go.", **fields},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        ids.append(created.json()["id"])
    for request_id, decision in ((ids[0], "approve"), (ids[1], "reject")):
        decided = client.post(
            f"/api/v1/approval-requests/{request_id}/decide",
            json={"decision": decision, "comment": "Reviewed."},
            headers=approver_headers,
        )
        assert decided.status_code == 200, decided.text
    return ids[0], ids[1], ids[2]


@pytest.mark.req("FR-385")
async def test_a_request_read_carries_the_marker_and_never_the_reason(
    client: TestClient, database: Database, workspace_id, grant
) -> None:
    """The reason is for the holders of `audit:read`: neither the submission's response, the
    request list nor the request's own read returns it to the submitter, who holds no
    `audit:read`."""
    await _an_expedited_policy(client, workspace_id, grant, database, entry=1, expedited=1)
    headers = await _a_submitter(database, workspace_id, grant)
    created = _submit_expedited(client, headers, expedited=True, expedited_reason="Secret.")
    assert created.status_code == 201, created.text
    assert created.json()["expedited"] is True
    listed = client.get("/api/v1/approval-requests", headers=headers)
    assert listed.status_code == 200, listed.text
    read = client.get(f"/api/v1/approval-requests/{created.json()['id']}", headers=headers)
    assert read.status_code == 200, read.text
    assert read.json()["expedited"] is True
    for body in (created.json(), *listed.json()["items"], read.json()):
        assert "expedited_reason" not in body, body
        assert "Secret." not in str(body)


@pytest.mark.req("FR-385")
async def test_the_exception_log_lists_every_expedited_request_and_no_other(
    client: TestClient, database: Database, workspace_id, grant, approver_headers
) -> None:
    """Every expedited request, whatever its status, newest first, with its status and
    reason; the normal request is not listed."""
    approved, rejected, _ = await _expedited_requests(
        client, database, workspace_id, grant, approver_headers
    )
    response = client.get(_EXCEPTIONS, headers=await _an_auditor(workspace_id, grant))
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [
        (i["request"]["id"], i["request"]["status"], i["expedited_reason"]) for i in items
    ] == [(rejected, "rejected", "Reason B."), (approved, "approved", "Reason A.")]


@pytest.mark.req("FR-385")
async def test_the_exception_log_is_workspace_scoped(
    client: TestClient, database: Database, workspace_id, grant, approver_headers
) -> None:
    """An auditor of another workspace sees none of this workspace's expedited requests."""
    await _expedited_requests(client, database, workspace_id, grant, approver_headers)
    other = new_uuid7()
    auditor = new_uuid7()
    await grant_roles_as_owner(
        other, auditor, "auditor", workspace=True, membership=True, rules_author_id=auditor
    )
    response = client.get(_EXCEPTIONS, headers=_headers(auditor, other))
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


@pytest.mark.req("FR-385")
async def test_the_exception_log_requires_its_permission(
    client: TestClient, database: Database, workspace_id, grant, approver_headers
) -> None:
    """A caller without `audit:read` (the submitting `pricing_actuary`) is refused."""
    await _expedited_requests(client, database, workspace_id, grant, approver_headers)
    submitter = new_uuid7()
    await grant("pricing_actuary", principal_id=submitter)
    response = client.get(_EXCEPTIONS, headers=_headers(submitter, workspace_id))
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "PERMISSION_DENIED"


@pytest.mark.req("FR-385")
async def test_the_exception_log_pages_by_cursor(
    client: TestClient, database: Database, workspace_id, grant, approver_headers
) -> None:
    """`limit=1` over the two entries gives two pages and a closing `None` cursor; a limit
    above the maximum is refused."""
    approved, rejected, _ = await _expedited_requests(
        client, database, workspace_id, grant, approver_headers
    )
    auditor = await _an_auditor(workspace_id, grant)
    first = client.get(_EXCEPTIONS, params={"limit": 1}, headers=auditor)
    assert first.status_code == 200, first.text
    cursor = first.json()["next_cursor"]
    assert [i["request"]["id"] for i in first.json()["items"]] == [rejected]
    assert cursor is not None
    second = client.get(_EXCEPTIONS, params={"limit": 1, "cursor": cursor}, headers=auditor)
    assert second.status_code == 200, second.text
    assert [i["request"]["id"] for i in second.json()["items"]] == [approved]
    assert second.json()["next_cursor"] is None
    assert client.get(_EXCEPTIONS, params={"limit": 201}, headers=auditor).status_code == 422
