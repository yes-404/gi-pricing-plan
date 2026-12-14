"""A Factor that reads a number reads a number: spec validation reports a banded Factor whose
source column the Dataset Version records as Boolean, before any fit is queued (FR-87, FR-153).

The book is the parquet one `test_model_spec_offset_types` uploads, whose recorded schema it
checks: `on_cover` is recorded as `Boolean`. An identity Factor over the same column is not
reported, because whether the fit takes it as numeric is known only after the fit.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest
from backend.tests.test_data_jobs import _seed_dataset_and_rules
from backend.tests.test_model_jobs import _actuary, _factor, _spec
from backend.tests.test_model_spec_offset_types import _parquet_version
from backend.tests.test_model_specs import _validate

from app.platform import modelling as model_service
from app.platform import transformations as transform_service
from model_schema import Banding, BandingMethod, Factor, FactorType, SpecProblemKind

SOURCE = "on_cover"


async def _banded_factor(database, workspace_id, actor, dataset_id):
    async with database.unit_of_work() as session:
        banding = await transform_service.create_banding(
            session, workspace_id=workspace_id, actor=actor,
            banding=Banding(
                id=uuid4(), slug=f"cover-{uuid4().hex[-6:]}", dataset_id=dataset_id,
                version=1, column=SOURCE, method=BandingMethod.MANUAL,
                boundaries=(0.0, 0.5, 1.0), labels=("b0", "b1"),
            ),
        )
        banding_id = banding.id
    async with database.unit_of_work() as session:
        factor = await model_service.create_factor(
            session, workspace_id=workspace_id, actor=actor,
            factor=Factor(
                id=uuid4(), slug="cover-band", dataset_id=dataset_id, version=1,
                type=FactorType.BANDING, source_columns=(SOURCE,), banding_id=banding_id,
            ),
        )
        return factor.id


async def _unresolvable(database, blob_store, workspace_id, *, banded: bool):
    actor = await _actuary(database, workspace_id)
    dataset_id = await _seed_dataset_and_rules(database, blob_store, workspace_id, actor)
    version_id = await _parquet_version(database, blob_store, workspace_id, actor, dataset_id)
    factor_id = (
        await _banded_factor(database, workspace_id, actor, dataset_id)
        if banded
        else await _factor(database, workspace_id, actor, dataset_id, "cover-flag", SOURCE)
    )
    result = await _validate(database, workspace_id, actor, _spec(version_id, (factor_id,)))
    return [p for p in result.problems if p.kind is SpecProblemKind.FACTOR_UNRESOLVABLE]


@pytest.mark.req("FR-87", "FR-153")
async def test_a_banded_factor_over_a_boolean_column_is_reported_before_a_fit(
    database, blob_store, workspace_id
) -> None:
    reported = await _unresolvable(database, blob_store, workspace_id, banded=True)
    assert [p.subject for p in reported] == ["cover-band"]
    assert SOURCE in reported[0].message
    assert "Boolean" in reported[0].message
    assert re.search(r"(?<![\w.-])(true|false)(?![\w.])", reported[0].message, re.I) is None


@pytest.mark.req("FR-153")
async def test_an_identity_factor_over_the_same_boolean_column_is_not_reported(
    database, blob_store, workspace_id
) -> None:
    """The control: an identity Factor over a Boolean column fits as categorical."""
    assert await _unresolvable(database, blob_store, workspace_id, banded=False) == []
