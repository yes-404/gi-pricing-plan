"""The Deployment and the Deployment Request (`03` §4.12, FR-267; WK-674 Slice 2, `PL-1392` Task 5).

A **Deployment** binds one `approved`, compiled Rating Version to one Environment. A target
with a `deployment` entry in the Approval Policy (`prod` by default) is **gated**: it is
deployed only by naming an **approved Deployment Request**, the artifact this module owns
(`RL-1301` A.1). Submission writes the request, its pinned evidence and its approval request
in one transaction; `apply_approval_decision` is the only writer of `approved` (`RL-1301` A.4;
the database's approval guard refuses any other).

`platform/approvals.py` imports nothing from here (DEP-1, Acceptance 5): `06` receives the
facts it needs through arguments and through `app.api.approvals`' fan-out.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pagination import COUNT_CAP, Page, decode_cursor, encode_cursor
from app.db.models import (
    ApprovalRequestRow,
    DeploymentRequestRow,
    DeploymentRow,
    EnvironmentRow,
    RatingVersionRow,
)
from app.db.session import Database
from app.errors import PlatformError
from app.platform import approvals, audit, environments, rbac
from app.platform import rating_versions as rating_versions_service
from app.platform.bundle_hydration import Revalidate
from app.platform.deployment_switch import (
    COMMIT_TIMEOUT_SECONDS,
    PREPARE_TIMEOUT_SECONDS,
    PrepareOutcome,
    SwitchIncompleteError,
    SwitchMessage,
    SwitchRegistry,
    commit_round,
    prepare_round,
)
from app.platform.modelling import ComponentFlag, flagged_refusal
from model_schema import (
    ApprovalStatus,
    ArtifactRef,
    Deployment,
    DeploymentCreate,
    DeploymentCreated,
    DeploymentRequest,
    DeploymentRequestCreate,
    DeploymentRequestEvidence,
    DeploymentRequestStatus,
    JobSource,
    Permission,
    Principal,
    PromotionSkip,
    RollbackCreate,
    ScopeType,
    SwitchReport,
    new_uuid7,
    promotion_order_refusal,
)
from pricing_core.rating.stored_payload import STORED_PAYLOAD_INVALID
from pricing_core.safe_error import CodedError, safe_error_detail

__all__ = [
    "Deployed",
    "apply_approval_decision",
    "deploy",
    "deploy_and_switch",
    "list_deployments",
    "resolve_artifact_ref",
    "rollback",
    "rollback_and_switch",
    "submit_request",
]

_CREATED = "deployment_request.created"
_SWITCHED = "deployment.switched"
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Deployed:
    """A Deployment written in the caller's transaction, and what is owed after it commits.

    `prepared` is the PREPARE set (the `after` of `deployment.created` carries it);
    `commit_message` is the COMMIT round to send once the transaction has committed, or `None`
    when no switch is configured (an app with no Redis lifespan).
    """

    deployment: Deployment
    prepared: frozenset[str]
    receivers: int
    pruned_stale: frozenset[str]
    commit_message: SwitchMessage | None


# -- shared checks ------------------------------------------------------------------------


def _require_rating_version(ref: ArtifactRef, *, what: str) -> None:
    """G3: a Rating Version is the only deployable subject, refused before any row is read."""
    if ref.type != "rating_version":
        raise PlatformError(
            "VALIDATION_FAILED",
            "Only a Rating Version can be deployed",
            422,
            f"{what} names a {ref.type!r} ({ref}). A Rating Version is the only deployable "
            "subject (`03` §4.12); a Sub-graph reaches a deployment only inside the Rating "
            "Version that pins it.",
        )


async def _authorised_environment(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    slug: str,
    lock: bool = False,
    count_management: Callable[[], Awaitable[None]] | None = None,
) -> EnvironmentRow:
    """The target Environment, after `deployment:promote` with it as the resource and after
    the retired check (`RL-1301` B.2; `RL-1401` item 3: after the permission, before the
    Rating Version is read). An unknown slug is 404 (`RL-1401` T3). `count_management`, when
    given, is awaited right after the permission check passes (`RL-1687` (1a): a `403` is
    never counted)."""
    env = await environments._load(session, slug, lock=lock)
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.DEPLOYMENT_PROMOTE,
        resource=rbac.ResourceRef(scope_type=ScopeType.ENVIRONMENT, scope_id=env.id),
    )
    if count_management is not None:
        await count_management()
    environments._require_not_retired(env, "deployed to")
    return env


async def _approved_compiled_version(
    session: AsyncSession, *, workspace_id: UUID, ref: ArtifactRef
) -> tuple[RatingVersionRow, str, str]:
    """The `approved` Rating Version `ref` names, its Bundle hash and its payload digest
    (FR-238, FR-239, FR-243).

    **Compiled only** (`RL-1401` item 2): a version whose `bundle` metadata is absent or has no
    `content_hash` has no hash to record, and one with no `blob_sha256` has no payload digest to
    name at PREPARE. Each is refused after the `approved` check, so a draft reports its status
    first.
    """
    row = (
        await session.execute(
            select(RatingVersionRow).where(
                RatingVersionRow.workspace_id == workspace_id,
                RatingVersionRow.slug == ref.slug,
                RatingVersionRow.version == ref.version,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise PlatformError(
            "NOT_FOUND", "Rating version not found", 404, f"No rating version {ref}."
        )
    if row.status != "approved":
        raise PlatformError(
            "VALIDATION_FAILED",
            "Only an approved Rating Version can be deployed",
            409,
            f"{ref} is {row.status}; only an `approved` version deploys (FR-238, FR-267).",
        )
    content_hash = (row.bundle or {}).get("content_hash")
    if not content_hash:
        raise PlatformError(
            "BUNDLE_COMPILE_FAILED",
            "The Rating Version has no compiled Bundle",
            409,
            f"{ref} has no `content_hash`, so there is no Bundle hash to record (FR-239; "
            "`RL-1401`). It cannot be compiled once it has left `draft` (`RL-1379`): the way "
            "forward is a new draft version.",
        )
    payload_sha256 = (row.bundle or {}).get("blob_sha256")
    if not payload_sha256:
        raise PlatformError(
            "BUNDLE_COMPILE_FAILED",
            "The Rating Version has no compiled Bundle",
            409,
            f"{ref} records no payload digest (`blob_sha256`), so the deployment switch has no "
            "digest to name (FR-243). It cannot be compiled once it has left `draft` (`RL-1379`): "
            "the way forward is a new draft version.",
        )
    return row, str(content_hash), str(payload_sha256)


async def _refuse_flagged(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    row: RatingVersionRow,
    ref: ArtifactRef,
    action: str,
) -> tuple[ComponentFlag, ...]:
    """`03` FR-267 with `06` FR-359: a deploy, and the submission of a Deployment Request, are
    refused `ARTIFACT_FLAGGED` while a component the version pins carries a flag. Read after
    the bundle re-validation and locked, so a flag cannot arrive before the commit. Returns
    the flags (empty), which the deploy's event records."""
    flags = await rating_versions_service.pinned_component_flags(
        session, workspace_id=workspace_id, row=row, lock=True
    )
    if flags:
        raise flagged_refusal(str(ref), flags, action=action)
    return flags


