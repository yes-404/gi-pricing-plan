"""FD-1458 (PL-1464): a GLM `model_call` scores — the value is `predict_glm` on the quote's row.

Compile carries a pinned GLM's Factors, Bandings and Groupings inside the Bundle
(FR-239, NFR-491); the runtime rebuilds them once per loaded bundle and calls `predict_glm`
per quote (FR-222, FR-193). A `model_call`'s value is an exact number, never rounded at the
step (DP-4, option (B), item 15): only an `output` step rounds (FR-226).

The module also exports the fixture builders (`glm_world`, `GlmResolver`) that
`test_rating_runtime.py` and `test_rating_score.py` re-use, so a GLM is built one way.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import uuid4

import numpy as np
import polars as pl
import pytest

from model_schema import (
    Banding,
    BandingMethod,
    Coefficient,
    Factor,
    FactorType,
    GlmFitResult,
    GlmSpec,
    Grouping,
    GroupingMethod,
    Model,
    ModelStatus,
    OffsetSpec,
    UnseenLevelBehaviour,
)
from model_schema.rating import GroupingAncestry, RatingAlgorithm, RatingVersion
from model_schema.refs import ArtifactRef
from pricing_core.modelling import fit_glm
from pricing_core.modelling.predict import predict_glm
from pricing_core.rating.compile import (
    Bundle,
    ResolvedArtifact,
    bundle_hash,
    compile_bundle,
    validate_algorithm,
)
from pricing_core.rating.runtime import MODEL_CALL_ERROR_KEY, load_bundle
from pricing_core.rating.score import score_one
from pricing_core.safe_error import CodedError

DATASET = uuid4()
MODEL_REF = "model:motor-freq-glm@1"


@dataclass(frozen=True)
class GlmWorld:
    """A real fitted GLM and everything `predict_glm` needs to score it."""

    spec: GlmSpec
    fit: GlmFitResult
    factors: tuple[Factor, ...]
    bandings: tuple[Banding, ...]
    groupings: tuple[Grouping, ...]

    def model_payload(self) -> dict[str, Any]:
        # `model_construct`: the real validator wants diagnostics for an approved Model, which
        # a scoring fixture neither has nor reads; the dump is otherwise the real shape.
        model = Model.model_construct(
            id=uuid4(), model_family_slug=self.spec.model_family_slug, version=1,
            status=ModelStatus.APPROVED, spec=self.spec, spec_hash="0" * 64,
            fit_result=self.fit, dataset_version_id=DATASET,
        )
        return model.model_dump(mode="json")

    def frame(self, **row: Any) -> pl.DataFrame:
        return pl.DataFrame([row])

    def predict(self, **row: Any) -> float:
        return float(
            predict_glm(
                self.fit, self.frame(**row), self.factors, self.spec,
                bandings={b.id: b for b in self.bandings},
                groupings={g.id: g for g in self.groupings},
            )[0]
        )


def _book(n: int = 6_000, seed: int = 20261010) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.integers(18, 78, n).astype(float)
    exposure = rng.uniform(0.5, 1.0, n)
    region = rng.choice(["N1", "N2", "S1", "S2"], n)
    base = np.where(age < 38, 0.10, np.where(age < 58, 0.075, 0.05))
    base = base * np.where(np.isin(region, ["N1", "N2"]), 1.0, 1.4)
    return pl.DataFrame(
        {
            "driver_age": age,
            "region": region,
            "exposure_years": exposure,
            "claim_count": rng.poisson(base * exposure).astype(float),
            "severity_minor": rng.gamma(20.0, 75.0 * (1 + base * 4), n),
        }
    )


def glm_world(*, boundaries: tuple[float, ...] = (18.0, 38.0, 58.0, 78.0)) -> GlmWorld:
    """One banded numeric Factor, one grouped categorical Factor, a `log_column` offset."""
    banding = Banding(
        id=uuid4(), slug="age-steps", dataset_id=DATASET, version=1, column="driver_age",
        method=BandingMethod.MANUAL, boundaries=boundaries,
        labels=tuple(f"b{i}" for i in range(len(boundaries) - 1)),
    )
    grouping = Grouping(
        id=uuid4(), slug="region-ns", dataset_id=DATASET, version=1, column="region",
        method=GroupingMethod.MANUAL,
        mapping={"N1": "NORTH", "N2": "NORTH", "S1": "SOUTH", "S2": "SOUTH"},
        unseen_level_behaviour=UnseenLevelBehaviour.ERROR,
    )
    age = Factor(
        id=uuid4(), slug="age_band", dataset_id=DATASET, version=1, type=FactorType.BANDING,
        source_columns=("driver_age",), banding_id=banding.id,
    )
    region = Factor(
        id=uuid4(), slug="region_group", dataset_id=DATASET, version=1,
        type=FactorType.GROUPING, source_columns=("region",), grouping_id=grouping.id,
    )
    spec = GlmSpec(
        model_family_slug="motor-freq-glm", dataset_version_id=DATASET,
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=(age.id, region.id), family="poisson", link="log",
    )
    fit = fit_glm(
        _book(), spec, [age, region],
        bandings={banding.id: banding}, groupings={grouping.id: grouping},
    )
    return GlmWorld(spec, fit.result, (age, region), (banding,), (grouping,))


def age_glm(*, offset: OffsetSpec | None = None) -> GlmWorld:
    """The smallest real GLM: one banded Factor, slug `age_years`. With no offset it is a
    gamma severity model on the money-minor scale; with one, a Poisson frequency model.
    `test_rating_runtime.py` and `test_rating_score.py` serve it where they used to serve an
    unscoreable stub."""
    banding = Banding(
        id=uuid4(), slug="age-steps", dataset_id=DATASET, version=1, column="driver_age",
        method=BandingMethod.MANUAL, boundaries=(17.0, 38.0, 58.0, 100.0),
        labels=("17-37", "38-57", "58+"),
    )
    age = Factor(
        id=uuid4(), slug="age_years", dataset_id=DATASET, version=1, type=FactorType.BANDING,
        source_columns=("driver_age",), banding_id=banding.id,
    )
    spec = GlmSpec(
        model_family_slug="motor-freq-glm", dataset_version_id=DATASET,
        response_column="claim_count" if offset else "severity_minor",
        offset=offset or OffsetSpec(), factors=(age.id,),
        family="poisson" if offset else "gamma", link="log",
    )
    fit = fit_glm(_book(), spec, [age], bandings={banding.id: banding})
    return GlmWorld(spec, fit.result, (age,), (banding,), ())


#: The graph's input names are not the Factor slugs: `feature_map` maps a graph name to the
#: Model's own vocabulary — a Factor slug, or the offset column (DP-2 (b)).
FEATURE_MAP = {
    "driver_age": "age_band", "region": "region_group", "exposure_years": "exposure_years",
}


def algorithm_payload(
    *,
    feature_map: dict[str, str] | None = None,
    result_type: str | None = "decimal",
    model_ref: str = MODEL_REF,
) -> dict[str, Any]:
    call: dict[str, Any] = {
        "step_id": "s_risk", "type": "model_call", "label": "Risk", "model_ref": model_ref,
        "mode": "exact", "feature_map": FEATURE_MAP if feature_map is None else feature_map,
        "consumes": ["driver_age", "region", "exposure_years"], "produces": ["risk"],
    }
    if result_type is not None:
        call["result_type"] = result_type
    return {
        "slug": "glm-golden", "version": 1,
        "input_contract": [
            {"name": "driver_age", "type": "int", "nullable": False, "min": 17, "max": 99},
            {"name": "region", "type": "enum", "domain": ["N1", "N2", "S1", "S2"],
             "nullable": False},
            {"name": "exposure_years", "type": "decimal", "nullable": False},
        ],
        "outputs": [{"name": "risk_out", "type": "decimal", "required": True}],
        "steps": [
            {"step_id": "s_age", "type": "input", "label": "Age", "input_name": "driver_age",
             "on_missing": "error", "produces": "driver_age"},
            {"step_id": "s_reg", "type": "input", "label": "Region", "input_name": "region",
             "on_missing": "error", "produces": "region"},
            {"step_id": "s_exp", "type": "input", "label": "Exposure",
             "input_name": "exposure_years", "on_missing": "error",
             "produces": "exposure_years"},
            call,
            {"step_id": "s_out", "type": "output", "label": "Risk", "output_name": "risk_out",
             "rounding": {"mode": "half_even", "dp": 6}, "consumes": ["risk"]},
        ],
        "sub_graphs": [],
    }


def version(model_ref: str = MODEL_REF) -> RatingVersion:
    return RatingVersion.model_validate({
        "id": str(uuid4()), "workspace_id": str(uuid4()), "slug": "glm-golden", "version": 1,
        "status": "draft", "dataset_version_id": str(uuid4()), "model_ref": model_ref,
        "created_at": "2026-10-10T12:00:00Z", "created_by": str(uuid4()),
        "updated_at": "2026-10-10T12:00:00Z",
        "algorithm_ref": "rating_algorithm:glm-golden@1",
        "pins": {"rate_tables": [], "models": [model_ref], "reference_tables": [],
                 "custom_objectives": []},
        "model_reference_mode": "exact",
    })


class GlmResolver:
    """Serves a GLM and, as the backend resolver does, its Factors, Bandings and Groupings."""

    def __init__(
        self, world: GlmWorld, algorithm: dict[str, Any] | None = None, model_ref: str = MODEL_REF
    ) -> None:
        self._world = world
        self._model_ref = model_ref
        self._algorithm = (
            algorithm if algorithm is not None else algorithm_payload(model_ref=model_ref)
        )

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if ref.type == "rating_algorithm":
            return ResolvedArtifact(status="no_maturity_concept", payload=self._algorithm)
        assert str(ref) == self._model_ref, ref
        return ResolvedArtifact(
            status="approved", payload=self._world.model_payload(),
            factors=self._world.factors, bandings=self._world.bandings,
            groupings=self._world.groupings,
        )


async def compiled_bundle(
    world: GlmWorld, algorithm: dict[str, Any] | None = None, model_ref: str = MODEL_REF
) -> Bundle:
    return await compile_bundle(
        version(model_ref), GlmResolver(world, algorithm, model_ref)
    )


async def _value(compiled: Any, **row: Any) -> Any:
    out = await compiled.decision.async_evaluate(row)
    return out["result"]


QUOTES = (
    {"driver_age": 25, "region": "N1", "exposure_years": 1.0},
    {"driver_age": 45, "region": "S2", "exposure_years": 0.5},
    {"driver_age": 70, "region": "N2", "exposure_years": 0.75},
)


@pytest.fixture(scope="module")
def world() -> GlmWorld:
    return glm_world()


@pytest.mark.req("FR-222")
@pytest.mark.req("FR-193")
async def test_a_glm_model_call_equals_predict_glm_on_the_same_row(world: GlmWorld) -> None:
    compiled = load_bundle(await compiled_bundle(world))
    for quote in QUOTES:
        result = await _value(compiled, **quote)
        assert MODEL_CALL_ERROR_KEY not in result
        expected = world.predict(
            driver_age=float(quote["driver_age"]), region=quote["region"],
            exposure_years=quote["exposure_years"],
        )
        assert result["risk"] == pytest.approx(expected, rel=1e-12)


@pytest.mark.req("FR-222")
async def test_a_frequency_glm_model_call_returns_its_exact_rate(world: GlmWorld) -> None:
    """A frequency GLM's mean is about 0.07; `round()` at the step would make it 0."""
    compiled = load_bundle(await compiled_bundle(world))
    result = await _value(compiled, **QUOTES[0])
    assert 0.01 < result["risk"] < 1.0


