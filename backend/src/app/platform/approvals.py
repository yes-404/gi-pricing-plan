"""The approval state machine (`06` §3.2, FR-351/353/354/355/356/357).

> **R1 — Separation of duties.** The submitter of an approval request can never be its
> approver. This is enforced in the backend, not the UI, and cannot be configured away.

One machine for every artifact type (FR-351). What differs between a custom objective and
a rating version is the *policy* the machine reads — how many approvers, which roles — not
the transitions, and certainly not whether the submitter may approve their own work.

Three of the six requirements here are enforced structurally rather than by a check the
service could forget:

* **Pinning** (FR-356) — the request names `{type}:{slug}@{version}`, artifacts are
  immutable, so a changed artifact is a different reference and this request does not
  describe it.
* **Distinct approvers** (FR-353) — a unique constraint on `(request, approver)`.
* **One open request per artifact version** — a partial unique index. Two open reviews of
  the same thing could reach different answers with nothing to say which one deployment
  obeys.
"""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Final, NamedTuple, Protocol
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.errors import PlatformError
from app.platform import audit, environments, rbac
from model_schema import (
    DEFAULT_POLICY,
    VALID_APPROVAL_TRANSITIONS,
    ApprovalDecision,
    ApprovalPolicy,
    ApprovalPolicyEntry,
    ApprovalRequest,
    ApprovalStatus,
    ArtifactRef,
    DecisionKind,
    FieldError,
    JobSource,
    Permission,
    Principal,
    ScopeType,
)
from model_schema.approvals import ChecklistAnswer

__all__ = [
    "CREATION_ACTIONS",
    "ArtifactResolver",
    "EvidenceAuthorResolver",
    "approval_decision",
    "decide",
    "policy_for",
    "require_in_review",
    "set_policy",
    "submit",
    "to_approval_request",
    "withdraw",
]


@asynccontextmanager
async def approval_decision(session: AsyncSession) -> AsyncIterator[None]:
    """The decision flag: `SET LOCAL app.approval_decision = 'on'` around a write of `approved`.

    `approval_guard()` (migration `a9f3c6d21b87`) refuses an `approved` row that has no
    decided request for its ref; on `approval_requests` itself, and on the validation tables
    while they hold an allowance, it accepts this flag instead (RL-1301 A.4.3).

    **`SET LOCAL` lasts to the end of the transaction, not of this block**, so the block
    flushes and then resets the flag to `'off'` in a `finally`. The flush comes first so the
    block's own pending write meets the trigger while the flag is on; an ORM write left
    unflushed at exit is flushed later under `'off'` and refused, which fails closed. The
    reset runs even when the body raises. If the transaction is already dead the flag died
    with it, and the original error is the one to surface.

    Entered at exactly two sanctioned sites — `decide` and `api.approvals._carry_to_the_artifact`
    — and the named allowance sites; `test_approval_guard_static.py` holds that list.
    """
    await session.execute(text("SET LOCAL app.approval_decision = 'on'"))
    try:
        yield
        await session.flush()
    finally:
        try:
            await session.execute(text("SET LOCAL app.approval_decision = 'off'"))
        except Exception:
            if sys.exc_info()[0] is None:
                raise


#: The Audit Event each approvable type's creation path records — whose actor is, by
#: `06` FR-353 as amended 2026-09-28, the version's **author**. One definition for every
#: type: `created_by` and `authored_by`, where a row carries one, are copies of the same
#: fact rather than second sources, and a test holds each equal to this event's actor.
#: A type absent here has no author the check can find, and fails closed.
CREATION_ACTIONS: Final[Mapping[str, str]] = {
    "model": "model.reserved",
    "custom_objective": "custom_objective.created",
    "custom_metric": "custom_metric.created",
    "peril_structure": "peril_structure.created",
    "validation_rule": "validation_rule.created",
    "dataset_version": "dataset_version.created",
    "rating_version": "rating_version.created",
    # A Deployment Request's Author is its submitter (`06` FR-353 as amended 2026-10-03,
    # `RL-1401`): `platform.deployments` records this event with the request's own
    # reference in the transaction that writes and submits it.
    "deployment": "deployment_request.created",
}


