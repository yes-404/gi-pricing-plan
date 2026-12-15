"""A `bool` input mapped onto a number its pinned model reads is refused at save (FR-227, FR-240).

The save runs the type check compile runs, so the refusal comes when the algorithm is
written, not first at compile. It names the step, the graph name, the model and its input,
never a value (NFR-499).
"""

from __future__ import annotations

import pytest
from backend.tests.test_model_jobs_gbm import _gbm_spec
from backend.tests.test_prediction_numeric_source_types import (
    AMOUNT,
    _fitted_banded_glm,
    _fitted_on_the_amount,
)
from backend.tests.test_rating_algorithms import valid_algorithm

from app.db.models import ModelRow
from app.errors import PlatformError
from app.platform import rating_algorithms as service

#: The banded Factor `_fitted_banded_glm` fits on; a model input the GLM reads as a number.
BANDED = "amount-band"


def _algorithm(model_ref: str, contract_field: dict) -> dict:
    """`valid_algorithm` with one more declared input, `on_cover`, mapped onto `BANDED`."""
    body = valid_algorithm()
    body["slug"] = "numeric-input-types"
    body["input_contract"].append({"name": "on_cover", "nullable": False, **contract_field})
    body["steps"].insert(0, {
        "step_id": "s_in_cover", "type": "input", "label": "On cover",
        "input_name": "on_cover", "on_missing": "error", "produces": "on_cover",
    })
    for step in body["steps"]:
        if step["type"] == "model_call":
            step["model_ref"] = model_ref
            step["feature_map"] = {"on_cover": BANDED}
            step["consumes"] = ["on_cover"]
    return body


async def _model_ref(database, blob_store, workspace_id):
    actor, model_id = await _fitted_banded_glm(database, blob_store, workspace_id)
    async with database.session() as session:
        fitted = await session.get(ModelRow, model_id)
    assert fitted is not None
    return actor, f"model:{fitted.model_family_slug}@{fitted.version}"


@pytest.mark.req("FR-227")
async def test_a_bool_input_mapped_onto_a_banded_factor_is_refused_at_save(
    database, blob_store, workspace_id
) -> None:
    actor, ref = await _model_ref(database, blob_store, workspace_id)
    with pytest.raises(PlatformError) as refused:
        await service.create_algorithm(
            database, workspace_id, actor, _algorithm(ref, {"type": "bool"})
        )
    assert refused.value.code == "RATING_TYPE_MISMATCH"
    assert refused.value.status_code == 422
    detail = refused.value.detail or ""
    for named in ("s_rp", "on_cover", BANDED, ref):
        assert named in detail


@pytest.mark.req("FR-227")
async def test_an_int_input_mapped_onto_a_banded_factor_still_saves(
    database, blob_store, workspace_id
) -> None:
    actor, ref = await _model_ref(database, blob_store, workspace_id)
    row = await service.create_algorithm(
        database, workspace_id, actor,
        _algorithm(ref, {"type": "int", "min": 0, "max": 1_000_000}),
    )
    assert row.slug == "numeric-input-types"


@pytest.mark.req("FR-227", "FR-240")
async def test_a_bool_input_mapped_onto_a_gbm_numeric_feature_is_refused_at_save(
    database, blob_store, workspace_id
) -> None:
    """The same check on a GBM pin: an identity Factor fitted as a number has no encoding map."""
    actor, model_id = await _fitted_on_the_amount(database, blob_store, workspace_id, _gbm_spec)
    async with database.session() as session:
        fitted = await session.get(ModelRow, model_id)
    assert fitted is not None
    ref = f"model:{fitted.model_family_slug}@{fitted.version}"
    body = _algorithm(ref, {"type": "bool"})
    for step in body["steps"]:
        if step["type"] == "model_call":
            step["feature_map"] = {"on_cover": AMOUNT}
    with pytest.raises(PlatformError) as refused:
        await service.create_algorithm(database, workspace_id, actor, body)
    assert refused.value.code == "RATING_TYPE_MISMATCH"
    assert refused.value.status_code == 422
    detail = refused.value.detail or ""
    for named in ("s_rp", "on_cover", AMOUNT, ref):
        assert named in detail
