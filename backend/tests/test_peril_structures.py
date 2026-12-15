"""Peril structures, from the request to the approval (`02` FR-MODEL-58..61, 74, §5.1).

`packages/pricing-core/tests/test_perils.py` owns the arithmetic. This owns the four things
only the platform can be wrong about:

* **the refusals happen before a Job is queued** — an unfitted model, a `separate_model`
  layer that differs from its models, perils modelled on different holdouts. `request_comparison`
  set the precedent and the reason;
* **a reconciled composition cannot be edited**, at the privilege layer rather than only in
  the service. The reconciliation measured *that* set of models;
* **all five routes are in the published contract** — including the two `02` §5.1 did not
  declare, which is the gap the endpoint audit is structurally unable to see;
* **the whole path runs**: compose, reconcile through the real Job, submit for approval.

The fixture book is 21 exposure-years, so the passing reconciliation declares a **wide**
tolerance. The failing one is produced by a doubled restoration loading rather than by a
punitive tolerance — the fit reconciles to the penny here, so a near-zero tolerance still
passed. What is under test is the machinery: that the ratio is computed on a *restored*
basis and that the verdict follows the declared number.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from backend.tests.blob_fixtures import digest, job_blob
from backend.tests.test_api_datasets import _headers
from backend.tests.test_contracts import OPENAPI, _load
from backend.tests.test_model_jobs import (
    _actuary,
    _dataset,
    _factor,
    _spec,
    _split,
    _validated_version,
)
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.db.models import AuditEventRow, JobRow, PerilStructureRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import jobs as job_service
from app.platform import modelling as model_service
from app.platform import perils as service
from app.worker.tasks import execute_job
from model_schema import (
    ArtifactRef,
    ExcludedPeril,
    JobKind,
    JobStatus,
    LargeLossKind,
    LargeLossTreatment,
    LossTreatment,
    OffsetSpec,
    PerilComponent,
    PerilMethod,
    PerilStructureStatus,
    Principal,
    ResponseKind,
    SplitRef,
    WeightSpec,
)


async def evidence_in(database: Database, workspace_id) -> dict[str, object]:
    """An `evidence_blob` ref the workspace can read (#1902): a real blob row owned by a job
    in `workspace_id`, since `create_structure` refuses a digest nothing owns."""
    sha256 = digest()
    await job_blob(database, workspace_id, sha256)
    return {"sha256": sha256, "bytes": 1_024, "media_type": "application/json"}


@pytest.fixture
def actuary(workspace_id, principal, grant) -> dict[str, str]:
    asyncio.get_event_loop().run_until_complete(grant("pricing_actuary"))
    return _headers(principal.id, workspace_id)


async def _fitted_model(
    database: Database, blob_store, workspace_id, actor, version_id, factor_id, split, **over
) -> tuple[UUID, str, int]:
    """One model fitted through the real Job, and the ref a peril would cite."""
    async with database.unit_of_work() as session:
        row, _ = await model_service.reserve_model(
            session,
            workspace_id=workspace_id,
            actor=actor,
            spec=_spec(version_id, (factor_id,), split_ref=split, **over),
        )
        model_id, slug, version = row.id, row.model_family_slug, row.version
        job = await job_service.submit(
            session,
            JobKind.MODEL_FIT,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                "model_id": str(model_id),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    return model_id, slug, version


async def _book(
    database: Database, blob_store, workspace_id
) -> tuple[Principal, UUID, UUID, object]:
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(
        database, blob_store, workspace_id, actor, dataset_id
    )
    area = await _factor(database, workspace_id, actor, dataset_id, "area", "area")
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    return actor, version_id, area, split


async def _burning_cost_peril(
    database, blob_store, workspace_id, actor, version_id, area, split,
    loss_treatment: LossTreatment | None = None,
) -> PerilComponent:
    """One `burning_cost` peril over the seeded book's incurred cost column. A
    `loss_treatment` is fitted into the model: a fitted Model's spec cannot be updated."""
    _, slug, version = await _fitted_model(
        database,
        blob_store,
        workspace_id,
        actor,
        version_id,
        area,
        split,
        response_column="claim_amount_minor",
        family="tweedie",
        family_params={"power": 1.5},
        **({"loss_treatment": loss_treatment} if loss_treatment else {}),
    )
    return PerilComponent(
        peril="WINDSCREEN",
        method=PerilMethod.BURNING_COST,
        burning_cost_model=f"model:{slug}@{version}",
        large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
    )


async def _structure(
    database, workspace_id, actor, perils, excluded=()
) -> PerilStructureRow:
    async with database.unit_of_work() as session:
        return await service.create_structure(
            session,
            workspace_id=workspace_id,
            actor=actor,
            slug=f"motor-gb-{uuid4().hex[-6:]}",
            perils=list(perils),
            excluded_perils=[e.model_dump(mode="json") for e in excluded],
        )


# -- the refusals, before a Job exists -----------------------------------------------------


@pytest.mark.req("FR-188")
async def test_a_structure_citing_an_unfitted_model_is_refused(
    database, blob_store, workspace_id
) -> None:
    """A `draft` model has no coefficients, so the composition cannot be priced at all."""
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    async with database.unit_of_work() as session:
        row, _ = await model_service.reserve_model(
            session,
            workspace_id=workspace_id,
            actor=actor,
            spec=_spec(version_id, (area,), split_ref=split),
        )
        reserved_slug, reserved_version = row.model_family_slug, row.version

    peril = PerilComponent(
        peril="AD",
        method=PerilMethod.BURNING_COST,
        burning_cost_model=f"model:{reserved_slug}@{reserved_version}",
        large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
    )
    with pytest.raises(PlatformError) as refused:
        await _structure(database, workspace_id, actor, [peril])
    assert refused.value.code == "MODEL_NOT_FITTED"


@pytest.mark.req("FR-188")
async def test_a_structure_citing_a_model_that_does_not_resolve_is_refused(
    database, blob_store, workspace_id
) -> None:
    actor, _version_id, _area, _split = await _book(database, blob_store, workspace_id)
    peril = PerilComponent(
        peril="AD",
        method=PerilMethod.BURNING_COST,
        burning_cost_model="model:no-such-family@3",
        large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
    )
    with pytest.raises(PlatformError) as refused:
        await _structure(database, workspace_id, actor, [peril])
    assert refused.value.code == "NOT_FOUND"
    assert "no-such-family@3" in (refused.value.detail or "")


#: A `separate_model` peril is `frequency_severity` (FR-189, decided 2026-12-11), so its book
#: carries a severity column, the row's average claim. Urban rows: two claims averaging 150 000;
#: rural rows: one claim of 80 000 or of 100 000. At an attachment of 90 000 the capped severity
#: still varies in both levels, and every level has some excess, so each model has a mean to fit.
#: The exposures differ by row (urban 0.5; rural 1.0, 0.5, 1.0), and differ between the levels,
#: so a rate per unit of exposure read as a row's cost, or multiplied by one exposure for all
#: rows, gives a different figure from the rate times each row's own exposure (FR-189 (3)).
#: `burning_cost_minor` is the row's cost per unit of exposure, the excess model's response.
SEVERITY_BOOK = (
    b"policy_id,exposure_years,area,claim_count,claim_amount_minor,claim_severity_minor,"
    b"burning_cost_minor\n"
    + b"".join(
        (
            f"P{i},0.5,urban,2,300000,150000,600000\n" if i % 4 == 0
            else f"P{i},1.0,rural,1,80000,80000,80000\n" if i % 4 == 1
            else f"P{i},0.5,rural,1,100000,100000,200000\n" if i % 4 == 2
            else f"P{i},1.0,rural,1,100000,100000,100000\n"
        ).encode()
        for i in range(1, 401)
    )
)
# The severity book with a `claim_weight` column the severity models may declare as their weight:
# the claim count, except 2.5 on every fourth row. A severity fit accepts a fractional weight
# (FR-111); the reconciliation reads the severity weight as the claim count (FR-190), and FR-127
# item 4 refuses a fractional one there.
FRACTIONAL_WEIGHT_BOOK = (
    b"policy_id,exposure_years,area,claim_count,claim_weight,claim_amount_minor,"
    b"claim_severity_minor,burning_cost_minor\n"
    + b"".join(
        (
            f"P{i},0.5,urban,2,2.5,300000,150000,600000\n" if i % 4 == 0
            else f"P{i},1.0,rural,1,1,80000,80000,80000\n" if i % 4 == 1
            else f"P{i},0.5,rural,1,1,100000,100000,200000\n" if i % 4 == 2
            else f"P{i},1.0,rural,1,1,100000,100000,100000\n"
        ).encode()
        for i in range(1, 401)
    )
)
_ATTACHMENT = 90_000


async def _severity_book(database, blob_store, workspace_id, *, book: bytes = SEVERITY_BOOK):
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(
        database, blob_store, workspace_id, actor, dataset_id, book
    )
    area = await _factor(database, workspace_id, actor, dataset_id, "area", "area")
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    return actor, version_id, area, split


async def _separate_model_peril(
    database, blob_store, workspace_id, actor, version_id, area, split,
    *, structure_attachment: int = _ATTACHMENT, excess_offset: OffsetSpec | None = None,
    severity_weight: str = "claim_count", excess_book: tuple[UUID, UUID, SplitRef] | None = None,
) -> PerilComponent:
    """A `frequency_severity` peril: a Poisson frequency, a Gamma severity weighted by the claim
    count and capped at the attachment (FR-189 item 1), and its excess model, a burning-cost
    `excess` model at the same attachment that declares its claim-count column (item 3)."""
    evidence = await evidence_in(database, workspace_id)
    _, f_slug, f_version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    _, s_slug, s_version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, area, split,
        response_column="claim_severity_minor",
        response=ResponseKind.CLAIM_SEVERITY,
        family="gamma",
        offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column=severity_weight),
        loss_treatment=LossTreatment(
            kind="capped", cap_minor=_ATTACHMENT, restoration_loading=1.0
        ),
    )
    _, x_slug, x_version = await _fitted_model(
        database, blob_store, workspace_id, actor, *(excess_book or (version_id, area, split)),
        response_column="burning_cost_minor",
        response=ResponseKind.BURNING_COST,
        family="tweedie",
        family_params={"power": 1.5},
        offset=excess_offset or OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="exposure_years"),
        loss_treatment=LossTreatment(
            kind="excess", attachment_minor=_ATTACHMENT, claim_count_column="claim_count",
            evidence_blob=evidence,
        ),
    )
    return PerilComponent(
        peril="WINDSCREEN",
        method=PerilMethod.FREQUENCY_SEVERITY,
        frequency_model=f"model:{f_slug}@{f_version}",
        severity_model=f"model:{s_slug}@{s_version}",
        large_loss=LargeLossTreatment(
            kind=LargeLossKind.SEPARATE_MODEL,
            excess_model=f"model:{x_slug}@{x_version}",
            attachment_minor=structure_attachment,
            evidence_blob=evidence,
        ),
    )