def require_in_review(
    artifact_ref: ArtifactRef | str, status: str, reviewable: str = "review"
) -> None:
    """Refuse an approval subject that is not in its type's reviewable state (`06` FR-351).

    `review` for every approvable type but `dataset_version`, whose lifecycle has no
    review state and whose reviewable state is `validated` (FR-351's 2026-09-28 clause).

    `draft → review → approved`: a version reaches review only through its owning module's
    own submission, which is where that module's gates run (a model's diagnostics, a peril
    structure's reconciliation, a rating version's evidence). A decision on a version that
    never got there would skip every one of them. Called by each type's resolver on the
    generic route and by the decision hooks, so neither guard is the only one.
    """
    if status != reviewable:
        raise PlatformError(
            "APPROVAL_SUBJECT_NOT_IN_REVIEW",
            "Only a version in review can be put to a decision",
            409,
            f"{artifact_ref} is {status!r}, not {reviewable!r}. `06` FR-351: a version reaches "
            "its reviewable state through its owning module's own path, and only then can it "
            "be decided on.",
        )


class ArtifactResolver(Protocol):
    """How `submit` learns whether the version a request pins actually exists (FR-386).

    A callable the caller supplies rather than a lookup performed here, because resolution
    needs one query per artifact type and DEP-1 forbids `GOV` importing `DATA` through
    `MON`. The route supplies it: `api/approvals.py` sits above both governance and the
    owning modules, which is the seam `_carry_to_the_artifact` already uses for the *decide*
    direction. A resolver registry would be a second mechanism for the same join.

    It returns nothing and raises: `NOT_FOUND` where the reference names a version the
    owning module has no row for, and — failing closed — where no module in this build owns
    the artifact type at all.
    """

    async def __call__(
        self, session: AsyncSession, *, workspace_id: UUID, artifact_ref: ArtifactRef
    ) -> None: ...


async def policy_for(session: AsyncSession, workspace_id: UUID) -> ApprovalPolicy:
    """The workspace's policy, or the documented defaults (`06` §4.2, FR-354)."""
    row = await session.get(ApprovalPolicyRow, workspace_id)
    if row is None:
        return DEFAULT_POLICY
    return ApprovalPolicy.model_validate(row.policy)


async def set_policy(
    session: AsyncSession, *, workspace_id: UUID, actor: Principal, policy: ApprovalPolicy
) -> ApprovalPolicy:
    """Replace the workspace policy. Audited, and requires `admin:manage_roles`.

    Gated on the same permission as role management because it is the same kind of power:
    a policy that drops `approvers_required` to one is a permission change written in
    another table.
    """
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.ADMIN_MANAGE_ROLES,
    )
    below = policy.below_floor()
    if below:
        named = "; ".join(
            f"{artifact_type} omits {', '.join(kinds)}"
            for artifact_type, kinds in sorted(below.items())
        )
        raise PlatformError(
            "POLICY_BELOW_EVIDENCE_FLOOR",
            "The policy drops below the required evidence floor",
            422,
            f"`06` §3.3 is a floor and §4.2 may only add to it (FR-364): {named}. "
            "Submission enforces the union either way, so a policy saved below the floor "
            "would say less than the platform requires — which is the reader of the policy "
            "being misled rather than a gate being opened.",
        )
    # `RL-1301` A.6: a `deployment` entry names an Environment by its slug, and a name no
    # Environment has (`prd` for `prod`) would leave the real target ungated. "Existing"
    # means non-retired (auditor-plans N3). `07` sits left of `06` in DEP-1's order, so this
    # read is permitted.
    for entry in policy.policies:
        if entry.artifact_type == "deployment" and entry.environment is not None:
            await environments.require_existing(
                session,
                entry.environment,
                subject="An approval policy `deployment` entry",
            )
    before = await policy_for(session, workspace_id)

    row = await session.get(ApprovalPolicyRow, workspace_id)
    if row is None:
        session.add(
            ApprovalPolicyRow(workspace_id=workspace_id, policy=policy.model_dump(mode="json"))
        )
    else:
        row.policy = policy.model_dump(mode="json")
        row.updated_at = datetime.now(UTC)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="approval_policy.updated",
        entity_ref="approval_policy:workspace@1",
        before=before.model_dump(mode="json"),
        after=policy.model_dump(mode="json"),
    )
    return policy


