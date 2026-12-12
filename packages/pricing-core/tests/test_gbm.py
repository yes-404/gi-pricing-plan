"""GBM fitting and scoring, on both backends (`02` FR-MODEL-25..32, 71..73, §5.2).

**Every test that can run on both backends does.** That is not thoroughness for its own
sake: FR-129 exists because the two libraries agree at fit time and disagree at
prediction time, and a suite that exercised only the primary backend would have reported
the secondary one working while it under-predicted by exactly the offset. `parametrize`
over `BACKENDS` is the mechanism, and a test that names one backend explicitly should say
why.

The offset asymmetry was re-verified in this environment before any of this was written
(xgboost 3.4.1, lightgbm 4.7.0): XGBoost's `predict` applies `base_margin` when the
prediction matrix carries one and substitutes `base_score` when it does not, while
LightGBM's `Booster.predict` has no offset parameter at all — the signature is
`(data, start_iteration, num_iteration, raw_score, pred_leaf, pred_contrib, …)`.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any
from uuid import uuid4

import numpy as np
import polars as pl
import pytest

from model_schema import (
    TEMPLATE_APPLICABILITY,
    Applicability,
    Banding,
    BandingMethod,
    BandingMinimums,
    BlobRef,
    CustomMetric,
    CustomObjective,
    DroppedEvalMetric,
    EarlyStopping,
    Factor,
    FactorType,
    GbmFunctionRef,
    GbmSpec,
    Grouping,
    GroupingMethod,
    LossTreatment,
    MetricDirection,
    MetricStatus,
    MonotonicDirection,
    ObjectiveBackend,
    ObjectiveStatus,
    ObjectiveTemplate,
    OffsetSpec,
    ResponseKind,
    SplitRef,
    UnseenLevelBehaviour,
    WeightSpec,
    YDomain,
)
from pricing_core.modelling import BandingError, gbm
from pricing_core.modelling.gbm import GbmFitError, fit_gbm, predict_gbm

BACKENDS = ["xgboost", "lightgbm"]

EXPOSURE = OffsetSpec(kind="log_column", column="exposure_years")


def _factor(slug: str, column: str, **over: object) -> Factor:
    fields: dict[str, object] = {
        "id": uuid4(), "slug": slug, "dataset_id": uuid4(), "version": 1,
        "type": FactorType.IDENTITY, "source_columns": (column,),
    }
    fields.update(over)
    return Factor(**fields)  # type: ignore[arg-type]


FACTORS = [_factor("area", "area"), _factor("driv_age", "driv_age")]


def _frequency_data(n: int = 8_000, seed: int = 20260817) -> pl.DataFrame:
    """A Poisson book with a genuine exposure offset.

    Exposure varies over nearly an order of magnitude on purpose: a model that dropped the
    offset would still look plausible on a book where every row is one policy-year.
    """
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.1, 1.0, n)
    urban = rng.integers(0, 2, n)
    age = rng.integers(18, 80, n)
    eta = np.log(exposure) - 2.0 + 0.5 * urban + 0.03 * (age - 40)
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "area": ["urban" if u else "rural" for u in urban],
            "driv_age": age.astype(float),
            "claim_count": rng.poisson(np.exp(eta)).astype(float),
        }
    )


def _spec(backend: str, **over: object) -> GbmSpec:
    base: dict[str, object] = {
        "model_type": backend,
        "model_family_slug": "motor-ad-frequency",
        "dataset_version_id": uuid4(),
        "split_ref": SplitRef(split_artifact_id=uuid4()),
        "response_column": "claim_count",
        "offset": EXPOSURE,
        "objective": GbmFunctionRef(kind="builtin", name="count:poisson"),
        "categorical_handling": "native",
        "hyperparameters": {"max_depth": 3, "eta": 0.1, "num_boost_round": 40},
        "early_stopping": None,
        "factors": tuple(f.id for f in FACTORS),
    }
    base.update(over)
    return GbmSpec(**base)  # type: ignore[arg-type]


SEVERITY_FACTORS = (_factor("region", "region"),)


def _severity_data(n: int = 4_000, seed: int = 20260822) -> pl.DataFrame:
    """A severity book whose claim-count weighting is knowable in closed form.

    Within every region, the severities are 1.0 and 9.0 in equal numbers — an unweighted
    mean of 5.0 — and the claim counts are 9 on the 1.0 rows and 1 on the 9.0 rows, so
    the claim-count-weighted mean is 1.8. FR-111 makes claim-count weighting the
    severity default, and the two numbers are far enough apart that no fitting noise can
    confuse them.
    """
    rng = np.random.default_rng(seed)
    region = rng.integers(0, 3, size=n)
    small = np.arange(n) % 2 == 0
    return pl.DataFrame(
        {
            "region": [f"r{value}" for value in region],
            "severity": np.where(small, 1.0, 9.0),
            "claim_count": np.where(small, 9.0, 1.0),
            "exposure_years": np.ones(n),
        }
    )


def _severity_spec(backend: str, **over: object) -> GbmSpec:
    """FR-111's severity defaults on a GBM: Gamma objective, claim-count weights.

    `reg:gamma` on **both** backends: `_OBJECTIVES` is keyed on FR-120's XGBoost
    spelling and translates to LightGBM's `gamma` itself, so naming the LightGBM spelling
    here would be refused as outside the requirement's set.
    """
    return _spec(
        backend,
        response_column="severity",
        objective=GbmFunctionRef(kind="builtin", name="reg:gamma"),
        offset=OffsetSpec(kind="none"),
        factors=tuple(f.id for f in SEVERITY_FACTORS),
        **over,
    )


# --------------------------------------------------------------------------------------
# FR-121 / FR-129 — the offset, at fit time and at scoring time
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-129")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_prediction_scales_exactly_with_exposure(backend: str) -> None:
    """The decisive test for FR-129, and the reason it is parametrized.

    With `log(exposure)` as the offset, `μ = exposure · exp(f(x))`. Doubling exposure must
    therefore double the prediction *exactly* — it is arithmetic, not a fitted effect.

    A scoring path that forgot the offset returns `exp(f(x))` whatever the exposure, so
    this ratio comes back as 1. That is the LightGBM failure mode the requirement names,
    and it is invisible to every test that only checks predictions look reasonable.
    """
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend), FACTORS)

    single = predict_gbm(fit.result, fit.booster_bytes, data)
    doubled = predict_gbm(
        fit.result, fit.booster_bytes,
        data.with_columns(pl.col("exposure_years") * 2.0),
    )
    ratio = (doubled / single).to_numpy()
    # `rtol=1e-5` rather than exact: XGBoost returns **float32**, and the worst element
    # here sits 1.03e-6 from two — measured, not guessed, and consistent with a few ulp
    # across two roundings and a division. The tolerance is still four orders of magnitude
    # from the failure this test exists for: a scoring path that dropped the offset returns
    # the same prediction for both frames, and the ratio is 1.
    assert np.allclose(ratio, 2.0, rtol=1e-5), f"{backend}: exposure is not in the score"


@pytest.mark.req("NFR-501")
def test_load_gbm_booster_applies_nthread_once_at_load_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-W11-1-2 / NFR-501: `nthread` must reach the booster as a live parameter, not
    merely an accepted-and-silently-ignored keyword — `zen-evaluate-concurrency.md`'s own
    trap warns against exactly this class of mistake (verify the effect, not that the call
    was accepted). Verified against XGBoost's own `set_param`, called by `load_gbm_booster`
    exactly once, at load time — never repeated. Two controls: `nthread=1` calls
    `set_param({"nthread": 1})` exactly once at load; omitting `nthread` calls it not at
    all, so a default that silently forced a thread count would fail this test too.
    """
    import xgboost as xgb

    data = _frequency_data()
    fit = fit_gbm(data, _spec("xgboost"), FACTORS)

    calls: list[dict[str, object]] = []
    original_set_param = xgb.Booster.set_param

    def spying_set_param(self: xgb.Booster, params: dict[str, object]) -> None:
        calls.append(dict(params))
        original_set_param(self, params)

    monkeypatch.setattr(xgb.Booster, "set_param", spying_set_param)

    gbm.load_gbm_booster("xgboost", fit.booster_bytes, nthread=1)
    # `load_model` itself calls `set_param({"validate_parameters": True})` internally —
    # asserting membership, not equality, so this test does not couple to that unrelated
    # internal call.
    assert {"nthread": 1} in calls, "nthread=1 must set the booster's own live parameter"

    calls.clear()
    gbm.load_gbm_booster("xgboost", fit.booster_bytes)
    assert {"nthread": 1} not in calls, "omitting nthread must not touch the thread parameter"


