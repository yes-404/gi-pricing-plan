"""A Boolean offset value on the rating routes: one quote (`score_one`) and a batch (`score_batch`).

Each route reaches the model through the compiled bundle's model call, one quote at a time, so
the value arrives as a one-row frame whose offset column is Boolean, and the offset reader of
that model refuses it by its type: a GLM's `column` offset, a GLM whose offset is another model
(the source model's own exposure column), and a GBM on both offset kinds. The input contract
declares the exposure `bool`, the one way a Boolean passes it (FR-213). The message names the
code and the model, never the value (NFR-499).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import polars as pl
import pytest
import xgboost as xgb
from test_rating_glm_model_call import (
    MODEL_REF,
    GlmWorld,
    _OffsetResolver,
    algorithm_payload,
    compiled_bundle,
    glm_world,
    version,
)
from test_rating_runtime import _gbm_model_payload

from model_schema.modelling import OffsetSpec
from model_schema.rating import RatingVersion
from model_schema.refs import ArtifactRef
from model_schema.scoring import QuoteContext, QuoteContextOptions
from pricing_core.rating import compile as compile_module
from pricing_core.rating.compile import Bundle, ResolvedArtifact, compile_bundle
from pricing_core.rating.runtime import load_bundle
from pricing_core.rating.score import score_batch, score_one

RESIDUAL_REF = "model:motor-resid@1"
GBM_REF = "model:motor-freq-gbm@1"
BOOL_EXPOSURE = {"name": "exposure_years", "type": "bool", "nullable": False}


def _names_the_value(text: str) -> bool:
    return re.search(r"(?<![\w.-])(true|false)(?![\w.])", text, re.IGNORECASE) is not None


def _quote(slug: str, inputs: dict[str, object]) -> QuoteContext:
    return QuoteContext.model_validate({
        "purpose": "new_business",
        "quoted_at": datetime(2026, 11, 15, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None),
        "effective_date": "2026-11-16",
        "inputs": inputs,
        "options": QuoteContextOptions(
            rating_version_ref=ArtifactRef(type="rating_version", slug=slug, version=1)
        ),
    })


def _batch(slug: str, inputs: dict[str, list[Any]]) -> pl.DataFrame:
    frame = pl.DataFrame({
        "quote_id": ["Q0", "Q1"],
        "purpose": ["new_business", "new_business"],
        "effective_date": ["2026-11-16", "2026-11-16"],
        "rating_version_ref": [f"rating_version:{slug}@1"] * 2,
        **inputs,
    })
    assert frame.schema["exposure_years"] == pl.Boolean
    return frame


async def _refused_on_both_routes(
    bundle: Bundle, slug: str, quote: dict[str, object], rows: dict[str, list[Any]], code: str,
    model_ref: str,
) -> None:
    compiled = load_bundle(bundle)
    with pytest.raises(ValueError, match=rf"MODEL_CALL_FAILED.*{code}") as caught:
        await score_one(compiled, _quote(slug, quote))
    assert model_ref in str(caught.value)
    assert not _names_the_value(str(caught.value))
    scored = score_batch(compiled, _batch(slug, rows).lazy()).collect().to_dicts()
    assert [r["outcome"] for r in scored] == ["error", "error"]
    for row in scored:
        assert row["error_code"] == "MODEL_CALL_FAILED"
        assert code in row["error_message"]
        assert not _names_the_value(row["error_message"])


def _bool_algorithm(model_ref: str = MODEL_REF) -> dict[str, Any]:
    algorithm = algorithm_payload(model_ref=model_ref)
    algorithm["input_contract"][2] = BOOL_EXPOSURE
    return algorithm


_GLM_QUOTE: dict[str, object] = {"driver_age": 25, "region": "N1", "exposure_years": True}
_GLM_ROWS: dict[str, list[Any]] = {
    "driver_age": [25, 45], "region": ["N1", "S2"], "exposure_years": [True, False],
}


@pytest.mark.req("FR-111", "FR-253")
async def test_a_boolean_exposure_is_refused_at_a_glm_column_offset_on_both_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Bundle compiled before the compile check (FR-239), whose `bool` exposure that check
    now refuses: what is tested is the refusal at score, on both routes."""
    # stored-bundle case (FR-239): compiled before the compile check; the compile refusal is held by
    # test_numeric_source_types.py::
    #     test_a_bool_input_mapped_to_the_offset_column_is_refused_at_compile
    monkeypatch.setattr(
        compile_module, "check_model_call_input_types", lambda *_a, **_k: None, raising=False
    )
    base = glm_world()
    world = GlmWorld(
        base.spec.model_copy(update={"offset": OffsetSpec(kind="column", column="exposure_years")}),
        base.fit, base.factors, base.bandings, base.groupings,
    )
    bundle = await compiled_bundle(world, _bool_algorithm())
    await _refused_on_both_routes(
        bundle, "glm-golden", _GLM_QUOTE, _GLM_ROWS, "MODEL_OFFSET_MISSING", MODEL_REF
    )


