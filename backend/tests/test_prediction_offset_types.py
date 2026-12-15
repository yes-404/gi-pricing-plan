"""An offset column carries a number: a Boolean offset value is refused at prediction.

The rows of a prediction request are records of any JSON value, so a Boolean can reach the
model's offset column. It is refused with the offset's own code, naming the column and never
the value.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest
from backend.tests.test_prediction import _fitted_glm, _fitted_residual_pair

from app.errors import PlatformError
from app.platform import prediction as service
from model_schema import GbmFunctionRef, GbmSpec, GlmSpec, OffsetSpec, SplitRef


@pytest.mark.req("FR-111")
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


@pytest.mark.req("FR-111")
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


@pytest.mark.req("FR-116", "FR-111")
async def test_a_boolean_among_numbers_in_the_offset_models_column_is_refused_naming_its_row(
    database, blob_store, workspace_id
) -> None:
    """A model offset (FR-116): the offset is the source model's linear predictor, which reads the
    source's own `log_column` exposure from these rows. One Boolean among numbers there is refused
    before the frame is built, with the source's offset code, naming the column and the row."""
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)

    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=pair.actor,
                model_id=pair.residual_id,
                rows=[
                    {"exposure_years": 1.0, "area": "urban", "resid_flag": 0.0},
                    {"exposure_years": True, "area": "rural", "resid_flag": 1.0},
                ],
                blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.code == "MODEL_OFFSET_MISSING"
    assert refused.value.status_code == 409
    assert "exposure_years" in detail
    assert "row 1" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None


def _gbm_spec(kind: str) -> GbmSpec:
    return GbmSpec(
        model_type="xgboost", model_family_slug="freq-gbm", dataset_version_id=uuid4(),
        split_ref=SplitRef(split_artifact_id=uuid4()), response_column="claim_count",
        offset=OffsetSpec(kind=kind, column="exposure_years"),
        objective=GbmFunctionRef(kind="builtin", name="count:poisson"),
        categorical_handling="native", hyperparameters={}, early_stopping=None, factors=(),
    )


def _glm_spec(kind: str) -> GlmSpec:
    return GlmSpec(
        model_family_slug="freq-glm", dataset_version_id=uuid4(), response_column="claim_count",
        offset=OffsetSpec(kind=kind, column="exposure_years"), factors=(),
        family="poisson", link="log",
    )


@pytest.mark.req("FR-111", "FR-121")
@pytest.mark.parametrize(
    ("spec", "code"),
    [
        pytest.param(_glm_spec("column"), "MODEL_OFFSET_MISSING", id="glm-column"),
        pytest.param(_gbm_spec("log_column"), "OFFSET_REQUIRED_FOR_FREQUENCY", id="gbm-log"),
        pytest.param(_gbm_spec("column"), "OFFSET_NOT_RECONSTRUCTABLE", id="gbm-column"),
    ],
)
def test_the_row_pre_check_refuses_a_boolean_with_the_offset_readers_code(
    spec: GlmSpec | GbmSpec, code: str
) -> None:
    """The pre-check `predict_rows` runs before the frame, for each arm and offset kind: the
    code is the one that model's own offset reader gives a Boolean column, the detail names the
    column and the row, never the value. A row without a Boolean passes."""
    rows = [{"exposure_years": 0.5}, {"exposure_years": False}]
    with pytest.raises(PlatformError) as refused:
        service._refuse_booleans(rows, service._offset_checks(spec))
    detail = refused.value.detail or ""
    assert refused.value.code == code
    assert refused.value.status_code == 409
    assert "exposure_years" in detail
    assert "row 1" in detail
    assert re.search(r"(?<![\w.-])false(?![\w.])", detail, re.IGNORECASE) is None
    service._refuse_booleans(rows[:1], service._offset_checks(spec))


@pytest.mark.req("FR-111", "NFR-499")
@pytest.mark.parametrize(
    "spec",
    [
        pytest.param(_glm_spec("column"), id="glm-column"),
        pytest.param(_gbm_spec("log_column"), id="gbm-log"),
    ],
)
def test_the_row_pre_check_skips_a_row_that_is_not_a_mapping(spec: GlmSpec | GbmSpec) -> None:
    """A row that is not a mapping is skipped, not read: the frame that follows answers it."""
    rows = ["urban", None, 3, [0.5], {"exposure_years": 0.5}]
    service._refuse_booleans(rows, service._offset_checks(spec))  # type: ignore[arg-type]


@pytest.mark.req("FR-111")
@pytest.mark.parametrize(
    ("rows", "index"),
    [
        pytest.param(
            [
                None,
                {"exposure_years": True, "area": "urban"},
                {"exposure_years": 0.5, "area": "rural"},
            ],
            1,
            id="null-row-first",
        ),
        pytest.param(
            [
                {"exposure_years": True, "area": "urban"},
                {"exposure_years": 0.5, "area": "rural"},
                None,
            ],
            0,
            id="null-row-last",
        ),
    ],
)
async def test_a_boolean_offset_beside_a_null_row_is_refused_naming_its_row(
    database, blob_store, workspace_id, rows: list[object], index: int
) -> None:
    """A null row is not a mapping and is skipped, and every mapping row is still read, in
    either order: the Boolean is refused naming its own row."""
    actor, model_id = await _fitted_glm(database, blob_store, workspace_id)

    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await service.predict_rows(
                session, workspace_id=workspace_id, actor=actor, model_id=model_id,
                rows=rows,  # type: ignore[arg-type]
                blob_store=blob_store,
            )
    detail = refused.value.detail or ""
    assert refused.value.code == "MODEL_OFFSET_MISSING"
    assert refused.value.status_code == 409
    assert f"row {index}" in detail
    assert re.search(r"(?<![\w.-])true(?![\w.])", detail, re.IGNORECASE) is None