@pytest.mark.req("NFR-501")
def test_predict_gbm_never_reconfigures_an_already_loaded_booster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half of the same fix, and the one that matters most: `predict_gbm` must
    **not** call `set_param` again on a booster it did not itself just load, no matter what
    `nthread` it is given. This is not a style preference — verified live (not in this
    test, which cannot reproduce timing-dependent native crashes reliably, but in the WK-671
    Task 1.4 research note) that `set_param` racing a concurrent `predict()` on the *same*
    shared `Booster` crashes with `XGBoostError: Check failed:
    !this->need_configuration_`. `CompiledBundle.boosters` is exactly such a shared,
    concurrently-scored object, so this guard is what keeps `nthread` from reintroducing
    the crash RL-874's loaded-booster seam was built to get away from in the first place.
    """
    import xgboost as xgb

    data = _frequency_data()
    fit = fit_gbm(data, _spec("xgboost"), FACTORS)
    loaded = gbm.load_gbm_booster("xgboost", fit.booster_bytes, nthread=1)

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        xgb.Booster, "set_param", lambda self, params: calls.append(dict(params))
    )

    predict_gbm(fit.result, loaded, data, nthread=1)
    assert {"nthread": 1} not in calls, (
        "predict_gbm must never set_param on an already-loaded booster"
    )

    # Positive control: the *bytes* path (a fresh, unshared load inside this call) still
    # applies nthread — proving the guard above discriminates on ownership, not on
    # nthread being silently disabled everywhere. (`load_model`'s own internal
    # `set_param({"validate_parameters": True})` call is why this asserts membership.)
    calls.clear()
    predict_gbm(fit.result, fit.booster_bytes, data, nthread=1)
    assert {"nthread": 1} in calls, "a freshly-loaded (unshared) booster must still take nthread"


@pytest.mark.req("FR-121")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_fitted_model_reproduces_the_observed_claim_total(backend: str) -> None:
    """The offset on the *fit* side, in the units an actuary would check first.

    A Poisson fit with a log link and an exposure offset reproduces the observed total on
    the data it was fitted to. Drop the offset at fit time and the total is out by the
    average exposure — here roughly a factor of two, which no tolerance hides.
    """
    data = _frequency_data()
    # Enough rounds to converge the level. Boosting starts from the offset alone — every
    # row's initial prediction is its exposure, a mean of 0.55 against a true 0.15 — so a
    # 40-round fit is still descending toward the right total and would fail this by 35 %.
    # The default elsewhere in this file is deliberately short because those tests are
    # about structure rather than calibration.
    spec = _spec(backend, hyperparameters={"max_depth": 3, "eta": 0.2, "num_boost_round": 300})
    fit = fit_gbm(data, spec, FACTORS)
    predicted = predict_gbm(fit.result, fit.booster_bytes, data).sum()
    observed = float(data["claim_count"].sum())
    assert predicted == pytest.approx(observed, rel=0.05)


@pytest.mark.req("FR-126")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_scoring_frame_without_the_offset_column_is_refused(backend: str) -> None:
    """FR-126: a booster whose offset cannot be reconstructed is a **hard failure**.

    Never a warning and never a silent fallback to no offset, because that fallback is the
    thing that fails silently: the predictions come back, they are the right shape, and
    every one of them is wrong by a factor of the exposure.
    """
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend), FACTORS)
    with pytest.raises(GbmFitError, match="exposure_years"):
        predict_gbm(fit.result, fit.booster_bytes, data.drop("exposure_years"))


@pytest.mark.req("NFR-499")
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_unseen_level_is_refused_by_count_and_position_never_by_value(backend: str) -> None:
    """FD-1219 (#1657): the refusal's text reaches `JobError.message`, which `GET /jobs/{id}`
    serves, so it names how many levels the fitted model never saw and where they sit in the
    frame's sorted levels, and never the level itself. The code is unchanged and `terms` keeps
    the values for an in-process caller."""
    sentinel = "SENTINEL-dataset-level-5b1c"
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend), FACTORS)
    scoring = data.head(20).with_columns(
        pl.when(pl.int_range(pl.len()) < 3)
        .then(pl.lit(sentinel))
        .otherwise(pl.col("area"))
        .alias("area")
    )
    with pytest.raises(GbmFitError) as refused:
        predict_gbm(fit.result, fit.booster_bytes, scoring)
    assert refused.value.code == "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED"
    assert sentinel not in str(refused.value)
    assert "carries 1 level(s)" in str(refused.value)
    assert "'area'" in str(refused.value), "control: the factor is still named"
    assert refused.value.terms == (sentinel,)


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_gbm_refuses_an_unseen_level_whatever_the_factor_declares(backend: str) -> None:
    """A GBM or an EBM keeps FR-131's refusal whatever is declared: a Factor declaring
    `map_to_base` does not make a GBM score a level its fit never saw."""
    declared = [
        _factor("area", "area", unseen_level_behaviour=UnseenLevelBehaviour.MAP_TO_BASE),
        _factor("driv_age", "driv_age"),
    ]
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend, factors=tuple(f.id for f in declared)), declared)
    scoring = data.head(20).with_columns(
        pl.when(pl.int_range(pl.len()) < 3)
        .then(pl.lit("SENTINEL-declared-level-8d2e"))
        .otherwise(pl.col("area"))
        .alias("area")
    )
    with pytest.raises(GbmFitError) as refused:
        predict_gbm(fit.result, fit.booster_bytes, scoring, declared)
    assert refused.value.code == "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED"


@pytest.mark.req("FR-121")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_counting_objective_refuses_a_book_with_no_exposure(backend: str) -> None:
    """The spec refuses this at the type; this is the fit path refusing the *data*.

    `GbmSpec` cannot be built with a counting objective and no offset, so the reachable
    failure is an offset column of zeros — a row contributing no information whose
    `log(0)` is `-inf`, which trains happily and scores as zero for ever.
    """
    data = _frequency_data().with_columns(
        pl.when(pl.int_range(pl.len()) < 5)
        .then(0.0)
        .otherwise(pl.col("exposure_years"))
        .alias("exposure_years")
    )
    with pytest.raises(GbmFitError, match="non-positive"):
        fit_gbm(data, _spec(backend), FACTORS)


# --------------------------------------------------------------------------------------
# FR-125 / NFR-481 — what is persisted, and that it reproduces
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-125")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_booster_is_the_backends_own_text_format_and_addresses_itself(
    backend: str,
) -> None:
    """FR-125 / ADR-705: JSON or text, content-addressed, never a pickle.

    The digest is checked against the bytes rather than trusted: a `BlobRef` whose sha256
    does not describe its payload is a reference that will resolve to something else after
    the first collision-free store, and nothing downstream re-checks it.
    """
    fit = fit_gbm(_frequency_data(), _spec(backend), FACTORS)
    blob = fit.result.booster_blob
    assert blob.sha256 == hashlib.sha256(fit.booster_bytes).hexdigest()
    assert blob.bytes_ == len(fit.booster_bytes)
    assert fit.result.booster_format in {"xgboost_json", "lightgbm_text"}
    # The format is readable as itself — a pickle would not survive either of these.
    text = fit.booster_bytes.decode()
    assert text.lstrip().startswith("{" if backend == "xgboost" else "tree")


@pytest.mark.req("NFR-481")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_same_spec_and_seed_produce_the_same_booster(backend: str) -> None:
    """NFR-481: an identical `spec_hash` and seed reproduce an identical booster hash.

    Stated over the **digest**, not over the predictions: two boosters that predict alike
    on one frame are not the same model, and FR-11's reproducibility claim is about the
    artifact.
    """
    data = _frequency_data()
    first = fit_gbm(data, _spec(backend, seed=7), FACTORS)
    second = fit_gbm(data, _spec(backend, seed=7), FACTORS)
    assert first.result.booster_blob.sha256 == second.result.booster_blob.sha256


# --------------------------------------------------------------------------------------
# FR-122 / FR-124 / FR-131 — the constraints and the vocabulary
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-122")
@pytest.mark.parametrize("backend", BACKENDS)
def test_monotone_constraints_are_derived_from_the_factors_and_hold(backend: str) -> None:
    """FR-122: the direction is declared on the Factor and derived here.

    Checked as *behaviour* as well as as a persisted vector, because a constraint vector
    that reached the backend in the wrong order would still be persisted correctly and
    still be wrong. Sweeping the factor and asserting the predictions never fall is the
    only form of the check that notices.
    """
    data = _frequency_data()
    factors = [
        _factor("area", "area"),
        _factor("driv_age", "driv_age", monotonic_direction=MonotonicDirection.INCREASING,
                monotonic_rationale="claim frequency rises with age in this book"),
    ]
    fit = fit_gbm(data, _spec(backend, factors=tuple(f.id for f in factors)), factors)

    position = fit.result.feature_order.index("driv_age")
    assert fit.result.monotone_constraints[position] == 1

    sweep = pl.DataFrame({
        "exposure_years": np.ones(60),
        "area": ["urban"] * 60,
        "driv_age": np.linspace(18, 80, 60),
    })
    predictions = predict_gbm(fit.result, fit.booster_bytes, sweep).to_numpy()
    assert np.all(np.diff(predictions) >= -1e-12), f"{backend}: the constraint did not hold"


LICENCE_BANDING = Banding(
    id=uuid4(), slug="licence-years", dataset_id=uuid4(), version=1,
    column="licence_years", method=BandingMethod.MANUAL,
    boundaries=(0.0, 2.0, 5.0, 10.0, 50.0),
    labels=("0-1", "2-4", "5-9", "10-49"),
)


def _licence_data(n: int = 8_000, seed: int = 20260817) -> pl.DataFrame:
    """A book whose frequency falls with licence years — the effect the constraint names."""
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.1, 1.0, n)
    years = rng.uniform(0.0, 49.0, n)
    eta = np.log(exposure) - 1.4 - 0.06 * years
    return pl.DataFrame({
        "exposure_years": exposure,
        "licence_years": years,
        "claim_count": rng.poisson(np.exp(eta)).astype(float),
    })


@pytest.mark.req("FR-122")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_monotone_direction_holds_on_a_banded_factor(backend: str) -> None:
    """A banding is **ordered**, so FR-122 applies to it — `02` §4.4's own example is a
    monotone constraint on `driver_age_banded`, and `WF-698` C7 declares one.

    The order has to come from the Banding artifact. Encoding the levels with a plain
    `sorted()` puts `"10-49"` second, between `"0-1"` and `"2-4"`, so a decreasing
    constraint would hold in the alphabet and mean nothing about licence years — and the
    fit would still succeed, still persist `-1`, and still look right. The labels here are
    chosen so the two orders differ; sweeping the bands in the artifact's order is the only
    check that notices.

    Found by the `WF-698` journey test on 2026-08-17: the guard refused this constraint
    outright, because the encoding it was defending against was the module's own.
    """
    banded = _factor(
        "licence_years_banded", "licence_years", type=FactorType.BANDING,
        banding_id=LICENCE_BANDING.id,
        monotonic_direction=MonotonicDirection.DECREASING,
        monotonic_rationale="claim frequency falls with driving experience",
    )
    bandings = {LICENCE_BANDING.id: LICENCE_BANDING}
    spec = _spec(backend, response_column="claim_count", factors=(banded.id,))
    fit = fit_gbm(_licence_data(), spec, [banded], bandings=bandings)

    assert sorted(LICENCE_BANDING.labels) != list(LICENCE_BANDING.labels), (
        "the labels no longer distinguish artifact order from alphabetical order, so this "
        "test would pass against the bug it exists for"
    )
    codes = fit.result.categorical_maps["licence_years_banded"]
    assert sorted(codes, key=lambda level: codes[level]) == list(LICENCE_BANDING.labels)

    position = fit.result.feature_order.index("licence_years_banded")
    assert fit.result.monotone_constraints[position] == -1

    # One row per band, swept in the artifact's order, at the midpoint of each.
    midpoints = [
        (lower + upper) / 2
        for lower, upper in zip(
            LICENCE_BANDING.boundaries, LICENCE_BANDING.boundaries[1:], strict=False
        )
    ]
    sweep = pl.DataFrame({
        "exposure_years": np.ones(len(midpoints)),
        "licence_years": midpoints,
    })
    predictions = predict_gbm(
        fit.result, fit.booster_bytes, sweep, [banded], bandings=bandings
    ).to_numpy()
    assert np.all(np.diff(predictions) <= 1e-12), f"{backend}: the constraint did not hold"


@pytest.mark.req("FR-122")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_monotone_direction_on_an_unordered_categorical_is_refused(backend: str) -> None:
    """"Increasing in `area`" is not a claim that can be true.

    The backends accept the constraint and apply it to whatever integer codes the levels
    happened to receive, so the model becomes monotone in an ordering nobody chose and the
    artifact records a direction that reads as an actuarial judgement.
    """
    factors = [
        _factor("area", "area", monotonic_direction=MonotonicDirection.INCREASING,
                monotonic_rationale="deliberately nonsensical — area is unordered"),
        _factor("driv_age", "driv_age"),
    ]
    with pytest.raises(GbmFitError, match="area"):
        fit_gbm(_frequency_data(), _spec(backend, factors=tuple(f.id for f in factors)), factors)


@pytest.mark.req("FR-124")
@pytest.mark.parametrize("backend", BACKENDS)
def test_early_stopping_without_the_holdout_frame_is_refused(backend: str) -> None:
    """FR-124: early stopping requires a declared holdout, and a declared holdout is
    not the same as one that arrived.

    `GbmSpec` refuses a stopping rule with no `split_ref`; this refuses a caller that
    declared the split and then passed no rows. Without it the backend falls back to
    evaluating on the training set, which is what the requirement forbids — reached by
    omission rather than by asking for it.
    """
    spec = _spec(backend, early_stopping=EarlyStopping(
        on="holdout", metric="poisson-nloglik", rounds=10))
    with pytest.raises(GbmFitError, match="holdout"):
        fit_gbm(_frequency_data(), spec, FACTORS)


@pytest.mark.req("FR-124")
@pytest.mark.parametrize("backend", BACKENDS)
def test_early_stopping_records_the_curve_and_the_iteration_it_chose(backend: str) -> None:
    """FR-124: the chosen iteration count, the full curve and the metric are persisted.

    All three, because each answers a different question at review: which model this is,
    whether it had stopped improving, and against what.
    """
    data = _frequency_data()
    spec = _spec(backend, early_stopping=EarlyStopping(
        on="holdout", metric="poisson-nloglik", rounds=10))
    fit = fit_gbm(data, spec, FACTORS, holdout=_frequency_data(n=3_000, seed=99))
    assert fit.eval_curve
    assert fit.result.best_iteration >= 1
    assert {point.metric for point in fit.eval_curve} == {"poisson-nloglik"}
    # FR-174 asks for **both** partitions, and FR-183 calls one of them alone a
    # defect. A curve on the holdout only cannot show the divergence early stopping exists
    # to catch, which is the whole reason the pair is one row rather than two series.
    assert all(point.holdout is not None for point in fit.eval_curve)
    assert all(point.train is not None for point in fit.eval_curve)


@pytest.mark.req("FR-131")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_categorical_encoding_is_persisted_and_reused(backend: str) -> None:
    """FR-131: silent label-encoding is refused — so the map is part of the artifact.

    Reused rather than recomputed at scoring time: a map derived from the scoring frame
    would renumber the levels whenever a level was absent from it, and every prediction
    after that would be for a different level.
    """
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend), FACTORS)
    assert fit.result.categorical_maps["area"] == {"rural": 0, "urban": 1}

    rural_only = data.filter(pl.col("area") == "rural")
    both = predict_gbm(fit.result, fit.booster_bytes, data)
    subset = predict_gbm(fit.result, fit.booster_bytes, rural_only)
    assert np.allclose(subset.to_numpy(), both.filter(data["area"] == "rural").to_numpy())


@pytest.mark.req("FR-131")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_level_the_model_never_saw_is_refused_at_scoring(backend: str) -> None:
    """A level absent from the persisted map has no code, and inventing one would score it
    as whichever level happens to share the number. The refusal names the factor, the count
    and the position, never the level: a dataset value does not reach an error text (NFR-499)."""
    data = _frequency_data()
    fit = fit_gbm(data, _spec(backend), FACTORS)
    unseen = data.head(5).with_columns(pl.lit("coastal").alias("area"))
    with pytest.raises(GbmFitError, match="never saw") as refused:
        predict_gbm(fit.result, fit.booster_bytes, unseen)
    assert "'area'" in str(refused.value), "control: the factor is still named"
    assert "coastal" not in str(refused.value)


@pytest.mark.req("FR-120")
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_objective_outside_the_supported_set_is_named_not_passed_through(
    backend: str,
) -> None:
    """FR-120 names a closed set, and it is spelled in XGBoost's vocabulary.

    Translating it per backend is what FR-119's "one contract" means: `count:poisson`
    is `poisson` to LightGBM, and a spec that fitted on one backend and failed on the other
    would be a forked contract wearing a shared name.
    """
    spec = _spec(backend, objective=GbmFunctionRef(kind="builtin", name="rank:pairwise"))
    with pytest.raises(GbmFitError, match="rank:pairwise"):
        fit_gbm(_frequency_data(), spec, FACTORS)


@pytest.mark.req("FR-143")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_custom_objective_reference_with_no_artifact_is_refused(backend: str) -> None:
    """The reference is not the loss, and `pricing-core` cannot fetch the difference.

    Until 2026-08-18 this refusal read "Custom Objectives are not built"; they are now, and
    the refusal that remains is ADR-703's. `pricing-core` does not read the objective
    store, so a spec naming a reference with no artifact beside it is a caller that
    resolved nothing, and the message says so rather than failing deeper in.
    """
    spec = _spec(backend, objective=GbmFunctionRef(
        kind="custom", ref="custom_objective:capped-gamma@2"))
    with pytest.raises(GbmFitError, match="custom_objective:capped-gamma@2") as raised:
        fit_gbm(_frequency_data(), spec, FACTORS)
    assert raised.value.code == "OBJECTIVE_NOT_SUPPLIED"


# --------------------------------------------------------------------------------------
# FR-127 — the loss treatment, applied at fit time
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_capped_response_is_capped_as_the_model_is_fitted(backend: str) -> None:
    """FR-127: the cap is applied to the response here, never to the dataset.

    Asserted as an equivalence — fitting capped data with no treatment must give the same
    booster as fitting raw data with the treatment — because that is the property that
    makes one validated Dataset Version serve many capping assumptions.
    """
    data = _frequency_data().with_columns(
        pl.when(pl.int_range(pl.len()) < 20).then(40.0)
        .otherwise(pl.col("claim_count")).alias("claim_count")
    )
    treated = fit_gbm(
        data,
        _spec(backend, loss_treatment=LossTreatment(
            kind="capped", cap_minor=3, restoration_loading=1.02)),
        FACTORS,
    )
    pre_capped = data.with_columns(pl.col("claim_count").clip(upper_bound=3.0))
    plain = fit_gbm(pre_capped, _spec(backend), FACTORS)
    assert treated.result.booster_blob.sha256 == plain.result.booster_blob.sha256

    uncapped = fit_gbm(data, _spec(backend), FACTORS)
    assert uncapped.result.booster_blob.sha256 != treated.result.booster_blob.sha256


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_spliced_lower_part_is_fitted_on_the_rows_at_or_below_the_splice_point(
    backend: str,
) -> None:
    """FR-127 item 2: raw data under `spliced` gives the booster that the rows at or below the
    splice point give under none. Before this slice the subject raises
    `LOSS_TREATMENT_UNIMPLEMENTED`."""
    evidence = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
    data = _frequency_data().with_columns(
        pl.when(pl.int_range(pl.len()) % 7 == 0).then(9.0)
        .otherwise(pl.col("claim_count")).alias("claim_count"),
    )
    spliced = LossTreatment(
        kind="spliced", attachment_minor=2, excess_model="model:upper@1",
        exceed_model="model:exceed@1", evidence_blob=evidence,
    )
    kept = data.filter(pl.col("claim_count") <= 2.0)
    assert 0 < kept.height < data.height
    treated = fit_gbm(
        data,
        _spec(backend, response=ResponseKind.CLAIM_SEVERITY, loss_treatment=spliced),
        FACTORS,
    )
    plain = fit_gbm(kept, _spec(backend, response=ResponseKind.CLAIM_SEVERITY), FACTORS)
    assert treated.result.booster_blob.sha256 == plain.result.booster_blob.sha256
    assert treated.result.rows == kept.height
    assert treated.result.rows_excluded_above_splice_point == data.height - kept.height
    assert plain.result.rows_excluded_above_splice_point is None


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("response", [ResponseKind.CLAIM_SEVERITY, ResponseKind.BURNING_COST])
def test_an_excess_response_is_the_layer_as_the_model_is_fitted(
    backend: str, response: ResponseKind
) -> None:
    """The capped test's equivalence for `excess`: raw data under the treatment gives the booster
    that hand-transformed data gives under none. Severity: rows whose average claim (a positive
    one) is at or below the attachment are left out. Burning cost, one claim per row: all rows
    stay; its exposure is a declared unit weight `w`, on both sides, so the layer is cut on the
    amount as recorded (#1507, 7479725932). Before this commit the subject raises
    `LOSS_TREATMENT_UNIMPLEMENTED`."""
    evidence = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
    severity = response is ResponseKind.CLAIM_SEVERITY
    data = _frequency_data().with_columns(
        pl.when(pl.int_range(pl.len()) % 7 == 0).then(9.0)
        .otherwise(pl.col("claim_count")).alias("claim_count"),
        pl.lit(1.0).alias("n"),
        pl.lit(1.0).alias("w"),
    )
    weight = {} if severity else {"weight": WeightSpec(kind="column", column="w")}
    treatment = LossTreatment(
        kind="excess", attachment_minor=1, limit_minor=3, evidence_blob=evidence,
        claim_count_column=None if severity else "n",
    )
    layer = pl.col("claim_count").sub(1.0).clip(0.0, 3.0)
    kept = data
    if severity:
        kept = data.filter(~((pl.col("claim_count") > 0.0) & (pl.col("claim_count") <= 1.0)))
    by_hand = kept.with_columns(layer.alias("claim_count"))
    treated = fit_gbm(
        data, _spec(backend, response=response, loss_treatment=treatment, **weight), FACTORS
    )
    plain = fit_gbm(by_hand, _spec(backend, response=response, **weight), FACTORS)
    assert treated.result.booster_blob.sha256 == plain.result.booster_blob.sha256
    untreated = fit_gbm(data, _spec(backend, response=response, **weight), FACTORS)
    assert untreated.result.booster_blob.sha256 != treated.result.booster_blob.sha256
    assert (treated.result.rows_excluded_at_or_below_attachment is not None) is severity
    if severity:
        assert treated.result.rows_excluded_at_or_below_attachment == data.height - kept.height


@pytest.mark.req("FR-123")
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_interaction_group_naming_an_unknown_feature_is_refused(backend: str) -> None:
    """FR-123's constraint is positional once it reaches either backend, and both
    **ignore** a name that matches no feature.

    Ignored means the group silently permits what it was written to forbid — the failure
    mode of a constraint is that nothing happens, and nothing happening looks exactly like
    a constraint that was satisfied.
    """
    spec = _spec(backend, interaction_constraints=(("driv_age", "vehicle_group"),))
    with pytest.raises(GbmFitError, match="vehicle_group"):
        fit_gbm(_frequency_data(), spec, FACTORS)


@pytest.mark.req("FR-123")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_declared_interaction_group_reaches_the_backend(backend: str) -> None:
    """The happy path, because the refusal above proves only the refusal.

    Permitting interaction only *within* `{area, driv_age}` is the whole feature set here,
    so the constraint cannot change the answer — what is being asserted is that both
    libraries accept the translated form rather than rejecting the parameter, which is the
    part that differs between them.
    """
    spec = _spec(backend, interaction_constraints=(("area", "driv_age"),))
    fit = fit_gbm(_frequency_data(), spec, FACTORS)
    assert fit.result.feature_order == ("area", "driv_age")


_CROSS_FACTORS = [_factor(name, name) for name in "abcd"]
_GROUPS = (("a", "b"), ("c", "d"))


def _cross_group_data(n: int, seed: int) -> pl.DataFrame:
    """A Poisson book whose whole signal is an `a * c` interaction, across the two groups.

    There is no main effect of any feature, so a booster that may not combine `a` with `c`
    has nothing to fit but the intercept, and one that may combine them predicts very
    differently. (`GbmSpec` refuses a group of one feature, so each group names two.)
    """
    rng = np.random.default_rng(seed)
    a, b, c, d = (rng.uniform(-1.0, 1.0, n) for _ in range(4))
    exposure = rng.uniform(0.5, 1.0, n)
    eta = np.log(exposure) - 1.0 + 1.2 * np.sign(a) * np.sign(c)
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "a": a,
            "b": b,
            "c": c,
            "d": d,
            "claim_count": rng.poisson(np.exp(eta)).astype(float),
        }
    )


def _split_paths(backend: str, booster: bytes, feature_order: tuple[str, ...]) -> list[set[str]]:
    """The set of features split on along every root-to-leaf path of every tree."""
    paths: list[set[str]] = []

    def name(split: object) -> str:
        return feature_order[split] if isinstance(split, int) else str(split)

    if backend == "xgboost":
        import json

        import xgboost as xgb

        loaded = xgb.Booster()
        loaded.load_model(bytearray(booster))
        by_index = {f"f{i}": feature for i, feature in enumerate(feature_order)}

        def walk_xgb(node: dict[str, Any], above: frozenset[str]) -> None:
            children = node.get("children")
            if not children:
                paths.append(set(above))
                return
            split = str(node["split"])
            here = above | {by_index.get(split, split)}
            for child in children:
                walk_xgb(child, here)

        for tree in loaded.get_dump(dump_format="json"):
            walk_xgb(json.loads(tree), frozenset())
    else:
        import lightgbm as lgb

        def walk_lgb(node: dict[str, Any], above: frozenset[str]) -> None:
            if "left_child" not in node:
                paths.append(set(above))
                return
            here = above | {name(node["split_feature"])}
            walk_lgb(node["left_child"], here)
            walk_lgb(node["right_child"], here)

        for tree in lgb.Booster(model_str=booster.decode()).dump_model()["tree_info"]:
            walk_lgb(tree["tree_structure"], frozenset())
    return paths


@pytest.mark.req("FR-123")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_constrained_booster_has_no_cross_group_split(backend: str) -> None:
    """The constraint's effect, read from the trees, not from the library accepting it.

    `test_a_declared_interaction_group_reaches_the_backend` uses a group that is the whole
    feature set, so it cannot fail if the constraint never reaches the backend. Here the
    groups `(a, b)` and `(c, d)` forbid every root-to-leaf path that splits on a feature of each,
    on data whose only signal is an `a * c` interaction. The unconstrained fit must contain such
    a path (else the walker proves nothing) and must predict differently on a holdout.
    """
    train = _cross_group_data(6_000, 20261105)
    holdout = _cross_group_data(2_000, 20261106)
    hyper = {"max_depth": 4, "eta": 0.2, "num_boost_round": 60}
    constrained_spec = _spec(
        backend,
        hyperparameters=hyper,
        interaction_constraints=_GROUPS,
        factors=tuple(f.id for f in _CROSS_FACTORS),
    )
    free_spec = _spec(
        backend, hyperparameters=hyper, factors=tuple(f.id for f in _CROSS_FACTORS)
    )
    constrained = fit_gbm(train, constrained_spec, _CROSS_FACTORS)
    free = fit_gbm(train, free_spec, _CROSS_FACTORS)

    order = constrained.result.feature_order
    assert order == ("a", "b", "c", "d")
    constrained_paths = _split_paths(backend, constrained.booster_bytes, order)
    free_paths = _split_paths(backend, free.booster_bytes, order)

    def crosses(path: set[str]) -> bool:
        return bool(path & set(_GROUPS[0])) and bool(path & set(_GROUPS[1]))

    assert any(crosses(p) for p in free_paths), "the unconstrained fit never crosses the groups"
    assert constrained_paths
    assert not [p for p in constrained_paths if crosses(p)], "a path splits on both groups"

    mu_constrained = predict_gbm(
        constrained.result, constrained.booster_bytes, holdout, _CROSS_FACTORS
    ).to_numpy()
    mu_free = predict_gbm(free.result, free.booster_bytes, holdout, _CROSS_FACTORS).to_numpy()
    assert float(np.mean(np.abs(mu_constrained - mu_free))) > 0.05


# --------------------------------------------------------------------------------------
# FR-174 — GBM diagnostics
# --------------------------------------------------------------------------------------


def _diagnose(  # type: ignore[no-untyped-def]
    backend: str,
    factors: list[Factor] | None = None,
    *,
    data: pl.DataFrame | None = None,
    bandings: dict[Any, Banding] | None = None,
    groupings: dict[Any, Grouping] | None = None,
    **over: object,
):
    """The established diagnostics driver.

    `data` overrides both partitions with **one** deterministic frame. Two independent
    random draws cannot pin down an exposure profile, and the tests below assert on the
    exact share the sweep reports — so a caller checking arithmetic passes the frame it
    constructed rather than trusting a second draw to resemble the first.

    Any further keywords pass through to `compute_gbm_diagnostics`, which is what lets a
    caller supply both its own frame and a diagnostics option — the combination neither
    this helper nor `_diagnose_wide` offered on its own.
    """
    from pricing_core.modelling import compute_gbm_diagnostics

    use = factors or FACTORS
    if data is None:
        train, holdout = _frequency_data(), _frequency_data(n=3_000, seed=4242)
    else:
        train = holdout = data
    spec = _spec(backend, factors=tuple(f.id for f in use))
    fit = fit_gbm(train, spec, use, bandings=bandings, groupings=groupings)
    return fit, compute_gbm_diagnostics(
        fit.result, fit.booster_bytes, spec, use,
        train=train, holdout=holdout, eval_curve=fit.eval_curve,
        bandings=bandings, groupings=groupings,
        **over,  # type: ignore[arg-type]
    )


def _curve_for(diagnostics, factor_slug: str):  # type: ignore[no-untyped-def]
    """The one partial-dependence curve for a factor, or a failure naming what was there.

    A bare `[0]` on an empty list raises `IndexError` and tells the reader nothing about
    which factors the diagnostics actually carried.
    """
    assert diagnostics.gbm is not None
    for curve in diagnostics.gbm.partial_dependence:
        if curve.factor == factor_slug:
            return curve
    available = [curve.factor for curve in diagnostics.gbm.partial_dependence]
    raise AssertionError(f"no curve for {factor_slug!r}; got {available}")


@pytest.mark.req("FR-183")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_gbm_reports_both_partitions_through_the_same_code_as_a_glm(backend: str) -> None:
    """FR-171 says the universal diagnostics are for *all model types*, and
    FR-183 says both partitions or it is a defect.

    Both hold here because `_partition` takes `mu` and knows nothing about how it was
    produced — the same function computes a GLM's A/E and a GBM's. Two implementations
    would drift, and FR-186's comparison would then be two conventions placed side by
    side rather than a comparison.
    """
    _, diagnostics = _diagnose(backend)
    assert diagnostics.universal.train.ae_overall > 0
    assert diagnostics.universal.holdout.ae_overall > 0
    assert diagnostics.universal.train.ae_by_factor
    assert diagnostics.glm is None
    assert diagnostics.gbm is not None


@pytest.mark.req("FR-174")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_three_split_importances_are_reported_and_cover_is_honest(backend: str) -> None:
    """FR-174 asks for gain, cover and frequency.

    LightGBM exposes `split` and `gain` and **no cover**, so `cover` is `None` there rather
    than zero. A zero would read as a measurement — "this feature covered no rows" — when
    the truth is that the backend does not report the quantity at all.
    """
    _, diagnostics = _diagnose(backend)
    assert diagnostics.gbm is not None
    importances = {i.feature: i for i in diagnostics.gbm.importances}
    assert set(importances) == {"area", "driv_age"}
    assert importances["driv_age"].gain > 0
    if backend == "xgboost":
        assert importances["driv_age"].cover is not None
    else:
        assert all(i.cover is None for i in diagnostics.gbm.importances)


@pytest.mark.req("FR-174")
@pytest.mark.parametrize("backend", BACKENDS)
def test_permutation_importance_degrades_the_holdout_when_signal_is_destroyed(
    backend: str,
) -> None:
    """FR-174's permutation importance answers a different question from split
    importance: what would this model lose if the variable were noise.

    Asserted as a *degradation*, on the holdout, for a factor the data-generating process
    actually uses — if shuffling `driv_age` did not hurt, either the model never learned it
    or the permutation never reached the feature.
    """
    _, diagnostics = _diagnose(backend)
    assert diagnostics.gbm is not None
    by_feature = {p.feature: p for p in diagnostics.gbm.permutation_importances}
    assert by_feature["driv_age"].degradation > 0
    assert by_feature["driv_age"].permuted > by_feature["driv_age"].baseline


@pytest.mark.req("FR-174")
@pytest.mark.req("FR-181")
@pytest.mark.parametrize("backend", BACKENDS)
def test_partial_dependence_shares_are_exposure_and_not_row_counts(backend: str) -> None:
    """A frame where the two definitions disagree by construction.

    `rare` has few rows and almost all the exposure; `common` has most of the rows and
    almost none. A row-count share ranks and reports them one way and an exposure share the
    other, so this test can only pass under one of the two definitions — which the previous
    `sum == approx(1.0)` assertion could not distinguish, and did not.
    """
    n_common, n_rare = 400, 20
    frame = pl.DataFrame(
        {
            "area": ["common"] * n_common + ["rare"] * n_rare,
            "driv_age": [40.0] * (n_common + n_rare),
            "exposure_years": [0.01] * n_common + [10.0] * n_rare,
            "claim_count": [0.0] * n_common + [1.0] * n_rare,
        }
    )
    _, diagnostics = _diagnose(backend, data=frame)
    curve = _curve_for(diagnostics, "area")
    share = {point.value: point.exposure_share for point in curve.points}

    # Row counts: common 0.952, rare 0.048. Exposure: common 4.0/204.0 = 0.0196,
    # rare 200.0/204.0 = 0.980. The two orderings are opposite.
    assert share["rare"] > share["common"]
    assert share["rare"] == pytest.approx(200.0 / 204.0, abs=1e-6)
    assert share["common"] == pytest.approx(4.0 / 204.0, abs=1e-6)
    assert sum(share.values()) == pytest.approx(1.0)


@pytest.mark.req("FR-174")
@pytest.mark.req("FR-181")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_numeric_partial_dependence_point_carries_the_exposure_at_that_value(
    backend: str,
) -> None:
    """`1.0 / len(labels)` was not a wrong weighting; it was no measurement at all.

    Every point on a numeric curve claimed identical exposure regardless of where the
    portfolio sat, so a chart showed a confidently flat exposure profile for a book that
    was concentrated at one end of the range.
    """
    n = 400
    # Age is uniform on the grid, but exposure is concentrated in the young half, so a
    # per-cell exposure share must be visibly non-uniform while the row counts are flat.
    ages = [float(20 + (i % 40)) for i in range(n)]
    frame = pl.DataFrame(
        {
            "area": ["urban" if i % 2 else "rural" for i in range(n)],
            "driv_age": ages,
            "exposure_years": [5.0 if age < 40 else 0.05 for age in ages],
            "claim_count": [1.0 if age < 40 else 0.0 for age in ages],
        }
    )
    _, diagnostics = _diagnose(backend, data=frame)
    curve = _curve_for(diagnostics, "driv_age")
    shares = [point.exposure_share for point in curve.points]

    assert len(set(shares)) > 1, "every point carried the same share — the constant is back"
    assert sum(shares) == pytest.approx(1.0)
    assert max(shares) > 10 * min(shares)


def _age_banding() -> Banding:
    """Four bands over `driv_age`, cut so every band holds ten of the forty ages."""
    return Banding(
        id=uuid4(), slug="age-bands", dataset_id=uuid4(), version=1,
        column="driv_age", method=BandingMethod.MANUAL,
        boundaries=(20.0, 30.0, 40.0, 50.0, 60.0),
        labels=("20-29", "30-39", "40-49", "50-59"),
    )


def _region_grouping() -> Grouping:
    """Six regions behind two groups."""
    return Grouping(
        id=uuid4(), slug="region-inland-coastal", dataset_id=uuid4(), version=1,
        column="region", method=GroupingMethod.MANUAL,
        mapping={
            "north": "inland", "south": "inland", "east": "inland",
            "west": "coastal", "centre": "coastal", "coast": "coastal",
        },
        unseen_level_behaviour=UnseenLevelBehaviour.ERROR,
    )


@pytest.mark.req("FR-175")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_banded_factor_has_one_partial_dependence_point_per_band(backend: str) -> None:
    """The curve's axis must be the axis the model was fitted on.

    Forty integer ages behind four bands produced forty points labelled `20`, `21`, ...
    — a chart of the raw column, not of the factor. One point per band, labelled with the
    band, is what a reviewer comparing the curve against the fitted factor needs.
    """
    n = 400
    ages = [float(20 + (i % 40)) for i in range(n)]
    frame = pl.DataFrame(
        {
            "driv_age": ages,
            "exposure_years": [1.0] * n,
            "claim_count": [1.0 if age < 40 else 0.0 for age in ages],
        }
    )
    banding = _age_banding()
    factors = [
        _factor("driv_age", "driv_age", type=FactorType.BANDING, banding_id=banding.id)
    ]
    _, diagnostics = _diagnose(
        backend, factors, data=frame, bandings={banding.id: banding}
    )
    curve = _curve_for(diagnostics, "driv_age")

    assert len(curve.points) == 4, [point.value for point in curve.points]
    assert {point.value for point in curve.points} == set(banding.labels)
    assert sum(point.exposure_share for point in curve.points) == pytest.approx(1.0)


@pytest.mark.req("FR-175")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_grouped_factor_has_one_partial_dependence_point_per_group(backend: str) -> None:
    """Six regions behind two groups is two points, labelled with the groups.

    Asserted separately from the banding case because the two take different arms of
    `resolve_factors`'s type dispatch, and a fix that handles intervals and not
    membership would pass the banding test alone.
    """
    regions = ["north", "south", "east", "west", "centre", "coast"]
    n = 420
    values = [regions[i % len(regions)] for i in range(n)]
    frame = pl.DataFrame(
        {
            "region": values,
            "exposure_years": [1.0] * n,
            "claim_count": [
                1.0 if v in ("north", "south", "east") else 0.0 for v in values
            ],
        }
    )
    grouping = _region_grouping()
    factors = [
        _factor("region", "region", type=FactorType.GROUPING, grouping_id=grouping.id)
    ]
    _, diagnostics = _diagnose(
        backend, factors, data=frame, groupings={grouping.id: grouping}
    )
    curve = _curve_for(diagnostics, "region")

    assert {point.value for point in curve.points} == {"inland", "coastal"}
    assert sum(point.exposure_share for point in curve.points) == pytest.approx(1.0)


@pytest.mark.req("FR-174")
@pytest.mark.parametrize("backend", BACKENDS)
def test_monotonicity_is_verified_on_the_fitted_response_not_assumed(backend: str) -> None:
    """FR-174: *that the fitted response actually respects declared constraints*.

    A constraint is a parameter handed to a library. What makes it true of this model is
    that something swept the factor and looked — which is also what
    `TransparencyArtifact.monotonicity_verified` will report upward under R3.
    """
    factors = [
        _factor("area", "area"),
        _factor("driv_age", "driv_age", monotonic_direction=MonotonicDirection.INCREASING,
                monotonic_rationale="claim frequency rises with age in this book"),
    ]
    _, diagnostics = _diagnose(backend, factors)
    assert diagnostics.gbm is not None
    checks = {c.factor: c for c in diagnostics.gbm.monotonicity}
    assert set(checks) == {"driv_age"}, "a factor with no declared direction has nothing to verify"
    assert checks["driv_age"].holds
    assert checks["driv_age"].declared == "increasing"


@pytest.mark.req("FR-185")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_boosted_models_parameter_count_is_its_leaves(backend: str) -> None:
    """FR-185 records a fitted-parameter count on every fit, and a GBM has no
    coefficient vector.

    Counting factors instead would report a stump and a thousand deep trees as equally
    complex, which is precisely the comparison exposure-per-parameter exists to make.
    """
    _, diagnostics = _diagnose(backend)
    assert diagnostics.gbm is not None
    assert diagnostics.complexity.factor_count == 2
    assert diagnostics.complexity.parameter_count > 100
    assert diagnostics.complexity.exposure_per_parameter is not None
    assert diagnostics.gbm.tree_count == 40
    assert diagnostics.gbm.max_depth <= 3


# --------------------------------------------------------------------------------------
# FR-143, FR-144, FR-145, FR-146, FR-152, FR-153, FR-154, FR-163 — fitting under a Custom Objective
# --------------------------------------------------------------------------------------


def _custom(
    template: ObjectiveTemplate = ObjectiveTemplate.POISSON,
    *,
    slug: str = "capped-gamma",
    version: int = 2,
    status: ObjectiveStatus = ObjectiveStatus.APPROVED,
    **over: object,
) -> CustomObjective:
    """A fittable Custom Objective, defaulting to the template's own applicability.

    `status` defaults past `draft` and so a `certificate_id` is required — the contract
    refuses one without it, which is FR-146 and is tested where it lives.
    """
    fields: dict[str, object] = {
        "id": uuid4(), "slug": slug, "version": version, "template": template,
        "params": dict(_DEFAULTS.get(template, {})),
        "applicability": TEMPLATE_APPLICABILITY[template],
        "status": status, "certificate_id": uuid4(),
    }
    fields.update(over)
    return CustomObjective(**fields)  # type: ignore[arg-type]


#: Parameters for the templates used below. The catalogue's own defaults are resolved at
#: compile time; these are the ones with no default worth guessing at.
_DEFAULTS: dict[ObjectiveTemplate, dict[str, float]] = {
    ObjectiveTemplate.FOCAL_BINOMIAL: {"gamma": 2.0},
}


def _custom_spec(backend: str, objective: CustomObjective, **over: object) -> GbmSpec:
    fields: dict[str, object] = {
        "objective": GbmFunctionRef(
            kind="custom",
            ref=f"custom_objective:{objective.slug}@{objective.version}",
        ),
        "response": ResponseKind.CLAIM_COUNT,
    }
    fields.update(over)
    return _spec(backend, **fields)


@pytest.mark.req("FR-129")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_custom_objective_prediction_scales_exactly_with_exposure(backend: str) -> None:
    """FR-129's test again, and it is not a duplicate of the builtin one.

    A custom objective changes *who applies the inverse link* on both backends at once:
    XGBoost's `predict` transforms under a builtin objective and cannot under a callable
    one, having been handed gradients and no link. Both branches of `predict_gbm` are
    therefore on a different path here from the one the builtin test exercises, and a
    branch that returned the raw margin would come back as a ratio of `exp(log 2)` — no,
    of 1, because the margin is additive and the exposure doubling is not in it at all.
    """
    data = _frequency_data()
    objective = _custom()
    fit = fit_gbm(data, _custom_spec(backend, objective), FACTORS, objective=objective)

    single = predict_gbm(fit.result, fit.booster_bytes, data)
    doubled = predict_gbm(
        fit.result, fit.booster_bytes,
        data.with_columns(pl.col("exposure_years") * 2.0),
    )
    ratio = (doubled / single).to_numpy()
    assert np.allclose(ratio, 2.0, rtol=1e-5), f"{backend}: exposure is not in the score"


@pytest.mark.req("FR-143")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_custom_poisson_reproduces_the_observed_claim_total(backend: str) -> None:
    """The `poisson` template *is* `count:poisson`, so the fit it produces must be one.

    Total predicted claims against total observed is the check an actuary makes first, and
    it is the one that fails loudly when the offset, the link or the gradient is wrong —
    each of which is on a different code path here from the builtin fit.
    """
    data = _frequency_data()
    objective = _custom()
    fit = fit_gbm(data, _custom_spec(backend, objective), FACTORS, objective=objective)

    predicted = predict_gbm(fit.result, fit.booster_bytes, data).sum()
    observed = float(data["claim_count"].sum())
    assert predicted == pytest.approx(observed, rel=0.05), f"{backend}: {predicted} vs {observed}"


@pytest.mark.req("FR-130")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_artifact_records_who_applies_the_inverse_link(backend: str) -> None:
    """`inverse_link` is a claim about the *library*, not about the model's link function.

    All four combinations below are log-link Poisson models and only one of them leaves the
    transform to the backend. Recording the link instead of who applies it would have made
    these four indistinguishable, and scoring would have had to guess.
    """
    data = _frequency_data()
    objective = _custom()

    builtin = fit_gbm(data, _spec(backend), FACTORS).result
    custom = fit_gbm(
        data, _custom_spec(backend, objective), FACTORS, objective=objective
    ).result

    assert builtin.inverse_link == (None if backend == "xgboost" else "exp")
    assert custom.inverse_link == "exp"


def _conversion_data(n: int = 6_000, seed: int = 20260818) -> pl.DataFrame:
    """A binomial book with a strong signal, so the fitted scores leave `f = 0` behind.

    That matters for the test below: `exp(f)` and `1 / (1 + exp(-f))` agree to within 1% at
    `f = 0`, so a book that produced scores near zero would hide the defect this data
    exists to expose.
    """
    rng = np.random.default_rng(seed)
    urban = rng.integers(0, 2, n)
    age = rng.integers(18, 80, n)
    eta = 1.4 + 1.2 * urban + 0.04 * (age - 40)
    return pl.DataFrame(
        {
            "exposure_years": np.ones(n),
            "area": ["urban" if u else "rural" for u in urban],
            "driv_age": age.astype(float),
            "claim_count": rng.binomial(1, 1.0 / (1.0 + np.exp(-eta))).astype(float),
        }
    )


@pytest.mark.req("FR-130")
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("custom", [False, True], ids=["builtin", "custom"])
def test_a_binomial_model_is_scored_through_its_own_link(backend: str, custom: bool) -> None:
    """A probability is at most one, and until 2026-08-18 LightGBM's were not.

    `predict_gbm`'s LightGBM branch exponentiated the raw score unconditionally, so a
    `binary:logistic` model returned `exp(f)` — above 1 for every row the model thought
    likely, which is most of them on this book. The builtin case here is the regression
    test for that defect; the custom case is `focal_binomial`, the one template whose
    inverse link is not `exp`, and it fails the same way if the link is assumed.
    """
    data = _conversion_data()
    objective = _custom(ObjectiveTemplate.FOCAL_BINOMIAL, slug="focal-conversion")
    if custom:
        spec = _spec(
            backend,
            objective=GbmFunctionRef(
                kind="custom",
                ref=f"custom_objective:{objective.slug}@{objective.version}",
            ),
            response=ResponseKind.CONVERSION,
            offset=OffsetSpec(kind="none"),
        )
        fit = fit_gbm(data, spec, FACTORS, objective=objective)
    else:
        spec = _spec(
            backend,
            objective=GbmFunctionRef(kind="builtin", name="binary:logistic"),
            offset=OffsetSpec(kind="none"),
        )
        fit = fit_gbm(data, spec, FACTORS)

    assert fit.result.inverse_link == (None if backend == "xgboost" and not custom else "logistic")
    predicted = predict_gbm(fit.result, fit.booster_bytes, data).to_numpy()
    assert predicted.min() > 0.0
    assert predicted.max() <= 1.0, f"{backend}: a probability above one is exp(f), not g(f)"
    urban = data["area"].to_numpy() == "urban"
    assert predicted[urban].mean() > predicted[~urban].mean(), "the signal is not in the score"
    if not custom:
        # A calibrated binomial score averages to the observed rate. Not asserted of the
        # focal objective: down-weighting the examples it already gets right is what
        # `gamma` *is*, and the price of it is a score pulled towards 0.5 — a known
        # property of focal loss, not a defect in the link.
        assert predicted.mean() == pytest.approx(float(data["claim_count"].mean()), abs=0.05)


@pytest.mark.req("FR-153")
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_objective_outside_its_declared_applicability_is_refused(backend: str) -> None:
    """FR-153, on each of the three axes an author can narrow.

    Refused before the fit rather than reported after it: every one of these produces a
    model that converges, and a Poisson loss fitted to severity converges to a number that
    looks like a severity.
    """
    data = _frequency_data()

    severity_only = _custom(ObjectiveTemplate.GAMMA, slug="gamma-severity")
    spec = _custom_spec(backend, severity_only)
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(data, spec, FACTORS, objective=severity_only)
    assert raised.value.code == "OBJECTIVE_NOT_APPLICABLE"
    assert "claim_severity" in str(raised.value)

    other = "lightgbm" if backend == "xgboost" else "xgboost"
    one_backend = _custom(
        applicability=TEMPLATE_APPLICABILITY[ObjectiveTemplate.POISSON].model_copy(
            update={"backends": frozenset({ObjectiveBackend(other)})}
        ),
    )
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(data, _custom_spec(backend, one_backend), FACTORS, objective=one_backend)
    assert raised.value.code == "OBJECTIVE_NOT_APPLICABLE"
    assert other in str(raised.value)

    needs_offset = _custom()
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(
            data,
            _custom_spec(backend, needs_offset, offset=OffsetSpec(kind="none")),
            FACTORS,
            objective=needs_offset,
        )
    assert raised.value.code == "OBJECTIVE_REQUIRES_OFFSET"


@pytest.mark.req("FR-153")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_custom_objective_without_a_declared_response_is_refused(backend: str) -> None:
    """A builtin objective names its family; a custom one does not, and neither may guess.

    `response` is what FR-153's applicability check and the diagnostics deviance are
    both read from — see `objective_family`. Fitting with it unset would mean picking one
    of the five, and the fit would be reported under a family nobody chose.
    """
    objective = _custom()
    spec = _custom_spec(backend, objective, response=None)
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(_frequency_data(), spec, FACTORS, objective=objective)
    assert raised.value.code == "OBJECTIVE_RESPONSE_UNDECLARED"


@pytest.mark.req("FR-163")
@pytest.mark.parametrize(
    "status", [ObjectiveStatus.DRAFT, ObjectiveStatus.DEPRECATED], ids=lambda s: s.value
)
def test_an_objective_that_is_not_fittable_is_refused_by_its_status(
    status: ObjectiveStatus,
) -> None:
    """`02` R4: a model may not be fitted under an uncertified or withdrawn loss.

    Both ends of FR-163's lifecycle, because they fail for opposite reasons — a draft
    has never been certified and a deprecated one has been withdrawn — and a check written
    as `status is not approved` would pass `deprecated` straight through if the enum ever
    gained a member.
    """
    objective = _custom(status=status, certificate_id=None if status is
                        ObjectiveStatus.DRAFT else uuid4())
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(
            _frequency_data(), _custom_spec("xgboost", objective), FACTORS,
            objective=objective,
        )
    assert raised.value.code == "OBJECTIVE_NOT_APPROVED"
    assert status.value in str(raised.value)


@pytest.mark.req("FR-143")
def test_an_artifact_that_is_not_the_one_the_spec_names_is_refused() -> None:
    """The spec's reference and the artifact handed in must be the same objective.

    Not a redundant check: the caller resolves the reference, so nothing between the spec
    and the fit compares them. A model fitted under a loss its own spec does not name
    cannot be reproduced from the spec, which is what a rebuild reads.
    """
    objective = _custom(version=3)
    spec = _spec(
        "xgboost",
        objective=GbmFunctionRef(kind="custom", ref="custom_objective:capped-gamma@2"),
        response=ResponseKind.CLAIM_COUNT,
    )
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(_frequency_data(), spec, FACTORS, objective=objective)
    assert raised.value.code == "OBJECTIVE_REF_MISMATCH"


@pytest.mark.req("FR-143")
def test_an_artifact_supplied_for_a_builtin_spec_is_refused() -> None:
    """Two objectives, one fit. Ignoring either silently is the failure this refuses.

    The artifact would lose, since `spec.objective` is what reaches the backend — and the
    stored result would name the builtin, so nothing downstream could tell that a
    certified loss had been handed in and dropped.
    """
    objective = _custom()
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(_frequency_data(), _spec("xgboost"), FACTORS, objective=objective)
    assert raised.value.code == "OBJECTIVE_NOT_APPLICABLE"
    assert "count:poisson" in str(raised.value)


@pytest.mark.req("FR-154")
@pytest.mark.parametrize("backend", BACKENDS)
def test_early_stopping_under_a_custom_objective_is_refused_by_name(backend: str) -> None:
    """FR-154 is not built, and this is the shape of its absence.

    Under a callable objective both backends hand a builtin metric the raw score rather
    than the transformed prediction, so the metric it stops on is not the metric it names —
    and stopping on the wrong metric produces a model that is merely worse, never one that
    errors. Refused with FR-154 named, so the message says which capability is
    missing.
    """
    objective = _custom()
    spec = _custom_spec(
        backend, objective,
        early_stopping=EarlyStopping(on="holdout", metric="poisson-nloglik", rounds=5),
    )
    with pytest.raises(GbmFitError, match="FR-154") as raised:
        fit_gbm(_frequency_data(), spec, FACTORS, objective=objective)
    assert raised.value.code == "OBJECTIVE_EARLY_STOPPING_UNSUPPORTED"


# --------------------------------------------------------------------------------------
# FR-159 / FR-160 — `eval_metrics` honoured, early stopping on a custom metric
# --------------------------------------------------------------------------------------

_METRIC_REF = "custom_metric:poisson-nll@1"


def _metric(
    template: ObjectiveTemplate = ObjectiveTemplate.POISSON,
    *,
    slug: str = "poisson-nll",
    version: int = 1,
    status: MetricStatus = MetricStatus.APPROVED,
    **over: object,
) -> CustomMetric:
    """A fittable Custom Metric, defaulting to the template's own applicability.

    Mirrors `_custom` above (the same defaulting-past-`draft` reasoning applies): a
    `status` past `draft` needs a `certificate_id`, supplied unconditionally here since
    `draft` tolerates one too.
    """
    fields: dict[str, object] = {
        "id": uuid4(), "slug": slug, "version": version, "template": template,
        "params": dict(_DEFAULTS.get(template, {})),
        "applicability": TEMPLATE_APPLICABILITY[template],
        "direction": MetricDirection.LOWER_IS_BETTER,
        "status": status, "certificate_id": uuid4(),
    }
    fields.update(over)
    return CustomMetric(**fields)  # type: ignore[arg-type]


@pytest.mark.req("FR-160")
@pytest.mark.parametrize("backend", BACKENDS)
def test_early_stopping_on_a_custom_metric_is_allowed_under_a_custom_objective(
    backend: str,
) -> None:
    """The refusal FR-154 was deferred behind is retired for a metric the spec names.

    `evaluate_metric` is written against the raw score by construction, so the reason the
    unconditional refusal gave — a builtin metric silently sees the wrong quantity under a
    callable objective — never applied to a custom one.
    """
    objective = _custom()
    metric = _metric()
    spec = _custom_spec(
        backend, objective,
        eval_metrics=(GbmFunctionRef(kind="custom", ref=_METRIC_REF),),
        early_stopping=EarlyStopping(on="holdout", metric=_METRIC_REF, rounds=5),
    )
    fit = fit_gbm(
        _frequency_data(), spec, FACTORS, holdout=_frequency_data(n=3_000, seed=99),
        objective=objective, metrics={_METRIC_REF: metric},
    )
    assert fit.result.best_iteration is not None
    assert fit.eval_curve
    assert {point.metric for point in fit.eval_curve} == {_METRIC_REF}
    assert all(point.holdout is not None for point in fit.eval_curve)
    assert all(point.train is not None for point in fit.eval_curve)


@pytest.mark.req("FR-160")
@pytest.mark.parametrize("backend", BACKENDS)
def test_early_stopping_on_a_builtin_metric_is_still_refused_under_a_custom_objective(
    backend: str,
) -> None:
    """The narrowing must not become a removal — the raw-score problem is unchanged for a
    metric the spec did not name as one of its own `eval_metrics`.

    A *different* Custom Metric is declared on the same spec, so this also proves the
    refusal is keyed on the named metric matching a declared ref, not on whether any
    Custom Metric is declared at all.
    """
    objective = _custom()
    metric = _metric()
    spec = _custom_spec(
        backend, objective,
        eval_metrics=(GbmFunctionRef(kind="custom", ref=_METRIC_REF),),
        early_stopping=EarlyStopping(on="holdout", metric="poisson-nloglik", rounds=5),
    )
    with pytest.raises(GbmFitError, match="FR-154") as raised:
        fit_gbm(
            _frequency_data(), spec, FACTORS, objective=objective, metrics={_METRIC_REF: metric}
        )
    assert raised.value.code == "OBJECTIVE_EARLY_STOPPING_UNSUPPORTED"


_OTHER_METRIC_REF = "custom_metric:poisson-nll-other@1"


@pytest.mark.req("FR-160")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_second_custom_eval_metric_survives_early_stopping_on_the_first(
    backend: str,
) -> None:
    """A declared custom eval metric the fit does not stop on must still reach the curve.

    LightGBM's early-stopping callback can only target "the first metric" by *name*
    (`first_metric_only`), never one by name — but `first_metric_only` decides which
    metric *drives the stop*, not which metrics are *reported*. Nothing before this test
    declared more than one custom eval metric on the same spec, so a version of this
    module that mistook the first for a license to drop the second passed every other
    test in this file. `gbm.py`'s own module docstring commits to FR-119's "one
    contract, two backends" — this pins that XGBoost and LightGBM agree here, and that
    stopping still lands on the iteration a single-metric fit would choose, not on
    whichever metric happens to be first in `metrics`' insertion order.
    """
    metric = _metric()
    other = _metric(slug="poisson-nll-other")
    holdout = _frequency_data(n=3_000, seed=99)
    # Enough rounds, and an aggressive enough learning rate, that the holdout genuinely
    # overfits before the round cap — otherwise "stopped at the cap" and "stopped because
    # of the named metric" are indistinguishable.
    hyperparameters = {"max_depth": 6, "eta": 0.3, "num_boost_round": 300}
    spec = _spec(
        backend, response=ResponseKind.CLAIM_COUNT, hyperparameters=hyperparameters,
        eval_metrics=(
            GbmFunctionRef(kind="custom", ref=_METRIC_REF),
            GbmFunctionRef(kind="custom", ref=_OTHER_METRIC_REF),
        ),
        early_stopping=EarlyStopping(on="holdout", metric=_METRIC_REF, rounds=5),
    )
    fit = fit_gbm(
        _frequency_data(), spec, FACTORS, holdout=holdout,
        metrics={_METRIC_REF: metric, _OTHER_METRIC_REF: other},
    )
    assert {point.metric for point in fit.eval_curve} == {_METRIC_REF, _OTHER_METRIC_REF}

    solo_spec = spec.model_copy(
        update={"eval_metrics": (GbmFunctionRef(kind="custom", ref=_METRIC_REF),)}
    )
    solo = fit_gbm(
        _frequency_data(), solo_spec, FACTORS, holdout=holdout, metrics={_METRIC_REF: metric}
    )
    assert fit.result.best_iteration == solo.result.best_iteration


@pytest.mark.req("FR-159")
def test_a_custom_eval_metric_that_was_not_supplied_refuses_the_fit() -> None:
    """ADR-703: `pricing-core` does not resolve refs, so an unsupplied one is the
    caller's bug, not a lookup failure to retry."""
    spec = _spec(
        "xgboost", response=ResponseKind.CLAIM_COUNT,
        eval_metrics=(GbmFunctionRef(kind="custom", ref="custom_metric:absent@1"),),
    )
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(_frequency_data(), spec, FACTORS)
    assert raised.value.code == "METRIC_REF_UNRESOLVED"


@pytest.mark.req("FR-159")
def test_a_metric_whose_applicability_excludes_the_backend_refuses_the_fit() -> None:
    lightgbm_only = _metric(
        applicability=Applicability(
            responses=(ResponseKind.CLAIM_COUNT,),
            backends=(ObjectiveBackend.LIGHTGBM,),
            offset_required=True,
            y_domain=YDomain(min_inclusive=0.0),
        )
    )
    spec = _spec(
        "xgboost", response=ResponseKind.CLAIM_COUNT,
        eval_metrics=(GbmFunctionRef(kind="custom", ref=_METRIC_REF),),
    )
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(_frequency_data(), spec, FACTORS, metrics={_METRIC_REF: lightgbm_only})
    assert raised.value.code == "METRIC_NOT_APPLICABLE"


@pytest.mark.req("FR-159")
def test_a_draft_metric_cannot_be_fitted_with() -> None:
    """FITTABLE_METRIC_STATUSES excludes draft: an uncertified metric is unproven."""
    draft = _metric(status=MetricStatus.DRAFT)
    spec = _spec(
        "xgboost", response=ResponseKind.CLAIM_COUNT,
        eval_metrics=(GbmFunctionRef(kind="custom", ref=_METRIC_REF),),
    )
    with pytest.raises(GbmFitError) as raised:
        fit_gbm(_frequency_data(), spec, FACTORS, metrics={_METRIC_REF: draft})
    assert raised.value.code == "METRIC_NOT_FITTABLE"


@pytest.mark.req("FR-159")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_builtin_eval_metric_reaches_the_backend(backend: str) -> None:
    """The half that needed no FR-154 machinery and was ignored anyway."""
    spec = _spec(backend, eval_metrics=(GbmFunctionRef(kind="builtin", name="poisson-nloglik"),))
    fit = fit_gbm(
        _frequency_data(), spec, FACTORS, holdout=_frequency_data(n=3_000, seed=99)
    )
    assert "poisson-nloglik" in {point.metric for point in fit.eval_curve}


# --------------------------------------------------------------------------------------
# FR-159 / FR-160 — early stopping binds to the metric the **spec** names
#
# Every test above stops on the only metric its spec declares, so "stopped on the named
# metric" and "stopped on whatever the backend picked" were the same observation. These
# construct the combinations where the two come apart, and each asserts *which* metric
# drove the stop — by comparing against the fit whose spec declares that metric alone —
# rather than that the fit succeeded. A fit that stops on the wrong metric always succeeds;
# that is FR-156's whole point.
# --------------------------------------------------------------------------------------

#: Aggressive enough that the holdout genuinely overfits inside the round cap. Without
#: that, every variant "stops at the cap" and the comparisons below are vacuous.
_STOPPING_HYPERPARAMETERS = {"max_depth": 6, "eta": 0.3, "num_boost_round": 300}


@pytest.mark.req("FR-159")
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("stopping_declared_first", [True, False], ids=["first", "last"])
def test_a_second_declared_builtin_does_not_also_drive_early_stopping(
    backend: str, stopping_declared_first: bool
) -> None:
    """Neither backend bound the stop to the spec's metric once `eval_metrics` held two.

    LightGBM: before FR-159 `params["metric"]` held the stopping metric and nothing
    else, so `first_metric_only=False` was harmless. Once a declared `eval_metrics` entry
    joined it, the callback halted as soon as **any** registered metric stalled — a
    stricter rule than the spec states, arrived at by omission.

    XGBoost: `early_stopping_rounds=`'s shorthand takes the *last* metric in insertion
    order, which is the spec's stopping metric only when the spec happens to declare it
    last.

    `mae` and `poisson-nloglik` are chosen because their holdout curves bottom out far
    apart on this book (measured 2026-08-20: 95 against 22 on XGBoost, 66 against 25 on
    LightGBM), and `mae` — the one the spec stops on — is the *later* of the two. A pair
    that stalls together would let both the fixed and the broken binding agree, and the
    test would assert nothing.

    **Both declaration orders**, because each backend's shorthand fails on a different one:
    XGBoost's takes the last metric declared and LightGBM's takes the first, so a single
    order lets whichever backend it happens to suit pass by luck.
    """
    holdout = _frequency_data(n=3_000, seed=99)
    base: dict[str, object] = {
        "response": ResponseKind.CLAIM_COUNT,
        "hyperparameters": dict(_STOPPING_HYPERPARAMETERS),
        "early_stopping": EarlyStopping(on="holdout", metric="mae", rounds=5),
    }
    declared = [
        GbmFunctionRef(kind="builtin", name="mae"),
        GbmFunctionRef(kind="builtin", name="poisson-nloglik"),
    ]
    if not stopping_declared_first:
        declared.reverse()
    both = _spec(backend, eval_metrics=tuple(declared), **base)
    alone = _spec(backend, eval_metrics=(GbmFunctionRef(kind="builtin", name="mae"),), **base)

    reported = fit_gbm(_frequency_data(), both, FACTORS, holdout=holdout)
    solo = fit_gbm(_frequency_data(), alone, FACTORS, holdout=holdout)

    assert reported.result.best_iteration == solo.result.best_iteration
    # …and the second metric is still *reported*: binding the stop is an ordering choice,
    # not a licence to drop what the spec asked to see (FR-159).
    assert {point.metric for point in reported.eval_curve} == {"mae", "poisson-nloglik"}


#: A Custom Metric on a template deliberately unlike the stopping builtin. `quantile` at
#: `alpha=0.9` is a pinball loss on the raw score, whose best round is nowhere near
#: `poisson-nloglik`'s — which is what makes "stopped on the wrong metric" observable at
#: all. A near-copy of the builtin would agree by coincidence and prove nothing.
_QUANTILE_METRIC_REF = "custom_metric:quantile-90@1"


@pytest.mark.req("FR-160")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_declared_custom_metric_does_not_capture_stopping_from_a_named_builtin(
    backend: str,
) -> None:
    """XGBoost bound the stop to the **custom** metric whenever one was also reported.

    `EarlyStopping.after_iteration` takes `list(data_log.keys())[-1]` when no `metric_name`
    is given, and XGBoost appends custom-metric results after the builtin ones — so the
    `early_stopping_rounds=` shorthand, used here until 2026-08-20 whenever stopping named
    a builtin, silently retargeted the stop at the last custom metric declared, with
    `maximize` inferred from a name it had never seen. LightGBM meanwhile stopped on the
    builtin: one spec, two backends, two answers, which FR-119's "one contract, two
    backends" forbids.
    """
    quantile = _metric(
        ObjectiveTemplate.QUANTILE, slug="quantile-90", params={"alpha": 0.9},
        applicability=TEMPLATE_APPLICABILITY[ObjectiveTemplate.QUANTILE],
        direction=MetricDirection.HIGHER_IS_BETTER,
    )
    holdout = _frequency_data(n=3_000, seed=99)
    base: dict[str, object] = {
        "response": ResponseKind.CLAIM_COUNT,
        "hyperparameters": dict(_STOPPING_HYPERPARAMETERS),
        "early_stopping": EarlyStopping(on="holdout", metric="poisson-nloglik", rounds=5),
    }
    with_custom = _spec(
        backend, eval_metrics=(GbmFunctionRef(kind="custom", ref=_QUANTILE_METRIC_REF),), **base
    )
    alone = _spec(backend, **base)

    reported = fit_gbm(
        _frequency_data(), with_custom, FACTORS, holdout=holdout,
        metrics={_QUANTILE_METRIC_REF: quantile},
    )
    solo = fit_gbm(_frequency_data(), alone, FACTORS, holdout=holdout)

    assert reported.result.best_iteration == solo.result.best_iteration
    assert _QUANTILE_METRIC_REF in {point.metric for point in reported.eval_curve}


@pytest.mark.req("FR-160")
def test_lightgbm_drops_a_builtin_eval_metric_rather_than_stop_on_it() -> None:
    """A pinned library limitation, stated rather than left to be discovered.

    LightGBM's early-stopping callback can only target the **first** evaluation entry, and
    builtin `params["metric"]` entries are always evaluated before `feval`'s. So a spec that
    stops on a Custom Metric *and* declares a builtin for the curve cannot have both: the
    builtin would take position 0 and drive the stop. `_fit_lightgbm` suppresses the builtin
    (`metric: "None"`) rather than stop on the wrong metric, and XGBoost — which targets by
    name — reports both. The divergence is in what is *reported*, never in what the fit
    stops on, which is the half that changes the model.
    """
    metric = _metric()
    holdout = _frequency_data(n=3_000, seed=99)
    eval_metrics = (
        GbmFunctionRef(kind="builtin", name="rmse"),
        GbmFunctionRef(kind="custom", ref=_METRIC_REF),
    )
    curves = {}
    for backend in BACKENDS:
        spec = _spec(
            backend, response=ResponseKind.CLAIM_COUNT,
            hyperparameters=dict(_STOPPING_HYPERPARAMETERS), eval_metrics=eval_metrics,
            early_stopping=EarlyStopping(on="holdout", metric=_METRIC_REF, rounds=5),
        )
        fit = fit_gbm(
            _frequency_data(), spec, FACTORS, holdout=holdout, metrics={_METRIC_REF: metric}
        )
        curves[backend] = {point.metric for point in fit.eval_curve}

    assert curves["xgboost"] == {"rmse", _METRIC_REF}
    assert curves["lightgbm"] == {_METRIC_REF}


@pytest.mark.req("FR-161")
def test_lightgbm_records_the_builtin_eval_metric_it_dropped() -> None:
    """The drop was correct and silent; FR-161 makes it correct and legible.

    LightGBM evaluates builtin metrics before `feval`'s, so a builtin declared alongside
    a custom stopping target would take position 0 and drive the stop — the defect the
    `metric: None` line exists to prevent. Until 2026-08-22 the caller's declared metric
    simply never appeared in the curve, with nothing on the artifact to say why.
    """
    metric = _metric()
    holdout = _frequency_data(n=3_000, seed=99)
    eval_metrics = (
        GbmFunctionRef(kind="builtin", name="rmse"),
        GbmFunctionRef(kind="custom", ref=_METRIC_REF),
    )
    spec = _spec(
        "lightgbm", response=ResponseKind.CLAIM_COUNT,
        hyperparameters=dict(_STOPPING_HYPERPARAMETERS), eval_metrics=eval_metrics,
        early_stopping=EarlyStopping(on="holdout", metric=_METRIC_REF, rounds=5),
    )
    fit = fit_gbm(
        _frequency_data(), spec, FACTORS, holdout=holdout, metrics={_METRIC_REF: metric}
    )
    assert fit.result.dropped_eval_metrics == (
        DroppedEvalMetric(
            name="rmse", reason="builtin_evaluated_before_custom_stopping_metric"
        ),
    )


@pytest.mark.req("FR-161")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_fit_that_evaluated_everything_drops_nothing(backend: str) -> None:
    """The control. A non-empty tuple on an ordinary fit would make the field noise, and
    a reader who has seen it fire spuriously once will not trust it when it matters."""
    fit = fit_gbm(_frequency_data(), _spec(backend), FACTORS)
    assert fit.result.dropped_eval_metrics == ()


# --------------------------------------------------------------------------------------
# FR-111 — `spec.weight` reaches the backend
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_weight_column_of_ones_fits_identically_to_no_weight(backend: str) -> None:
    """The control for the weighting plumbing.

    A uniform weight is mathematically no weight at all. If these two fits differ, the
    weights are reaching the backend as something other than a multiplier on each row's
    contribution — and every assertion in the tests below about *non*-uniform weights
    would then be measuring the wrong thing.
    """
    data = _frequency_data().with_columns(pl.lit(1.0).alias("ones"))
    unweighted = fit_gbm(data, _spec(backend), FACTORS)
    weighted = fit_gbm(
        data, _spec(backend, weight=WeightSpec(kind="column", column="ones")), FACTORS
    )
    assert weighted.result.booster_blob.sha256 == unweighted.result.booster_blob.sha256, (
        "a uniform weight changed the booster; the weights are not entering as row multipliers"
    )


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
def test_non_uniform_weights_change_the_fit(backend: str) -> None:
    """`spec.weight` was accepted and ignored by both GBM backends until 2026-08-22.

    `fit_glm` has honoured it since it was written and `fit_ebm` since the EBM slice, so
    the same spec meant one thing for a GLM and another for a GBM. The symptom is silent:
    the fit succeeds, and `compute_diagnostics` then labels its metrics claim-count-
    weighted (FR-184) on the strength of a `spec.weight` the fit never read.
    """
    data = _frequency_data().with_columns(
        (pl.col("exposure_years") * 10.0 + 1.0).alias("claim_count")
    )
    unweighted = fit_gbm(data, _spec(backend), FACTORS)
    weighted = fit_gbm(
        data, _spec(backend, weight=WeightSpec(kind="column", column="claim_count")), FACTORS
    )
    assert weighted.result.booster_blob.sha256 != unweighted.result.booster_blob.sha256, (
        "a non-uniform weight column left the booster byte-identical; spec.weight is being "
        "ignored by the fit path"
    )


@pytest.mark.req("FR-111")
@pytest.mark.req("FR-184")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_gamma_severity_fit_weighted_by_claim_count_predicts_the_weighted_mean(
    backend: str,
) -> None:
    """FR-111's severity default, end to end, on the number it changes.

    Unweighted the book's mean severity is 5.0; weighted by claim count it is 1.8. Before
    2026-08-22 a GBM declaring `weight = claim_count` produced the first number while
    `compute_diagnostics` labelled its metrics claim-count-weighted (FR-184) — the
    label true of the metric and false of the model that produced it.
    """
    data = _severity_data()
    fit = fit_gbm(
        data,
        _severity_spec(backend, weight=WeightSpec(kind="column", column="claim_count")),
        SEVERITY_FACTORS,
    )
    predicted = predict_gbm(fit.result, fit.booster_bytes, data).to_numpy()
    assert 1.5 < float(np.mean(predicted)) < 2.2, (
        f"claim-count-weighted severity should sit near 1.8, not {float(np.mean(predicted)):.3f}; "
        "5.0 means the weights never reached the objective"
    )


@pytest.mark.req("FR-111")
@pytest.mark.req("FR-146")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_custom_objective_receives_the_declared_weights(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`make_*_objective` reads `get_weight()` off the dataset — nothing ever set it.

    Both wrappers fall back to `np.ones_like(y)` when the array they read is the wrong
    size, and an unset weight reads as size zero, so every custom objective fitted before
    2026-08-22 computed its gradient and hessian against uniform weights while the spec
    said otherwise. `make_lgb_objective`'s docstring asserted the opposite in as many
    words; it is corrected in the same commit as this test.
    """
    data = _frequency_data().with_columns(
        (pl.col("exposure_years") * 10.0 + 1.0).alias("claim_count")
    )
    expected = data["claim_count"].to_numpy()
    objective = _custom()
    seen: list[np.ndarray] = []

    maker = "make_xgb_objective" if backend == "xgboost" else "make_lgb_objective"
    real = getattr(gbm, maker)

    def recording(fns: object) -> object:
        inner = real(fns)

        def recorded(predt: np.ndarray, dataset: Any) -> Any:
            seen.append(np.asarray(dataset.get_weight(), dtype=np.float64).copy())
            return inner(predt, dataset)

        return recorded

    monkeypatch.setattr(gbm, maker, recording)
    fit_gbm(
        data,
        _custom_spec(backend, objective, weight=WeightSpec(kind="column", column="claim_count")),
        FACTORS,
        objective=objective,
    )

    assert seen, "the recording objective was never called; the monkeypatch missed"
    np.testing.assert_allclose(seen[0], expected)


@pytest.mark.req("FR-155")
@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_custom_eval_metric_receives_the_declared_weights(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-155 calls the metric an exposure-weighted mean; it was an unweighted one.

    Both `_custom_feval` helpers read `get_weight()` and fall back to ones exactly as the
    objective wrappers do, so a declared weight column left the reported metric weighted
    by nothing at all — while `compute_diagnostics` reported its own metrics weighted.

    A holdout is passed because neither backend evaluates anything without one: XGBoost's
    `evals` and LightGBM's `valid_sets` are both empty until there is a second partition,
    and `feval` is only ever called per evaluation set.
    """
    data = _frequency_data().with_columns(
        (pl.col("exposure_years") * 10.0 + 1.0).alias("claim_count")
    )
    expected = data["claim_count"].to_numpy()
    seen: list[np.ndarray] = []
    real = gbm.evaluate_metric

    def recording(metric: Any, y: np.ndarray, f: np.ndarray, w: np.ndarray) -> float:
        seen.append(np.asarray(w, dtype=np.float64).copy())
        return real(metric, y, f, w)

    monkeypatch.setattr(gbm, "evaluate_metric", recording)
    fit_gbm(
        data,
        _spec(
            backend,
            response=ResponseKind.CLAIM_COUNT,
            eval_metrics=(GbmFunctionRef(kind="custom", ref=_METRIC_REF),),
            weight=WeightSpec(kind="column", column="claim_count"),
        ),
        FACTORS,
        holdout=_frequency_data(n=3_000, seed=99),
        metrics={_METRIC_REF: _metric()},
    )

    assert seen, "the recording metric was never called; the monkeypatch missed"
    train = [array for array in seen if array.size == expected.size]
    assert train, (
        f"every weight array reaching the metric was the wrong size: {[a.size for a in seen]}"
    )
    np.testing.assert_allclose(train[0], expected)


# --------------------------------------------------------------------------------------
# FR-175 / FR-176 — what the partial-dependence sweep costs, and what it skips
# (OQ-596, decided 2026-08-22)
# --------------------------------------------------------------------------------------


def _wide_book(n: int = 4_000, levels: int = 60, seed: int = 20260822) -> pl.DataFrame:
    """A book whose `vehicle_group` has many levels and a deliberately skewed exposure.

    Skewed rather than uniform because the cap keeps the *most exposed* levels, and a
    uniform column cannot tell a correct ranking from an arbitrary one — every level would
    be an equally defensible thing to keep.
    """
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.1, 1.0, n)
    # Zipf-ish: level 0 is common, level 59 is rare.
    weights = 1.0 / np.arange(1, levels + 1)
    group = rng.choice(levels, n, p=weights / weights.sum())
    age = rng.integers(18, 80, n)
    eta = np.log(exposure) - 2.0 + 0.02 * (age - 40)
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "vehicle_group": [f"G{g:03d}" for g in group],
            "driv_age": age.astype(float),
            "claim_count": rng.poisson(np.exp(eta)).astype(float),
        }
    )


