"""Diagnostics and scoring (`02` FR-MODEL-49..55, 62, 81).

Built on a book with a **known** answer — three areas whose true relativities are 1, 2 and
3 against exposure — so the tests can assert what the numbers *are* rather than that they
exist. A diagnostics suite that only checks for non-null fields passes just as happily on
arithmetic that is wrong.
"""

from __future__ import annotations

import dataclasses
import math
from uuid import UUID, uuid4

import numpy as np
import polars as pl
import pytest
from pydantic import BaseModel

from model_schema import (
    Banding,
    BandingMethod,
    EbmSpec,
    EbmTerm,
    Factor,
    FactorType,
    GbmFunctionRef,
    GbmSpec,
    GlmSpec,
    Grouping,
    GroupingMethod,
    MonotonicDirection,
    OffsetSpec,
    UnseenLevelBehaviour,
    Weighting,
    WeightSpec,
)
from pricing_core.modelling import (
    backtest_model,
    compute_diagnostics,
    fit_ebm,
    fit_gbm,
    fit_glm,
    predict_glm,
)
from pricing_core.modelling.diagnostics import (
    _NORMAL_975,
    _partition,
    compute_ebm_diagnostics,
    compute_gbm_diagnostics,
    deviance,
    unit_deviance,
)

TRUE = {"a": 1.0, "b": 2.0, "c": 3.0}
BASE_RATE = 0.10


def _book(n: int = 6000, seed: int = 20260816) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    area = rng.choice(list(TRUE), size=n)
    exposure = rng.uniform(0.5, 1.5, size=n)
    lam = np.array([BASE_RATE * TRUE[a] for a in area]) * exposure
    return pl.DataFrame(
        {
            "area": area,
            "noise": rng.choice(["x", "y"], size=n),
            "exposure_years": exposure,
            "claim_count": rng.poisson(lam).astype(float),
        }
    )


def _factor(slug: str, column: str | None = None, **over: object) -> Factor:
    """`column` defaults to the slug; `over` carries the EBM arm's banding factors."""
    fields: dict[str, object] = {
        "id": uuid4(), "slug": slug, "dataset_id": uuid4(), "version": 1,
        "type": FactorType.IDENTITY, "source_columns": (column or slug,),
    }
    fields.update(over)
    return Factor(**fields)  # type: ignore[arg-type]


def _spec(factors: list[Factor]) -> GlmSpec:
    return GlmSpec(
        model_family_slug="freq",
        dataset_version_id=uuid4(),
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        factors=tuple(f.id for f in factors),
        family="poisson",
    )


def _fitted(frame: pl.DataFrame, factors: list[Factor]):
    spec = _spec(factors)
    return fit_glm(frame, spec, factors).result, spec


@pytest.mark.req("FR-193")
def test_a_model_scores_from_its_artifact_alone() -> None:
    """ADR-705: a Model is data. `predict_glm` takes coefficients and a frame — nothing
    that remembers the fitting session, and nothing that needs `glum`.

    The assertion is the Poisson identity: with a log link, an intercept and an exposure
    offset, the fitted totals reproduce the observed total exactly. That only holds if the
    design columns, the base level and the offset are all reconstructed correctly, so it is
    a far stronger check than comparing shapes."""
    frame = _book()
    factors = [_factor("area")]
    fit, spec = _fitted(frame, factors)

    mu = predict_glm(fit, frame, factors, spec)
    assert mu.shape == (frame.height,)
    assert float(np.sum(mu)) == pytest.approx(
        float(frame["claim_count"].sum()), rel=1e-6
    )


@pytest.mark.req("FR-193")
def test_scoring_a_frame_without_the_offset_column_is_refused() -> None:
    """Negative: a frequency model scored with no exposure returns a rate as though it
    were a count. Silent, and wrong by whatever the exposure was."""
    from pricing_core.modelling.predict import PredictionError

    frame = _book()
    factors = [_factor("area")]
    fit, spec = _fitted(frame, factors)

    with pytest.raises(PredictionError, match="offset"):
        predict_glm(fit, frame.drop("exposure_years"), factors, spec)


@pytest.mark.req("FR-183")
def test_diagnostics_report_train_and_holdout_side_by_side() -> None:
    frame = _book()
    train, holdout = frame[:4500], frame[4500:]
    factors = [_factor("area")]
    fit, spec = _fitted(train, factors)

    result = compute_diagnostics(fit, spec, factors, train=train, holdout=holdout)
    assert result.universal.train.rows == 4500
    assert result.universal.holdout.rows == frame.height - 4500
    # The A/E on the training set is exactly 1 for this family and link; the holdout's is
    # not, and that difference is the entire reason both are reported.
    assert result.universal.train.ae_overall == pytest.approx(1.0, abs=1e-6)
    assert result.universal.holdout.ae_overall != pytest.approx(1.0, abs=1e-9)


@pytest.mark.req("FR-184")
def test_the_weighting_is_recorded_and_is_exposure_for_a_frequency_model() -> None:
    """FR-184: an unweighted metric on an exposure-weighted problem must be labelled.
    It can only be labelled if the fit recorded which it was."""
    frame = _book()
    factors = [_factor("area")]
    fit, spec = _fitted(frame[:4000], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4000], holdout=frame[4000:]
    )
    assert result.universal.train.weighting is Weighting.EXPOSURE
    assert result.universal.holdout.weighting is Weighting.EXPOSURE


@pytest.mark.req("FR-171")
def test_actual_versus_expected_is_reported_for_every_level() -> None:
    """A/E by level is what an actuary reads first. Every level of every categorical
    factor must appear — a level missing from the table is a level nobody inspects."""
    frame = _book()
    factors = [_factor("area")]
    fit, spec = _fitted(frame[:4000], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4000], holdout=frame[4000:]
    )
    levels = {c.level for c in result.universal.train.ae_by_factor}
    assert levels == set(TRUE)
    # A well-fitted model's A/E is near 1 on the data it was fitted on, per level.
    for cell in result.universal.train.ae_by_factor:
        assert cell.ae == pytest.approx(1.0, abs=0.15)
        assert cell.ci_95 is not None
        assert cell.ci_95[0] < cell.ae < cell.ci_95[1]


