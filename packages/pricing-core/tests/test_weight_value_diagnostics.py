"""A Boolean weight column outside a fit: a backtest, a fit's diagnostics, a comparison (FR-111).

A fit refuses a Boolean weight column (`require_usable_weights`). The entry points that measure
an accepted model on other rows read the same declared column, and a cast would turn True into
weight 1 and False into weight 0, so the False rows would be dropped as weight-0 rows and the
figures recorded. Each refuses with `DECLARED_WEIGHT_INVALID` instead, and the message names the
column, never a value. The column here is all True: the case a cast prices with no visible change.
"""

from __future__ import annotations

from uuid import uuid4

import numpy as np
import polars as pl
import pytest

from model_schema import (
    Factor,
    FactorType,
    GlmSpec,
    OffsetSpec,
    SplitRef,
    WeightSpec,
    new_uuid7,
)
from pricing_core.modelling import backtest_model, compute_diagnostics, fit_glm
from pricing_core.modelling.comparison import ComparisonCandidate, compare_models
from pricing_core.modelling.errors import ModellingError
from pricing_core.modelling.predict import PredictionError

CODE = "DECLARED_WEIGHT_INVALID"
SPLIT = SplitRef(split_artifact_id=new_uuid7(), train_part="train", holdout_part="test")


def _book(n: int = 3000, seed: int = 20261214) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    area = rng.choice(["a", "b", "c"], size=n)
    exposure = rng.uniform(0.5, 1.5, size=n)
    return pl.DataFrame({
        "area": area,
        "exposure_years": exposure,
        "claim_count": rng.poisson(0.1 * exposure).astype(float),
        "w": np.ones(n),
    })


def _fitted(slug: str = "freq") -> tuple[object, GlmSpec, list[Factor]]:
    factors = [Factor(
        id=uuid4(), slug="area", dataset_id=uuid4(), version=1,
        type=FactorType.IDENTITY, source_columns=("area",),
    )]
    spec = GlmSpec(
        model_family_slug=slug, dataset_version_id=uuid4(), response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        weight=WeightSpec(kind="column", column="w"),
        factors=tuple(f.id for f in factors), family="poisson", split_ref=SPLIT,
    )
    return fit_glm(_book(), spec, factors).result, spec, factors


def _boolean_weights() -> pl.DataFrame:
    frame = _book(seed=7).with_columns(pl.lit(True).alias("w"))
    assert frame.schema["w"] == pl.Boolean
    return frame


def _value_free(message: str) -> None:
    assert "'w'" in message
    assert "True" not in message
    assert "False" not in message


@pytest.mark.req("FR-111", "FR-187")
def test_a_backtest_refuses_a_boolean_weight_column() -> None:
    fit, spec, factors = _fitted()
    with pytest.raises(PredictionError) as refused:
        backtest_model(
            fit, spec, factors, _boolean_weights(),
            model_ref="model:freq@1", dataset_version_ref="dataset_version:later@2",
            fitted_on_ref="dataset_version:motor@1",
        )
    assert refused.value.code == CODE
    _value_free(str(refused.value))


@pytest.mark.req("FR-111")
def test_a_fits_diagnostics_refuse_a_boolean_weight_column_in_the_holdout() -> None:
    fit, spec, factors = _fitted()
    with pytest.raises(PredictionError) as refused:
        compute_diagnostics(
            fit, spec, factors, train=_book(), holdout=_boolean_weights(), type_iii=False
        )
    assert refused.value.code == CODE
    _value_free(str(refused.value))


@pytest.mark.req("FR-111", "FR-184")
def test_a_comparison_refuses_a_boolean_weight_column_in_the_holdout() -> None:
    candidates = []
    for ref, slug in (("model:freq@1", "freq"), ("model:freq-b@1", "freq-b")):
        fit, spec, factors = _fitted(slug)
        candidates.append(
            ComparisonCandidate(ref=ref, fit=fit, spec=spec, factors=tuple(factors))
        )
    with pytest.raises(ModellingError) as refused:
        compare_models(candidates, _boolean_weights())
    assert refused.value.code == CODE
    _value_free(str(refused.value))