def _crossable_book(n: int = 6_000, seed: int = 20260822) -> pl.DataFrame:
    """`_frequency_data` with a second *categorical* column, so a cross has two legal sides.

    FR-93 refuses an interaction over a continuous operand, and `driv_age` is the only
    other column there — so a cross cannot be built on that frame at all.
    """
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.1, 1.0, n)
    urban = rng.integers(0, 2, n)
    fuel = rng.integers(0, 3, n)
    age = rng.integers(18, 80, n)
    eta = np.log(exposure) - 2.0 + 0.5 * urban + 0.2 * fuel + 0.02 * (age - 40)
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "area": ["urban" if u else "rural" for u in urban],
            "fuel": [("petrol", "diesel", "hybrid")[f] for f in fuel],
            "driv_age": age.astype(float),
            "claim_count": rng.poisson(np.exp(eta)).astype(float),
        }
    )


def _diagnose_wide(backend: str, **over: object):  # type: ignore[no-untyped-def]
    from pricing_core.modelling import compute_gbm_diagnostics

    factors = [_factor("vehicle_group", "vehicle_group"), _factor("driv_age", "driv_age")]
    train, holdout = _wide_book(), _wide_book(n=1_500, seed=99)
    spec = _spec(backend, factors=tuple(f.id for f in factors))
    fit = fit_gbm(train, spec, factors)
    return compute_gbm_diagnostics(
        fit.result, fit.booster_bytes, spec, factors,
        train=train, holdout=holdout, eval_curve=fit.eval_curve,
        **over,  # type: ignore[arg-type]
    )