def _reduced_fits_refused(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """Every `fit_glm` from here on is refused with `code`. The full fit is made before, so
    only the type-III block's fits without each factor reach the refusal."""
    from pricing_core.modelling import glm as glm_module
    from pricing_core.modelling.glm import GlmFitError

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise GlmFitError(code, f"planted {code}")

    monkeypatch.setattr(glm_module, "fit_glm", refuse)


@pytest.mark.req("FR-172")
def test_a_reduced_fit_that_did_not_converge_is_recorded_as_an_omission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-172 as amended 2026-12-14: a fit without the factor that FR-115 refuses as not
    converged gives no deviance to compare, so the factor has no test and the omission says
    why, rather than the factor leaving the block unseen."""
    from model_schema import TypeIIIOmissionReason

    frame = _book()
    factors = [_factor("area"), _factor("noise")]
    fit, spec = _fitted(frame[:4500], factors)
    _reduced_fits_refused(monkeypatch, "GLM_DID_NOT_CONVERGE")
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4500], holdout=frame[4500:]
    )
    assert result.glm is not None
    assert result.glm.type_iii_tests == ()
    assert {(o.factor, o.reason) for o in result.glm.type_iii_omitted} == {
        ("area", TypeIIIOmissionReason.REDUCED_FIT_DID_NOT_CONVERGE),
        ("noise", TypeIIIOmissionReason.REDUCED_FIT_DID_NOT_CONVERGE),
    }


@pytest.mark.req("FR-172")
def test_a_reduced_fit_refused_for_its_thread_pool_refuses_the_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-172 as amended 2026-12-14: a pool that cannot be known is a fault of the host, not of
    the reduced design, so the diagnostics are refused with its code rather than the factor's
    test quietly left out."""
    from pricing_core.modelling.glm import GlmFitError

    frame = _book()
    factors = [_factor("area"), _factor("noise")]
    fit, spec = _fitted(frame[:4500], factors)
    _reduced_fits_refused(monkeypatch, "GLM_THREAD_POOL_UNSETTABLE")
    with pytest.raises(GlmFitError) as refused:
        compute_diagnostics(fit, spec, factors, train=frame[:4500], holdout=frame[4500:])
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"


@pytest.mark.req("FR-172")
def test_the_type_iii_test_separates_a_real_factor_from_noise() -> None:
    """The test that stops the p-value being decoration.

    `area` genuinely drives the response; `noise` is drawn independently of it. If both
    came back significant — or neither — the statistic would be reporting something other
    than the factor's contribution."""
    frame = _book()
    factors = [_factor("area"), _factor("noise")]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4500], holdout=frame[4500:]
    )
    assert result.glm is not None
    tests = {t.factor: t for t in result.glm.type_iii_tests}
    assert tests["area"].p_value < 1e-10
    assert tests["noise"].p_value > 0.01
    # Two levels dropped for `area`, one for `noise` — the degrees of freedom a
    # categorical spends is levels - 1, and a wrong df gives a wrong p-value.
    assert tests["area"].df == 2
    assert tests["noise"].df == 1


@pytest.mark.req("FR-172")
def test_deviance_and_information_criteria_are_computed() -> None:
    """`GlmFitResult.deviance` was declared by the spine and never populated. These are the
    numbers that were missing."""
    frame = _book()
    factors = [_factor("area")]
    fit, spec = _fitted(frame[:4000], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4000], holdout=frame[4000:]
    )
    assert result.glm is not None
    # A fitted model explains something, so its deviance is below the null model's.
    assert 0 < result.glm.deviance < result.glm.null_deviance
    assert result.glm.aic is not None
    assert result.glm.bic is not None
    # BIC penalises parameters more heavily than AIC at any n > 7.
    assert result.glm.bic > result.glm.aic
    assert result.glm.degrees_of_freedom == 4000 - len(fit.coefficients)


@pytest.mark.req("FR-172")
def test_a_tweedie_fit_reports_no_aic_rather_than_a_wrong_one() -> None:
    """Tweedie's density has no closed form, so there is no exact log-likelihood to take an
    AIC from. `None` says that; a deviance-based stand-in would read as a measurement and
    differ from every other tool's AIC by an additive constant."""
    frame = _book()
    factors = [_factor("area")]
    spec = _spec(factors).model_copy(
        update={"family": "tweedie", "family_params": {"power": 1.5}}
    )
    fit = fit_glm(frame[:3000], spec, factors).result
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:3000], holdout=frame[3000:], type_iii=False
    )
    assert result.glm is not None
    assert result.glm.deviance > 0
    assert result.glm.aic is None
    assert result.glm.bic is None


@pytest.mark.req("FR-185")
def test_complexity_records_the_counts_and_the_thresholds_in_force() -> None:
    """FR-185: a diagnostic always, a gate only where a workspace sets one. The
    thresholds are stored beside the measurements so a later reader can see what the fit
    was judged against rather than inferring today's settings onto it."""
    frame = _book()
    factors = [_factor("area"), _factor("noise")]
    fit, spec = _fitted(frame[:4000], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4000], holdout=frame[4000:],
        max_factor_count=40, min_exposure_per_parameter=100.0, type_iii=False,
    )
    assert result.complexity.factor_count == 2
    assert result.complexity.parameter_count == len(fit.coefficients)
    assert result.complexity.max_factor_count == 40
    assert result.complexity.min_exposure_per_parameter == 100.0
    assert result.complexity.exposure_per_parameter is not None


@pytest.mark.req("FR-185")
def test_complexity_thresholds_are_absent_when_the_workspace_sets_none() -> None:
    """The default is unset, not zero. Zero would be a limit nothing could satisfy."""
    frame = _book()
    factors = [_factor("area")]
    fit, spec = _fitted(frame[:4000], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4000], holdout=frame[4000:], type_iii=False
    )
    assert result.complexity.max_factor_count is None
    assert result.complexity.min_exposure_per_parameter is None


@pytest.mark.req("FR-171")
def test_a_model_that_orders_risk_scores_a_higher_gini_than_one_that_does_not() -> None:
    """Gini is an ordering statistic, so the test compares two orderings rather than
    asserting a magnitude: the real factor must beat pure noise. A Gini that did not move
    between those two would be measuring nothing."""
    frame = _book()
    train, holdout = frame[:4500], frame[4500:]

    signal = [_factor("area")]
    signal_fit, signal_spec = _fitted(train, signal)
    signal_result = compute_diagnostics(
        signal_fit, signal_spec, signal, train=train, holdout=holdout, type_iii=False
    )

    noise = [_factor("noise")]
    noise_fit, noise_spec = _fitted(train, noise)
    noise_result = compute_diagnostics(
        noise_fit, noise_spec, noise, train=train, holdout=holdout, type_iii=False
    )

    assert signal_result.universal.holdout.gini > noise_result.universal.holdout.gini


@pytest.mark.req("FR-172")
def test_the_unit_deviance_sums_to_the_deviance() -> None:
    """The residual plots use the per-row quantity and the fit statistics use the total.
    Computing them by two routes is how they drift, so one is defined as the sum of the
    other and this says so."""
    y = np.array([0.0, 1.0, 2.0, 5.0])
    mu = np.array([0.5, 1.2, 1.8, 4.0])
    assert float(np.sum(unit_deviance(y, mu, family="poisson"))) == pytest.approx(
        deviance(y, mu, family="poisson")
    )


@pytest.mark.req("FR-172")
def test_the_deviance_of_a_perfect_fit_is_zero() -> None:
    """The property that anchors the scale: deviance measures distance from the saturated
    model, so a prediction equal to the observation contributes nothing."""
    y = np.array([0.0, 1.0, 2.0, 5.0])
    assert deviance(y, y.copy(), family="poisson") == pytest.approx(0.0, abs=1e-12)
    positive = np.array([1.0, 2.0, 5.0])
    assert deviance(positive, positive.copy(), family="gamma") == pytest.approx(0.0, abs=1e-12)


@pytest.mark.req("FR-172")
def test_a_deviance_below_zero_by_more_than_rounding_is_refused() -> None:
    """Deviance is non-negative by construction, so a negative total means the unit
    deviance for that family is wrong. Clamping float noise is right; clamping a real sign
    error would turn a wrong formula into a plausible number, so it raises."""
    import pricing_core.modelling.diagnostics as diag

    original = diag.unit_deviance
    try:
        diag.unit_deviance = lambda y, mu, **_: np.full_like(y, -1.0)  # type: ignore[assignment]
        with pytest.raises(ValueError, match="negative by more than"):
            diag.deviance(np.array([1.0, 1.0]), np.array([1.0, 1.0]), family="poisson")
    finally:
        diag.unit_deviance = original  # type: ignore[assignment]


