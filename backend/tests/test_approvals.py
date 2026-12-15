"""The approval state machine (`06` §3.2, R1, FR-351/353/354/355/356/357)."""

from __future__ import annotations

from uuid import UUID

import pytest
from backend.tests.conftest_db import seed_as_owner
from backend.tests.test_api_approvals import (  # noqa: F401
    _allow_the_type,
    _create_authored,
    _headers,
    api_settings,
    client,
    submitter_headers,
)
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.db.models import ApprovalDecisionRow, AuditEventRow, RoleAssignmentRow, RoleRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import approvals, audit, rbac
from model_schema import (
    DEFAULT_POLICY,
    ActorKind,
    ApprovalStatus,
    ArtifactRef,
    DecisionKind,
    JobSource,
    Principal,
    ScopeType,
    Severity,
    ValidationLayer,
    new_uuid7,
)

MODEL = ArtifactRef.parse("model:motor-ad-frequency@7")
RATING = ArtifactRef.parse("rating_version:motor-gb@27")


def _user(label: str = "u") -> Principal:
    return Principal(kind=ActorKind.USER, id=new_uuid7(), display=f"{label}@insurer.example")


async def _with_role(database: Database, workspace_id, principal: Principal, role: str):
    async def _seed(session):
        await rbac.seed_builtin_roles(session, workspace_id)
        row = (
            await session.execute(
                select(RoleRow).where(
                    RoleRow.workspace_id == workspace_id, RoleRow.slug == role
                )
            )
        ).scalar_one()
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=principal.id,
                role_id=row.id,
                scope_type=ScopeType.WORKSPACE.value,
                seeded=True,
            )
        )
    await seed_as_owner(_seed)


#: Who created the versions these tests submit: nobody who submits or decides here.
AUTHOR = Principal(kind=ActorKind.USER, id=new_uuid7(), display="author@insurer.example")


async def _submit(database: Database, workspace_id, submitter: Principal, ref=MODEL):
    async with database.unit_of_work() as session:
        # The version's creation Audit Event, as its owning module records it: its actor is
        # the author `06` FR-353 (amended 2026-09-28) keeps out of the approval, and a
        # version without one fails closed. These tests pin versions no module created, so
        # the event is the only trace of an author there is.
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=AUTHOR,
            source=JobSource.API,
            action=approvals.CREATION_ACTIONS[ref.type],
            entity_ref=str(ref),
        )
        row = await approvals.submit(
            session,
            workspace_id=workspace_id,
            submitter=submitter,
            artifact_ref=ref,
            change_summary="AD frequency refit on 2026H1 data.",
        )
        return row.id


async def _no_evidence_authors(
    session: object, *, workspace_id: object, artifact_ref: object
) -> set[UUID]:
    """The golden-quote delta author resolver `decide` requires for a `rating_version`
    request (PL-1189). These requests pin no golden-quote evidence, so no author."""
    return set()

# -- separation of duties (R1, FR-353) ------------------------------------------------


@pytest.mark.req("FR-353")
async def test_the_submitter_cannot_approve_their_own_work(
    database: Database, workspace_id
) -> None:
    """`06` R1. Checked before the permission, so a submitter who *is* an approver gets the
    true reason rather than a misleading one about permissions."""
    submitter = _user("submitter")
    await _with_role(database, workspace_id, submitter, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.decide(
                session,
                evidence_authors=_no_evidence_authors,
                
                workspace_id=workspace_id,
                request_id=request_id,
                approver=submitter,
                decision=DecisionKind.APPROVE,
            )
    assert exc.value.code == "SUBMITTER_CANNOT_APPROVE"
    assert exc.value.status_code == 403


@pytest.mark.req("FR-353")
async def test_two_approvals_must_come_from_distinct_principals(
    database: Database, workspace_id
) -> None:
    """Negative, enforced by a unique constraint rather than by a check that can be
    forgotten: a second decision from the same person cannot be stored."""
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter, ref=RATING)

    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            
            workspace_id=workspace_id,
            request_id=request_id,
            approver=approver,
            decision=DecisionKind.APPROVE,
        )
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.decide(
                session,
                evidence_authors=_no_evidence_authors,
                
                workspace_id=workspace_id,
                request_id=request_id,
                approver=approver,
                decision=DecisionKind.APPROVE,
            )
    assert exc.value.code == "DUPLICATE_APPROVER"


