"""A value that a Factor reads as a number is a number (FR-87).

Four readers read a Factor's source as a number: a Banding's source, a GLM slope term, a GBM
numeric feature and an EBM numeric feature. A Boolean column at any of them is refused at fit
and at scoring, and the refusal names the Factor and the column, never a value (NFR-499). A
Boolean identity Factor stays categorical. At compile, a `bool` producer mapped onto a model
input that takes a number is refused (FR-240).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import polars as pl
import pytest
import test_ebm
import test_gbm
from test_rating_glm_model_call import (
    DATASET,
    MODEL_REF,
    GlmResolver,
    GlmWorld,
    _book,
    algorithm_payload,
    compiled_bundle,
    glm_world,
    version,
)
from test_rating_runtime import _FakeResolver
from test_rating_runtime import _version as runtime_version

from model_schema import (
    BandingMethod,
    BandingProposal,
    Factor,
    FactorType,
    GlmSpec,
    OffsetSpec,
)
from model_schema.refs import ArtifactRef
from model_schema.scoring import QuoteContext, QuoteContextOptions
from pricing_core.modelling import fit_glm
from pricing_core.modelling.bandings import apply_banding, propose_banding
from pricing_core.modelling.ebm import fit_ebm
from pricing_core.modelling.errors import FactorResolutionError
from pricing_core.modelling.gbm import fit_gbm, predict_gbm
from pricing_core.modelling.predict import predict_ebm, predict_glm, predict_glm_row
from pricing_core.rating import compile as compile_module
from pricing_core.rating.compile import compile_bundle
from pricing_core.rating.runtime import load_bundle
from pricing_core.rating.score import score_batch, score_one

#: The first band starts at 0, so a Boolean taken as a number lands in a band rather than out
#: of range, and a refusal can only be the one under test.
FROM_ZERO = (0.0, 38.0, 58.0, 100.0)
TWO_FROM_ZERO = {"boundaries": (0.0, 0.5, 100.0), "labels": ("b0", "b1")}


def _names_a_boolean(column: str) -> str:
    return rf"(?is)({re.escape(column)}.*boolean|boolean.*{re.escape(column)})"


def _carries_no_value(text: str) -> bool:
    return re.search(r"(?<![\w.-])(true|false)(?![\w.])", text, re.IGNORECASE) is None


def _quote(inputs: dict[str, object]) -> QuoteContext:
    return QuoteContext.model_validate({
        "purpose": "new_business",
        "quoted_at": datetime(2026, 11, 15, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None),
        "effective_date": "2026-11-16",
        "inputs": inputs,
        "options": QuoteContextOptions(
            rating_version_ref=ArtifactRef(type="rating_version", slug="glm-golden", version=1)
        ),
    })


def _maps(world: GlmWorld) -> dict[str, Any]:
    return {
        "bandings": {b.id: b for b in world.bandings},
        "groupings": {g.id: g for g in world.groupings},
    }


def _score_glm(world: GlmWorld, row: dict[str, Any], path: str) -> object:
    """Score one row through the frame path or the one-row path."""
    if path == "frame":
        frame = pl.DataFrame([row])
        return predict_glm(world.fit, frame, world.factors, world.spec, **_maps(world))
    return predict_glm_row(world.fit, row, world.factors, world.spec, **_maps(world))


# --- A Banding's source -------------------------------------------------------------------


@pytest.mark.req("FR-87")
def test_a_boolean_banded_source_is_refused_at_glm_fit() -> None:
    """Two bands that a Boolean taken as a number fills, so the fit cannot fail on a
    one-level Factor instead."""
    world = glm_world()
    banding = world.bandings[0].model_copy(update=TWO_FROM_ZERO)
    book = _book().with_columns((pl.col("driver_age") > 40).alias("driver_age"))
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("driver_age")) as refused:
        fit_glm(
            book, world.spec, list(world.factors),
            bandings={banding.id: banding},
            groupings={g.id: g for g in world.groupings},
        )
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


@pytest.mark.req("FR-87")
@pytest.mark.parametrize("path", ["frame", "row"])
def test_a_boolean_banded_source_is_refused_at_glm_scoring(path: str) -> None:
    world = glm_world(boundaries=FROM_ZERO)
    row = {"driver_age": True, "region": "N1", "exposure_years": 1.0}
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("driver_age")) as refused:
        _score_glm(world, row, path)
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


@pytest.mark.req("FR-87")
@pytest.mark.parametrize("backend", test_gbm.BACKENDS)
def test_a_boolean_banded_source_is_refused_at_gbm_fit(backend: str) -> None:
    banding = test_gbm.LICENCE_BANDING.model_copy(update=TWO_FROM_ZERO)
    banded = test_gbm._factor(
        "licence_band", "licence_years", type=FactorType.BANDING, banding_id=banding.id
    )
    data = test_gbm._licence_data().with_columns(
        (pl.col("licence_years") > 10).alias("licence_years")
    )
    spec = test_gbm._spec(backend, factors=(banded.id,))
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("licence_years")) as refused:
        fit_gbm(data, spec, [banded], bandings={banding.id: banding})
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


@pytest.mark.req("FR-87")
def test_a_boolean_banded_source_is_refused_at_ebm_fit() -> None:
    banding = test_ebm.AGE_BANDING.model_copy(update=TWO_FROM_ZERO)
    factors = [
        test_ebm.FACTORS[0], test_ebm.FACTORS[1],
        test_ebm.FACTORS[2].model_copy(update={"banding_id": banding.id}),
    ]
    data = test_ebm._book().with_columns((pl.col("age") > 40).alias("age"))
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("age")) as refused:
        fit_ebm(data, test_ebm._spec(), factors, bandings={banding.id: banding})
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


@pytest.mark.req("FR-87")
def test_a_banding_is_not_proposed_over_a_boolean_column() -> None:
    frame = _book(2_000).with_columns((pl.col("driver_age") > 40).alias("driver_age"))
    proposal = BandingProposal(
        dataset_version_id=uuid4(), column="driver_age",
        method=BandingMethod.EQUAL_WIDTH, n_bands=2,
    )
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("driver_age")) as refused:
        propose_banding(frame, proposal, dataset_id=DATASET, slug="flag-bands")
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


@pytest.mark.req("FR-87")
@pytest.mark.parametrize("dtype", [pl.Int64, pl.Float64, pl.String])
def test_a_number_or_numeric_text_bands_as_before(dtype: pl.DataType) -> None:
    """The control: an integer, a float and a numeric text source band exactly as before."""
    banding = glm_world().bandings[0]
    series = pl.Series("driver_age", [18, 40, 70]).cast(dtype)
    assert apply_banding(series, banding).to_list() == ["b0", "b1", "b2"]


# --- A GLM slope term ---------------------------------------------------------------------


def _slope_world() -> GlmWorld:
    """A GLM on an identity Factor over an integer column: its fit is one slope term."""
    age = Factor(
        id=uuid4(), slug="age", dataset_id=DATASET, version=1,
        type=FactorType.IDENTITY, source_columns=("driver_age",),
    )
    spec = GlmSpec(
        model_family_slug="motor-freq-glm", dataset_version_id=DATASET,
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=(age.id,), family="poisson", link="log",
    )
    book = _book().with_columns(pl.col("driver_age").cast(pl.Int64))
    return GlmWorld(spec, fit_glm(book, spec, [age]).result, (age,), (), ())


@pytest.mark.req("FR-87")
@pytest.mark.parametrize("path", ["frame", "row"])
def test_a_boolean_numeric_term_is_refused_at_glm_scoring(path: str) -> None:
    world = _slope_world()
    assert any(c.term == "age" for c in world.fit.coefficients)
    row = {"driver_age": True, "exposure_years": 1.0}
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("driver_age")) as refused:
        _score_glm(world, row, path)
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


# --- A GBM numeric feature ----------------------------------------------------------------


@pytest.mark.req("FR-87")
@pytest.mark.parametrize("backend", test_gbm.BACKENDS)
@pytest.mark.parametrize("with_factors", [False, True])
def test_a_boolean_numeric_feature_is_refused_at_gbm_scoring(
    backend: str, with_factors: bool
) -> None:
    """`driv_age` is a numeric identity Factor of the GBM. Scored with and without the
    model's Factors: both paths reach the same encoder."""
    data = test_gbm._frequency_data()
    fit = fit_gbm(data, test_gbm._spec(backend), test_gbm.FACTORS)
    scoring = data.head(20).with_columns(pl.lit(True).alias("driv_age"))
    factors = test_gbm.FACTORS if with_factors else []
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("driv_age")) as refused:
        predict_gbm(fit.result, fit.booster_bytes, scoring, factors)
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