async def submit(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    submitter: Principal,
    artifact_ref: ArtifactRef,
    change_summary: str,
    environment: str | None = None,
    resolve: ArtifactResolver | None = None,
    additional_approvers: int = 0,
    checklist: Sequence[ChecklistAnswer] = (),
    evidence_ids: Sequence[str] = (),
    expedited: bool = False,
    expedited_reason: str | None = None,
) -> ApprovalRequestRow:
    """Submit an artifact for approval: `draft → review` (FR-351).

    `expedited` and `expedited_reason` are FR-385's marker and its reason, in the shape #1668
    decided (E-b): the policy's `expedited` holds only a reduced approver count, and a policy
    without it accepts no expedited request. `refuse_expedited_marker` refuses, after the
    artifact is resolved and before the checklist, a marker the policy does not permit, a
    marker without a non-blank reason, and a reason without the marker. A module route whose
    own gates write or cost before this call (the rating version's evidence, the Deployment
    Request's row) calls it first as well, after its own resolution and state refusal, so a
    refused marker writes nothing there either. An expedited request needs
    `max(1, min(entry, expedited))` approvers; the evidence and the checklist are those of a
    normal submission. The request stores the marker and the reason, and the submission's audit
    event records both; the reason is shown only to a holder of `audit:read`.

    `checklist` is the submission's answers to the policy entry's checklist (FR-352), checked
    here because every path to a request passes through this function: an entry that lists
    items refuses a submission that does not answer each key with `checked`, naming the keys
    (`_checklist_refusal`). The module submit routes carry no checklist yet, so for an
    artifact type whose entry lists items they fail closed. Until a type's own route carries
    it, such an entry makes the type unsubmittable: `POST /api/v1/approval-requests` takes
    only a version already in review (FR-351), which only the type's own route reaches. A
    Dataset Version, which has no route of its own, is the exception: the general route
    submits it with its answers. An entry with no items checks only that no key is answered
    twice; any other answers pass it, as before.

    The artifact is resolved before the checklist is read (FR-352, as ruled 2026-12-14), so a
    version that does not exist, or is not in review, is refused for that and the refusal
    never lists the entry's keys. An incomplete checklist is refused with
    `CHECKLIST_INCOMPLETE`; a malformed answer list, such as a key answered twice, with
    `VALIDATION_FAILED`. The submission's audit event records the answers as sent and the
    entry's item keys as they stood (`checklist_answers`, `checklist_item_keys`), so a later
    policy edit can be read against what was attested.

    `evidence_ids` is what the submitting path already resolved, as `{kind}:{id}` (FR-356):
    the request stores them, so the decision is pinned to that evidence as well as to the
    artifact version.

    `additional_approvers` is what the owning module's own requirement adds to the policy
    entry's count (`02` FR-152: a non-convex Custom Objective needs one more). The request
    stores `entry.approvers_required + additional_approvers`, fixed at submission, and the
    submission's audit event records the same number. It defaults to 0, so no other artifact
    type changes, and it is an argument rather than a policy key: a rule a policy edit can
    remove is not a rule (`06` R1).

    `resolve` closes FR-386. Omitting it asserts that the caller already **holds** the
    row it names, which is true of the four module submit paths — `modelling`,
    `objectives`, `metrics` and `perils` each load the artifact, check its status, and build
    the reference out of that row's own slug and version, so a lookup here would re-read a
    row the caller is holding open.

    `POST /approval-requests` is the caller that does not: it takes the reference from the
    client, and it **must** pass a resolver. Without one a request can pin a version that
    was never created — the owning module cannot move an artifact that does not exist, so
    the request decides without effect and there is nothing for a reader to reconcile the
    decision against.
    """
    if not change_summary.strip():
        raise PlatformError(
            "VALIDATION_FAILED",
            "A change summary is required",
            422,
            "FR-352: submission requires a change summary. An approval with no "
            "statement of what changed asks the approver to derive it from a diff.",
        )

    policy = await policy_for(session, workspace_id)
    policy_environment = environment
    if artifact_ref.type == "deployment":
        # FR-345: a `deployment` request's Environment is its Deployment Request's target, for
        # the policy entry (so the approver count) as for the scope. A column naming another
        # Environment is refused rather than stored, and a null one is stored as the target's
        # slug. With no Deployment Request the order below is unchanged: the policy check,
        # then the resolver's refusal.
        target = await deployment_target(session, workspace_id, artifact_ref)
        if target is not None:
            if environment is not None and environment != target.slug:
                message = (
                    f"`environment` is {environment!r}, but {artifact_ref} targets "
                    f"{target.slug!r} (FR-345)."
                )
                raise PlatformError(
                    "VALIDATION_FAILED",
                    "The environment is not the Deployment Request's target",
                    422,
                    message,
                    errors=(
                        FieldError(field="environment", code="VALIDATION_FAILED", message=message),
                    ),
                )
            policy_environment = target.slug
    entry = policy.entry_for(artifact_ref.type, policy_environment)
    if entry is None:
        raise PlatformError(
            "VALIDATION_FAILED",
            "No approval policy for this artifact type",
            422,
            f"The workspace policy defines nothing for {artifact_ref.type!r}. Approving "
            "against no policy would be approving against no requirement.",
        )
    # FR-386, and **after** the policy check on purpose. A `dataset:motor-gb@3` in a
    # workspace whose policy says nothing about datasets earns two correct refusals, and
    # "no approval policy for this artifact type" is the one the submitter can act on;
    # answering "no such version" first would send them off to create a version that still
    # could not be approved. `datasets.load_version` makes the same argument about the same
    # kind of pair — the order of two correct refusals is load-bearing.
    if resolve is not None:
        await resolve(session, workspace_id=workspace_id, artifact_ref=artifact_ref)
    # FR-352 and FR-385, after the resolver (ruled 2026-12-14): a version that cannot be put
    # forward is refused for that, and only one that can is asked for its marker, then its
    # checklist.
    refuse_expedited_marker(policy, expedited, expedited_reason)
    _checklist_refusal(entry, checklist)

    base_count = entry.approvers_required
    if expedited and policy.expedited is not None:
        base_count = max(1, min(entry.approvers_required, policy.expedited.approvers_required))
    approvers_required = base_count + additional_approvers
    row = ApprovalRequestRow(
        workspace_id=workspace_id,
        artifact_ref=str(artifact_ref),
        artifact_type=artifact_ref.type,
        # A `deployment` request with a Deployment Request stores its target's slug, so a null
        # `environment` is filled in and the column always equals the target (FR-345).
        environment=policy_environment,
        submitted_by=submitter.id,
        change_summary=change_summary,
        status=ApprovalStatus.REVIEW.value,
        approvers_required=approvers_required,
        evidence_ids=list(evidence_ids),
        expedited=expedited,
        expedited_reason=expedited_reason if expedited else None,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        raise PlatformError(
            "VALIDATION_FAILED",
            "This artifact version is already under review",
            409,
            f"{artifact_ref} already has an open approval request. Two open reviews of one "
            "artifact can reach different answers.",
        ) from None

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=submitter,
        source=JobSource.API,
        action="approval_request.submitted",
        entity_ref=str(artifact_ref),
        after={
            "status": ApprovalStatus.REVIEW.value,
            "approvers_required": approvers_required,
            "evidence_ids": list(evidence_ids),
            # FR-352 (2026-12-14): what was attested, and against which items.
            "checklist_answers": [
                {"key": answer.key, "checked": answer.checked} for answer in checklist
            ],
            "checklist_item_keys": [item.key for item in entry.checklist],
            "expedited": expedited,
            **({"expedited_reason": expedited_reason} if expedited else {}),
        },
        justification=change_summary,
    )
    return row