@pytest.mark.req("FR-226")
async def test_a_model_call_equals_predict_glm_at_full_precision(world: GlmWorld) -> None:
    """No quantize and no `round()` at the step, whichever `result_type` it declares (a GLM
    step without one rounds like any other `model_call`: one rule, 2026-10-10 00:44:31).

    **Item 15 is STOPPED / RULED in part (see LG-1587): this 1e-14 assertion is a DRAFT, not
    the item's evidence.** The lead's ruling of 2026-10-10 00:23:38 BST makes the evidence the
    four checks recorded in LG-1587 (bit-exact money downstream, the analytic bound, a
    deterministic pinned engine, the spec grep); this test only documents the carriage.
    **Deviation from item 15's "exact Decimal of the float", reported to the lead.** The
    engine carries a handler's float at 15 significant digits (`0.0588198259273704` for
    `0.058819825927370374`, probed live; a `str` value cannot enter `v * 2`), so no form
    crosses the binding bit-exactly. The assertion is therefore 1e-14 relative: tight enough
    that any rounding to the unit, cent or `dp` would fail it.
    """
    quote = QUOTES[1]
    expected = world.predict(
        driver_age=float(quote["driver_age"]), region=quote["region"],
        exposure_years=quote["exposure_years"],
    )
    assert expected != round(expected, 6)  # the comparison below cannot pass by rounding
    # SL-1563 sweep hit 1 (PL-1562 item 7, ruled 2026-10-17 13:31:51 BST): the `money_minor`
    # iteration fed a `decimal` output, D1, now refused; a `money_minor` output would round.
    algorithm = algorithm_payload(result_type="decimal")
    compiled = load_bundle(await compiled_bundle(world, algorithm))
    assert (await _value(compiled, **quote))["risk"] == pytest.approx(expected, rel=1e-14)