@pytest.mark.req("FR-353")
def test_separation_of_duties_cannot_be_configured_away() -> None:
    """`06` §4.2 marks it `configurable: false`; a rule configuration can disable is not one."""
    from model_schema import ApprovalPolicy

    with pytest.raises(ValueError, match="cannot be true"):
        ApprovalPolicy(submitter_may_approve=True)


# -- the lifecycle (FR-351) -------------------------------------------------------------


@pytest.mark.req("FR-351")
async def test_one_approval_approves_a_model(database: Database, workspace_id) -> None:
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        row = await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            
            workspace_id=workspace_id,
            request_id=request_id,
            approver=approver,
            decision=DecisionKind.APPROVE,
            comment="Diagnostics are clean.",
        )
    assert row.status == ApprovalStatus.APPROVED
    assert row.decided_at is not None


@pytest.mark.req("FR-354")
async def test_a_rating_version_needs_two_approvals(
    database: Database, workspace_id
) -> None:
    """The policy, not the machine, decides how many (`06` §4.2)."""
    submitter, first, second = _user("s"), _user("a1"), _user("a2")
    for approver in (first, second):
        await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter, ref=RATING)

    async with database.unit_of_work() as session:
        row = await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=first, decision=DecisionKind.APPROVE,
        )
    assert row.status == ApprovalStatus.REVIEW  # still open after one

    async with database.unit_of_work() as session:
        row = await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=second, decision=DecisionKind.APPROVE,
        )
    assert row.status == ApprovalStatus.APPROVED


@pytest.mark.req("FR-355")
async def test_requesting_changes_needs_a_comment_and_returns_to_draft(
    database: Database, workspace_id
) -> None:
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.decide(
                session,
                evidence_authors=_no_evidence_authors,
                workspace_id=workspace_id, request_id=request_id,
                approver=approver, decision=DecisionKind.REQUEST_CHANGES,
            )
    assert exc.value.title == "Requesting changes requires a comment"

    async with database.unit_of_work() as session:
        row = await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=approver, decision=DecisionKind.REQUEST_CHANGES,
            comment="Young-driver relativities need the GIPP evidence attached.",
        )
    assert row.status == ApprovalStatus.CHANGES_REQUESTED


@pytest.mark.req("FR-351")
async def test_a_decided_request_cannot_be_decided_again(
    database: Database, workspace_id
) -> None:
    """Negative: an approved request reopened is an approval nobody granted."""
    submitter, first, second = _user("s"), _user("a1"), _user("a2")
    for approver in (first, second):
        await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=first, decision=DecisionKind.APPROVE,
        )
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.decide(
                session,
                evidence_authors=_no_evidence_authors,
                workspace_id=workspace_id, request_id=request_id,
                approver=second, decision=DecisionKind.REJECT,
            )
    assert exc.value.code == "APPROVAL_ALREADY_DECIDED"


# -- pinning (FR-356) -----------------------------------------------------------------


@pytest.mark.req("FR-356")
async def test_an_approval_does_not_carry_over_to_a_new_version(
    database: Database, workspace_id
) -> None:
    """FR-356, structural rather than checked.

    The request names `model:…@7`; a changed artifact is `@8` and a different reference, so
    there is no staleness check to forget. The proof is that `@8` can be submitted while
    `@7` is approved — they are separate requests, not one carried forward.
    """
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    first = await _submit(database, workspace_id, submitter, ref=MODEL)

    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=first,
            approver=approver, decision=DecisionKind.APPROVE,
        )

    successor = ArtifactRef.parse("model:motor-ad-frequency@8")
    second = await _submit(database, workspace_id, submitter, ref=successor)
    assert second != first

    async with database.session() as session:
        from app.db.models import ApprovalRequestRow

        row = await session.get(ApprovalRequestRow, second)
    assert row.status == ApprovalStatus.REVIEW
    assert row.artifact_ref == "model:motor-ad-frequency@8"


@pytest.mark.req("FR-351")
async def test_one_artifact_version_cannot_have_two_open_requests(
    database: Database, workspace_id
) -> None:
    """Negative: two open reviews can reach different answers, with nothing to say which
    one a deployment obeys."""
    submitter = _user("s")
    await _submit(database, workspace_id, submitter)
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.submit(
                session,
                workspace_id=workspace_id,
                submitter=submitter,
                artifact_ref=MODEL,
                change_summary="again",
            )
    assert exc.value.title == "This artifact version is already under review"