async def _reconciled_through_the_job(database, blob_store, workspace_id, actor, peril):
    """Create a one-peril structure, reconcile it through the real Job, and load it back."""
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        reserved = await service.request_reconciliation(
            session, workspace_id=workspace_id, actor=actor, structure_id=row.id,
            tolerance=Decimal("0.9"),
            exposure_column="exposure_years",
        )
        job = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **service.reconcile_payload(
                    reserved, tolerance=Decimal("0.9"),
                    observed_column="claim_amount_minor", exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    async with database.unit_of_work() as session:
        return await service.load_structure(
            session, workspace_id=workspace_id, structure_id=row.id
        )


@pytest.mark.req("FR-128")
@pytest.mark.req("FR-189")
@pytest.mark.req("FR-190")
async def test_a_separate_model_structure_reconciles_through_the_job_with_its_parts(
    database, blob_store, workspace_id
) -> None:
    """Work #1507 slice 5: the request is accepted (it was 409 `LOSS_TREATMENT_UNIMPLEMENTED`),
    the Job scores the excess model on the shared holdout, and the persisted peril states its
    base and excess parts, its attachment and the observed split. The figures to the digit are
    `pricing-core`'s (`test_perils.py`, the frozen four-row example); this proves the platform
    carries them, on fitted models."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    structure = await _reconciled_through_the_job(
        database, blob_store, workspace_id, actor, peril
    )
    assert structure.reconciliation is not None
    (reconciled,) = structure.reconciliation.perils
    assert reconciled.large_loss_kind is LargeLossKind.SEPARATE_MODEL
    assert reconciled.attachment_minor == _ATTACHMENT
    assert reconciled.limit_minor is None
    assert reconciled.base_modelled_burning_cost is not None
    assert reconciled.excess_modelled_burning_cost is not None
    assert reconciled.base_modelled_burning_cost > 0
    assert reconciled.excess_modelled_burning_cost > 0
    # Each part is rounded from its own mean, the peril from the sum: at most 1 apart.
    assert abs(
        reconciled.base_modelled_burning_cost + reconciled.excess_modelled_burning_cost
        - reconciled.modelled_burning_cost
    ) <= 1
    # The structure's only peril, so the observed split is computed (FR-128, option (a)): both
    # parts are positive on this book (urban claims run past the attachment, rural ones do not).
    below, above = reconciled.observed_below_attachment, reconciled.observed_above_attachment
    assert below is not None
    assert above is not None
    assert below > 0
    assert above > 0
    assert abs(below + above - structure.reconciliation.observed_burning_cost) <= 1


@pytest.mark.req("FR-128")
@pytest.mark.req("FR-189")
async def test_the_excess_part_is_the_excess_models_rate_times_each_rows_exposure(
    database, blob_store, workspace_id
) -> None:
    """FR-189 (3): the excess model predicts a cost per unit of exposure (FR-127 item 3: an
    exposure weight, no offset), so the Job multiplies it by each holdout row's exposure before
    the sum. On this book the model fits its level means exactly (one factor, log link), so the
    modelled excess per unit of exposure is the observed layer's, up to the split's sampling:
    about 46 667. Read as a row's cost it would be about 88 000; multiplied by one mean exposure
    for all rows, about 66 000. Both are far outside 10%."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    structure = await _reconciled_through_the_job(
        database, blob_store, workspace_id, actor, peril
    )
    assert structure.reconciliation is not None
    (reconciled,) = structure.reconciliation.perils
    modelled = reconciled.excess_modelled_burning_cost
    observed = reconciled.observed_above_attachment
    assert modelled is not None
    assert observed is not None
    assert observed > 0
    # Printed so a run with -rA records the figures the ratio is read from, not only a pass.
    print(f"excess modelled {modelled} observed above {observed} ratio {modelled / observed}")
    assert abs(modelled / observed - 1) < 0.10, (modelled, observed)


