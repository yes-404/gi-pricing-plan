"""GLM fitting against data whose answer is known (`02` FR-110, FR-111, FR-112, FR-113, FR-114,
FR-115).

The test that matters is not "does it return numbers" but **does it return the numbers
that generated the data**. Everything else here is a refusal: `02` FR-115 says a
degenerate fit is a named error, never a silently returned result, and R5 says an estimate
without uncertainty is not an estimate.
"""

from __future__ import annotations

import math
from decimal import Decimal
from uuid import uuid4

import numpy as np
import polars as pl
import pytest

from model_schema import (
    Banding,
    BandingMethod,
    BandingMinimums,
    BlobRef,
    Coefficient,
    Factor,
    FactorIntent,
    FactorType,
    GlmCvSpec,
    GlmSpec,
    LossTreatment,
    MonotonicDirection,
    OffsetSpec,
    ResponseKind,
    TweediePowerSpec,
    WeightSpec,
)
from model_schema.input_free import InputFreeError
from pricing_core.modelling import BandingError, GlmFitError, fit_glm
from pricing_core.modelling.factors import FactorResolutionError, resolve_factors


def _factor(slug: str, column: str, **over: object) -> Factor:
    fields: dict[str, object] = {"type": FactorType.IDENTITY, **over}
    return Factor(
        id=uuid4(), slug=slug, dataset_id=uuid4(), version=1,
        source_columns=(column,), **fields,
    )


def _frequency_data(n: int = 20_000, seed: int = 20260815) -> pl.DataFrame:
    """A Poisson book with coefficients we choose, so the fit has a right answer.

    log(mu) = log(exposure) - 2.0 + 0.5·[urban] + 0.03·(age - 40)
    """
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.25, 1.0, n)
    urban = rng.integers(0, 2, n)
    age = rng.integers(18, 80, n)
    eta = np.log(exposure) - 2.0 + 0.5 * urban + 0.03 * (age - 40)
    counts = rng.poisson(np.exp(eta))
    return pl.DataFrame(
        {
            "exposure_years": exposure,
            "area": ["urban" if u else "rural" for u in urban],
            "driv_age": age.astype(float),
            "claim_count": counts.astype(float),
        }
    )


def _spec(**over: object) -> GlmSpec:
    base: dict[str, object] = {
        "model_family_slug": "motor-frequency",
        "dataset_version_id": uuid4(),
        "response_column": "claim_count",
        "offset": OffsetSpec(kind="log_column", column="exposure_years"),
        "family": "poisson",
        "link": "log",
    }
    base.update(over)
    return GlmSpec(**base)  # type: ignore[arg-type]


@pytest.mark.req("FR-110")
def test_the_fit_recovers_the_coefficients_that_generated_the_data() -> None:
    """FR-110/111: Poisson, log link, `offset = log(exposure)`.

    Tolerances are loose enough for sampling noise at 20 000 rows and tight enough that a
    wrong offset, a dropped base level or a link mix-up moves the answer well outside them.
    """
    data = _frequency_data()
    factors = [_factor("area", "area"), _factor("driv_age", "driv_age")]

    result = fit_glm(data, _spec(), factors).result

    by_term = {c.term: c for c in result.coefficients}
    # Intercept absorbs the centring: the generator used 0.03 x (age - 40).
    assert by_term["intercept"].estimate == pytest.approx(-2.0 - 0.03 * 40, abs=0.06)
    assert by_term["area[urban]"].estimate == pytest.approx(0.5, abs=0.05)
    assert by_term["driv_age"].estimate == pytest.approx(0.03, abs=0.004)
    assert result.rows == data.height
    assert result.library_versions["glum"]


@pytest.mark.req("FR-113")
def test_every_coefficient_carries_its_uncertainty() -> None:
    """`02` R5. A point estimate alone is half a result, and the half that reads as
    more certain than it is."""
    result = fit_glm(_frequency_data(), _spec(), [_factor("area", "area")]).result

    for coefficient in result.coefficients:
        assert coefficient.std_error > 0.0
        low, high = coefficient.ci_95
        assert low < coefficient.estimate < high
        # The interval is the estimate ± 1.96 SE, so it must bracket by that much.
        assert high - low == pytest.approx(2 * 1.959963984540054 * coefficient.std_error, rel=1e-9)
        assert 0.0 <= coefficient.p_value <= 1.0

    urban = next(c for c in result.coefficients if c.term == "area[urban]")
    assert urban.relativity == pytest.approx(math.exp(urban.estimate))
    # A real effect at this sample size must be significant, or the standard errors are
    # not measuring what they claim to.
    assert urban.p_value < 1e-6


@pytest.mark.req("FR-113")
def test_the_relativity_table_marks_its_base_level() -> None:
    """FR-113: the base level is *marked*, at relativity 1.0.

    Omitting it is how a reader ends up believing a factor has one fewer level than it has.
    """
    result = fit_glm(_frequency_data(), _spec(), [_factor("area", "area")]).result

    table = result.relativities["area"]
    assert [level.level for level in table] == ["rural", "urban"]
    base = next(level for level in table if level.is_base)
    assert base.level == "rural"
    assert base.relativity == 1.0
    assert sum(level.is_base for level in table) == 1
    # Exposure comes with it, because "which level is base" is an exposure question.
    assert base.exposure is not None
    assert base.exposure > 0


@pytest.mark.req("FR-115")
def test_a_collinear_design_is_named_rather_than_returned() -> None:
    """FR-115: rank deficiency is an error with the offending terms, not a fit.

    Two columns carrying the same information leave their coefficients unidentified. A GLM
    library will happily return *something*; what it returns is not an estimate.
    """
    data = _frequency_data(4_000).with_columns(pl.col("driv_age").alias("driv_age_copy"))
    factors = [_factor("driv_age", "driv_age"), _factor("age_again", "driv_age_copy")]

    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, _spec(), factors)
    assert refused.value.code == "GLM_RANK_DEFICIENT"
    assert "collinear" in str(refused.value)


@pytest.mark.req("FR-111")
def test_zero_exposure_is_refused_rather_than_logged() -> None:
    """`log(0)` is `-inf`, and a row with no exposure carries no information.

    Filtering it silently would change the fitted population without saying so; passing it
    through produces a fit full of `nan` that some libraries still report as converged.
    """
    data = _frequency_data(2_000).with_columns(
        pl.when(pl.int_range(pl.len()) == 0)
        .then(0.0)
        .otherwise(pl.col("exposure_years"))
        .alias("exposure_years")
    )
    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, _spec(), [_factor("area", "area")])
    assert refused.value.code == "OFFSET_REQUIRED_FOR_FREQUENCY"


@pytest.mark.req("FR-111")
def test_a_poisson_spec_cannot_be_built_without_an_offset() -> None:
    """FR-111, refused at the type rather than warned about downstream.

    A frequency GLM fitted without `log(exposure)` models claims per *record* instead of
    claims per year, and its coefficients look perfectly reasonable on the screen.
    """
    with pytest.raises(ValueError, match="must declare an offset"):
        _spec(offset=OffsetSpec(kind="none"))


@pytest.mark.req("FR-90")
def test_a_prohibited_factor_cannot_be_resolved() -> None:
    """FR-90: the refusal is the whole point of the flag."""
    prohibited = _factor(
        "postcode", "area", prohibited=True,
        prohibited_reason="Proxy for a protected characteristic; board decision 2026-03.",
    )
    with pytest.raises(FactorResolutionError, match="prohibited"):
        resolve_factors(_frequency_data(100), [prohibited])


@pytest.mark.req("FR-87")
def test_a_missing_column_fails_loudly_at_resolution() -> None:
    """FR-87: a Factor is defined against a Dataset and resolved against a version.

    This is that resolution failing — the case the requirement exists for.
    """
    with pytest.raises(FactorResolutionError, match="does not have"):
        resolve_factors(_frequency_data(100), [_factor("gone", "no_such_column")])