# -- withdrawal (FR-357) ---------------------------------------------------------------


@pytest.mark.req("FR-357")
async def test_an_approval_can_be_withdrawn_before_deployment(
    database: Database, workspace_id
) -> None:
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=approver, decision=DecisionKind.APPROVE,
        )
    async with database.unit_of_work() as session:
        row = await approvals.withdraw(
            session, workspace_id=workspace_id, request_id=request_id,
            actor=approver, reason="Superseded by a corrected refit.",
        )
    assert row.status == ApprovalStatus.WITHDRAWN
    assert row.withdrawn_reason.startswith("Superseded")


@pytest.mark.req("FR-351")
async def test_withdrawing_an_approved_request_leaves_the_moment_it_was_decided(
    database: Database, workspace_id
) -> None:
    """`decided_at` is written once, on leaving `review`: approve, then withdraw, and it still
    reads the approval's time. The withdrawal's own time is its audit event's `at`, written after
    the flush (`approvals.withdraw`); the database refuses any other write of `decided_at` on
    that edge (`approval_requests_decision_guard`), so a writer that overwrote it fails here."""
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)
    async with database.unit_of_work() as session:
        approved = await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=approver, decision=DecisionKind.APPROVE,
        )
        decided_at = approved.decided_at
    assert decided_at is not None
    async with database.unit_of_work() as session:
        withdrawn = await approvals.withdraw(
            session, workspace_id=workspace_id, request_id=request_id,
            actor=approver, reason="Superseded by a corrected refit.",
        )
    assert withdrawn.status == ApprovalStatus.WITHDRAWN
    assert withdrawn.decided_at == decided_at
    async with database.session() as session:
        event = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "approval_request.withdrawn",
                )
            )
        ).scalar_one()
    assert event.at >= decided_at


@pytest.mark.req("FR-357")
async def test_an_approval_cannot_be_withdrawn_once_the_artifact_is_live(
    database: Database, workspace_id
) -> None:
    """Negative: it would leave live behaviour with no approval behind it."""
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=approver, decision=DecisionKind.APPROVE,
        )
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.withdraw(
                session, workspace_id=workspace_id, request_id=request_id,
                actor=approver, reason="changed my mind", artifact_is_live=True,
            )
    assert exc.value.code == "WITHDRAW_AFTER_DEPLOY_FORBIDDEN"


@pytest.mark.req("FR-357")
async def test_withdrawal_requires_a_reason(database: Database, workspace_id) -> None:
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.withdraw(
                session, workspace_id=workspace_id, request_id=request_id,
                actor=approver, reason="  ",
            )
    assert exc.value.title == "Withdrawal requires a reason"


# -- policy (FR-354) --------------------------------------------------------------------


@pytest.mark.req("FR-354")
async def test_a_role_the_policy_does_not_name_cannot_approve(
    database: Database, workspace_id
) -> None:
    """Negative: `approval:decide` is necessary, not sufficient — the policy names roles."""
    submitter, deployer = _user("s"), _user("d")
    await _with_role(database, workspace_id, deployer, "deployer")
    # Give the deployer the raw permission so the refusal is about the *role*, not the
    # permission — otherwise this test passes for the wrong reason.
    await _with_role(database, workspace_id, deployer, "approver")
    request_id = await _submit(database, workspace_id, submitter)

    async with database.unit_of_work() as session:
        policy = await approvals.policy_for(session, workspace_id)
        from model_schema import ApprovalPolicy, ApprovalPolicyEntry

        narrowed = ApprovalPolicy(
            policies=(
                ApprovalPolicyEntry(
                    artifact_type="model",
                    approvers_required=1,
                    approver_roles=("admin",),
                ),
                *[p for p in policy.policies if p.artifact_type != "model"],
            )
        )
        from app.db.models import ApprovalPolicyRow as PolicyRow

        session.add(
            PolicyRow(workspace_id=workspace_id, policy=narrowed.model_dump(mode="json"))
        )

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.decide(
                session,
                evidence_authors=_no_evidence_authors,
                workspace_id=workspace_id, request_id=request_id,
                approver=deployer, decision=DecisionKind.APPROVE,
            )
    assert exc.value.code == "PERMISSION_DENIED"
    assert "admin" in (exc.value.detail or "")