@pytest.mark.req("FR-188")
@pytest.mark.req("FR-189")
async def test_a_structure_whose_excess_model_is_not_fitted_is_refused_at_create(
    database, blob_store, workspace_id
) -> None:
    """FR-189's dated line (b) of 2026-12-11: the excess model is resolved with the structure's
    other models, so an unfitted one is refused at create as any other component is, naming it,
    before a reconciliation can be asked for."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    async with database.unit_of_work() as session:
        row, _ = await model_service.reserve_model(
            session,
            workspace_id=workspace_id,
            actor=actor,
            spec=_spec(version_id, (area,), split_ref=split),
        )
        unfitted = f"model:{row.model_family_slug}@{row.version}"
    layer = LargeLossTreatment.model_validate(
        {**peril.large_loss.model_dump(mode="json"), "excess_model": unfitted}
    )
    with pytest.raises(PlatformError) as refused:
        await _structure(
            database, workspace_id, actor, [peril.model_copy(update={"large_loss": layer})]
        )
    assert refused.value.code == "MODEL_NOT_FITTED"
    assert unfitted in (refused.value.detail or "")


@pytest.mark.req("FR-189")
async def test_a_separate_model_layer_that_differs_from_its_excess_model_is_refused(
    database, blob_store, workspace_id
) -> None:
    """The one guard at reconcile (FR-189: at reconcile and at compile, not at create): the
    structure's attachment is not the excess model's. Refused before a Job exists, naming the
    peril and the field and never the value."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        structure_attachment=_ATTACHMENT + 1,
    )
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.request_reconciliation(
                session, workspace_id=workspace_id, actor=actor, structure_id=row.id,
                tolerance=Decimal("0.02"),
                exposure_column="exposure_years",
            )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    detail = refused.value.detail or ""
    assert "WINDSCREEN" in detail
    assert "attachment_minor" in detail
    assert str(_ATTACHMENT + 1) not in detail


async def _refused_at_reconcile(
    database, workspace_id, actor, peril, *, exposure_column: str = "exposure_years"
) -> str:
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.request_reconciliation(
                session, workspace_id=workspace_id, actor=actor, structure_id=row.id,
                tolerance=Decimal("0.9"),
                exposure_column=exposure_column,
            )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    assert refused.value.status_code == 409
    detail = refused.value.detail or ""
    assert "WINDSCREEN" in detail
    assert str(_ATTACHMENT) not in detail
    return detail