# --- An EBM numeric feature ---------------------------------------------------------------


@pytest.mark.req("FR-87")
def test_a_boolean_numeric_feature_is_refused_at_ebm_scoring() -> None:
    data = test_ebm._book()
    fit = fit_ebm(data, test_ebm._spec(), test_ebm.FACTORS, bandings=test_ebm.BANDINGS)
    scoring = data.head(20).with_columns(pl.lit(True).alias("speed"))
    with pytest.raises(FactorResolutionError, match=_names_a_boolean("speed")) as refused:
        predict_ebm(fit, scoring, test_ebm.FACTORS, bandings=test_ebm.BANDINGS)
    assert _carries_no_value(str(refused.value))
    assert refused.value.code == "FACTOR_RESOLUTION_FAILED"


# --- A Boolean identity Factor stays categorical ------------------------------------------


@pytest.mark.req("FR-87", "FR-131")
def test_a_boolean_identity_factor_still_fits_as_categorical_in_a_glm() -> None:
    flag = Factor(
        id=uuid4(), slug="older", dataset_id=DATASET, version=1,
        type=FactorType.IDENTITY, source_columns=("older",),
    )
    spec = GlmSpec(
        model_family_slug="motor-freq-glm", dataset_version_id=DATASET,
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=(flag.id,), family="poisson", link="log",
    )
    book = _book().with_columns((pl.col("driver_age") > 40).alias("older"))
    fit = fit_glm(book, spec, [flag]).result
    # One dummy for the non-base level; which level is the base is `largest_exposure`'s
    # choice (`02` §4.1), not this test's subject.
    (term,) = {c.term for c in fit.coefficients} - {"intercept"}
    assert term in {"older[true]", "older[false]"}
    assert len(predict_glm(fit, book.head(5), [flag], spec)) == 5