@pytest.mark.req("FR-83")
@pytest.mark.req("FR-208")
def test_a_factor_type_that_is_not_implemented_says_so() -> None:
    """Silently treating a `spline` as its raw column would produce a fit nobody could
    tell from a correct one.

    The example used to be `banding`, which now resolves. Changed rather than deleted: the
    claim being tested is about the *unimplemented* arms of FR-83's closed set, and
    **three** of the eight are still unimplemented — `spline`, `polynomial` and
    `expression`. (Was "five of the eight"; `interaction` began resolving with FR-92
    on 2026-08-18, and `offset` stopped being unimplemented and became *superseded* with
    FR-209 on 2026-08-22. The distinction is the point of the next test.)
    """
    splined = Factor(
        id=uuid4(), slug="age_spline", dataset_id=uuid4(), version=1,
        type=FactorType.SPLINE, source_columns=("driv_age",),
    )
    with pytest.raises(FactorResolutionError, match="does not resolve yet"):
        resolve_factors(_frequency_data(100), [splined])


@pytest.mark.req("FR-209")
@pytest.mark.req("FR-208")
def test_an_offset_factor_is_refused_as_superseded_and_never_as_pending() -> None:
    """A superseded arm never resolves, so its refusal must not promise that it will.

    The generic refusal says the build "does not resolve yet", which is the right message
    for `spline` and the wrong one for `offset`: OQ-571 superseded the type on
    2026-08-22 because an offset is declared on the fit spec through `OffsetSpec`, and a
    Factor type meaning the same thing was a second mechanism for a solved problem. A
    caller told "yet" would reasonably wait for a release that is never coming.
    """
    factor = Factor(
        id=uuid4(), slug="exposure_offset", dataset_id=uuid4(), version=1,
        type=FactorType.OFFSET, source_columns=("driv_age",),
    )
    with pytest.raises(FactorResolutionError, match="superseded") as raised:
        resolve_factors(_frequency_data(100), [factor])
    assert "does not resolve yet" not in str(raised.value), (
        "a superseded arm was refused with the pending-slice message, which promises a "
        "release that FR-209 says will never come"
    )


@pytest.mark.req("FR-209")
@pytest.mark.req("FR-83")
def test_the_superseded_offset_arm_stays_in_the_closed_set() -> None:
    """FR-209 supersedes `offset` by refusing it permanently, **not** by removing it.

    Artifacts are immutable, so a Factor persisted with `type: "offset"` can never be
    rewritten; dropping the arm would turn `Factor.model_validate` on read into a
    `ValidationError` that fails a whole workspace's factor list rather than the one row.
    The enum is also the source the published OpenAPI is generated from (ADR-704), and
    external consumers have read it since Phase 0 — FR-207's 2026-08-22 ruling.

    This test exists because "superseded" reads like an invitation to delete the member,
    and the deletion would pass every other test in the suite.
    """
    assert FactorType.OFFSET in set(FactorType), (
        "FR-209 supersedes the `offset` Factor type by making its refusal permanent, "
        "not by removing the arm - removing it breaks reads of already-persisted factors"
    )
    assert len(set(FactorType)) == 8, (
        "FR-83 declares a closed set of eight; superseding an arm does not shrink it"
    )


@pytest.mark.req("FR-208")
def test_an_expression_factor_with_no_expression_is_refused_by_the_validator() -> None:
    """FR-208 as amended 2026-10-16 (`RL-1615`, `RL-1700`, WK-690 Slice 4): the `expression`
    arm resolves, because `Factor` carries `expression`. The verdict that used to be stated
    here, an expression Factor that is selectable and can never be resolved, is gone; its
    replacement is that an `expression` Factor naming no formula cannot be built at all, so
    an unresolvable one never reaches resolution."""
    with pytest.raises(ValueError, match="names no expression"):
        Factor(
            id=uuid4(), slug="age-over-ncd", dataset_id=uuid4(), version=1,
            type=FactorType.EXPRESSION, source_columns=("driv_age",),
        )


@pytest.mark.req("FR-89")
def test_a_monotonic_direction_requires_a_rationale() -> None:
    """FR-89: the direction is an actuarial judgement, and the next person needs to
    know whose and why."""
    with pytest.raises(ValueError, match="rationale"):
        _factor("age", "driv_age", monotonic_direction=MonotonicDirection.DECREASING)

    # ...and with one, it is accepted.
    assert _factor(
        "age", "driv_age",
        monotonic_direction=MonotonicDirection.DECREASING,
        monotonic_rationale="Frequency falls with age above 25; prevents noise-driven "
        "reversals in thin bands.",
    ).monotonic_direction is MonotonicDirection.DECREASING


@pytest.mark.req("FR-88")
def test_control_factors_are_fitted_but_not_rateable() -> None:
    """FR-88: year of account absorbs variance and is never rated on."""
    from pricing_core.modelling.factors import rateable

    risk = _factor("area", "area")
    control = _factor("year", "driv_age", intent=FactorIntent.CONTROL)
    assert rateable([risk, control]) == (risk,)


@pytest.mark.req("FR-88")
def test_only_risk_factors_are_rateable() -> None:
    """FR-88: "Rating Versions may only use `risk` factors" — an `offset` or `diagnostic`
    Factor is no more rateable than a `control` one (review F-1, SL 2124)."""
    from pricing_core.modelling.factors import rateable

    risk = _factor("area", "area")
    offset = _factor("exposure", "exposure_years", intent=FactorIntent.OFFSET)
    diagnostic = _factor("watch", "driv_age", intent=FactorIntent.DIAGNOSTIC)
    assert rateable([risk, offset, diagnostic]) == (risk,)


# -- What the first version of this file could not catch ---------------------------------
#
# Three independent audits found the same hole: every assertion here was either about a
# coefficient (which was right) or about a standard error being positive and its interval
# symmetric (which is true by construction). An SE wrong by 48x passed. These compare
# numbers to something computed independently.


def _gamma_severity(n: int = 4_000, scale: float = 1.0, seed: int = 20260815) -> pl.DataFrame:
    """A severity book with a known effect, at a chosen monetary scale.

    `scale` exists because the defect it catches was scale-dependent: the true standard
    error of a log-link Gamma coefficient does not change when every amount is multiplied
    by a hundred, and the old computation's did.
    """
    rng = np.random.default_rng(seed)
    urban = rng.integers(0, 2, n)
    mean = np.exp(1.0 + 0.5 * urban) * scale
    return pl.DataFrame(
        {
            "policy_id": [f"P{i}" for i in range(n)],
            "area": ["urban" if u else "rural" for u in urban],
            "claim_count": np.ones(n),
            "severity": rng.gamma(shape=2.0, scale=mean / 2.0),
            "exposure_years": np.ones(n),
        }
    )


