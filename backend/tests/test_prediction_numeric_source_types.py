"""A Factor that reads a number reads a number at prediction (FR-87).

The rows of a prediction request are records of any JSON value, so a Boolean can reach the
source column of a banded Factor. It is refused, naming the column and, for a column that
mixes numbers and a Boolean, the row, never the value (NFR-499).
"""

from __future__ import annotations

import re
from uuid import UUID, uuid4

import pytest
from backend.tests.test_model_jobs import (
    _actuary,
    _dataset,
    _factor,
    _spec,
    _split,
    _validated_version,
)
from backend.tests.test_model_jobs_gbm import _gbm_spec
from backend.tests.test_model_offset_jobs import (
    _residual_row,
    _residual_spec,
    _residual_version,
)
from backend.tests.test_prediction import _ebm_spec

from app.db.models import ModelRow
from app.errors import PlatformError
from app.platform import jobs as job_service
from app.platform import modelling as model_service
from app.platform import prediction as service
from app.platform import transformations as transform_service
from app.worker.tasks import execute_job
from model_schema import (
    Banding,
    BandingMethod,
    Factor,
    FactorType,
    JobKind,
    JobStatus,
)

#: `BOOK`'s amounts are 100000 and 200000, so both bands are filled and the fit succeeds. The
#: first band starts at 0, so the only refusal a Boolean can meet is the one under test.
SOURCE = "claim_amount_minor"