# --------------------------------------------------------------------------------------
# FR-171/183/185 — the EBM arm. A book of its own: `EbmSpec` refuses an offset
# (FR-140) while `_book` above is a log-link frequency book, so the EBM arm gets
# the `test_ebm.py` fixture — numeric `speed`, categorical `area`, banded `age` — with
# `exposure_years` kept for the GBM comparison arm.
# --------------------------------------------------------------------------------------


AGE_BANDING = Banding(
    id=uuid4(), slug="age-band", dataset_id=uuid4(), version=1,
    column="age", method=BandingMethod.MANUAL,
    boundaries=(16.0, 25.0, 35.0, 50.0, 90.0),
    labels=("16-24", "25-34", "35-49", "50-89"),
)
EBM_BANDINGS = {AGE_BANDING.id: AGE_BANDING}

EBM_FACTORS = [
    _factor("speed"),
    _factor("area"),
    _factor("age_band", "age", type=FactorType.BANDING, banding_id=AGE_BANDING.id),
]


def _ebm_book(n: int = 2000, seed: int = 20260822) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    speed = rng.uniform(0.0, 120.0, n)
    area = rng.choice(["A", "B", "C"], size=n)
    age = rng.uniform(17.0, 90.0, n)
    eta = (
        -1.0
        + 0.012 * speed
        + np.where(area == "A", 0.0, np.where(area == "B", 0.4, 0.8))
        + 0.02 * (age - 40.0)
    )
    return pl.DataFrame(
        {
            "speed": speed,
            "area": area,
            "age": age,
            "exposure_years": rng.uniform(0.5, 1.0, n),
            "claim_count": rng.poisson(np.exp(eta)).astype(float),
        }
    )


def _ebm_spec(factors: list[Factor], **over: object) -> EbmSpec:
    base: dict[str, object] = {
        "model_family_slug": "motor-ad-frequency",
        "dataset_version_id": uuid4(),
        "response_column": "claim_count",
        "objective": "rmse",
        "factors": tuple(f.id for f in factors),
    }
    base.update(over)
    return EbmSpec(**base)  # type: ignore[arg-type]


def _gbm_spec(factors: list[Factor]) -> GbmSpec:
    """The comparison arm of `test_the_ebm_arm_uses_the_same_partition_as_the_gbm_arm`.

    The EBM book's `claim_count` was generated without an exposure effect, but a
    frequency GBM carries one anyway — the exposure column exists, and an offset makes
    this the same shape of fit every frequency model in the repo gets."""
    return GbmSpec(
        model_type="xgboost",
        model_family_slug="motor-ad-frequency",
        dataset_version_id=uuid4(),
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        objective=GbmFunctionRef(kind="builtin", name="count:poisson"),
        categorical_handling="native",
        hyperparameters={"max_depth": 3, "eta": 0.1, "num_boost_round": 40},
        factors=tuple(f.id for f in factors),
    )


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-183")
def test_an_ebm_reports_universal_diagnostics_and_no_glm_or_gbm_block() -> None:
    """FR-171's "all model types" and FR-183's "both partitions", for the EBM.

    The EBM has no coefficient vector, no trees and no eval curve — its dependence
    structure *is* the transparency artifact — so `glm` and `gbm` are `None` rather
    than empty shells, and the universal block carries the whole report."""
    data = _ebm_book()
    train, holdout = data[:1500], data[1500:]
    spec = _ebm_spec(EBM_FACTORS)
    fit = fit_ebm(train, spec, EBM_FACTORS, bandings=EBM_BANDINGS)

    result = compute_ebm_diagnostics(
        fit, spec, EBM_FACTORS, train=train, holdout=holdout, bandings=EBM_BANDINGS,
    )
    assert result.universal.train.rows == 1500
    assert result.universal.holdout.rows == data.height - 1500
    # Every level of every categorical factor appears — `age_band` is a banding, and a
    # banding resolves to a categorical column, exactly as the GLM arm reports.
    assert {c.factor for c in result.universal.train.ae_by_factor} == {"area", "age_band"}
    assert {c.factor for c in result.universal.holdout.ae_by_factor} == {"area", "age_band"}
    assert result.universal.holdout.ae_overall > 0
    assert result.glm is None
    assert result.gbm is None
    assert result.complexity.factor_count == len(EBM_FACTORS)


@pytest.mark.req("FR-185")
def test_ebm_complexity_counts_the_real_bins() -> None:
    """FR-185 on an EBM: parameters are real bins, not terms and not slots.

    `bin_weights` zeroes the unused base slot, the trailing missing-value slot and any
    empty bins, so the nonzero count is what the model actually uses. The 2-D term
    proves grids count **cells**: one pair term is hundreds of parameters, and a
    term-count would report it as one."""
    data = _ebm_book()
    pair = EBM_FACTORS[:2]  # speed x area: exactly one pair term
    spec = _ebm_spec(pair, interactions=1)
    fit = fit_ebm(data, spec, pair, bandings=EBM_BANDINGS)

    grid_terms = [t for t in fit.terms if len(t.term_features) == 2]
    assert len(grid_terms) == 1

    def real_bins(term: EbmTerm) -> int:
        """The hand count the implementation's numpy is measured against: walk the
        slots cell by cell, however the term is nested."""
        weights = term.bin_weights
        if isinstance(weights[0], tuple):
            return sum(1 for row in weights for w in row if w != 0)
        return sum(1 for w in weights if w != 0)

    expected = sum(real_bins(t) for t in fit.terms)
    # A grid with a single real cell would prove nothing about cell-vs-term counting.
    assert expected > len(fit.terms)

    result = compute_ebm_diagnostics(
        fit, spec, pair, train=data[:1500], holdout=data[1500:], bandings=EBM_BANDINGS,
    )
    assert result.complexity.parameter_count == expected


@pytest.mark.req("FR-171")
def test_the_ebm_arm_uses_the_same_partition_as_the_gbm_arm() -> None:
    """FR-171: the universal block is one function, so both arms report the same
    shape of diagnostics on one book — same fields, same levels, same bin counts — and
    differ only in the numbers.

    That shape identity is what makes FR-186's comparison a comparison rather than
    two conventions placed side by side: an actuary weighing an EBM's lift against a
    GBM's is reading the same arithmetic."""
    data = _ebm_book()
    train, holdout = data[:1500], data[1500:]

    ebm_spec = _ebm_spec(EBM_FACTORS)
    ebm_fit = fit_ebm(train, ebm_spec, EBM_FACTORS, bandings=EBM_BANDINGS)
    ebm_result = compute_ebm_diagnostics(
        ebm_fit, ebm_spec, EBM_FACTORS, train=train, holdout=holdout,
        bandings=EBM_BANDINGS,
    )

    gbm_spec = _gbm_spec(EBM_FACTORS)
    gbm_fit = fit_gbm(train, gbm_spec, EBM_FACTORS, bandings=EBM_BANDINGS)
    gbm_result = compute_gbm_diagnostics(
        gbm_fit.result, gbm_fit.booster_bytes, gbm_spec, EBM_FACTORS,
        train=train, holdout=holdout, bandings=EBM_BANDINGS,
    )

    ebm_holdout = ebm_result.universal.holdout
    gbm_holdout = gbm_result.universal.holdout
    assert set(type(ebm_holdout).model_fields) == set(type(gbm_holdout).model_fields)
    assert {c.factor for c in ebm_holdout.ae_by_factor} == {
        c.factor for c in gbm_holdout.ae_by_factor
    }
    assert len(ebm_holdout.lift) == len(gbm_holdout.lift)
    assert len(ebm_holdout.calibration) == len(gbm_holdout.calibration)
    # Same shape, different models: the two arms' mu's are built by different
    # arithmetic, so the holdout A/E cannot coincide.
    assert ebm_holdout.ae_overall != gbm_holdout.ae_overall