@pytest.mark.req("FR-113")
def test_the_standard_error_of_a_severity_model_does_not_depend_on_the_currency_unit() -> None:
    """`02` R5, and the defect that made it a lie for every family except Poisson.

    The old working weight was `W = mu` for a log link — the Fisher information for Poisson
    and for nothing else. It ignored the variance function and the dispersion, so on a
    Gamma severity model over **minor units** the reported interval was ~48x too narrow: a
    nominal 95 % interval with 7 % coverage.

    Scale invariance is the sharpest test of it. Multiplying every amount by 100 cannot
    change what is known about a multiplicative effect, and under the old computation it
    changed the standard error by a factor of 100.
    """
    factors = [_factor("area", "area")]
    spec = _spec(
        family="gamma", response_column="severity",
        offset=OffsetSpec(kind="none"), weight=WeightSpec(kind="column", column="claim_count"),
    )

    pounds = fit_glm(_gamma_severity(scale=1.0), spec, factors).result
    pence = fit_glm(_gamma_severity(scale=100.0), spec, factors).result

    def area_term(result: object) -> Coefficient:
        """Whichever level is *not* the base — the base is chosen by exposure now, so its
        name is not knowable when the test is written."""
        return next(c for c in result.coefficients if c.term.startswith("area["))  # type: ignore[attr-defined]

    # The effect is ±0.5 depending on which level became the base; its size is the point.
    assert abs(area_term(pounds).estimate) == pytest.approx(0.5, abs=0.08)
    assert abs(area_term(pence).estimate) == pytest.approx(0.5, abs=0.08)
    assert area_term(pounds).std_error == pytest.approx(area_term(pence).std_error, rel=1e-6)
    # ...and it is the *right* size: ~0.032 at n=4000 with shape 2. A hundredfold error
    # would be unmissable against this bound.
    assert 0.01 < area_term(pounds).std_error < 0.10


@pytest.mark.req("FR-113")
def test_the_reported_interval_actually_covers_the_truth() -> None:
    """Coverage, measured rather than assumed.

    The old computation produced 7 % coverage on this shape while reporting 95 %. Forty
    replications is a coarse instrument — it would miss a 10 % error and cannot miss a
    tenfold one, which is the size of the defect it exists to catch.
    """
    truth, covered = 0.5, 0
    replications = 40
    for seed in range(replications):
        result = fit_glm(
            _gamma_severity(n=1_500, seed=seed),
            _spec(family="gamma", response_column="severity", offset=OffsetSpec(kind="none")),
            [_factor("area", "area")],
        ).result
        term = next(c for c in result.coefficients if c.term.startswith("area["))
        low, high = term.ci_95
        # ±0.5 depending on which level is the base; the interval must cover its own truth.
        signed = truth if term.estimate > 0 else -truth
        covered += low <= signed <= high

    assert covered >= replications * 0.8, (
        f"{covered}/{replications} nominal-95 % intervals covered the truth. Below 80 % the "
        "intervals are not what they claim to be."
    )


@pytest.mark.req("FR-111")
def test_a_weight_column_changes_the_answer() -> None:
    """FR-111: severity is weighted by claim count, burning cost by exposure.

    Nothing exercised the weight path at all — replacing `weights` with `None` left every
    test green. Here the weights are deliberately informative, so ignoring them moves the
    estimate well outside tolerance.
    """
    data = _gamma_severity(2_000).with_columns(
        pl.when(pl.col("area") == "urban").then(20.0).otherwise(1.0).alias("claim_count")
    )
    spec = _spec(family="gamma", response_column="severity", offset=OffsetSpec(kind="none"))
    weighted_spec = _spec(
        family="gamma", response_column="severity", offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="claim_count"),
    )

    unweighted = fit_glm(data, spec, [_factor("area", "area")]).result
    weighted = fit_glm(data, weighted_spec, [_factor("area", "area")]).result

    def se(result: object) -> float:
        return next(c for c in result.coefficients if c.term.startswith("area[")).std_error  # type: ignore[attr-defined]

    # Twenty times the weight on the urban rows buys a materially tighter estimate of the
    # urban effect. Equal standard errors would mean the weights were discarded.
    assert se(weighted) < se(unweighted) * 0.75


@pytest.mark.req("FR-110")
def test_a_burning_cost_model_fits_at_all() -> None:
    """FR-111's third default, which had never run.

    The family string was built as `tweedie(p=1.5)`; glum parses the power by calling
    `float("p=1.5")`, so every burning cost fit raised a bare `ValueError` from inside the
    library — not even a named `GlmFitError`. No test constructed a non-Poisson family.
    """
    # Both levels carry cost; only the *amount* differs. A level at exactly zero is
    # perfect separation, which the new detector correctly refused when this fixture first
    # had it.
    data = _gamma_severity(2_000).with_columns(
        (
            pl.col("severity")
            * pl.when(pl.col("area") == "urban").then(1.0).otherwise(0.4)
        ).alias("burning_cost")
    )
    result = fit_glm(
        data,
        _spec(
            family="tweedie", family_params={"power": 1.5},
            response_column="burning_cost",
            offset=OffsetSpec(kind="log_column", column="exposure_years"),
        ),
        [_factor("area", "area")],
    ).result
    assert result.dispersion is not None
    assert all(c.std_error > 0 for c in result.coefficients)


@pytest.mark.req("FR-110")
def test_a_tweedie_power_outside_its_range_is_refused_by_the_spec() -> None:
    """At 1 it is Poisson and at 2 it is Gamma; between them it is what burning cost needs.

    Refused when the spec is built, not when the fit runs: it is a fact about the
    specification, and a spec that cannot be fitted should not be storable.
    """
    with pytest.raises(ValueError, match=r"must lie inside \(1, 2\)") as raised:
        _spec(family="tweedie", family_params={"power": 2.5}, response_column="severity",
              offset=OffsetSpec(kind="none"))
    assert isinstance(raised.value.errors()[0]["ctx"]["error"], InputFreeError)


@pytest.mark.req("FR-115")
def test_separation_is_refused_rather_than_returned_as_an_enormous_coefficient() -> None:
    """FR-115 names separation, and nothing detected it.

    A perfectly separated logit returned `converged=True` with a coefficient of 640 and
    p=0 — the "silently returned degenerate fit" the requirement exists to forbid.
    """
    n = 400
    rng = np.random.default_rng(3)
    x = rng.normal(size=n)
    data = pl.DataFrame(
        {
            "policy_id": [f"P{i}" for i in range(n)],
            "x": x,
            "converted": (x > 0).astype(float),
            "exposure_years": np.ones(n),
        }
    )
    with pytest.raises(GlmFitError) as refused:
        fit_glm(
            data,
            _spec(family="binomial", link="logit", response_column="converted",
                  offset=OffsetSpec(kind="none"), max_iter=10_000),
            [_factor("x", "x")],
        )
    assert refused.value.code == "GLM_SEPARATION_DETECTED"
    assert "x" in refused.value.terms


@pytest.mark.req("FR-113")
def test_a_non_multiplicative_link_reports_no_relativity_rather_than_one() -> None:
    """A relativity is `exp(β)` — a reading of a multiplicative model.

    Under `logit` the table used to report 1.0 for every level, so a factor spanning
    eighteen log-odds was presented as having no effect anywhere. Absent is the true
    statement; 1.0 is a false one.
    """
    n = 2_000
    rng = np.random.default_rng(11)
    urban = rng.integers(0, 2, n)
    data = pl.DataFrame(
        {
            "policy_id": [f"P{i}" for i in range(n)],
            "area": ["urban" if u else "rural" for u in urban],
            "converted": rng.binomial(1, 1 / (1 + np.exp(-(-0.5 + 1.2 * urban)))).astype(float),
            "exposure_years": np.ones(n),
        }
    )
    result = fit_glm(
        data,
        _spec(family="binomial", link="logit", response_column="converted",
              offset=OffsetSpec(kind="none")),
        [_factor("area", "area")],
    ).result
    table = result.relativities["area"]
    assert all(level.relativity is None for level in table)
    # ...and the effect is still readable, on the scale it exists on.
    urban_level = next(level for level in table if level.level == "urban")
    assert urban_level.estimate == pytest.approx(1.2, abs=0.2)