@pytest.mark.req("FR-189")
async def test_a_stopped_model_in_the_frequency_role_is_refused_at_reconcile(
    database, blob_store, workspace_id
) -> None:
    """Decided 2026-12-11 on #1507 (comment 7635043019): the stopped model is the severity
    model. The same two models with their roles swapped, the capped one as the frequency, pass
    the comparison that reads no role; the guard now reads the role and names the model.

    FR-188 dated 2026-12-15 (#2112): a model in the severity role declares no offset, so the
    Poisson frequency model, whose `log_column` offset FR-111 requires, is no longer the one put
    in the severity role. An uncapped Gamma severity model with offset `none` is: the capped
    model is still the only stopped one, and it is in the frequency role."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    _, f_slug, f_version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, area, split,
        response_column="claim_severity_minor",
        response=ResponseKind.CLAIM_SEVERITY,
        family="gamma",
        offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="claim_count"),
    )
    swapped = peril.model_copy(
        update={"frequency_model": peril.severity_model,
                "severity_model": ArtifactRef.parse(f"model:{f_slug}@{f_version}")}
    )
    detail = await _refused_at_reconcile(database, workspace_id, actor, swapped)
    assert str(peril.severity_model) in detail
    assert "(kind differs)" in detail


@pytest.mark.req("FR-189")
async def test_an_excess_model_weighted_by_another_column_than_the_exposure_is_refused(
    database, blob_store, workspace_id
) -> None:
    """Decided 2026-12-11 on #1507 (comment 7634663344 point 1): the excess part is the excess
    model's rate times each row's exposure, read from the column the request divides by, so the
    excess model's declared weight must be that column."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    detail = await _refused_at_reconcile(
        database, workspace_id, actor, peril, exposure_column="claim_count"
    )
    assert str(peril.large_loss.excess_model) in detail
    assert "(weight differs)" in detail


@pytest.mark.req("FR-189")
async def test_an_excess_model_with_an_exposure_offset_is_refused_at_reconcile(
    database, blob_store, workspace_id
) -> None:
    """FR-189 dated 2026-12-12 (e): an excess model whose offset carries the exposure would be
    multiplied by it again in the Job; refused before any Job exists, naming `offset`."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        excess_offset=OffsetSpec(kind="log_column", column="exposure_years"),
    )
    detail = await _refused_at_reconcile(database, workspace_id, actor, peril)
    assert str(peril.large_loss.excess_model) in detail
    assert "(offset differs)" in detail


@pytest.mark.req("FR-128")
@pytest.mark.req("FR-127")
async def test_a_fractional_claim_count_fails_the_reconcile_job_by_name(
    database, blob_store, workspace_id
) -> None:
    """FR-128 dated 2026-12-12: the reconcile Job reads the claim count (the severity models'
    weight, FR-190) through FR-127 item 4's cut, which refuses a fractional count by name. The
    severity fit accepts the fractional weight (FR-111), so only the reconciliation refuses it:
    the Job fails with `LOSS_TREATMENT_CLAIM_COUNT_INVALID`, naming the column, never a value."""
    actor, version_id, area, split = await _severity_book(
        database, blob_store, workspace_id, book=FRACTIONAL_WEIGHT_BOOK
    )
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        severity_weight="claim_weight",
    )
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        reserved = await service.request_reconciliation(
            session, workspace_id=workspace_id, actor=actor, structure_id=row.id,
            tolerance=Decimal("0.9"),
            exposure_column="exposure_years",
        )
        submitted = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **service.reconcile_payload(
                    reserved, tolerance=Decimal("0.9"),
                    observed_column="claim_amount_minor", exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, submitted.id, blob_store) is JobStatus.FAILED
    async with database.session() as session:
        stored = await session.get(JobRow, submitted.id)
    assert stored is not None
    job = job_service.to_schema(stored)
    assert job.error is not None
    assert job.error.code == "LOSS_TREATMENT_CLAIM_COUNT_INVALID"
    detail = job.error.model_dump_json()
    assert "'claim_weight'" in detail
    assert "2.5" not in detail


@pytest.mark.req("FR-189")
async def test_a_structure_whose_excess_model_does_not_resolve_is_refused_at_create(
    database, blob_store, workspace_id
) -> None:
    """FR-189 dated line (b): the excess model is resolved with the structure's other models,
    so a reference that resolves to no model answers 404 at create, naming it."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    missing = "model:no-such-excess-model@1"
    layer = LargeLossTreatment.model_validate(
        {**peril.large_loss.model_dump(mode="json"), "excess_model": missing}
    )
    with pytest.raises(PlatformError) as refused:
        await _structure(
            database, workspace_id, actor, [peril.model_copy(update={"large_loss": layer})]
        )
    assert refused.value.code == "NOT_FOUND"
    assert refused.value.status_code == 404
    assert missing in (refused.value.detail or "")