def _capped_book() -> pl.DataFrame:
    """Three levels whose exposure ranking and row-count ranking disagree.

    Built so that `exposure_share` reports a different number under each definition of
    "share": exposure keeps the two heavy levels and drops the 400 light rows (4.0/404.0),
    while row counts keep the light level and drop one heavy (2/404). One omitted level
    either way, so the count cannot tell them apart and the share is the whole test.

    | level          | rows | exposure each | total exposure |
    |----------------|------|---------------|----------------|
    | `heavy_a`      |    2 |         100.0 |          200.0 |
    | `heavy_b`      |    2 |         100.0 |          200.0 |
    | `common_light` |  400 |          0.01 |            4.0 |

    The exposure lands in `exposure_years` because that is the column `_spec` declares as
    its offset, and `_weights` reads the offset column first — putting it anywhere else
    returns a vector of ones, at which point exposure ranking *is* row ranking and the
    fixture stops discriminating while still looking correct.

    Fixed values rather than a draw: the test asserts an exact share.
    """
    levels = ["heavy_a"] * 2 + ["heavy_b"] * 2 + ["common_light"] * 400
    exposure = [100.0] * 4 + [0.01] * 400
    # A constant rate of 0.1 claims per exposure year, rounded to whole claims: the heavy
    # rows carry 10 each and the light rows none. The fit is incidental here — the omission
    # is computed from the frame, not the booster — but a response that ignored exposure
    # would make the fixture read as if the offset did not matter.
    claims = [10.0] * 4 + [0.0] * 400
    ages = [40.0 + (i % 30) for i in range(len(levels))]
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "vehicle_group": levels,
            "driv_age": ages,
            "claim_count": claims,
        }
    )