@pytest.mark.req("FR-239")
async def test_a_glm_pin_carries_its_factors_bandings_and_groupings(world: GlmWorld) -> None:
    bundle = await compiled_bundle(world)
    payloads = bundle.resolved_payloads
    for factor in world.factors:
        assert Factor.model_validate(payloads[f"factor:{factor.slug}@{factor.version}"]) == factor
    for banding in world.bandings:
        key = f"banding:{banding.slug}@{banding.version}"
        assert Banding.model_validate(payloads[key]) == banding
    for grouping in world.groupings:
        key = f"grouping:{grouping.slug}@{grouping.version}"
        assert Grouping.model_validate(payloads[key]) == grouping


@pytest.mark.req("FR-239")
async def test_the_bundle_hash_is_reproducible_from_the_pins_and_the_graph(
    world: GlmWorld,
) -> None:
    first = await compiled_bundle(world)
    second = await compiled_bundle(world)
    assert first.content_hash == second.content_hash


@pytest.mark.req("FR-239")
async def test_a_changed_banding_changes_the_bundle_hash() -> None:
    """A re-cut Banding is a new Banding version, hence a new Model version and pin, and
    each Bundle carries only its own `banding:<slug>@<v>` key (item 12)."""
    original = glm_world()
    recut = glm_world(boundaries=(18.0, 30.0, 58.0, 78.0))
    recut_banding = recut.bandings[0].model_copy(update={"version": 2})
    recut = GlmWorld(recut.spec, recut.fit, recut.factors, (recut_banding,), recut.groupings)
    one = await compiled_bundle(original)
    two = await compiled_bundle(recut, model_ref="model:motor-freq-glm@2")
    assert "banding:age-steps@1" in one.resolved_payloads
    assert "banding:age-steps@1" not in two.resolved_payloads
    assert "banding:age-steps@2" in two.resolved_payloads
    assert one.content_hash != two.content_hash


@pytest.mark.req("FR-222")
async def test_the_offset_moves_the_glm_by_exactly_the_exposure(world: GlmWorld) -> None:
    """The offset reaches the model through the step's `feature_map` only (item 14)."""
    compiled = load_bundle(await compiled_bundle(world))
    full = await _value(compiled, driver_age=45, region="S2", exposure_years=1.0)
    half = await _value(compiled, driver_age=45, region="S2", exposure_years=0.5)
    assert math.isclose(
        math.log(full["risk"]) - math.log(half["risk"]),
        math.log(1.0) - math.log(0.5), rel_tol=1e-12,
    )


@pytest.mark.req("FR-255")
async def test_a_glm_whose_offset_is_not_mapped_is_refused_naming_the_offset(
    world: GlmWorld,
) -> None:
    no_offset = {"driver_age": "age_band", "region": "region_group"}
    compiled = load_bundle(await compiled_bundle(world, algorithm_payload(feature_map=no_offset)))
    result = await _value(compiled, **QUOTES[0])
    assert "MODEL_OFFSET_MISSING" in result[MODEL_CALL_ERROR_KEY]


def _offset_world() -> tuple[GlmWorld, GlmWorld]:
    """A source severity-free base model and a residual GLM whose offset is that model."""
    base = glm_world()
    residual_spec = base.spec.model_copy(
        update={
            "model_family_slug": "motor-resid",
            "offset": OffsetSpec(kind="model", offset_model_ref=MODEL_REF),
        }
    )
    return base, GlmWorld(residual_spec, base.fit, base.factors, base.bandings, base.groupings)


@pytest.mark.req("FR-116")
async def test_a_model_offset_glm_scores_with_its_source_model() -> None:
    """DP-3 (a): the source model's fit, spec and inputs travel under its own ref, and its
    linear predictor is the residual model's offset — as `/predict` does it."""
    from pricing_core.modelling.predict import linear_predictor

    base, residual = _offset_world()
    bundle_resolver = _OffsetResolver(base, residual)
    bundle = await compile_bundle(version("model:motor-resid@1"), bundle_resolver)
    assert MODEL_REF in bundle.resolved_payloads  # the source, under its own ref
    compiled = load_bundle(bundle)
    quote = QUOTES[1]
    row = {
        "driver_age": float(quote["driver_age"]), "region": quote["region"],
        "exposure_years": quote["exposure_years"],
    }
    frame = pl.DataFrame([row])
    source_eta = linear_predictor(
        base.fit, frame, base.factors, base.spec,
        bandings={b.id: b for b in base.bandings},
        groupings={g.id: g for g in base.groupings},
    )
    expected = float(
        predict_glm(
            residual.fit, frame, residual.factors, residual.spec, model_offset=source_eta,
            bandings={b.id: b for b in residual.bandings},
            groupings={g.id: g for g in residual.groupings},
        )[0]
    )
    result = await _value(compiled, **quote)
    assert MODEL_CALL_ERROR_KEY not in result
    assert result["risk"] == pytest.approx(expected, rel=1e-14)


class _OffsetResolver:
    def __init__(self, base: GlmWorld, residual: GlmWorld) -> None:
        self._base, self._residual = base, residual

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if ref.type == "rating_algorithm":
            return ResolvedArtifact(
                status="no_maturity_concept",
                payload=algorithm_payload(model_ref="model:motor-resid@1"),
            )
        assert str(ref) == "model:motor-resid@1", ref
        source = ResolvedArtifact(
            status="approved", payload=self._base.model_payload(),
            factors=self._base.factors, bandings=self._base.bandings,
            groupings=self._base.groupings,
        )
        return ResolvedArtifact(
            status="approved", payload=self._residual.model_payload(),
            factors=self._residual.factors, bandings=self._residual.bandings,
            groupings=self._residual.groupings, offset_source=source,
        )


def _typed_outputs_algorithm(call_type: str, output_type: str) -> dict[str, Any]:
    algorithm = algorithm_payload(result_type=call_type)
    algorithm["outputs"][0]["type"] = output_type
    return algorithm