@pytest.mark.req("FR-190")
@pytest.mark.req("FR-189")
async def test_an_excess_model_on_another_holdout_is_refused_at_reconcile(
    database, blob_store, workspace_id
) -> None:
    """FR-189 and FR-190: the excess model is held to the same holdout check as the other
    component models. Fitted on another book's split, it would be scored on other rows than the
    base, so the request is
    refused before a Job exists, naming both splits."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    other_dataset = await _dataset(database, blob_store, workspace_id, actor)
    other_version = await _validated_version(
        database, blob_store, workspace_id, actor, other_dataset, SEVERITY_BOOK
    )
    other_area = await _factor(database, workspace_id, actor, other_dataset, "area", "area")
    other_split = await _split(database, blob_store, workspace_id, actor, other_version)
    peril = await _separate_model_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        excess_book=(other_version, other_area, other_split),
    )
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.request_reconciliation(
                session, workspace_id=workspace_id, actor=actor, structure_id=row.id,
                tolerance=Decimal("0.9"),
                exposure_column="exposure_years",
            )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    detail = refused.value.detail or ""
    assert str(split.split_artifact_id) in detail
    assert str(other_split.split_artifact_id) in detail


@pytest.mark.req("FR-190")
async def test_a_zero_tolerance_is_refused(database, blob_store, workspace_id) -> None:
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.request_reconciliation(
                session,
                workspace_id=workspace_id,
                actor=actor,
                structure_id=row.id,
                tolerance=Decimal("0"),
                exposure_column="exposure_years",
            )
    assert refused.value.code == "VALIDATION_FAILED"


@pytest.mark.req("FR-190")
async def test_perils_on_different_holdouts_are_refused_and_both_are_named(
    database, blob_store, workspace_id
) -> None:
    """FR-190 sums across perils and compares the total to one observed figure; perils
    scored on different holdouts sum over different books."""
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    here = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )

    other_dataset = await _dataset(database, blob_store, workspace_id, actor)
    other_version = await _validated_version(
        database, blob_store, workspace_id, actor, other_dataset
    )
    other_area = await _factor(
        database, workspace_id, actor, other_dataset, "area", "area"
    )
    other_split = await _split(
        database, blob_store, workspace_id, actor, other_version
    )
    _, slug, version = await _fitted_model(
        database,
        blob_store,
        workspace_id,
        actor,
        other_version,
        other_area,
        other_split,
        response_column="claim_amount_minor",
        family="tweedie",
        family_params={"power": 1.5},
    )
    elsewhere = PerilComponent(
        peril="TP_BI",
        method=PerilMethod.BURNING_COST,
        burning_cost_model=f"model:{slug}@{version}",
        large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
    )

    row = await _structure(database, workspace_id, actor, [here, elsewhere])
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.request_reconciliation(
                session,
                workspace_id=workspace_id,
                actor=actor,
                structure_id=row.id,
                tolerance=Decimal("0.02"),
                exposure_column="exposure_years",
            )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    detail = refused.value.detail or ""
    assert str(split.split_artifact_id) in detail
    assert str(other_split.split_artifact_id) in detail


# -- the lifecycle -------------------------------------------------------------------------


@pytest.mark.req("FR-188")
async def test_versioning_is_by_slug(database, blob_store, workspace_id) -> None:
    """A structure is edited by superseding it, which is what keeps FR-191's pinned
    reference resolvable for as long as any Rating Version holds it."""
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    slug = f"motor-gb-{uuid4().hex[-6:]}"
    versions = []
    for _ in range(2):
        async with database.unit_of_work() as session:
            row = await service.create_structure(
                session,
                workspace_id=workspace_id,
                actor=actor,
                slug=slug,
                perils=[peril],
                excluded_perils=[],
            )
            versions.append(row.version)
    assert versions == [1, 2]


@pytest.mark.req("FR-191")
async def test_a_draft_cannot_be_submitted(database, blob_store, workspace_id) -> None:
    """FR-191 reaches `review` from `reconciled` only: the reconciliation is the
    evidence the approval reads, so the lifecycle has no edge that skips it."""
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    row = await _structure(database, workspace_id, actor, [peril])
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.submit_for_review(
                session,
                workspace_id=workspace_id,
                actor=actor,
                structure_id=row.id,
                change_summary="first cut",
            )
    assert refused.value.status_code == 409


@pytest.mark.req("FR-190")
async def test_a_reconciled_composition_cannot_be_rewritten(
    database, blob_store, workspace_id
) -> None:
    """At the privilege layer, not only in the service: the reconciliation measured *this*
    set of models, and a later edit leaves the number attached to a composition that never
    produced it."""
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    row = await _structure(database, workspace_id, actor, [peril])
    structure_id = row.id

    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "UPDATE peril_structures SET reconciliation = '{}'::jsonb, "
                "status = 'reconciled' WHERE id = :id"
            ),
            {"id": structure_id},
        )

    with pytest.raises(Exception) as blocked:  # noqa: PT011 - the driver's error type
        async with database.unit_of_work() as session:
            await session.execute(
                text("UPDATE peril_structures SET perils = '[]'::jsonb WHERE id = :id"),
                {"id": structure_id},
            )
    assert "immutable" in str(blocked.value).lower()


@pytest.mark.req("FR-190")
async def test_a_reconciled_structure_cannot_be_deleted(
    database, owner_database, blob_store, workspace_id
) -> None:
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    row = await _structure(database, workspace_id, actor, [peril])
    structure_id = row.id
    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "UPDATE peril_structures SET reconciliation = '{}'::jsonb, "
                "status = 'reconciled' WHERE id = :id"
            ),
            {"id": structure_id},
        )
    # Trigger probe: the trigger is what is asserted, so the statement runs as the owner (on the
    # login role the privilege check refuses first).
    with pytest.raises(Exception) as blocked:  # noqa: PT011 - the driver's error type
        async with owner_database.unit_of_work() as session:
            await session.execute(
                text("DELETE FROM peril_structures WHERE id = :id"), {"id": structure_id}
            )
    assert "cannot be deleted" in str(blocked.value).lower()


# -- the whole path ------------------------------------------------------------------------


@pytest.mark.req("FR-190")
async def test_the_reconcile_job_runs_and_persists_its_verdict(
    database, blob_store, workspace_id
) -> None:
    """`WF-698` E5 end to end: compose, reconcile through the real Job, read the artifact.

    The tolerance is wide for the reason the module docstring gives — the machinery is what
    is under test, on a book of twenty-one exposure years.
    """
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    row = await _structure(
        database,
        workspace_id,
        actor,
        [peril],
        excluded=[ExcludedPeril(peril="COURTESY_CAR", reason="Loaded flat in rating.")],
    )
    structure_id = row.id

    async with database.unit_of_work() as session:
        reserved = await service.request_reconciliation(
            session,
            workspace_id=workspace_id,
            actor=actor,
            structure_id=structure_id,
            tolerance=Decimal("0.9"),
            exposure_column="exposure_years",
        )
        job = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **service.reconcile_payload(
                    reserved,
                    tolerance=Decimal("0.9"),
                    observed_column="claim_amount_minor",
                    exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED

    async with database.unit_of_work() as session:
        structure = await service.load_structure(
            session, workspace_id=workspace_id, structure_id=structure_id
        )
    assert structure.status is PerilStructureStatus.RECONCILED
    assert structure.reconciliation is not None
    assert structure.reconciliation.status.value == "pass"
    # FR-128: the treatment is stated beside the number, per peril.
    assert [p.large_loss_kind for p in structure.reconciliation.perils] == [
        LargeLossKind.NONE
    ]
    # FR-188: the total is the sum over perils, exactly.
    assert (
        sum(p.modelled_burning_cost for p in structure.reconciliation.perils)
        == structure.reconciliation.modelled_burning_cost
    )


@pytest.mark.req("FR-191")
async def test_a_failing_reconciliation_is_recorded_and_blocks_review(
    database, blob_store, workspace_id
) -> None:
    """FR-190 asks for the reconciliation to be *persisted*; a failing one is the
    finding. What it blocks is `review`, because the tolerance is the submitter's own
    number and a structure that misses it has failed a test it set itself.

    The failure is produced by a **doubled restoration loading**, not by a punitive
    tolerance: the fit reconciles to the penny on this book, so a near-zero tolerance still
    passed. That is a better test anyway — it drives FR-128's restoration through the
    platform path and shows it moving the ratio, which a `none` treatment cannot.
    """
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    # The model states the treatment the structure declares (ADR-2179).
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        loss_treatment=LossTreatment(kind="capped", cap_minor=2_500_000, restoration_loading=2.0),
    )
    doubled = peril.model_copy(
        update={
            "large_loss": LargeLossTreatment(
                kind=LargeLossKind.CAPPED,
                cap_minor=2_500_000,
                restoration_loading=Decimal("2.0"),
                evidence_blob=await evidence_in(database, workspace_id),
            )
        }
    )
    row = await _structure(database, workspace_id, actor, [doubled])
    structure_id = row.id

    async with database.unit_of_work() as session:
        reserved = await service.request_reconciliation(
            session,
            workspace_id=workspace_id,
            actor=actor,
            structure_id=structure_id,
            tolerance=Decimal("0.02"),
            exposure_column="exposure_years",
        )
        job = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **service.reconcile_payload(
                    reserved,
                    tolerance=Decimal("0.02"),
                    observed_column="claim_amount_minor",
                    exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED

    async with database.unit_of_work() as session:
        structure = await service.load_structure(
            session, workspace_id=workspace_id, structure_id=structure_id
        )
        assert structure.reconciliation is not None
        assert structure.reconciliation.status.value == "fail"

        with pytest.raises(PlatformError) as refused:
            await service.submit_for_review(
                session,
                workspace_id=workspace_id,
                actor=actor,
                structure_id=structure_id,
                change_summary="please approve",
            )
    assert refused.value.code == "EVIDENCE_INCOMPLETE"


@pytest.mark.req("FR-191")
async def test_a_reconciled_structure_reaches_review_with_an_approval_request(
    database, blob_store, workspace_id
) -> None:
    """FR-191's approvability, through the generic machine (`06` FR-351).

    It works only because `DEFAULT_POLICY` gained a `peril_structure` entry with this slice:
    without one, `approvals.submit` refuses with "no approval policy for this artifact
    type", which is a correct refusal of an artifact nobody could ever approve.
    """
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)
    peril = await _burning_cost_peril(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    row = await _structure(database, workspace_id, actor, [peril])
    structure_id, slug, version = row.id, row.slug, row.version

    async with database.unit_of_work() as session:
        reserved = await service.request_reconciliation(
            session,
            workspace_id=workspace_id,
            actor=actor,
            structure_id=structure_id,
            tolerance=Decimal("0.9"),
            exposure_column="exposure_years",
        )
        job = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **service.reconcile_payload(
                    reserved,
                    tolerance=Decimal("0.9"),
                    observed_column="claim_amount_minor",
                    exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED

    async with database.unit_of_work() as session:
        updated, request = await service.submit_for_review(
            session,
            workspace_id=workspace_id,
            actor=actor,
            structure_id=structure_id,
            change_summary="first structure for the GB motor book",
        )
        assert updated.status == PerilStructureStatus.REVIEW.value
        assert request.artifact_ref == f"peril_structure:{slug}@{version}"
        assert updated.approval_request_id == request.id


# -- the contract --------------------------------------------------------------------------


@pytest.mark.req("FR-192")
def test_all_five_routes_are_published() -> None:
    """`02` §5.1 declared the create and the reconcile. A create whose artifact nothing can
    fetch, and an approvable artifact with no way to submit it, are the omission FR-139
    repaired for transparency — and one the endpoint audit cannot see, because it compares
    the spec against the contract and an endpoint missing from both is in neither.
    """
    paths = _load(OPENAPI)["paths"]
    assert "post" in paths["/api/v1/peril-structures"]
    assert "get" in paths["/api/v1/peril-structures"]
    assert "get" in paths["/api/v1/peril-structures/{structure_id}"]
    assert "post" in paths["/api/v1/peril-structures/{structure_id}/reconcile"]
    assert "post" in paths["/api/v1/peril-structures/{structure_id}/submit"]


@pytest.mark.req("FR-192")
def test_reading_a_structure_that_does_not_exist_is_a_404(
    api_client: TestClient, actuary: dict[str, str]
) -> None:
    response = api_client.get(f"/api/v1/peril-structures/{uuid4()}", headers=actuary)
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


@pytest.mark.req("FR-21")
def test_a_float_tolerance_is_refused_at_the_wire(
    api_client: TestClient, actuary: dict[str, str]
) -> None:
    """Negative: `ReconcileRequest.tolerance` was a bare `Decimal` until 2026-08-22.

    A bare `Decimal` accepts a JSON number and keeps the binary error verbatim — measured,
    not assumed: `{"tolerance": 0.1 + 0.2}` validated to `Decimal('0.30000000000000004')`
    against this exact model. That number then decides a reconciliation, since FR-190's
    verdict is `|ratio - 1| <= tolerance`, so the float reached the one comparison the
    artifact exists to record.

    FR-21 closed this for `DecimalStr` fields on 2026-08-19. It could not close it here,
    because the audit behind it swept fields that *were* `DecimalStr` — a field that should
    have been one and was not is invisible to that search. This test is the shape of guard
    that search could not be.

    A random `structure_id` is deliberate: body validation precedes the handler, so the
    refusal must not depend on the structure existing.
    """
    response = api_client.post(
        f"/api/v1/peril-structures/{uuid4()}/reconcile",
        headers=actuary,
        json={
            "observed_column": "claim_amount",
            "exposure_column": "exposure",
            "tolerance": 0.1 + 0.2,
        },
    )
    assert response.status_code == 422, response.text
    assert "float" in response.text


@pytest.mark.req("FR-21")
def test_the_published_tolerance_admits_no_json_number() -> None:
    """The contract half, which is the half that was actually wrong.

    Pydantic renders a bare `Decimal` as `anyOf: [{"type": "number"}, {"type": "string"}]`
    — research finding F7, recorded in `model_schema.money`. So the *published* contract
    admitted the lossy binary form FR-10 forbids, and a payload could satisfy
    `docs/contracts/` while violating the specification it is generated from. Asserting the
    422 alone would not have caught that: the refusal and the declaration are different
    claims, and external consumers read the declaration.
    """
    schema = _load(OPENAPI)["components"]["schemas"]["ReconcileRequest"]
    tolerance = schema["properties"]["tolerance"]
    assert tolerance.get("type") == "string", tolerance
    assert "anyOf" not in tolerance, tolerance


# -- FR-117(c): the arm that is not built, and the refusal that stands in for it -----


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-117")
async def test_reconciling_a_structure_whose_model_carries_a_model_offset_is_refused_by_name(
    database, blob_store, workspace_id
) -> None:
    """FR-117(c) is not built, and the refusal is the deliverable until it is.

    `_reconcile`'s `_score` calls `score_fitted` with no `model_offset=`, so a GLM whose
    `offset.kind == "model"` reaches `predict._offset` without its resolved array. That is
    refused by name — never scored on a silently-absent offset, which would misprice the
    whole reconciliation. This test is what stops the refusal being removed by accident
    before the resolver is wired in.

    The peril's model is offset by another model fitted on the **same** book with the
    **same** link, because `resolve_offset_model` refuses any other pairing — the fit has
    to succeed for the reconciliation to be the thing under test.
    """
    actor, version_id, area, split = await _book(database, blob_store, workspace_id)

    _, base_slug, base_version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    _, slug, version = await _fitted_model(
        database,
        blob_store,
        workspace_id,
        actor,
        version_id,
        area,
        split,
        response_column="claim_amount_minor",
        family="tweedie",
        family_params={"power": 1.5},
        offset=OffsetSpec(
            kind="model", offset_model_ref=f"model:{base_slug}@{base_version}"
        ),
    )
    row = await _structure(
        database,
        workspace_id,
        actor,
        [
            PerilComponent(
                peril="WINDSCREEN",
                method=PerilMethod.BURNING_COST,
                burning_cost_model=f"model:{slug}@{version}",
                large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
            )
        ],
    )
    structure_id = row.id

    async with database.unit_of_work() as session:
        reserved = await service.request_reconciliation(
            session,
            workspace_id=workspace_id,
            actor=actor,
            structure_id=structure_id,
            tolerance=Decimal("0.9"),
            exposure_column="exposure_years",
        )
        submitted = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **service.reconcile_payload(
                    reserved,
                    tolerance=Decimal("0.9"),
                    observed_column="claim_amount_minor",
                    exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, submitted.id, blob_store) is JobStatus.FAILED

    async with database.session() as session:
        stored = await session.get(JobRow, submitted.id)
    assert stored is not None
    job = job_service.to_schema(stored)
    assert job.status is JobStatus.FAILED
    assert job.error is not None
    assert job.error.code == "MODEL_OFFSET_MISSING"


@pytest.mark.req("FR-189")
def test_a_structure_that_differs_from_its_models_treatment_is_refused_at_reconcile(
    api_client: TestClient, actuary: dict[str, str], database, blob_store, workspace_id
) -> None:
    """ADR-2179: the model declares a capped treatment, the structure says `none`: the reconcile
    route answers 409 `LOSS_TREATMENT_MISMATCH` naming the peril and the field, and queues no
    Job. The Job is queued by the route, after the check, so the route is what is driven.

    **Authored ahead of a database run**; its red-by-cause is owed to the first DB window."""
    loop = asyncio.get_event_loop()

    async def _structure_over_a_capped_model() -> UUID:
        actor, version_id, area, split = await _book(database, blob_store, workspace_id)
        peril = await _burning_cost_peril(
            database, blob_store, workspace_id, actor, version_id, area, split,
            loss_treatment=LossTreatment(
                kind="capped", cap_minor=2_500_000, restoration_loading=1.15
            ),
        )
        return (await _structure(database, workspace_id, actor, [peril])).id

    async def _reconcile_jobs() -> int:
        async with database.session() as session:
            return (
                await session.execute(
                    select(func.count())
                    .select_from(JobRow)
                    .where(
                        JobRow.workspace_id == workspace_id,
                        JobRow.kind == JobKind.PERIL_STRUCTURE_RECONCILE,
                    )
                )
            ).scalar_one()

    structure_id = loop.run_until_complete(_structure_over_a_capped_model())
    response = api_client.post(
        f"/api/v1/peril-structures/{structure_id}/reconcile",
        json={
            "tolerance": "0.02",
            "observed_column": "claim_amount_minor",
            "exposure_column": "exposure_years",
        },
        headers=actuary,
    )
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "LOSS_TREATMENT_MISMATCH"
    assert "WINDSCREEN" in body["detail"]
    assert "(kind differs)" in body["detail"]
    # The route queued nothing. The workspace is this test's own (a fresh one per test), so
    # the Jobs other tests of this file queued cannot decide the count.
    assert loop.run_until_complete(_reconcile_jobs()) == 0


# -- FR-188 dated 2026-12-15 (#2112): the severity model of a `frequency_severity` peril --------


async def _severity_with_offset_peril(
    database, blob_store, workspace_id, actor, version_id, area, split, offset: OffsetSpec
) -> PerilComponent:
    """A `frequency_severity` peril whose Gamma severity model is fitted with `offset`: the
    frequency carries the exposure as FR-111 states (`_spec`'s `log_column` default)."""
    _, f_slug, f_version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, area, split
    )
    _, s_slug, s_version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, area, split,
        response_column="claim_severity_minor",
        response=ResponseKind.CLAIM_SEVERITY,
        family="gamma",
        offset=offset,
        weight=WeightSpec(kind="column", column="claim_count"),
    )
    return PerilComponent(
        peril="WINDSCREEN",
        method=PerilMethod.FREQUENCY_SEVERITY,
        frequency_model=f"model:{f_slug}@{f_version}",
        severity_model=f"model:{s_slug}@{s_version}",
        large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
    )