@pytest.mark.req("FR-175")
@pytest.mark.req("NFR-488")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_categorical_grid_is_capped_and_says_what_it_dropped(backend: str) -> None:
    """FR-175: 20 bars, and the other 40 levels named rather than silently absent.

    The count is the whole point. Before this, one 60-level column cost 60 full-population
    scoring passes and the artifact recorded it as one factor — which is what made
    NFR-488's per-pass budget unbounded in the level count of its worst column.
    """
    diagnostics = _diagnose_wide(backend)
    assert diagnostics.gbm is not None
    curves = {pd.factor: pd for pd in diagnostics.gbm.partial_dependence}

    wide = curves["vehicle_group"]
    assert len(wide.points) == 20
    assert wide.omitted is not None
    assert wide.omitted.reason.value == "level_cap"
    assert wide.omitted.levels == 40
    # The dropped levels are the rare tail, so they must hold a *minority* of the book —
    # an omission covering most of the exposure would make the curve worse than none.
    assert 0.0 < wide.omitted.exposure_share < 0.5

    # A numeric factor is ten quantile points and was never the problem: it must not
    # acquire an omission it does not have.
    assert curves["driv_age"].omitted is None



@pytest.mark.req("FR-175")
@pytest.mark.req("FR-181")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_omitted_share_is_exposure_and_not_row_count(backend: str) -> None:
    """FR-181: the share is **exposure**, which the existing assertion cannot check.

    `0.0 < share < 0.5` above passes under both definitions, so W32-5's change is untested
    — the fixture there has no disagreement between the two rankings for it to detect. This
    one does: exposure drops the 400 light rows (4.0/404.0 = 0.0099) while row counts would
    drop one heavy level (2/404 = 0.0050). One level omitted either way, so the share is the
    only thing that separates them.

    An exposure share is what the sentence under the chart means. A curve omitting levels
    holding 1% of the book is a footnote; one omitting levels holding 40% is a warning, and
    row counts answer neither question in a book where exposure is the unit of risk.
    """
    from pricing_core.modelling.diagnostics import _weights

    frame = _capped_book()
    factor = _factor("vehicle_group", "vehicle_group")
    # The three failure modes the arithmetic can take — wrong column, wrong values, no
    # declared offset at all — all show up here as a total that is not 404.0.
    assert _weights(_spec(backend, factors=(factor.id,)), frame).sum() == pytest.approx(404.0)

    _, diagnostics = _diagnose(
        backend,
        [factor],
        data=frame,
        max_partial_dependence_levels=2,
    )
    assert diagnostics.gbm is not None
    curve = _curve_for(diagnostics, "vehicle_group")
    assert curve.omitted is not None
    assert curve.omitted.levels == 1, "one level omitted under either definition — see docstring"
    assert curve.omitted.exposure_share == pytest.approx(4.0 / 404.0, rel=1e-6)
    # Redundant arithmetic, deliberately kept: it states in the test what the docstring
    # argues, so a future reader changing the fixture sees that the two numbers must stay
    # apart.
    assert curve.omitted.exposure_share != pytest.approx(2 / 404, rel=1e-6)


