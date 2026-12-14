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
    _spec,
    _split,
    _validated_version,
)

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
    assert SOURCE in detail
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
