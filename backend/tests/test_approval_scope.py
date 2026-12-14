"""The approver-role check of an approval decision reads the scope of a role assignment
(`06` FR-345, FR-354).

A role assignment counts for a request only where its scope covers the request's resource:
a workspace-wide assignment covers every request, a scoped one only its own kind and id. A
`deployment` request is about an Environment, a `dataset_version` request about a Dataset, and
every other approvable type has no resource a scope kind identifies, so only a workspace-wide
assignment covers it.

Every principal here holds `approval:decide` through a workspace-wide `approver` assignment, and
the policy under test names `deployer` as the role that may decide: the role check alone decides
each outcome, never the permission. One test is the exception: its principal holds
`approval:decide` only under a scope, so the permission check refuses it. The assignments are
written through the owner's seam (`seed_as_owner`), as `test_approvals.py` does, because the
application role holds no INSERT on the table.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from backend.tests.conftest_db import seed_as_owner
from backend.tests.test_approvals import _no_evidence_authors, _user
from sqlalchemy import func, select

from app.db.models import (
    ApprovalDecisionRow,
    ApprovalPolicyRow,
    ApprovalRequestRow,
    AuditEventRow,
    DatasetRow,
    DeploymentRequestRow,
    EnvironmentRow,
    RoleAssignmentRow,
    RoleRow,
)
from app.db.session import Database
from app.errors import PlatformError
from app.platform import approvals, environments, rbac
from model_schema import (
    ApprovalPolicy,
    ApprovalPolicyEntry,
    ArtifactRef,
    DecisionKind,
    EnvironmentCreate,
    JobSource,
    Permission,
    Principal,
    ScopeType,
    new_uuid7,
)

#: The artifact types no scope kind identifies, each with the reference its request carries.
NO_SCOPE_KIND = {
    "model": "model:scope-case@1",
    "custom_objective": "custom_objective:scope-case@1",
    "custom_metric": "custom_metric:scope-case@1",
    "peril_structure": "peril_structure:scope-case@1",
    "rating_version": "rating_version:scope-case@1",
    "validation_rule": "validation_rule:scope-case@1",
}


async def _grant(
    database: Database,
    workspace_id: UUID,
    principal: Principal,
    role: str,
    *,
    scope_type: ScopeType = ScopeType.WORKSPACE,
    scope_id: UUID | None = None,
    revoked: bool = False,
    expires_in: timedelta | None = None,
) -> None:
    async def seed(session) -> None:  # type: ignore[no-untyped-def]
        await rbac.seed_builtin_roles(session, workspace_id)
        role_row = (
            await session.execute(
                select(RoleRow).where(RoleRow.workspace_id == workspace_id, RoleRow.slug == role)
            )
        ).scalar_one()
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=principal.id,
                role_id=role_row.id,
                scope_type=scope_type.value,
                scope_id=scope_id,
                revoked_at=datetime.now(UTC) if revoked else None,
                expires_at=datetime.now(UTC) + expires_in if expires_in is not None else None,
                # A granted row, as the product writes one: not seeded, and granted by
                # another principal (the provenance check and the self-grant rule).
                granted_by=_user("granter").id,
            )
        )

    await seed_as_owner(seed)


async def _approver(database: Database, workspace_id: UUID, label: str = "p") -> Principal:
    """A principal that holds `approval:decide` and nothing the policy below names."""
    principal = _user(label)
    await _grant(database, workspace_id, principal, "approver")
    return principal


async def _environment(database: Database, workspace_id: UUID, label: str) -> tuple[str, UUID]:
    slug = f"scope-{label}-{new_uuid7().hex[-8:]}"
    await environments.create_environment(
        database,
        workspace_id,
        _user("admin"),
        EnvironmentCreate(slug=slug, name=slug, promotion_order=900 + len(label)),
    )
    async with database.session() as session:
        env_id = (
            await session.execute(select(EnvironmentRow.id).where(EnvironmentRow.slug == slug))
        ).scalar_one()
    return slug, env_id


async def _dataset(
    database: Database, workspace_id: UUID, slug: str | None = None
) -> tuple[str, UUID]:
    slug = slug or f"scope-ds-{new_uuid7().hex[-8:]}"
    dataset_id = new_uuid7()

    async def seed(session) -> None:  # type: ignore[no-untyped-def]
        session.add(
            DatasetRow(
                id=dataset_id, workspace_id=workspace_id, slug=slug, name=slug, owner_id=new_uuid7()
            )
        )

    await seed_as_owner(seed)
    return slug, dataset_id


async def _deployment_request(
    database: Database, workspace_id: UUID, environment: tuple[str, UUID]
) -> ArtifactRef:
    """The Deployment Request `deployment:<slug>@1`, in review, targeting `environment`."""
    slug, environment_id = environment

    async def seed(session) -> None:  # type: ignore[no-untyped-def]
        session.add(
            DeploymentRequestRow(
                workspace_id=workspace_id,
                slug=slug,
                version=1,
                environment_id=environment_id,
                rating_version_ref="rating_version:scope-case@1",
                status="review",
                evidence={},
                change_summary="FR-345 scope table.",
                submitted_by=new_uuid7(),
            )
        )

    await seed_as_owner(seed)
    return ArtifactRef.parse(f"deployment:{slug}@1")


async def _policy(
    database: Database, workspace_id: UUID, entries: list[ApprovalPolicyEntry]
) -> None:
    """A policy that names `deployer` for each of `entries`, replacing the workspace's."""
    async with database.unit_of_work() as session:
        session.add(
            ApprovalPolicyRow(
                workspace_id=workspace_id,
                policy=ApprovalPolicy(policies=tuple(entries)).model_dump(mode="json"),
            )
        )