@pytest.mark.req("FR-175")
@pytest.mark.parametrize("backend", BACKENDS)
def test_the_cap_keeps_the_most_exposed_levels_and_is_what_bounds_the_grid(
    backend: str,
) -> None:
    """Two claims at once: the ranking is by share, and the cap is what does the bounding.

    Raising the cap above the level count must produce the whole column back. Without that
    half, a test asserting "20 points" would pass just as happily if something unrelated
    were truncating the grid.
    """
    capped = _diagnose_wide(backend)
    uncapped = _diagnose_wide(backend, max_partial_dependence_levels=1_000)

    assert capped.gbm is not None
    assert uncapped.gbm is not None
    kept = {p.value for c in capped.gbm.partial_dependence if c.factor == "vehicle_group"
            for p in c.points}
    full = next(c for c in uncapped.gbm.partial_dependence if c.factor == "vehicle_group")

    assert len(full.points) == 60
    assert full.omitted is None
    # Everything kept must outrank everything dropped, by the same share the artifact
    # reports on each point — so the cap and `exposure_share` cannot disagree.
    shares = {p.value: p.exposure_share for p in full.points}
    dropped = set(shares) - kept
    assert min(shares[v] for v in kept) >= max(shares[v] for v in dropped)


@pytest.mark.req("FR-175")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_pooled_other_bar_cannot_be_computed_which_is_why_the_cap_truncates(
    backend: str,
) -> None:
    """The refutation the decision rests on, made checkable.

    OQ-596's recommendation was to pool the dropped levels into an "other" bar. A
    partial-dependence bar requires the column to be *held at a value and scored*, and a
    synthetic level the fitted model never saw has no code in its persisted encoding map —
    FR-131 refuses to invent one, because it would score as whichever level happens
    to share the number. So there is no value the column can be held at to represent the
    pooled remainder, and the cap names what it dropped instead of summarising it.
    """
    factors = [_factor("vehicle_group", "vehicle_group"), _factor("driv_age", "driv_age")]
    train = _wide_book()
    spec = _spec(backend, factors=tuple(f.id for f in factors))
    fit = fit_gbm(train, spec, factors)

    pooled = train.with_columns(pl.lit("other").alias("vehicle_group"))
    with pytest.raises(GbmFitError) as excinfo:
        predict_gbm(fit.result, fit.booster_bytes, pooled, factors)

    assert excinfo.value.code == "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED"