@pytest.mark.req("FR-227")
@pytest.mark.parametrize("declared", ["relativity", "percentage", "int", "decimal"])
def test_a_money_minor_model_call_feeding_a_non_money_output_is_refused(declared: str) -> None:
    """Item 15: refused by `validate_algorithm` with `RATING_TYPE_MISMATCH`, because the
    producer is a `money_minor` `model_call`. The general rule (SL-1563) refuses it through
    `producer_types`; the message names the producing type, no longer the step kind."""
    algorithm = RatingAlgorithm.model_validate(_typed_outputs_algorithm("money_minor", declared))
    issues = validate_algorithm(algorithm)
    assert [issue.code for issue in issues] == ["RATING_TYPE_MISMATCH"]
    assert "money_minor" in issues[0].message


@pytest.mark.req("FR-227")
@pytest.mark.parametrize(
    ("call_type", "declared"),
    [("decimal", "decimal"), ("money_minor", "money_minor")],
)
def test_a_legal_model_call_to_output_pairing_saves(call_type: str, declared: str) -> None:
    """The control: the refusal comes from the `money_minor` declaration into a non-money
    output, not from the `model_call` itself."""
    algorithm = RatingAlgorithm.model_validate(_typed_outputs_algorithm(call_type, declared))
    assert validate_algorithm(algorithm) == []


@pytest.mark.req("FR-226")
async def test_the_output_step_rounds_a_model_call_once() -> None:
    """The step hands a `money_minor` severity on unrounded, so `value * factor` carries the
    prediction's fraction and the `output` rounds once. The test first proves its inputs can
    tell rounding twice from once, so it cannot pass vacuously."""
    world = age_glm()
    prediction = world.predict(driver_age=45.0)
    factor = next(
        f for f in (1.1, 1.3, 1.7, 2.9, 3.7, 0.9, 0.7)
        if round(round(prediction) * f) != round(prediction * f)
    )
    once = Decimal(repr(prediction * factor)).quantize(Decimal(1), ROUND_HALF_EVEN)
    twice = Decimal(round(round(prediction) * factor))
    assert once != twice

    algorithm = algorithm_payload(
        feature_map={"driver_age": "age_years"}, result_type="money_minor"
    )
    algorithm["input_contract"] = [algorithm["input_contract"][0]]
    algorithm["outputs"] = [{"name": "office_out", "type": "money_minor", "required": True}]
    call_index = next(i for i, s in enumerate(algorithm["steps"]) if s["type"] == "model_call")
    algorithm["steps"][call_index]["consumes"] = ["driver_age"]
    algorithm["steps"] = [
        algorithm["steps"][0],
        algorithm["steps"][call_index],
        {"step_id": "s_office", "type": "expression", "label": "Office",
         "expr": f"risk * {factor}", "result_type": "money_minor", "consumes": ["risk"],
         "produces": "office"},
        {"step_id": "s_out", "type": "output", "label": "Office", "output_name": "office_out",
         "rounding": {"mode": "half_even", "dp": 0}, "consumes": ["office"]},
    ]
    compiled = load_bundle(await compiled_bundle(world, algorithm))
    result = await _value(compiled, driver_age=45)
    assert result["risk"] == pytest.approx(prediction, rel=1e-14)  # not rounded by the step
    assert result["office"] == pytest.approx(prediction * factor, rel=1e-12)
    assert Decimal(repr(result["office"])).quantize(Decimal(1), ROUND_HALF_EVEN) == once


@pytest.mark.req("NFR-495")
async def test_a_glm_quote_scored_twice_gives_identical_outputs(world: GlmWorld) -> None:
    """Item 15 check (3): the engine (`zen-engine` 0.53.0, uv.lock) is deterministic for a GLM
    `model_call`: the same input run twice returns identical results, compared as Decimals
    through `Decimal(repr(x))` (FR-244's boundary), not as floats."""
    compiled = load_bundle(await compiled_bundle(world))
    for quote in QUOTES:
        first = await _value(compiled, **quote)
        second = await _value(compiled, **quote)
        assert Decimal(repr(first["risk"])) == Decimal(repr(second["risk"]))
        assert first == second


# -- The 2026-10-10 00:40:31 BST ruling: the unrounded path is OPT-IN -----------------------
#
# A `model_call` without `result_type` is the LEGACY behaviour (a GBM prediction is rounded at
# the step); `result_type` written explicitly carries the value unrounded to FR-244's boundary,
# rounded once there. The GBM tests import their fixtures inside the function: those modules
# import this one, so a module-level import would be circular.

_CLAMP_INPUTS = {
    "driver_age": 34, "channel": "direct", "min_premium_minor": 5000,
    "sanity_cap_minor": 999_999_999, "sanity_floor_minor": 0,
}


def _legacy_and_opt_in_payloads() -> tuple[dict[str, Any], dict[str, Any]]:
    from test_rating_score import _algorithm_payload

    legacy = _algorithm_payload()
    opt_in = _algorithm_payload()
    call = next(s for s in opt_in["steps"] if s["type"] == "model_call")
    call["result_type"] = "decimal"
    assert "result_type" not in next(s for s in legacy["steps"] if s["type"] == "model_call")
    return legacy, opt_in


@pytest.mark.req("FR-239")
async def test_an_old_model_call_recompiles_byte_identically() -> None:
    """(a) The graph of an algorithm without `result_type` carries no such key, so its Bundle
    is byte-identical with one compiled before the field existed, and it recompiles to the
    same hash. Writing `decimal` explicitly changes the hash (it enters the bundle)."""
    from test_rating_ladder_exact import _compile_payload  # noqa: F401
    from test_rating_score import _FakeResolver, _version

    legacy, opt_in = _legacy_and_opt_in_payloads()

    async def bundle(payload: dict[str, Any]) -> Bundle:
        resolver = _FakeResolver()
        resolver._payloads["rating_algorithm:score-fixture@1"] = payload
        return await compile_bundle(_version(), resolver)

    first, second, explicit = await bundle(legacy), await bundle(legacy), await bundle(opt_in)
    assert "result_type" not in first.graph.nodes["s_risk"]
    assert first.content_hash == second.content_hash
    assert first.model_dump(exclude={"compiled_at"}) == second.model_dump(exclude={"compiled_at"})
    assert explicit.graph.nodes["s_risk"]["result_type"] == "decimal"
    assert explicit.content_hash != first.content_hash