def _entry(
    artifact_type: str,
    environment: str | None = None,
    roles: tuple[str, ...] = ("deployer",),
    required: int = 1,
) -> ApprovalPolicyEntry:
    return ApprovalPolicyEntry(
        artifact_type=artifact_type,
        environment=environment,
        approvers_required=required,
        approver_roles=roles,
    )


async def _request(
    database: Database,
    workspace_id: UUID,
    ref: ArtifactRef,
    environment: str | None = None,
) -> UUID:
    """One request in review, by a principal who is neither the author nor a decider here."""
    submitter = _user("submitter")
    async with database.unit_of_work() as session:
        from app.platform import audit

        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=_user("author"),
            source=JobSource.API,
            action=approvals.CREATION_ACTIONS[ref.type],
            entity_ref=str(ref),
        )
        row = await approvals.submit(
            session,
            workspace_id=workspace_id,
            submitter=submitter,
            artifact_ref=ref,
            change_summary="FR-345 scope table.",
            environment=environment,
        )
        return row.id


async def _stored_request(
    database: Database, workspace_id: UUID, ref: ArtifactRef, environment: str | None
) -> UUID:
    """A request in review as one stored before `submit` refused a column that disagrees with
    the Deployment Request's target: the row written directly, with its creation event."""
    async with database.unit_of_work() as session:
        from app.platform import audit

        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=_user("author"),
            source=JobSource.API,
            action=approvals.CREATION_ACTIONS[ref.type],
            entity_ref=str(ref),
        )
        row = ApprovalRequestRow(
            workspace_id=workspace_id,
            artifact_ref=str(ref),
            artifact_type=ref.type,
            environment=environment,
            submitted_by=_user("submitter").id,
            change_summary="FR-345 scope table.",
            status="review",
            approvers_required=1,
        )
        session.add(row)
        await session.flush()
        return row.id


async def _decide(
    database: Database, workspace_id: UUID, request_id: UUID, approver: Principal
) -> ApprovalRequestRow:
    async with database.unit_of_work() as session:
        return await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id,
            request_id=request_id,
            approver=approver,
            decision=DecisionKind.APPROVE,
        )


async def _decisions(database: Database, request_id: UUID) -> int:
    async with database.session() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(ApprovalDecisionRow)
                .where(ApprovalDecisionRow.request_id == request_id)
            )
            or 0
        )


async def _status(database: Database, request_id: UUID) -> str:
    async with database.session() as session:
        row = await session.get(ApprovalRequestRow, request_id)
        assert row is not None
        return str(row.status)


async def _refused(
    database: Database, workspace_id: UUID, request_id: UUID, approver: Principal
) -> PlatformError:
    """The role check refuses, and nothing was recorded: no decision row, the request open.

    The permission check refuses with the same (403, `PERMISSION_DENIED`), so the refusal is
    also bound to the role check: it is not an `rbac.PermissionDeniedError`, and it carries
    the role check's title.
    """
    with pytest.raises(PlatformError) as refusal:
        await _decide(database, workspace_id, request_id, approver)
    assert (refusal.value.status_code, refusal.value.code) == (403, "PERMISSION_DENIED")
    assert not isinstance(refusal.value, rbac.PermissionDeniedError)
    assert refusal.value.title == "Your role may not approve this artifact type"
    assert await _decisions(database, request_id) == 0
    assert await _status(database, request_id) == "review"
    return refusal.value