@pytest.mark.req("FR-176")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_gbm_declaring_an_interaction_produces_diagnostics_instead_of_an_indexerror(
    backend: str,
) -> None:
    """FR-176: both per-factor blocks assumed one source column per factor.

    An `interaction` names none — its columns are its operands' — so
    `factor.source_columns[0]` raised `IndexError` inside permutation importance, at 0.60
    progress, for any GBM whose factor *list* held a cross. It survived because the suite
    covers `interaction_constraints`, a backend parameter of a similar name, and never
    fitted this.
    """
    from pricing_core.modelling import compute_gbm_diagnostics

    # Both operands must resolve to levels: FR-93 refuses crossing a continuous one,
    # so `driv_age` cannot be a side here.
    left = _factor("area", "area")
    right = _factor("fuel", "fuel")
    cross = _factor(
        "area_x_fuel", "area",
        type=FactorType.INTERACTION,
        source_columns=(),
        operand_factor_ids=(left.id, right.id),
    )
    factors = [left, right, cross]
    train, holdout = _crossable_book(), _crossable_book(n=2_000, seed=4242)
    spec = _spec(backend, factors=tuple(f.id for f in factors))
    fit = fit_gbm(train, spec, factors)

    diagnostics = compute_gbm_diagnostics(
        fit.result, fit.booster_bytes, spec, factors,
        train=train, holdout=holdout, eval_curve=fit.eval_curve,
    )
    assert diagnostics.gbm is not None
    curves = {pd.factor: pd for pd in diagnostics.gbm.partial_dependence}

    # Recorded, not dropped: every declared factor appears, and the cross says why it has
    # no curve. A reviewer must be able to see that the term carrying the interaction is
    # the one no per-factor diagnostic describes.
    # FR-177 supersedes FR-176's interim ("the cross says why it has no curve"): the cross
    # is now measured jointly through its operands, so it has a curve.
    assert "area_x_fuel" in curves
    assert curves["area_x_fuel"].points
    assert curves["area_x_fuel"].omitted is None
    # FR-178 supersedes the earlier "operands still get real curves": swept alone, an
    # operand recombines the pair into cells the fit never saw. It is skipped and recorded.
    assert curves["area"].points == ()
    assert curves["area"].omitted is not None
    assert curves["area"].omitted.reason.value == "operand_of_interaction"


@pytest.mark.req("FR-176")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_gbm_can_fit_an_interaction_and_designs_on_the_cross_alone(backend: str) -> None:
    """FR-92's interaction arm was delivered for the GLM path only.

    `resolve_factors` **requires** a cross's operands to be supplied — it refuses a cross
    missing a side — and then gives them no term of their own, because the cross already
    spans every cell. `fit_glm` iterates `matrix.terms` and so never sees them; `_encode`
    iterated the factor *list* and raised `KeyError` on the first operand, so no GBM could
    fit an interaction at all between 2026-08-18 and 2026-08-22. Only the GLM suite ever
    fitted a cross, which is exactly why nothing caught it.

    The second assertion is the one that matters actuarially: the design carries the cross
    and **not** its operands' main effects, which are collinear with it.
    """
    left = _factor("area", "area")
    right = _factor("fuel", "fuel")
    cross = _factor(
        "area_x_fuel", "area",
        type=FactorType.INTERACTION,
        source_columns=(),
        operand_factor_ids=(left.id, right.id),
    )
    factors = [left, right, cross]
    train = _crossable_book()
    spec = _spec(backend, factors=tuple(f.id for f in factors))

    fit = fit_gbm(train, spec, factors)

    assert list(fit.result.feature_order) == ["area_x_fuel"]
    # And it scores: the encoding map persisted for the cross is the one predict reuses.
    mu = predict_gbm(fit.result, fit.booster_bytes, train, factors)
    assert mu.len() == train.height
    assert float(mu.min()) > 0.0


def _sparse_crossable_book(n: int = 6_000, seed: int = 20260822) -> pl.DataFrame:
    """A crossable book whose cross is **sparse** — 3 observed cells of 9.

    `_crossable_book` draws `area` and `fuel` independently, so every cell of the cross is
    populated. That is not what a cross looks like: FR-92 makes only *observed*
    combinations levels precisely because "on any real cross most cells are empty", and a
    dense fixture is what hid FR-178 for as long as it hid FR-176. Here the
    two sides move together, so the cross carries its diagonal and nothing else.
    """
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.1, 1.0, n)
    cell = rng.integers(0, 3, n)
    eta = np.log(exposure) - 2.0 + 0.4 * cell
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "area": [("rural", "urban", "coastal")[c] for c in cell],
            "fuel": [("petrol", "diesel", "hybrid")[c] for c in cell],
            "claim_count": rng.poisson(np.exp(eta)).astype(float),
        }
    )


@pytest.mark.req("FR-178")
def test_a_gbm_with_a_sparse_interaction_can_produce_diagnostics() -> None:
    """FR-178, the defect FR-176's skip-and-record interim did not reach.

    FR-176 stopped the `IndexError` by skipping the **cross**, and left the cross's
    **operands** in the list — `load_factors` returns `ordered + operands`, so they are
    always there. Both per-factor blocks then permute and sweep an operand's raw column on
    its own, and `predict_gbm` re-resolves the cross from those raw columns, so shuffling
    one side pairs it with the other side's untouched values: three observed cells become
    nine, six of which the fitted model has no code for.

    Written as the *desired* behaviour rather than as a `pytest.raises` around the current
    one, so the fix deletes a marker instead of rewriting an assertion — a characterisation
    test would have locked the defect in.
    """
    from pricing_core.modelling import compute_gbm_diagnostics

    left = _factor("area", "area")
    right = _factor("fuel", "fuel")
    cross = _factor(
        "area_x_fuel", "area",
        type=FactorType.INTERACTION,
        source_columns=(),
        operand_factor_ids=(left.id, right.id),
    )
    factors = [left, right, cross]
    train = _sparse_crossable_book()
    holdout = _sparse_crossable_book(n=2_000, seed=4242)
    assert train.select(["area", "fuel"]).unique().height == 3, "the fixture must be sparse"

    spec = _spec("xgboost", factors=tuple(f.id for f in factors))
    fit = fit_gbm(train, spec, factors)
    # The fit itself is fine — FR-176 made it so, and the cross is the only feature.
    assert list(fit.result.feature_order) == ["area_x_fuel"]

    diagnostics = compute_gbm_diagnostics(
        fit.result, fit.booster_bytes, spec, factors,
        train=train, holdout=holdout, eval_curve=fit.eval_curve,
    )

    # FR-178: each operand is skipped by both blocks, and the skip is recorded.
    operand_slugs = {left.slug, right.slug}
    assert diagnostics.gbm is not None
    gbm = diagnostics.gbm
    assert operand_slugs.isdisjoint(p.feature for p in gbm.permutation_importances)
    by_factor = {d.factor: d for d in gbm.partial_dependence}
    for slug in operand_slugs:
        assert by_factor[slug].points == ()
        assert by_factor[slug].omitted is not None
        assert by_factor[slug].omitted.reason.value == "operand_of_interaction"


def _crossed(left_col: str = "area", **left_over: object) -> list[Factor]:
    """`[left, fuel, left x fuel]` -- the operands are always in the factor list
    (`load_factors` returns `ordered + operands`)."""
    left = _factor(left_col, left_col, **left_over)
    right = _factor("fuel", "fuel")
    cross = _factor(
        f"{left_col}_x_fuel", left_col,
        type=FactorType.INTERACTION, source_columns=(),
        operand_factor_ids=(left.id, right.id),
    )
    return [left, right, cross]


def _cross_curve(diagnostics, slug: str):  # type: ignore[no-untyped-def]
    assert diagnostics.gbm is not None
    return next(d for d in diagnostics.gbm.partial_dependence if d.factor == slug)


@pytest.mark.req("FR-177")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_sparse_cross_is_measured_jointly_on_its_observed_cells(backend: str) -> None:
    """FR-177: the cross reports a permutation importance and a partial-dependence curve
    whose grid is its **observed** cells -- 3 of 9 here -- never the operands' product."""
    _, diagnostics = _diagnose(
        backend, _crossed(), data=_sparse_crossable_book(),
    )
    assert diagnostics.gbm is not None
    perm = {p.feature: p for p in diagnostics.gbm.permutation_importances}
    assert "area_x_fuel" in perm
    assert perm["area_x_fuel"].degradation > 0, "a joint shuffle is a real degradation"
    curve = _cross_curve(diagnostics, "area_x_fuel")
    assert curve.omitted is None
    assert {p.value for p in curve.points} == {
        "rural | petrol", "urban | diesel", "coastal | hybrid",
    }
    assert sum(p.exposure_share for p in curve.points) == pytest.approx(1.0)

    # Each label is tied to ITS OWN cell. The cross is the only feature, so a cell has one
    # rate; the model carries an exposure offset, so the point's mean over the whole book is
    # that cell's rate times the book's mean exposure. The rate is read off the cell's own
    # rows, scored as they are, with nothing held.
    book = _sparse_crossable_book()
    factors = _crossed()
    fit = fit_gbm(book, _spec(backend, factors=tuple(f.id for f in factors)), factors)
    book_exposure = float(book["exposure_years"].mean())  # type: ignore[arg-type]
    for point in curve.points:
        area, fuel = point.value.split(" | ")
        rows = book.filter((pl.col("area") == area) & (pl.col("fuel") == fuel))
        assert rows.height > 0
        mu = predict_gbm(fit.result, fit.booster_bytes, rows, factors)
        rate = float((mu.to_numpy() / rows["exposure_years"].to_numpy()).mean())
        assert point.mean_prediction == pytest.approx(rate * book_exposure, rel=1e-4)


@pytest.mark.req("FR-177")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_dense_cross_is_measured_on_all_its_cells(backend: str) -> None:
    _, diagnostics = _diagnose(backend, _crossed(), data=_crossable_book())
    curve = _cross_curve(diagnostics, "area_x_fuel")
    assert curve.omitted is None
    assert len(curve.points) == 6  # 2 areas x 3 fuels, all populated
    assert any(
        p.feature == "area_x_fuel" for p in diagnostics.gbm.permutation_importances  # type: ignore[union-attr]
    )


@pytest.mark.req("FR-177")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_cross_grid_is_capped_like_any_categorical_grid(backend: str) -> None:
    """FR-175's cap applies unchanged: it bounds the most-exposed *observed* cells."""
    _, diagnostics = _diagnose(
        backend, _crossed(), data=_sparse_crossable_book(),
        max_partial_dependence_levels=2,
    )
    curve = _cross_curve(diagnostics, "area_x_fuel")
    assert len(curve.points) == 2
    assert curve.omitted is not None
    assert curve.omitted.reason.value == "level_cap"
    assert curve.omitted.levels == 1