@pytest.mark.req("FR-178")
def test_the_type_iii_block_records_each_operand_it_does_not_test() -> None:
    """FR-178's second half: the GLM path's type-III block excluded an operand with a code
    comment and no record, so a reader could not see the exclusion. One omission per
    operand, and the cross is tested in their place."""
    frame = _book()
    area, noise = _factor("area"), _factor("noise")
    cross = _factor(
        "area_x_noise", "area", type=FactorType.INTERACTION, source_columns=(),
        operand_factor_ids=(area.id, noise.id),
    )
    factors = [area, noise, cross]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4500], holdout=frame[4500:]
    )
    assert result.glm is not None
    assert {t.factor for t in result.glm.type_iii_tests} == {"area_x_noise"}
    assert {(o.factor, o.reason.value) for o in result.glm.type_iii_omitted} == {
        ("area", "operand_of_interaction"),
        ("noise", "operand_of_interaction"),
    }


@pytest.mark.req("FR-178")
def test_a_glm_without_a_cross_records_no_type_iii_omission() -> None:
    frame = _book()
    factors = [_factor("area"), _factor("noise")]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(
        fit, spec, factors, train=frame[:4500], holdout=frame[4500:]
    )
    assert result.glm is not None
    assert result.glm.type_iii_omitted == ()


# --------------------------------------------------------------------------------------
# FR-111 (amended 2026-10-12, SL-1675) — a weight-0 row is in no diagnostic's population
# --------------------------------------------------------------------------------------

COUNT = "rows_excluded_zero_weight"
ZERO_WEIGHT = WeightSpec(kind="column", column="w")


def _with_weights(book: pl.DataFrame, train_rows: int) -> pl.DataFrame:
    """Add `w`: 0 on every 7th train row and every 3rd holdout row, else 1.

    The two partitions lose **different** numbers of rows, so a count swapped between
    train and holdout cannot pass.
    """
    index = np.arange(book.height)
    zero = np.where(index < train_rows, index % 7 == 0, index % 3 == 0)
    return book.with_columns(pl.Series("w", np.where(zero, 0.0, 1.0)))