@pytest.mark.req("FR-354")
async def test_an_artifact_type_with_no_policy_cannot_be_submitted(
    database: Database, workspace_id
) -> None:
    """Approving against no policy is approving against no requirement."""
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.submit(
                session,
                workspace_id=workspace_id,
                submitter=_user("s"),
                artifact_ref=ArtifactRef.parse("dataset:motor-gb@3"),
                change_summary="new snapshot",
            )
    assert exc.value.title == "No approval policy for this artifact type"


# -- auditing (FR-368) --------------------------------------------------------------------


@pytest.mark.req("FR-368")
async def test_every_step_is_audited_and_the_chain_verifies(
    database: Database, workspace_id
) -> None:
    from app.platform import audit as audit_service

    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)
    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=approver, decision=DecisionKind.APPROVE, comment="clean",
        )
    async with database.unit_of_work() as session:
        await approvals.withdraw(
            session, workspace_id=workspace_id, request_id=request_id,
            actor=approver, reason="superseded",
        )

    async with database.session() as session:
        actions = [
            e.action
            for e in (
                await session.execute(
                    select(AuditEventRow)
                    .where(AuditEventRow.workspace_id == workspace_id)
                    .order_by(AuditEventRow.sequence)
                )
            ).scalars()
        ]
        checked = await audit_service.verify_chain(session, workspace_id)

    assert "approval_request.submitted" in actions
    assert "approval_request.approve" in actions
    assert "approval_request.withdrawn" in actions
    assert checked == len(actions)


@pytest.mark.req("FR-353")
async def test_a_decision_is_recorded_against_its_approver(
    database: Database, workspace_id
) -> None:
    submitter, approver = _user("s"), _user("a")
    await _with_role(database, workspace_id, approver, "approver")
    request_id = await _submit(database, workspace_id, submitter)
    async with database.unit_of_work() as session:
        await approvals.decide(
            session,
            evidence_authors=_no_evidence_authors,
            workspace_id=workspace_id, request_id=request_id,
            approver=approver, decision=DecisionKind.APPROVE, comment="ok",
        )
    async with database.session() as session:
        decision = (
            await session.execute(
                select(ApprovalDecisionRow).where(
                    ApprovalDecisionRow.request_id == request_id
                )
            )
        ).scalar_one()
    assert decision.approver_id == approver.id
    assert decision.comment == "ok"

@pytest.mark.req("FR-364")
async def test_a_policy_below_the_evidence_floor_is_refused(
    database: Database, workspace_id
) -> None:
    """Negative: `06` §3.3 is a floor and §4.2 may only add to it (OQ-639).

    The deciding case, run as written: an admin editing the transparency kind out of the
    model policy. Submission would enforce the union regardless, so what this refusal
    protects is the policy *document* — an insurer reading its own policy is entitled to see
    what a submission will be held to, and one that says less than the platform enforces
    misleads the only person who can change it.
    """
    from model_schema import ApprovalPolicy, ApprovalPolicyEntry

    admin = _user("a")
    await _with_role(database, workspace_id, admin, "admin")

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.set_policy(
                session,
                workspace_id=workspace_id,
                actor=admin,
                policy=ApprovalPolicy(
                    policies=(
                        ApprovalPolicyEntry(
                            artifact_type="model",
                            approvers_required=1,
                            approver_roles=("approver",),
                            evidence=("diagnostics",),
                        ),
                    )
                ),
            )
    assert exc.value.code == "POLICY_BELOW_EVIDENCE_FLOOR"
    assert "transparency_artifact_if_non_glm" in (exc.value.detail or "")

    #: And nothing was stored: a refused edit must leave the previous policy in force,
    #: rather than a workspace ending up with neither the old policy nor the new one.
    async with database.unit_of_work() as session:
        assert await approvals.policy_for(session, workspace_id) == DEFAULT_POLICY


@pytest.mark.req("FR-364")
async def test_a_policy_stored_below_the_floor_is_still_submitted_against_the_floor(
    database: Database, workspace_id
) -> None:
    """A policy written before FR-364 cannot dodge the floor by being old.

    Written straight into the table, which is how a pre-2026-08-18 row got there: `set_policy`
    would refuse it now. Loading it is deliberate — refusing at read time would lock a
    workspace out of its own approvals — so the floor is applied at the point of use instead.
    """
    from app.db.models import ApprovalPolicyRow as PolicyRow
    from model_schema import ApprovalPolicy, ApprovalPolicyEntry

    legacy = ApprovalPolicy(
        policies=(
            ApprovalPolicyEntry(
                artifact_type="model",
                approvers_required=1,
                approver_roles=("approver",),
                evidence=(),
            ),
        )
    )
    async with database.unit_of_work() as session:
        session.add(
            PolicyRow(workspace_id=workspace_id, policy=legacy.model_dump(mode="json"))
        )

    async with database.unit_of_work() as session:
        stored = await approvals.policy_for(session, workspace_id)
    assert stored.entry_for("model").evidence == ()
    assert stored.effective_evidence("model") == (
        "diagnostics",
        "transparency_artifact_if_non_glm",
    )


