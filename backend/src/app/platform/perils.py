"""Composing, reconciling and submitting a Peril Structure (`02` §3.9, §5.1).

`pricing-core` owns the arithmetic; this owns the rules that make a structure mean
something. There are three, and each is answered **before** a Job exists:

* **every referenced model resolves, and every one of them is scoreable.** A structure
  citing a `draft` model is a composition that cannot be priced, and discovering that from
  a failed job twenty seconds later is a worse answer to the same question —
  `request_comparison` set that precedent and the reason;
* **the composition freezes once it has been reconciled.** The number measured *this* set
  of models; a later edit leaves it attached to a composition that never produced it. The
  service refuses, and a trigger refuses the raw `UPDATE` the service cannot see;
* **`review` is reachable only from `reconciled`.** FR-190 makes the reconciliation
  the evidence FR-191's approval reads, so the lifecycle has no edge that skips it.

Permissions are the Model's — `model:read`, `model:fit`, `model:submit`. `02` declares no
permission of its own for this artifact, and inventing one here would be governance the
specification has not agreed to; a structure is a composition of models, and the role that
may fit them is the role that may compose them. Recorded in `02` §5.1 with this slice.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApprovalRequestRow, ModelRow, PerilStructureRow
from app.errors import PlatformError
from app.platform import approvals, audit, blobs, modelling, rbac
from app.platform.safe_exception import coded_job_error
from model_schema import (
    SCOREABLE_MODEL_STATUSES,
    VALID_PERIL_STRUCTURE_TRANSITIONS,
    ApprovalStatus,
    ArtifactRef,
    JobSource,
    ModelStatus,
    PerilComponent,
    PerilStructure,
    PerilStructureStatus,
    Permission,
    Principal,
    Reconciliation,
    new_uuid7,
)
from pricing_core.modelling.loss_treatment import (
    RouteRole,
    check_loss_treatment_route,
    refuse_severity_offset,
    route_model_of,
)
from pricing_core.rating.stored_payload import validated
from pricing_core.safe_error import CodedError

__all__ = [
    "APPROVED_COMPONENT_STATUSES",
    "apply_approval_decision",
    "create_structure",
    "list_peril_structures",
    "load_structure",
    "load_structure_by_ref",
    "reconcile_payload",
    "record_reconciliation",
    "request_reconciliation",
    "resolve_artifact_ref",
    "submit_for_review",
    "to_structure",
]


#: The component-model statuses that satisfy `06` FR-363's "per-peril model approvals" (RL-1457
#: item 1): `ModelStatus`'s own approved set. Not compile's cross-type `_APPROVED_OR_BETTER`,
#: whose `live` and `retired` are not model statuses; `superseded` is refused.
APPROVED_COMPONENT_STATUSES: frozenset[ModelStatus] = frozenset({ModelStatus.APPROVED})


def to_structure(row: PerilStructureRow) -> PerilStructure:
    """The stored composition, re-validated on the way out.

    Re-validated rather than trusted: the row is JSONB, and every invariant the contract
    enforces — a `frequency_severity` peril with both its models, a peril not both modelled
    and excluded — is one a direct `UPDATE` could have broken.
    """
    return validated(
        PerilStructure,
        {
            "id": str(row.id),
            "slug": row.slug,
            "version": row.version,
            "perils": row.perils,
            "excluded_perils": row.excluded_perils,
            "reconciliation": row.reconciliation,
            "status": row.status,
            "created_at": row.created_at.isoformat(),
        },
        artifact=f"peril_structure:{row.slug}@{row.version}",
    )


async def create_structure(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    slug: str,
    perils: list[PerilComponent],
    excluded_perils: list[dict[str, Any]],
) -> PerilStructureRow:
    """Create the next version of a Peril Structure, as a `draft` (FR-188).

    Versioning is by slug: a structure is edited by superseding it, never in place, which is
    what makes FR-191's pinned reference resolvable for as long as any Rating Version
    holds it.
    """
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.MODEL_FIT,
    )
    resolved = await _resolve_models(session, workspace_id=workspace_id, perils=perils)
    _refuse_severity_offset(slug, perils, resolved)
    for peril in perils:
        if peril.large_loss.evidence_blob is not None:
            await blobs.require_evidence_readable(
                session, sha256=peril.large_loss.evidence_blob.sha256, workspace_id=workspace_id
            )

    latest = await session.scalar(
        select(PerilStructureRow.version)
        .where(
            PerilStructureRow.workspace_id == workspace_id,
            PerilStructureRow.slug == slug,
        )
        .order_by(PerilStructureRow.version.desc())
        .limit(1)
    )
    version = (latest or 0) + 1

    row = PerilStructureRow(
        id=new_uuid7(),
        workspace_id=workspace_id,
        slug=slug,
        version=version,
        status=PerilStructureStatus.DRAFT.value,
        perils=[p.model_dump(mode="json") for p in perils],
        excluded_perils=excluded_perils,
    )
    session.add(row)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="peril_structure.created",
        entity_ref=f"peril_structure:{slug}@{version}",
        after={
            "status": PerilStructureStatus.DRAFT.value,
            "perils": [p.peril for p in perils],
            "excluded_perils": [e["peril"] for e in excluded_perils],
        },
    )
    return row


async def request_reconciliation(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    structure_id: UUID,
    tolerance: Decimal,
    exposure_column: str,
) -> PerilStructureRow:
    """Validate a reconciliation request and return the structure (FR-190).

    Gated on `model:fit` rather than `model:read`: this queues a compute Job that scores
    every peril's models over the holdout.

    A `separate_model` peril's excess model is one of the structure's models (`_model_refs`),
    so it is resolved, held to the shared holdout and checked by the one loss-treatment guard
    here, before the Job exists (FR-189: the guard runs at reconcile and at compile, not at
    create). A caller with a mismatched layer is told now, by a 409 naming the peril and the
    field, rather than by a Job that fails after loading the dataset.
    """
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.MODEL_FIT,
    )
    row = await _get_or_404(session, workspace_id=workspace_id, structure_id=structure_id)

    if tolerance <= 0:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Tolerance must be positive",
            422,
            "FR-190 reconciles within a *declared* tolerance. A tolerance of zero "
            "passes only an exact match, which no fitted model produces.",
        )

    structure = to_structure(row)
    if row.reconciliation is not None and row.status not in {
        PerilStructureStatus.DRAFT.value,
        PerilStructureStatus.RECONCILED.value,
    }:
        raise PlatformError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "This structure cannot be reconciled again",
            409,
            f"{row.slug}@{row.version} is {row.status}. Reconciling an artifact that is "
            "under review or approved would change the evidence the decision was made "
            "against; create the next version instead.",
        )

    resolved = await _resolve_models(
        session, workspace_id=workspace_id, perils=list(structure.perils)
    )
    _refuse_severity_offset(
        f"{structure.slug}@{structure.version}", list(structure.perils), resolved
    )
    _refuse_loss_treatment_mismatch(structure, resolved, exposure_column=exposure_column)
    _refuse_unshared_holdout(list(resolved.values()))
    return row


def reconcile_payload(
    row: PerilStructureRow,
    *,
    tolerance: Decimal,
    observed_column: str,
    exposure_column: str,
) -> dict[str, Any]:
    """The Job's parameters. Ids and names only — the worker resolves them itself.

    `tolerance` crosses as a string: a Job's parameters are JSON, and a `Decimal` that goes
    through a float loses the exactness FR-10 exists to keep.
    """
    return {
        "structure_id": str(row.id),
        "tolerance": str(tolerance),
        "observed_column": observed_column,
        "exposure_column": exposure_column,
    }


async def record_reconciliation(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    structure_id: UUID,
    reconciliation: Reconciliation,
    job_id: UUID | None = None,
) -> PerilStructureRow:
    """Persist the reconciliation and move `draft → reconciled` (FR-190).

    A `fail` verdict is recorded, not refused. FR-190 asks for the reconciliation to be
    *persisted*; a failing one is the finding, and discarding it would leave an actuary
    re-running the same job to see the same number. What a `fail` blocks is `review`, which
    is `submit_for_review`'s answer rather than this one's.
    """
    row = await _get_or_404(session, workspace_id=workspace_id, structure_id=structure_id)
    before = row.status

    row.reconciliation = reconciliation.model_dump(mode="json")
    row.job_id = job_id
    if row.status == PerilStructureStatus.DRAFT.value:
        row.status = PerilStructureStatus.RECONCILED.value
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.SYSTEM if job_id else JobSource.API,
        action="peril_structure.reconciled",
        entity_ref=f"peril_structure:{row.slug}@{row.version}",
        before={"status": before},
        after={
            "status": row.status,
            "ratio": str(reconciliation.ratio),
            "tolerance": str(reconciliation.tolerance),
            "reconciliation_status": reconciliation.status.value,
        },
    )
    return row


async def submit_for_review(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    structure_id: UUID,
    change_summary: str,
) -> tuple[PerilStructureRow, ApprovalRequestRow]:
    """`reconciled → review` and the approval request it exists to create (FR-191).

    The approval machine is entirely generic (`06` FR-351): it takes an `ArtifactRef`, and
    `peril_structure` has been a valid artifact type since Phase 0. What was missing was the
    **policy entry** — without one, `approvals.submit` refuses with "no approval policy for
    this artifact type", which is a correct refusal of a structure nobody could ever approve.
    `DEFAULT_POLICY` gained the entry with this slice, naming `reconciliation` as its
    evidence.

    A structure whose reconciliation **failed** is refused. FR-190 makes reconciling
    within the declared tolerance part of the coherence check, and the tolerance is the
    submitter's own number — a structure that misses it has failed a test it set itself.
    """
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.MODEL_SUBMIT,
    )
    row = await _get_or_404(session, workspace_id=workspace_id, structure_id=structure_id)
    current = PerilStructureStatus(row.status)
    if PerilStructureStatus.REVIEW not in VALID_PERIL_STRUCTURE_TRANSITIONS[current]:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Invalid peril structure lifecycle transition",
            409,
            f"{row.slug}@{row.version} is {row.status}; FR-191 reaches `review` from "
            "`reconciled` only. The reconciliation is the evidence the approval reads.",
        )

    structure = to_structure(row)
    assert structure.reconciliation is not None  # the transition guarantees it
    if structure.reconciliation.status.value != "pass":
        raise PlatformError(
            "EVIDENCE_INCOMPLETE",
            "Required evidence is missing",
            422,
            f"{row.slug}@{row.version} reconciles at a ratio of "
            f"{structure.reconciliation.ratio} against a declared tolerance of "
            f"{structure.reconciliation.tolerance}. FR-190 makes reconciling within "
            "the declared tolerance part of the coherence check, and the tolerance is the "
            "submitter's own number.",
        )

    request = await approvals.submit(
        session,
        workspace_id=workspace_id,
        submitter=actor,
        artifact_ref=ArtifactRef(
            type="peril_structure", slug=row.slug, version=row.version
        ),
        change_summary=change_summary,
    )
    row.status = PerilStructureStatus.REVIEW.value
    row.approval_request_id = request.id
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="peril_structure.submitted",
        entity_ref=f"peril_structure:{row.slug}@{row.version}",
        before={"status": PerilStructureStatus.RECONCILED.value},
        after={
            "status": PerilStructureStatus.REVIEW.value,
            "approval_request_id": str(request.id),
        },
        justification=change_summary,
    )
    return row, request


async def load_structure(
    session: AsyncSession, *, workspace_id: UUID, structure_id: UUID
) -> PerilStructure:
    """FR-192 — the read `02` §5.1 declared a create and a reconcile without."""
    return to_structure(
        await _get_or_404(session, workspace_id=workspace_id, structure_id=structure_id)
    )


async def list_peril_structures(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    limit: int,
    count_cap: int,
    status: PerilStructureStatus | None = None,
    slug: str | None = None,
    after: UUID | None = None,
) -> tuple[Sequence[PerilStructureRow], int]:
    """One page of the workspace's peril structures, newest first (FR-167).

    `metrics.list_metrics` and `objectives.list_objectives` are the same fifteen lines over
    their own tables, and the three are deliberately **not** factored into a shared generic:
    the tables carry different status enums and the abstraction that unified them would be
    harder to read than all three.

    **This one returns no usage count, and its two siblings do.** `02` §5.1 asks the metric
    and objective rows for a blast radius and asks nothing of this row, and the reason is
    that there is no query to write: a Model Spec references an objective and a metric by
    `custom_objective:`/`custom_metric:` ref, and nothing in Phase 1b references a peril
    structure at all — FR-191's Rating Version, which will, is Phase 2. A count here
    would be a column of zeroes that reads as "nothing uses this" when the truth is "nothing
    can yet". Raised as an open question with this slice rather than answered by building
    one.

    `ix_peril_structures_slug_status` covers `(workspace_id, slug, status)`, so both filters
    are index-served and no migration accompanies this route. `slug` is an **equality** for
    `list_metrics`'s reason: a prefix match resolves `motor-gb` to `motor-gb-fleet` too,
    which is a wrong artifact rather than a wide result.

    Ids are UUIDv7 and therefore time-ordered, so one column is both the sort and the
    cursor; `limit + 1` rows are fetched and the caller drops the extra one. No RBAC check —
    every caller arrives through `requires(MODEL_READ)`. `limit` and `count_cap` are
    parameters because `DEFAULT_LIMIT` and `COUNT_CAP` live in `app.api.pagination` and no
    module under `app/platform/` imports from `app/api/`.
    """
    conditions = [PerilStructureRow.workspace_id == workspace_id]
    if status is not None:
        conditions.append(PerilStructureRow.status == status.value)
    if slug is not None:
        conditions.append(PerilStructureRow.slug == slug)

    query = (
        select(PerilStructureRow)
        .where(*conditions)
        .order_by(PerilStructureRow.id.desc())
        .limit(limit + 1)
    )
    if after is not None:
        query = query.where(PerilStructureRow.id < after)

    rows = (await session.execute(query)).scalars().all()
    total = (
        await session.execute(
            select(func.count()).select_from(
                select(PerilStructureRow.id).where(*conditions).limit(count_cap).subquery()
            )
        )
    ).scalar_one()
    return rows, int(total)


async def resolve_artifact_ref(
    session: AsyncSession, *, workspace_id: UUID, artifact_ref: ArtifactRef
) -> bool:
    """`peril_structure:<slug>@<version>` → does that version exist? (`06` FR-386.)

    `False`, having done nothing, for a reference that is not this module's — the contract
    `api/approvals.py`'s fan-out is built on, and the same guard `modelling`, `objectives`
    and `metrics` open `apply_approval_decision` with in the other direction.

    By slug and version rather than by id, unlike `load_structure`: a reference *is* a slug
    and a version (ID-3), and `uq_peril_structures_slug_version` makes the pair identify one
    row. **Status is consulted, since 2026-09-28** (`06` FR-351, the approval status
    bypass). This read "which statuses may be submitted is `submit_for_review`'s question",
    but the generic route never passes through `submit_for_review`, so a structure that was
    never reconciled could be put to a decision; only one in `review` now resolves.
    """
    if artifact_ref.type != "peril_structure":
        return False
    row = (
        await session.execute(
            select(PerilStructureRow.status).where(
                PerilStructureRow.workspace_id == workspace_id,
                PerilStructureRow.slug == artifact_ref.slug,
                PerilStructureRow.version == artifact_ref.version,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise PlatformError(
            "NOT_FOUND",
            "Peril structure not found",
            404,
            f"{artifact_ref} resolves to no peril structure in this workspace.",
        )
    approvals.require_in_review(artifact_ref, row)
    return True


async def load_structure_by_ref(
    session: AsyncSession, *, workspace_id: UUID, slug: str, version: int
) -> PerilStructureRow | None:
    """The row a `peril_structure:<slug>@<version>` reference names, or `None` (FR-237).

    The compile resolver's read: a reference is a slug and a version (ID-3), and
    `uq_peril_structures_slug_version` makes the pair identify one row.
    """
    return (
        await session.execute(
            select(PerilStructureRow).where(
                PerilStructureRow.workspace_id == workspace_id,
                PerilStructureRow.slug == slug,
                PerilStructureRow.version == version,
            )
        )
    ).scalar_one_or_none()


async def apply_approval_decision(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    request: ApprovalRequestRow,
) -> PerilStructureRow | None:
    """Carry a governance decision into the Peril Structure (FR-191, `06` FR-351, FR-355).

    Returns `None` for a request about anything else, so `_carry_to_the_artifact` drives every
    artifact type through one call. Same transaction as the decision, for the reason a Model's
    is: a structure left in `review` after its request reached `approved` is one no Rating
    Version may pin and no screen can explain. The only writer of `approved` on this table,
    inside `approval_decision()` (`approval_guard()` refuses it elsewhere).

    A non-approval returns the structure to **`reconciled`**, never `draft`: `review →
    reconciled` is the one backward edge of `VALID_PERIL_STRUCTURE_TRANSITIONS`, and what was
    questioned is the composition the reconciliation measured, so the reconciliation stays on
    the row. `approved` is refused (`422 EVIDENCE_INCOMPLETE`, the decision rolled back) while
    any component model is not `ModelStatus.APPROVED` (DP-1 (a), RL-1457), and supersedes every
    earlier approved version of the structure (DP-2 (a)).
    """
    if request.artifact_type != "peril_structure":
        return None

    ref = ArtifactRef.model_validate(request.artifact_ref)
    row = (
        await session.execute(
            select(PerilStructureRow)
            .where(
                PerilStructureRow.workspace_id == workspace_id,
                PerilStructureRow.slug == ref.slug,
                PerilStructureRow.version == ref.version,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        # Tolerated for the reason a Model's is: `POST /approval-requests` accepts any
        # well-formed ref, and a request naming a structure that was never created must still
        # be decidable rather than sitting open for ever (`06` FR-386).
        return None

    target = _target_status(ApprovalStatus(request.status))
    if target is None or PerilStructureStatus(row.status) is target:
        # A partial approval: the policy wants another approver and nothing has moved.
        return row

    before = PerilStructureStatus(row.status)
    if target not in VALID_PERIL_STRUCTURE_TRANSITIONS[before]:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Invalid peril structure lifecycle transition",
            409,
            f"{ref} is {before.value} and the decision would move it to {target.value}, "
            "which FR-191 does not allow.",
        )
    if target is PerilStructureStatus.APPROVED:
        await _require_approved_components(session, workspace_id=workspace_id, row=row)
        # `06` FR-359, `02` FR-205: a flag on a component model propagates to the structure,
        # which then cannot be approved; read locked, so a flag cannot arrive before the commit.
        flags = await modelling.component_flags(
            session, workspace_id=workspace_id, refs=_component_refs(row), lock=True
        )
        if flags:
            raise modelling.flagged_refusal(str(ref), flags, action="approved")
    row.status = target.value
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        # A return from review is `peril_structure.returned`, not the forward state's name (C1).
        action="peril_structure.returned"
        if before is PerilStructureStatus.REVIEW and target is PerilStructureStatus.RECONCILED
        else f"peril_structure.{target.value}",
        entity_ref=str(ref),
        before={"status": before.value},
        after={"status": target.value, "approval_request_id": str(request.id)},
    )
    if target is PerilStructureStatus.APPROVED:
        await _supersede_earlier_versions(
            session, workspace_id=workspace_id, actor=actor, approved=row
        )
    return row


# -- internals -----------------------------------------------------------------------------


async def _get_or_404(
    session: AsyncSession, *, workspace_id: UUID, structure_id: UUID
) -> PerilStructureRow:
    row = await session.get(PerilStructureRow, structure_id)
    if row is None or row.workspace_id != workspace_id:
        raise PlatformError(
            "NOT_FOUND",
            "Peril structure not found",
            404,
            f"No peril structure {structure_id} in this workspace.",
        )
    return row


async def _resolve_models(
    session: AsyncSession, *, workspace_id: UUID, perils: list[PerilComponent]
) -> dict[str, ModelRow]:
    """Every referenced model, or a refusal naming the first that does not resolve.

    FR-188 pins references by version, so this looks each one up by
    `(model_family_slug, version)` — the pair `ArtifactRef` carries. A ref that resolves to
    nothing is a composition that cannot be priced, and it is cheaper to say so now.
    """
    resolved: dict[str, ModelRow] = {}
    for peril in perils:
        for ref in _model_refs(peril):
            key = str(ref)
            if key in resolved:
                continue
            row = (
                await session.execute(
                    select(ModelRow).where(
                        ModelRow.workspace_id == workspace_id,
                        ModelRow.model_family_slug == ref.slug,
                        ModelRow.version == ref.version,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PlatformError(
                    "NOT_FOUND",
                    "Referenced model not found",
                    404,
                    f"Peril {peril.peril} references {key}, which resolves to no model in "
                    "this workspace.",
                )
            if ModelStatus(row.status) not in SCOREABLE_MODEL_STATUSES or row.fit_result is None:
                raise PlatformError(
                    "MODEL_NOT_FITTED",
                    "A referenced model has not been fitted",
                    409,
                    f"Peril {peril.peril} references {key}, which is {row.status} and "
                    "carries no coefficients. A structure citing an unfitted model is a "
                    "composition that cannot be priced.",
                )
            resolved[key] = row
    return resolved


def _refuse_unshared_holdout(rows: list[ModelRow]) -> None:
    """Every peril's models must reconcile on one holdout (FR-190).

    The comparison's `_refuse_unshared_splits` makes the same demand for the same reason,
    and here it is stronger: FR-190 sums modelled burning cost across perils and
    compares the total to one observed figure. Perils scored on different holdouts are a
    sum over different books, and the ratio would be a number about no population.

    It is also what makes the reconciliation's `dataset_version_id` and `part` derivable
    rather than a caller input — a caller who could name them could name a third holdout.
    """
    seen: dict[tuple[str, str, str], list[str]] = {}
    for row in rows:
        spec = row.spec or {}
        ref = spec.get("split_ref")
        label = f"{row.model_family_slug}@{row.version}"
        if not ref:
            raise PlatformError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                "A referenced model cites no split",
                409,
                f"{label} declares no `split_ref`, so it has no named holdout to "
                "reconcile on (`01` FR-76).",
            )
        key = (
            str(spec.get("dataset_version_id")),
            str(ref["split_artifact_id"]),
            str(ref.get("holdout_part", "test")),
        )
        seen.setdefault(key, []).append(label)

    if len(seen) > 1:
        detail = "; ".join(
            f"{', '.join(labels)} on version {version} split {split} part {part!r}"
            for (version, split, part), labels in seen.items()
        )
        raise PlatformError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "The perils were not modelled on the same holdout",
            409,
            f"{detail}. FR-190 sums modelled burning cost across perils and compares "
            "the total to one observed figure; perils scored on different holdouts sum "
            "over different books.",
        )


def _refuse_loss_treatment_mismatch(
    structure: PerilStructure, resolved: dict[str, ModelRow], *, exposure_column: str | None
) -> None:
    """FR-127, FR-189 (ADR-2179): each peril's `large_loss` states its models' own treatment.

    The one guard is `pricing_core.modelling.loss_treatment.check_loss_treatment_route`, the same
    function bundle compile calls; this maps its refusal to the 409 of a reconciliation request.
    The message names the peril, the models and the field that differs, never a value.
    `exposure_column` has no default: `request_reconciliation` passes the request's column; `None`
    means no reconciliation column is known, and the guard then does not apply its weight rule.
    """
    for peril in structure.perils:
        try:
            check_loss_treatment_route(
                f"{structure.slug}@{structure.version} peril {peril.peril!r}",
                peril.large_loss,
                [
                    route_model_of(str(ref), {"spec": resolved[str(ref)].spec}, role=role)
                    for ref, role in _model_roles(peril)
                ],
                method=peril.method,
                exposure_column=exposure_column,
            )
        except CodedError as exc:
            # By class, through the allow-list: the code and the message `CodedError` carries
            # (a peril, model refs and a field name, never a value; NFR-499). Any other
            # exception, or a code the catalogue does not register, is not turned into a 409.
            coded = coded_job_error(exc)
            if coded is None:
                raise
            code, detail = coded
            raise PlatformError(
                code, "The large-loss treatment does not match the model's", 409, detail
            ) from exc


def _refuse_severity_offset(
    structure: str, perils: list[PerilComponent], resolved: dict[str, ModelRow]
) -> None:
    """`02` FR-188, dated 2026-12-15 (#2112): the severity model of a `frequency_severity` peril
    declares no offset. Held where a model is placed in the `severity_model` role (create) and
    again at reconcile, for a structure stored before the rule; compile holds it a third time.

    The one guard is `pricing_core.modelling.loss_treatment.refuse_severity_offset`, read over the
    same `route_model_of` list the loss-treatment guard reads, and before it. Its refusal is a 409
    naming the peril, the model and `offset`, never the column or the model the offset names
    (NFR-499).
    """
    for peril in perils:
        try:
            models = [
                route_model_of(str(ref), {"spec": resolved[str(ref)].spec}, role=role)
                for ref, role in _model_roles(peril)
            ]
            refuse_severity_offset(
                f"{structure} peril {peril.peril!r}", models, method=peril.method
            )
        except CodedError as exc:
            # As `_refuse_loss_treatment_mismatch`: a registered code becomes a 409 with the
            # message `CodedError` carries. The title is this rule's only for this rule's code; a
            # stored model `route_model_of` cannot read is not answered as an offset.
            coded = coded_job_error(exc)
            if coded is None:
                raise
            code, detail = coded
            title = (
                "The severity model declares an offset"
                if code == "SEVERITY_MODEL_OFFSET"
                else "A model of the peril cannot be read"
            )
            raise PlatformError(code, title, 409, detail) from exc


def _model_refs(peril: PerilComponent) -> list[ArtifactRef]:
    """The model references one peril carries, whichever method it uses.

    A `separate_model` peril's excess model is one of them (FR-189): it is resolved at create
    and at reconcile, held to the shared holdout, checked by the loss-treatment guard and
    required to be approved, like every other component.
    """
    return [ref for ref, _ in _model_roles(peril)]


def _model_roles(peril: PerilComponent) -> list[tuple[ArtifactRef, RouteRole]]:
    """`_model_refs` with each model's role in the peril, which the loss-treatment guard reads
    (FR-189, decided 2026-12-11 on #1507)."""
    roles: tuple[tuple[ArtifactRef | None, RouteRole], ...] = (
        (peril.frequency_model, "frequency"),
        (peril.severity_model, "severity"),
        (peril.burning_cost_model, "burning_cost"),
        (peril.large_loss.excess_model, "excess"),
    )
    return [(ref, role) for ref, role in roles if ref is not None]


def _target_status(request_status: ApprovalStatus) -> PerilStructureStatus | None:
    """What a request's status means for the structure behind it.

    The three non-approvals return it to **`reconciled`**, not to `draft` (`06` FR-355's
    pre-submission state, for a structure, is the one that holds its reconciliation).
    """
    return {
        ApprovalStatus.APPROVED: PerilStructureStatus.APPROVED,
        ApprovalStatus.CHANGES_REQUESTED: PerilStructureStatus.RECONCILED,
        ApprovalStatus.REJECTED: PerilStructureStatus.RECONCILED,
        ApprovalStatus.WITHDRAWN: PerilStructureStatus.RECONCILED,
    }.get(request_status)


def _component_refs(row: PerilStructureRow) -> list[ArtifactRef]:
    """Every component model ref of every peril the structure stores, in order, deduplicated.

    Read from the stored `perils` alone, not `to_structure(row)`, so it does not depend on the
    reconciliation payload validating.
    """
    refs: list[ArtifactRef] = []
    for raw in row.perils:
        peril = validated(
            PerilComponent, raw, artifact=f"peril_structure:{row.slug}@{row.version}"
        )
        refs.extend(_model_refs(peril))
    return list(dict.fromkeys(refs))


async def component_model_refs(
    session: AsyncSession, *, workspace_id: UUID, refs: Sequence[ArtifactRef]
) -> list[ArtifactRef]:
    """The component model refs of the Peril Structures `refs` name, in one read.

    A ref that resolves to no structure contributes nothing: a pin that does not resolve is
    refused at compile (FR-240).
    """
    if not refs:
        return []
    rows = (
        await session.execute(
            select(PerilStructureRow).where(
                PerilStructureRow.workspace_id == workspace_id,
                tuple_(PerilStructureRow.slug, PerilStructureRow.version).in_(
                    [(ref.slug, ref.version) for ref in refs]
                ),
            )
        )
    ).scalars()
    return [ref for row in rows for ref in _component_refs(row)]


async def _require_approved_components(
    session: AsyncSession, *, workspace_id: UUID, row: PerilStructureRow
) -> None:
    """`06` FR-363's "per-peril model approvals", enforced at approval (DP-1 (a), RL-1457).

    Every component model of every peril must be in `APPROVED_COMPONENT_STATUSES`; the first
    shortfall refuses `422 EVIDENCE_INCOMPLETE` naming each such ref, and the raise rolls the
    decision back with the carry. The `separate_model` treatment's `excess_model` is a
    component too. A ref that resolves to no model is refused for the same reason: nothing
    says it is approved. Read from the stored `perils` alone, not `to_structure(row)`, so the
    check does not depend on the reconciliation payload validating.
    """
    short: list[str] = []
    for ref in _component_refs(row):
        status = (
            await session.execute(
                select(ModelRow.status).where(
                    ModelRow.workspace_id == workspace_id,
                    ModelRow.model_family_slug == ref.slug,
                    ModelRow.version == ref.version,
                )
            )
        ).scalar_one_or_none()
        if status is None or ModelStatus(status) not in APPROVED_COMPONENT_STATUSES:
            short.append(f"{ref} ({status or 'not found'})")
    if short:
        raise PlatformError(
            "EVIDENCE_INCOMPLETE",
            "Required evidence is missing",
            422,
            f"peril_structure:{row.slug}@{row.version}: component model(s) not approved: "
            f"{', '.join(short)}. `06` FR-363 requires per-peril model approvals.",
        )


async def _supersede_earlier_versions(
    session: AsyncSession, *, workspace_id: UUID, actor: Principal, approved: PerilStructureRow
) -> None:
    """`approved → superseded` for every earlier approved version of the structure (DP-2 (a)).

    The shape of a Model's: two approved versions leave nothing to say which one a Rating
    Version means. Only `approved` rows move.
    """
    earlier = (
        await session.execute(
            select(PerilStructureRow)
            .where(
                PerilStructureRow.workspace_id == workspace_id,
                PerilStructureRow.slug == approved.slug,
                PerilStructureRow.version < approved.version,
                PerilStructureRow.status == PerilStructureStatus.APPROVED.value,
            )
            .with_for_update()
        )
    ).scalars().all()

    for row in earlier:
        row.status = PerilStructureStatus.SUPERSEDED.value
        await session.flush()
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=actor,
            source=JobSource.API,
            action="peril_structure.superseded",
            entity_ref=f"peril_structure:{row.slug}@{row.version}",
            before={"status": PerilStructureStatus.APPROVED.value},
            after={
                "status": PerilStructureStatus.SUPERSEDED.value,
                "superseded_by": f"peril_structure:{approved.slug}@{approved.version}",
            },
        )