def _drop_zero(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.filter(pl.col("w") > 0)


def _walk(
    got: object, want: object, path: str, diffs: list[str], counts: dict[str, tuple[object, object]]
) -> None:
    """Compare two results field by field, walked from `model_fields`.

    A field added to a result model later is compared without anyone editing this test.
    `rows_excluded_zero_weight` is the one field allowed to differ; it is collected, not
    compared, and the caller asserts its values.
    """
    if isinstance(got, BaseModel):
        assert type(got) is type(want), path
        for name in type(got).model_fields:
            if name == COUNT:
                counts[path] = (getattr(got, name), getattr(want, name))
                continue
            _walk(getattr(got, name), getattr(want, name), f"{path}.{name}", diffs, counts)
    elif dataclasses.is_dataclass(got) and not isinstance(got, type):
        # `DiagnosticsResult` is a dataclass wrapping the pydantic blocks.
        assert type(got) is type(want), path
        for field in dataclasses.fields(got):
            _walk(
                getattr(got, field.name), getattr(want, field.name),
                f"{path}.{field.name}", diffs, counts,
            )
    elif isinstance(got, (tuple, list)):
        assert isinstance(want, (tuple, list)), path
        assert len(got) == len(want), f"{path}: length"
        for i, (a, b) in enumerate(zip(got, want, strict=True)):
            _walk(a, b, f"{path}[{i}]", diffs, counts)
    elif isinstance(got, float):
        assert isinstance(want, float), path
        both_nan = math.isnan(got) and math.isnan(want)
        if not (both_nan or math.isclose(got, want, rel_tol=1e-9, abs_tol=1e-12)):
            diffs.append(f"{path}: {got!r} != {want!r}")
    elif got != want:
        diffs.append(f"{path}: {got!r} != {want!r}")


def _assert_parity(
    with_zero: object, without: object, *, partitions: dict[str, int]
) -> None:
    """Every field equals the claims-only frame's; the count equals the rows removed."""
    diffs: list[str] = []
    counts: dict[str, tuple[object, object]] = {}
    _walk(with_zero, without, "", diffs, counts)
    assert not diffs, "\n".join(diffs[:12])
    assert counts == {path: (removed, 0) for path, removed in partitions.items()}


def _glm_frames() -> tuple[pl.DataFrame, pl.DataFrame, GlmSpec, list[Factor]]:
    book = _with_weights(_book(3_000), 2_000)
    factors = [_factor("area"), _factor("noise")]
    spec = _spec(factors).model_copy(update={"weight": ZERO_WEIGHT})
    return book[:2_000], book[2_000:], spec, factors


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-183")
def test_a_weight_zero_row_is_not_counted_in_a_partitions_rows_or_ae() -> None:
    """R2: on main `rows` counts the weight-0 rows and `ae_overall` sums their response."""
    train, holdout, spec, factors = _glm_frames()
    fit = fit_glm(_drop_zero(train), spec, factors).result

    result = compute_diagnostics(
        fit, spec, factors, train=train, holdout=holdout, type_iii=False
    )

    assert result.universal.train.rows == _drop_zero(train).height
    assert result.universal.holdout.rows == _drop_zero(holdout).height
    claims_only = compute_diagnostics(
        fit, spec, factors, train=_drop_zero(train), holdout=_drop_zero(holdout), type_iii=False
    )
    assert result.universal.train.ae_overall == pytest.approx(
        claims_only.universal.train.ae_overall
    )
    assert result.universal.holdout.ae_overall == pytest.approx(
        claims_only.universal.holdout.ae_overall
    )


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-183")
def test_every_glm_diagnostic_equals_the_claims_only_frames() -> None:
    """R3, GLM: every field, walked from `model_fields`, with a per-partition count."""
    train, holdout, spec, factors = _glm_frames()
    fit = fit_glm(_drop_zero(train), spec, factors).result

    with_zero = compute_diagnostics(fit, spec, factors, train=train, holdout=holdout)
    without = compute_diagnostics(
        fit, spec, factors, train=_drop_zero(train), holdout=_drop_zero(holdout)
    )

    _assert_parity(
        with_zero, without,
        partitions={
            ".universal.train": train.height - _drop_zero(train).height,
            ".universal.holdout": holdout.height - _drop_zero(holdout).height,
        },
    )


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-183")
def test_every_gbm_diagnostic_equals_the_claims_only_frames() -> None:
    """R3, GBM (XGBoost): the same walk through `compute_gbm_diagnostics`."""
    book = _with_weights(_book(3_000), 2_000)
    factors = [_factor("area"), _factor("noise")]
    spec = _gbm_spec(factors).model_copy(update={"weight": ZERO_WEIGHT})
    train, holdout = book[:2_000], book[2_000:]
    fit = fit_gbm(_drop_zero(train), spec, factors)

    with_zero = compute_gbm_diagnostics(
        fit.result, fit.booster_bytes, spec, factors, train=train, holdout=holdout
    )
    without = compute_gbm_diagnostics(
        fit.result, fit.booster_bytes, spec, factors,
        train=_drop_zero(train), holdout=_drop_zero(holdout),
    )

    _assert_parity(
        with_zero, without,
        partitions={
            ".universal.train": train.height - _drop_zero(train).height,
            ".universal.holdout": holdout.height - _drop_zero(holdout).height,
        },
    )


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-183")
def test_every_ebm_diagnostic_equals_the_claims_only_frames() -> None:
    """R3, EBM: the same walk through `compute_ebm_diagnostics`."""
    book = _with_weights(_ebm_book(2_000), 1_500)
    spec = _ebm_spec(EBM_FACTORS, weight=ZERO_WEIGHT)
    train, holdout = book[:1_500], book[1_500:]
    fit = fit_ebm(_drop_zero(train), spec, EBM_FACTORS, bandings=EBM_BANDINGS)

    with_zero = compute_ebm_diagnostics(
        fit, spec, EBM_FACTORS, train=train, holdout=holdout, bandings=EBM_BANDINGS
    )
    without = compute_ebm_diagnostics(
        fit, spec, EBM_FACTORS, train=_drop_zero(train), holdout=_drop_zero(holdout),
        bandings=EBM_BANDINGS,
    )

    _assert_parity(
        with_zero, without,
        partitions={
            ".universal.train": train.height - _drop_zero(train).height,
            ".universal.holdout": holdout.height - _drop_zero(holdout).height,
        },
    )


@pytest.mark.req("FR-187")
def test_a_backtest_excludes_weight_zero_rows_and_reports_the_count() -> None:
    """R3, backtest: `backtest_model` runs the same `_partition` on its one partition."""
    train, holdout, spec, factors = _glm_frames()
    fit = fit_glm(_drop_zero(train), spec, factors).result
    kwargs = {
        "model_ref": "model:freq@1",
        "dataset_version_ref": "dataset_version:later@2",
        "fitted_on_ref": "dataset_version:fitted@1",
    }

    with_zero = backtest_model(fit, spec, factors, holdout, **kwargs)
    without = backtest_model(fit, spec, factors, _drop_zero(holdout), **kwargs)

    _assert_parity(
        with_zero, without,
        partitions={".partition": holdout.height - _drop_zero(holdout).height},
    )


@pytest.mark.req("FR-110")
def test_the_negative_binomial_unit_deviance_uses_the_declared_theta() -> None:
    """PL-1856 A-R3. θ is R/MASS `glm.nb`'s (variance μ + μ²/θ), and the unit deviance is
    2[y·ln(y/μ) - (y+θ)·ln((y+θ)/(μ+θ))] with the `y = 0` limit taken.

    Pinned against values worked by hand for μ = 1, θ = 2:
      y = 0:  2·[0 - 2·ln(2/3)]            = 4·ln(3/2)            = 1.6218604324326575
      y = 2:  2·[2·ln 2 - 4·ln(4/3)]       = 4·ln 2 - 8·ln(4/3)   = 0.4711321426255344
    The Poisson deviance of the same rows is 2·(0 - (0-1)) = 2 and 2·(2·ln 2 - 1), so a NB
    value equal to it means θ was ignored — the defect this test exists for.
    """
    y = np.array([0.0, 2.0])
    mu = np.array([1.0, 1.0])
    got = unit_deviance(y, mu, family="negative_binomial", theta=2.0)
    assert got == pytest.approx([1.6218604324326575, 0.4711321426255344], abs=1e-12)
    assert not np.allclose(got, unit_deviance(y, mu, family="poisson"))
    # θ → ∞ is the Poisson limit: the declared θ is what separates the two.
    big = unit_deviance(y, mu, family="negative_binomial", theta=1e9)
    assert big == pytest.approx(unit_deviance(y, mu, family="poisson"), abs=1e-6)


@pytest.mark.req("FR-110")
def test_a_negative_binomial_deviance_without_theta_is_refused_not_defaulted() -> None:
    """PL-1856 DP-T: no θ is supplied by omission, glum's 1.0 included."""
    y = np.array([0.0, 2.0])
    mu = np.array([1.0, 1.0])
    with pytest.raises(ValueError, match="theta"):
        unit_deviance(y, mu, family="negative_binomial")
    with pytest.raises(ValueError, match="theta"):
        deviance(y, mu, family="negative_binomial")
    with pytest.raises(ValueError, match="theta"):
        unit_deviance(y, mu, family="negative_binomial", theta=0.0)


# --------------------------------------------------------------------------------------
# PL-1856 A-R4 / FR-89 — a GLM factor fitted against its declared direction is reported
# --------------------------------------------------------------------------------------


def _age_book(slope: float, n: int = 6000, seed: int = 20261022) -> pl.DataFrame:
    """Frequency with log-rate `slope` per year of age, so the fitted direction is known."""
    rng = np.random.default_rng(seed)
    age = rng.integers(18, 80, size=n).astype(float)
    exposure = rng.uniform(0.5, 1.5, size=n)
    lam = 0.1 * np.exp(slope * (age - 40.0)) * exposure
    return pl.DataFrame(
        {
            "age": age,
            "area": rng.choice(["a", "b", "c"], size=n),
            "zone": rng.choice(["x", "y"], size=n),
            "exposure_years": exposure,
            "claim_count": rng.poisson(lam).astype(float),
        }
    )


def _directed(slug: str, direction: MonotonicDirection, **over: object) -> Factor:
    return _factor(
        slug, monotonic_direction=direction,
        monotonic_rationale="Declared by the actuary for this test (FR-89).", **over,
    )


@pytest.mark.req("FR-89")
def test_a_glm_factor_fitted_against_its_declared_direction_is_reported() -> None:
    """FR-89: the direction is *checked (not enforced) for GLMs, where a violation is
    reported as a diagnostic*. Declared `increasing`, simulated to fall: one entry, not
    held, with a positive violation on the mean scale."""
    frame = _age_book(slope=-0.02)
    factors = [_directed("age", MonotonicDirection.INCREASING)]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(fit, spec, factors, train=frame[:4500], holdout=frame[4500:])
    assert result.glm is not None
    (check,) = result.glm.monotonicity
    assert (check.factor, check.declared) == ("age", "increasing")
    assert check.holds is False
    assert check.worst_violation > 0.0


@pytest.mark.req("FR-89")
def test_a_glm_factor_fitted_along_its_declared_direction_holds() -> None:
    frame = _age_book(slope=0.02)
    factors = [_directed("age", MonotonicDirection.INCREASING)]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(fit, spec, factors, train=frame[:4500], holdout=frame[4500:])
    assert result.glm is not None
    (check,) = result.glm.monotonicity
    assert check.holds is True
    assert check.worst_violation == 0.0
    assert result.glm.monotonicity_omitted == ()


@pytest.mark.req("FR-89")
def test_a_glm_without_a_declared_direction_reports_no_check_and_no_omission() -> None:
    frame = _age_book(slope=0.02)
    factors = [_factor("age")]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(fit, spec, factors, train=frame[:4500], holdout=frame[4500:])
    assert result.glm is not None
    assert result.glm.monotonicity == ()
    assert result.glm.monotonicity_omitted == ()


@pytest.mark.req("FR-89")
@pytest.mark.req("FR-178")
def test_a_declared_direction_that_cannot_be_swept_is_omitted_with_its_reason() -> None:
    """PL-1856 DP-M (b), FR-178's own pattern: a declared direction always yields a check
    or an omission naming why not, never nothing. An operand of a cross is not swept alone
    (it would recombine into cells the fit never saw); a text column has no order to sweep."""
    frame = _age_book(slope=0.02)
    area = _directed("area", MonotonicDirection.INCREASING)
    other = _factor("zone")
    cross = _factor(
        "area_x_zone", "area", type=FactorType.INTERACTION, source_columns=(),
        operand_factor_ids=(area.id, other.id),
    )
    factors = [area, other, cross]
    fit, spec = _fitted(frame[:4500], factors)
    result = compute_diagnostics(fit, spec, factors, train=frame[:4500], holdout=frame[4500:])
    assert result.glm is not None
    assert result.glm.monotonicity == ()
    assert {(o.factor, o.reason.value) for o in result.glm.monotonicity_omitted} == {
        ("area", "operand_of_interaction"),
    }

    alone = [_directed("area", MonotonicDirection.INCREASING)]
    fit, spec = _fitted(frame[:4500], alone)
    result = compute_diagnostics(fit, spec, alone, train=frame[:4500], holdout=frame[4500:])
    assert result.glm is not None
    assert result.glm.monotonicity == ()
    assert {(o.factor, o.reason.value) for o in result.glm.monotonicity_omitted} == {
        ("area", "unordered_levels"),
    }


@pytest.mark.req("FR-89")
def test_a_banded_glm_factor_is_swept_in_band_order_not_label_order() -> None:
    """The bands are ordered by the banding's own `labels`, not alphabetically: these labels
    sort in the reverse of the band order, so a lexical sweep would call an increasing
    effect decreasing (and the converse)."""
    banding = Banding(
        id=uuid4(), slug="age-band-rev", dataset_id=uuid4(), version=1,
        column="age", method=BandingMethod.MANUAL,
        boundaries=(16.0, 30.0, 45.0, 60.0, 90.0),
        labels=("d-youngest", "c-young", "b-older", "a-oldest"),
    )
    band = _directed(
        "age_band", MonotonicDirection.INCREASING, type=FactorType.BANDING,
        banding_id=banding.id, source_columns=("age",),
    )
    for slope, expected in ((0.03, True), (-0.03, False)):
        frame = _age_book(slope=slope)
        fit = fit_glm(frame[:4500], _spec([band]), [band], bandings={banding.id: banding}).result
        result = compute_diagnostics(
            fit, _spec([band]), [band], train=frame[:4500], holdout=frame[4500:],
            bandings={banding.id: banding},
        )
        assert result.glm is not None
        (check,) = result.glm.monotonicity
        assert check.holds is expected


# --------------------------------------------------------------------------------------
# FR-171 / FR-183 / FR-184 (OQ-1692, ruled (b) as corrected 2026-11-05 11:55:25) — A/E is
# Σw·y / Σw·μ with w the model's declared weight column, else 1
# --------------------------------------------------------------------------------------


def _ae_spec(**over: object) -> GlmSpec:
    base: dict[str, object] = {
        "model_family_slug": "ae",
        "dataset_version_id": uuid4(),
        "response_column": "y",
    }
    base.update(over)
    return GlmSpec(**base)  # type: ignore[arg-type]


def _ae_partition(spec: GlmSpec, data: pl.DataFrame, family: str, power: float = 1.5):
    """`_partition` on hand-written rows: `mu` is the column `mu`, so every expected value
    below is arithmetic on the rows printed in the test, not a fitted number."""
    return _partition(
        data, spec, [_factor("area")],
        mu=data["mu"].to_numpy(), family=family, power=power,
        excluded_zero_weight=0, excluded_unknown_response=None,
        bandings=None, groupings=None,
    )


#: Severity: `y` is the per-claim mean cost, `n` the claim count, so `n·y` is the total cost
#: and `n·μ` the expected total. Area `a`: per-row 3000/3000 = 1.0, weighted
#: (1·1000 + 9·2000) / (1·1100 + 9·1900) = 19000 / 18200. Area `b`: (2·500 + 3·800) /
#: (2·400 + 3·1000) = 3400 / 3800.
_SEV = pl.DataFrame(
    {
        "area": ["a", "a", "b", "b"],
        "y": [1000.0, 2000.0, 500.0, 800.0],
        "n": [1.0, 9.0, 2.0, 3.0],
        "mu": [1100.0, 1900.0, 400.0, 1000.0],
    }
)
_SEV_SPEC = _ae_spec(
    response_column="y", family="gamma", offset=OffsetSpec(kind="none"),
    weight=WeightSpec(kind="column", column="n"),
)


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-184")
def test_a_severity_books_ae_is_weighted_by_the_claim_count() -> None:
    """On main this is the per-row ratio Σy/Σμ = 4300/4400, total-cost-wrong."""
    part = _ae_partition(_SEV_SPEC, _SEV, "gamma")

    weighted = (1 * 1000 + 9 * 2000 + 2 * 500 + 3 * 800) / (
        1 * 1100 + 9 * 1900 + 2 * 400 + 3 * 1000
    )
    assert weighted == pytest.approx(22400 / 22000)
    assert part.ae_overall == pytest.approx(weighted, rel=1e-12)
    assert part.ae_overall != pytest.approx(4300 / 4400)


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-184")
def test_a_frequency_books_ae_ignores_exposure_because_mu_carries_it() -> None:
    """`μ` is already the expected count, so w = 1: A/E = Σy / Σμ before and after, overall and
    by level, with the interval exactly main's `z·√actual / expected`. Green at the base."""
    data = pl.DataFrame(
        {
            "area": ["a", "a", "b", "b"],
            "y": [1.0, 0.0, 2.0, 1.0],
            "exposure_years": [0.25, 1.5, 0.5, 1.0],
            "mu": [0.3, 0.9, 1.4, 0.6],
        }
    )
    spec = _ae_spec(
        response_column="y", offset=OffsetSpec(kind="log_column", column="exposure_years")
    )
    part = _ae_partition(spec, data, "poisson")

    assert part.ae_overall == sum([1.0, 0.0, 2.0, 1.0]) / sum([0.3, 0.9, 1.4, 0.6])
    by = {c.level: c for c in part.ae_by_factor}
    for level, (ys, mus) in {"a": ([1.0, 0.0], [0.3, 0.9]), "b": ([2.0, 1.0], [1.4, 0.6])}.items():
        actual, expected = sum(ys), sum(mus)
        assert by[level].actual == actual
        assert by[level].expected == expected
        assert by[level].ae == actual / expected
        half = _NORMAL_975 * math.sqrt(actual) / expected
        assert by[level].ci_95 == (actual / expected - half, actual / expected + half)


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-184")
def test_a_pure_premium_is_weighted_only_when_exposure_is_the_declared_weight() -> None:
    """The weight is whatever makes w·y the aggregate. Exposure carried as an offset has put the
    aggregate in μ (w = 1); exposure declared as the weight column is the weight."""
    data = pl.DataFrame(
        {
            "area": ["a", "b", "b"],
            "y": [100.0, 40.0, 10.0],
            "exposure_years": [0.5, 2.0, 1.0],
            "mu": [60.0, 70.0, 20.0],
        }
    )
    tweedie = {"family": "tweedie", "family_params": {"power": 1.5}}
    as_offset = _ae_spec(offset=OffsetSpec(kind="log_column", column="exposure_years"), **tweedie)
    as_weight = _ae_spec(
        offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="exposure_years"), **tweedie,
    )

    assert _ae_partition(as_offset, data, "tweedie").ae_overall == pytest.approx(
        (100 + 40 + 10) / (60 + 70 + 20), rel=1e-12
    )
    assert _ae_partition(as_weight, data, "tweedie").ae_overall == pytest.approx(
        (0.5 * 100 + 2 * 40 + 1 * 10) / (0.5 * 60 + 2 * 70 + 1 * 20), rel=1e-12
    )