@pytest.mark.req("FR-363")
async def test_a_policy_dropping_the_metric_certificate_is_refused(
    database: Database, workspace_id
) -> None:
    """Negative: the `custom_metric` floor added 2026-08-22, at the layer that enforces it.

    The sibling in `packages/model-schema/tests/test_approvals.py` proves `below_floor()`
    reports the drop; this proves `set_policy` refuses it, which is the half a workspace
    admin actually meets. Both are needed — the shape and its enforcement are in different
    packages by `CLAUDE.md` §2's rule, and a floor nothing refuses is a comment.
    """
    from model_schema import ApprovalPolicy, ApprovalPolicyEntry

    admin = _user("a")
    await _with_role(database, workspace_id, admin, "admin")

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await approvals.set_policy(
                session,
                workspace_id=workspace_id,
                actor=admin,
                policy=ApprovalPolicy(
                    policies=(
                        ApprovalPolicyEntry(
                            artifact_type="custom_metric",
                            approvers_required=1,
                            approver_roles=("approver",),
                            evidence=(),
                        ),
                    )
                ),
            )
    assert exc.value.code == "POLICY_BELOW_EVIDENCE_FLOOR"
    assert "metric_certificate" in (exc.value.detail or "")

    #: And nothing was stored, on the same reasoning as the model case above.
    async with database.unit_of_work() as session:
        assert await approvals.policy_for(session, workspace_id) == DEFAULT_POLICY


# -- the author columns agree with the creation event (FR-353 as amended 2026-09-28) ----


async def _creation_actor(database: Database, workspace_id, artifact_type: str, ref: str):
    """The actor id of `ref`'s creation Audit Event — what the approval check reads."""
    async with database.session() as session:
        actors = (
            await session.execute(
                select(AuditEventRow.actor).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.entity_ref == ref,
                    AuditEventRow.action == approvals.CREATION_ACTIONS[artifact_type],
                )
            )
        ).scalars().all()
    assert len(actors) == 1, actors
    return UUID(actors[0]["id"])


@pytest.mark.req("FR-353")
async def test_a_rating_versions_created_by_is_its_creation_events_actor(
    database: Database, workspace_id
) -> None:
    """`created_by` is a copy of the author, not a second source: the check reads the event,
    and this holds the copy to it on a version made by the real create path."""
    from app.platform import rating_versions

    analyst = _user("analyst")
    await _with_role(database, workspace_id, analyst, "analyst")
    async with database.unit_of_work() as session:
        row = await rating_versions.create_rating_version(
            session, workspace_id=workspace_id, actor=analyst, slug="authored-rv",
            dataset_version_id=new_uuid7(), model_ref=MODEL,
        )
        ref, created_by = f"rating_version:{row.slug}@{row.version}", row.created_by
    assert created_by == analyst.id
    assert await _creation_actor(database, workspace_id, "rating_version", ref) == created_by


@pytest.mark.req("FR-353")
async def test_a_dataset_versions_created_by_is_its_creation_events_actor(
    database: Database, workspace_id
) -> None:
    """As above, for `dataset_version`, whose reference carries the dataset's slug."""
    from app.platform import datasets

    analyst = _user("analyst")
    await _with_role(database, workspace_id, analyst, "analyst")
    async with database.unit_of_work() as session:
        dataset = await datasets.create_dataset(
            session, workspace_id=workspace_id, actor=analyst, slug="authored-ds"
        )
        row = await datasets.new_version(
            session, workspace_id=workspace_id, actor=analyst, dataset_id=dataset.id
        )
        ref, created_by = f"dataset_version:{dataset.slug}@{row.version}", row.created_by
    assert created_by == analyst.id
    assert await _creation_actor(database, workspace_id, "dataset_version", ref) == created_by


