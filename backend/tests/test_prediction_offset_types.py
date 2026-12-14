"""An offset column carries a number: a Boolean offset value is refused at prediction.

The rows of a prediction request are records of any JSON value, so a Boolean can reach the
model's offset column. It is refused with the offset's own code, naming the column and never
the value.
"""

from __future__ import annotations

import re

import pytest
from backend.tests.test_prediction import _fitted_glm

from app.errors import PlatformError
from app.platform import prediction as service


@pytest.mark.req("FR-121")
async def test_a_boolean_offset_value_is_refused_at_predict(
    database, blob_store, workspace_id
) -> None:
    actor, model_id = await _fitted_glm(database, blob_store, workspace_id)

    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=actor, model_id=model_id,
                rows=[{"exposure_years": True, "area": "urban"}], blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.code == "MODEL_OFFSET_MISSING"
    assert refused.value.status_code == 409
    assert "exposure_years" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None


@pytest.mark.req("FR-121")
async def test_a_boolean_among_numeric_offset_values_is_refused_naming_its_row(
    database, blob_store, workspace_id
) -> None:
    """One Boolean among numbers: the column's type no longer shows it once a frame is built, so
    the rows are refused before the frame is built, naming the column and the row index."""
    actor, model_id = await _fitted_glm(database, blob_store, workspace_id)

    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=actor, model_id=model_id,
                rows=[
                    {"exposure_years": 1.0, "area": "urban"},
                    {"exposure_years": True, "area": "rural"},
                ],
                blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.code == "MODEL_OFFSET_MISSING"
    assert refused.value.status_code == 409
    assert "exposure_years" in detail
    assert "row 1" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None
