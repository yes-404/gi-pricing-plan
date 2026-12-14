"""An offset column carries a number: a Boolean value is refused where the offset is read.

Each test sends a Boolean in the offset column and expects the refusal the offset already
has for a value it cannot use, naming the column and never the value.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import polars as pl
import pytest
from test_gbm import BACKENDS, FACTORS, _frequency_data, _spec
from test_rating_glm_model_call import algorithm_payload, compiled_bundle, glm_world

from model_schema.refs import ArtifactRef
from model_schema.scoring import QuoteContext, QuoteContextOptions
from pricing_core.modelling.gbm import GbmFitError, fit_gbm, predict_gbm
from pricing_core.rating.runtime import load_bundle
from pricing_core.rating.score import score_one


def _names_the_value(text: str) -> bool:
    return re.search(r"(?<![\w.-])true(?![\w.])", text, re.IGNORECASE) is not None


@pytest.mark.req("FR-121")
async def test_a_declared_bool_exposure_is_refused_at_a_glm_log_offset() -> None:
    algorithm = algorithm_payload()
    algorithm["input_contract"][2] = {"name": "exposure_years", "type": "bool", "nullable": False}
    compiled = load_bundle(await compiled_bundle(glm_world(), algorithm))
    ctx = QuoteContext.model_validate({
        "purpose": "new_business",
        "quoted_at": datetime(2026, 11, 15, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None),
        "effective_date": "2026-11-16",
        "inputs": {"driver_age": 25, "region": "N1", "exposure_years": True},
        "options": QuoteContextOptions(
            rating_version_ref=ArtifactRef(type="rating_version", slug="glm-golden", version=1)
        ),
    })
    with pytest.raises(ValueError, match=r"MODEL_CALL_FAILED.*MODEL_OFFSET_MISSING") as caught:
        await score_one(compiled, ctx)
    assert "exposure_years" in str(caught.value)
    assert not _names_the_value(str(caught.value))


@pytest.mark.req("FR-121", "FR-126")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_boolean_offset_column_is_refused_at_gbm_scoring(backend: str) -> None:
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend), FACTORS)
    scoring = data.head(20).with_columns(pl.lit(True).alias("exposure_years"))
    with pytest.raises(GbmFitError) as refused:
        predict_gbm(fit.result, fit.booster_bytes, scoring)
    assert refused.value.code == "OFFSET_REQUIRED_FOR_FREQUENCY"
    assert "exposure_years" in str(refused.value)
    assert not _names_the_value(str(refused.value))