@pytest.mark.req("FR-171")
@pytest.mark.req("FR-183")
def test_a_cells_actual_expected_and_ae_are_the_weighted_sums() -> None:
    part = _ae_partition(_SEV_SPEC, _SEV, "gamma")

    by = {c.level: c for c in part.ae_by_factor}
    assert by["a"].actual == pytest.approx(1 * 1000 + 9 * 2000)
    assert by["a"].expected == pytest.approx(1 * 1100 + 9 * 1900)
    assert by["a"].ae == pytest.approx(19000 / 18200, rel=1e-12)
    assert by["b"].actual == pytest.approx(2 * 500 + 3 * 800)
    assert by["b"].expected == pytest.approx(2 * 400 + 3 * 1000)
    assert by["b"].ae == pytest.approx(3400 / 3800, rel=1e-12)
    # The overall is the total of the same sums, not a second formula.
    assert part.ae_overall == pytest.approx(
        sum(c.actual for c in by.values()) / sum(c.expected for c in by.values()), rel=1e-12
    )


@pytest.mark.req("FR-171")
def test_a_weighted_cells_interval_is_ratio_z_over_root_sum_of_weights() -> None:
    """Under a weight column `actual` is a total cost, so √actual is no longer a count's
    standard error (DP-M1): the half-width is ratio·z/√Σw."""
    part = _ae_partition(_SEV_SPEC, _SEV, "gamma")

    by = {c.level: c for c in part.ae_by_factor}
    for level, sum_w in {"a": 1 + 9, "b": 2 + 3}.items():
        ratio = by[level].ae
        half = ratio * _NORMAL_975 / math.sqrt(sum_w)
        assert by[level].ci_95 == pytest.approx((ratio - half, ratio + half), rel=1e-12)