async def _two_environments(
    database: Database, workspace_id: UUID
) -> tuple[tuple[str, UUID], tuple[str, UUID], UUID, UUID]:
    """Environments A and B, the policy naming `deployer` for both, and one request for each."""
    env_a, env_b = await _environment(database, workspace_id, "a"), await _environment(
        database, workspace_id, "b"
    )
    await _policy(
        database, workspace_id, [_entry("deployment", env_a[0]), _entry("deployment", env_b[0])]
    )
    request_a = await _request(
        database, workspace_id, await _deployment_request(database, workspace_id, env_a), env_a[0]
    )
    request_b = await _request(
        database, workspace_id, await _deployment_request(database, workspace_id, env_b), env_b[0]
    )
    return env_a, env_b, request_a, request_b


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_role_assigned_at_one_environment_decides_within_that_environment_only(
    database: Database, workspace_id: UUID
) -> None:
    (_, env_a_id), _env_b, request_a, request_b = await _two_environments(database, workspace_id)
    principal = await _approver(database, workspace_id)
    await _grant(
        database,
        workspace_id,
        principal,
        "deployer",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_a_id,
    )

    await _refused(database, workspace_id, request_b, principal)
    decided = await _decide(database, workspace_id, request_a, principal)

    assert decided.status == "approved"
    assert await _decisions(database, request_a) == 1


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_principal_without_the_role_is_refused_in_every_environment(
    database: Database, workspace_id: UUID
) -> None:
    """Control: the approver role alone names nothing the policy accepts."""
    _a, _b, request_a, request_b = await _two_environments(database, workspace_id)
    principal = await _approver(database, workspace_id)

    await _refused(database, workspace_id, request_a, principal)
    await _refused(database, workspace_id, request_b, principal)


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_approval_decide_held_only_under_a_scope_does_not_decide_even_there(
    database: Database, workspace_id: UUID
) -> None:
    """The decision needs `approval:decide` workspace-wide: a scoped grant of it is not enough.

    The `approver` role is assigned at Environment A only, and `deployer`, which the policy
    names but which holds no `approval:decide`, is assigned workspace-wide. The role check
    passes for request A, so the refusal is the permission check's: an
    `rbac.PermissionDeniedError` naming no resource, and nothing recorded.
    """
    (_, env_a_id), _env_b, request_a, _request_b = await _two_environments(database, workspace_id)
    principal = _user("scoped-approver")
    await _grant(
        database,
        workspace_id,
        principal,
        "approver",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_a_id,
    )
    await _grant(database, workspace_id, principal, "deployer")

    with pytest.raises(rbac.PermissionDeniedError) as refusal:
        await _decide(database, workspace_id, request_a, principal)

    assert (refusal.value.status_code, refusal.value.code) == (403, "PERMISSION_DENIED")
    assert refusal.value.permission is Permission.APPROVAL_DECIDE
    assert refusal.value.resource is None
    assert await _decisions(database, request_a) == 0
    assert await _status(database, request_a) == "review"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_workspace_wide_assignment_decides_in_every_environment(
    database: Database, workspace_id: UUID
) -> None:
    _a, _b, request_a, request_b = await _two_environments(database, workspace_id)
    principal = await _approver(database, workspace_id)
    await _grant(database, workspace_id, principal, "deployer")

    assert (await _decide(database, workspace_id, request_a, principal)).status == "approved"
    assert (await _decide(database, workspace_id, request_b, principal)).status == "approved"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_scoped_and_a_workspace_wide_assignment_each_count_where_they_cover(
    database: Database, workspace_id: UUID
) -> None:
    """One principal, two assignments of the role: the scoped one is not widened and the
    workspace-wide one is not narrowed."""
    (_, env_a_id), _b, request_a, request_b = await _two_environments(database, workspace_id)
    principal = await _approver(database, workspace_id)
    await _grant(
        database,
        workspace_id,
        principal,
        "deployer",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_a_id,
    )
    await _grant(database, workspace_id, principal, "deployer")

    assert (await _decide(database, workspace_id, request_a, principal)).status == "approved"
    assert (await _decide(database, workspace_id, request_b, principal)).status == "approved"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