async def _fitted_banded_glm(database, blob_store, workspace_id):
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(database, blob_store, workspace_id, actor, dataset_id)
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    async with database.unit_of_work() as session:
        banding = await transform_service.create_banding(
            session, workspace_id=workspace_id, actor=actor,
            banding=Banding(
                id=uuid4(), slug=f"amt-{uuid4().hex[-6:]}", dataset_id=dataset_id,
                version=1, column=SOURCE, method=BandingMethod.MANUAL,
                boundaries=(0.0, 150_000.0, 300_000.0), labels=("low", "high"),
            ),
        )
        banding_id = banding.id
    async with database.unit_of_work() as session:
        factor = await model_service.create_factor(
            session, workspace_id=workspace_id, actor=actor,
            factor=Factor(
                id=uuid4(), slug="amount-band", dataset_id=dataset_id, version=1,
                type=FactorType.BANDING, source_columns=(SOURCE,), banding_id=banding_id,
            ),
        )
        factor_id = factor.id
    async with database.unit_of_work() as session:
        row, _ = await model_service.reserve_model(
            session, workspace_id=workspace_id, actor=actor,
            spec=_spec(version_id, (factor_id,), split_ref=split),
        )
        model_id: UUID = row.id
        job = await job_service.submit(
            session,
            JobKind.MODEL_FIT,
            {"workspace_id": str(workspace_id), "actor": actor.model_dump(mode="json"),
             "model_id": str(model_id)},
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    return actor, model_id


async def _refusal(database, blob_store, workspace_id, rows) -> str:
    actor, model_id = await _fitted_banded_glm(database, blob_store, workspace_id)
    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=actor, model_id=model_id,
                rows=rows, blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.status_code == 409
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"
    assert SOURCE in detail
    assert "'amount-band'" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None
    return detail


@pytest.mark.req("FR-87")
async def test_a_boolean_banded_source_is_refused_at_predict(
    database, blob_store, workspace_id
) -> None:
    await _refusal(
        database, blob_store, workspace_id, [{"exposure_years": 1.0, SOURCE: True}]
    )


@pytest.mark.req("FR-87")
async def test_a_boolean_among_numeric_source_values_is_refused_naming_its_row(
    database, blob_store, workspace_id
) -> None:
    detail = await _refusal(
        database, blob_store, workspace_id,
        [{"exposure_years": 1.0, SOURCE: 100_000}, {"exposure_years": 1.0, SOURCE: True}],
    )
    assert "row 1" in detail


async def _residual_on(database, blob_store, workspace_id, actor, base_id: UUID) -> UUID:
    """A residual GLM offset from `base_id` (FR-116), fitted on the residual book, which
    carries `SOURCE` (every row 100000, the first band) as well as its own `resid_flag`."""
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _residual_version(database, blob_store, workspace_id, actor, dataset_id)
    resid_flag = await _factor(
        database, workspace_id, actor, dataset_id, "resid_flag", "resid_flag"
    )
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    async with database.session() as session:
        base = await session.get(ModelRow, base_id)
    assert base is not None
    residual_id, job = await _residual_row(
        database, blob_store, workspace_id, actor,
        _residual_spec(
            version_id, resid_flag, split, ref=f"model:{base.model_family_slug}@{base.version}"
        ),
    )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    return residual_id  # type: ignore[return-value]


@pytest.mark.req("FR-87", "FR-116")
async def test_a_boolean_among_numbers_in_the_offset_models_banded_source_is_refused(
    database, blob_store, workspace_id
) -> None:
    """A model offset (FR-116): the offset is the source model's linear predictor over these
    rows, and the source reads `SOURCE` through a column Banding. One Boolean among numbers
    there is refused before the frame is built, naming the column and the row."""
    actor, base_id = await _fitted_banded_glm(database, blob_store, workspace_id)
    residual_id = await _residual_on(database, blob_store, workspace_id, actor, base_id)
    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=actor, model_id=residual_id,
                rows=[
                    {"exposure_years": 1.0, "resid_flag": 0.0, SOURCE: 100_000},
                    {"exposure_years": 1.0, "resid_flag": 1.0, SOURCE: True},
                ],
                blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"
    assert refused.value.status_code == 409
    assert SOURCE in detail
    assert "row 1" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None


@pytest.mark.req("FR-87", "FR-116")
async def test_an_offset_model_reading_no_number_scores_beside_a_boolean_it_does_not_read(
    database, blob_store, workspace_id
) -> None:
    """The source model reads `SOURCE` as a number; the residual model reads `resid_flag`. A
    Boolean column neither reads, beside numbers in both, scores: only a column a model takes
    as a number is read for a Boolean, so the widened pre-read refuses nothing else."""
    actor, base_id = await _fitted_banded_glm(database, blob_store, workspace_id)
    residual_id = await _residual_on(database, blob_store, workspace_id, actor, base_id)
    async with database.session() as session:
        prediction = await service.predict_rows(
            session, workspace_id=workspace_id, actor=actor, model_id=residual_id,
            rows=[
                {"exposure_years": 1.0, "resid_flag": 0.0, SOURCE: 100_000, "note": True},
                {"exposure_years": 1.0, "resid_flag": 1.0, SOURCE: 200_000, "note": False},
            ],
            blob_store=blob_store,
        )
    low, high = prediction.rows
    assert low.expected > 0
    assert high.expected > 0


#: The identity Factor over `SOURCE` that each arm below fits as a number: a GLM slope term, a
#: GBM feature with no encoding map, an EBM feature with numeric bins.
AMOUNT = "amount"


async def _fitted_on_the_amount(database, blob_store, workspace_id, spec_of):
    """A model fitted through the real Job on one identity Factor over `SOURCE`."""
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(database, blob_store, workspace_id, actor, dataset_id)
    amount = await _factor(database, workspace_id, actor, dataset_id, AMOUNT, SOURCE)
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    async with database.unit_of_work() as session:
        row, _ = await model_service.reserve_model(
            session, workspace_id=workspace_id, actor=actor,
            spec=spec_of(version_id, (amount,), split_ref=split),
        )
        model_id: UUID = row.id
        job = await job_service.submit(
            session,
            JobKind.MODEL_FIT,
            {"workspace_id": str(workspace_id), "actor": actor.model_dump(mode="json"),
             "model_id": str(model_id)},
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    return actor, model_id


@pytest.mark.req("FR-87")
@pytest.mark.parametrize("arm", ["glm-slope", "gbm-feature", "ebm-numeric-bins"])
async def test_a_boolean_among_numbers_in_a_numeric_feature_is_refused_naming_its_row(
    database, blob_store, workspace_id, arm: str
) -> None:
    """Rows `[number, True]` become an integer column once they are a table, where the
    reader's own dtype check cannot see the Boolean: the rows are read first, on each arm."""
    spec_of = {"glm-slope": _spec, "gbm-feature": _gbm_spec, "ebm-numeric-bins": _ebm_spec}[arm]
    actor, model_id = await _fitted_on_the_amount(database, blob_store, workspace_id, spec_of)
    rows = [{"exposure_years": 1.0, SOURCE: 100_000}, {"exposure_years": 1.0, SOURCE: True}]
    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=actor, model_id=model_id,
                rows=rows, blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.status_code == 409
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"
    assert SOURCE in detail
    assert f"'{AMOUNT}'" in detail
    assert "row 1" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None