@pytest.mark.req("FR-113")
def test_the_base_level_is_the_one_carrying_the_most_exposure() -> None:
    """`02` §4.1 declares `base_level_method: largest_exposure`; the code chose
    alphabetically.

    It is not tidiness: every other level's relativity is expressed against the base, so a
    base holding 5 % of the exposure gives every relativity the standard error of a thin
    cell.
    """
    n = 3_000
    rng = np.random.default_rng(5)
    # 'a' is alphabetically first and holds almost nothing; 'c' holds the book.
    area = rng.choice(["a", "b", "c"], size=n, p=[0.05, 0.15, 0.80])
    data = pl.DataFrame(
        {
            "policy_id": [f"P{i}" for i in range(n)],
            "area": area,
            "exposure_years": np.ones(n),
            "claim_count": rng.poisson(0.1, n).astype(float),
        }
    )
    result = fit_glm(data, _spec(), [_factor("area", "area")]).result
    base = next(level for level in result.relativities["area"] if level.is_base)
    assert base.level == "c"


@pytest.mark.req("FR-83")
def test_a_boolean_factor_fits_rather_than_being_called_collinear() -> None:
    """`str(True)` is `"True"`; polars renders the same value as `"true"`.

    The dummy was therefore all-zero, and the failure surfaced as `GLM_RANK_DEFICIENT`
    "two or more terms are collinear" for a single term with nothing to be collinear with —
    the wrong cause, which is what FR-115's "offending factors identified" is for.
    """
    n = 2_000
    rng = np.random.default_rng(13)
    telematics = rng.integers(0, 2, n).astype(bool)
    data = pl.DataFrame(
        {
            "policy_id": [f"P{i}" for i in range(n)],
            "telematics": telematics,
            "exposure_years": np.ones(n),
            "claim_count": rng.poisson(np.exp(-2.0 + 0.4 * telematics)).astype(float),
        }
    )
    result = fit_glm(data, _spec(), [_factor("telematics", "telematics")]).result
    term = next(c for c in result.coefficients if c.term.startswith("telematics["))
    assert term.estimate == pytest.approx(0.4, abs=0.15)


@pytest.mark.req("FR-110")
def test_the_inverse_link_fits_rather_than_dying_inside_the_library() -> None:
    """FR-110 declares `inverse` supported, and it is the canonical Gamma link.

    It reached `glum` as the string `"inverse"`, which is not in that library's link
    vocabulary, and every such fit died on a bare `ValueError` raised from inside
    `_glm.py` — not a `GlmFitError`, and not anything a caller could act on. The link
    itself was never missing: `TweedieLink(p)` is `mu**(1-p)`, so `TweedieLink(2)` is
    `1/mu`. `predict._inverse_link` had implemented it all along, so the platform could
    score a model on a link it could not fit.

    The assertion is on the recovered coefficient, not merely on the absence of an
    exception: a link mapped to the *wrong* Tweedie power would also fit, and would
    return a number for every row.
    """
    rng = np.random.default_rng(20260818)
    n = 8_000
    age = rng.integers(18, 80, n).astype(float)
    # 1/mu = 0.5 + 0.004·(age - 40), so the fit has a right answer on the link scale.
    eta = 0.5 + 0.004 * (age - 40)
    data = pl.DataFrame(
        {"driv_age": age, "cost": rng.gamma(50.0, 1.0 / (50.0 * eta), n)}
    )
    spec = GlmSpec(
        model_family_slug="motor-severity",
        dataset_version_id=uuid4(),
        response_column="cost",
        offset=OffsetSpec(kind="none"),
        family="gamma",
        link="inverse",
    )

    result = fit_glm(data, spec, [_factor("driv_age", "driv_age")]).result

    assert result.converged
    slope = next(c for c in result.coefficients if c.term.startswith("driv_age"))
    assert slope.estimate == pytest.approx(0.004, abs=5e-4)
    intercept = result.intercept
    assert intercept is not None
    assert intercept.estimate == pytest.approx(0.5 - 0.004 * 40, abs=5e-3)
    # FR-113: no relativity under a non-multiplicative link — `exp(β)` means nothing
    # when the effect is additive on `1/mu`.
    assert slope.relativity is None


@pytest.mark.req("FR-115")
def test_a_response_outside_the_family_domain_is_named_rather_than_a_stack_trace() -> None:
    """FR-115's remainder: a `glum` refusal that is not rank deficiency.

    The fit site caught only `np.linalg.LinAlgError`, so the *only* library failure it
    named was a singular design. A Gamma severity response containing a nil settlement —
    an ordinary claims table, not a pathological one — reached the caller as a bare
    `ValueError: Some value(s) of y are out of the valid range for
    familyGammaDistribution.` raised from `glum/_glm.py:428`, and the job stored a stack
    trace where FR-115 promises a named error with something to act on.

    Not `GLM_RANK_DEFICIENT`: that code's message names collinear terms, and nothing here
    is collinear with anything. A wrong diagnosis sends the reader off to drop a factor
    that was never the problem.
    """
    rng = np.random.default_rng(20260822)
    n = 2_000
    age = rng.integers(18, 80, n).astype(float)
    cost = rng.gamma(4.0, 250.0, n)
    cost[7] = 0.0  # the nil settlement — Gamma's support is strictly positive
    data = pl.DataFrame({"driv_age": age, "cost": cost})
    spec = GlmSpec(
        model_family_slug="motor-severity",
        dataset_version_id=uuid4(),
        response_column="cost",
        offset=OffsetSpec(kind="none"),
        family="gamma",
        link="log",
    )

    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, spec, [_factor("driv_age", "driv_age")])

    assert refused.value.code == "GLM_FIT_FAILED"
    # The library's own words, carried across. The code says a fit was refused; only
    # `glum` knows *which* of its input checks refused it, and paraphrasing that is how a
    # message ends up naming the wrong cause.
    assert "out of the valid range" in str(refused.value)
    assert "familyGammaDistribution" in str(refused.value)
    # Actionable, not merely named (FR-115): the reader is told which inputs to look
    # at, and that nothing was estimated.
    assert "Nothing was estimated" in str(refused.value)
    assert refused.value.terms  # the design's terms, as every other GLM refusal carries
    assert isinstance(refused.value.__cause__, ValueError)


@pytest.mark.req("FR-115")
def test_a_malformed_weight_column_is_named_rather_than_a_stack_trace() -> None:
    """The same clause, reached by a different `glum` check.

    `glum` refuses a negative `sample_weight` in `_validation.py` before it solves
    anything, so this never touches the linear algebra and could not have been a
    `LinAlgError` on any input. A severity model weighted by claim count is the ordinary
    way a weight column reaches a fit (FR-111), which is what makes a bad one worth a
    named refusal rather than a traceback.
    """
    data = _frequency_data(2_000).with_columns(
        pl.when(pl.int_range(pl.len()) == 3)
        .then(-1.0)
        .otherwise(1.0)
        .alias("claim_weight")
    )
    spec = _spec(weight=WeightSpec(kind="column", column="claim_weight"))

    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, spec, [_factor("area", "area")])

    # Was `GLM_FIT_FAILED` carrying glum's "Sample weights must be non-negative". Since
    # SL-1675 the weight check runs before `glum` and names its own cause (06:10:04).
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    assert "claim_weight" in str(refused.value)


@pytest.mark.req("FR-115")
def test_a_singular_design_still_reaches_the_rank_deficient_code() -> None:
    """The clause order is load-bearing, and the language hides why.

    `np.linalg.LinAlgError` **subclasses `ValueError`** (numpy 2.5.2). The `except
    ValueError` backstop added for the failures above therefore swallows every singular
    design the moment it is written *above* the `LinAlgError` clause — first match wins —
    and `GLM_RANK_DEFICIENT` would never be raised again: silently, with the collinear fit
    still refused and only the diagnosis wrong.

    `test_a_collinear_design_is_named_rather_than_returned` further up would catch the
    regression; this one asserts the *reason*, so the next reader tidying the two clauses
    together meets it before running anything.
    """
    assert issubclass(np.linalg.LinAlgError, ValueError)

    data = _frequency_data(4_000).with_columns(pl.col("driv_age").alias("driv_age_copy"))
    factors = [_factor("driv_age", "driv_age"), _factor("age_again", "driv_age_copy")]

    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, _spec(), factors)
    assert refused.value.code == "GLM_RANK_DEFICIENT"