@pytest.mark.req("FR-87", "FR-131")
@pytest.mark.parametrize("backend", test_gbm.BACKENDS)
def test_a_boolean_identity_factor_still_fits_as_categorical_in_a_gbm(backend: str) -> None:
    data = test_gbm._frequency_data().with_columns(
        (pl.col("driv_age") > 40).alias("driv_age")
    )
    fit = fit_gbm(data, test_gbm._spec(backend), test_gbm.FACTORS)
    assert set(fit.result.categorical_maps["driv_age"]) == {"false", "true"}
    assert predict_gbm(fit.result, fit.booster_bytes, data.head(5), []).len() == 5


@pytest.mark.req("FR-87", "FR-131")
def test_a_boolean_identity_factor_still_fits_as_categorical_in_an_ebm() -> None:
    data = test_ebm._book().with_columns((pl.col("speed") > 60).alias("speed"))
    fit = fit_ebm(data, test_ebm._spec(), test_ebm.FACTORS, bandings=test_ebm.BANDINGS)
    bins = dict(zip(fit.feature_order, fit.bins, strict=True))["speed"]
    assert set(getattr(bins, "levels", ())) == {"false", "true"}
    assert len(predict_ebm(fit, data.head(5), test_ebm.FACTORS, bandings=test_ebm.BANDINGS)) == 5


# --- The door at compile ------------------------------------------------------------------

DOOR = r"(?s)^RATING_TYPE_MISMATCH: .*s_risk"


@pytest.mark.req("FR-240")
async def test_a_declared_bool_input_feeding_a_banded_factor_is_refused() -> None:
    algorithm = algorithm_payload()
    algorithm["input_contract"][0] = {"name": "driver_age", "type": "bool", "nullable": False}
    with pytest.raises(ValueError, match=DOOR + r".*driver_age.*bool") as refused:
        await compiled_bundle(glm_world(boundaries=FROM_ZERO), algorithm)
    assert _carries_no_value(str(refused.value))