@pytest.mark.parametrize("how", ["revoked", "expired"])
async def test_an_assignment_that_is_revoked_or_expired_counts_nowhere(
    database: Database, workspace_id: UUID, how: str
) -> None:
    """The filters the scope check sits beside are unchanged, in scope and out of it."""
    (_, env_a_id), _b, request_a, request_b = await _two_environments(database, workspace_id)
    principal = await _approver(database, workspace_id)
    await _grant(
        database,
        workspace_id,
        principal,
        "deployer",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_a_id,
        revoked=how == "revoked",
        expires_in=timedelta(seconds=-60) if how == "expired" else None,
    )

    await _refused(database, workspace_id, request_a, principal)
    await _refused(database, workspace_id, request_b, principal)


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_role_assigned_at_one_dataset_decides_within_that_dataset_only(
    database: Database, workspace_id: UUID
) -> None:
    (slug_a, dataset_a), (slug_b, _dataset_b) = (
        await _dataset(database, workspace_id),
        await _dataset(database, workspace_id),
    )
    await _policy(database, workspace_id, [_entry("dataset_version")])
    request_a = await _request(
        database, workspace_id, ArtifactRef.parse(f"dataset_version:{slug_a}@1")
    )
    request_b = await _request(
        database, workspace_id, ArtifactRef.parse(f"dataset_version:{slug_b}@1")
    )
    principal = await _approver(database, workspace_id)
    await _grant(
        database,
        workspace_id,
        principal,
        "deployer",
        scope_type=ScopeType.DATASET,
        scope_id=dataset_a,
    )

    await _refused(database, workspace_id, request_b, principal)
    assert (await _decide(database, workspace_id, request_a, principal)).status == "approved"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
@pytest.mark.parametrize("artifact_type", sorted(NO_SCOPE_KIND))
@pytest.mark.parametrize("scope_kind", [ScopeType.ENVIRONMENT, ScopeType.DATASET])
async def test_a_request_no_scope_kind_identifies_accepts_a_workspace_wide_assignment_only(
    database: Database, workspace_id: UUID, artifact_type: str, scope_kind: ScopeType
) -> None:
    await _policy(database, workspace_id, [_entry(artifact_type)])
    request_id = await _request(
        database, workspace_id, ArtifactRef.parse(NO_SCOPE_KIND[artifact_type])
    )
    scoped = await _approver(database, workspace_id, "scoped")
    resource = (
        (await _environment(database, workspace_id, "x"))[1]
        if scope_kind is ScopeType.ENVIRONMENT
        else (await _dataset(database, workspace_id))[1]
    )
    await _grant(
        database, workspace_id, scoped, "deployer", scope_type=scope_kind, scope_id=resource
    )
    wide = await _approver(database, workspace_id, "wide")
    await _grant(database, workspace_id, wide, "deployer")

    await _refused(database, workspace_id, request_id, scoped)
    await _decide(database, workspace_id, request_id, wide)

    assert await _decisions(database, request_id) == 1


@pytest.mark.req("FR-345")
async def test_the_refusal_writes_no_decision_event(
    database: Database, workspace_id: UUID
) -> None:
    """Nothing is audited for a decision that was not recorded. The same count reads one
    after the decision in scope, so its zero is not the count of a query that matches nothing."""
    (slug_a, env_a_id), (slug_b, _), request_a, request_b = await _two_environments(
        database, workspace_id
    )
    principal = await _approver(database, workspace_id)
    await _grant(
        database,
        workspace_id,
        principal,
        "deployer",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_a_id,
    )
    await _refused(database, workspace_id, request_b, principal)

    async def approve_events(slug: str) -> int:
        async with database.session() as session:
            return int(
                await session.scalar(
                    select(func.count())
                    .select_from(AuditEventRow)
                    .where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == "approval_request.approve",
                        AuditEventRow.entity_ref == f"deployment:{slug}@1",
                    )
                )
                or 0
            )

    assert await approve_events(slug_b) == 0
    await _decide(database, workspace_id, request_a, principal)
    assert await approve_events(slug_a) == 1