@pytest.mark.req("NFR-481")
def test_two_fits_of_one_spec_reproduce_identical_coefficients() -> None:
    """NFR-481's GLM half, which carried no marker until 2026-08-22.

    The requirement asks for two things and the suite proved one: `test_gbm.py` pins the
    booster hash, and nothing anywhere refitted a GLM and compared coefficients. The
    tolerance is the requirement's own 1e-10, not `pytest.approx`'s default — a solver
    that had gone non-deterministic would still pass a relative 1e-6.
    """
    data = _frequency_data()
    factors = [_factor("area", "area"), _factor("driv_age", "driv_age")]
    spec = _spec()

    first = fit_glm(data, spec, factors)
    second = fit_glm(data, spec, factors)

    assert [c.term for c in first.result.coefficients] == [
        c.term for c in second.result.coefficients
    ]
    for left, right in zip(
        first.result.coefficients, second.result.coefficients, strict=True
    ):
        assert abs(left.estimate - right.estimate) <= 1e-10, left.term


@pytest.mark.req("FR-179")
def test_fit_glm_refuses_a_seed_argument() -> None:
    """FR-179: `spec.seed` is the only seed, and the dead kwarg is gone.

    A deleted parameter and a silently-ignored one are indistinguishable to a caller until
    one of them raises — which is how `fit_glm(..., seed=…)` reached twenty call sites, four
    of them outside tests, without anyone noticing it did nothing. Asserting the raise is
    what stops the removal regressing into a re-added kwarg that is ignored again.

    No data is needed: Python binds arguments before the body runs, so the unexpected
    keyword is refused before the frame is ever touched.
    """
    with pytest.raises(TypeError, match="seed"):
        fit_glm(pl.DataFrame(), _spec(), [], seed=0)  # type: ignore[call-arg]


# --------------------------------------------------------------------------------------
# FR-111 (amended 2026-10-12, SL-1675) — a row whose declared weight is exactly 0 is absent
# --------------------------------------------------------------------------------------

WEIGHT_INVALID = "DECLARED_WEIGHT_INVALID"
CLAIM_WEIGHT = WeightSpec(kind="column", column="claim_count")


def _severity_book(
    nonclaimant_cost: float | None, n: int = 3_000, seed: int = 20261012
) -> pl.DataFrame:
    """A full severity book: every policy, with `claim_count` as the weight (FR-111).

    A non-claimant carries weight 0 and no real cost, so `nonclaimant_cost` is whatever the
    extract holds there — a nil settlement (0.0), which the Gamma family refuses, or a null.
    """
    rng = np.random.default_rng(seed)
    urban = rng.integers(0, 2, n)
    age = rng.integers(18, 80, n).astype(float)
    claims = rng.poisson(0.6, n).astype(float)
    cost = rng.gamma(4.0, 800.0 * np.exp(0.3 * urban + 0.01 * (age - 40.0)) / 4.0)
    costs = [
        float(c) if k > 0 else nonclaimant_cost for c, k in zip(cost, claims, strict=True)
    ]
    return pl.DataFrame(
        {
            "area": ["urban" if u else "rural" for u in urban],
            "driv_age": age,
            "claim_count": claims,
            "cost": pl.Series(costs, dtype=pl.Float64),
        }
    )


def _severity_spec() -> GlmSpec:
    return _spec(
        family="gamma", response_column="cost", offset=OffsetSpec(kind="none"), weight=CLAIM_WEIGHT
    )


SEVERITY_FACTORS = [_factor("area", "area"), _factor("driv_age", "driv_age")]


@pytest.mark.req("FR-111")
@pytest.mark.parametrize("nonclaimant_cost", [0.0, None], ids=["response-0", "response-null"])
def test_a_weight_zero_row_never_reaches_the_family_domain_check(
    nonclaimant_cost: float | None,
) -> None:
    """The full severity book fits, and fits as the claims-only book does (05:39:20 (i)).

    On main this is `GLM_FIT_FAILED`, and the cause is the Gamma family's response domain
    (a 0) or a NaN (a null): the non-claimant's response, which carries no weight, was read.
    Parity is asserted for the GLM without cross-validation only (`select_by` is not `cv`):
    excluding a row changes the CV fold assignment, so under CV it holds only under the same
    folds and is not claimed (05:47:19).
    """
    book = _severity_book(nonclaimant_cost)
    claims_only = book.filter(pl.col("claim_count") > 0)
    assert 0 < claims_only.height < book.height

    full = fit_glm(book, _severity_spec(), SEVERITY_FACTORS).result
    reference = fit_glm(claims_only, _severity_spec(), SEVERITY_FACTORS).result

    assert [c.term for c in full.coefficients] == [c.term for c in reference.coefficients]
    for got, want in zip(full.coefficients, reference.coefficients, strict=True):
        assert got.estimate == pytest.approx(want.estimate, abs=1e-10), got.term
        assert got.std_error == pytest.approx(want.std_error, abs=1e-10), got.term
    assert full.dispersion == pytest.approx(reference.dispersion, abs=1e-10)


@pytest.mark.req("FR-111")
def test_only_an_exact_zero_weight_is_excluded() -> None:
    """A tiny positive weight is a row; the rule is `== 0.0`, not a tolerance."""
    book = _severity_book(0.0).with_columns(
        pl.when(pl.col("claim_count") == 0)
        .then(1e-300)
        .otherwise(pl.col("claim_count"))
        .alias("claim_count")
    )
    # Every row now carries a positive weight, so the non-claimants' nil settlements are read.
    with pytest.raises(GlmFitError) as refused:
        fit_glm(book, _severity_spec(), SEVERITY_FACTORS)
    assert refused.value.code == "GLM_FIT_FAILED"
    assert "out of the valid range" in str(refused.value)


@pytest.mark.req("FR-111")
@pytest.mark.parametrize(
    "bad",
    [-1.0, None, float("inf"), float("nan")],
    ids=["negative", "null", "inf", "nan"],
)
def test_an_unusable_weight_is_refused_by_the_weight_code(bad: float | None) -> None:
    """Negative and null stay loud (05:39:20), under ONE code for every arm (06:10:04).

    The code names the cause. It replaced `GLM_FIT_FAILED` for a bad weight because the
    weight check runs before `glum` is reached.
    """
    book = _severity_book(500.0).with_columns(
        pl.when(pl.int_range(pl.len()) == 3)
        .then(bad)
        .otherwise(pl.col("claim_count"))
        .alias("claim_count")
    )
    with pytest.raises(GlmFitError) as refused:
        fit_glm(book, _severity_spec(), SEVERITY_FACTORS)
    assert refused.value.code == WEIGHT_INVALID
    assert "claim_count" in str(refused.value)


@pytest.mark.req("FR-111")
def test_a_book_of_only_weight_zero_rows_says_so() -> None:
    book = _severity_book(500.0).with_columns(pl.lit(0.0).alias("claim_count"))
    with pytest.raises(GlmFitError) as refused:
        fit_glm(book, _severity_spec(), SEVERITY_FACTORS)
    assert refused.value.code == WEIGHT_INVALID
    assert "weight 0" in str(refused.value)


@pytest.mark.req("FR-111")
def test_a_zero_exposure_offset_is_still_refused_it_is_not_a_weight() -> None:
    """FR-111's exclusion reads `spec.weight` only; the frequency offset's own refusal stays."""
    data = _frequency_data(500).with_columns(
        pl.when(pl.int_range(pl.len()) == 0)
        .then(0.0)
        .otherwise(pl.col("exposure_years"))
        .alias("exposure_years")
    )
    with pytest.raises(GlmFitError) as refused:
        fit_glm(data, _spec(), [_factor("area", "area")])
    assert refused.value.code == "OFFSET_REQUIRED_FOR_FREQUENCY"


