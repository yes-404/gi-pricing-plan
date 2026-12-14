"""A fit's offset and weight columns carry numbers: a Boolean column is refused at the fit.

Each arm refuses a Boolean offset or weight column by its type, with the code it already
uses for an offset or a weight it cannot use, naming the column.
"""

from __future__ import annotations

import polars as pl
import pytest
import test_ebm
import test_gbm
import test_glm

from model_schema.modelling import OffsetSpec, WeightSpec
from pricing_core.modelling.ebm import EbmFitError, fit_ebm
from pricing_core.modelling.gbm import GbmFitError, fit_gbm
from pricing_core.modelling.glm import GlmFitError, fit_glm

AREA = [test_glm._factor("area", "area")]


@pytest.mark.req("FR-121")
@pytest.mark.parametrize(
    ("kind", "code"),
    [("log_column", "OFFSET_REQUIRED_FOR_FREQUENCY"), ("column", "MODEL_OFFSET_MISSING")],
)
def test_a_boolean_offset_column_is_refused_at_glm_fit(kind: str, code: str) -> None:
    data = test_glm._frequency_data(2_000).with_columns(pl.lit(True).alias("exposure_years"))
    spec = test_glm._spec(offset=OffsetSpec(kind=kind, column="exposure_years"))
    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, spec, AREA)
    assert refused.value.code == code
    assert "exposure_years" in str(refused.value)


@pytest.mark.req("FR-121", "FR-126")
@pytest.mark.parametrize("backend", test_gbm.BACKENDS)
def test_a_boolean_offset_column_is_refused_at_gbm_fit(backend: str) -> None:
    data = test_gbm._frequency_data().with_columns(pl.lit(True).alias("exposure_years"))
    with pytest.raises(GbmFitError) as refused:
        fit_gbm(data, test_gbm._spec(backend), test_gbm.FACTORS)
    assert refused.value.code == "OFFSET_REQUIRED_FOR_FREQUENCY"
    assert "exposure_years" in str(refused.value)


@pytest.mark.req("FR-111")
def test_a_boolean_weight_column_is_refused_at_glm_fit() -> None:
    data = test_glm._frequency_data(2_000).with_columns(
        (pl.int_range(pl.len()) % 2 == 0).alias("claim_weight")
    )
    spec = test_glm._spec(weight=WeightSpec(kind="column", column="claim_weight"))
    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, spec, AREA)
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "claim_weight" in str(refused.value)


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", test_gbm.BACKENDS)
def test_a_boolean_weight_column_is_refused_at_gbm_fit(backend: str) -> None:
    book = test_gbm._zero_weight_book(500).with_columns(
        (pl.col("claim_count") > 0).alias("claim_count")
    )
    with pytest.raises(GbmFitError) as refused:
        fit_gbm(book, test_gbm._zero_weight_spec(backend), test_gbm.FACTORS)
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "claim_count" in str(refused.value)


@pytest.mark.req("FR-111")
def test_a_boolean_weight_column_is_refused_at_ebm_fit() -> None:
    book = test_ebm._zero_weight_book(300).with_columns(
        (pl.int_range(pl.len()) % 2 == 0).alias("n_claims")
    )
    with pytest.raises(EbmFitError) as refused:
        fit_ebm(
            book, test_ebm._spec(weight=test_ebm.CLAIM_WEIGHT), test_ebm.FACTORS,
            bandings=test_ebm.BANDINGS,
        )
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "n_claims" in str(refused.value)