_SEVERITY_OFFSETS = [
    OffsetSpec(kind="log_column", column="exposure_years"),
    OffsetSpec(kind="column", column="exposure_years"),
]


@pytest.mark.req("FR-188")
@pytest.mark.parametrize("offset", _SEVERITY_OFFSETS, ids=["log_column", "column"])
async def test_a_structure_whose_severity_model_has_an_offset_is_refused_at_create(
    database, blob_store, workspace_id, offset: OffsetSpec
) -> None:
    """Where the model is placed in the `severity_model` role (comment 7730104111): 409
    `SEVERITY_MODEL_OFFSET`, naming the peril, the model and `offset`, never the column; no
    structure row and no audit event are written."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _severity_with_offset_peril(
        database, blob_store, workspace_id, actor, version_id, area, split, offset
    )
    slug = f"motor-gb-{uuid4().hex[-6:]}"
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.create_structure(
                session, workspace_id=workspace_id, actor=actor, slug=slug,
                perils=[peril], excluded_perils=[],
            )
    assert refused.value.code == "SEVERITY_MODEL_OFFSET"
    assert refused.value.status_code == 409
    detail = refused.value.detail or ""
    assert "WINDSCREEN" in detail
    assert str(peril.severity_model) in detail
    assert "`offset`" in detail
    assert "exposure_years" not in detail
    async with database.session() as session:
        rows = (
            await session.execute(
                select(func.count()).select_from(PerilStructureRow).where(
                    PerilStructureRow.workspace_id == workspace_id,
                    PerilStructureRow.slug == slug,
                )
            )
        ).scalar_one()
        events = (
            await session.execute(
                select(func.count()).select_from(AuditEventRow).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "peril_structure.created",
                    AuditEventRow.entity_ref.like(f"peril_structure:{slug}@%"),
                )
            )
        ).scalar_one()
    assert (rows, events) == (0, 0)


@pytest.mark.req("FR-188")
async def test_a_structure_whose_severity_model_has_offset_none_is_created(
    database, blob_store, workspace_id
) -> None:
    """The create control: passes on both trees."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _severity_with_offset_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        OffsetSpec(kind="none"),
    )
    row = await _structure(database, workspace_id, actor, [peril])
    assert row.status == PerilStructureStatus.DRAFT.value