@pytest.mark.req("FR-240")
async def test_a_bool_input_mapped_to_a_numeric_term_is_refused_at_compile() -> None:
    algorithm = algorithm_payload(
        feature_map={"driver_age": "age", "exposure_years": "exposure_years"}
    )
    algorithm["input_contract"][0] = {"name": "driver_age", "type": "bool", "nullable": False}
    with pytest.raises(ValueError, match=DOOR + r".*driver_age.*bool"):
        await compiled_bundle(_slope_world(), algorithm)


@pytest.mark.req("FR-240")
async def test_a_bool_input_mapped_to_a_numeric_gbm_feature_is_refused_at_compile() -> None:
    resolver = _FakeResolver()
    algorithm = resolver._payloads["rating_algorithm:motor-runtime-test@1"]
    algorithm["input_contract"][0] = {"name": "driver_age", "type": "bool", "nullable": False}
    with pytest.raises(ValueError, match=DOOR + r".*driver_age.*bool"):
        await compile_bundle(runtime_version(), resolver)


@pytest.mark.req("FR-240")
async def test_a_bool_input_mapped_to_the_offset_column_is_refused_at_compile() -> None:
    algorithm = algorithm_payload()
    algorithm["input_contract"][2] = {
        "name": "exposure_years", "type": "bool", "nullable": False
    }
    with pytest.raises(ValueError, match=DOOR + r".*exposure_years.*bool"):
        await compiled_bundle(glm_world(), algorithm)


@pytest.mark.req("FR-240")
async def test_a_bool_expression_result_mapped_to_a_banded_factor_is_refused_at_compile(
) -> None:
    algorithm = algorithm_payload(
        feature_map={"older": "age_band", "region": "region_group",
                     "exposure_years": "exposure_years"}
    )
    call = next(s for s in algorithm["steps"] if s["type"] == "model_call")
    call["consumes"] = ["older", "region", "exposure_years"]
    algorithm["steps"].insert(3, {
        "step_id": "s_older", "type": "expression", "label": "Older",
        "expr": "driver_age > 40", "result_type": "bool",
        "consumes": ["driver_age"], "produces": "older",
    })
    with pytest.raises(ValueError, match=DOOR + r".*older.*bool"):
        await compiled_bundle(glm_world(boundaries=FROM_ZERO), algorithm)


@pytest.mark.req("FR-240", "FR-131")
async def test_a_bool_input_feeding_a_boolean_fitted_identity_factor_still_compiles_and_prices(
) -> None:
    """The control: a Boolean-fitted identity Factor is categorical, so a `bool` input
    feeding it compiles and prices as before."""
    flag = Factor(
        id=uuid4(), slug="older", dataset_id=DATASET, version=1,
        type=FactorType.IDENTITY, source_columns=("older",),
    )
    spec = GlmSpec(
        model_family_slug="motor-freq-glm", dataset_version_id=DATASET,
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=(flag.id,), family="poisson", link="log",
    )
    book = _book().with_columns((pl.col("driver_age") > 40).alias("older"))
    world = GlmWorld(spec, fit_glm(book, spec, [flag]).result, (flag,), (), ())
    algorithm = algorithm_payload(
        feature_map={"older": "older", "exposure_years": "exposure_years"}
    )
    algorithm["input_contract"][0] = {"name": "older", "type": "bool", "nullable": False}
    algorithm["steps"][0].update({"input_name": "older", "produces": "older"})
    call = next(s for s in algorithm["steps"] if s["type"] == "model_call")
    call["consumes"] = ["older", "region", "exposure_years"]
    compiled = load_bundle(await compiled_bundle(world, algorithm))
    out = await score_one(compiled, _quote({"older": True, "region": "N1", "exposure_years": 1}))
    assert out is not None