def refuse_expedited_marker(
    policy: ApprovalPolicy, expedited: bool, expedited_reason: str | None
) -> None:
    """Refuse an expedited marker the submission may not carry (`06` FR-385, E-b), with 422
    `VALIDATION_FAILED` and a field error: the marker where the policy permits none, the marker
    with a missing or blank reason, or a reason without the marker. The message never repeats
    the reason, which is shown only to a holder of `audit:read`.

    `submit` calls it on every path. The rating version's and the Deployment Request's own
    submit paths call it earlier too, before their evidence gates and their row: a blob put
    by a gate writes its object before its row, and a rollback does not take the object back.
    """
    if not expedited:
        if expedited_reason is None:
            return
        field, title, message = (
            "expedited_reason",
            "A reason is given without the expedited marker",
            "`expedited_reason` is given, but `expedited` is not set. A reason is recorded only "
            "for an expedited request (FR-385).",
        )
    elif policy.expedited is None:
        field, title, message = (
            "expedited",
            "The approval policy permits no expedited request",
            "The workspace policy has no `expedited` entry, so no request may be submitted as "
            "expedited (FR-385).",
        )
    elif expedited_reason is None or not expedited_reason.strip():
        field, title, message = (
            "expedited_reason",
            "An expedited request needs a reason",
            "An expedited request must carry a non-blank `expedited_reason` (FR-385).",
        )
    else:
        return
    raise PlatformError(
        "VALIDATION_FAILED",
        title,
        422,
        message,
        errors=(FieldError(field=field, code="VALIDATION_FAILED", message=message),),
    )