@pytest.mark.req("FR-188", "FR-190")
async def test_a_structure_stored_before_the_rule_is_refused_at_reconcile(
    database, blob_store, workspace_id
) -> None:
    """A structure stored before the rule holds such a peril; it is written here as create
    wrote it then (one row, `draft`), and its reconciliation is refused before any Job exists."""
    actor, version_id, area, split = await _severity_book(database, blob_store, workspace_id)
    peril = await _severity_with_offset_peril(
        database, blob_store, workspace_id, actor, version_id, area, split,
        OffsetSpec(kind="log_column", column="exposure_years"),
    )
    async with database.unit_of_work() as session:
        row = PerilStructureRow(
            id=uuid4(),
            workspace_id=workspace_id,
            slug=f"motor-gb-{uuid4().hex[-6:]}",
            version=1,
            status=PerilStructureStatus.DRAFT.value,
            perils=[peril.model_dump(mode="json")],
            excluded_perils=[],
        )
        session.add(row)
        await session.flush()
        structure_id = row.id
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await service.request_reconciliation(
                session, workspace_id=workspace_id, actor=actor, structure_id=structure_id,
                tolerance=Decimal("0.9"), exposure_column="exposure_years",
            )
    assert refused.value.code == "SEVERITY_MODEL_OFFSET"
    assert refused.value.status_code == 409
    assert str(peril.severity_model) in (refused.value.detail or "")
    assert "exposure_years" not in (refused.value.detail or "")