@pytest.mark.req("FR-87", "FR-239")
async def test_a_bundle_compiled_without_the_type_check_refuses_a_boolean_at_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bundle compiled before the door existed keeps its bytes; the reader refuses the
    Boolean when the quote is scored."""
    monkeypatch.setattr(
        compile_module, "check_model_call_input_types", lambda *_a, **_k: None, raising=False
    )
    algorithm = algorithm_payload()
    algorithm["input_contract"][0] = {"name": "driver_age", "type": "bool", "nullable": False}
    compiled = load_bundle(await compiled_bundle(glm_world(boundaries=FROM_ZERO), algorithm))
    quote = _quote({"driver_age": True, "region": "N1", "exposure_years": 1.0})
    with pytest.raises(ValueError, match=r"MODEL_CALL_FAILED.*FACTOR_RESOLUTION_FAILED") as caught:
        await score_one(compiled, quote)
    assert MODEL_REF in str(caught.value)
    assert _carries_no_value(str(caught.value))


@pytest.mark.req("FR-87", "FR-240")
async def test_an_analysis_recompile_skips_the_type_check_and_the_quote_is_refused_at_score(
) -> None:
    """A recompile for analysis of a stored version (attribution, dislocation) passes both
    analysis flags: the version compiles, and each quote reading a Boolean is refused by the
    reader. A compile that stores a Bundle keeps the check on and refuses the version."""
    algorithm = algorithm_payload()
    algorithm["input_contract"][0] = {"name": "driver_age", "type": "bool", "nullable": False}
    world = glm_world(boundaries=FROM_ZERO)
    with pytest.raises(ValueError, match=DOOR + r".*driver_age.*bool"):
        await compile_bundle(version(MODEL_REF), GlmResolver(world, algorithm, MODEL_REF))
    bundle = await compile_bundle(
        version(MODEL_REF),
        GlmResolver(world, algorithm, MODEL_REF),
        check_loss_treatment=False,
        check_input_types=False,
    )
    compiled = load_bundle(bundle)
    quote = _quote({"driver_age": True, "region": "N1", "exposure_years": 1.0})
    with pytest.raises(ValueError, match=r"MODEL_CALL_FAILED.*FACTOR_RESOLUTION_FAILED") as caught:
        await score_one(compiled, quote)
    assert MODEL_REF in str(caught.value)
    assert _carries_no_value(str(caught.value))


@pytest.mark.req("FR-87", "FR-253")
async def test_a_boolean_through_an_undeclared_input_is_refused_at_score_on_both_routes() -> None:
    """The runtime check does not depend on the input's declaration: an `input` step whose key
    the input contract does not declare feeds a banded Factor's source, and a Boolean there is
    refused when the quote is scored, on `score_one` and on `score_batch`."""
    algorithm = algorithm_payload()
    algorithm["input_contract"] = [
        f for f in algorithm["input_contract"] if f["name"] != "driver_age"
    ]
    compiled = load_bundle(await compiled_bundle(glm_world(boundaries=FROM_ZERO), algorithm))
    quote = _quote({"driver_age": True, "region": "N1", "exposure_years": 1.0})
    with pytest.raises(ValueError, match=r"MODEL_CALL_FAILED.*FACTOR_RESOLUTION_FAILED") as caught:
        await score_one(compiled, quote)
    assert MODEL_REF in str(caught.value)
    assert _carries_no_value(str(caught.value))
    frame = pl.DataFrame({
        "quote_id": ["Q0", "Q1"],
        "purpose": ["new_business", "new_business"],
        "effective_date": ["2026-11-16", "2026-11-16"],
        "rating_version_ref": ["rating_version:glm-golden@1"] * 2,
        "driver_age": [True, False],
        "region": ["N1", "S2"],
        "exposure_years": [1.0, 1.0],
    })
    assert frame.schema["driver_age"] == pl.Boolean
    scored = score_batch(compiled, frame.lazy()).collect().to_dicts()
    assert [row["outcome"] for row in scored] == ["error", "error"]
    for row in scored:
        assert row["error_code"] == "MODEL_CALL_FAILED"
        assert "FACTOR_RESOLUTION_FAILED" in row["error_message"]
        assert _carries_no_value(row["error_message"])