# --------------------------------------------------------------------------------------
# FR-127 (SL-8031, red first) — a capped GlmSpec fits capped
# --------------------------------------------------------------------------------------

CAP_MINOR = 300


def _capped() -> LossTreatment:
    return LossTreatment(kind="capped", cap_minor=CAP_MINOR, restoration_loading=1.02)


def _severity_in_pence() -> pl.DataFrame:
    """`scale=100` puts the mean near 270-445, so a cap of 300 binds on well over 10 % of rows."""
    data = _gamma_severity(2_000, scale=100.0)
    assert (data["severity"] > CAP_MINOR).mean() > 0.10
    return data


def _pure_premium_in_pence(n: int = 20_000, seed: int = 20261016) -> pl.DataFrame:
    """A compound Poisson-Gamma book at power 1.5 (as `test_tweedie_power._tweedie_data`),
    phi = 20 so that mu is 270 or 448 and about a fifth of the rows are zeros: the zero mass
    is what gives the profile an interior maximum (the comment above `TWEEDIE_RNG` in
    `backend/tests/test_model_jobs.py` records the probes). Column `severity` so that the
    R1 spec's `response_column` is shared by all three arms."""
    rng = np.random.default_rng(seed)
    urban = rng.integers(0, 2, n)
    mu = np.exp(1.0 + 0.5 * urban) * 100.0
    phi, power = 20.0, 1.5
    counts = rng.poisson(mu ** (2.0 - power) / ((2.0 - power) * phi))
    y = rng.gamma(shape=counts * (2.0 - power) / (power - 1.0),
                  scale=(power - 1.0) * phi * mu ** (power - 1.0))
    data = pl.DataFrame({
        "area": ["urban" if u else "rural" for u in urban],
        "claim_count": np.ones(n),
        "severity": y,
        "exposure_years": np.ones(n),
    })
    assert (data["severity"] > CAP_MINOR).mean() > 0.10
    return data


def _coefficients(fit: object) -> np.ndarray:
    return np.array([c.estimate for c in fit.result.coefficients])  # type: ignore[attr-defined]


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("arm", ["fixed", "cv", "tweedie"])
def test_a_capped_glm_spec_is_fitted_on_the_capped_response(arm: str) -> None:
    """R1/R2: every consumer of the response inside `fit_glm` sees the cap.

    Asserted as an equivalence, as `test_gbm.py` asserts FR-127: a `capped` spec fitted on
    raw data equals a `none` spec fitted on data capped by hand. On main the treated fit
    equals the UNCAPPED one, because `fit_glm` never reads `loss_treatment`.
    """
    over: dict[str, object] = {"family": "gamma", "response_column": "severity",
                               "offset": OffsetSpec(kind="none")}
    if arm == "cv":
        over.update(select_by="cv", cv=GlmCvSpec(method="random", folds=4,
                                                 alphas=(0.0, 0.01, 0.1, 1.0)))
    if arm == "tweedie":
        # NOT the Gamma frame: its true power is 2, so any grid inside (1, 2) is maximised at
        # its last point and the first `fit_glm` raises GLM_TWEEDIE_POWER_GRID_EDGE, a red
        # for the wrong cause (`test_tweedie_power.py`, the edge test). The frame below has
        # a zero mass and an interior power, and the grid brackets it widely.
        over.update(
            family="tweedie",
            tweedie=TweediePowerSpec(p_grid=(1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9)),
        )
    data = _pure_premium_in_pence() if arm == "tweedie" else _severity_in_pence()
    factors = [_factor("area", "area")]

    treated = fit_glm(data, _spec(loss_treatment=_capped(), **over), factors)
    by_hand = fit_glm(
        data.with_columns(pl.col("severity").clip(upper_bound=float(CAP_MINOR))),
        _spec(**over), factors,
    )
    uncapped = fit_glm(data, _spec(**over), factors)

    assert np.allclose(_coefficients(treated), _coefficients(by_hand), rtol=0, atol=1e-10)
    assert not np.allclose(_coefficients(treated), _coefficients(uncapped), rtol=0, atol=1e-6)
    if arm == "cv":
        assert treated.cv.selected_alpha == by_hand.cv.selected_alpha  # type: ignore[union-attr]
    if arm == "tweedie":
        assert treated.result.tweedie.estimated_power == by_hand.result.tweedie.estimated_power  # type: ignore[union-attr]


def _new_kind_treatment(kind: str) -> LossTreatment:
    """A `spliced` or `excess` treatment in the shape `02` FR-127 (2026-12-04) gives it."""
    evidence = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
    if kind == "excess":
        return LossTreatment(kind="excess", attachment_minor=3, evidence_blob=evidence)
    return LossTreatment(kind="spliced", attachment_minor=3, excess_model="model:upper@1",
                         exceed_model="model:exceed@1", evidence_blob=evidence)


SPLICE_POINT = 250


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("arm", ["fixed", "cv"])
def test_a_spliced_glm_spec_is_fitted_on_the_rows_at_or_below_the_splice_point(arm: str) -> None:
    """FR-127 item 2, as the capped test asserts the cap: the lower part of a splice fitted on raw
    data equals `none` fitted on the rows whose average claim is at or below the splice point, bit
    for bit, and differs from the untreated fit. Before this slice the subject raises
    `LOSS_TREATMENT_UNIMPLEMENTED`: a red by the absence of the behaviour the change adds."""
    over: dict[str, object] = {
        "family": "gamma", "response_column": "severity", "offset": OffsetSpec(kind="none"),
        "response": ResponseKind.CLAIM_SEVERITY,
        "weight": WeightSpec(kind="column", column="claim_count"),
    }
    if arm == "cv":
        over.update(select_by="cv", cv=GlmCvSpec(method="random", folds=4,
                                                 alphas=(0.0, 0.01, 0.1, 1.0)))
    data = _severity_in_pence()
    spliced = LossTreatment(
        kind="spliced", attachment_minor=SPLICE_POINT, excess_model="model:upper@1",
        exceed_model="model:exceed@1",
        evidence_blob=BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf"),
    )
    factors = [_factor("area", "area")]
    treated = fit_glm(data, _spec(loss_treatment=spliced, **over), factors)
    by_hand = fit_glm(data.filter(pl.col("severity") <= SPLICE_POINT), _spec(**over), factors)
    untreated = fit_glm(data, _spec(**over), factors)

    # Bit for bit on one host with the threads pinned to 1 (measured); under default threading two
    # runs of one fit differ at about 1e-15 (OQ-1229): the test asserts the usual 1e-10.
    assert np.allclose(_coefficients(treated), _coefficients(by_hand), rtol=0, atol=1e-10)
    assert not np.allclose(_coefficients(treated), _coefficients(untreated), rtol=0, atol=1e-6)
    if arm == "cv":
        assert treated.cv.selected_alpha == by_hand.cv.selected_alpha  # type: ignore[union-attr]
    assert treated.result.rows == int((data["severity"] <= SPLICE_POINT).sum())
    assert treated.result.rows_excluded_above_splice_point == int(
        (data["severity"] > SPLICE_POINT).sum()
    )
    assert treated.result.rows_excluded_above_splice_point > 0  # type: ignore[operator]
    assert untreated.result.rows_excluded_above_splice_point is None
    assert treated.result.rows_with_multiple_claims == 0
    assert treated.result.rows_excluded_at_or_below_attachment is None


EXCESS_ATTACHMENT, EXCESS_LIMIT = 250, 400