async def _closed_case(
    database: Database,
    workspace_id: UUID,
    request_id: UUID,
    scope_type: ScopeType,
    scope_id: UUID,
) -> None:
    """A request whose resource is not found: an assignment scoped elsewhere counts nowhere,
    and a workspace-wide one still decides."""
    scoped = await _approver(database, workspace_id, "scoped")
    await _grant(
        database, workspace_id, scoped, "deployer", scope_type=scope_type, scope_id=scope_id
    )
    await _refused(database, workspace_id, request_id, scoped)

    wide = await _approver(database, workspace_id, "wide")
    await _grant(database, workspace_id, wide, "deployer")
    assert (await _decide(database, workspace_id, request_id, wide)).status == "approved"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
@pytest.mark.parametrize("stored", ["other-environment", "none"])
async def test_a_deployment_request_is_scoped_by_its_targets_environment_not_its_column(
    database: Database, workspace_id: UUID, stored: str
) -> None:
    """The Environment is the one the Deployment Request targets; the request's own
    `environment` column is not read for scope, whether it names another Environment or none
    (each a request stored before `submit` refused the first and filled in the second). A
    general policy entry matches either column, so only the scope decides."""
    env_a = await _environment(database, workspace_id, "a")
    env_b = await _environment(database, workspace_id, "b")
    await _policy(database, workspace_id, [_entry("deployment")])
    ref = await _deployment_request(database, workspace_id, env_a)
    request_id = await _stored_request(
        database, workspace_id, ref, env_b[0] if stored == "other-environment" else None
    )

    at_b = await _approver(database, workspace_id, "at-b")
    await _grant(
        database,
        workspace_id,
        at_b,
        "deployer",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_b[1],
    )
    await _refused(database, workspace_id, request_id, at_b)

    at_a = await _approver(database, workspace_id, "at-a")
    await _grant(
        database,
        workspace_id,
        at_a,
        "deployer",
        scope_type=ScopeType.ENVIRONMENT,
        scope_id=env_a[1],
    )
    assert (await _decide(database, workspace_id, request_id, at_a)).status == "approved"


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_deployment_requests_policy_entry_is_its_targets_not_its_columns(
    database: Database, workspace_id: UUID
) -> None:
    """The policy entry, so the approver roles, is chosen by the Deployment Request's target:
    a request stored with a column naming B and targeting A is decided by A's entry. Every
    assignment here is workspace-wide, so the scope covers both and only the entry decides."""
    env_a = await _environment(database, workspace_id, "a")
    env_b = await _environment(database, workspace_id, "b")
    await _policy(
        database,
        workspace_id,
        [
            _entry("deployment", env_a[0], ("deployer",)),
            _entry("deployment", env_b[0], ("auditor",)),
        ],
    )
    ref = await _deployment_request(database, workspace_id, env_a)
    request_id = await _stored_request(database, workspace_id, ref, env_b[0])

    holds_b_role = await _approver(database, workspace_id, "b-role")
    await _grant(database, workspace_id, holds_b_role, "auditor")
    await _refused(database, workspace_id, request_id, holds_b_role)

    holds_a_role = await _approver(database, workspace_id, "a-role")
    await _grant(database, workspace_id, holds_a_role, "deployer")
    assert (await _decide(database, workspace_id, request_id, holds_a_role)).status == "approved"


@pytest.mark.req("FR-345")
async def test_a_deployment_request_whose_column_names_another_environment_is_refused_at_submit(
    database: Database, workspace_id: UUID
) -> None:
    """`submit` refuses a `deployment` request whose `environment` names an Environment other
    than its Deployment Request's target, with 422 naming `environment`, and stores nothing."""
    env_a = await _environment(database, workspace_id, "a")
    env_b = await _environment(database, workspace_id, "b")
    await _policy(database, workspace_id, [_entry("deployment")])
    ref = await _deployment_request(database, workspace_id, env_a)

    with pytest.raises(PlatformError) as refusal:
        await _request(database, workspace_id, ref, env_b[0])

    assert (refusal.value.status_code, refusal.value.code) == (422, "VALIDATION_FAILED")
    assert [e.field for e in refusal.value.errors] == ["environment"]
    async with database.session() as session:
        stored = await session.scalar(
            select(func.count())
            .select_from(ApprovalRequestRow)
            .where(ApprovalRequestRow.artifact_ref == str(ref))
        )
    assert stored == 0


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-354")
async def test_a_deployment_requests_approver_count_is_its_targets_entrys(
    database: Database, workspace_id: UUID
) -> None:
    """Submitted with no `environment`, a request is held to its target's entry: Environment
    A's entry asks for two approvers and the general entry for one, so the stored count is
    two and one approval leaves the request in review."""
    env_a = await _environment(database, workspace_id, "a")
    await _policy(
        database, workspace_id, [_entry("deployment"), _entry("deployment", env_a[0], required=2)]
    )
    ref = await _deployment_request(database, workspace_id, env_a)
    request_id = await _request(database, workspace_id, ref, None)
    async with database.session() as session:
        row = await session.get(ApprovalRequestRow, request_id)
        assert row is not None
        assert row.approvers_required == 2

    first = await _approver(database, workspace_id, "first")
    await _grant(database, workspace_id, first, "deployer")
    assert (await _decide(database, workspace_id, request_id, first)).status == "review"