def _checklist_refusal(entry: ApprovalPolicyEntry, answers: Sequence[ChecklistAnswer]) -> None:
    """Refuse a submission that answers one key more than once (`VALIDATION_FAILED`: the
    answer list is malformed), or that leaves an item of `entry`'s checklist missing or
    unchecked (`CHECKLIST_INCOMPLETE`, as ruled 2026-12-14).

    FR-352's checklist limb (decided 2026-12-07): a refusal names the key of each such item,
    never its label. A missing or unchecked key is named in the entry's order; a key answered
    more than once is named in sorted order, whether or not the entry lists it. An entry with
    no items asks nothing more. An answer for a key the entry does not list is not otherwise a
    refusal: the checklist states what must be checked, not what may be said. A key answered
    twice is refused whether or not the two answers agree (2026-12-14): which answer counts
    would otherwise be the reader's guess.
    """
    keys = [answer.key for answer in answers]
    repeated = sorted(key for key, n in Counter(keys).items() if n > 1)
    if repeated:
        message = (
            f"The checklist answers a key more than once: {', '.join(repeated)}. Answer each "
            "item once, by its key (FR-352)."
        )
        raise PlatformError(
            "VALIDATION_FAILED",
            "The checklist answers a key more than once",
            422,
            message,
            errors=(FieldError(field="checklist", code="VALIDATION_FAILED", message=message),),
        )
    checked = {answer.key for answer in answers if answer.checked}
    answered = set(keys)
    missing = [item.key for item in entry.checklist if item.key not in answered]
    unchecked = [
        item.key for item in entry.checklist if item.key in answered and item.key not in checked
    ]
    if not missing and not unchecked:
        return
    parts = []
    if missing:
        parts.append("missing: " + ", ".join(missing))
    if unchecked:
        parts.append("unchecked: " + ", ".join(unchecked))
    message = (
        f"The {entry.artifact_type} policy entry's checklist is not complete ("
        + "; ".join(parts)
        + "). Each item must be answered by its key with `checked: true` (FR-352)."
    )
    raise PlatformError(
        "CHECKLIST_INCOMPLETE",
        "The checklist is not complete",
        422,
        message,
        errors=(FieldError(field="checklist", code="CHECKLIST_INCOMPLETE", message=message),),
    )


class EvidenceAuthorResolver(Protocol):
    """Who authored the evidence an approver of this artifact version is shown (`06`
    FR-353, `03` FR-260): for a Rating Version, every author in its golden-quote delta.

    Supplied by the caller, as `ArtifactResolver` is, so governance imports nothing from
    the rating module (DEP-1). It raises rather than returning an empty set on a load or
    parse failure, so a decision is refused rather than made without the check.
    """

    async def __call__(
        self, session: AsyncSession, *, workspace_id: UUID, artifact_ref: ArtifactRef
    ) -> set[UUID]: ...


