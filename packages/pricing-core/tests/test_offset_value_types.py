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
from test_rating_glm_model_call import MODEL_REF, algorithm_payload, compiled_bundle, glm_world

from model_schema.modelling import OffsetSpec
from model_schema.refs import ArtifactRef
from model_schema.scoring import QuoteContext, QuoteContextOptions
from pricing_core.modelling.gbm import GbmFitError, fit_gbm, predict_gbm
from pricing_core.modelling.predict import PredictionError, predict_glm
from pricing_core.rating import compile as compile_module
from pricing_core.rating.runtime import load_bundle
from pricing_core.rating.score import score_batch, score_one


def _names_the_value(text: str) -> bool:
    return re.search(r"(?<![\w.-])true(?![\w.])", text, re.IGNORECASE) is not None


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


@pytest.mark.req("FR-111")
async def test_a_declared_bool_exposure_is_refused_at_a_glm_log_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Bundle compiled before the compile check (FR-239), whose `bool` exposure that check
    now refuses: what is tested is the refusal at score, at the GLM log offset."""
    # stored-bundle case (FR-239): compiled before the compile check; the compile refusal is held by
    # test_numeric_source_types.py::
    #     test_a_bool_input_mapped_to_the_offset_column_is_refused_at_compile
    monkeypatch.setattr(
        compile_module, "check_model_call_input_types", lambda *_a, **_k: None, raising=False
    )
    algorithm = algorithm_payload()
    algorithm["input_contract"][2] = {"name": "exposure_years", "type": "bool", "nullable": False}
    compiled = load_bundle(await compiled_bundle(glm_world(), algorithm))
    ctx = _quote({"driver_age": 25, "region": "N1", "exposure_years": True})
    with pytest.raises(ValueError, match=r"MODEL_CALL_FAILED.*MODEL_OFFSET_MISSING") as caught:
        await score_one(compiled, ctx)
    # The rating runtime passes on the code and the model, never the model's own text (NFR-499).
    assert MODEL_REF in str(caught.value)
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


@pytest.mark.req("FR-111")
def test_a_boolean_offset_column_with_a_null_is_refused_at_glm_prediction() -> None:
    """A Boolean column that also carries a null is still Boolean: refused by its type."""
    world = glm_world()
    frame = pl.DataFrame([
        {"driver_age": 25, "region": "N1", "exposure_years": True},
        {"driver_age": 45, "region": "S2", "exposure_years": None},
    ])
    assert frame.schema["exposure_years"] == pl.Boolean
    with pytest.raises(PredictionError) as refused:
        predict_glm(
            world.fit, frame, world.factors, world.spec,
            bandings={b.id: b for b in world.bandings},
            groupings={g.id: g for g in world.groupings},
        )
    assert refused.value.code == "MODEL_OFFSET_MISSING"
    assert "exposure_years" in str(refused.value)
    assert not _names_the_value(str(refused.value))


@pytest.mark.req("FR-126")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_boolean_column_offset_is_refused_at_gbm_scoring(backend: str) -> None:
    """`kind="column"` adds the column as it stands, so a Boolean column is refused there too."""
    data = _frequency_data()
    spec = _spec(backend, offset=OffsetSpec(kind="column", column="exposure_years"))
    fit = fit_gbm(data, spec, FACTORS)
    scoring = data.head(20).with_columns(pl.lit(False).alias("exposure_years"))
    with pytest.raises(GbmFitError) as refused:
        predict_gbm(fit.result, fit.booster_bytes, scoring)
    assert refused.value.code == "OFFSET_NOT_RECONSTRUCTABLE"
    assert "exposure_years" in str(refused.value)
    assert not re.search(r"(?<![\w.-])false(?![\w.])", str(refused.value), re.IGNORECASE)


@pytest.mark.req("FR-213")
@pytest.mark.parametrize(
    ("name", "wording"), [("driver_age", "must be int"), ("exposure_years", "must be numeric")]
)
async def test_a_boolean_for_a_declared_number_is_refused_by_the_input_contract(
    name: str, wording: str
) -> None:
    """Python's `bool` is an `int`; the contract refuses it for `int` and `decimal` alike."""
    compiled = load_bundle(await compiled_bundle(glm_world(), algorithm_payload()))
    inputs: dict[str, object] = {"driver_age": 25, "region": "N1", "exposure_years": 1.0}
    inputs[name] = True
    with pytest.raises(ValueError, match="INPUT_CONTRACT_VIOLATION") as refused:
        await score_one(compiled, _quote(inputs))
    assert wording in str(refused.value)


@pytest.mark.req("FR-111", "FR-253")
async def test_a_typed_boolean_exposure_column_is_refused_on_every_batch_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Bundle compiled before the compile check (FR-239), whose `bool` exposure that check
    now refuses: what is tested is the refusal at score. A batch reads a typed dataset column,
    not request rows: each row reaches the model as a one-row frame whose column is Boolean,
    refused by the offset's own type check."""
    # stored-bundle case (FR-239): compiled before the compile check; the compile refusal is held by
    # test_numeric_source_types.py::
    #     test_a_bool_input_mapped_to_the_offset_column_is_refused_at_compile
    monkeypatch.setattr(
        compile_module, "check_model_call_input_types", lambda *_a, **_k: None, raising=False
    )
    algorithm = algorithm_payload()
    algorithm["input_contract"][2] = {"name": "exposure_years", "type": "bool", "nullable": False}
    compiled = load_bundle(await compiled_bundle(glm_world(), algorithm))
    frame = pl.DataFrame({
        "quote_id": ["Q0", "Q1"],
        "purpose": ["new_business", "new_business"],
        "effective_date": ["2026-11-16", "2026-11-16"],
        "rating_version_ref": ["rating_version:glm-golden@1"] * 2,
        "driver_age": [25, 45],
        "region": ["N1", "S2"],
        "exposure_years": [True, False],
    })
    assert frame.schema["exposure_years"] == pl.Boolean
    rows = score_batch(compiled, frame.lazy()).collect().to_dicts()
    assert [r["outcome"] for r in rows] == ["error", "error"]
    for row in rows:
        assert row["error_code"] == "MODEL_CALL_FAILED"
        assert "MODEL_OFFSET_MISSING" in row["error_message"]
        assert not _names_the_value(row["error_message"])


@pytest.mark.req("FR-213")
async def test_an_input_step_naming_an_undeclared_input_is_refused_at_compile() -> None:
    """Every value an `input` step produces is checked by the input contract, so a step may
    only name a declared input: an undeclared one would reach the model unchecked."""
    algorithm = algorithm_payload()
    algorithm["input_contract"] = [
        field for field in algorithm["input_contract"] if field["name"] != "exposure_years"
    ]
    # The refusal is a ValidationIssue, whose message is a literal that names no name
    # (NFR-499, #1712 S7c): the code is asserted here, the step at save in
    # backend/tests/test_issue_refusal_errors.py.
    with pytest.raises(ValueError, match=r"^RATING_GRAPH_UNRESOLVED_REF: "):
        await compiled_bundle(glm_world(), algorithm)