@pytest.mark.req("FR-345")
async def test_a_deployment_request_submitted_with_no_environment_stores_its_targets_slug(
    database: Database, workspace_id: UUID
) -> None:
    """The stored and the published `environment` of a request submitted with none is the
    slug of the Environment its Deployment Request targets."""
    env_a = await _environment(database, workspace_id, "a")
    await _policy(database, workspace_id, [_entry("deployment")])
    ref = await _deployment_request(database, workspace_id, env_a)
    request_id = await _request(database, workspace_id, ref, None)

    async with database.session() as session:
        row = await session.get(ApprovalRequestRow, request_id)
        assert row is not None
        assert row.environment == env_a[0]
        assert approvals.to_approval_request(row, []).environment == env_a[0]


@pytest.mark.req("FR-345")
async def test_a_deployment_request_whose_reference_names_no_deployment_request_has_no_resource(
    database: Database, workspace_id: UUID
) -> None:
    """The column names a real Environment, but the reference names no Deployment Request in
    this workspace: there is no resource, so only a workspace-wide assignment decides."""
    env_a = await _environment(database, workspace_id, "a")
    await _policy(database, workspace_id, [_entry("deployment", env_a[0])])
    request_id = await _request(
        database, workspace_id, ArtifactRef.parse(f"deployment:{env_a[0]}@1"), env_a[0]
    )

    await _closed_case(database, workspace_id, request_id, ScopeType.ENVIRONMENT, env_a[1])


@pytest.mark.req("FR-345")
async def test_a_deployment_request_naming_an_unknown_environment_has_no_resource(
    database: Database, workspace_id: UUID
) -> None:
    _slug, env_id = await _environment(database, workspace_id, "real")
    ghost = f"scope-ghost-{new_uuid7().hex[-8:]}"
    await _policy(database, workspace_id, [_entry("deployment", ghost)])
    request_id = await _request(
        database, workspace_id, ArtifactRef.parse(f"deployment:{ghost}@1"), ghost
    )

    await _closed_case(database, workspace_id, request_id, ScopeType.ENVIRONMENT, env_id)


@pytest.mark.req("FR-345")
async def test_a_dataset_version_request_naming_an_unknown_dataset_has_no_resource(
    database: Database, workspace_id: UUID
) -> None:
    _slug, dataset_id = await _dataset(database, workspace_id)
    ghost = f"scope-ghost-{new_uuid7().hex[-8:]}"
    await _policy(database, workspace_id, [_entry("dataset_version")])
    request_id = await _request(
        database, workspace_id, ArtifactRef.parse(f"dataset_version:{ghost}@1")
    )

    await _closed_case(database, workspace_id, request_id, ScopeType.DATASET, dataset_id)


@pytest.mark.req("FR-345")
async def test_a_deployment_request_with_no_environment_has_no_resource(
    database: Database, workspace_id: UUID
) -> None:
    _slug, env_id = await _environment(database, workspace_id, "real")
    await _policy(database, workspace_id, [_entry("deployment")])
    request_id = await _request(
        database, workspace_id, ArtifactRef.parse("deployment:scope-null-env@1")
    )

    await _closed_case(database, workspace_id, request_id, ScopeType.ENVIRONMENT, env_id)