async def decide(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    request_id: UUID,
    approver: Principal,
    decision: DecisionKind,
    comment: str | None = None,
    evidence_authors: EvidenceAuthorResolver | None = None,
) -> ApprovalRequestRow:
    """Record a decision, enforcing separation of duties (FR-353, FR-355).

    `evidence_authors` is required for a `rating_version` request: a missing resolver is a
    programming error, raised as `TypeError` before any decision row (re-audit N1) — never
    an `assert`, which `python -O` strips.
    """
    row = await _load(session, workspace_id, request_id)
    if row.artifact_type == "rating_version" and evidence_authors is None:
        raise TypeError("decide on a rating_version requires evidence_authors")

    if row.status != ApprovalStatus.REVIEW.value:
        raise PlatformError(
            "APPROVAL_ALREADY_DECIDED",
            "This request is not open",
            409,
            f"The request is {row.status!r}; only a request in review can be decided.",
        )

    # R1, and not configurable. Checked before the permission, because "you may not approve
    # your own work" is a truer answer than "you lack a permission" for a submitter who
    # holds the approver role.
    if row.submitted_by == approver.id:
        raise PlatformError(
            "SUBMITTER_CANNOT_APPROVE",
            "The submitter cannot approve",
            403,
            "`06` R1: separation of duties is enforced in the backend and cannot be "
            "configured away.",
        )

    # FR-353 as amended 2026-09-28: nor the author. After R1, which is the more specific
    # answer for someone who is both, and before the permission for R1's own reason.
    author = await _author_of(session, workspace_id, row)
    if author is None:
        raise PlatformError(
            "APPROVAL_AUTHOR_UNRESOLVED",
            "The author of this version cannot be established",
            403,
            f"{row.artifact_ref} has no creation Audit Event, so whether the approver is "
            "its author cannot be checked. `06` FR-353: an approval that cannot be checked "
            "is refused, never allowed.",
        )
    if author == approver.id:
        raise PlatformError(
            "AUTHOR_CANNOT_APPROVE",
            "The author cannot approve",
            403,
            "`06` FR-353: the approver may be neither the submitter nor the author of the "
            "version under approval.",
        )

    # FR-353, added 2026-09-28 (PL-1189; the deputy's decision on audit finding F4): the
    # suite delta is the evidence the approver judges, so its author cannot judge it. Not
    # the general component-author case, which WK-677 owns.
    if row.artifact_type == "rating_version":
        assert evidence_authors is not None  # narrowed above; refused before this line
        authors = await evidence_authors(
            session, workspace_id=workspace_id,
            artifact_ref=ArtifactRef.model_validate(row.artifact_ref),
        )
        if approver.id in authors:
            raise PlatformError(
                "APPROVAL_BY_EVIDENCE_AUTHOR",
                "An author of a golden-quote change cannot approve",
                403,
                f"{row.artifact_ref}'s golden-quote delta lists a change you authored. "
                "`06` FR-353 and `03` FR-260: the author of the evidence cannot judge it.",
            )

    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=approver,
        permission=Permission.APPROVAL_DECIDE,
    )
    await _check_approver_role(session, workspace_id, approver, row)

    if decision is DecisionKind.REQUEST_CHANGES and not (comment or "").strip():
        raise PlatformError(
            "VALIDATION_FAILED",
            "Requesting changes requires a comment",
            422,
            "FR-355: the request and the resubmission are both audited, so the "
            "reviewer's concerns and their resolution are traceable. A bare rejection "
            "leaves the submitter guessing.",
        )

    decision_row = ApprovalDecisionRow(
        request_id=row.id,
        approver_id=approver.id,
        decision=decision.value,
        comment=comment,
    )
    session.add(decision_row)
    try:
        await session.flush()
    except IntegrityError:
        # FR-353: "where two approvals are required they must be distinct Principals".
        raise PlatformError(
            "DUPLICATE_APPROVER",
            "You have already decided on this request",
            409,
            "Two approvals must come from distinct Principals.",
        ) from None

    approvals = await _count_approvals(session, row.id)
    new_status = _resolve_status(decision, approvals, row.approvers_required)
    _require_transition(ApprovalStatus(row.status), new_status)
    async with approval_decision(session):
        row.status = new_status.value
        if new_status is not ApprovalStatus.REVIEW:
            row.decided_at = datetime.now(UTC)
        await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=approver,
        source=JobSource.API,
        action=f"approval_request.{decision.value}",
        entity_ref=row.artifact_ref,
        before={"status": ApprovalStatus.REVIEW.value, "approvers_recorded": approvals - 1},
        # The ids let a reconciliation match this event to its request and its decision row
        # exactly (FR-2163); events written before they were added are matched by
        # (entity_ref, actor, decision).
        after={
            "status": new_status.value,
            "approvers_recorded": approvals,
            "approval_request_id": str(row.id),
            "decision_id": str(decision_row.id),
        },
        justification=comment,
    )
    return row


async def withdraw(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    request_id: UUID,
    actor: Principal,
    reason: str,
    artifact_is_live: bool = False,
) -> ApprovalRequestRow:
    """Withdraw before deployment (FR-357).

    `artifact_is_live` is supplied by the caller because liveness belongs to the owning
    module (`03` for a Rating Version), not here. Governance owns the rule; the deployment
    state is somebody else's fact.
    """
    row = await _load(session, workspace_id, request_id)

    if artifact_is_live:
        raise PlatformError(
            "WITHDRAW_AFTER_DEPLOY_FORBIDDEN",
            "Cannot withdraw an approval after deployment",
            409,
            "The artifact is live. The correct action is a rollback or a new version — "
            "withdrawing the approval would leave live behaviour with no approval behind "
            "it (FR-357).",
        )
    if not reason.strip():
        raise PlatformError(
            "VALIDATION_FAILED", "Withdrawal requires a reason", 422, "FR-357."
        )

    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.APPROVAL_DECIDE,
    )
    _require_transition(ApprovalStatus(row.status), ApprovalStatus.WITHDRAWN)

    before = row.status
    row.status = ApprovalStatus.WITHDRAWN.value
    row.withdrawn_reason = reason
    if before == ApprovalStatus.REVIEW.value:
        # The moment of a decision is written once, on leaving review (the database holds it:
        # `approval_requests_decision_guard`); the withdrawal of an approved request leaves it,
        # and its own time is the audit event's.
        row.decided_at = datetime.now(UTC)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="approval_request.withdrawn",
        entity_ref=row.artifact_ref,
        before={"status": before},
        after={"status": ApprovalStatus.WITHDRAWN.value},
        justification=reason,
    )
    return row