# --- the finer-level actual-versus-expected (FR-109, decision #1908) --------------------


def _postcode_chain_groupings() -> tuple[Grouping, dict[UUID, Grouping]]:
    """`area` (postcode to area) is `region`'s parent; `region` reads its own `area` column, so
    the chain holds under the rules a chain must satisfy (PR #1947)."""
    common: dict[str, object] = {
        "dataset_id": uuid4(),
        "version": 1,
        "column": "postcode",
        "method": GroupingMethod.MANUAL,
        "unseen_level_behaviour": UnseenLevelBehaviour.ERROR,
    }
    area = Grouping(
        id=uuid4(), slug="area", mapping={"AB1": "AB", "AB2": "AB", "CD1": "CD"}, **common  # type: ignore[arg-type]
    )
    region = Grouping(
        id=uuid4(),
        slug="region",
        mapping={"AB": "NORTH", "CD": "SOUTH"},
        parent_grouping_id=area.id,
        **{**common, "column": "area"},  # type: ignore[arg-type]
    )
    return region, {area.id: area, region.id: region}


@pytest.mark.req("FR-109")
def test_the_finer_level_ae_equals_the_hand_computed_table() -> None:
    """Six rows on a two-level chain, A/E as FR-171 defines it, against the table worked by
    hand for #1506 (no weight column, so the A/E weight is 1; exposure 1 a row)."""
    from pricing_core.modelling.diagnostics import finer_level_ae

    region, groupings = _postcode_chain_groupings()
    frame = pl.DataFrame({"postcode": ["AB1", "AB1", "AB2", "AB2", "CD1", "CD1"]})
    result = finer_level_ae(
        "region",
        region,
        groupings,
        frame,
        y=np.array([1.0, 0.0, 2.0, 1.0, 0.0, 1.0]),
        mu=np.array([0.5, 0.5, 1.0, 1.0, 0.8, 0.4]),
        ae_weights=np.ones(6),
        exposure=np.ones(6),
        weighted=False,
    )
    assert [level.name for level in result] == ["postcode", "area"]
    z = 1.959963984540054
    # (actual, expected, exposure, half-width of the interval on the ratio)
    hand = {
        ("postcode", "AB1"): (1.0, 1.0, 2.0, z * 1.0 / 1.0),
        ("postcode", "AB2"): (3.0, 2.0, 2.0, z * math.sqrt(3.0) / 2.0),
        ("postcode", "CD1"): (1.0, 1.2, 2.0, z * 1.0 / 1.2),
        ("area", "AB"): (4.0, 3.0, 4.0, z * 2.0 / 3.0),
        ("area", "CD"): (1.0, 1.2, 2.0, z * 1.0 / 1.2),
    }
    got = {}
    for level in result:
        assert level.unavailable_rows == 0
        for cell in level.cells:
            assert cell.factor == "region"
            got[(level.name, cell.level)] = cell
    assert set(got) == set(hand)
    for key, (actual, expected, exposure, half) in hand.items():
        cell = got[key]
        ratio = actual / expected
        assert cell.actual == pytest.approx(actual)
        assert cell.expected == pytest.approx(expected)
        assert cell.ae == pytest.approx(ratio)
        assert cell.ci_95 == pytest.approx((ratio - half, ratio + half))
        assert cell.exposure_years is not None
        assert float(cell.exposure_years) == pytest.approx(exposure)


@pytest.mark.req("FR-109")
def test_a_finer_level_with_its_column_absent_is_not_available_never_empty() -> None:
    from pricing_core.modelling.diagnostics import finer_level_ae

    region, groupings = _postcode_chain_groupings()
    result = finer_level_ae(
        "region",
        region,
        groupings,
        pl.DataFrame({"outcode": ["AB1"]}),
        y=np.array([1.0]),
        mu=np.array([0.5]),
        ae_weights=np.ones(1),
        exposure=np.ones(1),
        weighted=False,
    )
    assert [level.name for level in result] == ["postcode", "area"]
    for level in result:
        assert level.cells == ()
        assert level.unavailable_rows == 1
        assert float(level.unavailable_exposure) == pytest.approx(1.0)
        assert level.unavailable_actual == pytest.approx(1.0)
        assert level.unavailable_expected == pytest.approx(0.5)


@pytest.mark.req("FR-109")
def test_the_chained_factors_are_the_grouping_factors_whose_grouping_has_a_parent() -> None:
    """One rule for the fit and the diagnostics read (#1506 slice 5): a `grouping` Factor on a
    chained grouping has a finer level; one on an unchained grouping, an identity Factor, and a
    Factor whose grouping was not supplied do not."""
    from pricing_core.modelling.diagnostics import chained_factors

    region, groupings = _postcode_chain_groupings()
    area = next(g for g in groupings.values() if g.id != region.id)
    on_region = _factor("region", type=FactorType.GROUPING, grouping_id=region.id)
    on_area = _factor("area", type=FactorType.GROUPING, grouping_id=area.id)
    unsupplied = _factor("lost", type=FactorType.GROUPING, grouping_id=uuid4())
    plain = _factor("age")
    found = chained_factors([plain, on_area, on_region, unsupplied], groupings)
    assert [(factor.slug, grouping.slug) for factor, grouping in found] == [("region", "region")]
    assert chained_factors([on_region], None) == ()