@pytest.mark.req("FR-116", "FR-111", "FR-253")
async def test_a_boolean_exposure_is_refused_in_a_model_offsets_source_on_both_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The residual GLM's offset is the base model's linear predictor, which reads the base's own
    `log_column` exposure from the same quote. A Bundle compiled before the compile check
    (FR-239), whose `bool` exposure that check now refuses: what is tested is the refusal at
    score."""
    # stored-bundle case (FR-239): compiled before the compile check; the compile refusal is held by
    # test_numeric_source_types.py::
    #     test_a_bool_input_mapped_to_the_offset_column_is_refused_at_compile
    monkeypatch.setattr(
        compile_module, "check_model_call_input_types", lambda *_a, **_k: None, raising=False
    )
    base = glm_world()
    residual = GlmWorld(
        base.spec.model_copy(update={
            "model_family_slug": "motor-resid",
            "offset": OffsetSpec(kind="model", offset_model_ref=MODEL_REF),
        }),
        base.fit, base.factors, base.bandings, base.groupings,
    )

    class _Resolver(_OffsetResolver):
        async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
            if ref.type == "rating_algorithm":
                return ResolvedArtifact(
                    status="no_maturity_concept", payload=_bool_algorithm(RESIDUAL_REF)
                )
            return await super().resolve(ref)

    bundle = await compile_bundle(version(RESIDUAL_REF), _Resolver(base, residual))
    await _refused_on_both_routes(
        bundle, "glm-golden", _GLM_QUOTE, _GLM_ROWS, "MODEL_OFFSET_MISSING", RESIDUAL_REF
    )


def _gbm_booster() -> bytes:
    x = [[20.0], [30.0], [40.0], [50.0], [60.0]]
    y = [0.1, 0.12, 0.15, 0.18, 0.2]
    dtrain = xgb.DMatrix(x, label=y, feature_names=["age_years"])
    booster = xgb.train({"objective": "reg:squarederror", "max_depth": 2}, dtrain, 3)
    return bytes(booster.save_raw(raw_format="json"))


def _gbm_algorithm() -> dict[str, Any]:
    return {
        "slug": "gbm-offset", "version": 1,
        "input_contract": [
            {"name": "driver_age", "type": "int", "nullable": False, "min": 17, "max": 99},
            BOOL_EXPOSURE,
        ],
        "outputs": [{"name": "risk_out", "type": "decimal", "required": True}],
        "steps": [
            {"step_id": "s_age", "type": "input", "label": "Age", "input_name": "driver_age",
             "on_missing": "error", "produces": "driver_age"},
            {"step_id": "s_exp", "type": "input", "label": "Exposure",
             "input_name": "exposure_years", "on_missing": "error",
             "produces": "exposure_years"},
            {"step_id": "s_risk", "type": "model_call", "label": "Risk", "model_ref": GBM_REF,
             "mode": "exact",
             "feature_map": {"driver_age": "age_years", "exposure_years": "exposure_years"},
             "consumes": ["driver_age", "exposure_years"], "produces": ["risk"],
             "result_type": "decimal"},
            {"step_id": "s_out", "type": "output", "label": "Risk", "output_name": "risk_out",
             "rounding": {"mode": "half_even", "dp": 6}, "consumes": ["risk"]},
        ],
        "sub_graphs": [],
    }


def _gbm_version() -> RatingVersion:
    return RatingVersion.model_validate({
        "id": "00000000-0000-0000-0000-000000000001",
        "workspace_id": "00000000-0000-0000-0000-000000000002", "slug": "gbm-offset",
        "version": 1, "status": "draft",
        "dataset_version_id": "00000000-0000-0000-0000-000000000003", "model_ref": GBM_REF,
        "created_at": "2026-12-14T12:00:00Z",
        "created_by": "00000000-0000-0000-0000-000000000004",
        "updated_at": "2026-12-14T12:00:00Z", "algorithm_ref": "rating_algorithm:gbm-offset@1",
        "pins": {"rate_tables": [], "models": [GBM_REF], "reference_tables": [],
                 "custom_objectives": []},
        "model_reference_mode": "exact",
    })


class _GbmResolver:
    def __init__(self, kind: str) -> None:
        payload = _gbm_model_payload(_gbm_booster())
        payload["fit_result"]["base_margin"] = {"kind": kind, "column": "exposure_years"}
        self._payload = payload

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if ref.type == "rating_algorithm":
            return ResolvedArtifact(status="no_maturity_concept", payload=_gbm_algorithm())
        assert str(ref) == GBM_REF, ref
        return ResolvedArtifact(status="approved", payload=self._payload)


@pytest.mark.req("FR-121", "FR-126", "FR-253")
@pytest.mark.parametrize(
    ("kind", "code"),
    [("log_column", "OFFSET_REQUIRED_FOR_FREQUENCY"), ("column", "OFFSET_NOT_RECONSTRUCTABLE")],
)
async def test_a_boolean_exposure_is_refused_at_a_gbm_offset_on_both_routes(
    kind: str, code: str
) -> None:
    bundle = await compile_bundle(_gbm_version(), _GbmResolver(kind))
    await _refused_on_both_routes(
        bundle, "gbm-offset", {"driver_age": 25, "exposure_years": True},
        {"driver_age": [25, 45], "exposure_years": [True, False]}, code, GBM_REF,
    )


@pytest.mark.req("FR-240", "FR-116")
async def test_a_bool_input_reaching_only_the_offset_models_offset_column_is_refused_at_compile(
) -> None:
    """The residual GLM reads no exposure itself: its offset is the base model's linear
    predictor, which reads the base's own `log_column` exposure. Compile steps into the offset
    model's inputs, so a `bool` exposure is refused there, naming the step's model."""
    base = glm_world()
    residual = GlmWorld(
        base.spec.model_copy(update={
            "model_family_slug": "motor-resid",
            "offset": OffsetSpec(kind="model", offset_model_ref=MODEL_REF),
        }),
        base.fit, base.factors, base.bandings, base.groupings,
    )

    class _Resolver(_OffsetResolver):
        async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
            if ref.type == "rating_algorithm":
                return ResolvedArtifact(
                    status="no_maturity_concept", payload=_bool_algorithm(RESIDUAL_REF)
                )
            return await super().resolve(ref)

    with pytest.raises(ValueError, match=r"(?s)^RATING_TYPE_MISMATCH: .*exposure_years.*bool"
                       ) as refused:
        await compile_bundle(version(RESIDUAL_REF), _Resolver(base, residual))
    assert RESIDUAL_REF in str(refused.value)
    assert not _names_the_value(str(refused.value))