# -- internals ----------------------------------------------------------------------------


async def _load(
    session: AsyncSession, workspace_id: UUID, request_id: UUID
) -> ApprovalRequestRow:
    row = await session.get(ApprovalRequestRow, request_id, with_for_update=True)
    if row is None or row.workspace_id != workspace_id:
        raise PlatformError(
            "NOT_FOUND", "Approval request not found", 404, f"No request {request_id}."
        )
    return row


async def _author_of(
    session: AsyncSession, workspace_id: UUID, row: ApprovalRequestRow
) -> UUID | None:
    """The actor of the version's creation Audit Event, or `None` when there is none.

    Read from the audit chain rather than from a row, because four of the seven approvable
    types carry no author column and the chain is the one record every type shares. The
    earliest matching event wins: a version is created once.
    """
    action = CREATION_ACTIONS.get(row.artifact_type)
    if action is None:
        return None
    actor = (
        await session.execute(
            select(AuditEventRow.actor)
            .where(
                AuditEventRow.workspace_id == workspace_id,
                AuditEventRow.entity_ref == row.artifact_ref,
                AuditEventRow.action == action,
            )
            .order_by(AuditEventRow.at)
            .limit(1)
        )
    ).scalar_one_or_none()
    return None if actor is None else UUID(actor["id"])


async def _count_approvals(session: AsyncSession, request_id: UUID) -> int:
    rows = (
        await session.execute(
            select(ApprovalDecisionRow).where(
                ApprovalDecisionRow.request_id == request_id,
                ApprovalDecisionRow.decision == DecisionKind.APPROVE.value,
            )
        )
    ).scalars().all()
    return len(rows)


def _resolve_status(
    decision: DecisionKind, approvals: int, required: int
) -> ApprovalStatus:
    if decision is DecisionKind.REJECT:
        return ApprovalStatus.REJECTED
    if decision is DecisionKind.REQUEST_CHANGES:
        return ApprovalStatus.CHANGES_REQUESTED
    return ApprovalStatus.APPROVED if approvals >= required else ApprovalStatus.REVIEW


def _require_transition(current: ApprovalStatus, target: ApprovalStatus) -> None:
    if current is target:
        return
    if target not in VALID_APPROVAL_TRANSITIONS[current]:
        raise PlatformError(
            "APPROVAL_ALREADY_DECIDED",
            "Invalid approval transition",
            409,
            f"A request in {current.value!r} cannot move to {target.value!r} (FR-351).",
        )


async def _check_approver_role(
    session: AsyncSession,
    workspace_id: UUID,
    approver: Principal,
    row: ApprovalRequestRow,
) -> None:
    """FR-354: the policy names which roles may approve this artifact type.

    For a `deployment` request the entry and the scope both come from its Deployment Request's
    target, resolved once (FR-345). A request whose reference names no Deployment Request keeps
    the entry its column names, and has no resource, so only a workspace-wide assignment
    decides it.
    """
    policy = await policy_for(session, workspace_id)
    target = (
        await deployment_target(session, workspace_id, ArtifactRef.parse(row.artifact_ref))
        if row.artifact_type == "deployment"
        else None
    )
    entry = policy.entry_for(row.artifact_type, target.slug if target else row.environment)
    if entry is None:
        return

    resource = await approval_resource(session, workspace_id, row, target=target)
    held = await _roles_of(session, workspace_id, approver, resource)
    if not held & set(entry.approver_roles):
        raise PlatformError(
            "PERMISSION_DENIED",
            "Your role may not approve this artifact type",
            403,
            f"{row.artifact_type!r} requires one of {list(entry.approver_roles)} "
            "(FR-354).",
        )


class DeploymentTarget(NamedTuple):
    """The Environment a Deployment Request targets."""

    environment_id: UUID
    slug: str