@pytest.mark.req("FR-226")
async def test_the_same_algorithm_prices_by_single_rounding_only_when_it_opts_in() -> None:
    """(b) and (c). The score fixture's booster predicts 1304.8000488 for age 34 and the
    `direct` expense factor is 1.1.

    Legacy: the step returns round(1304.8000488) = 1305; 1305 x 1.1 = 1435.5; the output
    rounds half-even to **1436** (two roundings: FR-226 "never happens twice", NFR-496).
    Opt-in: the step returns 1304.8000488; x 1.1 = 1435.2800537; one rounding gives **1435**.
    The legacy price is the existing fixture's, unchanged; the opt-in price is the spec's."""
    from test_rating_ladder_exact import _compile_payload, _context

    legacy, opt_in = _legacy_and_opt_in_payloads()
    prices = {}
    for label, payload in (("legacy", legacy), ("opt_in", opt_in)):
        result = await score_one(
            await _compile_payload(payload), _context(**_CLAMP_INPUTS), trace=True
        )
        prices[label] = {r.rung: r for r in result.premium_ladder}["office_premium"]
    assert prices["legacy"].value_minor == 1436
    assert prices["opt_in"].value_minor == 1435
    unrounded = prices["opt_in"].unrounded_minor
    assert Decimal("1435.28") < unrounded < Decimal("1435.29")
    assert unrounded.quantize(Decimal(1), ROUND_HALF_EVEN) == Decimal(1435)


@pytest.mark.req("NFR-495")
async def test_the_opt_in_path_is_deterministic_and_its_money_is_decimal_exact() -> None:
    """(d) on the opt-in path: the same quote twice gives identical Decimal money, and the
    rung's rounded value is exactly the single half-even rounding of its unrounded Decimal
    (no value moves because of the 15-digit carriage; the analytic bound is in LG-1587)."""
    from test_rating_ladder_exact import _compile_payload, _context

    _, opt_in = _legacy_and_opt_in_payloads()
    compiled = await _compile_payload(opt_in)
    first = await score_one(compiled, _context(**_CLAMP_INPUTS), trace=True)
    second = await score_one(compiled, _context(**_CLAMP_INPUTS), trace=True)
    assert [(r.rung, r.value_minor, r.unrounded_minor) for r in first.premium_ladder] == [
        (r.rung, r.value_minor, r.unrounded_minor) for r in second.premium_ladder
    ]
    for rung in first.premium_ladder:
        if rung.unrounded_minor is not None and rung.rounding is not None:
            assert rung.value_minor == rung.unrounded_minor.quantize(Decimal(1), ROUND_HALF_EVEN)