@pytest.mark.req("FR-345")
@pytest.mark.parametrize("in_this_workspace", [True, False], ids=["same-slug-here", "only-there"])
async def test_a_dataset_of_another_workspace_with_the_same_slug_is_never_the_resource(
    database: Database, workspace_id: UUID, in_this_workspace: bool
) -> None:
    """The Dataset a request names is looked up in the request's own workspace only.

    Another workspace holds a Dataset with the slug the request names, and an assignment in
    this workspace is scoped to that Dataset's id: it counts nowhere here. With the slug also
    in this workspace, the request's resource is this workspace's Dataset, and an assignment
    scoped to it decides; with the slug only there, the request has no resource.
    """
    slug = f"scope-ds-{new_uuid7().hex[-8:]}"
    _slug, there = await _dataset(database, new_uuid7(), slug)
    here = (await _dataset(database, workspace_id, slug))[1] if in_this_workspace else None
    await _policy(database, workspace_id, [_entry("dataset_version")])
    request_id = await _request(
        database, workspace_id, ArtifactRef.parse(f"dataset_version:{slug}@1")
    )

    if here is None:
        await _closed_case(database, workspace_id, request_id, ScopeType.DATASET, there)
        return
    elsewhere = await _approver(database, workspace_id, "elsewhere")
    await _grant(
        database, workspace_id, elsewhere, "deployer", scope_type=ScopeType.DATASET, scope_id=there
    )
    await _refused(database, workspace_id, request_id, elsewhere)

    local = await _approver(database, workspace_id, "local")
    await _grant(
        database, workspace_id, local, "deployer", scope_type=ScopeType.DATASET, scope_id=here
    )
    assert (await _decide(database, workspace_id, request_id, local)).status == "approved"


def _calls_named(tree: ast.AST, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None))
        == name
    ]


def _loads_only_as_argument_of(function: ast.AST, variable: str, callee: str) -> list[int]:
    """The lines where `variable` is read other than as an argument of a call to `callee`."""
    allowed = {
        id(arg)
        for call in _calls_named(function, callee)
        for arg in [*call.args, *(keyword.value for keyword in call.keywords)]
        if isinstance(arg, ast.Name) and arg.id == variable
    }
    return [
        node.lineno
        for node in ast.walk(function)
        if isinstance(node, ast.Name)
        and node.id == variable
        and isinstance(node.ctx, ast.Load)
        and id(node) not in allowed
    ]


@pytest.mark.req("FR-345")
@pytest.mark.req("FR-343")
def test_the_approval_resource_reaches_only_the_role_lookup() -> None:
    """FR-343's scan exempts `approval_resource` (`NOT_A_PERMISSION_CHECK`) because its resource
    scopes the approver-role lookup and no permission check. This holds that, by AST over the
    application's source: every call of `approval_resource` is assigned to a name, that name is
    never reassigned or deleted, and it is read only as an argument of `_roles_of` (so it is never
    returned, stored in an attribute or a container, or passed to any other call); in `_roles_of`
    its `resource` parameter is read only as an argument of `rbac._covers`. A resource that
    reached `require_permission` or any other call would fail here, and the exemption with it."""
    root = Path(approvals.__file__).resolve().parents[1]
    callers = 0
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        functions = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        for call in _calls_named(tree, "approval_resource"):
            callers += 1
            owner = min(
                (f for f in functions if f.lineno <= call.lineno <= (f.end_lineno or f.lineno)),
                key=lambda f: (f.end_lineno or f.lineno) - f.lineno,
            )
            assigned = [
                node
                for node in ast.walk(owner)
                if isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and (
                    node.value is call
                    or (isinstance(node.value, ast.Await) and node.value.value is call)
                )
            ]
            where = f"{path.name}:{call.lineno}"
            assert len(assigned) == 1, (
                f"{where}: approval_resource's result is not assigned to a name"
            )
            target = assigned[0].targets[0]
            variable = target.id  # type: ignore[attr-defined]
            rebound = [
                node.lineno
                for node in ast.walk(owner)
                if isinstance(node, ast.Name)
                and node.id == variable
                and not isinstance(node.ctx, ast.Load)
                and node is not target
            ]
            assert rebound == [], (
                f"{where}: `{variable}` is reassigned or deleted at lines {rebound}"
            )
            # A return, an attribute or container store, or any other call reads the name: each
            # is a read outside `_roles_of`.
            stray = _loads_only_as_argument_of(owner, variable, "_roles_of")
            assert stray == [], f"{where}: `{variable}` read outside `_roles_of` at lines {stray}"
    assert callers > 0, "no call of approval_resource was found: this test went blind"
    tree = ast.parse(Path(approvals.__file__).read_text())
    roles_of = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "_roles_of"
    )
    stray = _loads_only_as_argument_of(roles_of, "resource", "_covers")
    assert stray == [], f"_roles_of reads `resource` outside `rbac._covers` at lines {stray}"