async def deployment_target(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef
) -> DeploymentTarget | None:
    """The Environment the Deployment Request `ref` names targets, read from that row in this
    workspace (FR-345), or None when the workspace has no such Deployment Request.

    A Deployment Request's target is fixed once written: the application role may update only
    its `approval_request_id` and `status`.
    """
    found = (
        await session.execute(
            select(EnvironmentRow.id, EnvironmentRow.slug)
            .join(DeploymentRequestRow, DeploymentRequestRow.environment_id == EnvironmentRow.id)
            .where(
                DeploymentRequestRow.workspace_id == workspace_id,
                DeploymentRequestRow.slug == ref.slug,
                DeploymentRequestRow.version == ref.version,
            )
        )
    ).one_or_none()
    return DeploymentTarget(found.id, found.slug) if found is not None else None


async def approval_resource(
    session: AsyncSession,
    workspace_id: UUID,
    row: ApprovalRequestRow,
    *,
    target: DeploymentTarget | None,
) -> rbac.ResourceRef | None:
    """The resource a request is about, for the scope of a role assignment (FR-345).

    A `deployment` request is about the Environment its Deployment Request targets: `target`,
    which the caller resolved with `deployment_target` and also used for the policy entry. The
    request's own `environment` column is not read here, so a column that disagrees with the
    target cannot move the scope. A `dataset_version` request is about the Dataset the version
    belongs to. Every other approvable type has no scope kind that identifies it, so it has no
    resource and only a workspace-wide assignment covers it (`rbac._covers`: a scoped
    assignment covers nothing when there is no resource). A resource that cannot be found has
    none either, so the check stays closed.
    """
    if row.artifact_type == "deployment":
        if target is None:
            return None
        return rbac.ResourceRef(scope_type=ScopeType.ENVIRONMENT, scope_id=target.environment_id)
    if row.artifact_type == "dataset_version":
        dataset_id = (
            await session.execute(
                select(DatasetRow.id).where(
                    DatasetRow.workspace_id == workspace_id,
                    DatasetRow.slug == ArtifactRef.parse(row.artifact_ref).slug,
                )
            )
        ).scalar_one_or_none()
        if dataset_id is None:
            return None
        return rbac.ResourceRef(scope_type=ScopeType.DATASET, scope_id=dataset_id)
    return None


async def _roles_of(
    session: AsyncSession,
    workspace_id: UUID,
    principal: Principal,
    resource: rbac.ResourceRef | None,
) -> set[str]:
    """The roles the principal holds for `resource`: an assignment counts where its scope
    covers it (`rbac._covers`), and not when it is revoked or expired."""
    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(RoleAssignmentRow, RoleRow)
            .join(
                RoleRow,
                (RoleRow.id == RoleAssignmentRow.role_id)
                # FR-345 (added 2026-12-07): the role is of the assignment's own workspace.
                & (RoleRow.workspace_id == RoleAssignmentRow.workspace_id),
            )
            .where(
                RoleAssignmentRow.workspace_id == workspace_id,
                RoleAssignmentRow.principal_id == principal.id,
                RoleAssignmentRow.revoked_at.is_(None),
            )
        )
    ).all()
    return {
        role.slug
        for assignment, role in rows
        if (assignment.expires_at is None or assignment.expires_at > now)
        and rbac._covers(assignment, resource)
    }


def to_approval_request(
    row: ApprovalRequestRow, decisions: list[ApprovalDecisionRow]
) -> ApprovalRequest:
    """The one place an approval request becomes its published shape (FD-1416)."""
    return ApprovalRequest(
        id=row.id,
        workspace_id=row.workspace_id,
        artifact_ref=ArtifactRef.parse(row.artifact_ref),
        artifact_type=row.artifact_type,
        environment=row.environment,
        submitted_by=row.submitted_by,
        submitted_at=row.submitted_at,
        change_summary=row.change_summary,
        status=ApprovalStatus(row.status),
        approvers_required=row.approvers_required,
        approvers_recorded=sum(1 for d in decisions if d.decision == DecisionKind.APPROVE.value),
        decisions=tuple(
            ApprovalDecision(
                approver_id=d.approver_id,
                decision=DecisionKind(d.decision),
                at=d.at,
                comment=d.comment,
            )
            for d in decisions
        ),
        withdrawn_reason=row.withdrawn_reason,
        evidence_ids=tuple(row.evidence_ids),
        expedited=row.expedited,
    )
