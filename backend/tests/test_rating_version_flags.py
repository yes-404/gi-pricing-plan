"""A Rating Version over a flagged component (`06` FR-359, `02` FR-205, `01` FR-53, `03` FR-267).

A flag on a model propagates to every Rating Version that pins it, directly, through a pinned
Peril Structure, or as the offset source of a pinned model (FR-116). Such a version cannot be
submitted, approved, deployed or put into a Deployment Request while the flag is raised; a
rollback is allowed and its Audit Event records the flags, or why they could not be read. A
Dataset Version archived from `validated` is not invalidated (FR-53 defines invalidation as a
failing re-run); one archived from `draft` or `failed` still is, since archiving is not a fix.

The flag is computed, never stored, so each test raises it by moving the model's Dataset Version
off `validated` (FR-53's legal steps, `validating` then `draft`) or by leaving a custom objective
in `draft`, and clears it by putting the referent back.
"""

# The Deployment fixtures are imported by name, as `test_routing_write.py` does; a test that
# takes one as an argument is not a redefinition.
# ruff: noqa: F811

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import pytest
from backend.tests.approved_rows import mark_approved
from backend.tests.conftest_db import grant_roles_as_owner
from backend.tests.test_deployments import (  # noqa: F401  (fixtures, by import)
    Seat,
    api_settings,
    approved_version,
    client,
    deploy,
    promoted_to_uat,
    request_into,
    seat,
)
from backend.tests.test_prediction import _fitted_residual_pair
from backend.tests.test_rating_versions import _empty_pins, _Gate, _gate, audit_record_created
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

from app.db.models import (
    ApprovalRequestRow,
    AuditEventRow,
    DatasetRow,
    DatasetVersionRow,
    DeploymentRequestRow,
    DeploymentRow,
    DiagnosticsRow,
    ModelRow,
    PerilStructureRow,
    RatingVersionRow,
)
from app.db.session import Database
from app.errors import PlatformError
from app.platform import approvals as approval_service
from app.platform import modelling
from app.platform import objectives as objective_service
from app.platform import rating_versions as rating_service
from model_schema import (
    ActorKind,
    ArtifactRef,
    DatasetKind,
    DatasetStatus,
    DecisionKind,
    HessianStrategy,
    ModelFlag,
    ModelStatus,
    ObjectiveTemplate,
    Pins,
    Principal,
    RatingVersionStatus,
    new_uuid7,
)
from pricing_core.rating.stored_payload import STORED_PAYLOAD_INVALID

#: The model `_Gate.version()` and `approved_version()` name in `model_ref` (FR-440's column).
_GATE_MODEL = ArtifactRef(type="model", slug="motor-ad-frequency", version=7)


# -- fixtures ----------------------------------------------------------------------------------


async def _approved_model(
    database: Database,
    workspace_id: UUID,
    ref: ArtifactRef = _GATE_MODEL,
    *,
    objective_ref: str | None = None,
    offset_model_ref: str | None = None,
) -> tuple[UUID, UUID]:
    """An `approved` model on its own `validated` Dataset Version; returns (model id, DV id).

    Written by hand, as the approval probe of this rule was: the flag reads the model's Dataset
    Version and its custom objective only, so nothing else of a fit is needed. The model is the
    `model_ref` of a version, which compile does not resolve.
    """
    async with database.unit_of_work() as session:
        dataset = DatasetRow(
            workspace_id=workspace_id, slug=f"flags-{ref.slug}", name="flags", owner_id=new_uuid7()
        )
        session.add(dataset)
        await session.flush()
        dv = DatasetVersionRow(
            workspace_id=workspace_id, dataset_id=dataset.id, version=1,
            status=DatasetStatus.VALIDATED.value, kind=DatasetKind.INGESTED.value,
            validation_report_id=new_uuid7(), slug=f"flags-{ref.slug}", created_by=new_uuid7(),
            currency="GBP",
        )
        session.add(dv)
        await session.flush()
        spec: dict[str, Any] = (
            {"objective": {"kind": "custom", "ref": objective_ref}} if objective_ref else {}
        )
        if offset_model_ref is not None:
            spec["offset"] = {"kind": "model", "offset_model_ref": offset_model_ref}
        model = ModelRow(
            workspace_id=workspace_id, model_family_slug=ref.slug, version=ref.version,
            status=ModelStatus.DRAFT.value, dataset_version_id=dv.id, spec=spec,
            spec_hash=f"v2:sha256:{new_uuid7().hex}",
        )
        session.add(model)
        await session.flush()
        diagnostics = DiagnosticsRow(workspace_id=workspace_id, model_id=model.id, payload={})
        session.add(diagnostics)
        await session.flush()
        model.fit_result = {}
        model.diagnostics_id = diagnostics.id
        model.status = ModelStatus.REVIEW.value
        await session.flush()
        await mark_approved(session, model)
        return model.id, dv.id