def _excess_treatment(column: str | None) -> LossTreatment:
    return LossTreatment(
        kind="excess", attachment_minor=EXCESS_ATTACHMENT, limit_minor=EXCESS_LIMIT,
        claim_count_column=column,
        evidence_blob=BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf"),
    )


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("arm", ["fixed", "cv", "tweedie"])
def test_an_excess_glm_spec_is_fitted_on_the_layer_response(arm: str) -> None:
    """FR-127 items 3 and 4, as the capped test above asserts the cap: `excess` fitted on raw
    data equals `none` fitted on hand-transformed data, bit for bit, and differs from the
    untreated fit. Severity (arms `fixed` and `cv`): the rows whose average claim is at or
    below the attachment are left out and the response is `min(s - a, L)`. Burning cost (arm
    `tweedie`, one claim per row): every row stays and the response is the layer of the row's
    amount. Before this commit the subject raises `LOSS_TREATMENT_UNIMPLEMENTED`: a red by the
    absence of the behaviour the change adds."""
    over: dict[str, object] = {"family": "gamma", "response_column": "severity",
                               "offset": OffsetSpec(kind="none")}
    layer = pl.col("severity").sub(EXCESS_ATTACHMENT).clip(0.0, float(EXCESS_LIMIT))
    if arm == "tweedie":
        over.update(
            family="tweedie", response=ResponseKind.BURNING_COST,
            weight=WeightSpec(kind="column", column="exposure_years"),
            tweedie=TweediePowerSpec(p_grid=(1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9)),
        )
        # The response of the spec is an integer amount of minor units over its exposure (1 here).
        data = _pure_premium_in_pence().with_columns(pl.col("severity").round(0))
        treatment = _excess_treatment("claim_count")
        by_hand_data = data.with_columns(layer.alias("severity"))
    else:
        over["response"] = ResponseKind.CLAIM_SEVERITY
        over["weight"] = WeightSpec(kind="column", column="claim_count")
        if arm == "cv":
            over.update(select_by="cv", cv=GlmCvSpec(method="random", folds=4,
                                                     alphas=(0.0, 0.01, 0.1, 1.0)))
        data = _severity_in_pence()
        treatment = _excess_treatment(None)
        by_hand_data = data.filter(pl.col("severity") > EXCESS_ATTACHMENT).with_columns(
            layer.alias("severity")
        )
    factors = [_factor("area", "area")]

    treated = fit_glm(data, _spec(loss_treatment=treatment, **over), factors)
    by_hand = fit_glm(by_hand_data, _spec(**over), factors)
    untreated = fit_glm(data, _spec(**over), factors)

    # Bit for bit on one host with the threads pinned to 1 (measured); under default threading two
    # runs of one fit differ at about 1e-15 (OQ-1229): the test asserts the usual 1e-10.
    assert np.allclose(_coefficients(treated), _coefficients(by_hand), rtol=0, atol=1e-10)
    assert not np.allclose(_coefficients(treated), _coefficients(untreated), rtol=0, atol=1e-6)
    if arm == "cv":
        assert treated.cv.selected_alpha == by_hand.cv.selected_alpha  # type: ignore[union-attr]
    if arm == "tweedie":
        assert treated.result.tweedie.estimated_power == by_hand.result.tweedie.estimated_power  # type: ignore[union-attr]
        assert treated.result.rows_excluded_at_or_below_attachment is None
        assert treated.result.non_integer_amount_rows == 0
    else:
        left_out = int((data["severity"] <= EXCESS_ATTACHMENT).sum())
        assert left_out > 0
        assert treated.result.rows_excluded_at_or_below_attachment == left_out
        assert treated.result.rows == data.height - left_out
    assert treated.result.rows_with_multiple_claims == 0
    assert untreated.result.rows_excluded_at_or_below_attachment is None


@pytest.mark.req("FR-127")
def test_one_non_integer_burning_cost_row_is_counted_and_the_fit_is_not_refused() -> None:
    """FR-127 item 3 (follow-up of 2026-12-04): the response is made an integer amount over its
    exposure on every row, so the count is 0; one row is then planted half a minor unit off an
    integer. The count is 1, the fit runs, and the clean fit reports 0."""
    over: dict[str, object] = {
        "family": "tweedie", "response_column": "severity", "offset": OffsetSpec(kind="none"),
        "response": ResponseKind.BURNING_COST,
        "weight": WeightSpec(kind="column", column="exposure_years"),
        "tweedie": TweediePowerSpec(p_grid=(1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9)),
    }
    base = _pure_premium_in_pence().filter(pl.col("exposure_years") > 0)
    amount = (pl.col("severity") * pl.col("exposure_years")).round(0)
    clean = base.with_columns((amount / pl.col("exposure_years")).alias("severity"))
    planted = clean.with_columns(
        pl.when(pl.int_range(pl.len()) == 7)
        .then((amount + 0.5) / pl.col("exposure_years"))
        .otherwise(pl.col("severity"))
        .alias("severity")
    )
    spec = _spec(loss_treatment=_excess_treatment("claim_count"), **over)
    factors = [_factor("area", "area")]
    assert fit_glm(clean, spec, factors).result.non_integer_amount_rows == 0
    assert fit_glm(planted, spec, factors).result.non_integer_amount_rows == 1


# --------------------------------------------------------------------------------------
# FR-100 (SL-8031, red first) — the banding check runs at fit
# --------------------------------------------------------------------------------------

AGE_BANDING = Banding(
    id=uuid4(), slug="age-band", dataset_id=uuid4(), version=1,
    column="driv_age", method=BandingMethod.MANUAL,
    boundaries=(17.0, 30.0, 50.0, 80.0), labels=("17-29", "30-49", "50-79"),
)


def _age_band_factor() -> Factor:
    return _factor("age_band", "driv_age", type=FactorType.BANDING, banding_id=AGE_BANDING.id)


def _fit_banded(data: pl.DataFrame, banding: Banding, spec: GlmSpec | None = None) -> object:
    return fit_glm(data, spec or _spec(), [_age_band_factor()], bandings={banding.id: banding})


@pytest.mark.req("FR-100")
def test_a_banding_whose_data_moved_is_refused_at_fit() -> None:
    """R5: the middle band is reached by no row of the fitted frame. FR-100: empty bands
    always fail. On main the fit returns a coefficient for a level estimated from nothing."""
    moved = _frequency_data(4_000).filter((pl.col("driv_age") < 30) | (pl.col("driv_age") >= 50))
    with pytest.raises(BandingError) as refused:
        _fit_banded(moved, AGE_BANDING)
    assert refused.value.code == "BAND_EMPTY"


@pytest.mark.req("FR-100")
def test_a_band_reached_only_by_weight_zero_rows_is_empty() -> None:
    """Guard G-W: FR-111's weight-0 exclusion runs BEFORE the banding check (DP-B1), so a
    band that only declared-weight-0 rows reach is empty. Red on main with the rest of R5."""
    data = _severity_book(None, n=3_000).with_columns(
        pl.when((pl.col("driv_age") >= 30) & (pl.col("driv_age") < 50))
        .then(0.0).otherwise(pl.col("claim_count")).alias("claim_count"),
        pl.col("cost").fill_null(1.0),
    )
    with pytest.raises(BandingError) as refused:
        _fit_banded(data, AGE_BANDING, _severity_spec())
    assert refused.value.code == "BAND_EMPTY"


@pytest.mark.req("FR-100")
def test_a_thin_band_under_fail_refuses_the_fit() -> None:
    """R6: `minimums.on_violation == "fail"` and every band below the claims floor."""
    strict = AGE_BANDING.model_copy(update={"minimums": BandingMinimums(
        min_claims_per_band=1_000_000, on_violation="fail")})
    with pytest.raises(BandingError) as refused:
        _fit_banded(_frequency_data(4_000), strict)
    assert refused.value.code == "BAND_BELOW_MIN_EXPOSURE"