@pytest.mark.req("NFR-499", "FR-255")
async def test_a_glm_failure_reports_its_code_and_never_the_models_text(
    world: GlmWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `PredictionError`'s text can carry a quote value (an unseen factor level,
    `UNSEEN_LEVEL_BEHAVIOUR_REQUIRED`, `predict.py`); a coded error keeps its text as it stands
    (RL-917), so the handler passes on the code and a static sentence only (the 2026-10-10
    03:20:34 BST ruling, item 2)."""
    from pricing_core.modelling.predict import PredictionError
    from pricing_core.rating import runtime

    def _failing(self: Any, feature_row: Any) -> float:
        raise PredictionError("UNSEEN_LEVEL_BEHAVIOUR_REQUIRED", "level 'SENTINEL-3c9d' unseen")

    monkeypatch.setattr(runtime._GlmScorer, "predict", _failing)
    compiled = load_bundle(await compiled_bundle(world))
    message = (await _value(compiled, **QUOTES[0]))[MODEL_CALL_ERROR_KEY]
    assert "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in message
    assert "SENTINEL" not in message


@pytest.mark.req("FR-226", "FR-239")
async def test_a_glm_model_call_without_result_type_rounds_like_any_other(
    world: GlmWorld,
) -> None:
    """One rule for every `model_call` (the 2026-10-10 00:44:31 BST ruling; RL-1580's gap): an
    absent `result_type` rounds the prediction as it always did, whatever the model type. The
    frequency GLM's mean is about 0.07, so the legacy round is 0 and the unrounded value is not."""
    compiled = load_bundle(await compiled_bundle(world, algorithm_payload(result_type=None)))
    for quote in QUOTES:
        result = await _value(compiled, **quote)
        assert MODEL_CALL_ERROR_KEY not in result
        exact = world.predict(
            driver_age=float(quote["driver_age"]), region=quote["region"],
            exposure_years=quote["exposure_years"],
        )
        assert exact != round(exact)
        assert result["risk"] == round(exact)


@pytest.mark.req("FR-193", "FR-243")
async def test_a_bundle_whose_glm_term_its_banding_cannot_produce_is_refused_at_load(
    world: GlmWorld,
) -> None:
    """A Bundle stored before the guard: its fit names `age_band[25-39]`, the Banding's labels are
    `b0..b2`. Compile does not read the fit's terms; the load refuses, where it once priced the
    term at 0 on every quote."""
    stray = Coefficient(
        term="age_band[25-39]", estimate=0.5, std_error=0.1, z=5.0, p_value=0.01,
        ci_95=(0.3, 0.7),
    )
    fit = world.fit.model_copy(update={"coefficients": (*world.fit.coefficients, stray)})
    broken = GlmWorld(world.spec, fit, world.factors, world.bandings, world.groupings)
    bundle = await compiled_bundle(broken)
    with pytest.raises(CodedError) as caught:
        load_bundle(bundle)
    assert str(caught.value).startswith("MODEL_TERM_UNRESOLVED: ")
    assert "age_band[25-39]" in str(caught.value)
    assert MODEL_REF in str(caught.value)  # the text is the code, the ref, the term, the slug


# -- a level the fit never saw (FR-2143) --------------------------------------------------------


def _area_world() -> GlmWorld:
    """An IDENTITY categorical Factor `area` fitted on A and B (B, the larger, is the base)."""
    rng = np.random.default_rng(11)
    area = rng.choice(["A", "B", "B"], 900)
    book = pl.DataFrame(
        {
            "area": area, "exposure_years": np.ones(900),
            "claim_count": rng.poisson(0.1 + 0.1 * (area == "A")).astype(float),
        }
    )
    factor = Factor(
        id=uuid4(), slug="area", dataset_id=DATASET, version=1, type=FactorType.IDENTITY,
        source_columns=("area",),
    )
    spec = GlmSpec(
        model_family_slug="motor-freq-glm", dataset_version_id=DATASET,
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=(factor.id,), family="poisson", link="log",
    )
    return GlmWorld(spec, fit_glm(book, spec, [factor]).result, (factor,), (), ())


def _area_algorithm(model_ref: str = MODEL_REF) -> dict[str, Any]:
    payload = algorithm_payload(
        feature_map={"area": "area", "exposure_years": "exposure_years"}, model_ref=model_ref
    )
    payload["input_contract"] = [
        {"name": "area", "type": "string", "nullable": False},
        {"name": "exposure_years", "type": "decimal", "nullable": False},
    ]
    payload["steps"] = [
        s for s in payload["steps"] if s.get("input_name") != "driver_age"
        and s.get("input_name") != "region"
    ]
    payload["steps"].insert(
        0, {"step_id": "s_area", "type": "input", "label": "Area", "input_name": "area",
            "on_missing": "error", "produces": "area"}
    )
    call = next(s for s in payload["steps"] if s["type"] == "model_call")
    call["consumes"] = ["area", "exposure_years"]
    return payload


@pytest.mark.req("FR-2143")
async def test_a_quote_with_an_unseen_level_is_refused_without_the_level_in_the_text() -> None:
    world = _area_world()
    compiled = load_bundle(await compiled_bundle(world, _area_algorithm()))
    seen = await _value(compiled, area="B", exposure_years=1.0)
    assert MODEL_CALL_ERROR_KEY not in seen
    refused = (await _value(compiled, area="UNSEEN-3c9d", exposure_years=1.0))[
        MODEL_CALL_ERROR_KEY
    ]
    assert "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in refused
    assert "UNSEEN-3c9d" not in refused


@pytest.mark.req("FR-2143")
async def test_an_enum_contract_over_the_fitted_levels_refuses_before_the_model() -> None:
    """The control: a contract whose domain is the fitted levels answers a level outside it
    with `INPUT_CONTRACT_VIOLATION` (FR-213), so the model is never called."""
    from datetime import UTC, datetime

    from model_schema.scoring import QuoteContext, QuoteContextOptions

    algorithm = _area_algorithm()
    algorithm["input_contract"][0] = {
        "name": "area", "type": "enum", "domain": ["A", "B"], "nullable": False,
    }
    compiled = load_bundle(await compiled_bundle(_area_world(), algorithm))
    ctx = QuoteContext.model_validate({
        "purpose": "new_business",
        "quoted_at": datetime(2026, 11, 15, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None),
        "effective_date": "2026-11-16",
        "inputs": {"area": "C", "exposure_years": 1.0},
        "options": QuoteContextOptions(
            rating_version_ref=ArtifactRef(type="rating_version", slug="glm-golden", version=1)
        ),
    })
    with pytest.raises(ValueError, match="INPUT_CONTRACT_VIOLATION"):
        await score_one(compiled, ctx)


@pytest.mark.req("FR-2143")
async def test_a_factor_declaring_map_to_base_prices_the_unseen_level_as_the_base() -> None:
    world = _area_world()
    declared = world.factors[0].model_copy(
        update={"unseen_level_behaviour": UnseenLevelBehaviour.MAP_TO_BASE}
    )
    world = GlmWorld(world.spec, world.fit, (declared,), (), ())
    compiled = load_bundle(await compiled_bundle(world, _area_algorithm()))
    base = await _value(compiled, area="B", exposure_years=1.0)
    unseen = await _value(compiled, area="C", exposure_years=1.0)
    assert unseen["risk"] == base["risk"]


@pytest.mark.req("FR-2143")
async def test_an_unseen_level_feeding_an_offset_model_is_refused() -> None:
    base = _area_world()
    residual_spec = base.spec.model_copy(
        update={
            "model_family_slug": "motor-resid",
            "offset": OffsetSpec(kind="model", offset_model_ref=MODEL_REF),
        }
    )
    residual = GlmWorld(residual_spec, base.fit, base.factors, base.bandings, base.groupings)
    resolver_algorithm = _area_algorithm("model:motor-resid@1")

    class _Resolver(_OffsetResolver):
        async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
            if ref.type == "rating_algorithm":
                return ResolvedArtifact(
                    status="no_maturity_concept", payload=resolver_algorithm
                )
            return await super().resolve(ref)

    bundle = await compile_bundle(version("model:motor-resid@1"), _Resolver(base, residual))
    compiled = load_bundle(bundle)
    result = await _value(compiled, area="C", exposure_years=1.0)
    assert "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in result[MODEL_CALL_ERROR_KEY]


@pytest.mark.req("FR-2143", "FR-239")
async def test_a_bundle_whose_factor_lacks_the_field_loads_and_scores_a_seen_level() -> None:
    world = _area_world()
    bundle = await compiled_bundle(world, _area_algorithm())
    expected = await _value(load_bundle(bundle), area="A", exposure_years=1.0)
    key = "factor:area@1"
    stripped = {
        k: v for k, v in bundle.resolved_payloads[key].items() if k != "unseen_level_behaviour"
    }
    assert "unseen_level_behaviour" not in stripped
    payloads = {**bundle.resolved_payloads, key: stripped}
    old = bundle.model_copy(update={"resolved_payloads": payloads})
    assert await _value(load_bundle(old), area="A", exposure_years=1.0) == expected


@pytest.mark.req("FR-2143", "FR-239")
async def test_a_bundle_whose_factor_lacks_the_field_refuses_an_unseen_level() -> None:
    """The field ABSENT (not null) is "declares nothing": an unseen level is refused, never scored
    as `map_to_base`."""
    world = _area_world()
    bundle = await compiled_bundle(world, _area_algorithm())
    key = "factor:area@1"
    stripped = {
        k: v for k, v in bundle.resolved_payloads[key].items() if k != "unseen_level_behaviour"
    }
    assert "unseen_level_behaviour" not in stripped
    payloads = {**bundle.resolved_payloads, key: stripped}
    old = bundle.model_copy(update={"resolved_payloads": payloads})
    result = await _value(load_bundle(old), area="UNSEEN-7f2a", exposure_years=1.0)
    refused = result[MODEL_CALL_ERROR_KEY]
    assert "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in refused
    assert "UNSEEN-7f2a" not in refused


def _chained_world(base: GlmWorld, *, carry_ancestor: bool) -> GlmWorld:
    """`glm_world` with its region Grouping given a parent (`fine`) and `map_to_default`."""
    fine = Grouping(
        id=uuid4(), slug="fine", dataset_id=DATASET, version=1, column="region",
        method=GroupingMethod.MANUAL,
        mapping={"N1x": "N1", "N2x": "N2", "S1x": "S1", "S2x": "S2"},
        unseen_level_behaviour=UnseenLevelBehaviour.ERROR,
    )
    region = base.groupings[0].model_copy(
        update={
            "unseen_level_behaviour": UnseenLevelBehaviour.MAP_TO_DEFAULT,
            "default_target_level": base.groupings[0].target_levels[0],
            "parent_grouping_id": fine.id,
        }
    )
    return GlmWorld(
        base.spec, base.fit, base.factors, base.bandings,
        (region, fine) if carry_ancestor else (region,),
    )


def _string_region_algorithm() -> dict[str, Any]:
    payload = algorithm_payload()
    payload["input_contract"][1] = {"name": "region", "type": "string", "nullable": False}
    return payload


FINE_QUOTE = {"driver_age": 45, "region": "N1x", "exposure_years": 1.0}


@pytest.mark.req("FR-109", "FR-239")
async def test_a_compile_carries_the_ancestor_and_the_quote_at_its_level_is_refused() -> None:
    world = _chained_world(glm_world(), carry_ancestor=True)
    bundle = await compiled_bundle(world, _string_region_algorithm())
    assert "grouping:fine@1" in bundle.resolved_payloads
    compiled = load_bundle(bundle)
    priced = await _value(compiled, **{**FINE_QUOTE, "region": "N1"})
    assert MODEL_CALL_ERROR_KEY not in priced
    refused = (await _value(compiled, **FINE_QUOTE))[MODEL_CALL_ERROR_KEY]
    assert "GROUPING_VALUE_AT_ANCESTOR_LEVEL" in refused
    assert "N1x" not in refused
    assert [(a.grouping, a.ancestors) for a in bundle.grouping_ancestry] == [
        (str(_ref_of(world.groupings[0])), ("grouping:fine@1",))
    ]


@pytest.mark.req("FR-109", "FR-239")
async def test_a_bundle_without_its_ancestors_prices_as_it_did_and_mapped_levels_agree() -> None:
    """A Bundle stored before the ancestors were carried: nothing it priced changes."""
    fitted = glm_world()  # one fit: two fits differ in the last digit
    stored = load_bundle(
        await compiled_bundle(
            _chained_world(fitted, carry_ancestor=False), _string_region_algorithm()
        )
    )
    fresh = load_bundle(
        await compiled_bundle(
            _chained_world(fitted, carry_ancestor=True), _string_region_algorithm()
        )
    )
    default_level = await _value(stored, **{**FINE_QUOTE, "region": "N2"})
    assert MODEL_CALL_ERROR_KEY not in await _value(stored, **FINE_QUOTE)
    for region in ("N1", "S1", "S2"):
        quote = {**FINE_QUOTE, "region": region}
        assert await _value(stored, **quote) == await _value(fresh, **quote)
    assert default_level == await _value(fresh, **{**FINE_QUOTE, "region": "N2"})


# --- the Bundle's own record of a Grouping's ancestors (FR-239, FR-109 (3)) ----------------

FINE_MODEL_REF = "model:motor-fine-glm@1"


def _ref_of(item: Grouping) -> ArtifactRef:
    return ArtifactRef(type="grouping", slug=item.slug, version=item.version)


def _fine_world(parent: Grouping) -> GlmWorld:
    """A second GLM, on the parent Grouping `fine` itself (its Factor reads `region`)."""
    rng = np.random.default_rng(31)
    region = rng.choice(["N1x", "N2x", "S1x", "S2x"], 1_200)
    book = pl.DataFrame(
        {
            "region": region,
            "exposure_years": np.ones(1_200),
            "claim_count": rng.poisson(0.1 + 0.1 * np.isin(region, ["S1x", "S2x"])).astype(float),
        }
    )
    factor = Factor(
        id=uuid4(), slug="fine_group", dataset_id=DATASET, version=1,
        type=FactorType.GROUPING, source_columns=("region",), grouping_id=parent.id,
    )
    spec = GlmSpec(
        model_family_slug="motor-fine-glm", dataset_version_id=DATASET,
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=(factor.id,), family="poisson", link="log",
    )
    fit = fit_glm(book, spec, [factor], groupings={parent.id: parent})
    return GlmWorld(spec, fit.result, (factor,), (), (parent,))


def _two_model_algorithm() -> dict[str, Any]:
    """`region` feeds GLM A (the chained Grouping); `region_fine` feeds GLM B (its parent)."""
    payload = _string_region_algorithm()
    payload["input_contract"].append({"name": "region_fine", "type": "string", "nullable": False})
    payload["steps"].insert(
        3, {"step_id": "s_fine", "type": "input", "label": "Fine", "input_name": "region_fine",
            "on_missing": "error", "produces": "region_fine"},
    )
    payload["steps"].insert(
        -1, {"step_id": "s_risk_b", "type": "model_call", "label": "Risk B",
             "model_ref": FINE_MODEL_REF, "mode": "exact",
             "feature_map": {"region_fine": "fine_group", "exposure_years": "exposure_years"},
             "consumes": ["region_fine", "exposure_years"], "produces": ["risk_b"],
             "result_type": "decimal"},
    )
    payload["outputs"].append({"name": "risk_b_out", "type": "decimal", "required": True})
    payload["steps"].append(
        {"step_id": "s_out_b", "type": "output", "label": "Risk B", "output_name": "risk_b_out",
         "rounding": {"mode": "half_even", "dp": 6}, "consumes": ["risk_b"]}
    )
    return payload


class _TwoModelResolver:
    """Serves GLM A and GLM B as the backend does: each pin gets the Groupings its own Factors
    pin, and with them `a_groupings` (A's chain as `load_groupings` gives it)."""

    def __init__(self, a: GlmWorld, b: GlmWorld, a_groupings: tuple[Grouping, ...]) -> None:
        self._a, self._b, self._a_groupings = a, b, a_groupings

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if ref.type == "rating_algorithm":
            return ResolvedArtifact(
                status="no_maturity_concept", payload=_two_model_algorithm()
            )
        world, groupings = (
            (self._a, self._a_groupings) if str(ref) == MODEL_REF else (self._b, self._b.groupings)
        )
        assert str(ref) in {MODEL_REF, FINE_MODEL_REF}, ref
        return ResolvedArtifact(
            status="approved", payload=world.model_payload(), factors=world.factors,
            bandings=world.bandings, groupings=groupings,
        )


def _two_model_version() -> RatingVersion:
    base = version()
    return base.model_copy(
        update={
            "pins": base.pins.model_copy(update={
                "models": [ArtifactRef.model_validate(r) for r in (MODEL_REF, FINE_MODEL_REF)]
            }),
        }
    )


async def _two_model_bundle(*, a_sees_parent: bool) -> Bundle:
    a = _chained_world(glm_world(), carry_ancestor=False)
    fine = _chained_world(glm_world(), carry_ancestor=True).groupings[1]
    a = GlmWorld(a.spec, a.fit, a.factors, a.bandings, (a.groupings[0].model_copy(
        update={"parent_grouping_id": fine.id}),))
    b = _fine_world(fine)
    a_groupings = (*a.groupings, fine) if a_sees_parent else a.groupings
    return await compile_bundle(_two_model_version(), _TwoModelResolver(a, b, a_groupings))


TWO_MODEL_QUOTE = {
    "driver_age": 45, "region": "N1x", "region_fine": "N1x", "exposure_years": 1.0,
}


@pytest.mark.req("FR-109", "FR-239")
async def test_a_parent_carried_for_another_model_does_not_refuse_a_value_at_its_level() -> None:
    compiled = load_bundle(await _two_model_bundle(a_sees_parent=False))
    priced = await _value(compiled, **TWO_MODEL_QUOTE)
    assert MODEL_CALL_ERROR_KEY not in priced
    assert priced["risk"] == (await _value(compiled, **{**TWO_MODEL_QUOTE, "region": "N2"}))["risk"]


@pytest.mark.req("FR-109", "FR-239")
async def test_a_bundle_that_records_the_parent_refuses_a_value_at_its_level() -> None:
    bundle = await _two_model_bundle(a_sees_parent=True)
    assert [a.ancestors for a in bundle.grouping_ancestry] == [("grouping:fine@1",)]
    refused = (await _value(load_bundle(bundle), **TWO_MODEL_QUOTE))[MODEL_CALL_ERROR_KEY]
    assert "GROUPING_VALUE_AT_ANCESTOR_LEVEL" in refused
    assert "N1x" not in refused


@pytest.mark.req("FR-239")
async def test_the_record_is_in_the_hash_and_absent_from_the_bytes_when_empty() -> None:
    plain = await compiled_bundle(glm_world())
    assert plain.grouping_ancestry == ()
    assert "grouping_ancestry" not in plain.model_dump(mode="json")
    chained = await _two_model_bundle(a_sees_parent=True)
    dumped = chained.model_dump(mode="json")
    assert dumped["grouping_ancestry"][0]["ancestors"] == ["grouping:fine@1"]
    assert Bundle.model_validate_json(chained.model_dump_json()) == chained
    without = await _two_model_bundle(a_sees_parent=False)
    assert chained.content_hash != without.content_hash


@pytest.mark.req("FR-239")
async def test_a_chained_bundles_hash_is_not_the_one_it_had_before_the_record_was_hashed() -> None:
    """The hash a draft with a chained Grouping had before this change is `bundle_hash` over its
    graph and pins alone (the fixtures of `test_rating_bundle_hash_record.py` prove that is what
    was stored). Its recompile now gives a different one, so the evidence recorded against the
    earlier hash is stale."""
    chained = await _two_model_bundle(a_sees_parent=True)
    assert chained.grouping_ancestry
    before = bundle_hash(chained.graph, chained.pins, chained.purpose_graphs)
    assert chained.content_hash != before


def _with_record(bundle: Bundle, *records: GroupingAncestry) -> Bundle:
    return bundle.model_copy(update={"grouping_ancestry": records})


@pytest.mark.req("FR-239")
async def test_a_record_naming_an_ancestor_the_bundle_does_not_carry_is_refused_at_load() -> None:
    bundle = await _two_model_bundle(a_sees_parent=True)
    (record,) = bundle.grouping_ancestry
    missing = GroupingAncestry(grouping=record.grouping, ancestors=("grouping:absent@1",))
    with pytest.raises(CodedError, match="RATING_VERSION_UNPINNED"):
        load_bundle(_with_record(bundle, missing))


@pytest.mark.req("FR-239")
async def test_a_record_whose_ancestor_is_not_the_parent_of_the_chain_is_refused_at_load() -> None:
    bundle = await _two_model_bundle(a_sees_parent=True)
    (record,) = bundle.grouping_ancestry
    carried_other = GroupingAncestry(grouping=record.ancestors[0], ancestors=(record.grouping,))
    with pytest.raises(CodedError, match="RATING_VERSION_UNPINNED"):
        load_bundle(_with_record(bundle, carried_other))


class _OffsetOnTheParentResolver:
    """GLM A (on the chained Grouping `region`) pinned alone, its model offset read from GLM O on
    `fine`, A's parent. A's own resolved Groupings do not include `fine`; O's do."""

    def __init__(self, a: GlmWorld, o: GlmWorld) -> None:
        self._a, self._o = a, o

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if ref.type == "rating_algorithm":
            return ResolvedArtifact(
                status="no_maturity_concept", payload=_string_region_algorithm()
            )
        assert str(ref) == MODEL_REF, ref
        source = ResolvedArtifact(
            status="approved", payload=self._o.model_payload(), factors=self._o.factors,
            bandings=self._o.bandings, groupings=self._o.groupings,
        )
        return ResolvedArtifact(
            status="approved", payload=self._a.model_payload(), factors=self._a.factors,
            bandings=self._a.bandings, groupings=self._a.groupings, offset_source=source,
        )


@pytest.mark.req("FR-109", "FR-239", "FR-116")
async def test_a_parent_carried_only_as_an_offset_models_input_prices_the_declared_level() -> None:
    """A's Bundle carries `fine` only because GLM O, A's model offset, uses it. The record is A's
    own resolved chain (empty), so a quote at a `fine` level that `region` does not map prices at
    `region`'s declared default level, as it did before the record: a scorer given every
    Grouping the Bundle carries would take `fine` for A's ancestor and refuse it."""
    from pricing_core.modelling.predict import linear_predictor

    a_chain = _chained_world(glm_world(), carry_ancestor=False)
    fine = _chained_world(glm_world(), carry_ancestor=True).groupings[1]
    region = a_chain.groupings[0].model_copy(update={"parent_grouping_id": fine.id})
    a_spec = a_chain.spec.model_copy(
        update={"offset": OffsetSpec(kind="model", offset_model_ref=FINE_MODEL_REF)}
    )
    a = GlmWorld(a_spec, a_chain.fit, a_chain.factors, a_chain.bandings, (region,))
    o = _fine_world(fine)

    bundle = await compile_bundle(version(), _OffsetOnTheParentResolver(a, o))
    assert "grouping:fine@1" in bundle.resolved_payloads  # carried, for O
    assert bundle.grouping_ancestry == ()  # and not recorded as A's ancestor
    priced = await _value(load_bundle(bundle), **FINE_QUOTE)
    assert MODEL_CALL_ERROR_KEY not in priced

    frame = pl.DataFrame([FINE_QUOTE])
    eta = linear_predictor(
        o.fit, frame, o.factors, o.spec,
        bandings={b.id: b for b in o.bandings}, groupings={fine.id: fine},
    )
    expected = float(
        predict_glm(
            a.fit, frame, a.factors, a.spec, model_offset=eta,
            bandings={b.id: b for b in a.bandings}, groupings={region.id: region},
        )[0]
    )
    assert priced["risk"] == pytest.approx(expected, rel=1e-14)