@pytest.mark.req("FR-177")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_cross_with_a_banded_operand_is_held_at_observed_cells(backend: str) -> None:
    """A banded operand is held at a raw value that resolves to the cell's band, so the
    production resolution path is what is under test."""
    banding = _age_banding()
    n = 600
    ages = [float(20 + (i % 40)) for i in range(n)]
    # fuel tracks the age band, so the cross is sparse: 4 cells of 12.
    fuels = [("petrol", "diesel", "hybrid", "lpg")[int((a - 20) // 10)] for a in ages]
    frame = pl.DataFrame(
        {
            "driv_age": ages, "fuel": fuels, "exposure_years": [1.0] * n,
            "claim_count": [1.0 if a < 40 else 0.0 for a in ages],
        }
    )
    factors = _crossed("driv_age", type=FactorType.BANDING, banding_id=banding.id)
    _, diagnostics = _diagnose(
        backend, factors, data=frame, bandings={banding.id: banding},
    )
    curve = _cross_curve(diagnostics, "driv_age_x_fuel")
    assert curve.omitted is None
    assert {p.value for p in curve.points} == {
        "20-29 | petrol", "30-39 | diesel", "40-49 | hybrid", "50-59 | lpg",
    }


@pytest.mark.req("FR-122")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_monotone_direction_on_a_cross_is_refused_at_fit(backend: str) -> None:
    """The premise DP-FR177-S1's withdrawal rests on: a cross's cells are unordered, so
    FR-122 refuses a declared direction and no fitted model has a cross monotonicity check.
    If this stops raising, the diagnostics gain a case nothing handles -- a red test, not
    a silent gap."""
    left, right, cross = _crossed()
    cross = cross.model_copy(update={"monotonic_direction": MonotonicDirection.INCREASING})
    factors = [left, right, cross]
    spec = _spec(backend, factors=tuple(f.id for f in factors))
    with pytest.raises(GbmFitError, match="unordered categorical"):
        fit_gbm(_sparse_crossable_book(), spec, factors)


@pytest.mark.req("FR-177")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_factor_on_an_operands_column_is_omitted_and_the_overlap_named(backend: str) -> None:
    """DP-FR177-S3: a plain factor on `area` is varied through the operand's own column, so
    it recombines the cross's operands into unseen cells. It is omitted from both blocks with
    the operand reason, diagnostics are produced without a `GbmFitError`, and the cross's
    importance names the column it shares."""
    left, right, cross = _crossed()
    extra = _factor("area_again", "area")
    _, diagnostics = _diagnose(
        backend, [left, right, cross, extra], data=_sparse_crossable_book(),
    )
    assert diagnostics.gbm is not None
    perm = {p.feature: p for p in diagnostics.gbm.permutation_importances}
    assert "area_again" not in perm
    assert perm["area_x_fuel"].shared_source_columns == ("area",)
    # The permutation block records the omission too (FR-178: both blocks, skip recorded).
    omitted = {o.feature: o.reason.value for o in diagnostics.gbm.permutation_omitted}
    assert omitted["area_again"] == "operand_of_interaction"
    curve = _cross_curve(diagnostics, "area_again")
    assert curve.points == ()
    assert curve.omitted is not None
    assert curve.omitted.reason.value == "operand_of_interaction"


@pytest.mark.req("FR-177")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_cross_alone_on_its_columns_flags_no_shared_column(backend: str) -> None:
    _, diagnostics = _diagnose(backend, _crossed(), data=_sparse_crossable_book())
    assert diagnostics.gbm is not None
    perm = {p.feature: p for p in diagnostics.gbm.permutation_importances}
    assert perm["area_x_fuel"].shared_source_columns == ()


@pytest.mark.req("FR-178")
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_operand_is_recorded_as_omitted_from_permutation_importance(backend: str) -> None:
    """FR-178's permutation limb: an operand used to be skipped with no record at all."""
    _, diagnostics = _diagnose(backend, _crossed(), data=_sparse_crossable_book())
    assert diagnostics.gbm is not None
    omitted = {o.feature: o.reason.value for o in diagnostics.gbm.permutation_omitted}
    assert omitted == {"area": "operand_of_interaction", "fuel": "operand_of_interaction"}
    assert {p.feature for p in diagnostics.gbm.permutation_importances} == {"area_x_fuel"}
    for slug in ("area", "fuel"):
        assert _cross_curve(diagnostics, slug).omitted.reason.value == (  # type: ignore[union-attr]
            "operand_of_interaction"
        )


@pytest.mark.req("FR-178")
def test_a_factor_whose_column_the_holdout_lacks_is_recorded_as_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The third silent skip: a factor with no column in the holdout. `predict_gbm` needs
    every source column, so no real diagnostics call reaches this branch; the block is
    driven directly with the scoring call stubbed, which is the only way to exercise it."""
    from pricing_core.modelling import diagnostics as d

    factor = _factor("driv_age", "driv_age")
    holdout = pl.DataFrame({"y": [1.0, 2.0], "exposure_years": [1.0, 1.0]})
    monkeypatch.setattr(
        "pricing_core.modelling.gbm.predict_gbm",
        lambda *a, **k: pl.Series([1.0, 2.0]),
    )
    spec = _spec("xgboost", factors=(factor.id,)).model_copy(update={"response_column": "y"})
    importances, omitted = d._permutation_importances(
        None, b"", spec, [factor], holdout,  # type: ignore[arg-type]
        repeats=1, seed=0, bandings=None, groupings=None,
    )
    assert importances == ()
    assert [(o.feature, o.reason.value) for o in omitted] == [("driv_age", "no_holdout_column")]


def _cross_cells(frame: pl.DataFrame, factors: list[Factor]) -> pl.Series:
    """The cross's resolved column on `frame`, as `predict_gbm` re-derives it."""
    from pricing_core.modelling.factors import resolve_factors

    matrix = resolve_factors(frame, factors)
    return matrix.frame[matrix.terms["area_x_fuel"]]


@pytest.mark.req("FR-177")
def test_a_joint_shuffle_is_the_resolved_cross_column_re_indexed() -> None:
    """FR-177's measured claim: the encoded design a joint shuffle produces is element-wise
    identical to the fitted one re-indexed by the same permutation, and it stays ONE column
    wide -- so no operand main effect is re-introduced."""
    from pricing_core.modelling.diagnostics import _shuffled_together
    from pricing_core.modelling.factors import resolve_factors

    factors = _crossed()
    frame = _sparse_crossable_book(n=500)
    order = np.random.default_rng(7).permutation(frame.height)
    shuffled = _shuffled_together(frame, ("area", "fuel"), order)

    assert _cross_cells(shuffled, factors).to_list() == (
        _cross_cells(frame, factors).gather(order).to_list()
    )
    assert set(resolve_factors(shuffled, factors).terms) == {"area_x_fuel"}


@pytest.mark.req("FR-177")
def test_a_joint_shuffle_leaves_the_observed_cell_set_unchanged() -> None:
    """3 observed cells before and after; shuffling ONE operand alone is the control that
    shows the assertion can fail (it manufactures cells the fit never saw)."""
    from pricing_core.modelling.diagnostics import _shuffled_together

    factors = _crossed()
    frame = _sparse_crossable_book(n=500)
    order = np.random.default_rng(7).permutation(frame.height)
    before = set(_cross_cells(frame, factors).to_list())
    assert len(before) == 3

    joint = _shuffled_together(frame, ("area", "fuel"), order)
    assert set(_cross_cells(joint, factors).to_list()) == before

    alone = _shuffled_together(frame, ("area",), order)
    assert set(_cross_cells(alone, factors).to_list()) != before


@pytest.mark.req("FR-178")
def test_old_glm_diagnostics_without_type_iii_omitted_loads_empty() -> None:
    """FR-178 adds `type_iii_omitted` to GlmDiagnostics with a default of ().

    Old artifacts written before the field existed must load with it set to the default.
    """
    from model_schema.diagnostics import GlmDiagnostics

    old_data = {
        "deviance": 1234.5,
        "null_deviance": 2000.0,
        "dispersion": 1.0,
        "degrees_of_freedom": 100,
    }
    glm = GlmDiagnostics(**old_data)
    assert glm.type_iii_omitted == ()


# --------------------------------------------------------------------------------------
# FR-111 (amended 2026-10-12, SL-1675) — a row whose declared weight is exactly 0 is absent
# --------------------------------------------------------------------------------------


def _zero_weight_book(n: int = 4_000, seed: int = 20261012) -> pl.DataFrame:
    """A severity book whose non-claimants carry weight 0 *and a loud, non-zero response*.

    The response is non-zero on purpose: the fit runs on main, so the comparison with a
    claims-only fit is a real one. Without the exclusion the booster bins and splits on
    those rows too, because a weight of 0 is not the same as the row being absent.
    """
    rng = np.random.default_rng(seed)
    age = rng.integers(18, 80, n).astype(float)
    claims = rng.poisson(0.6, n).astype(float)
    cost = rng.gamma(4.0, 800.0 * np.exp(0.01 * (age - 40.0)) / 4.0)
    return pl.DataFrame(
        {
            "area": rng.choice(["urban", "rural"], n),
            "driv_age": age,
            "claim_count": claims,
            "cost": np.where(claims > 0, cost, rng.uniform(5_000.0, 9_000.0, n)),
        }
    )


def _zero_weight_spec(backend: str) -> GbmSpec:
    return _spec(
        backend,
        response_column="cost",
        objective=GbmFunctionRef(kind="builtin", name="reg:gamma"),
        offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="claim_count"),
    )


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_weight_zero_row_does_not_shape_the_boosters_bins(backend: str) -> None:
    """The full book fits as the CLAIMS-ONLY book does — not as today's full-frame fit (05:47:19).

    On main the two differ: the weight-0 rows are given zero weight in the loss, yet the
    binning (and, for LightGBM, the dataset construction) still sees them.
    """
    book = _zero_weight_book()
    claims_only = book.filter(pl.col("claim_count") > 0)
    spec = _zero_weight_spec(backend)

    full = fit_gbm(book, spec, FACTORS)
    reference = fit_gbm(claims_only, spec, FACTORS)

    got = predict_gbm(full.result, full.booster_bytes, claims_only, FACTORS).to_numpy()
    want = predict_gbm(reference.result, reference.booster_bytes, claims_only, FACTORS).to_numpy()
    # XGBoost returns float32, so the tolerance is the float32 one; the failure this guards
    # against moves a Gamma mean by whole percent.
    worst = np.max(np.abs(got / want - 1))
    assert np.allclose(got, want, rtol=1e-6), f"{backend}: max rel diff {worst}"


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "bad",
    [-1.0, None, float("inf"), float("nan")],
    ids=["negative", "null", "inf", "nan"],
)
def test_an_unusable_weight_is_refused_by_the_weight_code_on_both_backends(
    backend: str, bad: float | None
) -> None:
    """One rule, one code, before any backend sees the column (06:10:04).

    On main LightGBM fitted on either silently, and XGBoost's refusal was a raw
    `XGBoostError` with no platform code.
    """
    book = _zero_weight_book(500).with_columns(
        pl.when(pl.int_range(pl.len()) == 3)
        .then(bad)
        .otherwise(pl.col("claim_count"))
        .alias("claim_count")
    )
    with pytest.raises(GbmFitError) as refused:
        fit_gbm(book, _zero_weight_spec(backend), FACTORS)
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "claim_count" in str(refused.value)


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_book_of_only_weight_zero_rows_says_so_on_both_backends(backend: str) -> None:
    book = _zero_weight_book(500).with_columns(pl.lit(0.0).alias("claim_count"))
    with pytest.raises(GbmFitError) as refused:
        fit_gbm(book, _zero_weight_spec(backend), FACTORS)
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "weight 0" in str(refused.value)


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_all_zero_weight_holdout_is_refused_by_the_weight_code(backend: str) -> None:
    """A holdout whose every row is weight 0 is refused, not fitted against an empty frame.

    The train half is usable; only the holdout is empty after FR-111's exclusion. The
    refusal names the holdout so the reader is not sent to the training book.
    """
    spec = _zero_weight_spec(backend).model_copy(
        update={"early_stopping": EarlyStopping(on="holdout", metric="gamma-nloglik", rounds=5)}
    )
    holdout = _zero_weight_book(500).with_columns(pl.lit(0.0).alias("claim_count"))
    with pytest.raises(GbmFitError) as refused:
        fit_gbm(_zero_weight_book(), spec, FACTORS, holdout=holdout)
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "the holdout" in str(refused.value)
    assert "weight 0" in str(refused.value)


# --------------------------------------------------------------------------------------
# FR-100 (SL-8031, red first) — the banding check runs at fit, on both backends
# --------------------------------------------------------------------------------------

AGE_BANDING = Banding(
    id=uuid4(), slug="age-band", dataset_id=uuid4(), version=1,
    column="driv_age", method=BandingMethod.MANUAL,
    boundaries=(17.0, 30.0, 50.0, 80.0), labels=("17-29", "30-49", "50-79"),
)
BANDED_FACTORS = [
    _factor("area", "area"),
    _factor("age_band", "driv_age", type=FactorType.BANDING, banding_id=AGE_BANDING.id),
]


def _fit_banded(backend: str, data: pl.DataFrame, banding: Banding) -> Any:
    spec = _spec(backend, factors=tuple(f.id for f in BANDED_FACTORS))
    return fit_gbm(data, spec, BANDED_FACTORS, bandings={banding.id: banding})


@pytest.mark.req("FR-100")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_banding_whose_data_moved_is_refused_at_fit(backend: str) -> None:
    """R5: one band is reached by no fitted row. On main this fits."""
    moved = _frequency_data(2_000).filter(
        (pl.col("driv_age") < 30) | (pl.col("driv_age") >= 50))
    with pytest.raises(BandingError) as refused:
        _fit_banded(backend, moved, AGE_BANDING)
    assert refused.value.code == "BAND_EMPTY"


@pytest.mark.req("FR-100")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_thin_band_under_fail_refuses_the_fit(backend: str) -> None:
    """R6."""
    strict = AGE_BANDING.model_copy(update={"minimums": BandingMinimums(
        min_claims_per_band=1_000_000, on_violation="fail")})
    with pytest.raises(BandingError) as refused:
        _fit_banded(backend, _frequency_data(2_000), strict)
    assert refused.value.code == "BAND_BELOW_MIN_EXPOSURE"


@pytest.mark.req("FR-100")
@pytest.mark.parametrize("backend", BACKENDS)
def test_a_thin_band_under_warn_fits_and_records_a_typed_warning(backend: str) -> None:
    """R7: on main the first line raises `AttributeError` (no such field)."""
    banding = AGE_BANDING.model_copy(update={"minimums": BandingMinimums(
        min_exposure_per_band=Decimal(1_000_000))})
    warnings = _fit_banded(backend, _frequency_data(2_000), banding).result.banding_warnings
    assert len(warnings) == len(banding.labels)
    for index, warning in enumerate(warnings):
        assert str(warning.banding) == f"banding:{banding.slug}@{banding.version}"
        assert (warning.band_label, warning.band_index) == (banding.labels[index], index)
        assert warning.measure == "exposure"
        assert type(warning.observed) is Decimal
        assert warning.minimum == Decimal(1_000_000)