async def _predecessor_deployment(
    session: AsyncSession, *, workspace_id: UUID, env: EnvironmentRow, ref: ArtifactRef
) -> tuple[str | None, DeploymentRow | None]:
    """The predecessor's slug and the latest Deployment of `ref` in it, if any (FR-429)."""
    predecessor = env.requires_prior_environment
    if predecessor is None:
        return None, None
    found = (
        await session.execute(
            select(DeploymentRow)
            .join(EnvironmentRow, EnvironmentRow.id == DeploymentRow.environment_id)
            .where(
                DeploymentRow.workspace_id == workspace_id,
                EnvironmentRow.slug == predecessor,
                DeploymentRow.rating_version_ref == str(ref),
            )
            .order_by(DeploymentRow.deployed_at.desc(), DeploymentRow.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return predecessor, found


def _to_request(row: DeploymentRequestRow) -> DeploymentRequest:
    return DeploymentRequest(
        id=row.id,
        workspace_id=row.workspace_id,
        ref=_request_ref(row),
        environment=row.slug,
        rating_version_ref=ArtifactRef.parse(row.rating_version_ref),
        change_summary=row.change_summary,
        status=DeploymentRequestStatus(row.status),
        approval_request_id=row.approval_request_id,
        evidence=DeploymentRequestEvidence.model_validate(row.evidence),
        submitted_by=row.submitted_by,
        created_at=row.created_at,
    )


def _request_ref(row: DeploymentRequestRow) -> ArtifactRef:
    return ArtifactRef(type="deployment", slug=row.slug, version=row.version)


def _to_deployment(
    row: DeploymentRow, env_slug: str, request_ref: ArtifactRef | None
) -> Deployment:
    return Deployment(
        id=row.id,
        workspace_id=row.workspace_id,
        environment=env_slug,
        rating_version_ref=ArtifactRef.parse(row.rating_version_ref),
        bundle_hash=row.bundle_hash,
        deployed_by=row.deployed_by,
        deployed_at=row.deployed_at,
        reason=row.reason,
        deployment_request_ref=request_ref,
    )


def _missing_floor(evidence: dict[str, Any]) -> list[str]:
    """The `deployment` evidence-floor items a row's `evidence` does not hold (FR-364)."""
    from model_schema import EVIDENCE_FLOOR

    return [item for item in EVIDENCE_FLOOR["deployment"] if not evidence.get(item)]


# -- the Deployment Request ---------------------------------------------------------------


async def submit_request(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    environment: str,
    body: DeploymentRequestCreate,
    revalidate: Revalidate,
    count_management: Callable[[], Awaitable[None]] | None = None,
) -> DeploymentRequest:
    """Write a Deployment Request with its evidence **once**, and submit it (`RL-1301` A).

    Order: G3, the Environment and `deployment:promote`, the retired check, the Rating Version
    (`approved`, then compiled), the expedited marker (`06` FR-385), the revalidation, the
    policy entry, then the two evidence items. The row, its
    approval request and the `deployment_request.created` Audit Event share one transaction;
    that event's actor is the request's Author for `06` FR-353 (`RL-1401` item 1).
    """
    _require_rating_version(body.rating_version_ref, what="A deployment request")
    # Locked: the version is numbered per Environment, so two submissions into one
    # Environment serialise rather than racing for the same `@n`.
    env = await _authorised_environment(
        session,
        workspace_id=workspace_id,
        actor=actor,
        slug=environment,
        lock=True,
        count_management=count_management,
    )
    ref = body.rating_version_ref
    version_row, _, _ = await _approved_compiled_version(
        session, workspace_id=workspace_id, ref=ref
    )
    policy = await approvals.policy_for(session, workspace_id)
    # FR-385: the marker is checked after the version's own refusals and before the
    # revalidation, the flags (`06` FR-359) and the row, so a refused marker writes nothing.
    approvals.refuse_expedited_marker(policy, body.expedited, body.expedited_reason)
    await revalidate(session, ref=ref)
    await _refuse_flagged(
        session,
        workspace_id=workspace_id,
        row=version_row,
        ref=ref,
        action="put into a Deployment Request",
    )

    entry = policy.entry_for("deployment", env.slug)
    if entry is None:
        raise PlatformError(
            "VALIDATION_FAILED",
            "No approval policy for this artifact type",
            422,
            f"The workspace policy has no `deployment` entry for {env.slug!r}, so it is not a "
            "gated target and takes no Deployment Request (`RL-1301` A.5). Deploy to it "
            "directly.",
        )

    approval = (
        await session.execute(
            select(ApprovalRequestRow)
            .where(
                ApprovalRequestRow.workspace_id == workspace_id,
                ApprovalRequestRow.artifact_ref == str(ref),
                ApprovalRequestRow.status == ApprovalStatus.APPROVED.value,
            )
            .order_by(ApprovalRequestRow.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    predecessor, deployed = await _predecessor_deployment(
        session, workspace_id=workspace_id, env=env, ref=ref
    )
    reason = promotion_order_refusal(
        entry,
        target=env.slug,
        predecessor=predecessor,
        predecessor_deployed=deployed is not None,
        skip=body.skip,
    )
    pinned: UUID | PromotionSkip | None = (
        deployed.id if deployed is not None else body.skip if predecessor is not None else None
    )
    if reason is not None or approval is None or pinned is None:
        raise PlatformError(
            "EVIDENCE_INCOMPLETE",
            "The deployment request's evidence is incomplete",
            422,
            reason
            or (
                f"{ref} has no decided approval request."
                if approval is None
                else f"{env.slug!r} has no predecessor Environment to pin a deployment or a "
                "skip of, so every request into it is refused. Remove the `deployment` policy "
                f"entry for {env.slug!r} to make it an ungated target "
                "(`requires_prior_environment` cannot be changed after creation)."
            ),
        )
    evidence = DeploymentRequestEvidence(rating_version_approval=approval.id, uat_deployment=pinned)

    number = (
        await session.execute(
            select(func.coalesce(func.max(DeploymentRequestRow.version), 0)).where(
                DeploymentRequestRow.workspace_id == workspace_id,
                DeploymentRequestRow.slug == env.slug,
            )
        )
    ).scalar_one() + 1
    request_ref = ArtifactRef(type="deployment", slug=env.slug, version=number)
    row = DeploymentRequestRow(
        workspace_id=workspace_id,
        slug=env.slug,
        version=number,
        environment_id=env.id,
        rating_version_ref=str(ref),
        status=DeploymentRequestStatus.REVIEW.value,
        evidence=evidence.model_dump(mode="json"),
        change_summary=body.change_summary,
        submitted_by=actor.id,
    )
    session.add(row)
    await session.flush()
    submitted = await approvals.submit(
        session,
        workspace_id=workspace_id,
        submitter=actor,
        artifact_ref=request_ref,
        change_summary=body.change_summary,
        environment=env.slug,
        evidence_ids=(f"rating_version_approval:{evidence.rating_version_approval}",)
        + (
            (f"uat_deployment:{evidence.uat_deployment}",)
            if isinstance(evidence.uat_deployment, UUID)
            else ()
        ),
        expedited=body.expedited,
        expedited_reason=body.expedited_reason,
    )
    row.approval_request_id = submitted.id
    await session.flush()
    await session.refresh(row)
    model = _to_request(row)
    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action=_CREATED,
        entity_ref=str(request_ref),
        before=None,
        after=model.model_dump(mode="json"),
    )
    return model


async def resolve_artifact_ref(
    session: AsyncSession, *, workspace_id: UUID, artifact_ref: ArtifactRef
) -> bool:
    """The generic `POST /approval-requests`' resolver for a `deployment` reference.

    `False` for another type, as its siblings do. For a `deployment` reference it accepts
    **only** a Deployment Request row in `review` whose evidence holds both floor items, and
    refuses every other (`PL-1392` Task 5 step 6; `RL-1301` audit advisory A2): the generic
    route cannot become a way around this module's submission.
    """
    if artifact_ref.type != "deployment":
        return False
    row = (
        await session.execute(
            select(DeploymentRequestRow).where(
                DeploymentRequestRow.workspace_id == workspace_id,
                DeploymentRequestRow.slug == artifact_ref.slug,
                DeploymentRequestRow.version == artifact_ref.version,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise PlatformError(
            "NOT_FOUND",
            "Deployment request not found",
            404,
            f"No Deployment Request {artifact_ref}. One is created only by "
            "`POST /api/v1/environments/{env}/deployment-requests`.",
        )
    approvals.require_in_review(artifact_ref, row.status)
    _require_floor(row)
    return True


def _require_floor(row: DeploymentRequestRow) -> None:
    missing = _missing_floor(row.evidence)
    if missing:
        raise PlatformError(
            "EVIDENCE_INCOMPLETE",
            "The deployment request's evidence is incomplete",
            422,
            f"{_request_ref(row)} lacks {', '.join(missing)}: no deployment request is "
            "approvable without its pinned evidence (`RL-1301` A.4).",
        )


async def apply_approval_decision(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    request: ApprovalRequestRow,
) -> DeploymentRequestRow | None:
    """Carry a governance decision into the Deployment Request; `None` for any other type.

    The **only** writer of `approved` on `deployment_requests` (Acceptance 13). The row is
    loaded locked and must be in `review` (`06` FR-351; auditor-plans F4), and an `approved`
    outcome is refused for a row whose evidence lacks a floor item.
    """
    if request.artifact_type != "deployment":
        return None
    ref = ArtifactRef.parse(request.artifact_ref)
    row = (
        await session.execute(
            select(DeploymentRequestRow)
            .where(
                DeploymentRequestRow.workspace_id == workspace_id,
                DeploymentRequestRow.slug == ref.slug,
                DeploymentRequestRow.version == ref.version,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    target = {
        ApprovalStatus.APPROVED: DeploymentRequestStatus.APPROVED,
        # A request has no draft to return to and no resubmission route: a request for
        # changes ends it as `rejected`, and a new request is submitted.
        ApprovalStatus.CHANGES_REQUESTED: DeploymentRequestStatus.REJECTED,
        ApprovalStatus.REJECTED: DeploymentRequestStatus.REJECTED,
        ApprovalStatus.WITHDRAWN: DeploymentRequestStatus.WITHDRAWN,
    }.get(ApprovalStatus(request.status))
    if target is None:
        return row
    approvals.require_in_review(ref, row.status)
    if target is DeploymentRequestStatus.APPROVED:
        _require_floor(row)
    before = row.status
    row.status = target.value
    await session.flush()
    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action=f"deployment_request.{target.value}",
        entity_ref=str(ref),
        before={"status": before},
        after={"status": target.value},
    )
    return row


# -- the Deployment -----------------------------------------------------------------------


async def _prepare(
    switch: SwitchRegistry | None,
    *,
    workspace_id: UUID,
    environment: str,
    deployment_id: UUID,
    ref: ArtifactRef,
    bundle_hash: str,
    payload_sha256: str,
) -> tuple[PrepareOutcome, SwitchMessage | None]:
    """PREPARE (`PL-1766` D5.9): the processes that hydrated the bundle, and the COMMIT message
    to send after the transaction commits. A short round raises `DEPLOY_SWITCH_INCOMPLETE`,
    naming who did not acknowledge; nothing has been swapped and the caller writes no row."""
    if switch is None:
        return PrepareOutcome(frozenset(), 0, frozenset()), None
    message = SwitchMessage(
        switch_id=str(new_uuid7()),
        phase="prepare",
        workspace_id=workspace_id,
        environment=environment,
        deployment_id=deployment_id,
        rating_version_ref=str(ref),
        bundle_hash=bundle_hash,
        payload_sha256=payload_sha256,
    )
    try:
        outcome = await prepare_round(
            switch.for_environment(environment), message, timeout=PREPARE_TIMEOUT_SECONDS
        )
    except SwitchIncompleteError as short:
        raise PlatformError(
            "DEPLOY_SWITCH_INCOMPLETE",
            "The deployment switch did not complete PREPARE",
            503,
            f"No Deployment was written. {short}",
        ) from short
    return outcome, SwitchMessage(**{**message.__dict__, "phase": "commit"})


async def deploy(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    environment: str,
    body: DeploymentCreate,
    revalidate: Revalidate,
    count_management: Callable[[], Awaitable[None]] | None = None,
    switch: SwitchRegistry | None = None,
) -> Deployed:
    """Bind an `approved`, compiled Rating Version to an Environment (FR-267, FR-272).

    With a `switch`, PREPARE runs here, after every refusal and before the row is written
    (`PL-1766` D5.9): a short PREPARE raises `DEPLOY_SWITCH_INCOMPLETE` naming the processes
    that did not acknowledge, and this transaction rolls back with no row and no event. COMMIT is
    not sent from here: it follows the commit (`deploy_and_switch`), so a process never serves a
    version no Deployment row records (DP-3 (b), DB first).

    A gated target needs an **approved** Deployment Request, executed exactly once by a
    conditional `UPDATE`; FR-429's predicate is re-evaluated from the request's **pinned**
    evidence. An ungated target has no request and the predicate reads the predecessor's
    Deployment directly, with no skip possible (`RL-1301` A.5).
    """
    ref = body.rating_version_ref
    _require_rating_version(ref, what="A deploy")
    env = await _authorised_environment(
        session,
        workspace_id=workspace_id,
        actor=actor,
        slug=environment,
        count_management=count_management,
    )
    version_row, bundle_hash, payload_sha256 = await _approved_compiled_version(
        session, workspace_id=workspace_id, ref=ref
    )
    await revalidate(session, ref=ref)
    flags = await _refuse_flagged(
        session, workspace_id=workspace_id, row=version_row, ref=ref, action="deployed"
    )

    entry = (await approvals.policy_for(session, workspace_id)).entry_for("deployment", env.slug)
    predecessor, deployed = await _predecessor_deployment(
        session, workspace_id=workspace_id, env=env, ref=ref
    )
    request_row: DeploymentRequestRow | None = None
    if entry is None:
        if body.deployment_request_ref is not None:
            raise PlatformError(
                "VALIDATION_FAILED",
                "No deployment request applies to this Environment",
                422,
                f"{env.slug!r} has no `deployment` policy entry, so it takes no Deployment "
                f"Request and {body.deployment_request_ref} was named for nothing.",
            )
        reason = promotion_order_refusal(
            None,
            target=env.slug,
            predecessor=predecessor,
            predecessor_deployed=deployed is not None,
            skip=None,
        )
    else:
        request_row = await _executable_request(
            session, workspace_id=workspace_id, env=env, ref=ref, named=body.deployment_request_ref
        )
        pinned = DeploymentRequestEvidence.model_validate(request_row.evidence).uat_deployment
        reason = promotion_order_refusal(
            entry,
            target=env.slug,
            predecessor=predecessor,
            predecessor_deployed=isinstance(pinned, UUID),
            skip=pinned if isinstance(pinned, PromotionSkip) else None,
        )
    if reason is not None:
        raise PlatformError(
            "PROMOTION_ORDER_VIOLATION", "The promotion order is not satisfied", 409, reason
        )
    if request_row is not None:
        executed = (
            await session.execute(
                update(DeploymentRequestRow)
                .where(
                    DeploymentRequestRow.id == request_row.id,
                    DeploymentRequestRow.status == DeploymentRequestStatus.APPROVED.value,
                )
                .values(status=DeploymentRequestStatus.EXECUTED.value)
                .returning(DeploymentRequestRow.id)
            )
        ).scalar_one_or_none()
        if executed is None:
            raise _not_approved(body.deployment_request_ref, "has been executed")
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=actor,
            source=JobSource.API,
            action="deployment_request.executed",
            entity_ref=str(_request_ref(request_row)),
            before={"status": DeploymentRequestStatus.APPROVED.value},
            after={"status": DeploymentRequestStatus.EXECUTED.value},
        )

    previous = (
        await session.execute(
            select(DeploymentRow)
            .where(
                DeploymentRow.workspace_id == workspace_id,
                DeploymentRow.environment_id == env.id,
            )
            .order_by(DeploymentRow.deployed_at.desc(), DeploymentRow.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    request_ref = None if request_row is None else _request_ref(request_row)
    deployment_id = new_uuid7()
    prepare, commit_message = await _prepare(
        switch,
        workspace_id=workspace_id,
        environment=env.slug,
        deployment_id=deployment_id,
        ref=ref,
        bundle_hash=bundle_hash,
        payload_sha256=payload_sha256,
    )
    row = DeploymentRow(
        id=deployment_id,
        workspace_id=workspace_id,
        environment_id=env.id,
        rating_version_ref=str(ref),
        bundle_hash=bundle_hash,
        deployed_by=actor.id,
        reason=body.reason,
        deployment_request_id=None if request_row is None else request_row.id,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    model = _to_deployment(row, env.slug, request_ref)
    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="deployment.created",
        entity_ref=f"environment:{env.slug}",
        before=None
        if previous is None
        else _to_deployment(
            previous,
            env.slug,
            await _request_ref_of(session, previous.deployment_request_id),
        ).model_dump(mode="json"),
        after={
            **model.model_dump(mode="json"),
            "prepared": sorted(prepare.prepared),
            "flags": [flag.as_json() for flag in flags],
        },
        justification=body.reason,
    )
    return Deployed(
        model, prepare.prepared, prepare.receivers, prepare.pruned_stale, commit_message
    )


async def deploy_and_switch(
    database: Database,
    *,
    workspace_id: UUID,
    actor: Principal,
    environment: str,
    body: DeploymentCreate,
    revalidate: Revalidate,
    count_management: Callable[[], Awaitable[None]] | None = None,
    switch: SwitchRegistry | None = None,
) -> DeploymentCreated:
    """Deploy, then switch: the whole of FR-268's DB-first order (DP-3 (b)).

    PREPARE and the Deployment row are `deploy`'s, in one transaction that commits when this
    block exits. COMMIT is sent after that commit, and `deployment.switched` records, in its
    own transaction, who swapped and who did not. No revert: a process that did not acknowledge
    COMMIT is alive and serves the previous version until the next reconcile pass reloads the
    latest committed Deployment, within `Settings.deployment_reconcile_seconds` (SL-1992,
    FD-1823); the event and the response name it `possibly_stale`.
    """
    async with database.unit_of_work() as session:
        deployed = await deploy(
            session,
            workspace_id=workspace_id,
            actor=actor,
            environment=environment,
            body=body,
            revalidate=revalidate,
            count_management=count_management,
            switch=switch,
        )
    report = await complete_switch(
        database, deployed, workspace_id=workspace_id, actor=actor, switch=switch
    )
    return DeploymentCreated(**deployed.deployment.model_dump(), switch=report)


async def rollback(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    environment: str,
    body: RollbackCreate,
    revalidate: Revalidate,
    count_management: Callable[[], Awaitable[None]] | None = None,
    switch: SwitchRegistry | None = None,
) -> Deployed:
    """Roll an Environment back to a Rating Version it was deployed with before (FR-269).

    The same operation as a deploy, aimed at an earlier version and with no new approval: the
    target was approved when it was first deployed here, and the new Deployment row records the
    bundle hash that earlier Deployment recorded. `deployment:promote` is checked like a
    deploy's. The Audit Event is `deployment.rolled_back` (FR-272, NFR-498), `before` the
    Deployment that was live and `after` the new one with its PREPARE set, in this transaction;
    the switch follows the commit as for a deploy (`complete_switch`).
    """
    ref = body.rating_version_ref
    _require_rating_version(ref, what="A rollback")
    env = await _authorised_environment(
        session,
        workspace_id=workspace_id,
        actor=actor,
        slug=environment,
        count_management=count_management,
    )
    target = (
        await session.execute(
            select(DeploymentRow)
            .where(
                DeploymentRow.workspace_id == workspace_id,
                DeploymentRow.environment_id == env.id,
                DeploymentRow.rating_version_ref == str(ref),
            )
            .order_by(DeploymentRow.deployed_at.desc(), DeploymentRow.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if target is None:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Nothing to roll back to",
            409,
            f"{ref} was never deployed to {env.slug!r}. A rollback names a Rating Version this "
            "Environment has been deployed with.",
        )
    previous = (
        await session.execute(
            select(DeploymentRow)
            .where(
                DeploymentRow.workspace_id == workspace_id,
                DeploymentRow.environment_id == env.id,
            )
            .order_by(DeploymentRow.deployed_at.desc(), DeploymentRow.id.desc())
            .limit(1)
        )
    ).scalar_one()
    await revalidate(session, ref=ref)
    # The target version is approved, so its row's digest is held by the content guard (ADR-2157).
    version_row, _, payload_sha256 = await _approved_compiled_version(
        session, workspace_id=workspace_id, ref=ref
    )
    # `03` FR-269: a rollback is the recovery path and is not refused on a flagged component;
    # its event records the flags the target's components carry now. The flags serve the event
    # only, so a read that refuses (a component that no longer resolves) is recorded, not raised.
    recorded_flags = await _rollback_flags(session, workspace_id=workspace_id, row=version_row)
    deployment_id = new_uuid7()
    prepare, commit_message = await _prepare(
        switch,
        workspace_id=workspace_id,
        environment=env.slug,
        deployment_id=deployment_id,
        ref=ref,
        bundle_hash=target.bundle_hash,
        payload_sha256=payload_sha256,
    )
    row = DeploymentRow(
        id=deployment_id,
        workspace_id=workspace_id,
        environment_id=env.id,
        rating_version_ref=str(ref),
        bundle_hash=target.bundle_hash,
        deployed_by=actor.id,
        reason=body.reason,
        deployment_request_id=None,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    model = _to_deployment(row, env.slug, None)
    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="deployment.rolled_back",
        entity_ref=f"environment:{env.slug}",
        before=_to_deployment(
            previous,
            env.slug,
            await _request_ref_of(session, previous.deployment_request_id),
        ).model_dump(mode="json"),
        after={
            **model.model_dump(mode="json"),
            "prepared": sorted(prepare.prepared),
            **recorded_flags,
        },
        justification=body.reason,
    )
    return Deployed(
        model, prepare.prepared, prepare.receivers, prepare.pruned_stale, commit_message
    )


async def _rollback_flags(
    session: AsyncSession, *, workspace_id: UUID, row: RatingVersionRow
) -> dict[str, Any]:
    """The rollback event's flag fields (`03` FR-269): `flags`, or `flags: null` and
    `flags_unreadable` (the refusal's code, or the error's class) when the read refuses. A
    stored payload that does not validate (`STORED_ARTIFACT_PAYLOAD_INVALID`, FR-240) is such a
    refusal; any other `CodedError` is raised unchanged.

    Only a refusal raised in Python is caught, never a database error, so the transaction the
    rollback commits in is not one a failed statement aborted.
    """
    try:
        flags = await rating_versions_service.pinned_component_flags(
            session, workspace_id=workspace_id, row=row, lock=False
        )
    except PlatformError as refused:
        return {"flags": None, "flags_unreadable": refused.code}
    except ValidationError as invalid:
        return {"flags": None, "flags_unreadable": type(invalid).__name__}
    except CodedError as stored:
        # `CodedError` carries no code attribute: its code is read as the app's handler reads it
        # (`errors._handle_coded_error`), through `safe_error_detail`, so no text is kept (NFR-499).
        code, separator, _ = safe_error_detail(stored).partition(": ")
        if not (separator and code == STORED_PAYLOAD_INVALID):
            raise
        return {"flags": None, "flags_unreadable": STORED_PAYLOAD_INVALID}
    return {"flags": [flag.as_json() for flag in flags]}


async def rollback_and_switch(
    database: Database,
    *,
    workspace_id: UUID,
    actor: Principal,
    environment: str,
    body: RollbackCreate,
    revalidate: Revalidate,
    count_management: Callable[[], Awaitable[None]] | None = None,
    switch: SwitchRegistry | None = None,
) -> DeploymentCreated:
    """Roll back, then switch: `deploy_and_switch`'s order for a rollback (FR-268, FR-269)."""
    async with database.unit_of_work() as session:
        deployed = await rollback(
            session,
            workspace_id=workspace_id,
            actor=actor,
            environment=environment,
            body=body,
            revalidate=revalidate,
            count_management=count_management,
            switch=switch,
        )
    report = await complete_switch(
        database, deployed, workspace_id=workspace_id, actor=actor, switch=switch
    )
    return DeploymentCreated(**deployed.deployment.model_dump(), switch=report)


async def complete_switch(
    database: Database,
    deployed: Deployed,
    *,
    workspace_id: UUID,
    actor: Principal,
    switch: SwitchRegistry | None,
) -> SwitchReport:
    """COMMIT the prepared processes and write `deployment.switched` (shared with rollback)."""
    deployment = deployed.deployment
    committed: frozenset[str] = frozenset()
    unacknowledged = deployed.prepared
    if switch is not None and deployed.commit_message is not None:
        try:
            outcome = await commit_round(
                switch.for_environment(deployment.environment),
                deployed.commit_message,
                deployed.prepared,
                timeout=COMMIT_TIMEOUT_SECONDS,
            )
            committed, unacknowledged = outcome.committed, outcome.unacknowledged
        except Exception:
            # The row is committed, so the record must not be skipped: every prepared process
            # is reported unacknowledged and the failure is logged.
            _log.exception("COMMIT round failed for deployment %s", deployment.id)
    report = SwitchReport(
        deployment_ref=deployment.id,
        receivers=deployed.receivers,
        processes={
            **dict.fromkeys(sorted(deployed.pruned_stale), "pruned_stale"),
            **dict.fromkeys(sorted(unacknowledged), "possibly_stale"),
            **dict.fromkeys(sorted(committed), "committed"),
        },
    )
    if switch is not None:
        async with database.unit_of_work() as session:
            await audit.record(
                session,
                workspace_id=workspace_id,
                actor=actor,
                source=JobSource.API,
                action=_SWITCHED,
                entity_ref=f"environment:{deployment.environment}",
                before=None,
                after=report.model_dump(mode="json"),
            )
    return report


def _not_approved(named: ArtifactRef | None, why: str) -> PlatformError:
    return PlatformError(
        "DEPLOY_REQUIRES_APPROVAL",
        "This deploy needs an approved Deployment Request",
        409,
        f"The target is gated by an approval policy entry, and the request {named} is not "
        f"approved, or {why} (FR-267, `RL-1301` A.5).",
    )


async def _request_ref_of(session: AsyncSession, request_id: UUID | None) -> ArtifactRef | None:
    if request_id is None:
        return None
    row = await session.get(DeploymentRequestRow, request_id)
    return None if row is None else _request_ref(row)


async def _executable_request(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    env: EnvironmentRow,
    ref: ArtifactRef,
    named: ArtifactRef | None,
) -> DeploymentRequestRow:
    """The `approved` Deployment Request for this version and this Environment (A.5)."""
    if named is None:
        raise _not_approved(None, "none was named")
    if named.type != "deployment":
        raise PlatformError(
            "VALIDATION_FAILED",
            "Not a Deployment Request reference",
            422,
            f"`deployment_request_ref` names a {named.type!r} ({named}).",
        )
    row = (
        await session.execute(
            select(DeploymentRequestRow).where(
                DeploymentRequestRow.workspace_id == workspace_id,
                DeploymentRequestRow.slug == named.slug,
                DeploymentRequestRow.version == named.version,
            )
        )
    ).scalar_one_or_none()
    if (
        row is None
        or row.environment_id != env.id
        or row.rating_version_ref != str(ref)
        or row.status != DeploymentRequestStatus.APPROVED.value
    ):
        raise _not_approved(named, "names another Environment or Rating Version")
    return row


async def list_deployments(
    database: Database,
    *,
    workspace_id: UUID,
    environment: str,
    cursor: str | None,
    limit: int,
) -> Page[Deployment]:
    """The Environment's Deployment history, newest first (FR-267; `06` FR-382)."""
    after = decode_cursor(cursor)
    async with database.session() as session:
        env = await environments._load(session, environment)
        conditions = [
            DeploymentRow.workspace_id == workspace_id,
            DeploymentRow.environment_id == env.id,
        ]
        total = len(
            (
                await session.scalars(select(DeploymentRow.id).where(*conditions).limit(COUNT_CAP))
            ).all()
        )
        query = select(DeploymentRow).where(*conditions).order_by(DeploymentRow.id.desc())
        if after is not None:
            query = query.where(DeploymentRow.id < after)
        rows = list((await session.scalars(query.limit(limit + 1))).all())
        page = rows[:limit]
        refs = {r.id: await _request_ref_of(session, r.deployment_request_id) for r in page}
    return Page[Deployment](
        items=[_to_deployment(r, env.slug, refs[r.id]) for r in page],
        next_cursor=encode_cursor(page[-1].id) if len(rows) > limit else None,
        total_estimate=total,
    )