async def _move_dataset_version(
    database: Database, dv_id: UUID, *statuses: DatasetStatus
) -> None:
    """Move a Dataset Version through `statuses`, one committed step each."""
    for status in statuses:
        async with database.unit_of_work() as session:
            row = await session.get(DatasetVersionRow, dv_id)
            assert row is not None
            row.status = status.value


async def _invalidate(database: Database, dv_id: UUID) -> None:
    """FR-53: a re-run that fails takes the version back to `draft`."""
    await _move_dataset_version(database, dv_id, DatasetStatus.VALIDATING, DatasetStatus.DRAFT)


async def _draft_objective(database: Database, workspace_id: UUID) -> str:
    """A custom objective left in `draft`, and its reference."""
    actuary = Principal(kind=ActorKind.USER, id=new_uuid7(), display="objective@insurer.example")
    await grant_roles_as_owner(workspace_id, actuary.id, "pricing_actuary")
    async with database.unit_of_work() as session:
        row = await objective_service.create_objective(
            session, workspace_id=workspace_id, actor=actuary,
            slug=f"obj-{new_uuid7().hex[-8:]}", template=ObjectiveTemplate.POISSON, params={},
            applicability=None, hessian_strategy=HessianStrategy.CLIP_TO_MIN, hessian_min=1e-6,
            description=None,
        )
        return f"custom_objective:{row.slug}@{row.version}"


def _assert_flagged(refusal: PlatformError, *named: tuple[ArtifactRef | str, ModelFlag]) -> None:
    """The refusal names each flagged component's reference and the flag's name."""
    assert refusal.code == "ARTIFACT_FLAGGED"
    assert refusal.status_code == 409
    detail = refusal.detail or ""
    for ref, flag in named:
        assert f"{ref} is flagged {flag.value}" in detail, detail


async def _pinned_version(gate: _Gate, *, pins: dict[str, Any]) -> UUID:
    """A compiled draft on `minimal@1` with `pins`, registered with the gate's loader."""
    number = gate.next_version
    gate.next_version += 1
    async with gate.database.unit_of_work() as session:
        row = RatingVersionRow(
            workspace_id=gate.workspace_id, slug="pinned-rv", version=number, status="draft",
            dataset_version_id=new_uuid7(), model_ref=str(_GATE_MODEL),
            created_by=gate.analyst.id, algorithm_ref="rating_algorithm:minimal@1", pins=pins,
        )
        session.add(row)
        await session.flush()
        await audit_record_created(session, gate.workspace_id, gate.analyst, "pinned-rv", number)
        rating_id = row.id
    async with gate.database.unit_of_work() as session:
        gate.bundles[f"rating_version:pinned-rv@{number}"] = (
            await rating_service.compile_rating_version(
                session, workspace_id=gate.workspace_id, rating_version_id=rating_id,
                blob_store=None,  # type: ignore[arg-type]
            )
        )
    return rating_id


async def _residual_pins(database: Database, blob_store: Any, workspace_id: UUID):
    """The fitted pair (a base GLM, and a residual GLM offset against it), both approved, and a
    pin set naming the residual only: the base is reached as its offset source (FR-116)."""
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)
    async with database.unit_of_work() as session:
        base = await session.get(ModelRow, pair.base_id)
        residual = await session.get(ModelRow, pair.residual_id)
        assert base is not None
        assert residual is not None
        await mark_approved(session, base)
        await mark_approved(session, residual)
        base_ref = ArtifactRef(type="model", slug=base.model_family_slug, version=base.version)
        residual_ref = ArtifactRef(
            type="model", slug=residual.model_family_slug, version=residual.version
        )
        base_dv, residual_dv = base.dataset_version_id, residual.dataset_version_id
    pins = {**_empty_pins(), "models": [str(residual_ref)]}
    return pins, (base_ref, base_dv), (residual_ref, residual_dv)