@pytest.mark.req("FR-109")
def test_a_chain_whose_parent_is_gone_is_not_available_and_never_fails_the_fit() -> None:
    """A stored Grouping can name a parent that is gone. The finer-level diagnostics then show
    that level as not available, with the fit's totals, and raise nothing: a diagnostic never
    fails a fit that scoring completes (the ruling of 2026-11-17 on #1506)."""
    from pricing_core.modelling.diagnostics import finer_level_ae

    region, _ = _postcode_chain_groupings()
    result = finer_level_ae(
        "region",
        region,
        {region.id: region},
        pl.DataFrame({"postcode": ["AB1", "CD1"]}),
        y=np.array([1.0, 0.0]),
        mu=np.array([0.5, 0.25]),
        ae_weights=np.ones(2),
        exposure=np.ones(2),
        weighted=False,
    )
    assert [level.name for level in result] == ["area"]
    (level,) = result
    assert level.cells == ()
    assert level.unavailable_rows == 2
    assert float(level.unavailable_exposure) == pytest.approx(2.0)
    assert level.unavailable_actual == pytest.approx(1.0)
    assert level.unavailable_expected == pytest.approx(0.75)


@pytest.mark.req("FR-109")
def test_rows_the_chain_refuses_are_one_not_available_row_and_the_totals_still_add_up() -> None:
    """An unseen postcode under `error`: its row is not available at the area level, with its
    count, exposure, actual and expected, so each level's totals equal the partition's."""
    from pricing_core.modelling.diagnostics import finer_level_ae

    region, groupings = _postcode_chain_groupings()
    y = np.array([1.0, 0.0, 2.0])
    mu = np.array([0.5, 0.5, 1.5])
    exposure = np.array([1.0, 2.0, 0.5])
    result = finer_level_ae(
        "region",
        region,
        groupings,
        pl.DataFrame({"postcode": ["AB1", "AB2", "ZZ9"]}),
        y=y,
        mu=mu,
        ae_weights=np.ones(3),
        exposure=exposure,
        weighted=False,
    )
    by_name = {level.name: level for level in result}
    assert by_name["postcode"].unavailable_rows == 0
    area = by_name["area"]
    assert [cell.level for cell in area.cells] == ["AB"]
    assert area.unavailable_rows == 1
    assert float(area.unavailable_exposure) == pytest.approx(0.5)
    assert area.unavailable_actual == pytest.approx(2.0)
    assert area.unavailable_expected == pytest.approx(1.5)
    for level in result:
        actual = sum(cell.actual for cell in level.cells) + level.unavailable_actual
        expected = sum(cell.expected for cell in level.cells) + level.unavailable_expected
        exposure_total = sum(float(cell.exposure_years or 0) for cell in level.cells) + float(
            level.unavailable_exposure
        )
        assert actual == pytest.approx(float(y.sum()))
        assert expected == pytest.approx(float(mu.sum()))
        assert exposure_total == pytest.approx(float(exposure.sum()))


def _region_on_a_chain() -> tuple[pl.DataFrame, Factor, dict[UUID, Grouping]]:
    """A book whose rating Factor is on `region` (reading `area`), chained under `area`
    (reading the raw `postcode`): the fit resolves as it does today, and the finer levels are
    rebuilt from `postcode` (decision #1908)."""
    rng = np.random.default_rng(20261117)
    n = 2000
    postcode = rng.choice(["AB1", "AB2", "CD1"], size=n)
    rate = {"AB1": 0.3, "AB2": 0.1, "CD1": 0.2}
    frame = pl.DataFrame(
        {
            "postcode": postcode,
            "area": [p[:2] for p in postcode],
            "exposure_years": np.ones(n),
            "claim_count": rng.poisson([rate[p] for p in postcode]).astype(float),
        }
    )
    common: dict[str, object] = {
        "dataset_id": uuid4(),
        "version": 1,
        "method": GroupingMethod.MANUAL,
        "unseen_level_behaviour": UnseenLevelBehaviour.ERROR,
    }
    area = Grouping(
        id=uuid4(), slug="area", column="postcode",
        mapping={"AB1": "AB", "AB2": "AB", "CD1": "CD"}, **common,  # type: ignore[arg-type]
    )
    region = Grouping(
        id=uuid4(), slug="region", column="area", mapping={"AB": "NORTH", "CD": "SOUTH"},
        parent_grouping_id=area.id, **common,  # type: ignore[arg-type]
    )
    factor = _factor(
        "region", "area", type=FactorType.GROUPING, grouping_id=region.id
    )
    return frame, factor, {area.id: area, region.id: region}


@pytest.mark.req("FR-109")
@pytest.mark.req("FR-183")
def test_a_fit_time_diagnostic_stores_the_finer_level_ae_for_both_partitions() -> None:
    """`compute_diagnostics(..., finer_levels=True)` stores, for train and for holdout, exactly
    what `finer_level_ae` gives over that partition's rows and fitted means."""
    from pricing_core.modelling.diagnostics import ae_weights, finer_level_ae

    frame, factor, groupings = _region_on_a_chain()
    train, holdout = frame[:1500], frame[1500:]
    spec = _spec([factor])
    fit = fit_glm(train, spec, [factor], groupings=groupings).result
    result = compute_diagnostics(
        fit, spec, [factor], train=train, holdout=holdout, groupings=groupings,
        finer_levels=True,
    )
    assert result.finer_level_ae is not None
    for part, entries in ((train, result.finer_level_ae.train),
                          (holdout, result.finer_level_ae.holdout)):
        (entry,) = entries
        assert (entry.factor, entry.grouping) == ("region", "region")
        expected = finer_level_ae(
            "region", groupings[factor.grouping_id], groupings, part,  # type: ignore[index]
            y=part["claim_count"].to_numpy(),
            mu=predict_glm(fit, part, [factor], spec, groupings=groupings),
            ae_weights=ae_weights(spec, part),
            exposure=part["exposure_years"].to_numpy(),
            weighted=False,
        )
        assert entry.levels == expected
        assert [level.name for level in entry.levels] == ["postcode", "area"]


@pytest.mark.req("FR-109")
def test_without_the_chain_loaded_the_finer_level_is_not_computed() -> None:
    """The default leaves the field `None` ("not available"): a caller that has not loaded a
    chain's parents (a backtest, a surrogate) records nothing rather than failing or guessing."""
    frame, factor, groupings = _region_on_a_chain()
    train, holdout = frame[:1500], frame[1500:]
    spec = _spec([factor])
    fit = fit_glm(train, spec, [factor], groupings=groupings).result
    result = compute_diagnostics(
        fit, spec, [factor], train=train, holdout=holdout, groupings=groupings
    )
    assert result.finer_level_ae is None


@pytest.mark.req("FR-109")
@pytest.mark.req("FR-183")
def test_the_finer_level_must_report_the_same_levels_for_train_and_holdout() -> None:
    """FR-183 for the finer level: train and holdout over the same Factors and levels, so they
    read side by side. A level on one partition alone is refused, as is a Factor on one alone."""
    from decimal import Decimal

    from pydantic import ValidationError

    from model_schema import FactorFinerLevels, FinerLevelAe, FinerLevelDiagnostics

    def entry(*names: str) -> FactorFinerLevels:
        return FactorFinerLevels(
            factor="region", grouping="region",
            levels=tuple(
                FinerLevelAe(
                    name=name, unavailable_rows=0, unavailable_exposure=Decimal("0"),
                    unavailable_actual=0.0, unavailable_expected=0.0,
                )
                for name in names
            ),
        )

    both = (entry("postcode", "area"),)
    FinerLevelDiagnostics(train=both, holdout=both)
    with pytest.raises(ValidationError, match="same factors and levels"):
        FinerLevelDiagnostics(train=both, holdout=(entry("postcode"),))
    with pytest.raises(ValidationError, match="same factors and levels"):
        FinerLevelDiagnostics(train=(entry("postcode"),), holdout=())