@pytest.mark.req("FR-353")
async def test_a_validation_rules_authored_by_is_its_creation_events_actor(
    database: Database, workspace_id
) -> None:
    """As above, for `validation_rule`, whose column is named `authored_by`."""
    from app.platform import validation_rules

    analyst = _user("analyst")
    await _with_role(database, workspace_id, analyst, "analyst")
    async with database.unit_of_work() as session:
        row = await validation_rules.create_rule(
            session, workspace_id=workspace_id, actor=analyst, slug="authored-rule",
            layer=ValidationLayer.STRUCTURAL, check="range", severity=Severity.FAIL,
        )
        ref, authored_by = f"validation_rule:{row.slug}@{row.version}", row.authored_by
    assert authored_by == analyst.id
    assert await _creation_actor(database, workspace_id, "validation_rule", ref) == authored_by


@pytest.mark.req("FR-357")
async def test_withdrawing_an_approved_request_leaves_its_decision_time_unchanged(
    client: TestClient,  # noqa: F811
    database: Database,
    workspace_id,
    grant,
    submitter_headers,  # noqa: F811
) -> None:
    """The moment of a decision is written once, on leaving review. A `dataset_version` has no
    decision hook, so approve-then-withdraw is the one pair of API calls that succeeds
    (a rating version's withdrawal of an approved request is refused 409). `decided_at` after
    the withdrawal is the value the approval wrote; the withdrawal keeps its own time in its
    audit event."""
    await _allow_the_type(client, workspace_id, grant, database, "dataset_version")
    await _create_authored(database, workspace_id, "dataset_version", "ds-withdraw", 1, new_uuid7())
    created = client.post(
        "/api/v1/approval-requests",
        json={"artifact_ref": "dataset_version:ds-withdraw@1", "change_summary": "Ship."},
        headers=submitter_headers,
    )
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    approver = new_uuid7()
    await grant("approver", principal_id=approver)
    headers = _headers(approver, workspace_id)
    decided = client.post(
        f"/api/v1/approval-requests/{request_id}/decide",
        json={"decision": "approve", "comment": "Reviewed."},
        headers=headers,
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "approved"

    async def decision_time() -> object:
        async with database.session() as session:
            return (
                await session.execute(
                    text("SELECT decided_at FROM approval_requests WHERE id = :id"),
                    {"id": request_id},
                )
            ).scalar_one()

    approved_at = await decision_time()
    assert approved_at is not None
    withdrawn = client.post(
        f"/api/v1/approval-requests/{request_id}/withdraw",
        json={"reason": "second thoughts"},
        headers=headers,
    )
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "withdrawn"
    assert await decision_time() == approved_at


@pytest.mark.req("FR-385")
@pytest.mark.parametrize(("expedited_count", "stored"), [(1, 2), (3, 3)])
async def test_a_non_convex_objective_adds_one_to_the_expedited_count(
    database: Database, workspace_id, expedited_count: int, stored: int
) -> None:
    """`02` FR-152's +1 is a rule no policy can remove, so it applies to the expedited count
    too. With the `model` entry at 2 and one additional approver: `expedited` 1 stores
    1 + 1 = 2, where the normal count would be 3; `expedited` 3 stores min(2, 3) + 1 = 3, where
    a count not capped at the entry's would be 4. Predicted red before the expedited slice:
    the policy refuses `expedited`, and `submit` has no `expedited` parameter."""
    from model_schema import ApprovalPolicy

    admin = _user("a")
    await _with_role(database, workspace_id, admin, "admin")
    dumped = DEFAULT_POLICY.model_dump(mode="json")
    (model,) = [e for e in dumped["policies"] if e["artifact_type"] == "model"]
    model["approvers_required"] = 2
    policy = ApprovalPolicy.model_validate(
        {**dumped, "expedited": {"approvers_required": expedited_count}}
    )
    async with database.unit_of_work() as session:
        await approvals.set_policy(session, workspace_id=workspace_id, actor=admin, policy=policy)

    async with database.unit_of_work() as session:
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=AUTHOR,
            source=JobSource.API,
            action=approvals.CREATION_ACTIONS[MODEL.type],
            entity_ref=str(MODEL),
        )
        row = await approvals.submit(
            session,
            workspace_id=workspace_id,
            submitter=_user("s"),
            artifact_ref=MODEL,
            change_summary="Hotfix.",
            additional_approvers=1,
            expedited=True,
            expedited_reason="A filing error in the live table.",
        )
        assert row.approvers_required == stored
        assert (row.expedited, row.expedited_reason) == (True, "A filing error in the live table.")