@pytest.mark.req("FR-100")
@pytest.mark.parametrize(
    ("measure", "minimums", "value_type", "floor"),
    [
        ("claim_count", BandingMinimums(min_claims_per_band=1_000_000), int, 1_000_000),
        ("exposure", BandingMinimums(min_exposure_per_band=Decimal(1_000_000)),
         Decimal, Decimal(1_000_000)),
    ],
)
def test_a_thin_band_under_warn_fits_and_the_fit_result_records_a_typed_warning(
    measure: str, minimums: BandingMinimums, value_type: type, floor: object
) -> None:
    """R7: warn is FR-100's default; the fit succeeds and the warning is data, not prose.

    On main the first line raises `AttributeError`: the fit result has no such field.
    """
    banding = AGE_BANDING.model_copy(update={"minimums": minimums})
    fit = _fit_banded(_frequency_data(4_000), banding)
    warnings = fit.result.banding_warnings  # type: ignore[attr-defined]
    assert len(warnings) == len(banding.labels)
    for index, warning in enumerate(warnings):
        assert str(warning.banding) == f"banding:{banding.slug}@{banding.version}"
        assert (warning.band_label, warning.band_index) == (banding.labels[index], index)
        assert warning.measure == measure
        assert type(warning.observed) is value_type
        assert warning.minimum == floor
        assert type(warning.minimum) is value_type


# --- PL-1856 A-R1 / A-R2: every member of `GlmSpec.family` fits ---------------------------

_NB_THETA_R = 2.0  # R/MASS `glm.nb` form: variance mu + mu**2 / theta


def _family_book(family: str, n: int = 8_000, seed: int = 20261022) -> pl.DataFrame:
    """Data simulated from `family` with a +0.5 effect for `urban` on the link scale."""
    rng = np.random.default_rng(seed)
    # `rural` is the majority level, so it is the base level and the term is `area[urban]`.
    urban = (rng.random(n) < 0.3).astype(int)
    exposure = np.ones(n)
    if family == "poisson":
        y = rng.poisson(np.exp(-1.0 + 0.5 * urban)).astype(float)
    elif family == "negative_binomial":
        mu = np.exp(-1.0 + 0.5 * urban)
        y = rng.negative_binomial(_NB_THETA_R, _NB_THETA_R / (_NB_THETA_R + mu)).astype(float)
    elif family == "gamma":
        mu = np.exp(1.0 + 0.5 * urban)
        y = rng.gamma(shape=2.0, scale=mu / 2.0)
    elif family == "inverse_gaussian":
        mu = np.exp(1.0 + 0.5 * urban)
        y = rng.wald(mu, 4.0)
    elif family == "tweedie":
        lam = np.exp(-0.5 + 0.5 * urban)
        counts = rng.poisson(lam)
        y = np.array([rng.gamma(2.0, 1.0, c).sum() for c in counts])
    elif family == "binomial":
        p = 1.0 / (1.0 + np.exp(-(-1.0 + 0.5 * urban)))
        y = rng.binomial(1, p).astype(float)
    else:  # gaussian, identity link
        y = 1.0 + 0.5 * urban + rng.normal(0.0, 1.0, n)
    return pl.DataFrame(
        {
            "area": ["urban" if u else "rural" for u in urban],
            "y": y,
            "exposure_years": exposure,
        }
    )


_FAMILIES: list[tuple[str, str, dict[str, float], float]] = [
    # family, link, family_params, the true urban effect on the link scale
    ("poisson", "log", {}, 0.5),
    ("negative_binomial", "log", {"theta": _NB_THETA_R}, 0.5),
    ("gamma", "log", {}, 0.5),
    ("inverse_gaussian", "log", {}, 0.5),
    ("tweedie", "log", {"power": 1.5}, 0.5),
    ("binomial", "logit", {}, 0.5),
    ("gaussian", "identity", {}, 0.5),
]


@pytest.mark.req("FR-110")
@pytest.mark.parametrize(("family", "link", "params", "effect"), _FAMILIES,
                         ids=[f[0] for f in _FAMILIES])
def test_every_supported_family_fits_and_recovers_its_effect(
    family: str, link: str, params: dict[str, float], effect: float
) -> None:
    """FR-110 lists seven families; the platform's spellings (`negative_binomial`,
    `inverse_gaussian`) are not glum's (`negative.binomial`, `inverse.gaussian`). Before the
    translation both raised `GLM_FIT_FAILED` with a message about the response's domain."""
    counted = family in {"poisson", "negative_binomial"}
    spec = _spec(
        family=family, link=link, family_params=params, response_column="y",
        offset=(
            OffsetSpec(kind="log_column", column="exposure_years")
            if counted else OffsetSpec(kind="none")
        ),
    )
    result = fit_glm(_family_book(family), spec, [_factor("area", "area")]).result
    by_term = {c.term: c for c in result.coefficients}
    assert by_term["area[urban]"].estimate == pytest.approx(effect, abs=0.12)


@pytest.mark.req("FR-110")
def test_the_declared_theta_reaches_glum() -> None:
    """With a covariate beyond one binary factor the NB weights, and so the estimates,
    depend on θ; two declared θ on the same data must therefore not agree. (A saturated
    one-factor model would not show it: its MLE is the group mean whatever θ is.)"""
    base = _frequency_data()
    rng = np.random.default_rng(7)
    mu = (base["exposure_years"] * np.exp(-2.0 + 0.03 * (base["driv_age"] - 40))).to_numpy()
    data = base.with_columns(
        pl.Series("claim_count", rng.negative_binomial(2, 2 / (2 + mu)).astype(float))
    )
    factors = [_factor("area", "area"), _factor("driv_age", "driv_age")]

    def age_coefficient(theta: float) -> float:
        spec = _spec(family="negative_binomial", family_params={"theta": theta})
        result = fit_glm(data, spec, factors).result
        return next(c.estimate for c in result.coefficients if c.term == "driv_age")

    assert abs(age_coefficient(0.5) - age_coefficient(2.0)) > 1e-6


@pytest.mark.req("FR-110")
def test_theta_is_converted_from_the_r_form_to_glums_at_one_place() -> None:
    """Ruling 3 (2026-10-22 16:02:49): θ is R/MASS's (variance μ + μ²/θ); glum's
    `NegativeBinomialDistribution.theta` is its reciprocal (variance μ + θ·μ²)."""
    from pricing_core.modelling.glm import glum_family, r_theta_from_glum_theta

    family = glum_family("negative_binomial", theta=2.0)
    assert float(family.theta) == pytest.approx(0.5)  # 1 / 2, exact in float32
    assert r_theta_from_glum_theta(float(family.theta)) == pytest.approx(2.0)
    # Round trip for a θ glum stores as float32.
    for theta_r in (0.5, 1.0, 4.0, 32.0):
        back = r_theta_from_glum_theta(float(glum_family("negative_binomial", theta=theta_r).theta))
        assert back == pytest.approx(theta_r, rel=1e-6)
    # Variance check: v(mu) = mu + mu**2 / theta_R.
    mu = np.array([0.5, 2.0])
    assert glum_family("negative_binomial", theta=2.0).unit_variance(mu) == pytest.approx(
        mu + mu**2 / 2.0
    )


@pytest.mark.req("FR-110")
def test_the_other_families_are_translated_to_glums_spellings() -> None:
    from pricing_core.modelling.glm import glum_family

    assert glum_family("inverse_gaussian") == "inverse.gaussian"
    assert glum_family("tweedie", power=1.5) == "tweedie(1.5)"
    for name in ("poisson", "gamma", "gaussian", "binomial"):
        assert glum_family(name) == name
    with pytest.raises(ValueError, match="theta"):
        glum_family("negative_binomial")  # never defaulted