async def _requests(database: Database, workspace_id: UUID) -> int:
    async with database.session() as session:
        return len(
            (
                await session.execute(
                    select(ApprovalRequestRow.id).where(
                        ApprovalRequestRow.workspace_id == workspace_id
                    )
                )
            ).all()
        )


async def _count(database: Database, workspace_id: UUID, table: Any) -> int:
    async with database.session() as session:
        return len(
            (
                await session.execute(select(table.id).where(table.workspace_id == workspace_id))
            ).all()
        )


async def _deployment_events(database: Database, workspace_id: UUID) -> int:
    async with database.session() as session:
        return len(
            (
                await session.execute(
                    select(AuditEventRow.id).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == "deployment.created",
                    )
                )
            ).all()
        )


async def _decide(
    gate: _Gate, request_id: UUID, who: Principal, decision: DecisionKind
) -> None:
    async with gate.database.unit_of_work() as session:
        request = await approval_service.decide(
            session, workspace_id=gate.workspace_id, request_id=request_id, approver=who,
            decision=decision, comment="ok",
            evidence_authors=rating_service.golden_quote_delta_authors,
        )
        await rating_service.apply_approval_decision(
            session, workspace_id=gate.workspace_id, actor=who, request=request
        )


@contextmanager
def _statements(database: Database) -> Iterator[list[str]]:
    seen: list[str] = []

    def capture(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        seen.append(statement)

    engine = database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", capture)


@contextmanager
def _all_statements() -> Iterator[list[str]]:
    """Every statement any engine in the process sends: the HTTP tests' application builds its
    own engine (`create_app`), which `_statements(database)` does not see."""
    seen: list[str] = []

    def capture(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", capture)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", capture)


def _locked_dataset_version_read(seen: list[str]) -> bool:
    return any("dataset_versions" in s and "FOR SHARE" in s for s in seen)


#: The two ways out of an invalid state without a re-validation, each ending `archived`: `01`
#: FR-53's failed re-run (`validating`, then `draft`), and a run that ends `failed`. Archiving is
#: not a fix, so the flag stays (the ruling of 2026-12-14 on the archive path).
_ARCHIVED_UNFIXED = pytest.mark.parametrize(
    "path",
    [
        (DatasetStatus.VALIDATING, DatasetStatus.DRAFT, DatasetStatus.ARCHIVED),
        (DatasetStatus.VALIDATING, DatasetStatus.FAILED, DatasetStatus.ARCHIVED),
    ],
    ids=["invalidated-then-archived", "failed-then-archived"],
)


# -- an archived Dataset Version (FR-53) -------------------------------------------------------


@pytest.mark.req("FR-53")
@pytest.mark.req("FR-205")
async def test_a_model_on_an_archived_dataset_version_is_not_flagged(
    database: Database, workspace_id
) -> None:
    model_id, dv_id = await _approved_model(database, workspace_id)
    await _move_dataset_version(database, dv_id, DatasetStatus.ARCHIVED)
    async with database.session() as session:
        row = await session.get(ModelRow, model_id)
        assert row is not None
        assert await modelling.flags_for(session, workspace_id=workspace_id, row=row) == ()


@pytest.mark.req("FR-53")
@pytest.mark.req("FR-205")
@pytest.mark.parametrize(
    "statuses",
    [
        (DatasetStatus.VALIDATING,),
        (DatasetStatus.VALIDATING, DatasetStatus.DRAFT),
        (DatasetStatus.VALIDATING, DatasetStatus.FAILED),
    ],
    ids=["validating", "draft", "failed"],
)
async def test_a_model_on_a_dataset_version_off_validated_is_flagged(
    database: Database, workspace_id, statuses
) -> None:
    model_id, dv_id = await _approved_model(database, workspace_id)
    await _move_dataset_version(database, dv_id, *statuses)
    async with database.session() as session:
        row = await session.get(ModelRow, model_id)
        assert row is not None
        flags = await modelling.flags_for(session, workspace_id=workspace_id, row=row)
    assert flags == (ModelFlag.DATASET_INVALIDATED,)


@pytest.mark.req("FR-53")
@pytest.mark.req("FR-205")
@pytest.mark.req("FR-360")
@_ARCHIVED_UNFIXED
async def test_archiving_a_dataset_version_that_was_not_validated_keeps_the_flag(
    database: Database, workspace_id, path
) -> None:
    """The model approval's own check (`flags_for`, FR-205): archived from `draft` or `failed`,
    the version still flags the model; archived from `validated` it does not (the control above)."""
    model_id, dv_id = await _approved_model(database, workspace_id)
    await _move_dataset_version(database, dv_id, *path)
    async with database.session() as session:
        row = await session.get(ModelRow, model_id)
        assert row is not None
        flags = await modelling.flags_for(session, workspace_id=workspace_id, row=row)
    assert flags == (ModelFlag.DATASET_INVALIDATED,)


@pytest.mark.req("FR-53")
@pytest.mark.req("FR-359")
@_ARCHIVED_UNFIXED
async def test_submit_refuses_a_version_over_a_dataset_version_archived_unfixed(
    database: Database, workspace_id, path
) -> None:
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    await _move_dataset_version(database, dv_id, *path)

    with pytest.raises(PlatformError) as refused:
        await gate.submit(rating_id)

    _assert_flagged(refused.value, (_GATE_MODEL, ModelFlag.DATASET_INVALIDATED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT


@pytest.mark.req("FR-385")
@pytest.mark.req("FR-359")
async def test_a_refused_marker_on_a_flagged_rating_version_is_refused_for_the_marker(
    database: Database, workspace_id
) -> None:
    """The expedited marker (`06` FR-385) is checked before the flags: a draft over a flagged
    component that carries a marker the policy does not permit is refused 422 on `expedited`,
    not 409, and nothing is written. The control: the same draft with no marker is refused
    409 `ARTIFACT_FLAGGED`, so the flag was there to be reported."""
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    await _invalidate(database, dv_id)
    requests_before = await _requests(database, workspace_id)
    events_before = await _count(database, workspace_id, AuditEventRow)

    async def submit(**marker: Any) -> None:
        async with database.unit_of_work() as session:
            await rating_service.submit_for_review(
                session, workspace_id=workspace_id, actor=gate.actuary,
                rating_version_id=rating_id, change_summary="golden",
                blob_store=gate.blob_store, load_compiled=gate.load, **marker,
            )

    with pytest.raises(PlatformError) as refused:
        await submit(expedited=True, expedited_reason="A filing error.")

    assert (refused.value.code, refused.value.status_code) == ("VALIDATION_FAILED", 422)
    assert [e.field for e in refused.value.errors] == ["expedited"]
    assert gate.blob_store.objects == {}
    assert await _requests(database, workspace_id) == requests_before
    assert await _count(database, workspace_id, AuditEventRow) == events_before
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT

    with pytest.raises(PlatformError) as flagged:
        await submit()
    _assert_flagged(flagged.value, (_GATE_MODEL, ModelFlag.DATASET_INVALIDATED))


@pytest.mark.req("FR-53")
@pytest.mark.req("FR-359")
@_ARCHIVED_UNFIXED
async def test_the_final_approval_is_refused_over_a_dataset_version_archived_unfixed(
    database: Database, workspace_id, path
) -> None:
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    request = await gate.submit(rating_id)
    await _move_dataset_version(database, dv_id, *path)
    first, second = gate.approvers
    await _decide(gate, request.id, first, DecisionKind.APPROVE)

    with pytest.raises(PlatformError) as refused:
        await _decide(gate, request.id, second, DecisionKind.APPROVE)

    _assert_flagged(refused.value, (_GATE_MODEL, ModelFlag.DATASET_INVALIDATED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.REVIEW


# -- submission --------------------------------------------------------------------------------


@pytest.mark.req("FR-359")
@pytest.mark.req("FR-205")
async def test_submit_refuses_a_version_whose_model_ref_is_flagged(
    database: Database, workspace_id
) -> None:
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    await _invalidate(database, dv_id)
    before = await _requests(database, workspace_id)

    with pytest.raises(PlatformError) as refused:
        await gate.submit(rating_id)

    _assert_flagged(refused.value, (_GATE_MODEL, ModelFlag.DATASET_INVALIDATED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT
    assert await _requests(database, workspace_id) == before


@pytest.mark.req("FR-359")
async def test_submit_refuses_a_version_whose_model_has_an_unapproved_custom_objective(
    database: Database, workspace_id
) -> None:
    objective_ref = await _draft_objective(database, workspace_id)
    await _approved_model(database, workspace_id, objective_ref=objective_ref)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()

    with pytest.raises(PlatformError) as refused:
        await gate.submit(rating_id)

    _assert_flagged(refused.value, (_GATE_MODEL, ModelFlag.CUSTOM_OBJECTIVE_NOT_APPROVED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT


@pytest.mark.req("FR-359")
@pytest.mark.req("FR-205")
async def test_submit_refuses_a_version_pinning_a_flagged_model(
    database: Database, blob_store, workspace_id
) -> None:
    pins, _base, (residual_ref, residual_dv) = await _residual_pins(
        database, blob_store, workspace_id
    )
    gate = await _gate(database, workspace_id)
    rating_id = await _pinned_version(gate, pins=pins)
    await _invalidate(database, residual_dv)

    with pytest.raises(PlatformError) as refused:
        await gate.submit(rating_id)

    _assert_flagged(refused.value, (residual_ref, ModelFlag.DATASET_INVALIDATED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT


@pytest.mark.req("FR-359")
@pytest.mark.req("FR-116")
async def test_submit_refuses_a_version_whose_pinned_models_offset_source_is_flagged(
    database: Database, blob_store, workspace_id
) -> None:
    pins, (base_ref, base_dv), (residual_ref, _) = await _residual_pins(
        database, blob_store, workspace_id
    )
    gate = await _gate(database, workspace_id)
    rating_id = await _pinned_version(gate, pins=pins)
    await _invalidate(database, base_dv)

    with pytest.raises(PlatformError) as refused:
        await gate.submit(rating_id)

    _assert_flagged(refused.value, (base_ref, ModelFlag.DATASET_INVALIDATED))
    assert f"{residual_ref} is flagged" not in (refused.value.detail or "")
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT


@pytest.mark.req("FR-359")
@pytest.mark.req("FR-53")
async def test_an_archived_dataset_version_does_not_stop_submission(
    database: Database, workspace_id
) -> None:
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    await _move_dataset_version(database, dv_id, DatasetStatus.ARCHIVED)

    await gate.submit(rating_id)

    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.REVIEW


# -- the walk through a pinned Peril Structure -------------------------------------------------


@pytest.mark.req("FR-359")
async def test_the_walk_reaches_a_pinned_peril_structures_component_models(
    database: Database, workspace_id
) -> None:
    component = ArtifactRef(type="model", slug="windscreen-bc", version=1)
    _, dv_id = await _approved_model(database, workspace_id, component)
    structure = ArtifactRef(type="peril_structure", slug="motor-gb", version=1)
    async with database.unit_of_work() as session:
        session.add(
            PerilStructureRow(
                workspace_id=workspace_id, slug=structure.slug, version=structure.version,
                status="draft", excluded_perils=[],
                perils=[{
                    "peril": "WINDSCREEN", "method": "burning_cost",
                    "burning_cost_model": str(component), "large_loss": {"kind": "none"},
                }],
            )
        )
        row = RatingVersionRow(
            workspace_id=workspace_id, slug="peril-rv", version=1, status="draft",
            dataset_version_id=new_uuid7(), model_ref="model:no-such-model@1",
            created_by=new_uuid7(), algorithm_ref="rating_algorithm:minimal@1",
            pins={**_empty_pins(), "models": [str(structure)]},
        )
        session.add(row)
        await session.flush()
        rating_id = row.id
    await _invalidate(database, dv_id)

    async with database.session() as session:
        row = await rating_service.load_rating_version(
            session, workspace_id=workspace_id, rating_version_id=rating_id
        )
        found = await rating_service.pinned_component_flags(
            session, workspace_id=workspace_id, row=row, lock=False
        )
    assert [(str(f.source_ref), f.flag) for f in found] == [
        (str(component), ModelFlag.DATASET_INVALIDATED)
    ]


def test_the_walk_covers_every_pin_list() -> None:
    """`Pins` has these five lists, and the walk decides for each whether it can carry a flag:
    `models` (models and peril structures) can; the others name artifacts with no flag. A sixth
    list fails here until that decision is made for it."""
    assert set(Pins.model_fields) == {
        "rate_tables", "models", "reference_tables", "custom_objectives", "sub_graphs"
    }


# -- the decision ------------------------------------------------------------------------------


@pytest.mark.req("FR-359")
@pytest.mark.req("FR-205")
async def test_a_flag_raised_after_submission_refuses_the_final_approval_only(
    database: Database, workspace_id
) -> None:
    """The first of two approvals moves nothing and is recorded; the second is refused, the
    version stays in review, and the read of the Dataset Version is locked `FOR SHARE`, so a
    status change cannot land between the check and the commit."""
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    request = await gate.submit(rating_id)
    await _invalidate(database, dv_id)
    first, second = gate.approvers

    await _decide(gate, request.id, first, DecisionKind.APPROVE)
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.REVIEW

    with _statements(database) as seen, pytest.raises(PlatformError) as refused:
        await _decide(gate, request.id, second, DecisionKind.APPROVE)

    _assert_flagged(refused.value, (_GATE_MODEL, ModelFlag.DATASET_INVALIDATED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.REVIEW
    async with database.session() as session:
        stored = await session.get(ApprovalRequestRow, request.id)
        assert stored is not None
        assert stored.status == "review"
    assert any(
        "dataset_versions" in s and "FOR SHARE" in s for s in seen
    ), "the decision's Dataset Version read is not locked FOR SHARE"


@pytest.mark.req("FR-359")
async def test_a_flagged_version_can_still_be_rejected(database: Database, workspace_id) -> None:
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    request = await gate.submit(rating_id)
    await _invalidate(database, dv_id)

    await _decide(gate, request.id, gate.approvers[0], DecisionKind.REJECT)

    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.DRAFT


@pytest.mark.req("FR-359")
async def test_the_flag_clears_once_its_referent_is_fixed(
    database: Database, workspace_id
) -> None:
    _, dv_id = await _approved_model(database, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await gate.version()
    request = await gate.submit(rating_id)
    await _invalidate(database, dv_id)
    await _move_dataset_version(
        database, dv_id, DatasetStatus.VALIDATING, DatasetStatus.VALIDATED
    )

    await gate.approve(request.id)

    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.APPROVED


@pytest.mark.req("FR-359")
@pytest.mark.req("FR-116")
async def test_the_final_approval_is_refused_over_a_flagged_offset_source(
    database: Database, blob_store, workspace_id
) -> None:
    pins, (base_ref, base_dv), _ = await _residual_pins(database, blob_store, workspace_id)
    gate = await _gate(database, workspace_id)
    rating_id = await _pinned_version(gate, pins=pins)
    request = await gate.submit(rating_id)
    await _invalidate(database, base_dv)

    with pytest.raises(PlatformError) as refused:
        await gate.approve(request.id)

    _assert_flagged(refused.value, (base_ref, ModelFlag.DATASET_INVALIDATED))
    assert RatingVersionStatus((await gate.row(rating_id)).status) is RatingVersionStatus.REVIEW


# -- deployment --------------------------------------------------------------------------------


async def _deployed_world(database: Database, workspace_id: UUID, seat) -> tuple[Seat, str, UUID]:
    """A Deployer, an approved compiled version over `_GATE_MODEL`, and that model's DV."""
    _, dv_id = await _approved_model(database, workspace_id)
    deployer = await seat("deployer")
    ref = await approved_version(database, workspace_id, new_uuid7())
    return deployer, ref, dv_id


@pytest.mark.req("FR-267")
@pytest.mark.req("FR-359")
async def test_a_deploy_is_refused_while_a_pinned_component_is_flagged(
    client, database: Database, workspace_id, seat
) -> None:
    deployer, ref, dv_id = await _deployed_world(database, workspace_id, seat)
    await _invalidate(database, dv_id)

    with _all_statements() as seen:
        refused = deploy(client, deployer, "dev", ref)

    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["code"] == "ARTIFACT_FLAGGED"
    assert f"{_GATE_MODEL} is flagged dataset_invalidated" in body["detail"]
    assert _locked_dataset_version_read(seen), "the deploy's flag read is not locked FOR SHARE"
    assert await _count(database, workspace_id, DeploymentRow) == 0
    assert await _deployment_events(database, workspace_id) == 0


@pytest.mark.req("FR-53")
@pytest.mark.req("FR-267")
@_ARCHIVED_UNFIXED
async def test_a_deploy_is_refused_over_a_dataset_version_archived_unfixed(
    client, database: Database, workspace_id, seat, path
) -> None:
    deployer, ref, dv_id = await _deployed_world(database, workspace_id, seat)
    await _move_dataset_version(database, dv_id, *path)

    refused = deploy(client, deployer, "dev", ref)

    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "ARTIFACT_FLAGGED"


@pytest.mark.req("FR-267")
@pytest.mark.req("FR-359")
async def test_a_deployment_request_is_refused_while_a_pinned_component_is_flagged(
    client, database: Database, workspace_id, seat
) -> None:
    deployer, ref, dv_id = await _deployed_world(database, workspace_id, seat)
    promoted_to_uat(client, deployer, ref)
    await _invalidate(database, dv_id)
    requests_before = await _count(database, workspace_id, DeploymentRequestRow)
    approvals_before = await _requests(database, workspace_id)

    with _all_statements() as seen:
        refused = request_into(client, deployer, "prod", ref)

    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "ARTIFACT_FLAGGED"
    assert _locked_dataset_version_read(seen), "the request's flag read is not locked FOR SHARE"
    assert await _count(database, workspace_id, DeploymentRequestRow) == requests_before
    assert await _requests(database, workspace_id) == approvals_before


@pytest.mark.req("FR-385")
@pytest.mark.req("FR-267")
async def test_a_refused_marker_on_a_flagged_deployment_request_is_refused_for_the_marker(
    client, database: Database, workspace_id, seat
) -> None:
    """The expedited marker (`06` FR-385) is checked before the revalidation and the flags: a
    Deployment Request for a version over a flagged component that carries a marker the policy
    does not permit is refused 422 on `expedited`, not 409, and nothing is written. The
    control: the same request with no marker is refused 409 `ARTIFACT_FLAGGED`."""
    deployer, ref, dv_id = await _deployed_world(database, workspace_id, seat)
    promoted_to_uat(client, deployer, ref)
    await _invalidate(database, dv_id)
    requests_before = await _count(database, workspace_id, DeploymentRequestRow)
    approvals_before = await _requests(database, workspace_id)
    events_before = await _count(database, workspace_id, AuditEventRow)

    refused = request_into(
        client, deployer, "prod", ref, expedited=True, expedited_reason="A filing error."
    )

    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "VALIDATION_FAILED"
    assert [e["field"] for e in refused.json()["errors"]] == ["expedited"]
    assert await _count(database, workspace_id, DeploymentRequestRow) == requests_before
    assert await _requests(database, workspace_id) == approvals_before
    assert await _count(database, workspace_id, AuditEventRow) == events_before

    flagged = request_into(client, deployer, "prod", ref)
    assert flagged.status_code == 409, flagged.text
    assert flagged.json()["code"] == "ARTIFACT_FLAGGED"


@pytest.mark.req("FR-269")
@pytest.mark.req("FR-359")
async def test_a_rollback_is_allowed_and_its_event_records_the_flags(
    client, database: Database, workspace_id, seat
) -> None:
    deployer, older, dv_id = await _deployed_world(database, workspace_id, seat)
    newer = await approved_version(database, workspace_id, new_uuid7())
    assert deploy(client, deployer, "dev", older).status_code == 201
    assert deploy(client, deployer, "dev", newer).status_code == 201
    await _invalidate(database, dv_id)

    rolled = client.post(
        "/api/v1/environments/dev/deployments/rollback",
        json={"rating_version_ref": older, "reason": "recovery"},
        headers=deployer.headers,
    )

    assert rolled.status_code == 201, rolled.text
    async with database.session() as session:
        events = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action.in_(("deployment.created", "deployment.rolled_back")),
                ).order_by(AuditEventRow.at, AuditEventRow.id)
            )
        ).scalars().all()
    created = [e for e in events if e.action == "deployment.created"]
    assert [e.after["flags"] for e in created] == [[], []]
    (back,) = [e for e in events if e.action == "deployment.rolled_back"]
    assert back.after["flags"] == [
        {"source_ref": str(_GATE_MODEL), "flag": "dataset_invalidated"}
    ]


@pytest.mark.req("FR-269")
@pytest.mark.req("FR-359")
async def test_a_rollback_whose_flag_read_fails_proceeds_and_records_why(
    client, database: Database, workspace_id, seat
) -> None:
    """The flags are read for the rollback's event only, so a read that fails does not refuse the
    recovery path (`03` FR-269): the event records `flags: null` and the refusal's code. The read
    is made to fail by a model, created after both deploys, that `model_ref` names and whose custom
    objective resolves to nothing (the walk's 404)."""
    deployer = await seat("deployer")
    older = await approved_version(database, workspace_id, new_uuid7())
    newer = await approved_version(database, workspace_id, new_uuid7())
    assert deploy(client, deployer, "dev", older).status_code == 201
    assert deploy(client, deployer, "dev", newer).status_code == 201
    await _approved_model(
        database, workspace_id, objective_ref="custom_objective:no-such-objective@1"
    )

    rolled = client.post(
        "/api/v1/environments/dev/deployments/rollback",
        json={"rating_version_ref": older, "reason": "recovery"},
        headers=deployer.headers,
    )

    assert rolled.status_code == 201, rolled.text
    async with database.session() as session:
        (back,) = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "deployment.rolled_back",
                )
            )
        ).scalars().all()
    assert back.after["flags"] is None
    assert back.after["flags_unreadable"] == "NOT_FOUND"


@pytest.mark.req("FR-269")
@pytest.mark.req("FR-240")
async def test_a_rollback_over_a_stored_payload_that_does_not_validate_proceeds(
    client, database: Database, workspace_id, seat
) -> None:
    """A component whose stored payload does not validate refuses the flag read with
    `STORED_ARTIFACT_PAYLOAD_INVALID` (FR-240); the rollback still proceeds (`03` FR-269) and its
    event records that code. The model `model_ref` names is created after both deploys with an
    offset source that is not a reference."""
    deployer = await seat("deployer")
    older = await approved_version(database, workspace_id, new_uuid7())
    newer = await approved_version(database, workspace_id, new_uuid7())
    assert deploy(client, deployer, "dev", older).status_code == 201
    assert deploy(client, deployer, "dev", newer).status_code == 201
    await _approved_model(database, workspace_id, offset_model_ref="not a reference")

    rolled = client.post(
        "/api/v1/environments/dev/deployments/rollback",
        json={"rating_version_ref": older, "reason": "recovery"},
        headers=deployer.headers,
    )

    assert rolled.status_code == 201, rolled.text
    async with database.session() as session:
        (back,) = (
            await session.execute(
                select(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "deployment.rolled_back",
                )
            )
        ).scalars().all()
    assert back.after["flags"] is None
    assert back.after["flags_unreadable"] == STORED_PAYLOAD_INVALID


@pytest.mark.req("FR-267")
@pytest.mark.req("FR-53")
async def test_an_archived_dataset_version_does_not_stop_a_deploy(
    client, database: Database, workspace_id, seat
) -> None:
    deployer, ref, dv_id = await _deployed_world(database, workspace_id, seat)
    await _move_dataset_version(database, dv_id, DatasetStatus.ARCHIVED)

    assert deploy(client, deployer, "dev", ref).status_code == 201


# -- the refusal -------------------------------------------------------------------------------


@pytest.mark.req("FR-359")
def test_the_refusal_names_at_most_twenty_components_and_counts_the_rest() -> None:
    flags = tuple(
        modelling.ComponentFlag(
            ArtifactRef(type="model", slug=f"m{n:02d}", version=1), ModelFlag.DATASET_INVALIDATED
        )
        for n in range(25)
    )

    refusal = modelling.flagged_refusal("rating_version:rv@1", flags, action="approved")

    assert refusal.code == "ARTIFACT_FLAGGED"
    assert refusal.status_code == 409
    detail = refusal.detail or ""
    assert detail.count(" is flagged ") == 20
    assert "model:m19@1 is flagged dataset_invalidated" in detail
    assert "model:m20@1" not in detail
    assert "25 flagged component(s)" in detail
    assert "and 5 more" in detail
